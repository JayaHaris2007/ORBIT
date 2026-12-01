"""Interactive Learning Mode session controller (ON/OFF via Chat, Voice, Live Mode, or UI).

When Learning Mode is OFF:
  - Zero automatic Obsidian AI note generation runs; GPU/Ollama stay completely idle.

When Learning Mode is ON:
  - Captures a fast baseline hash snapshot of the user's linked code folder(s).
  - Runs a lightweight 30s APScheduler watcher (``orbit-learning-mode-watch``) ONLY
    while the session is active.
  - Detects newly added/edited code files. If ``auto_idle_generate`` is enabled AND an
    Obsidian vault is linked AND a practiced file has stayed untouched for >= 45s AND
    the LLM isn't busy handling live chat/voice, quietly generates its Obsidian note.
  - On ``sync_learning_mode_now()`` or ``stop_learning_mode()``:
    reviews every code file created/modified during the session, generates/updates
    Obsidian study notes + ``_Roadmap Index.md`` (skipping already-processed hashes),
    awards session XP, closes the session, and returns a voice-ready recap.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from apscheduler.triggers.interval import IntervalTrigger

from . import code_rag, obsidian, progress, schema

LOGGER = logging.getLogger("spidey.learning.mode")

LEARNING_MODE_JOB_ID = "orbit-learning-mode-watch"
POLL_INTERVAL_SECONDS = 30
IDLE_SETTLE_SECONDS = 45
SESSION_PRACTICE_XP = 15


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _is_llm_busy() -> bool:
    try:
        from services.context import get_ctx, has_ctx

        if not has_ctx():
            return False
        lock = get_ctx().generation_lock
        if hasattr(lock, "locked"):
            return bool(lock.locked())
    except Exception:
        pass
    return False


def _target_folder_links(roadmap_id: int | None = None) -> list[dict[str, Any]]:
    links = [lnk for lnk in code_rag.list_folder_links() if lnk.get("enabled", True)]
    if roadmap_id is not None:
        return [lnk for lnk in links if int(lnk["roadmap_id"]) == int(roadmap_id)]
    return links


def _roadmap_study_mode(roadmap_id: int) -> str:
    rm = progress.get_roadmap(roadmap_id)
    if rm is None:
        return "practical"
    return str(rm.get("study_mode") or "practical").lower()


def _snapshot_folder_hashes(links: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Fast baseline snapshot: ``{str(roadmap_id): {rel_path: sha256}}`` across code & theory folders."""
    from . import sources

    snapshot: dict[str, dict[str, str]] = {}
    for link in links:
        rm_id_int = int(link["roadmap_id"])
        rm_id = str(rm_id_int)
        root = Path(str(link["folder_path"]))
        if not root.exists() or not root.is_dir():
            snapshot[rm_id] = {}
            continue
        file_map: dict[str, str] = {}
        mode = _roadmap_study_mode(rm_id_int)
        files = (
            sources.discover_study_files(root) if mode == "theory" else code_rag._discover_source_files(root)
        )
        for fpath in files:
            try:
                rel = fpath.relative_to(root).as_posix()
                file_map[rel] = hashlib.sha256(fpath.read_bytes()).hexdigest()
            except OSError:
                continue
        snapshot[rm_id] = file_map
    return snapshot


def _active_session_row() -> dict[str, Any] | None:
    if not schema.is_initialized():
        return None
    with schema.connect() as conn:
        row = conn.execute(
            "SELECT * FROM learning_sessions WHERE active = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row is not None else None


def _parse_json(raw: Any, default: Any) -> Any:
    if raw is None:
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except Exception:
        return default


def _elapsed_minutes(started_at: str, ended_at: str | None = None) -> int:
    try:
        start_dt = datetime.fromisoformat(started_at)
        end_dt = datetime.fromisoformat(ended_at) if ended_at else datetime.now(UTC)
        if start_dt.tzinfo is None:
            start_dt = start_dt.replace(tzinfo=UTC)
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=UTC)
        return max(0, round((end_dt - start_dt).total_seconds() / 60.0))
    except Exception:
        return 0


