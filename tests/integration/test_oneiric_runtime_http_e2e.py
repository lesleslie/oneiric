"""Plan #16 Task 9 — hermetic HTTP wire-contract e2e for Oneiric runtime reports.

Every test here drives a real Oneiric MCP server over real HTTP. The FastMCP
app is built in-process with an injected tmp-rooted ``OneiricAdapterRegistry``,
the launcher's never-written ``_build_warm_feeds()`` map, and Oneiric's own
auth wiring (``load_auth_config`` + ``build_provider_factories`` →
``LocalTokenIdentityProvider(tokens_file=<tmp>)``), then served by uvicorn on
``127.0.0.1`` with an ephemeral port in a background thread
(``lifespan="on"`` — the streamable-HTTP session manager needs it). Callers are
real :class:`~mcp_common.clients.common_mcp_client.CommonMCPClient` sessions,
so the contract asserted here is the one Akosha, Session-Buddy and Crackerjack
consume (Plan #16 Tasks 10-12).

Observed (pinned) surfaces — fastmcp 4.2.11 / MCP streamable-HTTP:

* an unhandshaken raw ``tools/call`` POST → HTTP **400** with JSON-RPC
  ``-32600`` ("Bad Request: Missing session ID"), no session id, no tool run;
* a provider-level auth failure (unknown / revoked / expired token, or an
  unsafe registry file mode) is raised by ``BearerTokenMiddleware`` *outside*
  the tool body → HTTP **200** + JSON-RPC error envelope (``-32603``), which
  the client surfaces as ``MCPError``;
* a tool-level auth failure (anonymous caller on the fail-closed report tool,
  or a principal missing the required permission) is raised inside the tool →
  HTTP **200** + ``CallToolResult(isError=True)``, which
  ``tool_result_payload`` decodes as ``ok=False``;
* an ``Authorization`` header that is not ``Bearer <token>`` is treated as
  anonymous (``_extract_bearer_token``), so the read tools still serve it and
  the fail-closed report tool rejects it as a tool error.

``runtime_registry`` is degraded (HTTP 503) until the first report since
process start (Plan #16 Task 8), so the harness waits for *any* ``/health``
response and never for 200.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2 as httpx
import pytest
import uvicorn
from mcp.shared.exceptions import MCPError
from mcp_common.auth.local_token import (
    LOCAL_ISSUER,
    issue_local_token,
    resolve_service_token,
    revoke_local_token,
)
from mcp_common.clients.common_mcp_client import CommonMCPClient, tool_result_payload
from mcp_common.fastmcp import FastMCP
from mcp_common.health.feed import HealthFeedState

from oneiric.mcp.adapter_registry import OneiricAdapterRegistry
from oneiric.mcp.config import (
    OneiricMCPAuthConfig,
    build_provider_factories,
    load_auth_config,
)
from oneiric.mcp.server import build_mcp_server
from oneiric.mcp.store import SubstrateStore

#: Repo root — ``tests/integration/<this file>`` is two levels down.
_REPO_ROOT = Path(__file__).resolve().parents[2]

#: Component whose namespace the tests report into (domain ``agent``,
#: provider ``akosha`` — see ``oneiric.mcp.server._report_namespace_allowed``).
_DEFAULT_COMPONENT = "akosha"

_CLIENT_TIMEOUT = 30.0
_CALL_TIMEOUT = 30.0
_BOOT_TIMEOUT = 60.0
_SHUTDOWN_TIMEOUT = 30.0
_CLI_TIMEOUT = 180.0

#: The pre-Plan-#16 adapter-record keys every consumer still reads.
LEGACY_ADAPTER_KEYS = frozenset(
    {
        "schema_version",
        "domain",
        "key",
        "provider",
        "version",
        "factory_path",
        "config",
        "dependencies",
        "capabilities",
        "metadata",
        "env",
        "adapter_id",
        "created_at",
        "updated_at",
        "health_status",
        "last_health_check",
        "runtime_facts",
    }
)

#: Additive keys Task 6 put on the record; anything else is a wire break.
ADDITIVE_ADAPTER_KEYS = frozenset({"origin", "runtime_reported_at", "reported_by"})

_JSONRPC_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}


@dataclass(frozen=True)
class _IssuedToken:
    """A minted local token: its id plus the plaintext a caller presents."""

    token_id: str
    token: str
    token_file: Path


class _StubProcessor:
    """Scheduler processor stub — ``build_mcp_server`` requires one."""

    async def process(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"run_id": "run-http-e2e", "workflow": payload.get("workflow")}


class _E2EServer:
    """A live uvicorn-served Oneiric MCP app plus its hermetic paths."""

    def __init__(
        self,
        *,
        base_url: str,
        root: Path,
        tokens_file: Path,
        token_dir: Path,
        registry_path: Path,
        default_token: _IssuedToken | None = None,
    ) -> None:
        self.base_url = base_url
        self.mcp_url = f"{base_url}/mcp"
        self.root = root
        self.tokens_file = tokens_file
        self.token_dir = token_dir
        self.registry_path = registry_path
        self.default_token = default_token

    def issue_token(
        self,
        component: str,
        *,
        permissions: tuple[str, ...] = ("read", "write"),
        ttl_days: int = 180,
        keep_existing: bool = False,
    ) -> _IssuedToken:
        """Mint a token for *component* against this server's registry."""
        return _issue_token(
            self.tokens_file,
            self.token_dir,
            component=component,
            permissions=permissions,
            ttl_days=ttl_days,
            keep_existing=keep_existing,
        )

    def registry(self) -> dict[str, Any]:
        """Return the on-disk registry document (``{}`` before any write)."""
        if not self.registry_path.exists():
            return {}
        return json.loads(self.registry_path.read_text(encoding="utf-8"))

    def health(self) -> tuple[int, dict[str, Any]]:
        """Return ``(status_code, body)`` from the public ``/health`` route."""
        response = httpx.get(f"{self.base_url}/health", timeout=_CALL_TIMEOUT)
        return response.status_code, response.json()


