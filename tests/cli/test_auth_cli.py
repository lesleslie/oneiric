"""Tests for the ``oneiric auth`` CLI subcommand (Plan 16 Task 4).

The commands are thin, fail-closed wrappers over
``mcp_common.auth.local_token``: the store owns hashing, file modes, and the
permission/owner/symlink refusals; the CLI owns option validation, exit codes,
and the "never print a token or a hash" output contract.

Every test points ``--tokens-file`` (or a monkeypatched ``HOME``) at
``tmp_path`` — nothing here may touch a live ``~/.oneiric/auth`` tree.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

import pytest
from mcp_common.auth.exceptions import TokenInvalidError
from mcp_common.auth.local_token import hash_token, list_local_tokens
from mcp_common.auth.providers.local_token import LocalTokenIdentityProvider
from typer.testing import CliRunner

from oneiric.cli.auth import auth_app

runner = CliRunner()

_HASH_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{64}(?![0-9a-fA-F])")


def _invoke(*args: str):
    return runner.invoke(auth_app, list(args))


def _entries(registry: Path) -> dict[str, dict[str, Any]]:
    return json.loads(registry.read_text())["tokens"]


def _token_file(registry: Path, component: str) -> Path:
    return registry.parent / "tokens.d" / f"{component}.token"


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _verify(registry: Path, token: str) -> None:
    provider = LocalTokenIdentityProvider(tokens_file=registry)
    asyncio.run(provider.verify_token(token))


def _assert_no_secret(output: str, *tokens: str) -> None:
    for token in tokens:
        assert token not in output
        assert hash_token(token) not in output
    assert "onr_" not in output
    assert _HASH_RE.search(output) is None


def test_auth_app_is_registered_on_the_root_cli() -> None:
    """``auth_app`` is reachable as ``oneiric auth`` with the three commands."""
    from oneiric.cli import app

    assert "auth" in {group.name for group in app.registered_groups}
    assert {command.name for command in auth_app.registered_commands} == {
        "issue-token",
        "list-tokens",
        "revoke-token",
    }


def test_issue_token_defaults_validate_permissions_and_hide_secret(
    tmp_path: Path,
) -> None:
    """Defaults are read+write/180d, modes are private, secrets stay hidden."""
    registry = tmp_path / "auth" / "tokens.json"
    result = _invoke(
        "issue-token", "--component", "akosha", "--tokens-file", str(registry)
    )
    assert result.exit_code == 0, result.output

    token_file = _token_file(registry, "akosha")
    assert token_file.exists()
    token = token_file.read_text().strip()
    assert token.startswith("onr_")
    assert _mode(token_file) == 0o600
    assert _mode(token_file.parent) == 0o700
    assert _mode(registry) == 0o600

    entries = _entries(registry)
    assert len(entries) == 1
    (entry,) = entries.values()
    assert entry["component"] == "akosha"
    assert entry["permissions"] == ["read", "write"]
    assert entry["revoked_at"] is None

    output = result.output
    assert entry["token_id"] in output
    assert entry["expires_at"] in output
    assert str(token_file) in output
    assert "akosha" in output
    assert "read" in output and "write" in output
    _assert_no_secret(output, token)

    # --permission admin is refused before anything is written.
    bad_permission = _invoke(
        "issue-token",
        "--component",
        "akosha",
        "--permission",
        "admin",
        "--tokens-file",
        str(tmp_path / "bad-permission" / "tokens.json"),
    )
    assert bad_permission.exit_code != 0
    assert not (tmp_path / "bad-permission").exists()

    # --ttl-days -1 is refused before anything is written.
    bad_ttl = _invoke(
        "issue-token",
        "--component",
        "akosha",
        "--ttl-days",
        "-1",
        "--tokens-file",
        str(tmp_path / "bad-ttl" / "tokens.json"),
    )
    assert bad_ttl.exit_code != 0
    assert not (tmp_path / "bad-ttl").exists()

    # A traversal-shaped component is refused.
    bad_component = _invoke(
        "issue-token",
        "--component",
        "../escape",
        "--tokens-file",
        str(tmp_path / "bad-component" / "tokens.json"),
    )
    assert bad_component.exit_code != 0
    assert not (tmp_path / "bad-component").exists()


def test_issue_token_honours_explicit_permissions_ttl_and_out_dir(
    tmp_path: Path,
) -> None:
    """``--permission``/``--ttl-days``/``--out-dir`` override the defaults."""
    registry = tmp_path / "auth" / "tokens.json"
    out_dir = tmp_path / "elsewhere"
    result = _invoke(
        "issue-token",
        "--component",
        "session-buddy",
        "--permission",
        "write",
        "--ttl-days",
        "0",
        "--tokens-file",
        str(registry),
        "--out-dir",
        str(out_dir),
    )
    assert result.exit_code == 0, result.output

    token_file = out_dir / "session-buddy.token"
    assert token_file.exists()
    assert _mode(token_file) == 0o600
    assert _mode(out_dir) == 0o700
    assert not _token_file(registry, "session-buddy").exists()

    (entry,) = _entries(registry).values()
    assert entry["permissions"] == ["write"]
    assert entry["expires_at"] is not None
    _assert_no_secret(result.output, token_file.read_text().strip())


def test_issue_token_expands_home_in_path_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``~`` in ``--tokens-file``/``--out-dir`` resolves against ``HOME``."""
    monkeypatch.setenv("HOME", str(tmp_path))
    result = _invoke(
        "issue-token",
        "--component",
        "crackerjack",
        "--tokens-file",
        "~/auth/tokens.json",
        "--out-dir",
        "~/plaintext",
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / "auth" / "tokens.json").exists()
    assert (tmp_path / "plaintext" / "crackerjack.token").exists()
    assert str(tmp_path / "plaintext" / "crackerjack.token") in result.output


