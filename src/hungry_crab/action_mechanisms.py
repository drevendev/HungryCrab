"""Bounded lexical leads for archive checks, committed ranges and patch records.

Use the same inert token stream as the other Python leads. Remember only local
bindings. A hit identifies a control to try on owned input, not runtime behavior.
"""

from __future__ import annotations

import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass, field

from .action_python import _TEST, _arguments, _imports, _literal, _parameters, _tokens

_READERS = {"zipfile.ZipFile": "#zip", "tarfile.open": "#tar", "tarfile.TarFile.open": "#tar"}
_TYPES = {"zipfile.ZipFile": "#zip", "tarfile.TarFile": "#tar"}
_LISTS = {"#zip": {"namelist", "infolist"}, "#tar": {"getnames", "getmembers"}}
_WRAPPERS = {"git", "_git", "run_git", "_run_git", "git.run"}
_PROCESSES = {"subprocess.run", "subprocess.check_output", "subprocess.Popen"}
_REPOS = {"git.Repo", "git.repo.Repo", "git.repo.base.Repo"}
# Ignore only presentation and ordering flags. A limit, path filter or restricted
# traversal can narrow a history even when the two revision arguments agree.
_FLAGS = {
    "--no-ext-diff",
    "--no-textconv",
    "--no-renames",
    "--numstat",
    "--name-only",
    "--name-status",
    "--stat",
    "--oneline",
    "--reverse",
    "--topo-order",
    "--no-color",
    "-z",
    "-p",
}
_PREFIXES = ("--unified=", "--format=", "--pretty=")
_Pair = tuple[str, str]


@dataclass
class _Scope:
    aliases: dict[str, str] = field(default_factory=dict)
    members: dict[str, int] = field(default_factory=dict)
    selections: dict[str, _Pair] = field(default_factory=dict)
    history: dict[tuple[str, str, _Pair], tuple[int, bool]] = field(default_factory=dict)

    def clear_name(self, word: str) -> None:
        if word in self.aliases or word in _WRAPPERS:
            self.aliases[word] = ""
        self.members.pop(word, None)
        self.selections.pop(word, None)
        # Invalidate old range bindings when an endpoint or repository is rebound.
        for key in list(self.history):
            if word == key[1] or word in key[2]:
                del self.history[key]
        for name, pair in list(self.selections.items()):
            if word in pair:
                del self.selections[name]


def _read_mode(args: list[str]) -> bool:
    params = _parameters(args)
    if not params:
        return False
    value = params.get("mode", params.get("1"))
    return value is None or (
        len(value) == 1 and _literal(value[0]).partition(":")[0] in ("r", "rb")
    )


def _readers(
    words: list[str], lines: list[int], scope: _Scope, hits: dict[str, int]
) -> tuple[int, str]:
    """Resolve reader constructors and qualified member enumeration calls."""
    for i, word in enumerate(words):
        if i and words[i - 1] == ".":
            continue
        bound = scope.aliases.get(word, "")
        if (
            bound in _LISTS
            and i + 2 < len(words)
            and words[i + 1] == "."
            and words[i + 2] in _LISTS[bound]
            and words[i + 3 : i + 5] == ["(", ")"]
        ):
            if (
                i > 1
                and words[i - 1] == "in"
                and (words[i - 2] == "not" or _literal(words[i - 2]))
                and "archive-policy" not in hits
            ):
                hits["archive-policy"] = hits["archive-members"] = lines[i + 2]
            return lines[i + 2], ""
        if not bound or i not in (1, 2):
            continue
        for start in (i + 1, i + 3, i + 5):
            if words[start : start + 1] != ["("]:
                continue
            constructor = bound + "".join(words[i + 1 : start])
            reader = _READERS.get(constructor)
            if constructor in _REPOS and i == 2 and words[1] == "=":
                args = _arguments(words, start)
                if words[start + len(args) + 1 :] == [")"]:
                    return 0, "#repo"
            if not reader:
                continue
            args = _arguments(words, start)
            if not _read_mode(args):
                continue
            tail = words[start + len(args) + 2 :]
            if words[0] == "with" and len(tail) == 3 and tail[0] == "as" and tail[2] == ":":
                scope.clear_name(tail[1])
                scope.aliases[tail[1]] = reader
            elif i == 2 and words[1] == "=" and not tail:
                return 0, reader
    return 0, ""


def _policy(words: list[str], lines: list[int], name: str) -> int:
    """Find an inventory comparison, excluding mere iteration and counting."""
    for i, word in enumerate(words):
        if word != name or (i and words[i - 1] == "."):
            continue
        if (
            (i and words[i - 1] in {"-", "<=", "==", "!="})
            or words[i + 1 : i + 2] in (["-"], [">="], ["=="], ["!="])
            or (
                i > 1 and words[i - 1] == "in" and (words[i - 2] == "not" or _literal(words[i - 2]))
            )
            or (
                i >= 2
                and words[i - 1] == "("
                and words[i - 2] in {"difference", "issubset", "intersection"}
            )
        ):
            return lines[i]
        if i >= 3 and words[i - 3] == "for" and words[i - 1] == "in":
            item = words[i - 2]
            for j in range(i + 1, min(i + 65, len(words))):
                if words[j] == "for":
                    break
                if words[j] == item and (
                    words[j + 1 : j + 4] == [".", "startswith", "("]
                    or words[j + 1 : j + 2] in (["=="], ["in"])
                ):
                    return lines[j]
    return 0


