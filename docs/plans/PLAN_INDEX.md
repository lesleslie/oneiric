# Plan Index

_Regenerated 2026-12-29 by `crackerjack.tools.plan_index_sync` (phase)._

### Docs: adr

| Path | Date | Status | Role | Topic | Title |
|---|---|---|---|---|---|
| [`docs/adr/0001-deployability-discipline.md`](../adr/0001-deployability-discipline.md) | 2026-09-26 | `active` | `canonical` | `deployability-discipline` | ADR 0001: Bodai Deployability Discipline — Standalone by Default, Enhanced by Installation |
| [`docs/adr/0002-oneiric-adapter-contract.md`](../adr/0002-oneiric-adapter-contract.md) | 2026-10-11 | `active` | `canonical` | `adapter-registry` | ADR 0002: Oneiric Adapter Contract — Single Canonical Specification |
| [`docs/adr/0003-pydantic-settings-migration.md`](../adr/0003-pydantic-settings-migration.md) | 2026-10-11 | `active` | `canonical` | `oneiric-config` | ADR 0003: Adopt pydantic-settings as Oneiric's settings loader (revised) |
| [`docs/adr/0004-lazy-adapter-package-imports.md`](../adr/0004-lazy-adapter-package-imports.md) | 2026-11-16 | `active` | `canonical` | `oneiric-import-cost` | ADR 0004: Adapter packages resolve their re-exports lazily |

### Docs: plans

| Path | Date | Status | Role | Topic | Title |
|---|---|---|---|---|---|
| [`docs/plans/2026-08-22-hybrid-embeddings-design.md`](2026-08-22-hybrid-embeddings-design.md) | 2026-08-22 | `active` | `implementation` | `learning-pipeline` | Hybrid EmbeddingService Design |
| [`docs/plans/2026-09-05-oneiric-phase4.md`](2026-09-05-oneiric-phase4.md) | 2026-09-05 | `partial` | `implementation` | `lifecycle` | Oneiric Phase 4 Implementation Plan |
| [`docs/plans/2026-10-05-oneiric-cli-loader-xdg-migration.md`](2026-10-05-oneiric-cli-loader-xdg-migration.md) | 2026-10-05 | `active` | `implementation` | `routing-composition` | Migrate Oneiric CLI/MCP loader from `~/.oneiric/settings.yaml` to the XDG loader |
| [`docs/plans/2026-10-11-move-llm-from-mcp-common-to-oneiric.md`](2026-10-11-move-llm-from-mcp-common-to-oneiric.md) | 2026-10-11 | `active` | `implementation` | `adapter-registry` | Move the LLM Subsystem from mcp-common to oneiric; delete the prompting, backends, and AppleScript subsystems |
| [`docs/plans/2026-10-11-pydantic-settings-migration.md`](2026-10-11-pydantic-settings-migration.md) | 2026-10-11 | `draft` | `implementation` | `oneiric-config` | Oneiric pydantic-settings migration — implementation plan (revised) |
| [`docs/plans/2026-10-29-resolver-precedence-contract-and-empty-result-explanation.md`](2026-10-29-resolver-precedence-contract-and-empty-result-explanation.md) | 2026-10-29 | `partial` | `implementation` | `resolver` | Resolver Precedence Contract and Empty-Result Explanation — Implementation Plan |
| [`docs/plans/2026-10-29-resolver-scope-deferrals-and-triggers.md`](2026-10-29-resolver-scope-deferrals-and-triggers.md) | 2026-10-29 | `active` | `implementation` | `resolver` | Resolver Scope Deferrals and Reopening Triggers — Implementation Plan |
| [`docs/plans/2026-11-08-lavinmq-provider-pinning.md`](2026-11-08-lavinmq-provider-pinning.md) | 2026-11-08 | `active` | `implementation` | `adapter-registry` | Pin the queue provider so LavinMQ registration cannot silently repoint the bus |
| [`docs/plans/2026-11-08-red-test-group-remediation.md`](2026-11-08-red-test-group-remediation.md) | 2026-11-08 | `active` | `implementation` | `testing-infrastructure` | Restore the two red test groups left by the 0.35.0 bump |

### Docs: specs

| Path | Date | Status | Role | Topic | Title |
|---|---|---|---|---|---|
| [`docs/specs/2026-09-16-oneiric-fastmcp-pivot-design.md`](../specs/2026-09-16-oneiric-fastmcp-pivot-design.md) | 2026-09-16 | `draft` | `canonical` | `mcp-design` | Oneiric FastMCP Pivot + Auth Integration |
| [`docs/specs/2026-10-11-adapter-contract-design.md`](../specs/2026-10-11-adapter-contract-design.md) | 2026-10-11 | `active` | `canonical` | `adapter-registry` | Oneiric Adapter Contract — Authoring and Discovery Specification |

### .claude/decisions

| Path | Date | Status | Role | Topic | Title |
|---|---|---|---|---|---|
| [`.claude/decisions/2026-10-11-pydantic-settings-migration-results.md`](../../.claude/decisions/2026-10-11-pydantic-settings-migration-results.md) | 2026-10-11 | `active` | `historical` | `oneiric-config` | Phase 3 cross-repo verification results |
| [`.claude/decisions/2026-10-11-substrate-refs-cleanup.md`](../../.claude/decisions/2026-10-11-substrate-refs-cleanup.md) | 2026-10-11 | `complete` | `historical` | `storage-consolidation` | Substrate references — documentation cleanup (2026-10-11) |
| [`.claude/decisions/2026-10-12-logfire-pydantic-plugin-pin.md`](../../.claude/decisions/2026-10-12-logfire-pydantic-plugin-pin.md) | 2026-10-12 | `active` | `implementation` | `oneiric-config` | logfire + pydantic-plugin compatibility pin |
| [`.claude/decisions/deployability-discipline.md`](../../.claude/decisions/deployability-discipline.md) | 2026-09-26 | `active` | `canonical` | `deployability-discipline` | deployability discipline |

### Docs: followups

| Path | Date | Status | Role | Topic | Title |
|---|---|---|---|---|---|
| _no entries with valid frontmatter_ | | | | | |

## Lifecycle × Role Distribution

| Role \\ Lifecycle | draft | active | partial | shipped | complete | Total |
|---|---|---|---|---|---|---|
| `canonical` | 1 | 6 | · | · | · | **7** |
| `implementation` | 1 | 7 | 2 | · | · | **10** |
| `umbrella` | · | · | · | · | · | **0** |
| `historical` | · | 1 | · | · | 1 | **2** |
| `superseded` | · | · | · | · | · | **0** |
| **Total** | **2** | **14** | **2** | **·** | **1** | **19** |
