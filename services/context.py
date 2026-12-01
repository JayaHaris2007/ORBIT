"""Explicit application context holding runtime singletons, configuration, and hooks.

Replaces implicit circular `import app` lookups across routers, services,
agent tools, learning modules, and voice handlers.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from memory import LOCAL_TIMEZONE, MemoryStore

_CURRENT_CTX: AppContext | None = None


@dataclass
class AppContext:
    """Explicit runtime dependency container wired once at application startup."""

    memory_store: MemoryStore
    reminder_scheduler: Any
    generation_lock: threading.RLock
    confirmation_mgr: Any
    ws_manager: Any
    agent_deps: Any
    logger: logging.Logger

    base_dir: Path
    database_path: Path
    tts_dir: Path
    local_timezone: Any = field(default_factory=lambda: LOCAL_TIMEZONE)
    local_timezone_name: str = ""
    max_prompt_chars: int = 12000
    max_new_tokens: int = 2048
    default_chat_id: str = "default"

    # Security & LLM configuration
    api_token: str = ""
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3.5:4b"
    ollama_num_ctx: int = 8192
    ollama_keep_alive: str = "5m"
    ollama_timeout: float = 120.0
    ollama_ready: bool = False
    main_loop: asyncio.AbstractEventLoop | None = None

    # Pluggable runtime hooks (allows clean dependency overrides in tests)
    handle_local_command: Callable[..., Any] | None = None
    ensure_model_loaded: Callable[..., Any] | None = None
    generate_response: Callable[..., Any] | None = None
    respond_with_tools: Callable[..., Any] | None = None
    run_agent_loop_stream: Callable[..., Any] | None = None
    generate_tts_url: Callable[..., Any] | None = None
    run_existing_tts: Callable[..., Any] | None = None
    transcribe_pcm_bytes: Callable[..., Any] | None = None
    ws_authorized: Callable[..., Any] | None = None
    original_generate_response: Callable[..., Any] | None = None
    original_respond_with_tools: Callable[..., Any] | None = None

    def __post_init__(self) -> None:
        if not self.local_timezone_name:
            self.local_timezone_name = getattr(self.local_timezone, "key", str(self.local_timezone))


def set_ctx(ctx: AppContext) -> AppContext:
    """Register the active application context."""
    global _CURRENT_CTX
    _CURRENT_CTX = ctx
    return ctx


def has_ctx() -> bool:
    """Return True if an AppContext has been initialized."""
    return _CURRENT_CTX is not None


def get_ctx() -> AppContext:
    """Return the active AppContext, raising if startup wiring has not run."""
    if _CURRENT_CTX is None:
        raise RuntimeError(
            "ORBIT AppContext has not been initialized. Start via app.py or call services.context.set_ctx()."
        )
    return _CURRENT_CTX


def resolve_ctx(ctx: AppContext | None = None) -> AppContext:
    """Return an explicitly passed AppContext, falling back to the active context.

    Also handles direct function invocations of FastAPI route handlers where a
    ``Depends(...)`` default sentinel may be supplied instead of an ``AppContext``.
    """
    if isinstance(ctx, AppContext):
        return ctx
    return get_ctx()


def get_api_token(ctx: AppContext | None = None) -> str:
    """Return the active ORBIT API token from AppContext or environment."""
    if isinstance(ctx, AppContext):
        return (ctx.api_token or "").strip()
    if _CURRENT_CTX is not None:
        return (_CURRENT_CTX.api_token or "").strip()
    return os.environ.get("ORBIT_API_TOKEN", "").strip()
