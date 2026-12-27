from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, Self
from uuid import UUID, uuid4

from pydantic import Field, SecretStr

from oneiric.adapters.metadata import AdapterMetadata
from oneiric.core.lifecycle import LifecycleError
from oneiric.core.logging import get_logger
from oneiric.core.observability import observed_span
from oneiric.core.resolution import CandidateSource

from .vector_types import (
    VectorBase,
    VectorBaseSettings,
    VectorDocument,
    VectorSearchResult,
)

if TYPE_CHECKING:
    from oneiric.core.substrate_settings import SubstrateSettings

SAFE_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_IDENTIFIER_LENGTH = 63

# pgvector's built-in index defaults, used when an existing index's reloptions
# omit a key (reloptions only stores explicitly-set storage parameters).
_INDEX_DEFAULT_OPTIONS: dict[str, int] = {
    "m": 16,
    "ef_construction": 64,
    "lists": 100,
}

_DISTANCE_METRIC_ALIASES = {"l2": "euclidean", "ip": "dot_product"}


class _ExistingAnnIndex(NamedTuple):
    name: str
    method: str
    opclass: str | None
    options: dict[str, int]


class PgvectorSettings(VectorBaseSettings):
    dsn: str | None = Field(
        default=None,
        description="Optional DSN string to override discrete connection fields.",
    )
    host: str = "localhost"
    port: int = 5432
    user: str = "postgres"
    password: SecretStr | None = None
    database: str = "postgres"
    db_schema: str = "public"
    collection_prefix: str = "vectors_"
    statement_timeout_ms: int | None = Field(default=None, ge=1)
    min_connections: int = Field(
        default=1,
        ge=1,
        description="Minimum number of connections kept in the asyncpg pool.",
    )
    ssl: bool = False
    ensure_extension: bool = True
    ivfflat_lists: int = Field(
        default=100,
        ge=1,
        description="Number of IVF lists to use when creating indexes.",
    )
    index_type: Literal["ivfflat", "hnsw"] = Field(
        default="ivfflat",
        description=(
            "ANN index method. ``ivfflat`` remains the default so existing "
            "collections are unaffected; set ``hnsw`` to opt in."
        ),
    )
    vector_type: Literal["vector", "halfvec"] = Field(
        default="vector",
        description=(
            "pgvector storage type for the embedding column. ``halfvec`` "
            "stores float16 vectors (up to 16,000 dimensions) and indexes "
            "with the ``halfvec_*_ops`` operator classes."
        ),
    )
    hnsw_m: int = Field(
        default=16,
        ge=2,
        le=64,
        description="HNSW ``m`` — max bi-directional links per node.",
    )
    hnsw_ef_construction: int = Field(
        default=200,
        ge=16,
        le=1024,
        description="HNSW ``ef_construction`` — candidate list size during index build.",
    )
    hnsw_ef_search: int = Field(
        default=64,
        ge=1,
        le=1024,
        description="HNSW ``ef_search`` — candidate list size applied to every query.",
    )
    caller_namespace: str = Field(
        default="public",
        description=(
            "Namespace identifier for the calling service (e.g., 'sb', 'akosha'). "
            "Owns its own data and must hold cross_namespace_grant to read another "
            "service's namespace. Matches REQ-OSUB-B-004."
        ),
    )
    cross_namespace_grant: bool = Field(
        default=False,
        description=(
            "Admin opt-in that allows this adapter to read collections owned by a "
            "different caller_namespace. Default is False (default-deny)."
        ),
    )

    @classmethod
    def from_substrate(cls, substrate: SubstrateSettings, **overrides: Any) -> Self:
        """Resolve the substrate's ``warm__*`` knobs into pgvector settings.

        Reads the three ``warm__hnsw_*`` knobs — otherwise declared on
        ``SubstrateSettings`` and consumed nowhere — plus the warm distance
        metric. ``index_type`` keeps its ``ivfflat`` default unless the
        caller overrides it (e.g. ``index_type="hnsw"``).
        """
        metric = substrate.warm__distance_metric
        params: dict[str, Any] = {
            "hnsw_m": substrate.warm__hnsw_m,
            "hnsw_ef_construction": substrate.warm__hnsw_ef_construction,
            "hnsw_ef_search": substrate.warm__hnsw_ef_search,
            "default_distance_metric": _DISTANCE_METRIC_ALIASES.get(metric, metric),
        }
        params.update(overrides)
        return cls(**params)


