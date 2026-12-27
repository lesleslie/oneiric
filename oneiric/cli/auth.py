"""``oneiric auth`` CLI subcommand — local MCP token lifecycle (Plan 16 Task 4).

Mints, lists, and revokes the per-component loopback bearer tokens that
``mcp_common.auth.local_token`` stores under ``~/.oneiric/auth``::

    ~/.oneiric/auth/tokens.json                  SHA-256 registry (0600)
    ~/.oneiric/auth/tokens.d/<component>.token   plaintext token (0600)

Every directory is 0700 and every file 0600, owner-checked, and symlink-free;
a registry file or token directory that breaks those rules is refused
(fail-closed) by the store helpers, and this module turns that refusal into a
non-zero exit instead of a traceback.

Output contract: token ids, component, permissions, expiry, and paths only.
The plaintext token and its SHA-256 hash never reach stdout, stderr, or a log
line — every echoed line runs through :func:`_redact` as a second guard.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, NoReturn

import typer
from mcp_common.auth.exceptions import LocalTokenFilePermissionError
from mcp_common.auth.local_token import (
    COMPONENT_RE,
    DEFAULT_PERMISSIONS,
    issue_local_token,
    list_local_tokens,
    revoke_local_token,
)

from oneiric.cli.base import ExitCode
from oneiric.core.logging import get_logger

logger = get_logger("cli.auth")

auth_app = typer.Typer(help="Local MCP token management (issue/list/revoke).")

#: Permissions a local component token may carry. The store accepts any
#: non-empty subset of ``Permission``; the CLI narrows that to the two a
#: loopback component needs, so ``--permission admin`` and
#: ``--permission delete`` are refused before anything is written.
CLI_PERMISSIONS: tuple[str, ...] = ("read", "write")

DEFAULT_TTL_DAYS = 180

_TOKEN_RE = re.compile(r"onr_[A-Za-z0-9_-]+")
_HASH_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{64}(?![0-9a-fA-F])")


def _default_tokens_file() -> Path:
    """Registry path used when ``--tokens-file`` is omitted.

    Mirrors ``mcp_common.auth.local_token``'s default and resolves
    ``Path.home()`` per call, so a redirected ``HOME`` is honoured.
    """
    return Path.home() / ".oneiric" / "auth" / "tokens.json"


def _resolve_path(option: Path | None) -> Path | None:
    """Expand ``~`` on an operator-supplied path option."""
    return None if option is None else Path(option).expanduser()


def _redact(text: object) -> str:
    """Strip anything that looks like a token or a SHA-256 hash."""
    return _HASH_RE.sub("[redacted-hash]", _TOKEN_RE.sub("[redacted-token]", str(text)))


def _echo(text: str) -> None:
    typer.echo(_redact(text))


def _fail(message: str, *, code: int) -> NoReturn:
    reason = _redact(message)
    logger.warning("local-token-command-failed", exit_code=code, reason=reason)
    typer.echo(f"Error: {reason}", err=True)
    raise typer.Exit(code=code)


def _resolve_permissions(requested: list[str] | None) -> list[str]:
    """Validate ``--permission`` values; default to read+write."""
    if not requested:
        return list(DEFAULT_PERMISSIONS)
    ordered: list[str] = []
    for name in requested:
        if name not in CLI_PERMISSIONS:
            raise typer.BadParameter(
                f"unsupported permission {name!r}: expected one of "
                f"{', '.join(CLI_PERMISSIONS)}",
                param_hint="--permission",
            )
        if name not in ordered:
            ordered.append(name)
    return ordered


def _validate_component(component: str) -> None:
    if not COMPONENT_RE.fullmatch(component):
        raise typer.BadParameter(
            f"invalid component {component!r}: expected lowercase letters, digits "
            "and hyphens, starting with a letter or digit",
            param_hint="--component",
        )


def _row_for(tokens_file: Path, token_id: str) -> dict[str, Any] | None:
    for row in list_local_tokens(tokens_file):
        if row.get("token_id") == token_id:
            return row
    return None


@auth_app.command("issue-token")
def issue_token(
    component: str = typer.Option(
        ...,
        "--component",
        metavar="NAME",
        help="Component id (lowercase letters, digits, hyphens).",
    ),
    permission: list[str] | None = typer.Option(
        None,
        "--permission",
        metavar="PERMISSION",
        help="Permission to grant; repeat for several. One of: read, write. "
        "Defaults to read+write.",
    ),
    ttl_days: int = typer.Option(
        DEFAULT_TTL_DAYS,
        "--ttl-days",
        metavar="DAYS",
        help="Token lifetime in days; must be >= 0.",
    ),
    keep_old: bool = typer.Option(
        False,
        "--keep-old",
        help="Keep prior active tokens for the component instead of revoking them.",
    ),
    tokens_file: Path | None = typer.Option(
        None,
        "--tokens-file",
        metavar="PATH",
        help="Registry path (default ~/.oneiric/auth/tokens.json).",
    ),
    out_dir: Path | None = typer.Option(
        None,
        "--out-dir",
        metavar="PATH",
        help="Plaintext token directory (default <tokens-file parent>/tokens.d).",
    ),
) -> None:
    """Mint a token for ``--component`` and register only its SHA-256 hash."""
    _validate_component(component)
    permissions = _resolve_permissions(permission)
    if ttl_days < 0:
        raise typer.BadParameter("--ttl-days must be >= 0", param_hint="--ttl-days")

    registry = _resolve_path(tokens_file) or _default_tokens_file()
    token_dir = _resolve_path(out_dir) or registry.parent / "tokens.d"
    try:
        issued = issue_local_token(
            component=component,
            tokens_file=registry,
            token_dir=token_dir,
            permissions=permissions,
            ttl_days=ttl_days,
            keep_existing=keep_old,
        )
        row = _row_for(registry, issued.token_id)
    except (ValueError, OverflowError) as exc:
        _fail(str(exc), code=ExitCode.USAGE_ERROR)
    except LocalTokenFilePermissionError as exc:
        _fail(
            f"refusing to write local tokens: {exc}",
            code=ExitCode.PERMISSION_DENIED,
        )
    except OSError as exc:
        _fail(f"could not write local tokens: {exc}", code=ExitCode.ERROR)

    expires_at = (row or {}).get("expires_at") or "never"
    _echo(f"Issued local token for component {component}")
    _echo(f"  token_id:    {issued.token_id}")
    _echo(f"  permissions: {', '.join(permissions)}")
    _echo(f"  expires_at:  {expires_at}")
    _echo(f"  token_file:  {issued.token_file}")
    _echo(f"  registry:    {registry}")
    _echo("The plaintext token exists only in the token file; it is never printed.")


@auth_app.command("list-tokens")
def list_tokens(
    tokens_file: Path | None = typer.Option(
        None,
        "--tokens-file",
        metavar="PATH",
        help="Registry path (default ~/.oneiric/auth/tokens.json).",
    ),
) -> None:
    """List registered tokens (ids and metadata only, never hashes or tokens)."""
    registry = _resolve_path(tokens_file) or _default_tokens_file()
    try:
        rows = list_local_tokens(registry)
    except LocalTokenFilePermissionError as exc:
        _fail(
            f"refusing to read the local token registry: {exc}",
            code=ExitCode.PERMISSION_DENIED,
        )
    except OSError as exc:
        _fail(f"could not read the local token registry: {exc}", code=ExitCode.ERROR)

    if not rows:
        _echo(f"No local tokens registered (registry: {registry})")
        return

    _echo(f"{len(rows)} token(s) in {registry}")
    for row in rows:
        status = "revoked" if row.get("revoked_at") else "active"
        _echo(
            "  {token_id}  component={component}  permissions={permissions}  "
            "created_at={created_at}  expires_at={expires_at}  status={status}".format(
                token_id=row.get("token_id"),
                component=row.get("component"),
                permissions=",".join(row.get("permissions") or []),
                created_at=row.get("created_at"),
                expires_at=row.get("expires_at") or "never",
                status=status,
            )
        )


@auth_app.command("revoke-token")
def revoke_token(
    component: str | None = typer.Option(
        None,
        "--component",
        metavar="NAME",
        help="Revoke every active token for this component.",
    ),
    token_id: str | None = typer.Option(
        None,
        "--token-id",
        metavar="ID",
        help="Revoke the single active token with this id.",
    ),
    tokens_file: Path | None = typer.Option(
        None,
        "--tokens-file",
        metavar="PATH",
        help="Registry path (default ~/.oneiric/auth/tokens.json).",
    ),
) -> None:
    """Revoke active tokens by component (all) or by token id (exactly one)."""
    if (component is None) == (token_id is None):
        raise typer.BadParameter("pass exactly one of --component or --token-id")
    if component is not None:
        _validate_component(component)
    if token_id is not None and not token_id:
        raise typer.BadParameter(
            "--token-id must not be empty", param_hint="--token-id"
        )

    registry = _resolve_path(tokens_file) or _default_tokens_file()
    try:
        revoked = revoke_local_token(
            tokens_file=registry,
            component=component,
            token_id=token_id,
        )
    except ValueError as exc:
        _fail(str(exc), code=ExitCode.USAGE_ERROR)
    except LocalTokenFilePermissionError as exc:
        _fail(
            f"refusing to update the local token registry: {exc}",
            code=ExitCode.PERMISSION_DENIED,
        )
    except OSError as exc:
        _fail(f"could not update the local token registry: {exc}", code=ExitCode.ERROR)

    target = (
        f"component {component}" if component is not None else f"token id {token_id}"
    )
    if revoked == 0:
        _fail(
            f"no active token matched {target} (registry: {registry})",
            code=ExitCode.ERROR,
        )
    _echo(f"Revoked {revoked} active token(s) for {target} (registry: {registry})")
    _echo(
        "Plaintext token files are left in place; delete them if they must not survive."
    )


__all__ = ["CLI_PERMISSIONS", "DEFAULT_TTL_DAYS", "auth_app"]
