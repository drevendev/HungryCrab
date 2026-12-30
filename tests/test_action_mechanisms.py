"""Owned static controls for package inspection, Git ranges and patch records."""

from pathlib import Path

import pytest
from test_action_review import _pair

from hungry_crab.action_contract import expanded_cards
from hungry_crab.action_mechanisms import operations


def _read(source: str) -> dict[str, int]:
    return dict(operations("src/tool.py", source))


_REQUIRED = (
    "import tarfile as tar\n"
    "def check(path, required):\n"
    "    with tar.open(path, 'r:*') as archive:\n"
    "        names = {m.name for m in archive.getmembers() if m.isfile()}\n"
    "    normalized = {x.removeprefix('pkg/') for x in names}\n"
    "    if len(normalized) != len(required):\n"
    "        return False\n"
    "    missing = required - normalized\n"
    "    return not missing\n"
)
_EXCLUDED = (
    "from zipfile import ZipFile as Reader\n"
    "with Reader(wheel, mode='r') as src:\n"
    "    entries = src.namelist()\n"
    "errors = [name for name in entries\n"
    "          if name == 'internal' or name.startswith('internal/')]\n"
)
_RANGE = (
    "def selection(tree, start, end):\n"
    "    refs = [end, '^' + start] if start else [end]\n"
    "    history, rc = git(tree, ['rev-list', '--reverse', *refs])\n"
    "    for rev in history:\n"
    "        git(tree, ['show', rev])\n"
    "    if start:\n"
    "        files = git(tree, ['diff', '--name-status', start, end])\n"
)
_HUNK = "import re\nheader = re.compile(\n    r'^@@ -(\\d+) \\+(\\d+) @@')\n"
_FRAGMENT = (
    "for part in portions:\n"
    "    end = offset + len(part.encode('utf-8'))\n"
    "    spans.append({'patch': part,\n"
    "                  'byte_start': offset, 'byte_end': end})\n"
    "    offset = end\n"
)


def test_member_policies_require_more_than_a_count() -> None:
    assert _read(_REQUIRED) == {"archive-members": 4, "archive-policy": 8}
    assert _read(_EXCLUDED) == {"archive-members": 3, "archive-policy": 5}
    assert _read(_REQUIRED.replace("required - normalized", "len(required) - len(normalized)")) == {
        "archive-members": 4
    }
    assert _read(
        "from tarfile import open as read\n"
        "handle = read(package)\n"
        "names = handle.getnames()\n"
        "if 'meta.json' not in names: raise ValueError\n"
    ) == {"archive-members": 3, "archive-policy": 4}


def test_disjoint_inventory_and_policy_have_no_companion() -> None:
    control = (
        "import zipfile\n"
        "def earlier():\n"
        "    z = zipfile.ZipFile(old)\n"
        "    names = z.infolist()\n"
        "def later(names, required):\n"
        "    return required - names\n"
    )
    assert _read(control) == {"archive-members": 4}
    assert _read(control + _REQUIRED) == {"archive-members": 10, "archive-policy": 14}


def test_direct_membership_and_scalar_comparisons_are_distinct() -> None:
    source = "from zipfile import ZipFile\ndef verify(wheel: ZipFile):\n"
    assert _read(source + "    return 'LICENSE' in wheel.namelist()\n") == {
        "archive-members": 3,
        "archive-policy": 3,
    }
    for scalar in ("len(wheel.namelist())", "wheel.namelist()[0]"):
        assert _read(source + f"    x = {scalar}\n    return x == ref\n") == {"archive-members": 3}


