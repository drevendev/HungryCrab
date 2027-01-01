"""Bounded Python operation leads for the Action index.

Work on logical statements, without compiling, evaluating or importing source.
Alias resolution is lexical. A lead locates an operation to inspect, and does
not prove that a branch executes or identify the implementation of a wrapper.
"""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterator

from . import action_roles

_TEST = re.compile(r"(?:^|/)(?:tests?/|test_[^/]+\.py$|[^/]+_test\.py$|conftest\.py$)")
_CALLS = {
    "os.replace": "atomic-replace",
    "csv.reader": "csv-reader-call",
    "csv.DictReader": "csv-reader-call",
    "csv.writer": "csv-writer-call",
    "csv.DictWriter": "csv-writer-call",
    "csv.register_dialect": "csv-dialect",
    "csv.get_dialect": "csv-dialect",
    "urllib.parse.urlsplit": "url-split",
    "urllib.parse.urlparse": "url-split",
    "urllib.parse.unquote": "url-decode",
    "urllib.parse.unquote_to_bytes": "url-decode",
    "fnmatch.fnmatch": "path-match",
    "fnmatch.fnmatchcase": "path-match",
    "fnmatch.filter": "path-match",
    "fnmatch.translate": "pattern-compile",
    "glob.translate": "pattern-compile",
}
_PATHS = {"pathlib.Path", "pathlib.PurePath", "pathlib.PurePosixPath", "pathlib.PureWindowsPath"}
_LOCKS = {
    "fasteners.InterProcessLock",
    "fasteners.process_lock.InterProcessLock",
    "filelock.FileLock",
    "filelock.SoftFileLock",
}
_FLAGS = {
    "fcntl.flock": ("fcntl", {"LOCK_EX", "LOCK_SH"}, "LOCK_UN"),
    "fcntl.lockf": ("fcntl", {"LOCK_EX", "LOCK_SH"}, "LOCK_UN"),
    "msvcrt.locking": ("msvcrt", {"LK_LOCK", "LK_NBLCK", "LK_RLCK", "LK_NBRLCK"}, "LK_UNLCK"),
}
_PATTERNS = {"pattern_to_regex", "match_file", "translate_pattern", "match_path"}
_DURATIONS = {"durations", "test_durations", "timings", "test_timings", "item_durations"}
_GIT = {
    "log": "git-history",
    "rev-list": "git-history",
    "diff": "git-diff",
    "diff-tree": "git-diff",
    "revert": "git-revert",
}


def _literal(token: str) -> str:
    if len(token) < 2 or token[0] not in "'\"" or token[-1] != token[0]:
        return ""
    return token[1:-1]


def _imports(words: list[str], bindings: dict[str, str]) -> None:
    index = words.index("import")
    prefix = "".join(words[1:index]) + "." if index else ""
    # A single long module prefix could otherwise be copied into every alias.
    if len(prefix) > 128:
        raise ValueError("import limit")
    names = [name for name in words[index + 1 :] if name not in ("(", ")")]
    for spec in " ".join(names).split(","):
        name, _, alias = spec.strip().partition(" as ")
        name = name.replace(" ", "")
        if name == "*":
            bindings.clear()
        elif name:
            root = name.split(".", 1)[0]
            resolved = prefix + (name if alias else root)
            bindings[alias or root] = resolved if len(resolved) <= 128 else ""


def _git(name: str, args: list[str]) -> str | None:
    if name in {"git", "_git", "run_git", "_run_git", "git.run"}:
        # A wrapper either takes the command directly or accepts (root, argv).
        if args[:1] == ["["]:
            args = args[1:]
        elif len(args) >= 3 and args[1:3] == [",", "["]:
            args = args[3:]
        if args and (len(args) == 1 or args[1] in (",", "]")):
            return _GIT.get(_literal(args[0]))
        return None
    if name not in {"cmd.run", "subprocess.run", "subprocess.check_output", "subprocess.Popen"}:
        return None
    if (
        len(args) >= 5
        and args[0] in ("[", "(")
        and _literal(args[1]) == "git"
        and args[2] == ","
        and args[4] in (",", "]", ")")
    ):
        return _GIT.get(_literal(args[3]))
    if args and (len(args) == 1 or args[1] == ","):
        words = _literal(args[0]).split()
        if len(words) >= 2 and words[0] == "git":
            return _GIT.get(words[1])
    return None