def _issue_token(
    tokens_file: Path,
    token_dir: Path,
    *,
    component: str,
    permissions: tuple[str, ...] = ("read", "write"),
    ttl_days: int = 180,
    keep_existing: bool = False,
) -> _IssuedToken:
    """Mint a token in the tmp registry and read its plaintext back."""
    issued = issue_local_token(
        component=component,
        tokens_file=tokens_file,
        token_dir=token_dir,
        permissions=permissions,
        ttl_days=ttl_days,
        keep_existing=keep_existing,
    )
    return _IssuedToken(
        token_id=issued.token_id,
        token=issued.token_file.read_text(encoding="utf-8").strip(),
        token_file=issued.token_file,
    )


def _write_private_file(path: Path, content: str) -> None:
    """Write *content* with the 0700/0600 modes the token store demands."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)


def _load_launch_module() -> Any:
    """Import ``scripts/launch_mcp.py`` (not an importable package module)."""
    path = _REPO_ROOT / "scripts" / "launch_mcp.py"
    spec = importlib.util.spec_from_file_location("oneiric_launch_mcp", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _warm_feeds() -> dict[str, HealthFeedState]:
    """Return the launcher's never-written feed map (Plan #16 Task 8)."""
    return _load_launch_module()._build_warm_feeds()


def _build_mcp(*, root: Path, tokens_file: Path, registry_root: Path) -> FastMCP:
    """Build the Oneiric FastMCP server with tmp registry, feeds and tokens."""
    auth_config, providers = load_auth_config(
        OneiricMCPAuthConfig(
            enabled=True,
            service_name="oneiric",
            default_provider="local_token",
            trusted_issuers=[LOCAL_ISSUER],
            providers={
                "local_token": {"type": "local_token", "tokens_file": str(tokens_file)}
            },
        ),
        provider_factories=build_provider_factories(),
    )
    return build_mcp_server(
        SimpleNamespace(name="oneiric-http-e2e"),
        auth_config=auth_config,
        providers=providers,
        store=SubstrateStore(root=root / "substrate"),
        processor=_StubProcessor(),
        health_feeds=_warm_feeds(),
        adapter_registry=OneiricAdapterRegistry(root=registry_root),
        # The assertions count registry entries exactly; seeding the builtin
        # catalog would add hundreds of unrelated records.
        seed_builtin_catalog=False,
    )


