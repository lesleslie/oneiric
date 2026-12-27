---
title: Oneiric Substrate — Shared Persistence and Embedding Layer
status: active
role: canonical
date: 2026-10-17
last_reviewed: 2026-10-17
superseded_by:
blocks_on: []
topic: persistence
related:
  - ../architecture/MEMORY_ARCHITECTURE.md
  - ../specs/2026-10-11-adapter-contract-design.md
  - ../adr/0002-oneiric-adapter-contract.md
---

# Oneiric Substrate

> **Audience**: Bodai ecosystem contributors integrating Mahavishnu,
> Akosha, Session-Buddy, Crackerjack, or any external consumer with
> Oneiric's persistence + embedding layer.
> **Source of truth**: `oneiric/adapters/storage/`,
> `oneiric/adapters/database/`, `oneiric/adapters/cache/`,
> `oneiric/adapters/queue/`, `oneiric/adapters/vector/`,
> `oneiric/adapters/embedding/`, `oneiric/observability/`,
> `oneiric/core/substrate_settings.py`, `oneiric/core/bridge.py`.

The Oneiric **substrate** is the shared persistence and embedding
layer every Bodai component binds against. It subsumed the old
cross-component storage concerns in 2026-09 (per
[ADR 017](https://github.com/lesleslie/mahavishnu/blob/main/docs/adr/017-oneiric-shared-persistence-substrate.md)):
all blob, SQL, KV, queue, vector, and embedding operations are now
fronted by Oneiric adapters rather than cross-component imports.

## 1. What the substrate is

The substrate is not a database. It is a **uniform adapter layer**
across six storage categories, all built on the same metadata +
lifecycle contract:

| Category | Adapter examples | Use it for |
|------------|-------------------------------------------|--------------------------------------------|
| `storage` | `s3`, `local_disk`, `mirror`, `snapshot` | Blobs, files, backup snapshots, OTel logs. |
| `database` | `sqlite`, `postgres`, `libsql`, `turso` | SQL with migrations, ACID transactions. |
| `cache` | `memory`, `redis`, `multitier`, `snapshot`| KV reads, hot-tier state, session caches. |
| `queue` | `redis_streams`, `kafka`, `pubsub`, `nats`| Durable background work, fanout, WAL. |
| `vector` | `pgvector`, `agentdb`, `qdrant` | Embedding storage + similarity search. (`DuckdbHotStore` is a HotStore class, not a registered adapter.) |
| `embedding`| `openai`, `local`, `probe_chain` | Compute embeddings (L2-normalized). |

Together they replace the old cross-component storage surface's
hardcoded `FileStorage`, Akosha's bespoke `HotStorageConfig`,
Mahavishnu's direct `akosha.storage` import, and Session-Buddy's
per-repo SQLite.

**Hot / warm / cold tiers** (per `SubstrateSettings` in
`oneiric/core/substrate_settings.py`):

- **Hot** (`cache`): in-process or Redis, microsecond reads, optional
  TTL. Used for recently-resolved lookups, adapter registry mirrors,
  and lock tokens.
- **Warm** (`vector` + `database`): pgvector and Postgres for
  embeddings + relational queries. Millisecond reads. Serverless-safe
  via Neon read replicas.
- **Cold** (`storage`): S3-compatible object stores for blobs,
  backups, audit logs. Tunable lifecycle policy.

All three tiers bind against a single `SubstrateSettings` container —
the env-var form `ONEIRIC__SUBSTRATE__CACHE__MAX_ENTRIES=5` reaches
the `cache__max_entries` field on that model.

## 2. How to use it

Consumers never import concrete adapters. They go through
`AdapterBridge.use()`:

```python
from oneiric.adapters.bridge import AdapterBridge
from oneiric.core.config import load_settings

settings = load_settings()
bridge = AdapterBridge(resolver, lifecycle, settings)

# Resolve by category only — resolver scores by priority + capability
cache_handle = await bridge.use("cache")
await cache_handle.instance.set("user:42", {"name": "Ada"}, ttl=60)

# Or pin a specific provider
db_handle = await bridge.use("database", provider="postgres")
pool = await db_handle.instance.connect()

# Or capability-gate
vector_handle = await bridge.use("vector", capabilities=["hnsw"])
hits = await vector_handle.instance.search_similar(
    query_embedding=embedding, limit=10, threshold=0.7
)
```

`bridge.use()` returns an `AdapterHandle` carrying the live, init()'d
instance + materialized Pydantic settings + the original metadata dict.
If no candidate matches, it raises
`LifecycleError("No adapter candidate found for {key}")`.

### 2.1 Init / store / query / retrieve

The lifecycle contract is three async methods on every adapter
(`oneiric/core/lifecycle.py`):

```python
class MyAdapter:
    metadata = AdapterMetadata(category="vector", provider="pgvector", ...)

    async def init(self) -> None:
        """Open pool, ping backend, prepare schema. Idempotent."""

    async def health(self) -> bool:
        """Return True/False. NEVER raise — raise = 5xx, not degraded."""

    async def cleanup(self) -> None:
        """Close pool, drop connections. Called on bridge.shutdown()."""
```

Storage adapters add CRUD methods specific to their category. Examples:

```python
# Vector adapter — search + insert
async def insert(self, record: dict) -> None: ...
async def search_similar(self, query: list[float], limit: int = 10,
                         threshold: float = 0.7) -> list[dict]: ...

# Database adapter — connection pool + transactional context
async def connect(self) -> Connection: ...
async def execute(self, sql: str, params: dict | None = None) -> Cursor: ...

# Cache adapter — typed KV
async def get(self, key: str) -> Any | None: ...
async def set(self, key: str, value: Any, ttl: float | None = None) -> None: ...
async def delete(self, key: str) -> bool: ...

# Storage adapter — blob I/O
async def put(self, key: str, data: bytes, metadata: dict | None = None) -> str: ...
async def get(self, key: str) -> bytes: ...
async def list(self, prefix: str = "") -> AsyncIterator[str]: ...
```

### 2.2 Embeddings: L2-normalized at the base

`EmbeddingBase.embed_text()` / `embed_texts()` / `embed_documents()`
**always** return unit-length vectors. Subclasses hand back raw
provider output; the base re-normalizes to L2 norm == 1. Callers do
not need to (and should not) apply their own normalization.

```python
handle = await bridge.use("embedding", provider="openai")
vector = await handle.instance.embed_text("hello world")
assert math.isclose(sum(c * c for c in vector), 1.0, abs_tol=1e-6)
```

This is enforced by `tests/adapters/embedding/test_normalize_layer.py`
and is the substrate-wide contract regardless of provider.

The observability `EmbeddingService` probes the semantic legs in order —
`openai_direct` → `llama_cpp` → `minimax` — and selects the first
reachable one, or the single leg named by `embedding__backend` /
`EmbeddingSettings.backend`. The chain holds semantic legs only: the
offline `model2vec` leg and the deterministic `mock` fallback are not
part of it. When no leg answers, `initialize()` raises `LifecycleError`
and the service stays uninitialised rather than starting on a
non-semantic vector space; an encode failure propagates instead of being
replaced with a mock vector.

## 3. Adapter lifecycle: register, resolve, dispose

### 3.1 Register

Built-in adapters register through `register_builtin_adapters()` in
`oneiric/adapters/bootstrap.py`. Third-party adapters register via
Python entry points declared in `pyproject.toml`. Runtime
registration (tests, plugins) goes through
`resolver.register(candidate)` directly.

The four `CandidateSource` paths (`oneiric/core/resolution.py`):

- `LOCAL_PKG` — built-ins shipped with Oneiric.
- `ENTRY_POINT` — out-of-tree adapters published on PyPI.
- `REMOTE_MANIFEST` — signed YAML manifests (the old cross-ecosystem
  catalog service has been decomposed; `REMOTE_MANIFEST` now means
  "load from `~/.oneiric/adapter_registry.json` after
  `oneiric remote-sync`").
- `MANUAL` — `resolver.register(...)` at runtime.

### 3.2 Resolve

The `Resolver` scores candidates by `priority × capability_match × stack_level × registration_order` and picks the highest-scoring
match. `AdapterBridge.use(category, provider=..., capabilities=...)`
calls the resolver, materializes settings, and runs `init()` before
returning the handle.

### 3.3 Dispose

`bridge.shutdown()` walks every handle that was issued during the
session, calling `cleanup()` in reverse-resolution order. After
shutdown the bridge is dead — subsequent `use()` calls raise
`LifecycleError`. Applications embed the bridge in their main
lifecycle (e.g. `mahavishnu.core.app.MahavishnuApp`).

`health()` is **never** expected to raise. Transport errors are
logged and surfaced as `False`. Monitoring relies on the bool
contract — raising would surface as a 5xx instead of a degraded
state.

## 4. Cross-component access (Bodai consumers)

Mahavishnu, Akosha, Session-Buddy, and Crackerjack **do not import
Oneiric directly** for substrate access. They call the MCP tools:

| Tool | Purpose |
|------------------------------|-----------------------------------------------|
| `oneiric_list_adapters` | List registered adapters (filter by domain). |
| `oneiric_get_adapter` | Retrieve adapter record by `(domain, key, provider)`. |
| `oneiric_get_adapter_health` | Probe adapter health. |
| `oneiric_validate_adapter` | Verify factory import + deps + capabilities. |
| `oneiric_store_adapter` | Register/update a custom adapter. |
| `oneiric_report_runtime` | Push sanitized runtime facts. |

This rule survived the 2026-09 storage decomposition — direct Python
imports across Bodai components are forbidden.

### 4.1 Adapter registry: builtin seeding, provenance, auto-register

The registry behind those tools (`oneiric/mcp/adapter_registry.py`,
persisted at `~/.oneiric/adapter_registry.json`) is populated three ways,
and every record carries the provenance of how it got there:

| `origin` | Written by | Meaning |
|---|---|---|
| `builtin` | `oneiric/mcp/catalog_sync.py` at server boot | an adapter Oneiric ships |
| `stored` | `oneiric_store_adapter` | a consumer- or operator-declared record |
| `reported` | `oneiric_report_runtime` | a runtime report that auto-registered the id |
| `unknown` | records written before provenance existed | normalized to `builtin` on the next seed when the id is a builtin one |

**Builtin seeding.** `build_mcp_server(..., seed_builtin_catalog=True)`
(the default) calls `sync_builtin_catalog(registry)` synchronously at
boot. It projects `builtin_adapter_metadata()` into declared entries —
`domain="adapter"`, `key=category`, `provider=provider`, dotted
`factory_path` (`module: Class` and `module:Class` both normalize to
`module.Class`), and JSON-primitive `metadata` carrying
`description`, `owner`, `requires_secrets`, `category` and a dotted
`settings_model` (no callables, no class objects) — then upserts them
under one lock. Seeding is idempotent (a second pass over an unchanged
catalog returns `(0, 0)` and writes nothing), never deletes, and
preserves user state (`config`, `env`, `version_history`,
`runtime_facts`, `runtime_reported_at`, `reported_by`, `health_status`,
`last_health_check`, `created_at`) while updating only the declared
fields and merging `metadata` as `{**existing, **declared}`. It is
best-effort: an underivable factory path is skipped with a warning, and
a seeding failure logs a warning instead of failing boot. Pass
`seed_builtin_catalog=False` for tests that assert exact registry
contents.

**Two namespaces.** Builtin catalog ids are
`adapter/<category>/<provider>` in report-argument (slash) form, stored as
`adapter:<category>:<provider>`. Component runtime reports use a
different namespace and never collide with them: Mahavishnu
`engine/<adapter>/<adapter>`, Akosha `agent/<agent>/akosha`, and
Session-Buddy / Crackerjack `component/<component>/<component>`.

**Auto-register on report.** `oneiric_report_runtime` does not require a
pre-existing catalog entry. `record_runtime_facts_async` creates a full
record for an unknown id with `origin="reported"`,
`reported_by=<caller_component>` and a server-stamped
`runtime_reported_at`, sanitizes `runtime_facts` before persistence, and
returns `(adapter_id, created, entities_count)` from one locked critical
section — `entities_count` counts records whose `runtime_facts` dict is
non-empty. An existing record keeps its `origin`, and its `reported_by`
is only written while empty. `oneiric_store_adapter` marks new records
`origin="stored"`, has no `runtime_facts` parameter, and an update
preserves `origin`, `runtime_facts`, `runtime_reported_at` and
`reported_by`. The strict `set_runtime_facts_async` (which raises
`KeyError` for an unknown id) remains for callers that depend on it.

**Corrupt registry.** A file that is not valid JSON, or whose top-level
document is not an object, raises
`AdapterRegistryCorruptError(ValueError)` from `_load` instead of being
read as empty. Construction still succeeds — the server boots — and the
corrupt state is recorded, but **no writer overwrites the file**: seeding
logs a warning and returns `(0, 0)`, and a report returns
`{"success": false, "error": "persist_failed"}`. One malformed *entry*
among valid entries is not corruption; it is skipped with a warning.

**Single writer.** The registry assumes one writer process per file. The
load-modify-save methods (`sync_declared`, `record_runtime_facts_async`)
re-read the document inside the same `threading.Lock` they save under, so
concurrent reports within one process never lose an entry — but a second
process writing the same file is not coordinated.

**Catalog, not resolution.** Seeding records what Oneiric ships; it does
not change resolution. `Resolver` / `AdapterBridge` still select
candidates from their own registrations, and
`oneiric_list_adapters(category=...)` finds seeded builtins through
`metadata["category"]` (falling back to `key` for an `adapter`-domain
record written before that key existed).

### 4.2 `/health` feed semantics

`GET /health` and the `oneiric_get_health` MCP tool serve one body, built by
`oneiric.mcp.server._aggregate_health_status` from the canonical
`mcp_common.health.aggregator.aggregate_feed_states` roll-up. Since Plan #16
Task 8 the feeds are truthful: nothing is pre-warmed with a cycle that never
ran, and the launcher (`scripts/launch_mcp.py::_build_warm_feeds`) builds the
same never-written shape as `_resolve_feeds(None)`, so both launch paths
agree.

| Feed | Producer | `ingester_running` | Never written |
|---|---|---|---|
| `settings` / `context` / `progress` | a caller of the matching write tool (`oneiric_write_*`) — caller-driven (`CALLER_DRIVEN_FEEDS`) | `False` | `idle` |
| `runtime_registry` | `oneiric_report_runtime` | `True` | `degraded` / `feed_never_populated` |
| `skills_signer` | the server lifespan, projected at probe time | `True` | n/a |

**Idle (caller-driven only).** A caller-driven feed is *idle* only while it
has never been written — `cycles_total == 0 and last_updated_timestamp is None`. While idle it is excluded from the aggregate status (and therefore
from the HTTP code) and from the typed snapshot handed to
`update_health_metrics`, then spliced into a copy of `checks`:

```json
{
  "status": "idle",
  "healthy": false,
  "reason_codes": ["no_producer_caller_driven"],
  "entities_count": 0,
  "last_updated_timestamp": null,
  "cycles_total": 0,
  "errors_total": 0
}
```

`healthy: false` on an idle entry is intentional — there is no producer to be
healthy — and `idle` is an Oneiric-local status string, not a
`mcp_common.health.feed.StatusValue` member. Metrics never carry it: the
mcp-common metrics helper reads `verdict["status"].value`, so idle entries
are added only after the metrics have been emitted on the typed snapshot.

**Writes and errors participate.** A write records one cycle
(`entities_count = 1`), after which the feed participates normally. An
error-only feed participates too: `_record_feed_error` bumps `cycles_total`,
so it is no longer never-written and reports `degraded` /
`error_within_halflife` while the error is inside the halflife window.

**Reads record nothing.** `oneiric_read_settings`, `oneiric_read_context`
and `oneiric_read_progress` do not call the feed recorders: a read is not a
producer cycle, and a read failure is not a feed error. Only the three write
tools and `oneiric_report_runtime` mutate a feed.

**`runtime_registry` is process-local.** It reflects
`oneiric_report_runtime` calls since process start, not the persisted
registry file. A fresh process therefore reports `degraded` /
`feed_never_populated` (HTTP 503) until a component pushes again — Plan #16
Task 14 restarts the pushing components, and Task 7's identity guards mean a
component can only populate its own namespace. The feed is never pre-warmed.

**Downstream consumers (Task 8 audit, 2026-12-27).** No consumer in
mahavishnu, akosha, session-buddy or crackerjack rebuilds a `StatusValue` /
`ReasonCode` from Oneiric's `/health` body, reads `entry["status"].value`,
or aggregates `["healthy"]` over Oneiric's checks, so an `idle` entry breaks
none of them — no strict parser needed updating. The consumers that do read
Oneiric's health key on the HTTP status code alone: mahavishnu's
`scripts/verify_bodai_mcp.sh` (probes `oneiric:8681`), mahavishnu's MCP
registry health probe (`config/mcp/servers.yaml` →
`http://localhost:8681/health`), and Oneiric's own `oneiric mcp health` CLI.
Those see the intentional 503 between a restart and the first runtime
report. Akosha, Session-Buddy and Crackerjack reach Oneiric only through
their `mcp/oneiric_runtime.py` runtime push and do not parse its `/health`
body. The guard test
`tests/integration/test_health_e2e.py::TestCallerDrivenFeedTruthfulness::test_no_strict_health_parser_breaks_on_idle`
re-runs the audit; Task 14's preflight re-checks it.

## 5. Migration from the old cross-component storage API

The pre-2026-09 cross-component storage surface (the retired external
storage package — referred to below as `<retired_service>` — plus its
`mcp/server_core.py` `FileStorage` class) is **gone**. Repos that
referenced it must migrate:

| Old cross-component surface | New Oneiric substrate call |
|---|---|
| `from <retired_service>.storage import FileStorage` | `await bridge.use("storage", provider="local_disk")` |
| `FileStorage(path)` / `.read()` / `.write()` | `StorageAdapter.put()` / `.get()` |
| `from akosha.storage import HotStore` (cross-component import — forbidden) | `await bridge.use("vector", capabilities=["hnsw"])` |
| `HotStore.initialize()` / `.search_similar()` | `VectorAdapter.initialize()` / `.search_similar()` |
| `mahavishnu.ingesters.otel_ingester` direct cross-component imports | `bridge.use("vector")` + `bridge.use("storage")` |
| Hardcoded `fcntl`-based locks in the old MCP service | Resolver + lifecycle + adapter-level locking |
| `<retired_service>/mcp/server_core.py` adapter registry | `oneiric_list_adapters` MCP tool + local JSON |

The old cross-component storage service is **no longer a component** of
the ecosystem: only its storage surface was lifted into Oneiric, and it
no longer runs as an MCP service. The Bodai core component set is six
repos — mahavishnu, akosha, session-buddy, crackerjack, oneiric,
mcp-common — and Oneiric's substrate is the only persistence path.

**Migration steps for a repo that previously depended on the old
cross-component storage surface**:

1. Add `oneiric` to the repo's `[project].dependencies`.
2. Replace direct imports from the retired service's storage package
   with `bridge = AdapterBridge(...); await bridge.use("storage", ...)`.
3. Replace cross-component imports from `akosha.storage` /
   `session_buddy.storage` with the same bridge pattern (the
   corresponding Oneiric adapter category).
4. Verify with `oneiric mcp health` that the new adapter is in the
   catalog and reports `healthy`.
5. Run the repo's test matrix with `ONEIRIC__SUBSTRATE__STORAGE__BACKEND=s3`
   in CI to exercise the cloud path (per ADR 017 serverless-readiness).

## 6. References

- [ADR 017 — Oneiric as the shared persistence substrate for Bodai](https://github.com/lesleslie/mahavishnu/blob/main/docs/adr/017-oneiric-shared-persistence-substrate.md)

<!-- ADR 013 lives in the mahavishnu repo and its filename changes with
     mahavishnu's own renames. GitHub does not redirect renamed files in
     blob/ URLs, so a direct file link 404s whenever the sibling repo
     renames the ADR. The directory link is rename-proof: it resolves
     before and after a sibling rename. -->

- [ADR 013 — Mahavishnu adapter-tool boundary](https://github.com/lesleslie/mahavishnu/tree/main/docs/adr)
- [ADR 0002 — Oneiric adapter contract](adr/0002-oneiric-adapter-contract.md)
- [Oneiric Adapter Contract spec](specs/2026-10-11-adapter-contract-design.md)
- [Oneiric Memory Architecture](architecture/MEMORY_ARCHITECTURE.md)
- [Migration guide for ACB-to-Oneiric migration](MIGRATION_GUIDE.md)
