"""Provider chain composed from Pydantic AI fallback and Oneiric's breaker."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from oneiric.adapters.llm.fallback import CircuitBreaker

from .catalogue import Surface
from .resolver import resolve_provider

if TYPE_CHECKING:
    from pydantic_ai.capabilities import ModelFallback

    from .catalogue import Catalogue, ProviderSpec

logger = logging.getLogger(__name__)

# The fallback order for the Anthropic ingress. It deliberately omits
# minimax-openai: that upstream is chat-completions-only and cannot serve the
# Anthropic ingress's responses-shaped requests.
_CHAIN: tuple[tuple[str, str, Surface], ...] = (
    ("minimax-anthropic", "DeepSeek-Flash", Surface.ANTHROPIC),
    ("minimax-anthropic", "MiniMax-M3.1-Flash", Surface.ANTHROPIC),
    ("openai", "gpt-6-luna", Surface.OPENAI),
)


def _build_model(spec: ProviderSpec, model_id: str) -> Any:
    """Instantiate the Pydantic AI model matching the provider's wire format."""
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.models.openai import OpenAIResponsesModel
    from pydantic_ai.providers.anthropic import AnthropicProvider
    from pydantic_ai.providers.openai import OpenAIProvider

    if spec.wire_format is Surface.ANTHROPIC:
        provider = AnthropicProvider(api_key=spec.api_key, base_url=spec.base_url)
        return AnthropicModel(model_id, provider=provider)
    provider = OpenAIProvider(api_key=spec.api_key, base_url=spec.base_url)
    return OpenAIResponsesModel(model_id, provider=provider)


def provider_chain(catalogue: Catalogue) -> ModelFallback:
    """Build the provider fallback capability with a shared breaker per provider."""
    from contextlib import asynccontextmanager

    from pydantic_ai.capabilities import ModelFallback
    from pydantic_ai.exceptions import ModelUnavailableError
    from pydantic_ai.models.wrapper import WrapperModel

    class CircuitBreakerModel(WrapperModel):
        """Skip a provider whose breaker is open and record request outcomes."""

        def __init__(
            self,
            wrapped: Any,
            breaker: CircuitBreaker,
            routing_label: str,
        ) -> None:
            super().__init__(wrapped)
            self._breaker = breaker
            self.routing_label = routing_label

        @property
        def breaker(self) -> CircuitBreaker:
            return self._breaker

        def _ensure_closed(self) -> None:
            if self._breaker.is_open:
                raise ModelUnavailableError(
                    self.model_name,
                    f"circuit breaker open for {self.routing_label}",
                )

        async def request(
            self, messages: Any, model_settings: Any, model_request_parameters: Any
        ) -> Any:
            self._ensure_closed()
            try:
                response = await self.wrapped.request(
                    messages, model_settings, model_request_parameters
                )
            except Exception:
                self._breaker.record_failure()
                raise
            self._breaker.record_success()
            return response

        @asynccontextmanager
        async def request_stream(
            self,
            messages: Any,
            model_settings: Any,
            model_request_parameters: Any,
            run_context: Any = None,
        ) -> Any:
            self._ensure_closed()
            try:
                async with self.wrapped.request_stream(
                    messages,
                    model_settings,
                    model_request_parameters,
                    run_context,
                ) as response_stream:
                    yield response_stream
            except Exception:
                self._breaker.record_failure()
                raise
            else:
                self._breaker.record_success()

    models: list[CircuitBreakerModel] = []
    breakers: dict[str, CircuitBreaker] = {}
    for provider_name, model_id, surface in _CHAIN:
        if provider_name not in catalogue.fallback_chain:
            continue
        try:
            spec = resolve_provider(model_id, surface, catalogue)
        except LookupError as exc:
            logger.warning(
                "Skipping provider chain entry %s:%s: %s",
                provider_name,
                model_id,
                exc,
            )
            continue
        if spec.name != provider_name:
            continue
        breaker = breakers.setdefault(spec.name, CircuitBreaker())
        wrapped = _build_model(spec, model_id)
        models.append(
            CircuitBreakerModel(wrapped, breaker, f"{provider_name}:{model_id}")
        )
    if not models:
        raise LookupError("no configured provider chain entries are available")
    return ModelFallback(*models)
