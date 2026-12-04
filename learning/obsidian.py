"""Obsidian vault integration and grounded AI Code-to-Note generator.

Connects ORBIT's Learning roadmaps and local Code RAG index with a user's
local Obsidian vault:

1. Safe split-note design:
   Every topic note keeps ``## My Notes`` outside ``<!-- ORBIT:START -->`` /
   ``<!-- ORBIT:END -->`` so ORBIT NEVER overwrites human-written notes.
2. Instant auto-organization (zero LLM):
   Maintains ``<Vault>/<Subfolder>/<Roadmap>/_Roadmap Index.md`` with
   progress stats, checkboxes, and ``[[wikilinks]]`` to every topic.
3. Grounded AI code-to-note generation:
   Reads actual practiced code files mapped to a topic, checks a deterministic
   source-file hash so unchanged files are never regenerated, and writes clean
   Obsidian Markdown with key takeaways, code references, collapsible
   ``> [!question]- Quick Revision Check`` callouts, and ``[[wikilinks]]``.
4. Two-way vault search & personal note appending:
   Searches ``.md`` files in the vault (skipping ``.obsidian/`` and ``.trash/``)
   split by Markdown headings, and lets ORBIT append personal notes cleanly
   into ``## My Notes``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import code_rag, progress, schema

LOGGER = logging.getLogger("spidey.learning.obsidian")

VAULT_PATH_KEY = "obsidian_vault_path"
SUBFOLDER_KEY = "obsidian_subfolder"
AUTO_IDLE_KEY = "obsidian_auto_idle_generate"
DEFAULT_SUBFOLDER = "Learning"

AUTO_START_MARKER = "<!-- ORBIT:START -->"
AUTO_END_MARKER = "<!-- ORBIT:END -->"
MY_NOTES_HEADER = "## My Notes"
MY_NOTES_PLACEHOLDER = "<!-- Write your own notes here — ORBIT will never overwrite this section -->"
_AUTO_SECTION_HEADING_RE = re.compile(
    r"(?:^---[ \t]*\n+)?^##\s+(?:AI Study Notes(?:\s*\(from your code\))?|Study Notes(?:\s*\(from your code\))?|Study Summary|Roadmap Progress)[ \t]*$",
    re.MULTILINE,
)
_NEXT_H2_RE = re.compile(r"^##\s+", re.MULTILINE)

MAX_CODE_CHARS_FOR_PROMPT = 9000
MAX_NOTE_READ_BYTES = 256 * 1024
OBSIDIAN_IGNORED_DIRS = {".obsidian", ".trash", ".git", ".stfolder", "node_modules"}

LLMGenerator = Callable[[str, str], str | None]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _today_iso() -> str:
    return datetime.now().date().isoformat()


def _sanitize_filename(name: str, fallback: str = "Untitled") -> str:
    """Turn a roadmap/topic name into a Windows-safe Obsidian note/folder name."""
    cleaned = str(name or "").strip()
    cleaned = cleaned.replace("/", " - ").replace("\\", " - ")
    cleaned = re.sub(r'[<>:"|?*\x00-\x1f]', "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:96] or fallback


def _slug_tag(text: str) -> str:
    norm = re.sub(r"c\s*\+\s*\+", "cpp", str(text or ""), flags=re.IGNORECASE)
    norm = re.sub(r"c\s*#", "csharp", norm, flags=re.IGNORECASE)
    slug = re.sub(r"[^a-z0-9]+", "-", norm.lower()).strip("-")
    return slug[:40] or "study"


def _safe_vault_path(vault_root: Path, *parts: str) -> Path:
    root_resolved = vault_root.resolve()
    candidate = root_resolved.joinpath(*parts).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError("Resolved Obsidian note path escapes the configured vault.") from exc
    return candidate


def build_obsidian_uri(vault_path: str | Path, rel_note_path: str | None = None) -> str:
    """Build an ``obsidian://open`` deep link for a vault or specific note."""
    vault_name = Path(str(vault_path)).name
    if not rel_note_path:
        return f"obsidian://open?vault={quote(vault_name)}"
    rel_clean = str(rel_note_path).replace("\\", "/").lstrip("/")
    if rel_clean.lower().endswith(".md"):
        rel_clean = rel_clean[:-3]
    return f"obsidian://open?vault={quote(vault_name)}&file={quote(rel_clean)}"


# ---------------------------------------------------------------------------
# Vault configuration
# ---------------------------------------------------------------------------


def get_obsidian_config() -> dict[str, Any]:
    """Return the configured Obsidian vault settings and health status."""
    vault_path = (progress.get_setting(VAULT_PATH_KEY) or "").strip()
    subfolder = (progress.get_setting(SUBFOLDER_KEY) or DEFAULT_SUBFOLDER).strip() or DEFAULT_SUBFOLDER
    auto_idle_raw = progress.get_setting(AUTO_IDLE_KEY)
    auto_idle_generate = True if auto_idle_raw is None else auto_idle_raw == "1"

    exists = False
    vault_name = ""
    if vault_path:
        p = Path(vault_path)
        exists = p.exists() and p.is_dir()
        vault_name = p.name

    notes_count = 0
    if schema.is_initialized():
        with schema.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM obsidian_note_records").fetchone()
            notes_count = int(row["n"]) if row else 0

    return {
        "configured": bool(vault_path),
        "vault_path": vault_path or None,
        "vault_name": vault_name or None,
        "vault_exists": exists,
        "subfolder": subfolder,
        "auto_idle_generate": auto_idle_generate,
        "notes_count": notes_count,
        "obsidian_uri": build_obsidian_uri(vault_path) if vault_path else None,
    }


