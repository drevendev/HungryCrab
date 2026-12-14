"""Owned fixed-pair controls for the hosted producer and transport."""

from __future__ import annotations

import io
import time
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_strict_maw_controls import _snapshot

from hungry_crab.action_evidence import evidence
from hungry_crab.action_order import WORKFLOW, Order, digest, encode, parse_order
from hungry_crab.action_producer import compare_pair
from hungry_crab.action_transport import admit, receipt
from hungry_crab.actions_request import PinnedPair, PinnedRepository
from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_committed_snapshot import CommittedSnapshot
from hungry_crab.ledger import Ledger
from hungry_crab.maw import MawConfig


def _order() -> Order:
    return Order(
        PinnedPair(PinnedRepository("org/prey", "1" * 40), PinnedRepository("org/maw", "2" * 40)),
        "a" * 32,
        "drevendev/HungryCrab",
        "3" * 40,
        int(time.time()),
    )


def test_order() -> None:
    order = _order()
    assert parse_order(encode(order.wire())) == order
    for field in (
        {"shell": "true"},
        {"provider_attempts": True},
        {"continuations": False},
        {"operation": "hunt"},
        {"revision": "master"},
        {"created": -1},
    ):
        with pytest.raises(CrabError):
            parse_order(encode({**order.wire(), **field}))
    with pytest.raises(CrabError):
        replace(order, created=1).check_time()


@pytest.mark.parametrize("hidden", [False, True])
def test_review_only_pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hidden: bool) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("live policy or ledger")

    monkeypatch.setattr(MawConfig, "load", unexpected)
    monkeypatch.setattr(Ledger, "load", unexpected)
    monkeypatch.setattr(Ledger, "save", unexpected)
    workflow = ".github/workflows/test.yml"
    base = b"name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n"
    source = _snapshot(
        tmp_path / "source",
        {
            workflow: base + b"      - uses: actions/cache@v4\n",
        },
    )
    decision = {"id": "crab:ci:ci.cache", "status": "rejected", "reason": "canary-secret"}
    target = _snapshot(
        tmp_path / "target",
        {
            workflow: base + b"      - run: echo ok\n",
            ".crab.yml": (
                b"license: MIT\nledger: repo\nscoring:\n  categories:\n    ci: 0.41\n"
                b"# canary-policy\n"
            ),
            ".crab/ledger.json": encode({"entries": [decision] if hidden else []}),
        },
    )
    prey = CommittedSnapshot("1" * 40, "4" * 40, source)
    maw = CommittedSnapshot("2" * 40, "5" * 40, target)
    result = compare_pair(
        _order(), prey, maw, tmp_path, {"prey": {"fork": False}, "maw": {"fork": False}}
    )
    assert result.scoring.categories["ci"] == 0.41
    bundle = evidence(result, prey, maw)
    assert b"canary" not in encode(bundle)
    assert b"target" not in encode(bundle["controls"])
    matches = [c for c in bundle["candidates"] if c["id"] == decision["id"]]
    if hidden:
        assert not matches and bundle["hidden"] >= 1
    else:
        assert matches[0]["sources"][0]["url"].endswith("/test.yml#L7-L7")
        assert matches[0]["transfer"] == "hold"


def _records(order: Order) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], bytes]:
    content = encode(
        {
            "schema": "hungry-crab.action-result/1",
            "order": order.wire(),
            "run": 42,
            "attempt": 1,
            "status": "complete",
            "usage": {"model_calls": 0},
            "rights": {"transfer": "hold", "notices": []},
            "capabilities": {
                "review": True,
                "transfer": False,
                "publication": False,
                "continuations": 0,
            },
            "coverage": dict.fromkeys(("prey", "maw"), {"complete": True, "unexplained": 0}),
            "pages": {"gap": ["Gap"], "menu": ["Empty"]},
            "candidates": [],
        }
    )
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("meal.json", content)
    raw = data.getvalue()
    common = {
        "status": "completed",
        "conclusion": "success",
        "run_attempt": 1,
        "head_sha": order.revision,
    }
    run = {
        **common,
        "id": 42,
        "head_branch": "master",
        "head_repository": {"id": 12},
        "repository": {"id": 12, "full_name": order.producer},
        "path": WORKFLOW,
        "event": "workflow_dispatch",
        "display_title": f"Meal {order.fingerprint}",
    }
    witness = f"Receipt 734 {digest(raw)} {digest(content)} {len(content)}"
    jobs = {
        "total_count": 2,
        "jobs": [{**common, "name": name, "run_id": 42} for name in ("Produce", witness)],
    }
    artifact = {
        "workflow_run": {
            "id": 42,
            "head_sha": order.revision,
            "repository_id": 12,
            "head_repository_id": 12,
        },
        "id": 734,
        "expired": False,
        "name": "meal",
        "size_in_bytes": len(raw),
        "digest": "sha256:" + digest(raw),
    }
    return run, jobs, artifact, raw


def test_transport_identity_and_inert_payload() -> None:
    order = _order()
    run, jobs, artifact, raw = _records(order)
    member = receipt(order, run, jobs, artifact)
    assert admit(order, 42, artifact, member, raw)["candidates"] == []
    with pytest.raises(CrabError):
        admit(order, 42, artifact, member, raw[:-1] + b"x")
    with pytest.raises(CrabError):
        admit(order, 43, artifact, member, raw)
    for field in (
        {"expired": True},
        {"id": 1},
        {"digest": "sha256:" + "0" * 64},
        {"size_in_bytes": 10**8},
    ):
        with pytest.raises(CrabError):
            receipt(order, run, jobs, {**artifact, **field})
    for field in ({"conclusion": "cancelled"}, {"run_attempt": 2}, {"head_sha": "0" * 40}):
        with pytest.raises(CrabError):
            receipt(order, {**run, **field}, jobs, artifact)
    jobs["jobs"][1]["name"] = "Receipt"
    with pytest.raises(CrabError):
        receipt(order, run, jobs, artifact)
