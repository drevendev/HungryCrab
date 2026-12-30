"""Bounded lexical observations on admitted files. No imports or execution of input."""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from . import action_foreign, action_mechanisms, action_python, action_steps
from .action_operations import BY_KEY, OPERATIONS
from .action_order import digest
from .compare.candidates import Side
from .errors import CrabError
from .fetch.strict_committed_snapshot import CommittedSnapshot
from .licensing.origin import ContentOrigin
from .miners.ci import workflow_run_observations
from .nutrients import Candidate
from .typeutil import as_dict, as_list

# These are line-level leads, not proofs of semantics or of missing behavior.
# Only names, operators and a few canonical argument values reach these tests.
_PY = {
    "csv-read": r"\bcsv\s*\.\s*(?:DictReader|reader)\s*\(",
    "csv-write": r"\bcsv\s*\.\s*(?:DictWriter|writer)\s*\(",
    "row-width": r"\braise\s+\w*\.?InvalidDimensions\b|\bif\s+len\s*\(\s*row\s*\)\s*!=",
    "source-map": r"\b\w+\s*\.\s*map\s*=\s*\[|\b(?:bMarks|eMarks)\s*\[",
    "offset-map": (
        r"\bdef\s+\w*(?:original_span|original_offset"
        r"|normalize_with_\w+|source_position)\s*\("
    ),
    "cell-width": r"\b(?:cell_len|wcwidth|wcswidth|get_character_cell_size|east_asian_width)\s*\(",
    "text-renderer": r"\bdef\s+\w*(?:render_text|format_report|print_report|render_table)\s*\(",
    "markdown-block": r"\bdef\s+\w*(?:fence|fenced)\w*\s*\(",
    "inline-span": r"\bdef\s+\w*(?:code_span|inline_code)\w*\s*\(",
    "build-wrapper": (
        r"(?:\bclass\s+ProjectBuilder\b|\bProjectBuilder\s*\."
        r"\s*from_isolated_env\s*\(|\.\s*_call_backend\s*\()"
    ),
    "install-indirect": r"\bdef\s+\w*install\w*\s*\(",
    "build-backend": (
        r"\b(?:build_sdist|build_wheel|prepare_metadata_for_build_wheel"
        r"|ProjectBuilder|BuildBackendHookCaller)\s*\("
    ),
    "install-command": r"\b(?:uv|pip|UV|PIP)\s*,\s*(?:TOOL\s*,\s*)?INSTALL\b",
}
_WORKFLOW = {
    "ci.matrix": r"^\s*matrix\s*:",
    "ci.windows-runner": r"\bwindows-(?:latest|20\d\d)\b",
    "ci.cache": (
        r"(?:uses:\s*actions/cache@|^\s*(?:enable-cache"
        r"|cache):\s*(?:true|pip|npm|yarn|pnpm)\b)"
    ),
    "ci.runs-lint": r"\b(?:ruff\s+check|flake8|eslint|pylint|pre-commit run)\b",
    "ci.schedule": r"^\s*(?:-\s*)?cron\s*:",
    "ci.release-automation": (
        r"\b(?:pypa/gh-action-pypi-publish@|gh release create"
        r"|softprops/action-gh-release@|twine upload|uv publish)"
    ),
    "security.codeql": r"uses:\s*github/codeql-action/",
    "csv-output-check": (
        r"(?:\bcmp\b.*\.csv\b|\.csv\b.*(?:read_bytes\(|\bcmp\b|--check\b)"
        r"|(?:assert\b|compare-object).{0,180}\.csv\b)"
    ),
    "pytest-command": (
        r"^\s*(?:-\s*)?(?:run:\s*)?(?:uv run |poetry run )?(?:python(?:3)? -m )?pytest\b"
    ),
    "test-wrapper": r"^\s*(?:-\s*)?(?:run:\s*)?(?:uv run |python -m )?(?:tox|nox)\b",
    "test-command": (
        r"(?:^|\brun:|&&)\s*(?:(?:uv run|poetry run"
        r"|python\d?(?:\.\d+)? -m)\s+)*(?:pytest|unittest|tox|nox|npm test)\b"
    ),
    "runner": r"^\s*runs-on:",
    "checkout": r"\buses:\s*actions/checkout@",
    "artifact-upload": r"\buses:\s*actions/upload-artifact@",
}
# A bare, literal run scalar is only a lead, not proof of test coverage.
_FULL_SUITE_COMMAND = re.compile(
    r"(?:uv run |poetry run )?(?:python(?:3)? -m )?(?:unittest discover|pytest)",
    re.I,
)
_CONFIG = {
    "parallel-pytest": (
        r"(?:\bpytest\b|\baddopts\s*=)[^#]{0,160}(?:\s|['\"])"
        r"(?:-n\s*(?:auto|logical|[2-9]|\d{2,})|--numprocesses[= ](?:auto|logical|[2-9]|\d{2,}))\b"
    ),
    "tests.coverage": (
        r"(?:--cov\b|\bcoverage\s+(?:run|report"
        r"|xml)|\[tool\.coverage\b|codecov/codecov-action@)"
    ),
    "tests.bench": r"\b(?:pytest-benchmark|pyperf|asv run|benchmark\.pedantic)\b",
    "tests.fuzz": r"\batheris\b",
    "tooling.type_checker.mypy": r"\bmypy\b",
    "ruff-configuration": r"^\s*\[tool\.ruff(?:\.|\])",
    "tooling.linter.ruff": r"\bruff\b",
    "tooling.formatter.ruff-format": r"\bruff[. -]format\b",
    "tooling.formatter.black": r"\bblack\b",
    "tooling.formatter.isort": r"\bisort\b",
    "tooling.pre-commit": r"\bpre-commit\b",
    "dependency-group": r"^\s*\[(?:dependency-groups|project(?:\.optional-dependencies)?)\]",
}
# Workflow tool leads must come from an actual, unambiguous run scalar,
# not a step name, environment variable, comment, or echoed tool name.
# Horizontal shell whitespace only: decoded literal YAML can preserve newlines.
_WORKFLOW_TOOL_COMMANDS = {
    "ci.runs-lint": r"(?:ruff[ \t]+check|flake8|eslint|pylint|pre-commit[ \t]+run)",
    "tooling.linter.ruff": r"ruff[ \t]+check",
    "tooling.formatter.ruff-format": r"ruff[ \t]+format",
    "tooling.formatter.black": r"black",
    "tooling.formatter.isort": r"isort",
    "tooling.type_checker.mypy": r"mypy",
    "tooling.pre-commit": r"pre-commit[ \t]+run",
}
_TOOL_PREFIX = r"(?:(?:uv run(?: --locked)?|poetry run|python(?:3)? -m)[ \t]+)*"

