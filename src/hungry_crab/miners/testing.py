"""Tests miner: the test landscape (frameworks, layout, coverage, special kinds of tests)."""

from __future__ import annotations

import configparser
import re
import tomllib
from typing import Any

from ..mdutil import MdDoc
from ..safety import safe_name
from ..typeutil import as_dict
from .base import FileInfo, MineContext, MinerResult
from .ci import workflow_run_observations

TEST_DIR_NAMES = frozenset(
    {"test", "tests", "__tests__", "spec", "specs", "e2e", "integration", "unit", "testing"}
)
_TEST_PROJECT_SUFFIXES = (".Tests", ".Test", ".UnitTests", ".IntegrationTests")
_TEST_FILE_RES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"(?:^|/)test_[^/]+\.py$",
        r"_test\.py$",
        r"(?:^|/)conftest\.py$",
        r"\.test\.[cm]?[jt]sx?$",
        r"\.spec\.[cm]?[jt]sx?$",
        r"Tests?\.cs$",
        r"_test\.go$",
        r"_spec\.rb$",
        r"Test\.java$",
        r"Tests?\.kt$",
        r"Tests\.swift$",
        r"_test\.rs$",
        r"\.test\.dart$",
    )
)

# package name (lower-case) -> (framework, kind)
FRAMEWORK_BY_PACKAGE: dict[str, tuple[str, str]] = {
    "jest": ("Jest", "unit"),
    "vitest": ("Vitest", "unit"),
    "mocha": ("Mocha", "unit"),
    "ava": ("AVA", "unit"),
    "jasmine": ("Jasmine", "unit"),
    "karma": ("Karma", "unit"),
    "uvu": ("uvu", "unit"),
    "tap": ("node-tap", "unit"),
    "@playwright/test": ("Playwright", "e2e"),
    "playwright": ("Playwright", "e2e"),
    "cypress": ("Cypress", "e2e"),
    "puppeteer": ("Puppeteer", "e2e"),
    "webdriverio": ("WebdriverIO", "e2e"),
    "@testing-library/react": ("Testing Library", "unit"),
    "@testing-library/vue": ("Testing Library", "unit"),
    "@testing-library/dom": ("Testing Library", "unit"),
    "fast-check": ("fast-check", "property"),
    "jsverify": ("jsverify", "property"),
    "msw": ("MSW", "mock"),
    "nock": ("nock", "mock"),
    "sinon": ("Sinon", "mock"),
    "supertest": ("supertest", "integration"),
    "testcontainers": ("Testcontainers", "integration"),
    "@testcontainers/postgresql": ("Testcontainers", "integration"),
    "c8": ("c8", "coverage"),
    "nyc": ("nyc", "coverage"),
    "@vitest/coverage-v8": ("Vitest coverage", "coverage"),
    "@vitest/coverage-istanbul": ("Vitest coverage", "coverage"),
    "istanbul": ("Istanbul", "coverage"),
    "@storybook/test-runner": ("Storybook test runner", "visual"),
    "chromatic": ("Chromatic", "visual"),
    "jest-image-snapshot": ("jest-image-snapshot", "snapshot"),
    "tinybench": ("tinybench", "bench"),
    "benchmark": ("benchmark.js", "bench"),
    "@codspeed/vitest-plugin": ("CodSpeed", "bench"),
    "pytest": ("pytest", "unit"),
    "pytest-cov": ("pytest-cov", "coverage"),
    "coverage": ("coverage.py", "coverage"),
    "hypothesis": ("Hypothesis", "property"),
    "pytest-benchmark": ("pytest-benchmark", "bench"),
    "tox": ("tox", "runner"),
    "nox": ("nox", "runner"),
    "pytest-xdist": ("pytest-xdist", "runner"),
    "pytest-asyncio": ("pytest-asyncio", "unit"),
    "pytest-mock": ("pytest-mock", "mock"),
    "responses": ("responses", "mock"),
    "respx": ("respx", "mock"),
    "vcrpy": ("vcrpy", "mock"),
    "syrupy": ("syrupy", "snapshot"),
    "snapshottest": ("snapshottest", "snapshot"),
    "atheris": ("Atheris", "fuzz"),
    "mutmut": ("mutmut", "mutation"),
    "pytest-playwright": ("Playwright", "e2e"),
    "selenium": ("Selenium", "e2e"),
    "locust": ("Locust", "load"),
    "xunit": ("xUnit", "unit"),
    "xunit.runner.visualstudio": ("xUnit", "unit"),
    "nunit": ("NUnit", "unit"),
    "mstest.testframework": ("MSTest", "unit"),
    "microsoft.net.test.sdk": (".NET test SDK", "runner"),
    "fluentassertions": ("FluentAssertions", "assert"),
    "shouldly": ("Shouldly", "assert"),
    "moq": ("Moq", "mock"),
    "nsubstitute": ("NSubstitute", "mock"),
    "fakeiteasy": ("FakeItEasy", "mock"),
    "coverlet.collector": ("coverlet", "coverage"),
    "coverlet.msbuild": ("coverlet", "coverage"),
    "fscheck": ("FsCheck", "property"),
    "benchmarkdotnet": ("BenchmarkDotNet", "bench"),
    "verify.xunit": ("Verify", "snapshot"),
    "verify.nunit": ("Verify", "snapshot"),
    "microsoft.playwright": ("Playwright", "e2e"),
    "bogus": ("Bogus", "fixture"),
    "autofixture": ("AutoFixture", "fixture"),
    "stryker": ("Stryker", "mutation"),
    "proptest": ("proptest", "property"),
    "quickcheck": ("quickcheck", "property"),
    "criterion": ("Criterion", "bench"),
    "insta": ("insta", "snapshot"),
}

