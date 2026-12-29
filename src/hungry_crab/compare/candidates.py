"""Turn two digests (prey and maw) into candidate nutrients. Facts only, no judgment."""

from __future__ import annotations

import fnmatch
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..digest import (
    DigestResult,
    failed_miners,
    read_admitted_inventory,
    read_admitted_json,
    worktree_fingerprint,
)
from ..errors import CrabError
from ..fetch.bounded import run_bounded
from ..fetch.git import SAFE_CONFIG, GitRunner, git_env, git_executable
from ..fs import is_ignored, is_link_stat, read_text
from ..licensing.origin import ContentOrigin
from ..miners.ci_tools import LINT_TOOLS, TEST_TOOLS
from ..miners.inventory import BUILD_OUTPUT_DIRS, CORPUS_DIRS, VENDORED_DIRS
from ..nutrients import Candidate, Evidence, slugify
from ..safety import is_suspicious, safe_name
from ..typeutil import as_dict, as_list
from .rules import NOTABLE_DEPS, TEST_KIND_TRAITS, TOOL_ECOSYSTEM, TRAIT_RULES, TraitRule

MIN_CLUSTER = 5
MAX_ISSUE_CLUSTERS = 3
MAX_TOP_ISSUES = 3

# How far ahead a prey's skills corpus must be before reading it is worth a card, in absolute
# count and as a multiple of the maw's.
MIN_SKILL_LEAD = 5
SKILL_LEAD_RATIO = 3

# Tools a maw uses through a config file rather than a pinned dependency. Without this the
# dependency diff proposes pre-commit to a repository whose .pre-commit-config.yaml is right
# there in the root.
TRAIT_IMPLIES_PACKAGE: dict[str, str] = {
    "has_precommit": "pre-commit",
    "has_husky": "husky",
    "has_commitlint": "commitlint",
    "has_renovate": "renovate",
    "coverage_configured": "pytest-cov",
    "has_benchmarks": "pytest-benchmark",
}

# A dependency that only exists to implement a nutrient already proposed as a trait. Proposing
# both puts the same change on the menu twice.
PACKAGE_IMPLEMENTS_KEY: dict[str, str] = {
    "pytest-cov": "tests.coverage",
    "coverage": "tests.coverage",
    "pre-commit": "tooling.pre-commit",
    "husky": "tooling.git-hooks",
    "hypothesis": "tests.property",
    "fast-check": "tests.property",
    "pytest-benchmark": "tests.bench",
    "syrupy": "tests.snapshot",
    # Names are matched case-insensitively against each ecosystem's notable dependencies.
    "@playwright/test": "tests.e2e",
    "coverlet.collector": "tests.coverage",
    "benchmarkdotnet": "tests.bench",
    "verify.xunit": "tests.snapshot",
    "fscheck": "tests.property",
    "criterion": "tests.bench",
    "proptest": "tests.property",
    "insta": "tests.snapshot",
    "mutmut": "tests.mutation",
}

_DIGEST_FILES = {
    "inventory": "inventory.json",
    "traits": "traits.json",
    "deps": "deps.json",
    "history": "history.json",
    "testing": "tests.json",
    "ci": "ci.json",
    "docs": "docs.json",
    "ai": "ai.json",
    "license": "license.json",
    "issues": "issues.json",
    "architecture": "architecture.json",
    "signals": "signals.json",
    "manifest": "manifest.json",
}


def _load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(read_text(path, limit=50_000_000))
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


