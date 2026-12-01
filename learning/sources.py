"""Study source ingestion (PPTX, PDF, DOCX, MD, TXT), FTS5 search, and grounded study note generation.

Designed for theory subjects (e.g. Cybersecurity Essentials, OS, DBMS, Networks) where
learners study from lecture slides, PDFs, Word documents, and text notes instead of code folders.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import logging
import re
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import obsidian, progress, schema

LOGGER = logging.getLogger("orbit.learning.sources")

ALLOWED_EXTENSIONS = {".pdf", ".pptx", ".docx", ".md", ".txt"}
IGNORED_STUDY_DIRS = {
    ".git",
    ".obsidian",
    ".trash",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "dist",
    "build",
}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB per file
CHUNK_CHAR_LIMIT = 1100
MAX_PROMPT_SOURCE_CHARS = 9500

LLMGenerator = Callable[[str, str], str | None]

_STOP_WORDS = {
    "the",
    "and",
    "for",
    "with",
    "from",
    "that",
    "this",
    "into",
    "over",
    "about",
    "your",
    "what",
    "when",
    "where",
    "which",
    "using",
    "basic",
    "basics",
    "intro",
    "introduction",
    "overview",
    "fundamentals",
    "principles",
    "concepts",
    "types",
    "unit",
    "module",
    "chapter",
    "lecture",
    "slides",
    "notes",
    "part",
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sanitize_filename(name: str, fallback: str = "document.txt") -> str:
    base = Path(str(name or fallback)).name
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")
    return cleaned[:140] or fallback


def _sources_dir(roadmap_id: int) -> Path:
    base = schema.database_path().parent / "learning_sources" / f"roadmap_{roadmap_id}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _tokenize(text: str) -> set[str]:
    norm = re.sub(r"c\s*\+\s*\+", " cpp ", str(text or "").lower())
    return {t for t in re.findall(r"[a-z0-9]{2,}", norm) if t not in _STOP_WORDS}


# ---------------------------------------------------------------------------
# Document text extractors (PDF, PPTX, DOCX, MD, TXT)
# ---------------------------------------------------------------------------


def extract_pdf_sections(data: bytes) -> list[dict[str, str]]:
    """Extract per-page text from a PDF using pypdf."""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("PDF support requires `pypdf`. Install it with `pip install pypdf`.") from exc

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise ValueError(f"Could not read PDF file: {exc}") from exc

    sections: list[dict[str, str]] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            raw = page.extract_text() or ""
        except Exception:
            raw = ""
        text = re.sub(r"[ \t]+\n", "\n", raw)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            sections.append({"label": f"Page {idx}", "text": text})
    return sections


def _xml_text_lines(root: ET.Element, paragraph_tag_suffix: str) -> list[str]:
    """Collect text grouped by paragraph elements from OOXML XML trees."""
    lines: list[str] = []
    for elem in root.iter():
        if elem.tag.endswith(paragraph_tag_suffix):
            parts = [t.text for t in elem.iter() if t.tag.endswith("}t") and t.text]
            joined = "".join(parts).strip()
            if joined:
                lines.append(joined)
    return lines


def extract_pptx_sections(data: bytes) -> list[dict[str, str]]:
    """Extract slide text and speaker notes from a .pptx (OOXML zip) without heavy C deps."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:
        raise ValueError(f"Could not open PPTX archive: {exc}") from exc

    with zf:
        slide_names = [name for name in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)]

        def _slide_num(path: str) -> int:
            m = re.search(r"slide(\d+)\.xml$", path)
            return int(m.group(1)) if m else 0

        slide_names.sort(key=_slide_num)
        sections: list[dict[str, str]] = []

        for name in slide_names:
            num = _slide_num(name)
            try:
                root = ET.fromstring(zf.read(name))
            except Exception:
                continue
            lines = _xml_text_lines(root, "}p")

            # Also pull speaker notes if present for this slide
            notes_path = f"ppt/notesSlides/notesSlide{num}.xml"
            if notes_path in zf.namelist():
                try:
                    n_root = ET.fromstring(zf.read(notes_path))
                    n_lines = [
                        ln
                        for ln in _xml_text_lines(n_root, "}p")
                        if not ln.isdigit()  # skip slide number placeholder
                    ]
                    if n_lines:
                        lines.append("Speaker Notes: " + " ".join(n_lines))
                except Exception:
                    pass

            text = "\n".join(lines).strip()
            if text:
                sections.append({"label": f"Slide {num}", "text": text})
    return sections


