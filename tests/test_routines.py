"""Tests for the Routines system: DB schedules, REST API, CronTrigger alerts, agent tools, and chat integration."""

from datetime import datetime

from fastapi.testclient import TestClient

import app
from agent.confirm import ConfirmationManager
from agent.loop import _build_initial_messages
from agent.tools import ToolContext, validate_and_execute_tool
from services import routines as routine_svc


def test_routine_schedule_math_weekdays_interval_and_course_end(temp_db):
    routine = temp_db.create_routine(
        name="Hair Care Routine",
        description="Dermatologist prescription for dandruff & hair fall",
        steps=[
            {
                "title": "Anti-dandruff Shampoo",
                "time_of_day": "8:00 AM",
                "schedule_type": "weekdays",
                "days_of_week": ["Monday", "Wednesday", "Friday"],
                "notes": "Leave on scalp for 5 minutes",
                "start_date": "2026-11-23",  # Monday
            },
            {
                "title": "Hair Fall Tablet",
                "time_of_day": "9 AM",
                "schedule_type": "daily",
                "notes": "After breakfast",
                "start_date": "2026-11-23",
                "duration_days": 5,  # Ends 2026-11-27
            },
            {
                "title": "Scalp Lotion",
                "time_of_day": "10:00 PM",
                "schedule_type": "interval",
                "interval_days": 2,
                "notes": "Apply before sleep",
                "start_date": "2026-11-23",
            },
        ],
    )
    assert routine["name"] == "Hair Care Routine"
    assert len(routine["steps"]) == 3

    # Monday 2026-11-23 -> all 3 due (shampoo=Mon, tablet=daily, lotion=day 0 of interval 2)
    mon_steps = temp_db.list_today_routine_steps(target_date="2026-11-23")
    assert [s["title"] for s in mon_steps] == [
        "Anti-dandruff Shampoo",
        "Hair Fall Tablet",
        "Scalp Lotion",
    ]

    # Tuesday 2026-11-24 -> ONLY Hair Fall Tablet due (shampoo is MWF, lotion is alternate days)
    tue_steps = temp_db.list_today_routine_steps(target_date="2026-11-24")
    assert [s["title"] for s in tue_steps] == ["Hair Fall Tablet"]

    # Wednesday 2026-11-25 -> all 3 due again
    wed_steps = temp_db.list_today_routine_steps(target_date="2026-11-25")
    assert len(wed_steps) == 3

    # Saturday 2026-11-28 -> Hair Fall Tablet course ended on 2026-11-27, shampoo not Sat, lotion day 5 (odd)
    sat_steps = temp_db.list_today_routine_steps(target_date="2026-11-28")
    assert sat_steps == []


def test_routines_rest_api_crud_and_toggle_xp(temp_db):
    client = TestClient(app.app)

    create_resp = client.post(
        "/api/routines",
        json={
            "name": "Hair Care Routine",
            "description": "Dermatologist plan",
            "steps": [
                {
                    "title": "Ketoconazole Shampoo",
                    "time_of_day": "08:00",
                    "schedule_type": "weekdays",
                    "days_of_week": ["mon", "wed", "fri"],
                    "notes": "Leave 5 mins",
                }
            ],
        },
    )
    assert create_resp.status_code == 200
    routine = create_resp.json()["routine"]
    rid = routine["id"]

    # Add a daily step
    add_resp = client.post(
        f"/api/routines/{rid}/steps",
        json={
            "title": "Biotin Tablet",
            "time_of_day": "9:30 AM",
            "schedule_type": "daily",
            "notes": "After breakfast",
            "duration_days": 30,
        },
    )
    assert add_resp.status_code == 200
    tablet_step = add_resp.json()["step"]
    assert tablet_step["time_of_day"] == "09:30"
    assert tablet_step["days_remaining"] == 30

    # Toggle tablet done -> awards XP
    before_xp = temp_db.get_gamification()["xp"]
    tog_resp = client.post(f"/api/routines/steps/{tablet_step['id']}/toggle", json={"completed": True})
    assert tog_resp.status_code == 200
    assert tog_resp.json()["step"]["completed_today"] is True
    assert tog_resp.json()["gamification"]["xp"] == before_xp + 10

    # Today endpoint reports it completed
    today_resp = client.get("/api/routines/today")
    assert today_resp.status_code == 200
    assert today_resp.json()["completed"] >= 1

    # Delete routine cleans up cleanly
    del_resp = client.delete(f"/api/routines/{rid}")
    assert del_resp.status_code == 200
    assert client.get("/api/routines").json()["routines"] == []


