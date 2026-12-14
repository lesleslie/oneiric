from __future__ import annotations

import json
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import SecretStr

from oneiric.adapters.vector.pinecone import PineconeAdapter, PineconeSettings
from oneiric.adapters.vector.vector_types import VectorDocument


@pytest.mark.asyncio
async def test_pinecone_adapter_with_real_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the installed SDK's serialization and parsing without provider access."""
    pytest.importorskip("pinecone")
    urllib3 = pytest.importorskip("urllib3")
    record = {"id": "sample", "values": [0.25, 0.75], "metadata": {"kind": "test"}}
    index = {
        "name": "test-index",
        "dimension": 2,
        "metric": "cosine",
        "host": "index.example.invalid",
        "spec": {"serverless": {"cloud": "aws", "region": "us-east-1"}},
        "status": {"ready": True, "state": "Ready"},
        "deletion_protection": "disabled",
        "vector_type": "dense",
    }
    replies = {
        ("GET", "/indexes/test-index"): index,
        ("POST", "/vectors/upsert"): {"upsertedCount": 1},
        ("POST", "/query"): {
            "matches": [{**record, "score": 0.9}],
            "namespace": "test-ns",
        },
        ("GET", "/vectors/fetch"): {
            "vectors": {"sample": record},
            "namespace": "test-ns",
        },
        ("POST", "/describe_index_stats"): {
            "dimension": 2,
            "indexFullness": 0.0,
            "namespaces": {"test-ns": {"vectorCount": 1}},
            "totalVectorCount": 1,
        },
        ("POST", "/vectors/delete"): {},
    }
    requests: dict[str, dict[str, Any]] = {}

    def request(_pool: object, method: str, url: str, **kwargs: Any) -> Any:
        parsed = urlsplit(url)
        body = kwargs.get("body")
        requests[parsed.path] = json.loads(body) if body else parse_qs(parsed.query)
        return urllib3.response.HTTPResponse(
            body=json.dumps(replies[method, parsed.path]).encode(),
            status=200,
            headers={"Content-Type": "application/json"},
        )

    monkeypatch.setattr(urllib3.PoolManager, "request", request)
    adapter = PineconeAdapter(
        PineconeSettings(api_key=SecretStr("offline-test-key"), index_name="test-index")
    )
    document = VectorDocument(
        id="sample", vector=[0.25, 0.75], metadata={"kind": "test"}
    )

    await adapter.init()
    assert await adapter.upsert("test-ns", [document]) == ["sample"]
    assert requests["/vectors/upsert"] == {"namespace": "test-ns", "vectors": [record]}

    matches = await adapter.search(
        "test-ns", document.vector, limit=1, include_vectors=True
    )
    assert [
        (match.id, match.score, match.vector, match.metadata) for match in matches
    ] == [("sample", 0.9, document.vector, document.metadata)]
    assert requests["/query"]["namespace"] == "test-ns"
    assert requests["/query"]["topK"] == 1

    assert await adapter.get("test-ns", ["sample"], include_vectors=True) == [document]
    assert requests["/vectors/fetch"] == {"ids": ["sample"], "namespace": ["test-ns"]}
    without_vector = await adapter.get("test-ns", ["sample"])
    assert [doc.vector for doc in without_vector] == [[]]
    assert [doc.metadata for doc in without_vector] == [document.metadata]

    assert await adapter.health()
    assert await adapter.count("test-ns") == 1
    assert await adapter.list_collections() == ["test-ns"]
    assert await adapter.delete("test-ns", ["sample"])
    assert requests["/vectors/delete"] == {"ids": ["sample"], "namespace": "test-ns"}
    await adapter.cleanup()
    assert not await adapter.health()
