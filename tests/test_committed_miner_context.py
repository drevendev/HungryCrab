"""A committed miner context consumes only the admitted staged file inventory."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_committed_snapshot import CommittedSnapshot, stage_committed_snapshot
from hungry_crab.miners import MineContext
from hungry_crab.miners.inventory import InventoryMiner


@contextmanager
def _admitted(parent: Path, files: dict[str, bytes]) -> Iterator[CommittedSnapshot]:
    objects: dict[str, tuple[str, bytes]] = {}

    def add(kind: str, payload: bytes) -> str:
        oid = hashlib.sha1(
            f"{kind} {len(payload)}\0".encode("ascii") + payload, usedforsecurity=False
        ).hexdigest()
        objects[oid] = (kind, payload)
        return oid

    tree = b"".join(
        b"100644 " + name.encode("ascii") + b"\0" + bytes.fromhex(add("blob", payload))
        for name, payload in sorted(files.items())
    )
    root = add("tree", tree)
    commit = add("commit", f"tree {root}\n\nmessage\n".encode("ascii"))

    def read(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        assert limit > 0 and timeout > 0
        return objects[oid]

    with stage_committed_snapshot(
        commit,
        read,
        parent=parent,
        max_commit_bytes=1024,
        max_entries=10,
        max_depth=3,
        max_tree_reads=10,
        max_tree_bytes=1024,
        max_file_bytes=1024,
        timeout_seconds=30,
    ) as snapshot:
        yield snapshot


def test_context_uses_pinned_root_and_visible_inventory(tmp_path: Path) -> None:
    with _admitted(tmp_path, {"file.txt": b"committed", "CLAUDE.local.md": b"private"}) as snapshot:
        ctx = MineContext.from_committed_snapshot(snapshot, label="owner/prey")
        assert ctx.sha == snapshot.commit_oid
        assert ctx.root == snapshot.snapshot.root
        assert ctx.ref == "pinned-commit"
        assert ctx.worktree == "committed-snapshot"
        assert ctx.git is None and ctx.tree_git is None
        assert ctx.visible_files == frozenset({"file.txt"})
        assert ctx.read("file.txt") == "committed"
        assert not ctx.exists("CLAUDE.local.md")

        # An inert test-only addition is not part of the verified inventory.
        (ctx.root / "unadmitted.txt").write_text("extra", encoding="utf-8")
        assert not ctx.exists("unadmitted.txt")
        assert ctx.read("unadmitted.txt") == ""
    assert not ctx.root.exists()


def test_empty_committed_inventory_never_falls_back_to_walk(tmp_path: Path) -> None:
    with _admitted(tmp_path, {}) as snapshot:
        ctx = MineContext.from_committed_snapshot(snapshot, label="empty")
        (ctx.root / "extra.txt").write_text("extra", encoding="utf-8")
        assert ctx.visible_files == frozenset()
        assert not ctx.exists("extra.txt")


def test_context_refuses_mismatched_root_and_commit(tmp_path: Path) -> None:
    with _admitted(tmp_path, {"file.txt": b"committed"}) as snapshot:
        with pytest.raises(CrabError, match="admitted root and identity"):
            MineContext(
                root=tmp_path,
                sha=snapshot.commit_oid,
                ref="pinned-commit",
                label="wrong root",
                worktree="committed-snapshot",
                committed_snapshot=snapshot,
            )
        with pytest.raises(CrabError, match="admitted root and identity"):
            MineContext(
                root=snapshot.snapshot.root,
                sha="1" * 40,
                ref="pinned-commit",
                label="wrong commit",
                worktree="committed-snapshot",
                committed_snapshot=snapshot,
            )


def test_inventory_refuses_missing_admitted_file(tmp_path: Path) -> None:
    with _admitted(tmp_path, {"file.txt": b"committed"}) as snapshot:
        ctx = MineContext.from_committed_snapshot(snapshot, label="missing")
        (ctx.root / "file.txt").unlink()
        with pytest.raises(CrabError, match="missing or inaccessible"):
            InventoryMiner().run(ctx)


def test_inventory_refuses_directory_at_admitted_file(tmp_path: Path) -> None:
    with _admitted(tmp_path, {"file.txt": b"committed"}) as snapshot:
        ctx = MineContext.from_committed_snapshot(snapshot, label="directory")
        (ctx.root / "file.txt").unlink()
        (ctx.root / "file.txt").mkdir()
        with pytest.raises(CrabError, match="no longer regular"):
            InventoryMiner().run(ctx)


def test_inventory_rechecks_mutated_context_identity(tmp_path: Path) -> None:
    with _admitted(tmp_path, {"file.txt": b"committed"}) as snapshot:
        ctx = MineContext.from_committed_snapshot(snapshot, label="mutated")
        ctx.sha = "1" * 40
        with pytest.raises(CrabError, match="admitted root and identity"):
            InventoryMiner().run(ctx)
