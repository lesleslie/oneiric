"""Guard: a provider's settings must reach the factory that constructs it.

Fleet Standardisation §3.2 BLOCKER 1 -- the embedding and pgvector adapters
could not be instantiated through the registry.  ``LifecycleManager`` called
every factory with no arguments, while ``PgvectorAdapter.__init__`` and
``OpenAIEmbeddingAdapter.__init__`` both require ``settings`` positionally.

These tests assert the OUTCOME -- the adapter is constructed, and the factory
received the settings built from that provider's configured settings -- not
the shape of the wiring.  Neither a live OpenAI credential nor a live
Postgres is needed: the health probe is stubbed out.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel

from oneiric.adapters.bridge import AdapterBridge
from oneiric.adapters.embedding.openai import (
    OpenAIEmbeddingAdapter,
    OpenAIEmbeddingSettings,
)
from oneiric.adapters.vector.pgvector import PgvectorAdapter, PgvectorSettings
from oneiric.core.config import LayerSettings
from oneiric.core.lifecycle import LifecycleManager
from oneiric.core.resolution import Candidate, CandidateSource, Resolver


@pytest.fixture(autouse=True)
def _stub_health_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    """No live Postgres / OpenAI: every adapter health probe reports healthy."""

    async def _healthy(self: Any) -> bool:
        return True

    for adapter in (PgvectorAdapter, OpenAIEmbeddingAdapter):
        monkeypatch.setattr(adapter, "health", _healthy)


def _bridge(provider_settings: dict[str, dict[str, Any]]) -> AdapterBridge:
    """An adapter bridge over a fresh resolver/lifecycle pair."""
    resolver = Resolver()
    lifecycle = LifecycleManager(resolver)
    settings = LayerSettings(provider_settings=provider_settings)
    return AdapterBridge(resolver, lifecycle, settings)


class TestRealAdaptersReceiveTheirSettings:
    """The two adapters named in the blocker must come up through the bridge."""

    async def test_pgvector_adapter_gets_configured_settings(self) -> None:
        """use("vector", provider="pgvector") builds PgvectorAdapter with config."""
        bridge = _bridge(
            {
                "pgvector": {
                    "host": "db.example.com",
                    "port": 6543,
                    "database": "vectors",
                    "db_schema": "custom",
                }
            }
        )
        bridge.resolver.register(PgvectorAdapter.metadata.to_candidate())

        handle = await bridge.use("vector", provider="pgvector")

        assert isinstance(handle.instance, PgvectorAdapter)
        assert isinstance(handle.settings, PgvectorSettings)
        assert handle.settings.host == "db.example.com"
        assert handle.settings.port == 6543
        assert handle.settings.database == "vectors"
        assert handle.settings.db_schema == "custom"
        # The factory received exactly the settings the handle reports.
        assert handle.instance._settings is handle.settings

    async def test_openai_embedding_adapter_gets_configured_settings(self) -> None:
        """use("embedding", provider="openai") builds the adapter with config."""
        bridge = _bridge(
            {
                "openai": {
                    "model": "text-embedding-3-large",
                    "dimensions": 1024,
                    "batch_size": 7,
                }
            }
        )
        bridge.resolver.register(OpenAIEmbeddingAdapter.metadata.to_candidate())

        handle = await bridge.use("embedding", provider="openai")

        assert isinstance(handle.instance, OpenAIEmbeddingAdapter)
        assert isinstance(handle.settings, OpenAIEmbeddingSettings)
        assert handle.settings.model == "text-embedding-3-large"
        assert handle.settings.dimensions == 1024
        assert handle.settings.batch_size == 7
        assert handle.instance._settings is handle.settings


class StubSettings(BaseModel):
    """Settings model for the stub adapter."""

    endpoint: str = "https://default.example"


class TestGenericSettingsThreading:
    """The mechanism is generic, not a special case for two adapters."""

    async def test_factory_declaring_settings_receives_them(self) -> None:
        """Any factory taking ``settings`` receives that provider's settings."""
        received: list[Any] = []

        class RecordingAdapter:
            def __init__(self, settings: StubSettings) -> None:
                received.append(settings)
                self.settings = settings

            async def health(self) -> bool:
                return True

        bridge = _bridge({"stub-provider": {"endpoint": "https://stub.example"}})
        bridge.register_settings_model("stub-provider", StubSettings)
        bridge.resolver.register(
            Candidate(
                domain="adapter",
                key="stub",
                provider="stub-provider",
                factory=RecordingAdapter,
                source=CandidateSource.MANUAL,
            )
        )

        handle = await bridge.use("stub", provider="stub-provider")

        assert isinstance(handle.instance, RecordingAdapter)
        assert len(received) == 1
        assert isinstance(received[0], StubSettings)
        assert received[0].endpoint == "https://stub.example"
        assert received[0] is handle.settings

    async def test_factory_without_settings_parameter_is_unaffected(self) -> None:
        """A zero-argument factory keeps working -- the mechanism is additive."""
        bridge = _bridge({"plain": {"endpoint": "https://plain.example"}})
        bridge.resolver.register(
            Candidate(
                domain="adapter",
                key="plain",
                provider="plain",
                factory=lambda: object(),
                source=CandidateSource.MANUAL,
            )
        )

        handle = await bridge.use("plain", provider="plain")

        assert handle.instance is not None

    async def test_settings_model_declared_in_metadata_is_honoured(self) -> None:
        """A candidate's declared settings_model builds the settings object."""
        bridge = _bridge({"declared": {"host": "declared.example", "port": 1234}})
        bridge.resolver.register(
            Candidate(
                domain="adapter",
                key="declared",
                provider="declared",
                factory=lambda settings: settings,
                metadata={
                    "settings_model": (
                        "oneiric.adapters.vector.pgvector.PgvectorSettings"
                    )
                },
                source=CandidateSource.MANUAL,
            )
        )

        handle = await bridge.use("declared", provider="declared")

        assert isinstance(handle.settings, PgvectorSettings)
        assert handle.settings.host == "declared.example"
        assert handle.settings.port == 1234

    async def test_settings_model_outside_the_allowlist_is_refused(self) -> None:
        """A declared model outside the import allowlist is not imported."""
        bridge = _bridge({"declared": {"endpoint": "https://declared.example"}})
        bridge.resolver.register(
            Candidate(
                domain="adapter",
                key="declared",
                provider="declared",
                factory=lambda settings: settings,
                metadata={"settings_model": "os.system"},
                source=CandidateSource.MANUAL,
            )
        )

        handle = await bridge.use("declared", provider="declared")

        # Refused: the raw configuration mapping is used instead of a model.
        assert handle.settings == {"endpoint": "https://declared.example"}


