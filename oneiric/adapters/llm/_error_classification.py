"""Error classification and backoff for the LLM fallback chain.

A provider failure is classified before the chain retries it. Only errors
that waiting may fix are retried (HTTP 408, 429, and 5xx, transport timeouts
and connection faults, rate-limit/overloaded responses); 4xx client errors
such as 401 unauthorized or 400 invalid-request move on to the next provider
immediately instead of burning the tier's retry budget.

Classification precedence is deliberately narrow-to-broad so incidental
numbers in a message cannot masquerade as an HTTP status:

1. status attributes on the exception chain (``status_code``, response),
2. builtin transport exception types (``TimeoutError``, ``ConnectionError``),
3. SDK/transport exception class names,
4. permanent/transient message keywords,
5. labelled or HTTP-phrased status text (``error code: 401``,
   ``HTTP 503``, ``401 Unauthorized``),
6. unrecognized errors default to PERMANENT.

**Unknown errors are permanent by design (fail-closed).** Only a failure
recognised as transient consumes a tier's retry budget, so an unclassified
failure advances to the next provider at once instead of multiplying
latency. This matches the fleet classifier's PERMANENT default. A provider
that wants an unclassified error retried can surface it as a transport
exception, with a status attribute, or with a transient keyword; a known
401/400 still classifies permanent.

The taxonomy mirrors the upstream typed model-error categories (rate limit,
unavailable, server error, connection error, empty response) without taking
a dependency on pydantic-ai.
"""

from __future__ import annotations

import random
import re
from enum import StrEnum

__all__ = [
    "ProviderErrorKind",
    "classify_provider_error",
    "retry_delay",
]


class ProviderErrorKind(StrEnum):
    """Whether retrying the same provider may succeed."""

    TRANSIENT = "transient"
    PERMANENT = "permanent"


#: HTTP statuses worth retrying: request timeout, too many requests, and
#: anything in the 5xx server-error range.
_TRANSIENT_STATUS_CODES = frozenset({408, 429})

#: Upper bound for a single retry delay, in seconds.
_MAX_RETRY_DELAY = 30.0

#: Exception class names (walked through the MRO) that signal a transient
#: provider failure. Covers the OpenAI SDK, httpx, and pydantic-ai's own
#: error names so a chain-wrapped cause still classifies.
_TRANSIENT_ERROR_NAMES = frozenset(
    {
        "APIConnectionError",
        "APITimeoutError",
        "ConnectError",
        "ConnectTimeout",
        "InternalServerError",
        "ModelConnectionError",
        "ModelEmptyResponseError",
        "ModelRateLimitError",
        "ModelServerError",
        "ModelUnavailableError",
        "NetworkError",
        "OverloadedError",
        "PoolTimeout",
        "RateLimitError",
        "ReadError",
        "ReadTimeout",
        "RemoteProtocolError",
        "ServiceUnavailableError",
        "WriteError",
        "WriteTimeout",
    }
)

#: Exception class names that signal a permanent provider failure.
_PERMANENT_ERROR_NAMES = frozenset(
    {
        "AuthenticationError",
        "BadRequestError",
        "ContentFilterError",
        "NotFoundError",
        "PermissionDeniedError",
        "UnprocessableEntityError",
    }
)

#: Message keywords that mark a failure as not worth retrying. Checked
#: before the transient keywords so "invalid api key: ..." is permanent.
_PERMANENT_KEYWORDS = (
    "unauthorized",
    "unauthenticated",
    "authentication",
    "authorization",
    "auth failed",
    "invalid api key",
    "invalid_api_key",
    "incorrect api key",
    "missing api key",
    "invalid credential",
    "forbidden",
    "permission denied",
    "access denied",
    "invalid request",
    "invalid_request",
    "bad request",
    "invalid model",
    "model not found",
    "unsupported model",
    "unsupported_model",
    "content filter",
    "content_filter",
    "context length",
    "context_length",
    "maximum context",
    "invalid parameter",
    "invalid value",
    "malformed",
    "validation",
)

