"""Routine scheduling, APScheduler CronTrigger wiring, and timed step alerts."""

from __future__ import annotations

import contextlib
import logging
from datetime import datetime
from typing import Any

from apscheduler.triggers.cron import CronTrigger

LOGGER = logging.getLogger("orbit.routines")
ROUTINE_JOB_PREFIX = "orbit-routine-step-"


def _app():
    import app

    return app


def job_id_for_step(step_id: int) -> str:
    return f"{ROUTINE_JOB_PREFIX}{int(step_id)}"


def unschedule_routine_step(step_id: int) -> None:
    a = _app()
    with contextlib.suppress(Exception):
        a.reminder_scheduler.remove_job(job_id_for_step(step_id))


def unschedule_routine(routine: dict[str, Any] | None) -> None:
    if not routine:
        return
    for step in routine.get("steps") or []:
        unschedule_routine_step(int(step["id"]))


def schedule_routine_step(step: dict[str, Any]) -> bool:
    """Register/update an APScheduler CronTrigger for a single routine step."""
    a = _app()
    step_id = int(step["id"])
    unschedule_routine_step(step_id)
    if not step.get("active", True):
        return False

    # Skip scheduling if course end_date has already passed
    end_raw = step.get("end_date")
    if end_raw:
        try:
            today_d = datetime.now(a.LOCAL_TIMEZONE).date()
            end_d = datetime.strptime(str(end_raw)[:10], "%Y-%m-%d").date()
            if end_d < today_d:
                return False
        except ValueError:
            pass

    try:
        hour, minute = map(int, str(step["time_of_day"]).split(":"))
    except Exception:
        LOGGER.warning("Skipping routine step %s: invalid time_of_day %r", step_id, step.get("time_of_day"))
        return False

    trigger_kwargs: dict[str, Any] = {
        "hour": hour,
        "minute": minute,
        "timezone": a.LOCAL_TIMEZONE,
    }
    if step.get("schedule_type") == "weekdays" and step.get("days_of_week"):
        trigger_kwargs["day_of_week"] = ",".join(step["days_of_week"])

    try:
        if not a.reminder_scheduler.running:
            a.reminder_scheduler.start()
        a.reminder_scheduler.add_job(
            fire_routine_step,
            CronTrigger(**trigger_kwargs),
            args=[step_id],
            id=job_id_for_step(step_id),
            replace_existing=True,
        )
        return True
    except Exception as exc:
        LOGGER.warning("Could not schedule routine step %s: %s", step_id, exc)
        return False


def restore_routine_schedules() -> int:
    """Schedule all active routine steps on startup."""
    a = _app()
    scheduled = 0
    try:
        for step in a.memory_store.list_all_routine_steps(active_only=True):
            if schedule_routine_step(step):
                scheduled += 1
    except Exception as exc:
        LOGGER.warning("Routine schedule restore skipped: %s", exc)
    return scheduled


def fire_routine_step(step_id: int, now: datetime | None = None) -> dict[str, Any]:
    """Deliver a timed routine step alert to the web frontend (if open) or Discord (if closed)."""
    a = _app()
    now_local = (now or datetime.now(a.LOCAL_TIMEZONE)).astimezone(a.LOCAL_TIMEZONE)
    today_iso = now_local.date().isoformat()

    step = a.memory_store.get_routine_step(step_id, target_date=today_iso)
    if step is None or not step.get("active", True):
        unschedule_routine_step(step_id)
        return {"delivered": False, "reason": "inactive_or_missing"}

    # Auto-expire past end_date
    if step.get("end_date"):
        try:
            end_d = datetime.strptime(str(step["end_date"])[:10], "%Y-%m-%d").date()
            if now_local.date() > end_d:
                unschedule_routine_step(step_id)
                return {"delivered": False, "reason": "course_ended"}
        except ValueError:
            pass

    if not step.get("due_today"):
        return {"delivered": False, "reason": "not_due_today"}

    # Never nag if already checked off today!
    if step.get("completed_today"):
        return {"delivered": False, "reason": "already_completed"}

    routine_name = step.get("routine_name") or "Routine"
    notes_part = f" — *{step['notes']}*" if step.get("notes") else ""
    content = (
        f"⏰ **{routine_name}** ({step['time_label']}): Time for **{step['title']}**{notes_part}. "
        f"Reply `done with {step['title']}` once you finish."
    )
    notif_key = f"routine-step-{step_id}-{today_iso}"

    frontend_open = a.is_frontend_active()
    delivered_to: list[str] = []

    if frontend_open:
        active_cid = a.get_active_frontend_chat_id()
        if (
            active_cid
            and a.memory_store.chat_exists(active_cid)
            and not a.memory_store.get_external_session(active_cid)
        ):
            target_chat = active_cid
        else:
            local_ids = a.memory_store.list_local_chat_ids()
            if not local_ids:
                a._ensure_chat_exists(a.DEFAULT_CHAT_ID)
                local_ids = [a.DEFAULT_CHAT_ID]
            target_chat = local_ids[0]
        a.memory_store.add_notification(target_chat, notif_key, content)
        delivered_to.append(target_chat)
        with contextlib.suppress(Exception):
            a._push_reminder_alert({"id": notif_key, "chat_id": target_chat, "text": content}, content)
        return {"delivered": True, "channel": "frontend", "chats": delivered_to, "content": content}

    # Frontend is closed -> deliver to tracked Discord chats (or local fallback if no Discord chats exist)
    discord_chats = a.memory_store.list_external_chats("discord")
    if discord_chats:
        for idx, d_chat in enumerate(discord_chats):
            d_key = notif_key if idx == 0 else f"{notif_key}-d{idx}"
            a.memory_store.add_notification(d_chat["id"], d_key, content)
            delivered_to.append(d_chat["id"])
        return {"delivered": True, "channel": "discord", "chats": delivered_to, "content": content}

    local_ids = a.memory_store.list_local_chat_ids()
    if not local_ids:
        a._ensure_chat_exists(a.DEFAULT_CHAT_ID)
        local_ids = [a.DEFAULT_CHAT_ID]
    a.memory_store.add_notification(local_ids[0], notif_key, content)
    delivered_to.append(local_ids[0])
    return {"delivered": True, "channel": "local_fallback", "chats": delivered_to, "content": content}


def format_today_routines_summary(target_date: str | None = None) -> str:
    """Format today's due routine steps as concise markdown."""
    a = _app()
    steps = a.memory_store.list_today_routine_steps(target_date=target_date)
    if not steps:
        routines = a.memory_store.list_routines()
        if not routines:
            return (
                "You don't have any routines set up yet. Tell me your schedule "
                "(e.g. *'Create a Hair Care routine: shampoo Mon/Wed/Fri at 8 AM, tablet daily at 9 AM'*)."
            )
        return "You have no routine steps scheduled for today. ✅"

    done_cnt = sum(1 for s in steps if s["completed_today"])
    lines = [f"**Today's Routine Schedule** ({done_cnt}/{len(steps)} done):"]
    for s in steps:
        mark = "✅" if s["completed_today"] else "⬜"
        notes = f" — _{s['notes']}_" if s.get("notes") else ""
        lines.append(
            f"- {mark} **{s['time_label']}** · **{s['title']}** ({s['routine_name']} · {s['schedule_label']}){notes}"
        )
    return "\n".join(lines)
