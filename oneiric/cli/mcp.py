"""``oneiric mcp`` CLI subcommand — FastMCP server lifecycle (REQ-007).

Mirrors the HTTP CLI's ``start|stop|status|health`` shape so the FastMCP
server can be operated the same way operators already start, stop, probe,
and query the substrate HTTP server.

Auth wiring (REQ-006): config flows through ``oneiric.core.config.load_settings()``
— XDG + project + env layers (10 layers total, per
``oneiric/core/config.py:316-516``). The ``auth:`` block is typed as
``OneiricSettings.auth`` (REQ-CLI-XDG-002) and binds from the YAML layers
(Plan 16 Task 3). Env vars (``ONEIRIC_AUTH_*``) overlay at
:func:`_load_auth_from_settings` call time via
:meth:`OneiricMCPAuthConfig.from_env` so the REQ-006 contract is
preserved. The default :func:`_build_provider_factories` returns ``{}`` so
the CLI can be exercised standalone; production environments wire their
provider constructors (e.g. JWT, OIDC) in the settings loader before
calling ``start``.

2026-10-05 (XDG loader migration): the legacy ``~/.oneiric/settings.yaml``
reader (``load_yaml_auth_section``) is dropped. The CLI now reads
``OneiricSettings.auth`` from the XDG loader; operators who relied on
the legacy file should migrate their ``auth:`` block to
``~/.config/oneiric/local.yaml``. See
``docs/plans/2026-10-05-oneiric-cli-loader-xdg-migration.md`` Phase 3.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import socket
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import typer
from mcp_common.auth.identity import IdentityProviderSpec
from mcp_common.auth.provider import IdentityProvider

from oneiric.cli.base import ExitCode
from oneiric.core.logging import get_logger
from oneiric.mcp.config import (
    OneiricMCPAuthConfig,
    load_auth_config,
)

logger = get_logger("cli.mcp")

DEFAULT_MCP_PORT = 8681
DEFAULT_PID_FILE = Path(".oneiric_cache") / "mcp.pid"


def _resolve_port(port_option: int | None) -> int:
    if port_option is not None:
        return port_option
    env_port = os.getenv("ONEIRIC_MCP_PORT")
    if env_port:
        try:
            return int(env_port)
        except ValueError:
            logger.warning("invalid-mcp-port-env", value=env_port)
    return DEFAULT_MCP_PORT


def _resolve_pid_file(pid_file: str | None, cache_dir: str | None) -> Path:
    if pid_file is not None:
        return Path(pid_file)
    if cache_dir:
        return Path(cache_dir) / "mcp.pid"
    return DEFAULT_PID_FILE


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _write_pid_file(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid}\n")


def _read_pid_file(path: Path) -> int | None:
    try:
        text = path.read_text().strip()
    except FileNotFoundError:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _clear_pid_file(path: Path) -> None:
    path.unlink(missing_ok=True)


def _load_auth_from_settings() -> OneiricMCPAuthConfig:
    """Load OneiricMCPAuthConfig from OneiricSettings + env-var overrides (REQ-006).

    Reads ``settings.auth`` (typed ``OneiricMCPAuthConfig`` per
    REQ-CLI-XDG-002) from the XDG-compliant ``load_settings(project_name="oneiric")``
    loader and applies the env-var overlay via
    :meth:`OneiricMCPAuthConfig.from_env`. Precedence: env var > YAML-bound
    field value > model default. The overlay input is
    ``settings.auth.model_dump()`` — the auth field is a Pydantic model, so
    ``vars()`` is not the contract.

    The legacy ``load_yaml_auth_section()`` path that read
    ``~/.oneiric/settings.yaml`` directly is dropped — the same YAML keys
    are now reachable through the XDG loader (file at
    ``~/.config/oneiric/local.yaml`` or the project-layer
    ``settings/oneiric.yaml``). REQ-CLI-XDG-001.
    """
    from oneiric.core.config import load_settings

    settings = load_settings(
        project_name="oneiric",
        project_root=Path(__file__).resolve().parent.parent.parent,
    )
    return OneiricMCPAuthConfig.from_env(settings.auth.model_dump())


def _build_provider_factories() -> dict[
    str, Callable[[dict[str, Any]], IdentityProvider]
]:
    """Return the provider factory map wired into ``load_auth_config``.

    Extension point: this stub returns ``{}`` so the ``start`` command
    can be exercised in dev/CI without an operator-supplied provider.
    Production deployments wire their JWT/OIDC/etc. constructors here
    (or, more commonly, hand a pre-populated dict to ``start`` via the
    settings loader). When ``auth.enabled=True`` and this returns
    ``{}``, ``load_auth_config`` raises the documented ``RuntimeError`` —
    by design: opt-in auth must never silently start without providers.
    """
    return {}


def _build_processor_from_settings(
    settings_path: Path | None = None,
) -> Any:
    """Construct a WorkflowTaskProcessor from the vendored CLI's settings.

    REQ-009 (launcher plan §5 Phase 2 task 2.3): the vendored ``oneiric mcp
    start`` path historically called ``build_mcp_server(...)`` without
    ``processor=``, then crashed at the first ``schedule_task`` call with
    ``RuntimeError: schedule_task requires a processor; none supplied.``
    This helper wires the processor up-front using settings loaded via the
    XDG loader (same path :func:`_load_auth_from_settings` uses).

    Resolves the minimum collaboration graph that
    :class:`oneiric.mcp.scheduler.WorkflowTaskProcessor` requires:
    ``LayerSettings + Resolver + LifecycleManager + WorkflowBridge``.
    If a collaborator cannot be imported (rare in vendored-CLI-only
    environments that never imported the runtime subsystem), falls back
    to a stub processor that emits a warning on the first ``schedule_task``
    call so the misconfiguration is observed rather than swallowed.

    Returns:
        Either a real :class:`WorkflowTaskProcessor` instance, or a
        ``_StubProcessor`` warning object that satisfies the
        ``_ProcessorLike`` protocol used by ``build_mcp_server``.
    """
    try:
        from oneiric.core.config import load_settings
        from oneiric.mcp.scheduler import WorkflowTaskProcessor
    except ImportError:
        logger.warning("oneiric-mcp-cannot-import-scheduler-using-stub")
        return _StubProcessor()

    settings = load_settings(
        project_name="oneiric",
        project_root=(
            settings_path.parent
            if settings_path is not None
            else Path(__file__).resolve().parent.parent.parent
        ),
    )

    # Minimal collaboration graph for WorkflowTaskProcessor.process().
    # WorkflowBridge(resolver, lifecycle, settings.workflows, activity_store=...,
    #                 task_bridge=..., checkpoint_store=..., queue_bridge=...).
    # In the vendored CLI we construct only the collaborators that
    # WorkflowTaskProcessor.process() transitively invokes
    # (workflow_bridge.execute_dag). Activity/task/checkpoint stores are
    # left None — bridge.execute_dag tolerates None for stores it doesn't
    # touch — and downstream tools that DO need a store catch the missing
    # dependency at the point-of-use with a typed error (vs. a startup
    # explosion). This keeps the vendored CLI's startup deterministic.
    try:
        from oneiric.core.config import resolver_settings_from_config
        from oneiric.core.lifecycle import LifecycleManager
        from oneiric.core.resolution import Resolver
        from oneiric.domains.workflows import WorkflowBridge
    except ImportError:
        logger.warning("oneiric-mcp-cannot-import-bridge-using-stub")
        return _StubProcessor()

    try:
        resolver = Resolver(settings=resolver_settings_from_config(settings))
        lifecycle = LifecycleManager(resolver)
        workflow_bridge = WorkflowBridge(
            resolver,
            lifecycle,
            settings.workflows,
        )
    except Exception as exc:  # noqa: BLE001 — cli_top_level: bridge init failure degrades to stub processor
        logger.warning(
            "oneiric-mcp-processor-bridge-init-failed-using-stub",
            error=str(exc),
        )
        return _StubProcessor()

    return WorkflowTaskProcessor(workflow_bridge=workflow_bridge)


class _StubProcessor:
    """Stand-in processor for vendored-CLI environments lacking bridge imports.

    Implements the structural ``_ProcessorLike`` protocol
    (``.process(payload) -> dict``) so it can stand in wherever a real
    WorkflowTaskProcessor is expected. Emits a one-shot warning on the
    first ``process()`` call so operators see the misconfiguration in
    the logs rather than encountering a silent failure at the tool layer.
    """

    _warned: bool = False

    async def process(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not _StubProcessor._warned:
            logger.warning(
                "oneiric-mcp-schedule-task-via-stub-processor",
                note=(
                    "StubProcessor active — runtime bridge unavailable "
                    "in vendored CLI environment. Install the oneiric "
                    "runtime subsystem OR run via the canonical "
                    "mcp_common.server.launcher.launch() entrypoint."
                ),
            )
            _StubProcessor._warned = True
        raise RuntimeError(
            "schedule_task requires the oneiric runtime subsystem "
            "(WorkflowTaskProcessor could not be constructed in the "
            "vendored CLI environment). Install the runtime subsystem OR "
            "run via the canonical mcp_common.server.launcher.launch()."
        )


def _probe_port(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _is_loopback_host(host: str) -> bool:
    """Return True iff every resolved address for ``host`` is a loopback address.

    Used by :func:`_enforce_public_network_auth_safety` to gate non-loopback
    binds on auth being enabled. Resolves the host via
    :func:`socket.getaddrinfo` so symbolic names (e.g. ``localhost``,
    ``myhost.local``) and dual-stack records are checked against every
    concrete address, not just the textual representation. Returns False on
    resolution failure (defensive — a host we cannot resolve is not safe to
    assume is loopback).
    """
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    if not infos:
        return False
    for info in infos:
        sockaddr = info[4]
        # sockaddr is `tuple | tuple | tuple` — always truthy; ty flags `if not sockaddr`
        # as redundant. Skip the redundant check and unpack directly.
        ip_text = sockaddr[0]
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError:
            return False
        if not ip.is_loopback:
            return False
    return True


def _enforce_public_network_auth_safety(host: str, auth_enabled: bool) -> None:
    """Refuse to bind a FastMCP server to a non-loopback interface with auth disabled.

    Spec ruling (docs/specs/2026-09-16-oneiric-fastmcp-pivot-design.md §8 Q3):
    FastMCP defaults to 127.0.0.1 so the missing-auth-network-exposure finding is
    eliminated by default. Operators who opt in to a public bind MUST also enable
    auth — the BearerTokenMiddleware is the only thing keeping the substrate
    tools from accepting anonymous writes over the network.

    Raises :class:`typer.BadParameter` (so the operator sees a usage-shaped
    error) when both: (a) ``host`` is non-loopback and (b) ``auth_enabled``
    is False. The check intentionally uses the *resolved* auth config
    (``mcp_auth_config.enabled`` post-``load_auth_config``), not the raw
    OneiricMCPAuthConfig — the resolved value drives whether
    ``build_mcp_server`` actually wires :class:`BearerTokenMiddleware`.
    """
    if auth_enabled:
        return
    if _is_loopback_host(host):
        return
    raise typer.BadParameter(
        f"refusing to bind FastMCP to non-loopback interface {host!r} with "
        "auth disabled. The substrate tools (read_settings, write_settings, "
        "schedule_task, etc.) would accept anonymous network writes. "
        "Either bind to a loopback address (127.0.0.1, ::1, localhost) OR "
        "enable auth: set auth.enabled=true in ~/.config/oneiric/local.yaml "
        "or set env var ONEIRIC_AUTH_ENABLED=1, "
        "and configure at least one provider in auth.providers.<name>.",
        param_hint="--host",
    )


mcp_app = typer.Typer(help="FastMCP server lifecycle (REQ-007).")


@mcp_app.command("start")
def mcp_start(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Interface for the FastMCP server."
    ),
    port: int | None = typer.Option(
        None,
        "--port",
        metavar="PORT",
        help="TCP port (defaults to $ONEIRIC_MCP_PORT or 8681).",
    ),
    pid_file: Path | None = typer.Option(
        None,
        "--pid-file",
        metavar="PATH",
        help="Path to PID file (defaults to <cache_dir>/mcp.pid).",
    ),
    foreground: bool = typer.Option(
        False,
        "--foreground",
        help="Run in the foreground (do not detach). Default is detached background.",
    ),
    cache_dir: str | None = typer.Option(
        None,
        "--cache-dir",
        metavar="PATH",
        help="Override Oneiric cache directory for PID file placement.",
    ),
) -> None:
    """Start the FastMCP server (detached unless ``--foreground``)."""
    from oneiric.mcp.server import build_mcp_server

    resolved_port = _resolve_port(port)
    resolved_pid = _resolve_pid_file(str(pid_file) if pid_file else None, cache_dir)

    existing_pid = _read_pid_file(resolved_pid)
    if existing_pid is not None and _is_pid_alive(existing_pid):
        typer.echo(
            f"MCP server already running on PID {existing_pid} "
            f"(pid file: {resolved_pid})"
        )
        raise typer.Exit(code=ExitCode.ERROR)

    auth_config = _load_auth_from_settings()
    provider_factories = _build_provider_factories()
    mcp_auth_config, mcp_providers = load_auth_config(
        auth_config, provider_factories=provider_factories
    )

    # Guard spec §8 Q3: refuse to bind a non-loopback interface when auth is
    # disabled. Runs *after* load_auth_config so the resolved
    # ``mcp_auth_config.enabled`` is what ``build_mcp_server`` will act on;
    # runs *before* both the foreground run_async path and the detached
    # subprocess spawn, so the unauthorized child is never created.
    _enforce_public_network_auth_safety(
        host=host,
        auth_enabled=bool(mcp_auth_config.enabled),
    )
    mcp_processor = _build_processor_from_settings()
    server = build_mcp_server(
        config=SimpleNamespace(name="oneiric"),
        auth_config=mcp_auth_config,
        providers=mcp_providers,
        processor=mcp_processor,
    )

    if not foreground:
        # Detach via subprocess so the CLI returns immediately.
        import subprocess
        import sys

        cmd = [
            sys.executable,
            "-m",
            "oneiric.cli",
            "mcp",
            "start",
            "--host",
            host,
            "--port",
            str(resolved_port),
            "--foreground",
        ]
        if cache_dir is not None:
            cmd.extend(["--cache-dir", cache_dir])
        if pid_file is not None:
            cmd.extend(["--pid-file", str(pid_file)])

        proc = subprocess.Popen(  # CLI detaches its own server
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        # Wait briefly for the child to write its PID file.
        for _ in range(50):
            if resolved_pid.exists():
                break
            import time

            time.sleep(0.1)
        typer.echo(
            f"MCP server starting on http://{host}:{resolved_port} "
            f"(pid file: {resolved_pid}, detached pid: {proc.pid})"
        )
        return

    # Foreground path: run the async server loop and write our own PID.
    _write_pid_file(resolved_pid, os.getpid())

    async def _serve_forever() -> None:
        # REQ-010 (launcher plan §5 Phase 2 task 2.2): pass transport="http"
        # so FastMCP's TransportMixin dispatches to run_http_async() instead
        # of run_stdio_async() (the historical bare-host/port call landed in
        # stdio, which throws TypeError: TransportMixin.run_stdio_async()
        # got an unexpected keyword argument 'host').
        await server.run_async(
            transport="http",
            host=host,
            port=resolved_port,
        )

    try:
        asyncio.run(_serve_forever())
    except KeyboardInterrupt:  # pragma: no cover - cooperative shutdown
        logger.info("mcp-cli-foreground-interrupted")
    finally:
        _clear_pid_file(resolved_pid)


@mcp_app.command("stop")
def mcp_stop(
    pid_file: Path | None = typer.Option(
        None, "--pid-file", metavar="PATH", help="Path to PID file."
    ),
    cache_dir: str | None = typer.Option(
        None, "--cache-dir", metavar="PATH", help="Cache directory override."
    ),
    timeout_seconds: float = typer.Option(
        5.0,
        "--timeout",
        metavar="SECONDS",
        help="Seconds to wait for graceful shutdown before SIGKILL.",
    ),
) -> None:
    """Stop the FastMCP server (reads PID file, sends SIGTERM)."""
    resolved_pid = _resolve_pid_file(str(pid_file) if pid_file else None, cache_dir)
    pid = _read_pid_file(resolved_pid)
    if pid is None or not _is_pid_alive(pid):
        typer.echo(f"MCP server is not running (pid file: {resolved_pid})")
        _clear_pid_file(resolved_pid)
        raise typer.Exit(code=ExitCode.ERROR)

    import signal

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        typer.echo(f"Failed to stop MCP server (pid={pid}): {exc}")
        _clear_pid_file(resolved_pid)
        raise typer.Exit(code=ExitCode.ERROR) from exc

    # Wait up to timeout_seconds for the process to exit.
    import time

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            break
        time.sleep(0.1)
    else:
        # Still alive after timeout — escalate.
        with suppress(OSError):
            os.kill(pid, signal.SIGKILL)

    _clear_pid_file(resolved_pid)
    typer.echo(f"MCP server stopped (pid={pid})")


@mcp_app.command("status")
def mcp_status(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Interface to probe for live status."
    ),
    port: int | None = typer.Option(
        None,
        "--port",
        metavar="PORT",
        help="Port to probe (defaults to $ONEIRIC_MCP_PORT or 8681).",
    ),
    pid_file: Path | None = typer.Option(
        None, "--pid-file", metavar="PATH", help="Path to PID file."
    ),
    cache_dir: str | None = typer.Option(
        None, "--cache-dir", metavar="PATH", help="Cache directory override."
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit status as JSON."),
) -> None:
    """Show whether the FastMCP server is running."""
    resolved_port = _resolve_port(port)
    resolved_pid = _resolve_pid_file(str(pid_file) if pid_file else None, cache_dir)
    pid = _read_pid_file(resolved_pid)
    pid_alive = pid is not None and _is_pid_alive(pid)
    port_open = _probe_port(host, resolved_port)

    payload = {
        "running": pid_alive,
        "pid": pid,
        "pid_file": str(resolved_pid),
        "pid_file_exists": resolved_pid.exists(),
        "host": host,
        "port": resolved_port,
        "port_reachable": port_open,
    }

    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return

    if pid_alive:
        typer.echo(f"MCP server is running (PID: {pid}, port: {resolved_port})")
    else:
        typer.echo("MCP server is not running")
        if resolved_pid.exists():
            typer.echo(f"Stale PID file: {resolved_pid}")
    if port_open:
        typer.echo(f"Port {resolved_port} on {host}: reachable")
    else:
        typer.echo(f"Port {resolved_port} on {host}: unreachable")


@mcp_app.command("health")
def mcp_health(
    host: str = typer.Option(
        "127.0.0.1", "--host", help="Interface for the health probe."
    ),
    port: int | None = typer.Option(
        None,
        "--port",
        metavar="PORT",
        help="Port to probe (defaults to $ONEIRIC_MCP_PORT or 8681).",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit health as JSON."),
) -> None:
    """Probe the FastMCP server's /health endpoint."""
    import httpx2 as httpx

    resolved_port = _resolve_port(port)
    url = f"http://{host}:{resolved_port}/health"
    try:
        response = httpx.get(url, timeout=2.0)
    except httpx.HTTPError as exc:
        typer.echo(f"MCP server unreachable at {url}: {exc}")
        raise typer.Exit(code=ExitCode.UNAVAILABLE) from exc

    body: dict[str, object] = {}
    try:
        body = response.json()
    except ValueError, json.JSONDecodeError:
        body = {"raw": response.text}

    if json_output:
        typer.echo(
            json.dumps(
                {
                    "url": url,
                    "status_code": response.status_code,
                    "body": body,
                },
                indent=2,
            )
        )
    else:
        typer.echo(f"GET {url} -> {response.status_code}")
        typer.echo(json.dumps(body, indent=2))

    if response.status_code != 200:
        raise typer.Exit(code=ExitCode.UNAVAILABLE)


__all__ = [
    "IdentityProviderSpec",
    "_build_provider_factories",
    "_clear_pid_file",
    "_enforce_public_network_auth_safety",
    "_is_loopback_host",
    "_is_pid_alive",
    "_load_auth_from_settings",
    "_read_pid_file",
    "_resolve_pid_file",
    "_resolve_port",
    "mcp_app",
]
