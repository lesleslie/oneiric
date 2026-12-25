"""Public-key manifest pinned in each Bodai server's ``/health``.

Re-exported from :mod:`mcp_common.skills_signer.manifest`. Lifecycle
state (counters, timestamps, generation tokens) lives in
``oneiric.mcp.signer_feed.SignerFeedState``, not here; the manifest
remains pure data.
"""

from __future__ import annotations

from mcp_common.skills_signer.manifest import (
    SUPPORTED_ALGORITHM,
    PubkeyManifest,
    PubkeyManifestEntry,
    build_pubkey_manifest,
    manifest_entry_from_dict,
    manifest_from_dict,
    merge_manifests,
)

__all__ = [
    "SUPPORTED_ALGORITHM",
    "PubkeyManifest",
    "PubkeyManifestEntry",
    "build_pubkey_manifest",
    "manifest_entry_from_dict",
    "manifest_from_dict",
    "merge_manifests",
]
