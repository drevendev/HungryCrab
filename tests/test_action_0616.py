"""Versioned operation evidence, anonymous suppression and review accounting."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_action_0614 import _wire
from test_action_crabbing import _order
from test_action_review import _pair

from hungry_crab.action_contract import AGGREGATE, validate_projection
from hungry_crab.action_index import PROBES
from hungry_crab.action_order import digest, encode
from hungry_crab.action_python import operations
from hungry_crab.action_review import operation_matrix, reconcile, series
from hungry_crab.errors import CrabError


def test_dual_capture_requires_independent_bound_channels() -> None:
    src = (
        "from subprocess import PIPE, Popen\n"
        "Popen(cmd, stdout=PIPE, stderr=PIPE)\n"
        "Popen(cmd, stderr=PIPE)\n"
        "Popen(cmd, stdout=PIPE, stderr=STDOUT)\n"
        "Popen(cmd, stdout=PIPE, stderr=PIPE, **kw)\n"
        "PIPE = other\nPopen(cmd, stdout=PIPE, stderr=PIPE)\n"
    )
    assert list(operations("main.py", src)) == [("separate-pipes", 2)]


def test_assembled_rows(tmp_path: Path) -> None:
    result = _wire(
        _pair(
            tmp_path,
            {"grid.py": b"for row in rows:\n    out.append(self._stringify_row(row, width))\n"},
            {
                "view.py": (
                    b"lines.append('| key | count | url |')\n"
                    b"lines.append('| --- | --- | --- |')\n"
                    b"for key, value, url in [('a', None, 'left'), ('b', 0, 'right')]:\n"
                    b"    cells = ['' if value is None else str(value)]\n"
                    b"    lines.append(\n"
                    b"        f'| {key} | ' + ' | '.join(cells) + f' | [visit]({url}) |')\n"
                )
            },
        )
    )
    card = next(c for c in result["candidates"] if c["id"].endswith(".table-projection"))
    assert card["receiving"][0]["first"] == 6 and card["maw_state"] == "table-assembly"
    assert ("table-row", 1) in operations("view.py", "yield ' | '.join(cells)\n")
    assert not list(operations("view.py", "out.append(a | b)\nprint(' | '.join(items))\n"))


def test_empty_and_legacy(tmp_path: Path) -> None:
    result = _wire(_pair(tmp_path, {"app.py": b"pass\n"}, {"worker.py": b"pass\n"}))
    matrix = operation_matrix(result)
    assert matrix["coverage"] == "all"
    assert not result["candidates"]
    assert matrix["checks"].keys() == {p.key for p in PROBES}
    assert matrix["outcomes"] == {"source-unobserved": len(PROBES)}
    assert "code.archive-members" in "\n".join(result["pages"]["menu"])
    result["schema"] = AGGREGATE
    del result["probes"]["checks"]
    result["probes"]["outcomes"] = {"source-unobserved": 18}
    validate_projection(_order(), result)
    assert operation_matrix(result)["coverage"] == "aggregate-only"
    assert not operation_matrix(result)["checks"]
    result["probes"]["outcomes"]["source-unobserved"] += 1
    with pytest.raises(CrabError):
        validate_projection(_order(), result)


def test_token_limit_marks_the_index_incomplete(tmp_path: Path) -> None:
    source = b"import zipfile\nentries = zipfile.ZipFile(a).namelist()\n" + b"z = 1\n" * 17000
    result = _wire(_pair(tmp_path, {"data.py": source}, {"app.py": b"pass\n"}))
    assert result["observations"]["prey"]["skipped"] == 1
    assert result["probes"]["checks"]["code.archive-members"]["source"] == "incomplete"


def test_scoped_reasons_and_tampering(tmp_path: Path) -> None:
    result = _wire(
        _pair(
            tmp_path,
            {"reader.py": b"rows = csv.reader(f)\n", "large.py": b"x" * 270000},
            {"big.py": b"y" * 270000, "reports.py": b"csv.writer(handle)\n"},
        )
    )
    checks = result["probes"]["checks"]
    assert checks["code.csv-width"] == {
        "source": "observed",
        "target": "incomplete",
        "outcome": "target-incomplete",
    }
    assert checks["code.csv-output"] == {
        "source": "incomplete",
        "target": "observed",
        "outcome": "source-incomplete",
    }
    for field, value in (
        ("source", "incomplete"),
        ("target", "unobserved"),
        ("outcome", "paired"),
        ("path", "secret"),
    ):
        bad = copy.deepcopy(result)
        bad["probes"]["checks"]["code.csv-width"][field] = value
        with pytest.raises(CrabError):
            validate_projection(_order(), bad)
    checks["made-up"] = checks.pop("code.csv-width")
    with pytest.raises(CrabError):
        validate_projection(_order(), result)


def test_hidden_operation_cannot_be_identified_by_elimination(tmp_path: Path) -> None:
    entry = {"id": "crab:code:code.csv-width", "status": "rejected", "reason": "canary"}
    result = _wire(
        _pair(
            tmp_path,
            {"io.py": b"csv.reader(f)\ncsv.writer(f)\n"},
            {
                "data.py": b"csv.reader(handle)\ncsv.writer(handle)\n",
                ".crab.yml": b"license: MIT\nledger: repo\n",
                ".crab/ledger.json": encode({"entries": [entry]}),
            },
        )
    )
    matrix = operation_matrix(result)
    assert matrix["coverage"] == "visible-only"
    assert matrix["withheld"] == 1
    assert list(matrix["checks"]) == ["code.csv-output"]
    assert b"code.csv-width" not in encode(result)
    assert b"canary" not in encode(result)
    result["probes"]["checks"]["code.csv-width"] = result["probes"]["checks"]["code.csv-output"]
    with pytest.raises(CrabError):
        validate_projection(_order(), result)


def test_hub_counts_and_production_preference(tmp_path: Path) -> None:
    donor = {f"tests/h{i}.py": b"x = 1\n" for i in range(3)}
    donor["z.py"] = b"x = 2\n"
    donor["main.py"] = b"import tests.h0\nimport tests.h1\nimport tests.h2\nimport z\n"
    result = _wire(_pair(tmp_path, donor, {"a.py": b"x = 3\n"}))
    hub = next(c for c in result["candidates"] if "hubs" in c)
    assert hub["sources"][0]["path"] == "z.py"
    assert hub["hubs"] == {"declared": 4, "selected": 3, "resolved": 3, "usable": 3}
    assert hub["source_status"] == "hold"
    hub["hubs"]["usable"] = True
    with pytest.raises(CrabError):
        validate_projection(_order(), result)


def test_manual_and_direct_credit(tmp_path: Path) -> None:
    result = _wire(_pair(tmp_path, {"io.py": b"csv.reader(f)\n"}, {"data.py": b"csv.reader(g)\n"}))
    [card] = result["candidates"]
    receipt = {"order_hash": _order().fingerprint, "sha256": digest(encode(result))}
    review = {"result": result, "receipt": receipt}
    vote: dict[str, Any] = {
        "id": card["id"],
        "reason": "row size",
        "decision": "keep",
        "kind": "new",
        "target": "reader",
        "check": "short and quoted rows",
        "relevance": "direct",
    }
    rows = {**receipt, "decisions": [vote]}
    args = (review, rows, receipt["order_hash"], receipt["sha256"])
    with pytest.raises(CrabError, match="location origin"):
        reconcile(*args)
    vote["location"] = "manual"
    assert reconcile(*args)["reviewed"] == 1
    vote["exact_target"] = card["receiving"][0]["url"]
    with pytest.raises(CrabError, match="location origin"):
        reconcile(*args)
    vote["location"] = "delivered"
    actual = series([args])["groups"][0]["votes"][0]
    assert (actual["location"], actual["relevance"]) == ("delivered", "direct")
    vote["relevance"] = "guessed"
    with pytest.raises(CrabError, match="relevance"):
        reconcile(*args)