def _wait_started(server: uvicorn.Server, thread: threading.Thread) -> None:
    """Block until uvicorn reports the socket bound (or the thread died)."""
    deadline = time.monotonic() + _BOOT_TIMEOUT
    while time.monotonic() < deadline:
        if server.started:
            return
        if not thread.is_alive():
            raise AssertionError("uvicorn exited before the server started")
        time.sleep(0.05)
    raise AssertionError("uvicorn did not start in time")


def _wait_for_health(server: _E2EServer) -> None:
    """Wait for *any* ``/health`` response (a fresh server answers 503)."""
    deadline = time.monotonic() + _BOOT_TIMEOUT
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            server.health()
        except (httpx.HTTPError, ValueError) as exc:  # not up yet
            last_error = exc
            time.sleep(0.1)
        else:
            return
    raise AssertionError(f"/health never answered: {last_error!r}")


def _shutdown(running: list[tuple[uvicorn.Server, threading.Thread]]) -> None:
    """Stop every server this fixture started, newest first."""
    for server, _thread in running:
        server.should_exit = True
    for server, thread in running:
        thread.join(timeout=_SHUTDOWN_TIMEOUT)
        if thread.is_alive():
            server.force_exit = True
            thread.join(timeout=_SHUTDOWN_TIMEOUT)
    running.clear()


def _decode_jsonrpc(response: httpx.Response) -> dict[str, Any]:
    """Decode a JSON-RPC body from either JSON or an SSE ``data:`` frame."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        return body
    for line in response.text.splitlines():
        if not line.startswith("data:"):
            continue
        try:
            decoded = json.loads(line[5:].strip())
        except ValueError:
            continue
        if isinstance(decoded, dict):
            return decoded
    raise AssertionError(f"undecodable JSON-RPC response: {response.text[:400]!r}")


def _body_kind(body: dict[str, Any]) -> str:
    """Classify a decoded JSON-RPC body as error / tool error / success."""
    if "error" in body:
        return "jsonrpc_error"
    if (body.get("result") or {}).get("isError"):
        return "tool_error"
    return "success"


def _raw_initialize(base_url: str, *, authorization: str | None = None) -> str:
    """Complete an MCP handshake over raw HTTP and return the session id."""
    headers = dict(_JSONRPC_HEADERS)
    if authorization is not None:
        headers["Authorization"] = authorization
    response = httpx.post(
        f"{base_url}/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "oneiric-http-e2e", "version": "0"},
            },
            "id": 1,
        },
        timeout=_CALL_TIMEOUT,
    )
    assert response.status_code == 200, response.text
    session_id = response.headers.get("mcp-session-id")
    assert session_id, "initialize did not return a session id"
    return session_id


def _raw_tool_call(
    base_url: str,
    session_id: str,
    tool: str,
    arguments: dict[str, Any],
    *,
    authorization: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """POST one ``tools/call`` on an established session; return status+body."""
    headers = dict(_JSONRPC_HEADERS)
    headers["mcp-session-id"] = session_id
    if authorization is not None:
        headers["Authorization"] = authorization
    response = httpx.post(
        f"{base_url}/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {"name": tool, "arguments": arguments},
            "id": 2,
        },
        timeout=_CALL_TIMEOUT,
    )
    return response.status_code, _decode_jsonrpc(response)


def _agent_report(
    key: str,
    *,
    runtime_facts: dict[str, Any] | None = None,
    caller_component: str = _DEFAULT_COMPONENT,
) -> dict[str, Any]:
    """Return the five ``oneiric_report_runtime`` arguments for an agent id."""
    return {
        "domain": "agent",
        "key": key,
        "provider": "akosha",
        "runtime_facts": runtime_facts if runtime_facts is not None else {"key": key},
        "caller_component": caller_component,
    }


def _canonical_payload_sha256(runtime_facts: dict[str, Any]) -> str:
    """Recompute the server's 12-hex canonical digest, independently."""
    canonical = json.dumps(
        runtime_facts, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


async def _rejection(
    client: CommonMCPClient, arguments: dict[str, Any]
) -> tuple[str, str]:
    """Return ``(kind, detail)`` for a report call the server must refuse."""
    try:
        result = await client.call_tool(
            "oneiric_report_runtime", arguments, timeout=_CALL_TIMEOUT
        )
    except MCPError as exc:
        return "jsonrpc_error", str(exc)
    ok, payload = tool_result_payload(result)
    assert not ok, f"a refused report must never decode as ok: {payload!r}"
    return "tool_error", str(payload.get("text", ""))


@pytest.fixture
def e2e_server_factory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., _E2EServer]]:
    """Start hermetic Oneiric MCP servers on ``127.0.0.1`` ephemeral ports."""
    # AuthConfig resolves a secret from the environment when one is present;
    # the local_token provider needs none, so keep the ambient values out.
    monkeypatch.delenv("BODAI_SHARED_SECRET", raising=False)
    monkeypatch.delenv("ONEIRIC_SECRET", raising=False)
    signer_key = tmp_path / "signer" / "private_key.pem"
    signer_key.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ONEIRIC_SKILLS_SIGNER_KEY_PATH", str(signer_key))
    running: list[tuple[uvicorn.Server, threading.Thread]] = []

    def _start(
        tokens_file: Path,
        *,
        root: Path,
        token_dir: Path | None = None,
        default_token: _IssuedToken | None = None,
    ) -> _E2EServer:
        registry_root = root / "registry"
        app = _build_mcp(
            root=root, tokens_file=tokens_file, registry_root=registry_root
        ).http_app()
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=0,
                lifespan="on",
                log_level="warning",
            )
        )
        thread = threading.Thread(
            target=server.run, name="oneiric-http-e2e", daemon=True
        )
        thread.start()
        _wait_started(server, thread)
        running.append((server, thread))
        port = server.servers[0].sockets[0].getsockname()[1]
        handle = _E2EServer(
            base_url=f"http://127.0.0.1:{port}",
            root=root,
            tokens_file=tokens_file,
            token_dir=token_dir
            if token_dir is not None
            else tokens_file.parent / "tokens.d",
            registry_path=registry_root / "adapter_registry.json",
            default_token=default_token,
        )
        _wait_for_health(handle)
        return handle

    yield _start
    _shutdown(running)


