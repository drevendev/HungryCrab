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
_SPLIT = re.compile(
    r"^\s*const\s+(\w+)\s*=\s*(?:new\s+URL|url\.parse)\(\s*[\w.]+\s*\)(?:\s*;)?\s*$"
)
_DECODE = re.compile(
    r"^\s*const\s+(\w+)\s*=\s*decodeURIComponent\(\s*(\w+)\.pathname\s*\)(?:\s*;)?\s*$"
)
_LOCAL = re.compile(
    r"^\s*(?:return\s+|const\s+\w+\s*=\s*)?(?:await\s+)?"
    r"fs\.(?:promises\.)?(?:readFile|stat|exists)(?:Sync)?\(\s*(\w+)(\.pathname)?\s*[,)]"
)


def operations(path: str, text: str) -> Iterator[tuple[str, int]]:
    """Ignore quoted bodies, comments and multiline templates. Never publish matched text."""
    if _TEST.search(path) or path.endswith(("_test.go", ".test.js", ".spec.js", ".min.js")):
        return
    go = path.endswith(".go")
    quote = ""
    # Accept only adjacent statements. A new block or reassignment breaks the chain.
    parts = decoded = ""
    for line_no, line in enumerate(text.split("\n"), 1):
        next_parts = next_decoded = ""
        if not quote and len(line) <= 2048:
            if go and _GO.match(line):
                yield "cwd-field", line_no
            if not go and (match := _JS.match(line)):
                yield (
                    "url-decode" if match["call"] == "decodeURIComponent" else "url-split",
                    line_no,
                )
                if parsed := _SPLIT.match(line):
                    next_parts = parsed[1]
                elif (value := _DECODE.match(line)) and value[2] == parts:
                    next_decoded = value[1]
            elif (
                not go
                and (lookup := _LOCAL.match(line))
                and lookup[1] == (parts if lookup[2] else decoded)
            ):
                yield "url-local", line_no
        parts, decoded = next_parts, next_decoded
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