# Go module path (lower-case, any /vN suffix stripped) -> (framework, kind).
#
# Go needs its own map because `go.mod` records full module paths and the shared map above is
# keyed on bare package names, so its "testify" and "gomock" entries could never match. Keying
# Go on last path segments instead would be worse: `github.com/onsi/ginkgo/v2` ends in `v2`, and
# a bare `mock` would collide with whatever npm or PyPI calls a package next.
GO_FRAMEWORK_BY_MODULE: dict[str, tuple[str, str]] = {
    "github.com/stretchr/testify": ("testify", "unit"),
    "github.com/onsi/ginkgo": ("Ginkgo", "unit"),
    "github.com/onsi/gomega": ("Gomega", "assert"),
    "github.com/golang/mock": ("gomock", "mock"),
    "go.uber.org/mock": ("go.uber.org/mock", "mock"),
    "github.com/google/go-cmp": ("go-cmp", "assert"),
    "gotest.tools": ("gotest.tools", "assert"),
    "github.com/data-dog/go-sqlmock": ("go-sqlmock", "mock"),
    "github.com/testcontainers/testcontainers-go": ("Testcontainers", "integration"),
    "github.com/gavv/httpexpect": ("httpexpect", "integration"),
    "pgregory.net/rapid": ("rapid", "property"),
    "github.com/leanovate/gopter": ("gopter", "property"),
    "github.com/cucumber/godog": ("godog", "e2e"),
}
_GO_MAJOR_SUFFIX = re.compile(r"/v[2-9]\d*$")


def go_framework(module: str) -> tuple[str, str] | None:
    """The framework a Go module path names, ignoring its major-version suffix."""
    return GO_FRAMEWORK_BY_MODULE.get(_GO_MAJOR_SUFFIX.sub("", module.lower()))