#: Message keywords that mark a failure as transient.
_TRANSIENT_KEYWORDS = (
    "rate limit",
    "rate_limit",
    "ratelimit",
    "too many requests",
    "throttl",
    "timeout",
    "timed out",
    "temporar",
    "transient",
    "overloaded",
    "unavailable",
    "try again",
    "connection",
    "network",
    "socket",
    "broken pipe",
    "reset by peer",
    "empty content",
    "empty response",
    "service busy",
    "server error",
    "internal error",
    "bad gateway",
    "gateway timeout",
    "retryable",
)

_LABELED_STATUS_PATTERN = re.compile(
    r"\b(?:status(?:\s*code)?|error\s*code|http(?:\s*status)?)\s*[:=]?\s*([45]\d{2})\b",
    re.IGNORECASE,
)
_HTTP_REASON_STATUS_PATTERN = re.compile(
    r"\b([45]\d{2})\s+(?:"
    r"bad request|unauthorized|forbidden|not found|method not allowed|"
    r"request timeout|conflict|too many requests|internal server error|"
    r"not implemented|bad gateway|service unavailable|gateway timeout"
    r")\b",
    re.IGNORECASE,
)


def _exception_chain(error: BaseException) -> list[BaseException]:
    """Return the error and its cause/context chain, cycle-safe."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _status_code_from(error: BaseException) -> int | None:
    """Extract an HTTP status code from an exception attribute, if any."""
    raw: object = getattr(error, "status_code", None)
    if raw is None:
        response = getattr(error, "response", None)
        raw = getattr(response, "status_code", None)
    if isinstance(raw, int) and 100 <= raw <= 599:
        return raw
    return None


def _status_code_from_text(text: str) -> int | None:
    """Extract a status only when the text labels or phrases it as HTTP."""
    for pattern in (_LABELED_STATUS_PATTERN, _HTTP_REASON_STATUS_PATTERN):
        match = pattern.search(text)
        if match is not None:
            return int(match.group(1))
    return None


def _kind_for_status(status: int) -> ProviderErrorKind | None:
    """Map an HTTP status code to a retry kind, if it is a 4xx or 5xx."""
    if status in _TRANSIENT_STATUS_CODES or 500 <= status < 600:
        return ProviderErrorKind.TRANSIENT
    if 400 <= status < 500:
        return ProviderErrorKind.PERMANENT
    return None


def classify_provider_error(error: BaseException) -> ProviderErrorKind:
    """Classify a provider failure as transient or permanent.

    Follows the narrow-to-broad precedence documented in the module
    docstring: status attributes, builtin transport types, class names,
    keywords, then labelled/HTTP-phrased status text. Unknown errors are
    permanent (fail-closed).
    """
    chain = _exception_chain(error)
    texts = [str(exc) for exc in chain if str(exc)]

    for exc in chain:
        status = _status_code_from(exc)
        if status is not None:
            kind = _kind_for_status(status)
            if kind is not None:
                return kind

    if any(isinstance(exc, (TimeoutError, ConnectionError)) for exc in chain):
        return ProviderErrorKind.TRANSIENT

    names = {cls.__name__ for exc in chain for cls in type(exc).__mro__}
    if names & _TRANSIENT_ERROR_NAMES:
        return ProviderErrorKind.TRANSIENT
    if names & _PERMANENT_ERROR_NAMES:
        return ProviderErrorKind.PERMANENT

    lowered = " ".join(texts).lower()
    if any(keyword in lowered for keyword in _PERMANENT_KEYWORDS):
        return ProviderErrorKind.PERMANENT
    if any(keyword in lowered for keyword in _TRANSIENT_KEYWORDS):
        return ProviderErrorKind.TRANSIENT

    for text in texts:
        status = _status_code_from_text(text)
        if status is not None:
            kind = _kind_for_status(status)
            if kind is not None:
                return kind

    return ProviderErrorKind.PERMANENT


def retry_delay(attempt: int) -> float:
    """Seconds to wait before retry *attempt* (0-based), with jitter.

    Exponential base of ``2 ** attempt`` seconds, capped at
    ``_MAX_RETRY_DELAY`` and shortened by up to half at random so concurrent
    chains on one host do not retry in lockstep.
    """
    base = min(float(2**attempt), _MAX_RETRY_DELAY)
    return random.uniform(base / 2, base)
