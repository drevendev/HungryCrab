"""Bounded expansion of identity-verified raw SHA-1 Git trees.

No filesystem effects, blob reads, or Git commands. The trusted reader must
disable replacements and enforce the supplied capture and timeout bounds.
This is tree inventory admission, not complete snapshot admission.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..errors import CrabError, SnapshotLimitError
from .strict_object import verify_object_identity
from .strict_tree import StrictTreeEntry, parse_raw_tree

# oid, positive capture limit, remaining seconds -> actual type, raw payload
TreeReader = Callable[[str, int, float], tuple[str, bytes]]


@dataclass(frozen=True)
class TreeInventory:
    files: tuple[StrictTreeEntry, ...]
    directories: tuple[str, ...]
    tree_reads: int
    tree_bytes: int

    def resolve_control_file(self, expected_path: str) -> StrictTreeEntry | None:
        """Resolve a fixed control path from the admitted inventory, not the host filesystem.

        A missing entry is distinct from a case alias or wrong-kind entry,
        including an empty directory or a regular file blocking a parent path.
        The caller supplies the canonical, portable repository-relative path.
        """
        parts = expected_path.split("/")
        if any(part in ("", ".", "..") for part in parts) or "\\" in expected_path:
            raise ValueError("strict control path must be repository-relative and canonical")
        files = {entry.path.lower(): entry for entry in self.files}
        directories = {path.lower(): path for path in self.directories}
        for depth in range(1, len(parts) + 1):
            prefix = "/".join(parts[:depth])
            leaf = depth == len(parts)
            entry = files.get(prefix.lower())
            directory = directories.get(prefix.lower())
            if entry is not None:
                if entry.path != prefix:
                    raise CrabError("strict control path has a case alias")
                if not leaf:
                    raise CrabError("strict control path has a wrong-kind parent")
                return entry
            if directory is None:
                return None
            if directory != prefix:
                raise CrabError("strict control path has a case alias")
            if leaf:
                raise CrabError("strict control path is not a regular file")
        return None


def expand_tree(
    root_oid: str,
    read_tree: TreeReader,
    *,
    max_entries: int,
    max_depth: int,
    max_tree_reads: int,
    max_tree_bytes: int,
    timeout_seconds: float,
) -> TreeInventory:
    """Charge each expanded occurrence, including shared and empty trees."""
    if not re.fullmatch(r"[0-9a-f]{40}", root_oid) or root_oid == "0" * 40:
        raise CrabError("strict traversal has an unsupported root identity")
    for limit in (max_entries, max_depth, max_tree_reads, max_tree_bytes):
        if type(limit) is not int or limit <= 0:
            raise ValueError("strict traversal limits must be positive integers")
    if (
        type(timeout_seconds) not in (int, float)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("strict traversal timeout must be positive and finite")
    deadline = time.monotonic() + timeout_seconds

    def remaining_time() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SnapshotLimitError("strict traversal exceeds its deadline")
        return remaining

    files: list[StrictTreeEntry] = []
    directories: list[str] = []
    # The root is depth zero and does not count as an expanded path.
    pending = [("", root_oid, 0)]
    reads = 0
    consumed_bytes = 0
    expanded = 0
    while pending:
        prefix, oid, depth = pending.pop()
        if reads >= max_tree_reads:
            raise SnapshotLimitError("strict traversal exceeds its tree read limit")
        remaining_bytes = max_tree_bytes - consumed_bytes
        # The reader requires positive capture even for a zero-byte tree.
        actual_kind, payload = read_tree(oid, max(1, remaining_bytes), remaining_time())
        reads += 1
        if len(payload) > remaining_bytes:
            raise SnapshotLimitError("strict traversal exceeds its tree byte limit")
        consumed_bytes += len(payload)
        remaining_time()
        verify_object_identity(
            payload, expected_oid=oid, expected_kind="tree", actual_kind=actual_kind
        )
        remaining_entries = max_entries - expanded
        if not remaining_entries and payload:
            raise SnapshotLimitError("strict traversal exceeds its entry limit")
        entries = parse_raw_tree(payload, max_entries=max(1, remaining_entries))
        expanded += len(entries)
        children: list[tuple[str, str, int]] = []
        for entry in entries:
            remaining_time()
            path = f"{prefix}/{entry.name}" if prefix else entry.name
            if len(path) > 240 or depth + 1 > max_depth:
                raise SnapshotLimitError("strict traversal exceeds its path or depth limit")
            if entry.kind == "tree":
                directories.append(path)
                children.append((path, entry.oid, depth + 1))
            else:
                files.append(StrictTreeEntry(path, entry.oid, entry.mode))
        pending.extend(reversed(children))
    remaining_time()
    return TreeInventory(tuple(files), tuple(directories), reads, consumed_bytes)
