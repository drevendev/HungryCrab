"""Owned controls for operation roles at the physical receiving line."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_action_review import _pair

from hungry_crab.action_foreign import operations as foreign
from hungry_crab.action_python import operations

_LINK = (
    "from pathlib import Path as File\n"
    "from urllib.parse import urlsplit as split, unquote as decode\n"
    "parts = split(uri)\n"
    "path = decode(parts.path)\n"
)


@pytest.mark.parametrize(
    ("use", "line"),
    [
        ("present = File(path).is_file()", 5),
        ("item = File(decode(split(uri).path)).resolve()", 5),
        ("candidate = File(base, path)\ntext = candidate.read_text()", 6),
        ("rel = decode(parts.path).lstrip('/')\nFile(base, rel).exists()", 6),
        ("base = File(directory)\nitem = base / path\nitem.stat()", 7),
        ("with open(path, 'rb') as f:\n    data = f.read()", 5),
        ("import os\nif os.path.isfile(parts.path): pass", 6),
    ],
)
def test_local_path_consumer(use: str, line: int) -> None:
    assert ("url-local", line) in operations("link.py", _LINK + use)


@pytest.mark.parametrize(
    "use",
    [
        "request(path)",
        "File(other).is_file()",
        "File(parts.hostname).is_file()",
        "File(decode(parts.fragment)).read_text()",
        "path = body\nwith open(path): pass",
        "path, other = (obj.path, text)\nopen(path)",
        "(other, (path, tail)) = record\nopen(path)",
        "p = File(parts.path)\np: File = current_config\np.read_text()",
        "path += unrelated\nopen(path)",
        "parts = path = other\nopen(path)",
        "if path := default:\n    open(path)",
        "def unrelated():\n    File(path).resolve()",
        "def unrelated(path):\n    File(path).exists()",
        "report = File(path)\nreport = unknown\nreport.read_bytes()",
        "File(path)",
        "open = browser.open\nopen(path)",
        "File = browser.Page\nFile(path).exists()",
    ],
)
def test_local_path_must_reach_the_consumer(use: str) -> None:
    hits = {signal for signal, _ in operations("link.py", _LINK + use)}
    assert hits == {"url-split", "url-decode"}


def test_javascript_url_receiver_requires_linked_filesystem_consumer() -> None:
    parsed = "const u = new URL(input);\n"
    decoded = "const file = decodeURIComponent(u.pathname);\n"
    local = "return fs.readFileSync(file, 'utf8');"
    assert ("url-local", 2) in foreign("main.js", parsed + "fs.existsSync(u.pathname);")
    assert ("url-local", 3) in foreign("main.js", parsed + decoded + local)
    for code in (
        parsed + "location.href = u.href;",
        parsed + decoded + "fetch(file);",
        parsed + decoded + "fs.existsSync(other);",
        parsed + decoded + "function unrelated(file) {\n" + local + "\n}",
        parsed + "const file = decodeURIComponent(url.pathname);\n" + local,
        "/*\n" + parsed + decoded + local + "\n*/",
    ):
        assert "url-local" not in dict(foreign("main.js", code))


def test_final_writer_survives_scratch_and_create_only_decoys() -> None:
    code = (
        "from pathlib import Path\n"
        "Path(scratch).write_text('x')\n"
        "Path('stage/output.json').write_text('x')\n"
        "open(unknown, 'w')\n"
        "open(final, 'x')\n"
        "tmp = Path(temporary_file)\n"
        "tmp.write_bytes(payload)\n"
        "def publish(final_path: Path):\n"
        "    final_path.write_bytes(payload)\n"
        "    final_path = Path(temp)\n"
        "    final_path.write_bytes(payload)\n"
        "    open(final_path, 'w')\n"
    )
    assert list(operations("writer.py", code)) == [("direct-write", 9)]


def test_read_before_update_distinguishes_public_target_from_worker_output() -> None:
    code = (
        "from pathlib import Path\n"
        "Path(output).write_text(payload)\n"
        "Path(temporary / 'report').write_text(payload)\n"
        "target = directory / name\n"
        "old = target.read_text() if target.is_file() else None\n"
        "if old != payload:\n"
        "    target.write_text(payload)\n"
    )
    assert list(operations("writer.py", code)) == [("direct-write", 7)]


@pytest.mark.parametrize(
    "binding",
    [
        "target = Path(tmp) / 'derived.html'",
        "folder = Path(temporary)\ntarget = folder / 'report.html'",
        "folder = stage\ntarget = Path(folder, 'final')",
    ],
)
def test_scratch_alias_is_not_promoted_by_a_read(binding: str) -> None:
    code = "from pathlib import Path\n" + binding + "\n"
    code += "prev = target.read_text()\ntarget.write_text(data)\n"
    assert not list(operations("writer.py", code))


def test_duration_lookup_needs_test_identity_or_test_history() -> None:
    code = (
        "durations.append((closed - opened).days)\n"
        "ordered = sorted(durations)\n"
        "by_id = durations.get(issue.id, 0)\n"
        "default = durations.get(issue.id, test_duration)\n"
        "opaque = sorted(rows, key=lambda x: durations.get(x.id, 0))\n"
        "timings[issue] = duration\n"
        "durations[report.nodeid] = report.duration\n"
        "scheduled = sorted(items, key=lambda x: test_durations.get(x.id, fallback))\n"
    )
    assert list(operations("history.py", code)) == [
        ("duration-lookup", 7),
        ("duration-lookup", 8),
        ("duration-order", 8),
    ]


def test_snippet_formatter_needs_source_context() -> None:
    code = (
        "def format_code(color):\n    return color\n"
        "formatter.format_code(code)\n"
        "format_code(code)\n"
        "format_code(palette)\n"
        "format_code(src.color)\n"
        "format_str(title)\n"
        "format_code(snippet)\n"
        "from black import format_str as polish\n"
        "polish(body, mode=mode)\n"
        "from colors import format_code\n"
        "format_code(src)\n"
    )
    assert list(operations("format.py", code)) == [("snippet-format", 8), ("snippet-format", 10)]


def test_pair_prefers_real_writer_and_omits_wrong_domains(tmp_path: Path) -> None:
    donor = {
        "commit.py": b"import os\nos.replace(staged, final)\n",
        "links.js": b"return decodeURIComponent(path);\n",
        "schedule.py": b"previous = test_durations.get(item, default)\n",
        "colors.py": b"def format_code(color):\n    return color\n",
    }
    receiver = {
        **{
            f"scratch{i}.py": b"from pathlib import Path\nPath(staged).write_bytes(payload)\n"
            for i in range(4)
        },
        "write.py": b"from pathlib import Path\nPath(final).write_text(data)\n",
        "local.py": b"File(other).is_file()\n",
        "browser.js": b"const u = new URL(href);\nlocation.href = u.href;\n",
        "network.py": (_LINK + "request(path)").encode(),
        "history.py": b"ordered = sorted(durations)\n",
        "blocks.py": b"def mask_fenced_blocks(s): return s\n",
    }
    doc = _pair(tmp_path, donor, receiver)
    cards = {card["id"].split(".")[-1]: card for card in doc["candidates"]}
    assert cards["output-publication"]["receiving_paths"] == ["write.py"]
    assert not ({"url-components", "timing-history", "snippet-boundary"} & cards.keys())
