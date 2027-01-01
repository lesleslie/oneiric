"""Tests for logging configuration helpers."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest
import structlog
import yaml
from structlog.contextvars import get_contextvars

from oneiric.core.logging import (
    LoggingConfig,
    LoggingSinkConfig,
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
    scoped_log_context,
)


def _flush_handlers() -> None:
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:  # pragma: no cover - defensive best-effort flush
            pass


def _installed_handlers() -> list[logging.Handler]:
    """Root handlers ``configure_logging`` installed.

    A host keeps its own root handlers (pytest's logging plugin here), so the
    module's own handlers are the ones carrying the structlog formatter that
    ``configure_logging`` puts on every handler it builds.
    """
    return [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler.formatter, structlog.stdlib.ProcessorFormatter)
    ]


class _RecordCollector(logging.Handler):
    """Keep records for inspection without formatting or forwarding them."""

    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


def test_file_sink_writes_json_payload(tmp_path: Path) -> None:
    log_file = tmp_path / "oneiric.log"
    config = LoggingConfig(
        emit_json=True,
        sinks=[
            LoggingSinkConfig(
                target="file", path=str(log_file), max_bytes=4096, backup_count=1
            )
        ],
    )
    configure_logging(config)
    logger = get_logger("test")
    logger.info("file-sink", domain="adapter", key="demo")
    _flush_handlers()
    contents = log_file.read_text().strip()
    assert "file-sink" in contents
    assert '"domain": "adapter"' in contents


def test_stdlib_record_and_structlog_event_carry_the_same_fields_json(
    tmp_path: Path,
) -> None:
    log_file = tmp_path / "bridge.log"
    config = LoggingConfig(
        emit_json=True,
        sinks=[LoggingSinkConfig(target="file", path=str(log_file))],
    )
    configure_logging(config)
    clear_log_context()
    logging.getLogger("demo").info("stdlib-line")
    get_logger("demo").info("structlog-line")
    _flush_handlers()

    payloads = [
        json.loads(line)
        for line in log_file.read_text().splitlines()
        if line.strip()
    ]
    # Exactly one rendered line per record: the handler owns the renderer.
    assert len(payloads) == 2
    by_message = {
        payload.get("event", payload.get("message")): payload for payload in payloads
    }
    assert set(by_message) == {"stdlib-line", "structlog-line"}

    stdlib_payload = by_message["stdlib-line"]
    structlog_payload = by_message["structlog-line"]
    for payload in (stdlib_payload, structlog_payload):
        assert "timestamp" in payload
        assert payload["level"] == "info"
        assert payload["logger"] == "demo"
        assert payload["service.name"] == config.service_name
    assert set(stdlib_payload) == set(structlog_payload)


def test_console_mode_keeps_level_and_logger_name_for_stdlib_records(
    tmp_path: Path,
) -> None:
    log_file = tmp_path / "console.log"
    config = LoggingConfig(
        emit_json=False,
        sinks=[LoggingSinkConfig(target="file", path=str(log_file))],
    )
    configure_logging(config)
    logging.getLogger("demo").warning("stdlib-console-line")
    _flush_handlers()

    line = log_file.read_text().strip().splitlines()[-1]
    assert "stdlib-console-line" in line
    assert "warning" in line
    assert "demo" in line


def test_suppress_events_drops_the_event_of_a_stdlib_record(tmp_path: Path) -> None:
    log_file = tmp_path / "suppressed.log"
    config = LoggingConfig(
        emit_json=True,
        sinks=[LoggingSinkConfig(target="file", path=str(log_file))],
    )
    configure_logging(config, suppress_events=True)
    logging.getLogger("demo").info("suppressed-stdlib-line")
    _flush_handlers()

    # A formatter that raised would have written nothing (logging swallows the
    # error), so reading one rendered line back proves the record survived.
    payload = json.loads(log_file.read_text().strip().splitlines()[-1])
    assert "event" not in payload
    assert payload["logger"] == "demo"
    assert payload["level"] == "info"


def test_http_sink_map_log_record_uses_the_formatter() -> None:
    configure_logging(
        LoggingConfig(
            emit_json=True,
            sinks=[
                LoggingSinkConfig(
                    target="http", endpoint="https://logs.example.com/ingest"
                )
            ],
        )
    )
    root = logging.getLogger()
    http_handler = _installed_handlers()[0]
    collector = _RecordCollector()
    # Keep the records out of HTTPHandler.emit so the test makes no request.
    root.removeHandler(http_handler)
    root.addHandler(collector)
    try:
        clear_log_context()
        logging.getLogger("demo").info("stdlib-line")
        get_logger("demo").info("structlog-line")
    finally:
        root.removeHandler(collector)
        root.addHandler(http_handler)

    posted = [http_handler.mapLogRecord(record) for record in collector.records]
    payloads = [json.loads(body["message"]) for body in posted]
    assert [payload["event"] for payload in payloads] == [
        "stdlib-line",
        "structlog-line",
    ]
    for payload in payloads:
        assert "timestamp" in payload
        assert payload["level"] == "info"
        assert payload["logger"] == "demo"
        assert payload["service.name"] == "oneiric"


def test_bind_and_clear_log_context() -> None:
    bind_log_context(domain="adapter", key="demo", provider="builtin")
    context = get_contextvars()
    assert context["domain"] == "adapter"
    assert context["key"] == "demo"
    clear_log_context("domain", "key", "provider")
    context = get_contextvars()
    assert "domain" not in context
    assert "key" not in context


def test_http_sink_requires_endpoint() -> None:
    config = LoggingConfig(sinks=[LoggingSinkConfig(target="http")])
    with pytest.raises(ValueError):
        configure_logging(config)


def test_scoped_log_context_restores_previous() -> None:
    bind_log_context(domain="adapter")
    with scoped_log_context(domain="workflow", key="demo"):
        context = get_contextvars()
        assert context["domain"] == "workflow"
        assert context["key"] == "demo"
    context = get_contextvars()
    assert context["domain"] == "adapter"
    assert "key" not in context
    clear_log_context("domain")


def test_configure_logging_preserves_a_foreign_root_handler() -> None:
    buffer = io.StringIO()
    foreign = logging.StreamHandler(buffer)
    root = logging.getLogger()
    root.addHandler(foreign)
    try:
        configure_logging()
        assert foreign in root.handlers
        assert len(_installed_handlers()) == 1
        logging.getLogger("demo").info("foreign-line")
        foreign.flush()
        assert "foreign-line" in buffer.getvalue()
    finally:
        root.removeHandler(foreign)


def test_configure_logging_replaces_its_own_handlers() -> None:
    config = LoggingConfig(sinks=[LoggingSinkConfig(target="stderr")])
    root = logging.getLogger()
    configure_logging(config)
    first = _installed_handlers()
    assert len(first) == 1

    configure_logging(config)
    second = _installed_handlers()

    assert len(second) == 1, "the second call must not duplicate handlers"
    assert second[0] is not first[0]
    assert first[0] not in root.handlers


def test_replace_root_handlers_replaces_everything() -> None:
    root = logging.getLogger()
    # Detach the host's handlers for the duration of the call so the opt-in
    # full replace does not close them, then put them back.
    host_handlers = [
        handler
        for handler in root.handlers
        if not isinstance(handler.formatter, structlog.stdlib.ProcessorFormatter)
    ]
    for handler in host_handlers:
        root.removeHandler(handler)
    foreign = logging.StreamHandler(io.StringIO())
    root.addHandler(foreign)
    try:
        configure_logging(
            LoggingConfig(sinks=[LoggingSinkConfig(target="stderr")]),
            replace_root_handlers=True,
        )
        assert foreign not in root.handlers
        assert root.handlers == _installed_handlers()
        assert len(root.handlers) == 1
    finally:
        for handler in host_handlers:
            root.addHandler(handler)


def test_shipped_config_yaml_logging_blocks_validate() -> None:
    """Shipped ``logging:`` blocks carry only keys ``LoggingConfig`` reads.

    Both blocks also stay at the defaults: no sink pins a level (a pinned
    stderr sink defeats ``ONEIRIC_LOG_LEVEL``) and no CWD-relative file sink
    is declared (it writes into the operator's working directory, and can
    raise out of ``configure_logging`` in a read-only one).
    """
    repo_root = Path(__file__).resolve().parents[2]
    known_keys = set(LoggingConfig.model_fields)
    sink_keys = set(LoggingSinkConfig.model_fields)
    for name in ("lite.yaml", "standard.yaml"):
        config_path = repo_root / "config" / name
        data = yaml.safe_load(config_path.read_text())
        assert isinstance(data, dict), f"{name} must parse into a mapping"
        block = data.get("logging")
        assert isinstance(block, dict), f"{name} must ship a logging mapping"
        unknown = set(block) - known_keys
        assert not unknown, f"{name} logging keys not read: {sorted(unknown)}"
        config = LoggingConfig.model_validate(block)
        for entry in block.get("sinks", []):
            stale = set(entry) - sink_keys
            assert not stale, f"{name} sink keys not read: {sorted(stale)}"
        assert config.level == "INFO", f"{name} must ship the default level"
        assert config.emit_json is True, f"{name} must ship emit_json: true"
        assert len(config.sinks) == 1, f"{name} must not declare extra sinks"
        assert config.sinks[0].target == "stderr", (
            f"{name} must keep the default stderr sink"
        )
        assert config.sinks[0].level is None, (
            f"{name} must not pin a sink level"
        )


def test_sink_without_level_inherits_config_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A sink that names no level follows ``LoggingConfig.level``.

    ``LoggingConfig(level="DEBUG")`` used to build every default sink at
    INFO, so DEBUG records were dropped at the handler no matter what the
    config asked for.
    """
    configure_logging(LoggingConfig(level="DEBUG", emit_json=True))
    assert _installed_handlers()[0].level == logging.DEBUG

    clear_log_context()
    get_logger("demo").debug("debug-structlog-line")
    logging.getLogger("demo").debug("debug-stdlib-line")
    _flush_handlers()
    captured = capsys.readouterr()
    assert "debug-structlog-line" in captured.err
    assert "debug-stdlib-line" in captured.err

    # The same default sink under an INFO config still drops DEBUG.
    configure_logging(LoggingConfig(level="INFO", emit_json=True))
    assert _installed_handlers()[0].level == logging.INFO
    clear_log_context()
    get_logger("demo").debug("dropped-structlog-line")
    logging.getLogger("demo").debug("dropped-stdlib-line")
    _flush_handlers()
    assert "dropped-" not in capsys.readouterr().err

    configure_logging()


def test_sink_explicit_level_overrides_config_level(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A sink that names its own level keeps it, whatever the config level is."""
    configure_logging(
        LoggingConfig(
            level="DEBUG",
            emit_json=True,
            sinks=[LoggingSinkConfig(target="stderr", level="WARNING")],
        )
    )
    assert _installed_handlers()[0].level == logging.WARNING

    clear_log_context()
    get_logger("demo").info("info-structlog-line")
    logging.getLogger("demo").info("info-stdlib-line")
    get_logger("demo").warning("warning-structlog-line")
    _flush_handlers()
    captured = capsys.readouterr()
    assert "info-structlog-line" not in captured.err
    assert "info-stdlib-line" not in captured.err
    assert "warning-structlog-line" in captured.err

    configure_logging()
