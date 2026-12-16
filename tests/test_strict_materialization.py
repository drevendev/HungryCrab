"""Inert synthetic Git objects; no donor acquisition or execution."""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch import strict_materialization
from hungry_crab.fetch.strict_materialization import stage_snapshot


def _oid(kind: str, payload: bytes) -> str:
    return hashlib.sha1(
        f"{kind} {len(payload)}\0".encode("ascii") + payload, usedforsecurity=False
    ).hexdigest()


def _entry(mode: bytes, name: bytes, oid: str) -> bytes:
    return mode + b" " + name + b"\0" + bytes.fromhex(oid)


def _fixture() -> tuple[str, dict[str, tuple[str, bytes]], str]:
    blob = _oid("blob", b"abc")
    empty_blob = _oid("blob", b"")
    empty_tree = _oid("tree", b"")
    child = _entry(b"100755", b"file", blob)
    child_oid = _oid("tree", child)
    tree = (
        _entry(b"40000", b"a", child_oid)
        + _entry(b"40000", b"b", child_oid)
        + _entry(b"40000", b"empty", empty_tree)
        + _entry(b"100644", b"zero", empty_blob)
    )
    root = _oid("tree", tree)
    return (
        root,
        {
            root: ("tree", tree),
            child_oid: ("tree", child),
            empty_tree: ("tree", b""),
            blob: ("blob", b"abc"),
            empty_blob: ("blob", b""),
        },
        blob,
    )


def test_staging_exact_expanded_budget_and_cleanup(tmp_path: Path) -> None:
    root, objects, blob = _fixture()
    calls: list[tuple[str, int]] = []

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        assert timeout > 0
        calls.append((oid, limit))
        return objects[oid]

    with stage_snapshot(
        root,
        reader,
        parent=tmp_path,
        max_entries=6,
        max_depth=2,
        max_tree_reads=4,
        max_tree_bytes=1024,
        max_file_bytes=6,
        timeout_seconds=10,
    ) as snapshot:
        assert snapshot.file_bytes == 6
        assert (snapshot.root / "a/file").read_bytes() == b"abc"
        assert (snapshot.root / "b/file").read_bytes() == b"abc"
        assert (snapshot.root / "empty").is_dir()
        assert (snapshot.root / "zero").read_bytes() == b""
        assert [limit for oid, limit in calls if oid == blob] == [6, 3]
        assert [entry.mode for entry in snapshot.inventory.files].count("100755") == 2
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["budget", "identity", "type", "reader"])
def test_failed_staging_not_exposed_and_cleaned(tmp_path: Path, failure: str) -> None:
    root, objects, blob = _fixture()
    reads = 0

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        nonlocal reads
        if oid == blob:
            reads += 1
            if reads == 2:
                if failure == "identity":
                    return "blob", b"bad"
                if failure == "type":
                    return "tree", b"abc"
                if failure == "reader":
                    raise CrabError("reader refused")
        return objects[oid]

    with (
        pytest.raises(CrabError, match=r"byte limit|identity mismatch|type mismatch|refused"),
        stage_snapshot(
            root,
            reader,
            parent=tmp_path,
            max_entries=6,
            max_depth=2,
            max_tree_reads=4,
            max_tree_bytes=1024,
            max_file_bytes=5 if failure == "budget" else 6,
            timeout_seconds=10,
        ),
    ):
        pytest.fail("partial snapshot was exposed")
    assert reads == 2
    assert not list(tmp_path.iterdir())


def test_cleanup_after_consumer_failure(tmp_path: Path) -> None:
    root, objects, _ = _fixture()

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return objects[oid]

    with (
        pytest.raises(RuntimeError, match="consumer refused"),
        stage_snapshot(
            root,
            reader,
            parent=tmp_path,
            max_entries=6,
            max_depth=2,
            max_tree_reads=4,
            max_tree_bytes=1024,
            max_file_bytes=6,
            timeout_seconds=10,
        ),
    ):
        raise RuntimeError("consumer refused")
    assert not list(tmp_path.iterdir())


def test_deadline_after_blob_read_cleans_partial_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, objects, blob = _fixture()
    now = 100.0
    reads = 0

    def clock() -> float:
        return now

    monkeypatch.setattr(strict_materialization, "time", SimpleNamespace(monotonic=clock))

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        nonlocal now, reads
        if oid == blob:
            reads += 1
            if reads == 2:
                now += timeout
        return objects[oid]

    with (
        pytest.raises(CrabError, match="strict snapshot exceeds its deadline"),
        stage_snapshot(
            root,
            reader,
            parent=tmp_path,
            max_entries=6,
            max_depth=2,
            max_tree_reads=4,
            max_tree_bytes=1024,
            max_file_bytes=6,
            timeout_seconds=10,
        ),
    ):
        pytest.fail("expired snapshot was exposed")
    assert reads == 2
    assert not list(tmp_path.iterdir())


def test_filesystem_failure_cleans_partial_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, objects, _ = _fixture()
    original_open = Path.open
    writes = 0

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return objects[oid]

    def open_or_fail(path: Path, mode: str) -> BinaryIO:
        nonlocal writes
        assert mode == "xb"
        if path.parent.name == "b":
            assert writes >= 1
            raise OSError("synthetic filesystem refusal")
        writes += 1
        return original_open(path, "xb")

    monkeypatch.setattr(Path, "open", open_or_fail)
    with (
        pytest.raises(OSError, match="synthetic filesystem refusal"),
        stage_snapshot(
            root,
            reader,
            parent=tmp_path,
            max_entries=6,
            max_depth=2,
            max_tree_reads=4,
            max_tree_bytes=1024,
            max_file_bytes=6,
            timeout_seconds=10,
        ),
    ):
        pytest.fail("incomplete snapshot was exposed")
    assert writes >= 1
    assert not list(tmp_path.iterdir())


def test_read_control_file_uses_admitted_identity(tmp_path: Path) -> None:
    root, objects, _ = _fixture()

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return objects[oid]

    with stage_snapshot(
        root,
        reader,
        parent=tmp_path,
        max_entries=6,
        max_depth=2,
        max_tree_reads=4,
        max_tree_bytes=1024,
        max_file_bytes=6,
        timeout_seconds=10,
    ) as snapshot:
        assert snapshot.read_control_file("a/file", max_bytes=3) == b"abc"
        assert snapshot.read_control_file("zero", max_bytes=1) == b""
        (snapshot.root / "unadmitted").write_bytes(b"not committed")
        assert snapshot.read_control_file("unadmitted", max_bytes=100) is None
        with pytest.raises(CrabError, match="case alias"):
            snapshot.read_control_file("A/file", max_bytes=3)
        with pytest.raises(CrabError, match="not a regular file"):
            snapshot.read_control_file("empty", max_bytes=3)
        with pytest.raises(CrabError, match="byte limit"):
            snapshot.read_control_file("a/file", max_bytes=2)
        with pytest.raises(ValueError, match="positive integer"):
            snapshot.read_control_file("a/file", max_bytes=0)
        (snapshot.root / "a/file").write_bytes(b"xyz")
        with pytest.raises(CrabError, match="identity mismatch"):
            snapshot.read_control_file("a/file", max_bytes=3)
        (snapshot.root / "a/file").unlink()
        with pytest.raises(CrabError, match="not a regular file"):
            snapshot.read_control_file("a/file", max_bytes=3)
