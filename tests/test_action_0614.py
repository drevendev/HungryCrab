"""Owned controls for the v3 Action review envelope and evidence selection."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_action_crabbing import _order
from test_action_review import _pair

from hungry_crab.action_contract import SCHEMA, compact_cards, expanded_cards, validate_projection
from hungry_crab.action_index import _matches
from hungry_crab.action_order import digest, encode
from hungry_crab.action_review import series, verified_cards
from hungry_crab.errors import CrabError
from hungry_crab.miners.ci import _included_platforms


def _wire(doc: dict[str, Any]) -> dict[str, Any]:
    result = {
        **doc,
        "schema": SCHEMA,
        "candidates": compact_cards(doc["candidates"]),
        "status": "complete",
        "usage": {"model_calls": 0},
        "attempt": 1,
        "run": 32,
        "order": _order().wire(),
    }
    validate_projection(_order(), result)
    assert expanded_cards(result) == doc["candidates"]
    return result


@pytest.mark.parametrize(
    ("inline", "block"), [(False, False), (True, False), (False, True), (True, True)]
)
def test_boundaries(tmp_path: Path, inline: bool, block: bool) -> None:
    code = b'# def fence(): pass\n"def mask_fence(s): pass"\n'
    if inline:
        code += b"def mask_code_spans(s): return s\n"
    if block:
        code += b'def mask_fenced_blocks(s): return s.startswith(("\x60\x60\x60","~~~"))\n'
    doc = _pair(
        tmp_path,
        {"tool.py": b"result=format_code(src)\n"},
        {"utils.py": code, "examples/sample.py": code},
    )
    result = _wire(doc)
    card = next(x for x in expanded_cards(result) if x["id"] == "crab:code:code.snippet-boundary")
    assert card["target_status"] == (
        "mechanism" if block else "context" if inline else "unresolved"
    )
    if block or inline:
        link = card["receiving"][0]
        assert link["signal"] == ("markdown-block" if block else "inline-span")
        assert link["first"] == len(code.splitlines())
        assert link["path"] == "utils.py" and link["file_sha256"] == digest(code)
        assert "/org/maw/blob/" + "2" * 40 in link["url"]
        link["signal"] = "test-command"
        with pytest.raises(CrabError):
            validate_projection(_order(), result)


@pytest.mark.parametrize(
    ("source", "cases", "build", "visible"),
    [
        (b'"ProjectBuilder(x)"', 2, "unseen", False),
        (b"class ProjectBuilder: pass", 2, "build-wrapper", True),
        (b"backend.build_wheel(path)", 2, "build-backend", True),
        (b"backend.build_wheel(path)", 4, "build-backend", False),
    ],
)
def test_install(tmp_path: Path, source: bytes, cases: int, build: str, visible: bool) -> None:
    variants = b'("base", archive), ("extra", wheel),\n'
    if cases == 4:
        variants += b'("base", wheel), ("extra", archive),\n'
    receiver = b"for f,p in (\n" + variants + b'):\n    run([uv,"tool","install",p])\n'
    result = _wire(_pair(tmp_path, {"builder.py": source}, {"install.py": receiver}))
    diag = result["probes"]["install"]
    assert diag == {
        "build": build,
        "install": "direct",
        "pairs": ("two" if cases == 2 else "four") + "-install-pairs",
    }
    cards = [c for c in expanded_cards(result) if c["id"].endswith("install-variants")]
    assert bool(cards) == visible
    if cards:
        assert cards[0]["receiving"][0]["first"] == 2
        assert cards[0]["sources"][0]["signal"] == build
    result["probes"]["outcomes"]["made-up"] = 1
    with pytest.raises(CrabError):
        validate_projection(_order(), result)


def test_matrix_job_and_rank(tmp_path: Path) -> None:
    donor = b"""on: push
jobs:
  verify:
    if: always()
    runs-on: \x24{{ matrix.os }}
    strategy:
      matrix:
        os: [ubuntu-latest]
        python: ['3.12']
        include:
          - {os: windows-latest, python: '3.13'}
    steps:
      - if: success()
        run: pytest -n auto