@pytest.fixture
def e2e_server(
    e2e_server_factory: Callable[..., _E2EServer], tmp_path: Path
) -> _E2EServer:
    """A server whose tmp registry holds one read+write ``akosha`` token."""
    tokens_file = tmp_path / "auth" / "tokens.json"
    token_dir = tmp_path / "auth" / "tokens.d"
    issued = _issue_token(tokens_file, token_dir, component=_DEFAULT_COMPONENT)
    return e2e_server_factory(
        tokens_file, root=tmp_path, token_dir=token_dir, default_token=issued
    )


async def test_handshake_report_roundtrip_and_health_body(
    e2e_server: _E2EServer,
) -> None:
    """A handshaken client reports, and both the registry and /health agree."""
    assert e2e_server.default_token is not None
    runtime_facts = {"tools": 3, "version": "1.2.3", "pid": 4242}
    arguments = _agent_report("akosha-agent", runtime_facts=runtime_facts)

    async with CommonMCPClient(
        e2e_server.mcp_url,
        timeout=_CLIENT_TIMEOUT,
        token=e2e_server.default_token.token,
    ) as client:
        result = await client.call_tool(
            "oneiric_report_runtime", arguments, timeout=_CALL_TIMEOUT
        )

    ok, payload = tool_result_payload(result)
    assert ok, payload
    assert payload["success"] is True
    assert payload["adapter_id"] == "agent:akosha-agent:akosha"
    assert payload["created"] is True
    assert payload["fact_count"] == len(runtime_facts)
    assert payload["payload_sha256"] == _canonical_payload_sha256(runtime_facts)
    assert payload["entities_count"] == 1

    entry = e2e_server.registry()["agent:akosha-agent:akosha"]
    assert entry["runtime_facts"] == runtime_facts
    assert entry["origin"] == "reported"
    assert entry["reported_by"] == _DEFAULT_COMPONENT

    status, body = e2e_server.health()
    assert status == 200
    feed = body["checks"]["runtime_registry"]
    assert feed["status"] == "healthy"
    assert feed["entities_count"] > 0