@pytest.mark.parametrize(
    "source",
    [
        _EXCLUDED.replace("mode='r'", "mode='w'"),
        _REQUIRED.replace("'r:*'", "'w:gz'"),
        _REQUIRED.replace("'r:*'", "mode"),
        _EXCLUDED.replace("mode='r'", "**options"),
        _EXCLUDED.replace("zipfile", "not_zipfile"),
        _EXCLUDED.replace("with Reader", "Reader = unrelated\nwith Reader"),
        _EXCLUDED.replace("entries =", "src = other\n    entries ="),
        _REQUIRED.replace("path, required", "path, required, tar"),
        "z = other()\nnames = z.namelist()\nmissing = required - names\n",
        "import tarfile\n# archive.getmembers()\nprint('tarfile.open(path)')\n",
        "from zipfile import ZipFile\nz = ZipFile(pkg, 'a')\nz.infolist()\n",
        "from zipfile import ZipFile\nz = ZipFile(pkg)\nz.write('README')\n",
    ],
)
def test_skip_archive_creation_unbound_or_dynamic_readers(source: str) -> None:
    assert not _read(source)


def test_range_requires_coherent_endpoints_on_the_same_repository() -> None:
    assert _read(_RANGE) == {"range-history": 3, "range-diff": 7}
    assert _read(
        "import subprocess as p\n"
        "p.run(['git', 'log', 'v1..v2'], cwd=repo)\n"
        "p.run(['git', 'diff', 'v1', 'v2'], cwd=repo)\n"
    ) == {"range-history": 2, "range-diff": 3}
    assert _read(
        "git('rev-list', '--topo-order', '--format=%s', first + '..' + last)\n"
        "git('diff', '--no-ext-diff', '--numstat', first, last)\n"
    ) == {"range-history": 1, "range-diff": 2}


def test_history_cap_only_supports_a_separate_overflow_question() -> None:
    source = _RANGE.replace("'--reverse'", "'--reverse', '--max-count=9'")
    assert _read(source) == {"limited-history": 3, "limited-diff": 7}
    assert not _read(source.replace("start, end])", "other, end])"))
    assert not _read(source.replace("=9", "=dynamic"))
    assert not _read(source.replace("'--reverse'", "'--first-parent'"))
    assert _read(
        "git(root, ['log', '--max-count=1', base + '..' + head])\ngit(root, ['diff', base, head])\n"
    ) == {"limited-history": 1, "limited-diff": 2}


@pytest.mark.parametrize("flag", ["--no-merges", "--first-parent", "-n1"])
def test_filtered_history_cannot_support_a_full_range(flag: str) -> None:
    assert not _read(
        f"git(root, ['log', '{flag}', base + '..' + head])\ngit(root, ['diff', base, head])\n"
    )
    assert not _read(_RANGE.replace("'--reverse'", f"'--reverse', '{flag}'"))


@pytest.mark.parametrize(
    "source",
    [
        _RANGE.replace("start, end])", "other, end])"),
        _RANGE.replace("start, end])", "end, start])"),
        _RANGE.replace("tree, ['diff'", "other, ['diff'"),
        _RANGE.replace("if start:", "end = refreshed\n    if start:"),
        _RANGE.replace("*refs", "*dynamic"),
        _RANGE.replace("'^'", "'...'"),
        _RANGE.replace("*refs", "end"),
        _RANGE.replace("start, end])", "start, end, '--', path])"),
        _RANGE.replace("start, end])", "start, end], cwd=other)"),
        (
            "import subprocess as p\n"
            "p.run(['git', 'log', 'v1..v2'], cwd=repo)\n"
            "p.run(['git', 'diff', 'v1', 'v2'], cwd=other)\n"
        ),
        _RANGE.replace("'--name-status'", "'--merge-base'"),
        _RANGE.replace("    if start:", "def unrelated(tree, start, end):\n    if start:"),
        "git('log', 'v1...v2')\ngit('diff', 'v1', 'v2')\n",
        "git('log', 'v1..v2')\ngit('diff', 'v1', 'v3')\n",
        "git('log', 'v1..v2')\ngit('diff', v1, v2)\n",
        "other.git('log', 'a..b')\nother.git('diff', 'a..b')\n",
        "git('log', 'v1..v2')\nprint(\"git('diff', 'v1..v2')\")\n",
    ],
)
def test_unrelated_history_or_diff_stays_unmatched(source: str) -> None:
    assert not _read(source)


