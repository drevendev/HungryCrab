"""Bind private snapshot staging to an independently pinned raw commit.

This is an admission primitive, not a Git history provider or Feeder integration.
The caller supplies a trusted bounded, replacement-disabled object reader and
private parent. Only verified regular-file content is exposed.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..errors import CrabError, SnapshotLimitError
from .strict_commit import parse_commit_root
from .strict_materialization import StrictSnapshot, stage_snapshot
from .strict_object import verify_object_identity
from .strict_traversal import TreeReader


@dataclass(frozen=True)
class CommittedSnapshot:
    commit_oid: str
    root_oid: str
    snapshot: StrictSnapshot


@contextmanager
def stage_committed_snapshot(
    commit_oid: str,
    read_object: TreeReader,
    *,
    parent: Path,
    max_commit_bytes: int,
    max_entries: int,
    max_depth: int,
    max_tree_reads: int,
    max_tree_bytes: int,
    max_file_bytes: int,
    timeout_seconds: float,
) -> Iterator[CommittedSnapshot]:
    """Admit a pinned commit and its tree under one remaining-time budget."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit_oid) or commit_oid == "0" * 40:
        raise CrabError("strict snapshot has an unsupported commit identity")
    for limit in (
        max_commit_bytes,
        max_entries,
        max_depth,
        max_tree_reads,
        max_tree_bytes,
        max_file_bytes,
    ):
        if type(limit) is not int or limit <= 0:
            raise ValueError("strict committed snapshot limits must be positive integers")
    if (
        type(timeout_seconds) not in (int, float)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("strict committed snapshot timeout must be positive and finite")
    deadline = time.monotonic() + timeout_seconds

    def remaining_time() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise SnapshotLimitError("strict committed snapshot exceeds its deadline")
        return remaining

    def bounded_reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        kind, payload = read_object(oid, limit, min(timeout, remaining_time()))
        remaining_time()
        return kind, payload

    kind, payload = bounded_reader(commit_oid, max_commit_bytes, remaining_time())
    if len(payload) > max_commit_bytes:
        raise SnapshotLimitError("strict committed snapshot exceeds its commit byte limit")
    verify_object_identity(
        payload, expected_oid=commit_oid, expected_kind="commit", actual_kind=kind
    )
    root_oid = parse_commit_root(payload)
    with stage_snapshot(
        root_oid,
        bounded_reader,
        parent=parent,
        max_entries=max_entries,
        max_depth=max_depth,
        max_tree_reads=max_tree_reads,
        max_tree_bytes=max_tree_bytes,
        max_file_bytes=max_file_bytes,
        timeout_seconds=remaining_time(),
    ) as snapshot:
        remaining_time()
        yield CommittedSnapshot(commit_oid, root_oid, snapshot)
