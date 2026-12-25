"""ed25519 signing infrastructure for Bodai skill/agent distribution.

Thin compatibility re-export layer over :mod:`mcp_common.skills_signer`.
The canonical implementation lives in ``mcp-common`` so every Bodai
server and client signs and verifies with byte-identical logic.

Public surface:

- :func:`generate_keypair` / :func:`load_or_create_keypair` — produce or
  load a persisted ed25519 keypair with a deterministic 16-char hex
  ``key_id``.
- :class:`Keypair` — the private + public key halves plus ``key_id``.
- :class:`SkillsSigner` — wraps a private key and exposes
  :meth:`SkillsSigner.sign` and :meth:`SkillsSigner.pubkey_manifest`.
- :class:`PubkeyManifest` / :class:`PubkeyManifestEntry` — the set of
  trusted public keys for a server.
- :func:`build_pubkey_manifest` / :func:`merge_manifests` /
  :func:`manifest_from_dict` / :func:`manifest_entry_from_dict` — manifest
  constructors and deserializers.
- :func:`verify_signature` — pure-function verification against a pubkey
  manifest entry.
- :func:`canonicalize_payload` / :func:`canonical_payload_for_signing` —
  deterministic JSON canonicalization (sorted keys, no whitespace, UTF-8).
- Exception hierarchy: :class:`SkillsSignerError`,
  :class:`UnknownKeyIdError`, :class:`MalformedManifestError`,
  :class:`InvalidManifestAlgorithmError`.
"""

from __future__ import annotations

from mcp_common.skills_signer import (
    KEY_ID_BYTES,
    SIGNATURE_FIELDS_TO_STRIP,
    SUPPORTED_ALGORITHM,
    InvalidManifestAlgorithmError,
    Keypair,
    MalformedManifestError,
    PubkeyManifest,
    PubkeyManifestEntry,
    SignedPayload,
    SkillsSigner,
    SkillsSignerError,
    UnknownKeyIdError,
    build_pubkey_manifest,
    canonical_payload_for_signing,
    canonicalize_payload,
    generate_keypair,
    load_or_create_keypair,
    manifest_entry_from_dict,
    manifest_from_dict,
    merge_manifests,
    public_key_from_bytes,
    verify_signature,
)

__all__ = [
    "KEY_ID_BYTES",
    "SIGNATURE_FIELDS_TO_STRIP",
    "SUPPORTED_ALGORITHM",
    "InvalidManifestAlgorithmError",
    "Keypair",
    "MalformedManifestError",
    "PubkeyManifest",
    "PubkeyManifestEntry",
    "SignedPayload",
    "SkillsSigner",
    "SkillsSignerError",
    "UnknownKeyIdError",
    "build_pubkey_manifest",
    "canonical_payload_for_signing",
    "canonicalize_payload",
    "generate_keypair",
    "load_or_create_keypair",
    "manifest_entry_from_dict",
    "manifest_from_dict",
    "merge_manifests",
    "public_key_from_bytes",
    "verify_signature",
]
