# AGENTS.md

This is the canonical, tool-neutral instruction file for this repository. Claude Code loads `AGENTS.md` directly; Claude Code-specific host notes are kept in the "Claude Code Host Notes" section below.

## Project Overview

Oneiric is a **universal resolution layer** for pluggable components with hot-swapping, multi-domain support, and remote manifest delivery. It extracts and modernizes the component discovery and lifecycle patterns into a standalone infrastructure layer.

**Status:** Production Ready (0.44.0) — hardened for controlled deployment. See `docs/implementation/STAGE5_FINAL_AUDIT_REPORT.md` for the most recent comprehensive audit, and `docs/ONEIRIC_VS_ACB.md` for comparison with ACB and migration strategy.

**Current state:** 4730 tests passing, 95% coverage — a +1pp margin over the 94% ratchet floor.

**Python Version:** 3.14+ (async-first, modern type hints) — matches `requires-python = ">=3.14"` in `pyproject.toml`.

## Model Routing Diagnostics

Run `oneiric routing resolve simple --surface anthropic` to check a model route without sending a provider request. The command reports the model and provider name, never the credential. A missing route, required credential, or endpoint yields a nonzero exit.

Routing overrides live under `routing:` and follow the standard YAML precedence. Use `--config` or `ONEIRIC_CONFIG` for the final override, or `--project-name` and `--project-root` to inspect another consumer's configuration. In `models`, keys are local labels and values are exact upstream model IDs.

## Architecture

### Core Philosophy

Oneiric provides **resolver + lifecycle + remote loading** as infrastructure, not as an application framework. It's domain-agnostic: the same resolution semantics work for adapters, services, tasks, events, workflows, or any custom domain.

### Key Components

```
oneiric/
├── core/
│   ├── resolution.py      # Candidate registry, 4-tier precedence, explain API
│   ├── lifecycle.py       # Hot-swap with health checks, rollback, cleanup
│   ├── config.py          # Pydantic settings with secrets hook
│   ├── logging.py         # Structured logging (structlog)
│   ├── observability.py   # OpenTelemetry integration
│   └── runtime.py         # Async runtime helpers (TaskGroup)
├── routing/               # Provider catalogue and protocol-specific model lookup
├── adapters/              # Adapter domain bridge
│   ├── metadata.py        # Adapter registration helpers
│   ├── bridge.py          # AdapterBridge for lifecycle activation
│   ├── watcher.py         # Config file watcher for hot-swapping
│   └── llm/               # LLM subsystem: providers, fallback chain, settings
├── domains/               # Generic domain bridges
│   ├── base.py            # DomainBridge base class
│   ├── services.py        # ServiceBridge
│   ├── tasks.py           # TaskBridge
│   ├── events.py          # EventBridge
│   └── workflows.py       # WorkflowBridge
├── remote/                # Remote manifest pipeline
│   ├── models.py          # Manifest models (Pydantic)
│   ├── loader.py          # Remote sync with cache/digest verification
│   ├── samples.py         # Demo remote providers
│   ├── metrics.py         # Remote sync metrics
│   └── telemetry.py       # Remote sync telemetry
├── runtime/               # Runtime orchestration
│   ├── orchestrator.py    # RuntimeOrchestrator (watchers + remote loop)
│   ├── watchers.py        # Domain selection watchers
│   ├── activity.py        # Pause/drain state persistence
│   └── health.py          # Runtime health snapshots
└── cli/                   # Typer-based CLI package
    ├── __init__.py        # Typer app + commands (see docs/CLI_REFERENCE.md)
    └── base.py            # OneiricCLIBase / ExitCode (BodaiCLIBase adoption)
```

`oneiric/core/cli.py` holds the core CLI/MCP server primitives (`MCPServerBase`) and is separate from the `oneiric/cli/` command package above.

`oneiric.adapters.llm` hosts the LLM subsystem (providers, fallback chain, settings); mcp-common no longer ships LLM or prompting code.

### Resolution Precedence (4-tier)

Components are resolved with this priority order (highest wins):

1. **Explicit override** - `selections` in config (`adapters.yml`, `services.yml`, etc.)
2. **Inferred priority** - From `ONEIRIC_STACK_ORDER` env var or path heuristics
3. **Stack level** - Z-index style layering (candidate metadata `stack_level`)
4. **Registration order** - Last registered wins (tie-breaker)