def set_obsidian_config(
    vault_path: str,
    *,
    subfolder: str = DEFAULT_SUBFOLDER,
    auto_idle_generate: bool = True,
    organize_now: bool = True,
) -> dict[str, Any]:
    """Validate and save the user's Obsidian vault path."""
    cleaned = str(vault_path or "").strip().strip("\"'")
    if not cleaned:
        raise ValueError("Obsidian vault path cannot be empty.")
    resolved = Path(cleaned).expanduser()
    if not resolved.exists():
        raise ValueError(f"Obsidian vault folder does not exist: {cleaned}")
    if not resolved.is_dir():
        raise ValueError(f"Path is not a folder: {cleaned}")

    sub_clean = (
        "/".join(
            _sanitize_filename(part, fallback=DEFAULT_SUBFOLDER)
            for part in re.split(r"[\\/]+", str(subfolder or DEFAULT_SUBFOLDER))
            if part.strip()
        )
        or DEFAULT_SUBFOLDER
    )

    abs_vault = str(resolved.resolve())
    progress.set_setting(VAULT_PATH_KEY, abs_vault)
    progress.set_setting(SUBFOLDER_KEY, sub_clean)
    progress.set_setting(AUTO_IDLE_KEY, "1" if auto_idle_generate else "0")

    organized: list[dict[str, Any]] = []
    if organize_now:
        for rm in progress.roadmap_summaries():
            try:
                organized.append(sync_roadmap_index(int(rm["id"])))
            except Exception as exc:
                LOGGER.debug("Skipping initial index sync for roadmap %s: %s", rm.get("id"), exc)

    cfg = get_obsidian_config()
    cfg["organized_indexes"] = len(organized)
    return cfg


def update_obsidian_preferences(
    *, auto_idle_generate: bool | None = None, subfolder: str | None = None
) -> dict[str, Any]:
    if auto_idle_generate is not None:
        progress.set_setting(AUTO_IDLE_KEY, "1" if auto_idle_generate else "0")
    if subfolder is not None and subfolder.strip():
        sub_clean = (
            "/".join(
                _sanitize_filename(part, fallback=DEFAULT_SUBFOLDER)
                for part in re.split(r"[\\/]+", subfolder.strip())
                if part.strip()
            )
            or DEFAULT_SUBFOLDER
        )
        progress.set_setting(SUBFOLDER_KEY, sub_clean)
    return get_obsidian_config()


def clear_obsidian_config() -> dict[str, Any]:
    with schema.connect() as conn:
        conn.execute(
            "DELETE FROM learning_settings WHERE key IN (?, ?, ?)",
            (VAULT_PATH_KEY, SUBFOLDER_KEY, AUTO_IDLE_KEY),
        )
        conn.execute("DELETE FROM obsidian_note_records")
    return get_obsidian_config()


def _require_vault() -> tuple[Path, str]:
    cfg = get_obsidian_config()
    if not cfg["configured"] or not cfg["vault_path"]:
        raise ValueError(
            "No Obsidian vault is linked yet. Link your Obsidian vault in the Learning tab first."
        )
    vault_root = Path(cfg["vault_path"])
    if not vault_root.exists() or not vault_root.is_dir():
        raise ValueError(f"Configured Obsidian vault folder is missing: {cfg['vault_path']}")
    return vault_root, str(cfg["subfolder"] or DEFAULT_SUBFOLDER)


def open_in_obsidian(rel_note_path: str | None = None) -> dict[str, Any]:
    """Open the Obsidian vault or a specific note using the ``obsidian://`` URI handler."""
    vault_root, _ = _require_vault()
    uri = build_obsidian_uri(vault_root, rel_note_path)
    if sys.platform.startswith("win"):
        os.startfile(uri)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", uri])
    else:
        subprocess.Popen(["xdg-open", uri])
    return {"status": "opened", "obsidian_uri": uri}


# ---------------------------------------------------------------------------
# Safe split-note Markdown assembly (NEVER overwrites user's personal notes!)
# ---------------------------------------------------------------------------


def _render_frontmatter(fields: dict[str, Any]) -> str:
    lines = ["---"]
    for key, val in fields.items():
        if isinstance(val, list):
            items = ", ".join(str(v) for v in val)
            lines.append(f"{key}: [{items}]")
        else:
            safe_val = str(val).replace("\n", " ").strip()
            if any(ch in safe_val for ch in (":", "#", "[", "]")):
                safe_val = json.dumps(safe_val)
            lines.append(f"{key}: {safe_val}")
    lines.append("---")
    return "\n".join(lines)


def _strip_legacy_markers(text: str) -> str:
    """Remove any old HTML comment markers so Obsidian Live Preview stays 100% clean."""
    cleaned = text.replace(MY_NOTES_PLACEHOLDER, "")
    cleaned = cleaned.replace(AUTO_START_MARKER, "").replace(AUTO_END_MARKER, "")
    return cleaned


def _find_auto_section_span(text: str) -> tuple[int, int] | None:
    """Locate the ORBIT-managed auto section using clean Markdown headings (or legacy markers)."""
    if AUTO_START_MARKER in text and AUTO_END_MARKER in text:
        s_idx = text.index(AUTO_START_MARKER)
        e_idx = text.index(AUTO_END_MARKER, s_idx) + len(AUTO_END_MARKER)
        return s_idx, e_idx

    match = _AUTO_SECTION_HEADING_RE.search(text)
    if not match:
        return None
    s_idx = match.start()
    # End before the next custom H2 heading (if the user added one below ORBIT's section)
    next_h2 = _NEXT_H2_RE.search(text, match.end())
    e_idx = next_h2.start() if next_h2 else len(text)
    return s_idx, e_idx


def _merge_split_note(
    existing_text: str | None,
    *,
    title: str,
    frontmatter: dict[str, Any],
    auto_body: str,
) -> str:
    """Safely update ONLY frontmatter + ORBIT's auto heading block with ZERO visible HTML comments."""
    fm_block = _render_frontmatter(frontmatter)
    auto_block = f"---\n\n{auto_body.strip()}"

    if not existing_text or not existing_text.strip():
        return f"{fm_block}\n# {title}\n\n{MY_NOTES_HEADER}\n\n\n{auto_block}\n"

    text = existing_text.replace("\r\n", "\n")

    # 1. Update or prepend YAML frontmatter cleanly
    if text.startswith("---\n"):
        end_fm = text.find("\n---", 4)
        if end_fm != -1:
            after_fm = text[end_fm + 4 :].lstrip("\n")
            text = f"{fm_block}\n{after_fm}"
        else:
            text = f"{fm_block}\n{text}"
    else:
        text = f"{fm_block}\n{text}"

    # 2. Replace ONLY the ORBIT auto-managed block (preserving every user line & stripping old comments!)
    body_start = text.find("\n---", 4)
    search_offset = (body_start + 4) if text.startswith("---\n") and body_start != -1 else 0
    span = _find_auto_section_span(text[search_offset:])
    if span is not None:
        s_idx = search_offset + span[0]
        e_idx = search_offset + span[1]
        before = _strip_legacy_markers(text[:s_idx]).rstrip()
        after = _strip_legacy_markers(text[e_idx:]).lstrip("\n")
        if after:
            return f"{before}\n\n{auto_block}\n\n{after.rstrip()}\n"
        return f"{before}\n\n{auto_block}\n"

    # Existing manual Obsidian note without an ORBIT section -> append cleanly at bottom
    clean_existing = _strip_legacy_markers(text).rstrip()
    return f"{clean_existing}\n\n{auto_block}\n"