_CONFIG_NAMES = {
    "pyproject.toml",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "Makefile",
    ".pre-commit-config.yaml",
    "ruff.toml",
    "mypy.ini",
    ".pre-commit-config.yml",
    ".coveragerc",
}
_TEST = re.compile(r"(?:^|/)(?:tests?/|test_[^/]+\.py$|[^/]+_test\.py$)")
_ARGUMENTS = {"install", "pip", "uv", "tool", "base", "mcp", "extra", "optional"}


def _python(text: str) -> Iterator[tuple[int, str]]:
    """Discard strings and comments, including f-string text, on supported Pythons."""
    number = 0
    tokens: list[str] = []
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.start[0] != number:
            if tokens:
                yield number, " ".join(tokens)
            tokens = []
            number = token.start[0]
        if token.type in (tokenize.NAME, tokenize.OP):
            tokens.append(token.string)
        elif token.type == tokenize.STRING:
            value = token.string.strip("'\"")
            tokens.append(value.upper() if value in _ARGUMENTS else "?")
    if tokens:
        yield number, " ".join(tokens)


def _matches(path: str, text: str) -> Iterator[tuple[str, int]]:
    if path.endswith((".go", ".js", ".cjs", ".mjs")):
        yield from action_foreign.operations(path, text)
        return
    if path.endswith(".py"):
        yield from action_python.operations(path, text, strict=True)
        tests = bool(_TEST.search(path))
        if not tests:
            yield from action_mechanisms.operations(path, text, strict=True)
        variants: set[tuple[str, str]] = set()
        for number, line in _python(text):
            if len(line) > 2048:
                continue
            if re.search(r"\b(?:from|import) atheris\b|\bdef (?:fuzz_|TestOneInput)", line):
                yield "tests.fuzz", number
            if re.search(r"\b(?:def (?:benchmark_|bench_)|benchmark\s*(?:\(|\.|,|\)))", line):
                yield "tests.bench", number
            if not tests:
                for m in re.finditer(
                    r"\( (BASE|MCP|EXTRA|OPTIONAL) , (archive|sdist|wheel) \)", line
                ):
                    variants.add(
                        (
                            "base" if m[1] == "BASE" else "extra",
                            "wheel" if m[2] == "wheel" else "source",
                        )
                    )
                    if len(variants) == 4:
                        yield "four-install-pairs", number
                    elif len(variants) == 2:
                        yield "two-install-pairs", number
                for signal, pattern in _PY.items():
                    if re.search(pattern, line):
                        yield signal, number
        return
    yield from action_steps.operations(path, text)
    if path in ("action.yml", "action.yaml"):
        return
    workflow = path.startswith(".github/workflows/")
    patterns = {**_WORKFLOW, **_CONFIG} if workflow else _CONFIG
    workflow_commands = dict(workflow_run_observations(text)) if workflow else {}
    full_suite_lines = {
        number
        for number, command in workflow_commands.items()
        if len(command) <= 2048 and _FULL_SUITE_COMMAND.fullmatch(command.strip())
    }
    for number, line in enumerate(text.split("\n"), 1):
        if len(line) > 2048:
            continue
        if number in full_suite_lines:
            yield "full-suite", number
        command = workflow_commands.get(number, "").strip()
        if command and len(command) <= 2048:
            if not {"--", "--help", "-h", "--version", "-V", "--collect-only", "--co"}.intersection(
                command.split()
            ) and re.fullmatch(
                _TOOL_PREFIX + r"pytest(?:[ \t]+[\w./=:-]+)*[ \t]+--durations(?:=|[ \t]+)\d+"
                r"(?:[ \t]+[\w./=:-]+)*",
                command,
            ):
                yield "pytest-durations", number
            for signal, pattern in _WORKFLOW_TOOL_COMMANDS.items():
                if re.match(_TOOL_PREFIX + pattern + r"(?:[ \t\r\n]|$)", command):
                    yield signal, number
        line = line.partition("#")[0]
        if path in ("tox.ini", "setup.cfg", "Makefile") and re.search(
            r"^\s*(?:commands(?:_pre)?\s*=\s*)?(?:python -m )?pytest\b", line
        ):
            yield "pytest-command", number
        for signal, pattern in patterns.items():
            if workflow and signal in _WORKFLOW_TOOL_COMMANDS:
                continue
            if signal == "csv-output-check" and not re.search(
                r"^\s*(?:-\s*)?(?:run:\s*)?(?:cmp|assert|compare-object|python(?:3)?)\b", line, re.I
            ):
                continue
            if signal == "parallel-pytest" and (
                (
                    path.startswith(".github/workflows/")
                    and not re.search(_WORKFLOW["test-command"], line, re.I)
                )
                or (
                    path in ("pyproject.toml", "pytest.ini", "setup.cfg")
                    and not re.match(r"\s*addopts\s*=", line)
                )
            ):
                continue
            if signal == "parallel-pytest" and not (
                re.search(_WORKFLOW["pytest-command"], line, re.I)
                or re.match(r"\s*(?:addopts|commands)\s*=", line, re.I)
                or re.match(r"\s*pytest\b", line, re.I)
            ):
                continue
            if re.search(pattern, line, re.I):
                yield signal, number