def _schedule_watcher() -> None:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    try:
        from services.context import get_ctx

        c = get_ctx()
        c.reminder_scheduler.add_job(
            poll_learning_mode_changes,
            IntervalTrigger(seconds=POLL_INTERVAL_SECONDS, timezone=c.local_timezone),
            id=LEARNING_MODE_JOB_ID,
            replace_existing=True,
        )
    except Exception as exc:
        LOGGER.debug("Learning mode watcher schedule skipped: %s", exc)


def _unschedule_watcher() -> None:
    try:
        from services.context import get_ctx, has_ctx

        if has_ctx() and get_ctx().reminder_scheduler is not None:
            with contextlib.suppress(Exception):
                get_ctx().reminder_scheduler.remove_job(LEARNING_MODE_JOB_ID)
    except Exception:
        pass


def restore_learning_mode_watcher() -> None:
    """Called at startup: only re-attach watcher if a Learning Mode session is currently active."""
    if _active_session_row() is not None:
        _schedule_watcher()


def get_learning_mode_status() -> dict[str, Any]:
    """Return active Learning Mode state, Obsidian link status, and recent sessions."""
    obs_cfg = obsidian.get_obsidian_config()
    active = _active_session_row()
    recent: list[dict[str, Any]] = []
    if schema.is_initialized():
        with schema.connect() as conn:
            rows = conn.execute(
                "SELECT id, roadmap_id, roadmap_name, started_at, ended_at, "
                "touched_files_json, generated_notes_json, summary "
                "FROM learning_sessions WHERE active = 0 ORDER BY id DESC LIMIT 5"
            ).fetchall()
        for r in rows:
            recent.append(
                {
                    "id": int(r["id"]),
                    "roadmap_id": r["roadmap_id"],
                    "roadmap_name": r["roadmap_name"] or "All Linked Roadmaps",
                    "started_at": r["started_at"],
                    "ended_at": r["ended_at"],
                    "duration_minutes": _elapsed_minutes(r["started_at"], r["ended_at"]),
                    "touched_files": _parse_json(r["touched_files_json"], []),
                    "generated_notes": _parse_json(r["generated_notes_json"], []),
                    "summary": r["summary"] or "",
                }
            )

    linked_folders = _target_folder_links()
    if active is None:
        return {
            "active": False,
            "session_id": None,
            "roadmap_id": None,
            "roadmap_name": None,
            "started_at": None,
            "elapsed_minutes": 0,
            "touched_files": [],
            "generated_notes": [],
            "linked_folders_count": len(linked_folders),
            "obsidian": obs_cfg,
            "recent_sessions": recent,
        }

    return {
        "active": True,
        "session_id": int(active["id"]),
        "roadmap_id": active["roadmap_id"],
        "roadmap_name": active["roadmap_name"] or "All Linked Roadmaps",
        "started_at": active["started_at"],
        "elapsed_minutes": _elapsed_minutes(active["started_at"]),
        "touched_files": _parse_json(active["touched_files_json"], []),
        "generated_notes": _parse_json(active["generated_notes_json"], []),
        "linked_folders_count": len(_target_folder_links(active["roadmap_id"])),
        "obsidian": obs_cfg,
        "recent_sessions": recent,
    }


