"""OpenRouter REST client & schema adapter for ORBIT (Free Models API).

Follows https://openrouter.ai/docs/quickstart using OpenRouter's OpenAI-compatible
`/api/v1/chat/completions` endpoint with `openrouter/free` and `:free` models,
supporting synchronous calls, SSE token streaming, native tool calling, transient
retries, automatic fallback to `openrouter/free`, and live free-model discovery.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import AsyncGenerator
from typing import Any

import aiohttp

log = logging.getLogger("orbit007.openrouter")

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

# OpenRouter's Free Models Router automatically picks an available zero-cost model
# that supports the requested features (including tool calling).
DEFAULT_OPENROUTER_MODEL = "openrouter/free"
FALLBACK_OPENROUTER_MODELS = ("openrouter/free",)
TRANSIENT_HTTP_STATUSES = {429, 500, 502, 503, 504}

# Circuit breaker for dead (404) or rate-limited (429) free model slugs so subsequent
# rounds and turns route directly to `openrouter/free` with zero wasted latency.
_FAILED_MODEL_TTL_SECONDS = 300.0
_failed_models_lock = threading.Lock()
_failed_models: dict[str, float] = {}

# Loop-scoped persistent aiohttp sessions for OpenRouter streaming (avoids TLS handshake per round)
_OPENROUTER_HTTP_SESSIONS: dict[asyncio.AbstractEventLoop, aiohttp.ClientSession] = {}


def _get_openrouter_http_session() -> aiohttp.ClientSession:
    loop = asyncio.get_running_loop()
    sess = _OPENROUTER_HTTP_SESSIONS.get(loop)
    if sess is None or sess.closed:
        sess = aiohttp.ClientSession()
        _OPENROUTER_HTTP_SESSIONS[loop] = sess
    return sess


async def close_openrouter_sessions() -> None:
    """Close persistent OpenRouter aiohttp sessions across event loops."""
    sessions = list(_OPENROUTER_HTTP_SESSIONS.values())
    _OPENROUTER_HTTP_SESSIONS.clear()
    for sess in sessions:
        if not sess.closed:
            with contextlib.suppress(Exception):
                await sess.close()


def _mark_model_failed(model_id: str) -> None:
    clean = (model_id or "").strip()
    if not clean or clean == DEFAULT_OPENROUTER_MODEL:
        return
    with _failed_models_lock:
        _failed_models[clean] = time.monotonic() + _FAILED_MODEL_TTL_SECONDS


def _is_model_temporarily_failed(model_id: str) -> bool:
    clean = (model_id or "").strip()
    if not clean or clean == DEFAULT_OPENROUTER_MODEL:
        return False
    now = time.monotonic()
    with _failed_models_lock:
        until = _failed_models.get(clean)
        if until is None:
            return False
        if now >= until:
            _failed_models.pop(clean, None)
            return False
        return True


def clear_failed_models_cache() -> None:
    """Reset the OpenRouter dead-model circuit breaker (useful in tests or after manual refresh)."""
    with _failed_models_lock:
        _failed_models.clear()


CURATED_FREE_MODELS: tuple[dict[str, Any], ...] = (
    {
        "id": "openrouter/free",
        "name": "OpenRouter Free Auto-Router (Recommended)",
        "context_length": 200000,
        "supports_tools": True,
        "is_free": True,
    },
    {
        "id": "meta-llama/llama-3.3-70b-instruct:free",
        "name": "Meta: Llama 3.3 70B Instruct (free)",
        "context_length": 131072,
        "supports_tools": True,
        "is_free": True,
    },
    {
        "id": "mistralai/mistral-small-3.1-24b-instruct:free",
        "name": "Mistral: Small 3.1 24B Instruct (free)",
        "context_length": 128000,
        "supports_tools": True,
        "is_free": True,
    },
    {
        "id": "qwen/qwen3-coder:free",
        "name": "Qwen: Qwen3 Coder (free)",
        "context_length": 262000,
        "supports_tools": True,
        "is_free": True,
    },
    {
        "id": "deepseek/deepseek-r1-0528:free",
        "name": "DeepSeek: R1 0528 (free)",
        "context_length": 163840,
        "supports_tools": False,
        "is_free": True,
    },
)

_MODELS_CACHE_TTL_SECONDS = 600.0
_models_cache: dict[str, Any] = {"fetched_at": 0.0, "models": []}

# Per-request contextvars so web/WS users can supply their own OpenRouter key
_request_openrouter_key: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_openrouter_key", default=None
)
_request_openrouter_model: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_openrouter_model", default=None
)


def set_request_openrouter_config(
    api_key: str | None,
    model: str | None = None,
) -> tuple[contextvars.Token[str | None], contextvars.Token[str | None]]:
    """Bind per-request OpenRouter credentials into the current execution context."""
    clean_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
    clean_model = model.strip() if isinstance(model, str) and model.strip() else None
    tok_key = _request_openrouter_key.set(clean_key)
    tok_model = _request_openrouter_model.set(clean_model)
    return tok_key, tok_model


def reset_request_openrouter_config(
    tokens: tuple[contextvars.Token[str | None], contextvars.Token[str | None]],
) -> None:
    """Restore previous per-request OpenRouter credentials."""
    tok_key, tok_model = tokens
    _request_openrouter_key.reset(tok_key)
    _request_openrouter_model.reset(tok_model)


def get_active_openrouter_config() -> tuple[str | None, str]:
    """Return `(api_key, model)` if OpenRouter should be used for the current request.

    Priority:
      1. Per-request key supplied by the UI (`X-OpenRouter-Api-Key` / WS payload).
      2. Server-level `OPENROUTER_API_KEY` when `LLM_BACKEND=openrouter`.
    """
    req_key = _request_openrouter_key.get()
    req_model = _request_openrouter_model.get()
    default_model = (
        os.environ.get("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
    )

    if req_key:
        return req_key, req_model or default_model

    backend = os.environ.get("LLM_BACKEND", "ollama").strip().lower()
    env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if backend == "openrouter" and env_key:
        return env_key, req_model or default_model

    return None, req_model or default_model


def is_openrouter_active() -> bool:
    """Return True when the current request or server config targets OpenRouter."""
    api_key, _ = get_active_openrouter_config()
    return bool(api_key)


def _build_openrouter_headers(api_key: str, *, stream: bool = False) -> dict[str, str]:
    site_url = (
        os.environ.get("OPENROUTER_SITE_URL", "http://localhost:5173").strip() or "http://localhost:5173"
    )
    app_name = os.environ.get("OPENROUTER_APP_NAME", "ORBIT Assistant").strip() or "ORBIT Assistant"
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream" if stream else "application/json",
        "HTTP-Referer": site_url,
        "X-Title": app_name,
    }


def convert_tools_to_openrouter(ollama_tools: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Normalize Ollama/OpenAI tool definitions for OpenRouter `/api/v1/chat/completions`."""
    if not ollama_tools:
        return None
    normalized: list[dict[str, Any]] = []
    for item in ollama_tools:
        if not isinstance(item, dict):
            continue
        fn = item.get("function")
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        params = fn.get("parameters")
        if not isinstance(params, dict):
            params = {"type": "object", "properties": {}}
        normalized.append(
            {
                "type": "function",
                "function": {
                    "name": fn["name"],
                    "description": fn.get("description", ""),
                    "parameters": params,
                },
            }
        )
    return normalized or None


