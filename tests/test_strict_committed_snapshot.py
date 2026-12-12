"""Synthetic Git objects exercising the committed snapshot admission boundary."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from hungry_crab import digest as digest_module
from hungry_crab.compare import CompareOptions, compare_admitted_digests
from hungry_crab.compare import candidates as candidates_module
from hungry_crab.compare.candidates import Side
from hungry_crab.digest import (
    DigestOptions,
    DigestResult,
    read_admitted_inventory,
    run_admitted_digest,
)
from hungry_crab.digest_integrity import digest_integrity_errors
from hungry_crab.errors import CrabError, UsageError
from hungry_crab.feeder import _check_digest
from hungry_crab.fetch import strict_committed_snapshot
from hungry_crab.fetch.strict_committed_snapshot import stage_committed_snapshot


def _oid(kind: str, payload: bytes) -> str:
    return hashlib.sha1(
        f"{kind} {len(payload)}\0".encode("ascii") + payload, usedforsecurity=False
    ).hexdigest()


def _objects(payload: bytes = b"pinned") -> tuple[str, str, dict[str, tuple[str, bytes]]]:
    blob = _oid("blob", payload)
    tree = b"100644 file\0" + bytes.fromhex(blob)
    root = _oid("tree", tree)
    commit = f"tree {root}\n\nmessage\n".encode("ascii")
    pinned = _oid("commit", commit)
    return (
        pinned,
        root,
        {
            pinned: ("commit", commit),
            root: ("tree", tree),
            blob: ("blob", payload),
        },
    )


def test_commit_binds_root_and_bytes(tmp_path: Path) -> None:
    pinned, root, objects = _objects()
    calls: list[str] = []

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        calls.append(oid)
        assert limit > 0 and timeout > 0
        return objects[oid]

    with stage_committed_snapshot(
        pinned,
        reader,
        parent=tmp_path,
        max_commit_bytes=len(objects[pinned][1]),
        max_entries=1,
        max_depth=1,
        max_tree_reads=1,
        max_tree_bytes=1024,
        max_file_bytes=6,
        timeout_seconds=10,
    ) as admitted:
        assert admitted.commit_oid == pinned
        assert admitted.root_oid == root
        assert admitted.snapshot.file_bytes == 6
        assert (admitted.snapshot.root / "file").read_bytes() == b"pinned"
        assert not (admitted.snapshot.root / ".git").exists()
        assert calls[:2] == [pinned, root]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["type", "hash", "limit", "duplicate_tree"])
def test_bad_commit_never_reads_tree(tmp_path: Path, failure: str) -> None:
    pinned, root, objects = _objects()
    kind, payload = objects[pinned]
    limit = len(payload)
    if failure == "type":
        kind = "blob"
    elif failure == "hash":
        payload += b"changed"
        limit = len(payload)
    elif failure == "limit":
        limit -= 1
    else:
        payload = f"tree {root}\ntree {root}\n\nmessage\n".encode("ascii")
        pinned = _oid("commit", payload)
        limit = len(payload)

    calls: list[str] = []

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        calls.append(oid)
        return kind, payload

    with (
        pytest.raises(CrabError, match=r"type mismatch|identity mismatch|byte limit|multiple tree"),
        stage_committed_snapshot(
            pinned,
            reader,
            parent=tmp_path,
            max_commit_bytes=limit,
            max_entries=1,
            max_depth=1,
            max_tree_reads=1,
            max_tree_bytes=1024,
            max_file_bytes=6,
            timeout_seconds=10,
        ),
    ):
        pytest.fail("invalid commit was admitted")
    assert calls == [pinned]
    assert not list(tmp_path.iterdir())


def test_commit_time_is_charged_to_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pinned, root, objects = _objects()
    now = 100.0
    calls: list[str] = []

    def clock() -> float:
        return now

    monkeypatch.setattr(strict_committed_snapshot, "time", SimpleNamespace(monotonic=clock))

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        nonlocal now
        calls.append(oid)
        if oid == pinned:
            now += 8
        elif oid == root:
            assert 0 < timeout <= 2
            now += 2
        return objects[oid]

    with (
        pytest.raises(CrabError, match="strict committed snapshot exceeds its deadline"),
        stage_committed_snapshot(
            pinned,
            reader,
            parent=tmp_path,
            max_commit_bytes=1024,
            max_entries=1,
            max_depth=1,
            max_tree_reads=1,
            max_tree_bytes=1024,
            max_file_bytes=6,
            timeout_seconds=10,
        ),
    ):
        pytest.fail("expired commit/tree was admitted")
    assert calls == [pinned, root]
    assert not list(tmp_path.iterdir())


def test_admitted_digest_private_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pinned, root, objects = _objects()

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return objects[oid]

    def unexpected_acquisition(*args: object, **kwargs: object) -> None:
        pytest.fail("admitted digest must not prepare a live context")

    monkeypatch.setattr(digest_module, "prepare_context", unexpected_acquisition)
    shared = tmp_path / "shared"
    shared.mkdir()
    sentinel = shared / "manifest.json"
    sentinel.write_bytes(b"ordinary cache sentinel")
    with stage_committed_snapshot(
        pinned,
        reader,
        parent=tmp_path,
        max_commit_bytes=1024,
        max_entries=1,
        max_depth=1,
        max_tree_reads=1,
        max_tree_bytes=1024,
        max_file_bytes=6,
        timeout_seconds=10,
    ) as admitted:
        first = run_admitted_digest(
            admitted,
            DigestOptions(out=tmp_path / "first", miners=["inventory"], cache_root=shared),
            label="pinned",
        )
        second = run_admitted_digest(
            admitted,
            DigestOptions(out=tmp_path / "second", miners=["inventory"], cache_root=shared),
            label="pinned",
        )
        assert not first.cached and not second.cached
        assert first.out_dir != second.out_dir
        assert first.manifest["admission_identity"] == {
            "commit_oid": pinned,
            "root_oid": root,
            "admitted": 1,
        }
        assert second.manifest["admission_identity"] == first.manifest["admission_identity"]
        assert first.manifest["admission_coverage"]["unexplained"] == 0
        assert first.manifest_path.is_file()
        assert second.manifest_path.is_file()

        # An omitted producer is empty, but an unreceipted member is not evidence.
        assert first.admitted_json_sha256 is not None
        assert "traits.json" not in first.admitted_json_sha256
        traits_path = first.out_dir / "traits.json"
        assert not traits_path.exists()
        assert Side.load_admitted(first).traits == {}
        traits_path.write_text('{"traits": {"has_precommit": true}}', encoding="utf-8")
        with pytest.raises(CrabError, match=r"unexpected admitted JSON member: traits\.json"):
            Side.load_admitted(first)
        traits_path.unlink()
        assert Side.load_admitted(first).traits == {}
        assert Side.load_admitted(second).traits == {}
        with pytest.raises(CrabError, match="complete admitted producer set"):
            compare_admitted_digests(first, second)
        before = first.manifest_path.read_bytes()
        with pytest.raises(UsageError, match="must not already exist"):
            run_admitted_digest(admitted, DigestOptions(out=first.out_dir), label="pinned")
        assert first.manifest_path.read_bytes() == before
        with pytest.raises(UsageError, match="separate"):
            run_admitted_digest(
                admitted,
                DigestOptions(out=admitted.snapshot.root / "output"),
                label="pinned",
            )
        with pytest.raises(UsageError, match="fresh private"):
            run_admitted_digest(admitted, DigestOptions(), label="pinned")
        assert sentinel.read_bytes() == b"ordinary cache sentinel"
        assert not (admitted.snapshot.root / "output").exists()


@pytest.mark.parametrize("cleanup_denied", [False, True])
def test_admitted_digest_failure_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cleanup_denied: bool
) -> None:
    pinned, _, objects = _objects()

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return objects[oid]

    def contents(directory: Path) -> dict[str, bytes]:
        return {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}

    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "manifest.json").write_bytes(b"ordinary cache sentinel")
    failed = tmp_path / "failed"

    def fail_manifest(*args: object, **kwargs: object) -> None:
        assert contents(failed)
        assert not (failed / "manifest.json").exists()
        raise RuntimeError("synthetic manifest failure")

    def denied_cleanup(path: Path, *, ignore_errors: bool = False) -> None:
        assert path == failed
        assert ignore_errors

    with stage_committed_snapshot(
        pinned,
        reader,
        parent=tmp_path,
        max_commit_bytes=1024,
        max_entries=1,
        max_depth=1,
        max_tree_reads=1,
        max_tree_bytes=1024,
        max_file_bytes=6,
        timeout_seconds=10,
    ) as admitted:
        sibling = run_admitted_digest(
            admitted,
            DigestOptions(out=tmp_path / "sibling", miners=["inventory"], cache_root=shared),
            label="pinned",
        )
        sibling_before = contents(sibling.out_dir)
        shared_before = contents(shared)
        options = DigestOptions(out=failed, miners=["inventory"], cache_root=shared)
        with monkeypatch.context() as patch:
            patch.setattr(digest_module, "build_manifest", fail_manifest)
            if cleanup_denied:
                patch.setattr(digest_module.shutil, "rmtree", denied_cleanup)
            with pytest.raises(RuntimeError, match="synthetic manifest failure"):
                run_admitted_digest(admitted, options, label="pinned")

        assert contents(sibling.out_dir) == sibling_before
        assert contents(shared) == shared_before
        assert not (failed / "manifest.json").exists()
        if cleanup_denied:
            assert contents(failed)
            partial = contents(failed)
            with pytest.raises(UsageError, match="must not already exist"):
                run_admitted_digest(admitted, options, label="pinned")
            assert contents(failed) == partial
        else:
            assert not failed.exists()


def test_admitted_digest_refuses_existing_output_symlink(tmp_path: Path) -> None:
    pinned, _, objects = _objects()

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return objects[oid]

    target = tmp_path / "target"
    target.mkdir()
    sentinel = target / "sentinel"
    sentinel.write_bytes(b"untouched")
    link = tmp_path / "output"
    try:
        link.symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks unavailable")

    with stage_committed_snapshot(
        pinned,
        reader,
        parent=tmp_path,
        max_commit_bytes=1024,
        max_entries=1,
        max_depth=1,
        max_tree_reads=1,
        max_tree_bytes=1024,
        max_file_bytes=6,
        timeout_seconds=10,
    ) as admitted:
        with pytest.raises(UsageError, match="must not already exist"):
            run_admitted_digest(admitted, DigestOptions(out=link), label="pinned")
        assert link.is_symlink()
        assert sentinel.read_bytes() == b"untouched"
        assert set(target.iterdir()) == {sentinel}


def test_full_admitted_pair_passes_feeder_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prey_oid, _, prey_objects = _objects()
    maw_oid, _, maw_objects = _objects(b"target")
    objects = {**prey_objects, **maw_objects}

    def reader(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        return objects[oid]

    def unexpected_acquisition(*args: object, **kwargs: object) -> None:
        pytest.fail("the admitted pair must not acquire a live context")

    monkeypatch.setattr(digest_module, "prepare_context", unexpected_acquisition)
    monkeypatch.setattr(candidates_module, "GitRunner", unexpected_acquisition)
    with (
        stage_committed_snapshot(
            prey_oid,
            reader,
            parent=tmp_path,
            max_commit_bytes=1024,
            max_entries=1,
            max_depth=1,
            max_tree_reads=1,
            max_tree_bytes=1024,
            max_file_bytes=6,
            timeout_seconds=10,
        ) as prey,
        stage_committed_snapshot(
            maw_oid,
            reader,
            parent=tmp_path,
            max_commit_bytes=1024,
            max_entries=1,
            max_depth=1,
            max_tree_reads=1,
            max_tree_bytes=1024,
            max_file_bytes=6,
            timeout_seconds=10,
        ) as maw,
    ):
        prey_digest = run_admitted_digest(
            prey, DigestOptions(out=tmp_path / "prey-digest"), label="prey"
        )
        maw_digest = run_admitted_digest(
            maw, DigestOptions(out=tmp_path / "maw-digest"), label="maw"
        )
        for digest, snapshot in ((prey_digest, prey), (maw_digest, maw)):
            manifest = _check_digest(digest.out_dir, allow_loss=False, admitted_snapshot=snapshot)
            assert manifest == digest.manifest
            assert not digest_integrity_errors(digest.out_dir, manifest)
            assert manifest["prey"]["sha"] == snapshot.commit_oid
            wiki = json.loads((digest.out_dir / "wiki.json").read_text(encoding="utf-8"))
            assert wiki["available"] is False
            assert wiki["page_count"] == 0
            inventory = digest.out_dir / "inventory.json"
            raw = inventory.read_bytes()
            assert digest.admitted_inventory_sha256 == hashlib.sha256(raw).hexdigest()
            selected = read_admitted_inventory(digest)
            assert selected["evidence_files"] == ["file"]
            assert set(selected["evidence_lines"]) == {"file"}
            side = Side.load_admitted(digest)
            assert side.sha == snapshot.commit_oid
            assert side.root is None
            assert side.find_files("*") == ["file"]
            assert side.inventory == selected
            assert side.evidence("file").path == "file"
            for invalid in ("fake", "", "../file", "File", "file/child"):
                with pytest.raises(CrabError, match="outside the admitted inventory"):
                    side.evidence(invalid)

            # A later miner or caller must not expand the sealed selection.
            side.inventory["evidence_files"] = ["file", "fake"]
            with pytest.raises(CrabError, match="outside the admitted inventory"):
                side.evidence("fake")
            side.inventory["evidence_files"] = ["file"]

            # Workflow paths can come directly from miner data, not find_files.
            side.ci = {"workflows": [{"path": "fake", "matrix": True}]}
            with pytest.raises(CrabError, match="outside the admitted inventory"):
                candidates_module._workflow_evidence(side, "matrix")
            side.ci = {"workflows": [{"path": "file", "matrix": True}]}
            assert candidates_module._workflow_evidence(side, "matrix")[0].path == "file"

            legacy = Side(label="legacy", sha=snapshot.commit_oid, url=None, root=None)
            assert legacy.evidence("unselected").path == "unselected"

            # Preserve file size and all manifest identities while substituting
            # the evidence path and line-map key in the private artifact.
            substituted = raw.replace(b'"file"', b'"fake"')
            assert len(substituted) == len(raw) and substituted != raw
            inventory.write_bytes(substituted)
            assert not digest_integrity_errors(digest.out_dir, manifest)
            with pytest.raises(CrabError, match="inventory byte identity mismatch"):
                read_admitted_inventory(digest)
            with pytest.raises(CrabError, match="inventory byte identity mismatch"):
                Side.load_admitted(digest)
            inventory.write_bytes(raw)
            assert read_admitted_inventory(digest) == selected

            # Keep JSON valid and byte length unchanged while changing a scoring input.
            traits_path = digest.out_dir / "traits.json"
            original_traits = traits_path.read_bytes()
            substituted_traits = original_traits.replace(b'"traits"', b'"fraits"', 1)
            assert substituted_traits != original_traits
            assert len(substituted_traits) == len(original_traits)
            assert not digest_integrity_errors(digest.out_dir, manifest)
            traits_path.write_bytes(substituted_traits)
            assert not digest_integrity_errors(digest.out_dir, manifest)
            with pytest.raises(CrabError, match=r"JSON byte identity mismatch: traits\.json"):
                Side.load_admitted(digest)
            traits_path.unlink()
            with pytest.raises(CrabError, match=r"traits\.json is unavailable"):
                Side.load_admitted(digest)
            traits_path.write_bytes(original_traits)
            assert Side.load_admitted(digest).traits == json.loads(original_traits)["traits"]

            unsealed = DigestResult(digest.out_dir, manifest, cached=False)
            with pytest.raises(CrabError, match="no trusted producer receipt"):
                read_admitted_inventory(unsealed)
            with pytest.raises(CrabError, match="no trusted producer receipt"):
                Side.load_admitted(unsealed)
        with pytest.raises(CrabError, match="admission identity mismatch"):
            _check_digest(prey_digest.out_dir, allow_loss=True, admitted_snapshot=maw)
        with pytest.raises(CrabError, match="lacks a trusted admitted input"):
            _check_digest(maw_digest.out_dir, allow_loss=True)

        before = {
            path: path.read_bytes()
            for digest in (prey_digest, maw_digest)
            for path in digest.out_dir.iterdir()
            if path.is_file()
        }
        comparison = compare_admitted_digests(
            prey_digest, maw_digest, admitted_maw_owner="acme"
        )
        assert comparison.verdict["admitted_maw_owner"] == "acme"
        assert comparison.prey.sha == prey_oid
        assert comparison.maw.sha == maw_oid
        assert comparison.prey.root is None and comparison.maw.root is None
        assert comparison.menu["prey"]["root"] is None
        assert comparison.menu["prey"]["objects"] is None
        assert comparison.menu["maw"]["root"] is None
        assert comparison.meal_dir is None
        assert comparison.prey_dir == prey_digest.out_dir
        assert comparison.maw_dir == maw_digest.out_dir

        with pytest.raises(UsageError, match="does not accept partial digests"):
            compare_admitted_digests(
                prey_digest, maw_digest, options=CompareOptions(allow_partial=True)
            )
        with pytest.raises(CrabError, match="distinct private digest directories"):
            compare_admitted_digests(prey_digest, prey_digest)
        for status in ("failed", "blocked"):
            records = [
                {**record, "status": status, "ok": False} if record["name"] == "traits" else record
                for record in prey_digest.manifest["miners"]
            ]
            incomplete = replace(prey_digest, manifest={**prey_digest.manifest, "miners": records})
            with pytest.raises(CrabError, match="incomplete producer: traits"):
                compare_admitted_digests(incomplete, maw_digest)
        missing_receipt = replace(maw_digest, admitted_json_sha256={})
        with pytest.raises(CrabError, match="complete admitted JSON receipts"):
            compare_admitted_digests(prey_digest, missing_receipt)

        traits_path = maw_digest.out_dir / "traits.json"
        original_traits = traits_path.read_bytes()
        traits_path.write_bytes(original_traits.replace(b'"traits"', b'"fraits"', 1))
        with pytest.raises(CrabError, match=r"JSON byte identity mismatch: traits\.json"):
            compare_admitted_digests(prey_digest, maw_digest)
        traits_path.write_bytes(original_traits)
        assert {path: path.read_bytes() for path in before} == before
