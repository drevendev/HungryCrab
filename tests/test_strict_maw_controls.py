"""Synthetic admitted controls; no provider acquisition or donor execution."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_materialization import StrictSnapshot
from hungry_crab.fetch.strict_traversal import TreeInventory
from hungry_crab.fetch.strict_tree import StrictTreeEntry
from hungry_crab.ledger import Ledger
from hungry_crab.maw import MawConfig
from hungry_crab.strict_maw_controls import load_strict_maw_controls


def _snapshot(
    root: Path, files: dict[str, bytes], *, directories: tuple[str, ...] = ()
) -> StrictSnapshot:
    root.mkdir()
    entries: list[StrictTreeEntry] = []
    parents = set(directories)
    for name, payload in files.items():
        relative = Path(name)
        parents.update(part.as_posix() for part in relative.parents if part != Path())
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        oid = hashlib.sha1(
            f"blob {len(payload)}\0".encode("ascii") + payload, usedforsecurity=False
        ).hexdigest()
        entries.append(StrictTreeEntry(name, oid, "100644"))
    for name in parents:
        (root / name).mkdir(parents=True, exist_ok=True)
    return StrictSnapshot(
        root,
        TreeInventory(tuple(entries), tuple(sorted(parents)), 0, 0),
        sum(map(len, files.values())),
    )


def test_repo_controls_use_admitted_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = _snapshot(
        tmp_path / "stage",
        {
            ".crab.yml": b"license: MIT\nledger: repo\n",
            ".crab/ledger.json": b'{"entries": [], "meals": [], "maw": "committed-maw"}',
        },
    )

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("ordinary control loader called")

    monkeypatch.setattr(MawConfig, "load", unexpected)
    monkeypatch.setattr(Ledger, "load", unexpected)
    config, ledger = load_strict_maw_controls(
        snapshot, maw_label="logical-maw", max_ledger_bytes=1024
    )
    assert config.license == "MIT"
    assert config.ledger == "repo"
    assert ledger.maw == "committed-maw"
    assert ledger.path is None
    assert ledger.save() is None


def test_absent_controls_ignore_unadmitted_files_and_stage_names(tmp_path: Path) -> None:
    for name in ("first", "second"):
        snapshot = _snapshot(tmp_path / name, {})
        (snapshot.root / ".crab.yml").write_bytes(b"ledger: cache\n")
        (snapshot.root / ".crab").mkdir()
        (snapshot.root / ".crab/ledger.json").write_bytes(b"not json")
        config, ledger = load_strict_maw_controls(
            snapshot, maw_label="logical-maw", max_ledger_bytes=1024
        )
        assert not config.exists
        assert config.ledger == "repo"
        assert ledger.maw == "logical-maw"
        assert not ledger.entries
        assert ledger.path is None


@pytest.mark.parametrize("mode", ["none", "cache"])
def test_non_repo_modes_do_not_parse_ledger(tmp_path: Path, mode: str) -> None:
    snapshot = _snapshot(
        tmp_path / "stage",
        {
            ".crab.yml": f"ledger: {mode}\n".encode(),
            ".crab/ledger.json": b"not json",
        },
    )
    if mode == "cache":
        with pytest.raises(CrabError, match=r"^LEDGER_MODE_NOT_ADMITTED$"):
            load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)
    else:
        config, ledger = load_strict_maw_controls(
            snapshot, maw_label="logical", max_ledger_bytes=1024
        )
        assert config.ledger == "none"
        assert not ledger.entries
        assert ledger.path is None


@pytest.mark.parametrize(
    "policy",
    [
        b"mode: private-canary",
        b"private-canary: [",
        b"null",
        b"\xff",
        b"ledger: repo\nledger: none",
        b"license: !!int ''",
        b"license: !!float ''",
        b"license: !!timestamp 'not-a-date'",
    ],
)
def test_invalid_policy_is_sanitized(tmp_path: Path, policy: bytes) -> None:
    snapshot = _snapshot(tmp_path / "stage", {".crab.yml": policy})
    with pytest.raises(CrabError, match=r"^MAW_CONTROL_INVALID$") as exc:
        load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)
    assert exc.value.__context__ is None
    assert exc.value.__cause__ is None


def test_valid_tagged_policy_uses_admitted_bytes(tmp_path: Path) -> None:
    snapshot = _snapshot(
        tmp_path / "stage", {".crab.yml": b"license: !!str MIT\nledger: none\n"}
    )
    config, ledger = load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)
    assert config.license == "MIT"
    assert config.ledger == "none"
    assert not ledger.entries
    assert ledger.path is None


@pytest.mark.parametrize("policy", [b"", b"# comment only\n"])
def test_present_empty_policy_uses_ordinary_defaults(tmp_path: Path, policy: bytes) -> None:
    snapshot = _snapshot(tmp_path / "stage", {".crab.yml": policy})
    config, ledger = load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)
    assert config.exists
    assert config.ledger == "repo"
    assert ledger.maw == "logical"


@pytest.mark.parametrize("raw", [b"", b'{"schema":"private-canary"}'])
def test_invalid_repo_ledger_is_not_absent(tmp_path: Path, raw: bytes) -> None:
    snapshot = _snapshot(tmp_path / "stage", {".crab/ledger.json": raw})
    with pytest.raises(CrabError, match=r"^LEDGER_CONTROL_INVALID$"):
        load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)


def test_refuse_tampered_policy(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "stage", {".crab.yml": b"ledger: repo\n"})
    (snapshot.root / ".crab.yml").write_bytes(b"ledger: none\n")
    with pytest.raises(CrabError, match="identity mismatch"):
        load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)


def test_refuse_case_alias(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "stage", {".CRAB.YML": b"ledger: none\n"})
    with pytest.raises(CrabError, match="case alias"):
        load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)


def test_refuse_wrong_kind(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "stage", {}, directories=(".crab/ledger.json", ".crab"))
    with pytest.raises(CrabError, match="not a regular file"):
        load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1024)


def test_refuse_oversized_ledger(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path / "stage", {".crab/ledger.json": b"{}"})
    with pytest.raises(CrabError, match="byte limit"):
        load_strict_maw_controls(snapshot, maw_label="logical", max_ledger_bytes=1)
