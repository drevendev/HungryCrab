"""Static package operations in workflow jobs and root Action definitions."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from .miners.ci import _charge_yaml_expansion, _raw_string_mapping, _yaml_children

_STR = "tag:yaml.org,2002:str"
_ACTIONS = {"pypa/cibuildwheel": "build", "pypa/gh-action-pypi-publish": "publish"}


def _document(text: str) -> dict[str, Node]:
    # Match the LF offsets of the source index and bound standalone callers too.
    if len(text) > 256 << 10 or re.search(r"[\x85\u2028\u2029]|\r(?!\n)", text):
        return {}
    loader: yaml.SafeLoader | None = None
    try:
        loader = yaml.SafeLoader(text)
        root = loader.get_single_node()
        if not isinstance(root, MappingNode):
            return {}
        _charge_yaml_expansion(root)
        # A reused node points at its anchor, not the physical occurrence.
        seen: set[int] = set()
        stack: list[Node] = [root]
        while stack:
            node = stack.pop()
            if (
                id(node) in seen
                or node.tag == "tag:yaml.org,2002:merge"
                or (isinstance(node, MappingNode) and node.tag != "tag:yaml.org,2002:map")
                or (isinstance(node, SequenceNode) and node.tag != "tag:yaml.org,2002:seq")
            ):
                return {}
            seen.add(id(node))
            stack.extend(_yaml_children(node))
        # PyYAML resolves the ordinary workflow key 'on' as a boolean.
        result: dict[str, Node] = {}
        for key, value in root.value:
            if (
                not isinstance(key, ScalarNode)
                or (key.tag != _STR and key.value != "on")
                or key.value in result
            ):
                return {}
            result[key.value] = value
        return result
    except (yaml.YAMLError, RecursionError, MemoryError):
        return {}
    finally:
        if loader is not None:
            loader.dispose()


def _literal(value: Node | None) -> str:
    if (
        isinstance(value, ScalarNode)
        and value.tag == _STR
        and value.start_mark.line == value.end_mark.line
    ):
        return str(value.value)
    return ""


def _defaults(mapping: dict[str, Node]) -> dict[str, Node] | None:
    defaults = _raw_string_mapping(mapping["defaults"]) if "defaults" in mapping else {}
    if defaults is None:
        return None
    settings = _raw_string_mapping(defaults["run"]) if "run" in defaults else {}
    # Bound the merge with each job even for oversized, malformed defaults.
    if settings is None or settings.keys() - {"shell", "working-directory"}:
        return None
    return settings


def _operation(words: list[str]) -> str | None:
    if any(arg in {"-h", "--help", "-V", "--version"} for arg in words):
        return None
    if words[:2] in (["uv", "run"], ["poetry", "run"]):
        words = words[2:]
        if words and words[0] in {"--no-project", "--locked"}:
            words = words[1:]
    elif words[:1] == ["uvx"]:
        words = words[1:]
        if len(words) >= 3 and words[0] == "--from":
            if not re.fullmatch(r"[a-z0-9._-]+(?:==[a-zA-Z0-9._-]+)?", words[1]):
                return None
            package = words[1].partition("==")[0]
            if package != words[2] and (package, words[2]) != ("build", "pyproject-build"):
                return None
            words = words[2:]
        elif words and re.fullmatch(r"[a-z0-9._-]+@(?:latest|[0-9][a-zA-Z0-9._-]*)", words[0]):
            words[0] = words[0].partition("@")[0]
    if len(words) >= 3 and re.fullmatch(r"python(?:3(?:\.\d+)?)?", words[0]) and words[1] == "-m":
        words = words[2:]
        if words[0] == "build":
            return "build"
    if not words:
        return None
    if words[0] in {"pyproject-build", "cibuildwheel"} or words[:2] in (
        ["uv", "build"],
        ["hatch", "build"],
        ["poetry", "build"],
        ["flit", "build"],
    ):
        return "build"
    if words[0] in {"check-wheel-contents", "check_wheel_contents"} or words[:2] in (
        ["twine", "check"],
        ["wheel", "unpack"],
        ["auditwheel", "show"],
    ):
        return "inspect"
    if words[:2] in (["twine", "upload"], ["uv", "publish"]):
        return "publish"
    return None


def _commands(run: ScalarNode) -> Iterator[tuple[str, int]]:
    # Only follow a literal prefix of independent commands. Stop at unfamiliar
    # shell syntax, heredocs, continuations and dynamic expansion.
    if run.style == "|":
        first = run.start_mark.line + 2
    elif run.start_mark.line == run.end_mark.line and "\n" not in run.value:
        first = run.start_mark.line + 1
    else:
        return
    for line, raw in enumerate(run.value.split("\n"), first):
        command = raw.strip(" \t")
        if not command or command.startswith("#"):
            continue
        if len(command) > 2048 or re.search(r"[\\`<>|&;()${}\r]", command):
            return
        try:
            words = shlex.split(command)
        except ValueError:
            return
        if re.fullmatch(r"set -[euxo]+(?: pipefail)?", command):
            continue
        kind = _operation(words)
        if not kind:
            return
        yield kind, line


def _steps(
    steps: Node | None, defaults: dict[str, Node], *, composite: bool
) -> Iterator[tuple[str, int]]:
    if not isinstance(steps, SequenceNode):
        return
    for node in steps.value:
        step = _raw_string_mapping(node)
        if not step or "if" in step:
            continue
        if "uses" in step:
            if "run" in step or composite:
                continue
            name, _, ref = _literal(step["uses"]).partition("@")
            if name in _ACTIONS and re.fullmatch(r"[a-zA-Z0-9._/-]{1,128}", ref):
                yield "workflow-dist-" + _ACTIONS[name], step["uses"].start_mark.line + 1
            continue
        run = step.get("run")
        if not isinstance(run, ScalarNode) or run.tag != _STR or not run.value.strip():
            continue
        shell = step.get("shell", defaults.get("shell"))
        if (composite or shell is not None) and _literal(shell) not in {"bash", "sh"}:
            continue
        directory = step.get("working-directory", defaults.get("working-directory"))
        if directory is not None:
            path = _literal(directory)
            if (
                not re.fullmatch(r"[A-Za-z0-9_. /-]{1,256}", path)
                or not path.strip()
                or path.startswith("/")
                or ".." in path.split("/")
            ):
                continue
            if not composite:
                yield "workflow-cwd", directory.start_mark.line + 1
        for kind, line in _commands(run):
            if not composite or kind != "publish":
                yield ("action-dist-" if composite else "workflow-dist-") + kind, line


def operations(path: str, text: str) -> Iterator[tuple[str, int]]:
    """Emit only fixed signals and Git lines. No Action is resolved or invoked."""
    composite_file = path in {"action.yml", "action.yaml"}
    if not composite_file and not re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
        return
    root = _document(text)
    if composite_file:
        runs = _raw_string_mapping(root.get("runs")) or {}
        using = _literal(runs.get("using"))
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", using):
            return
        line = runs["using"].start_mark.line + 1
        yield "action-definition", line
        if using == "composite":
            yield "action-composite", line
            yield from _steps(runs.get("steps"), {}, composite=True)
        return
    workflow_defaults = _defaults(root)
    if workflow_defaults is None:
        return
    for node in (_raw_string_mapping(root.get("jobs")) or {}).values():
        job = _raw_string_mapping(node)
        if not job or "uses" in job or "if" in job:
            continue
        job_defaults = _defaults(job)
        if job_defaults is not None:
            yield from _steps(job.get("steps"), workflow_defaults | job_defaults, composite=False)