def test_raw_post_without_handshake_is_rejected(e2e_server: _E2EServer) -> None:
    """A ``tools/call`` POST with no handshake is refused and runs nothing."""
    assert e2e_server.default_token is not None
    response = httpx.post(
        e2e_server.mcp_url,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {e2e_server.default_token.token}",
        },
        json={
            "jsonrpc": "2.0",
            "method": "tools/call",
            "params": {
                "name": "oneiric_report_runtime",
                "arguments": _agent_report("raw-no-handshake"),
            },
            "id": 1,
        },
        timeout=_CALL_TIMEOUT,
    )

    # Pinned SDK surface: 400 + JSON-RPC -32600 "Bad Request: Missing session ID".
    # The SDK still stamps an Mcp-Session-Id header on the refusal, so that
    # header is not evidence of an accepted session — the untouched registry is.
    assert response.status_code == 400
    body = _decode_jsonrpc(response)
    assert body["error"]["code"] == -32600
    assert "session id" in body["error"]["message"].lower()
    assert e2e_server.registry() == {}


async def test_auth_negative_cases_are_mcp_errors_and_anonymous_reads_work(
    e2e_server: _E2EServer,
) -> None:
    """Every refused report is HTTP 200 + an MCP error, and writes nothing."""
    read_only = e2e_server.issue_token("akosha-reader", permissions=("read",))
    revoked = e2e_server.issue_token("akosha-revoked")
    revoke_local_token(tokens_file=e2e_server.tokens_file, token_id=revoked.token_id)
    expired = e2e_server.issue_token("akosha-expired", ttl_days=-1)
    unknown = "onr_0123456789abcdef_never-registered"

    cases: tuple[tuple[str, str | None, str], ...] = (
        # label, Authorization header (None = anonymous), expected surface
        ("anonymous", None, "tool_error"),
        ("read-only-token", f"Bearer {read_only.token}", "tool_error"),
        ("unknown-token", f"Bearer {unknown}", "jsonrpc_error"),
        ("revoked-token", f"Bearer {revoked.token}", "jsonrpc_error"),
        ("expired-token", f"Bearer {expired.token}", "jsonrpc_error"),
        ("malformed-header", "Token not-a-bearer", "tool_error"),
    )
    for label, authorization, expected in cases:
        session_id = _raw_initialize(e2e_server.base_url)
        status, body = _raw_tool_call(
            e2e_server.base_url,
            session_id,
            "oneiric_report_runtime",
            _agent_report(f"rejected-{label}"),
            authorization=authorization,
        )
        assert status == 200, f"{label}: {body}"
        assert _body_kind(body) == expected, f"{label}: {body}"
        if expected == "jsonrpc_error":
            # Pinned: the middleware's AuthError becomes a -32603 envelope.
            assert body["error"]["code"] == -32603, f"{label}: {body}"

    # The client sees the same two shapes.
    async with CommonMCPClient(e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT) as client:
        kind, detail = await _rejection(client, _agent_report("rejected-anon-client"))
    assert kind == "tool_error"
    assert "Authentication required" in detail

    async with CommonMCPClient(
        e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT, token=unknown
    ) as client:
        kind, _detail = await _rejection(
            client, _agent_report("rejected-unknown-client")
        )
    assert kind == "jsonrpc_error"

    # An unsafe registry file (group/other bits) fails closed, then recovers.
    os.chmod(e2e_server.tokens_file, 0o644)
    try:
        session_id = _raw_initialize(e2e_server.base_url)
        status, body = _raw_tool_call(
            e2e_server.base_url,
            session_id,
            "oneiric_report_runtime",
            _agent_report("rejected-unsafe-registry"),
            authorization=f"Bearer {unknown}",
        )
        assert status == 200
        assert _body_kind(body) == "jsonrpc_error"
    finally:
        os.chmod(e2e_server.tokens_file, 0o600)

    # Nothing above wrote, and anonymous reads are still served.
    assert e2e_server.registry() == {}
    async with CommonMCPClient(e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT) as client:
        result = await client.call_tool(
            "oneiric_list_adapters", {}, timeout=_CALL_TIMEOUT
        )
    ok, payload = tool_result_payload(result)
    assert ok, payload
    assert payload["success"] is True