def start_learning_mode(
    *,
    roadmap_id: int | None = None,
    roadmap_ref: str | None = None,
    chat_id: str | None = None,
) -> dict[str, Any]:
    """Turn ON Learning Mode, snapshot baseline code hashes, and activate watcher."""
    existing = _active_session_row()
    if existing is not None:
        status = get_learning_mode_status()
        status["already_active"] = True
        status["message"] = (
            f"Learning Mode is already ON for **{status['roadmap_name']}** "
            f"({status['elapsed_minutes']} min elapsed, {len(status['touched_files'])} file(s) changed)."
        )
        return status

    resolved_rm = None
    if roadmap_id is not None:
        resolved_rm = progress.get_roadmap(int(roadmap_id))
        if resolved_rm is None:
            raise ValueError("Roadmap not found.")
    elif roadmap_ref and roadmap_ref.strip():
        resolved_rm = progress.find_roadmap(roadmap_ref.strip())
        if resolved_rm is None:
            raise ValueError(f"No roadmap matched '{roadmap_ref}'.")

    rm_id = int(resolved_rm["id"]) if resolved_rm is not None else None
    rm_name = resolved_rm["name"] if resolved_rm is not None else ""
    links = _target_folder_links(rm_id)
    baseline = _snapshot_folder_hashes(links)

    now = _now()
    with schema.connect() as conn:
        conn.execute(
            """
            INSERT INTO learning_sessions
                (roadmap_id, roadmap_name, chat_id, active, started_at,
                 baseline_hashes_json, processed_hashes_json, touched_files_json, generated_notes_json)
            VALUES (?, ?, ?, 1, ?, ?, '{}', '[]', '[]')
            """,
            (
                rm_id,
                rm_name,
                str(chat_id or ""),
                now,
                json.dumps(baseline),
            ),
        )

    _schedule_watcher()
    status = get_learning_mode_status()
    status["already_active"] = False

    scope_label = f"**{rm_name}**" if rm_name else "your linked code folders"
    obs_note = (
        f"Notes will sync to Obsidian (`{status['obsidian']['vault_name']}`)."
        if status["obsidian"]["configured"] and status["obsidian"]["vault_exists"]
        else "Link your Obsidian vault in the Learning tab whenever you want auto-generated Markdown notes."
    )
    folder_note = (
        f"Watching {len(links)} linked code folder(s)."
        if links
        else "No code folder is linked yet — link one in the Learning tab so I can track your edits."
    )
    status["message"] = (
        f"Learning Mode is **ON** for {scope_label}. {folder_note} {obs_note} "
        "Tell me **turn off learning mode** (or **generate notes**) whenever you're ready."
    )
    return status


def _detect_changed_files_for_session(
    session: dict[str, Any],
    *,
    require_settled_seconds: int = 0,
) -> tuple[dict[int, dict[str, str]], list[str]]:
    """Compare current folder hashes against session baseline + processed hashes.

    Returns ``(changed_by_roadmap: {rm_id: {rel_path: hash}}, all_touched_rel_paths)``.
    """
    baseline: dict[str, dict[str, str]] = _parse_json(session.get("baseline_hashes_json"), {})
    processed: dict[str, dict[str, str]] = _parse_json(session.get("processed_hashes_json"), {})
    prev_touched: list[str] = list(_parse_json(session.get("touched_files_json"), []))

    links = _target_folder_links(session.get("roadmap_id"))
    now_ts = time.time()
    changed_by_rm: dict[int, dict[str, str]] = {}
    touched_set = list(prev_touched)

    for link in links:
        rm_id = int(link["roadmap_id"])
        rm_key = str(rm_id)
        root = Path(str(link["folder_path"]))
        if not root.exists() or not root.is_dir():
            continue
        base_map = baseline.get(rm_key) or {}
        proc_map = processed.get(rm_key) or {}

        for fpath in code_rag._discover_source_files(root):
            try:
                stat = fpath.stat()
                rel = fpath.relative_to(root).as_posix()
                cur_hash = hashlib.sha256(fpath.read_bytes()).hexdigest()
            except OSError:
                continue

            if base_map.get(rel) == cur_hash:
                continue  # Unchanged since Learning Mode started

            if rel not in touched_set:
                touched_set.append(rel)

            if proc_map.get(rel) == cur_hash:
                continue  # Already turned into an Obsidian note during this session

            if require_settled_seconds > 0 and (now_ts - stat.st_mtime) < require_settled_seconds:
                continue  # Still actively being edited — wait until settled

            changed_by_rm.setdefault(rm_id, {})[rel] = cur_hash

    return changed_by_rm, touched_set