"""
    generic = (
        b"on: push\njobs:\n  check:\n    runs-on: ubuntu-latest\n    steps:\n      - run: pytest\n"
    )
    receiver = {f".github/workflows/a{i}.yml": generic for i in range(6)}
    receiver[".github/workflows/z.yml"] = generic + b"      - run: cmp output.csv reference.csv\n"
    result = _wire(_pair(tmp_path, {".github/workflows/test.yml": donor}, receiver))
    row = result["matrices"]["prey"][0]
    assert row["conditional_tests"] == row["test_steps"] == [1] and row["conditional_job"]
    assert row["matrix_links"][0]["first"] == 8 and row["test_links"][0]["first"] == 14
    assert row["platform_count"] == 2 and row["size"] is None
    assert row["platforms"][-1] == ["windows-latest", "3.13"]
    card = next(c for c in expanded_cards(result) if c["id"].endswith("windows-runner"))
    assert card["receiving"][0]["path"].endswith("z.yml")
    assert card["receiving"][0]["first"] == 7
    row["test_links"][0]["signal"] = "matrix-value"
    with pytest.raises(CrabError):
        validate_projection(_order(), result)


@pytest.mark.parametrize(
    "row", [{"os": "windows-latest"}, {"python": "\x24{{ matrix.ver }}"}, {"python": 3.13}]
)
def test_unknown_matrix(row: dict[str, Any]) -> None:
    assert (
        _included_platforms({"os": ["ubuntu-latest"], "python": ["3.12"], "include": [row]}) is None
    )


@pytest.mark.parametrize(
    ("command", "kind"),
    [(b"pytest", "declaration"), (b"tox", "wrapper"), (b"pytest -n 2", "direct")],
)
def test_workers(tmp_path: Path, command: bytes, kind: str) -> None:
    wf = b"on: push\njobs:\n  ci:\n    runs-on: ubuntu-latest\n    steps:\n      - run: "
    donor = {
        ".github/workflows/a.yml": wf + command + b"\n",
        "pyproject.toml": b'[project]\nname="app"\ndependencies=["pytest-xdist"]\n',
    }
    target = {".github/workflows/b.yml": wf + b"pytest -n auto\n", "tests/test_a.py": b"pass\n"}
    doc = _wire(_pair(tmp_path, donor, target))
    assert doc["probes"]["workers"] == {"prey": kind, "maw": "direct"}
    assert not any(c["id"].endswith("parallel-pytest") for c in doc["candidates"])
    assert ("parallel-pytest", 1) in _matches("pytest.ini", "addopts= -n 2")
    assert "install-indirect" in dict(_matches("tools.py", "def install_package(p): pass"))


@pytest.mark.parametrize(
    ("step", "full_suite"),
    [
        ("      - run: python -m unittest discover\n", True),
        ("      - run: uv run pytest\n", True),
        ("      - run: 'python -m unittest discover'\n", True),
        ("      - run: pytest # YAML comment\n", True),
        ("      - run: python -m unittest discover -p 'test_*.py'\n", False),
        ("      - run: python -m unittest discover --pattern=test_*.py\n", False),
        ("      - run: python -m unittest discover -s tests/subset\n", False),
        ("      - run: python -m unittest discover tests/subset\n", False),
        ("      - run: python -m unittest discover $EXTRA_ARGS\n", False),
        ("      - run: python -m unittest discover --help\n", False),
        ("      - run: pytest tests/test_one.py -k smoke\n", False),
        ("      - run: |\n          python -m unittest discover\n", True),
        (
            "      - run: >\n          python -m unittest discover\n          -p 'test_*.py'\n",
            False,
        ),
        (
            (
                "      - run: |\n          python -m unittest discover \\\n"
                "            -p 'test_*.py'\n"
            ),
            False,
        ),
        (
            "      - run: python -m unittest discover\n          -p 'test_*.py'\n",
            False,
        ),
        ("      - name: pytest\n        run: echo ok\n", False),
        ("      - name: &suite pytest\n        run: *suite\n", False),
        ("      - run: pytest\n        run: pytest\n", False),
    ],
)
def test_full_suite_requires_complete_literal_run(step: str, full_suite: bool) -> None:
    workflow = "on: push\njobs:\n  unit:\n    runs-on: ubuntu-latest\n    steps:\n"
    hits = list(_matches(".github/workflows/test.yml", workflow + step))
    assert [line for signal, line in hits if signal == "full-suite"] == ([6] if full_suite else [])


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        (
            ("      - &run run: echo ok\n      - name: &suite pytest\n        *run : *suite\n"),
            [],
        ),
        (
            "      - &run run: echo ok\n      - name: &suite pytest\n      - *run : *suite\n",
            [],
        ),
        ("      - &run run: echo ok\n      - *run : pytest\n", []),
        ("      - name: &suite pytest\n        run: *suite\n", []),
        ("      - run: pytest\n", [6]),
        ("      - run: pytest -k smoke\n", []),
        (
            (
                "      - name: &name check\n"
                "        run: pytest\n"
                "      - name: *name\n"
                "        run: echo ok\n"
            ),
            [7],
        ),
        ("      - &step {run: pytest}\n      - *step\n", []),
    ],
)
def test_full_suite_rejects_reused_yaml_path_nodes(steps: str, expected: list[int]) -> None:
    workflow = "on: push\njobs:\n  unit:\n    runs-on: ubuntu-latest\n    steps:\n"
    hits = list(_matches(".github/workflows/test.yml", workflow + steps))
    assert [line for signal, line in hits if signal == "full-suite"] == expected


@pytest.mark.parametrize(
    ("separator", "expected"),
    [("\n", [8]), ("\r\n", [8]), ("\x85", []), ("\u2028", []), ("\u2029", []), ("\r", [])],
)
def test_full_suite_requires_physical_git_line_positions(
    separator: str, expected: list[int]
) -> None:
    workflow = (
        "on: push\njobs:\n  unit:\n    runs-on: ubuntu-latest\n    steps:\n"
        f"      # note{separator}      # second comment\n"
        "      - run: pytest\n"
        "      - run: echo ok\n"
    )
    hits = list(_matches(".github/workflows/test.yml", workflow))
    assert [line for signal, line in hits if signal == "full-suite"] == expected


def test_filtered_unittest_retains_generic_observation() -> None:
    workflow = (
        "on: push\njobs:\n  unit:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - run: python -m unittest discover -p 'test_one.py'\n"
    )
    hits = dict(_matches(".github/workflows/test.yml", workflow))
    assert hits["test-command"] == 6
    assert "full-suite" not in hits


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        ("      - name: black mypy ruff check\n        run: echo ok\n", set()),
        ("      - run: echo black mypy ruff check\n", set()),
        ("      - run: black-check .\n", set()),
        ("      - run: uv run --locked ruff check .\n", {"ci.runs-lint", "tooling.linter.ruff"}),
        ("      - run: ruff format --check .\n", {"tooling.formatter.ruff-format"}),
        ("      - run: black --check .\n", {"tooling.formatter.black"}),
        ("      - run: isort --check-only .\n", {"tooling.formatter.isort"}),
        ("      - run: python -m mypy src\n", {"tooling.type_checker.mypy"}),
        ("      - run: pre-commit run --all-files\n", {"ci.runs-lint", "tooling.pre-commit"}),
        ("      - name: &tool black\n        run: *tool\n", set()),
        ("      - run: |\n          ruff\n          check .\n", set()),
        ("      - run: |\n          ruff\n          format .\n", set()),
        ("      - run: |\n          pre-commit\n          run --all-files\n", set()),
        ("      - run: |\n          uv run\n          ruff check .\n", set()),
        ("      - run: |\n          python -m\n          mypy src\n", set()),
        ("      - run: |\n          poetry run\n          black .\n", set()),
        (
            "      - run: |\n          ruff check .\n          echo ok\n",
            {"ci.runs-lint", "tooling.linter.ruff"},
        ),
        (
            "      - run: >\n          ruff\n          check .\n",
            {"ci.runs-lint", "tooling.linter.ruff"},
        ),
        ("      - run: |\n          ruff format .\n", {"tooling.formatter.ruff-format"}),
        (
            "      - run: |\n          pre-commit run --all-files\n",
            {"ci.runs-lint", "tooling.pre-commit"},
        ),
        (
            "      - run: |\n          uv run ruff check .\n",
            {"ci.runs-lint", "tooling.linter.ruff"},
        ),
        ("      - run: |\n          python -m mypy src\n", {"tooling.type_checker.mypy"}),
        ("      - run: |\n          poetry run black .\n", {"tooling.formatter.black"}),
    ],
)
def test_workflow_tooling_requires_run_scalar(step: str, expected: set[str]) -> None:
    workflow = "on: push\njobs:\n  unit:\n    runs-on: ubuntu-latest\n    steps:\n"
    hits = {
        signal
        for signal, _ in _matches(".github/workflows/test.yml", workflow + step)
        if signal.startswith("tooling.") or signal == "ci.runs-lint"
    }
    assert hits == expected


@pytest.mark.parametrize("with_unrelated_tests", [False, True])
def test_partial_manifest_and_implicit_formatter(
    tmp_path: Path, with_unrelated_tests: bool
) -> None:
    deps = ",".join(f'"widget{n}"' for n in range(32))
    donor = {
        "pyproject.toml": f'[project]\nname="app"\ndependencies=[{deps}]\n[tool.ruff]\n'.encode()
    }
    target = {"pyproject.toml": b'[project]\nname="demo"\n'}
    if with_unrelated_tests:
        workflow = b"on: push\njobs:\n  unit:\n    runs-on: ubuntu-latest\n    steps:\n"
        target[".github/workflows/ci.yml"] = (
            workflow + b"      - run: python -m unittest discover -p 'test_one.py'\n"
        )
        target[".github/workflows/smoke.yml"] = (
            workflow + b"      - run: pytest tests/test_one.py -k smoke\n"
        )
        target[".github/workflows/general.yml"] = workflow + b"      - run: pytest\n"
    doc = _wire(_pair(tmp_path, donor, target))
    cards = expanded_cards(doc)
    group = next(c for c in cards if c["id"].endswith("python.others"))
    assert group["source_reason"] == "partial" and group["source_status"] == "hold"
    assert group["sources"][0]["path"] == "pyproject.toml"
    tool = next(c for c in cards if c["id"].endswith("ruff-format"))
    assert tool["sources"][0]["signal"] == "ruff-configuration"
    assert tool["target_reason"] == "unobserved"
    assert tool["target_status"] == "unresolved"
    assert tool["receiving"] == []


@pytest.mark.parametrize("with_other", [False, True])
def test_unmatched_with_or_without_menu(tmp_path: Path, with_other: bool) -> None:
    source = {"app.py": b"backend.build_wheel(path)\n"}
    if with_other:
        source["CONTRIBUTING.md"] = b"# Help\n"
    doc = _wire(_pair(tmp_path, source, {"app.py": b"pass\n"}))
    assert doc["probes"]["outcomes"]["target-unobserved"] == 1
    assert bool(doc["candidates"]) == with_other
    assert not any(c["id"].endswith("install-variants") for c in doc["candidates"])


def test_references(tmp_path: Path) -> None:
    doc = _pair(
        tmp_path, {"io.py": b"rows=csv.reader(f)\n"}, {"load.py": b"data=csv.reader(handle)\n"}
    )
    original = next(c for c in doc["candidates"] if c["id"].endswith("csv-width"))
    raw = [original] * 5
    compact = compact_cards(raw)
    result = {"schema": SCHEMA, "candidates": compact}
    assert expanded_cards(result) == raw and len(encode(compact)) < len(encode(raw))
    source = compact[1]["sources"][0]
    for bad in (source, original["receiving"][0], "r" + "0" * 64, "r", None, 0):
        corrupted = copy.deepcopy(result)
        corrupted["candidates"][2]["receiving"][0] = bad
        with pytest.raises(CrabError):
            expanded_cards(corrupted)
    for field in ("file_sha256", "signal", "first", "last", "url"):
        stale = copy.deepcopy(result)
        stale["candidates"][0]["sources"][0][field] = "changed"
        with pytest.raises(CrabError):
            expanded_cards(stale)
    with pytest.raises(CrabError):
        expanded_cards({**result, "candidates": compact[::-1]})


def test_series(tmp_path: Path) -> None:
    result = _wire(
        _pair(
            tmp_path, {"io.py": b"rows=csv.reader(f)\n"}, {"load.py": b"data=csv.reader(handle)\n"}
        )
    )
    entries = []
    for i, decision in enumerate(("hold", "reject")):
        current = copy.deepcopy(result)
        current["run"] += i
        order = _order()
        if i:
            from dataclasses import replace

            order = replace(order, request="b" * 32)
        current["order"] = order.wire()
        checksum = digest(encode(current))
        receipt = {"order_hash": order.fingerprint, "sha256": checksum}
        review = {"result": current, "receipt": receipt}
        rows = [
            {"id": c["id"], "decision": decision, "reason": "control"}
            for c in current["candidates"]
        ]
        entries.append((review, {**receipt, "decisions": rows}, order.fingerprint, checksum))
    summary = series(entries)
    assert [v["decision"] for v in summary["groups"][0]["votes"]] == ["hold", "reject"]
    with pytest.raises(CrabError):
        series([entries[0], entries[0]])
    review["result"]["run"] += 1
    with pytest.raises(CrabError):
        verified_cards(review, order.fingerprint, checksum)