def _upsert_note_record(
    roadmap_id: int,
    topic_id: int | None,
    rel_note_path: str,
    source_hash: str,
    source_files: list[str],
    used_ai: bool,
) -> None:
    now = _now()
    with schema.connect() as conn:
        conn.execute(
            """
            INSERT INTO obsidian_note_records
                (roadmap_id, topic_id, rel_note_path, source_hash, source_files_json, used_ai, last_generated_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(roadmap_id, rel_note_path) DO UPDATE SET
                topic_id = excluded.topic_id,
                source_hash = excluded.source_hash,
                source_files_json = excluded.source_files_json,
                used_ai = excluded.used_ai,
                last_generated_at = excluded.last_generated_at,
                updated_at = excluded.updated_at
            """,
            (
                roadmap_id,
                topic_id,
                rel_note_path,
                source_hash,
                json.dumps(source_files),
                1 if used_ai else 0,
                now,
                now,
            ),
        )


def _get_note_record(roadmap_id: int, rel_note_path: str) -> dict[str, Any] | None:
    with schema.connect() as conn:
        row = conn.execute(
            "SELECT * FROM obsidian_note_records WHERE roadmap_id = ? AND rel_note_path = ?",
            (roadmap_id, rel_note_path),
        ).fetchone()
    return dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# Instant Roadmap Index organizer (zero LLM)
# ---------------------------------------------------------------------------


def sync_roadmap_index(roadmap_id: int) -> dict[str, Any]:
    """Create or refresh ``<Vault>/<Subfolder>/<Roadmap>/_Roadmap Index.md`` (no LLM)."""
    vault_root, subfolder = _require_vault()
    roadmap = progress.get_roadmap(roadmap_id)
    if roadmap is None:
        raise ValueError("Roadmap not found.")

    rm_folder_name = _sanitize_filename(roadmap["name"], fallback=f"Roadmap-{roadmap_id}")
    note_path = _safe_vault_path(vault_root, subfolder, rm_folder_name, "_Roadmap Index.md")
    note_path.parent.mkdir(parents=True, exist_ok=True)
    rel_note_path = note_path.relative_to(vault_root.resolve()).as_posix()

    topics = roadmap.get("topics") or []
    completed = sum(1 for t in topics if t["status"] == "completed")
    in_progress = sum(1 for t in topics if t["status"] == "learning")
    total = len(topics)
    pct = round((completed / total) * 100) if total else 0

    with schema.connect() as conn:
        code_files = [
            dict(r)
            for r in conn.execute(
                "SELECT rel_path, file_state, code_lines, summary FROM learning_code_files "
                "WHERE roadmap_id = ? ORDER BY modified_at DESC",
                (roadmap_id,),
            ).fetchall()
        ]
        ev_rows = {
            int(r["topic_id"]): json.loads(r["evidence_files"] or "[]")
            for r in conn.execute(
                "SELECT topic_id, evidence_files FROM topic_code_evidence WHERE roadmap_id = ?",
                (roadmap_id,),
            ).fetchall()
        }

    lines = [
        "## Roadmap Progress",
        f"- **Completion:** {completed}/{total} topics ({pct}%) · {in_progress} in progress",
        f"- **Tracked Code Files:** {len(code_files)}",
        "",
        "### Topics",
    ]
    for topic in topics:
        t_id = int(topic["id"])
        note_stem = _sanitize_filename(topic["name"])
        mark = "x" if topic["status"] == "completed" else " "
        badge = ""
        if topic["status"] == "learning":
            badge = " *(in progress)*"
        elif topic["status"] == "on_hold":
            badge = " *(paused)*"
        ev_files = ev_rows.get(t_id) or []
        file_hint = (
            " — " + ", ".join(f"`{Path(f['rel_path']).name}`" for f in ev_files[:3]) if ev_files else ""
        )
        lines.append(f"- [{mark}] [[{note_stem}]]{badge}{file_hint}")

    if code_files:
        lines.append("")
        lines.append("### Recent Practice Files")
        for cf in code_files[:12]:
            lines.append(f"- `{cf['rel_path']}` ({cf['file_state']}, {cf['code_lines']} lines)")

    frontmatter = {
        "roadmap": roadmap["name"],
        "category": roadmap.get("category") or "technical",
        "progress": f"{pct}%",
        "tags": ["orbit", "learning", "roadmap-index", _slug_tag(roadmap["name"])],
        "updated": _today_iso(),
    }

    existing = note_path.read_text(encoding="utf-8", errors="replace") if note_path.exists() else None
    merged = _merge_split_note(
        existing,
        title=f"{roadmap['name']} — Roadmap Index",
        frontmatter=frontmatter,
        auto_body="\n".join(lines),
    )
    note_path.write_text(merged, encoding="utf-8")

    index_hash = hashlib.sha256(merged.encode("utf-8")).hexdigest()[:16]
    _upsert_note_record(
        roadmap_id,
        None,
        rel_note_path,
        index_hash,
        [cf["rel_path"] for cf in code_files[:20]],
        used_ai=False,
    )
    return {
        "roadmap_id": roadmap_id,
        "roadmap_name": roadmap["name"],
        "rel_note_path": rel_note_path,
        "abs_note_path": str(note_path),
        "obsidian_uri": build_obsidian_uri(vault_root, rel_note_path),
    }


# ---------------------------------------------------------------------------
# Grounded AI Code-to-Note generation
# ---------------------------------------------------------------------------