@dataclass
class Side:
    """One digest, loaded. ``root`` is the working tree (for evidence), when available."""

    label: str
    sha: str
    url: str | None
    root: Path | None
    traits: dict[str, Any] = field(default_factory=dict)
    deps: dict[str, Any] = field(default_factory=dict)
    history: dict[str, Any] = field(default_factory=dict)
    testing: dict[str, Any] = field(default_factory=dict)
    ci: dict[str, Any] = field(default_factory=dict)
    docs: dict[str, Any] = field(default_factory=dict)
    ai: dict[str, Any] = field(default_factory=dict)
    license: dict[str, Any] = field(default_factory=dict)
    issues: dict[str, Any] = field(default_factory=dict)
    architecture: dict[str, Any] = field(default_factory=dict)
    signals: dict[str, Any] = field(default_factory=dict)
    manifest: dict[str, Any] = field(default_factory=dict)
    inventory: dict[str, Any] = field(default_factory=dict)
    _admitted_paths: frozenset[str] | None = field(default=None, repr=False)

    @classmethod
    def load(
        cls, digest_dir: Path, *, root: Path | None = None, objects: Path | None = None
    ) -> Side:
        data = {name: _load(digest_dir / file_name) for name, file_name in _DIGEST_FILES.items()}
        manifest = data["manifest"]
        prey = as_dict(manifest.get("prey"))
        recorded_root = prey.get("root")
        if objects is not None:
            existing = data["inventory"].get("evidence_files")
            paths = _snapshot_files(
                objects,
                str(prey.get("sha", "")),
                manifest,
                include_corpus=isinstance(existing, list),
            )
            if isinstance(existing, list) and not set(existing) <= set(paths):
                raise CrabError(
                    "digest file evidence is inconsistent with the immutable Git snapshot"
                )
            data["inventory"]["evidence_files"] = paths if existing is None else existing
            data["inventory"]["evidence_source"] = "git-snapshot"
        side_root = root
        if side_root is None and isinstance(recorded_root, str) and Path(recorded_root).is_dir():
            side_root = Path(recorded_root)
        if side_root is not None:
            git = GitRunner(side_root)
            top = git.try_run("rev-parse", "--show-toplevel")
            sha = git.try_run("--no-replace-objects", "rev-parse", "HEAD")
            if (
                not top
                or Path(top.strip()).resolve() != side_root.resolve()
                or not sha
                or sha.strip() != prey.get("sha")
                or prey.get("worktree") not in {"clean", ""}
                or worktree_fingerprint(git, side_root) != "clean"
            ):
                side_root = None
        return cls._from_data(digest_dir, data, side_root)

    @classmethod
    def load_admitted(cls, result: DigestResult) -> Side:
        """Load a private admitted digest without treating its root hint as a capability.

        This binds the selected inventory and producer JSON consumed by Compare.
        The caller must retain the original producer result, validate admission,
        and own the private digest output scope. Final publication requires its
        separate integrity gates.
        """
        inventory = read_admitted_inventory(result)
        paths = inventory.get("evidence_files")
        lines = inventory.get("evidence_lines")
        if (
            not isinstance(paths, list)
            or any(not isinstance(path, str) or not _evidence_path(path) for path in paths)
            or len(paths) != len(set(paths))
            or not isinstance(lines, dict)
            or set(lines) != set(paths)
            or any(type(count) is not int or count < 0 for count in lines.values())
        ):
            raise CrabError("admitted inventory has invalid selected evidence")
        data = {
            name: read_admitted_json(result, file_name)
            for name, file_name in _DIGEST_FILES.items()
            if name not in {"inventory", "manifest"}
        }
        data["inventory"] = inventory
        data["manifest"] = result.manifest
        side = cls._from_data(result.out_dir, data, None)
        side._admitted_paths = frozenset(paths)
        return side

    @classmethod
    def _from_data(
        cls, digest_dir: Path, data: dict[str, dict[str, Any]], side_root: Path | None
    ) -> Side:
        manifest = data["manifest"]
        prey = as_dict(manifest.get("prey"))
        traits = as_dict(data["traits"].get("traits"))
        return cls(
            label=str(prey.get("label") or digest_dir.parent.name),
            sha=str(prey.get("sha") or ""),
            url=prey.get("url") if isinstance(prey.get("url"), str) else None,
            root=side_root,
            traits=traits,
            deps=data["deps"],
            history=data["history"],
            testing=data["testing"],
            ci=data["ci"],
            docs=data["docs"],
            ai=data["ai"],
            license=data["license"],
            issues=data["issues"],
            architecture=data["architecture"],
            signals=data["signals"],
            manifest=manifest,
            inventory=data["inventory"],
        )

    @property
    def short_sha(self) -> str:
        return self.sha[:7]

    @property
    def failed_miners(self) -> list[str]:
        """Producers that raised while this digest was made.

        ``_load`` turns a missing file into ``{}``, so a miner that crashed and a repository
        that genuinely has nothing to say are the same empty mapping by the time a candidate
        builder sees them. The manifest is the only place the difference survives.
        """
        return failed_miners(self.manifest)

    @property
    def ecosystems(self) -> set[str]:
        return {str(e) for e in as_list(self.traits.get("ecosystems"))}

    @property
    def compatible_ecosystems(self) -> set[str]:
        return self.ecosystems | {str(e) for e in as_list(self.traits.get("runtime_ecosystems"))}

    @property
    def spdx(self) -> str | None:
        value = self.license.get("spdx")
        return value if isinstance(value, str) else None

    def trait(self, name: str) -> Any:
        return self.traits.get(name)

    def blob_url(self, path: str) -> str | None:
        if self.url and self.sha and not self.sha.startswith("nogit-"):
            segment = "/-/blob/" if self.url.startswith("https://gitlab.com/") else "/blob/"
            return f"{self.url}{segment}{self.sha}/{quote(path, safe='/')}"
        return None

    def evidence(self, path: str, note: str = "") -> Evidence:
        if self._admitted_paths is not None and path not in self._admitted_paths:
            raise CrabError("file evidence is outside the admitted inventory")
        return Evidence(path=path, url=self.blob_url(path), note=note)

    def find_files(self, pattern: str, *, limit: int = 3) -> list[str]:
        """Existing files in the working tree matching a glob, POSIX-relative."""
        inventory = self.inventory.get("evidence_files")
        if isinstance(inventory, list):
            paths = sorted({p for p in inventory if isinstance(p, str) and _evidence_path(p)})
            return [p for p in paths if _match_evidence_path(p, pattern)][:limit]
        if self.root is None:
            return []
        root = self.root
        try:
            matches = sorted(
                p for p in root.glob(pattern) if p.is_file() and _within_own_tree(root, p)
            )
        except (OSError, ValueError):
            return []
        return [p.relative_to(root).as_posix() for p in matches[:limit]]

    @property
    def evidence_capability(self) -> str:
        if isinstance(self.inventory.get("evidence_files"), list):
            source = str(self.inventory.get("evidence_source", "inventory"))
            return (
                source
                if as_dict(self.inventory.get("coverage")).get("healthy") is True
                else f"partial-{source}"
            )
        return "verified-working-tree" if self.root is not None else "unavailable"


def _evidence_path(path: str) -> bool:
    return bool(path) and not any(
        part in {"", ".", "..", ".git"}
        or ":" in part
        or "\\" in part
        or any(ord(c) < 32 for c in part)
        for part in path.split("/")
    )


def _match_evidence_path(path: str, pattern: str) -> bool:
    # POSIX component semantics on every runner, including zero-directory '**'.
    parts, patterns = path.split("/"), pattern.split("/")
    pending = [(0, 0)]
    seen: set[tuple[int, int]] = set()
    while pending:
        pi, si = pending.pop()
        if (pi, si) in seen:
            continue
        seen.add((pi, si))
        if pi == len(patterns):
            if si == len(parts):
                return True
            continue
        if patterns[pi] == "**":
            pending.append((pi + 1, si))
            if si < len(parts):
                pending.append((pi, si + 1))
        elif si < len(parts) and fnmatch.fnmatchcase(parts[si], patterns[pi]):
            pending.append((pi + 1, si + 1))
    return False