def convert_messages_to_openrouter(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert internal ORBIT/Ollama chat messages into OpenAI/OpenRouter message schema.

    Ensures assistant `tool_calls` carry stringified JSON arguments and unique `id`
    values, and pairs subsequent `role: "tool"` messages with their `tool_call_id`.
    """
    converted: list[dict[str, Any]] = []
    pending_tool_ids: list[tuple[str, str]] = []  # (tool_name, call_id)
    call_counter = 0

    for msg in messages:
        role = msg.get("role", "user")
        content = msg.get("content")
        text_content = "" if content is None else str(content)

        if role in ("system", "user"):
            converted.append({"role": role, "content": text_content})
            continue

        if role == "assistant":
            out_msg: dict[str, Any] = {"role": "assistant", "content": text_content}
            raw_calls = msg.get("tool_calls") or []
            if raw_calls:
                formatted_calls: list[dict[str, Any]] = []
                for call in raw_calls:
                    fn = call.get("function") if isinstance(call, dict) else None
                    if not isinstance(fn, dict) or not fn.get("name"):
                        continue
                    call_counter += 1
                    call_id = str(call.get("id") or f"call_{call_counter}")
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        args_str = args
                    else:
                        args_str = json.dumps(args if isinstance(args, dict) else {})
                    formatted_calls.append(
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": fn["name"],
                                "arguments": args_str,
                            },
                        }
                    )
                    pending_tool_ids.append((str(fn["name"]), call_id))
                if formatted_calls:
                    out_msg["tool_calls"] = formatted_calls
                    if not text_content:
                        out_msg["content"] = None
            converted.append(out_msg)
            continue

        if role == "tool":
            tool_name = str(msg.get("tool_name") or msg.get("name") or "tool")
            call_id = str(msg.get("tool_call_id") or "")
            if not call_id:
                # Match oldest pending call for this tool name (or oldest pending call overall)
                matched_idx = next(
                    (i for i, (name, _) in enumerate(pending_tool_ids) if name == tool_name),
                    0 if pending_tool_ids else -1,
                )
                if matched_idx >= 0:
                    _, call_id = pending_tool_ids.pop(matched_idx)
                else:
                    call_counter += 1
                    call_id = f"call_{call_counter}"
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": tool_name,
                    "content": text_content,
                }
            )

    return converted or [{"role": "user", "content": "Hello"}]


def _build_openrouter_payload(
    messages: list[dict[str, Any]],
    *,
    model: str,
    tools: list[dict[str, Any]] | None = None,
    max_tokens: int = 512,
    stream: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": convert_messages_to_openrouter(messages),
        "temperature": 0.2,
        "max_tokens": max(64, int(max_tokens or 512)),
        "stream": stream,
    }
    or_tools = convert_tools_to_openrouter(tools)
    if or_tools:
        payload["tools"] = or_tools
    return payload


def _parse_tool_arguments(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str) and raw_args.strip():
        try:
            parsed = json.loads(raw_args)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _extract_choice_message(choice: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Extract text and normalized Ollama-style tool_calls from an OpenRouter choice."""
    msg = choice.get("message") or {}
    content = msg.get("content") or ""
    if isinstance(content, list):
        # Some multimodal OpenRouter providers return content blocks
        content = "".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    tool_calls: list[dict[str, Any]] = []
    for raw_call in msg.get("tool_calls") or []:
        if not isinstance(raw_call, dict):
            continue
        fn = raw_call.get("function") or {}
        name = fn.get("name", "")
        if not name:
            continue
        normalized_call: dict[str, Any] = {
            "function": {
                "name": name,
                "arguments": _parse_tool_arguments(fn.get("arguments")),
            }
        }
        if raw_call.get("id"):
            normalized_call["id"] = str(raw_call["id"])
        tool_calls.append(normalized_call)
    return str(content), tool_calls


def _is_tools_unsupported_error(status: int, body: str) -> bool:
    if status not in (400, 404, 422):
        return False
    low = (body or "").lower()
    return ("tool" in low or "function" in low) and any(
        hint in low for hint in ("not support", "unsupported", "does not support", "no endpoints found")
    )


def _format_openrouter_error(status: int, body: str) -> str:
    try:
        err_json = json.loads(body)
        err_obj = err_json.get("error")
        if isinstance(err_obj, dict):
            msg = err_obj.get("message") or body[:200]
            meta_raw = (err_obj.get("metadata") or {}).get("raw")
            if meta_raw and str(meta_raw) not in str(msg):
                msg = f"{msg} ({str(meta_raw)[:120]})"
        else:
            msg = str(err_obj or body[:200])
    except Exception:
        msg = body[:200]
    if status in (400, 401, 403):
        return f"OpenRouter API authentication/request error ({status}): {msg}"
    if status == 402:
        return f"OpenRouter API insufficient credits (402 — switch to a `:free` model or `openrouter/free`): {msg}"
    if status == 429:
        return f"OpenRouter API rate limit exceeded (429): {msg}"
    return f"OpenRouter API HTTP error ({status}): {msg}"


def _candidate_models(primary_model: str) -> list[str]:
    primary = (primary_model or DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
    models: list[str] = []
    if not _is_model_temporarily_failed(primary):
        models.append(primary)
    else:
        log.debug("Skipping recently unavailable OpenRouter model %s; routing to fallback.", primary)
    for fb in FALLBACK_OPENROUTER_MODELS:
        if fb not in models:
            models.append(fb)
    if not models:
        models.append(primary)
    return models


def openrouter_chat_request(
    messages: list[dict[str, Any]],
    api_key: str,
    model: str = DEFAULT_OPENROUTER_MODEL,
    tools: list[dict[str, Any]] | None = None,
    timeout: float = 60.0,
    max_tokens: int = 512,
) -> dict[str, Any]:
    """Execute a synchronous OpenRouter chat completion request with retry & fallback."""
    headers = _build_openrouter_headers(api_key, stream=False)
    candidates_list = _candidate_models(model)
    last_error: RuntimeError | None = None
    raw: dict[str, Any] | None = None
    used_model = candidates_list[0]

    for idx, candidate_model in enumerate(candidates_list):
        use_tools = tools
        for attempt in range(2):
            payload = _build_openrouter_payload(
                messages,
                model=candidate_model,
                tools=use_tools,
                max_tokens=max_tokens,
                stream=False,
            )
            data = json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                OPENROUTER_API_URL,
                data=data,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = json.loads(resp.read().decode("utf-8"))
                used_model = raw.get("model") or candidate_model
                break
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                last_error = RuntimeError(_format_openrouter_error(exc.code, body))
                if use_tools and _is_tools_unsupported_error(exc.code, body):
                    log.info(
                        "OpenRouter model %s does not support tools; retrying without tools.",
                        candidate_model,
                    )
                    use_tools = None
                    continue
                if exc.code in TRANSIENT_HTTP_STATUSES and attempt == 0:
                    log.warning(
                        "OpenRouter %s returned %d, retrying shortly...",
                        candidate_model,
                        exc.code,
                    )
                    time.sleep(0.8)
                    continue
                if exc.code in (*TRANSIENT_HTTP_STATUSES, 404) and idx + 1 < len(candidates_list):
                    if exc.code in (404, 429):
                        _mark_model_failed(candidate_model)
                    log.warning(
                        "OpenRouter %s failed (%d); falling back to %s",
                        candidate_model,
                        exc.code,
                        candidates_list[idx + 1],
                    )
                    break
                raise last_error from exc
            except Exception as exc:
                raise RuntimeError(f"OpenRouter API connection failed: {exc}") from exc
        if raw is not None:
            break

    if raw is None:
        raise last_error or RuntimeError("OpenRouter API request failed.")

    if "error" in raw and not raw.get("choices"):
        err_msg = (
            raw["error"].get("message") if isinstance(raw["error"], dict) else str(raw["error"])
        ) or "Unknown error"
        raise RuntimeError(f"OpenRouter API error: {err_msg}")

    choices = raw.get("choices") or []
    if not choices:
        return {"message": {"role": "assistant", "content": ""}, "done": True}

    text, tool_calls = _extract_choice_message(choices[0])
    msg: dict[str, Any] = {"role": "assistant", "content": text}
    if tool_calls:
        msg["tool_calls"] = tool_calls

    usage = raw.get("usage") or {}
    return {
        "message": msg,
        "done": True,
        "model": used_model,
        "prompt_eval_count": usage.get("prompt_tokens", 0),
        "eval_count": usage.get("completion_tokens", 0),
    }


async def openrouter_chat_stream(
    messages: list[dict[str, Any]],
    api_key: str,
    model: str = DEFAULT_OPENROUTER_MODEL,
    tools: list[dict[str, Any]] | None = None,
    timeout: float = 60.0,  # noqa: ASYNC109
    max_tokens: int = 512,
) -> AsyncGenerator[dict[str, Any], None]:
    """Yield normalized chat chunks from OpenRouter's SSE `/api/v1/chat/completions` endpoint."""
    headers = _build_openrouter_headers(api_key, stream=True)
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    candidates_list = _candidate_models(model)
    last_usage: dict[str, Any] = {}
    last_error: RuntimeError | None = None
    completed = False

    try:
        session = _get_openrouter_http_session()
        for idx, candidate_model in enumerate(candidates_list):
            use_tools = tools
            should_fallback_model = False

            for attempt in range(2):
                payload = _build_openrouter_payload(
                    messages,
                    model=candidate_model,
                    tools=use_tools,
                    max_tokens=max_tokens,
                    stream=True,
                )
                async with session.post(
                    OPENROUTER_API_URL, json=payload, headers=headers, timeout=client_timeout
                ) as resp:
                    if resp.status >= 400:
                        body = await resp.text()
                        last_error = RuntimeError(_format_openrouter_error(resp.status, body))
                        if use_tools and _is_tools_unsupported_error(resp.status, body):
                            log.info(
                                "OpenRouter stream model %s does not support tools; retrying without tools.",
                                candidate_model,
                            )
                            use_tools = None
                            continue
                        if resp.status in TRANSIENT_HTTP_STATUSES and attempt == 0:
                            log.warning(
                                "OpenRouter stream %s returned %d, retrying shortly...",
                                candidate_model,
                                resp.status,
                            )
                            await asyncio.sleep(0.8)
                            continue
                        if resp.status in (*TRANSIENT_HTTP_STATUSES, 404) and idx + 1 < len(candidates_list):
                            if resp.status in (404, 429):
                                _mark_model_failed(candidate_model)
                            log.warning(
                                "OpenRouter stream %s failed (%d); falling back to %s",
                                candidate_model,
                                resp.status,
                                candidates_list[idx + 1],
                            )
                            should_fallback_model = True
                            break
                        raise last_error

                    # Accumulate incremental streamed tool call deltas by index
                    accum_tool_calls: dict[int, dict[str, Any]] = {}

                    while True:
                        raw_line = await resp.content.readline()
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or line.startswith(":") or not line.startswith("data:"):
                            continue
                        json_str = line[5:].strip()
                        if not json_str or json_str == "[DONE]":
                            if json_str == "[DONE]":
                                break
                            continue
                        try:
                            chunk = json.loads(json_str)
                        except json.JSONDecodeError:
                            continue

                        if "error" in chunk and not chunk.get("choices"):
                            err_obj = chunk["error"]
                            err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj)
                            raise RuntimeError(f"OpenRouter stream error: {err_msg}")

                        if "usage" in chunk and isinstance(chunk["usage"], dict):
                            last_usage = chunk["usage"]

                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}

                        content = delta.get("content")
                        if content:
                            yield {"message": {"content": str(content)}, "done": False}

                        for tc_delta in delta.get("tool_calls") or []:
                            if not isinstance(tc_delta, dict):
                                continue
                            tc_idx = int(tc_delta.get("index", 0))
                            slot = accum_tool_calls.setdefault(
                                tc_idx, {"id": "", "name": "", "arguments": ""}
                            )
                            if tc_delta.get("id"):
                                slot["id"] = str(tc_delta["id"])
                            fn_delta = tc_delta.get("function") or {}
                            if fn_delta.get("name"):
                                slot["name"] += str(fn_delta["name"])
                            if fn_delta.get("arguments"):
                                slot["arguments"] += str(fn_delta["arguments"])

                    if accum_tool_calls:
                        finalized_calls: list[dict[str, Any]] = []
                        for tc_idx in sorted(accum_tool_calls.keys()):
                            slot = accum_tool_calls[tc_idx]
                            if not slot["name"]:
                                continue
                            call_entry: dict[str, Any] = {
                                "function": {
                                    "name": slot["name"],
                                    "arguments": _parse_tool_arguments(slot["arguments"]),
                                }
                            }
                            if slot["id"]:
                                call_entry["id"] = slot["id"]
                            finalized_calls.append(call_entry)
                        if finalized_calls:
                            yield {"message": {"tool_calls": finalized_calls}, "done": False}

                    completed = True
                    break

            if completed:
                break
            if not should_fallback_model:
                break

        if not completed:
            raise last_error or RuntimeError("OpenRouter streaming request failed.")
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(f"OpenRouter streaming request failed: {exc}") from exc

    yield {
        "message": {},
        "done": True,
        "prompt_eval_count": last_usage.get("prompt_tokens", 0),
        "eval_count": last_usage.get("completion_tokens", 0),
    }