### Lifecycle Flow

```
resolve → instantiate → health_check → pre_swap_hook →
bind_instance → cleanup_old → post_swap_hook
```

Rollback occurs if instantiation or health check fails (unless `force=True`).

### Domain Bridges

All domains (adapters, services, tasks, events, workflows) use the same `DomainBridge` pattern:

- Registry-backed resolution via `Resolver`
- Lifecycle activation via `LifecycleManager`
- Config watchers trigger automatic swaps
- Pause/drain state management
- Health probes and status snapshots

## Project Structure & Module Organization

- `oneiric/` holds the Python package: adapters (`adapters/`), lifecycle + config logic (`core/`), CLI entrypoints (`cli/`), remote sync clients (`remote/`), runtime/orchestration helpers (`runtime/`), and domain abstractions (`domains/`).
- `main.py` is the minimal runner that wires the default settings for demos; `docs/` stores manifests and reference material; `tests/` mirrors the package layout with unit and async integration suites; coverage artifacts land in `htmlcov/` and `coverage.xml`.
- Keep new assets (sample manifests, telemetry captures) inside `docs/` and gate experimental playground code behind `oneiric/demo.py` so production modules stay lean.
- Stage 3 action migration work now lives alongside adapters: use `oneiric/actions/` for metadata/bridge helpers and track features in `docs/analysis/ACB_ADAPTER_ACTION_IMPLEMENTATION.md` so the action waves stay in sync with adapters. Builtin kits currently include `compression.encode`, `compression.hash`, `workflow.audit`, `workflow.orchestrate`, `workflow.notify`, `workflow.retry`, `http.fetch`, `security.signature`, `security.secure`, `serialization.encode`, `data.transform`, `data.sanitize`, `validation.schema`, `task.schedule`, `event.dispatch`, `automation.trigger`, and `debug.console`.

## Build, Test, and Development Commands

### Running the Application

```bash
# Quick demo (uses main.py)
uv run python main.py

# Quick CLI verification; swap --demo flags per README examples for other flows
uv run python -m oneiric.cli --demo list --domain adapter
uv run python -m oneiric.cli --demo list --domain action

# CLI commands (with demo providers)
uv run oneiric --demo list --domain adapter
uv run oneiric --demo explain status --domain service
uv run oneiric --demo status --domain service --key status
uv run oneiric --demo health --probe

# Invoke an action kit directly to validate Stage 3 migrations end to end
uv run python -m oneiric.cli --demo action-invoke compression.encode --payload '{"text":"cli"}' --json

# Remote manifest sync
uv run oneiric remote-sync --manifest docs/sample_remote_manifest.yaml
uv run oneiric remote-sync --manifest docs/sample_remote_manifest.yaml --watch --refresh-interval 60
uv run oneiric remote-status

# Runtime orchestrator (long-running)
uv run python -m oneiric.cli orchestrate --manifest docs/sample_remote_manifest.yaml --refresh-interval 120
uv run oneiric orchestrate --manifest docs/sample_remote_manifest.yaml --refresh-interval 120

# Domain activity controls
uv run oneiric pause --domain service status --note "maintenance window"
uv run oneiric drain --domain service status --note "draining queue"
uv run oneiric pause --resume --domain service status
```

### Shell Completions

```bash
# Install Typer shell completions (one-time setup)
uv run oneiric --install-completion
```

### Direct pytest Commands

```bash
# Run all tests
uv run pytest

# Run with coverage report
uv run pytest --cov=oneiric --cov-report=term

# Run specific test module
uv run pytest tests/core/test_resolution.py -v

# Run tests by marker
uv run pytest -m "fast" -v              # Only fast tests
uv run pytest -m "not slow" -v          # Skip slow tests
uv run pytest -m "security" -v          # Security tests only
uv run pytest -m "integration or e2e"   # Integration and e2e tests

# Parallel execution
uv run pytest -n auto -v                # Auto-detect workers

# Timing analysis
uv run pytest --durations=20            # Show 20 slowest tests
```

`uv run pytest` executes the strict `[tool.pytest.ini_options]` profile in `pyproject.toml` (asyncio auto mode, coverage reports: terminal, HTML, XML). Add `-k <pattern>` for targeted suites when iterating.