class PgvectorAdapter(VectorBase[PgvectorSettings]):
    metadata = AdapterMetadata(
        category="vector",
        provider="pgvector",
        factory="oneiric.adapters.vector.pgvector: PgvectorAdapter",
        capabilities=[
            "vector_search",
            "batch_operations",
            "metadata_filtering",
            "collections",
            "sql",
            "hnsw",
            "halfvec",
        ],
        stack_level=30,
        priority=450,
        source=CandidateSource.LOCAL_PKG,
        owner="Data Platform",
        requires_secrets=True,
        settings_model=PgvectorSettings,
    )

    def __init__(
        self,
        settings: PgvectorSettings,
        *,
        pool_factory: Callable[..., Awaitable[Any]] | None = None,
        register_vector: Callable[[Any], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(settings)
        self._settings = settings
        self._pool_factory = pool_factory
        self._register_vector = register_vector
        self._pool: Any | None = None
        self._logger = get_logger("adapter.vector.pgvector").bind(
            domain="adapter",
            key="vector",
            provider="pgvector",
        )

    async def init(self) -> None:
        await self._ensure_client()
        if self._settings.ensure_extension:
            await self._ensure_extension()
        self._logger.info("pgvector-adapter-init")

    async def health(self) -> bool:
        try:
            async with self._connection() as conn:
                await conn.execute("SELECT 1;")
            return True
        # Health probes soft-fail to False on any connect/auth error.
        except Exception as exc:  # pragma: no cover - defensive
            self._logger.warning("pgvector-health-failed", error=str(exc))
            return False

    async def cleanup(self) -> None:
        if not self._pool:
            return
        await self._pool.close()
        self._pool = None
        self._logger.info("pgvector-cleanup-complete")

    async def search(
        self,
        collection: str,
        query_vector: list[float],
        limit: int = 10,
        filter_expr: dict[str, Any] | None = None,
        include_vectors: bool = False,
        ef_search: int | None = None,
        *,
        namespace: str | None = None,
        **_: Any,
    ) -> list[VectorSearchResult]:
        target_namespace = self.assert_caller_namespace_allowed(namespace)
        table = self._qualified_collection_for_namespace(collection, target_namespace)
        operator = self._distance_operator()
        vector_type = self._settings.vector_type
        params: list[Any] = []
        sql_parts = [
            (
                f"SELECT id, metadata, {'embedding' if include_vectors else 'NULL'} AS embedding, "
                f"embedding {operator} $1::{vector_type} AS distance"
            ),
            f"FROM {table}",
        ]
        params.append(query_vector)
        if filter_expr:
            sql_parts.append("WHERE metadata @> $2::jsonb")
            params.append(json.dumps(filter_expr))
            limit_param = "$3"
        else:
            limit_param = "$2"
        params.append(limit)
        sql_parts.append(f"ORDER BY distance ASC LIMIT {limit_param}")

        query = "\n".join(sql_parts)
        async with self._connection() as conn:
            if self._settings.index_type == "hnsw":
                async with conn.transaction():
                    await self._apply_hnsw_ef_search(conn, ef_search)
                    records = await conn.fetch(query, *params)
            else:
                records = await conn.fetch(query, *params)
        return [
            VectorSearchResult(
                id=record["id"],
                score=float(record["distance"]),
                metadata=self._decode_metadata(record["metadata"]),
                vector=(
                    self._decode_vector(record["embedding"])
                    if include_vectors
                    else None
                ),
            )
            for record in records
        ]

    async def insert(
        self,
        collection: str,
        documents: Sequence[VectorDocument | dict[str, Any]],
        **_: Any,
    ) -> list[str]:
        return await self._write_documents(collection, documents, upsert=False)

    async def upsert(
        self,
        collection: str,
        documents: Sequence[VectorDocument | dict[str, Any]],
        **_: Any,
    ) -> list[str]:
        return await self._write_documents(collection, documents, upsert=True)

    async def delete(
        self,
        collection: str,
        ids: list[str | int | UUID],
        **_: Any,
    ) -> bool:
        table = self._qualified_collection(collection)
        if not ids:
            return True
        async with self._connection() as conn:
            # Safe: table from sanitized identifier, ids uses parameterized query.
            await conn.execute(  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                f"DELETE FROM {table} WHERE id = ANY($1::text[])", ids
            )
        return True

    async def get(
        self,
        collection: str,
        ids: list[str],
        include_vectors: bool = False,
        **_: Any,
    ) -> list[VectorDocument]:
        table = self._qualified_collection(collection)
        if not ids:
            return []
        fields = "id, metadata" + (", embedding" if include_vectors else "")
        async with self._connection() as conn:
            records = await conn.fetch(
                f"SELECT {fields} FROM {table} WHERE id = ANY($1::text[])",
                ids,
            )
        return [
            VectorDocument(
                id=record["id"],
                metadata=self._decode_metadata(record["metadata"]),
                vector=(
                    self._decode_vector(record["embedding"]) if include_vectors else []
                ),
            )
            for record in records
        ]

    async def count(
        self,
        collection: str,
        filter_expr: dict[str, Any] | None = None,
        **_: Any,
    ) -> int:
        table = self._qualified_collection(collection)
        if filter_expr:
            sql = f"SELECT COUNT(*) FROM {table} WHERE metadata @> $1::jsonb"
            params: Sequence[Any] = (json.dumps(filter_expr),)
        else:
            sql = f"SELECT COUNT(*) FROM {table}"
            params = ()
        async with self._connection() as conn:
            value = await conn.fetchval(sql, *params)
        return int(value or 0)

    async def create_collection(
        self,
        name: str,
        dimension: int,
        distance_metric: str = "cosine",
        **_: Any,
    ) -> bool:
        table_name = self._normalize_collection_name(name)
        schema = self._sanitize_identifier(self._settings.db_schema)
        qualified = f"{self._quote_ident(schema)}.{self._quote_ident(table_name)}"
        operator_class = self._index_operator(distance_metric)
        async with self._connection() as conn:
            if self._settings.ensure_extension:
                # Safe: static SQL command, no user input.
                await conn.execute(
                    "CREATE EXTENSION IF NOT EXISTS vector"
                )  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
            # Safe: qualified/dimension from sanitized identifiers/function params, CREATE TABLE doesn't support parameterized identifiers.
            await conn.execute(  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                self._create_table_sql(qualified, dimension)
            )
            await self._ensure_ann_index(
                conn, schema, table_name, qualified, operator_class
            )
            await self._ensure_metadata_index(conn, table_name, qualified)
        return True

    def _create_table_sql(self, qualified: str, dimension: int) -> str:
        vector_type = self._settings.vector_type
        return f"""
            CREATE TABLE IF NOT EXISTS {qualified} (
                id TEXT PRIMARY KEY,
                embedding {vector_type}({dimension}),
                metadata JSONB DEFAULT '{{}}'::jsonb,
                created_at TIMESTAMPTZ DEFAULT NOW(),
                updated_at TIMESTAMPTZ DEFAULT NOW()
            )
            """

    async def _ensure_ann_index(
        self,
        conn: Any,
        schema: str,
        table_name: str,
        qualified: str,
        operator_class: str,
    ) -> None:
        method = self._settings.index_type
        params = self._index_build_params()
        desired_name = self._ann_index_name(table_name, method, operator_class, params)
        existing = await self._fetch_ann_indexes(conn, schema, table_name)
        matching = [
            index
            for index in existing
            if self._index_matches(index, method, operator_class, params)
        ]
        keep = self._select_matching_index(matching, desired_name)
        for index in existing:
            if keep is not None and index.name == keep.name:
                continue
            self._log_replaced_index(
                index,
                method=method,
                operator_class=operator_class,
                params=params,
                desired_name=desired_name,
            )
            # Safe: schema/index name are quoted identifiers from sanitized
            # input or pg_catalog metadata; DROP INDEX takes no parameters.
            await conn.execute(  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                f"DROP INDEX IF EXISTS {self._quote_ident(schema)}."
                f"{self._quote_ident(index.name.replace('"', '""'))}"
            )
        if keep is not None:
            if keep.name != desired_name:
                self._logger.info(
                    "pgvector-index-existing",
                    index=keep.name,
                    requested_index=desired_name,
                    method=method,
                )
            return
        # Safe: index/table identifiers are sanitized; CREATE INDEX does not
        # support parameterized identifiers.
        await conn.execute(  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
            self._create_index_sql(desired_name, qualified, operator_class)
        )

    def _metadata_index_name(self, table_name: str) -> str:
        suffix = "_metadata_idx"
        if len(table_name) + len(suffix) <= MAX_IDENTIFIER_LENGTH:
            return f"{table_name}{suffix}"
        digest = hashlib.sha256(table_name.encode()).hexdigest()[:8]
        short_suffix = f"_metadata_{digest}_idx"
        base = table_name[: MAX_IDENTIFIER_LENGTH - len(short_suffix)]
        return f"{base}{short_suffix}"

    async def _ensure_metadata_index(
        self, conn: Any, table_name: str, qualified: str
    ) -> None:
        index_name = self._metadata_index_name(table_name)
        # Safe: index/table identifiers are sanitized; CREATE INDEX does not
        # support parameterized identifiers.
        await conn.execute(  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
            f"CREATE INDEX IF NOT EXISTS {index_name} "
            f"ON {qualified} USING GIN (metadata)"
        )

    def _create_index_sql(
        self, index_name: str, qualified: str, operator_class: str
    ) -> str:
        method = self._settings.index_type
        if method == "hnsw":
            options = (
                f"m = {self._settings.hnsw_m}, "
                f"ef_construction = {self._settings.hnsw_ef_construction}"
            )
        else:
            options = f"lists = {self._settings.ivfflat_lists}"
        return f"""
            CREATE INDEX IF NOT EXISTS {index_name}
            ON {qualified}
            USING {method} (embedding {operator_class})
            WITH ({options})
            """

    def _index_build_params(self) -> dict[str, int]:
        if self._settings.index_type == "hnsw":
            return {
                "m": self._settings.hnsw_m,
                "ef_construction": self._settings.hnsw_ef_construction,
            }
        return {"lists": self._settings.ivfflat_lists}

    def _ann_index_name(
        self,
        table_name: str,
        method: str,
        operator_class: str,
        params: dict[str, int],
    ) -> str:
        rendered = ",".join(f"{key}={params[key]}" for key in sorted(params))
        signature = f"{table_name}|{method}:{operator_class}:{rendered}"
        digest = hashlib.sha256(signature.encode()).hexdigest()[:10]
        suffix = f"_embedding_{method}_{digest}_idx"
        max_table_chars = MAX_IDENTIFIER_LENGTH - len(suffix)
        base = (
            table_name[:max_table_chars]
            if len(table_name) > max_table_chars
            else table_name
        )
        return f"{base}{suffix}"

    async def _fetch_ann_indexes(
        self, conn: Any, schema: str, table_name: str
    ) -> list[_ExistingAnnIndex]:
        records = await conn.fetch(
            """
            SELECT
                i.relname AS index_name,
                am.amname AS method,
                opc.opcname AS opclass,
                i.reloptions AS options
            FROM pg_index x
            JOIN pg_class i ON i.oid = x.indexrelid
            JOIN pg_class t ON t.oid = x.indrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_am am ON am.oid = i.relam
            LEFT JOIN pg_opclass opc ON opc.oid = x.indclass[0]
            WHERE n.nspname = $1
              AND t.relname = $2
              AND am.amname IN ('hnsw', 'ivfflat')
            """,
            schema,
            table_name,
        )
        return [
            _ExistingAnnIndex(
                name=str(record["index_name"]),
                method=str(record["method"]),
                opclass=record["opclass"],
                options=self._parse_index_options(record["options"]),
            )
            for record in records or []
        ]

    @staticmethod
    def _parse_index_options(raw: Any) -> dict[str, int]:
        options: dict[str, int] = {}
        if not raw:
            return options
        if isinstance(raw, str):
            stripped = raw.strip("{}")
            entries: Sequence[Any] = stripped.split(",") if stripped else []
        else:
            entries = raw
        for entry in entries:
            key, separator, value = str(entry).partition("=")
            if not separator:
                continue
            try:
                options[key.strip()] = int(value.strip())
            except ValueError:
                continue
        return options

    def _index_matches(
        self,
        existing: _ExistingAnnIndex,
        method: str,
        operator_class: str,
        params: dict[str, int],
    ) -> bool:
        if existing.method != method or existing.opclass != operator_class:
            return False
        for key, expected in params.items():
            observed = existing.options.get(key, _INDEX_DEFAULT_OPTIONS.get(key))
            if observed != expected:
                return False
        return True

    @staticmethod
    def _select_matching_index(
        matching: list[_ExistingAnnIndex], desired_name: str
    ) -> _ExistingAnnIndex | None:
        for index in matching:
            if index.name == desired_name:
                return index
        return matching[0] if matching else None

    def _log_replaced_index(
        self,
        existing: _ExistingAnnIndex,
        *,
        method: str,
        operator_class: str,
        params: dict[str, int],
        desired_name: str,
    ) -> None:
        if self._index_matches(existing, method, operator_class, params):
            event = "pgvector-index-duplicate"
        elif existing.method == method:
            event = "pgvector-index-parameter-mismatch"
        else:
            event = "pgvector-index-method-mismatch"
        self._logger.warning(
            event,
            existing_index=existing.name,
            existing_method=existing.method,
            existing_opclass=existing.opclass,
            existing_options=existing.options,
            requested_index=desired_name,
            requested_method=method,
            requested_opclass=operator_class,
            requested_options=params,
        )

    async def _apply_hnsw_ef_search(
        self, conn: Any, ef_search: int | None = None
    ) -> None:
        # SET is a utility statement (no bind parameters) and hnsw.ef_search is
        # per-connection; set it transaction-locally on the query's connection.
        effective = self._settings.hnsw_ef_search if ef_search is None else ef_search
        await conn.fetchval(
            "SELECT set_config('hnsw.ef_search', $1, true)",
            str(effective),
        )

    async def delete_collection(self, name: str, **_: Any) -> bool:
        table_name = self._normalize_collection_name(name)
        schema = self._sanitize_identifier(self._settings.db_schema)
        qualified = f"{self._quote_ident(schema)}.{self._quote_ident(table_name)}"
        async with self._connection() as conn:
            # Safe: qualified from sanitized identifier, DROP TABLE doesn't support parameterized identifiers.
            await conn.execute(  # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query
                f"DROP TABLE IF EXISTS {qualified}"
            )
        return True

    async def list_collections(self, **_: Any) -> list[str]:
        prefix = self._normalize_collection_name("")
        async with self._connection() as conn:
            records = await conn.fetch(
                """
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = $1 AND table_name LIKE $2
                """,
                self._sanitize_identifier(self._settings.db_schema),
                f"{prefix}%",
            )
        return [record["table_name"] for record in records or []]

    async def _ensure_client(self) -> Any:
        if self._pool:
            return self._pool
        self._pool = await self._create_client()
        return self._pool

    async def _create_client(self) -> Any:
        factory = self._pool_factory
        if factory is None:
            try:
                import asyncpg  # ty: ignore[import-not-found]
            except ModuleNotFoundError as exc:  # pragma: no cover - optional dependency
                raise LifecycleError(
                    "asyncpg-missing: install oneiric[vector-pgvector] or oneiric[database]"
                ) from exc
            factory = asyncpg.create_pool

        register_vector = self._register_vector
        if register_vector is None:
            try:
                from pgvector.asyncpg import register_vector as _register_vector
            except ModuleNotFoundError as exc:  # pragma: no cover - optional dependency
                raise LifecycleError("pgvector-missing: pip install pgvector") from exc

            async def register_vector(conn: Any) -> None:
                await _register_vector(conn)

        async def _pool_init(conn: Any) -> None:
            await register_vector(conn)

        kwargs = self._connection_kwargs()
        return await factory(init=_pool_init, **kwargs)

    async def _ensure_extension(self) -> None:
        async with self._connection() as conn:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[Any]:
        pool = await self._ensure_client()
        conn = await pool.acquire()
        try:
            yield conn
        finally:
            await pool.release(conn)

    def _connection_kwargs(self) -> dict[str, Any]:
        if self._settings.dsn:
            return {"dsn": self._settings.dsn}
        kwargs: dict[str, Any] = {
            "host": self._settings.host,
            "port": self._settings.port,
            "user": self._settings.user,
            "database": self._settings.database,
            "min_size": self._settings.min_connections,
            "max_size": self._settings.max_connections,
        }
        if self._settings.password:
            kwargs["password"] = self._settings.password.get_secret_value()
        if self._settings.ssl:
            kwargs["ssl"] = True
        if self._settings.statement_timeout_ms:
            kwargs["command_timeout"] = self._settings.statement_timeout_ms / 1000
        return kwargs

    def _distance_operator(self) -> str:
        metric = self._settings.default_distance_metric.lower()
        if metric in {"euclidean", "l2"}:
            return "<->"
        if metric in {"dot_product", "inner_product", "ip"}:
            return "<#>"
        return "<=>"

    def _index_operator(self, distance_metric: str) -> str:
        metric = distance_metric.lower()
        prefix = "halfvec" if self._settings.vector_type == "halfvec" else "vector"
        if metric in {"euclidean", "l2"}:
            return f"{prefix}_l2_ops"
        if metric in {"dot_product", "inner_product", "ip"}:
            return f"{prefix}_ip_ops"
        return f"{prefix}_cosine_ops"

    def assert_caller_namespace_allowed(self, target_namespace: str | None) -> str:
        """Enforce REQ-OSUB-B-004 default-deny across caller namespaces.

        Args:
            target_namespace: Namespace whose data the caller wants to read. When
                ``None``, the caller's own ``caller_namespace`` is assumed (always
                allowed).

        Returns:
            The resolved target namespace string (always non-empty).

        Raises:
            PermissionError: When ``target_namespace`` differs from the adapter's
                ``caller_namespace`` AND ``cross_namespace_grant`` is ``False``.

        Notes:
            Emits OTel span ``warm.pgvector.acl.assert`` with
            ``caller_namespace``, ``target_namespace``, and ``decision`` attributes
            per ``mcp-backend-wiring-discipline.md §3``.
        """
        caller = self._settings.caller_namespace
        resolved = target_namespace or caller
        granted = resolved == caller or self._settings.cross_namespace_grant
        decision = "allow" if granted else "deny"
        with observed_span(
            "warm.pgvector.acl.assert",
            component="adapter.vector.pgvector",
            attributes={
                "caller_namespace": caller,
                "target_namespace": resolved,
                "decision": decision,
            },
            log_context={
                "caller_namespace": caller,
                "target_namespace": resolved,
                "decision": decision,
            },
        ):
            if not granted:
                self._logger.warning(
                    "pgvector-acl-denied",
                    caller_namespace=caller,
                    target_namespace=resolved,
                )
                raise PermissionError(
                    f"pgvector-acl: caller_namespace={caller!r} cannot read "
                    f"target_namespace={resolved!r} without cross_namespace_grant"
                )
            self._logger.debug(
                "pgvector-acl-allowed",
                caller_namespace=caller,
                target_namespace=resolved,
            )
        return resolved

    def _qualified_collection_for_namespace(
        self, collection: str, namespace: str
    ) -> str:
        """Resolve a fully-qualified table name for the given namespace.

        Same-namespace callers share the configured ``db_schema``; cross-namespace
        reads (admin-granted) are namespaced via the collection-name prefix so
        they cannot collide with the caller's own tables.
        """
        schema = self._sanitize_identifier(self._settings.db_schema)
        if namespace == self._settings.caller_namespace:
            name = self._normalize_collection_name(collection)
        else:
            name = self._normalize_collection_name(f"{namespace}_{collection}")
        return f"{self._quote_ident(schema)}.{self._quote_ident(name)}"

    def _qualified_collection(self, collection: str) -> str:
        schema = self._sanitize_identifier(self._settings.db_schema)
        name = self._normalize_collection_name(collection)
        return f"{self._quote_ident(schema)}.{self._quote_ident(name)}"

    def _normalize_collection_name(self, name: str) -> str:
        base = f"{self._settings.collection_prefix}{name}"
        sanitized = re.sub(r"[^A-Za-z0-9_]", "_", base)
        if not sanitized:
            raise LifecycleError("pgvector-invalid-collection-name")
        if sanitized[0].isdigit():
            sanitized = f"v_{sanitized}"
        return sanitized

    def _sanitize_identifier(self, identifier: str) -> str:
        if not (normalized := re.sub(r"[^A-Za-z0-9_]", "_", identifier)):
            pass
        if not normalized:
            raise LifecycleError("pgvector-invalid-identifier")
        if normalized[0].isdigit():
            normalized = f"v_{normalized}"
        if not SAFE_IDENTIFIER_PATTERN.fullmatch(normalized):  # pragma: no cover
            raise LifecycleError(
                f"pgvector-identifier-not-safe: {identifier}"
            )  # pragma: no cover
        return normalized

    def _quote_ident(self, identifier: str) -> str:
        return f'"{identifier}"'

    @staticmethod
    def _decode_metadata(value: Any) -> dict[str, Any]:
        """Normalize a JSONB column read from asyncpg into a dict.

        asyncpg returns JSONB columns as ``str`` by default. The test fixtures
        (and any caller that wires its own connection) may already have
        registered a JSONB codec, so we accept both shapes plus ``None`` and
        return an empty dict for missing, malformed, or non-object values.
        ``VectorSearchResult.metadata`` and ``VectorDocument.metadata`` are
        typed as ``dict`` and Pydantic rejects a raw JSON string — this helper
        is the single chokepoint.
        """
        if value is None:
            return {}
        if isinstance(value, dict):
            return value
        if isinstance(value, str):
            if not value:
                return {}
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                return {}
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _decode_vector(value: Any) -> list[float]:
        """Normalize a pgvector value (Vector/HalfVector/ndarray/list) to floats."""
        if value is None:
            return []
        if hasattr(value, "to_list"):
            value = value.to_list()
        elif hasattr(value, "tolist"):
            value = value.tolist()
        return [float(item) for item in value]

    @staticmethod
    def _coerce_document(
        document: VectorDocument | dict[str, Any],
    ) -> tuple[str, list[float], dict[str, Any]]:
        if isinstance(document, dict):
            doc_id = document.get("id") or str(uuid4())
            vector = document.get("vector", document.get("embedding"))
            metadata = document.get("metadata") or {}
            return str(doc_id), list(vector), metadata
        return (
            document.id or str(uuid4()),
            document.vector,
            document.metadata,
        )

    async def _write_documents(
        self,
        collection: str,
        documents: Sequence[VectorDocument | dict[str, Any]],
        *,
        upsert: bool,
    ) -> list[str]:
        table = self._qualified_collection(collection)
        vector_type = self._settings.vector_type
        statement = f"""
            INSERT INTO {table} (id, embedding, metadata)
            VALUES ($1, $2::{vector_type}, $3::jsonb)
            """
        if upsert:
            statement += (
                "ON CONFLICT (id) DO UPDATE SET "
                "embedding = EXCLUDED.embedding, "
                "metadata = EXCLUDED.metadata, "
                "updated_at = NOW() "
            )
        else:
            statement += "ON CONFLICT (id) DO NOTHING "
        statement += "RETURNING id"

        inserted: list[str] = []
        async with self._connection() as conn:
            for document in documents:
                doc_id, vector, metadata = self._coerce_document(document)
                record = await conn.fetchrow(
                    statement,
                    doc_id,
                    vector,
                    json.dumps(metadata),
                )
                if record and record.get("id"):
                    inserted.append(record["id"])
        return inserted


__all__ = ["PgvectorAdapter", "PgvectorSettings"]
