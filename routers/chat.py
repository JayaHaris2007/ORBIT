"""Chat, generation, streaming, and WebSocket routes."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from agent.openrouter import (
    DEFAULT_OPENROUTER_MODEL,
    reset_request_openrouter_config,
    set_request_openrouter_config,
)
from services.auth import ws_authorized
from services.context import AppContext, get_ctx, resolve_ctx
from services.llm import (
    _validate_generate_payload,
    reset_request_ollama_model,
    set_request_ollama_model,
)
from services.reminders import _ensure_chat_exists, _live_reminders
from services.turn_orchestrator import execute_turn, execute_turn_stream
from services.voice_ws import process_agent_turn, transcribe_pcm_bytes

router = APIRouter(tags=["chat"])

# Cap incoming WebSocket text frames and buffered audio to prevent memory exhaustion
MAX_WS_TEXT_CHARS = 64 * 1024
MAX_WS_AUDIO_BYTES = 2 * 1024 * 1024


class ChatPayload(BaseModel):
    message: str
    session_id: str | None = "default"
    openrouter_api_key: str | None = None
    openrouter_model: str | None = None


@router.post("/generate")
@router.post("/api/generate")
async def generate(
    payload: dict[str, Any] = Body(...),
    ctx: AppContext = Depends(get_ctx),
):
    c = resolve_ctx(ctx)
    prompt, _max_new_tokens, chat_id = _validate_generate_payload(payload)
    channel = str(payload.get("channel") or "web")

    try:
        outcome = await execute_turn(prompt, chat_id, channel=channel, ctx=c)
        return {
            "response": outcome.response,
            "spoken_response": outcome.spoken_response,
            "chat_id": outcome.chat_id,
            "messages": c.memory_store.get_messages(outcome.chat_id),
            "provider": outcome.provider,
            "navigate": outcome.navigate,
            "ui_actions": outcome.ui_actions,
        }
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.post("/generate/stream")
@router.post("/api/generate/stream")
async def generate_stream(
    payload: dict[str, Any] = Body(...),
    ctx: AppContext = Depends(get_ctx),
):
    c = resolve_ctx(ctx)
    prompt, _max_new_tokens, chat_id = _validate_generate_payload(payload)

    async def event_generator():
        try:
            queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

            async def _on_token(text: str) -> None:
                if text:
                    await queue.put({"type": "token", "text": text})

            async def _on_reset() -> None:
                await queue.put({"type": "stream_reset"})

            async def _on_done() -> None:
                await queue.put({"type": "stream_done"})

            async def _run() -> None:
                outcome = await execute_turn_stream(
                    prompt,
                    chat_id,
                    channel="web",
                    on_token=_on_token,
                    on_stream_reset=_on_reset,
                    on_stream_done=_on_done,
                    stream_local_tokens=False,
                    ctx=c,
                )
                await queue.put(
                    {
                        "type": "done",
                        "response": outcome.response,
                        "spoken_response": outcome.spoken_response,
                        "chat_id": outcome.chat_id,
                        "messages": c.memory_store.get_messages(outcome.chat_id),
                        "provider": outcome.provider,
                        "navigate": outcome.navigate,
                        "ui_actions": outcome.ui_actions,
                    }
                )
                await queue.put(None)

            task = asyncio.create_task(_run())
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        break
                    yield f"data: {json.dumps(event)}\n\n"
                await task
            finally:
                if not task.done():
                    task.cancel()
        except Exception as err:
            logging.getLogger("orbit007").warning("Stream error in chat route: %s", err)
            yield f"data: {json.dumps({'type': 'error', 'error': str(err)})}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/api/chat")
async def api_chat(payload: ChatPayload):
    if not payload.message or not payload.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    if payload.openrouter_api_key:
        tokens = set_request_openrouter_config(payload.openrouter_api_key, payload.openrouter_model)
        try:
            return await process_agent_turn(payload.message, payload.session_id or "default")
        finally:
            reset_request_openrouter_config(tokens)
    return await process_agent_turn(payload.message, payload.session_id or "default")


@router.websocket("/ws")
async def websocket_agent_endpoint(
    websocket: WebSocket,
    ctx: AppContext = Depends(get_ctx),
):
    c = resolve_ctx(ctx)
    auth_fn = c.ws_authorized or ws_authorized
    if not await auth_fn(websocket):
        return
    await c.ws_manager.connect(websocket)
    _ensure_chat_exists(c.default_chat_id)
    current_chat_id = c.default_chat_id
    # Never accept API keys via URL query parameters (prevents leaking keys into server/proxy logs)
    ws_openrouter_key: str | None = None
    ws_openrouter_model: str | None = None
    ws_ollama_model: str | None = None
    stt_fn = c.transcribe_pcm_bytes or transcribe_pcm_bytes
    try:
        await websocket.send_json(
            {
                "type": "connected",
                "reminders": _live_reminders(),
                "history": c.memory_store.get_messages(current_chat_id)[-20:],
                "chat_id": current_chat_id,
            }
        )

        async def _ws_on_token(text: str) -> None:
            await websocket.send_json({"type": "token", "text": text})

        async def _ws_on_reset() -> None:
            await websocket.send_json({"type": "stream_reset"})

        async def _ws_on_done() -> None:
            await websocket.send_json({"type": "stream_done"})

        async def _run_and_send_turn(text: str) -> None:
            await websocket.send_json({"type": "status", "state": "thinking"})
            tokens = set_request_openrouter_config(ws_openrouter_key, ws_openrouter_model)
            ollama_tok = set_request_ollama_model(ws_ollama_model)
            try:
                result = await process_agent_turn(
                    text,
                    session_id=current_chat_id,
                    chat_id=current_chat_id,
                    on_token=_ws_on_token,
                    on_stream_reset=_ws_on_reset,
                    on_stream_done=_ws_on_done,
                )
            finally:
                reset_request_ollama_model(ollama_tok)
                reset_request_openrouter_config(tokens)
            await websocket.send_json(result)

        audio_buffer = bytearray()
        while True:
            packet = await websocket.receive()
            if packet.get("bytes"):
                pcm_bytes = packet["bytes"]
                if len(pcm_bytes) > MAX_WS_AUDIO_BYTES:
                    await websocket.send_json({"type": "error", "error": "Binary payload exceeds 2 MB limit"})
                    continue
                if len(pcm_bytes) >= 16000:
                    transcript = await asyncio.to_thread(stt_fn, pcm_bytes)
                    if transcript and transcript.strip():
                        await websocket.send_json({"type": "transcript", "text": transcript})
                        await _run_and_send_turn(transcript)
                else:
                    if len(audio_buffer) + len(pcm_bytes) > MAX_WS_AUDIO_BYTES:
                        audio_buffer.clear()
                        await websocket.send_json({"type": "error", "error": "Audio buffer limit exceeded"})
                        continue
                    audio_buffer.extend(pcm_bytes)
                    if len(audio_buffer) >= 64000:
                        data_to_transcribe = bytes(audio_buffer)
                        audio_buffer.clear()
                        transcript = await asyncio.to_thread(stt_fn, data_to_transcribe)
                        if transcript and transcript.strip():
                            await websocket.send_json({"type": "transcript", "text": transcript})
                            await _run_and_send_turn(transcript)

            elif packet.get("text"):
                raw_text = packet["text"]
                if len(raw_text) > MAX_WS_TEXT_CHARS:
                    await websocket.send_json({"type": "error", "error": "Text frame exceeds size limit"})
                    continue
                try:
                    payload = json.loads(raw_text)
                except json.JSONDecodeError:
                    payload = {"message": raw_text}

                msg_type = payload.get("type")
                if "openrouter_api_key" in payload:
                    raw_orkey = payload.get("openrouter_api_key")
                    ws_openrouter_key = (
                        raw_orkey.strip() if isinstance(raw_orkey, str) and raw_orkey.strip() else None
                    )
                if "openrouter_model" in payload:
                    raw_ormodel = payload.get("openrouter_model")
                    ws_openrouter_model = (
                        raw_ormodel.strip() if isinstance(raw_ormodel, str) and raw_ormodel.strip() else None
                    )
                if "ollama_model" in payload:
                    raw_omodel = payload.get("ollama_model")
                    ws_ollama_model = (
                        raw_omodel.strip() if isinstance(raw_omodel, str) and raw_omodel.strip() else None
                    )

                if msg_type == "ping":
                    await websocket.send_json({"type": "pong"})
                    continue
                if msg_type == "set_ollama_model":
                    await websocket.send_json(
                        {
                            "type": "ollama_model_set",
                            "model": ws_ollama_model or c.ollama_model,
                        }
                    )
                    continue
                if msg_type == "set_openrouter_config":
                    await websocket.send_json(
                        {
                            "type": "openrouter_config_set",
                            "active": bool(ws_openrouter_key),
                            "model": ws_openrouter_model
                            or os.environ.get("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL),
                        }
                    )
                    continue
                if msg_type == "set_chat":
                    req_cid = payload.get("chat_id")
                    if req_cid and c.memory_store.chat_exists(req_cid):
                        current_chat_id = req_cid
                    else:
                        current_chat_id = c.default_chat_id
                    await websocket.send_json(
                        {
                            "type": "chat_set",
                            "chat_id": current_chat_id,
                            "history": c.memory_store.get_messages(current_chat_id)[-20:],
                        }
                    )
                    continue
                if msg_type == "end_audio":
                    if len(audio_buffer) >= 3200:
                        data_to_transcribe = bytes(audio_buffer)
                        audio_buffer.clear()
                        transcript = await asyncio.to_thread(stt_fn, data_to_transcribe)
                        if transcript and transcript.strip():
                            await websocket.send_json({"type": "transcript", "text": transcript})
                            await _run_and_send_turn(transcript)
                    else:
                        audio_buffer.clear()
                    continue

                user_msg = payload.get("message") or payload.get("text") or ""
                msg_chat_id = payload.get("chat_id")
                if msg_chat_id is not None:
                    if msg_chat_id and c.memory_store.chat_exists(msg_chat_id):
                        current_chat_id = msg_chat_id
                    else:
                        current_chat_id = c.default_chat_id

                if user_msg.strip():
                    await _run_and_send_turn(user_msg)
    except WebSocketDisconnect:
        logging.getLogger("orbit007").info("WebSocket client disconnected")
    except Exception as exc:
        logging.getLogger("orbit007").warning("WebSocket error: %s", exc)
        try:
            await websocket.send_json({"type": "error", "error": str(exc)})
        except Exception:
            c.logger.debug("Suppressed error (routers/chat.py ws)", exc_info=True)
    finally:
        c.ws_manager.disconnect(websocket)
