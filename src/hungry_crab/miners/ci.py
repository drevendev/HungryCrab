"""CI miner: GitHub Actions workflows (triggers, jobs, actions, caching, permissions) plus the
presence of other CI systems and dependency-update bots."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from itertools import product
from typing import Any

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from ..mdutil import MdDoc
from ..safety import safe_name
from ..typeutil import as_dict, as_list
from .base import MineContext, MinerResult
from .ci_tools import TEST_TOOLS

WORKFLOW_DIR = ".github/workflows/"
_ACTION_RE = re.compile(r"^(?P<repo>[\w.-]+/[\w.-]+)(?P<path>/[^@\s]+)?@(?P<ref>[^@\s]+)$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
# Matches every `uses:` and swallows its reference, so the search resumes after it; the version
# comment is optional and checked by the caller. `(\S+?)...#` had to fail at each `uses:` of a
# long run without a `#`, rescanning the rest of the run each time.
_USES_COMMENT_RE = re.compile(r"uses:\s*['\"]?([^\s#'\"]*)['\"]?(?:\s*#\s*(v?\d[\w.-]*))?")
_SECRET_RE = re.compile(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)")

CACHE_ACTIONS = {
    "actions/cache",
    "actions/cache/restore",
    "actions/cache/save",
    "Swatinem/rust-cache",
    "gradle/actions/setup-gradle",
    "gradle/gradle-build-action",
}
SETUP_WITH_CACHE: dict[str, str] = {
    "actions/setup-node": "cache",
    "actions/setup-python": "cache",
    "actions/setup-java": "cache",
    "actions/setup-dotnet": "cache",
    "astral-sh/setup-uv": "enable-cache",
    "ruby/setup-ruby": "bundler-cache",
    "pdm-project/setup-pdm": "cache",
}
RELEASE_ACTIONS = {
    "softprops/action-gh-release",
    "googleapis/release-please-action",
    "google-github-actions/release-please-action",
    "changesets/action",
    "ncipollo/release-action",
    "pypa/gh-action-pypi-publish",
    "cycjimmy/semantic-release-action",
    "marvinpinto/action-automatic-releases",
    "release-drafter/release-drafter",
    "goreleaser/goreleaser-action",
    "JS-DevTools/npm-publish",
    "orhun/git-cliff-action",
}
CODEQL_ACTIONS = {"github/codeql-action/analyze", "github/codeql-action/init"}
SECURITY_ACTIONS = {
    "gitleaks/gitleaks-action",
    "zricethezav/gitleaks-action",
    "trufflesecurity/trufflehog",
    "aquasecurity/trivy-action",
    "snyk/actions",
    "ossf/scorecard-action",
    "actions/dependency-review-action",
    "step-security/harden-runner",
    "returntocorp/semgrep-action",
    "semgrep/semgrep-action",
}
TOOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        ("ruff", r"\bruff\b"),
        ("black", r"\bblack\b"),
        ("flake8", r"\bflake8\b"),
        ("isort", r"\bisort\b"),
        ("mypy", r"\bmypy\b"),
        ("pyright", r"\bpyright\b"),
        ("pytest", r"\bpytest\b"),
        (
            "unittest",
            (
                r"(?:^|[;&|\n])\s*(?:uv\s+run\s+)?python(?:\d+(?:\.\d+)*)?(?:\.exe)?"
                r"\s+-m\s+unittest(?=\s|$)"
            ),
        ),
        ("tox", r"\btox\b"),
        ("nox", r"\bnox\b"),
        ("make test", r"(?:^|[;&|\n])\s*make\s+test(?=\s|$)"),
        ("just test", r"(?:^|[;&|\n])\s*just\s+test(?=\s|$)"),
        ("task test", r"(?:^|[;&|\n])\s*task\s+test(?=\s|$)"),
        ("make lint", r"(?:^|[;&|\n])\s*make\s+lint(?=\s|$)"),
        ("just lint", r"(?:^|[;&|\n])\s*just\s+lint(?=\s|$)"),
        ("task lint", r"(?:^|[;&|\n])\s*task\s+lint(?=\s|$)"),
        ("make check", r"(?:^|[;&|\n])\s*make\s+check(?=\s|$)"),
        ("just check", r"(?:^|[;&|\n])\s*just\s+check(?=\s|$)"),
        ("task check", r"(?:^|[;&|\n])\s*task\s+check(?=\s|$)"),
        ("cargo nextest", r"\bcargo\s+nextest\s+run\b"),
        ("rake test", r"(?:^|[;&|\n])\s*bundle\s+exec\s+rake(?:\s+test)?(?=\s|$)"),
        ("uv", r"\buv (?:sync|run|pip|lock|build|publish)\b"),
        ("eslint", r"\beslint\b"),
        ("prettier", r"\bprettier\b"),
        ("biome", r"\bbiome\b"),
        ("tsc", r"\btsc\b"),
        ("vitest", r"\bvitest\b"),
        ("jest", r"\bjest\b"),
        ("mocha", r"\bmocha\b"),
        ("playwright", r"\bplaywright\b"),
        ("cypress", r"\bcypress\b"),
        ("npm test", r"\b(?:npm|pnpm|yarn|bun) (?:run )?test\b"),
        ("npm build", r"\b(?:npm|pnpm|yarn|bun) (?:run )?build\b"),
        ("dotnet build", r"\bdotnet build\b"),
        ("dotnet test", r"\bdotnet test\b"),
        ("dotnet format", r"\bdotnet format\b"),
        ("dotnet pack", r"\bdotnet pack\b"),
        ("cargo test", r"\bcargo test\b"),
        ("cargo clippy", r"\bcargo clippy\b"),
        ("cargo fmt", r"\bcargo fmt\b"),
        ("go test", r"\bgo test\b"),
        ("go vet", r"\bgo vet\b"),
        ("golangci-lint", r"\bgolangci-lint\b"),
        ("markdownlint", r"\bmarkdownlint\b"),
        ("shellcheck", r"\bshellcheck\b"),
        ("actionlint", r"\bactionlint\b"),
        ("pre-commit", r"\bpre-commit\b"),
        ("codecov", r"\bcodecov\b"),
        ("coverage", r"\bcoverage\b|--cov\b"),
        ("docker build", r"\bdocker (?:build|buildx)\b"),
        ("pip-audit", r"\bpip-audit\b"),
        ("npm audit", r"\bnpm audit\b"),
        ("bandit", r"\bbandit\b"),
    )
)
# Marketplace action repositories that stand for a tool (including nested action paths).
ACTION_TOOLS: dict[str, str] = {
    "codecov/codecov-action": "codecov",
    "coverallsapp/github-action": "coveralls",
    "github/codeql-action": "codeql",
    "pre-commit/action": "pre-commit",
    "astral-sh/ruff-action": "ruff",
    "chartboost/ruff-action": "ruff",
    "golangci/golangci-lint-action": "golangci-lint",
    "super-linter/super-linter": "super-linter",
    "github/super-linter": "super-linter",
    "raven-actions/actionlint": "actionlint",
    "reviewdog/action-actionlint": "actionlint",
    "ludeeus/action-shellcheck": "shellcheck",
    "DavidAnson/markdownlint-cli2-action": "markdownlint",
    "hadolint/hadolint-action": "hadolint",
    "pypa/gh-action-pypi-publish": "pypi publish",
    "docker/build-push-action": "docker build",
}
# Where a workflow sends coverage (including nested action paths).
COVERAGE_UPLOAD_ACTIONS: dict[str, str] = {
    "codecov/codecov-action": "codecov",
    "coverallsapp/github-action": "coveralls",
    "paambaati/codeclimate-action": "codeclimate",
}


def _matches_known_action(action: str, known_action: str) -> bool:
    """Match an action repository, not a lookalike repository name prefix."""
    return action == known_action or action.startswith(f"{known_action}/")


# Coverage declared on the command line rather than in a file. A Go or Rust project has no
# `.coveragerc` and no coverage package in a manifest: the flag on `go test` is the whole of
# the declaration, and the upload action above is the other half. Word boundaries keep
# `--cov` from matching `--cov-report` twice and `-cover` from matching `-coverprofile`.
COVERAGE_FLAGS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern))
    for name, pattern in (
        ("-coverprofile", r"(?<![\w-])-coverprofile(?![\w-])"),
        ("-cover", r"(?<![\w-])-cover(?![\w-])"),
        ("--cov", r"(?<![\w-])--cov(?:=|(?![\w-]))"),
        ("--coverage", r"(?<![\w-])--coverage(?![\w-])"),
        ("-p:CollectCoverage", r"-p:CollectCoverage=true"),
        ("--collect XPlat Code Coverage", r"--collect[=:]\s*[\"']?XPlat Code Coverage"),
        ("coverage run", r"(?<![\w-])coverage\s+run(?![\w-])"),
        ("cargo llvm-cov", r"\bcargo\s+llvm-cov\b"),
        ("cargo tarpaulin", r"\bcargo\s+tarpaulin\b"),
        ("nyc", r"(?<![\w-])nyc\s+(?![\w-]*$)"),
        ("c8", r"(?<![\w-])c8\s+(?![\w-]*$)"),
    )
)
OTHER_CI_FILES: dict[str, str] = {
    ".gitlab-ci.yml": "gitlab-ci",
    ".circleci/config.yml": "circleci",
    "azure-pipelines.yml": "azure-pipelines",
    "Jenkinsfile": "jenkins",
    ".travis.yml": "travis",
    "appveyor.yml": "appveyor",
    ".appveyor.yml": "appveyor",
    "bitbucket-pipelines.yml": "bitbucket",
    ".drone.yml": "drone",
    ".woodpecker.yml": "woodpecker",
    "cloudbuild.yaml": "cloud-build",
    ".buildkite/pipeline.yml": "buildkite",
}
# Each match swallows a download up to its first pipe, so a later `curl` before the same pipe,
# which would meet the same pipe, is not rescanned; the shell is optional and checked by the
# caller.
_PIPE_TO_SHELL_RE = re.compile(
    r"\b(?:curl|wget)\b[^\n|]*+(?:\|\s*(?:sudo\s+)?(?P<shell>sh|bash)\b)?"
)
_RUNNER_RE = re.compile(r"ubuntu|windows|macos", re.IGNORECASE)


def parse_action(uses: str) -> dict[str, Any]:
    text = uses.strip()
    # An unresolved workflow expression is not a literal action reference,
    # even when it contains no whitespace and matches the marketplace regex.
    # Keep partial expression markers unsupported instead of guessing a ref.
    if "${{" in text or "}}" in text:
        return {"kind": "unknown", "action": text, "ref": None, "pinned_sha": False}
    if text.startswith("./"):
        return {"kind": "local", "action": text, "ref": None, "pinned_sha": False}
    if text.startswith("docker://"):
        return {"kind": "docker", "action": text, "ref": None, "pinned_sha": False}
    match = _ACTION_RE.match(text)
    if not match:
        return {"kind": "unknown", "action": text, "ref": None, "pinned_sha": False}
    action = match.group("repo") + (match.group("path") or "")
    ref = match.group("ref")
    return {
        "kind": "marketplace",
        "action": action,
        "ref": ref,
        "pinned_sha": bool(_SHA_RE.match(ref)),
    }


def _triggers(raw: object) -> tuple[list[str], dict[str, Any]]:
    details: dict[str, Any] = {}
    if isinstance(raw, str):
        return [raw], details
    if isinstance(raw, list):
        return [str(item) for item in raw], details
    if isinstance(raw, dict):
        names = [str(key) for key in raw]
        for key, value in raw.items():
            if isinstance(value, dict):
                summary: dict[str, Any] = {}
                for sub in (
                    "branches",
                    "tags",
                    "paths",
                    "types",
                    "paths-ignore",
                    "branches-ignore",
                ):
                    if sub in value:
                        summary[sub] = value[sub]
                if key == "schedule":
                    summary["cron"] = value
                if summary:
                    details[str(key)] = summary
            elif isinstance(value, list) and key == "schedule":
                details["schedule"] = [
                    item.get("cron") if isinstance(item, dict) else item for item in value
                ]
        return names, details
    return [], details


def _permissions(raw: object) -> dict[str, str] | str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    return None


def _runs_on(raw: object) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        return ", ".join(str(item) for item in raw)
    if isinstance(raw, dict):
        return str(raw.get("labels") or raw.get("group") or "custom")
    return "?"


def _literal_string(value: object) -> bool:
    return isinstance(value, str) and "${{" not in value and "}}" not in value


def _excluded_matrix_size(matrix: dict[Any, Any], base_size: int) -> int | None:
    """Count the bounded string-only exclusion subset, not arbitrary Actions expressions."""
    if "include" in matrix or base_size > 256:
        return None
    axes: dict[str, list[str]] = {}
    for key, values in matrix.items():
        if key == "exclude":
            continue
        if (
            not isinstance(key, str)
            or not key
            or not _literal_string(key)
            or not isinstance(values, list)
            or not all(_literal_string(value) for value in values)
            or len(set(values)) != len(values)
        ):
            return None
        axes[key] = values
    if not 1 <= len(axes) <= 8:
        return None
    exclusions = matrix.get("exclude")
    if not isinstance(exclusions, list):
        return None
    indices = {key: index for index, key in enumerate(axes)}
    patterns: dict[tuple[int, ...], set[tuple[str, ...]]] = {}
    for exclusion in exclusions:
        if not isinstance(exclusion, dict) or not exclusion:
            return None
        if any(
            key not in indices or not _literal_string(value) for key, value in exclusion.items()
        ):
            return None
        pairs = sorted((indices[key], value) for key, value in exclusion.items())
        positions = tuple(index for index, _ in pairs)
        values_key = tuple(value for _, value in pairs)
        patterns.setdefault(positions, set()).add(values_key)
    # At most 256 assignments and 2**8 - 1 distinct nonempty axis subsets.
    # Grouping rows avoids multiplying the enumeration by arbitrary exclusion count.
    return sum(
        not any(
            tuple(row[index] for index in positions) in keys for positions, keys in patterns.items()
        )
        for row in product(*axes.values())
    )


def _platforms(matrix: dict[Any, Any], size: int | None) -> list[list[str]] | None:
    """Only enumerate bounded, literal OS/runtime pairs after supported exclusions."""
    if size is None or size > 64 or "include" in matrix:
        return None
    runtimes = {"python", "python-version", "python_version", "node-version"}
    keys = set(matrix) - {"os", "exclude"}
    if "os" not in matrix or len(keys) != 1 or not keys <= runtimes:
        return None
    runtime = keys.pop()
    systems, versions = matrix["os"], matrix[runtime]
    if len(systems) * len(versions) > 64 or len(matrix.get("exclude", [])) > 64:
        return None
    if not all(
        isinstance(s, str) and re.fullmatch(r"(ubuntu|windows|macos)(-(latest|[\d.]+)(-arm)?)?", s)
        for s in systems
    ):
        return None
    if not all(
        isinstance(v, str) and re.fullmatch(r"(?:pypy-?)?\d{1,2}(?:\.\d{1,2}){0,2}t?", v)
        for v in versions
    ):
        return None
    rows = []
    for system, version in product(systems, versions):
        values = {"os": system, runtime: version}
        if not any(
            all(values[k] == v for k, v in row.items()) for row in matrix.get("exclude", [])
        ):
            rows.append([system, version])
    return rows if len(rows) == size else None


def _matrix(strategy: object, *, unambiguous: bool = True) -> dict[str, Any] | None:
    """Report exact cardinality only for a Cartesian or supported literal exclusion matrix.

    Include and unsupported axis/modifier shapes retain explicit uncertainty.
    """
    if not isinstance(strategy, dict):
        return None
    matrix = strategy.get("matrix")
    if not isinstance(matrix, dict):
        return {"expression": str(matrix)[:80]} if matrix else None
    axes: dict[str, int | None] = {}
    base_size: int | None = 1
    for key, value in matrix.items():
        if key in ("include", "exclude"):
            continue
        literal = isinstance(value, list) and all(
            isinstance(item, str | int | float | bool)
            and not (isinstance(item, str) and ("${{" in item or "}}" in item))
            for item in value
        )
        count = len(value) if literal else None
        axes[str(key)] = count
        if count is None:
            base_size = None
        elif base_size is not None:
            base_size *= count

    if not axes:
        base_size = None
    has_modifiers = "include" in matrix or "exclude" in matrix
    size = base_size
    if base_size is None:
        size_status = "unknown-axes"
    elif has_modifiers:
        size = _excluded_matrix_size(matrix, base_size) if unambiguous else None
        size_status = "exact" if size is not None else "unknown-modifiers"
    else:
        size_status = "exact"
    include = matrix.get("include")
    exclude = matrix.get("exclude")
    return {
        "axes": axes,
        "size": size,
        "base_size": base_size,
        "size_status": size_status,
        "include_count": len(include) if isinstance(include, list) else None,
        "exclude_count": len(exclude) if isinstance(exclude, list) else None,
        "fail_fast": strategy.get("fail-fast"),
    }


def _step_cache(action: str, with_block: object) -> bool:
    if action in CACHE_ACTIONS:
        return True
    key = SETUP_WITH_CACHE.get(action)
    if key and isinstance(with_block, dict):
        value = with_block.get(key)
        return bool(value) and str(value).lower() not in ("false", "no", "off", "none")
    if action == "actions/setup-go":
        # setup-go v4+ caches by default unless `cache: false` is set explicitly.
        return not isinstance(with_block, dict) or (
            str(with_block.get("cache", "true")).lower() != "false"
        )
    return False


# What one prey YAML document may expand to once its aliases and merge keys are followed,
# counted as nodes plus scalar characters. A document without aliases stays under twice its own
# size, so every workflow within the read limit fits; anchors can make a few hundred bytes
# describe gigabytes, or a list that contains itself, and every later walk (`str()`, the JSON
# artifact) follows each reference again.
_MAX_YAML_EXPANSION = 1_000_000
_YAML_MERGE_TAG = "tag:yaml.org,2002:merge"


class YamlExpansionError(yaml.YAMLError):
    """A prey YAML document whose aliases expand past the budget or into a cycle."""


def _yaml_children(node: Node) -> list[Node]:
    if isinstance(node, SequenceNode):
        return list(node.value)
    if isinstance(node, MappingNode):
        return [part for pair in node.value for part in pair]
    return []


def _yaml_node_size(
    node: Node, sizes: dict[int, int], pairs: dict[int, int]
) -> tuple[int, int, int]:
    """One node's expanded size, its pairs once merges are flattened, and the merge work.

    PyYAML flattens a mapping with merge keys once: it scans every source mapping once per
    reference and then holds a list of all the pairs, duplicates included. That work happens
    while the document is built, whether or not the result is ever walked.
    """
    if isinstance(node, ScalarNode):
        return 1 + len(node.value), 0, 0
    if isinstance(node, SequenceNode):
        return 1 + sum(sizes[id(child)] for child in node.value), 0, 0
    size, flattened, scanned, merges = 1, 0, 0, False
    for key, value in node.value:
        if key.tag == _YAML_MERGE_TAG:
            # Every pair of each source is copied into this mapping, once per reference; the
            # source mapping itself is not.
            merges = True
            sources = value.value if isinstance(value, SequenceNode) else [value]
            for source in sources:
                size += sizes[id(source)] - 1
                flattened += pairs.get(id(source), 0)
                scanned += pairs.get(id(source), 0)
        else:
            size += sizes[id(key)] + sizes[id(value)]
            flattened += 1
    return size, flattened, scanned + flattened if merges else 0


def _charge_yaml_expansion(root: Node) -> None:
    """Refuse a composed document whose aliases and merge keys expand past the budget.

    Two things are charged: the expanded size of the document, which every later walk of the
    result follows, and the pairs PyYAML copies to flatten merge keys while building it. Every
    node is sized once, from its children's sizes, so the count is linear in the composed graph
    however far the document would expand. A node met again while its own children are being
    sized contains itself.
    """
    sizes: dict[int, int] = {}
    pairs: dict[int, int] = {}
    merge_work = 0
    open_nodes: set[int] = set()
    stack: list[tuple[Node, bool]] = [(root, False)]
    while stack:
        node, children_sized = stack.pop()
        key = id(node)
        if key in sizes:
            continue
        if not children_sized:
            if key in open_nodes:
                raise YamlExpansionError("an alias refers to a node that contains it")
            open_nodes.add(key)
            stack.append((node, True))
            stack.extend((child, False) for child in _yaml_children(node))
            continue
        sizes[key], pairs[key], work = _yaml_node_size(node, sizes, pairs)
        open_nodes.discard(key)
        merge_work += work
        if sizes[key] > _MAX_YAML_EXPANSION or merge_work > _MAX_YAML_EXPANSION:
            raise YamlExpansionError(f"aliases expand past {_MAX_YAML_EXPANSION} nodes")


def _raw_child(node: Node | None, name: str) -> Node | None:
    """Find one unambiguous path component before SafeLoader flattens mappings."""
    if not isinstance(node, MappingNode):
        return None
    matches: list[Node] = []
    for key, value in node.value:
        if key.tag == _YAML_MERGE_TAG:
            return None
        if isinstance(key, ScalarNode) and key.value == name:
            if key.tag != "tag:yaml.org,2002:str":
                return None
            matches.append(value)
    return matches[0] if len(matches) == 1 else None


def _raw_string_mapping(node: Node | None) -> dict[str, Node] | None:
    if not isinstance(node, MappingNode):
        return None
    values: dict[str, Node] = {}
    for key, value in node.value:
        if (
            not isinstance(key, ScalarNode)
            or key.tag != "tag:yaml.org,2002:str"
            or key.value in values
        ):
            return None
        values[key.value] = value
    return values


def workflow_run_observations(text: str) -> list[tuple[int, str]]:
    """Read direct, unambiguous run scalars with their original source positions.

    Values are inert internal observations, never commands to execute or publish.
    Compose and charge the same bounded YAML graph as the CI miner; do not
    construct objects or expand aliases to recover an uncertain run location.
    """

    # PyYAML counts these separators as newlines, but the Action index uses
    # physical LF-delimited Git lines. Refuse ambiguous positions; keep CRLF.
    if re.search(r"[\x85\u2028\u2029]|\r(?!\n)", text):
        return []

    # A composed alias reuses the anchor node, including its original marks.
    # Reject every multiply referenced node on an observed path: composition
    # cannot distinguish the direct occurrence from the aliases.
    reused: set[int] = set()

    def direct_mapping(node: Node | None) -> dict[str, Node]:
        if (
            not isinstance(node, MappingNode)
            or id(node) in reused
            or _raw_string_mapping(node) is None
        ):
            return {}
        return {
            key.value: value
            for key, value in node.value
            if isinstance(key, ScalarNode)
            and id(key) not in reused
            and id(value) not in reused
            and key.end_mark.index <= value.start_mark.index
        }

    loader: yaml.SafeLoader | None = None
    try:
        loader = yaml.SafeLoader(text)
        root = loader.get_single_node()
        if root is None:
            return []
        _charge_yaml_expansion(root)
        # Walk the bounded graph, not its expanded alias tree.
        seen: set[int] = set()
        stack = [root]
        while stack:
            node = stack.pop()
            identity = id(node)
            if identity in seen:
                reused.add(identity)
                continue
            seen.add(identity)
            stack.extend(_yaml_children(node))
        observations: dict[int, str] = {}
        # PyYAML resolves the ordinary workflow key 'on' as a boolean.
        # Inspect only the unambiguous jobs child at the root.
        jobs = _raw_child(root, "jobs")
        if not isinstance(root, MappingNode) or jobs is None:
            return []
        if not any(
            isinstance(key, ScalarNode)
            and key.value == "jobs"
            and id(key) not in reused
            and id(value) not in reused
            and key.end_mark.index <= value.start_mark.index
            and value is jobs
            for key, value in root.value
        ):
            return []
        for job in direct_mapping(jobs).values():
            steps = direct_mapping(job).get("steps")
            if not isinstance(steps, SequenceNode):
                continue
            for step in steps.value:
                if not steps.start_mark.index <= step.start_mark.index < steps.end_mark.index:
                    continue
                command = direct_mapping(step).get("run")
                if isinstance(command, ScalarNode) and command.tag == "tag:yaml.org,2002:str":
                    observations[command.start_mark.line + 1] = command.value
        return sorted(observations.items())
    except (yaml.YAMLError, RecursionError, MemoryError):
        return []
    finally:
        if loader is not None:
            loader.dispose()


def _included_platforms(matrix: dict[str, Any]) -> list[list[str]] | None:
    """Resolve small literal OS/runtime includes against the original combinations."""
    if "exclude" in matrix or "include" not in matrix:
        return None
    axes = set(matrix) - {"include"}
    if "os" not in axes or len(axes) != 2:
        return None
    runtime = (axes - {"os"}).pop()
    systems, versions, rows = matrix["os"], matrix[runtime], matrix["include"]
    if (
        not isinstance(systems, list)
        or not isinstance(versions, list)
        or not isinstance(rows, list)
    ):
        return None
    count = len(systems) * len(versions)
    if not 0 < count <= 64 or len(rows) > 64:
        return None
    original = _platforms({"os": systems, runtime: versions}, count)
    if not original or len({tuple(pair) for pair in original}) != count:
        return None
    extra: list[list[str]] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or not row
            or len(row) > 16
            or any(
                not isinstance(k, str)
                or not _literal_string(k)
                or not (isinstance(v, bool) or _literal_string(v))
                for k, v in row.items()
            )
        ):
            return None
        # A compatible include extends existing assignments, without adding a job.
        if any(row.get("os", os) == os and row.get(runtime, v) == v for os, v in original):
            continue
        additions = _platforms({"os": [row.get("os")], runtime: [row.get(runtime)]}, 1)
        if not additions or count + len(extra) >= 64:
            return None
        extra.extend(additions)
    return [*original, *extra]


def _job_marks(root: Node) -> dict[str, dict[str, Any]]:
    """Capture positions before construction, ignoring ambiguous or merged mappings."""
    marks: dict[str, dict[str, Any]] = {}
    for name, job in (_raw_string_mapping(_raw_child(root, "jobs")) or {}).items():
        matrix = _raw_child(_raw_child(job, "strategy"), "matrix")
        if matrix is None:
            continue
        raw = _raw_string_mapping(matrix)
        includes = (raw or {}).get("include")
        steps = _raw_child(job, "steps")
        lines = {}
        if isinstance(steps, SequenceNode):
            for i, step in enumerate(steps.value, 1):
                command = _raw_child(step, "run")
                if isinstance(command, ScalarNode):
                    lines[str(i)] = command.start_mark.line + 1
        marks[name] = {
            "matrix_line": matrix.start_mark.line + 1,
            "step_lines": lines,
            "literal": raw is not None,
            "includes": isinstance(includes, SequenceNode)
            and all(_raw_string_mapping(row) is not None for row in includes.value),
        }
    return marks


def _literal_matrix_jobs(root: Node) -> set[str]:
    """Only enable exclusion exactness where raw mappings were not collapsed or merged."""
    jobs = _raw_string_mapping(_raw_child(root, "jobs"))
    eligible: set[str] = set()
    for name, job in (jobs or {}).items():
        matrix = _raw_string_mapping(_raw_child(_raw_child(job, "strategy"), "matrix"))
        if matrix is None:
            continue
        exclusions = matrix.get("exclude")
        if isinstance(exclusions, SequenceNode) and all(
            _raw_string_mapping(row) is not None for row in exclusions.value
        ):
            eligible.add(name)
    return eligible


def load_prey_yaml(
    text: str,
    *,
    literal_matrix_jobs: set[str] | None = None,
    job_marks: dict[str, dict[str, Any]] | None = None,
) -> object:
    """``yaml.safe_load``, refusing a document that would expand past the budget.

    The expansion is charged on the composed node graph, before anything is built: merge keys
    (`<<: [*a, *a]`) copy pairs while PyYAML constructs the document, so a check of the result
    came after the exponential work it was meant to prevent (#330).
    """
    loader = yaml.SafeLoader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        _charge_yaml_expansion(node)
        if literal_matrix_jobs is not None:
            literal_matrix_jobs.update(_literal_matrix_jobs(node))
        if job_marks is not None:
            job_marks.update(_job_marks(node))
        loaded: object = loader.construct_document(node)
        return loaded
    finally:
        loader.dispose()


def _script_commands(run: str, scripts: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """Resolve bounded root package-script references as inert metadata, never a shell."""
    pattern = re.compile(
        r"(?:^|[;&|\n])\s*(?:npm\s+run\s+|(?:pnpm|yarn)\s+(?:run\s+)?|bun\s+run\s+)"
        r"([A-Za-z0-9:_-]+)(?=\s|$)"
    )
    commands: list[str] = []
    unknown: set[str] = set()
    pending: list[tuple[str, frozenset[str]]] = [(run, frozenset())]
    remaining = 16_384
    while pending and len(commands) < 64:
        command, ancestors = pending.pop()
        if len(command) > remaining:
            unknown.add("script expansion exceeds byte budget")
            break
        remaining -= len(command)
        commands.append(command)
        for match in pattern.finditer(command):
            name = match.group(1)
            body = scripts.get(name)
            if name in ancestors or len(ancestors) >= 8:
                unknown.add(f"cyclic or deep package script: {name}")
            elif body is None:
                unknown.add(f"unresolved package script: {name}")
            else:
                pending.append((body, ancestors | {name}))
    if pending:
        unknown.add("script expansion exceeds command budget")
    return commands, sorted(unknown)


def parse_workflow(
    text: str, path: str, *, scripts: Mapping[str, str] | None = None
) -> dict[str, Any] | None:
    literal_matrix_jobs: set[str] = set()
    marks: dict[str, dict[str, Any]] = {}
    loaded = load_prey_yaml(text, literal_matrix_jobs=literal_matrix_jobs, job_marks=marks)
    if not isinstance(loaded, dict):
        return None
    raw_on = loaded.get("on", loaded.get(True))
    triggers, trigger_details = _triggers(raw_on)
    jobs_raw = loaded.get("jobs")
    jobs: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    tools: set[str] = set()
    unresolved_scripts: set[str] = set()
    coverage_flags: set[str] = set()
    coverage_upload: str | None = None
    cache = False
    reusable_calls = 0
    timeouts = 0
    job_permissions = 0
    pipe_to_shell = 0
    runners: list[str] = []
    if isinstance(jobs_raw, dict):
        for job_id, job in jobs_raw.items():
            if not isinstance(job, dict):
                continue
            steps = as_list(job.get("steps"))
            job_uses = job.get("uses")
            if isinstance(job_uses, str):
                reusable_calls += 1
            if job.get("timeout-minutes") is not None:
                timeouts += 1
            if job.get("permissions") is not None:
                job_permissions += 1
            runs_on = _runs_on(job.get("runs-on"))
            runners.append(runs_on)
            matrix_block = as_dict(as_dict(job.get("strategy")).get("matrix"))
            for values in matrix_block.values():
                runners.extend(
                    value
                    for value in as_list(values)
                    if isinstance(value, str) and _RUNNER_RE.search(value)
                )
            step_uses = 0
            step_runs = 0
            for step in steps:
                if not isinstance(step, dict):
                    continue
                uses = step.get("uses")
                if isinstance(uses, str):
                    step_uses += 1
                    parsed = parse_action(uses)
                    parsed["job"] = str(job_id)
                    actions.append(parsed)
                    # Unknown/dynamic references are inert evidence, not proof
                    # that a named action supplies a tool, cache, or upload.
                    if parsed["kind"] == "marketplace":
                        tools.update(
                            tool
                            for prefix, tool in ACTION_TOOLS.items()
                            if _matches_known_action(parsed["action"], prefix)
                        )
                        if coverage_upload is None:
                            coverage_upload = next(
                                (
                                    service
                                    for prefix, service in COVERAGE_UPLOAD_ACTIONS.items()
                                    if _matches_known_action(parsed["action"], prefix)
                                ),
                                None,
                            )
                        if _step_cache(parsed["action"], step.get("with")):
                            cache = True
                run = step.get("run")
                if isinstance(run, str):
                    step_runs += 1
                    directory = step.get(
                        "working-directory", as_dict(job.get("defaults")).get("run", {})
                    )
                    default_directory = as_dict(as_dict(loaded.get("defaults")).get("run")).get(
                        "working-directory", "."
                    )
                    if isinstance(directory, dict):
                        directory = directory.get("working-directory", default_directory)
                    commands, unresolved = _script_commands(
                        run, scripts or {} if directory in (".", "./", "") else {}
                    )
                    unresolved_scripts.update(unresolved)
                    step_tools: set[str] = set()
                    for command in commands:
                        for name, pattern in TOOL_PATTERNS:
                            if pattern.search(command):
                                step_tools.add(name)
                    if "npm test" in step_tools and not step_tools & (TEST_TOOLS - {"npm test"}):
                        step_tools.remove("npm test")
                        unresolved_scripts.add(
                            "package test entrypoint has no established test tool"
                        )
                    tools.update(step_tools)
                    for name, pattern in COVERAGE_FLAGS:
                        if pattern.search(run):
                            coverage_flags.add(name)
                    if any(found.group("shell") for found in _PIPE_TO_SHELL_RE.finditer(run)):
                        pipe_to_shell += 1
            strategy = as_dict(job.get("strategy"))
            dimensions = _matrix(
                strategy, unambiguous=isinstance(job_id, str) and job_id in literal_matrix_jobs
            )
            locations = marks.get(str(job_id), {}) if isinstance(job_id, str) else {}
            platforms = None
            if dimensions and locations.get("literal"):
                if locations.get("includes"):
                    platforms = _included_platforms(matrix_block)
                    if platforms and re.fullmatch(r"\s*\$\{\{\s*matrix\.os\s*\}\}\s*", runs_on):
                        runners.extend(pair[0] for pair in platforms)
                else:
                    platforms = _platforms(matrix_block, dimensions.get("size"))
            jobs.append(
                {
                    "id": str(job_id),
                    "name": str(job.get("name")) if job.get("name") else None,
                    "runs_on": runs_on,
                    "needs": job.get("needs") if isinstance(job.get("needs"), list | str) else None,
                    "matrix": dimensions,
                    "platforms": platforms,
                    "matrix_line": locations.get("matrix_line"),
                    "step_lines": locations.get("step_lines", {}),
                    "conditional_steps": [
                        n
                        for n, step in enumerate(steps, 1)
                        if isinstance(step, dict) and "if" in step
                    ],
                    "test_steps": [
                        n
                        for n, step in enumerate(steps, 1)
                        if isinstance(step, dict)
                        and isinstance(step.get("run"), str)
                        and re.search(
                            r"(?m)^\s*(?:(?:uv run|poetry run|python -m)\s+)*"
                            r"(?:pytest|unittest|tox|nox|npm test)\b",
                            step["run"],
                        )
                    ],
                    "uses": job_uses if isinstance(job_uses, str) else None,
                    "steps": len(steps),
                    "step_uses": step_uses,
                    "step_runs": step_runs,
                    "timeout_minutes": job.get("timeout-minutes"),
                    "has_permissions": job.get("permissions") is not None,
                    "container": bool(job.get("container")),
                    "services": len(job["services"])
                    if isinstance(job.get("services"), dict)
                    else 0,
                    "has_if": job.get("if") is not None,
                }
            )
    comment_versions = {
        reference: version
        for reference, version in _USES_COMMENT_RE.findall(text)
        if reference and version
    }
    for parsed in actions:
        if parsed["pinned_sha"]:
            full = f"{parsed['action']}@{parsed['ref']}"
            parsed["version_comment"] = comment_versions.get(full)
    concurrency = loaded.get("concurrency")
    concurrency_info: dict[str, Any] | None = None
    if isinstance(concurrency, dict):
        concurrency_info = {
            "group": str(concurrency.get("group", ""))[:80],
            "cancel_in_progress": bool(concurrency.get("cancel-in-progress")),
        }
    elif isinstance(concurrency, str):
        concurrency_info = {"group": concurrency[:80], "cancel_in_progress": False}
    env = loaded.get("env")
    workflow_name = loaded.get("name")
    return {
        "path": path,
        "name": str(workflow_name) if workflow_name else path.rsplit("/", 1)[-1],
        "triggers": triggers,
        "trigger_details": trigger_details,
        "reusable": "workflow_call" in triggers,
        "permissions": _permissions(loaded.get("permissions")),
        "concurrency": concurrency_info,
        "env": sorted(str(k) for k in env) if isinstance(env, dict) else [],
        "jobs": jobs,
        "actions": actions,
        "tools": sorted(tools),
        "unresolved_scripts": sorted(unresolved_scripts),
        "coverage": {"flags": sorted(coverage_flags), "upload": coverage_upload},
        "cache": cache,
        "matrix": any(j["matrix"] for j in jobs),
        "reusable_calls": reusable_calls,
        "timeouts": timeouts,
        "job_permissions": job_permissions,
        "runners": sorted(set(runners)),
        "secrets": sorted(set(_SECRET_RE.findall(text))),
        "pipe_to_shell": pipe_to_shell,
    }


def _parse_dependabot(text: str) -> dict[str, Any] | None:
    try:
        loaded = load_prey_yaml(text)
    except (yaml.YAMLError, RecursionError, MemoryError):
        return None
    if not isinstance(loaded, dict):
        return None
    updates = loaded.get("updates")
    entries: list[dict[str, Any]] = []
    if isinstance(updates, list):
        for item in updates:
            if isinstance(item, dict):
                schedule = as_dict(item.get("schedule"))
                entries.append(
                    {
                        "ecosystem": item.get("package-ecosystem"),
                        "directory": item.get("directory") or item.get("directories"),
                        "interval": schedule.get("interval"),
                        "groups": sorted(item["groups"])
                        if isinstance(item.get("groups"), dict)
                        else [],
                    }
                )
    return {"version": loaded.get("version"), "updates": entries}


class CiMiner:
    name = "ci"
    requires: tuple[str, ...] = ("inventory", "deps")
    json_file = "ci.json"
    md_file = "ci.md"

    def run(self, ctx: MineContext) -> MinerResult:
        files = ctx.files()
        warnings: list[str] = []
        workflows: list[dict[str, Any]] = []
        for info in files:
            if not info.path.startswith(WORKFLOW_DIR) or info.ext not in {".yml", ".yaml"}:
                continue
            if info.path.count("/") != 2:
                continue
            text = ctx.read(info.path, limit=262_144)
            try:
                parsed = parse_workflow(
                    text, info.path, scripts=ctx.data("deps").get("npm_scripts", {})
                )
            except (yaml.YAMLError, RecursionError, MemoryError) as exc:
                # Hostile nesting exhausts the parser's stack, not its grammar (#330).
                warnings.append(f"{info.path}: YAML error ({type(exc).__name__})")
                continue
            if parsed is not None:
                workflows.append(parsed)
        composite_actions = sorted(
            f.path
            for f in files
            if f.path.startswith(".github/actions/") and f.name in {"action.yml", "action.yaml"}
        )
        other_ci = sorted(
            {provider for path, provider in OTHER_CI_FILES.items() if ctx.exists(path)}
        )
        dependabot = None
        for candidate in (".github/dependabot.yml", ".github/dependabot.yaml"):
            if ctx.exists(candidate):
                dependabot = _parse_dependabot(ctx.read(candidate))
                break
        renovate_files = [
            f.path
            for f in files
            if f.depth <= 1
            and (
                f.name
                in {
                    "renovate.json",
                    "renovate.json5",
                    ".renovaterc",
                    ".renovaterc.json",
                    ".renovaterc.json5",
                }
                or f.path == ".github/renovate.json"
            )
        ]
        renovate: dict[str, Any] | None = None
        if renovate_files:
            renovate = {"path": renovate_files[0], "extends": []}
            try:
                loaded = json.loads(ctx.read(renovate_files[0]))
                if isinstance(loaded, dict) and isinstance(loaded.get("extends"), list):
                    renovate["extends"] = [str(e) for e in loaded["extends"]][:10]
            except (ValueError, RecursionError, MemoryError):
                pass

        action_index: dict[str, dict[str, Any]] = {}
        for wf in workflows:
            for action in wf["actions"]:
                if action["kind"] != "marketplace":
                    continue
                entry = action_index.setdefault(
                    action["action"], {"refs": set(), "count": 0, "pinned_sha": False}
                )
                entry["count"] += 1
                entry["refs"].add(action.get("version_comment") or action["ref"] or "")
                entry["pinned_sha"] = entry["pinned_sha"] or action["pinned_sha"]
        actions_summary = {
            name: {"refs": sorted(v["refs"]), "count": v["count"], "pinned_sha": v["pinned_sha"]}
            for name, v in sorted(action_index.items())
        }
        marketplace = [a for wf in workflows for a in wf["actions"] if a["kind"] == "marketplace"]
        pinned_ratio = (
            round(sum(1 for a in marketplace if a["pinned_sha"]) / len(marketplace), 2)
            if marketplace
            else None
        )
        used_actions = set(action_index)
        release = any(
            "release" in wf["triggers"] or ("tags" in wf["trigger_details"].get("push", {}))
            for wf in workflows
        ) or bool(used_actions & RELEASE_ACTIONS)
        features = {
            "provider": "github-actions" if workflows else (other_ci[0] if other_ci else None),
            "workflows": len(workflows),
            "cache": any(wf["cache"] for wf in workflows),
            "matrix": any(wf["matrix"] for wf in workflows),
            "concurrency": any(wf["concurrency"] for wf in workflows),
            "permissions_top_level": any(wf["permissions"] is not None for wf in workflows),
            "permissions_per_job": any(wf["job_permissions"] for wf in workflows),
            "timeouts": any(wf["timeouts"] for wf in workflows),
            "reusable_workflows": any(wf["reusable"] for wf in workflows),
            "calls_reusable_workflows": any(wf["reusable_calls"] for wf in workflows),
            "composite_actions": len(composite_actions),
            "schedule": any("schedule" in wf["triggers"] for wf in workflows),
            "workflow_dispatch": any("workflow_dispatch" in wf["triggers"] for wf in workflows),
            "release_automation": release,
            "codeql": bool(used_actions & CODEQL_ACTIONS),
            "security_scanning": sorted(used_actions & SECURITY_ACTIONS),
            "actions_sha_pinned_ratio": pinned_ratio,
            "windows_runner": any("windows" in r for wf in workflows for r in wf["runners"]),
            "macos_runner": any("macos" in r for wf in workflows for r in wf["runners"]),
            "tools": sorted({t for wf in workflows for t in wf["tools"]}),
            "coverage_upload": next(
                (wf["coverage"]["upload"] for wf in workflows if wf["coverage"]["upload"]), None
            ),
            "coverage_flags": sorted({f for wf in workflows for f in wf["coverage"]["flags"]}),
            "secrets": sorted({s for wf in workflows for s in wf["secrets"]}),
            "pipe_to_shell_steps": sum(wf["pipe_to_shell"] for wf in workflows),
            "dependabot": dependabot is not None,
            "renovate": renovate is not None,
            "other_ci": other_ci,
        }
        if features["pipe_to_shell_steps"]:
            warnings.append("workflow steps pipe downloads into a shell")
        data: dict[str, Any] = {
            "features": features,
            "workflows": workflows,
            "actions": actions_summary,
            "composite_actions": composite_actions,
            "dependabot": dependabot,
            "renovate": renovate,
        }
        return MinerResult(self.name, data, doc=self._doc(ctx, data), warnings=warnings)

    def _doc(self, ctx: MineContext, data: dict[str, Any]) -> MdDoc:
        doc = MdDoc(f"CI: {ctx.display_label}", source=ctx.source_line())
        features = data["features"]
        summary = doc.section("Summary", priority=1)
        if not data["workflows"] and not features["other_ci"]:
            summary.para("No CI configuration found.")
        summary.kv(
            [
                ("Provider", features["provider"] or "none"),
                ("Workflows", features["workflows"]),
                ("Cache", features["cache"]),
                ("Matrix builds", features["matrix"]),
                ("Concurrency groups", features["concurrency"]),
                (
                    "Permissions declared",
                    features["permissions_top_level"] or features["permissions_per_job"],
                ),
                ("Job timeouts", features["timeouts"]),
                (
                    "Reusable workflows",
                    features["reusable_workflows"] or features["calls_reusable_workflows"],
                ),
                ("Composite actions", features["composite_actions"]),
                ("Scheduled runs", features["schedule"]),
                ("Release automation", features["release_automation"]),
                ("CodeQL", features["codeql"]),
                ("Security scanning", ", ".join(features["security_scanning"]) or "none"),
                (
                    "Actions pinned to SHA",
                    features["actions_sha_pinned_ratio"]
                    if features["actions_sha_pinned_ratio"] is not None
                    else "n/a",
                ),
                (
                    "Runners",
                    "windows "
                    + ("yes" if features["windows_runner"] else "no")
                    + ", macos "
                    + ("yes" if features["macos_runner"] else "no"),
                ),
                ("Tools run in CI", ", ".join(features["tools"]) or "none detected"),
                (
                    "Dependabot / Renovate",
                    (
                        f"{'yes' if features['dependabot'] else 'no'} / "
                        f"{'yes' if features['renovate'] else 'no'}"
                    ),
                ),
                ("Other CI systems", ", ".join(features["other_ci"]) or "none"),
            ]
        )
        # Every name below is the prey's choice and passes the instruction gate; ci.json keeps it.
        if data["workflows"]:
            table = doc.section("Workflows", priority=1)
            table.table(
                ["Workflow", "Triggers", "Jobs", "Matrix", "Cache", "Permissions", "Concurrency"],
                (
                    [
                        safe_name(wf["name"], "workflow"),
                        ", ".join(safe_name(t, "trigger") for t in wf["triggers"]),
                        len(wf["jobs"]),
                        wf["matrix"],
                        wf["cache"],
                        "top"
                        if wf["permissions"] is not None
                        else ("job" if wf["job_permissions"] else "no"),
                        bool(wf["concurrency"]),
                    ]
                    for wf in data["workflows"]
                ),
                max_rows=25,
            )
            jobs = doc.section("Jobs", priority=3)
            jobs.table(
                ["Workflow", "Job", "Runs on", "Matrix", "Steps", "Timeout"],
                (
                    [
                        safe_name(wf["name"], "workflow"),
                        safe_name(job["name"] or job["id"], "job"),
                        safe_name(job["runs_on"], "runner"),
                        ", ".join(
                            f"{k}x{v if v is not None else '?'}"
                            for k, v in job["matrix"]["axes"].items()
                        )
                        if job["matrix"] and "axes" in job["matrix"]
                        else "",
                        job["steps"],
                        job["timeout_minutes"] or "",
                    ]
                    for wf in data["workflows"]
                    for job in wf["jobs"]
                ),
                max_rows=40,
            )
            actions = doc.section("Actions used", priority=2)
            actions.table(
                ["Action", "Refs", "Uses", "SHA pinned"],
                (
                    [
                        safe_name(name, "action"),
                        ", ".join(safe_name(ref, "ref") for ref in info["refs"]),
                        info["count"],
                        info["pinned_sha"],
                    ]
                    for name, info in data["actions"].items()
                ),
                max_rows=40,
            )
            if features["secrets"]:
                secrets = doc.section("Secrets referenced (names only)", priority=4)
                secrets.bullets(features["secrets"], max_items=20)
        if data["dependabot"]:
            bots = doc.section("Dependency updates", priority=3)
            bots.bullets(
                (
                    safe_name(
                        f"dependabot: {u['ecosystem']} in {u['directory']} "
                        f"({u['interval'] or 'n/a'})"
                        + (f", groups: {', '.join(u['groups'])}" if u["groups"] else ""),
                        "update",
                    )
                    for u in data["dependabot"]["updates"]
                ),
                max_items=15,
            )
        if data["renovate"]:
            bots = doc.section("Renovate", priority=3)
            extends = (
                ", ".join(safe_name(preset, "preset") for preset in data["renovate"]["extends"])
                or "default"
            )
            bots.bullets([f"{data['renovate']['path']}: extends {extends}"])
        return doc
