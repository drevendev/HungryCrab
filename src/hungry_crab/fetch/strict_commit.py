"""Extract the root binding from bounded, identity-verified SHA-1 commit bytes.

This is not a full commit grammar or signature verifier. The caller must bound
acquisition, verify the pinned commit type/hash, and separately verify the
returned tree type/hash before traversal. No Git or filesystem effects.
"""

from __future__ import annotations

import re

from ..errors import CrabError

_TREE_HEADER = re.compile(rb"tree ([0-9a-f]{40})")
_HEADER_NAME = re.compile(rb"[!-~]+")


def parse_commit_root(payload: bytes) -> str:
    """Return one unambiguous first tree header, never a message reference."""
    separator = payload.find(b"\n\n")
    if separator < 0:
        raise CrabError("strict Git commit lacks a header separator")

    first_end = payload.find(b"\n", 0, separator + 1)
    match = _TREE_HEADER.fullmatch(payload, 0, first_end)
    if match is None or match[1] == b"0" * 40:
        raise CrabError("strict Git commit has an invalid first tree header")

    cursor = first_end + 1
    previous_is_tree = True
    while cursor < separator:
        end = payload.find(b"\n", cursor, separator + 1)
        if end < 0:
            raise CrabError("strict Git commit has malformed header framing")
        line = payload[cursor:end]
        if b"\x00" in line or b"\r" in line:
            raise CrabError("strict Git commit has malformed header bytes")
        if line.startswith(b" "):
            if previous_is_tree:
                raise CrabError("strict Git commit has a continued tree header")
        else:
            name, space, _value = line.partition(b" ")
            if name == b"tree":
                raise CrabError("strict Git commit has multiple tree headers")
            if not space or not _HEADER_NAME.fullmatch(name):
                raise CrabError("strict Git commit has a malformed header")
            previous_is_tree = False
        cursor = end + 1

    return match[1].decode("ascii")
