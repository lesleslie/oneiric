# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.45.0] - 2027-01-01

### Added

- Standardize oneiric logging (one renderer, host-safe configure_logging, sink level inheritance)

### Changed

- Feat/oneiric-annotations-health-2026-12-29 -> main
- Feat/oneiric-fallback-error-classify-2026-12-29 -> main
- Feat/pa-phase-v1-2026-12-29 -> main
- Feat/tool-annotations-2026-12-28 -> main
- Fix/oneiric-fallback-classify-followup-2026-12-29 -> main

## [0.44.0] - 2026-12-28

### Added

- embeddings: Add Voyage AI embedding leg

### Changed

- embeddings: Drop MiniMax, order OpenAI -> Voyage -> llama.cpp
- Feat/half-life-table-2026-12-28 -> main

### Documentation

- schema: Register oneiric-import-cost and reuse testing-infrastructure

### Internal

- instructions: Remove repository-level CLAUDE.md/QWEN.md files

## [0.43.1] - 2026-12-27

### Fixed

- vector: Default DuckDB hot-store embedding width to the 1024 fleet contract

## [0.43.0] - 2026-12-27

### Added

- gateway: OpenAI surface and semantic corpus replay
- gateway: The Anthropic surface, including count_tokens
- llm: Make default_provider the head of the provider chain
- oneiric: Add pgvector parity for Mahavishnu promotion
- oneiric: The gateway process serves both surfaces and reports health

### Changed

- Exec-index/plan16-task6-registry -> main
- Exec-index/plan16-task7-report-identity -> main
- Exec-index/plan16-task8-truthful-health -> main
- Exec-index/plan16-task9-http-e2e -> main
- Feat/plan16-task4-auth-cli -> main
- Feat/plan16-task5-provider-wiring -> main
- Fix/plan16-mcp-common-floor -> main
- oneiric: Delete the retired bifrost LLM adapter

### Fixed

- Clear ty and refurb comprehensive-hook findings

### Internal

- deps: Require Crackerjack 0.97.1 and drop temporary aliases

## [0.42.3] - 2026-12-27

### Added

- oneiric: Add tier classifier, selector, and circuit-broken provider chain
- oneiric: Pin the routing catalogue's plan contracts (Tasks 5-7)

### Changed

- Feat/plan16-task3-auth-yaml -> main
- oneiric: Move observability support modules and rename LLM adapters

### Fixed

- llm: Keep deprecated adapter import aliases for released consumers

### Testing

- oneiric: Align test paths with moved observability and renamed LLM adapters

### Internal

- routing: Replace deprecated MiniMax-M3 with DeepSeek-Flash

## [0.42.2] - 2026-12-27

### Added

- oneiric: The provider catalogue loads the operator file

### Changed

- Chore/hostint-p4-followups-oneiric -> main
- Feat/hostint-p3-signer-oneiric -> main
- Feat/hostint-p4-instructions-oneiric -> main
- Feat/oneiric-embedding-config -> main
- Feat/oneiric-embedding-hard-failure -> main
- Feat/oneiric-embedding-width -> main
- Feat/oneiric-generic-embedding-leg -> main
- Feat/oneiric-pgvector-hnsw -> main
- Fix/runtime-registry-warm-feed -> main
- lint: Drop stale noqa markers
- observability: Drop redundant float cast in embedding timeout
- Rename shell adapter module to component (Plan 6 Phase 4)

### Fixed

- lint: Clear remaining BLE001 and PLW1510 findings

### Testing

- observability: Put betterleaks allow markers on flagged URIs

## [0.42.1] - 2026-12-19

### Changed

- Ruff-ruf012-phase2 -> main
- vector: Split metric insert helpers for complexity gates

### Fixed

- vector: Indexed dedup on substrate inserts

## [0.42.0] - 2026-12-19

### Added

- mcp: Oneiric's seven substrate tools carry the component prefix

### Fixed

- docs: The embedding analysis teaches only knobs that exist

## [0.41.0] - 2026-12-14

### Changed

- Feat/native-routing-catalogue -> main
- Fix/comprehensive-hook-fixes -> main
- Fix/pinecone-orjson-free -> main

### Documentation

- Correct stale Claude Code configuration found by prompt audit
- Correct what the Crackerjack hooks run

## [0.40.0] - 2026-12-07

### Changed

- Fix/allowlist-module-boundary -> main
- Fix/registry-settings-thread -> main

### Fixed

- deps: Hold duckdb to the stable 2.0.x line
- Drop the cbo.enabled key pyscn no longer reads

### Performance

- substrate: Write span batches in one statement per chunk, not two per row

### Documentation

- deps: Move the duckdb rationale next to the policy it explains

## [0.39.2] - 2026-11-29

### Changed

- Fix/llm-fallback-default-bifrost -> main

### Fixed

- cli: Drop the deprecated Typer is_flag parameter
- warnings: Drop the deprecated datetime.utcnow and tenacity initial

### Testing

- otel: Stop the trace test using the deprecated utcnow
- security: Make the constant-time comparison timing test sound
- Stop patched async entry points from orphaning coroutines

### Internal

- deps: Refresh the stale lock

## [0.39.1] - 2026-11-21

### Changed

- docs: Format this repository's markdown for the first time

### Fixed

- queue: Decode coredis 6.x stream replies in the redis-streams adapter
- release: Make the version stamper atomic and interpreter-agnostic
- release: Make the version stamper's --stage flag real

### Documentation

- Re-stamp the version surfaces for 0.39.0

### Internal

- coverage: Round the ratchet floor down to a whole point
- docs: Make the plan-index script a wrapper over the one renderer
- pytest: Name the async fixture loop scope
- release: Add a version stamper so a bump carries its doc claims

## [0.39.0] - 2026-11-16

### Fixed

- audit: Treat an else-branch assignment as a runtime binding

### Performance

- adapters: Resolve the adapter packages' re-exports lazily

### Documentation

- Sync the version stamps and record the empty 0.38.0 release

## [0.38.0] - 2026-11-14

### Internal

- Version bump only — this release carries no code changes

## [0.37.0] - 2026-11-14

### Fixed

