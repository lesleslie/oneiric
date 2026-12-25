"""Signing API for Bodai skill/agent metadata.

Re-exported from :mod:`mcp_common.skills_signer.sign`. A
:class:`SkillsSigner` wraps a single :class:`Keypair` and signs
canonicalized UTF-8 JSON bytes; it also exposes
:meth:`SkillsSigner.pubkey_manifest` for ``/health``.
"""

from __future__ import annotations

from mcp_common.skills_signer.sign import SignedPayload, SkillsSigner

__all__ = ["SignedPayload", "SkillsSigner"]
