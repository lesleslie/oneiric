"""Tests for the native LLM routing gateway process."""

from __future__ import annotations

import json
from pathlib import Path

import httpx2 as httpx
import pytest
from starlette.requests import Request
from starlette.testclient import TestClient

from oneiric.gateway import auth
from oneiric.gateway.auth import (
    GATEWAY_TOKEN_ENV,
    resolve_gateway_token,
    verify_token,
)
from oneiric.gateway.server import build_app
from oneiric.gateway.surfaces import surface_for_path, upstream_suffix_for_path
from oneiric.routing import Surface, load_catalogue


def _request(headers: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "headers": [
            (name.lower().encode(), value.encode()) for name, value in headers.items()
        ],
    }
    return Request(scope)


def _catalogue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ONEIRIC_CONFIG", raising=False)
    return load_catalogue()


def test_health_reports_the_upstreams_it_can_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A health endpoint that says nothing is not a health endpoint."""
    catalogue = _catalogue(tmp_path, monkeypatch)
    client = TestClient(build_app(catalogue))

    response = client.get("/health")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["upstreams"]
    surfaces = {entry["surface"] for entry in payload["upstreams"]}
    assert {"anthropic", "openai"} <= surfaces
    assert any(
        entry["provider"] == "minimax-anthropic" for entry in payload["upstreams"]
    )


def test_surface_paths_map_onto_the_routing_surface_enum() -> None:
    assert surface_for_path("/anthropic/v1/messages") is Surface.ANTHROPIC
    assert surface_for_path("/anthropic/v1/messages/count_tokens") is Surface.ANTHROPIC
    assert surface_for_path("/v1/chat/completions") is Surface.OPENAI
    assert surface_for_path("/health") is None
    assert (
        upstream_suffix_for_path(Surface.ANTHROPIC, "/anthropic/v1/messages")
        == "/v1/messages"
    )
    assert (
        upstream_suffix_for_path(Surface.OPENAI, "/v1/chat/completions")
        == "/chat/completions"
    )


def test_verify_token_reads_env_and_rejects_bad_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(GATEWAY_TOKEN_ENV, "gateway-test-token")

    assert verify_token(_request({"Authorization": "Bearer gateway-test-token"}))
    assert not verify_token(_request({"Authorization": "Bearer wrong"}))
    assert not verify_token(_request({"Authorization": "Basic gateway-test-token"}))
    assert not verify_token(_request({}))


def test_resolve_token_reads_operator_secret_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(GATEWAY_TOKEN_ENV, raising=False)
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        f"export {GATEWAY_TOKEN_ENV}='from-secret-store'\n", encoding="utf-8"
    )
    monkeypatch.setattr(auth, "SECRETS_ENV", secrets_file)

    assert resolve_gateway_token() == "from-secret-store"


def test_proxy_requires_the_gateway_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(GATEWAY_TOKEN_ENV, raising=False)
    monkeypatch.setattr(auth, "SECRETS_ENV", tmp_path / "missing.env")
    catalogue = _catalogue(tmp_path, monkeypatch)
    client = TestClient(build_app(catalogue))

    response = client.post(
        "/v1/chat/completions",
        json={"model": "DeepSeek-Flash", "messages": []},
    )

    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}


def test_proxy_forwards_bytes_and_rewrites_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(GATEWAY_TOKEN_ENV, "gateway-test-token")
    monkeypatch.setenv("MINIMAX_API_KEY", "provider-test-key")
    catalogue = _catalogue(tmp_path, monkeypatch)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={"ok": True},
            headers={"content-type": "application/json"},
        )

    app = build_app(catalogue, transport=httpx.MockTransport(handler))
    client = TestClient(app)

    response = client.post(
        "/anthropic/v1/messages",
        headers={"Authorization": "Bearer gateway-test-token"},
        json={"model": "claude-sonnet-5-5", "messages": []},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert seen["url"] == "https://api.minimax.io/anthropic/v1/messages"
    assert seen["headers"]["x-api-key"] == "provider-test-key"
    assert "authorization" not in seen["headers"]
    assert seen["body"]["model"] == "DeepSeek-Flash"


def test_proxy_passes_unknown_model_through_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(GATEWAY_TOKEN_ENV, "gateway-test-token")
    monkeypatch.setenv("MINIMAX_API_KEY", "provider-test-key")
    catalogue = _catalogue(tmp_path, monkeypatch)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True})

    app = build_app(catalogue, transport=httpx.MockTransport(handler))
    client = TestClient(app)

    response = client.post(
        "/v1/chat/completions",
        headers={"Authorization": "Bearer gateway-test-token"},
        json={"model": "not-in-the-catalogue", "messages": []},
    )

    assert response.status_code == 200
    assert seen["url"] == "https://api.minimax.io/v1/chat/completions"
    assert seen["body"]["model"] == "not-in-the-catalogue"