def _snapshot_files(
    objects: Path, sha: str, manifest: dict[str, Any], *, include_corpus: bool = False
) -> list[str]:
    """Resolve regular files from an explicit immutable object store without a checkout."""
    if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha):
        raise CrabError("Git snapshot evidence requires a full immutable commit SHA")
    if as_dict(manifest.get("prey")).get("worktree") not in {None, "", "clean"}:
        raise CrabError("Git snapshot cannot establish evidence for a dirty working-tree digest")
    kind = run_bounded(
        [git_executable(), *SAFE_CONFIG, "--no-replace-objects", "cat-file", "-t", sha],
        cwd=str(objects),
        env=git_env(),
        timeout=30,
    )
    if kind.returncode or kind.stdout.strip() != b"commit":
        raise CrabError("immutable commit is unavailable in the selected Git object store")
    command = [
        git_executable(),
        *SAFE_CONFIG,
        "--no-replace-objects",
        "ls-tree",
        "-rz",
        "--full-tree",
        sha,
    ]
    result = run_bounded(command, cwd=str(objects), env=git_env(), timeout=30)
    if result.returncode:
        raise CrabError("immutable commit is unavailable in the selected Git object store")
    paths: list[str] = []
    ignores = [str(p) for p in as_list(manifest.get("ignore"))]
    # Explicit inventory evidence includes supporting corpus files. Validate
    # their existence, without broadening the legacy no-inventory fallback.
    excluded_dirs = VENDORED_DIRS | BUILD_OUTPUT_DIRS
    if not include_corpus:
        excluded_dirs |= CORPUS_DIRS
    for entry in result.stdout.decode("utf-8", errors="replace").split("\0"):
        meta, _, path = entry.partition("\t")
        if (
            meta.startswith(("100644 blob ", "100755 blob "))
            and _evidence_path(path)
            and not is_ignored(path, ignores)
            and not any(part in excluded_dirs for part in path.split("/")[:-1])
        ):
            paths.append(path)
        if len(paths) > 120_000:
            raise CrabError("Git snapshot file inventory exceeds the supported budget")
    return sorted(paths)


def _within_own_tree(root: Path, path: Path) -> bool:
    """Whether no component of ``path`` below ``root`` is a symlink or a junction.

    A glob descends through a linked directory, and the files behind it are not the tree's own.
    """
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        try:
            if is_link_stat(current.lstat()):
                return False
        except OSError:
            return False
    return True


def _truthy(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, int | float):
        return value > 0
    if isinstance(value, str | list | dict | tuple):
        return len(value) > 0
    return bool(value)


def _fmt(value: object) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "none"
    if isinstance(value, list):
        return ", ".join(str(v) for v in value[:8]) or "none"
    if isinstance(value, dict):
        return ", ".join(f"{k}: {v}" for k, v in list(value.items())[:8]) or "none"
    if isinstance(value, float):
        return f"{value:.2f}"
    return str(value)