- oneiric: Convert blanket type-ignores to specific ty rules
- oneiric: Move the DuckDB nosemgrep suppression where the Guardian reads it
- oneiric: Resolve refurb findings across core, runtime, and adapters

### Documentation

- claude-md: Sync the version stamps with the 0.36.0 bump
- claude: Note that oneiric.adapters.llm hosts the LLM subsystem
- plan: Record Phase 4 completion and the crackerjack patch-target ruling

### Internal

- deps: Sync the lockfile with the 0.36.0 version bump
- Drop mypy configuration in favour of ty
- oneiric: Re-tighten the ty ratchet test budget to 558
- oneiric: Remove bracketed mypy ignore directives
- oneiric: Set measured ty ratchet budgets

## [0.36.0] - 2026-11-14

### Changed

- Docs/narrow-llm-move-plan -> main
- Feature/move-llm-from-mcp-common -> main
- Fix/llm-address-parsing -> main
- Fix/llm-transport-hardening -> main

### Fixed

- adapters: Pin the queue provider so registration cannot repoint the slot
- deps: Add a 7-day dependency cooldown with CVE and tooling carve-outs
- deps: Hold redis on a stable release so fakeredis can construct its client
- docs: Sync the version stamps to 0.35.0
- lint: Rename stale ty ignore rules to their current names

### Documentation

- adapters: Keep the lavinmq LaunchAgent, do not switch to brew services
- Add the per-model thinking-depth policy to the LLM move plan
- claude-md: Correct the stale test count and coverage margin
- plan: Resolve the protocol item and add the missing floor bump

### Internal

- deps: Raise the mcp-common floor to 0.35.0
- deps: Raise the mcp-common floor to 0.36.0

## [Unreleased]

### Fixed

- deps: Add a 7-day dependency cooldown with CVE and tooling carve-outs
- deps: Hold redis on a stable release so fakeredis can construct its client
- docs: Sync the version stamps to 0.35.0

## [0.35.0] - 2026-11-07

### Added

- Add the metrics_substrate table and insert primitives

### Fixed

- docs: Sync the version stamps to 0.34.0
- observability: Gate plaintext telemetry egress behind an explicit opt-in
- observability: Let the OTLP endpoint scheme decide the transport
- observability: Make the OTLP transport guard protocol-aware
- substrate: Correct the stale bind-time-assertion comment
- substrate: Get synchronous DuckDB work off the event loop
- tests: Refresh stale assertions against current oneiric behavior

### Internal

- envrc: Keep component configuration out of the direnv hook
- gitignore: Ignore the Understand-Anything knowledge graph

## [0.34.0] - 2026-11-01

### Changed

- modes: Describe the remote manifest source instead of the retired service

### Documentation

- changelog: Describe the retired storage service without naming it
- decisions: Name the retired service generically in the cleanup note
- Remove Dhara references from Oneiric documentation
- schemas: Add the embeddings topic to the seed vocabulary
- substrate: Point ADR 013 at a rename-proof link target

### Internal

- Untrack the generated complexity report

## [0.33.6] - 2026-10-29

### Documentation

- Add resolver precedence and scope-deferral plans
- plans: Mark Plan A task 2 complete, plan now partial

## [0.33.5] - 2026-10-28

### Build

- deps: Raise the mcp-common floor to 0.33.1 for the ownership API

## [0.33.4] - 2026-10-28

### Fixed

- utils: Write every snapshot through a uniquely named temp file

## [0.33.3] - 2026-10-24

### Fixed

- settings: Stop one unknown observability key discarding the whole config layer
- types: Drop deprecated contextmanager overload annotations

## [0.33.2] - 2026-10-23

### Added

- Add the spans_substrate DDL (v7 PR-0a)
- duckdb: Create the OTLP receiver's two operational tables
- duckdb: Re-home the span ingest writers into the substrate

### Fixed

- deps: Uv 0.13.3 -> 0.13.5 (PYSEC-2026-4321)

## [0.33.1] - 2026-10-20

### Fixed

- oneiric: Declare aioboto3 dep + thread S3 use_accelerate_endpoint through Config.s3

## [0.33.0] - 2026-10-19

### Added

- oneiric: Add 'plan-index regenerate' CLI subcommand
- oneiric: Plan_index discovery, render, regenerate
- oneiric: Plan_index entry, frontmatter, exclusions modules

### Fixed

- oneiric: LayerSettings accepts extras so nested keys survive

### Testing

- oneiric: Align test fixtures with plan-mandated MIN_STORE_DOCS=2 + path-ASC sort

## [0.32.1] - 2026-10-19

### Fixed

- oneiric: BifrostLLMSettings.base_url default includes /v1 (B2 BLOCKER)

## [0.32.0] - 2026-10-18

### Added

- oneiric: BifrostLLMRouter — Bodai LLM call-site routing policy (plan 6, phases 0-1)

### Internal

- deps: Bump crackerjack pin to >=0.89.2
- ollama: Oneiric slice — add LLAMA_SERVER + clean test kwargs (plan 5)

## [0.31.0] - 2026-10-17

### Added

- embedding: Enforce L2 normalization on all public outputs

### Fixed

- embedding: Honor explicit chunk_overlap=0 in embed_documents

### Documentation

- Add Oneiric substrate canonical reference

## [0.30.0] - 2026-10-16

### Added

- oneiric: Add agents_tools with dynamic per-domain catalog (path B)
- oneiric: Add skills_signer package + signer_feed wiring
- oneiric: Package document-frontmatter-v1.md as wheel data
- oneiric: Package topic-vocabulary-v1.md as wheel data

### Fixed

- oneiric/docs: Replace broken PLAN_INDEX.md markdown link with text
- oneiric: Drop ollama from LLM provider and embedding chain
- Restore topic vocabulary at canonical docs/schemas path

### Documentation

- oneiric: Retarget canonical schema references to new location

### Internal

- Regenerate PLAN_INDEX.md via plan_index_sync (git-aware)

## [0.29.4] - 2026-10-16

### Fixed

- docs: Remove dangling archive/implementation/BUILD_PROGRESS.md links
- oneiric: Wire WorkflowTaskProcessor + transport='http' in vendored CLI

