"""Private, read-only-use snapshot staging from identity-verified Git objects.

The caller supplies a trusted root tree OID, private parent directory and a
bounded reader with Git replacements disabled. No checkout, filters, hooks,
symlinks, gitlinks, publication or prey execution. The staging root is exposed
only after successful admission and is removed when its context exits.
"""

from __future__ import annotations

import math
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from ..errors import CrabError
from .strict_object import verify_object_identity
from .strict_traversal import TreeInventory, TreeReader, expand_tree


@dataclass(frozen=True)
class StrictSnapshot:
    root: Path
    inventory: TreeInventory
    file_bytes: int


@contextmanager
def stage_snapshot(
    root_oid: str,
    read_object: TreeReader,
    *,
    parent: Path,
    max_entries: int,
    max_depth: int,
    max_tree_reads: int,
    max_tree_bytes: int,
    max_file_bytes: int,
    timeout_seconds: float,
) -> Iterator[StrictSnapshot]:
    """Yield only a fully admitted snapshot, for the duration of the context.

    Parent must be caller-owned and not concurrently writable by an untrusted
    local actor. A repeated blob is charged and verified for every file path.
    Git modes remain in the inventory; staging never adds execute permission.
    """
    if type(max_file_bytes) is not int or max_file_bytes <= 0:
        raise ValueError("strict snapshot file byte limit must be a positive integer")
    if (
        type(timeout_seconds) not in (int, float)
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("strict snapshot timeout must be positive and finite")
    deadline = time.monotonic() + timeout_seconds

    def remaining_time() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CrabError("strict snapshot exceeds its deadline")
        return remaining

    def bounded_reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return read_object(oid, limit, min(timeout, remaining_time()))

    inventory = expand_tree(
        root_oid,
        bounded_reader,
        max_entries=max_entries,
        max_depth=max_depth,
        max_tree_reads=max_tree_reads,
        max_tree_bytes=max_tree_bytes,
        timeout_seconds=remaining_time(),
    )
    remaining_time()
    consumed = 0
    with tempfile.TemporaryDirectory(prefix="crab-strict-", dir=parent) as temporary:
        root = Path(temporary)
        for directory in inventory.directories:
            remaining_time()
            (root / directory).mkdir()
        for entry in inventory.files:
            remaining_bytes = max_file_bytes - consumed
            actual_kind, payload = bounded_reader(
                entry.oid, max(1, remaining_bytes), remaining_time()
            )
            if len(payload) > remaining_bytes:
                raise CrabError("strict snapshot exceeds its file byte limit")
            remaining_time()
            verify_object_identity(
                payload, expected_oid=entry.oid, expected_kind="blob", actual_kind=actual_kind
            )
            remaining_time()
            with (root / entry.path).open("xb") as stream:
                stream.write(payload)
            consumed += len(payload)
        remaining_time()
        yield StrictSnapshot(root, inventory, consumed)