class TestSettingsResolutionEdges:
    """The branches that decide whether -- and how -- settings are passed."""

    async def test_positional_only_settings_parameter_is_passed_positionally(
        self,
    ) -> None:
        """A positional-only ``settings`` parameter is bound positionally."""
        received: list[Any] = []

        def positional_only(settings: StubSettings, /) -> StubSettings:
            received.append(settings)
            return settings

        bridge = _bridge({"positional": {"endpoint": "https://positional.example"}})
        bridge.register_settings_model("positional", StubSettings)
        bridge.resolver.register(
            Candidate(
                domain="adapter",
                key="positional",
                provider="positional",
                factory=positional_only,
                source=CandidateSource.MANUAL,
            )
        )

        await bridge.use("positional", provider="positional")

        assert len(received) == 1
        assert received[0].endpoint == "https://positional.example"

    async def test_factory_whose_signature_cannot_be_read_is_called_bare(self) -> None:
        """A factory with an unreadable signature is constructed with no args."""

        class Uninspectable:
            __signature__ = "not-a-signature"

            def __init__(self) -> None:
                self.built = True

        bridge = _bridge({"uninspectable": {"endpoint": "https://bare.example"}})
        bridge.resolver.register(
            Candidate(
                domain="adapter",
                key="uninspectable",
                provider="uninspectable",
                factory=Uninspectable,
                source=CandidateSource.MANUAL,
            )
        )

        handle = await bridge.use("uninspectable", provider="uninspectable")

        assert isinstance(handle.instance, Uninspectable)
        assert handle.instance.built is True

    async def test_no_settings_resolver_leaves_the_factory_bare(self) -> None:
        """Without a resolver for the domain, the factory gets no arguments."""
        received: list[Any] = []

        class RecordingAdapter:
            def __init__(self, settings: StubSettings | None = None) -> None:
                received.append(settings)

            async def health(self) -> bool:
                return True

        resolver = Resolver()
        lifecycle = LifecycleManager(resolver)
        resolver.register(
            Candidate(
                domain="adapter",
                key="orphan",
                provider="orphan",
                factory=RecordingAdapter,
                source=CandidateSource.MANUAL,
            )
        )

        await lifecycle.activate("adapter", "orphan", provider="orphan")

        assert received == [None]

    async def test_resolver_returning_none_leaves_the_factory_bare(self) -> None:
        """A resolver with no settings to give leaves the factory bare."""
        received: list[Any] = []

        class RecordingAdapter:
            def __init__(self, settings: StubSettings | None = None) -> None:
                received.append(settings)

            async def health(self) -> bool:
                return True

        bridge = _bridge({"empty": {"endpoint": "https://empty.example"}})
        bridge.resolver.register(
            Candidate(
                domain="adapter",
                key="empty",
                provider="empty",
                factory=RecordingAdapter,
                source=CandidateSource.MANUAL,
            )
        )
        bridge.lifecycle.register_settings_resolver("adapter", lambda candidate: None)

        await bridge.use("empty", provider="empty")

        assert received == [None]