### Internal

- oneiric: Untrack docs/archive/, keep historical on disk in docs/.archive/

## [0.29.3] - 2026-10-14

### Internal

- Untrack 38 historical archive files

## [0.29.2] - 2026-10-13

### Added

- oneiric: Split workflow checkpoint flag into task-resume + execution-tracing

### Documentation

- oneiric: Workflow state policy for the Bodai ecosystem

## [0.29.1] - 2026-10-12

### Fixed

- decision: Correct role field on pydantic-settings-migration-results
- deps: Pin logfire\<6.0 to avoid OTel 1.44+ rename skew

## [0.29.0] - 2026-10-12

### Added

- adapters: Migrate LLM/Embedding/Vector/NoSQL shared bases to BaseSettings
- adapters: OneiricAdapter Protocol — substrate structural contract
- config: Pydantic-settings substrate migration (T1.2-T1.10)
- oneiric: UUID7-only substrate (Phase 2 of cross-repo migration)
- OneiricMCPConfig -> BaseSettings; drop env_file; pin pydantic-settings direct
- OneiricMCPConfig settings_customise_sources (Phase 1 Option A)
- SubstrateSettings + ONEIRIC\_\_SUBSTRATE\_\_\* env-var resolution (Plan 2 Phase E1)
- Wrap load_settings in asyncio.to_thread (T1.11)

### Fixed

- adapters: Register PgvectorAdapter in builtin_adapter_metadata()
- oneiric: Chmod 0o600 on adapter registry + restore report_runtime e2e
- oneiric: Drop ULID read-time acceptance from is_valid_id
- Repair IndentationError in ulid.py
- sources: Power-trio follow-ups — auth/profile exclusion, manifest wiring, rename
- test+docs(config): Phase 4 — pin pydantic-settings substrate behavior

### Documentation

- adapters: Canonical adapter contract (ADR + spec) + retired-service cleanup
- adr+plan: Revise pydantic-settings migration per 5-agent review
- adr: 0003 adopt pydantic-settings as Oneiric's settings loader
- decision: Phase 3 cross-repo verification results
- oneiric: Remove obsolete ULID-substrate references in system_registry docstring
- plan+test: Phase 0 — pin ACB precedence + \_ALIAS_OVERRIDES audit + env-var collision
- plan-index: Regenerate after pydantic-settings plan v2
- plan-index: Regenerate for ADR 0003 + pydantic-settings migration plan
- plan: Add Move LLM + Prompting from mcp-common to oneiric
- plan: Surgical v3 fixes — BLOCKERs (B1/B2/B3) + HIGHs (H1/H2/H4)
- plan: V3 follow-up — gate 1.6 grep + LoC estimate correction
- Pydantic-settings migration — 4-phase implementation plan
- readme: Cross-link to adapter contract spec + ADR 0002
- spec: §4 + §9 — clarify settings contract (BaseModel vs BaseSettings)
- Strip retired-service refs from MEMORY_ARCHITECTURE.md

### Testing

- oneiric: Flip plan-2 §6.5 gap test to positive shape contract
- oneiric: Pin health feed-state aggregator contract (Plan 2 Phase E2 Task 5 — partial)
- oneiric: Three-component parallel boot preflight (Plan 1 Phase 3 Task 3.2)

## [0.28.0] - 2026-10-09

### Added

- oneiric: Phase 1.4 mcp-health-check-enrichment (REQ-HC-001/002/003)

### Internal

- Drop stale README version line and tracked .gitignore backups

## [0.27.0] - 2026-10-09

### Added

- oneiric: CLI reads auth via load_settings() + launchd plist update
- oneiric: Tests + plan for XDG loader migration (Phases 5 + 6)
- Type OneiricSettings.auth as OneiricMCPAuthConfig + unblock fast_hooks gate

### Changed

- oneiric: Pre-existing test fix — handle coredis 6.x list shape
- oneiric: Test_health_false_on_ping_failure uses typed ConnectionError

### Fixed

- oneiric: Decode asyncpg JSONB metadata in pgvector search/get
- oneiric: Launch_mcp.build_server returns server, not factory

## [0.26.4] - 2026-10-03

### Internal

- oneiric: Gitignore .superpowers/; untrack scratch state
- oneiric: Relocate plans to docs/plans/, specs to docs/specs/
- oneiric: Rewrite 13 in-repo references to new plan/spec paths

## [0.26.3] - 2026-10-02

### Fixed

- oneiric: \_format_entries accepts coredis 6.x dict-shaped xreadgroup response

## [0.26.2] - 2026-09-29

### Added

- Nest OTelStorageSettings under OneiricSettings for XDG activation

### Fixed

- oneiric: Use TypeError for invalid YAML shape (TRY004)

## [0.26.1] - 2026-09-29

### Fixed

- Add OneiricAdapterRegistry.set_runtime_facts_async
- oneiric: Raise RuntimeError on YAML shape errors (consistent contract)

### Internal

- oneiric: Refresh uv.lock version reference to 0.26.0

## [0.26.0] - 2026-09-27

### Added

- oneiric: GCSStorageAdapter accepts endpoint_url
- oneiric: PgvectorAdapter namespace assertion API

### Fixed

- oneiric: Wire use_auth_w_custom_endpoint correctly + add fakes

### Testing

- oneiric: Cover GCSStorageAdapter endpoint_url passthrough

## [0.25.0] - 2026-09-27

### Fixed

- oneiric: Pre-warm every substrate feed to /health=200
- oneiric: Resolve 7 ty errors in cache adapters + server auth wiring
- oneiric: Split \_register_adapter_tools to pass ruff C901

### Documentation

- oneiric: Accept ADR 0001 — all 6 Bodai core components signed off
- oneiric: Add ADR 0001 — Bodai deployability discipline
- oneiric: Add deployability-discipline pointer + register topic in vocab
- oneiric: Add plan for Bodai deployability Rule 1 cross-repo audit
- oneiric: Enumerate three lazy-import patterns accepted under Rule 1
- oneiric: Fix ADR 0001 status from legacy 'accepted' to canonical 'active'
- oneiric: Mark deployability Rule 1 audit complete

