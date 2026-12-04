"""Tests for the OpenRouter Free Models API adapter, routing, streaming, security, and endpoints."""

from __future__ import annotations

import asyncio
import io
import json
import os
import urllib.error
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import app
from agent.openrouter import (
    DEFAULT_OPENROUTER_MODEL,
    OPENROUTER_API_URL,
    convert_messages_to_openrouter,
    convert_tools_to_openrouter,
    get_active_openrouter_config,
    is_openrouter_active,
    list_openrouter_free_models,
    openrouter_chat_request,
    openrouter_chat_stream,
    reset_request_openrouter_config,
    set_request_openrouter_config,
)
from agent.tools import TOOLS


def test_convert_tools_to_openrouter_preserves_all_tools():
    ollama_tools = [t.to_ollama_tool() for t in TOOLS]
    or_tools = convert_tools_to_openrouter(ollama_tools)
    assert or_tools is not None
    assert len(or_tools) == len(TOOLS)
    for item in or_tools:
        assert item["type"] == "function"
        fn = item["function"]
        assert fn["name"]
        assert isinstance(fn["parameters"], dict)


def test_convert_messages_to_openrouter_pairs_tool_call_ids():
    messages = [
        {"role": "system", "content": "You are ORBIT."},
        {"role": "user", "content": "Check my tasks and reminders."},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"function": {"name": "list_tasks", "arguments": {"status": "pending"}}},
                {"function": {"name": "list_reminders", "arguments": {}}},
            ],
        },
        {"role": "tool", "tool_name": "list_tasks", "content": '{"status": "ok", "tasks": []}'},
        {"role": "tool", "tool_name": "list_reminders", "content": '{"status": "ok", "reminders": []}'},
    ]
    converted = convert_messages_to_openrouter(messages)
    assert [m["role"] for m in converted] == ["system", "user", "assistant", "tool", "tool"]
    calls = converted[2]["tool_calls"]
    assert len(calls) == 2
    assert calls[0]["id"] == converted[3]["tool_call_id"]
    assert calls[1]["id"] == converted[4]["tool_call_id"]
    assert json.loads(calls[0]["function"]["arguments"]) == {"status": "pending"}


def test_request_context_overrides_ollama_check_and_routes_generate_response():
    tokens = set_request_openrouter_config("sk-or-v1-test-key", "openrouter/free")
    try:
        key, model = get_active_openrouter_config()
        assert key == "sk-or-v1-test-key"
        assert model == "openrouter/free"
        assert is_openrouter_active() is True

        with patch.object(app, "_ollama_check", side_effect=AssertionError("Should not check Ollama")):
            app.ensure_model_loaded()
            assert app._llm_available() is True

        fake_resp = {"message": {"role": "assistant", "content": "Hello from OpenRouter!"}, "done": True}
        with (
            patch.object(app, "openrouter_chat_request", return_value=fake_resp) as mock_or,
            patch.object(app, "_generate_ollama", side_effect=AssertionError("Should not call Ollama")),
        ):
            reply = app.generate_response("Hi there", max_new_tokens=64)
            assert reply == "Hello from OpenRouter!"
            mock_or.assert_called_once()
    finally:
        reset_request_openrouter_config(tokens)

    assert is_openrouter_active() is False