def test_issue_token_rotates_unless_keep_old_and_list_omits_hash(
    tmp_path: Path,
) -> None:
    """Re-issue revokes the prior token unless ``--keep-old`` is passed."""
    registry = tmp_path / "auth" / "tokens.json"
    assert (
        _invoke(
            "issue-token", "--component", "akosha", "--tokens-file", str(registry)
        ).exit_code
        == 0
    )
    token_file = _token_file(registry, "akosha")
    old_token = token_file.read_text().strip()

    assert (
        _invoke(
            "issue-token", "--component", "akosha", "--tokens-file", str(registry)
        ).exit_code
        == 0
    )
    new_token = token_file.read_text().strip()
    assert new_token != old_token

    with pytest.raises(TokenInvalidError):
        _verify(registry, old_token)
    _verify(registry, new_token)

    kept = _invoke(
        "issue-token",
        "--component",
        "akosha",
        "--keep-old",
        "--tokens-file",
        str(registry),
    )
    assert kept.exit_code == 0, kept.output
    kept_token = token_file.read_text().strip()
    _verify(registry, new_token)
    _verify(registry, kept_token)

    rows = list_local_tokens(registry)
    assert len(rows) == 3
    assert sum(1 for row in rows if row["revoked_at"] is None) == 2

    listing = _invoke("list-tokens", "--tokens-file", str(registry))
    assert listing.exit_code == 0, listing.output
    output = listing.output
    for row in rows:
        assert row["token_id"] in output
    assert "akosha" in output
    assert "read,write" in output
    assert "active" in output and "revoked" in output
    _assert_no_secret(output, old_token, new_token, kept_token)


def test_list_tokens_reports_an_empty_registry(tmp_path: Path) -> None:
    """A missing registry lists nothing and exits 0."""
    registry = tmp_path / "auth" / "tokens.json"
    result = _invoke("list-tokens", "--tokens-file", str(registry))
    assert result.exit_code == 0, result.output
    assert "No local tokens registered" in result.output
    assert not registry.exists()


def test_revoke_token_by_component_and_token_id(tmp_path: Path) -> None:
    """``--token-id`` revokes one entry; ``--component`` revokes all active."""
    registry = tmp_path / "auth" / "tokens.json"
    for _ in range(2):
        assert (
            _invoke(
                "issue-token",
                "--component",
                "akosha",
                "--keep-old",
                "--tokens-file",
                str(registry),
            ).exit_code
            == 0
        )
    assert (
        _invoke(
            "issue-token", "--component", "mahavishnu", "--tokens-file", str(registry)
        ).exit_code
        == 0
    )

    rows = list_local_tokens(registry)
    akosha_ids = [row["token_id"] for row in rows if row["component"] == "akosha"]
    assert len(akosha_ids) == 2

    one = _invoke(
        "revoke-token", "--token-id", akosha_ids[0], "--tokens-file", str(registry)
    )
    assert one.exit_code == 0, one.output
    revoked = {
        row["token_id"]: row["revoked_at"] for row in list_local_tokens(registry)
    }
    assert revoked[akosha_ids[0]] is not None
    assert revoked[akosha_ids[1]] is None

    every = _invoke(
        "revoke-token", "--component", "akosha", "--tokens-file", str(registry)
    )
    assert every.exit_code == 0, every.output
    rows = list_local_tokens(registry)
    assert all(
        row["revoked_at"] is not None for row in rows if row["component"] == "akosha"
    )
    assert all(
        row["revoked_at"] is None for row in rows if row["component"] == "mahavishnu"
    )

    # Unknown identifiers and selector misuse are non-zero.
    assert (
        _invoke(
            "revoke-token",
            "--component",
            "crackerjack",
            "--tokens-file",
            str(registry),
        ).exit_code
        != 0
    )
    assert (
        _invoke(
            "revoke-token", "--token-id", "deadbeef", "--tokens-file", str(registry)
        ).exit_code
        != 0
    )
    assert _invoke("revoke-token", "--tokens-file", str(registry)).exit_code != 0
    assert (
        _invoke(
            "revoke-token",
            "--component",
            "akosha",
            "--token-id",
            akosha_ids[0],
            "--tokens-file",
            str(registry),
        ).exit_code
        != 0
    )
    assert (
        _invoke(
            "revoke-token",
            "--component",
            "../escape",
            "--tokens-file",
            str(registry),
        ).exit_code
        != 0
    )