### Internal

- oneiric: Apply Bodai .claude/ standard allowlist in .gitignore
- oneiric: Remove 54 tracked runtime artifacts + extend gitignore

## [0.24.0] - 2026-09-26

### Added

- Add scripts/launch_mcp.py using mcp_common.server.launcher (Phase 2 2.5a)

### Fixed

- oneiric: Clear 4 residual ty warnings
- wrapper: Prepend venv site-packages so mcp_common is importable from system python
- wrapper: Use site.addsitedir to process .pth files in venv site-packages

### Internal

- deps: Add mcp-common>=0.28.0 as direct dep for launcher migration (Phase 2)
- oneiric: Ty ignore annotations for optional adapter imports

## [0.23.0] - 2026-09-21

### Added

- oneiric/mcp: Add 7 adapter_registry tools (Phase 1 of the storage decomposition)
- Re-introduce FastMCP server on port 8681

### Fixed

- lint: Clear refurb FURB123/FURB173 in adapter_registry
- mcp/cli: Refuse non-loopback bind when auth disabled (spec §8 Q3)

## [0.22.0] - 2026-09-18

### Added

- oneiric/cli: Add oneiric mcp subcommand (REQ-007)
- oneiric/mcp: Add BoundedMetadata + BoundedPrimitive Pydantic models (REQ-005)
- oneiric/mcp: Add OneiricMCPAuthConfig + loader (REQ-006)
- oneiric/mcp: Add public /health HTTP route via custom_route (REQ-004)
- oneiric/mcp: Add schedule_task MCP tool (REQ-001, REQ-003)
- oneiric/mcp: Add substrate input models with BoundedMetadata (REQ-005)
- oneiric/mcp: Add substrate tools read/write_settings/context/progress (REQ-001, REQ-003)
- oneiric/mcp: FastMCP server skeleton with build_mcp_server() (REQ-001, REQ-002)
- oneiric/mcp: Migrate HealthFeedState + aggregate_health (REQ-004)
- oneiric/mcp: Migrate SubstrateStore with threading.Lock (REQ-009)
- oneiric: Port the storage service's substrate_routes.py to aiohttp HTTP server
- oneiric: Port the storage service's kv_timeseries to file-backed PersistentKVCacheAdapter

### Changed

- oneiric: Migrate WorkflowTaskProcessor + add behavioral-equivalence tests; delete aiohttp SchedulerHTTPServer (REQ-008)

### Fixed

- oneiric/mcp: Add BoundedMetadata.model_dump + tighten xfail to strict=True
- oneiric: Sync doc version stamps to 0.21.8

### Documentation

- Add known limitations, CLI surface, and provider factory sections to oneiric-auth.md
- Operator guide for oneiric mcp auth (REQ-011)

### Testing

- e2e: Flip T22 auth-propagation xfail markers to real assertions
- oneiric/mcp: Pin auth-config error paths (REQ-006)
- oneiric/mcp: Tighten cross-tool auth tests to pin middleware-layer enforcement
- oneiric/mcp: Verify BearerTokenMiddleware gating across all 7 tools + /health public (REQ-002, REQ-003, REQ-004)
- oneiric: End-to-end integration test for FastMCP server + auth (REQ-001..REQ-005)

### Build

- deps: Drop the retired storage dependency (Phase 8 — root cause of consumer transitive pollution)
- oneiric: Drop aiohttp + http-aiohttp extra; add fastmcp dependency (REQ-008)

### Internal

- oneiric: Delete legacy aiohttp substrate server (REQ-008)
- oneiric: Delete legacy http_cli.py (REQ-007, REQ-008)

## [0.21.8] - 2026-09-16

### Fixed

- oneiric: Address post-merge security review findings
- oneiric: Coredis 6.x pool init via __aenter__ + type-based BUSYGROUP check
- oneiric: Health() catches asyncio.TimeoutError (medium)
- oneiric: Remove space in default Redis URL

## [0.21.7] - 2026-09-16

### Fixed

- oneiric: Add async publish method to RedisStreamsQueueAdapter
- oneiric: Runtime guard should detect coredis install

## [0.21.6] - 2026-09-14

### Fixed

- oneiric: Add queued_publisher factory + fix OTel default URL literal

## [0.21.5] - 2026-09-14

### Added

- DuckdbHotStore concrete class at oneiric.adapters.vector
- HotStore Protocol at oneiric.adapters.vector

## [0.21.4] - 2026-09-13

### Documentation

- Add docs/assets/images/ + .scratch/ convention

## [0.21.3] - 2026-09-09

### Documentation

- audit-round1: Fix broken imports, paths, and cross-repo refs
- audit-round2: Fix silent-breakage and Cloud Run misconfiguration
- audit-round2: Resolve version, test-count, and roadmap drift
- cli-reference: Fix single-line frontmatter corruption to proper YAML
- cli-reference: Reconcile with Typer CLI implementation
- mermaid: Modernize graph syntax to flowchart across 13 files
- metadata: Backfill YAML frontmatter on 69 long-tail docs
- migration-guide: Fix single-line frontmatter corruption to proper YAML
- readme: Add CLI invocation glossary and fix stale Session-Mgmt refs
- round2-architectural: Fix QUICKSTART.md phantom CLI commands, rename to the substrate name, add custom-adapter guide
- round2-mechanical: Fix CLI-form refs, refresh test numbers, fix coverage.xml pointer
- schemas: Convert schema docs to YAML frontmatter and fix 3 broken refs

### Internal

- gitignore: Apply Bodai canonical snippet

## [0.21.2] - 2026-09-05

### Fixed

- oneiric: Raise ValueError not TypeError for invalid manifest + factory

### Documentation

- CLAUDE.md: Cross-reference MCP backend wiring discipline (Bodai-wide)
- oneiric: Add audit memo for production bugs, coverage, doc drift, smells
- oneiric: Add Phase 4 implementation plan (4 tasks + verification)
- oneiric: Bump version stamp 0.21.0 -> 0.21.1 across CLAUDE.md, README, CLI ref
- oneiric: Fix broken CLI invocation + Python 3.13+ drift in README + CLI ref
- oneiric: Rewrite CLAUDE.md to fix drift (Bugs C, E, F, G)