def _selection(words: list[str]) -> _Pair | None:
    """The two sides of a two-dot range, including the equivalent head ^base form."""
    if len(words) == 5 and words[1] == "," and _literal(words[2]) == "^" and words[3] == "+":
        return words[4], words[0]
    if len(words) == 5 and words[1] == words[3] == "+" and _literal(words[2]) == "..":
        return words[0], words[4]
    if len(words) == 1:
        before, sep, after = _literal(words[0]).partition("..")
        if sep and re.fullmatch(r"[\w/-]+", before) and re.fullmatch(r"[\w/-]+", after):
            return ":" + before, ":" + after
    return None


def _command(name: str, args: list[str], scope: _Scope) -> tuple[str, str, _Pair] | None:
    root = ""
    if name in _PROCESSES:
        params = _parameters(args)
        if (
            not params
            or {"shell", "executable", "env"} & params.keys()
            or not (args := params.get("0", []))
        ):
            return None
        cwd = params.get("cwd", [])
        if cwd:
            if len(cwd) != 1 or not cwd[0].isidentifier():
                return None
            root = cwd[0]
        if (
            args[0] not in ("[", "(")
            or len(args) < 5
            or _literal(args[1]) != "git"
            or args[2] != ","
        ):
            return None
        args = args[3:-1]
    elif name in _WRAPPERS:
        if len(args) >= 3 and args[0].isidentifier() and args[1:3] == [",", "["]:
            root, args = args[0], args[2:]
        if args and args[0] == "[":
            params = _parameters(args)
            if (
                not params
                or not params.get("0")
                or params["0"][-1] != "]"
                or set(params) - {"0", "limit", "allowed", "timeout"}
            ):
                return None
            args = params["0"][1:-1]
    else:
        return None
    if len(args) < 3 or args[1] != ",":
        return None
    command = _literal(args[0])
    if command not in {"log", "rev-list", "diff"}:
        return None
    args = args[2:]
    while len(args) > 2 and args[1] == ",":
        flag = _literal(args[0])
        if command in {"log", "rev-list"} and re.fullmatch("--max-count=[1-9][0-9]{0,8}", flag):
            command = "limited-history"
        elif flag not in _FLAGS and not flag.startswith(_PREFIXES):
            break
        args = args[2:]
    if args[-1:] == [","]:
        args.pop()
    if len(args) == 2 and args[0] == "*":
        pair = scope.selections.get(args[1])
    elif command == "diff" and len(args) == 3 and args[1] == ",":
        pair = _endpoint(args[0]), _endpoint(args[2])
    else:
        pair = _selection(args)
    if (
        not pair
        or pair[0] == pair[1]
        or not all(v.isidentifier() or v.startswith(":") for v in pair)
    ):
        return None
    return command, root, pair


def _endpoint(word: str) -> str:
    literal = _literal(word)
    if re.fullmatch(r"[\w/-]+", literal):
        return ":" + literal
    return word if word.isidentifier() else ""


def _git(words: list[str], lines: list[int], scope: _Scope, hits: dict[str, int]) -> None:
    for i, word in enumerate(words):
        if word != "(" or not i:
            continue
        start = i - 3 if i >= 3 and words[i - 2] == "." else i - 1
        if start and words[start - 1] == ".":
            continue
        root = words[start]
        name = scope.aliases.get(root, root) + "".join(words[start + 1 : i])
        if name == "#repo.iter_commits":
            hits.setdefault("git-history", lines[start])
            continue
        if name not in _WRAPPERS and name not in _PROCESSES:
            continue
        match = _command(name, _arguments(words, i), scope)
        if not match:
            continue
        command, directory, pair = match
        key = name, directory, pair
        if command in {"log", "rev-list", "limited-history"}:
            scope.history[key] = lines[start], command == "limited-history"
            if len(scope.history) > 64:
                raise ValueError("history binding limit")
        elif key in scope.history:
            line, limited = scope.history[key]
            prefix = "limited" if limited else "range"
            if prefix + "-diff" not in hits:
                hits[prefix + "-history"] = line
                hits[prefix + "-diff"] = lines[start]


