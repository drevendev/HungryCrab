"""Owned controls for qualified assertions in the review-only Action envelope."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_action_review import _pair

from hungry_crab.action_order import digest

_RECEIVER = {
    "tests/test_store.py": b"def test_item(): pass\n",
    "pyproject.toml": b"[tool.coverage.run]\nbranch = true\n",
}
_WORKFLOW = b"on: push\njobs:\n  ci:\n    runs-on: ubuntu-latest\n    steps:\n      - run: "


def _threshold(doc: dict[str, Any]) -> dict[str, Any]:
    return next(c for c in doc["candidates"] if c["id"] == "crab:tests:tests.coverage-threshold")


@pytest.mark.parametrize(
    ("path", "payload", "line", "kind"),
    [
        ("pyproject.toml", b"[tool.coverage.report]\r\nfail_under = 83\r\n", 2, "setting"),
        ("pytest.ini", b"[pytest]\naddopts = --cov=app --cov-fail-under=83\n", 2, "setting"),
        (
            ".github/workflows/ci.yml",
            _WORKFLOW + b"pytest --cov=app --cov-fail-under=83\n",
            6,
            "command",
        ),
    ],
)
def test_minimum_is_a_scoped_observation(
    tmp_path: Path, path: str, payload: bytes, line: int, kind: str
) -> None:
    doc = _pair(tmp_path, {path: payload}, _RECEIVER)
    card = _threshold(doc)
    assert card["source_reason"] == "complete" and card["transfer"] == "hold"
    [source] = card["sources"]
    assert source["path"] == path and source["file_sha256"] == digest(payload)
    assert source["scope"] == "observation"
    assert source["signal"] == "coverage-minimum-" + kind
    assert source["first"] == source["last"] == line
    assert source["url"].endswith(f"#L{line}-L{line}")
    assert "83%" in card["what"] and "whether CI enforces" in card["what"]
    assert "possible" in card["title"]
    assert source["url"] in "\n".join(doc["pages"]["menu"])


@pytest.mark.parametrize(
    "donor",
    [
        {"pyproject.toml": b"[tool.coverage.report]\n# fail_under = 83\n"},
        {"pyproject.toml": b"[tool.unrelated]\nfail_under = 83\n"},
        {"pytest.ini": b"[pytest]\naddopts = -- --cov-fail-under=83\n"},
        {".github/workflows/ci.yml": _WORKFLOW + b"pytest -- --cov-fail-under=83\n"},
        {".github/workflows/ci.yml": _WORKFLOW + b'echo "pytest --cov-fail-under=83"\n'},
        {
            "pyproject.toml": b"[tool.coverage.report]\nfail_under = 83\n",
            ".coveragerc": b"[report]\nfail_under = 90\n",
        },
    ],
)
def test_unconfirmed_minimum_stays_on_hold(tmp_path: Path, donor: dict[str, bytes]) -> None:
    doc = _pair(tmp_path, donor, _RECEIVER)
    card = _threshold(doc)
    assert not card["sources"] and card["source_status"] == "hold"
    assert "unverified" in card["prey_state"] and "possible" in card["title"]
    assert "Unverified 83%" in "\n".join(doc["pages"]["menu"])


def test_measurement_alone_is_not_a_minimum(tmp_path: Path) -> None:
    doc = _pair(
        tmp_path, {".github/workflows/ci.yml": _WORKFLOW + b"pytest --cov=app\n"}, _RECEIVER
    )
    assert all(not c["id"].endswith("coverage-threshold") for c in doc["candidates"])


def test_primary_language_outside_graph_keeps_auxiliary_evidence(tmp_path: Path) -> None:
    donor = {
        "main.go": b"package main\n" + b"var x = 1\n" * 10,
        "helper.mjs": b"export const x = 2\n",
        "generate.mjs": b'import {x} from "./helper.mjs"\n',
    }
    doc = _pair(tmp_path, donor, _RECEIVER)
    card = next(c for c in doc["candidates"] if c["id"].endswith(".raw"))
    assert card["source_reason"] == "complete" and card["sources"][0]["path"] == "helper.mjs"
    assert "2/3 scanned files: JavaScript" in card["what"]
    assert "primary language Go outside the parsed subset" in card["what"]
    assert "sampled" not in card["what"]
    assert "outside the parsed subset" in "\n".join(doc["pages"]["menu"])


def test_group_partial_survives_early_hub_limit(tmp_path: Path) -> None:
    donor = {f"h{n}.py": b"x = 1\n" for n in range(5)}
    donor["main.py"] = b"".join(f"import h{n}\n".encode() for n in range(5))
    doc = _pair(tmp_path, donor, _RECEIVER)
    card = next(c for c in doc["candidates"] if c["id"].endswith(".raw"))
    assert len(card["sources"]) == 3 and card["prey_state"] == "5 hubs"
    assert card["source_reason"] == "partial" and card["source_status"] == "hold"
    assert "limited to 3 of 5" in card["what"] and "outside the parsed subset" not in card["what"]
