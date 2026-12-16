"""Admission of exact tree bytes, including directories absent from flattened inventories."""

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_tree import RawTreeEntry, parse_raw_tree

OID = bytes.fromhex("ab" * 20)
EMPTY_TREE = bytes.fromhex("4b825dc642cb6eb9a060e54bf8d69288fbee4904")


def entry(name: bytes, mode: bytes = b"100644", oid: bytes = OID) -> bytes:
    return mode + b" " + name + b"\0" + oid


def test_raw_entries_and_empty_subtree_identity() -> None:
    raw = entry(b"a.txt") + entry(b"a", b"40000", EMPTY_TREE) + entry(b"run", b"100755")
    assert parse_raw_tree(raw, max_entries=3) == (
        RawTreeEntry("a.txt", OID.hex(), "100644", "blob"),
        RawTreeEntry("a", EMPTY_TREE.hex(), "40000", "tree"),
        RawTreeEntry("run", OID.hex(), "100755", "blob"),
    )
    assert parse_raw_tree(b"", max_entries=1) == ()


@pytest.mark.parametrize(
    "mode",
    [b"100664", b"100600", b"040000", b"120000", b"160000", b"1006440", b""],
)
def test_noncanonical_or_unsupported_raw_modes(mode: bytes) -> None:
    with pytest.raises(CrabError):
        parse_raw_tree(entry(b"a", mode), max_entries=1)


@pytest.mark.parametrize(
    "name",
    [b"", b"a/b", b"..", b".git", b"CON.txt", b"a\xff", b"a" * 241],
)
def test_invalid_component(name: bytes) -> None:
    with pytest.raises(CrabError):
        parse_raw_tree(entry(name), max_entries=1)


def test_maximum_component_length_preserves_next_record() -> None:
    name = b"a" * 240
    raw = entry(name) + entry(b"b")
    assert parse_raw_tree(raw, max_entries=2) == (
        RawTreeEntry(name.decode("ascii"), OID.hex(), "100644", "blob"),
        RawTreeEntry("b", OID.hex(), "100644", "blob"),
    )


@pytest.mark.parametrize(
    "raw",
    [
        entry(b"a")[:-1],
        entry(b"a") + b"garbage",
        b"100644 a",
        entry(b"a", oid=b"\0" * 20),
        entry(b"a", oid=b"a" * 32),
    ],
)
def test_invalid_raw_framing(raw: bytes) -> None:
    with pytest.raises(CrabError):
        parse_raw_tree(raw, max_entries=2)


@pytest.mark.parametrize(
    "raw",
    [
        entry(b"Dir", b"40000", EMPTY_TREE) + entry(b"dir", b"40000", EMPTY_TREE),
        entry(b"Dir", b"40000", EMPTY_TREE) + entry(b"dir"),
        entry(b"a") + entry(b"a"),
    ],
)
def test_raw_directory_and_file_collisions(raw: bytes) -> None:
    with pytest.raises(CrabError, match="colliding"):
        parse_raw_tree(raw, max_entries=2)


def test_git_directory_order_is_not_plain_filename_order() -> None:
    raw = entry(b"a", b"40000", EMPTY_TREE) + entry(b"a.txt")
    with pytest.raises(CrabError, match="entry order"):
        parse_raw_tree(raw, max_entries=2)


def test_entry_limit_counts_directories() -> None:
    raw = entry(b"a", b"40000", EMPTY_TREE) + entry(b"b")
    with pytest.raises(CrabError, match="entry limit"):
        parse_raw_tree(raw, max_entries=1)
    with pytest.raises(ValueError):
        parse_raw_tree(b"", max_entries=0)
    with pytest.raises(ValueError):
        parse_raw_tree(b"", max_entries=True)