CONFIG_FILES: dict[str, str] = {
    "jest.config.js": "jest",
    "jest.config.ts": "jest",
    "jest.config.mjs": "jest",
    "jest.config.cjs": "jest",
    "vitest.config.ts": "vitest",
    "vitest.config.js": "vitest",
    "vitest.config.mts": "vitest",
    "vitest.workspace.ts": "vitest",
    "vitest.workspace.js": "vitest",
    "playwright.config.ts": "playwright",
    "playwright.config.js": "playwright",
    "cypress.config.ts": "cypress",
    "cypress.config.js": "cypress",
    "cypress.json": "cypress",
    "karma.conf.js": "karma",
    ".mocharc.yml": "mocha",
    ".mocharc.json": "mocha",
    ".mocharc.js": "mocha",
    "pytest.ini": "pytest",
    "tox.ini": "tox",
    "noxfile.py": "nox",
    ".coveragerc": "coverage",
    "codecov.yml": "codecov",
    ".codecov.yml": "codecov",
    ".nycrc": "nyc",
    ".nycrc.json": "nyc",
    "coverlet.runsettings": "coverlet",
    ".runsettings": "dotnet-test",
    "stryker-config.json": "stryker",
    "wallaby.js": "wallaby",
}
_UNIT_CONFIG_TOOLS = {"jest", "vitest", "mocha", "karma", "pytest"}
_E2E_CONFIG_TOOLS = {"playwright": "Playwright", "cypress": "Cypress"}
_COVERAGE_CONFIG_TOOLS = {"codecov", "nyc", "coverage", "coverlet"}

_THRESHOLD_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("--cov-fail-under", re.compile(r"--cov-fail-under[=\s]+(\d+)")),
    ("fail_under", re.compile(r"fail[_-]under\s*[=:]\s*(\d+)")),
    (
        "coverageThreshold",
        re.compile(
            r"coverageThreshold[\s\S]{0,200}?(?:lines|statements|branches|functions)\s*:\s*(\d+)"
        ),
    ),
    (
        "thresholds",
        re.compile(r"thresholds[\s\S]{0,200}?(?:lines|statements|branches|functions)\s*:\s*(\d+)"),
    ),
    ("check-coverage", re.compile(r"(?:check-coverage|\"lines\")[^\n]{0,40}?(\d{2,3})")),
    ("Threshold", re.compile(r"<Threshold>\s*(\d+)")),
)
_THRESHOLD_CANDIDATES = (
    "pyproject.toml",
    "setup.cfg",
    "tox.ini",
    "pytest.ini",
    ".coveragerc",
    "package.json",
    "Makefile",
    "justfile",
    "Taskfile.yml",
)
_BENCH_DIRS = {"bench", "benchmarks", "benchmark"}
_ADR_LIKE_TEST_DIRS = {"e2e", "integration"}


def _minimum_signal(rel: str, text: str, number: int, value: int) -> str | None:
    """Qualify one literal setting or command. Neither proves CI enforcement."""
    line = text.split("\n")[number - 1].strip()
    if rel.startswith(".github/workflows/") and rel.endswith((".yml", ".yaml")):
        command = dict(workflow_run_observations(text)).get(number, "")
        if (
            re.fullmatch(
                r"(?:(?:uv run|poetry run|python3? -m) )?pytest(?:[ \t]+[\w./=:-]+)*",
                command,
            )
            and re.search(rf"[ \t]--cov-fail-under[= ]{value}(?:[ \t]|$)", command)
            and "--cov-fail-under" in line
            and not {
                "--",
                "--help",
                "-h",
                "--version",
                "-V",
                "--collect-only",
                "--co",
            }.intersection(command.split())
        ):
            return "coverage-minimum-command"
        return None
    try:
        if rel == "pyproject.toml":
            tool = as_dict(tomllib.loads(text).get("tool"))
            report = as_dict(as_dict(tool.get("coverage")).get("report"))
            options = as_dict(as_dict(tool.get("pytest")).get("ini_options"))
        elif rel in {".coveragerc", "setup.cfg", "tox.ini", "pytest.ini"}:
            ini = configparser.ConfigParser(interpolation=None)
            ini.read_string(text)
            if ini.defaults():
                return None
            section = "report" if rel == ".coveragerc" else "coverage:report"
            report = dict(ini[section]) if section in ini and rel != "pytest.ini" else {}
            section = "tool:pytest" if rel == "setup.cfg" else "pytest"
            options = dict(ini[section]) if section in ini and rel != ".coveragerc" else {}
        else:
            return None
    except (ValueError, configparser.Error, RecursionError, MemoryError):
        return None
    if str(report.get("fail_under")) == str(value) and re.fullmatch(
        rf"fail_under\s*=\s*{value}\s*(?:#.*)?", line
    ):
        return "coverage-minimum-setting"
    args = options.get("addopts")
    if (
        isinstance(args, str)
        and re.fullmatch(r"[\w./=:\- \t]+", args)
        and re.search(rf"(?:^|[ \t])--cov-fail-under[= ]{value}(?:[ \t]|$)", args)
        and re.match(r"addopts\s*=", line)
        and "--cov-fail-under" in line
        and "--" not in args.split()
    ):
        return "coverage-minimum-setting"
    return None