def _locked(name: str, args: list[str], bindings: dict[str, str]) -> str | None:
    if name in _LOCKS:
        return "lock-acquire"
    if name in {"#lock.acquire", "#lock.release"}:
        return "lock-acquire" if name.endswith(".acquire") else "lock-release"
    if name not in _FLAGS:
        return None
    module, acquire, release = _FLAGS[name]
    for i, word in enumerate(args):
        symbol = bindings.get(word, "")
        if symbol == module and args[i + 1 : i + 2] == ["."] and i + 2 < len(args):
            symbol += "." + args[i + 2]
        if symbol == module + "." + release:
            return "lock-release"
        if symbol.removeprefix(module + ".") in acquire and symbol.startswith(module + "."):
            return "lock-acquire"
    return None


def _parameters(args: list[str]) -> dict[str, list[str]] | None:
    """Split only at outer commas. Splat arguments leave call shape unknown."""
    values: dict[str, list[str]] = {}
    depth = start = 0
    for i, word in enumerate([*args, ","]):
        if word in ("(", "[", "{"):
            depth += 1
        elif word in (")", "]", "}"):
            depth -= 1
        elif word == "," and not depth:
            part = args[start:i]
            start = i + 1
            if not part:
                continue
            if part[0] in ("*", "**"):
                return None
            key = str(len(values))
            if len(part) >= 3 and part[1] == "=":
                key = part[0]
                part = part[2:]
            if key in values:
                return None
            values[key] = part
    return values if not depth else None


def _io_call(name: str, args: list[str], scope: dict[str, str]) -> str | None:
    params = _parameters(args)
    if not params:
        return None
    if name in {"open", "builtins.open", "io.open", "#destination.open"}:
        position = "0" if name == "#destination.open" else "1"
        if position == "1" and not action_roles.destination(
            params.get("file", params.get("0", [])), scope
        ):
            return None
        mode = params.get("mode", params.get(position, []))
        if len(mode) == 1 and _literal(mode[0]) in ("w", "wb", "wt"):
            return "direct-write"
        return None
    if "timeout" in params:
        value = params["timeout"]
        if (
            len(value) == 1
            and re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,16})?", value[0])
            and float(value[0]) > 0
        ):
            return "process-timeout"
        return None
    if name == "subprocess.check_output" or params.get("capture_output") == ["True"]:
        return "process-capture"
    stdout = params.get("stdout", [])
    if stdout and scope.get(stdout[0], "") + "".join(stdout[1:]) == "subprocess.PIPE":
        return "process-capture"
    return None


def _separate_pipes(args: list[str], scope: dict[str, str]) -> bool:
    params = _parameters(args)
    if not params:
        return False
    for channel in ("stdout", "stderr"):
        expr = params.get(channel, [])
        if not expr or scope.get(expr[0], "") + "".join(expr[1:]) not in {
            "subprocess.PIPE",
            "asyncio.subprocess.PIPE",
        }:
            return False
    return True


def _path_kind(name: str, args: list[str], scope: dict[str, str]) -> str:
    if name != "pathlib.Path":
        return "#pure"
    if action_roles.scratch(args, scope):
        return "#scratch-path"
    return "#destination" if action_roles.destination(args, scope) else "#path"


def _operation(
    name: str, raw: str, args: list[str], scope: dict[str, str], pattern: bool
) -> str | None:
    if name in _CALLS:
        return _CALLS[name]
    if action_roles.snippet(name, raw, args):
        return "snippet-format"
    if name in {"open", "builtins.open", "io.open", "#destination.open"}:
        return _io_call(name, args, scope)
    if name in {"#destination.write_bytes", "#destination.write_text"} and args:
        return "direct-write"
    if name.startswith(("#destination.", "#url-file.", "#scratch-path.")):
        name = "#path." + name.partition(".")[2]
    if name == "#path.replace":
        return "atomic-replace"
    if name in {
        "#path.match",
        "#path.full_match",
        "#pure.match",
        "#pure.full_match",
        "pathlib.PurePath.match",
        "pathlib.Path.match",
    }:
        return "path-match"
    if name == "re.compile" and pattern:
        return "pattern-compile"
    if name == "#sniffer.sniff" or raw in {"detect_dialect", "self.detect_dialect"}:
        return "csv-dialect"
    if raw in {
        "_align_column",
        "align_column",
        "_format_table",
        "_format_row",
        "align_column_decimal",
    }:
        return "table-format"
    if (
        (raw == "sorted" or raw.endswith(".sort"))
        and action_roles.timing_context(args)
        and any(word in _DURATIONS or word in {"duration", "test_duration"} for word in args)
    ):
        return "duration-order"
    return _locked(name, args, scope) or _git(raw if raw == "cmd.run" else name, args)


def _arguments(words: list[str], start: int) -> list[str]:
    depth = 0
    for i in range(start, min(start + 96, len(words))):
        if words[i] == "(":
            depth += 1
        elif words[i] == ")":
            depth -= 1
            if not depth:
                return words[start + 1 : i]
    return []


