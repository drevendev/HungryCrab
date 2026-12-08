"""Synthetic commit-header vectors for the strict root binding."""

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_commit import parse_commit_root

ROOT = b"4b825dc642cb6eb9a060e54bf8d69288fbee4904"
TREE = b"tree " + ROOT + b"\n"
IDENTITIES = (
    b"author Test <test@example.invalid> 0 +0000\n"
    b"committer Test <test@example.invalid> 0 +0000\n"
)


@pytest.mark.parametrize(
    "extra_headers",
    [
        b"",
        b"parent " + b"a" * 40 + b"\n",
        b"gpgsig -----BEGIN SIGNATURE-----\n tree not-a-header\n -----END SIGNATURE-----\n",
    ],
)
def test_unique_first_tree(extra_headers: bytes) -> None:
    payload = TREE + IDENTITIES + extra_headers + b"\nmessage\ntree " + b"b" * 40 + b"\n"
    assert parse_commit_root(payload) == ROOT.decode("ascii")


def test_binary_message_is_not_a_header() -> None:
    assert parse_commit_root(TREE + IDENTITIES + b"\n\xff\x00") == ROOT.decode("ascii")


@pytest.mark.parametrize(
    "payload",
    [
        TREE + TREE + IDENTITIES + b"\nmessage",
        TREE + IDENTITIES + b"tree " + b"b" * 40 + b"\n\nmessage",
        TREE + IDENTITIES + b"tree\n\nmessage",
        TREE + b" continued\n" + IDENTITIES + b"\nmessage",
        TREE + IDENTITIES + b"tree\t" + ROOT + b"\n\nmessage",
        TREE + IDENTITIES + b"x bad\x00header\n\nmessage",
        TREE + IDENTITIES + b"x bad\rheader\n\nmessage",
        IDENTITIES + TREE + b"\nmessage",
        b"tree " + b"0" * 40 + b"\n\nmessage",
        b"tree " + ROOT.upper() + b"\n\nmessage",
        b"tree " + ROOT[:-1] + b"\n\nmessage",
        b"tree " + ROOT + b" \n\nmessage",
        b"tree " + ROOT + b"\r\n\nmessage",
        TREE + IDENTITIES + b"message",
        b"\n\nmessage",
        b"",
    ],
)
def test_invalid_or_ambiguous_binding(payload: bytes) -> None:
    with pytest.raises(CrabError, match="strict Git commit"):
        parse_commit_root(payload)
