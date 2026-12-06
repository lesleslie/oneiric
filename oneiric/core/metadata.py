from __future__ import annotations

import importlib
from collections.abc import Callable, Sequence
from typing import Any

from pydantic import BaseModel

from oneiric.core.resolution import Resolver
from oneiric.core.security import split_import_path, validate_settings_model_path

FactoryType = Callable[..., Any] | str


def settings_model_path(settings_model: str | type[BaseModel] | None) -> str | None:
    if isinstance(settings_model, str):
        return settings_model
    if settings_model:
        return f"{settings_model.__module__}.{settings_model.__name__}"
    return None


def resolve_settings_model(path: str) -> type[BaseModel] | None:
    """Import the settings model named by *path*.

    Implements: REQ-FLEETSTD-003

    Returns ``None`` when the path is malformed, sits outside the import
    allowlist, cannot be imported, or does not name a Pydantic model.  The
    allowlist is the same one that governs factory imports, so a remote
    manifest cannot point the settings model at an arbitrary module.
    """
    module_path, attr = split_import_path(path)
    if not module_path or not attr:
        return None
    is_valid, _error = validate_settings_model_path(path)
    if not is_valid:
        return None
    try:
        # Safe: path validated against the import allowlist above.
        module = importlib.import_module(
            module_path
        )  # nosemgrep: python.lang.security.audit.dynamic-import-module.dynamic-import-module,python.lang.security.audit.non-literal-import.non-literal-import
    except ImportError:
        return None
    model = getattr(module, attr, None)
    if isinstance(model, type) and issubclass(model, BaseModel):
        return model
    return None


def build_metadata(
    base: dict[str, Any], extras: dict[str, Any] | None
) -> dict[str, Any]:
    metadata = base | (extras or {})
    return {
        key: value for key, value in metadata.items() if value not in (None, [], {})
    }


def register_metadata(
    resolver: Resolver,
    package_name: str,
    package_path: str,
    items: Sequence[Any],
    *,
    priority: int | None = None,
    logger: Any,
    log_key: str,
) -> None:
    candidates = [metadata.to_candidate() for metadata in items]
    resolver.register_from_pkg(
        package_name, package_path, candidates, priority=priority
    )
    logger.info(log_key, package=package_name, count=len(candidates))
