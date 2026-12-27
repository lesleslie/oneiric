"""Tests for the gateway's Anthropic-native surface."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2 as httpx
import pytest
from starlette.testclient import TestClient

from oneiric.gateway.auth import GATEWAY_TOKEN_ENV
from oneiric.gateway.server import _REQUEST_TIMEOUT, build_app
from oneiric.gateway.surfaces import surface_for_path, upstream_suffix_for_path
from oneiric.routing import Surface, load_catalogue


def _catalogue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ONEIRIC_CONFIG", raising=False)
    monkeypatch.setenv(GATEWAY_TOKEN_ENV, "gateway-test-token")
    monkeypatch.setenv("MINIMAX_API_KEY", "provider-test-key")
    return load_catalogue()


def _post_count_tokens(client: TestClient, body: dict[str, object]):
    return client.post(
        "/anthropic/v1/messages/count_tokens",
        headers={"Authorization": "Bearer gateway-test-token"},
        json=body,
    )


def test_count_tokens_is_served(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Claude Code calls count_tokens; a 404 fails the session."""
    catalogue = _catalogue(tmp_path, monkeypatch)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"input_tokens": 42})

    app = build_app(catalogue, transport=httpx.MockTransport(handler))
    client = TestClient(app)

    response = _post_count_tokens(
        client,
        {
            "model": "claude-sonnet-5-5",
            "messages": [{"role": "user", "content": "hello"}],
        },
    )

    assert response.status_code == 200
    assert response.json() == {"input_tokens": 42}
    assert seen["url"] == "https://api.minimax.io/anthropic/v1/messages/count_tokens"
    assert seen["headers"]["x-api-key"] == "provider-test-key"
    assert seen["body"]["model"] == "DeepSeek-Flash"


def test_messages_surface_keeps_streaming_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalogue = _catalogue(tmp_path, monkeypatch)
    stream_bytes = (
        b'event: message_start\ndata: {"type":"message_start"}\n\n'
        b'event: message_stop\ndata: {"type":"message_stop"}\n\n'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=stream_bytes,
            headers={"content-type": "text/event-stream"},
        )

    app = build_app(catalogue, transport=httpx.MockTransport(handler))
    client = TestClient(app)

    response = client.post(
        "/anthropic/v1/messages",
        headers={"Authorization": "Bearer gateway-test-token"},
        json={
            "model": "claude-sonnet-5-5",
            "stream": True,
            "messages": [{"role": "user", "content": "hello"}],
        },
    )

    assert response.status_code == 200
    assert response.content == stream_bytes
    assert response.headers["content-type"] == "text/event-stream"


def test_slow_upstream_is_not_failed_by_an_idle_read_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalogue = _catalogue(tmp_path, monkeypatch)
    assert _REQUEST_TIMEOUT.read is None

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    app = build_app(catalogue, transport=httpx.MockTransport(handler))
    client = TestClient(app)

    response = client.post(
        "/anthropic/v1/messages",
        headers={"Authorization": "Bearer gateway-test-token"},
        json={"model": "DeepSeek-Flash", "messages": []},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_anthropic_paths_map_to_the_anthropic_surface() -> None:
    assert surface_for_path("/anthropic/v1/messages") is Surface.ANTHROPIC
    assert surface_for_path("/anthropic/v1/messages/count_tokens") is Surface.ANTHROPIC
    assert (
        upstream_suffix_for_path(
            Surface.ANTHROPIC, "/anthropic/v1/messages/count_tokens"
        )
        == "/v1/messages/count_tokens"
    )
    with pytest.raises(ValueError):
        upstream_suffix_for_path(Surface.ANTHROPIC, "/anthropic/unknown")