def is_test_file(info: FileInfo) -> bool:
    parts = info.path.split("/")
    dirs = parts[:-1]
    if any(part.lower() in TEST_DIR_NAMES for part in dirs):
        return info.is_code or info.ext in {".json", ".snap", ".yml", ".yaml"}
    if any(part.endswith(_TEST_PROJECT_SUFFIXES) for part in dirs):
        return True
    return any(pattern.search(info.path) for pattern in _TEST_FILE_RES)


def _test_dirs(test_files: list[FileInfo]) -> list[str]:
    found: set[str] = set()
    for info in test_files:
        parts = info.path.split("/")
        for index, part in enumerate(parts[:-1]):
            if part.lower() in TEST_DIR_NAMES or part.endswith(_TEST_PROJECT_SUFFIXES):
                found.add("/".join(parts[: index + 1]))
    return sorted(found)[:20]


MAX_INLINE_RUST_FILES = 128
MAX_INLINE_RUST_CHARACTERS = 1_000_000


def _rust_inline_tests(text: str) -> bool:
    """Bounded lexical attribute evidence, excluding comments and string bodies."""
    code: list[str] = []
    cursor = 0
    while cursor < len(text):
        start = cursor
        if text.startswith("//", cursor):
            end = text.find("\n", cursor)
            cursor = len(text) if end < 0 else end
        elif text.startswith("/*", cursor):
            cursor += 2
            depth = 1
            while cursor < len(text) and depth:
                if text.startswith("/*", cursor):
                    depth += 1
                    cursor += 2
                elif text.startswith("*/", cursor):
                    depth -= 1
                    cursor += 2
                else:
                    cursor += 1
            if depth:
                return False
        elif text[cursor] in {"r", "b"} and (
            raw := re.match(r'(?:br|r)(#{0,255})"', text[cursor : cursor + 260])
        ):
            end_marker = '"' + raw[1]
            end = text.find(end_marker, cursor + raw.end())
            if end < 0:
                return False
            cursor = end + len(end_marker)
        elif text[cursor] == "'" and (
            char_literal := re.match(
                r"'(?:\\(?:u\{[0-9A-Fa-f_]+\}|x[0-9A-Fa-f]{2}|[^\n])|[^'\\\n])'",
                text[cursor : cursor + 32],
            )
        ):
            cursor += char_literal.end()
        elif text[cursor] == '"':
            cursor += 1
            while cursor < len(text) and text[cursor] != '"':
                cursor += 2 if text[cursor] == "\\" else 1
            if cursor >= len(text):
                return False
            cursor += 1
        else:
            code.append(text[cursor])
            cursor += 1
            continue
        code.append(" ")
        code.extend("\n" for char in text[start:cursor] if char == "\n")
    return (
        re.search(r"(?m)^[ \t]*#\[\s*(?:test|cfg\s*\(\s*test\s*\))\s*\]", "".join(code)) is not None
    )


