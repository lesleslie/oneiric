from __future__ import annotations

import logging
import logging.handlers
import sys
from collections.abc import Callable
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import structlog
from opentelemetry import trace
from pydantic import AliasChoices, BaseModel, Field
from structlog.contextvars import (
    bind_contextvars,
    clear_contextvars,
    get_contextvars,
    unbind_contextvars,
)
from structlog.stdlib import BoundLogger

DEFAULT_LOGGER_NAME = "oneiric"
DEFAULT_FILE_SIZE = 5 * 1024 * 1024


_SUPPRESS_EVENTS = False

# Root handlers installed by the last ``configure_logging`` call. A later call
# removes and closes only these, so root handlers a host installed itself
# survive.
_INSTALLED_HANDLERS: set[logging.Handler] = set()


class LoggingSinkConfig(BaseModel):
    target: Literal["stdout", "stderr", "file", "http"] = Field(
        default="stderr",
        description=(
            "Handler target (stdout/stderr/file/http). Defaults to stderr so "
            "library log output does not pollute a consumer's stdout (e.g. a "
            "shell that sources the process via process substitution). "
            "Override to 'stdout' only when the consumer explicitly wants logs "
            "on the main channel (e.g. a log aggregator piping the process)."
        ),
    )
    level: str | None = Field(
        default=None,
        description=(
            "Minimum level for this sink. Unset (the default) inherits "
            "LoggingConfig.level; an explicit level overrides it."
        ),
    )
    path: str | None = Field(default=None, description="File path when target=file.")
    max_bytes: int = Field(
        default=DEFAULT_FILE_SIZE,
        description="Max bytes for rotating file handler (target=file).",
    )
    backup_count: int = Field(
        default=5,
        description="Number of rotated files to keep (target=file).",
    )
    endpoint: str | None = Field(
        default=None,
        description="HTTP(S) endpoint when target=http (e.g., https://logs.local/ingest).",
    )
    method: str = Field(default="POST", description="HTTP method for HTTP sink.")


class LoggingConfig(BaseModel):
    level: str = Field(
        default="INFO",
        validation_alias=AliasChoices("level", "ONEIRIC_LOG_LEVEL"),
        description=(
            "Root log level. Bound from the ONEIRIC_LOG_LEVEL environment "
            "variable; accepts DEBUG, INFO, WARNING, ERROR, or CRITICAL."
        ),
    )
    emit_json: bool = Field(
        default=True,
        description="Emit JSON logs suitable for log aggregation systems.",
    )
    service_name: str = Field(
        default="oneiric",
        description="Value for the service metadata field.",
    )
    environment: str | None = Field(
        default=None,
        description="Optional deployment environment tag.",
    )
    release: str | None = Field(
        default=None,
        description="Optional service release/version identifier.",
    )
    timestamper_format: str = Field(
        default="iso",
        description="structlog timestamper format hint.",
    )
    extra_processors: list[str] = Field(
        default_factory=list,
        description="Names of additional structlog processors to import and append.",
    )
    include_trace_context: bool = Field(
        default=True,
        description="Bind OpenTelemetry trace/span ids when available.",
    )
    sinks: list[LoggingSinkConfig] = Field(
        default_factory=lambda: [LoggingSinkConfig()],
        description="List of logging sink configurations.",
    )