def _patch(words: list[str], lines: list[int], hits: dict[str, int]) -> None:
    fields: dict[str, int] = {}
    for i, word in enumerate(words):
        value = _literal(word.removeprefix("r"))
        if (
            i >= 2
            and words[i - 1] == "("
            and (
                words[i - 2] in {"compile", "match", "search", "finditer"}
                or (
                    i >= 4
                    and words[i - 4].isidentifier()
                    and words[i - 3 : i - 1] == [".", "startswith"]
                )
            )
            and value.removeprefix("(?m)").removeprefix("^").removeprefix("(").startswith("@@ -")
        ):
            hits.setdefault("diff-hunk", lines[i])
        if words[i + 1 : i + 2] in (["="], [":"]):
            fields[value or word] = lines[i]
    if "hunk" in fields or "hunk_header" in fields or "diff" in fields or "patch" in fields:
        for start, end in (("start_byte", "end_byte"), ("byte_start", "byte_end")):
            if start in fields and end in fields:
                hits.setdefault("diff-fragment", fields[start])


def _observe(words: list[str], lines: list[int], scope: _Scope, hits: dict[str, int]) -> None:
    if not words:
        return
    if words[0] in {"from", "import"} and "import" in words:
        _imports(words, scope.aliases)
        return
    _git(words, lines, scope, hits)
    _patch(words, lines, hits)
    line, reader = _readers(words, lines, scope, hits)
    if line:
        hits.setdefault("archive-members", line)
    assignment = len(words) > 2 and words[1] == "="
    if line and assignment:
        # A scalar count and a single indexed member are not inventories.
        direct = len(words) == 7 and words[3] == "." and words[5:] == ["(", ")"]
        if not direct and words[2] not in ("[", "{", "set", "frozenset", "sorted", "list"):
            line = 0
    for name in dict.fromkeys(words[2:] if assignment else words):
        if name not in scope.members:
            continue
        if "archive-policy" not in hits and (at := _policy(words, lines, name)):
            hits["archive-policy"] = at
            hits["archive-members"] = scope.members[name]
        elif (
            assignment
            and "for" in words
            and ["in", name] == words[words.index("for") + 2 : words.index("for") + 4]
            and words[2] in ("[", "{")
        ):
            line = scope.members[name]
    if assignment:
        scope.clear_name(words[0])
        if reader:
            scope.aliases[words[0]] = reader
        elif line:
            scope.members[words[0]] = line
        elif words[2] == "[" and len(words) >= 9 and words[8] == "]":
            pair = _selection(words[3:8])
            if pair and words[9:] in ([], ["if", pair[0], "else", "[", pair[1], "]"]):
                scope.selections[words[0]] = pair
        if len(scope.members) > 64 or len(scope.selections) > 64:
            raise ValueError("mechanism binding limit")


def operations(path: str, text: str, *, strict: bool = False) -> Iterator[tuple[str, int]]:
    """Keep the first coherent witnesses only after a complete bounded scan."""
    if not path.endswith(".py") or _TEST.search(path):
        return
    if len(text) > 256 << 10:
        if strict:
            raise ValueError("mechanism input limit")
        return
    if not any(term in text for term in ("zipfile", "tarfile", "git", "@@ -", "byte")):
        return
    hits: dict[str, int] = {}
    scopes = [_Scope()]
    pending: _Scope | None = None
    words: list[str] = []
    lines: list[int] = []
    try:
        for token in _tokens(text.removeprefix("\ufeff")):
            if len(scopes) > 80 or len(words) > 2048 or len(scopes[-1].aliases) > 512:
                raise ValueError("mechanism scan limit")
            if token.type == tokenize.INDENT:
                scopes.append(pending or scopes[-1])
                pending = None
            elif token.type == tokenize.DEDENT:
                scopes.pop()
            elif token.type == tokenize.NEWLINE or token.string == ";":
                pending = None
                if words and words[0] in ("def", "class", "async"):
                    if len(words) > 1 and words[1] in scopes[-1].aliases:
                        scopes[-1].clear_name(words[1])
                    pending = _Scope(scopes[-1].aliases.copy())
                    for j, word in enumerate(words):
                        if j and words[j - 1] in ("(", ",", "*", "**"):
                            pending.clear_name(word)
                        if j > 1 and words[j - 1] == ":":
                            annotation = pending.aliases.get(word, "")
                            if annotation in _REPOS:
                                pending.aliases[words[j - 2]] = "#repo"
                            elif annotation in _TYPES:
                                pending.aliases[words[j - 2]] = _TYPES[annotation]
                else:
                    if len(words) > 1 and words[0] == "for":
                        scopes[-1].clear_name(words[1])
                    _observe(words, lines, scopes[-1], hits)
                words = []
                lines = []
            elif token.type not in {tokenize.COMMENT, tokenize.NL, tokenize.ENDMARKER}:
                words.append(token.string)
                lines.append(token.start[0])
    except (SyntaxError, ValueError, tokenize.TokenError, RecursionError, MemoryError):
        if strict:
            raise ValueError("incomplete mechanism scan") from None
        return
    yield from sorted(hits.items(), key=lambda hit: (hit[1], hit[0]))
