"""Tests for the OpenAI surface and semantic corpus replay."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2 as httpx
import pytest

from oneiric.gateway.auth import GATEWAY_TOKEN_ENV
from oneiric.gateway.replay import compare_responses, replay_corpus
from oneiric.gateway.server import build_app
from oneiric.routing import load_catalogue


def _catalogue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ONEIRIC_CONFIG", raising=False)
    monkeypatch.setenv(GATEWAY_TOKEN_ENV, "gateway-test-token")
    monkeypatch.setenv("MINIMAX_API_KEY", "provider-test-key")
    return load_catalogue()


def _write_exchange(
    path: Path,
    *,
    body: str,
    response: dict[str, object],
    sse: str = "",
) -> None:
    exchange = {
        "request": {
            "method": "POST",
            "url": "https://api.minimax.io/anthropic/v1/messages",
            "body": body,
        },
        "request_headers": {
            "authorization": "<redacted>",
            "content-type": "application/json",
        },
        "response": response,
        "sse": sse,
    }
    path.write_text(json.dumps(exchange), encoding="utf-8")


async def test_replay_matches_the_captured_semantics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mapping bug breaks the harness, not a unit test."""
    catalogue = _catalogue(tmp_path, monkeypatch)
    response_body = {
        "id": "msg_replayed",
        "type": "message",
        "role": "assistant",
        "model": "DeepSeek-Flash",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_012345",
                "name": "get_current_time",
                "input": {"timezone": "UTC"},
            }
        ],
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "usage": {"input_tokens": 170, "output_tokens": 42},
    }
    captured_response = {
        "status_code": 200,
        "headers": {"content-type": "application/json"},
        "body": json.dumps({**response_body, "id": "msg_captured"}),
    }
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_exchange(
        corpus / "0002.json",
        body=json.dumps(
            {
                "model": "claude-sonnet-5-5",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "what time is it?"}],
            }
        ),
        response=captured_response,
    )

    def upstream(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "provider-test-key"
        return httpx.Response(
            200,
            json=response_body,
            headers={"content-type": "application/json"},
        )

    app = build_app(catalogue, transport=httpx.MockTransport(upstream))
    transport = httpx.ASGITransport(app=app)
    results = await replay_corpus(
        corpus,
        "http://gateway.test",
        "gateway-test-token",
        transport=transport,
    )

    assert len(results) == 1
    assert results[0].ok, results[0].differences


async def test_replay_detects_a_different_tool_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _catalogue(tmp_path, monkeypatch)
    expected = {
        "status_code": 200,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(
            {
                "content": [{"type": "tool_use", "id": "toolu_expected", "name": "x"}],
                "stop_reason": "tool_use",
                "usage": {"input_tokens": 1, "output_tokens": 2},
            }
        ),
    }
    actual_body = json.dumps(
        {
            "content": [{"type": "tool_use", "id": "toolu_wrong", "name": "x"}],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 1, "output_tokens": 2},
        }
    )

    differences = compare_responses(
        expected,
        200,
        {"content-type": "application/json"},
        actual_body,
    )

    assert differences
    assert any("semantics" in difference for difference in differences)


async def test_replay_normalizes_stream_message_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalogue = _catalogue(tmp_path, monkeypatch)
    sse_captured = (
        "event: message_start\n"
        'data: {"type":"message_start","message":{"id":"msg_captured",'
        '"type":"message","role":"assistant","content":[],"model":"DeepSeek-Flash",'
        '"stop_reason":null,"stop_sequence":null,"usage":{"input_tokens":0,'
        '"output_tokens":0}}}\n\n'
        "event: content_block_start\n"
        'data: {"type":"content_block_start","index":0,"content_block":'
        '{"type":"tool_use","id":"toolu_1","name":"get_current_time","input":{}}}\n\n'
        "event: message_delta\n"
        'data: {"type":"message_delta","delta":{"stop_reason":"tool_use",'
        '"stop_sequence":null},"usage":{"output_tokens":12}}\n\n'
        "event: message_stop\n"
        'data: {"type":"message_stop"}\n\n'
    )
    sse_replayed = sse_captured.replace("msg_captured", "msg_replayed")
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    _write_exchange(
        corpus / "0001.json",
        body=json.dumps(
            {
                "model": "claude-sonnet-5-5",
                "stream": True,
                "messages": [{"role": "user", "content": "time?"}],
            }
        ),
        response={
            "status_code": 200,
            "headers": {"content-type": "text/event-stream; charset=utf-8"},
            "body": sse_captured,
        },
        sse=sse_captured,
    )

    def upstream(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=sse_replayed.encode(),
            headers={"content-type": "text/event-stream; charset=utf-8"},
        )

    app = build_app(catalogue, transport=httpx.MockTransport(upstream))
    results = await replay_corpus(
        corpus,
        "http://gateway.test",
        "gateway-test-token",
        transport=httpx.ASGITransport(app=app),
    )

    assert results[0].ok, results[0].differences


def test_openai_surface_forwards_chat_completions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.testclient import TestClient

    catalogue = _catalogue(tmp_path, monkeypatch)
    seen: dict[str, object] = {}

    def upstream(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [], "usage": {}})

    app = build_app(catalogue, transport=httpx.MockTransport(upstream))
    client = TestClient(app)
    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer gateway-test-token"},
        json={
            "model": "claude-sonnet-5-5",
            "messages": [{"role": "user", "content": "hi"}],
        },
    )

    assert response.status_code == 200
    assert seen["url"] == "https://api.minimax.io/v1/chat/completions"
    assert seen["body"]["model"] == "DeepSeek-Flash"
