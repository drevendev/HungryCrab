"""Owned, non-executed Python snippets for operation indexing."""

import pytest

from hungry_crab.action_python import operations


def _read(source: str) -> list[tuple[str, int]]:
    return list(operations("pkg/module.py", source))


def test_aliased_calls_and_physical_lines() -> None:
    assert _read(
        "import csv as c\n"
        "from urllib.parse import (urlsplit as parse,\n unquote as decode)\n"
        "parts = parse(\n link)\n"
        "p = decode(parts.path)\n"
        "dialect=c.Sniffer().sniff(sample)\n"
        "r=c.reader(handle, dialect)\n"
        "w=c.DictWriter(other, fieldnames=columns)\n"
        "def inner(c):\n    c.writer(not_csv)\n"
        "c = dummy\nc.writer(file)\n"
    ) == [
        ("url-split", 4),
        ("url-decode", 6),
        ("csv-dialect", 7),
        ("csv-reader-call", 8),
        ("csv-writer-call", 9),
    ]


def test_workflow_key_literal_line() -> None:
    assert _read(
        "cwd = step.get(\n    'working-directory', job.get('working-directory'))\n"
        "cwd = other.get(key, 'working-directory')\n"
        "cwd = dynamic.get('working-directory' + extension)\n"
    ) == [("cwd-lookup", 2)]


def test_process_capture_and_timeout() -> None:
    assert _read(
        "import subprocess as proc\n"
        "from subprocess import check_output as read, PIPE as out\n"
        "proc.run(args, capture_output=True)\n"
        "proc.run(args, stdout=proc.PIPE)\n"
        "proc.run(args, stdout=out)\n"
        "read(['git','log'], timeout=0.25)\n"
        "read(cmd)\n"
        "proc.run([make(timeout=0)],\n    capture_output=True)\n"
        "read(args, timeout=0)\n"
        "read(cmd, timeout=None)\n"
        "read(cmd, timeout=timeout)\n"
        "proc.run(args, capture_output=True, **kwargs)\n"
        "proc.run(args, capture_output=False)\n"
        "read(cmd, timeout=1+2)\n"
    ) == [
        ("process-capture", 3),
        ("process-capture", 4),
        ("process-capture", 5),
        ("git-history", 6),
        ("process-timeout", 6),
        ("process-capture", 7),
        ("process-capture", 8),
    ]


def test_truncating_writes_and_replacements() -> None:
    assert _read(
        "from pathlib import Path as File\n"
        "import os as system\n"
        "system.replace(temp, final)\n"
        "File(temp).replace(final)\n"
        "File(final).write_text(value)\n"
        "p = File(final)\n"
        "p.write_bytes(data)\n"
        "with p.open('wb') as stream: pass\n"
        "with open(final, mode='w') as stream: pass\n"
        "def save(dest: File):\n"
        "    dest.replace(final)\n"
        "p = p.read_text()\n"
        "p.replace('a','b')\n"
        "s=File(final).read_text()\n"
        "s.replace('x', 'y')\n"
        "open(p,'x')\n"
        "open(p,'ab')\n"
        "def other(open):\n    open(p,'wb')\n"
    ) == [
        ("atomic-replace", 3),
        ("atomic-replace", 4),
        ("direct-write", 5),
        ("direct-write", 7),
        ("direct-write", 8),
        ("direct-write", 9),
        ("atomic-replace", 11),
    ]


def test_patterns_and_paths() -> None:
    assert _read(
        "import re\n"
        "from pathlib import PurePath as P\n"
        "from fnmatch import fnmatchcase as check\n"
        "def pattern_to_regex(glob):\n"
        "    return re.compile(convert(glob))\n"
        "word = re.compile(name)\n"
        "if check(path, pattern):\n"
        "    path=P(path)\n"
        "    ok=path.full_match(glob)\n"
        "ok=P(root).match(glob)\n"
    ) == [
        ("pattern-compile", 4),
        ("pattern-compile", 5),
        ("path-match", 7),
        ("path-match", 9),
        ("path-match", 10),
    ]


