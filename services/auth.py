"""Shared HTTP and WebSocket authentication helpers and auth failure rate limiting."""

from __future__ import annotations

import secrets
import threading
import time
from collections import deque
from typing import Any

from fastapi import Request, WebSocket

from services.context import AppContext, get_api_token

# Sliding-window rate limiter for failed authentication attempts (per client IP)
_AUTH_FAIL_WINDOW_SECONDS = 60.0
_AUTH_FAIL_MAX_ATTEMPTS = 20
_auth_fail_lock = threading.Lock()
_auth_failures: dict[str, deque[float]] = {}


def _client_key(request_or_ws: Any) -> str:
    client = getattr(request_or_ws, "client", None)
    host = getattr(client, "host", None)
    return str(host or "unknown")


def is_auth_rate_limited(client_key: str) -> bool:
    """Return True if the client IP has exceeded recent auth failure limits."""
    now = time.monotonic()
    with _auth_fail_lock:
        bucket = _auth_failures.get(client_key)
        if not bucket:
            return False
        cutoff = now - _AUTH_FAIL_WINDOW_SECONDS
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if not bucket:
            _auth_failures.pop(client_key, None)
            return False
        return len(bucket) >= _AUTH_FAIL_MAX_ATTEMPTS


def record_auth_failure(client_key: str) -> None:
    """Record a failed authentication attempt for rate limiting."""
    now = time.monotonic()
    with _auth_fail_lock:
        bucket = _auth_failures.setdefault(client_key, deque())
        cutoff = now - _AUTH_FAIL_WINDOW_SECONDS
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        bucket.append(now)


def reset_auth_rate_limiter() -> None:
    """Clear auth failure counters (useful in tests)."""
    with _auth_fail_lock:
        _auth_failures.clear()


def safe_header_str(headers: Any, key: str) -> str:
    if not isinstance(headers, dict) and not hasattr(headers, "get"):
        return ""
    # Avoid creating unawaited coroutines when tests pass AsyncMock WebSockets
    if type(headers).__name__ == "AsyncMock":
        return ""
    val = headers.get(key)
    return val.strip() if isinstance(val, str) else ""


def extract_http_token(request: Request) -> str:
    header_tok = (request.headers.get("x-orbit-token") or "").strip()
    if header_tok:
        return header_tok
    auth = (request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def extract_ws_token(ws: WebSocket) -> str:
    headers = getattr(ws, "headers", None)
    header_tok = safe_header_str(headers, "x-orbit-token")
    if header_tok:
        return header_tok
    proto_header = safe_header_str(headers, "sec-websocket-protocol")
    for part in proto_header.split(","):
        item = part.strip()
        if item.startswith("orbit-token."):
            return item[len("orbit-token.") :]
    qp = getattr(ws, "query_params", None)
    if not hasattr(qp, "get") or type(qp).__name__ == "AsyncMock":
        return ""
    tok = qp.get("token", "")
    return tok if isinstance(tok, str) else ""


def accept_ws_subprotocol(ws: WebSocket) -> str | None:
    proto_header = safe_header_str(getattr(ws, "headers", None), "sec-websocket-protocol")
    for part in proto_header.split(","):
        if part.strip() == "orbit-v1":
            return "orbit-v1"
    return None


async def ws_authorized(ws: WebSocket, ctx: AppContext | None = None) -> bool:
    token = get_api_token(ctx)
    if not token:
        return True
    key = _client_key(ws)
    if is_auth_rate_limited(key):
        await ws.close(code=1008)
        return False
    ok = secrets.compare_digest(extract_ws_token(ws), token)
    if not ok:
        record_auth_failure(key)
        await ws.close(code=1008)
    return ok