def test_openrouter_quickstart_headers_retry_and_fallback():
    """Verify OpenRouter quickstart endpoint, Bearer/Referer/X-Title headers, 503 retry, and fallback."""
    calls: list[dict[str, str]] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(
                {
                    "model": "openrouter/free",
                    "choices": [{"message": {"role": "assistant", "content": "Recovered from 503!"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
            ).encode("utf-8")

    def _fake_urlopen(req, timeout=60.0):
        body = json.loads(req.data.decode("utf-8"))
        calls.append(
            {
                "url": req.full_url,
                "auth": req.get_header("Authorization"),
                "referer": req.get_header("Http-referer"),
                "title": req.get_header("X-title"),
                "model": body["model"],
            }
        )
        if len(calls) == 1:
            err_body = io.BytesIO(b'{"error": {"message": "Temporarily unavailable"}}')
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, err_body)
        return _FakeResp()

    with (
        patch("urllib.request.urlopen", side_effect=_fake_urlopen),
        patch("time.sleep"),
    ):
        result = openrouter_chat_request(
            [{"role": "user", "content": "Ping"}],
            api_key="sk-or-v1-secret",
            model="meta-llama/llama-3.3-70b-instruct:free",
        )
        assert result["message"]["content"] == "Recovered from 503!"
        assert len(calls) == 2
        assert calls[0]["url"] == OPENROUTER_API_URL
        assert calls[0]["auth"] == "Bearer sk-or-v1-secret"
        assert calls[0]["referer"]
        assert calls[0]["title"]


def test_openrouter_retries_without_tools_when_free_model_lacks_tool_support():
    """If a specific :free model rejects tools, retry cleanly without tools."""
    payloads: list[dict] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(
                {"choices": [{"message": {"role": "assistant", "content": "Answered without tools."}}]}
            ).encode("utf-8")

    def _fake_urlopen(req, timeout=60.0):
        payload = json.loads(req.data.decode("utf-8"))
        payloads.append(payload)
        if "tools" in payload:
            err_body = io.BytesIO(b'{"error": {"message": "No endpoints found that support tool use"}}')
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, err_body)
        return _FakeResp()

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        result = openrouter_chat_request(
            [{"role": "user", "content": "Explain DNS"}],
            api_key="sk-or-v1-test",
            model="deepseek/deepseek-r1-0528:free",
            tools=[TOOLS[0].to_ollama_tool()],
        )
        assert result["message"]["content"] == "Answered without tools."
        assert len(payloads) == 2
        assert "tools" in payloads[0]
        assert "tools" not in payloads[1]


def test_openrouter_chat_stream_assembles_tokens_and_tool_calls():
    """Verify SSE parsing handles OpenRouter comment lines, content deltas, and tool_calls fragments."""
    sse_lines = [
        b": OPENROUTER PROCESSING\n",
        b'data: {"choices":[{"delta":{"content":"Checking "}}]}\n',
        b'data: {"choices":[{"delta":{"content":"tasks..."}}]}\n',
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_1","function":{"name":"list_tasks","arguments":"{\\"status\\":"}}]}}]}\n',
        b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":" \\"pending\\"}"}}]}}]}\n',
        b'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":8}}\n',
        b"data: [DONE]\n",
        b"",
    ]

    class _FakeContent:
        def __init__(self, lines):
            self._iter = iter(lines)

        async def readline(self):
            return next(self._iter, b"")

    class _FakeStreamResp:
        status = 200
        content = _FakeContent(sse_lines)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class _FakeSession:
        closed = False

        def __init__(self, *args, **kwargs):
            pass

        def post(self, *args, **kwargs):
            return _FakeStreamResp()

    async def _collect():
        chunks = []
        with patch("agent.openrouter._get_openrouter_http_session", return_value=_FakeSession()):
            async for ch in openrouter_chat_stream(
                [{"role": "user", "content": "list tasks"}],
                api_key="sk-or-v1-test",
                model="openrouter/free",
            ):
                chunks.append(ch)
        return chunks

    chunks = asyncio.run(_collect())
    texts = "".join((c.get("message") or {}).get("content", "") for c in chunks)
    assert texts == "Checking tasks..."
    tool_chunks = [c["message"]["tool_calls"] for c in chunks if (c.get("message") or {}).get("tool_calls")]
    assert len(tool_chunks) == 1
    assert tool_chunks[0][0]["function"] == {"name": "list_tasks", "arguments": {"status": "pending"}}
    assert chunks[-1]["done"] is True
    assert chunks[-1]["eval_count"] == 8


def test_openrouter_circuit_breaker_skips_dead_404_model_on_subsequent_calls():
    """After a specific :free slug returns 404, subsequent calls go directly to openrouter/free."""
    from agent.openrouter import clear_failed_models_cache

    clear_failed_models_cache()
    requested_models: list[str] = []

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(
                {"model": "openrouter/free", "choices": [{"message": {"role": "assistant", "content": "OK"}}]}
            ).encode("utf-8")

    def _fake_urlopen(req, timeout=60.0):
        model = json.loads(req.data.decode("utf-8"))["model"]
        requested_models.append(model)
        if model == "dead/model:free":
            err_body = io.BytesIO(b'{"error": {"message": "No endpoints found"}}')
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, err_body)
        return _FakeResp()

    try:
        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            r1 = openrouter_chat_request(
                [{"role": "user", "content": "hi"}], "sk-or-v1-test", "dead/model:free"
            )
            assert r1["message"]["content"] == "OK"
            # Turn 1 tried dead/model:free then fell back to openrouter/free
            assert requested_models == ["dead/model:free", "openrouter/free"]

            # Turn 2 skips dead/model:free immediately -> straight to openrouter/free
            r2 = openrouter_chat_request(
                [{"role": "user", "content": "hi again"}], "sk-or-v1-test", "dead/model:free"
            )
            assert r2["message"]["content"] == "OK"
            assert requested_models == ["dead/model:free", "openrouter/free", "openrouter/free"]
    finally:
        clear_failed_models_cache()


def test_list_openrouter_free_models_filters_only_zero_cost_models():
    """Ensure /api/openrouter/models returns only free models and pins openrouter/free first."""
    fake_catalog = {
        "data": [
            {
                "id": "openai/gpt-4o",
                "name": "GPT-4o (Paid)",
                "pricing": {"prompt": "0.000005", "completion": "0.000015"},
                "context_length": 128000,
                "supported_parameters": ["tools"],
            },
            {
                "id": "meta-llama/llama-3.3-70b-instruct:free",
                "name": "Llama 3.3 70B (free)",
                "pricing": {"prompt": "0", "completion": "0"},
                "context_length": 131072,
                "supported_parameters": ["tools"],
            },
            {
                "id": "google/gemma-3-27b-it:free",
                "name": "Gemma 3 27B (free)",
                "pricing": {"prompt": "0", "completion": "0"},
                "context_length": 131072,
                "supported_parameters": [],
            },
        ]
    }

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return json.dumps(fake_catalog).encode("utf-8")

    with patch("urllib.request.urlopen", return_value=_FakeResp()):
        res = list_openrouter_free_models(force_refresh=True)
        assert res["reachable"] is True
        ids = [m["id"] for m in res["models"]]
        assert ids[0] == DEFAULT_OPENROUTER_MODEL
        assert "meta-llama/llama-3.3-70b-instruct:free" in ids
        assert "google/gemma-3-27b-it:free" in ids
        assert "openai/gpt-4o" not in ids


def test_ws_rejects_query_param_key_and_accepts_inband_openrouter_config():
    """Verify WebSocket ignores ?openrouter_key=... in URL and accepts set_openrouter_config frame."""
    client = TestClient(app.app)
    with client.websocket_connect("/ws?openrouter_key=LEAKED_IN_URL") as ws:
        connected = ws.receive_json()
        assert connected["type"] == "connected"

        ws.send_json({"type": "set_openrouter_config"})
        ack1 = ws.receive_json()
        assert ack1["type"] == "openrouter_config_set"
        assert ack1["active"] is False

        ws.send_json(
            {
                "type": "set_openrouter_config",
                "openrouter_api_key": "sk-or-v1-inband-secret",
                "openrouter_model": "openrouter/free",
            }
        )
        ack2 = ws.receive_json()
        assert ack2["type"] == "openrouter_config_set"
        assert ack2["active"] is True
        assert ack2["model"] == "openrouter/free"


def test_productivity_router_endpoints():
    """Verify extracted productivity router serves chats, tasks, habits, and memories."""
    client = TestClient(app.app)
    assert client.get("/api/chats").status_code == 200
    assert client.get("/api/tasks").status_code == 200
    assert client.get("/api/habits").status_code == 200
    assert client.get("/api/memories").status_code == 200
    assert client.get("/api/gamification").status_code == 200
    assert client.get("/api/reminders").status_code == 200


@pytest.mark.integration
def test_live_llm_end_to_end_when_available():
    """Run a real E2E generation against OpenRouter or local Ollama when available."""
    env_or_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if env_or_key:
        tokens = set_request_openrouter_config(env_or_key, DEFAULT_OPENROUTER_MODEL)
        try:
            reply = app.generate_response("Reply with the single word OK.", max_new_tokens=16)
            assert isinstance(reply, str) and len(reply.strip()) > 0
        finally:
            reset_request_openrouter_config(tokens)
        return

    app._ollama_ready = False
    try:
        app._ollama_check()
    except RuntimeError:
        pytest.skip("Neither OPENROUTER_API_KEY nor local Ollama is currently active.")

    reply = app.generate_response("Reply with the single word OK.", max_new_tokens=16)
    assert isinstance(reply, str) and len(reply.strip()) > 0
