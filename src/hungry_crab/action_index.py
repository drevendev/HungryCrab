"""Bounded lexical observations on admitted files. No imports or execution of input."""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from .action_order import digest
from .compare.candidates import Side
from .errors import CrabError
from .fetch.strict_committed_snapshot import CommittedSnapshot
from .licensing.origin import ContentOrigin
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
    "snippet-format": r"\b(?:format_str|format_file_contents|format_code|format_python_code)\s*\(",
    "markdown-block": r"\bdef\s+\w*(?:fence|code_span|code_block|mask_code)\w*\s*\(",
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
    "test-command": (
        r"(?:^|\brun:|&&)\s*(?:(?:uv run|poetry run"
        r"|python\d?(?:\.\d+)? -m)\s+)*(?:pytest|unittest|tox|nox|npm test)\b"
    ),
    "runner": r"^\s*runs-on:",
    "checkout": r"\buses:\s*actions/checkout@",
    "artifact-upload": r"\buses:\s*actions/upload-artifact@",
}
_CONFIG = {
    "parallel-pytest": (
        r"(?:\bpytest\b|\baddopts\s*=)[^#]{0,160}(?:\s|['\"])"
        r"(?:-n\s*(?:auto|logical|[2-9]\d*)|--numprocesses[= ]\w+)\b"
    ),
    "tests.coverage": (
        r"(?:--cov\b|\bcoverage\s+(?:run|report"
        r"|xml)|\[tool\.coverage\b|codecov/codecov-action@)"
    ),
    "tests.bench": r"\b(?:pytest-benchmark|pyperf|asv run|benchmark\.pedantic)\b",
    "tests.fuzz": r"\bhypothesis\b",
    "tooling.type_checker.mypy": r"\bmypy\b",
    "tooling.linter.ruff": r"\bruff\b",
    "tooling.formatter.ruff-format": r"\bruff(?:\.| )format\b",
    "tooling.formatter.black": r"\bblack\b",
    "tooling.formatter.isort": r"\bisort\b",
    "tooling.pre-commit": r"\bpre-commit\b",
    "dependency-group": r"^\s*\[(?:dependency-groups|project(?:\.optional-dependencies)?)\]",
}
_CONFIG_NAMES = {
    "pyproject.toml",
    "pytest.ini",
    "tox.ini",
    "setup.cfg",
    "Makefile",
    ".pre-commit-config.yaml",
    "ruff.toml",
    "mypy.ini",
    ".coveragerc",
}
_TEST = re.compile(r"(?:^|/)(?:tests?/|test_[^/]+\.py$|[^/]+_test\.py$)")
_ARGUMENTS = {"install", "pip", "uv", "tool"}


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
    if path.endswith(".py"):
        tests = bool(_TEST.search(path))
        for number, line in _python(text):
            if len(line) > 2048:
                continue
            if tests:
                if re.search(r"\b(?:from|import) hypothesis\b", line):
                    yield "tests.fuzz", number
                if re.search(r"\bbenchmark\s*(?:\(|\.|,|\))", line):
                    yield "tests.bench", number
            else:
                for signal, pattern in _PY.items():
                    if re.search(pattern, line):
                        yield signal, number
        return
    patterns = {**_WORKFLOW, **_CONFIG} if path.startswith(".github/workflows/") else _CONFIG
    for number, line in enumerate(text.split("\n"), 1):
        if len(line) > 2048:
            continue
        line = line.partition("#")[0]
        for signal, pattern in patterns.items():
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
            if re.search(pattern, line, re.I):
                yield signal, number


def _eligible(path: str) -> bool:
    if not re.fullmatch(r"[a-zA-Z0-9._ /-]+", path) or path.lower().startswith((".crab/", ".git/")):
        return False
    return (
        path.endswith(".py")
        or path in _CONFIG_NAMES
        or (path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")))
    )


@dataclass
class Index:
    links: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    scanned: int = 0
    skipped: int = 0
    size: int = 0

    def collect(self, side: Side, snapshot: CommittedSnapshot) -> None:
        if snapshot.commit_oid != side.sha or not side.url:
            raise CrabError("unbound observation index")
        selected = [p for p in side.inventory["evidence_files"] if _eligible(p)]
        for position, path in enumerate(
            sorted(selected, key=lambda p: (p.endswith(".py"), bool(_TEST.search(p)), p))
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
            checksum = digest(payload)
            for signal, number in hits.items():
                group = self.links.setdefault(signal, [])
                if len(group) < 3:
                    group.append(
                        {
                            "path": path,
                            "first": number,
                            "last": number,
                            "url": f"{side.blob_url(path)}#L{number}-L{number}",
                            "scope": "observation",
                            "signal": signal,
                            "file_sha256": checksum,
                        }
                    )

    def stats(self) -> dict[str, int]:
        return {"scanned": self.scanned, "skipped": self.skipped, "bytes": self.size}

    def pick(self, *signals: str) -> list[dict[str, Any]]:
        return [link for signal in signals for link in self.links.get(signal, [])][:3]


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
)


@dataclass
class PairIndex:
    prey: CommittedSnapshot
    maw: CommittedSnapshot
    source: Index = field(default_factory=Index)
    target: Index = field(default_factory=Index)
    probes: dict[str, Probe] = field(default_factory=dict)

    def leads(self, source: Side, target: Side) -> list[Candidate]:
        self.source.collect(source, self.prey)
        self.target.collect(target, self.maw)
        cards = []
        for probe in PROBES:
            links = self.source.pick(probe.source)
            targets = self.target.pick(probe.target)
            if not links or not targets or source.sha == target.sha:
                continue
            if {link["file_sha256"] for link in links} == {link["file_sha256"] for link in targets}:
                continue
            if probe.key == "tests.parallel-pytest" and (
                self.target.pick("parallel-pytest") or not target.trait("has_tests")
            ):
                continue
            if probe.support:
                links += self.source.pick(probe.support)[:1]
            self.probes[probe.key] = probe
            cards.append(
                Candidate(
                    category=probe.key.partition(".")[0],
                    key=probe.key,
                    title=probe.title,
                    what=probe.check,
                    prey_state=probe.source,
                    maw_state=probe.target,
                    serve_as="idea",
                    origin=ContentOrigin.LICENSED.value,
                    evidence=[source.evidence(link["path"]) for link in links],
                )
            )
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
                "artifact-upload",
                "parallel-pytest",
            )
            if self.source.pick(signal) and self.target.pick(signal)
        ]


def matrices(side: Side) -> list[dict[str, Any]]:
    """Expose cardinalities from the CI miner, never raw expressions or job bodies."""
    rows = []
    for wf in as_list(side.ci.get("workflows")):
        for i, job in enumerate(as_list(as_dict(wf).get("jobs")), 1):
            matrix = as_dict(as_dict(job).get("matrix"))
            if matrix:
                rows.append(
                    {
                        "path": as_dict(wf).get("path"),
                        "job_index": i,
                        "axes": len(as_dict(matrix.get("axes"))),
                        "platforms": as_dict(job).get("platforms"),
                        "test_steps": as_dict(job).get("test_steps", [])[:32],
                        "size_status": matrix.get("size_status", "unknown"),
                        **{
                            k: matrix.get(k)
                            for k in ("size", "base_size", "include_count", "exclude_count")
                        },
                    }
                )
    return rows