def _process_session_updates(
    session: dict[str, Any],
    *,
    force: bool = False,
    catch_up_missing: bool = False,
    use_ai: bool = True,
    require_settled_seconds: int = 0,
    llm_fn: Callable[[str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Sync linked folders for changed files & generate Obsidian notes.

    When ``catch_up_missing=True`` (explicit user sync / generate request), also generates
    Obsidian notes for already-completed topics & practiced files that don't have notes yet
    (still skipping unchanged existing notes via content-hash deduplication).
    """
    changed_by_rm, touched_files = _detect_changed_files_for_session(
        session, require_settled_seconds=require_settled_seconds
    )

    # Always keep touched_files fresh on the active session row
    processed: dict[str, dict[str, str]] = _parse_json(session.get("processed_hashes_json"), {})
    generated_notes: list[dict[str, Any]] = list(_parse_json(session.get("generated_notes_json"), []))
    obs_cfg = obsidian.get_obsidian_config()
    obs_ready = bool(obs_cfg["configured"] and obs_cfg["vault_exists"])

    links = _target_folder_links(session.get("roadmap_id"))
    new_notes_this_pass: list[dict[str, Any]] = []
    new_suggestions: list[dict[str, Any]] = []
    embed = None
    try:
        from services.context import get_ctx, has_ctx

        embed = getattr(get_ctx().memory_store, "embed", None) if has_ctx() else None
    except Exception:
        embed = None

    if force or catch_up_missing:
        target_rm_ids = [int(lnk["roadmap_id"]) for lnk in links]
        # If session is scoped to a roadmap without a linked folder, still include it for completed-topic notes
        if not target_rm_ids and session.get("roadmap_id") is not None:
            target_rm_ids = [int(session["roadmap_id"])]
    else:
        target_rm_ids = list(changed_by_rm.keys())

    for rm_id in target_rm_ids:
        changed_map = changed_by_rm.get(rm_id) or {}
        mode = _roadmap_study_mode(rm_id)

        if mode == "theory":
            from . import sources

            if code_rag.get_folder_link(rm_id) is not None:
                try:
                    sources.sync_study_folder(rm_id)
                except Exception as exc:
                    LOGGER.debug("Learning mode study-folder sync error (roadmap %s): %s", rm_id, exc)
            if sources.list_source_docs(rm_id):
                try:
                    note_res = sources.generate_notes_from_sources(
                        rm_id,
                        use_ai=use_ai,
                        sync_obsidian=obs_ready,
                        llm_fn=llm_fn,
                    )
                    for n in note_res.get("notes") or []:
                        note_summary = {
                            "title": n["title"],
                            "rel_note_path": n.get("obsidian_rel_path") or "",
                            "obsidian_uri": n.get("obsidian_uri"),
                            "used_ai": n.get("used_ai", False),
                            "source_files": n.get("source_labels") or [],
                        }
                        new_notes_this_pass.append(note_summary)
                        generated_notes = [x for x in generated_notes if x.get("title") != n["title"]]
                        generated_notes.append(note_summary)
                except Exception as exc:
                    LOGGER.warning("Theory study-note sync error during Learning Mode: %s", exc)
        else:
            if code_rag.get_folder_link(rm_id) is not None:
                try:
                    sync_res = code_rag.sync_roadmap_folder(rm_id, embed=embed)
                    for s in sync_res.get("new_suggestions") or []:
                        new_suggestions.append(s)
                except Exception as exc:
                    LOGGER.debug("Learning mode code sync error (roadmap %s): %s", rm_id, exc)
                    if not catch_up_missing:
                        continue

            if obs_ready:
                try:
                    only_paths = None if (force or catch_up_missing) else set(changed_map.keys())
                    obs_res = obsidian.sync_roadmap_to_obsidian(
                        rm_id,
                        only_rel_paths=only_paths,
                        force=force,
                        use_ai=use_ai,
                        sync_code_first=False,
                        include_completed_without_code=bool(force or catch_up_missing),
                        llm_fn=llm_fn,
                    )
                    for note in obs_res.get("written") or []:
                        note_summary = {
                            "title": note["title"],
                            "rel_note_path": note["rel_note_path"],
                            "obsidian_uri": note["obsidian_uri"],
                            "used_ai": note["used_ai"],
                            "source_files": note["source_files"],
                        }
                        new_notes_this_pass.append(note_summary)
                        generated_notes = [
                            n for n in generated_notes if n.get("rel_note_path") != note["rel_note_path"]
                        ]
                        generated_notes.append(note_summary)
                except Exception as exc:
                    LOGGER.warning("Obsidian note sync error during Learning Mode: %s", exc)

        # Mark processed hashes only after syncing
        rm_proc = processed.setdefault(str(rm_id), {})
        for rel, h in changed_map.items():
            rm_proc[rel] = h

    with schema.connect() as conn:
        conn.execute(
            "UPDATE learning_sessions "
            "SET processed_hashes_json = ?, touched_files_json = ?, generated_notes_json = ? "
            "WHERE id = ?",
            (
                json.dumps(processed),
                json.dumps(touched_files),
                json.dumps(generated_notes),
                int(session["id"]),
            ),
        )

    return {
        "changed_files": [rel for m in changed_by_rm.values() for rel in m],
        "touched_files": touched_files,
        "new_notes": new_notes_this_pass,
        "generated_notes": generated_notes,
        "new_suggestions": new_suggestions,
        "obsidian_linked": obs_ready,
    }


def poll_learning_mode_changes() -> dict[str, Any] | None:
    """Lightweight watcher tick (runs ONLY while Learning Mode is ON)."""
    session = _active_session_row()
    if session is None:
        _unschedule_watcher()
        return None

    obs_cfg = obsidian.get_obsidian_config()
    auto_idle = bool(obs_cfg.get("auto_idle_generate", True))
    if not auto_idle or _is_llm_busy():
        # Still record touched files without running LLM
        _, touched = _detect_changed_files_for_session(session, require_settled_seconds=0)
        with schema.connect() as conn:
            conn.execute(
                "UPDATE learning_sessions SET touched_files_json = ? WHERE id = ?",
                (json.dumps(touched), int(session["id"])),
            )
        return None

    result = _process_session_updates(
        session,
        force=False,
        use_ai=True,
        require_settled_seconds=IDLE_SETTLE_SECONDS,
    )
    if result["new_notes"] and not os.environ.get("PYTEST_CURRENT_TEST"):
        try:
            from services.context import get_ctx
            from services.proactive_coach import get_active_frontend_chat_id, is_frontend_active
            from services.reminders import _push_reminder_alert

            c = get_ctx()
            if is_frontend_active():
                titles = ", ".join(f"**{n['title']}**" for n in result["new_notes"][:3])
                msg = f"Learning Mode synced your updated code into Obsidian: {titles}."
                target_chat = session.get("chat_id") or get_active_frontend_chat_id() or c.default_chat_id
                if c.memory_store.chat_exists(target_chat):
                    n_key = f"obsidian-note-{session['id']}-{len(result['generated_notes'])}"
                    c.memory_store.add_notification(target_chat, n_key, msg)
                    _push_reminder_alert({"id": n_key, "chat_id": target_chat, "text": msg}, msg)
        except Exception:
            pass
    return result


def sync_learning_mode_now(
    *,
    force: bool = False,
    use_ai: bool = True,
    llm_fn: Callable[[str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Mid-session check for code updates and generate Obsidian notes immediately."""
    session = _active_session_row()
    if session is None:
        # Even if Learning Mode is OFF, allow manual explicit Obsidian sync!
        obs_cfg = obsidian.get_obsidian_config()
        if not obs_cfg["configured"] or not obs_cfg["vault_exists"]:
            raise ValueError(
                "Learning Mode is OFF and no Obsidian vault is linked. "
                "Turn on Learning Mode or link your Obsidian vault first."
            )
        synced = obsidian.sync_all_roadmaps_to_obsidian(force=force, use_ai=use_ai, llm_fn=llm_fn)
        written_titles = [n["title"] for r in synced["results"] for n in (r.get("written") or [])]
        msg = (
            f"Synced your code to Obsidian and updated **{synced['total_written']}** note(s): "
            f"{', '.join(f'**{t}**' for t in written_titles[:5])}."
            if synced["total_written"]
            else "Checked your linked code folders — all Obsidian notes are already up to date."
        )
        return {
            "active": False,
            "total_written": synced["total_written"],
            "written_titles": written_titles,
            "results": synced["results"],
            "message": msg,
        }

    result = _process_session_updates(
        session,
        force=force,
        catch_up_missing=True,
        use_ai=use_ai,
        require_settled_seconds=0,
        llm_fn=llm_fn,
    )
    status = get_learning_mode_status()
    if result["new_notes"]:
        titles = ", ".join(f"**{n['title']}**" for n in result["new_notes"][:8])
        extra = f" (+{len(result['new_notes']) - 8} more)" if len(result["new_notes"]) > 8 else ""
        msg = (
            f"Generated/updated **{len(result['new_notes'])}** Obsidian study note(s): {titles}{extra} "
            "(Learning Mode is still **ON**)."
        )
    elif result["changed_files"] and not result["obsidian_linked"]:
        files_csv = ", ".join(f"`{Path(f).name}`" for f in result["changed_files"][:4])
        msg = (
            f"Detected code updates in {files_csv} and refreshed your RAG index. "
            "Link your Obsidian vault in the Learning tab to auto-generate Markdown study notes."
        )
    elif result["changed_files"]:
        files_csv = ", ".join(f"`{Path(f).name}`" for f in result["changed_files"][:4])
        msg = (
            f"Detected edits in {files_csv} and refreshed your index (still looks like early WIP/boilerplate — "
            "add a couple more logic lines and check again to generate full Obsidian study notes)."
        )
    else:
        msg = (
            "Checked your linked folders and completed topics — all Obsidian study notes are already up to date "
            "(Learning Mode is still **ON**)."
        )
    status["sync_result"] = result
    status["message"] = msg
    return status


def stop_learning_mode(
    *,
    generate_notes: bool = True,
    use_ai: bool = True,
    llm_fn: Callable[[str, str], str | None] | None = None,
) -> dict[str, Any]:
    """Turn OFF Learning Mode, sync final code edits into Obsidian, award XP, and return recap."""
    _unschedule_watcher()
    session = _active_session_row()
    if session is None:
        status = get_learning_mode_status()
        status["was_active"] = False
        status["message"] = "Learning Mode is already OFF."
        return status

    sync_out = {
        "changed_files": [],
        "touched_files": _parse_json(session.get("touched_files_json"), []),
        "new_notes": [],
        "generated_notes": _parse_json(session.get("generated_notes_json"), []),
        "new_suggestions": [],
        "obsidian_linked": False,
    }
    if generate_notes:
        sync_out = _process_session_updates(
            session,
            force=False,
            use_ai=use_ai,
            require_settled_seconds=0,
            llm_fn=llm_fn,
        )

    ended_at = _now()
    duration_min = _elapsed_minutes(session["started_at"], ended_at)
    touched = sync_out["touched_files"]
    all_notes = sync_out["generated_notes"]

    # Build crisp, voice-friendly end-of-session recap
    parts = [
        f"Learning Mode is now **OFF** ({duration_min} min session"
        + (f" on **{session['roadmap_name']}**" if session.get("roadmap_name") else "")
        + ")."
    ]
    if touched:
        file_list = ", ".join(f"`{Path(f).name}`" for f in touched[:4])
        extra = f" (+{len(touched) - 4} more)" if len(touched) > 4 else ""
        parts.append(f"Practiced {len(touched)} file(s): {file_list}{extra}.")
    else:
        parts.append("No new code edits were detected during this session.")

    if all_notes:
        note_list = ", ".join(f"**{n['title']}**" for n in all_notes[:4])
        parts.append(f"Updated Obsidian notes: {note_list}.")
    elif touched and not sync_out["obsidian_linked"]:
        parts.append(
            "Link your Obsidian vault in the Learning tab to auto-generate Markdown notes next time."
        )

    if sync_out["new_suggestions"]:
        s0 = sync_out["new_suggestions"][0]
        parts.append(
            f"Looks like you practiced **{s0['topic_name']}** — say `confirm code suggestion` whenever you want to tick it off."
        )

    xp_awarded = 0
    if touched:
        try:
            from services.context import get_ctx, has_ctx

            if has_ctx() and hasattr(get_ctx().memory_store, "award_xp"):
                get_ctx().memory_store.award_xp(SESSION_PRACTICE_XP, reason="Learning Mode study session")
                xp_awarded = SESSION_PRACTICE_XP
        except Exception:
            pass

    summary_text = " ".join(parts)
    with schema.connect() as conn:
        conn.execute(
            "UPDATE learning_sessions SET active = 0, ended_at = ?, summary = ? WHERE id = ?",
            (ended_at, summary_text, int(session["id"])),
        )

    status = get_learning_mode_status()
    status["was_active"] = True
    status["ended_session"] = {
        "id": int(session["id"]),
        "roadmap_name": session.get("roadmap_name") or "All Linked Roadmaps",
        "duration_minutes": duration_min,
        "touched_files": touched,
        "generated_notes": all_notes,
        "new_notes_on_stop": sync_out["new_notes"],
        "xp_awarded": xp_awarded,
        "summary": summary_text,
    }
    status["message"] = summary_text
    return status
