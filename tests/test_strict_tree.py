"""Synthetic records exercise admission without executing prey or creating unsafe paths."""

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_tree import StrictTreeEntry, parse_strict_tree

OID = b"a" * 40


def record(path: bytes, mode: bytes = b"100644", kind: bytes = b"blob", oid: bytes = OID) -> bytes:
    return mode + b" " + kind + b" " + oid + b"\t" + path + b"\0"


def test_regular_records_preserve_identity() -> None:
    raw = record(b"src/a.py") + record(b"src/Script file", b"100755")
    assert parse_strict_tree(raw, max_entries=2) == (
        StrictTreeEntry("src/a.py", OID.decode(), "100644"),
        StrictTreeEntry("src/Script file", OID.decode(), "100755"),
    )
    assert parse_strict_tree(b"", max_entries=1) == ()


@pytest.mark.parametrize(
    "raw",
    [
        record(b"a")[:-1],
        b"\0",
        record(b"a", b"120000"),
        record(b"a", b"160000", b"commit"),
        record(b"a", b"040000", b"tree"),
        record(b"a", oid=b"0" * 40),
        record(b"a", oid=b"b" * 64),
        record(b"a", oid=b"G" * 40),
        record(b"a") + b"\0",
    ],
)
def test_malformed_or_unsupported_objects(raw: bytes) -> None:
    with pytest.raises(CrabError):
        parse_strict_tree(raw, max_entries=10)


@pytest.mark.parametrize(
    "path",
    [
        b"",
        b"/absolute",
        b"a//b",
        b"a/../b",
        b"a/./b",
        b"a/",
        b".GiT/config",
        b"nested/.git/x",
        b"a\\b",
        b"C:drive",
        b"file:stream",
        b"CON.txt",
        b"com1",
        b"LPT9.log",
        b"NUL .txt",
        b"trailing.",
        b"trailing ",
        b" leading",
        b"short~1",
        b"control\tfile",
        b"invalid\xff",
        b"unicode\xc3\xa9",
        b"a" * 241,
    ],
)
def test_nonportable_paths_are_refused(path: bytes) -> None:
    with pytest.raises(CrabError):
        parse_strict_tree(record(path), max_entries=1)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (b"a", b"a"),
        (b"A", b"a"),
        (b"Dir/a", b"dir/b"),
        (b"dir/a", b"DIR"),
        (b"dir", b"dir/a"),
        (b"A/b/c", b"a/b/d"),
    ],
)
def test_collisions_at_any_path_prefix(first: bytes, second: bytes) -> None:
    with pytest.raises(CrabError, match="colliding"):
        parse_strict_tree(record(first) + record(second), max_entries=2)


def test_entry_limit_and_invalid_bound() -> None:
    with pytest.raises(CrabError, match="entry limit"):
        parse_strict_tree(record(b"a") + record(b"b"), max_entries=1)
    with pytest.raises(ValueError):
        parse_strict_tree(b"", max_entries=0)
    with pytest.raises(ValueError):
        parse_strict_tree(b"", max_entries=True)