### Testing

- oneiric: Add coverage for EmbeddingService probe chain
- oneiric: Address Task 3 review findings (Important)
- oneiric: Fix test_python_version_matches regex + docstring

## [0.20.2] - 2026-08-30

### Fixed

- oneiric: Drop := syntax for ivfflat lists option (Postgres 17+ compat)

### Documentation

- oneiric: Silence frontmatter warning + remove dangling Admin Shell link

## [0.20.1] - 2026-08-29

### Fixed

- oneiric: Resolve ty errors in aiohttp + sendgrid adapters

### Documentation

- Add ONEIRIC_ADMIN_SHELL.md with cross-link to mahavishnu docs (Plan Task 3.3.x)

## [0.20.0] - 2026-08-29

### Added

- **BREAKING:** Rename BodaiCLIBase to OneiricCLIBase

### Fixed

- Propagate BodaiCLIBase→OneiricCLIBase rename through __init__.py and tests

## [0.19.1] - 2026-08-28

### Added

- oneiric: Anchor project-layer config paths at package install location
- oneiric: Bodai.apps entry-point (Phase 5.1)
- oneiric: Self-adopt BodaiCLIBase (Phase 3.5)

### Documentation

- readme: Bump Python badge from 3.13+ to 3.14+

### Build

- oneiric: Scope ty to package + clean unused ignore directives

## [0.19.0] - 2026-08-27

### Added

- oneiric: Add BodaiCLIBase + ExitCode (Task 4.1)

### Changed

- oneiric: Convert cli.py to package (Task 4.0 precondition for BodaiCLIBase)

### Fixed

- oneiric: Route logger.exception component via stdlib extra= channel
- oneiric: Widen B008 exemption to cli/\*\*.py + autofix base.py I001 import sort

### Internal

- build: Standardize oneiric on hatchling backend

## [Unreleased]

### Added

- cli: BodaiCLIBase base class for Bodai Core 7 component CLIs (Task 4.1)
  - Unified callback (`@self.callback(invoke_without_command=True)`) wires the
    `--json` global flag and the `--version` / `-V` Typer options (one
    release deprecation shim).
  - `_pre_callback(ctx)` subclass hook for akosha / oneiric preserved
    callbacks — no second `@app.callback` allowed.
  - `_resolve_json_output(ctx)` helper replaces duplicated
    `(ctx.obj or {}).get("json_output", False)` reads.
  - `_detect_version()` catches `PackageNotFoundError` only (other exceptions
    propagate).
  - `doctor` / `health` split: `NotImplementedError` → `ExitCode.UNAVAILABLE`
    vs `Exception` → `ExitCode.ERROR`, with `logger.exception` per project
    CLAUDE.md.
  - Removed the old `_intercept_version_flag()` sys.argv-mutating method.
  - `ExitCode` enum: `SUCCESS=0`, `ERROR=1`, `USAGE_ERROR=2`,
    `UNAVAILABLE=3`, `PERMISSION_DENIED=4`, `TIMEOUT=124`.

### Changed

- refactor(cli): Convert flat `oneiric/cli.py` (3222-line module) to a package
  `oneiric/cli/`. Moved contents to `oneiric/cli/__init__.py`. Added placeholder
  `oneiric/cli/base.py` with `BodaiCLIBase` (Task 4.1 replaces with the full
  cascade-fixed implementation).
- **feat!: rename `BodaiCLIBase` → `OneiricCLIBase`** (breaking change). The
  Typer base class for the oneiric CLI ecosystem has been renamed. No
  deprecation alias — hard cutover per project decision 2026-08-28. Update
  imports from `from oneiric.cli.base import BodaiCLIBase` to
  `from oneiric.cli.base import OneiricCLIBase`.

### Fixed

- ci: Widen `B008` per-file-ignore from `oneiric/cli.py` to
  `oneiric/cli/**.py`. The path glob was stale after Task 4.0 moved the flat
  module into the `cli/` package, so ruff flagged 11 `typer.Option(...)`
  sites in `cli/__init__.py` as `B008` (Typer-in-defaults idiom). Also
  autofix the unsorted `from importlib.metadata import PackageNotFoundError, version as metadata_version` import in `cli/base.py` (`I001`).
- typing: Switch `logger.exception(...)` calls in `oneiric/cli/base.py`
  `doctor`/`health` error handlers from a `component=self.component_name`
  kwarg to `extra={"component": self.component_name}`. The unbound
  `component=` kwarg tripped `ty`'s bound-method parameter check
  (`Argument 'component' does not match any known parameter of bound method 'Logger.exception'`) under comprehensive hooks. `extra=` is the
  stdlib-documented channel for structured context on LogRecord and
  flows through every JSON formatter unchanged.

## [0.18.0] - 2026-08-24

### Added

- actions: Register streaming-compression action-kit entry
- actions: StreamingCompressionAction with zstandard streaming codec
- adapters: Delete_prefix on cache tiers + storage metadata/exists (PR-A)
- LocalStorageAdapter streaming save/load
- S3StorageAdapter streaming with multipart abort
- storage: GCS + Azure streaming save/load matching Local + S3
- storage: Raise LifecycleError on read-only filesystem

### Fixed

- oneiric: Remove redundant forward-reference quotes + unused asyncio import

### Documentation

- action-kits: Document StreamingCompressionAction
- changelog: Note compression-zstd group addition
- oneiric-action-kits: Add canonical catalog of 17 builtin action kits
- oneiric-action-kits: Drop phantom automation_router reference from automation.trigger Adopted by

### Testing

- storage: Streaming save/load tests for Local + S3 adapters
- streaming_compression: Failing test for StreamingCompressionAction

### Internal

- Bump requires-python to >=3.14
- claude-md: Add oneiric action-kit discovery breadcrumb
- deps: Add compression-zstd PEP 735 group
- oneiric: Bump tool-config pins from 3.13 to 3.14
- oneiric: Uv python pin 3.14

## [Unreleased]

### Added

