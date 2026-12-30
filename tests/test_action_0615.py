"""Paired operations exercise both the trusted producer and offline receipt boundary."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
from test_action_0614 import _wire
from test_action_crabbing import _order
from test_action_review import _pair

from hungry_crab.action_contract import PAIRED, expanded_cards, validate_projection
from hungry_crab.action_index import PROBES, _matches
from hungry_crab.action_operations import BY_ID, V4_BY_ID
from hungry_crab.errors import CrabError


def _operation(doc: dict[str, Any], suffix: str) -> dict[str, Any]:
    return next(c for c in expanded_cards(doc) if c["id"].endswith("." + suffix))


def test_operations_and_companion_lines(tmp_path: Path) -> None:
    result = _wire(
        _pair(
            tmp_path,
            {
                "match.py": b"from fnmatch import translate\ncompile_me = translate(rule)\n",
                "parse.go": b'package app\nswitch k {\ncase "working-directory":\n}\n',
                "link.js": b"// comment\nconst file = decodeURIComponent(uri);\n",
                "commits.py": b"history = git(['log'])\n",
                "duration.py": b"time = test_durations.get(node, average)\n",
                "io.py": b"import os\nos.replace(tmp, dest)\n",
                "tool.py": b"import subprocess\nsubprocess.run(args,timeout=10)\n",
                "writer.py": b"import csv\ncsv.Sniffer().sniff(sample)\n",
                "lock.py": b"import fasteners\nlock = fasteners.InterProcessLock(path)\n",
                "table.py": b"cells = _format_row(values)\n",
                "action.yml": (
                    b"runs:\n"
                    b"  using: composite\n"
                    b"  steps:\n"
                    b"    - shell: bash\n"
                    b"      run: twine check dist/*\n"
                ),
            },
            {
                "selector.py": b"from fnmatch import fnmatchcase\nif fnmatchcase(p,pat): pass\n",
                "pipeline.py": b'root = step.get(\n    "working-directory", default)\n',
                "link.py": (
                    b"from urllib.parse import urlsplit,unquote\n"
                    b"parts = urlsplit(url)\n"
                    b"path=unquote(parts.path)\n"
                    b"from pathlib import Path\n"
                    b"Path(path).is_file()\n"
                ),
                "git.py": (
                    b"commits = git(root, ['rev-list', head, '^' + base])\n"
                    b"files = git(root, ['diff', base, head])\n"
                ),
                "io.py": b"from pathlib import Path\nPath(dest).write_bytes(payload)\n",
                "tool.py": b"import subprocess\nsubprocess.check_output(cmd)\n",
                "rows.py": b"import csv\nw = csv.writer(output)\n",
                "guard.py": (
                    b"import fcntl\n"
                    b"fcntl.flock(fd, fcntl.LOCK_EX)\n"
                    b"fcntl.flock(fd, fcntl.LOCK_UN)\n"
                ),
                "overview.py": b"rows.append(f'| {name} | {total} |')\n",
                ".github/workflows/ship.yml": (
                    b"jobs:\n"
                    b"  unit:\n"
                    b"    runs-on: ubuntu-latest\n"
                    b"    steps:\n"
                    b"      - run: uv run pytest --durations=10\n"
                    b"      - run: python -m twine check dist/*\n"
                ),
            },
        )
    )
    expected = {
        "path-boundary": ("selector.py", 2),
        "command-directory": ("pipeline.py", 2),
        "url-components": ("link.py", 5),
        "git-range": ("git.py", 2),
        "output-publication": ("io.py", 2),
        "process-timeout": ("tool.py", 2),
        "csv-dialect": ("rows.py", 2),
        "lock-lifetime": ("guard.py", 2),
        "table-projection": ("overview.py", 1),
        "distribution-check": (".github/workflows/ship.yml", 6),
        "timing-history": (".github/workflows/ship.yml", 5),
    }
    assert len({p.key for p in PROBES}) == len(PROBES) == len(BY_ID) + 7
    assert len(expected) == len(V4_BY_ID)
    assert sum(result["probes"]["outcomes"].values()) == len(PROBES)
    assert result["probes"]["definitions"] == {"prey": "composite", "maw": "unseen"}
    names = {c["id"] for c in expanded_cards(result)}
    assert not (set(V4_BY_ID) - names)
    for name, location in expected.items():
        card = _operation(result, name)
        anchor = card["receiving"][0]
        assert (anchor["path"], anchor["first"]) == location
        assert card["target_status"] == "mechanism" and card["transfer"] == "hold"
        assert card["sources"][0]["scope"] == "observation"
    for name, line in (("git-range", 1), ("lock-lifetime", 3)):
        assert _operation(result, name)["receiving"][1]["first"] == line
    for role in ("definition", "companion"):
        changed = copy.deepcopy(result)
        if role == "definition":
            changed["probes"]["definitions"]["prey"] = "unsupported"
        else:
            card = next(c for c in changed["candidates"] if c["id"].endswith("git-range"))
            card["receiving"][1]["file_sha256"] = "0" * 64
        with pytest.raises(CrabError):
            validate_projection(_order(), changed)


@pytest.mark.parametrize(
    "flag", ["--", "--help", "--version", "-h", "-V", "--co", "--collect-only"]
)
def test_timing_nonruns(flag: str) -> None:
    wf = f"jobs:\n  test:\n    steps:\n      - run: pytest {flag} --durations=2\n"
    assert "pytest-durations" not in dict(_matches(".github/workflows/test.yml", wf))


def test_pure_paths_cannot_write() -> None:
    code = "from pathlib import PurePath\np=PurePath('a')\n"
    code += "p.replace('b')\nPurePath('b').write_text('c')\n"
    assert not set(dict(_matches("p.py", code))) & {"atomic-replace", "direct-write"}


def test_operation_roles_and_holds(tmp_path: Path) -> None:
    result = _wire(
        _pair(
            tmp_path,
            {"main.py": b"from fnmatch import translate\nexpr = translate(word)\n"},
            {"main.py": b"from fnmatch import fnmatchcase\nfound=fnmatchcase(p,rule)\n"},
        )
    )
    for role in ("sources", "receiving"):
        broken = copy.deepcopy(result)
        card = next(c for c in broken["candidates"] if c["id"] in BY_ID)
        card[role][0]["signal"] = "test-command"
        with pytest.raises(CrabError):
            validate_projection(_order(), broken)
    result["probes"]["definitions"]["prey"] = "guessed"
    with pytest.raises(CrabError):
        validate_projection(_order(), result)


def test_descriptor_visible_even_without_a_pair_and_legacy_counts(tmp_path: Path) -> None:
    doc = _wire(
        _pair(
            tmp_path,
            {"action.yaml": b"runs:\n  using: node24\n  main: app.js\n"},
            {"app.py": b"pass\n"},
        )
    )
    assert doc["probes"]["definitions"]["prey"] == "unsupported"
    assert not any(c["id"] in BY_ID for c in expanded_cards(doc))
    assert "unsupported / unseen" in doc["pages"]["menu"][0]
    doc["schema"] = PAIRED
    del doc["probes"]["checks"]
    del doc["probes"]["definitions"]
    with pytest.raises(CrabError):
        validate_projection(_order(), doc)
    doc["probes"]["outcomes"] = {"source-unobserved": 7}
    validate_projection(_order(), doc)


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("app.js", "/*\nconst file = decodeURIComponent(path)\n*/"),
        ("app.js", "const template = \x60\nreturn new URL(input)\n\x60;"),
        ("logic.go", '// case "working-directory":'),
        ("logic.go", 'var text = \x60\ncase "working-directory":\n\x60'),
        ("check_test.go", 'case "working-directory":'),
        ("tests/example.js", "return decodeURIComponent(path)"),
        ("action.yml", "runs:\n  using: node20\n  main: npm test\n"),
    ],
)
def test_foreign_prose_and_test_cases(path: str, text: str) -> None:
    assert not (set(dict(_matches(path, text))) - {"action-definition"})
