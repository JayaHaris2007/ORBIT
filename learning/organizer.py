"""LLM-powered and deterministic hierarchical organizer for pasted learning syllabi.

Turns raw pasted outlines, course syllabi, or multi-line topic lists into a clean
roadmap name, category, description, and module-grouped topic tree. Uses the active
LLM (OpenRouter free models or local Ollama) when available and validates completeness against
the deterministic hierarchical parser so no topics are silently dropped.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from typing import Any

from . import progress, schema

LOGGER = logging.getLogger("orbit.learning.organizer")

# Command-only opening lines that carry NO subject name (e.g. "create new Learning Path")
_COMMAND_ONLY_LINE_RE = re.compile(
    r"^(?:(?:please\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:create|add|make|build|start|import|set\s+up|organize|update|save)\s+)?"
    r"(?:a\s+|an\s+|the\s+|my\s+)?(?:new\s+)?(?:(?:academic|technical|personal)\s+)?"
    r"(?:learning\s+path|learning\s+roadmap|roadmap|study\s+plan|syllabus|course|curriculum|learning\s+section)"
    r"(?:\s+(?:with|from|using|below|for\s+this|here))?\s*:?$",
    re.IGNORECASE,
)

# Command line that DOES include an inline subject name:
# "Create learning path for Cybersecurity Essentials:" / "New roadmap: Python"
_COMMAND_WITH_SUBJECT_RE = re.compile(
    r"^(?:(?:please\s+)?(?:create|add|make|build|start|import|set\s+up)\s+)?"
    r"(?:a\s+|an\s+|the\s+|my\s+)?(?:new\s+)?(?:(?P<cat>academic|technical|personal)\s+)?"
    r"(?:learning\s+path|learning\s+roadmap|roadmap|study\s+plan|course|syllabus)\s*"
    r"(?:for|on|in|called|named|:|\-)\s*(?P<subject>[A-Za-z0-9+#.\-/&\s]{2,80}?)\s*:?$",
    re.IGNORECASE,
)

# "Here are short C++ headings you can paste in:"
_PASTE_INTRO_RE = re.compile(
    r"^(?:here\s+are\s+)?(?:some\s+)?(?:short\s+|the\s+)?(?P<subject>[A-Za-z0-9+#.\-/&\s]{1,50}?)\s+"
    r"(?:headings?|sub[\s\-]?topics?|topics?|modules?|chapters?|lessons?|outline|syllabus|roadmap|learning\s+path)"
    r"(?:\s+you\s+can\s+paste(?:\s+in)?)?\s*:?$",
    re.IGNORECASE,
)

# Names that are clearly command/filler words, NEVER valid roadmap titles
_JUNK_ROADMAP_NAMES = {
    "create",
    "create new",
    "create a",
    "create a new",
    "add",
    "add new",
    "add a",
    "add a new",
    "make",
    "make new",
    "make a",
    "make a new",
    "build",
    "build new",
    "build a",
    "start",
    "start new",
    "new",
    "a new",
    "my new",
    "import",
    "organize",
    "update",
    "learning",
    "learning path",
    "learning roadmap",
    "roadmap",
    "syllabus",
    "topics",
    "subtopics",
    "sub-topics",
    "that all",
    "that's all",
    "thats all",
    "that is all",
    "thats it",
    "that's it",
    "done",
}

# Conversational closing / instruction filler lines to discard
_FILLER_LINE_RE = re.compile(
    r"^(?:"
    r"that(?:'s|s|\s+is)?\s+(?:all|it)(?:\s+for\s+now)?[.!]*|"
    r"all\s+done[.!]*|done[.!]*|end(?:\s+of\s+(?:list|syllabus))?[.!]*|"
    r"please\s+(?:organize|add|create|update|save|put).*|"
    r"(?:organize|update)\s+(?:this|it|them)\s+(?:in|into|to)\s+(?:the\s+|my\s+)?learning.*|"
    r"this\s+(?:is\s+)?all(?:\s+(?:the\s+)?input)?.*|"
    r"i\s+need\s+(?:to\s+send|you\s+to|like).*|"
    r"thanks?[.!]*|thank\s+you[.!]*"
    r")$",
    re.IGNORECASE,
)

# Numbered section vs sub-topic patterns:
# Top-level module: "1. Introduction to Cybersecurity" or "1) Introduction"
_TOP_NUM_RE = re.compile(r"^(?P<num>\d{1,2})\s*[.)\-:]\s+(?P<title>.+)$")
# Nested sub-topic: "1.1 Fundamentals..." or "5.10 Mitigation Strategies"
_SUB_NUM_RE = re.compile(r"^(?P<major>\d{1,2})\.(?P<minor>\d{1,2})(?:\.\d{1,2})?\s*[.):\-]?\s+(?P<title>.+)$")
# Explicit module header: "Module 1: ...", "Unit 2 - ...", "Chapter 3 ...", "## Section"
_EXPLICIT_MODULE_RE = re.compile(
    r"^(?:(?:#{1,3}\s+)|(?:(?:module|unit|chapter|part|section|phase|week)\s+\d*\s*[:\-–—.]?\s*))(?P<title>.+)$",
    re.IGNORECASE,
)
_BULLET_RE = re.compile(r"^(?:[-*+•]|\[[ xX]?\])\s+")


def is_junk_roadmap_name(name: str | None) -> bool:
    """Return True if a candidate roadmap name is empty or just command/filler text."""
    cleaned = re.sub(r"\s+", " ", (name or "").strip(" \t\"'`:-")).lower()
    if not cleaned or len(cleaned) < 2:
        return True
    if cleaned in _JUNK_ROADMAP_NAMES:
        return True
    return bool(
        re.fullmatch(
            r"(?:please\s+)?(?:create|add|make|build|start|import|organize|update)\s+(?:a\s+|an\s+|the\s+|my\s+)?(?:new\s+)?(?:learning\s+path|roadmap)?",
            cleaned,
            re.IGNORECASE,
        )
    )


def is_filler_line(line: str) -> bool:
    """Return True if a line is a conversational wrapper rather than a real topic."""
    stripped = line.strip()
    if not stripped:
        return True
    if _COMMAND_ONLY_LINE_RE.match(stripped):
        return True
    if _FILLER_LINE_RE.match(stripped):
        return True
    return bool(
        len(stripped) > 75
        and re.search(
            r"\b(?:i\s+need|automatically|sub\s*topics|learning\s+path|learning\s+section)\b",
            stripped,
            re.IGNORECASE,
        )
    )


def _clean_title(raw: str) -> str:
    cleaned = re.sub(r"^(\*\*|__)(.+?)(\*\*|__)$", r"\2", raw.strip())
    cleaned = re.sub(r"^#{1,4}\s+", "", cleaned)
    cleaned = cleaned.strip(" \t\"'`:-")
    return cleaned[:120].strip()


def _infer_category(name: str, topics: list[str], explicit_cat: str | None = None) -> str:
    if explicit_cat and explicit_cat.strip().lower() in schema.ROADMAP_CATEGORIES:
        return explicit_cat.strip().lower()
    joined = " ".join([name, *topics[:10]]).lower()
    if re.search(
        r"\b(?:fitness|meditation|cooking|guitar|piano|reading|mindfulness|journaling|drawing|language|spanish|japanese|habit)\b",
        joined,
    ):
        return "personal"
    if re.search(
        r"\b(?:physics|chemistry|biology|history|economics|calculus|literature|exam|semester|university|ugc|cbse|ncert)\b",
        joined,
    ):
        return "academic"
    return "technical"


def parse_structured_learning_path(
    raw_text: str,
    explicit_name: str | None = None,
    category: str | None = None,
) -> dict[str, Any]:
    """Deterministically parse pasted syllabus/outline text into roadmap + organized modules.

    Handles:
    - Command-only first lines ("create new Learning Path") without misnaming the roadmap
    - Standalone title lines ("Cybersecurity essentials") before numbered outlines
    - Hierarchical numbered syllabi ("1. Module" + "1.1 Subtopic", "1.2 Subtopic")
    - Explicit module headings ("Module 1: ...", "## Section") + bullets
    - Trailing conversational filler ("that all", "please organize this")
    - Plain flat topic lists (returns a single module="" group for full compatibility)
    """
    detected_name = (
        explicit_name.strip() if explicit_name and not is_junk_roadmap_name(explicit_name) else None
    )
    detected_cat = category.strip().lower() if category else None

    raw_lines = [ln.strip() for ln in (raw_text or "").splitlines() if ln.strip()]
    if not raw_lines:
        return {
            "name": detected_name,
            "category": detected_cat or "technical",
            "description": "",
            "modules": [],
            "flat_topics": [],
        }

    # Step 1: Strip leading command/intro lines and extract inline subject if present
    idx = 0
    while idx < len(raw_lines):
        line = raw_lines[idx]
        if _COMMAND_ONLY_LINE_RE.match(line):
            idx += 1
            continue
        m_subj = _COMMAND_WITH_SUBJECT_RE.match(line)
        if m_subj:
            subj = _clean_title(m_subj.group("subject"))
            if not detected_name and not is_junk_roadmap_name(subj):
                detected_name = subj
            if not detected_cat and m_subj.group("cat"):
                detected_cat = m_subj.group("cat").lower()
            idx += 1
            continue
        m_paste = _PASTE_INTRO_RE.match(line)
        if m_paste:
            subj = _clean_title(m_paste.group("subject"))
            if not detected_name and not is_junk_roadmap_name(subj):
                detected_name = subj
            idx += 1
            continue
        break

    # Step 2: Filter out trailing/ambient conversational filler lines
    content_lines = [ln for ln in raw_lines[idx:] if not is_filler_line(ln)]
    if not content_lines:
        return {
            "name": detected_name,
            "category": detected_cat or "technical",
            "description": "",
            "modules": [],
            "flat_topics": [],
        }

    # Step 3: Detect standalone title line before structured content
    # e.g. line 0 = "Cybersecurity essentials", line 1 = "1. Introduction to Cybersecurity"
    has_sub_numbering = any(_SUB_NUM_RE.match(ln) for ln in content_lines)
    has_explicit_modules = any(_EXPLICIT_MODULE_RE.match(ln) for ln in content_lines)

    first = content_lines[0]
    if detected_name and _clean_title(first).lower() == detected_name.lower():
        content_lines = content_lines[1:]
        if not content_lines:
            return {
                "name": detected_name,
                "category": detected_cat or "technical",
                "description": "",
                "modules": [],
                "flat_topics": [],
            }
        first = content_lines[0]

    if not detected_name and len(content_lines) >= 2:
        first_is_structured = bool(
            _TOP_NUM_RE.match(first)
            or _SUB_NUM_RE.match(first)
            or _BULLET_RE.match(first)
            or _EXPLICIT_MODULE_RE.match(first)
        )
        second = content_lines[1]
        second_starts_structure = bool(
            _TOP_NUM_RE.match(second)
            or _SUB_NUM_RE.match(second)
            or _BULLET_RE.match(second)
            or _EXPLICIT_MODULE_RE.match(second)
        )
        if first.endswith(":") and len(first) <= 70 and not first_is_structured:
            cand = _clean_title(first[:-1])
            if not is_junk_roadmap_name(cand):
                detected_name = cand
                content_lines = content_lines[1:]
        elif not first_is_structured and second_starts_structure and len(first) <= 80:
            cand = _clean_title(first)
            if not is_junk_roadmap_name(cand):
                detected_name = cand
                content_lines = content_lines[1:]

    # Step 4: Build hierarchical modules if sub-numbering (1. + 1.1) or explicit module headings exist
    modules: list[dict[str, Any]] = []
    if has_sub_numbering or has_explicit_modules:
        current_module: dict[str, Any] | None = None
        seen_topics: set[str] = set()

        def _add_topic_to_current(topic_text: str) -> None:
            nonlocal current_module
            cleaned = _clean_title(topic_text)
            if not cleaned or cleaned.lower() in seen_topics:
                return
            seen_topics.add(cleaned.lower())
            if current_module is None:
                current_module = {"name": "", "topics": []}
                modules.append(current_module)
            current_module["topics"].append(cleaned)

        for ln in content_lines:
            # Check sub-numbered item FIRST (so "1.1 Foo" is NOT matched as top-level "1. Foo")
            m_sub = _SUB_NUM_RE.match(ln)
            if m_sub:
                num_prefix = f"{m_sub.group('major')}.{m_sub.group('minor')}"
                title_part = _clean_title(m_sub.group("title"))
                _add_topic_to_current(f"{num_prefix} {title_part}" if title_part else ln)
                continue

            # Top-level module heading when syllabus uses 1. / 1.1 hierarchy
            m_top = _TOP_NUM_RE.match(ln)
            if has_sub_numbering and m_top:
                mod_name = f"{m_top.group('num')}. {_clean_title(m_top.group('title'))}"
                current_module = {"name": mod_name[:120], "topics": []}
                modules.append(current_module)
                continue

            # Explicit module / markdown heading
            m_mod = _EXPLICIT_MODULE_RE.match(ln)
            if m_mod:
                mod_name = _clean_title(ln)
                current_module = {"name": mod_name[:120], "topics": []}
                modules.append(current_module)
                continue

            # Regular bullet or line inside current module
            cleaned_item = _BULLET_RE.sub("", ln).strip()
            if m_top:
                cleaned_item = _clean_title(m_top.group("title"))
            _add_topic_to_current(cleaned_item)

        # Drop any empty module headers; if a module had no sub-topics, treat it as a topic itself
        cleaned_modules: list[dict[str, Any]] = []
        for mod in modules:
            if mod["topics"]:
                cleaned_modules.append(mod)
            elif mod["name"]:
                cleaned_modules.append({"name": "", "topics": [mod["name"]]})
        modules = cleaned_modules
    else:
        # Flat list (e.g. plain lines or "1. Foo\n2. Bar\n3. Baz")
        seen_flat: set[str] = set()
        flat_items: list[str] = []
        for ln in content_lines:
            item = progress._clean_subtopic_line(ln)
            if item and item.lower() not in seen_flat:
                seen_flat.add(item.lower())
                flat_items.append(item)
        if flat_items:
            modules = [{"name": "", "topics": flat_items}]

    flat_topics = [t for mod in modules for t in mod["topics"]]
    inferred_cat = _infer_category(detected_name or "", flat_topics, explicit_cat=detected_cat)
    mod_count = sum(1 for m in modules if m["name"])
    if detected_name:
        if mod_count:
            desc = f"Structured learning path for {detected_name} ({mod_count} modules, {len(flat_topics)} topics)."
        else:
            desc = f"Structured learning path for {detected_name} ({len(flat_topics)} sub-topics)."
    else:
        desc = ""

    return {
        "name": detected_name,
        "category": inferred_cat,
        "description": desc,
        "modules": modules,
        "flat_topics": flat_topics,
    }


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    # Strip optional markdown code fences
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _default_llm_organizer_call(system_prompt: str, user_prompt: str) -> str | None:
    """Invoke active OpenRouter or local Ollama model to organize raw syllabus JSON."""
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
                max_tokens=2048,
            )
            return str((resp.get("message") or {}).get("content") or "").strip() or None

        with get_ctx().generation_lock:
            content = _generate_ollama(messages, 2048)
        return str(content or "").strip() or None
    except Exception as exc:
        LOGGER.debug("LLM syllabus organizer unavailable, falling back to parser: %s", exc)
        return None


_ORGANIZER_SYSTEM_PROMPT = """You organize raw user-pasted study syllabi or learning outlines into a clean JSON roadmap for ORBIT's Learning section.