async def test_missing_empty_or_corrupt_tokens_file_starts_and_rejects_all_tokens(
    tmp_path: Path, e2e_server_factory: Callable[..., _E2EServer]
) -> None:
    """A server with no usable registry starts, reads anonymously, refuses all."""
    for label, content in (
        ("missing", None),
        ("empty", ""),
        ("corrupt", "{not-json"),
    ):
        root = tmp_path / label
        tokens_file = root / "auth" / "tokens.json"
        if content is not None:
            _write_private_file(tokens_file, content)
        server = e2e_server_factory(tokens_file, root=root)

        status, _body = server.health()
        assert status in (200, 503), f"{label}: /health must answer"

        async with CommonMCPClient(server.mcp_url, timeout=_CLIENT_TIMEOUT) as client:
            result = await client.call_tool(
                "oneiric_list_adapters", {}, timeout=_CALL_TIMEOUT
            )
        ok, payload = tool_result_payload(result)
        assert ok, f"{label}: {payload}"
        assert payload["success"] is True

        bearer = "onr_0123456789abcdef_never-registered"
        async with CommonMCPClient(
            server.mcp_url, timeout=_CLIENT_TIMEOUT, token=bearer
        ) as client:
            kind, _detail = await _rejection(client, _agent_report(f"{label}-rejected"))
        assert kind == "jsonrpc_error", label
        assert server.registry() == {}, label


async def test_write_only_token_rejected_on_read_tool_but_allowed_for_report(
    e2e_server: _E2EServer,
) -> None:
    """A presented principal's exact permission is enforced on both paths."""
    token = e2e_server.issue_token(
        _DEFAULT_COMPONENT, permissions=("write",), keep_existing=True
    )

    async with CommonMCPClient(
        e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT, token=token.token
    ) as client:
        result = await client.call_tool(
            "oneiric_list_adapters", {}, timeout=_CALL_TIMEOUT
        )
        ok, payload = tool_result_payload(result)
        assert not ok, payload
        assert "lacks read" in str(payload.get("text", ""))

        result = await client.call_tool(
            "oneiric_report_runtime",
            _agent_report("write-only"),
            timeout=_CALL_TIMEOUT,
        )
    ok, payload = tool_result_payload(result)
    assert ok, payload
    assert payload["success"] is True
    assert payload["adapter_id"] == "agent:write-only:akosha"


async def test_token_rotation_reloads_over_http_without_restart(
    e2e_server: _E2EServer,
) -> None:
    """A default rotation revokes the old token and the server picks it up."""
    old = e2e_server.default_token
    assert old is not None
    new = e2e_server.issue_token(_DEFAULT_COMPONENT)

    async with CommonMCPClient(
        e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT, token=new.token
    ) as client:
        result = await client.call_tool(
            "oneiric_report_runtime", _agent_report("rotated"), timeout=_CALL_TIMEOUT
        )
    ok, payload = tool_result_payload(result)
    assert ok, payload

    async with CommonMCPClient(
        e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT, token=old.token
    ) as client:
        kind, _detail = await _rejection(client, _agent_report("rotated-old"))
    assert kind == "jsonrpc_error"

    # Same process, same socket: only the rotated report landed.
    assert set(e2e_server.registry()) == {"agent:rotated:akosha"}
    status, _body = e2e_server.health()
    assert status == 200