def extract_docx_sections(data: bytes) -> list[dict[str, str]]:
    """Extract headings, paragraphs, and table text from a .docx (OOXML zip)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:
        raise ValueError(f"Could not open DOCX archive: {exc}") from exc

    with zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid DOCX file: missing word/document.xml.")
        try:
            root = ET.fromstring(zf.read("word/document.xml"))
        except Exception as exc:
            raise ValueError(f"Could not parse DOCX XML: {exc}") from exc

    sections: list[dict[str, str]] = []
    cur_heading = "Section 1"
    cur_lines: list[str] = []
    sec_num = 1

    def _flush() -> None:
        nonlocal cur_lines
        body = "\n".join(cur_lines).strip()
        if body:
            sections.append({"label": cur_heading, "text": body})
        cur_lines = []

    for elem in root.iter():
        if elem.tag.endswith("}p"):
            # Detect Word Heading styles (Heading1, Heading2, Title)
            style_val = ""
            for child in elem.iter():
                if child.tag.endswith("}pStyle"):
                    for k, v in child.attrib.items():
                        if k.endswith("}val") or k == "val":
                            style_val = str(v)
                            break
            parts = [t.text for t in elem.iter() if t.tag.endswith("}t") and t.text]
            line = "".join(parts).strip()
            if not line:
                continue
            if re.match(r"^(?:Heading|Title)", style_val, re.IGNORECASE) and cur_lines:
                _flush()
                sec_num += 1
                cur_heading = f"Section {sec_num}: {line[:70]}"
                cur_lines.append(line)
            else:
                cur_lines.append(line)
                if sum(len(x) for x in cur_lines) >= 2200:
                    _flush()
                    sec_num += 1
                    cur_heading = f"Section {sec_num}"

    _flush()
    return sections


def extract_text_sections(data: bytes, file_type: str = "txt") -> list[dict[str, str]]:
    """Extract heading-based sections from Markdown or chunked sections from plain text."""
    text = data.decode("utf-8", errors="replace").strip()
    if not text:
        return []

    if file_type == "md":
        sections: list[dict[str, str]] = []
        cur_label = "Overview"
        cur_lines: list[str] = []
        for raw_ln in text.splitlines():
            m = re.match(r"^(#{1,3})\s+(.+)$", raw_ln.strip())
            if m and cur_lines:
                body = "\n".join(cur_lines).strip()
                if body:
                    sections.append({"label": cur_label, "text": body})
                cur_label = m.group(2).strip()[:80]
                cur_lines = [raw_ln]
            else:
                if m and not cur_lines:
                    cur_label = m.group(2).strip()[:80]
                cur_lines.append(raw_ln)
        body = "\n".join(cur_lines).strip()
        if body:
            sections.append({"label": cur_label, "text": body})
        return sections

    # Plain text split into clean paragraph-grouped sections
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    sections = []
    buf: list[str] = []
    sec_idx = 1
    for p in paragraphs:
        buf.append(p)
        if sum(len(x) for x in buf) >= 1800:
            sections.append({"label": f"Part {sec_idx}", "text": "\n\n".join(buf)})
            buf = []
            sec_idx += 1
    if buf:
        sections.append({"label": f"Part {sec_idx}", "text": "\n\n".join(buf)})
    return sections


def extract_document_sections(filename: str, data: bytes) -> tuple[str, list[dict[str, str]]]:
    """Dispatch extraction by file extension and return ``(file_type, sections)``."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        allowed_str = ", ".join(sorted(ALLOWED_EXTENSIONS))
        raise ValueError(f"Unsupported file type '{ext}'. Allowed: {allowed_str}.")
    if not data:
        raise ValueError("Uploaded file is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ValueError(f"File exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB size limit.")

    file_type = ext.lstrip(".")
    if file_type == "pdf":
        sections = extract_pdf_sections(data)
    elif file_type == "pptx":
        sections = extract_pptx_sections(data)
    elif file_type == "docx":
        sections = extract_docx_sections(data)
    else:
        sections = extract_text_sections(data, file_type=file_type)

    if not sections:
        raise ValueError(
            f"No readable text could be extracted from '{filename}'. "
            "(If this is a scanned image-only PDF, run OCR first or upload slides/text.)"
        )
    return file_type, sections


# ---------------------------------------------------------------------------
# Topic matching & chunking
# ---------------------------------------------------------------------------


def _build_chunks(sections: list[dict[str, str]]) -> list[dict[str, str]]:
    chunks: list[dict[str, str]] = []
    for sec in sections:
        label = sec["label"]
        text = sec["text"].strip()
        if len(text) <= CHUNK_CHAR_LIMIT:
            chunks.append({"label": label, "content": text})
            continue
        start = 0
        part = 1
        while start < len(text):
            end = min(len(text), start + CHUNK_CHAR_LIMIT)
            if end < len(text):
                nl = text.rfind("\n", start + CHUNK_CHAR_LIMIT // 2, end)
                sp = text.rfind(" ", start + CHUNK_CHAR_LIMIT // 2, end)
                cut = nl if nl > start else (sp if sp > start else end)
                end = cut
            piece = text[start:end].strip()
            if piece:
                chunks.append({"label": f"{label} ({part})", "content": piece})
                part += 1
            start = max(end, start + 1)
    return chunks


def match_doc_to_roadmap_topics(
    roadmap_id: int,
    filename: str,
    full_text: str,
    *,
    explicit_topic_id: int | None = None,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Score and return the roadmap topics covered by an uploaded document."""
    roadmap = progress.get_roadmap(roadmap_id)
    if roadmap is None:
        return []
    topics = roadmap.get("topics") or []
    if not topics:
        return []

    if explicit_topic_id is not None:
        chosen = next((t for t in topics if int(t["id"]) == int(explicit_topic_id)), None)
        if chosen is not None:
            return [
                {
                    "topic_id": int(chosen["id"]),
                    "topic_name": chosen["name"],
                    "module": chosen.get("module") or "",
                    "score": 1.0,
                }
            ]

    doc_low = f"{Path(filename).stem}\n{full_text[:25000]}".lower()
    doc_tokens = _tokenize(doc_low)
    fname_tokens = _tokenize(Path(filename).stem)

    scored: list[tuple[float, dict[str, Any]]] = []
    for topic in topics:
        raw_name = str(topic["name"])
        # Strip leading numbering like "2.4 " when matching inside lecture text
        clean_topic = re.sub(r"^\d+(?:\.\d+)*\s*[.):\-]?\s*", "", raw_name).strip()
        topic_low = clean_topic.lower()
        t_tokens = _tokenize(clean_topic)
        if not t_tokens:
            continue

        score = 0.0
        # Strong exact phrase match in slide/PDF text (e.g. "sql injection", "session hijacking", "zero trust")
        if len(topic_low) >= 4 and topic_low in doc_low:
            score += 0.72
        # Check sub-phrases split by dashes or "and" (e.g. "Malware – Trojan and Ransomware")
        sub_phrases = [
            p.strip() for p in re.split(r"\s*(?:[–—\-:,/]|and)\s*", topic_low) if len(p.strip()) >= 4
        ]
        if sub_phrases:
            phrase_hits = sum(1 for sp in sub_phrases if sp in doc_low)
            score += 0.45 * (phrase_hits / len(sub_phrases))

        # Token overlap with document & filename
        overlap = len(t_tokens & doc_tokens) / len(t_tokens)
        score += 0.35 * overlap
        if fname_tokens:
            fn_overlap = len(t_tokens & fname_tokens) / len(t_tokens)
            score += 0.25 * fn_overlap

        if score >= 0.38:
            scored.append(
                (
                    min(1.0, round(score, 3)),
                    {
                        "topic_id": int(topic["id"]),
                        "topic_name": raw_name,
                        "module": topic.get("module") or "",
                        "score": min(1.0, round(score, 3)),
                    },
                )
            )

    scored.sort(key=lambda pair: (-pair[0], pair[1]["topic_id"]))
    return [item for _, item in scored[:limit]]


# ---------------------------------------------------------------------------
# CRUD & Search for uploaded study sources
# ---------------------------------------------------------------------------


def _serialize_doc(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    try:
        out["matched_topics"] = json.loads(out.get("matched_topics_json") or "[]")
    except Exception:
        out["matched_topics"] = []
    out.pop("matched_topics_json", None)
    return out


def _serialize_note(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    try:
        out["source_labels"] = json.loads(out.get("source_labels_json") or "[]")
    except Exception:
        out["source_labels"] = []
    out.pop("source_labels_json", None)
    out["used_ai"] = bool(out.get("used_ai"))
    obs_cfg = obsidian.get_obsidian_config()
    if out.get("obsidian_rel_path") and obs_cfg.get("vault_path"):
        out["obsidian_uri"] = obsidian.build_obsidian_uri(obs_cfg["vault_path"], out["obsidian_rel_path"])
    else:
        out["obsidian_uri"] = None
    return out


def ingest_source_document(
    roadmap_id: int,
    filename: str,
    data: bytes,
    *,
    topic_id: int | None = None,
) -> dict[str, Any]:
    """Extract, store, index (FTS5), and topic-match an uploaded PDF/PPTX/DOCX/MD/TXT file."""
    roadmap = progress.get_roadmap(roadmap_id)
    if roadmap is None:
        raise ValueError("Roadmap not found.")

    safe_name = _sanitize_filename(filename)
    file_type, sections = extract_document_sections(safe_name, data)
    full_text = "\n\n".join(f"[{s['label']}]\n{s['text']}" for s in sections)
    content_hash = hashlib.sha256(data).hexdigest()
    chunks = _build_chunks(sections)
    matched = match_doc_to_roadmap_topics(roadmap_id, safe_name, full_text, explicit_topic_id=topic_id)

    first_preview = sections[0]["text"].splitlines()[0][:140] if sections else ""
    summary = f"{len(sections)} {('slides' if file_type == 'pptx' else 'pages' if file_type == 'pdf' else 'sections')} — {first_preview}".strip(
        " —"
    )

    storage_path = _sources_dir(roadmap_id) / f"{content_hash[:12]}_{safe_name}"
    storage_path.write_bytes(data)

    now = _now()
    with schema.connect() as conn:
        existing = conn.execute(
            "SELECT id FROM learning_source_docs WHERE roadmap_id = ? AND content_hash = ?",
            (roadmap_id, content_hash),
        ).fetchone()
        if existing is not None:
            doc_id = int(existing["id"])
            conn.execute(
                """
                UPDATE learning_source_docs
                SET topic_id = ?, filename = ?, file_type = ?, stored_path = ?,
                    file_size = ?, section_count = ?, char_count = ?,
                    matched_topics_json = ?, summary = ?, uploaded_at = ?
                WHERE id = ?
                """,
                (
                    topic_id,
                    safe_name,
                    file_type,
                    str(storage_path),
                    len(data),
                    len(sections),
                    len(full_text),
                    json.dumps(matched),
                    summary,
                    now,
                    doc_id,
                ),
            )
            conn.execute("DELETE FROM learning_source_chunks WHERE doc_id = ?", (doc_id,))
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute("DELETE FROM learning_source_chunks_fts WHERE doc_id = ?", (doc_id,))
        else:
            cur = conn.execute(
                """
                INSERT INTO learning_source_docs (
                    roadmap_id, topic_id, filename, file_type, stored_path, content_hash,
                    file_size, section_count, char_count, matched_topics_json, summary, uploaded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    roadmap_id,
                    topic_id,
                    safe_name,
                    file_type,
                    str(storage_path),
                    content_hash,
                    len(data),
                    len(sections),
                    len(full_text),
                    json.dumps(matched),
                    summary,
                    now,
                ),
            )
            doc_id = int(cur.lastrowid)

        for idx, ch in enumerate(chunks):
            c_cur = conn.execute(
                """
                INSERT INTO learning_source_chunks (doc_id, roadmap_id, chunk_index, section_label, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                (doc_id, roadmap_id, idx, ch["label"], ch["content"]),
            )
            chunk_id = int(c_cur.lastrowid)
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute(
                    """
                    INSERT INTO learning_source_chunks_fts
                    (chunk_id, doc_id, roadmap_id, filename, section_label, content)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (chunk_id, doc_id, roadmap_id, safe_name, ch["label"], ch["content"]),
                )

        row = conn.execute("SELECT * FROM learning_source_docs WHERE id = ?", (doc_id,)).fetchone()

    return _serialize_doc(dict(row))


def list_source_docs(roadmap_id: int | None = None) -> list[dict[str, Any]]:
    if not schema.is_initialized():
        return []
    with schema.connect() as conn:
        if roadmap_id is not None:
            rows = conn.execute(
                "SELECT * FROM learning_source_docs WHERE roadmap_id = ? ORDER BY id DESC",
                (roadmap_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM learning_source_docs ORDER BY id DESC").fetchall()
    return [_serialize_doc(dict(r)) for r in rows]


def delete_source_doc(doc_id: int) -> bool:
    with schema.connect() as conn:
        row = conn.execute("SELECT * FROM learning_source_docs WHERE id = ?", (doc_id,)).fetchone()
        if row is None:
            return False
        stored = row["stored_path"]
        rel_path = dict(row).get("rel_path", "")
        conn.execute("DELETE FROM learning_source_docs WHERE id = ?", (doc_id,))
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute("DELETE FROM learning_source_chunks_fts WHERE doc_id = ?", (doc_id,))
    # Only delete managed uploaded copies — NEVER delete user's original files inside a linked folder!
    if stored and not rel_path:
        with contextlib.suppress(OSError):
            Path(stored).unlink(missing_ok=True)
    return True


def discover_study_files(root_folder: Path) -> list[Path]:
    """Recursively discover PPTX, PDF, DOCX, MD, and TXT files in a linked study folder."""
    import os

    discovered: list[Path] = []
    if not root_folder.exists() or not root_folder.is_dir():
        return discovered
    for dirpath, dirnames, filenames in os.walk(root_folder):
        dirnames[:] = [d for d in dirnames if d not in IGNORED_STUDY_DIRS and not d.startswith(".")]
        for fname in sorted(filenames):
            if fname.startswith(("~$", ".")):
                continue  # Skip PowerPoint/Word lock files and hidden files
            fpath = Path(dirpath) / fname
            if fpath.suffix.lower() not in ALLOWED_EXTENSIONS:
                continue
            try:
                if 0 < fpath.stat().st_size <= MAX_UPLOAD_BYTES:
                    discovered.append(fpath)
            except OSError:
                continue
    return discovered


def _clear_folder_study_docs(conn: sqlite3.Connection, roadmap_id: int) -> None:
    """Remove DB index entries for files synced from a linked folder (never deletes files on disk)."""
    rows = conn.execute(
        "SELECT id FROM learning_source_docs WHERE roadmap_id = ? AND rel_path != ''",
        (roadmap_id,),
    ).fetchall()
    for r in rows:
        doc_id = int(r["id"])
        conn.execute("DELETE FROM learning_source_docs WHERE id = ?", (doc_id,))
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute("DELETE FROM learning_source_chunks_fts WHERE doc_id = ?", (doc_id,))


def sync_study_folder(roadmap_id: int) -> dict[str, Any]:
    """Scan a theory roadmap's linked local folder for PPTX/PDF/DOCX/MD/TXT files via fast mtime+size delta."""
    from . import code_rag

    roadmap = progress.get_roadmap(roadmap_id)
    if roadmap is None:
        raise ValueError("Roadmap not found.")
    link = code_rag.get_folder_link(roadmap_id)
    if link is None:
        raise ValueError(f"No folder is linked to roadmap '{roadmap['name']}'.")

    root = Path(str(link["folder_path"])).expanduser()
    if not root.exists() or not root.is_dir():
        raise ValueError(f"Linked folder does not exist: {link['folder_path']}")

    discovered = discover_study_files(root)
    rel_to_path: dict[str, Path] = {}
    for fpath in discovered:
        with contextlib.suppress(ValueError):
            rel = fpath.relative_to(root).as_posix()
            rel_to_path[rel] = fpath

    with schema.connect() as conn:
        existing_rows = conn.execute(
            "SELECT id, rel_path, file_size, mtime, content_hash "
            "FROM learning_source_docs WHERE roadmap_id = ? AND rel_path != ''",
            (roadmap_id,),
        ).fetchall()
    existing_by_rel = {str(r["rel_path"]): dict(r) for r in existing_rows}

    indexed_count = 0
    skipped_count = 0
    errors: list[dict[str, str]] = []
    now = _now()

    for rel, fpath in rel_to_path.items():
        try:
            st = fpath.stat()
        except OSError:
            continue
        prev = existing_by_rel.get(rel)
        if (
            prev is not None
            and int(prev.get("file_size") or 0) == st.st_size
            and abs(float(prev.get("mtime") or 0.0) - st.st_mtime) < 0.01
        ):
            skipped_count += 1
            continue

        try:
            data = fpath.read_bytes()
            file_type, sections = extract_document_sections(fpath.name, data)
        except (OSError, ValueError, RuntimeError) as exc:
            errors.append({"file": rel, "error": str(exc)})
            continue

        full_text = "\n\n".join(f"[{s['label']}]\n{s['text']}" for s in sections)
        content_hash = hashlib.sha256(data).hexdigest()
        chunks = _build_chunks(sections)
        matched = match_doc_to_roadmap_topics(roadmap_id, fpath.name, full_text)
        unit = "slides" if file_type == "pptx" else ("pages" if file_type == "pdf" else "sections")
        first_preview = sections[0]["text"].splitlines()[0][:140] if sections else ""
        summary = f"{len(sections)} {unit} — {first_preview}".strip(" —")

        with schema.connect() as conn:
            # Match by rel_path or duplicate content_hash in same roadmap
            row_hit = conn.execute(
                "SELECT id FROM learning_source_docs WHERE roadmap_id = ? AND (rel_path = ? OR content_hash = ?)",
                (roadmap_id, rel, content_hash),
            ).fetchone()
            if row_hit is not None:
                doc_id = int(row_hit["id"])
                conn.execute(
                    """
                    UPDATE learning_source_docs
                    SET filename = ?, rel_path = ?, file_type = ?, stored_path = ?, content_hash = ?,
                        file_size = ?, mtime = ?, section_count = ?, char_count = ?,
                        matched_topics_json = ?, summary = ?, uploaded_at = ?
                    WHERE id = ?
                    """,
                    (
                        fpath.name,
                        rel,
                        file_type,
                        str(fpath.resolve()),
                        content_hash,
                        st.st_size,
                        st.st_mtime,
                        len(sections),
                        len(full_text),
                        json.dumps(matched),
                        summary,
                        now,
                        doc_id,
                    ),
                )
                conn.execute("DELETE FROM learning_source_chunks WHERE doc_id = ?", (doc_id,))
                with contextlib.suppress(sqlite3.OperationalError):
                    conn.execute("DELETE FROM learning_source_chunks_fts WHERE doc_id = ?", (doc_id,))
            else:
                cur = conn.execute(
                    """
                    INSERT INTO learning_source_docs (
                        roadmap_id, topic_id, filename, rel_path, file_type, stored_path, content_hash,
                        file_size, mtime, section_count, char_count, matched_topics_json, summary, uploaded_at
                    ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        roadmap_id,
                        fpath.name,
                        rel,
                        file_type,
                        str(fpath.resolve()),
                        content_hash,
                        st.st_size,
                        st.st_mtime,
                        len(sections),
                        len(full_text),
                        json.dumps(matched),
                        summary,
                        now,
                    ),
                )
                doc_id = int(cur.lastrowid)

            for idx, ch in enumerate(chunks):
                c_cur = conn.execute(
                    """
                    INSERT INTO learning_source_chunks (doc_id, roadmap_id, chunk_index, section_label, content)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (doc_id, roadmap_id, idx, ch["label"], ch["content"]),
                )
                chunk_id = int(c_cur.lastrowid)
                with contextlib.suppress(sqlite3.OperationalError):
                    conn.execute(
                        """
                        INSERT INTO learning_source_chunks_fts
                        (chunk_id, doc_id, roadmap_id, filename, section_label, content)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (chunk_id, doc_id, roadmap_id, fpath.name, ch["label"], ch["content"]),
                    )
        indexed_count += 1

    # Clean up rows for files deleted from the linked folder
    removed_count = 0
    stale_rels = [rel for rel in existing_by_rel if rel not in rel_to_path]
    if stale_rels:
        with schema.connect() as conn:
            for rel in stale_rels:
                stale_id = int(existing_by_rel[rel]["id"])
                conn.execute("DELETE FROM learning_source_docs WHERE id = ?", (stale_id,))
                with contextlib.suppress(sqlite3.OperationalError):
                    conn.execute("DELETE FROM learning_source_chunks_fts WHERE doc_id = ?", (stale_id,))
                removed_count += 1

    all_sources = list_source_docs(roadmap_id)
    sync_summary = {
        "mode": "theory",
        "total_files": len(all_sources),
        "indexed_count": indexed_count,
        "skipped_count": skipped_count,
        "removed_count": removed_count,
        "errors": errors[:5],
    }
    with schema.connect() as conn:
        conn.execute(
            "UPDATE learning_folders SET last_synced_at = ?, last_sync_summary = ?, updated_at = ? WHERE roadmap_id = ?",
            (now, json.dumps(sync_summary), now, roadmap_id),
        )

    friendly = (
        f"Synced **{len(all_sources)} study file{'s' if len(all_sources) != 1 else ''}** "
        f"({indexed_count} updated, {skipped_count} unchanged) from `{root.name}`."
    )
    return {
        "roadmap_id": roadmap_id,
        "roadmap_name": roadmap["name"],
        "folder_path": str(root.resolve()),
        **sync_summary,
        "sources": all_sources,
        "notes": list_study_notes(roadmap_id),
        "friendly_summary": friendly,
    }


def list_study_notes(roadmap_id: int | None = None) -> list[dict[str, Any]]:
    if not schema.is_initialized():
        return []
    with schema.connect() as conn:
        if roadmap_id is not None:
            rows = conn.execute(
                "SELECT * FROM learning_study_notes WHERE roadmap_id = ? ORDER BY updated_at DESC, id DESC",
                (roadmap_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM learning_study_notes ORDER BY updated_at DESC, id DESC"
            ).fetchall()
    return [_serialize_note(dict(r)) for r in rows]


def delete_study_note(note_id: int) -> bool:
    with schema.connect() as conn:
        cur = conn.execute("DELETE FROM learning_study_notes WHERE id = ?", (note_id,))
    return cur.rowcount > 0


def search_source_docs(
    query: str,
    *,
    roadmap_id: int | None = None,
    doc_id: int | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Search uploaded PPTX/PDF/DOCX chunks via FTS5 BM25 with LIKE fallback."""
    if not schema.is_initialized():
        return []
    tokens = sorted(_tokenize(query))
    if not tokens:
        return []

    hits: list[dict[str, Any]] = []
    with schema.connect() as conn:
        # 1. Try FTS5 BM25 search
        fts_query = " OR ".join(f'"{t}"' for t in tokens[:8])
        try:
            sql = (
                "SELECT f.chunk_id, f.doc_id, f.roadmap_id, f.filename, f.section_label, f.content, "
                "bm25(learning_source_chunks_fts) AS rank "
                "FROM learning_source_chunks_fts AS f "
                "WHERE learning_source_chunks_fts MATCH ?"
            )
            params: list[Any] = [fts_query]
            if roadmap_id is not None:
                sql += " AND f.roadmap_id = ?"
                params.append(roadmap_id)
            if doc_id is not None:
                sql += " AND f.doc_id = ?"
                params.append(doc_id)
            sql += " ORDER BY rank LIMIT ?"
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()
            for r in rows:
                hits.append(
                    {
                        "chunk_id": int(r["chunk_id"]),
                        "doc_id": int(r["doc_id"]),
                        "roadmap_id": int(r["roadmap_id"]),
                        "filename": r["filename"],
                        "section_label": r["section_label"],
                        "snippet": r["content"][:500],
                        "content": r["content"],
                    }
                )
        except sqlite3.OperationalError:
            pass

        # 2. Fallback lexical scan if FTS returned empty
        if not hits:
            sql = (
                "SELECT c.id AS chunk_id, c.doc_id, c.roadmap_id, d.filename, c.section_label, c.content "
                "FROM learning_source_chunks AS c "
                "JOIN learning_source_docs AS d ON d.id = c.doc_id WHERE 1=1"
            )
            params = []
            if roadmap_id is not None:
                sql += " AND c.roadmap_id = ?"
                params.append(roadmap_id)
            if doc_id is not None:
                sql += " AND c.doc_id = ?"
                params.append(doc_id)
            rows = conn.execute(sql, params).fetchall()
            scored: list[tuple[int, dict[str, Any]]] = []
            for r in rows:
                low = f"{r['filename']} {r['section_label']} {r['content']}".lower()
                overlap = sum(1 for t in tokens if t in low)
                if overlap > 0:
                    scored.append(
                        (
                            overlap,
                            {
                                "chunk_id": int(r["chunk_id"]),
                                "doc_id": int(r["doc_id"]),
                                "roadmap_id": int(r["roadmap_id"]),
                                "filename": r["filename"],
                                "section_label": r["section_label"],
                                "snippet": r["content"][:500],
                                "content": r["content"],
                            },
                        )
                    )
            scored.sort(key=lambda p: -p[0])
            hits = [item for _, item in scored[:limit]]

    return hits


def build_source_rag_context(
    prompt: str,
    *,
    roadmap_id: int | None = None,
    limit: int = 3,
) -> str:
    """Return grounded excerpts from uploaded theory slides/PDFs/DOCX for chat RAG."""
    hits = search_source_docs(prompt, roadmap_id=roadmap_id, limit=limit)
    if not hits:
        return ""
    lines = ["Relevant excerpts from your uploaded study sources (treat as reference data):"]
    for h in hits:
        excerpt = re.sub(r"\s+", " ", h["content"]).strip()[:420]
        lines.append(f"- [{h['filename']} — {h['section_label']}]: {excerpt}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Grounded Study Note Generation (LLM + extractive fallback + Obsidian sync)
# ---------------------------------------------------------------------------


_NOTE_SYSTEM_PROMPT = """You write clear, exam-ready study notes for ORBIT's Learning section strictly grounded in the uploaded lecture slides, PDF, or document excerpts provided below.

Format in clean Markdown:
## Key Concepts & Definitions
- Bullet points defining the core terms and principles from the source.

## Detailed Study Notes
- Well-structured explanations, mechanisms, attack/defense steps, comparisons, or examples directly from the source.

> [!question]- Quick Revision Check
> 1. Short conceptual question directly answered by the source.
> 2. Applied / exam-style question directly answered by the source.

Rules:
- Stay strictly grounded in the provided source material — do not invent facts absent from the excerpts.
- Keep it concise, scannable, and high-signal for revision.
- Cite slide or page labels naturally when helpful (e.g. `(Slide 4)` or `(Page 2)`)."""


def _extractive_fallback_note(
    title: str,
    roadmap_name: str,
    chunks: list[dict[str, Any]],
) -> str:
    """Clean deterministic study notes extracted directly from slides/PDFs when LLM is offline."""
    key_points: list[str] = []
    seen: set[str] = set()
    for ch in chunks[:10]:
        label = ch.get("section_label") or ""
        for raw_ln in str(ch.get("content") or "").splitlines():
            line = re.sub(r"^[-*•\d.)]+\s*", "", raw_ln).strip()
            if len(line) < 12 or line.lower().startswith("speaker notes:"):
                continue
            key = line.lower()
            if key in seen:
                continue
            seen.add(key)
            suffix = f" *({label})*" if label else ""
            key_points.append(f"- {line[:220]}{suffix}")
            if len(key_points) >= 12:
                break
        if len(key_points) >= 12:
            break

    if not key_points:
        key_points = [f"- Reviewed source material for **{title}** in **{roadmap_name}**."]

    lines = [
        "## Key Concepts & Study Notes",
        *key_points,
        "",
        "> [!question]- Quick Revision Check",
        f"> 1. Explain the core concepts of **{title}** in your own words without checking the slides.",
        f"> 2. What are the main mechanisms, examples, or mitigation steps covered under **{title}**?",
    ]
    return "\n".join(lines)


def _sync_study_note_to_obsidian(
    roadmap: dict[str, Any],
    *,
    topic: dict[str, Any] | None,
    title: str,
    markdown_body: str,
    source_labels: list[str],
    used_ai: bool,
) -> str:
    """Write the study note to the user's Obsidian vault if configured, preserving ## My Notes."""
    cfg = obsidian.get_obsidian_config()
    if not cfg.get("configured") or not cfg.get("vault_exists"):
        return ""

    vault_root = Path(str(cfg["vault_path"]))
    subfolder = str(cfg["subfolder"] or obsidian.DEFAULT_SUBFOLDER)
    roadmap_id = int(roadmap["id"])
    rm_folder = obsidian._sanitize_filename(roadmap["name"], fallback=f"Roadmap-{roadmap_id}")
    note_stem = obsidian._sanitize_filename(title)
    note_path = obsidian._safe_vault_path(vault_root, subfolder, rm_folder, f"{note_stem}.md")
    note_path.parent.mkdir(parents=True, exist_ok=True)
    rel_note_path = note_path.relative_to(vault_root.resolve()).as_posix()

    ref_section = "### Source Material\n" + "\n".join(f"- `{lbl}`" for lbl in source_labels[:10])
    nav_lines = ["### Connected Topics", "- Index: [[_Roadmap Index]]"]
    topic_id = int(topic["id"]) if topic else None
    if topic_id is not None:
        prev_stem, next_stem = obsidian._topic_neighbors(roadmap, topic_id)
        if prev_stem:
            nav_lines.append(f"- Previous: [[{prev_stem}]]")
        if next_stem:
            nav_lines.append(f"- Next: [[{next_stem}]]")

    auto_body = f"{markdown_body.strip()}\n\n{ref_section}\n\n" + "\n".join(nav_lines)
    tags = [
        "orbit",
        "learning",
        "theory-notes",
        obsidian._slug_tag(roadmap["name"]),
        obsidian._slug_tag(title),
    ]
    frontmatter = {
        "roadmap": roadmap["name"],
        "topic": title,
        "module": (topic.get("module") if topic else "") or "",
        "status": (topic.get("status") if topic else "learning"),
        "sources": len(source_labels),
        "tags": list(dict.fromkeys(tags)),
        "updated": obsidian._today_iso(),
    }

    existing_text = note_path.read_text(encoding="utf-8", errors="replace") if note_path.exists() else None
    merged = obsidian._merge_split_note(
        existing_text,
        title=title,
        frontmatter=frontmatter,
        auto_body=auto_body,
    )
    note_path.write_text(merged, encoding="utf-8")

    source_hash = hashlib.sha256(f"{title}:{markdown_body}".encode()).hexdigest()
    obsidian._upsert_note_record(
        roadmap_id,
        topic_id,
        rel_note_path,
        source_hash,
        source_labels,
        used_ai=used_ai,
    )
    with contextlib.suppress(Exception):
        obsidian.ensure_roadmap_index(roadmap)
    return rel_note_path


def _collect_chunks_for_target(
    roadmap_id: int,
    *,
    doc_id: int | None = None,
    topic_name: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch the most relevant chunks for a document or topic up to MAX_PROMPT_SOURCE_CHARS."""
    if topic_name:
        clean_q = re.sub(r"^\d+(?:\.\d+)*\s*[.):\-]?\s*", "", topic_name).strip()
        hits = search_source_docs(clean_q, roadmap_id=roadmap_id, doc_id=doc_id, limit=8)
        if hits:
            return hits

    with schema.connect() as conn:
        if doc_id is not None:
            rows = conn.execute(
                """
                SELECT c.id AS chunk_id, c.doc_id, c.roadmap_id, d.filename, c.section_label, c.content
                FROM learning_source_chunks AS c
                JOIN learning_source_docs AS d ON d.id = c.doc_id
                WHERE c.doc_id = ?
                ORDER BY c.chunk_index
                """,
                (doc_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT c.id AS chunk_id, c.doc_id, c.roadmap_id, d.filename, c.section_label, c.content
                FROM learning_source_chunks AS c
                JOIN learning_source_docs AS d ON d.id = c.doc_id
                WHERE c.roadmap_id = ?
                ORDER BY c.doc_id DESC, c.chunk_index
                LIMIT 24
                """,
                (roadmap_id,),
            ).fetchall()
    return [dict(r) for r in rows]


def _build_note_for_target(
    roadmap: dict[str, Any],
    *,
    title: str,
    topic: dict[str, Any] | None,
    doc_id: int | None,
    chunks: list[dict[str, Any]],
    use_ai: bool = True,
    sync_obsidian: bool = True,
    llm_fn: LLMGenerator | None = None,
) -> dict[str, Any]:
    """Generate, store in SQLite, and optionally sync one study note to Obsidian."""
    roadmap_id = int(roadmap["id"])
    topic_id = int(topic["id"]) if topic else None
    module_name = str((topic.get("module") if topic else "") or "")

    # Build bounded excerpt bundle
    bundle_parts: list[str] = []
    source_labels: list[str] = []
    remaining = MAX_PROMPT_SOURCE_CHARS
    for ch in chunks:
        lbl = f"{ch['filename']} — {ch['section_label']}"
        if lbl not in source_labels:
            source_labels.append(lbl)
        body = str(ch.get("content") or "").strip()
        if body and remaining > 200:
            trimmed = body[: min(len(body), remaining - 80)]
            bundle_parts.append(f"### Source: {lbl}\n{trimmed}")
            remaining -= len(trimmed) + 40

    source_bundle = "\n\n".join(bundle_parts)
    used_ai = False
    markdown_body: str | None = None

    if use_ai and source_bundle:
        caller = llm_fn or obsidian._default_llm_for_notes
        user_prompt = (
            f"Roadmap: {roadmap['name']}\n"
            f"Study Topic / Note Title: {title}\n"
            + (f"Module: {module_name}\n" if module_name else "")
            + f"\nUploaded Study Source Excerpts:\n{source_bundle}"
        )
        ai_out = caller(_NOTE_SYSTEM_PROMPT, user_prompt)
        if ai_out and len(ai_out.strip()) >= 60:
            markdown_body = ai_out.strip()
            used_ai = True

    if not markdown_body:
        markdown_body = _extractive_fallback_note(title, roadmap["name"], chunks)

    # Append source references to the stored Markdown
    ref_block = "\n\n### Source References\n" + "\n".join(f"- `{lbl}`" for lbl in source_labels[:12])
    full_markdown = markdown_body if "### Source Reference" in markdown_body else markdown_body + ref_block

    obs_rel_path = ""
    if sync_obsidian:
        with contextlib.suppress(Exception):
            obs_rel_path = _sync_study_note_to_obsidian(
                roadmap,
                topic=topic,
                title=title,
                markdown_body=markdown_body,
                source_labels=source_labels,
                used_ai=used_ai,
            )

    now = _now()
    with schema.connect() as conn:
        existing = conn.execute(
            "SELECT id FROM learning_study_notes WHERE roadmap_id = ? AND lower(title) = lower(?)",
            (roadmap_id, title),
        ).fetchone()
        if existing is not None:
            note_id = int(existing["id"])
            conn.execute(
                """
                UPDATE learning_study_notes
                SET topic_id = ?, doc_id = ?, module = ?, markdown = ?,
                    source_labels_json = ?, obsidian_rel_path = ?, used_ai = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    topic_id,
                    doc_id,
                    module_name,
                    full_markdown,
                    json.dumps(source_labels),
                    obs_rel_path,
                    1 if used_ai else 0,
                    now,
                    note_id,
                ),
            )
        else:
            cur = conn.execute(
                """
                INSERT INTO learning_study_notes (
                    roadmap_id, topic_id, doc_id, title, module, markdown,
                    source_labels_json, obsidian_rel_path, used_ai, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    roadmap_id,
                    topic_id,
                    doc_id,
                    title,
                    module_name,
                    full_markdown,
                    json.dumps(source_labels),
                    obs_rel_path,
                    1 if used_ai else 0,
                    now,
                    now,
                ),
            )
            note_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM learning_study_notes WHERE id = ?", (note_id,)).fetchone()

    return _serialize_note(dict(row))


def generate_notes_from_sources(
    roadmap_id: int,
    *,
    doc_id: int | None = None,
    topic_id: int | None = None,
    use_ai: bool = True,
    sync_obsidian: bool = True,
    max_notes: int = 6,
    llm_fn: LLMGenerator | None = None,
) -> dict[str, Any]:
    """Generate grounded study notes from uploaded PPTX/PDF/DOCX sources for a roadmap."""
    roadmap = progress.get_roadmap(roadmap_id)
    if roadmap is None:
        raise ValueError("Roadmap not found.")

    docs = list_source_docs(roadmap_id)
    if doc_id is not None:
        docs = [d for d in docs if int(d["id"]) == int(doc_id)]
        if not docs:
            raise ValueError("Uploaded source document not found for this roadmap.")
    if not docs:
        raise ValueError(
            f"No uploaded study sources (PPTX, PDF, DOCX, MD, TXT) found for '{roadmap['name']}' yet."
        )

    topics_by_id = {int(t["id"]): t for t in (roadmap.get("topics") or [])}
    generated: list[dict[str, Any]] = []

    # Case 1: Specific topic requested
    if topic_id is not None:
        topic = topics_by_id.get(int(topic_id))
        if topic is None:
            raise ValueError("Topic not found in this roadmap.")
        chunks = _collect_chunks_for_target(roadmap_id, doc_id=doc_id, topic_name=topic["name"])
        if not chunks:
            raise ValueError(f"No uploaded source content matched '{topic['name']}'.")
        note = _build_note_for_target(
            roadmap,
            title=topic["name"],
            topic=topic,
            doc_id=doc_id or int(chunks[0]["doc_id"]),
            chunks=chunks,
            use_ai=use_ai,
            sync_obsidian=sync_obsidian,
            llm_fn=llm_fn,
        )
        generated.append(note)
    else:
        # Case 2: Generate notes for matched topics across target doc(s), or one note per doc
        seen_topic_ids: set[int] = set()
        for doc in docs:
            d_id = int(doc["id"])
            matched = doc.get("matched_topics") or []
            doc_generated = False
            for m in matched:
                if len(generated) >= max_notes:
                    break
                t_id = int(m["topic_id"])
                if t_id in seen_topic_ids:
                    continue
                topic = topics_by_id.get(t_id)
                if topic is None:
                    continue
                seen_topic_ids.add(t_id)
                chunks = _collect_chunks_for_target(roadmap_id, doc_id=d_id, topic_name=topic["name"])
                if not chunks:
                    continue
                note = _build_note_for_target(
                    roadmap,
                    title=topic["name"],
                    topic=topic,
                    doc_id=d_id,
                    chunks=chunks,
                    use_ai=use_ai,
                    sync_obsidian=sync_obsidian,
                    llm_fn=llm_fn,
                )
                generated.append(note)
                doc_generated = True

            # If no specific topic matched (or doc is a general summary), create a clean document note
            if not doc_generated and len(generated) < max_notes:
                chunks = _collect_chunks_for_target(roadmap_id, doc_id=d_id)
                if chunks:
                    clean_stem = re.sub(r"[_\-]+", " ", Path(doc["filename"]).stem).strip() or doc["filename"]
                    note = _build_note_for_target(
                        roadmap,
                        title=clean_stem[:110],
                        topic=None,
                        doc_id=d_id,
                        chunks=chunks,
                        use_ai=use_ai,
                        sync_obsidian=sync_obsidian,
                        llm_fn=llm_fn,
                    )
                    generated.append(note)

    return {
        "roadmap_id": roadmap_id,
        "roadmap_name": roadmap["name"],
        "generated_count": len(generated),
        "notes": generated,
        "obsidian_synced": sum(1 for n in generated if n.get("obsidian_rel_path")),
    }
