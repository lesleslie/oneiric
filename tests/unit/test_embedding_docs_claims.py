"""Every claim the embedding analysis document makes must resolve.

The document named knobs the code does not have.
``EmbeddingBaseSettings`` sets ``extra="allow"``, so a setting the
class does not define is accepted, stored and never read: the call does
not fail, it just does nothing. A document that teaches a knob nobody
can reach is worse than no document, because the caller believes they
set something.

This test reads the document's own examples and checks them against the
code -- every keyword argument is a real field of the settings class,
and every provider is a registered embedding provider -- so a future
documented-but-absent knob fails the suite rather than passing silently
under ``extra="allow"``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from oneiric.adapters.embedding import OpenAIEmbeddingSettings

DOC_PATH = (
    Path(__file__).resolve().parents[2] / "docs" / "analysis" / "EMBEDDING_ADAPTERS.md"
)


def _code_blocks(text: str) -> list[str]:
    """Every fenced code block in the document."""
    blocks: list[str] = []
    inside = False
    current: list[str] = []
    for line in text.splitlines():
        if line.strip().startswith("```"):
            if inside:
                blocks.append("\n".join(current))
                current = []
            inside = not inside
            continue
        if inside:
            current.append(line)
    return blocks


def _settings_calls(tree: ast.AST) -> list[ast.Call]:
    """Every ``OpenAIEmbeddingSettings(...)`` call in a parsed block."""
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name == "OpenAIEmbeddingSettings":
            calls.append(node)
    return calls


def _provider_literals(tree: ast.AST) -> list[str]:
    """Every ``provider="..."`` string literal in a parsed block."""
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != "provider":
                continue
            if isinstance(keyword.value, ast.Constant) and isinstance(
                keyword.value.value, str
            ):
                found.append(keyword.value.value)
    return found


def _registered_embedding_providers() -> set[str]:
    """The providers the embedding family registers."""
    from oneiric.adapters import embedding

    providers: set[str] = set()
    for name in dir(embedding):
        candidate = getattr(embedding, name)
        metadata = getattr(candidate, "metadata", None)
        if metadata is None:
            continue
        if getattr(metadata, "category", None) != "embedding":
            continue
        provider = getattr(metadata, "provider", None)
        if isinstance(provider, str):
            providers.add(provider)
    return providers


def test_the_document_exists() -> None:
    assert DOC_PATH.exists(), f"{DOC_PATH} is missing"


def test_every_settings_example_parses() -> None:
    """A block that teaches the settings class must be valid Python."""
    text = DOC_PATH.read_text(encoding="utf-8")
    for block in _code_blocks(text):
        if "OpenAIEmbeddingSettings" not in block:
            continue
        try:
            ast.parse(block)
        except SyntaxError as exc:
            pytest.fail(f"the document's example does not parse: {exc}\n{block}")


def test_every_settings_argument_is_a_real_field() -> None:
    """Every keyword the document passes is a field the class declares.

    A field the class does not declare is accepted under
    ``extra="allow"`` and never read, so the call succeeds and does
    nothing. The document must not teach it.
    """
    declared = set(OpenAIEmbeddingSettings.model_fields)
    text = DOC_PATH.read_text(encoding="utf-8")

    checked = 0
    for block in _code_blocks(text):
        if "OpenAIEmbeddingSettings" not in block:
            continue
        tree = ast.parse(block)
        for call in _settings_calls(tree):
            for keyword in call.keywords:
                if keyword.arg is None:
                    continue
                assert keyword.arg in declared, (
                    f"the document passes {keyword.arg!r} to "
                    "OpenAIEmbeddingSettings, and the class does not declare "
                    f'it. It would be accepted under extra="allow" and '
                    f"never read. Declared fields: {sorted(declared)}"
                )
                checked += 1

    assert checked, "the document no longer shows a settings example"


def test_every_provider_the_document_names_is_registered() -> None:
    """Every provider the document names is one the embedding family has."""
    registered = _registered_embedding_providers()
    text = DOC_PATH.read_text(encoding="utf-8")

    checked = 0
    for block in _code_blocks(text):
        if "provider=" not in block:
            continue
        try:
            tree = ast.parse(block)
        except SyntaxError:
            continue
        for provider in _provider_literals(tree):
            assert provider in registered, (
                f"the document names the provider {provider!r}, and the "
                f"embedding family registers none by that name. Registered: "
                f"{sorted(registered)}"
            )
            checked += 1

    assert checked, "the document no longer names a provider"