- Add optional `compression-zstd` PEP 735 dependency group with `zstandard>=0.23.0` for Phase 3 streaming tar.zst work (ADR 015 v4).

## [0.17.0] - 2026-08-22

### Added

- oneiric: Hybrid EmbeddingService with 5-backend probe chain

## [0.16.5] - 2026-08-20

### Fixed

- oneiric: Reconcile ty ignore directives (round 2)
- oneiric: Remove ty:ignore[unresolved-attribute] from optional-imported method bodies
- oneiric: TYPE_CHECKING imports for lazy-optional aiohttp + watchfiles

### Internal

- gitignore: Untrack .pyscn/ (bodai 2026-08-20)

## [0.16.4] - 2026-08-20

### Fixed

- oneiric: Replace flaky ed25519.cr.yp.to link with stable IETF + Wikipedia refs
- oneiric: Resolve 2 lychee broken links
- oneiric: Resolve 20 pre-publish ty findings
- oneiric: Resolve 29 pre-publish ruff findings
- oneiric: Resolve 80 pre-existing test failures

### Internal

- oneiric: Uv sync --upgrade --all-groups

## [0.16.3] - 2026-08-17

### Added

- oneiric: Mirror wave-11 mermaid CI guard from crackerjack
- oneiric: Wire 3 env-var aliases via Pydantic AliasChoices

### Fixed

- oneiric: Align lifecycle state names with LifecycleStatus enum
- oneiric: Correct bridge paths in NEW_ARCH_SPEC top-level packages
- oneiric: Fix migration phase decision no-go path
- oneiric: Remove 2 linear migration-plan strips
- oneiric: Remove 4 trivially-low-info decorative diagrams
- oneiric: Rename wave-11 JS comment + restore average-line chart overlay
- oneiric: Repair 3 broken mermaid diagrams in VISUAL_GUIDE.md
- oneiric: Trim deployment diagram to documented targets (Cloud Run + systemd)

### Documentation

- Add version-consistency CI guard from 2026-08-12 audit
- oneiric: Reconcile version + python version stamps per wave-1 verifier
- oneiric: Update stale test count in CLAUDE.md

### Internal

- gitignore: Untrack .coverage-ratchet.json (bodai 2026-08-17)

## [0.16.2] - 2026-08-12

### Fixed

- ratchet: Lower oneiric floor to current measured coverage
- ratchet: Mirror oneiric pyproject.toml to current coverage

## [0.16.1] - 2026-07-27

### Documentation

- readme: Add Bodai Ecosystem Role section

### Internal

- deps: Bump crackerjack>=0.70.0; refresh regenerator doc reference
- deps: Bump crackerjack>=0.70.0; remove duplicated validator script

## [0.16.0] - 2026-07-25

### Added

- **BREAKING:** oneiric: Flip default sink target from stdout to stderr
- oneiric: Add TrackedSettings wrapper for adapter config telemetry
- oneiric: Consume ttl_seconds and stampede_jitter_ms in set/get
- oneiric: Extend RedisCacheSettings with ttl_seconds and stampede_jitter_ms

### Changed

- Oneiric (quality: 66/100) - 2026-07-04 01:29:08
- oneiric: Add trailing newline to test_redis_cache_settings.py

### Fixed

- oneiric: Stampede_jitter_ms sleeps ms, not seconds
- oneiric: Strip leading space from AdapterMetadata.factory strings

### Documentation

- implementation: Mark ADAPTER_REMEDIATION_EXECUTION Track A and C shipped
- implementation: Mark ADAPTER_REMEDIATION_PLAN Gantt complete and Gemini open
- implementation: Mark ORCHESTRATION_PARITY_PLAN M1-M3 shipped and M4 partial
- implementation: Mark SERVERLESS_AND_PARITY_EXECUTION §6 and §8 shipped
- Mark IMPLEMENTATION_PHASE_TRACKER M4 partial
- oneiric: Apply plan-lifecycle-unification playbook (P7.B)
- plans: Reconcile stale-done test rows and track items
- plans: Reconcile stale-done test rows and track items

### Testing

- Add hypothesis dep and shared fixtures for comprehensive suites
- Add mock-based coverage for cache, queue, and secrets adapters
- Comprehensive suites for cross-cutting modules (loader, logging)
- Comprehensive suites for domain bridges (base, events, tasks, services, workflows, watchers)
- Comprehensive suites for foundational modules (resolution, models, checkpoints, protocols, dag, events)
- Fix 2 pre-existing failures + add 3 loader circuit-breaker integration tests
- oneiric: Cover new fields + factory-string + set/get consumer code
- oneiric: Fix fakeredis dep + coredis TrackingCache abstract method

### Internal