def test_git_history_requires_a_bound_repository() -> None:
    assert _read(
        "from git import Repo as Store\n"
        "def read(store: Store):\n"
        "    return store.iter_commits(ref)\n"
    ) == {"git-history": 3}
    assert _read("import git\nr = git.Repo(path)\nr.iter_commits()\n") == {"git-history": 3}
    assert not _read("import git\nother.iter_commits()\n")


def test_hunk_parser_and_fragment_coordinates() -> None:
    assert _read(_HUNK) == {"diff-hunk": 3}
    assert _read(_FRAGMENT) == {"diff-fragment": 4}
    assert _read(
        "if line.startswith('@@ -'):\n"
        "    entry.update(start_byte=lo, end_byte=hi, hunk_header=line)\n"
    ) == {"diff-hunk": 1, "diff-fragment": 2}
    assert not _read(_HUNK.replace("compile", "print"))
    assert not _read("clean(label).startswith('@@ -')\n")
    assert not _read(_FRAGMENT.replace("'patch'", "'payload'"))
    assert not _read(_FRAGMENT.replace("'byte_end'", "'length'"))
    assert not _read("print('@@ -1 +1 @@')\n# hunk_header=title\n")


def test_no_partial_observations_on_truncation_or_bad_tokens() -> None:
    assert not _read(_RANGE + "value = (\n")
    assert not _read(_HUNK + "x + " * 2049 + "y\n")
    assert not _read(_EXCLUDED + "a=1\n" * 17000)
    assert not _read(_HUNK + "#" * (256 << 10))
    assert not _read(_EXCLUDED + "import " + ", ".join(f"m{i}" for i in range(520)) + "\n")
    assert not _read("git([=x])\n")
    for path in ("tests/file.py", "test_upload.py", "conftest.py", "docs.md"):
        assert not list(operations(path, _EXCLUDED))


@pytest.mark.parametrize(
    "source",
    [
        _EXCLUDED + "(",
        _HUNK + "x+" * 2049 + "y",
        _RANGE + "".join(f"git('log', 'v{i}..next')\n" for i in range(65)),
        _REQUIRED + "".join(f"v{i} = [end, '^' + start]\n" for i in range(65)),
        _EXCLUDED + "".join(f"names{i} = src.namelist()\n" for i in range(65)),
    ],
)
def test_strict_scan_signals_incomplete_bindings_and_statements(source: str) -> None:
    assert not _read(source)
    with pytest.raises(ValueError, match="incomplete mechanism scan"):
        list(operations("pkg/app.py", source, strict=True))


def test_observations_reach_held_cards_with_operational_lines(tmp_path: Path) -> None:
    result = _pair(
        tmp_path,
        {
            "read.py": _EXCLUDED.encode(),
            "history.py": b"if commit.type == 'revert': skip()\n",
            "parse.py": _HUNK.encode(),
        },
        {
            "check.py": _REQUIRED.encode(),
            "inspect.py": _RANGE.encode(),
            "split.py": _FRAGMENT.encode(),
        },
    )
    cards = {c["id"]: c for c in expanded_cards(result)}
    for name, source, target in [
        ("archive-members", "archive-policy", [("archive-policy", 8), ("archive-members", 4)]),
        ("git-range", "git-revert", [("range-diff", 7), ("range-history", 3)]),
        ("diff-fragments", "diff-hunk", [("diff-fragment", 4)]),
    ]:
        card = cards[f"crab:code:code.{name}"]
        assert card["transfer"] == "hold" and card["target_status"] == "mechanism"
        assert card["sources"][0]["signal"] == source
        assert [(link["signal"], link["first"]) for link in card["receiving"]] == target
    assert "same-count" in cards["crab:code:code.archive-members"]["what"]
    assert "partial revert" in cards["crab:code:code.git-range"]["what"]
