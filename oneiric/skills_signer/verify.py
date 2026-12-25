"""Signature verification for Bodai skill/agent installers.

Re-exported from :mod:`mcp_common.skills_signer.verify`. This module is
the trust boundary: every client that materializes a skill or agent from
a server-supplied body must call :func:`verify_signature` before writing
it to disk.
"""

from __future__ import annotations

from mcp_common.skills_signer.verify import verify_signature

__all__ = ["verify_signature"]