def _otel_context_processor(
    logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    if (context := trace.get_current_span().get_span_context()) and context.is_valid:
        event_dict.setdefault("trace_id", f"{context.trace_id: 032x}")
        event_dict.setdefault("span_id", f"{context.span_id: 016x}")
    return event_dict


def _load_extra_processors(names: list[str]) -> list[Any]:
    extras: list[Any] = []
    for dotted in names:
        module_name, _, attr = dotted.rpartition(".")
        module = __import__(module_name, fromlist=[attr])
        extras.append(getattr(module, attr))
    return extras


def _add_service_metadata(
    cfg: LoggingConfig,
) -> Callable[[Any, str, dict[str, Any]], dict[str, Any]]:
    def _processor(
        _logger: Any, _method_name: str, event_dict: dict[str, Any]
    ) -> dict[str, Any]:
        event_dict.setdefault("service.name", cfg.service_name)
        if cfg.environment:
            event_dict.setdefault("deployment.environment", cfg.environment)
        if cfg.release:
            event_dict.setdefault("service.version", cfg.release)
        return event_dict

    return _processor


def _normalize_oneiric_tags(
    logger: Any, method_name: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    tag_map = {
        "domain": "oneiric.domain",
        "key": "oneiric.key",
        "provider": "oneiric.provider",
        "workflow": "oneiric.workflow",
        "run_id": "oneiric.run_id",
        "node": "oneiric.node",
        "event_topic": "oneiric.event.topic",
        "event_handler": "oneiric.event.handler",
        "operation": "oneiric.operation",
        "adapter": "oneiric.adapter",
        "category": "oneiric.category",
    }
    for source, target in tag_map.items():
        if source in event_dict and target not in event_dict:
            event_dict[target] = event_dict[source]
    return event_dict


def _build_handlers(
    cfg: LoggingConfig, formatter: logging.Formatter
) -> list[logging.Handler]:
    sinks = cfg.sinks or [LoggingSinkConfig()]
    return [_create_handler(sink, cfg, formatter) for sink in sinks]


def _create_handler(
    sink: LoggingSinkConfig, cfg: LoggingConfig, formatter: logging.Formatter
) -> logging.Handler:
    handler = _create_handler_for_target(sink)
    # A sink that names no level follows the config level, so a DEBUG config
    # is not filtered back to INFO at the handler.
    level = sink.level or cfg.level
    handler.setLevel(getattr(logging, level.upper(), logging.INFO))
    handler.setFormatter(formatter)
    return handler


def _create_handler_for_target(sink: LoggingSinkConfig) -> logging.Handler:
    target = sink.target

    if target == "stdout":
        return _create_stream_handler(sys.stdout)

    if target == "stderr":
        return _create_stream_handler(sys.stderr)

    if target == "file":
        return _create_file_handler(sink)

    if target == "http":
        return _create_http_handler(sink)

    raise ValueError(f"Unsupported logging target: {target}")


def _create_stream_handler(stream: Any) -> logging.Handler:
    """Stream handler with line-buffering forced.

    Python's stderr/stdout are block-buffered when redirected to a file
    (launchd redirects MCP server stderr to ``StandardErrorPath``); without
    this reconfigure, structured log lines only flush on process exit or
    every ~4KB, leaving operators staring at an empty log file for 30+ s
    while a server is starting.
    """
    if hasattr(stream, "reconfigure"):
        # No-op when stream is already line-buffered (TTY).
        with suppress(
            ValueError, OSError
        ):  # pragma: no cover - reconfigure fails closed
            stream.reconfigure(line_buffering=True)
    return logging.StreamHandler(stream)


def _create_file_handler(sink: LoggingSinkConfig) -> logging.Handler:
    path = Path(sink.path or "oneiric.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        path,
        maxBytes=max(sink.max_bytes, 1024),
        backupCount=max(sink.backup_count, 1),
        encoding="utf-8",
    )
    # Force the underlying file stream to line-buffering so each log
    # record appears on disk immediately, matching the behavior callers
    # expect when ``PYTHONUNBUFFERED=1`` is set (which only affects the
    # Python-level text I/O wrappers, not ``open(..., buffering=8192)``).
    file_stream = getattr(handler, "stream", None)
    if file_stream is not None and hasattr(file_stream, "reconfigure"):
        with suppress(ValueError, OSError):  # pragma: no cover
            file_stream.reconfigure(line_buffering=True)
    return handler


class _FormattingHTTPHandler(logging.handlers.HTTPHandler):
    """HTTP sink that posts the rendered record.

    ``HTTPHandler.emit`` never calls ``format()``: it posts
    ``mapLogRecord(record)``, which defaults to the raw record dict. A
    structlog event reaches stdlib unrendered under the ProcessorFormatter
    bridge, so this handler maps a record to its formatter's output — the
    same JSON or console line the other sinks write.
    """

    def mapLogRecord(self, record: logging.LogRecord) -> dict[str, Any]:
        return {"message": self.format(record)}


def _create_http_handler(sink: LoggingSinkConfig) -> logging.Handler:
    if not sink.endpoint:
        raise ValueError("HTTP sink requires 'endpoint'.")

    parsed = urlparse(sink.endpoint)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("HTTP sink endpoint must be http(s).")

    return _FormattingHTTPHandler(
        parsed.netloc,
        parsed.path or "/",
        method=(sink.method or "POST").upper(),
        secure=parsed.scheme == "https",
    )


def _filter_event_logs(logger, method_name, event_dict):
    if _SUPPRESS_EVENTS and "event" in event_dict:
        # ProcessorFormatter adds ``_record``/``_from_structlog`` to a foreign
        # record before the pre-chain and removes them after it, so a
        # suppressed stdlib record keeps those two keys: it renders without
        # its event instead of failing in ``add_logger_name``.
        return {
            key: event_dict[key]
            for key in ("_record", "_from_structlog")
            if key in event_dict
        }
    return event_dict


def _install_root_handlers(
    handlers: list[logging.Handler],
    level: int,
    *,
    replace_root_handlers: bool,
) -> None:
    """Install ``handlers`` on the root logger, replacing only this module's.

    ``logging.basicConfig(..., force=True)`` removed and closed every root
    handler, including ones a host had installed before calling
    ``configure_logging``. A call removes and closes only the handlers an
    earlier call installed, unless ``replace_root_handlers`` asks for the full
    replace.
    """
    root = logging.getLogger()
    for handler in root.handlers.copy():
        if replace_root_handlers or handler in _INSTALLED_HANDLERS:
            root.removeHandler(handler)
            handler.close()
    _INSTALLED_HANDLERS.clear()
    for handler in handlers:
        root.addHandler(handler)
    _INSTALLED_HANDLERS.update(handlers)
    root.setLevel(level)


def configure_logging(
    config: LoggingConfig | None = None,
    suppress_events: bool | None = None,
    *,
    replace_root_handlers: bool = False,
) -> None:
    """Configure structlog and the root logger from ``config``.

    Root handlers a host installed before this call are kept: only the
    handlers an earlier call installed are removed. Pass
    ``replace_root_handlers=True`` to remove and close every root handler
    first, which is what ``logging.basicConfig(..., force=True)`` used to do.
    """
    cfg = config or LoggingConfig()

    global _SUPPRESS_EVENTS

    should_suppress_events = False
    if suppress_events is not None:
        should_suppress_events = suppress_events

    _SUPPRESS_EVENTS = should_suppress_events

    timestamper = structlog.processors.TimeStamper(fmt=cfg.timestamper_format)

    # Processors that a foreign stdlib record can also run through:
    # ProcessorFormatter calls them with ``logger=None`` and the record's
    # lowercased level name, so none of them may need a live logger.
    stdlib_safe: list[Any] = [
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        timestamper,
        _add_service_metadata(cfg),
        _normalize_oneiric_tags,
    ]
    if cfg.include_trace_context:
        stdlib_safe.append(_otel_context_processor)
    stdlib_safe.extend(
        [
            structlog.processors.format_exc_info,
            structlog.stdlib.PositionalArgumentsFormatter(),
        ]
    )

    merge_contextvars = structlog.contextvars.merge_contextvars
    event_filter: list[Any] = [_filter_event_logs] if should_suppress_events else []
    foreign_pre_chain: list[Any] = [*event_filter, merge_contextvars, *stdlib_safe]

    # structlog events run the same processors, then reach the handler
    # unrendered; the handler's formatter owns the renderer, so every record
    # is rendered exactly once.
    processor_chain: list[Any] = [
        *event_filter,
        merge_contextvars,
        structlog.stdlib.filter_by_level,
        *stdlib_safe,
        structlog.processors.StackInfoRenderer(),
        *_load_extra_processors(cfg.extra_processors),
        structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
    ]

    renderer = (
        structlog.processors.JSONRenderer()
        if cfg.emit_json
        else structlog.dev.ConsoleRenderer()
    )
    formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer, foreign_pre_chain=foreign_pre_chain
    )

    level = getattr(logging, cfg.level.upper(), logging.INFO)
    handlers = _build_handlers(cfg, formatter)
    _install_root_handlers(handlers, level, replace_root_handlers=replace_root_handlers)

    structlog.configure(
        processors=processor_chain,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=True,
    )


def bind_log_context(**values: Any) -> None:
    filtered = {key: value for key, value in values.items() if value is not None}
    if filtered:
        bind_contextvars(**filtered)


def clear_log_context(*keys: str) -> None:
    if keys:
        unbind_contextvars(*keys)
    else:
        clear_contextvars()


@contextmanager
def scoped_log_context(**values: Any) -> Any:
    previous = get_contextvars()
    bind_log_context(**values)
    try:
        yield
    finally:
        keys = tuple(values.keys())
        clear_log_context(*keys)
        restore = {key: previous[key] for key in keys if key in previous}
        if restore:
            bind_contextvars(**restore)


def configure_early_logging(suppress_events: bool = False) -> None:
    global _SUPPRESS_EVENTS
    _SUPPRESS_EVENTS = suppress_events


def get_logger(name: str | None = None, **initial_values: Any) -> BoundLogger:
    logger = structlog.get_logger(name or DEFAULT_LOGGER_NAME)
    if initial_values:
        return logger.bind(**initial_values)
    return logger