def _default_llm_for_notes(system_prompt: str, user_prompt: str) -> str | None:
    """Call active LLM backend (OpenRouter or Ollama) without breaking if offline."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return None
    try:
        from agent.openrouter import get_active_openrouter_config, openrouter_chat_request
        from services.context import get_ctx
        from services.llm import _generate_ollama, _llm_available

        if not _llm_available():
            return None
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        or_key, or_model = get_active_openrouter_config()
        if or_key:
            resp = openrouter_chat_request(
                messages,
                api_key=or_key,
                model=or_model,
                max_tokens=700,
            )
            content = ((resp.get("message") or {}).get("content") or "").strip()
            return content or None

        with get_ctx().generation_lock:
            content = _generate_ollama(messages, 700)
        return (content or "").strip() or None
    except Exception as exc:
        LOGGER.debug("Obsidian AI note generation fell back to structured template: %s", exc)
        return None


def _build_code_bundle(file_rows: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Read source files from disk (or stored chunks) up to MAX_CODE_CHARS_FOR_PROMPT."""
    snippets: list[str] = []
    meta_list: list[dict[str, Any]] = []
    remaining = MAX_CODE_CHARS_FOR_PROMPT

    for row in file_rows:
        abs_path = Path(str(row.get("abs_path") or ""))
        rel_path = str(row.get("rel_path") or abs_path.name)
        lang = str(row.get("language") or "")
        code_text = ""
        if abs_path.exists() and abs_path.is_file():
            try:
                code_text = abs_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                code_text = ""
        if not code_text and row.get("id"):
            with schema.connect() as conn:
                chunk_rows = conn.execute(
                    "SELECT content FROM learning_code_chunks WHERE file_id = ? ORDER BY chunk_index",
                    (row["id"],),
                ).fetchall()
            code_text = "\n".join(r["content"] for r in chunk_rows)

        concepts = row.get("concepts_json") or "[]"
        symbols = row.get("symbols_json") or "[]"
        try:
            c_list = json.loads(concepts) if isinstance(concepts, str) else list(concepts)
        except Exception:
            c_list = []
        try:
            s_list = json.loads(symbols) if isinstance(symbols, str) else list(symbols)
        except Exception:
            s_list = []

        meta_list.append(
            {
                "rel_path": rel_path,
                "language": lang,
                "code_lines": int(row.get("code_lines") or 0),
                "file_state": str(row.get("file_state") or "practiced"),
                "concepts": c_list,
                "symbols": s_list,
                "summary": str(row.get("summary") or ""),
            }
        )

        if code_text.strip() and remaining > 200:
            trimmed = code_text[: min(len(code_text), remaining - 80)].rstrip()
            fence = lang if lang not in {"c/cpp", ""} else "cpp"
            snippets.append(f"### File: {rel_path}\n```{fence}\n{trimmed}\n```")
            remaining -= len(trimmed) + 60

    return "\n\n".join(snippets), meta_list


def _fallback_structured_study_body(
    topic_name: str,
    roadmap_name: str,
    file_metas: list[dict[str, Any]],
) -> str:
    """Clean, grounded deterministic study note when the LLM is offline or disabled."""
    all_concepts: list[str] = []
    all_symbols: list[str] = []
    for fm in file_metas:
        for c in fm["concepts"]:
            label = str(c).replace("_", " ")
            if label not in all_concepts:
                all_concepts.append(label)
        for s in fm["symbols"]:
            if s != "main" and s not in all_symbols:
                all_symbols.append(s)

    concept_str = ", ".join(all_concepts[:6]) or topic_name
    symbol_str = ", ".join(f"`{s}`" for s in all_symbols[:8])
    file_names = ", ".join(f"`{Path(fm['rel_path']).name}`" for fm in file_metas[:4])

    lines = [
        "## Study Notes (from your code)",
        f"- **What you practiced:** Implemented **{topic_name}** in **{roadmap_name}** across {file_names}.",
        f"- **Verified concepts in your code:** {concept_str}.",
    ]
    if symbol_str:
        lines.append(f"- **Key functions & symbols written:** {symbol_str}.")
    lines.extend(
        [
            "",
            "> [!question]- Quick Revision Check",
            f"> 1. Walk through the logic in `{Path(file_metas[0]['rel_path']).name}` line by line without looking at the code.",
            f"> 2. What edge case or input boundary could break your `{topic_name}` implementation?",
        ]
    )
    return "\n".join(lines)


def _generate_ai_study_body(
    topic_name: str,
    roadmap_name: str,
    code_bundle: str,
    file_metas: list[dict[str, Any]],
    *,
    llm_fn: LLMGenerator | None = None,
) -> tuple[str, bool]:
    """Generate concise, strictly code-grounded study notes using the active LLM (with safe fallback)."""
    if not code_bundle.strip():
        return _fallback_structured_study_body(topic_name, roadmap_name, file_metas), False

    system_prompt = (
        "You are ORBIT, a technical study-note generator for Obsidian.\n"
        "Write crisp, practical revision notes grounded STRICTLY in the user's actual code below.\n"
        "Rules:\n"
        "- NEVER invent concepts, data structures, or libraries that do NOT appear in the provided code.\n"
        "- Do NOT output YAML frontmatter or a top-level `# Title` heading.\n"
        "- Keep total output concise (under 320 words) and easy to skim before an interview/exam.\n"
        "- Use this exact Obsidian Markdown structure:\n"
        "## AI Study Notes (from your code)\n"
        "- **What you practiced:** <1-2 sentences grounded in the exact code>\n"
        "- **Key patterns & logic:** <2-3 concrete takeaways referencing the exact filenames/constructs>\n"
        "- **Problems & programs solved:** <brief 1-line summary for each notable problem/program file provided>\n"
        "- **Watch out for:** <1-2 real edge cases or pitfalls relevant to this code>\n\n"
        "> [!question]- Quick Revision Check\n"
        "> 1. <short active-recall question about the user's code>\n"
        "> 2. <short edge-case or complexity question about the user's code>"
    )
    user_prompt = (
        f"Roadmap: {roadmap_name}\n"
        f"Topic: {topic_name}\n"
        f"Files: {', '.join(fm['rel_path'] for fm in file_metas)}\n\n"
        f"{code_bundle}"
    )

    fn = llm_fn or _default_llm_for_notes
    raw = fn(system_prompt, user_prompt)
    if raw and raw.strip():
        cleaned = raw.strip()
        # Strip accidental think tags or outer markdown fences
        cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL | re.IGNORECASE).strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```[a-zA-Z]*\n", "", cleaned)
            cleaned = re.sub(r"\n```$", "", cleaned).strip()
        if cleaned:
            return cleaned, True

    return _fallback_structured_study_body(topic_name, roadmap_name, file_metas), False


