"""Narrow lexical roles for Python operation signals. No expression evaluation."""

from __future__ import annotations

import re

_TEST_DATA = {"test_duration", "test_durations", "test_timings"}
_TEST_IDS = {"nodeid", "node_id", "test_id", "test_ids", "test_name", "test", "tests", "test_item"}
_SNIPPETS = {"code", "src", "src_contents", "source_code", "python_code", "snippet", "code_block"}
_PUBLISHED = {"final", "published", "destination", "dest", "target", "report"}
_SCRATCH = {
    "tmp",
    "tmpdir",
    "temp",
    "tempdir",
    "tempfile",
    "temporary",
    "stage",
    "staged",
    "staging",
    "scratch",
    "fixture",
    "cache",
    "intermediate",
    "draft",
    "partial",
}
_URL = {"urllib.parse.urlsplit", "urllib.parse.urlparse"}
_DECODE = {"urllib.parse.unquote", "urllib.parse.unquote_to_bytes", "urllib.request.url2pathname"}
_LOOKUPS = {
    "open",
    "builtins.open",
    "io.open",
    "os.stat",
    "os.path.isfile",
    "os.path.isdir",
    "os.path.exists",
    "os.path.realpath",
}
_PATH_METHODS = {
    "open",
    "resolve",
    "read_text",
    "read_bytes",
    "is_file",
    "is_dir",
    "exists",
    "stat",
}
_ASSIGNMENTS = {
    "=",
    "+=",
    "-=",
    "*=",
    "/=",
    "//=",
    "%=",
    "@=",
    "**=",
    "&=",
    "|=",
    "^=",
    ">>=",
    "<<=",
}


def forget_rebound(words: list[str], scope: dict[str, str]) -> None:
    """Invalidate prior roles for bindings outside the simple assignment grammar."""
    depth = start = 0
    for i, word in enumerate(words):
        if word in ("(", "[", "{"):
            depth += 1
        elif word in (")", "]", "}"):
            depth -= 1
        elif word == ":=" and i:
            if scope.get(words[i - 1], "").startswith("#url-"):
                scope[words[i - 1]] = ""
        elif not depth and word in _ASSIGNMENTS:
            # Include tuple targets and chained assignments. Ignore keyword arguments.
            for token in words[start:i]:
                if scope.get(token, "").startswith("#url-") or scope.get(token) == "#destination":
                    scope[token] = ""
            start = i + 1


def timing_context(words: list[str]) -> bool:
    """Test-specific history or a test identity must occur in the operation itself."""
    return bool(_TEST_DATA.intersection(words) or _TEST_IDS.intersection(words))


def snippet(name: str, raw: str, args: list[str]) -> bool:
    if name in {"black.format_str", "black.format_file_contents"}:
        return True
    return (
        not name
        and raw in {"format_str", "format_file_contents", "format_code", "format_python_code"}
        and bool(args)
        and args[0] in _SNIPPETS
        and (raw != "format_code" or args[0] != "code")
        and (len(args) == 1 or args[1] == ",")
    )


def scratch(words: list[str], scope: dict[str, str]) -> bool:
    """Carry staging evidence through a simple alias or a joined path."""
    return any(
        scope.get(word, "").startswith("#scratch")
        or (len(word) <= 256 and not _SCRATCH.isdisjoint(re.split("[^a-z]+", word.lower())))
        for word in words
    )


def destination(words: list[str], scope: dict[str, str]) -> bool:
    """Require a destination operand, excluding staging names even in a final-looking path."""
    if not words or len(words) > 24 or any(len(w) > 256 for w in words):
        return False
    if len(words) == 1 and words[0] in scope:
        return scope[words[0]] == "#destination"
    names = set(re.split("[^a-z]+", " ".join(words).lower()))
    return bool(names & _PUBLISHED and not scratch(words, scope))


def _call(expr: list[str], scope: dict[str, str]) -> tuple[str, list[str]]:
    """Read one outer call. Deliberately reject a trailing expression."""
    if "(" not in expr or expr[-1] != ")":
        return "", []
    start = expr.index("(")
    if not start or start > 5:
        return "", []
    depth = 1
    for token in expr[start + 1 : -1]:
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
            if not depth:
                return "", []
    name = scope.get(expr[0], "") + "".join(expr[1:start])
    return (name, expr[start + 1 : -1]) if depth == 1 else ("", [])


def url_value(expr: list[str], scope: dict[str, str], depth: int = 0) -> str:
    """Track only a split result, its path component and a filesystem path built from it."""
    if depth > 6 or not expr or len(expr) > 96:
        return ""
    if len(expr) == 1:
        kind = scope.get(expr[0], "")
        return kind if kind.startswith("#url-") else ""
    if expr[-2:] == [".", "path"]:
        return "#url-path" if url_value(expr[:-2], scope, depth + 1) == "#url-parts" else ""
    if (
        expr[-5:-4] == ["."]
        and expr[-4] in {"lstrip", "removeprefix"}
        and expr[-3:] in (["(", "'/'", ")"], ["(", '"/"', ")"])
    ):
        return "#url-path" if url_value(expr[:-5], scope, depth + 1) == "#url-path" else ""
    if expr[1:2] == ["/"] and scope.get(expr[0]) in {"#path", "#destination", "#scratch-path"}:
        return "#url-file" if url_value(expr[2:], scope, depth + 1) == "#url-path" else ""
    name, args = _call(expr, scope)
    if name in _URL and args:
        return "#url-parts"
    if name in _DECODE and url_value(args, scope, depth + 1) == "#url-path":
        return "#url-path"
    if name in {"pathlib.Path", "os.path.join"}:
        if args[1:2] == [","]:
            args = args[2:]
        if url_value(args, scope, depth + 1) == "#url-path":
            return "#url-file"
    return ""


def local_lookup(name: str, args: list[str], scope: dict[str, str]) -> bool:
    if name in _LOOKUPS:
        if args[:2] == ["file", "="]:
            args = args[2:]
        if args[1:2] == [","]:
            args = args[:1]
        return url_value(args, scope) in {"#url-path", "#url-file"}
    receiver, _, method = name.partition(".")
    return receiver == "#url-file" and method in _PATH_METHODS