def test_routine_step_alerts_respect_frontend_open_and_skip_completed(temp_db):
    web_chat = temp_db.create_chat()
    discord_chat = temp_db.get_or_create_external_chat("discord", "11223344")
    routine = temp_db.create_routine(
        name="Hair Care",
        steps=[
            {
                "title": "Night Scalp Lotion",
                "time_of_day": "22:00",
                "schedule_type": "daily",
                "notes": "Apply gently",
                "start_date": "2026-11-28",
            }
        ],
    )
    step_id = routine["steps"][0]["id"]
    fire_time = datetime(2026, 11, 28, 22, 0, tzinfo=app.LOCAL_TIMEZONE)

    # 1. Frontend open -> delivers ONLY to frontend
    app.mark_frontend_active(client_id="win-1", chat_id=web_chat["id"])
    res_web = routine_svc.fire_routine_step(step_id, now=fire_time)
    assert res_web["delivered"] is True
    assert res_web["channel"] == "frontend"
    assert len(temp_db.list_notifications(web_chat["id"], after_id=0)) == 1
    assert temp_db.list_notifications(discord_chat["id"], after_id=0) == []

    # 2. Frontend closed -> delivers ONLY to Discord
    app.mark_frontend_inactive()
    res_disc = routine_svc.fire_routine_step(step_id, now=fire_time)
    assert res_disc["delivered"] is True
    assert res_disc["channel"] == "discord"
    assert len(temp_db.list_notifications(discord_chat["id"], after_id=0)) == 1

    # 3. Already checked off today -> does NOT nag!
    temp_db.set_routine_step_completion(step_id, log_date="2026-11-28", completed=True)
    res_skip = routine_svc.fire_routine_step(step_id, now=fire_time)
    assert res_skip["delivered"] is False
    assert res_skip["reason"] == "already_completed"


def test_agent_routine_tools_and_confirmation_flow(temp_db):
    chat_id = temp_db.create_chat()["id"]
    confirm_mgr = ConfirmationManager()
    ctx = ToolContext(deps=app.agent_deps, chat_id=chat_id, confirm_mgr=confirm_mgr)

    # 1. Create a full multi-step prescription routine in one tool call
    res = validate_and_execute_tool(
        "create_routine",
        {
            "name": "Hair Care Routine",
            "description": "Dermatologist plan",
            "steps": [
                {
                    "title": "Anti-dandruff Shampoo",
                    "time_of_day": "8:00 AM",
                    "schedule_type": "weekdays",
                    "days_of_week": ["mon", "wed", "fri"],
                    "notes": "Leave 5 mins",
                },
                {
                    "title": "Hair Tablet",
                    "time_of_day": "9:00 AM",
                    "schedule_type": "daily",
                    "notes": "After breakfast",
                    "duration_days": 30,
                },
            ],
        },
        ctx,
    )
    assert res["status"] == "ok"
    assert res["routine"]["step_count"] == 2
    assert any(a.get("type") == "refresh" and "routines" in (a.get("sections") or []) for a in ctx.ui_actions)

    # 2. Add another step to the same routine by fuzzy name
    res_add = validate_and_execute_tool(
        "add_routine_step",
        {
            "routine": "Hair Care",
            "title": "Scalp Lotion",
            "time_of_day": "10:00 PM",
            "schedule_type": "daily",
            "notes": "Before sleep",
        },
        ctx,
    )
    assert res_add["status"] == "ok"
    assert res_add["step"]["time"] == "10:00 PM"

    # 3. Complete a step via agent tool
    res_done = validate_and_execute_tool("complete_routine_step", {"step": "Hair Tablet"}, ctx)
    assert res_done["status"] == "ok"
    assert res_done["step"]["completed_today"] is True

    # 4. List routines & verify chat/briefing/workspace snapshot integration
    listed = validate_and_execute_tool("list_routines", {"today_only": True}, ctx)
    assert listed["status"] == "ok"
    assert any(s["title"] == "Scalp Lotion" for s in listed["today_steps"])

    # Natural chat completion ("done with Scalp Lotion") works deterministically
    chat_done = app._handle_local_command("done with Scalp Lotion", chat_id)
    assert chat_done is not None
    assert chat_done[1] == "local-routines"
    assert "Scalp Lotion" in chat_done[0]

    # Direct listing & daily briefing include routines
    list_cmd = app._handle_local_command("show my routines", chat_id)
    assert list_cmd is not None and list_cmd[1] == "local-routines"
    brief_cmd = app._handle_local_command("what's on my plate", chat_id)
    assert brief_cmd is not None and "Routines" in brief_cmd[0]

    # Live planning snapshot includes today's routine steps
    msgs = _build_initial_messages("plan my next day and routine", [], [], app.agent_deps)
    assert "Today's scheduled routine steps:" in msgs[0]["content"]
    assert "Scalp Lotion" in msgs[0]["content"]

    # 5. Destructive delete_routine requires confirmation
    del_req = validate_and_execute_tool("delete_routine", {"routine": "Hair Care Routine"}, ctx)
    assert del_req["status"] == "needs_confirmation"
    handled, reply, actions = confirm_mgr.check_and_handle(chat_id, "yes", app.agent_deps)
    assert handled is True
    assert "deleted" in reply.lower()
    assert temp_db.list_routines() == []
