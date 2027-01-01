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
4. labelled or HTTP-phrased status text (``error code: 401``,
   ``HTTP 503``, ``401 Unauthorized``),
5. permanent/transient message keywords,
6. unrecognized errors default to PERMANENT.

Labelled status text outranks keywords so ``"HTTP 500 ...: validation
failed"`` is a transient server error; only unlabelled incidental numbers
are distrusted.

**Unknown errors are permanent by design (fail-closed).** Only a failure
recognised as transient consumes a tier's retry budget, so an unclassified
failure advances to the next provider at once instead of multiplying
latency. This matches the fleet classifier's PERMANENT default. A provider
that wants an unclassified error retried can surface it as a transport
exception, with a status attribute, or with a transient keyword; a known
401/400 still classifies permanent.

The taxonomy mirrors the upstream typed model-error categories (rate limit,
unavailable, server error, connection error, empty response) without taking
a dependency on pydantic-ai. ``oneiric.core.resiliency.run_with_retry`` is
not reused here: its retry predicate retries every ``Exception`` and cannot
skip a non-retryable provider error after classification, and its
``_tune_backoff`` only adjusts base/max/jitter parameters rather than
computing a per-attempt delay. The half-to-base jitter below matches the
upstream jittered-backoff policy without importing tenacity/aiobreaker into
the LLM adapter.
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

#: Largest exponent evaluated before clamping: 2**5 = 32 > _MAX_RETRY_DELAY,
#: so capping the exponent first avoids float overflow on huge attempts.
_MAX_BACKOFF_EXPONENT = 5

#: Maximum characters scanned per exception message.
_MAX_TEXT_SCAN = 4096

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

#: Message keywords that mark a failure as not worth retrying. Matched as
#: whole words (or whole underscore-joined tokens) so a broad stem cannot
#: hit unrelated text; phrases are preferred over single broad words.
_PERMANENT_KEYWORDS = (
    "unauthorized",
    "unauthenticated",
    "not authorized",
    "authentication failed",
    "authentication error",
    "authentication required",
    "authorization failed",
    "authorization error",
    "auth failed",
    "invalid authentication",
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
    "validation failed",
    "validation error",
    "malformed request",
    "malformed json",
    "malformed input",
    "malformed response",
)

#: Message keywords that mark a failure as transient.
_TRANSIENT_KEYWORDS = (
    "rate limit",
    "rate_limit",
    "ratelimit",
    "too many requests",
    "throttle",
    "throttled",
    "throttling",
    "timeout",
    "timed out",
    "temporary",
    "temporarily",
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


def _keyword_pattern(keywords: tuple[str, ...]) -> re.Pattern[str]:
    """Compile keywords into a whole-token, case-insensitive pattern."""
    parts = "|".join(re.escape(k) for k in sorted(keywords, key=len, reverse=True))
    return re.compile(rf"(?<![a-z0-9])(?:{parts})(?![a-z0-9])", re.IGNORECASE)


_PERMANENT_KEYWORD_PATTERN = _keyword_pattern(_PERMANENT_KEYWORDS)
_TRANSIENT_KEYWORD_PATTERN = _keyword_pattern(_TRANSIENT_KEYWORDS)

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


def _coerce_status(raw: object) -> int | None:
    """Return a valid HTTP status int, rejecting bools and out-of-range values."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and 100 <= raw <= 599:
        return raw
    return None


def _status_code_from(error: BaseException) -> int | None:
    """Extract an HTTP status code from an exception attribute, if any."""
    status = _coerce_status(getattr(error, "status_code", None))
    if status is not None:
        return status
    response = getattr(error, "response", None)
    return _coerce_status(getattr(response, "status_code", None))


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


def _collect_texts(chain: list[BaseException]) -> list[str]:
    """Return the non-empty, truncated message texts of an exception chain."""
    texts: list[str] = []
    for exc in chain:
        text = str(exc)
        if text:
            texts.append(text[:_MAX_TEXT_SCAN])
    return texts


def _kind_from_status_attributes(
    chain: list[BaseException],
) -> ProviderErrorKind | None:
    """Classify the first HTTP status carried by an exception attribute."""
    for exc in chain:
        status = _status_code_from(exc)
        if status is None:
            continue
        kind = _kind_for_status(status)
        if kind is not None:
            return kind
    return None


def _is_transport_error(chain: list[BaseException]) -> bool:
    """True when any exception in the chain is a builtin transport error."""
    return any(isinstance(exc, (TimeoutError, ConnectionError)) for exc in chain)


def _kind_from_error_names(chain: list[BaseException]) -> ProviderErrorKind | None:
    """Classify by any exception class name in the chain, transient first."""
    names = {cls.__name__ for exc in chain for cls in type(exc).__mro__}
    if names & _TRANSIENT_ERROR_NAMES:
        return ProviderErrorKind.TRANSIENT
    if names & _PERMANENT_ERROR_NAMES:
        return ProviderErrorKind.PERMANENT
    return None


def _kind_from_text_statuses(
    texts: list[str],
) -> ProviderErrorKind | None:
    """Classify the first labelled or HTTP-phrased status found in the texts."""
    for text in texts:
        status = _status_code_from_text(text)
        if status is None:
            continue
        kind = _kind_for_status(status)
        if kind is not None:
            return kind
    return None


def _kind_from_keywords(lowered: str) -> ProviderErrorKind:
    """Classify by message keywords; an unrecognised message is permanent."""
    if _PERMANENT_KEYWORD_PATTERN.search(lowered):
        return ProviderErrorKind.PERMANENT
    if _TRANSIENT_KEYWORD_PATTERN.search(lowered):
        return ProviderErrorKind.TRANSIENT
    return ProviderErrorKind.PERMANENT


def classify_provider_error(error: BaseException) -> ProviderErrorKind:
    """Classify a provider failure as transient or permanent.

    Follows the narrow-to-broad precedence documented in the module
    docstring: status attributes, builtin transport types, class names,
    labelled/HTTP-phrased status text, then keywords. Unknown errors are
    permanent (fail-closed).
    """
    chain = _exception_chain(error)
    texts = _collect_texts(chain)

    kind = _kind_from_status_attributes(chain)
    if kind is not None:
        return kind

    if _is_transport_error(chain):
        return ProviderErrorKind.TRANSIENT

    kind = _kind_from_error_names(chain)
    if kind is not None:
        return kind

    kind = _kind_from_text_statuses(texts)
    if kind is not None:
        return kind

    return _kind_from_keywords(" ".join(texts).lower())


def retry_delay(attempt: int) -> float:
    """Seconds to wait before retry *attempt* (0-based), with jitter.

    Exponential base of ``2 ** attempt`` seconds, capped at
    ``_MAX_RETRY_DELAY`` and shortened by up to half at random so concurrent
    chains on one host do not retry in lockstep. The exponent is bounded
    before evaluation so a large attempt cannot overflow the float.
    """
    exponent = min(max(attempt, 0), _MAX_BACKOFF_EXPONENT)
    base = min(float(2**exponent), _MAX_RETRY_DELAY)
    return random.uniform(base / 2, base)