- Bump version to 0.11.0
- Bump version to 0.12.0
- Bump version to 0.12.1
- Bump version to 0.12.2
- Bump version to 0.12.3
- Bump version to 0.13.0
- Bump version to 0.13.1
- Bump version to 0.13.2
- Bump version to 0.13.3
- Bump version to 0.13.4
- Bump version to 0.13.6
- Bump version to 0.13.7
- Bump version to 0.13.8
- Bump version to 0.14.0
- Bump version to 0.14.1
- gitignore: Add backup file patterns to silence checkpoint tool artifacts
- gitignore: Consolidate 108-line drift into canonical structure
- gitignore: Track \*.backup.json + remove stray tracked artifact
- gitignore: Track .worktrees/ to silence worktree add artifacts
- gitignore: Untrack .lycheecache
- oneiric: Remove LICENSE (consolidated to root-level LICENSE)
- oneiric: Remove unused logo + 5 point-in-time archive summaries
- oneiric: Sync uv.lock to pyproject.toml (0.14.0)
- Restore LICENSE
- Untrack .idea directory (already in .gitignore)
- Untrack and delete 31 historical *.backup/*.bak files

## [0.15.0] - 2026-07-25

### Changed (BREAKING)

- oneiric: `LoggingSinkConfig.target` default flipped from `"stdout"` to
  `"stderr"`. This prevents library log output from polluting a consumer's
  stdout (e.g. a shell that sources a Python script via process substitution,
  which fails to interpret `[info]`-bracket log lines as glob patterns).
  Aligns with the Unix convention that stdout carries results, stderr carries
  diagnostics. Callers that want logs on stdout (e.g. log aggregators piping
  the process) must now set `logging.sinks[0].target = "stdout"` explicitly.

### Fixed

- oneiric: 3 tests in `test_logging_comprehensive.py` and
  `test_logging_extended.py` updated to assert the new `stderr` default.
  These tests were the only consumers of the previous default.

## [0.14.1] - 2026-07-21

### Documentation

- oneiric: Apply plan-lifecycle-unification playbook (P7.B)

### Testing

- oneiric: Fix fakeredis dep + coredis TrackingCache abstract method

### Internal

- oneiric: Remove LICENSE (consolidated to root-level LICENSE)
- oneiric: Remove unused logo + 5 point-in-time archive summaries
- oneiric: Sync uv.lock to pyproject.toml (0.14.0)

## [0.13.8] - 2026-07-16

### Added

- oneiric: Consume ttl_seconds and stampede_jitter_ms in set/get
- oneiric: Extend RedisCacheSettings with ttl_seconds and stampede_jitter_ms

### Changed

- oneiric: Add trailing newline to test_redis_cache_settings.py

### Fixed

- oneiric: Stampede_jitter_ms sleeps ms, not seconds
- oneiric: Strip leading space from AdapterMetadata.factory strings

### Documentation

- implementation: Mark ADAPTER_REMEDIATION_EXECUTION Track A and C shipped
- implementation: Mark ADAPTER_REMEDIATION_PLAN Gantt complete and Gemini open
- implementation: Mark ORCHESTRATION_PARITY_PLAN M1-M3 shipped and M4 partial
- implementation: Mark SERVERLESS_AND_PARITY_EXECUTION §6 and §8 shipped
- Mark IMPLEMENTATION_PHASE_TRACKER M4 partial
- plans: Reconcile stale-done test rows and track items
- plans: Reconcile stale-done test rows and track items

### Testing

- oneiric: Cover new fields + factory-string + set/get consumer code

## [0.13.7] - 2026-07-13

### Internal

- gitignore: Untrack .lycheecache

## [0.13.6] - 2026-07-04

### Added

- oneiric: Add TrackedSettings wrapper for adapter config telemetry

### Changed

- Oneiric (quality: 66/100) - 2026-07-04 01:29:08
- Update dependencies

### Fixed

- Correct typo in coverage import (coverage -> coverage)
- Update config, core, deps, docs, tests
- Update config, core, deps, docs, tests
- Update core, deps, docs, tests
- Update core, docs, tests

### Testing

- Add hypothesis dep and shared fixtures for comprehensive suites
- Add mock-based coverage for cache, queue, and secrets adapters
- Comprehensive suites for cross-cutting modules (loader, logging)
- Comprehensive suites for domain bridges (base, events, tasks, services, workflows, watchers)
- Comprehensive suites for foundational modules (resolution, models, checkpoints, protocols, dag, events)
- Fix 2 pre-existing failures + add 3 loader circuit-breaker integration tests

### Internal

- Add archive/backup directories to gitignore
- Bump version to 0.10.0
- Bump version to 0.11.0
- Bump version to 0.12.0
- Bump version to 0.12.1
- Bump version to 0.12.2
- Bump version to 0.12.3
- Bump version to 0.13.0
- Bump version to 0.13.1
- Bump version to 0.13.2
- Bump version to 0.13.3
- Bump version to 0.13.4
- Bump version to 0.6.0
- Bump version to 0.7.0
- Bump version to 0.7.1
- Bump version to 0.8.0
- Bump version to 0.8.1
- Bump version to 0.8.2
- Bump version to 0.8.3
- Bump version to 0.9.0
- Bump version to 0.9.1
- Bump version to 0.9.2
- Bump version to 0.9.3
- Bump version to 0.9.4
- Bump version to 0.9.5
- Bump version to 0.9.6
- Bump version to 0.9.8
- Bump version to 0.9.9
- ci: Remove github actions release workflow
- gitignore: Add backup file patterns to silence checkpoint tool artifacts
- gitignore: Consolidate 108-line drift into canonical structure
- gitignore: Track \*.backup.json + remove stray tracked artifact
- gitignore: Track .worktrees/ to silence worktree add artifacts
- Untrack .idea directory (already in .gitignore)
- Untrack and delete 31 historical *.backup/*.bak files
- Update LICENSE copyright to 2026

## [0.13.4] - 2026-07-04

### Added

- oneiric: Add TrackedSettings wrapper for adapter config telemetry

### Changed

- Oneiric (quality: 66/100) - 2026-07-04 01:29:08

### Internal

- gitignore: Track \*.backup.json + remove stray tracked artifact
- gitignore: Track .worktrees/ to silence worktree add artifacts

## [0.13.2] - 2026-06-05

### Testing

- Add hypothesis dep and shared fixtures for comprehensive suites
- Comprehensive suites for cross-cutting modules (loader, logging)
- Comprehensive suites for domain bridges (base, events, tasks, services, workflows, watchers)
- Comprehensive suites for foundational modules (resolution, models, checkpoints, protocols, dag, events)
- Fix 2 pre-existing failures + add 3 loader circuit-breaker integration tests

### Internal

- gitignore: Add backup file patterns to silence checkpoint tool artifacts
- Untrack and delete 31 historical *.backup/*.bak files

## [0.13.1] - 2026-06-05

### Internal

- gitignore: Consolidate 108-line drift into canonical structure

## [0.12.3] - 2026-05-20

### Testing

- Add mock-based coverage for cache, queue, and secrets adapters

### Internal

- Untrack .idea directory (already in .gitignore)

## [0.9.8] - 2026-04-30

### Added

- otel: Add IVFFlat vector index migration
- otel: Add performance monitoring
- otel: Add Pydantic result models for QueryService
- otel: Create QueryService with ORM conversion
- otel: Implement circuit breaker for resilience
- otel: Implement concrete store_log and store_metrics
- otel: Implement QueryService with error search, trace context, and SQL escape hatch
- otel: Implement retry with exponential backoff
- otel: Implement vector similarity search

### Changed

- **BREAKING:** Rename 8 generic files to descriptive names
- Oneiric (quality: 80/100) - 2026-02-03 16:26:19
- Update config, core, deps, docs, tests
- Update config, core, deps, docs, tests
- Update core, deps, docs, tests
- Update core, deps, docs, tests
- Update core, docs, tests
- Update dependencies
- Update deps, docs

### Fixed

- Correct typo in coverage import (coverage -> coverage)
- otel: Fix mutable defaults and add Field descriptions
- otel: Remove unused imports and improve QueryService code quality

### Performance

- otel: Add query optimization indexes

### Documentation

- otel: Add performance and index management runbooks
- otel: Add Phase 3 QueryService complete summary
- otel: Add Phase 3 QueryService design
- otel: Add Phase 3 QueryService implementation plan
- otel: Add Phase 4 Mahavishnu integration design
- otel: Add Phase 4 Mahavishnu integration implementation plan
- otel: Add Phase 5 performance implementation plan

### Testing

- otel: Add Mahavishnu integration tests
- otel: Add performance benchmark suite

### Internal

- Add archive/backup directories to gitignore
- Bump version to 0.5.0
- Bump version to 0.5.1
- Bump version to 0.6.0
- Bump version to 0.7.0
- Bump version to 0.7.1
- Bump version to 0.8.0
- Bump version to 0.8.1
- Bump version to 0.8.2
- Bump version to 0.8.3
- Bump version to 0.9.0
- Bump version to 0.9.1
- Bump version to 0.9.2
- Bump version to 0.9.3
- Bump version to 0.9.4
- Bump version to 0.9.5
- Bump version to 0.9.6
- ci: Remove github actions release workflow
- Update LICENSE copyright to 2026

## [0.9.0] - 2026-04-07

### Internal

- ci: Remove github actions release workflow

## [0.8.1] - 2026-03-20

### Internal

- Add archive/backup directories to gitignore
- Update LICENSE copyright to 2026

## [0.8.0] - 2026-02-17

### Changed

- Update config, core, deps, docs, tests

### Fixed

- Correct typo in coverage import (coverage -> coverage)

## [0.7.1] - 2026-02-13

### Changed

- Update dependencies

## [0.7.0] - 2026-02-12

### Changed

- Update core, deps, docs, tests

## [0.6.0] - 2026-02-09

### Changed

- **BREAKING:** Rename 8 generic files to descriptive names
- Oneiric (quality: 80/100) - 2026-02-03 16:26:19
- Update config, core, deps, docs, tests
- Update core, docs, tests

## [0.5.1] - 2026-01-29

### Changed

- Update deps, docs

## [0.5.0] - 2026-01-28

### Added

- Add database schema migrations for OTel telemetry
- Add IPython-based admin shell for interactive debugging
- Add OTelStorageAdapter base class with lifecycle
- Add Pydantic type definitions for OTel telemetry
- Add SQLAlchemy models for OTel telemetry storage
- Integrate EmbeddingService with OTelStorageAdapter
- oneiric: Add IPython admin shell infrastructure
- otel: Add cache key generation for trace embeddings
- otel: Add fallback embedding generation
- otel: Add IVFFlat vector index migration
- otel: Add performance monitoring
- otel: Add Pydantic result models for QueryService
- otel: Add sentence-transformers integration with caching
- otel: Create EmbeddingService with text construction
- otel: Create observability adapter directory and settings
- otel: Create QueryService with ORM conversion
- otel: Implement circuit breaker for resilience
- otel: Implement concrete store_log and store_metrics
- otel: Implement QueryService with error search, trace context, and SQL escape hatch
- otel: Implement retry with exponential backoff
- otel: Implement trace storage with async buffering
- otel: Implement vector similarity search

### Changed

- otel: Add missing newlines at end of files
- otel: Apply ruff formatting to test_embeddings.py
- Update core, deps, docs, tests

### Fixed

- otel: Fix mutable defaults and add Field descriptions
- otel: Remove unused imports and improve QueryService code quality

### Performance

- otel: Add query optimization indexes

### Documentation

- Add comprehensive Phase 1 completion review
- Add Oneiric OTel storage adapter design
- Add OTel storage adapter implementation plan
- Add Phase 2 EmbeddingService design
- Add Phase 2 EmbeddingService implementation plan
- otel: Add performance and index management runbooks
- otel: Add Phase 3 QueryService complete summary
- otel: Add Phase 3 QueryService design
- otel: Add Phase 3 QueryService implementation plan
- otel: Add Phase 4 Mahavishnu integration design
- otel: Add Phase 4 Mahavishnu integration implementation plan
- otel: Add Phase 5 performance implementation plan

### Testing

- otel: Add integration tests for embedding service
- otel: Add Mahavishnu integration tests
- otel: Add performance benchmark suite

## [0.4.0] - 2026-01-24

### Changed

- Update config, core, deps, docs, tests

## [0.3.12] - 2026-01-21

### Changed

- Oneiric (quality: 76/100) - 2026-01-21 19:37:01
- Update configuration

## [0.3.11] - 2026-01-05

### Changed

- Update dependencies

## [0.3.10] - 2026-01-05

### Changed

- Update core, deps

## [0.3.9] - 2026-01-03

### Changed

- Update deps, docs

## [0.3.8] - 2026-01-03

### Changed

- Update config, deps

## [0.3.5] - 2025-12-29

### Changed

- Update core, docs

## [0.3.4] - 2025-12-29

### Changed

- Update config, core, deps, docs, tests

## [0.3.3] - 2025-12-27

### Changed

- Update config, core, deps, docs, tests

## [0.3.2] - 2025-12-20

### Changed

- Update config, core, deps, docs, tests

## [0.3.1] - 2025-12-19

### Changed

- Update deps, docs

## [0.3.0] - 2025-12-19

### Changed

- Update config, core, deps, docs, tests

## [0.2.3] - 2025-12-11

### Changed

- Update config, core, deps, docs, tests
- Update documentation

## [0.2.2] - 2025-12-10

### Changed

- Update config, core, deps, docs
