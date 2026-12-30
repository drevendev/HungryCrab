"""Exercise the hosted failure vocabulary with owned inputs and no provider I/O."""

from __future__ import annotations

import errno
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from test_action_crabbing import _order
from test_strict_committed_snapshot import _objects, _oid

from hungry_crab import action_producer as worker
from hungry_crab.action_failure import ProducerError, Side, Stage, phase
from hungry_crab.action_order import encode
from hungry_crab.errors import CrabError, ExternalCommandError
from hungry_crab.fetch.acquisition import AcquisitionLimitError
from hungry_crab.fetch.bounded import ResponseTooLargeError
from hungry_crab.fetch.provider_budget import ProviderBudgetError
from hungry_crab.fetch.strict_tree import parse_raw_tree


def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, entry: bytes = b"100644 file"
) -> tuple[Mock, Mock]:
    # Construct one tree for the source and a regular-file control for the receiver.
    maw, _, objects = _objects()
    tree = entry + b"\0" + bytes.fromhex(_oid("blob", b"pinned"))
    root = _oid("tree", tree)
    commit = f"tree {root}\n\nprivate-canary\n".encode()
    prey = _oid("commit", commit)
    objects.update({root: ("tree", tree), prey: ("commit", commit)})
    order = _order()
    pair = order.pair
    order = replace(
        order,
        pair=replace(
            pair,
            prey=replace(pair.prey, commit_sha=prey),
            maw=replace(pair.maw, commit_sha=maw),
        ),
    )
    for key, value in {
        "CRAB_ORDER": encode(order.wire()).decode(),
        "CRAB_FINGERPRINT": order.fingerprint,
        "CRAB_WORKFLOW_SHA": order.revision,
        "GITHUB_REPOSITORY": order.producer,
        "GITHUB_SHA": order.revision,
        "GITHUB_REF": order.full_ref,
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_RUN_ID": "42",
        "CRAB_VOLUME": str(tmp_path),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
    }.items():
        monkeypatch.setenv(key, value)

    def read(*args: str, **kwargs: object) -> bytes:
        kind, payload = objects[args[-1]]
        return kind.encode() if args[-2] == "-t" else payload

    git = Mock()
    git.run_bytes.side_effect = read
    budget = Mock(downloaded=20)
    budget.scope.return_value = nullcontext()
    api = Mock()
    api.repo.side_effect = [
        {"private": False, "visibility": "public", "full_name": name, "fork": False, "size": 1}
        for name in (pair.prey.repository, pair.maw.repository)
    ]
    api.languages.return_value = {}
    monkeypatch.setattr(worker, "GitRunner", Mock(return_value=git))
    monkeypatch.setattr(worker, "AcquisitionBudget", Mock(return_value=budget))
    monkeypatch.setattr(worker, "GitHubClient", Mock(return_value=api))
    return git, api


def _stops(tmp_path: Path, capsys: pytest.CaptureFixture[str], expected: str) -> None:
    with pytest.raises(SystemExit) as failure:
        worker.main()
    assert failure.value.code == 1
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == f"Action Crabbing stopped: {expected}\n"
    assert not (tmp_path / "output").exists()
    assert not (tmp_path / "meal.json").exists()


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (b"120000 private-canary", "unsupported-mode"),
        (b"160000 private-canary", "unsupported-mode"),
        (b"100644 private-canary+", "unsupported-path"),
        (b"100644 " + b"a" * 241, "refused"),
    ],
)
def test_snapshot_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry: bytes,
    reason: str,
) -> None:
    _setup(tmp_path, monkeypatch, entry=entry)
    _stops(tmp_path, capsys, f"stage=snapshot side=prey reason={reason}")


def test_bounded_git_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git, _ = _setup(tmp_path, monkeypatch)
    failure = ExternalCommandError("git --no-replace-objects private-canary")
    failure.__cause__ = ResponseTooLargeError("private-canary")
    git.run_bytes.side_effect = failure
    _stops(tmp_path, capsys, "stage=snapshot side=prey reason=capture-limit")


def test_snapshot_bound_uses_typed_reason() -> None:
    tree = b"".join(b"100644 " + name + b"\0" + b"x" * 20 for name in (b"a", b"b"))
    with (
        pytest.raises(ProducerError, match=r"^stage=snapshot side=maw reason=snapshot-limit$"),
        phase(Stage.SNAPSHOT, Side.MAW),
    ):
        parse_raw_tree(tree, max_entries=1)


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (ProviderBudgetError("private-canary"), "provider-limit"),
        (AcquisitionLimitError("private-canary"), "acquisition-limit"),
        (CrabError("strict raw Git tree contains an unsupported mode"), "refused"),
        (ExternalCommandError("Git command exceeded its captured-output limit"), "command-failed"),
    ],
)
def test_reason_does_not_depend_on_exception_text(failure: CrabError, reason: str) -> None:
    with pytest.raises(ProducerError) as error, phase(Stage.ACQUISITION, Side.PREY):
        raise failure
    assert str(error.value) == f"stage=acquisition side=prey reason={reason}"


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("order", "stage=order side=pair reason=refused"),
        ("metadata", "stage=metadata side=maw reason=refused"),
        ("fetch", "stage=acquisition side=maw reason=command-failed"),
        ("controls", "stage=controls side=maw reason=refused"),
        ("digest", "stage=digest side=maw reason=refused"),
        ("comparison", "stage=comparison side=pair reason=internal"),
        ("projection", "stage=projection side=pair reason=refused"),
        ("size", "stage=bounds side=pair reason=refused"),
        ("transport", "stage=transport side=pair reason=io"),
    ],
)
def test_stops_have_no_raw_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    expected: str,
) -> None:
    git, api = _setup(tmp_path, monkeypatch)
    secret = "private-canary\n::error::not a command"
    refusal = Mock(side_effect=CrabError(secret))
    if case == "order":
        monkeypatch.setenv("GITHUB_REF", "private-canary")
    elif case == "metadata":
        api.repo.side_effect = [next(api.repo.side_effect), {"private": True}]
    elif case == "fetch":
        git.run.side_effect = [None, None, None, ExternalCommandError(secret)]
    elif case == "controls":
        monkeypatch.setattr(worker, "load_strict_maw_controls", refusal)
    elif case == "digest":
        original = worker._check_digest

        def verify(path: Path, **kwargs: object) -> object:
            if path.name == "maw":
                raise CrabError(secret)
            return original(path, **kwargs)

        monkeypatch.setattr(worker, "_check_digest", verify)
    elif case == "comparison":
        # A class name is not an allowed public failure code either.
        bad = type("PrivateCanary", (Exception,), {})
        monkeypatch.setattr(worker, "compare_admitted_digests", Mock(side_effect=bad(secret)))
    elif case == "projection":
        monkeypatch.setattr(worker, "validate_projection", refusal)
    elif case == "size":
        monkeypatch.setattr(worker, "LIMITS", replace(worker.LIMITS, artifact_unpacked_bytes=1))
    elif case == "transport":
        monkeypatch.setenv("RUNNER_TEMP", str(tmp_path / "private-canary"))
    _stops(tmp_path, capsys, expected)


def test_disk_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git, _ = _setup(tmp_path, monkeypatch)
    git.run.side_effect = OSError(errno.ENOSPC, "private-canary")
    _stops(tmp_path, capsys, "stage=acquisition side=prey reason=disk-limit")
