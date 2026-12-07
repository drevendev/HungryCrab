"""Pinned Git object vectors; no prey or external process required."""

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_object import verify_object_identity

EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
BINARY_BLOB = "bdd3ef613520b6c44d32304e7a6ca0c6ca4eafa6"
BINARY_BYTES = bytes.fromhex("00fffe0d0a")
COMMIT_BYTES = (
    b"tree 4b825dc642cb6eb9a060e54bf8d69288fbee4904\n"
    b"author Test <test@example.invalid> 0 +0000\n"
    b"committer Test <test@example.invalid> 0 +0000\n\nSynthetic\n"
)
COMMIT_OID = "f82d685766eac8732bf5ea3723e75b4818632bde"


@pytest.mark.parametrize(
    ("payload", "oid", "kind"),
    [
        (b"", EMPTY_BLOB, "blob"),
        (b"", EMPTY_TREE, "tree"),
        (BINARY_BYTES, BINARY_BLOB, "blob"),
        (COMMIT_BYTES, COMMIT_OID, "commit"),
    ],
)
def test_exact_object_identity(payload: bytes, oid: str, kind: str) -> None:
    verify_object_identity(payload, expected_oid=oid, expected_kind=kind, actual_kind=kind)


@pytest.mark.parametrize("payload", [bytes.fromhex("00fffe0d0b"), BINARY_BYTES[:-1]])
def test_wrong_bytes_refused(payload: bytes) -> None:
    with pytest.raises(CrabError, match="identity mismatch"):
        verify_object_identity(
            payload, expected_oid=BINARY_BLOB, expected_kind="blob", actual_kind="blob"
        )


def test_object_type_is_part_of_identity() -> None:
    with pytest.raises(CrabError, match="type mismatch"):
        verify_object_identity(
            b"", expected_oid=EMPTY_BLOB, expected_kind="blob", actual_kind="tree"
        )
    with pytest.raises(CrabError, match="identity mismatch"):
        verify_object_identity(
            b"", expected_oid=EMPTY_BLOB, expected_kind="tree", actual_kind="tree"
        )
    with pytest.raises(CrabError, match="unsupported type"):
        verify_object_identity(
            b"", expected_oid=EMPTY_BLOB, expected_kind="tag", actual_kind="tag"
        )


@pytest.mark.parametrize("oid", ["0" * 40, "a" * 64, EMPTY_BLOB.upper(), EMPTY_BLOB + "\n"])
def test_invalid_oid_refused(oid: str) -> None:
    with pytest.raises(CrabError, match="unsupported identity"):
        verify_object_identity(b"", expected_oid=oid, expected_kind="blob", actual_kind="blob")
