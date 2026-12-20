"""Regression controls for paired observations and all-visible decisions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_action_crabbing import _order
from test_strict_maw_controls import _snapshot

from hungry_crab.action_contract import validate_projection
from hungry_crab.action_evidence import evidence, suppressions
from hungry_crab.action_index import PairIndex, _matches
from hungry_crab.action_order import digest, encode
from hungry_crab.action_producer import compare_pair
from hungry_crab.action_review import reconcile
from hungry_crab.compare.candidates import Side, _lock_gap
from hungry_crab.errors import CrabError
from hungry_crab.fetch.strict_committed_snapshot import CommittedSnapshot
from hungry_crab.licensing.detect import detect_in_repo
from hungry_crab.miners.ci import _platforms
from hungry_crab.miners.deps import parse_requirements
from hungry_crab.miners.docs import readme_outline


def _pair(root: Path, donor: dict[str, bytes], receiver: dict[str, bytes]) -> dict[str, Any]:
    order = _order()
    source = CommittedSnapshot("1" * 40, "4" * 40, _snapshot(root / "prey-files", donor))
    target = CommittedSnapshot("2" * 40, "5" * 40, _snapshot(root / "maw-files", receiver))
    index = PairIndex(source, target)
    result = compare_pair(
        order, source, target, root, {"prey": {"fork": False}, "maw": {"fork": False}}, index
    )
    doc = evidence(result, source, target, index)
    validate_projection(order, doc)
    return doc


def test_anchor_paired_on_behavior(tmp_path: Path) -> None:
    wf = b"on: push\njobs:\n  unit:\n    runs-on: ubuntu-latest\n    steps:\n"
    doc = _pair(
        tmp_path,
        {
            ".github/workflows/test.yml": wf + b"      - run: pytest -n auto --cov=demo\n",
            "engine.py": b"# hidden\n" * 3000 + b"rows = csv.reader(file)\n",
            "CHANGES.md": b"# News\n",
            "CONTRIBUTING.md": b"# Help\n",
            "LICENSE": b"MIT License\n",
            "SECURITY.md": b"# Report\n",
            "README.md": b"# App\n",
            "CODE_OF_CONDUCT.md": b"# Rules\n",
            ".github/dependabot.yml": b"version: 2\n",
            ".gitignore": b"build/\n",
            ".pre-commit-config.yaml": b"repos: []\n",
            "tests/test_one.py": b"from hypothesis import given\n",
            "pyproject.toml": b"[tool.ruff]\n[tool.mypy]\n[tool.coverage.run]\n",
        },
        {
            ".github/workflows/build.yml": wf + b"      - run: python -m pytest\n",
            "engine.py": b"# csv.reader(comment)\n",
            "storage/load.py": b"rows = csv.DictReader(handle)\n",
            "tests/test_io.py": b"def test_io(): pass\n",
            "large.py": b"a" * 270000,
        },
    )
    cards = doc["candidates"]
    assert doc["rights"]["review_required"] and doc["rights"]["transfer"] == "hold"
    assert doc["observations"]["maw"]["skipped"] == 1
    assert len(cards) > 10
    assert cards[0]["target_status"] == "mechanism"
    assert doc["shared_checks"][0]["signal"] == "test-command"
    csv = next(c for c in cards if c["id"] == "crab:code:code.csv-width")
    assert csv["sources"][0]["first"] == 3001
    assert csv["receiving_paths"] == ["storage/load.py"]
    assert csv["receiving"][0]["first"] == 1
    assert next(c for c in cards if c["id"].endswith("parallel-pytest"))["receiving_paths"] == [
        ".github/workflows/build.yml"
    ]
    assert b"# hidden" not in encode(doc)
    csv["receiving"][0]["url"] = csv["sources"][0]["url"]
    with pytest.raises(CrabError):
        validate_projection(_order(), doc)


@pytest.mark.parametrize(
    "signal,code",
    [
        ("source-map", "tok.map = [start, end]"),
        ("offset-map", "def original_span(x): pass"),
        ("install-command", "args=[uv, 'tool', 'install', pkg]"),
        ("build-backend", "backend.build_wheel(path)"),
        ("inline-span", "def mask_code_spans(s): pass"),
        ("markdown-block", "def skip_fenced_blocks(s): pass"),
        ("csv-write", "csv.writer(f)"),
        ("snippet-format", "format_str(code)"),
        ("text-renderer", "def render_text(report): pass"),
        ("cell-width", "wcwidth(char)"),
    ],
)
def test_signals_are_structural(signal: str, code: str) -> None:
    assert (signal, 1) in set(_matches("m.py", code))
    assert not list(_matches("m.py", f"# {code}\n{code!r}\n"))
    assert not list(_matches("tests/test_m.py", code))


def test_config_observation() -> None:
    assert not list(_matches("pyproject.toml", 'description="pytest -n auto"'))
    assert not list(_matches(".github/workflows/build.yml", "name: pytest -n auto"))
    assert not list(_matches("pyproject.toml", 'dev=["pytest-xdist"]'))
    assert ("parallel-pytest", 1) in set(_matches("pytest.ini", "addopts = -n auto"))
    assert _platforms(
        {
            "os": ["ubuntu-latest", "windows-latest"],
            "python": ["3.11"],
            "exclude": [{"os": "windows-latest"}],
        },
        1,
    ) == [["ubuntu-latest", "3.11"]]
    assert _platforms({"os": ["windows-latest"], "python": ["dynamic"]}, None) is None


@pytest.mark.parametrize("shared", [True, False])
def test_empty(tmp_path: Path, shared: bool) -> None:
    files = {"README.md": b"# Demo\n"}
    if shared:
        files[".github/workflows/ci.yml"] = (
            b"on: push\njobs:\n  check:\n    runs-on: ubuntu-latest\n"
            b"    steps:\n      - run: pytest -n auto\n"
        )
    doc = _pair(tmp_path, files, files)
    assert doc["state"] == ("shared-only" if shared else "no-candidates")
    for pages in doc["pages"].values():
        assert doc["state"] in pages[0] and "0 visible" in pages[0]
    assert "No fix-prone" not in doc["pages"]["gap"][0]


@pytest.mark.parametrize(
    "path",
    [
        "CHANGELOG.d/01.md",
        "changelog.d/02.rst",
        "project/CHANGELOG.md",
        "vendor/CHANGELOG.md",
        "examples/CHANGELOG.md",
    ],
)
def test_change_logs(tmp_path: Path, path: str) -> None:
    doc = _pair(tmp_path, {"CHANGES.md": b"# Changes\n"}, {path: b"# Change\n"})
    matches = [c for c in doc["candidates"] if c["id"].endswith(".changelog")]
    assert bool(matches) == path.startswith(("vendor/", "examples/"))
    if matches:
        assert matches[0]["sources"][0]["path"] == "CHANGES.md"


def test_lock_and_headings() -> None:
    source = Side("s", "1", None, None, deps={"lockfiles": [{"ecosystem": "python"}]})
    policy = {"runtime": 0, "pinned_ratio": 0}
    target = Side(
        "t",
        "2",
        None,
        None,
        traits={"ecosystems": ["python"]},
        deps={"policies": {"python": policy}},
    )
    assert not _lock_gap(source, target)
    policy["runtime"] = 1
    assert _lock_gap(source, target)
    _, manifest = parse_requirements("demo==1 --hash=sha256:" + "a" * 64, "requirements.txt")
    target.deps["manifests"] = [manifest]
    assert not _lock_gap(source, target)
    assert "usage" in readme_outline("## First run\n")["sections"]
    assert "usage" not in readme_outline("## Introduction\n")["sections"]


def test_licence_diagnostics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "LICENSE"
    path.write_text("custom terms", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nlicense="MIT"\n', encoding="utf-8")
    findings = detect_in_repo(tmp_path, [], manifests=["pyproject.toml"])
    assert findings.spdx == "NOASSERTION" and findings.human_review
    assert findings.diagnostics == ["unrecognized-text"]

    def blocked(*args: object, **kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "open", blocked)
    assert detect_in_repo(tmp_path, []).diagnostics == ["read-failure"]


def test_redaction() -> None:
    hidden = suppressions(
        [
            {"id": "crab:deps:canary", "reason": reason}
            for reason in (
                "hunger: deps is off",
                "owner dependency scope exclusion; canary",
                "canary",
            )
        ]
    )
    assert b"canary" not in encode(hidden)
    assert {row["reason"] for row in hidden} == {"hunger", "scope", "unknown"}


@pytest.mark.parametrize("count", [0, 13])
def test_complete_review(count: int) -> None:
    order = _order()
    cards = [
        {
            "id": f"crab:tests:test.{i}",
            "rank": i + 1,
            "transfer": "hold",
            "source_status": "hold",
            "sources": [],
            "receiving": [],
            "receiving_paths": [],
            "target_status": "unresolved",
        }
        for i in range(count)
    ]
    result = {
        "schema": "hungry-crab.action-result/2",
        "status": "complete",
        "attempt": 1,
        "usage": {"model_calls": 0},
        "order": order.wire(),
        "run": 42,
        "candidates": cards,
        "rights": {"notices": [], "transfer": "hold"},
        "hidden": 1,
        "shared_checks": [],
        "before_filter": count + 1,
        "state": "visible" if count else "suppressed",
        "suppressed": [{"category": "tests", "reason": "hunger", "count": 1, "redacted": True}],
    }
    sha = digest(encode(result))
    receipt = {"order_hash": order.fingerprint, "sha256": sha}
    rows = [{"id": c["id"], "decision": "hold", "reason": "no link"} for c in cards]

    def check(values: list[dict[str, Any]], expected: str = sha) -> dict[str, Any]:
        return reconcile(
            {"result": result, "receipt": receipt},
            {**receipt, "decisions": values},
            order.fingerprint,
            expected,
        )

    assert check(rows)["reviewed"] == count
    with pytest.raises(CrabError):
        check(rows, "f" * 64)
    if count:
        for bad in (
            rows[:10],
            rows[::-1],
            [*rows[:-1], rows[0]],
            [*rows, rows[0]],
            [*rows[:-1], {**rows[-1], "id": "other"}],
            [*rows[:-1], {**rows[-1], "reason": " "}],
        ):
            with pytest.raises(CrabError):
                check(bad)
    for field, value in (("count", 2), ("reason", "canary"), ("redacted", False)):
        altered = json.loads(encode(result))
        altered["suppressed"][0][field] = value
        with pytest.raises(CrabError):
            validate_projection(order, altered)
