import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID

import pytest

from oneiric.adapters.vector.pgvector import PgvectorAdapter, PgvectorSettings
from oneiric.adapters.vector.vector_types import VectorDocument
from oneiric.core.lifecycle import LifecycleError
from oneiric.core.substrate_settings import SubstrateSettings


class FakeConnection:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple[object, ...]]] = []
        self.fetch_calls: list[tuple[str, tuple[object, ...]]] = []
        self.fetchrow_calls: list[tuple[str, tuple[object, ...]]] = []
        self.fetchval_calls: list[tuple[str, tuple[object, ...]]] = []
        self.ann_indexes: list[dict[str, object]] = []
        self.transaction_entries = 0
        self.event_log: list[tuple[str, str]] = []

    async def execute(self, sql: str, *params: object) -> None:
        self.executed.append((sql, params))
        self.event_log.append(("execute", sql))

    async def fetch(self, sql: str, *params: object) -> list[dict[str, object]]:
        self.fetch_calls.append((sql, params))
        self.event_log.append(("fetch", sql))
        if "pg_index" in sql:
            return list(self.ann_indexes)
        return [
            {
                "id": "doc-1",
                "metadata": {"k": "v"},
                "embedding": [0.1, 0.2],
                "distance": 0.25,
            },
        ]

    async def fetchrow(self, sql: str, *params: object) -> dict[str, object] | None:
        self.fetchrow_calls.append((sql, params))
        return {"id": params[0]}

    async def fetchval(self, sql: str, *params: object) -> object:
        self.fetchval_calls.append((sql, params))
        self.event_log.append(("fetchval", sql))
        return 12

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[None]:
        self.transaction_entries += 1
        self.event_log.append(("tx", "begin"))
        try:
            yield
        finally:
            self.event_log.append(("tx", "commit"))


class FakePool:
    def __init__(self, conn: FakeConnection) -> None:
        self._conn = conn

    async def acquire(self) -> FakeConnection:
        return self._conn

    async def release(self, conn: FakeConnection) -> None:
        assert conn is self._conn

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_pgvector_helpers_and_connection_kwargs() -> None:
    settings = PgvectorSettings(
        host="db",
        port=5432,
        user="user",
        password="secret",  # betterleaks:allow -- synthetic test input
        database="app",
        db_schema="data",
        ssl=True,
        statement_timeout_ms=2500,
        collection_prefix="vec_",
    )
    adapter = PgvectorAdapter(settings)

    assert adapter._distance_operator() == "<=>"
    assert adapter._index_operator("euclidean") == "vector_l2_ops"
    assert adapter._index_operator("dot_product") == "vector_ip_ops"
    assert adapter._index_operator("cosine") == "vector_cosine_ops"

    assert adapter._normalize_collection_name("items") == "vec_items"
    assert adapter._normalize_collection_name("9items") == "vec_9items"

    empty_settings = settings.model_copy(update={"collection_prefix": ""})
    empty_adapter = PgvectorAdapter(empty_settings)
    with pytest.raises(LifecycleError, match="pgvector-invalid-collection-name"):
        empty_adapter._normalize_collection_name("")

    assert adapter._sanitize_identifier("data") == "data"
    assert adapter._sanitize_identifier("9data").startswith("v_")
    with pytest.raises(LifecycleError, match="pgvector-invalid-identifier"):
        adapter._sanitize_identifier("")

    kwargs = adapter._connection_kwargs()
    assert kwargs["host"] == "db"
    assert kwargs["min_size"] == 1
    assert kwargs["ssl"] is True
    assert kwargs["command_timeout"] == 2.5

    pooled = PgvectorAdapter(PgvectorSettings(min_connections=3, max_connections=5))
    assert pooled._connection_kwargs()["min_size"] == 3
    assert pooled._connection_kwargs()["max_size"] == 5


@pytest.mark.asyncio
async def test_pgvector_search_and_write_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = FakeConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=False,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)

    results = await adapter.search(
        "items",
        [0.1, 0.2],
        limit=3,
        filter_expr={"kind": "demo"},
        include_vectors=True,
    )
    assert results[0].id == "doc-1"
    assert results[0].vector == [0.1, 0.2]
    assert "metadata @> $2::jsonb" in conn.fetch_calls[0][0]
    assert json.loads(conn.fetch_calls[0][1][1]) == {"kind": "demo"}

    monkeypatch.setattr(
        "oneiric.adapters.vector.pgvector.uuid4",
        lambda: UUID("00000000-0000-0000-0000-000000000123"),
    )
    inserted = await adapter.insert(
        "items",
        [VectorDocument(id=None, vector=[0.2], metadata={"a": 1})],
    )
    assert inserted == ["00000000-0000-0000-0000-000000000123"]

    count = await adapter.count("items", filter_expr={"kind": "demo"})
    assert count == 12


