"""Pure admission of a strict, portable regular-file Git tree inventory.

Input is exact bounded stdout from git ls-tree -r -z --full-tree <tree-ish>.
This parser does not resolve a commit, prove object bytes, or materialize files.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..errors import CrabError

_OID = re.compile(rb"[0-9a-f]{40}")
_COMPONENT = re.compile(r"[A-Za-z0-9._ -]{1,255}")
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(10)}
)


@dataclass(frozen=True)
class StrictTreeEntry:
    path: str
    oid: str
    mode: str


def _portable_parts(raw: bytes) -> list[str]:
    # The first strict profile intentionally refuses non-ASCII names rather than
    # assuming identical Unicode normalization and alias behavior on every host.
    try:
        path = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise CrabError("strict Git tree contains an unsupported path") from exc
    # Bound prefix expansion as well as record count; the destination root
    # still requires its own platform-specific length check before writes.
    if len(path) > 240:
        raise CrabError("strict Git tree path exceeds its length limit")
    parts = path.split("/")
    for part in parts:
        if (
            not _COMPONENT.fullmatch(part)
            or part.startswith(" ")
            or part.endswith((".", " "))
            or part.lower() == ".git"
            or part.split(".", 1)[0].rstrip(" ").upper() in _RESERVED
        ):
            raise CrabError("strict Git tree contains an unsupported path")
    return parts


def parse_strict_tree(raw: bytes, *, max_entries: int) -> tuple[StrictTreeEntry, ...]:
    """Accept only complete NUL records of regular SHA-1 blobs and portable paths."""
    if type(max_entries) is not int or max_entries <= 0:
        raise ValueError("strict Git tree entry limit must be a positive integer")
    if not raw:
        return ()
    if not raw.endswith(b"\0"):
        raise CrabError("strict Git tree has a truncated record")
    if raw.count(b"\0") > max_entries:
        raise CrabError("strict Git tree exceeds its entry limit")

    entries: list[StrictTreeEntry] = []
    # Record every path prefix, not merely leaves: a directory's spelling
    # must also be consistent on case-insensitive filesystems.
    directories: dict[str, str] = {}
    files: set[str] = set()
    for record in raw[:-1].split(b"\0"):
        header, separator, path_bytes = record.partition(b"\t")
        fields = header.split(b" ")
        if not separator or len(fields) != 3:
            raise CrabError("strict Git tree contains a malformed record")
        mode, kind, oid = fields
        if (
            mode not in (b"100644", b"100755")
            or kind != b"blob"
            or not _OID.fullmatch(oid)
            or oid == b"0" * 40
        ):
            raise CrabError("strict Git tree contains an unsupported object")
        parts = _portable_parts(path_bytes)
        prefix = ""
        for part in parts[:-1]:
            prefix = f"{prefix}/{part}" if prefix else part
            key = prefix.lower()
            if key in files or directories.setdefault(key, prefix) != prefix:
                raise CrabError("strict Git tree contains colliding paths")
        path = "/".join(parts)
        key = path.lower()
        if key in directories or key in files:
            raise CrabError("strict Git tree contains colliding paths")
        files.add(key)
        entries.append(StrictTreeEntry(path, oid.decode("ascii"), mode.decode("ascii")))
    return tuple(entries)
