"""Exception hierarchy for the skills_signer package.

Re-exported from :mod:`mcp_common.skills_signer.errors` so the verify
boundary raises the same exception types across every Bodai server and
client.
"""

from __future__ import annotations

from mcp_common.skills_signer.errors import (
    InvalidManifestAlgorithmError,
    MalformedManifestError,
    SkillsSignerError,
    UnknownKeyIdError,
)

__all__ = [
    "InvalidManifestAlgorithmError",
    "MalformedManifestError",
    "SkillsSignerError",
    "UnknownKeyIdError",
]
