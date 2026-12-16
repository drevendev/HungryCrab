"""Inert raw tree expansion controls; no repository or filesystem effects."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_traversal import expand_tree


def _oid(payload: bytes) -> str:
    return hashlib.sha1(
        f"tree {len(payload)}\0".encode("ascii") + payload, usedforsecurity=False
    ).hexdigest()


def _entry(mode: bytes, name: bytes, oid: str) -> bytes:
    return mode + b" " + name + b"\0" + bytes.fromhex(oid)


def _shared() -> tuple[str, dict[str, bytes]]:
    leaf = _entry(b"100644", b"file", "1" * 40)
    child = _oid(leaf)
    root = _entry(b"40000", b"a", child) + _entry(b"40000", b"b", child)
    return _oid(root), {child: leaf, _oid(root): root}


def _expand(
    root: str,
    objects: dict[str, bytes],
    *,
    entries: int = 4,
    depth: int = 2,
    reads: int = 3,
    size: int = 1024,
) -> tuple[tuple[str, ...], tuple[str, ...], int, int]:
    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        assert limit > 0 and timeout > 0
        return "tree", objects[oid]

    inventory = expand_tree(
        root,
        reader,
        max_entries=entries,
        max_depth=depth,
        max_tree_reads=reads,
        max_tree_bytes=size,
        timeout_seconds=10,
    )
    return (
        tuple(entry.path for entry in inventory.files),
        inventory.directories,
        inventory.tree_reads,
        inventory.tree_bytes,
    )


def test_shared_subtree_charged_per_path() -> None:
    root, objects = _shared()
    size = len(objects[root]) + 2 * len(next(v for k, v in objects.items() if k != root))
    assert _expand(root, objects, size=size) == (
        ("a/file", "b/file"),
        ("a", "b"),
        3,
        size,
    )
    with pytest.raises(CrabError, match="byte limit"):
        _expand(root, objects, size=size - 1)


def test_entry_limit_counts_directories_and_files() -> None:
    root, objects = _shared()
    with pytest.raises(CrabError, match="entry limit"):
        _expand(root, objects, entries=3)


def test_read_limit_counts_repeated_tree_reads() -> None:
    root, objects = _shared()
    with pytest.raises(CrabError, match="read limit"):
        _expand(root, objects, reads=2)


def test_depth_limit_counts_leaf_path() -> None:
    root, objects = _shared()
    with pytest.raises(CrabError, match="depth limit"):
        _expand(root, objects, depth=1)


def test_shared_empty_subtrees_at_exact_limits() -> None:
    empty = _oid(b"")
    payload = _entry(b"40000", b"a", empty) + _entry(b"40000", b"b", empty)
    root = _oid(payload)
    assert _expand(root, {root: payload, empty: b""}, entries=2, size=len(payload)) == (
        (),
        ("a", "b"),
        3,
        len(payload),
    )


def test_empty_root() -> None:
    root = _oid(b"")
    assert _expand(root, {root: b""}) == ((), (), 1, 0)


def test_wrong_tree_bytes_refused() -> None:
    root, objects = _shared()
    objects[root] = b""
    with pytest.raises(CrabError, match="identity mismatch"):
        _expand(root, objects)


def test_full_path_length_checked_across_trees() -> None:
    leaf = _entry(b"100644", b"b" * 120, "1" * 40)
    child = _oid(leaf)
    payload = _entry(b"40000", b"a" * 120, child)
    root = _oid(payload)
    with pytest.raises(CrabError, match="path or depth limit"):
        _expand(root, {root: payload, child: leaf})


@pytest.mark.parametrize("root", ["--help", "0" * 40, "A" * 40])
def test_bad_root_refused_before_reader(root: str) -> None:
    with pytest.raises(CrabError, match="root identity"):
        _expand(root, {})


def test_wrong_tree_type_refused() -> None:
    root = _oid(b"")

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return "blob", b""

    with pytest.raises(CrabError, match="type mismatch"):
        expand_tree(
            root,
            reader,
            max_entries=1,
            max_depth=1,
            max_tree_reads=1,
            max_tree_bytes=1,
            timeout_seconds=10,
        )


@pytest.mark.parametrize(
    "clock_values",
    [(0.0, 0.0, 10.0), (0.0, 0.0, 0.0, 10.0)],
    ids=["after-read", "during-expansion"],
)
def test_deadline_refused_at_boundary(
    monkeypatch: pytest.MonkeyPatch, clock_values: tuple[float, ...]
) -> None:
    root, objects = _shared()
    ticks = iter(clock_values)
    monkeypatch.setattr(
        "hungry_crab.fetch.strict_traversal.time",
        SimpleNamespace(monotonic=lambda: next(ticks, 10.0)),
    )
    calls: list[str] = []

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        calls.append(oid)
        return "tree", objects[oid]

    with pytest.raises(CrabError, match="deadline"):
        expand_tree(
            root,
            reader,
            max_entries=4,
            max_depth=2,
            max_tree_reads=3,
            max_tree_bytes=1024,
            timeout_seconds=10,
        )
    assert calls == [root]


def test_reader_receives_decreasing_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    root, objects = _shared()
    now = 0.0
    monkeypatch.setattr(
        "hungry_crab.fetch.strict_traversal.time",
        SimpleNamespace(monotonic=lambda: now),
    )
    timeouts: list[float] = []

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        nonlocal now
        timeouts.append(timeout)
        now += 1.0
        return "tree", objects[oid]

    expand_tree(
        root,
        reader,
        max_entries=4,
        max_depth=2,
        max_tree_reads=3,
        max_tree_bytes=1024,
        timeout_seconds=10,
    )
    assert timeouts == [10.0, 9.0, 8.0]


def test_reader_receives_remaining_byte_budget() -> None:
    root, objects = _shared()
    child = next(oid for oid in objects if oid != root)
    root_size = len(objects[root])
    child_size = len(objects[child])
    total = root_size + 2 * child_size
    captures: list[tuple[str, int]] = []

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        captures.append((oid, limit))
        return "tree", objects[oid]

    inventory = expand_tree(
        root,
        reader,
        max_entries=4,
        max_depth=2,
        max_tree_reads=3,
        max_tree_bytes=total,
        timeout_seconds=10,
    )
    assert captures == [(root, total), (child, 2 * child_size), (child, child_size)]
    assert inventory.tree_bytes == total


@pytest.mark.parametrize(
    ("name", "mode", "expected_error"),
    [
        (b".crab.yml", b"100644", None),
        (b"other.yml", b"100644", None),
        (b".CRAB.YML", b"100644", "case alias"),
        (b".crab.yml", b"40000", "not a regular file"),
        (b".CRAB.YML", b"40000", "case alias"),
    ],
)
def test_resolve_control_file_from_raw_tree(
    name: bytes, mode: bytes, expected_error: str | None
) -> None:
    empty = _oid(b"")
    payload = _entry(mode, name, empty if mode == b"40000" else "1" * 40)
    root = _oid(payload)
    objects = {root: payload, empty: b""}

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return "tree", objects[oid]

    inventory = expand_tree(
        root,
        reader,
        max_entries=2,
        max_depth=2,
        max_tree_reads=2,
        max_tree_bytes=1024,
        timeout_seconds=10,
    )
    if expected_error is not None:
        with pytest.raises(CrabError, match=expected_error):
            inventory.resolve_control_file(".crab.yml")
    elif name == b".crab.yml":
        assert inventory.resolve_control_file(".crab.yml") == inventory.files[0]
    else:
        assert inventory.resolve_control_file(".crab.yml") is None


@pytest.mark.parametrize(
    ("parent", "mode", "child_name", "expected_error"),
    [
        (b".crab", b"40000", b"ledger.json", None),
        (b".crab", b"40000", b"other.json", None),
        (b".crab", b"40000", b"LEDGER.JSON", "case alias"),
        (b".CRAB", b"40000", b"ledger.json", "case alias"),
        (b".crab", b"100644", b"ledger.json", "wrong-kind parent"),
        (b"other", b"40000", b"ledger.json", None),
    ],
)
def test_resolve_nested_control_file(
    parent: bytes, mode: bytes, child_name: bytes, expected_error: str | None
) -> None:
    child = _entry(b"100644", child_name, "1" * 40)
    child_oid = _oid(child)
    payload = _entry(mode, parent, child_oid)
    root = _oid(payload)
    objects = {root: payload, child_oid: child}

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return "tree", objects[oid]

    inventory = expand_tree(
        root,
        reader,
        max_entries=2,
        max_depth=2,
        max_tree_reads=2,
        max_tree_bytes=1024,
        timeout_seconds=10,
    )
    if expected_error is not None:
        with pytest.raises(CrabError, match=expected_error):
            inventory.resolve_control_file(".crab/ledger.json")
    elif parent == b".crab" and child_name == b"ledger.json":
        assert inventory.resolve_control_file(".crab/ledger.json") == inventory.files[0]
    else:
        assert inventory.resolve_control_file(".crab/ledger.json") is None