class TestingMiner:
    name = "testing"
    # `ci` is here for coverage. A Go or Rust project declares it on the `go test` command line
    # and in an upload action, never in a manifest or a config file, and the CI miner had
    # already written both down while this one answered "not configured".
    requires: tuple[str, ...] = ("inventory", "deps", "ci")
    json_file = "tests.json"
    md_file = "tests.md"

    def run(self, ctx: MineContext) -> MinerResult:
        files = [f for f in ctx.files() if f.counted]
        test_files = [f for f in files if is_test_file(f)]
        test_paths = {f.path for f in test_files}
        src_files = [f for f in files if f.is_code and f.path not in test_paths]
        test_dirs = _test_dirs(test_files)
        rust_files = [f for f in files if f.ext == ".rs" and f.path not in test_paths]
        inline_tests = []
        examined = characters = prefix_limited = 0
        for info in rust_files:
            if examined >= MAX_INLINE_RUST_FILES or characters >= MAX_INLINE_RUST_CHARACTERS:
                break
            limit = min(200_000, MAX_INLINE_RUST_CHARACTERS - characters)
            text = ctx.read(info.path, limit=limit)
            examined += 1
            characters += len(text)
            # File size is in bytes, so this conservatively discloses possible prefix reads.
            prefix_limited += int(info.size > limit)
            if _rust_inline_tests(text):
                inline_tests.append(info)
        # Jest snapshots may be supporting corpus evidence, but need an actual counted
        # neighboring test. They never become primary files, LOC or a framework by themselves.
        supporting_snapshots = any(
            f.exclusion == "corpus"
            and not (f.generated or f.binary or f.lfs)
            and "/__snapshots__/" in f.path
            and f.ext == ".snap"
            and f.path.replace("/__snapshots__/", "/").removesuffix(".snap") in test_paths
            for f in ctx.files()
        )

        frameworks = self._frameworks(ctx, files, test_files + inline_tests)
        configs = [
            {"path": f.path, "tool": CONFIG_FILES[f.name]}
            for f in files
            if f.name in CONFIG_FILES and f.depth <= 2
        ]
        for config in configs:
            tool = config["tool"]
            if tool in _UNIT_CONFIG_TOOLS:
                frameworks.setdefault(tool, "unit")
            elif tool in ("tox", "nox"):
                frameworks.setdefault(tool, "runner")
            elif tool in _E2E_CONFIG_TOOLS:
                frameworks.setdefault(_E2E_CONFIG_TOOLS[tool], "e2e")

        threshold, threshold_source, witness = self._coverage_threshold(ctx, configs)
        ci_coverage = self._ci_coverage(ctx)
        coverage_configured = (
            threshold is not None
            or any(kind == "coverage" for kind in frameworks.values())
            or any(c["tool"] in _COVERAGE_CONFIG_TOOLS for c in configs)
            or ci_coverage is not None
        )
        coverage_service = (
            ci_coverage["upload"]
            if ci_coverage and ci_coverage["upload"]
            else "codecov"
            if any(c["tool"] == "codecov" for c in configs)
            else None
        )

        kinds = set(frameworks.values())
        dir_names = {part for f in files for part in f.path.split("/")[:-1]}
        top_dirs = {f.path.split("/")[0] for f in files if "/" in f.path}
        special = {
            "e2e": "e2e" in kinds or any(d.split("/")[-1] == "e2e" for d in test_dirs),
            "property": "property" in kinds,
            "snapshot": "snapshot" in kinds
            or supporting_snapshots
            or any(
                f.ext == ".snap" or "__snapshots__" in f.path or f.name.endswith(".verified.txt")
                for f in files
            ),
            "fuzz": "fuzz" in kinds or bool(dir_names & {"fuzz", "fuzzing"}),
            "mutation": "mutation" in kinds,
            "benchmarks": "bench" in kinds
            or bool(top_dirs & _BENCH_DIRS)
            or any(".bench." in f.name for f in files),
            "integration": "integration" in kinds
            or any(d.split("/")[-1] == "integration" for d in test_dirs)
            or any(f.ext == ".rs" and "tests" in f.path.split("/")[:-1] for f in test_files),
            "mocking": "mock" in kinds,
        }
        test_loc = sum(f.loc for f in test_files)
        src_loc = sum(f.loc for f in src_files)
        data: dict[str, Any] = {
            "has_tests": bool(test_files or inline_tests),
            "test_files": len(test_files),
            "src_files": len(src_files),
            "test_to_src_ratio": round(len(test_files) / len(src_files), 2) if src_files else None,
            "test_loc": test_loc,
            "src_loc": src_loc,
            "test_loc_ratio": round(test_loc / src_loc, 2) if src_loc else None,
            "test_dirs": test_dirs,
            "frameworks": dict(sorted(frameworks.items())),
            "configs": configs,
            "coverage": {
                "configured": coverage_configured,
                "threshold": threshold,
                "threshold_source": threshold_source,
                **({"minimum_observation": witness} if witness else {}),
                "service": coverage_service,
                "in_ci": ci_coverage,
            },
            "special": special,
            "sample_test_files": [f.path for f in test_files[:15]],
        }
        if inline_tests:
            data["inline_test_files"] = [f.path for f in inline_tests]
        warnings = []
        if rust_files:
            data["inline_test_scan"] = {
                "files_examined": examined,
                "unexamined_files": len(rust_files) - examined,
                "characters_read": characters,
                "potential_prefix_reads": prefix_limited,
                "evidence": "lexical attributes; not a Rust parser or executed tests",
            }
            if examined < len(rust_files) or prefix_limited:
                warnings.append("Rust inline-test inspection is partial; see inline_test_scan")
        return MinerResult(self.name, data, doc=self._doc(ctx, data), warnings=warnings)

    def _frameworks(
        self, ctx: MineContext, files: list[FileInfo], test_files: list[FileInfo]
    ) -> dict[str, str]:
        dep_names: dict[str, list[str]] = ctx.extra("deps")["names"]
        frameworks: dict[str, str] = {}
        for names in dep_names.values():
            for name in names:
                hit = FRAMEWORK_BY_PACKAGE.get(name)
                if hit:
                    frameworks[hit[0]] = hit[1]
        if ctx.exists("pyproject.toml"):
            try:
                tool_table = as_dict(tomllib.loads(ctx.read("pyproject.toml")).get("tool"))
            except (tomllib.TOMLDecodeError, RecursionError, MemoryError):
                tool_table = {}
            if "pytest" in tool_table:
                frameworks.setdefault("pytest", "unit")
            if "coverage" in tool_table:
                frameworks.setdefault("coverage.py", "coverage")
        if any(f.name == "conftest.py" for f in files):
            frameworks.setdefault("pytest", "unit")
        for module in dep_names.get("go", []):
            hit = go_framework(module)
            if hit:
                frameworks[hit[0]] = hit[1]
        python_tests = any(f.ext == ".py" for f in test_files)
        if python_tests and not any(k in frameworks for k in ("pytest", "unittest (guess)")):
            frameworks["unittest (guess)"] = "unit"
        # In Go the standard library *is* the harness: `go test` runs `testing`, and testify or
        # Ginkgo sit on top of it rather than replacing it. It is in no manifest, so no amount of
        # dependency scanning finds it, and 271 `_test.go` files in ossf/scorecard read as a
        # repository that tests without a framework.
        if any(f.path.endswith("_test.go") for f in test_files):
            frameworks.setdefault("testing", "unit")
        if any(f.ext == ".rs" for f in test_files):
            frameworks.setdefault("cargo test", "unit")
        return frameworks

    def _ci_coverage(self, ctx: MineContext) -> dict[str, Any] | None:
        """What CI does about coverage, from the CI miner: an upload action, a flag, or nothing.

        The threshold is deliberately not read from here. A threshold is declared in a file,
        and inventing one from a command line would be worse than reporting none.
        """
        for wf in ctx.data("ci")["workflows"]:
            coverage = wf["coverage"]
            if coverage["upload"] or coverage["flags"]:
                return {
                    "workflow": wf["path"],
                    "upload": coverage["upload"],
                    "flags": list(coverage["flags"]),
                }
        return None

    def _coverage_threshold(
        self, ctx: MineContext, configs: list[dict[str, str]]
    ) -> tuple[int | None, str | None, dict[str, Any] | None]:
        candidates = list(_THRESHOLD_CANDIDATES)
        candidates += [c["path"] for c in configs]
        candidates += [f.path for f in ctx.find("*.csproj") if "Test" in f.path][:10]
        candidates += [f.path for f in ctx.files() if f.path.startswith(".github/workflows/")][:10]
        lead: tuple[int, str] | None = None
        witness = None
        location: tuple[str, int] | None = None
        for rel in dict.fromkeys(candidates):
            if not ctx.exists(rel):
                continue
            text = ctx.read(rel, limit=200_000)
            for label, pattern in _THRESHOLD_RES:
                for match in pattern.finditer(text):
                    # Several historical patterns also match the same command flag.
                    if location == (rel, match.start(1)) or len(match.group(1)) > 3:
                        continue
                    value = int(match.group(1))
                    if 0 < value <= 100:
                        if lead is not None:
                            # Keep the existing lead, but never select among competing scopes.
                            return *lead, None
                        lead = value, f"{rel} ({label})"
                        location = rel, match.start(1)
                        line = text.count("\n", 0, match.start(1)) + 1
                        signal = _minimum_signal(rel, text, line, value)
                        # The reader strips an optional three-byte UTF-8 BOM.
                        if not signal or len(text.encode("utf-8")) >= 200_000 - 3:
                            return *lead, None
                        witness = {"path": rel, "line": line, "signal": signal}
        return (*lead, witness) if lead else (None, None, None)

    def _doc(self, ctx: MineContext, data: dict[str, Any]) -> MdDoc:
        doc = MdDoc(f"Tests: {ctx.display_label}", source=ctx.source_line())
        summary = doc.section("Summary", priority=1)
        if not data["has_tests"]:
            summary.para("No test files detected.")
        coverage = data["coverage"]
        ratio = data["test_to_src_ratio"]
        threshold = (
            f"{coverage['threshold']}% from {coverage['threshold_source']}"
            if coverage["threshold"]
            else "none"
        )
        in_ci = coverage["in_ci"]
        in_ci_line = "none"
        if in_ci:
            what = [*([f"upload to {in_ci['upload']}"] if in_ci["upload"] else []), *in_ci["flags"]]
            in_ci_line = f"{', '.join(what)} ({safe_name(in_ci['workflow'], 'path')})"
        summary.kv(
            [
                ("Test files", data["test_files"]),
                ("Source files", data["src_files"]),
                ("Test/source file ratio", ratio if ratio is not None else "n/a"),
                ("Test LOC / source LOC", f"{data['test_loc']} / {data['src_loc']}"),
                (
                    "Frameworks",
                    ", ".join(f"{k} ({v})" for k, v in data["frameworks"].items())
                    or "none detected",
                ),
                (
                    "Test directories",
                    ", ".join(safe_name(d, "path") for d in data["test_dirs"]) or "none",
                ),
                ("Coverage configured", coverage["configured"]),
                ("Coverage threshold", threshold),
                ("Coverage service", coverage["service"] or "none"),
                ("Coverage in CI", in_ci_line),
            ]
        )
        special = doc.section("Special kinds of tests", priority=2)
        special.kv(
            [
                (name.replace("_", " ").capitalize(), value)
                for name, value in data["special"].items()
            ]
        )
        if data["configs"]:
            configs = doc.section("Configuration files", priority=3)
            configs.bullets(
                (f"{safe_name(c['path'], 'path')} ({c['tool']})" for c in data["configs"]),
                max_items=15,
            )
        if data["sample_test_files"]:
            sample = doc.section("Sample test files", priority=4)
            sample.bullets(
                (safe_name(path, "path") for path in data["sample_test_files"]), max_items=15
            )
        return doc