## Configuration

### Settings Structure

```
settings/
├── oneiric.yaml    # Layered Oneiric settings
└── lavinmq.yaml    # LavinMQ broker settings
```

### Environment Variables

- `ONEIRIC_CONFIG` - Path to config directory
- `ONEIRIC_STACK_ORDER` - Stack priority override (e.g., `sites,splashstand,fastblocks,oneiric`)
  - Format: `name1:priority1,name2:priority2` or `name1,name2` (auto-assigns 0, 10, 20...)

### Cache Directory

- Default: `.oneiric_cache/`
- Contains:
  - `lifecycle_status.json` - Per-domain lifecycle state
  - `runtime_health.json` - Orchestrator health snapshot
  - `domain_activity.sqlite` - Pause/drain state
  - `remote_status.json` - Remote sync telemetry

## Quality Control & Best Practices

### Quality Control with Crackerjack

**Philosophy:** This project uses [Crackerjack](./.crackerjack) as the single source of truth for all quality control. Crackerjack orchestrates formatters, linters, type checkers, security analysis, and complexity checking through a unified interface. **Use crackerjack directly** - no custom CI scripts or separate quality pipelines needed.

```bash
# Quality checks only (fast feedback: ~8 minutes)
python -m crackerjack run

# Quality checks + test suite (full validation: ~16 minutes)
python -m crackerjack run -t

# Quick format and lint (fastest)
python -m crackerjack run -f

# Full automation with version bump and commit
python -m crackerjack run -a patch   # Bump patch version
python -m crackerjack run -a minor   # Bump minor version
python -m crackerjack run -a major   # Bump major version
```

Also run `python -m crackerjack run -a patch` (or the staged `-x -t -p patch -c` flow) so linting, tests, formatting, and version bumps mirror the workflows in the related projects: `crackerjack`, `acb`, and `fastblocks`.

**What Crackerjack Runs:**

**Fast Hooks (19):**

- Formatters: ruff-format, mdformat, trailing-whitespace, end-of-file-fixer, format-json
- Linters: ruff-check, check-toml, check-yaml, check-json, check-ast
- Validation: validate-regex-patterns, uv-lock, check-added-large-files, check-local-links, codespell
- Security and surface: osv-scanner, mcp-surface-guard, tc-refs, no-conflict-markers

**Comprehensive Hooks (10):**

- Type checking: ty (diagnostic-count ratchet in `pyproject.toml`), ty-ignore-syntax
- Security: semgrep, betterleaks (the primary secrets gate; gitleaks is a disabled fallback)
- Complexity: pyscn (complexipy is disabled in the gate)
- Modernization: refurb
- Dependencies: creosote (excludes optional adapter dependencies)
- Validation: check-jsonschema, linkcheckmd, lychee

Pyright, Bandit, pip-audit, skylos and zuban are not hooks in the current set.

**Type Checking Configuration:**

Type checking runs through Crackerjack's `ty` stage, with a diagnostic-count ratchet in `pyproject.toml` (`[tool.crackerjack] ty_max_errors_prod` / `ty_max_errors_test`, `[tool.ty]` for the rule set). There is no `mypy.ini` and no `[tool.mypy]` table; `ty` rejects mypy-syntax directives.

**Note:** Comprehensive test suite with 4730 passing tests and 95% coverage. Security hardening complete (all P0 vulnerabilities resolved). See `docs/implementation/STAGE5_FINAL_AUDIT_REPORT.md` for detailed quality assessment.

### Crackerjack Clean Code Philosophy

This project follows crackerjack's clean code philosophy:

- **EVERY LINE OF CODE IS A LIABILITY**: The best code is no code
- **DRY (Don't Repeat Yourself)**: If you write it twice, you're doing it wrong
- **YAGNI (You Ain't Gonna Need It)**: Build only what's needed NOW
- **KISS (Keep It Simple, Stupid)**: Complexity is the enemy of maintainability
- **Cognitive complexity ≤15** per function (automatically enforced)
- **Coverage ratchet system**: Never decrease coverage, always improve toward 100%
- **Type annotations required**: All functions must have return type hints
- **Security patterns**: No hardcoded paths, proper temp file handling
- **Python 3.14+ modern patterns**: Use `|` unions, pathlib over os.path

```bash
python -m crackerjack run
python -m crackerjack run -t
python -m crackerjack run -a patch
```

Workflow:

1. **Implement with python-pro**: Follow modern Python patterns
2. **Test comprehensively**: Use pytest-hypothesis-specialist for robust testing
3. **Run quality checks**: `python -m crackerjack run -t` before committing
4. **Security review**: Use security-auditor for final validation

- **Never reduce test coverage** - the ratchet system only allows improvements
- **Follow crackerjack patterns** - the tools will enforce quality automatically

Apply the ACB + Crackerjack best practices (type rigor, structured logging screenshots, CLI proof output) but tailor examples/configs to Oneiric's resolver + lifecycle stack.

Document behavioral changes the same way the sibling repos do: include CLI transcripts or log excerpts plus manifest snippets whenever behavior or configuration changes.

## Testing

### Testing Guidelines

- House unit tests beside their domain (`tests/core/test_config.py`, `tests/runtime/test_health.py`, etc.) and name coroutines `async def test_*` to stay compatible with `pytest-asyncio` auto mode.
- Maintain coverage with `uv run pytest --cov=oneiric`; investigate any gaps reported in `htmlcov/index.html` before opening a PR.
- Use markers declared in `pyproject.toml` (`@pytest.mark.integration`, `@pytest.mark.security`, `@pytest.mark.slow`) to scope heavier flows and skip them in rapid loops.

**Test Suite Overview:**

- **Total:** 4730 passing tests (plus 16 skipped, 2 xfailed) across 247 test files
- **Coverage:** 95% (ratchet floor 94%)
- **Test Categories:** by directory — `tests/adapters/`, `tests/unit/`, `tests/core/`, `tests/runtime/`, `tests/actions/`, `tests/domains/`, `tests/remote/`, `tests/integration/`, `tests/mcp/`, `tests/security/`, `tests/shell/`, `tests/cli/`, `tests/benchmarks/`, plus top-level test modules
- **Timeout:** `test_timeout = 1200` (20 minutes) in `[tool.crackerjack]`

**Quick Start with Makefile:**

```bash
# Show all available test targets
make help

# Quick test patterns
make test              # Run all tests (default)
make test-fast         # Run only fast tests (<1s per test)
make test-not-slow     # Run all except slow tests (good for CI)
make test-unit         # Run only unit tests (isolated, no I/O)
make test-integration  # Run integration and e2e tests
make test-security     # Run security-related tests
make test-analyze      # Run tests and analyze timing distribution
```

**Test Markers:**

Tests can be marked with the following markers to enable selective execution:

- `@pytest.mark.fast` - Fast tests (\<1s per test)
- `@pytest.mark.slow` - Slow tests (>5s per test)
- `@pytest.mark.unit` - Unit tests (isolated, no I/O)
- `@pytest.mark.integration` - Integration tests
- `@pytest.mark.e2e` - End-to-end tests (full system)
- `@pytest.mark.security` - Security-related tests
- `@pytest.mark.adapter` - Adapter-specific tests
- `@pytest.mark.remote` - Remote manifest tests
- `@pytest.mark.runtime` - Runtime orchestration tests

**Test Execution Strategies:**

1. **Fast CI Pipeline** (< 2 minutes):

   ```bash
   make test-not-slow    # Skip slow tests
   ```

2. **Full Test Suite** (10 minutes):

   ```bash
   make test             # Run the full test suite
   ```

3. **Development Workflow** (iterative):

   ```bash
   # Quick feedback loop
   make test-fast        # Fast tests only

   # Module-specific testing
   uv run pytest tests/core/ -v

   # Full validation before commit
   python -m crackerjack run -t
   ```

4. **Performance Analysis**:

   ```bash
   make test-analyze     # Run tests and analyze timing distribution
   ```

**CI/CD Recommendations:**

- **Pull Request Checks:** `make test-not-slow` (fast feedback)
- **Pre-merge Validation:** `python -m crackerjack run -t` (full quality suite)
- **Nightly Builds:** `make test-all` (comprehensive with timing)
- **Release Validation:** `make test-coverage` (with HTML report)

## Implementation Patterns

### Registering Components

```python
from oneiric.adapters import AdapterMetadata, register_adapter_metadata
from oneiric.core.resolution import Resolver, Candidate

resolver = Resolver()

# Via metadata helper (adapters)
register_adapter_metadata(
    resolver,
    package_name="myapp",
    package_path=__file__,
    adapters=[
        AdapterMetadata(
            category="cache",
            provider="redis",
            stack_level=10,
            factory=lambda: RedisCache(),
            description="Production Redis cache",
        )
    ],
)

# Direct registration (services/tasks/events/workflows)
resolver.register(
    Candidate(
        domain="service",
        key="payment-processor",
        provider="stripe",
        stack_level=5,
        factory=lambda: StripePaymentService(),
    )
)
```

### Using Lifecycle Manager

```python
from oneiric.core.lifecycle import LifecycleManager

lifecycle = LifecycleManager(
    resolver, status_snapshot_path=".oneiric_cache/lifecycle_status.json"
)

# Activate component
instance = await lifecycle.activate("adapter", "cache")

# Hot-swap to different provider
instance = await lifecycle.swap("adapter", "cache", provider="memcached")

# Check health of active instance
is_healthy = await lifecycle.probe_instance_health("adapter", "cache")

# Get lifecycle status
status = lifecycle.get_status("adapter", "cache")
print(status.state)  # "ready", "failed", "activating"
```

### Domain Bridges

```python
from oneiric.domains import ServiceBridge

service_bridge = ServiceBridge(
    resolver=resolver, lifecycle=lifecycle, settings=settings.services
)

# Activate service
handle = await service_bridge.use("payment-processor")
result = await handle.instance.process_payment(amount=100)
```

### Config Watchers (Hot-Swapping)

```python
from oneiric.runtime.watchers import SelectionWatcher

watcher = SelectionWatcher(
    domain="adapter",
    config_path="settings/adapters.yml",
    bridge=adapter_bridge,
    poll_interval=5.0,
)

# Watcher monitors config file and triggers swaps automatically
async with watcher:
    await asyncio.sleep(3600)  # Run for 1 hour
```

## Coding Style & Naming Conventions

- Target Python 3.14+, 4-space indentation, and comprehensive type hints; prefer `pydantic.BaseModel` for config/DTOs and `structlog`-backed loggers via `core.logging.get_logger`.
- Module naming is lowercase with underscores; provider identifiers stay kebab-case inside manifests, while Pydantic models use PascalCase (`RemoteSourceConfig`).
- Keep async entrypoints explicit (e.g., `async def refresh_remote(...)`) and expose orchestration hooks through thin adapters so lifecycle managers remain testable.
- Default cloud posture: new storage/secrets integrations should prioritize Google Cloud (GCS + Secret Manager) with AWS providers treated as optional fallbacks.

## Design Principles

1. **Single Responsibility** - Oneiric only does resolution + lifecycle + remote loading
2. **Domain Agnostic** - Same semantics work for any pluggable domain
3. **Explicit Over Implicit** - Stack levels, priorities, and selection are transparent
4. **Explain Everything** - Every resolution has a traceable decision path
5. **Hot-Swap First** - Runtime changes without restarts
6. **Remote Native** - Built for distributed component delivery
7. **Type Safe** - Full Pydantic + type hints throughout
8. **Async First** - All I/O is async, structured concurrency ready

## Observability

### Structured Logging

Uses `structlog` with domain/key/provider context:

```python
logger.info("swap-complete", domain="adapter", key="cache", provider="redis")
```

The fleet logging contract lives at `mahavishnu/docs/decisions/2026-12-30-bodai-logging-contract.md` in the mahavishnu repository, and `oneiric.core.logging` owns its implementation: `configure_logging` replaces only the handlers it installed (`replace_root_handlers: bool = False` is the default; passing `True` opts into a full root replace), `emit_json` defaults to `True`, and only entry points configure logging.

### OpenTelemetry

Automatic spans for:

- `resolver.resolve` - Component resolution
- `lifecycle.swap` - Hot-swap operations
- `remote.sync` - Remote manifest fetches

### CLI Diagnostics

```bash
# Show active vs shadowed components
uv run oneiric --demo list --domain adapter

# Explain why a component was chosen
uv run oneiric --demo explain status --domain service

# Show lifecycle state
uv run oneiric --demo status --domain service --key status --json

# Check runtime health
uv run oneiric --demo health --probe --json

# View activity (paused/draining)
uv run oneiric activity --json
```

## Security Hardening ✅ COMPLETE

**All P0 security vulnerabilities have been resolved** (see `docs/implementation/STAGE5_FINAL_AUDIT_REPORT.md`):

1. ✅ **Arbitrary code execution** - **RESOLVED**

   - Factory allowlist implemented in `core/security.py`
   - Module import restrictions enforced

2. ✅ **Missing signature verification** - **RESOLVED**

   - ED25519 signature verification in `remote/security.py`
   - Configurable trusted public keys

3. ✅ **Path traversal** - **RESOLVED**

   - Path sanitization function in `remote/security.py`
   - Cache directory boundary enforcement

4. ✅ **No HTTP timeouts** - **RESOLVED**

   - Configurable timeouts in `remote/loader.py` (default: 30s)
   - Circuit breaker + retry logic in `core/resiliency.py`

5. ✅ **Public-network auth gap (FastMCP transport)** - **RESOLVED** (2026-09-18)

   - FastMCP's HTTP transport defaults to `127.0.0.1`, eliminating the missing-auth-network-exposure finding by default (spec §8 Q3).
   - **Operator guard**: `oneiric/cli/mcp.py::_enforce_public_network_auth_safety` raises `typer.BadParameter` when `--host` is non-loopback AND the resolved `mcp_auth_config.enabled` is False. Refuses to start before either path (foreground `run_async` or detached subprocess) can bind the unauthorized socket.
   - **Loopback detection**: `socket.getaddrinfo` resolves every address for the host and verifies each is in `127.0.0.0/8` or `::1`. Symbolic names (`localhost`) and dual-stack records are checked per-address, not per-text. Wildcards (`0.0.0.0`, `::`) are correctly classified as non-loopback.
   - **Auth source**: uses the *resolved* `mcp_auth_config.enabled` (post-`load_auth_config`), not the raw `OneiricMCPAuthConfig` — the resolved value drives whether `BearerTokenMiddleware` is actually wired.
   - **Tests**: `tests/cli/test_mcp_cli.py::TestIsLoopbackHost` (6 cases) + `TestEnforcePublicNetworkAuthSafety` (6 cases, covering the four-cell matrix).
   - **Follow-up**: Starlette-level `/mcp/` middleware that hardens the path even when auth is already enabled remains as a separate task (Spec §8 Q3 addendum).

6. ✅ **Thread safety** - **RESOLVED**

   - RLock added to resolver registry
   - Concurrent registration tests passing

## Security & Configuration Tips

- Never commit real secrets; keep credentials in `.env`/`ONEIRIC_` prefixed environment variables so `core.config.load_settings` can read them.
- Remote cache files (e.g., `.oneiric_cache/runtime_health.json`) may contain operational metadata—scrub or gitignore new cache paths before pushing.
- When documenting new remote domains, provide sanitized manifest snippets plus instructions for rotating `remote.auth` tokens to keep the samples safe yet actionable.

## Documentation

The `docs/` directory contains comprehensive documentation organized by purpose:

**Essential Reference (Start Here):**

- **`ONEIRIC_VS_ACB.md`** - Complete comparison, migration guide, hybrid strategy ⭐
- **`UNCOMPLETED_TASKS.md`** - Future enhancements, known issues (zero blockers)
- **`implementation/STAGE5_FINAL_AUDIT_REPORT.md`** - Production readiness audit (scored 95/100 at Stage 5) ⭐
- `NEW_ARCH_SPEC.md` - Complete architecture specification
- `RESOLUTION_LAYER_SPEC.md` - Detailed resolution layer design

**Implementation & Status:**

- `STRATEGIC_ROADMAP.md` - Current priorities + execution tracks
- `implementation/SERVERLESS_AND_PARITY_EXECUTION_PLAN.md` - Serverless + parity workstreams
- `implementation/ADAPTER_REMEDIATION_PLAN.md` & `implementation/ADAPTER_REMEDIATION_EXECUTION.md` - Adapter backlog + evidence

**Analysis & Quality:**

- `analysis/QUALITY_AUDITS.md` - Quality audit summary (replaces older audit reports)
- `analysis/ACB_ADAPTER_ACTION_IMPLEMENTATION.md` - Adapter porting guide
- `analysis/` - Adapter strategies and technical deep-dives

**Operational Documentation:**

- `deployment/` - Docker, Kubernetes, systemd guides
- `monitoring/` - Prometheus, Grafana, Loki, AlertManager
- `runbooks/` - Incident response, maintenance, troubleshooting

**Archive:**

- `archive/` - Historical comparison docs (superseded by ONEIRIC_VS_ACB.md)

**Complete Index:** See `docs/README.md` for full documentation structure.

**Current Status:** Phase 7 complete, Stage 5 hardening complete. **Production ready for controlled deployment.**

## Future Enhancements (from docs)

- Plugin protocol with entry points
- Capability negotiation (select by features + priority)
- Middleware/pipeline adapters
- Structured concurrency helpers (nursery patterns)
- Durable execution hooks for workflows
- Rate limiting & circuit breaker mixins
- State machine DSL for workflows

## Relationship to ACB

Oneiric extracts ACB's adapter resolution pattern into a universal layer. See `docs/ONEIRIC_VS_ACB.md` for detailed comparison.

**Historical snapshot** — the scores below come from the original ACB comparison and describe Oneiric **as of v0.16.2**, before the 0.20.x hardening work. They are retained for context and are *not* a statement about the current release. For current state see the Status header at the top of this file.

- **ACB:** Production-ready full platform (v0.31.10, 92/100 score)
- **Oneiric:** Alpha resolution layer (v0.16.2, 68/100 score)

Oneiric is **not competing** with ACB—it's formalizing one of ACB's core patterns for potential future adoption once production-hardened.

## Oneiric Action Kits

Before writing common primitives (HMAC, token gen, schema validation, retries, redaction, HTTP probing, serialization, compression, hashing, data transforms), check `oneiric.actions` — catalog lives at `docs/action-kits.md` in the oneiric project. Discovery hint: `mahavishnu/docs/decisions/promote-oneiric-action-kits.md`.

## MCP Backend Wiring Discipline (Bodai-wide)

Every Bodai MCP server's `/health` endpoint must aggregate per-feed state (`healthy | degraded | dead`) and return 503 when any feed is not healthy. Every registered tool must have a working data feed exposing `feed.entities_count`, `feed.last_updated_timestamp`, `feed.errors_total`, `feed.cycles_total`. Every tool registration requires `tests/integration/test_<tool>_e2e.py` asserting non-empty results. End-to-end smoke tests in CI must spin up the server and assert non-empty responses per tool. Monthly Bodai-wide audit cadence.

Canonical rule: `docs/decisions/mcp-backend-wiring-discipline.md` in the mahavishnu repo (lives in the mahavishnu repo and is cross-referenced for the ecosystem).

When adding any new MCP tool to this repo:

- [ ] Tool registration includes `tests/integration/test_<tool>_e2e.py`.
- [ ] Data feed exposes the four mandatory metrics.
- [ ] `/health` aggregator includes this feed's state.
- [ ] CI smoke test calls this tool and asserts non-empty response.

## Commit & Pull Request Guidelines

- Follow short, imperative commit subjects (`orchestrator: fix remote refresh backoff`); include a short body explaining context and linking issues when relevant.
- PRs should describe the resolver domain(s) touched, list the CLI/test commands executed, and attach screenshots or logs for CLI status/orchestrator output when behavior changes.
- Reference related manifests or config samples (`docs/sample_remote_manifest.yaml`) so reviewers can replay scenarios quickly.

## Claude Code Host Notes

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository. Claude Code reads this file directly as `AGENTS.md`.

For optimal development experience with this crackerjack-enabled project, use these specialized agents:

- **🐍 python-pro**: Modern Python development with type hints, async/await patterns, and clean architecture
- **🧪 pytest-hypothesis-specialist**: Advanced testing patterns, property-based testing, and test optimization
- **🔒 security-auditor**: Security analysis, vulnerability detection, and secure coding practices

```text
Task tool with subagent_type="python-pro" for code implementation
Task tool with subagent_type="pytest-hypothesis-specialist" for test development
Task tool with subagent_type="security-auditor" for security analysis
```

This project is enhanced by crackerjack's intelligent Python project management.