def test_lock_apis_and_thread_lock_control() -> None:
    assert _read(
        "import fcntl as os_lock\n"
        "from msvcrt import locking, LK_UNLCK\n"
        "from fasteners import InterProcessLock as ProcessGuard\n"
        "guard = ProcessGuard(path)\n"
        "guard.acquire()\n"
        "guard.release()\n"
        "os_lock.flock(fd, os_lock.LOCK_EX | os_lock.LOCK_NB)\n"
        "locking(fd,LK_UNLCK,1)\n"
        "guard=threading.Lock()\n"
        "guard.acquire()\n"
        "guard.release()\n"
        "locking(fd,flag,1)\n"
    ) == [
        ("lock-acquire", 4),
        ("lock-acquire", 5),
        ("lock-release", 6),
        ("lock-acquire", 7),
        ("lock-release", 8),
    ]


def test_qualified_bases() -> None:
    assert _read(
        "import fasteners as fs\n"
        "import csv as c\n"
        "class Guard(fs.InterProcessLock):\n    pass\n"
        "guard=Guard(path)\n"
        "class Export(c.Dialect):\n    pass\n"
        "class Unrelated(other.InterProcessLock):\n    pass\n"
        "Unrelated(path)\n"
    ) == [("lock-acquire", 5), ("csv-dialect", 6)]


def test_git_vectors_wrappers_and_classification() -> None:
    assert _read(
        "from subprocess import run as invoke\n"
        "from my_project import cmd\n"
        "invoke(['git', 'log', '--pretty=oneline'])\n"
        "git(root,['rev-list', *args])\n"
        "git(root,['diff',base,head])\n"
        "cmd.run(f'git log {options}')\n"
        "if commit.type == 'revert':\n    skip()\n"
        "invoke(['echo', 'git', 'diff'])\n"
        "cmd.run(f'{text} git log')\n"
        "git(root, [command, 'log'])\n"
        "git(root, ['log' + suffix, revision])\n"
        "cmd.run('git diff' + suffix)\n"
    ) == [
        ("git-history", 3),
        ("git-history", 4),
        ("git-diff", 5),
        ("git-history", 6),
        ("git-revert", 7),
    ]


def test_actual_table_row_and_timings() -> None:
    assert _read(
        "cells = _align_column(values, 'left')\n"
        "rows.append(\n"
        "    f'| {name} | ' + ' | '.join(cells) + ' |')\n"
        "ordered = sorted(items, key=lambda x: durations.get(x.nodeid, 0))\n"
        "short = test_timings[item]\n"
        "print('sorted(items, key=lambda x: durations[x])')\n"
        "rows.append('|')\n"
    ) == [
        ("table-format", 1),
        ("table-assembly", 3),
        ("table-row", 3),
        ("duration-lookup", 4),
        ("duration-order", 4),
        ("duration-lookup", 5),
    ]


@pytest.mark.parametrize(
    "snippet",
    [
        "csv.reader(handle)\n",
        "import other as csv\ncsv.reader(handle)\n",
        "import csv\nother.csv.reader(handle)\n",
        "import csv\n# csv.writer(f)\ntext='csv.reader(f)'\n",
        "import csv\ndef read():\n    csv=unknown\n    csv.reader(handle)\n",
        "import csv\nfor csv in others:\n    csv.reader(handle)\n",
        "import csv\nmessage = f'{csv.reader(handle)}'\n",
        "import csv\ncsv.reader(handle)\n(",
        "import csv\ncsv.reader(handle)\n" + "x+" * 2500 + "y",
        "import csv\ncsv.reader(handle)\n" + "x=1\n" * 20000,
        "import csv\ncsv.reader(handle)\n#" + "x" * (256 << 10),
    ],
)
def test_skip_unbound_shadowed_or_incomplete_sources(snippet: str) -> None:
    assert not _read(snippet)


@pytest.mark.parametrize(
    "path", ["tests/read.py", "pkg/test_input.py", "conftest.py", "example.md"]
)
def test_skip_test_and_non_python_files(path: str) -> None:
    assert not list(operations(path, "import csv\ncsv.reader(f)\n"))
