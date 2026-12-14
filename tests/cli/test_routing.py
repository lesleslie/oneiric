"""The operator diagnostic uses the installed routing API without egress."""

import json

import pytest
from typer.testing import CliRunner

from oneiric.cli import app


def test_resolve_reports_provider_without_credentials_in_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ONEIRIC_CONFIG", raising=False)
    monkeypatch.setenv("MINIMAX_API_KEY", "test-key-not-for-output")
    result = CliRunner().invoke(app, ["routing", "resolve", "simple"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.splitlines()[-1]) == {
        "task": "simple",
        "model": "MiniMax-M3.1-Flash",
        "provider": "minimax-anthropic",
        "surface": "anthropic",
    }
    assert "test-key-not-for-output" not in result.output


def test_resolve_missing_credentials_is_a_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("ONEIRIC_CONFIG", raising=False)
    monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
    result = CliRunner().invoke(app, ["routing", "resolve", "simple"])
    assert result.exit_code == 1
    assert "no configured anthropic provider" in result.output