def test_issue_token_refuses_permissive_tokens_file_or_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Permissive, foreign-owned, or symlinked paths fail closed."""
    # Registry file with group/other bits.
    loose_dir = tmp_path / "loose-file"
    loose_dir.mkdir(mode=0o700)
    os.chmod(loose_dir, 0o700)
    loose = loose_dir / "tokens.json"
    loose.write_text(json.dumps({"version": 1, "tokens": {}}))
    os.chmod(loose, 0o644)
    result = _invoke(
        "issue-token", "--component", "akosha", "--tokens-file", str(loose)
    )
    assert result.exit_code != 0
    assert "unsafe permissions" in result.output
    assert not _token_file(loose, "akosha").exists()

    # Token directory with group/other bits.
    loose_tokens_dir = tmp_path / "loose-dir"
    (loose_tokens_dir / "tokens.d").mkdir(parents=True, mode=0o700)
    os.chmod(loose_tokens_dir, 0o700)
    os.chmod(loose_tokens_dir / "tokens.d", 0o755)
    result = _invoke(
        "issue-token",
        "--component",
        "akosha",
        "--tokens-file",
        str(loose_tokens_dir / "tokens.json"),
    )
    assert result.exit_code != 0
    assert "unsafe permissions" in result.output
    assert not _token_file(loose_tokens_dir / "tokens.json", "akosha").exists()

    # Foreign owner (the store validates directories before files, so a
    # forged uid is refused at the first owner check it reaches).
    owned = tmp_path / "foreign"
    owned.mkdir(mode=0o700)
    os.chmod(owned, 0o700)
    owned_registry = owned / "tokens.json"
    owned_registry.write_text(json.dumps({"version": 1, "tokens": {}}))
    os.chmod(owned_registry, 0o600)
    real_uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real_uid + 1)
    result = _invoke(
        "issue-token", "--component", "akosha", "--tokens-file", str(owned_registry)
    )
    assert result.exit_code != 0
    assert "another user" in result.output
    assert not _token_file(owned_registry, "akosha").exists()
    monkeypatch.undo()

    # Symlinked --tokens-file.
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    os.chmod(real, 0o700)
    real_file = real / "tokens.json"
    real_file.write_text(json.dumps({"version": 1, "tokens": {}}))
    os.chmod(real_file, 0o600)
    linked = tmp_path / "linked"
    linked.mkdir(mode=0o700)
    os.chmod(linked, 0o700)
    (linked / "tokens.json").symlink_to(real_file)
    result = _invoke(
        "issue-token",
        "--component",
        "akosha",
        "--tokens-file",
        str(linked / "tokens.json"),
    )
    assert result.exit_code != 0
    assert "symlink" in result.output
    assert not _token_file(linked / "tokens.json", "akosha").exists()

    # Symlinked --out-dir.
    link_parent = tmp_path / "out-link"
    link_parent.mkdir(mode=0o700)
    os.chmod(link_parent, 0o700)
    (link_parent / "tokens.d").symlink_to(real, target_is_directory=True)
    result = _invoke(
        "issue-token",
        "--component",
        "akosha",
        "--tokens-file",
        str(link_parent / "tokens.json"),
        "--out-dir",
        str(link_parent / "tokens.d"),
    )
    assert result.exit_code != 0
    assert "symlink" in result.output
    assert not (link_parent / "tokens.json").exists()

    # The default ~/.oneiric/auth parent must be private (or tightened).
    home = tmp_path / "home"
    auth_dir = home / ".oneiric" / "auth"
    auth_dir.mkdir(parents=True, mode=0o700)
    os.chmod(home / ".oneiric", 0o700)
    os.chmod(auth_dir, 0o755)
    monkeypatch.setenv("HOME", str(home))
    result = _invoke("issue-token", "--component", "akosha")
    assert result.exit_code != 0
    assert "unsafe permissions" in result.output
    assert not _token_file(auth_dir / "tokens.json", "akosha").exists()

    os.chmod(auth_dir, 0o700)
    result = _invoke("issue-token", "--component", "akosha")
    assert result.exit_code == 0, result.output
    assert _token_file(auth_dir / "tokens.json", "akosha").exists()
    _assert_no_secret(
        result.output, _token_file(auth_dir / "tokens.json", "akosha").read_text()
    )