def _is_zero_cost_model(item: dict[str, Any]) -> bool:
    model_id = str(item.get("id") or "").strip()
    if not model_id:
        return False
    if model_id == DEFAULT_OPENROUTER_MODEL or model_id.endswith(":free"):
        return True
    pricing = item.get("pricing")
    if not isinstance(pricing, dict):
        return False
    try:
        prompt_cost = float(pricing.get("prompt", "1"))
        comp_cost = float(pricing.get("completion", "1"))
        return prompt_cost == 0.0 and comp_cost == 0.0
    except (TypeError, ValueError):
        return False


def list_openrouter_free_models(
    api_key: str | None = None,
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Fetch currently available zero-cost (`:free`) models from OpenRouter's public models API."""
    _, active_model = get_active_openrouter_config()
    now = time.monotonic()

    if (
        not force_refresh
        and _models_cache["models"]
        and (now - float(_models_cache["fetched_at"])) < _MODELS_CACHE_TTL_SECONDS
    ):
        return {
            "reachable": True,
            "active_model": active_model,
            "models": list(_models_cache["models"]),
            "source": "cache",
        }

    headers = {"Accept": "application/json", "X-Title": "ORBIT Assistant"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key.strip()}"

    req = urllib.request.Request(OPENROUTER_MODELS_URL, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        raw_list = payload.get("data") or []
        free_models: list[dict[str, Any]] = [dict(CURATED_FREE_MODELS[0])]
        seen_ids = {DEFAULT_OPENROUTER_MODEL}

        for item in raw_list:
            if not isinstance(item, dict) or not _is_zero_cost_model(item):
                continue
            mid = str(item.get("id") or "").strip()
            if not mid or mid in seen_ids:
                continue
            seen_ids.add(mid)
            supported_params = item.get("supported_parameters") or []
            supports_tools = "tools" in supported_params
            free_models.append(
                {
                    "id": mid,
                    "name": str(item.get("name") or mid),
                    "context_length": int(item.get("context_length") or 0),
                    "supports_tools": supports_tools,
                    "is_free": True,
                }
            )

        # Sort live `:free` models after `openrouter/free` (tool-capable & higher context first)
        head, tail = free_models[0], free_models[1:]
        tail.sort(key=lambda m: (not m["supports_tools"], -(m["context_length"] or 0), m["id"]))
        ordered = [head, *tail]
        _models_cache["fetched_at"] = now
        _models_cache["models"] = ordered
        return {
            "reachable": True,
            "active_model": active_model,
            "models": ordered,
            "source": "live",
        }
    except Exception as exc:
        log.debug("Could not fetch live OpenRouter free models catalog: %s", exc)
        return {
            "reachable": False,
            "active_model": active_model,
            "models": [dict(m) for m in CURATED_FREE_MODELS],
            "source": "fallback",
            "error": str(exc),
        }
