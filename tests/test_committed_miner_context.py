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
from hungry_crab.miners.inventory import MAX_FILES, InventoryMiner


@contextmanager
def _admitted(parent: Path, files: dict[str, bytes]) -> Iterator[CommittedSnapshot]:
    objects: dict[str, tuple[str, bytes]] = {}

    def add(kind: str, payload: bytes) -> str:
        oid = hashlib.sha1(
            f"{kind} {len(payload)}\0".encode("ascii") + payload, usedforsecurity=False
        ).hexdigest()
        objects[oid] = (kind, payload)
        return oid

    def tree_oid(paths: dict[str, bytes]) -> str:
        children: dict[str, dict[str, bytes]] = {}
        entries: list[tuple[str, bytes]] = []
        for path, payload in paths.items():
            name, sep, rest = path.partition("/")
            if sep:
                children.setdefault(name, {})[rest] = payload
            else:
                entry = b"100644 " + name.encode("ascii") + b"\0"
                entry += bytes.fromhex(add("blob", payload))
                entries.append((name, entry))
        for name, child in children.items():
            entry = b"40000 " + name.encode("ascii") + b"\0"
            entry += bytes.fromhex(tree_oid(child))
            entries.append((name + "/", entry))
        return add("tree", b"".join(entry for _, entry in sorted(entries)))

    root = tree_oid(files)
    commit = add("commit", f"tree {root}\n\nmessage\n".encode("ascii"))

    def read(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        assert limit > 0 and timeout > 0
        return objects[oid]

    with stage_committed_snapshot(
        commit,
        read,
        parent=parent,
        max_commit_bytes=1024,
        max_entries=30,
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


def test_admission_coverage_partitions_nested_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hungry_crab.miners.inventory.MAX_VENDORED_PER_DIR", 1)
    files = {
        "src/main.py": b"print(1)\n",
        ".hg/store": b"metadata",
        "CLAUDE.local.md": b"private",
        "ignored.txt": b"ignored",
        "vendor/a.txt": b"dependency",
        "vendor/nested/b.txt": b"pruned",
    }
    with _admitted(tmp_path, files) as snapshot:
        ctx = MineContext.from_committed_snapshot(snapshot, label="partition")
        ctx.ignore = ["ignored.txt"]
        (ctx.root / "unadmitted.txt").write_text("extra", encoding="utf-8")
        data = InventoryMiner().run(ctx).data
        assert data["admission_coverage"] == {
            "admitted": 6,
            "analyzed": 1,
            "excluded": {
                "ignored": 1,
                "personal": 1,
                "vcs": 1,
                "vendored": 1,
                "vendored-cap": 1,
            },
            "unexplained": 0,
            "complete": True,
        }
        assert "unadmitted.txt" not in data["evidence_files"]


def test_admission_coverage_distinguishes_global_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(MAX_FILES, "normal", 1)
    with _admitted(tmp_path, {"a.py": b"x = 1\n", "b.py": b"x = 2\n"}) as snapshot:
        ctx = MineContext.from_committed_snapshot(snapshot, label="truncated")
        data = InventoryMiner().run(ctx).data
        assert data["admission_coverage"]["unexplained"] == 1
        assert data["admission_coverage"]["complete"] is False
        assert data["coverage"]["healthy"] is False


def test_ordinary_inventory_has_no_admission_coverage(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    ctx = MineContext(root=tmp_path, sha="test", ref="test", label="ordinary")
    data = InventoryMiner().run(ctx).data
    assert "admission_coverage" not in data
    assert data["coverage"]["healthy"] is True
