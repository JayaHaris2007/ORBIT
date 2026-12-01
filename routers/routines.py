"""REST API routes for Routines (grouped day/time schedules with adherence check-off)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel

from services import routines as routine_svc

router = APIRouter(prefix="/api/routines", tags=["routines"])


def _app():
    import app

    return app


class RoutineStepCreate(BaseModel):
    title: str
    time_of_day: str = "09:00"
    schedule_type: str = ""
    days_of_week: Optional[Any] = None
    interval_days: int = 1
    notes: str = ""
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    duration_days: Optional[int] = None


class RoutineStepUpdate(BaseModel):
    title: Optional[str] = None
    notes: Optional[str] = None
    time_of_day: Optional[str] = None
    schedule_type: Optional[str] = None
    days_of_week: Optional[Any] = None
    interval_days: Optional[int] = None
    end_date: Optional[str] = None
    clear_end_date: bool = False
    active: Optional[bool] = None


class RoutineCreate(BaseModel):
    name: str
    description: str = ""
    icon: str = "CalendarClock"
    steps: Optional[list[dict[str, Any]]] = None


class RoutineUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    icon: Optional[str] = None
    active: Optional[bool] = None


@router.get("")
def api_list_routines(
    include_inactive: bool = Query(False),
    date: Optional[str] = Query(None),
):
    a = _app()
    routines = a.memory_store.list_routines(include_inactive=include_inactive, target_date=date)
    today_steps = a.memory_store.list_today_routine_steps(target_date=date)
    return {"routines": routines, "today_steps": today_steps}


@router.get("/today")
def api_today_routine_steps(date: Optional[str] = Query(None)):
    a = _app()
    steps = a.memory_store.list_today_routine_steps(target_date=date)
    return {
        "steps": steps,
        "total": len(steps),
        "completed": sum(1 for s in steps if s["completed_today"]),
    }


@router.post("")
def api_create_routine(payload: RoutineCreate):
    a = _app()
    try:
        created = a.memory_store.create_routine(
            name=payload.name,
            description=payload.description,
            icon=payload.icon,
            steps=payload.steps,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for step in created.get("steps") or []:
        routine_svc.schedule_routine_step(step)
    return {"routine": created}


@router.patch("/{routine_id}")
def api_update_routine(routine_id: int, payload: RoutineUpdate):
    a = _app()
    try:
        updated = a.memory_store.update_routine(
            routine_id,
            name=payload.name,
            description=payload.description,
            icon=payload.icon,
            active=payload.active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail="Routine not found")
    for step in updated.get("steps") or []:
        if updated["active"] and step["active"]:
            routine_svc.schedule_routine_step(step)
        else:
            routine_svc.unschedule_routine_step(int(step["id"]))
    return {"routine": updated}


@router.delete("/{routine_id}")
def api_delete_routine(routine_id: int):
    a = _app()
    existing = a.memory_store.get_routine(routine_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Routine not found")
    routine_svc.unschedule_routine(existing)
    a.memory_store.delete_routine(routine_id)
    return {"deleted": True, "id": routine_id}


@router.post("/{routine_id}/steps")
def api_add_routine_step(routine_id: int, payload: RoutineStepCreate):
    a = _app()
    try:
        step = a.memory_store.add_routine_step(
            routine_id,
            title=payload.title,
            time_of_day=payload.time_of_day,
            schedule_type=payload.schedule_type,
            days_of_week=payload.days_of_week,
            interval_days=payload.interval_days,
            notes=payload.notes,
            start_date=payload.start_date,
            end_date=payload.end_date,
            duration_days=payload.duration_days,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    routine_svc.schedule_routine_step(step)
    return {"step": step, "routine": a.memory_store.get_routine(routine_id)}


@router.patch("/steps/{step_id}")
def api_update_routine_step(step_id: int, payload: RoutineStepUpdate):
    a = _app()
    try:
        step = a.memory_store.update_routine_step(
            step_id,
            title=payload.title,
            notes=payload.notes,
            time_of_day=payload.time_of_day,
            schedule_type=payload.schedule_type,
            days_of_week=payload.days_of_week,
            interval_days=payload.interval_days,
            end_date=payload.end_date,
            clear_end_date=payload.clear_end_date,
            active=payload.active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if step is None:
        raise HTTPException(status_code=404, detail="Routine step not found")
    routine_svc.schedule_routine_step(step)
    return {"step": step}


@router.delete("/steps/{step_id}")
def api_delete_routine_step(step_id: int):
    a = _app()
    routine_svc.unschedule_routine_step(step_id)
    if not a.memory_store.delete_routine_step(step_id):
        raise HTTPException(status_code=404, detail="Routine step not found")
    return {"deleted": True, "id": step_id}


@router.post("/steps/{step_id}/toggle")
def api_toggle_routine_step(step_id: int, payload: dict[str, Any] = Body(default=None)):
    a = _app()
    body = payload if isinstance(payload, dict) else {}
    log_date = body.get("date")
    existing = a.memory_store.get_routine_step(step_id, target_date=log_date)
    if existing is None:
        raise HTTPException(status_code=404, detail="Routine step not found")
    completed = bool(body["completed"]) if "completed" in body else (not existing["completed_today"])
    try:
        updated = a.memory_store.set_routine_step_completion(
            step_id,
            log_date=log_date,
            completed=completed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"step": updated, "gamification": a.memory_store.get_gamification()}