# ---------------------------------------------------------------------------
# Tests — coverage gaps
# ---------------------------------------------------------------------------


@pytest.fixture()
def pool_adapter() -> tuple[PgvectorAdapter, FakeConnection]:
    conn = FakeConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=False,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    return adapter, conn


@pytest.mark.asyncio
async def test_init_with_ensure_extension() -> None:
    """init() calls _ensure_extension when ensure_extension=True (lines 88-91)."""
    conn = FakeConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=True,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    await adapter.init()
    executed_sql = [sql for sql, _ in conn.executed]
    assert any("CREATE EXTENSION" in sql for sql in executed_sql)


@pytest.mark.asyncio
async def test_health_returns_true(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """health() executes SELECT 1 and returns True (lines 94-97)."""
    adapter, conn = pool_adapter
    result = await adapter.health()
    assert result is True
    assert any("SELECT 1" in sql for sql, _ in conn.executed)


@pytest.mark.asyncio
async def test_health_soft_fails_on_connect_or_auth_error() -> None:
    """health() returns False for any connection or auth failure."""

    class BrokenConnection(FakeConnection):
        async def execute(self, sql: str, *params: object) -> None:
            raise PermissionError("auth failed")

    conn = BrokenConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(database="app", ensure_extension=False)

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    assert await adapter.health() is False


@pytest.mark.asyncio
async def test_cleanup_closes_pool(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """cleanup() closes the pool and nils _pool (lines 103-107)."""
    adapter, _conn = pool_adapter
    await adapter.init()
    await adapter.cleanup()
    assert adapter._pool is None


@pytest.mark.asyncio
async def test_search_no_filter(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """search() uses $2 as limit param when no filter_expr (line 132)."""
    adapter, conn = pool_adapter
    await adapter.search("items", [0.1, 0.2], limit=5)
    sql, _params = conn.fetch_calls[-1]
    assert "$2" in sql
    assert "metadata @> $2::jsonb" not in sql


@pytest.mark.asyncio
async def test_upsert_uses_on_conflict_update(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """upsert() calls _write_documents with upsert=True (line 162, 406)."""
    adapter, conn = pool_adapter
    inserted = await adapter.upsert(
        "items",
        [VectorDocument(id="u1", vector=[0.5], metadata={})],
    )
    assert "u1" in inserted
    sql = conn.fetchrow_calls[-1][0]
    assert "ON CONFLICT (id) DO UPDATE SET" in sql


@pytest.mark.asyncio
async def test_delete_with_ids(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """delete() executes DELETE WHERE id = ANY (lines 170-178)."""
    adapter, conn = pool_adapter
    result = await adapter.delete("items", ["id1", "id2"])
    assert result is True
    assert any("DELETE FROM" in sql for sql, _ in conn.executed)


@pytest.mark.asyncio
async def test_get_with_ids(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """get() fetches rows by id list (lines 187-196)."""
    adapter, conn = pool_adapter
    docs = await adapter.get("items", ["doc-1"])
    assert len(docs) == 1
    assert docs[0].id == "doc-1"
    assert any("WHERE id = ANY" in sql for sql, _ in conn.fetch_calls)


@pytest.mark.asyncio
async def test_count_no_filter(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """count() uses COUNT(*) without WHERE when filter_expr is None (lines 216-217)."""
    adapter, conn = pool_adapter
    result = await adapter.count("items")
    assert result == 12
    sql, _ = conn.fetchval_calls[-1]
    assert "WHERE" not in sql


@pytest.mark.asyncio
async def test_create_collection(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """create_collection() issues CREATE TABLE and CREATE INDEX (lines 229-258)."""
    adapter, conn = pool_adapter
    ok = await adapter.create_collection(
        "things", dimension=128, distance_metric="cosine"
    )
    assert ok is True
    all_sql = [sql for sql, _ in conn.executed]
    assert any("CREATE TABLE" in sql for sql in all_sql)
    assert any("CREATE INDEX" in sql for sql in all_sql)


@pytest.mark.asyncio
async def test_create_collection_index_uses_plain_equals_for_lists(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """create_collection() emits ``WITH (lists = N)`` (not ``:=``) for Postgres 17+.

    Regression guard: Postgres 17+ rejects the ``:=`` named-parameter syntax
    inside index ``WITH()`` clauses. We must use plain ``=`` so the index
    builds on Postgres 17+ (and remains valid on earlier releases).
    """
    adapter, conn = pool_adapter
    await adapter.create_collection("things", dimension=128, distance_metric="cosine")
    index_sql = next(sql for sql, _ in conn.executed if "CREATE INDEX" in sql)
    assert "WITH (lists = 100)" in index_sql
    assert ":=" not in index_sql


@pytest.mark.asyncio
async def test_delete_collection(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """delete_collection() issues DROP TABLE (lines 261-269)."""
    adapter, conn = pool_adapter
    ok = await adapter.delete_collection("things")
    assert ok is True
    assert any("DROP TABLE" in sql for sql, _ in conn.executed)


@pytest.mark.asyncio
async def test_list_collections() -> None:
    """list_collections() queries information_schema.tables (lines 272-282)."""

    class TableNameConnection(FakeConnection):
        async def fetch(self, sql: str, *params: object) -> list[dict[str, object]]:
            self.fetch_calls.append((sql, params))
            return [{"table_name": "vec_items"}]

    conn = TableNameConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=False,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    result = await adapter.list_collections()
    assert result == ["vec_items"]
    sql, _ = conn.fetch_calls[-1]
    assert "information_schema.tables" in sql


@pytest.mark.asyncio
async def test_create_client_default_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    """_create_client uses asyncpg.create_pool and pgvector.asyncpg.register_vector when no factory (lines 293-315)."""
    import sys
    import types

    created_pools: list[dict] = []

    async def fake_create_pool(*, init, **kwargs: object) -> FakePool:
        conn = FakeConnection()
        pool = FakePool(conn)
        await init(conn)
        created_pools.append(kwargs)
        return pool

    fake_asyncpg = types.ModuleType("asyncpg")
    fake_asyncpg.create_pool = fake_create_pool
    monkeypatch.setitem(sys.modules, "asyncpg", fake_asyncpg)

    register_calls: list[object] = []

    async def fake_register_vector(conn: object) -> None:
        register_calls.append(conn)

    fake_pgvector_asyncpg = types.ModuleType("pgvector.asyncpg")
    fake_pgvector_asyncpg.register_vector = fake_register_vector
    fake_pgvector = types.ModuleType("pgvector")
    monkeypatch.setitem(sys.modules, "pgvector", fake_pgvector)
    monkeypatch.setitem(sys.modules, "pgvector.asyncpg", fake_pgvector_asyncpg)

    settings = PgvectorSettings(database="testdb", ensure_extension=False)
    adapter = PgvectorAdapter(settings)
    await adapter.init()
    assert len(created_pools) == 1
    assert len(register_calls) == 1


def test_connection_kwargs_dsn() -> None:
    """_connection_kwargs returns {dsn: ...} when dsn is set (line 332)."""
    settings = PgvectorSettings(
        dsn="postgresql://user:pass@host/db"  # betterleaks:allow -- synthetic test input
    )
    adapter = PgvectorAdapter(settings)
    kwargs = adapter._connection_kwargs()
    assert (
        kwargs
        == {
            "dsn": "postgresql://user:pass@host/db"  # betterleaks:allow -- synthetic test input
        }
    )


def test_distance_operator_euclidean() -> None:
    """_distance_operator returns '<->' for euclidean (line 352)."""
    settings = PgvectorSettings(default_distance_metric="euclidean")
    adapter = PgvectorAdapter(settings)
    assert adapter._distance_operator() == "<->"


def test_distance_operator_dot_product() -> None:
    """_distance_operator returns '<#>' for dot_product (line 354)."""
    settings = PgvectorSettings(default_distance_metric="dot_product")
    adapter = PgvectorAdapter(settings)
    assert adapter._distance_operator() == "<#>"


@pytest.mark.asyncio
async def test_cleanup_no_pool_is_noop(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """cleanup() returns early when _pool is None (line 104)."""
    adapter, _conn = pool_adapter
    assert adapter._pool is None
    await adapter.cleanup()  # must not raise
    assert adapter._pool is None


@pytest.mark.asyncio
async def test_delete_empty_ids_returns_true(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """delete() returns True immediately when ids is empty (line 172)."""
    adapter, conn = pool_adapter
    result = await adapter.delete("items", [])
    assert result is True
    assert not any("DELETE" in sql for sql, _ in conn.executed)


@pytest.mark.asyncio
async def test_get_empty_ids_returns_empty(
    pool_adapter: tuple[PgvectorAdapter, FakeConnection],
) -> None:
    """get() returns [] immediately when ids is empty (line 189)."""
    adapter, _conn = pool_adapter
    result = await adapter.get("items", [])
    assert result == []


@pytest.mark.asyncio
async def test_create_collection_with_ensure_extension() -> None:
    """create_collection creates extension when ensure_extension=True (line 236)."""
    conn = FakeConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=True,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    await adapter.create_collection("things", dimension=64)
    all_sql = [sql for sql, _ in conn.executed]
    # Both the _ensure_extension call (init isn't used here) and the
    # create_collection internal extension check should emit CREATE EXTENSION
    extension_calls = [s for s in all_sql if "CREATE EXTENSION" in s]
    assert len(extension_calls) >= 1


def test_normalize_collection_digit_prefix() -> None:
    """_normalize_collection_name prepends v_ when name starts with digit after strip (line 376)."""
    settings = PgvectorSettings(collection_prefix="")
    adapter = PgvectorAdapter(settings)
    result = adapter._normalize_collection_name("9things")
    assert result.startswith("v_")
    assert "9things" in result


# ---------------------------------------------------------------------------
# Tests — JSONB metadata round-trip (regression guard for asyncpg JSONB-as-str)
# ---------------------------------------------------------------------------


class JsonbStringConnection(FakeConnection):
    """FakeConnection that returns the ``metadata`` column as a JSON-encoded str.

    This mirrors the real asyncpg default: JSONB columns are decoded as ``str``
    unless the caller has registered a JSONB codec. Regression guard for the
    ValidationError that surfaced when ``VectorSearchResult.metadata`` received
    a raw JSON string instead of a dict.
    """

    async def fetch(self, sql: str, *params: object) -> list[dict[str, object]]:
        self.fetch_calls.append((sql, params))
        return [
            {
                "id": "doc-1",
                "metadata": json.dumps({"k": "v", "nested": {"n": 1}}),
                "embedding": [0.1, 0.2],
                "distance": 0.25,
            },
        ]


class JsonbStringWithNullConnection(FakeConnection):
    async def fetch(self, sql: str, *params: object) -> list[dict[str, object]]:
        self.fetch_calls.append((sql, params))
        return [
            {
                "id": "doc-1",
                "metadata": None,
                "embedding": [0.1, 0.2],
                "distance": 0.1,
            },
        ]


@pytest.mark.asyncio
async def test_search_decodes_jsonb_string_from_asyncpg() -> None:
    """Regression: search() must json.loads() the JSONB column read by asyncpg.

    Pre-fix, this raised ``ValidationError: metadata Input should be a valid
    dictionary [type=dict_type, input_value='{"k": "v", ...}', input_type=str]``.
    """
    conn = JsonbStringConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=False,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    results = await adapter.search("items", [0.1, 0.2], limit=3)

    assert len(results) == 1
    assert results[0].id == "doc-1"
    assert results[0].metadata == {"k": "v", "nested": {"n": 1}}


@pytest.mark.asyncio
async def test_get_decodes_jsonb_string_from_asyncpg() -> None:
    """Regression: get() must json.loads() the JSONB column read by asyncpg.

    Same root cause as search(); both are exercised by akosha's warm-store path.
    """
    conn = JsonbStringConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=False,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    docs = await adapter.get("items", ["doc-1"])

    assert len(docs) == 1
    assert docs[0].id == "doc-1"
    assert docs[0].metadata == {"k": "v", "nested": {"n": 1}}


@pytest.mark.asyncio
async def test_search_with_null_jsonb_returns_empty_metadata() -> None:
    """search() with a NULL metadata column returns an empty dict, not None."""
    conn = JsonbStringWithNullConnection()
    pool = FakePool(conn)
    settings = PgvectorSettings(
        database="app",
        db_schema="public",
        collection_prefix="vec_",
        ensure_extension=False,
    )

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    adapter = PgvectorAdapter(settings, pool_factory=_pool_factory)
    results = await adapter.search("items", [0.1, 0.2], limit=1)

    assert len(results) == 1
    assert results[0].metadata == {}


def test_decode_metadata_passes_through_dict() -> None:
    """_decode_metadata passes a dict through unchanged (already-decoded codec)."""
    result = PgvectorAdapter._decode_metadata({"k": "v"})
    assert result == {"k": "v"}


def test_decode_metadata_handles_none() -> None:
    """_decode_metadata returns an empty dict for None (NULL JSONB column)."""
    assert PgvectorAdapter._decode_metadata(None) == {}


def test_decode_metadata_loads_json_string() -> None:
    """_decode_metadata json.loads() a JSON string (asyncpg default)."""
    assert PgvectorAdapter._decode_metadata('{"k": "v"}') == {"k": "v"}


# ---------------------------------------------------------------------------
# Tests — HNSW / halfvec / ANN index reconciliation
# ---------------------------------------------------------------------------


class RecordingLogger:
    """Capture structured logger events without depending on structlog config."""

    def __init__(self) -> None:
        self.warnings: list[tuple[str, dict[str, object]]] = []
        self.infos: list[tuple[str, dict[str, object]]] = []

    def warning(self, event: str, **kwargs: object) -> None:
        self.warnings.append((event, kwargs))

    def info(self, event: str, **kwargs: object) -> None:
        self.infos.append((event, kwargs))

    def debug(self, event: str, **kwargs: object) -> None:
        return None


def _adapter_with_conn(
    settings: PgvectorSettings,
) -> tuple[PgvectorAdapter, FakeConnection]:
    conn = FakeConnection()
    pool = FakePool(conn)

    async def _pool_factory(**_kwargs: object) -> FakePool:
        return pool

    return PgvectorAdapter(settings, pool_factory=_pool_factory), conn


def test_pgvector_metadata_advertises_hnsw_and_halfvec() -> None:
    """Capability-gated resolution can select pgvector for hnsw / halfvec."""
    assert {"hnsw", "halfvec"} <= set(PgvectorAdapter.metadata.capabilities)


def test_settings_from_substrate_reads_warm_hnsw_knobs() -> None:
    """The substrate's warm__hnsw_* knobs resolve into PgvectorSettings."""
    substrate = SubstrateSettings(
        warm__hnsw_m=24,
        warm__hnsw_ef_construction=300,
        warm__hnsw_ef_search=96,
        warm__distance_metric="l2",
    )

    settings = PgvectorSettings.from_substrate(
        substrate, index_type="hnsw", vector_type="halfvec"
    )

    assert settings.index_type == "hnsw"
    assert settings.vector_type == "halfvec"
    assert settings.hnsw_m == 24
    assert settings.hnsw_ef_construction == 300
    assert settings.hnsw_ef_search == 96
    assert settings.default_distance_metric == "euclidean"
    # IVFFlat stays the default when the caller does not opt into HNSW.
    assert PgvectorSettings.from_substrate(substrate).index_type == "ivfflat"
    assert (
        PgvectorSettings.from_substrate(
            SubstrateSettings(warm__distance_metric="ip")
        ).default_distance_metric
        == "dot_product"
    )


def test_ann_index_name_derives_from_method_and_parameters() -> None:
    """Index names change with method, storage type and build parameters."""
    ivf = PgvectorAdapter(PgvectorSettings(ensure_extension=False))
    hnsw = PgvectorAdapter(PgvectorSettings(ensure_extension=False, index_type="hnsw"))
    hnsw_m = PgvectorAdapter(
        PgvectorSettings(ensure_extension=False, index_type="hnsw", hnsw_m=32)
    )
    hnsw_halfvec = PgvectorAdapter(
        PgvectorSettings(
            ensure_extension=False, index_type="hnsw", vector_type="halfvec"
        )
    )

    names = {
        ivf._ann_index_name(
            "vec_items", "ivfflat", "vector_cosine_ops", {"lists": 100}
        ),
        hnsw._ann_index_name(
            "vec_items", "hnsw", "vector_cosine_ops", {"m": 16, "ef_construction": 200}
        ),
        hnsw_m._ann_index_name(
            "vec_items", "hnsw", "vector_cosine_ops", {"m": 32, "ef_construction": 200}
        ),
        hnsw_halfvec._ann_index_name(
            "vec_items", "hnsw", "halfvec_cosine_ops", {"m": 16, "ef_construction": 200}
        ),
    }
    assert len(names) == 4

    long_a = ivf._ann_index_name(
        "x" * 100, "ivfflat", "vector_cosine_ops", {"lists": 100}
    )
    long_b = ivf._ann_index_name(
        "y" * 100, "ivfflat", "vector_cosine_ops", {"lists": 100}
    )
    assert len(long_a) <= 63
    assert len(long_b) <= 63
    assert long_a != long_b


@pytest.mark.asyncio
async def test_create_collection_hnsw_index_uses_configured_params() -> None:
    """HNSW index DDL uses the configured m / ef_construction."""
    adapter, conn = _adapter_with_conn(
        PgvectorSettings(
            ensure_extension=False,
            index_type="hnsw",
            hnsw_m=24,
            hnsw_ef_construction=300,
        )
    )

    await adapter.create_collection("things", dimension=1024, distance_metric="cosine")

    sqls = [sql for sql, _ in conn.executed]
    assert any(
        "USING hnsw (embedding vector_cosine_ops)" in sql
        and "WITH (m = 24, ef_construction = 300)" in sql
        for sql in sqls
    )
    assert not any("ivfflat" in sql for sql in sqls)


@pytest.mark.asyncio
async def test_create_collection_default_keeps_ivfflat_vector_storage() -> None:
    """Default settings remain vector + IVFFlat for legacy compatibility."""
    adapter, conn = _adapter_with_conn(PgvectorSettings(ensure_extension=False))

    await adapter.create_collection("things", dimension=128)

    table_sql = next(sql for sql, _ in conn.executed if "CREATE TABLE" in sql)
    index_sql = next(sql for sql, _ in conn.executed if "CREATE INDEX" in sql)
    assert "embedding vector(128)" in table_sql
    assert "USING ivfflat (embedding vector_cosine_ops)" in index_sql
    assert "WITH (lists = 100)" in index_sql


@pytest.mark.asyncio
async def test_halfvec_storage_index_and_query_casts() -> None:
    """halfvec settings switch column type, opclass and bind casts together."""
    adapter, conn = _adapter_with_conn(
        PgvectorSettings(
            ensure_extension=False,
            index_type="hnsw",
            vector_type="halfvec",
            default_distance_metric="euclidean",
        )
    )

    await adapter.create_collection(
        "things", dimension=1024, distance_metric="euclidean"
    )
    table_sql = next(sql for sql, _ in conn.executed if "CREATE TABLE" in sql)
    index_sql = next(sql for sql, _ in conn.executed if "CREATE INDEX" in sql)
    assert "embedding halfvec(1024)" in table_sql
    assert "USING hnsw (embedding halfvec_l2_ops)" in index_sql

    await adapter.upsert(
        "things", [VectorDocument(id="d1", vector=[0.1, 0.2], metadata={})]
    )
    assert "$2::halfvec" in conn.fetchrow_calls[-1][0]

    await adapter.search("things", [0.1, 0.2], limit=1)
    assert "$1::halfvec" in conn.fetch_calls[-1][0]


@pytest.mark.asyncio
async def test_hnsw_search_applies_configured_ef_search_in_transaction() -> None:
    """hnsw.ef_search is set transaction-locally on the query connection."""
    adapter, conn = _adapter_with_conn(
        PgvectorSettings(ensure_extension=False, index_type="hnsw", hnsw_ef_search=96)
    )

    await adapter.search("items", [0.1, 0.2], limit=3)

    assert conn.fetchval_calls == [
        ("SELECT set_config('hnsw.ef_search', $1, true)", ("96",))
    ]
    assert conn.transaction_entries == 1
    assert conn.event_log[0] == ("tx", "begin")
    assert conn.event_log[1][0] == "fetchval"
    assert conn.event_log[2][0] == "fetch"
    assert conn.event_log[3] == ("tx", "commit")


@pytest.mark.asyncio
async def test_ivfflat_search_does_not_apply_hnsw_ef_search() -> None:
    """Legacy IVFFlat search runs without an HNSW transaction."""
    adapter, conn = _adapter_with_conn(PgvectorSettings(ensure_extension=False))

    await adapter.search("items", [0.1, 0.2], limit=3)

    assert conn.fetchval_calls == []
    assert conn.transaction_entries == 0


@pytest.mark.asyncio
async def test_existing_matching_legacy_index_is_kept() -> None:
    """A legacy {table}_embedding_idx with matching definition is not duplicated."""
    adapter, conn = _adapter_with_conn(PgvectorSettings(ensure_extension=False))
    conn.ann_indexes = [
        {
            "index_name": "vec_things_embedding_idx",
            "method": "ivfflat",
            "opclass": "vector_cosine_ops",
            "options": ["lists=100"],
        }
    ]

    await adapter.create_collection("things", dimension=2, distance_metric="cosine")

    sqls = [sql for sql, _ in conn.executed]
    assert not any("USING ivfflat" in sql or "USING hnsw" in sql for sql in sqls)
    assert not any("DROP INDEX" in sql for sql in sqls)
    # The metadata GIN index is still ensured for filters.
    assert any("USING GIN (metadata)" in sql for sql in sqls)


@pytest.mark.asyncio
async def test_mismatched_existing_index_is_reported_and_rebuilt() -> None:
    """A same-name index with stale build params is detected and replaced."""
    adapter, conn = _adapter_with_conn(
        PgvectorSettings(
            ensure_extension=False,
            index_type="hnsw",
            hnsw_m=16,
            hnsw_ef_construction=200,
        )
    )
    logger = RecordingLogger()
    adapter._logger = logger
    desired_name = adapter._ann_index_name(
        adapter._normalize_collection_name("things"),
        "hnsw",
        "vector_cosine_ops",
        {"m": 16, "ef_construction": 200},
    )
    conn.ann_indexes = [
        {
            "index_name": desired_name,
            "method": "hnsw",
            "opclass": "vector_cosine_ops",
            "options": ["m=16", "ef_construction=64"],
        }
    ]

    await adapter.create_collection("things", dimension=2, distance_metric="cosine")

    assert [event for event, _ in logger.warnings] == [
        "pgvector-index-parameter-mismatch"
    ]
    fields = logger.warnings[0][1]
    assert fields["existing_options"] == {"m": 16, "ef_construction": 64}
    assert fields["requested_options"] == {"m": 16, "ef_construction": 200}

    sqls = [sql for sql, _ in conn.executed]
    drop_index = next(i for i, sql in enumerate(sqls) if "DROP INDEX" in sql)
    create_index = next(i for i, sql in enumerate(sqls) if "CREATE INDEX" in sql)
    assert drop_index < create_index
    assert desired_name in sqls[create_index]
    assert "ef_construction = 200" in sqls[create_index]


@pytest.mark.asyncio
async def test_switching_method_replaces_other_ann_index() -> None:
    """Switching from IVFFlat to HNSW drops the old ANN index instead of adding one."""
    adapter, conn = _adapter_with_conn(
        PgvectorSettings(ensure_extension=False, index_type="hnsw")
    )
    logger = RecordingLogger()
    adapter._logger = logger
    conn.ann_indexes = [
        {
            "index_name": "vec_things_embedding_idx",
            "method": "ivfflat",
            "opclass": "vector_cosine_ops",
            "options": ["lists=100"],
        }
    ]

    await adapter.create_collection("things", dimension=2, distance_metric="cosine")

    assert [event for event, _ in logger.warnings] == ["pgvector-index-method-mismatch"]
    sqls = [sql for sql, _ in conn.executed]
    assert any(
        "DROP INDEX IF EXISTS" in sql and "vec_things_embedding_idx" in sql
        for sql in sqls
    )
    ann_creates = [sql for sql in sqls if "USING hnsw" in sql or "USING ivfflat" in sql]
    assert len(ann_creates) == 1
    assert any("USING GIN (metadata)" in sql for sql in sqls)


def test_decode_vector_converts_halfvec_like_objects() -> None:
    """_decode_vector converts array-like halfvec values to plain floats."""

    class HalfVectorLike:
        def tolist(self) -> list[float]:
            return [0.5, 0.25]

    class VectorLike:
        def to_list(self) -> list[float]:
            return [0.75, 0.25]

    assert PgvectorAdapter._decode_vector(HalfVectorLike()) == [0.5, 0.25]
    assert PgvectorAdapter._decode_vector(VectorLike()) == [0.75, 0.25]
    assert PgvectorAdapter._decode_vector(None) == []


@pytest.mark.asyncio
async def test_search_per_query_ef_search_overrides_settings() -> None:
    """A per-query ef_search overrides settings for that transaction only."""
    adapter, conn = _adapter_with_conn(
        PgvectorSettings(ensure_extension=False, index_type="hnsw", hnsw_ef_search=96)
    )

    await adapter.search("items", [0.1, 0.2], limit=3, ef_search=80)

    assert conn.fetchval_calls == [
        ("SELECT set_config('hnsw.ef_search', $1, true)", ("80",))
    ]
    assert conn.transaction_entries == 1
    assert conn.event_log[0] == ("tx", "begin")
    assert conn.event_log[1][0] == "fetchval"
    assert conn.event_log[2][0] == "fetch"
    assert conn.event_log[3] == ("tx", "commit")


@pytest.mark.asyncio
async def test_ivfflat_search_ignores_per_query_ef_search() -> None:
    """ef_search only applies to HNSW; IVFFlat runs without a transaction."""
    adapter, conn = _adapter_with_conn(PgvectorSettings(ensure_extension=False))

    await adapter.search("items", [0.1, 0.2], limit=3, ef_search=80)

    assert conn.fetchval_calls == []
    assert conn.transaction_entries == 0


@pytest.mark.asyncio
async def test_create_collection_adds_timestamps_and_metadata_gin_index() -> None:
    """New collections carry created_at/updated_at and a metadata GIN index."""
    adapter, conn = _adapter_with_conn(
        PgvectorSettings(ensure_extension=False, collection_prefix="vec_")
    )

    await adapter.create_collection("things", dimension=8, distance_metric="cosine")

    sqls = [sql for sql, _ in conn.executed]
    table_sql = next(sql for sql in sqls if "CREATE TABLE" in sql)
    assert "created_at TIMESTAMPTZ DEFAULT NOW()" in table_sql
    assert "updated_at TIMESTAMPTZ DEFAULT NOW()" in table_sql
    assert any(
        "CREATE INDEX IF NOT EXISTS vec_things_metadata_idx" in sql
        and "USING GIN (metadata)" in sql
        for sql in sqls
    )


@pytest.mark.asyncio
async def test_upsert_refreshes_updated_at_and_insert_does_not() -> None:
    """Upsert refreshes updated_at; plain insert leaves the column alone."""
    adapter, conn = _adapter_with_conn(PgvectorSettings(ensure_extension=False))

    await adapter.upsert("items", [VectorDocument(id="u1", vector=[0.5], metadata={})])
    assert "updated_at = NOW()" in conn.fetchrow_calls[-1][0]

    await adapter.insert("items", [VectorDocument(id="i1", vector=[0.5], metadata={})])
    assert "updated_at" not in conn.fetchrow_calls[-1][0]


@pytest.mark.asyncio
async def test_insert_accepts_mapping_documents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mappings are accepted (fork parity); embedding is an accepted alias."""
    adapter, conn = _adapter_with_conn(PgvectorSettings(ensure_extension=False))
    monkeypatch.setattr(
        "oneiric.adapters.vector.pgvector.uuid4",
        lambda: UUID("00000000-0000-0000-0000-000000000456"),
    )

    inserted = await adapter.insert(
        "items",
        [
            {"id": "d1", "vector": [0.1, 0.2], "metadata": {"a": 1}},
            {"embedding": [0.3], "metadata": None},
        ],
    )

    assert inserted == ["d1", "00000000-0000-0000-0000-000000000456"]
    first_args = conn.fetchrow_calls[0][1]
    assert first_args[0] == "d1"
    assert first_args[1] == [0.1, 0.2]
    assert json.loads(first_args[2]) == {"a": 1}
    second_args = conn.fetchrow_calls[1][1]
    assert second_args[0] == "00000000-0000-0000-0000-000000000456"
    assert second_args[1] == [0.3]
    assert json.loads(second_args[2]) == {}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, {}),
        ("", {}),
        ("not json", {}),
        ("[1, 2]", {}),
        ('{"k": "v"}', {"k": "v"}),
        ({"k": "v"}, {"k": "v"}),
    ],
)
def test_decode_metadata_hardened(raw: object, expected: dict[str, object]) -> None:
    """Malformed and non-object JSONB values degrade to an empty dict."""
    assert PgvectorAdapter._decode_metadata(raw) == expected


def test_metadata_index_name_truncates_with_digest() -> None:
    """Long table names keep a bounded, stable metadata index name."""
    adapter = PgvectorAdapter(PgvectorSettings(ensure_extension=False))
    long_name = "v" * 80

    first = adapter._metadata_index_name(long_name)
    assert len(first) <= 63
    assert "metadata" in first
    assert first == adapter._metadata_index_name(long_name)
    assert first != adapter._metadata_index_name("v" * 79)
