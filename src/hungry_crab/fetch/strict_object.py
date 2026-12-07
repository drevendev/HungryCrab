"""Verify the identity of bounded raw Git SHA-1 object payloads.

This is an integrity check against an already trusted pinned object ID, not
a signature, collision-resistance guarantee, or substitute for acquisition
limits. Callers must disable Git replacements and acquire bounded raw bytes.
"""

from __future__ import annotations

import hashlib
import re

from ..errors import CrabError

_OID = re.compile(r"[0-9a-f]{40}")


def verify_object_identity(
    payload: bytes, *, expected_oid: str, expected_kind: str, actual_kind: str
) -> None:
    """Refuse unsupported types, mismatched types, or mismatched framed hashes."""
    if expected_kind not in ("commit", "tree", "blob") or actual_kind != expected_kind:
        raise CrabError("strict Git object type mismatch or unsupported type")
    if not _OID.fullmatch(expected_oid) or expected_oid == "0" * 40:
        raise CrabError("strict Git object has an unsupported identity")

    # Git SHA-1 object IDs use a type and decimal byte length before the raw
    # bytes. Incremental hashing avoids allocating a second copy of the payload.
    digest = hashlib.sha1(usedforsecurity=False)
    digest.update(f"{expected_kind} {len(payload)}\0".encode("ascii"))
    digest.update(payload)
    if digest.hexdigest() != expected_oid:
        raise CrabError("strict Git object identity mismatch")
