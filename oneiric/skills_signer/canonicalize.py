"""Deterministic JSON canonicalization for signature payloads.

Re-exported from :mod:`mcp_common.skills_signer.canonicalize`. All
Bodai servers and clients canonicalize skill/agent metadata with the
same sorted-keys, compact-JSON encoding before signing or verifying.
"""

from __future__ import annotations

from mcp_common.skills_signer.canonicalize import (
    SIGNATURE_FIELDS_TO_STRIP,
    canonical_payload_for_signing,
    canonicalize_payload,
)

__all__ = [
    "SIGNATURE_FIELDS_TO_STRIP",
    "canonical_payload_for_signing",
    "canonicalize_payload",
]