def _eligible(path: str) -> bool:
    if not re.fullmatch(r"[a-zA-Z0-9._ /-]+", path) or path.lower().startswith((".crab/", ".git/")):
        return False
    return (
        path.endswith((".py", ".go", ".js", ".cjs", ".mjs"))
        or path in ("action.yml", "action.yaml")
        or path in _CONFIG_NAMES
        or (path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")))
    )


def auxiliary_path(path: str) -> bool:
    return bool(
        _TEST.search(path)
        or re.search(
            r"(^|/)(?:examples?|demo|samples?|fixtures?|vendor|_vendor|docs|benchmarks?)/", path
        )
    )


def _preference(link: dict[str, Any]) -> tuple[bool, bool, str]:
    path = str(link["path"])
    focused = bool(re.search(r"/(?:ci|tests?|quality|build)\.ya?ml$", path))
    return auxiliary_path(path), not focused, path


@dataclass
class Index:
    links: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    checksums: dict[str, str] = field(default_factory=dict)
    worker_package: bool = False
    scanned: int = 0
    skipped: int = 0
    size: int = 0
    definition: str = "unseen"

    def collect(self, side: Side, snapshot: CommittedSnapshot) -> None:
        if snapshot.commit_oid != side.sha or not side.url:
            raise CrabError("unbound observation index")
        self.worker_package = any(
            str(as_dict(p).get("name", "")).lower() == "pytest-xdist"
            and as_dict(p).get("ecosystem") == "python"
            for p in as_list(side.deps.get("packages"))
        )
        selected = [p for p in side.inventory["evidence_files"] if _eligible(p)]
        descriptors = set(selected) & {"action.yml", "action.yaml"}
        if descriptors:
            self.definition = "ambiguous" if len(descriptors) > 1 else "unresolved"
        for position, path in enumerate(
            sorted(
                selected,
                key=lambda p: (
                    p not in descriptors,
                    p.endswith((".py", ".go", ".js", ".mjs", ".cjs")),
                    bool(_TEST.search(p)),
                    p,
                ),
            )
        ):
            if position >= 1536 or self.size >= 12 << 20:
                self.skipped += len(selected) - position
                break
            limit = min(256 << 10, (12 << 20) - self.size)
            if (snapshot.snapshot.root / path).stat().st_size > limit:
                self.skipped += 1
                continue
            payload = snapshot.snapshot.read_control_file(path, max_bytes=limit)
            if payload is None:
                raise CrabError("missing observation file")
            self.size += len(payload)
            if b"\0" in payload:
                self.skipped += 1
                continue
            try:
                # One location per file and signal. Ignore partial token streams.
                hits: dict[str, int] = {}
                for signal, number in _matches(path, payload.decode("utf-8", "replace")):
                    hits.setdefault(signal, number)
            except (tokenize.TokenError, SyntaxError, ValueError, OverflowError):
                self.skipped += 1
                continue
            self.scanned += 1
            if path in descriptors:
                if len(descriptors) != 1:
                    continue
                if "action-composite" in hits:
                    self.definition = "composite"
                elif "action-definition" in hits:
                    self.definition = "unsupported"
            checksum = digest(payload)
            self.checksums[path] = checksum
            for signal, number in hits.items():
                group = self.links.setdefault(signal, [])
                group.append(self.at(side, path, number, signal))
                # Rank all bounded observations before choosing the presentation subset.
                if len(group) > 3:
                    group.sort(key=_preference)
                    group.pop()

    def at(self, side: Side, path: str, number: int, signal: str) -> dict[str, Any]:
        return {
            "path": path,
            "first": number,
            "last": number,
            "url": f"{side.blob_url(path)}#L{number}-L{number}",
            "scope": "observation",
            "signal": signal,
            "file_sha256": self.checksums[path],
        }

    def stats(self) -> dict[str, int]:
        return {"scanned": self.scanned, "skipped": self.skipped, "bytes": self.size}

    def pick(self, *signals: str) -> list[dict[str, Any]]:
        for signal in signals:
            links = self.links.get(signal, [])
            if links:
                return sorted(links, key=_preference)[:3]
        return []


@dataclass(frozen=True)
class Probe:
    key: str
    source: str
    target: str
    title: str
    check: str
    support: str = ""


PROBES = (
    Probe(
        "tests.install-variants",
        "build-backend",
        "install-command",
        "Test distribution variants in isolated installs",
        (
            "For each wheel and source archive, install base and optional features into "
            "separate homes. Exercise an installed entry point and verify feature "
            "availability outside the checkout."
        ),
    ),
    Probe(
        "tests.parallel-pytest",
        "parallel-pytest",
        "test-command",
        "Measure isolated pytest workers",
        (
            "Compare repeated serial and parallel runs with the same test inventory. "
            "Check fixture isolation and wall time before enabling workers."
        ),
    ),
    Probe(
        "code.offset-roundtrip",
        "source-map",
        "offset-map",
        "Check original source offsets after normalization",
        (
            "Normalize mixed newlines and a removed prefix. Map the same non-ASCII "
            "token back and verify the original slice, line and column."
        ),
    ),
    Probe(
        "code.csv-width",
        "csv-read",
        "csv-read",
        "Check CSV row width after parsing",
        (
            "At a supported read boundary compare a short row with a quoted separator. "
            "Verify the parsed field count before positional mapping. Check the "
            "producer contract for internal reads."
        ),
        "row-width",
    ),
    Probe(
        "code.csv-output",
        "csv-write",
        "csv-write",
        "Verify CSV output across newline conventions",
        (
            "Round-trip quoted separators and embedded newlines. Compare the output "
            "bytes and parsed columns on two operating systems."
        ),
    ),
    Probe(
        "code.display-width",
        "cell-width",
        "text-renderer",
        "Check identity in narrow text output",
        (
            "Use long paths with a shared prefix, wide and combining characters. Check "
            "whether both endings remain identifiable in the actual output mode before "
            "changing its layout."
        ),
    ),
    Probe(
        "code.snippet-boundary",
        "snippet-format",
        "markdown-block",
        "Test code-block and prose boundaries",
        (
            "Compare the same invalid snippet inside and outside a fenced block. Check "
            "block boundaries and diagnostic positions offline without executing "
            "content. Verify scope first."
        ),
    ),
    *(Probe(op.key, op.sources[0], op.targets[0], op.title, op.check) for op in OPERATIONS),
)


@dataclass
class PairIndex:
    prey: CommittedSnapshot
    maw: CommittedSnapshot
    source: Index = field(default_factory=Index)
    target: Index = field(default_factory=Index)
    probes: dict[str, Probe] = field(default_factory=dict)
    outcomes: dict[str, int] = field(default_factory=dict)
    checks: dict[str, dict[str, str]] = field(default_factory=dict)
    install: dict[str, str] = field(default_factory=dict)

    def diagnostics(self, visible: set[str]) -> dict[str, Any]:
        def workers(index: Index) -> str:
            parallel = index.pick("parallel-pytest")
            if parallel:
                return (
                    "direct"
                    if parallel[0]["path"].startswith(".github/workflows/")
                    else "configured"
                )
            if index.pick("test-wrapper"):
                return "wrapper"
            return "declaration" if index.worker_package else "unseen"

        withheld = len(self.probes.keys() - visible)
        # Listing every other key would identify a policy-hidden check by subtraction.
        return {
            "outcomes": self.outcomes,
            "definitions": {"prey": self.source.definition, "maw": self.target.definition},
            "install": self.install,
            "workers": {"prey": workers(self.source), "maw": workers(self.target)},
            "withheld": withheld,
            "checks": {k: v for k, v in self.checks.items() if not withheld or k in visible},
        }

    def receiving(self, probe: Probe) -> list[dict[str, Any]]:
        operation = BY_KEY.get(probe.key)
        if operation:
            primary = self.target.pick(*operation.targets)
            if primary and operation.companion:
                related = [
                    link
                    for link in self.target.pick(operation.companion)
                    if link["path"] == primary[0]["path"]
                ]
                if related:
                    return [primary[0], related[0], *primary[1:2]]
            return primary
        if probe.target == "install-command":
            commands = self.target.pick("install-command")
            paths = {x["path"] for x in commands}
            cases = [
                x
                for x in self.target.pick("four-install-pairs", "two-install-pairs")
                if x["path"] in paths
            ]
            return (cases + commands)[:3]
        if probe.target == "markdown-block":
            return self.target.pick("markdown-block", "inline-span")
        if probe.source == "parallel-pytest":
            return self.target.pick("pytest-command")
        return self.target.pick(probe.target)

    def leads(self, source: Side, target: Side) -> list[Candidate]:
        self.source.collect(source, self.prey)
        self.target.collect(target, self.maw)
        cards = []
        for probe in PROBES:
            operation = BY_KEY.get(probe.key)
            links = (
                self.source.pick(*operation.sources)
                if operation
                else self.source.pick(probe.source)
            )
            targets = self.receiving(probe)
            if probe.source == "build-backend":
                links = self.source.pick(probe.source, "build-wrapper")
            check = {
                "source": "observed"
                if links
                else "incomplete"
                if self.source.skipped
                else "unobserved",
                "target": "observed"
                if targets
                else "incomplete"
                if self.target.skipped
                else "unobserved",
            }
            self.checks[probe.key] = check
            if probe.source == "build-backend":
                pairs = "unknown"
                installers = {x["path"] for x in targets}
                for label in ("four-install-pairs", "two-install-pairs"):
                    if any(x["path"] in installers for x in self.target.pick(label)):
                        pairs = label
                        break
                self.install = {
                    "build": links[0]["signal"] if links else "unseen",
                    "install": "direct"
                    if targets
                    else "indirect"
                    if self.target.pick("install-indirect")
                    else "unseen",
                    "pairs": pairs,
                }
                if links and pairs == "four-install-pairs":
                    check["outcome"] = "already-observed"
                    continue
            if not links:
                check["outcome"] = "source-" + check["source"]
                continue
            if not targets and probe.target != "markdown-block":
                check["outcome"] = "target-" + check["target"]
                continue
            if source.sha == target.sha or {link["file_sha256"] for link in links} == {
                link["file_sha256"] for link in targets
            }:
                check["outcome"] = "same-evidence"
                continue
            if probe.source == "parallel-pytest" and (
                self.target.pick("parallel-pytest") or not target.trait("has_tests")
            ):
                check["outcome"] = (
                    "already-observed"
                    if self.target.pick("parallel-pytest")
                    else "target-ineligible"
                )
                continue
            check["outcome"] = "paired" if targets else "unresolved"
            if probe.support:
                links += self.source.pick(probe.support)[:1]
            self.probes[probe.key] = probe
            cards.append(
                Candidate(
                    category=probe.key.partition(".")[0],
                    key=probe.key,
                    title=probe.title,
                    what=probe.check,
                    prey_state=links[0]["signal"],
                    maw_state=targets[0]["signal"] if targets else "unresolved",
                    serve_as="idea",
                    origin=ContentOrigin.LICENSED.value,
                    evidence=[source.evidence(link["path"]) for link in links],
                )
            )
        self.outcomes.clear()
        for check in self.checks.values():
            reason = check["outcome"]
            self.outcomes[reason] = self.outcomes.get(reason, 0) + 1
        return cards

    def shared(self) -> list[dict[str, Any]]:
        return [
            {
                "signal": signal,
                "sources": self.source.pick(signal),
                "receiving": self.target.pick(signal),
            }
            for signal in (
                "ci.matrix",
                "ci.windows-runner",
                "ci.cache",
                "test-command",
                "test-wrapper",
                "artifact-upload",
                "parallel-pytest",
            )
            if self.source.pick(signal) and self.target.pick(signal)
        ]


def matrices(side: Side, index: Index) -> list[dict[str, Any]]:
    """Expose cardinalities from the CI miner, never raw expressions or job bodies."""
    rows = []
    for wf in as_list(side.ci.get("workflows")):
        for i, job in enumerate(as_list(as_dict(wf).get("jobs")), 1):
            matrix = as_dict(as_dict(job).get("matrix"))
            path = as_dict(wf).get("path")
            if matrix and isinstance(path, str) and path in index.checksums:
                line = as_dict(job).get("matrix_line")
                lines = as_dict(as_dict(job).get("step_lines"))
                steps = as_dict(job).get("test_steps", [])[:32]
                step_refs = [
                    index.at(side, path, lines[str(n)], "run-step")
                    for n in steps
                    if str(n) in lines
                ]
                rows.append(
                    {
                        "path": as_dict(wf).get("path"),
                        "job_index": i,
                        "axes": len(as_dict(matrix.get("axes"))),
                        "platforms": as_dict(job).get("platforms"),
                        "test_steps": steps,
                        "test_links": step_refs,
                        "matrix_links": [index.at(side, path, line, "matrix-value")]
                        if line
                        else [],
                        "conditional_job": bool(as_dict(job).get("has_if")),
                        "conditional_tests": [
                            n for n in steps if n in as_dict(job).get("conditional_steps", [])
                        ],
                        "platform_count": len(as_dict(job)["platforms"])
                        if as_dict(job).get("platforms") is not None
                        else None,
                        "size_status": matrix.get("size_status", "unknown"),
                        **{
                            k: matrix.get(k)
                            for k in ("size", "base_size", "include_count", "exclude_count")
                        },
                    }
                )
    return rows
