"""ed25519 keypair generation and serialization.

Re-exported from :mod:`mcp_common.skills_signer.keys`. A Bodai server
ships one persisted ed25519 signing keypair per installation; the public
key half is published in the server's ``/health`` manifest.
"""

from __future__ import annotations

from mcp_common.skills_signer.keys import (
    KEY_ID_BYTES,
    Keypair,
    generate_keypair,
    load_or_create_keypair,
    public_key_from_bytes,
)

__all__ = [
    "KEY_ID_BYTES",
    "Keypair",
    "generate_keypair",
    "load_or_create_keypair",
    "public_key_from_bytes",
]