async def test_cli_issued_token_roundtrips_to_common_mcp_client(
    tmp_path: Path,
    e2e_server_factory: Callable[..., _E2EServer],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``oneiric auth issue-token`` output is what a component client presents."""
    monkeypatch.delenv("ONEIRIC_MCP_TOKEN_SESSION_BUDDY", raising=False)
    tokens_file = tmp_path / "cli" / "auth" / "tokens.json"
    token_dir = tmp_path / "cli" / "auth" / "tokens.d"

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "oneiric",
        "auth",
        "issue-token",
        "--component",
        "session-buddy",
        "--tokens-file",
        str(tokens_file),
        "--out-dir",
        str(token_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=_REPO_ROOT,
    )
    stdout_bytes, stderr_bytes = await asyncio.wait_for(
        process.communicate(), timeout=_CLI_TIMEOUT
    )
    assert process.returncode == 0, stderr_bytes.decode(errors="replace")

    token = await asyncio.to_thread(
        resolve_service_token, "session-buddy", token_dir=token_dir
    )
    assert token not in stdout_bytes.decode(errors="replace")
    assert token not in stderr_bytes.decode(errors="replace")

    server = e2e_server_factory(tokens_file, root=tmp_path / "cli")
    async with CommonMCPClient(
        server.mcp_url, timeout=_CLIENT_TIMEOUT, token=token
    ) as client:
        result = await client.call_tool(
            "oneiric_report_runtime",
            {
                "domain": "component",
                "key": "session-buddy",
                "provider": "session-buddy",
                "runtime_facts": {"tools": 7},
                "caller_component": "session-buddy",
            },
            timeout=_CALL_TIMEOUT,
        )
    ok, payload = tool_result_payload(result)
    assert ok, payload
    assert payload["adapter_id"] == "component:session-buddy:session-buddy"
    assert payload["created"] is True


async def test_parallel_and_sequential_reports_and_registry_integrity(
    e2e_server: _E2EServer,
) -> None:
    """25 reports (20 sequential + 5 concurrent) all land, none is lost."""
    assert e2e_server.default_token is not None
    token = e2e_server.default_token.token

    async with CommonMCPClient(
        e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT, token=token
    ) as client:
        for index in range(20):
            result = await client.call_tool(
                "oneiric_report_runtime",
                _agent_report(f"seq-{index:02d}"),
                timeout=_CALL_TIMEOUT,
            )
            ok, payload = tool_result_payload(result)
            assert ok, payload

    async def _concurrent(index: int) -> tuple[bool, dict[str, Any]]:
        async with CommonMCPClient(
            e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT, token=token
        ) as client:
            result = await client.call_tool(
                "oneiric_report_runtime",
                _agent_report(f"par-{index:02d}"),
                timeout=_CALL_TIMEOUT,
            )
        return tool_result_payload(result)

    outcomes = await asyncio.gather(*(_concurrent(index) for index in range(5)))
    for ok, payload in outcomes:
        assert ok, payload

    expected = {f"agent:seq-{index:02d}:akosha" for index in range(20)} | {
        f"agent:par-{index:02d}:akosha" for index in range(5)
    }
    assert set(e2e_server.registry()) == expected

    status, body = e2e_server.health()
    assert status == 200
    feed = body["checks"]["runtime_registry"]
    assert feed["status"] == "healthy"
    assert feed["entities_count"] == 25

    # Every client context exited cleanly: a fresh session still works.
    async with CommonMCPClient(
        e2e_server.mcp_url, timeout=_CLIENT_TIMEOUT, token=token
    ) as client:
        result = await client.call_tool(
            "oneiric_list_adapters", {}, timeout=_CALL_TIMEOUT
        )
    ok, payload = tool_result_payload(result)
    assert ok, payload
    assert payload["count"] == 25


async def test_list_adapters_legacy_keys_snapshot(e2e_server: _E2EServer) -> None:
    """``oneiric_list_adapters`` keeps every legacy key; extras are additive."""
    assert e2e_server.default_token is not None

    async with CommonMCPClient(
        e2e_server.mcp_url,
        timeout=_CLIENT_TIMEOUT,
        token=e2e_server.default_token.token,
    ) as client:
        await client.call_tool(
            "oneiric_report_runtime",
            _agent_report("snapshot"),
            timeout=_CALL_TIMEOUT,
        )
        result = await client.call_tool(
            "oneiric_list_adapters", {}, timeout=_CALL_TIMEOUT
        )

    ok, payload = tool_result_payload(result)
    assert ok, payload
    assert {"success", "count", "adapters"} <= set(payload)
    assert payload["count"] == len(payload["adapters"]) == 1
    for adapter in payload["adapters"]:
        assert LEGACY_ADAPTER_KEYS <= set(adapter)
        assert set(adapter) - LEGACY_ADAPTER_KEYS <= ADDITIVE_ADAPTER_KEYS