def _compute_source_hash(file_rows: list[dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for row in sorted(file_rows, key=lambda r: str(r.get("rel_path") or "")):
        h.update(str(row.get("rel_path") or "").encode("utf-8"))
        h.update(b":")
        h.update(str(row.get("content_hash") or "").encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest()


def _topic_neighbors(roadmap: dict[str, Any], topic_id: int) -> tuple[str | None, str | None]:
    topics = roadmap.get("topics") or []
    for idx, t in enumerate(topics):
        if int(t["id"]) == topic_id:
            prev_name = _sanitize_filename(topics[idx - 1]["name"]) if idx > 0 else None
            next_name = _sanitize_filename(topics[idx + 1]["name"]) if idx + 1 < len(topics) else None
            return prev_name, next_name
    return None, None


def _write_topic_note_from_files(
    roadmap: dict[str, Any],
    *,
    topic: dict[str, Any] | None,
    note_title: str,
    file_rows: list[dict[str, Any]],
    force: bool = False,
    use_ai: bool = True,
    llm_fn: LLMGenerator | None = None,
) -> dict[str, Any]:
    vault_root, subfolder = _require_vault()
    roadmap_id = int(roadmap["id"])
    topic_id = int(topic["id"]) if topic is not None else None
    rm_folder_name = _sanitize_filename(roadmap["name"], fallback=f"Roadmap-{roadmap_id}")
    note_stem = _sanitize_filename(note_title)
    note_path = _safe_vault_path(vault_root, subfolder, rm_folder_name, f"{note_stem}.md")
    note_path.parent.mkdir(parents=True, exist_ok=True)
    rel_note_path = note_path.relative_to(vault_root.resolve()).as_posix()

    source_hash = _compute_source_hash(file_rows)
    existing_rec = _get_note_record(roadmap_id, rel_note_path)
    if (
        not force
        and existing_rec is not None
        and existing_rec.get("source_hash") == source_hash
        and note_path.exists()
    ):
        return {
            "status": "unchanged",
            "roadmap_id": roadmap_id,
            "topic_id": topic_id,
            "title": note_title,
            "rel_note_path": rel_note_path,
            "abs_note_path": str(note_path),
            "obsidian_uri": build_obsidian_uri(vault_root, rel_note_path),
            "source_files": [str(r["rel_path"]) for r in file_rows],
            "used_ai": bool(existing_rec.get("used_ai")),
        }

    code_bundle, file_metas = _build_code_bundle(file_rows)
    if use_ai:
        study_body, used_ai = _generate_ai_study_body(
            note_title, roadmap["name"], code_bundle, file_metas, llm_fn=llm_fn
        )
    else:
        study_body = _fallback_structured_study_body(note_title, roadmap["name"], file_metas)
        used_ai = False

    ref_lines = ["### Your Code Files"]
    for fm in file_metas:
        meaningful_syms = [
            s for s in (fm["symbols"] or []) if s != "main" and not (s.startswith("<") and s.endswith(">"))
        ]
        sym_note = (
            f" — symbols: {', '.join(f'`{s}`' for s in meaningful_syms[:4])}" if meaningful_syms else ""
        )
        ref_lines.append(f"- `{fm['rel_path']}` ({fm['code_lines']} lines, {fm['file_state']}){sym_note}")

    nav_lines = ["### Connected Topics", "- Index: [[_Roadmap Index]]"]
    if topic_id is not None:
        prev_stem, next_stem = _topic_neighbors(roadmap, topic_id)
        if prev_stem:
            nav_lines.append(f"- Previous: [[{prev_stem}]]")
        if next_stem:
            nav_lines.append(f"- Next: [[{next_stem}]]")

    auto_body = f"{study_body.strip()}\n\n" + "\n".join(ref_lines) + "\n\n" + "\n".join(nav_lines)

    status_label = topic["status"] if topic is not None else "learning"
    tags = ["orbit", "learning", _slug_tag(roadmap["name"]), _slug_tag(note_title)]
    frontmatter = {
        "roadmap": roadmap["name"],
        "topic": note_title,
        "status": status_label,
        "files": len(file_rows),
        "tags": list(dict.fromkeys(tags)),
        "updated": _today_iso(),
    }

    existing_text = note_path.read_text(encoding="utf-8", errors="replace") if note_path.exists() else None
    merged = _merge_split_note(
        existing_text,
        title=note_title,
        frontmatter=frontmatter,
        auto_body=auto_body,
    )
    note_path.write_text(merged, encoding="utf-8")

    source_files = [str(r["rel_path"]) for r in file_rows]
    _upsert_note_record(roadmap_id, topic_id, rel_note_path, source_hash, source_files, used_ai=used_ai)

    return {
        "status": "updated" if existing_text is not None else "created",
        "roadmap_id": roadmap_id,
        "topic_id": topic_id,
        "title": note_title,
        "rel_note_path": rel_note_path,
        "abs_note_path": str(note_path),
        "obsidian_uri": build_obsidian_uri(vault_root, rel_note_path),
        "source_files": source_files,
        "used_ai": used_ai,
    }


def _write_completed_topic_note_without_code(
    roadmap: dict[str, Any],
    topic: dict[str, Any],
    *,
    force: bool = False,
    use_ai: bool = True,
    llm_fn: LLMGenerator | None = None,
) -> dict[str, Any]:
    """Generate a concise revision note for a completed topic that has no linked code files yet."""
    vault_root, subfolder = _require_vault()
    roadmap_id = int(roadmap["id"])
    topic_id = int(topic["id"])
    note_title = str(topic["name"])
    rm_folder_name = _sanitize_filename(roadmap["name"], fallback=f"Roadmap-{roadmap_id}")
    note_stem = _sanitize_filename(note_title)
    note_path = _safe_vault_path(vault_root, subfolder, rm_folder_name, f"{note_stem}.md")
    note_path.parent.mkdir(parents=True, exist_ok=True)
    rel_note_path = note_path.relative_to(vault_root.resolve()).as_posix()

    source_hash = hashlib.sha256(f"completed-no-code:{roadmap['name']}:{note_title}".encode()).hexdigest()
    existing_rec = _get_note_record(roadmap_id, rel_note_path)
    if (
        not force
        and existing_rec is not None
        and existing_rec.get("source_hash") == source_hash
        and note_path.exists()
    ):
        return {
            "status": "unchanged",
            "roadmap_id": roadmap_id,
            "topic_id": topic_id,
            "title": note_title,
            "rel_note_path": rel_note_path,
            "abs_note_path": str(note_path),
            "obsidian_uri": build_obsidian_uri(vault_root, rel_note_path),
            "source_files": [],
            "used_ai": bool(existing_rec.get("used_ai")),
        }

    used_ai = False
    study_body = ""
    if use_ai:
        sys_p = (
            "You are ORBIT, a technical study-note generator for Obsidian.\n"
            "Write a short, practical revision cheat sheet (under 200 words) for a completed roadmap topic.\n"
            "Do NOT output YAML frontmatter or a top-level `# Title` heading.\n"
            "Use this Obsidian Markdown structure:\n"
            "## Study Summary\n"
            "- **Core idea:** <1-2 sentences>\n"
            "- **Key syntax & rules:** <2-3 concise bullets>\n"
            "- **Common mistakes:** <1-2 bullets>\n\n"
            "> [!question]- Quick Revision Check\n"
            "> 1. <short concept question>\n"
            "> 2. <short practical question>"
        )
        usr_p = f"Roadmap: {roadmap['name']}\nCompleted topic: {note_title}\nDescription: {topic.get('description') or ''}"
        fn = llm_fn or _default_llm_for_notes
        raw = fn(sys_p, usr_p)
        if raw and raw.strip():
            cleaned = re.sub(r"<think>.*?</think>", "", raw.strip(), flags=re.DOTALL | re.IGNORECASE).strip()
            if cleaned:
                study_body = cleaned
                used_ai = True

    if not study_body:
        desc = str(topic.get("description") or "").strip()
        study_body = (
            "## Study Summary\n"
            f"- **Topic:** {note_title} ({roadmap['name']})\n"
            + (f"- **Overview:** {desc}\n" if desc else "")
            + "- **Status:** Completed (add practice code files in your linked folder anytime to enrich this note).\n\n"
            "> [!question]- Quick Revision Check\n"
            f"> 1. Explain **{note_title}** in your own words in 2 sentences.\n"
            f"> 2. Write a small example demonstrating **{note_title}** from memory."
        )

    nav_lines = ["### Connected Topics", "- Index: [[_Roadmap Index]]"]
    prev_stem, next_stem = _topic_neighbors(roadmap, topic_id)
    if prev_stem:
        nav_lines.append(f"- Previous: [[{prev_stem}]]")
    if next_stem:
        nav_lines.append(f"- Next: [[{next_stem}]]")

    auto_body = f"{study_body.strip()}\n\n" + "\n".join(nav_lines)
    frontmatter = {
        "roadmap": roadmap["name"],
        "topic": note_title,
        "status": topic["status"],
        "files": 0,
        "tags": list(dict.fromkeys(["orbit", "learning", _slug_tag(roadmap["name"]), _slug_tag(note_title)])),
        "updated": _today_iso(),
    }
    existing_text = note_path.read_text(encoding="utf-8", errors="replace") if note_path.exists() else None
    merged = _merge_split_note(existing_text, title=note_title, frontmatter=frontmatter, auto_body=auto_body)
    note_path.write_text(merged, encoding="utf-8")
    _upsert_note_record(roadmap_id, topic_id, rel_note_path, source_hash, [], used_ai=used_ai)
    return {
        "status": "updated" if existing_text is not None else "created",
        "roadmap_id": roadmap_id,
        "topic_id": topic_id,
        "title": note_title,
        "rel_note_path": rel_note_path,
        "abs_note_path": str(note_path),
        "obsidian_uri": build_obsidian_uri(vault_root, rel_note_path),
        "source_files": [],
        "used_ai": used_ai,
    }


def sync_roadmap_to_obsidian(
    roadmap_id: int,
    *,
    only_rel_paths: set[str] | None = None,
    topic_id: int | None = None,
    force: bool = False,
    use_ai: bool = True,
    sync_code_first: bool = True,
    include_completed_without_code: bool = True,
    llm_fn: LLMGenerator | None = None,
) -> dict[str, Any]:
    """Generate/update Obsidian notes from a roadmap's linked practice code files."""
    _require_vault()
    roadmap = progress.get_roadmap(roadmap_id)
    if roadmap is None:
        raise ValueError("Roadmap not found.")

    if sync_code_first and code_rag.get_folder_link(roadmap_id) is not None:
        try:
            code_rag.sync_roadmap_folder(roadmap_id)
        except Exception as exc:
            LOGGER.debug("Pre-Obsidian folder sync warning: %s", exc)
        roadmap = progress.get_roadmap(roadmap_id) or roadmap

    index_res = sync_roadmap_index(roadmap_id)

    with schema.connect() as conn:
        all_files = {
            r["rel_path"]: dict(r)
            for r in conn.execute(
                "SELECT * FROM learning_code_files WHERE roadmap_id = ? AND file_state = 'practiced' "
                "ORDER BY modified_at DESC",
                (roadmap_id,),
            ).fetchall()
        }
        ev_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM topic_code_evidence WHERE roadmap_id = ?",
                (roadmap_id,),
            ).fetchall()
        ]

    topics_by_id = {int(t["id"]): t for t in (roadmap.get("topics") or [])}
    assigned_rels: set[str] = set()
    covered_topic_ids: set[int] = set()
    notes_written: list[dict[str, Any]] = []
    notes_unchanged: list[dict[str, Any]] = []

    # 1. Generate notes per evidence-matched topic
    for ev in ev_rows:
        t_id = int(ev["topic_id"])
        if topic_id is not None and t_id != topic_id:
            continue
        topic = topics_by_id.get(t_id)
        if topic is None:
            continue
        try:
            ev_files = json.loads(ev.get("evidence_files") or "[]")
        except Exception:
            ev_files = []
        matched_rows = [all_files[ef["rel_path"]] for ef in ev_files if ef.get("rel_path") in all_files]
        if not matched_rows:
            continue
        for r in matched_rows:
            assigned_rels.add(r["rel_path"])
        covered_topic_ids.add(t_id)

        if only_rel_paths is not None and not any(r["rel_path"] in only_rel_paths for r in matched_rows):
            continue

        res = _write_topic_note_from_files(
            roadmap,
            topic=topic,
            note_title=topic["name"],
            file_rows=matched_rows,
            force=force,
            use_ai=use_ai,
            llm_fn=llm_fn,
        )
        if res["status"] == "unchanged":
            notes_unchanged.append(res)
        else:
            notes_written.append(res)

    # 1b. Also generate notes for completed topics that don't have matched code files yet
    if include_completed_without_code and only_rel_paths is None:
        for t_id, topic in topics_by_id.items():
            if topic_id is not None and t_id != topic_id:
                continue
            if t_id in covered_topic_ids or topic.get("status") != "completed":
                continue
            res = _write_completed_topic_note_without_code(
                roadmap,
                topic,
                force=force,
                use_ai=use_ai,
                llm_fn=llm_fn,
            )
            if res["status"] == "unchanged":
                notes_unchanged.append(res)
            else:
                notes_written.append(res)

    # 2. Catch-all for practiced code files not matched to any specific topic yet
    if topic_id is None:
        unmatched_rows = [
            row
            for rel, row in all_files.items()
            if rel not in assigned_rels and row.get("language") != "markdown"
        ]
        if unmatched_rows and (
            only_rel_paths is None or any(r["rel_path"] in only_rel_paths for r in unmatched_rows)
        ):
            res = _write_topic_note_from_files(
                roadmap,
                topic=None,
                note_title="Practice Notes",
                file_rows=unmatched_rows,
                force=force,
                use_ai=use_ai,
                llm_fn=llm_fn,
            )
            if res["status"] == "unchanged":
                notes_unchanged.append(res)
            else:
                notes_written.append(res)

    return {
        "roadmap_id": roadmap_id,
        "roadmap_name": roadmap["name"],
        "index_note": index_res,
        "written": notes_written,
        "unchanged": notes_unchanged,
        "written_count": len(notes_written),
        "unchanged_count": len(notes_unchanged),
    }


def sync_all_roadmaps_to_obsidian(
    *,
    force: bool = False,
    use_ai: bool = True,
    llm_fn: LLMGenerator | None = None,
) -> dict[str, Any]:
    _require_vault()
    links = code_rag.list_folder_links()
    results = []
    total_written = 0
    for link in links:
        if not link.get("enabled", True):
            continue
        try:
            res = sync_roadmap_to_obsidian(
                int(link["roadmap_id"]),
                force=force,
                use_ai=use_ai,
                llm_fn=llm_fn,
            )
            results.append(res)
            total_written += res["written_count"]
        except Exception as exc:
            LOGGER.warning("Obsidian sync skipped for roadmap %s: %s", link.get("roadmap_id"), exc)
    return {
        "results": results,
        "total_written": total_written,
        "notes": list_obsidian_notes(),
    }


# ---------------------------------------------------------------------------
# Two-way Vault Read / Search / Append Personal Notes
# ---------------------------------------------------------------------------


def list_obsidian_notes(roadmap_id: int | None = None) -> list[dict[str, Any]]:
    cfg = get_obsidian_config()
    vault_path = cfg.get("vault_path") or ""
    with schema.connect() as conn:
        if roadmap_id is not None:
            rows = conn.execute(
                "SELECT r.*, rm.name AS roadmap_name, t.name AS topic_name "
                "FROM obsidian_note_records AS r "
                "JOIN roadmaps AS rm ON rm.id = r.roadmap_id "
                "LEFT JOIN topics AS t ON t.id = r.topic_id "
                "WHERE r.roadmap_id = ? "
                "ORDER BY r.updated_at DESC",
                (roadmap_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT r.*, rm.name AS roadmap_name, t.name AS topic_name "
                "FROM obsidian_note_records AS r "
                "JOIN roadmaps AS rm ON rm.id = r.roadmap_id "
                "LEFT JOIN topics AS t ON t.id = r.topic_id "
                "ORDER BY r.updated_at DESC"
            ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        try:
            item["source_files"] = json.loads(item.pop("source_files_json", "[]") or "[]")
        except Exception:
            item["source_files"] = []
        item["used_ai"] = bool(item.get("used_ai"))
        item["obsidian_uri"] = build_obsidian_uri(vault_path, item["rel_note_path"]) if vault_path else None
        items.append(item)
    return items


def append_user_note(
    title: str,
    content: str,
    *,
    roadmap_id: int | None = None,
    roadmap_name: str | None = None,
) -> dict[str, Any]:
    """Safely append a personal study note into ``## My Notes`` in Obsidian."""
    vault_root, subfolder = _require_vault()
    clean_title = str(title or "").strip()
    clean_content = str(content or "").strip()
    if not clean_title or not clean_content:
        raise ValueError("Both note title and content are required.")

    rm = None
    if roadmap_id is not None:
        rm = progress.get_roadmap(roadmap_id)
    elif roadmap_name:
        rm = progress.find_roadmap(roadmap_name)
    if rm is None:
        topic = progress.find_topic(clean_title)
        if topic is not None:
            rm = progress.get_roadmap(int(topic["roadmap_id"]))
            clean_title = topic["name"]

    if rm is not None:
        rm_folder = _sanitize_filename(rm["name"])
        note_path = _safe_vault_path(
            vault_root, subfolder, rm_folder, f"{_sanitize_filename(clean_title)}.md"
        )
    else:
        note_path = _safe_vault_path(vault_root, subfolder, f"{_sanitize_filename(clean_title)}.md")

    note_path.parent.mkdir(parents=True, exist_ok=True)
    rel_note_path = note_path.relative_to(vault_root.resolve()).as_posix()
    entry = f"- {clean_content}" if not clean_content.startswith(("-", "*", "#", ">")) else clean_content

    if not note_path.exists():
        fm = _render_frontmatter(
            {
                "roadmap": rm["name"] if rm else "General",
                "topic": clean_title,
                "tags": ["orbit", "learning", _slug_tag(clean_title)],
                "updated": _today_iso(),
            }
        )
        new_text = f"{fm}\n# {clean_title}\n\n{MY_NOTES_HEADER}\n{entry}\n"
        note_path.write_text(new_text, encoding="utf-8")
    else:
        existing = note_path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
        body_start = existing.find("\n---", 4)
        search_offset = (body_start + 4) if existing.startswith("---\n") and body_start != -1 else 0
        span = _find_auto_section_span(existing[search_offset:])
        auto_idx = (search_offset + span[0]) if span is not None else -1

        if MY_NOTES_HEADER in existing:
            idx = existing.index(MY_NOTES_HEADER) + len(MY_NOTES_HEADER)
            if auto_idx > idx:
                before = _strip_legacy_markers(existing[:auto_idx]).rstrip()
                after = _strip_legacy_markers(existing[auto_idx:]).lstrip("\n")
                updated = f"{before}\n{entry}\n\n{after}"
            else:
                updated = _strip_legacy_markers(existing).rstrip() + f"\n{entry}\n"
        elif auto_idx != -1:
            before = _strip_legacy_markers(existing[:auto_idx]).rstrip()
            after = _strip_legacy_markers(existing[auto_idx:]).lstrip("\n")
            updated = f"{before}\n\n{MY_NOTES_HEADER}\n{entry}\n\n{after}"
        else:
            updated = _strip_legacy_markers(existing).rstrip() + f"\n\n{MY_NOTES_HEADER}\n{entry}\n"
        note_path.write_text(updated, encoding="utf-8")

    return {
        "status": "appended",
        "title": clean_title,
        "roadmap_name": rm["name"] if rm else None,
        "rel_note_path": rel_note_path,
        "abs_note_path": str(note_path),
        "obsidian_uri": build_obsidian_uri(vault_root, rel_note_path),
    }


def _split_markdown_sections(text: str, rel_path: str) -> list[dict[str, Any]]:
    """Split a Markdown file by headings while extracting YAML tags and [[wikilinks]]."""
    clean = text.replace("\r\n", "\n")
    tags: list[str] = []
    body = clean
    if clean.startswith("---\n"):
        end_fm = clean.find("\n---", 4)
        if end_fm != -1:
            fm_text = clean[4:end_fm]
            body = clean[end_fm + 4 :].lstrip("\n")
            tag_match = re.search(r"tags\s*:\s*\[([^\]]+)\]", fm_text, re.IGNORECASE)
            if tag_match:
                tags.extend(t.strip().strip("\"'") for t in tag_match.group(1).split(",") if t.strip())

    tags.extend(re.findall(r"(?<!\w)#([A-Za-z0-9_/-]+)", body))
    wikilinks = re.findall(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]", body)

    sections: list[dict[str, Any]] = []
    current_heading = Path(rel_path).stem
    current_lines: list[str] = []
    for line in body.splitlines():
        if line.strip() in {AUTO_START_MARKER, AUTO_END_MARKER, MY_NOTES_PLACEHOLDER}:
            continue
        h_match = re.match(r"^(#{1,3})\s+(.+)$", line)
        if h_match:
            if current_lines:
                snippet = "\n".join(current_lines).strip()
                if snippet:
                    sections.append(
                        {
                            "rel_path": rel_path,
                            "heading": current_heading,
                            "content": snippet[:1200],
                            "tags": list(dict.fromkeys(tags)),
                            "wikilinks": list(dict.fromkeys(wikilinks)),
                        }
                    )
            current_heading = h_match.group(2).strip()
            current_lines = []
        else:
            current_lines.append(line)

    if current_lines:
        snippet = "\n".join(current_lines).strip()
        if snippet:
            sections.append(
                {
                    "rel_path": rel_path,
                    "heading": current_heading,
                    "content": snippet[:1200],
                    "tags": list(dict.fromkeys(tags)),
                    "wikilinks": list(dict.fromkeys(wikilinks)),
                }
            )
    return sections


def search_obsidian_notes(
    query: str,
    *,
    roadmap_id: int | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Search Obsidian ``.md`` notes by heading, tags, wikilinks, and keyword stems."""
    cfg = get_obsidian_config()
    if not cfg["configured"] or not cfg["vault_exists"] or not cfg["vault_path"]:
        return []

    vault_root = Path(cfg["vault_path"]).resolve()
    search_root = vault_root
    if roadmap_id is not None:
        rm = progress.get_roadmap(roadmap_id)
        if rm is not None:
            candidate = _safe_vault_path(
                vault_root,
                str(cfg["subfolder"] or DEFAULT_SUBFOLDER),
                _sanitize_filename(rm["name"]),
            )
            if candidate.exists() and candidate.is_dir():
                search_root = candidate

    raw_tokens = code_rag._slug_tokens(query)
    if not raw_tokens:
        return []
    query_stems = {code_rag._stem_token(t) for t in raw_tokens if len(t) >= 2}
    expanded_stems = set(query_stems)
    for group in code_rag._RAG_CONCEPT_EXPANSIONS:
        if query_stems & group:
            expanded_stems.update(group)

    scored: list[tuple[float, dict[str, Any]]] = []
    for dirpath, dirnames, filenames in os.walk(search_root):
        dirnames[:] = [d for d in dirnames if d not in OBSIDIAN_IGNORED_DIRS and not d.startswith(".")]
        for fname in filenames:
            if not fname.lower().endswith(".md"):
                continue
            fpath = Path(dirpath) / fname
            try:
                if fpath.stat().st_size > MAX_NOTE_READ_BYTES:
                    continue
                text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            rel_path = fpath.relative_to(vault_root).as_posix()
            for sec in _split_markdown_sections(text, rel_path):
                title_tokens = {
                    code_rag._stem_token(t) for t in code_rag._slug_tokens(f"{rel_path} {sec['heading']}")
                }
                tag_tokens = {code_rag._stem_token(t) for t in code_rag._slug_tokens(" ".join(sec["tags"]))}
                body_tokens = {code_rag._stem_token(t) for t in code_rag._slug_tokens(sec["content"])}

                exact_title = len(query_stems & title_tokens)
                exact_tags = len(query_stems & tag_tokens)
                exact_body = len(query_stems & body_tokens)
                expanded_hit = len((expanded_stems - query_stems) & (title_tokens | body_tokens))

                score = exact_title * 3.0 + exact_tags * 2.5 + exact_body * 1.4 + expanded_hit * 0.5
                if score <= 0:
                    continue
                sec["score"] = round(score, 2)
                sec["obsidian_uri"] = build_obsidian_uri(vault_root, rel_path)
                scored.append((score, sec))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]