Return ONLY valid JSON with this exact schema (no markdown, no explanation):
{
  "roadmap_name": "Clean Title of the Subject (NEVER command words like 'create new')",
  "category": "technical" | "academic" | "personal",
  "description": "Concise 1-sentence summary of what this roadmap covers",
  "modules": [
    {
      "name": "Module / Section Title (or empty string if ungrouped)",
      "topics": ["Topic 1", "Topic 2"]
    }
  ]
}

Rules:
1. Extract the real subject name as "roadmap_name" (e.g. "Cybersecurity Essentials"). NEVER include command phrases ("create new", "add learning path") or closing filler ("that all", "done").
2. Keep EVERY real study topic from the user's input — do NOT drop, merge, or skip topics.
3. Group sub-topics under their parent section/module in "modules" (e.g. put "1.1 ...", "1.2 ..." inside module "1. Introduction to Cybersecurity"). Do NOT list the module heading itself as a duplicate topic inside "topics".
4. Preserve clean topic names (max 120 chars each) and remove filler lines like "that all"."""


def organize_learning_path_with_llm(
    raw_text: str,
    *,
    explicit_name: str | None = None,
    category: str | None = None,
    llm_fn: Callable[[str, str], str | None] | None = None,
) -> dict[str, Any] | None:
    """Use the active LLM to organize raw syllabus input into validated JSON modules.

    Returns ``None`` if the LLM is unavailable, returns invalid JSON, or drops too many
    topics compared to the deterministic baseline.
    """
    baseline = parse_structured_learning_path(raw_text, explicit_name=explicit_name, category=category)
    caller = llm_fn or _default_llm_organizer_call

    hint = f"Target roadmap name: {explicit_name}\n\n" if explicit_name else ""
    raw_reply = caller(_ORGANIZER_SYSTEM_PROMPT, f"{hint}Raw user input:\n{raw_text}")
    if not raw_reply:
        return None

    data = _extract_json_object(raw_reply)
    if not data:
        LOGGER.debug("LLM organizer returned non-JSON output; falling back to parser.")
        return None

    rm_name = _clean_title(str(data.get("roadmap_name") or data.get("name") or ""))
    if explicit_name and not is_junk_roadmap_name(explicit_name):
        rm_name = _clean_title(explicit_name)
    elif is_junk_roadmap_name(rm_name):
        rm_name = baseline.get("name") or ""

    raw_modules = data.get("modules")
    modules: list[dict[str, Any]] = []
    seen_topics: set[str] = set()

    if isinstance(raw_modules, list) and raw_modules:
        for entry in raw_modules:
            if not isinstance(entry, dict):
                continue
            mod_name = _clean_title(str(entry.get("name") or entry.get("module") or ""))[:120]
            raw_topics = entry.get("topics")
            if not isinstance(raw_topics, list):
                continue
            clean_topics: list[str] = []
            for t in raw_topics:
                t_clean = _clean_title(str(t))
                if (
                    t_clean
                    and not is_filler_line(t_clean)
                    and t_clean.lower() != rm_name.lower()
                    and t_clean.lower() not in seen_topics
                ):
                    seen_topics.add(t_clean.lower())
                    clean_topics.append(t_clean)
            if clean_topics:
                modules.append({"name": mod_name, "topics": clean_topics})
    elif isinstance(data.get("topics"), list):
        clean_topics = []
        for t in data["topics"]:
            t_clean = _clean_title(str(t))
            if (
                t_clean
                and not is_filler_line(t_clean)
                and t_clean.lower() != rm_name.lower()
                and t_clean.lower() not in seen_topics
            ):
                seen_topics.add(t_clean.lower())
                clean_topics.append(t_clean)
        if clean_topics:
            modules.append({"name": "", "topics": clean_topics})

    flat_topics = [t for m in modules for t in m["topics"]]
    if not flat_topics or not rm_name or is_junk_roadmap_name(rm_name):
        return None

    # Completeness safety guard: small local LLMs sometimes truncate long 40+ topic syllabi.
    # If the LLM dropped more than 25% of the pasted topics, fall back to the deterministic
    # hierarchical parser while keeping the LLM's clean title/category/description if valid.
    baseline_count = len(baseline["flat_topics"])
    if baseline_count >= 5 and len(flat_topics) < int(baseline_count * 0.75):
        LOGGER.info(
            "LLM organizer returned %d/%d topics (truncated); preserving full parsed modules with LLM metadata.",
            len(flat_topics),
            baseline_count,
        )
        raw_cat = str(data.get("category") or "").strip().lower()
        final_cat = raw_cat if raw_cat in schema.ROADMAP_CATEGORIES else baseline["category"]
        final_desc = str(data.get("description") or "").strip()[:500] or baseline["description"]
        return {
            "name": rm_name,
            "category": final_cat,
            "description": final_desc,
            "modules": baseline["modules"],
            "flat_topics": baseline["flat_topics"],
            "organized_by": "llm+parser",
        }

    raw_cat = str(data.get("category") or category or "").strip().lower()
    final_cat = raw_cat if raw_cat in schema.ROADMAP_CATEGORIES else _infer_category(rm_name, flat_topics)
    final_desc = str(data.get("description") or "").strip()[:500] or baseline["description"]
    return {
        "name": rm_name,
        "category": final_cat,
        "description": final_desc,
        "modules": modules,
        "flat_topics": flat_topics,
        "organized_by": "llm",
    }


def organize_and_import_learning_path(
    raw_text: str,
    *,
    explicit_name: str | None = None,
    category: str | None = None,
    priority: int = 2,
    use_llm: bool = True,
    llm_fn: Callable[[str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Organize raw pasted learning path text (LLM first, parser fallback) and persist it."""
    plan: dict[str, Any] | None = None
    if use_llm:
        plan = organize_learning_path_with_llm(
            raw_text,
            explicit_name=explicit_name,
            category=category,
            llm_fn=llm_fn,
        )
    if plan is None:
        plan = parse_structured_learning_path(
            raw_text,
            explicit_name=explicit_name,
            category=category,
        )
        plan["organized_by"] = "parser"

    roadmap_name = plan.get("name") or explicit_name
    if not roadmap_name or is_junk_roadmap_name(roadmap_name):
        raise ValueError("Could not determine a roadmap name from the provided input.")

    imported = progress.import_learning_path(
        name=roadmap_name,
        modules=plan["modules"],
        category=plan["category"],
        description=plan["description"],
        priority=priority,
        auto_generate_if_empty=False,
    )
    imported["organized_by"] = plan["organized_by"]
    return imported
