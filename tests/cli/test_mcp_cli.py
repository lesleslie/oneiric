"""Tests for the ``oneiric mcp`` CLI subcommand (REQ-007).

Verifies the Typer app shape (``mcp_app`` is registered with the four
expected subcommands) and the help output is human-readable. The actual
lifecycle helpers (``_resolve_pid_file``, ``_is_pid_alive``, etc.) are
exercised in tests/cli/test_http_cli.py — those modules share the same
template so we don't duplicate the same shapes here.
"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest
import typer
from mcp_common.auth.providers.local_token import LocalTokenIdentityProvider
from typer.testing import CliRunner

from oneiric.cli.mcp import (
    _enforce_public_network_auth_safety,
    _is_loopback_host,
    _load_auth_from_settings,
    mcp_app,
)
from oneiric.mcp.config import build_provider_factories


def test_mcp_app_is_typer_with_four_subcommands() -> None:
    """``mcp_app`` exposes start/stop/status/health (REQ-007)."""
    assert isinstance(mcp_app, typer.Typer)
    # Typer stores registered commands in ``registered_commands``.
    names = {cmd.name for cmd in mcp_app.registered_commands}
    assert names == {"start", "stop", "status", "health"}


def test_mcp_app_help_output_lists_subcommands() -> None:
    """``oneiric mcp --help`` lists all four subcommands."""
    runner = CliRunner()
    result = runner.invoke(mcp_app, ["--help"])
    assert result.exit_code == 0
    output = result.output
    for subcommand in ("start", "stop", "status", "health"):
        assert subcommand in output, f"missing '{subcommand}' in --help output"


def test_build_provider_factories_wires_local_token() -> None:
    """``start`` wires the local-token factory owned by ``oneiric.mcp.config``."""
    factories = build_provider_factories()
    assert set(factories) == {"local_token"}
    provider = factories["local_token"](
        {"type": "local_token", "tokens_file": "~/t.json"}
    )
    assert isinstance(provider, LocalTokenIdentityProvider)
    # mcp-common 0.40.0 keeps the path private; ``~`` must be expanded.
    assert provider._tokens_file == Path("~/t.json").expanduser()


def test_load_auth_from_settings_returns_disabled_when_no_layers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No XDG layer populated -> defaults (auth disabled, no providers).

    REQ-CLI-XDG-001: ``_load_auth_from_settings`` now reads via
    ``load_settings(project_name="oneiric")`` instead of the legacy
    ``~/.oneiric/settings.yaml`` reader. With no XDG local.yaml and no
    project-layer settings file providing an ``auth:`` block, the
    result is the same trusted-network default the legacy reader
    produced when its file was missing (REQ-006).

    The committed project layer ships an ``auth:`` block (Plan 16
    Task 3) and the YAML layers now bind it, so the loader is anchored
    at an empty project root with an empty XDG directory to pin the
    no-layers default.
    """
    from oneiric.core.config import load_settings as real_load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for key in (
        "ONEIRIC_CONFIG",
        "ONEIRIC_AUTH",
        "ONEIRIC_AUTH_ENABLED",
        "ONEIRIC_AUTH_DEFAULT_PROVIDER",
        "ONEIRIC_AUTH_TRUSTED_ISSUERS",
        "ONEIRIC_AUTH__ENABLED",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(
        "oneiric.core.config.load_settings",
        lambda **_kwargs: real_load_settings(
            project_name="oneiric", project_root=tmp_path
        ),
    )

    config = _load_auth_from_settings()
    assert config.enabled is False
    assert config.default_provider is None
    assert config.providers == {}


class TestIsLoopbackHost:
    """``_is_loopback_host`` correctly classifies loopback vs public bindings.

    Spec §8 Q3: the FastMCP transport defaults to loopback, so the only way
    the public-network-auth gap opens is via an explicit non-loopback bind.
    The classifier must reject wildcard addresses (``0.0.0.0``, ``::``) and
    all non-127/8 IPv4 + non-::1 IPv6 forms.
    """

    def test_ipv4_loopback(self) -> None:
        assert _is_loopback_host("127.0.0.1") is True
        assert _is_loopback_host("127.0.0.2") is True  # 127.0.0.0/8 is all-loopback

    def test_ipv4_unspecified_is_not_loopback(self) -> None:
        # 0.0.0.0 binds all interfaces — must NOT be treated as loopback.
        assert _is_loopback_host("0.0.0.0") is False

    def test_ipv4_public_is_not_loopback(self) -> None:
        assert _is_loopback_host("8.8.8.8") is False
        assert _is_loopback_host("192.168.1.1") is False
        assert _is_loopback_host("10.0.0.1") is False

    def test_ipv6_loopback(self) -> None:
        assert _is_loopback_host("::1") is True

    def test_ipv6_unspecified_is_not_loopback(self) -> None:
        assert _is_loopback_host("::") is False

    def test_localhost_symbolic(self) -> None:
        # ``localhost`` must resolve to a loopback address on the test host.
        # If the test machine has ``localhost`` configured to a non-loopback
        # IP (a misconfigured /etc/hosts), skip rather than fail spuriously.
        try:
            infos = socket.getaddrinfo("localhost", None, type=socket.SOCK_STREAM)
        except socket.gaierror:
            pytest.skip("localhost is not resolvable on this test machine")
        resolved_addrs = {info[4][0] for info in infos if info[4]}
        result = _is_loopback_host("localhost")
        # The classifier is conservative: every resolved address must be loopback.
        # This means ``localhost`` only classifies as loopback if all its
        # addresses (including any dual-stack fallbacks) are loopback.
        for addr in resolved_addrs:
            ip = addr.split("%")[0]  # drop IPv6 zone
            assert addr.startswith("127.") or ip == "::1"
        assert result is True

    def test_unresolvable_host_returns_false(self) -> None:
        # Defensive: an unresolvable hostname is not safe to assume is loopback.
        assert _is_loopback_host("definitely-not-a-real-host.invalid") is False


class TestEnforcePublicNetworkAuthSafety:
    """Guard raises on non-loopback bind WITHOUT auth (per spec §8 Q3).

    Four-cell matrix; the only illegal cell is (non-loopback, auth=False).
    """

    def test_loopback_with_auth_disabled_passes(self) -> None:
        # 127.0.0.1 + no auth = safe (trusted-network default).
        _enforce_public_network_auth_safety(host="127.0.0.1", auth_enabled=False)

    def test_loopback_with_auth_enabled_passes(self) -> None:
        _enforce_public_network_auth_safety(host="127.0.0.1", auth_enabled=True)

    def test_non_loopback_with_auth_enabled_passes(self) -> None:
        # 0.0.0.0 + auth=true = public bind with guard.
        _enforce_public_network_auth_safety(host="0.0.0.0", auth_enabled=True)

    def test_non_loopback_with_auth_disabled_raises(self) -> None:
        # 0.0.0.0 + auth=false = the loophole; guard refuses.
        with pytest.raises(typer.BadParameter) as exc_info:
            _enforce_public_network_auth_safety(host="0.0.0.0", auth_enabled=False)
        # BadParameter exposes ``param_hint`` so the operator sees the flag
        # in the usage-shaped error message.
        assert exc_info.value.param_hint == "--host"
        assert "non-loopback" in str(exc_info.value)

    def test_public_ipv4_with_auth_disabled_raises(self) -> None:
        with pytest.raises(typer.BadParameter):
            _enforce_public_network_auth_safety(host="192.168.1.1", auth_enabled=False)


__all__ = [
    "_enforce_public_network_auth_safety",
    "_is_loopback_host",
    "_load_auth_from_settings",
    "build_provider_factories",
    "mcp_app",
]