class _Format(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return "?"


def _fill(template: str, traits: dict[str, Any]) -> str:
    values = _Format({key: _fmt(value) for key, value in traits.items()})
    return template.format_map(values)


def _workflow_evidence(prey: Side, feature: str) -> list[Evidence]:
    workflows = as_list(prey.ci.get("workflows"))
    found: list[Evidence] = []
    for workflow in workflows:
        wf = as_dict(workflow)
        if _workflow_has(wf, feature):
            found.append(prey.evidence(str(wf.get("path", "")), note=str(wf.get("name", ""))))
        if len(found) >= 3:
            break
    return found


def _workflow_has(wf: dict[str, Any], feature: str) -> bool:
    triggers = {str(t) for t in as_list(wf.get("triggers"))}
    tools = {str(t) for t in as_list(wf.get("tools"))}
    actions = {str(as_dict(a).get("action", "")) for a in as_list(wf.get("actions"))}
    runners = " ".join(str(r) for r in as_list(wf.get("runners"))).lower()
    name = f"{wf.get('name', '')} {wf.get('path', '')}".lower()
    if feature in ("cache", "matrix", "timeouts", "reusable"):
        return _truthy(wf.get(feature))
    if feature == "concurrency":
        return wf.get("concurrency") is not None
    if feature == "permissions":
        return wf.get("permissions") is not None or _truthy(wf.get("job_permissions"))
    if feature == "release":
        details = as_dict(wf.get("trigger_details"))
        return (
            "release" in triggers
            or "tags" in as_dict(details.get("push"))
            or "release" in name
            or "publish" in name
        )
    if feature in ("schedule", "workflow_dispatch"):
        return feature in triggers
    if feature in ("windows", "macos"):
        return feature in runners
    if feature == "codeql":
        return any(a.startswith("github/codeql-action") for a in actions)
    if feature == "security":
        return "codeql" in tools or any(
            a.startswith(("gitleaks/", "trufflesecurity/", "aquasecurity/", "ossf/", "snyk/"))
            for a in actions
        )
    if feature == "tests":
        return bool(tools & TEST_TOOLS)
    if feature == "lint":
        return bool(tools & LINT_TOOLS)
    return False


def _rule_evidence(rule: TraitRule, prey: Side) -> list[Evidence]:
    if rule.evidence.startswith("workflows:"):
        return _workflow_evidence(prey, rule.evidence.split(":", 1)[1])
    if rule.evidence.startswith("files:"):
        return [prey.evidence(path) for path in prey.find_files(rule.evidence.split(":", 1)[1])]
    return []


def uptake_kind(prey: Side, maw: Side, *, stack_bound: bool) -> str:
    if not stack_bound:
        return "same_stack"
    return "same_stack" if prey.compatible_ecosystems & maw.compatible_ecosystems else "other_stack"


def _lock_gap(prey: Side, maw: Side) -> bool:
    """Only suggest locking in the ecosystem actually managed on each side."""
    for lock in as_list(prey.deps.get("lockfiles")):
        eco = str(as_dict(lock).get("ecosystem"))
        policy = as_dict(as_dict(maw.deps.get("policies")).get(eco))
        if eco not in maw.ecosystems or policy.get("lockfiles"):
            continue
        if eco != "python":
            return True
        if (
            policy.get("runtime")
            and policy.get("pinned_ratio") != 1
            and not any(
                as_dict(m).get("hash_pins")
                for m in as_list(maw.deps.get("manifests"))
                if as_dict(m).get("ecosystem") == eco
            )
        ):
            return True
    return False


def trait_rule_candidates(prey: Side, maw: Side) -> list[Candidate]:
    out: list[Candidate] = []
    for rule in TRAIT_RULES:
        prey_value = prey.trait(rule.trait)
        maw_value = maw.trait(rule.trait)
        if rule.trait in {"ci_runs_tests", "ci_runs_lint"} and maw_value is None:
            continue  # Unresolved script evidence is unknown, not a proven missing step.
        if rule.key == "docs.directory":
            # Preserve the stable nutrient id while treating a wiki as documentation too.
            prey_value = prey_value or prey.trait("has_wiki")
            maw_value = maw_value or maw.trait("has_wiki") or maw.trait("has_docs_site")
        if not _truthy(prey_value) or _truthy(maw_value):
            continue
        if any(not _truthy(maw.trait(name)) for name in rule.needs_maw):
            continue
        if rule.stack_bound and not (prey.compatible_ecosystems & maw.compatible_ecosystems):
            continue
        if rule.key == "tooling.lockfile" and not _lock_gap(prey, maw):
            # A runtime inferred from standalone scripts is not a package manager.
            continue
        out.append(
            Candidate(
                category=rule.category,
                origin=ContentOrigin.LICENSED.value,
                key=rule.key,
                title=(
                    "Add structured documentation"
                    if rule.key == "docs.directory"
                    and prey.trait("has_wiki")
                    and not prey.trait("docs_dir")
                    else rule.title
                ),
                what=(
                    f"{prey.label} documents {prey.trait('wiki_pages')} wiki pages"
                    if rule.key == "docs.directory" and not prey.trait("docs_dir")
                    else f"{prey.label} {_fill(rule.what, prey.traits)}"
                ),
                prey_state=_fmt(prey_value),
                maw_state=_fmt(maw_value),
                serve_as=rule.serve_as,
                effort=rule.effort,
                risk=rule.risk,
                value=rule.value,
                evidence=_rule_evidence(rule, prey),
                tags=[rule.trait],
            )
        )
    return out


def tool_candidates(prey: Side, maw: Side) -> list[Candidate]:
    out: list[Candidate] = []
    for kind, title in (
        ("linters", "Adopt the linter {tool}"),
        ("formatters", "Adopt the formatter {tool}"),
        ("type_checkers", "Adopt the type checker {tool}"),
    ):
        prey_tools = {str(t) for t in as_list(prey.trait(kind))}
        maw_tools = {str(t) for t in as_list(maw.trait(kind))}
        if maw_tools:
            # The maw already has a tool of this kind, so the prey's is an alternative, not a
            # gap. Swapping mypy for ty is a decision, not a nutrient, and proposing it buries
            # the candidates that fill an actual hole.
            continue
        for tool in sorted(prey_tools):
            ecosystem = TOOL_ECOSYSTEM.get(tool)
            if ecosystem is None or ecosystem not in maw.compatible_ecosystems:
                continue
            out.append(
                Candidate(
                    category="tooling",
                    origin=ContentOrigin.LICENSED.value,
                    key=f"tooling.{kind[:-1] if kind.endswith('s') else kind}.{slugify(tool)}",
                    title=title.format(tool=tool),
                    what=f"{prey.label} uses {tool} ({kind.replace('_', ' ')})",
                    prey_state=", ".join(sorted(prey_tools)),
                    maw_state="none",
                    serve_as="pr",
                    effort="M" if kind == "type_checkers" else "S",
                    risk="low",
                    value=0.7,
                    tags=[kind, tool],
                )
            )
    prey_strict = prey.trait("typescript_strict")
    maw_strict = maw.trait("typescript_strict")
    if prey_strict is True and maw_strict is False:
        out.append(
            Candidate(
                category="tooling",
                origin=ContentOrigin.LICENSED.value,
                key="tooling.typescript-strict",
                title="Enable TypeScript strict mode",
                what=f"{prey.label} compiles with strict: true",
                prey_state="strict",
                maw_state="not strict",
                serve_as="pr",
                effort="M",
                risk="medium",
                value=0.6,
                evidence=[prey.evidence("tsconfig.json")],
                tags=["typescript_strict"],
            )
        )
    task_runners = ("has_makefile", "has_justfile", "has_taskfile")
    if any(_truthy(prey.trait(t)) for t in task_runners) and not any(
        _truthy(maw.trait(t)) for t in task_runners
    ):
        which = [t.removeprefix("has_") for t in task_runners if _truthy(prey.trait(t))]
        out.append(
            Candidate(
                category="tooling",
                origin=ContentOrigin.LICENSED.value,
                key="tooling.task-runner",
                title="Add a task runner for common commands",
                what=f"{prey.label} uses {', '.join(which)}",
                prey_state=", ".join(which),
                maw_state="none",
                serve_as="issue",
                effort="S",
                risk="low",
                value=0.4,
                tags=list(which),
            )
        )
    pins = {
        "has_nvmrc": ("npm", "tooling.node-version-file", "Pin the Node version with .nvmrc"),
        "has_python_version_file": (
            "python", "tooling.python-version-file", "Pin the Python version with .python-version"
        ),
        "has_tool_versions": ("*", "tooling.tool-versions", "Pin tool versions with mise or asdf"),
    }  # fmt: skip
    for trait, (ecosystem, key, title) in pins.items():
        if not _truthy(prey.trait(trait)) or _truthy(maw.trait(trait)):
            continue
        if ecosystem != "*" and ecosystem not in maw.compatible_ecosystems:
            continue
        out.append(
            Candidate(
                category="tooling",
                origin=ContentOrigin.LICENSED.value,
                key=key,
                title=title,
                what=f"{prey.label} pins its runtime version ({trait.removeprefix('has_')})",
                prey_state="yes",
                maw_state="no",
                serve_as="pr",
                effort="S",
                risk="low",
                value=0.4,
                tags=[trait],
            )
        )
    return out


def ai_config_candidates(prey: Side, maw: Side) -> list[Candidate]:
    """Counts, not booleans.

    Every other `ai-config` rule asks whether the maw has the file at all, so a maw that
    ships three skills learns nothing from a corpus of twenty. Eating `anthropics/skills`
    produced no `ai-config` candidate at all, which is the opposite of why one would eat it.
    """
    out: list[Candidate] = []
    prey_skills = prey.trait("skills_count")
    maw_skills = maw.trait("skills_count")
    if (
        isinstance(prey_skills, int)
        and isinstance(maw_skills, int)
        and maw_skills > 0
        and prey_skills - maw_skills >= MIN_SKILL_LEAD
        and prey_skills >= maw_skills * SKILL_LEAD_RATIO
    ):
        out.append(
            Candidate(
                category="ai-config",
                origin=ContentOrigin.LICENSED.value,
                key="ai-config.skills-corpus",
                title=f"Measure your {maw_skills} skills against {prey.label}'s {prey_skills}",
                what=(
                    f"{prey.label} ships {prey_skills} skills where this repository ships "
                    f"{maw_skills}: a corpus wide enough to show what a SKILL.md is expected "
                    "to carry, and where yours are thin"
                ),
                prey_state=f"{prey_skills} skills",
                maw_state=f"{maw_skills} skills",
                serve_as="idea",
                effort="M",
                risk="low",
                value=0.6,
                evidence=[prey.evidence(p) for p in prey.find_files("skills/*/SKILL.md", limit=3)],
                tags=["skills_count"],
            )
        )
    return out


def readme_candidates(prey: Side, maw: Side) -> list[Candidate]:
    if not _truthy(maw.trait("has_readme")) or not _truthy(prey.trait("has_readme")):
        return []
    prey_sections = {str(s) for s in as_list(prey.trait("readme_sections"))}
    maw_sections = {str(s) for s in as_list(maw.trait("readme_sections"))}
    if maw.trait("has_changelog"):
        maw_sections.add("changelog")
    if not maw.ecosystems:
        prey_sections.discard("install")
    missing = sorted(prey_sections - maw_sections)
    out: list[Candidate] = []
    if len(missing) >= 2:
        out.append(
            Candidate(
                category="hygiene",
                origin=ContentOrigin.LICENSED.value,
                key="hygiene.readme-sections",
                title=f"Check README headings for {', '.join(missing)}",
                what="Check first-use routes. Heading differences alone do not establish a gap.",
                prey_state=", ".join(sorted(prey_sections)),
                maw_state=", ".join(sorted(maw_sections)) or "none",
                serve_as="idea",
                effort="S",
                risk="low",
                value=0.5,
                evidence=[prey.evidence(path) for path in prey.find_files("README*", limit=1)],
                tags=missing,
            )
        )
    prey_badges = prey.trait("readme_badges")
    if (
        isinstance(prey_badges, int)
        and prey_badges >= 2
        and not _truthy(maw.trait("readme_badges"))
    ):
        out.append(
            Candidate(
                category="hygiene",
                origin=ContentOrigin.LICENSED.value,
                key="hygiene.readme-badges",
                title="README: add status badges",
                what=f"{prey.label}'s README shows {prey_badges} badges",
                prey_state=str(prey_badges),
                maw_state="0",
                serve_as="pr",
                effort="S",
                risk="low",
                value=0.3,
                tags=["readme_badges"],
            )
        )
    return out


def test_candidates(prey: Side, maw: Side) -> list[Candidate]:
    out: list[Candidate] = []
    if not _truthy(maw.trait("has_tests")):
        return out
    frameworks = as_dict(prey.testing.get("frameworks"))
    same_stack = bool(prey.compatible_ecosystems & maw.compatible_ecosystems)
    for trait, (kind, effort, title) in TEST_KIND_TRAITS.items():
        if not _truthy(prey.trait(trait)) or _truthy(maw.trait(trait)):
            continue
        used = sorted(name for name, k in frameworks.items() if k == kind)
        out.append(
            Candidate(
                category="tests",
                origin=ContentOrigin.LICENSED.value,
                key=f"tests.{kind}",
                title=title,
                what=f"{prey.label} has {kind} tests" + (f" ({', '.join(used)})" if used else ""),
                prey_state="yes",
                maw_state="no",
                serve_as="issue",
                effort=effort,
                risk="medium" if kind in ("e2e", "mutation") else "low",
                value=0.7 if kind in ("e2e", "property", "integration") else 0.5,
                uptake_kind="same_stack" if same_stack else "other_stack",
                tags=[trait, *used],
            )
        )
    prey_threshold = prey.trait("coverage_threshold")
    if (
        type(prey_threshold) is int
        and 0 < prey_threshold <= 100
        and _truthy(maw.trait("coverage_configured"))
        and not _truthy(maw.trait("coverage_threshold"))
    ):
        witness = as_dict(as_dict(prey.testing.get("coverage")).get("minimum_observation"))
        path = witness.get("path")
        observed = (
            isinstance(path, str)
            and path in as_list(prey.inventory.get("evidence_files"))
            and type(witness.get("line")) is int
            and witness["line"] > 0
            and witness.get("signal") in ("coverage-minimum-setting", "coverage-minimum-command")
        )
        scope = (
            "pytest command flag"
            if witness.get("signal") == "coverage-minimum-command"
            else "coverage configuration"
        )
        out.append(
            Candidate(
                category="tests",
                origin=ContentOrigin.LICENSED.value,
                key="tests.coverage-threshold",
                title=f"Review a possible {prey_threshold}% coverage minimum",
                what=(
                    f"{prey.label} has a {prey_threshold}% value in a {scope}. "
                    "Verify its scope and whether CI enforces it."
                    if observed
                    else f"Unverified {prey_threshold}% coverage lead. Check the active setting "
                    "and command before proposing a minimum."
                ),
                prey_state=f"{prey_threshold}% ({scope if observed else 'unverified'})",
                maw_state="coverage signal, no minimum observed",
                evidence=[prey.evidence(str(path))] if observed else [],
                trace={"minimum_observation": witness} if observed else {},
                serve_as="pr",
                effort="S",
                risk="low",
                value=0.6,
                tags=["coverage_threshold"],
            )
        )
    return out


def commit_candidates(prey: Side, maw: Side) -> list[Candidate]:
    out: list[Candidate] = []
    maw_commits = maw.trait("commits")
    if not isinstance(maw_commits, int) or maw_commits < 10:
        return out
    prey_ratio = prey.trait("conventional_commits_ratio")
    maw_ratio = maw.trait("conventional_commits_ratio")
    if (
        isinstance(prey_ratio, float)
        and prey_ratio >= 0.7
        and isinstance(maw_ratio, float)
        and maw_ratio < 0.4
    ):
        out.append(
            Candidate(
                category="hygiene",
                origin=ContentOrigin.LICENSED.value,
                key="hygiene.conventional-commits",
                title="Adopt Conventional Commits",
                what=f"{prey.label} writes {prey_ratio * 100:.0f}% conventional commit subjects",
                prey_state=f"{prey_ratio * 100:.0f}%",
                maw_state=f"{maw_ratio * 100:.0f}%",
                serve_as="issue",
                effort="S",
                risk="low",
                value=0.6,
                tags=["conventional_commits_ratio"],
            )
        )
    if _truthy(prey.trait("semver_tags")) and not _truthy(maw.trait("semver_tags")):
        latest = prey.trait("latest_tag")
        out.append(
            Candidate(
                category="hygiene",
                origin=ContentOrigin.LICENSED.value,
                key="hygiene.semver-tags",
                title="Tag releases with semantic versions",
                what=(
                    f"{prey.label} tags releases ({prey.trait('tag_count')} tags, latest {latest})"
                ),
                prey_state=str(latest),
                maw_state="no semver tags",
                serve_as="issue",
                effort="S",
                risk="low",
                value=0.5,
                tags=["semver_tags"],
            )
        )
    return out


def changelog_candidates(prey: Side, maw: Side) -> list[Candidate]:
    structured = {
        "keep-a-changelog",
        "conventional-changelog",
        "towncrier",
        "changesets",
        "git-cliff",
    }
    prey_format = prey.trait("changelog_format")
    maw_format = maw.trait("changelog_format")
    if (
        isinstance(prey_format, str)
        and prey_format in structured
        and isinstance(maw_format, str)
        and maw_format not in structured
    ):
        return [
            Candidate(
                category="hygiene",
                origin=ContentOrigin.LICENSED.value,
                key="hygiene.changelog-format",
                title=f"Structure the changelog ({prey_format})",
                what=f"{prey.label} keeps a {prey_format} changelog",
                prey_state=prey_format,
                maw_state=maw_format,
                serve_as="issue",
                effort="S",
                risk="low",
                value=0.4,
                evidence=[prey.evidence(p) for p in prey.find_files("CHANGELOG*", limit=1)],
                tags=["changelog_format"],
            )
        ]
    return []


def deps_candidates(prey: Side, maw: Side) -> tuple[list[Candidate], dict[str, list[str]]]:
    """Notable dependencies get their own card; everything else is one grouped idea card."""
    out: list[Candidate] = []
    only_in_prey: dict[str, list[str]] = {}
    prey_packages = [as_dict(p) for p in as_list(prey.deps.get("packages"))]
    maw_names = {
        (str(p.get("ecosystem")), str(p.get("name")).lower())
        for p in (as_dict(x) for x in as_list(maw.deps.get("packages")))
    }
    maw_tools = {
        str(t).lower()
        for kind in ("linters", "formatters", "type_checkers", "test_frameworks")
        for t in as_list(maw.trait(kind))
    }
    # A tool configured by a file rather than pinned as a dependency is still in use here.
    maw_tools |= {
        package for trait, package in TRAIT_IMPLIES_PACKAGE.items() if _truthy(maw.trait(trait))
    }
    for ecosystem in sorted(prey.ecosystems & maw.ecosystems):
        names = sorted(
            {
                str(p.get("name"))
                for p in prey_packages
                if p.get("ecosystem") == ecosystem
                and p.get("kind") not in ("central", "indirect")
                and (ecosystem, str(p.get("name")).lower()) not in maw_names
            }
        )
        if not names:
            continue
        only_in_prey[ecosystem] = names
        notable = NOTABLE_DEPS.get(ecosystem, {})
        # NuGet package IDs are case-insensitive, but PackageReference preserves manifest
        # spelling. Match against the canonical notable table without changing card text.
        if ecosystem == "dotnet":
            notable = {package.casefold(): description for package, description in notable.items()}
        rest: list[str] = []
        for name in names:
            description = notable.get(name.casefold() if ecosystem == "dotnet" else name)
            if description is None or name.lower() in maw_tools:
                rest.append(name)
                continue
            out.append(
                Candidate(
                    category="deps",
                    origin=ContentOrigin.LICENSED.value,
                    key=f"deps.{ecosystem}.{slugify(name)}",
                    title=f"Consider {name} ({description})",
                    what=f"{prey.label} depends on {name}: {description}",
                    prey_state=name,
                    maw_state="not used",
                    serve_as="issue",
                    effort="S",
                    risk="low",
                    value=0.5,
                    tags=[ecosystem, name],
                )
            )
        if rest:
            shown = set(rest[:30])
            manifests = sorted(
                {
                    p["manifest"]
                    for p in prey_packages
                    if p.get("ecosystem") == ecosystem
                    and p.get("kind") not in ("central", "indirect")
                    and p.get("name") in shown
                    and isinstance(p.get("manifest"), str)
                }
            )
            out.append(
                Candidate(
                    category="deps",
                    origin=ContentOrigin.LICENSED.value,
                    key=f"deps.{ecosystem}.others",
                    title=f"{len(rest)} {ecosystem} dependencies the prey uses and you do not",
                    what=f"{prey.label} also uses: {', '.join(rest[:30])}"
                    + (" ..." if len(rest) > 30 else ""),
                    prey_state=f"{len(rest)} packages",
                    maw_state="not used",
                    serve_as="idea",
                    effort="M",
                    risk="low",
                    value=0.3,
                    tags=[ecosystem],
                    trace={
                        "group_manifests": manifests[:3],
                        "group_partial": len(rest) > 30 or len(manifests) > 3,
                    },
                )
            )
    return out, only_in_prey


def history_candidates(prey: Side, maw: Side) -> list[Candidate]:
    if not _truthy(prey.history.get("available")):
        return []
    slug = slugify(prey.label)
    out: list[Candidate] = []
    fix_prone = [
        as_dict(f)
        for f in as_list(prey.history.get("fix_prone_candidates", prey.history.get("fix_prone")))
        if as_dict(f).get("commits", 0) >= 10
        and 10 * as_dict(f).get("fixes", 0) > 3 * as_dict(f).get("commits", 0)
    ][:5]
    reverts = prey.history.get("revert_count")
    if fix_prone or (isinstance(reverts, int) and reverts >= 3):
        lines = [f"{f['path']} ({f['fixes']}/{f['commits']} fix commits)" for f in fix_prone]
        what = f"{prey.label} has fix-prone areas: " + "; ".join(lines) if lines else ""
        if isinstance(reverts, int) and reverts >= 3:
            what = (what + "; " if what else f"{prey.label} ") + f"{reverts} reverts in history"
        out.append(
            Candidate(
                category="history-lesson",
                origin=ContentOrigin.LICENSED.value,
                key=f"history-lesson.{slug}.fix-prone",
                title=f"Lessons from {prey.label}'s history: fix-prone areas",
                what=what,
                prey_state=f"{len(fix_prone)} fix-prone files, {reverts} reverts",
                maw_state="n/a (lesson, not a gap)",
                serve_as="issue",
                effort="M",
                risk="low",
                value=0.6,
                evidence=[prey.evidence(str(f["path"])) for f in fix_prone[:3]],
                tags=["history"],
            )
        )
    security = prey.history.get("security_commit_count")
    if isinstance(security, int) and security >= 3:
        out.append(
            Candidate(
                category="security",
                origin=ContentOrigin.LICENSED.value,
                key=f"security.{slug}.history",
                title=f"Security fixes in {prey.label}'s history ({security})",
                what=(
                    f"{prey.label} has {security} security-related commits; "
                    "their subjects are in history.json"
                ),
                prey_state=str(security),
                maw_state="n/a (lesson, not a gap)",
                serve_as="idea",
                effort="M",
                risk="low",
                value=0.6,
                tags=["security", "history"],
            )
        )
    return out


def issue_candidates(prey: Side, maw: Side) -> list[Candidate]:
    """Issue lessons are the noisiest category, so only the strongest few are proposed.

    An unbounded list of term-cluster candidates floods the menu: the first live meal produced
    thirteen of twenty-four, all scored identically, all about the prey's own users.
    """
    if not _truthy(prey.issues.get("available")):
        return []
    slug = slugify(prey.label)
    out: list[Candidate] = []
    clusters = [as_dict(c) for c in as_list(prey.issues.get("clusters"))]
    strong = [c for c in clusters if isinstance(c.get("size"), int) and c["size"] >= MIN_CLUSTER]
    strong.sort(key=lambda c: (-int(c["size"]), -int(c.get("reactions") or 0)))
    for index, data in enumerate(strong[:MAX_ISSUE_CLUSTERS], start=1):
        size = int(data["size"])
        numbers = [n for n in as_list(data.get("numbers")) if type(n) is int and n > 0][:20]
        out.append(
            Candidate(
                category="issue-lesson",
                origin=ContentOrigin.COMMENTERS.value,
                key=f"issue-lesson.{slug}.cluster-{index}",
                trace={"issue_facts": {"size": size, "reactions": data.get("reactions", 0)}},
                title=f"Recurring issue theme {index} in {slug}",
                what=f"{size} issues in cluster {index}",
                prey_state=f"{size} issues, {data.get('reactions') or 0} reactions",
                maw_state="n/a (lesson, not a gap)",
                serve_as="idea",
                effort="M",
                risk="low",
                value=0.5,
                tags=["issues"],
                evidence=[
                    Evidence(path=f"issue #{n}", url=f"{prey.url}/issues/{n}" if prey.url else None)
                    for n in numbers
                ],
            )
        )
    for top in as_list(prey.issues.get("top_by_reactions"))[:MAX_TOP_ISSUES]:
        data = as_dict(top)
        reactions = data.get("reactions")
        title = str(data.get("title", ""))
        if not isinstance(reactions, int) or reactions < 20 or is_suspicious(title):
            continue
        number = data.get("number")
        if type(number) is not int or number <= 0:
            continue
        out.append(
            Candidate(
                category="issue-lesson",
                origin=ContentOrigin.COMMENTERS.value,
                key=f"issue-lesson.{slug}.top-{number}",
                trace={"issue_facts": {"size": 1, "reactions": reactions}},
                title=f"Popular request in {prey.label}: {title[:80]}",
                what=f"issue #{number} has {reactions} reactions",
                prey_state=f"{reactions} reactions",
                maw_state="n/a (lesson, not a gap)",
                serve_as="idea",
                effort="M",
                risk="low",
                value=0.5,
                evidence=[
                    Evidence(path=f"issue #{number}", url=str(data.get("url") or "") or None)
                ],
                tags=["issues"],
            )
        )
    return out


def architecture_candidates(prey: Side, maw: Side) -> list[Candidate]:
    if not _truthy(prey.architecture.get("available")):
        return []
    graph = as_dict(prey.architecture.get("graph"))
    hubs = [as_dict(h) for h in as_list(graph.get("hubs"))[:5]]
    if not hubs:
        return []
    label = "import-graph hubs"
    coverage = ""
    if prey.architecture.get("truncated") is True:
        label = "sampled import-graph hubs"
        scanned = prey.architecture.get("files_scanned")
        eligible = prey.architecture.get("files_eligible")
        if type(scanned) is int and type(eligible) is int and 0 < scanned < eligible:
            coverage = f" (sampled {scanned}/{eligible} eligible code files; incomplete coverage)"
        else:
            coverage = " (incomplete coverage; eligible file count unknown)"
    parsed = prey.architecture.get("import_files_parsed")
    total = prey.architecture.get("files_scanned")
    languages = as_list(prey.architecture.get("import_languages"))
    primary = prey.trait("primary_language")
    if (
        type(parsed) is int
        and type(total) is int
        and 0 <= parsed <= total
        and (parsed < total or (primary and primary not in languages))
    ):
        included = ", ".join(safe_name(lang) for lang in languages) or "unknown"
        coverage += f" (import parsers covered {parsed}/{total} scanned files: {included}"
        if primary and primary not in languages:
            coverage += f", primary language {safe_name(primary)} outside the parsed subset"
        coverage += ")"
    if len(hubs) > 3:
        coverage += f" (source links limited to 3 of {len(hubs)} named hubs)"
    return [
        Candidate(
            category="architecture",
            origin=ContentOrigin.LICENSED.value,
            key=f"architecture.{slugify(prey.label)}.raw",
            title=f"Architecture of {prey.label}: hubs and layering (raw material)",
            what=f"{label}{coverage}: " + ", ".join(str(h.get("path")) for h in hubs),
            prey_state=f"{len(hubs)} hubs",
            maw_state="n/a (raw material for the architect)",
            serve_as="idea",
            effort="L",
            risk="low",
            value=0.4,
            evidence=[prey.evidence(str(h.get("path"))) for h in hubs[:3]],
            trace={"group_partial": True} if len(hubs) > 3 else {},
            tags=["architecture"],
        )
    ]


def signal_candidates(prey: Side, maw: Side) -> list[Candidate]:
    out: list[Candidate] = []
    channels = as_dict(prey.signals.get("channels"))
    for name in ("discussions", "reviews"):
        raw = as_dict(channels.get(name))
        items = [as_dict(item) for item in as_list(raw.get("items"))]
        if raw.get("status") != "available" or not items:
            continue
        # Generic metadata signal only; Candidate applies the commenter-origin ceiling.
        links = [
            Evidence(
                path=f"provider:{name}:{item.get('id', item.get('number'))}", url=str(item["url"])
            )
            for item in items
            if prey.url
            and isinstance(item.get("url"), str)
            and item["url"].startswith(prey.url + "/")
        ]
        out.append(
            Candidate(
                category="issue-lesson",
                origin=ContentOrigin.COMMENTERS.value,
                key=f"signals.{slugify(prey.label)}.{name}",
                title="Provider demand signal",
                what="Metadata signal",
                prey_state=f"{len(items)} {name} records in the acquired sample",
                serve_as="idea",
                effort="M",
                value=0.35,
                evidence=links[:3],
                tags=[name],
            )
        )
    runs = as_dict(prey.signals.get("runs"))
    recovered = runs.get("job_rerun_recoveries")
    if isinstance(recovered, int) and recovered > 0:
        out.append(
            Candidate(
                category="ci",
                origin=ContentOrigin.LICENSED.value,
                key=f"signals.{slugify(prey.label)}.rerun-recovery",
                title="Investigate CI jobs that recover on rerun",
                what=f"{recovered} jobs failed in the previous attempt and succeeded on rerun; "
                "this does not identify a flaky test or prove nondeterminism.",
                prey_state=f"{runs.get('count', 0)} sampled runs",
                serve_as="idea",
                effort="M",
                value=0.35,
                evidence=[
                    Evidence(path=f"provider:runs:{run.get('id')}", url=str(run["url"]))
                    for run in map(as_dict, as_list(as_dict(channels.get("runs")).get("items")))
                    if prey.url
                    and isinstance(run.get("url"), str)
                    and run["url"].startswith(prey.url + "/")
                ][:3],
                tags=["ci", "reliability"],
            )
        )
    return out


def build_candidates(prey: Side, maw: Side) -> tuple[list[Candidate], dict[str, Any]]:
    """All candidates (deduplicated by id) plus extra facts for gap.md."""
    deps, only_in_prey = deps_candidates(prey, maw)
    groups = [
        trait_rule_candidates(prey, maw),
        tool_candidates(prey, maw),
        ai_config_candidates(prey, maw),
        readme_candidates(prey, maw),
        test_candidates(prey, maw),
        commit_candidates(prey, maw),
        changelog_candidates(prey, maw),
        deps,
        history_candidates(prey, maw),
        issue_candidates(prey, maw),
        architecture_candidates(prey, maw),
        signal_candidates(prey, maw),
    ]
    seen: set[str] = set()
    out: list[Candidate] = []
    for group in groups:
        for candidate in group:
            if candidate.id in seen:
                continue
            seen.add(candidate.id)
            out.append(candidate)
    keys = {candidate.key for candidate in out}
    out = [c for c in out if _implemented_elsewhere(c) not in keys]
    return out, {"deps_only_in_prey": only_in_prey}


def _implemented_elsewhere(candidate: Candidate) -> str | None:
    """The trait key a dependency card merely implements, if there is one."""
    if candidate.category != "deps" or not candidate.tags:
        return None
    return PACKAGE_IMPLEMENTS_KEY.get(candidate.tags[-1].lower())