def _statement(
    words: list[str], lines: list[int], scope: dict[str, str]
) -> Iterator[tuple[str, int]]:
    if not words:
        return
    if words[0] in ("from", "import") and "import" in words:
        _imports(words, scope)
        return
    if words[0] in ("class", "def", "async"):
        if words[:3] == ["def", "pattern_to_regex", "("]:
            yield "pattern-compile", lines[0]
        if words[0] == "class" and len(words) > 5 and words[2] == "(" and words[-2:] == [")", ":"]:
            base = scope.get(words[3], "") + "".join(words[4:-2])
            if base in _LOCKS:
                scope[words[1]] = base
            elif base == "csv.Dialect":
                yield "csv-dialect", lines[0]
        return
    assignment = len(words) > 2 and words[1] == "="
    if any(w in _PATTERNS and words[j + 1 : j + 2] == ["("] for j, w in enumerate(words)):
        scope["#pattern"] = "seen"
    if "for" in words:
        j = words.index("for") + 1
        if j < len(words) and words[j] in scope:
            scope[words[j]] = ""
    instance = action_roles.url_value(words[2:], scope) if assignment else ""
    for i, word in enumerate(words):
        prefix = _literal(word).strip()
        emitting = words[:1] == ["yield"] or words[max(0, i - 3) : i] == [".", "append", "("]
        if emitting and (
            prefix in {"|{", "| {"}
            or (prefix == "|" and words[i + 1 : i + 4] == [".", "join", "("])
        ):
            yield "table-row", lines[i]
        if (
            prefix == "|"
            and words[i + 1 : i + 4] == [".", "join", "("]
            and any(_literal(w).strip() in {"|{", "| {"} for w in words[:i])
            and ("append" in words[:i] or "yield" in words[:i])
        ):
            yield "table-assembly", lines[i]
        if (
            word in {"_stringify_row", "_format_row", "_render_row"}
            and words[i - 2 : i] == ["self", "."]
            and words[i + 1 : i + 2] == ["("]
            and any(
                w in {"row", "cells", "fields", "formatted_row"} for w in _arguments(words, i + 1)
            )
        ):
            yield "table-format", lines[i]
        if (
            i >= 3
            and words[i - 3 : i] == [".", "get", "("]
            and _literal(word) == "working-directory"
            and words[i + 1 : i + 2] in ([","], [")"])
        ):
            yield "cwd-lookup", lines[i]
        if word in _DURATIONS:
            if words[i + 1 : i + 2] == ["["] and "]" in words[i + 2 : i + 16]:
                key = words[i + 2 : words.index("]", i + 2)]
            elif words[i + 1 : i + 4] == [".", "get", "("]:
                key = _arguments(words, i + 3)
                key = key[: key.index(",")] if "," in key else key
            else:
                key = []
            if key and action_roles.timing_context([word, *key]):
                yield "duration-lookup", lines[i]
        if (
            word in {"commit_type", "type", "change_type"}
            and words[i + 1 : i + 2] == ["=="]
            and i + 2 < len(words)
            and _literal(words[i + 2]) == "revert"
        ):
            yield "git-revert", lines[i]
        if word != "(" or not i or not words[i - 1].isidentifier():
            continue
        start = i - 1
        while start >= 2 and words[start - 1] == "." and words[start - 2].isidentifier():
            start -= 2
        if start and words[start - 1] == ".":
            continue
        root = words[start]
        raw = "".join(words[start:i])
        name = scope.get(root, "") + "".join(words[start + 1 : i])
        if root not in scope and raw in {"git", "_git", "run_git", "_run_git", "git.run", "open"}:
            name = raw
        # A destination can be assembled by joining paths. A read of the previous
        # version identifies a concrete path API without guessing the join's type.
        if (
            root not in scope
            and name in {".read_text", ".read_bytes"}
            and action_roles.destination([root], scope)
        ):
            scope[root] = "#destination"
        args = _arguments(words, i)
        tail = words[i + len(args) + 1 : i + len(args) + 5]
        if action_roles.local_lookup(name, args, scope):
            yield "url-local", lines[start]
        if name in _PATHS and tail[:2] == [")", "."] and tail[3:] == ["("]:
            method = i + len(args) + 4
            kind = action_roles.url_value(words[start : method - 2], scope) or _path_kind(
                name, args, scope
            )
            if action_roles.local_lookup(kind + "." + tail[2], [], scope):
                yield "url-local", lines[method - 1]
            chained = _operation(kind + "." + tail[2], "", _arguments(words, method), scope, False)
            if chained:
                yield chained, lines[method - 1]
        if name == "csv.Sniffer" and tail == [")", ".", "sniff", "("]:
            yield "csv-dialect", lines[start]
        if assignment and start == 2 and tail == [")"]:
            if name in _LOCKS:
                instance = "#lock"
            elif name in _PATHS and not instance:
                instance = _path_kind(name, args, scope)
            elif name == "csv.Sniffer":
                instance = "#sniffer"
        lead = _operation(name, raw, args, scope, "#pattern" in scope)
        if lead:
            yield lead, lines[start]
        if name in {"subprocess.run", "subprocess.check_output"}:
            process = _io_call(name, args, scope)
            if process:
                yield process, lines[start]
        if name in {
            "subprocess.Popen",
            "asyncio.create_subprocess_exec",
            "asyncio.create_subprocess_shell",
        } and _separate_pipes(args, scope):
            yield "separate-pipes", lines[start]
    action_roles.forget_rebound(words, scope)
    if assignment and not instance and action_roles.scratch(words[2:], scope):
        instance = "#scratch"
    if assignment and (instance or words[0] in scope or words[0] == "open"):
        scope[words[0]] = instance


