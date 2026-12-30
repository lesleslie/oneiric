"""The hot store's record key column is ``record_id``.

The ``conversations`` table's key holds conversation ids, event keys and OTel
trace/span ids alike, so the column is named for what it is rather than for
one of its users. Historical databases still carry the key in a column named
``conversation_id``; ``initialize`` renames it in place without dropping a
row.

# req: REQ-PYAI-020
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from oneiric.adapters.vector.duckdb_hot_store import DuckdbHotStore

pytestmark = pytest.mark.asyncio

_DIM = 8


@dataclass
class _Record:
    system_id: str
    content: str
    embedding: list[float]
    timestamp: datetime
    metadata: dict[str, Any]
    record_id: str | None = None
    conversation_id: str | None = None


def _record(
    *, record_id: str | None = None, conversation_id: str | None = None
) -> _Record:
    return _Record(
        system_id="mahavishnu",
        content="span content",
        embedding=[1.0] + [0.0] * (_DIM - 1),
        timestamp=datetime.now(UTC),
        metadata={"trace": "t-1"},
        record_id=record_id,
        conversation_id=conversation_id,
    )


def _columns(store: DuckdbHotStore) -> set[str]:
    rows = store.conn.execute(
        "SELECT * FROM pragma_table_info('conversations')"
    ).fetchall()
    return {str(row[1]) for row in rows}


async def test_fresh_table_uses_record_id_column(tmp_path: Path) -> None:
    store = DuckdbHotStore(database_path=tmp_path / "r.duckdb", embedding_dim=_DIM)
    await store.initialize()
    assert "record_id" in _columns(store)
    assert "conversation_id" not in _columns(store)


async def test_insert_and_search_round_trip_record_id(tmp_path: Path) -> None:
    store = DuckdbHotStore(database_path=tmp_path / "r.duckdb", embedding_dim=_DIM)
    await store.initialize()
    await store.insert(_record(record_id="trace-1"))
    rows = await store.search_similar(
        query_embedding=[1.0] + [0.0] * (_DIM - 1), limit=5, threshold=0.0
    )
    assert [row["record_id"] for row in rows] == ["trace-1"]
    assert "conversation_id" not in rows[0]


async def test_insert_accepts_legacy_conversation_id_attribute(tmp_path: Path) -> None:
    store = DuckdbHotStore(database_path=tmp_path / "r.duckdb", embedding_dim=_DIM)
    await store.initialize()
    await store.insert(_record(conversation_id="conv-legacy"))
    rows = await store.search_similar(
        query_embedding=[1.0] + [0.0] * (_DIM - 1), limit=5, threshold=0.0
    )
    assert [row["record_id"] for row in rows] == ["conv-legacy"]


async def test_initialize_migrates_legacy_column_without_losing_rows(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy.duckdb"
    raw = duckdb.connect(str(db_path))
    raw.execute(
        """
        CREATE TABLE conversations (
            system_id VARCHAR,
            conversation_id VARCHAR PRIMARY KEY,
            content TEXT,
            embedding FLOAT[8],
            timestamp TIMESTAMP,
            metadata JSON,
            content_hash VARCHAR,
            uploaded_at TIMESTAMP
        )
        """
    )
    raw.execute("CREATE INDEX system_id_index ON conversations (system_id)")
    raw.execute(
        "INSERT INTO conversations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            "mahavishnu",
            "trace-legacy",
            "old content",
            [1.0] + [0.0] * (_DIM - 1),
            datetime.now(UTC).replace(tzinfo=None),
            {"legacy": True},
            "hash",
            datetime.now(UTC).replace(tzinfo=None),
        ],
    )
    raw.close()

    store = DuckdbHotStore(database_path=db_path, embedding_dim=_DIM)
    await store.initialize()

    assert "record_id" in _columns(store)
    assert "conversation_id" not in _columns(store)
    rows = await store.search_similar(
        query_embedding=[1.0] + [0.0] * (_DIM - 1), limit=5, threshold=0.0
    )
    assert [row["record_id"] for row in rows] == ["trace-legacy"]
    assert rows[0]["content"] == "old content"
