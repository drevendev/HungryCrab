"""Narrow Go field and JavaScript URL observations, without running a parser plugin."""

from __future__ import annotations

import re
from collections.abc import Iterator

_TEST = re.compile(r"(?:^|/)(?:testdata|tests?|__tests__|fixtures?|vendor|node_modules)/")
_GO = re.compile(r'^\s*(?:case\s+"working-directory"\s*:|(?:WorkingDirectory|WorkingDir)\s+\*?\w+)')
_JS = re.compile(
    r"^\s*(?:return\s+|(?:(?:const|let|var)\s+)?[\w$.]+\s*=\s*)"
    r"(?P<call>decodeURIComponent|new\s+URL|url\.parse)\s*\("
)


def operations(path: str, text: str) -> Iterator[tuple[str, int]]:
    """Ignore quoted bodies, comments and multiline templates. Never publish matched text."""
    if _TEST.search(path) or path.endswith(("_test.go", ".test.js", ".spec.js", ".min.js")):
        return
    go = path.endswith(".go")
    quote = ""
    for line_no, line in enumerate(text.split("\n"), 1):
        if not quote and len(line) <= 2048:
            if go and _GO.match(line):
                yield "cwd-field", line_no
            if not go and (match := _JS.match(line)):
                yield (
                    "url-decode" if match["call"] == "decodeURIComponent" else "url-split",
                    line_no,
                )
        i = 0
        while i < len(line):
            ch = line[i]
            if quote == "*/":
                if line.startswith("*/", i):
                    quote = ""
                    i += 1
            elif quote:
                if ch == "\\" and (not go or quote != "\x60"):
                    i += 1
                elif ch == quote:
                    quote = ""
            elif line.startswith("//", i):
                break
            elif line.startswith("/*", i):
                quote = "*/"
                i += 1
            elif ch in "'\"\x60":
                quote = ch
            i += 1