def _tokens(text: str) -> Iterator[tokenize.TokenInfo]:
    # 3.12+ splits f-strings into many tokens. Expose only their static prefix
    # and keep interpolation expressions opaque on every supported version.
    depth = 0
    prefix = ""
    initial = False
    for n, t in enumerate(tokenize.generate_tokens(io.StringIO(text).readline)):
        if n > 65536:
            raise ValueError("token limit")
        kind = tokenize.tok_name[t.type]
        if kind in {"FSTRING_START", "TSTRING_START"}:
            if not depth:
                prefix = ""
                initial = True
                first = t
            depth += 1
        elif depth:
            if initial and kind == "FSTRING_MIDDLE":
                prefix = t.string
            initial = False
            if kind in {"FSTRING_END", "TSTRING_END"}:
                depth -= 1
                if not depth:
                    yield first._replace(type=tokenize.STRING, string='"' + prefix + '{"')
        elif t.type == tokenize.ERRORTOKEN:
            raise ValueError("unsupported token")
        elif t.type == tokenize.STRING and t.string[:1].lower() == "f":
            yield t._replace(string='"' + t.string[2:].partition("{")[0] + '{"')
        else:
            yield t


def operations(path: str, text: str, *, strict: bool = False) -> Iterator[tuple[str, int]]:
    """Return bounded, line-ordered observations. Never emit input strings."""
    if not path.endswith(".py") or _TEST.search(path):
        return
    scopes: list[dict[str, str]] = [{}]
    pending: dict[str, str] | None = None
    words: list[str] = []
    lines: list[int] = []
    hits: set[tuple[str, int]] = set()
    try:
        if len(text) > 256 << 10:
            raise ValueError("file limit")
        for t in _tokens(text.removeprefix("\ufeff")):
            if len(scopes) > 80 or len(words) > 2048:
                raise ValueError("statement or scope limit")
            if t.type == tokenize.INDENT:
                scopes.append(pending if pending is not None else scopes[-1])
                pending = None
            elif t.type == tokenize.DEDENT:
                scopes.pop()
                pending = None
            elif t.type == tokenize.NEWLINE or t.string == ";":
                scope = scopes[-1]
                if words and words[0] in ("def", "class", "async"):
                    if len(words) > 1 and (words[1] in scope or words[1] == "open"):
                        scope[words[1]] = ""
                    pending = scope.copy()
                    for alias, role in scope.items():
                        if role.startswith("#url-"):
                            pending[alias] = ""
                    for j, w in enumerate(words):
                        if (
                            (w in scope or w == "open")
                            and j
                            and words[j - 1] in ("(", ",", "*", "**")
                        ):
                            pending[w] = ""
                        if (
                            j >= 2
                            and words[j - 1] == ":"
                            and scope.get(w) in _PATHS
                            and words[j + 1 : j + 2] in ([","], [")"], ["="])
                        ):
                            var = words[j - 2]
                            pending[var] = _path_kind(scope[w], [var], {})
                    if _PATTERNS.intersection(words):
                        pending["#pattern"] = "seen"
                else:
                    pending = None
                hits.update(_statement(words, lines, scope))
                words = []
                lines = []
            elif t.type not in {tokenize.COMMENT, tokenize.NL, tokenize.ENDMARKER}:
                words.append(t.string)
                lines.append(t.start[0])
    except (SyntaxError, ValueError, tokenize.TokenError, RecursionError, MemoryError):
        if strict:
            raise ValueError("incomplete Python observations") from None
        return
    yield from sorted(hits, key=lambda hit: (hit[1], hit[0]))
