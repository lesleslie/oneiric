# Oneiric Auth — Operator Guide

## What changed

`oneiric http` is replaced by `oneiric mcp` (REQ-007). The underlying
HTTP server is now FastMCP-based and inherits auth from
`mcp-common.auth.middleware.BearerTokenMiddleware` (REQ-002).

The CLI subcommand `oneiric http` is gone — use `oneiric mcp`.

Loopback components now authenticate with per-component **local tokens**
minted by the new `oneiric auth` sub-app: only SHA-256 hashes are stored in
the registry, the plaintext token is written once to a 0600 file, and only
`oneiric_report_runtime` requires a principal.

## Deployment posture

Oneiric stays bound to loopback (`127.0.0.1`) and authenticates its loopback
component callers with per-component local tokens. Auth is **no longer
opt-in** — see [Auth cannot be disabled](#auth-cannot-be-disabled).

## Enabling auth

### Settings file (`settings/oneiric.yaml`, `~/.config/oneiric/local.yaml`)

```yaml
auth:
  enabled: true
  service_name: oneiric
  default_provider: local_token
  trusted_issuers: [oneiric-local]
  providers:
    local_token:
      type: local_token
      tokens_file: ~/.oneiric/auth/tokens.json
```

Replace the `auth:` block **wholesale**. Under `providers.local_token` only
`type` and `tokens_file` are accepted; any other key is rejected at startup,
so leftovers from an older provider block (a `secret:`, an `issuer:`, …) must
be removed rather than merged.

### Env vars (override)

The `auth:` block binds from the YAML layers and is overlaid by
`OneiricMCPAuthConfig.from_env()`, which reads **single-underscore** names
only:

```bash
ONEIRIC_AUTH_ENABLED=true
ONEIRIC_AUTH_DEFAULT_PROVIDER=local_token
ONEIRIC_AUTH_TRUSTED_ISSUERS=oneiric-local
```

The env and dotenv settings sources strip the whole `auth:` block, so the
nested double-underscore form (`ONEIRIC_AUTH__ENABLED`) never binds — it is
ignored, not an error. Set the single-underscore names, or edit the YAML.

Component tokens are a separate contract. A caller resolves its own
`ONEIRIC_MCP_TOKEN_<COMPONENT_UPPER_SNAKE>` variable first (for example
`ONEIRIC_MCP_TOKEN_SESSION_BUDDY`); a blank value counts as unset, so the
token file is used. There is no shared token variable across components, and
a token is never hardcoded, logged, or placed in a URL.

## Local tokens (loopback components)

Oneiric mints one bearer token per Bodai component so the write-only
`oneiric_report_runtime` tool can be authenticated on loopback without a
shared secret.

Default layout — every directory 0700, every file 0600, owner-checked, no
symlinks:

```text
~/.oneiric/auth/                        tokens.json registry (SHA-256 hashes only)
~/.oneiric/auth/tokens.d/               per-component plaintext tokens
~/.oneiric/auth/tokens.d/<component>.token
```

- A plaintext token is `onr_<token_id>_<secrets.token_urlsafe(32)>` and is
  written once, to the component's token file. Only its SHA-256 hash is
  stored in `tokens.json`; neither the token value nor the hash appears in
  command output, an error message, or a log line.
- Every path in that layout is re-validated on each read and write: a file or
  directory with group/other permission bits, a foreign owner, a symlink, or a
  non-regular file is refused, fail-closed. `oneiric auth` reports the refusal
  and exits non-zero; it never repairs, chmods, or overwrites an unsafe path.
- Component ids must match `^[a-z0-9][a-z0-9-]*$`, so `../escape` and `a/b`
  are refused.
- A missing, empty, or corrupt `tokens.json` is not a start-up failure: the
  server starts, anonymous reads keep working, and every token is rejected
  until one is minted.

### Rotation and revocation

- Re-issuing for a component **revokes every prior active entry** for it and
  overwrites `<component>.token` with the new plaintext. Pass `--keep-old` to
  keep prior entries active while a component rolls over — the previous
  plaintext is already gone from disk, so an old token only keeps working for
  a caller that still holds the value (in its environment, say).
- `oneiric auth revoke-token --component <name>` revokes **all** active
  entries for that component; `--token-id <id>` revokes exactly one. Pass
  exactly one of the two. Revocation sets `revoked_at` in the registry and
  leaves the plaintext file in place — delete it if the secret must not
  survive.

### Trust boundary

- Tokens are same-user files. Everything lives under the operator's own
  `~/.oneiric/auth/`, and that user can already edit `adapter_registry.json`
  directly: this is a same-UID trust boundary, not protection against the
  owner of the account.
- Oneiric stays bound to `127.0.0.1`, and `CommonMCPClient` refuses to attach
  a bearer token to a non-loopback URL, so a token cannot be sent off-box by a
  configuration mistake.

## `oneiric auth` CLI

Registered on the top-level CLI as `oneiric auth`
(`oneiric.cli.auth.auth_app`). Path options expand `~`.

| Command | What it does |
|---|---|
| `oneiric auth issue-token --component <name>` | Mint a token, register its SHA-256 hash, write the plaintext to `<out-dir>/<component>.token`. |
| `oneiric auth list-tokens` | List registry entries — token id, component, permissions, created/expiry, revoked status. Never hashes or tokens. |
| `oneiric auth revoke-token --component <name>` / `--token-id <id>` | Revoke all active entries for a component, or exactly one entry. |

| Option | Commands | Default |
|---|---|---|
| `--component NAME` | `issue-token` (required), `revoke-token` | — |
| `--permission PERMISSION` (repeatable) | `issue-token` | `read` + `write`; only `read` and `write` are accepted |
| `--ttl-days DAYS` | `issue-token` | `180`; must be `>= 0` |
| `--keep-old` | `issue-token` | off — prior active entries are revoked |
| `--token-id ID` | `revoke-token` | — (exactly one of `--component` / `--token-id`) |
| `--tokens-file PATH` | all | `~/.oneiric/auth/tokens.json` |
| `--out-dir PATH` | `issue-token` | `<tokens-file parent>/tokens.d` |

Output contract: `issue-token` prints the token id, component, permissions,
expiry, token-file path, and registry path — never the token value and never
a hash. Invalid input (bad component, unsupported permission, negative
`--ttl-days`, wrong revoke selector) exits non-zero **before** anything is
written; an unsafe registry file, token directory, or parent directory exits
non-zero with a permission error.

```bash
# Mint the four component tokens (run as the user that runs Oneiric)
for c in mahavishnu akosha session-buddy crackerjack; do
  oneiric auth issue-token --component "$c"
done

oneiric auth list-tokens
oneiric auth revoke-token --component akosha
```

## What's gated

| Surface | Principal required | Permission checked |
|---|---|---|
| `GET /health`, `/healthz`, `/metrics` | No | — |
| `oneiric_report_runtime` | **Yes** (`allow_anonymous=False`) | `WRITE`, plus `principal.subject == caller_component` |
| Every other tool — the reads (`list_*`, `get_*`, `validate_*`, `read_*`, `health`, `contract_info`) and the other write tools (`oneiric_write_settings`, `oneiric_write_context`, `oneiric_write_progress`, `oneiric_schedule_task`, `oneiric_store_adapter`) | No (`allow_anonymous=True`) | exact membership, but only when a token is presented |

Only the runtime-report path is fail-closed. When a caller *does* present a
token, its exact `Permission` set is still enforced on every tool: a
write-only token calling a READ tool is rejected, and `allow_anonymous=True`
is not a bypass.

The classification is literal and per decorator — `allow_anonymous=True` on
every tool except `oneiric_report_runtime` — so no server-wide flag can flip
it. Tools registered through `mcp_common.agents_tools` carry no
`@require_auth` decorator at all and are therefore always anonymous.

Auth rejections surface as MCP errors inside an HTTP 200 body (`isError: true` or a JSON-RPC `error`), not as HTTP 401/403.

## Anonymous tools and tamperable declared fields

Every tool except `oneiric_report_runtime` is registered with
`allow_anonymous=True`, so existing interactive and agent MCP clients keep
working exactly as they did with auth disabled. That includes the other write
tools: an anonymous caller can still call `oneiric_store_adapter` and alter
the **declared** fields of any record (for example version, factory path,
capabilities, metadata, and dependencies).

`runtime_facts` is the exception. It is written only by the authenticated
report path, and an anonymous `oneiric_store_adapter` call can never change
it — a regression test pins that. Treat reported runtime facts as
authenticated-but-not-authoritative (a same-UID process can still edit the
registry file), and every other field as caller-controlled.

## Roles and permissions

mcp-common's standard role mapping still applies to JWT/OIDC providers:

- `reader` → `{READ}`
- `operator` → `{READ, WRITE}`
- `admin` → all four

Local tokens do not use roles: each token carries an explicit permission
list. `oneiric auth issue-token` grants `read` + `write` by default and
accepts only those two names — `--permission admin` and `--permission delete`
are refused before anything is written. Permission checks are exact
membership, so a write-only token gets a permission error from any read tool
that inspects an existing principal; issue the default `read` + `write`
unless you are deliberately exercising the rejection path.

## Token format

`Authorization: Bearer <token>` where `<token>` is whatever the configured
`IdentityProvider` accepts (e.g. JWT for the mahavishnu provider), or a local
token `onr_<token_id>_<secrets.token_urlsafe(32)>` minted by
`oneiric auth issue-token`.

## Auth cannot be disabled

`auth.enabled: false`, or an `auth:` block with no `providers:` entry, makes
`oneiric mcp start` **refuse to start** (`build_mcp_server` raises) instead of
serving unconditional authentication errors. `oneiric_report_runtime` is
always registered and always requires a principal, so a server without auth
could only ever answer that one tool with `AuthenticationRequiredError`; the
fail-fast check removes that half-state rather than leaving it to be
discovered call by call.

Note the split: a missing, empty, or corrupt `tokens.json` still starts (see
[Local tokens](#local-tokens-loopback-components)); only the *configuration*
has to be complete.

## Troubleshooting

- **An auth error from a tool you have a valid token for**: check
  `trusted_issuers` in `settings/oneiric.yaml` includes the token's issuer
  (`oneiric-local` for local tokens). Rejections arrive as MCP errors in an
  HTTP 200 body, not as HTTP 401/403.
- **A permission error from a write**: your token has `READ` but not `WRITE`
  (or is write-only and the tool reads). Re-issue with the default
  `read` + `write` permissions.
- **Server refuses to start**: auth must be enabled *and* have at least one
  provider. Check `auth.enabled: true`, that `auth.providers.local_token`
  carries only `type` and `tokens_file`, and that `trusted_issuers` contains
  `oneiric-local`; `validate_auth_config()` runs at startup and aborts on
  misconfiguration.
- **`oneiric auth issue-token` exits non-zero with a permission error**: the
  registry file, the token directory, or their parent carries group/other
  bits, belongs to another user, or is a symlink. Tighten it to 0700 (dirs)
  and 0600 (files) yourself — the command never repairs or overwrites an
  unsafe path.

## Known limitations

The auth posture documented above depends on the mcp-common middleware and
its surrounding primitives. Two bugs are known upstream and tracked against
`mcp-common`. They are NOT oneiric code defects; oneiric just inherits them
through the inherited middleware. Operators enabling `auth.enabled=true`
should understand the blast radius before exposing the server.

### BearerTokenMiddleware contextvar-propagation bug

**Upstream component:** `mcp-common.auth.middleware.BearerTokenMiddleware`.

**Symptom:** Under specific async-boundary conditions, `Principal.current()`
returns `None` inside tool handlers even when the inbound `Authorization: Bearer <token>` header was successfully verified. Practical effect: a caller
holding a valid token sees `tools/list` return 200 (no `@require_auth` on
that framework-level path), but `tools/call` on a gated tool raises
`AuthenticationRequiredError` from the `@require_auth` decorator because the
principal contextvar reads empty.

**Tracked under:** mcp-common issue tracker — search `BearerTokenMiddleware contextvar propagation`. Until a fix lands, operators running oneiric with
`auth.enabled=true` should expect intermittent 401s on `tools/call` even
with a known-good token; the workaround is to retry the call once (the
middleware re-seeds on each request).

### Tool inventory leak on absent Authorization header

**Upstream component:** `mcp-common.auth.middleware.BearerTokenMiddleware`.

**Symptom:** `tools/list` returns the full tool inventory to any anonymous
caller — the middleware only runs token verification when an `Authorization`
header is PRESENT. An absent header short-circuits via
`return await call_next(context)` and bypasses per-tool gating, because
`tools/list` is a framework-level method (not an individual tool) and so is
not decorated with `@require_auth`.

**Tracked under:** mcp-common issue tracker — search
`BearerTokenMiddleware tools/list bypass`. Operationally this means the
*names and schemas* of every registered tool are enumerable by an
unauthenticated network-adjacent caller. This is acceptable on a loopback
deployment (the bind and the local-token posture above) but must not be
combined with a public-network deployment of `oneiric mcp` until the upstream
fix lands.

## CLI surface

The `oneiric mcp` lifecycle CLI mirrors the legacy `oneiric http start|stop| status|health` shape so operators already familiar with the HTTP server can
operate the FastMCP server the same way. All four subcommands live under
`oneiric.cli.mcp.mcp_app` and are registered on the top-level `oneiric` CLI
via `mcp_app` in `oneiric/cli/__init__.py`.

| Command | One-line description |
|---|---|
| `oneiric mcp start` | Start the FastMCP server in the foreground. Reads settings via `_load_auth_from_settings()`, binds the configured host/port (default `127.0.0.1:8681`), and refuses to start when auth is disabled or no providers are wired. |
| `oneiric mcp stop` | Stop a running FastMCP server. Reads the PID file, sends SIGTERM, waits up to `--timeout` seconds (default 5), then escalates to SIGKILL. |
| `oneiric mcp status` | Show whether the server is running. Probes both the PID file and the configured host:port; emits a human-readable summary or `--json` for scripting. |
| `oneiric mcp health` | Probe the server's `/health` endpoint. Returns `ok` only when the auth provider set is non-empty and `validate_auth_config()` passed at startup. |

Example:

```bash
# Start on the default port
oneiric mcp start --host 127.0.0.1 --port 8681

# Check status from another shell
oneiric mcp status --json

# Graceful stop, escalate after 10s if still alive
oneiric mcp stop --timeout 10
```

## Adding a custom identity provider

`oneiric.mcp.config.build_provider_factories()` returns the provider map
both entry points wire — `oneiric mcp start` and `scripts/launch_mcp.py`.
It ships exactly one factory, `local_token` (mcp-common's hashed loopback
token registry).

### Extension point

Edit `build_provider_factories` in
`/Users/les/Projects/oneiric/oneiric/mcp/config.py`. The function returns a
`dict[str, Callable[[dict[str, Any]], IdentityProvider]]` mapping
provider name → constructor. Each constructor accepts the raw
`auth.providers.<name>` dict and returns an `IdentityProvider` instance,
and must raise `ValueError` on a block it cannot honour.
`load_auth_config()` requires every configured provider to have a factory,
every factory to have a configured block, and each block to declare a
`type` that `IdentityProviderSpec` accepts.

### Protocol

Implement the `IdentityProvider` Protocol from
`mcp-common.auth.provider`:

```python
from mcp_common.auth.provider import IdentityProvider, ProviderHealth
from mcp_common.auth.principal import Principal

class MyCustomProvider:
    name: str = "my-custom"

    async def verify_token(self, token: str, *, expected_audience: str | None = None) -> Principal:
        # Raise an AuthError subclass on failure.
        ...

    async def health(self) -> ProviderHealth:
        return ProviderHealth(name=self.name, state="healthy")
```

### Wiring example

```python
# In build_provider_factories()
def build_provider_factories() -> dict[str, Callable[[dict[str, Any]], IdentityProvider]]:
    return {
        "local_token": _build_local_token_provider,
        "my-custom": lambda cfg: MyCustomProvider(config=cfg),
    }
```

`load_auth_config()` resolves `auth.default_provider` against this dict at
startup and raises `ValueError` when a configured provider has no factory,
when a factory has no `auth.providers.<name>` block, or when
`default_provider` names nothing configured. Reference implementations of
`JWTIdentityProvider` and `AnthropicIdentityProvider` live in
`/Users/les/Projects/mcp-common/mcp_common/auth/providers/`.
