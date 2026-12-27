"""Replay the captured LLM routing corpus against the native gateway.

The corpus stores one exchange per JSON file (request, request headers,
response status/headers/body, and raw SSE text). The comparison is
byte-and-semantics equality on the response after normalising fields that
legitimately differ between runs (request/message ids and timestamps).
Content block order, tool ids, stop reasons and usage stay exact.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx2 as httpx

from .auth import resolve_gateway_token

__all__ = [
    "ReplayResult",
    "compare_responses",
    "load_exchanges",
    "main",
    "normalize_response",
    "replay_corpus",
]

_REQUEST_TIMEOUT = httpx.Timeout(connect=30.0, read=None, write=None, pool=None)
_CREDENTIAL_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "x-api-key",
        "api-key",
        "cookie",
        "set-cookie",
    }
)
_CREDENTIAL_SUBSTRINGS = (
    "authorization",
    "api-key",
    "apikey",
    "token",
    "secret",
    "password",
    "credential",
)
_IGNORED_KEYS = frozenset({"request_id", "timestamp", "created", "created_at"})
_IGNORED_ID_PATHS = frozenset({(), ("message",)})
_REDACTED = "<redacted>"


@dataclass(frozen=True)
class ReplayResult:
    """Result of replaying one captured exchange."""

    name: str
    differences: list[str]

    @property
    def ok(self) -> bool:
        return not self.differences


def normalize_response(value: Any, path: tuple[str, ...] = ()) -> Any:
    """Strip volatile ids/timestamps while preserving semantic fields."""
    if isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            if key in _IGNORED_KEYS:
                continue
            if key == "id" and path in _IGNORED_ID_PATHS:
                continue
            normalized[key] = normalize_response(item, path + (key,))
        return normalized
    if isinstance(value, list):
        return [
            normalize_response(item, path + (str(index),))
            for index, item in enumerate(value)
        ]
    return value


def _parse_sse(text: str) -> list[tuple[str | None, Any]]:
    """Parse an SSE stream into event-name/payload pairs."""
    events: list[tuple[str | None, Any]] = []
    normalized = text.replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        if not block.strip():
            continue
        event_name: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].lstrip())
        if event_name is None and not data_lines:
            continue
        raw = "\n".join(data_lines)
        if raw == "[DONE]":
            payload: Any = "[DONE]"
        else:
            try:
                payload = normalize_response(json.loads(raw))
            except ValueError:
                payload = raw
        events.append((event_name, payload))
    return events


def _content_type(headers: dict[str, str]) -> str:
    return headers.get("content-type", "").split(";", 1)[0].strip().lower()


def _response_headers(response: dict[str, Any]) -> dict[str, str]:
    raw = response.get("headers")
    if not isinstance(raw, dict):
        return {}
    return {str(name).lower(): str(value) for name, value in raw.items()}


def _compare_bodies(
    expected_sse: str,
    expected_body: str,
    actual_text: str,
    *,
    streaming: bool,
) -> list[str]:
    if streaming:
        if _parse_sse(expected_sse) != _parse_sse(actual_text):
            return ["response SSE semantics differ"]
        return []

    if expected_body == actual_text:
        return []
    try:
        expected_json = normalize_response(json.loads(expected_body))
        actual_json = normalize_response(json.loads(actual_text))
    except ValueError:
        return ["response body differs"]
    if expected_json != actual_json:
        return ["response body semantics differ"]
    return []


def compare_responses(
    expected: dict[str, Any],
    actual_status: int,
    actual_headers: dict[str, str],
    actual_text: str,
) -> list[str]:
    """Compare one captured response with a replayed gateway response."""
    differences: list[str] = []
    expected_status = expected.get("status_code")
    if expected_status is not None and actual_status != expected_status:
        differences.append(
            f"status_code: expected {expected_status}, got {actual_status}"
        )

    expected_headers = _response_headers(expected)
    actual_headers_lower = {
        str(name).lower(): str(value) for name, value in actual_headers.items()
    }
    expected_type = _content_type(expected_headers)
    actual_type = _content_type(actual_headers_lower)
    if expected_type and actual_type and expected_type != actual_type:
        differences.append(f"content-type: expected {expected_type}, got {actual_type}")

    expected_sse = expected.get("sse") or ""
    expected_body = str(expected.get("body") or "")
    streaming = bool(expected_sse) or expected_type == "text/event-stream"
    differences.extend(
        _compare_bodies(
            expected_sse,
            expected_body,
            actual_text,
            streaming=streaming,
        )
    )
    return differences


def load_exchanges(path: Path) -> list[tuple[Path, dict[str, Any]]]:
    """Load capture JSON files from a file or directory."""
    files = [path] if path.is_file() else sorted(path.rglob("*.json"))
    exchanges: list[tuple[Path, dict[str, Any]]] = []
    for file_path in files:
        try:
            data = json.loads(file_path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            continue
        if (
            isinstance(data, dict)
            and isinstance(data.get("request"), dict)
            and isinstance(data.get("response"), dict)
        ):
            exchanges.append((file_path, data))
    return exchanges


def _is_credential_header(name: str) -> bool:
    lower = name.lower()
    return lower in _CREDENTIAL_HEADERS or any(
        marker in lower for marker in _CREDENTIAL_SUBSTRINGS
    )


def _replay_headers(captured: dict[str, Any], token: str | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    for raw_name, raw_value in captured.items():
        name = str(raw_name)
        value = str(raw_value)
        lower = name.lower()
        if (
            _is_credential_header(name)
            or lower == "host"
            or lower.startswith("x-bf-")
            or value == _REDACTED
        ):
            continue
        headers[name] = value
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _target_url(gateway_url: str, captured_url: str) -> str:
    captured = urlsplit(captured_url)
    gateway = urlsplit(gateway_url)
    base_path = gateway.path.rstrip("/")
    path = f"{base_path}{captured.path}" if base_path else captured.path
    return urlunsplit((gateway.scheme, gateway.netloc, path or "/", captured.query, ""))


async def replay_corpus(
    corpus: Path,
    gateway_url: str,
    token: str | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[ReplayResult]:
    """Replay every exchange in ``corpus`` against ``gateway_url``."""
    exchanges = load_exchanges(Path(corpus))
    kwargs: dict[str, Any] = {"timeout": _REQUEST_TIMEOUT}
    if transport is not None:
        kwargs["transport"] = transport
    results: list[ReplayResult] = []
    async with httpx.AsyncClient(**kwargs) as client:
        for file_path, exchange in exchanges:
            request = exchange["request"]
            request_body = request.get("body")
            content = (
                request_body.encode("utf-8") if isinstance(request_body, str) else None
            )
            headers = _replay_headers(
                exchange.get("request_headers")
                if isinstance(exchange.get("request_headers"), dict)
                else {},
                token,
            )
            url = _target_url(
                gateway_url,
                str(request.get("url") or ""),
            )
            method = str(request.get("method") or "POST")
            try:
                response = await client.request(
                    method,
                    url,
                    headers=headers,
                    content=content,
                )
            except httpx.HTTPError as exc:
                differences = [f"request failed: {exc}"]
            else:
                expected_response = dict(exchange["response"])
                expected_response.setdefault("sse", exchange.get("sse") or "")
                differences = compare_responses(
                    expected_response,
                    response.status_code,
                    dict(response.headers),
                    response.text,
                )
            results.append(ReplayResult(file_path.name, differences))
    return results


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for replaying the captured corpus."""
    parser = argparse.ArgumentParser(
        description="Replay the captured LLM corpus against the native gateway."
    )
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--token", default=None)
    args = parser.parse_args(argv)

    token = args.token or resolve_gateway_token()
    results = asyncio.run(replay_corpus(args.corpus, args.gateway, token))
    if not results:
        sys.stderr.write(f"no exchanges found under {args.corpus}\n")
        return 2

    failures = 0
    for result in results:
        if result.ok:
            sys.stdout.write(f"{result.name}: ok\n")
            continue
        failures += 1
        sys.stdout.write(f"{result.name}: {len(result.differences)} difference(s)\n")
        for difference in result.differences:
            sys.stdout.write(f"  - {difference}\n")
    return 1 if failures else 0
