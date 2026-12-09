"""Inventory miner: the shape of the tree.

Files, languages, lines of code, manifests, lock files, entry points, vendored and generated
content, largest files. Every other miner reads the file list this one produces, so it walks the
tree exactly once and never follows symlinks.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..errors import CrabError
from ..fs import (
    BINARY_EXTENSIONS,
    count_lines,
    is_ignored,
    is_link_stat,
    is_personal_agent_file,
    looks_binary,
)
from ..mdutil import MdDoc
from ..safety import safe_name
from .base import FileInfo, MineContext, MinerResult

LANGUAGE_BY_EXT: dict[str, str] = {
    ".py": "Python", ".pyi": "Python", ".pyx": "Cython",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".mts": "TypeScript", ".cts": "TypeScript",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".cs": "C#", ".fs": "F#", ".fsx": "F#", ".vb": "Visual Basic",
    ".go": "Go", ".rs": "Rust", ".java": "Java", ".kt": "Kotlin", ".kts": "Kotlin",
    ".scala": "Scala", ".groovy": "Groovy", ".rb": "Ruby", ".php": "PHP", ".pl": "Perl",
    ".pm": "Perl", ".c": "C", ".h": "C/C++ Header", ".cpp": "C++", ".cc": "C++", ".cxx": "C++",
    ".hpp": "C++", ".hh": "C++", ".m": "Objective-C", ".mm": "Objective-C++", ".swift": "Swift",
    ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".fish": "Shell", ".ps1": "PowerShell",
    ".psm1": "PowerShell", ".psd1": "PowerShell", ".bat": "Batch", ".cmd": "Batch",
    ".sql": "SQL", ".lua": "Lua", ".dart": "Dart", ".ex": "Elixir", ".exs": "Elixir",
    ".erl": "Erlang", ".hs": "Haskell", ".clj": "Clojure", ".cljs": "Clojure", ".r": "R",
    ".jl": "Julia", ".zig": "Zig", ".nim": "Nim", ".ml": "OCaml", ".elm": "Elm",
    ".html": "HTML", ".htm": "HTML", ".css": "CSS", ".scss": "SCSS", ".sass": "Sass",
    ".less": "Less", ".vue": "Vue", ".svelte": "Svelte", ".astro": "Astro",
    ".md": "Markdown", ".mdx": "Markdown", ".markdown": "Markdown", ".rst": "reStructuredText",
    ".adoc": "AsciiDoc", ".txt": "Text",
    ".yml": "YAML", ".yaml": "YAML", ".json": "JSON", ".jsonc": "JSON", ".json5": "JSON",
    ".toml": "TOML", ".xml": "XML", ".ini": "INI", ".cfg": "INI", ".conf": "Config",
    ".properties": "Properties", ".env": "Dotenv",
    ".csproj": "MSBuild", ".fsproj": "MSBuild", ".vbproj": "MSBuild", ".props": "MSBuild",
    ".targets": "MSBuild", ".sln": "Solution", ".slnx": "Solution",
    ".tf": "HCL", ".hcl": "HCL", ".proto": "Protocol Buffers", ".graphql": "GraphQL",
    ".gql": "GraphQL", ".prisma": "Prisma", ".ipynb": "Jupyter", ".cmake": "CMake",
    ".gradle": "Gradle", ".mk": "Makefile", ".nix": "Nix", ".dockerfile": "Dockerfile",
    ".svg": "SVG", ".tex": "TeX", ".bib": "BibTeX", ".csv": "CSV", ".tsv": "CSV",
}  # fmt: skip

LANGUAGE_BY_NAME: dict[str, str] = {
    "Dockerfile": "Dockerfile", "Containerfile": "Dockerfile", "Makefile": "Makefile",
    "GNUmakefile": "Makefile", "Justfile": "Just", "justfile": "Just",
    "CMakeLists.txt": "CMake", "Jenkinsfile": "Groovy", "Gemfile": "Ruby", "Rakefile": "Ruby",
    "Vagrantfile": "Ruby", "Podfile": "Ruby", "Brewfile": "Ruby", "Procfile": "Text",
    ".editorconfig": "INI", ".gitignore": "Git", ".gitattributes": "Git", ".gitmodules": "Git",
    ".npmrc": "INI", ".nvmrc": "Text", ".python-version": "Text", ".tool-versions": "Text",
    ".prettierrc": "JSON", ".eslintrc": "JSON", ".babelrc": "JSON", ".cursorrules": "Text",
    ".windsurfrules": "Text", ".clinerules": "Text", "LICENSE": "Text", "LICENCE": "Text",
    "COPYING": "Text", "NOTICE": "Text", "AUTHORS": "Text", "CODEOWNERS": "Text",
}  # fmt: skip

CODE_LANGUAGES = frozenset(
    {
        "Python", "Cython", "TypeScript", "JavaScript", "C#", "F#", "Visual Basic", "Go", "Rust",
        "Java", "Kotlin", "Scala", "Groovy", "Ruby", "PHP", "Perl", "C", "C/C++ Header", "C++",
        "Objective-C", "Objective-C++", "Swift", "Shell", "PowerShell", "Batch", "SQL", "Lua",
        "Dart", "Elixir", "Erlang", "Haskell", "Clojure", "R", "Julia", "Zig", "Nim", "OCaml",
        "Elm", "Vue", "Svelte", "Astro",
    }
)  # fmt: skip

MANIFEST_BY_NAME: dict[str, str] = {
    "package.json": "npm", "pyproject.toml": "python", "setup.py": "python",
    "setup.cfg": "python", "Pipfile": "python", "go.mod": "go", "Cargo.toml": "rust",
    "pom.xml": "maven", "build.gradle": "gradle", "build.gradle.kts": "gradle",
    "Gemfile": "ruby", "composer.json": "php", "pubspec.yaml": "dart", "mix.exs": "elixir",
    "Package.swift": "swift", "deno.json": "deno", "deno.jsonc": "deno",
    "Directory.Packages.props": "dotnet", "Directory.Build.props": "dotnet",
    "global.json": "dotnet", "CMakeLists.txt": "cmake", "Makefile": "make",
    "Dockerfile": "docker", "docker-compose.yml": "compose", "docker-compose.yaml": "compose",
    "compose.yml": "compose", "compose.yaml": "compose", "flake.nix": "nix",
}  # fmt: skip
MANIFEST_BY_EXT: dict[str, str] = {
    ".csproj": "dotnet", ".fsproj": "dotnet", ".vbproj": "dotnet", ".sln": "dotnet",
    ".slnx": "dotnet",
}  # fmt: skip
_REQUIREMENTS_RE = re.compile(r"^requirements[\w.-]*\.txt$", re.IGNORECASE)

LOCKFILES: dict[str, str] = {
    "package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "yarn.lock": "npm",
    "pnpm-lock.yaml": "npm", "bun.lock": "npm", "bun.lockb": "npm", "uv.lock": "python",
    "poetry.lock": "python", "Pipfile.lock": "python", "pdm.lock": "python",
    "packages.lock.json": "dotnet", "go.sum": "go", "Cargo.lock": "rust",
    "Gemfile.lock": "ruby", "composer.lock": "php", "pubspec.lock": "dart",
    "gradle.lockfile": "jvm",
    "flake.lock": "nix", "deno.lock": "deno",
}  # fmt: skip

IGNORED_DIRS = frozenset({".git", ".hg", ".svn", ".jj"})
VENDORED_DIRS = frozenset(
    {
        "node_modules", "bower_components", "jspm_packages", "vendor", "vendors", "third_party",
        "third-party", "thirdparty", "external", "externals", "extern", ".venv", "venv",
        "virtualenv", "__pycache__", ".tox", ".nox", ".mypy_cache", ".ruff_cache",
        ".pytest_cache", ".yarn", ".pnp", "Pods", "Carthage", ".gradle", ".terraform",
        "site-packages",
    }
)  # fmt: skip
BUILD_OUTPUT_DIRS = frozenset(
    {
        "dist", "build", "out", ".next", ".nuxt", ".output", ".svelte-kit", ".turbo",
        "coverage", "htmlcov", "_site", ".docusaurus", ".parcel-cache", "storybook-static",
        "TestResults", ".angular",
    }
)  # fmt: skip
CORPUS_DIRS = frozenset(
    {
        "samples", "testdata", "test-data", "test_data", "fixtures", "__fixtures__",
        "__snapshots__", "snapshots", "golden", "goldens", "corpus", "corpora",
    }
)  # fmt: skip
EXAMPLE_DIRS = frozenset({"examples", "example", "demo", "demos", "sample"})
TEST_PACKAGE_ROOTS = frozenset({"tests", "test", "__tests__", "spec", "specs"})
LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/"
LFS_POINTER_MAX = 1024
_LFS_SIZE_RE = re.compile(rb"^size (\d+)$", re.MULTILINE)


def _human_bytes(total: int) -> str:
    """LFS totals run to gigabytes, and "2548 MB" hides what a number like that means."""
    megabytes = total / 1024 / 1024
    return f"{megabytes / 1024:.1f} GB" if megabytes >= 1024 else f"{megabytes:.0f} MB"


def read_head(full: str, limit: int | None = None) -> bytes | None:
    """The first ``limit`` bytes (all of them without a limit), or ``None`` when unreadable."""
    try:
        with open(full, "rb") as handle:
            return handle.read() if limit is None else handle.read(limit)
    except OSError:
        return None


def lfs_pointer_size(data: bytes) -> int | None:
    """The size an LFS pointer stands in for, or ``None`` if this is not one.

    Prey is cloned with ``GIT_LFS_SKIP_SMUDGE``, so an LFS-tracked file arrives as a three-line
    text file of about 130 bytes. Left unrecognised it would be counted as source — a model
    checkpoint would read as three lines of whatever language its extension implies — which is a
    worse answer than the binary it replaced.
    """
    if not data.startswith(LFS_POINTER_PREFIX):
        return None
    match = _LFS_SIZE_RE.search(data)
    return int(match.group(1)) if match else 0


MIN_OWN_FILES = 10
GENERATED_FILE_RES: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\.min\.(?:js|css|mjs)$", r"\.bundle\.js$", r"\.js\.map$", r"\.css\.map$",
        r"\.g\.cs$", r"\.designer\.cs$", r"\.generated\.\w+$", r"_pb2(?:_grpc)?\.py$",
        r"\.pb\.go$", r"\.pb\.cc$", r"\.pb\.h$", r"\.g\.dart$", r"\.freezed\.dart$",
    )
)  # fmt: skip

MAX_FILES = {"normal": 40_000, "deep": 120_000}
MAX_TEXT_SIZE = 1024 * 1024
MAX_VENDORED_PER_DIR = 3000

ROLE_BY_NAME: dict[str, str] = {
    "src": "source", "lib": "source", "app": "source", "modules": "source", "cmd": "source",
    "internal": "source", "pkg": "source", "core": "source", "server": "source",
    "client": "source", "api": "source", "web": "source", "apps": "workspace",
    "packages": "workspace", "libs": "workspace", "crates": "workspace",
    "test": "tests", "tests": "tests", "__tests__": "tests", "spec": "tests", "specs": "tests",
    "e2e": "tests", "integration": "tests", "testing": "tests", "fixtures": "tests",
    "mocks": "tests", "docs": "docs", "doc": "docs", "documentation": "docs",
    "website": "docs", "site": "docs", "wiki": "docs", ".github": "github", ".gitlab": "ci",
    ".circleci": "ci", "ci": "ci", "scripts": "scripts", "script": "scripts",
    "tools": "scripts", "tool": "scripts", "bin": "scripts", "hack": "scripts",
    "build": "build", "dist": "build", "out": "build", "target": "build", "obj": "build",
    "examples": "examples", "example": "examples", "samples": "examples", "sample": "examples",
    "demo": "examples", "demos": "examples", "playground": "examples",
    "benchmarks": "benchmarks", "benchmark": "benchmarks", "bench": "benchmarks",
    "perf": "benchmarks", "public": "assets", "static": "assets", "assets": "assets",
    "images": "assets", "img": "assets", "media": "assets", "fonts": "assets",
    "config": "config", "configs": "config", ".config": "config", ".vscode": "config",
    ".idea": "config", ".devcontainer": "config", ".husky": "config", ".claude": "ai-config",
    ".cursor": "ai-config", "skills": "ai-config", "agents": "ai-config",
    ".claude-plugin": "ai-config", "vendor": "vendored", "third_party": "vendored",
    "node_modules": "vendored", "migrations": "database", "db": "database",
    "database": "database", "prisma": "database", "schema": "schema", "schemas": "schema",
    "proto": "schema", "templates": "templates", "locales": "i18n", "i18n": "i18n",
    "translations": "i18n", "types": "types", "typings": "types", "infra": "infrastructure",
    "deploy": "infrastructure", "deployment": "infrastructure", "k8s": "infrastructure",
    "terraform": "infrastructure", "docker": "infrastructure", "charts": "infrastructure",
    "data": "data", "datasets": "data", "notebooks": "notebooks",
}  # fmt: skip


def describe_file(
    full: str,
    rel: str,
    name: str,
    depth: int,
    size: int,
    *,
    vendored: bool,
    build_output: bool,
    unreadable: list[str] | None = None,
) -> FileInfo:
    """One file's facts; a file that stats but cannot be read is appended to ``unreadable``."""

    def read(limit: int | None = None) -> bytes:
        data = read_head(full, limit)
        if data is None:
            if unreadable is not None:
                unreadable.append(rel)
            return b""
        return data

    ext = os.path.splitext(name)[1].lower()
    language = LANGUAGE_BY_NAME.get(name) or LANGUAGE_BY_EXT.get(ext)
    if language is None and name.lower().startswith("dockerfile"):
        language = "Dockerfile"
    if language is None and not ext and not vendored and not build_output:
        first = read(257).partition(b"\n")[0]
        if len(first) <= 256:
            match = re.fullmatch(
                rb"\#!(?:/usr/bin/env(?: -S)?[ \t]+|/(?:usr/)?(?:local/)?bin/)"
                rb"(python(?:3(?:\.[0-9]+)?)?|bash|sh|dash|zsh|ruby|node|perl)"
                rb"(?:[ \t]+-[A-Za-z0-9-]{1,20})?[ \t]*\r?",
                first,
            )
            if match:
                interpreter = match.group(1).decode("ascii")
                language = (
                    "Python"
                    if interpreter.startswith("python")
                    else {
                        "bash": "Shell",
                        "sh": "Shell",
                        "dash": "Shell",
                        "zsh": "Shell",
                        "ruby": "Ruby",
                        "node": "JavaScript",
                        "perl": "Perl",
                    }[interpreter]
                )
    generated = build_output or any(r.search(rel) for r in GENERATED_FILE_RES)
    lockfile = name in LOCKFILES
    manifest_kind = MANIFEST_BY_NAME.get(name) or MANIFEST_BY_EXT.get(ext)
    if name == "Gemfile.lock":
        manifest_kind = "ruby"
    if manifest_kind is None and _REQUIREMENTS_RE.match(name):
        manifest_kind = "python"
    binary = False
    loc = 0
    lfs_size: int | None = None
    if size and size <= LFS_POINTER_MAX and not vendored:
        # A pointer is three lines wearing the extension of the blob it stands in for — `.bin`,
        # `.safetensors`, `.psd` — so the probe has to precede BINARY_EXTENSIONS, or every
        # pointer that matters is missed. A file this small is read whole either way, so the
        # check costs no I/O of its own.
        data = read(LFS_POINTER_MAX)
        lfs_size = lfs_pointer_size(data)
        if lfs_size is None:
            if ext in BINARY_EXTENSIONS or looks_binary(data):
                binary = True
            else:
                loc = count_lines(data.decode("utf-8", errors="replace"))
    elif ext in BINARY_EXTENSIONS:
        binary = True
    elif size and size <= MAX_TEXT_SIZE and not vendored:
        data = read()
        if looks_binary(data):
            binary = True
        else:
            loc = count_lines(data.decode("utf-8", errors="replace"))
    return FileInfo(
        path=rel,
        name=name,
        ext=ext,
        size=size,
        language=language,
        is_code=language in CODE_LANGUAGES,
        vendored=vendored,
        generated=generated,
        binary=binary,
        loc=loc,
        depth=depth,
        lockfile=lockfile,
        manifest_kind=manifest_kind,
        lfs=lfs_size is not None,
        lfs_size=lfs_size,
        exclusion="build-output" if build_output else None,
    )


def _is_link_dir(full: str) -> bool:
    """A symlink or a Windows directory junction, which the walk must not descend into (#323).

    ``os.path.islink``, and with it ``os.walk(followlinks=False)``, sees only true symlinks: a
    directory junction, which ``mklink /J``, ``npm link`` and other tools create without
    privilege, reads as a plain directory and would carry the walk outside the tree. Other
    reparse points (a OneDrive placeholder folder) hold their own content and are walked.
    """
    try:
        info = os.lstat(full)
    except OSError:
        return False
    return is_link_stat(info)


def walk_tree(
    root: Path,
    *,
    max_files: int,
    visible_files: frozenset[str] | None = None,
    audit_admission: bool = False,
) -> tuple[list[FileInfo], dict[str, Any]]:
    """Walk ``root`` without following symlinks or junctions; cap vendored dirs and total files."""
    files: list[FileInfo] = []
    stats: dict[str, Any] = {
        "dirs": 0,
        "symlinks": 0,
        "truncated": False,
        "max_files": max_files,
        "vendored_dirs_capped": [],
        # What the walk could not see, counted so that a digest can say how much it missed
        # (#76): files behind a capped vendored directory, paths that failed to stat,
        # directories that could not be listed, files that stat but cannot be read, and
        # entries that are neither regular files nor symlinks.
        "vendored_capped_files": 0,
        "stat_errors": 0,
        "walk_errors": 0,
        "read_errors": 0,
        "special_files": 0,
    }
    vendored_counts: dict[str, int] = defaultdict(int)
    unreadable: list[str] = []
    pruned_vendor_dirs: set[str] = set()
    root_str = str(root)
    visible_dirs = (
        None
        if visible_files is None
        else {
            parent.as_posix()
            for rel in visible_files
            for parent in Path(rel).parents
            if parent.as_posix() != "."
        }
    )

    def unlisted(_error: OSError) -> None:
        # `os.walk` drops a directory it cannot list, and everything under it, without a word.
        stats["walk_errors"] += 1

    for dirpath, dirnames, filenames in os.walk(
        root_str, topdown=True, followlinks=False, onerror=unlisted
    ):
        rel_dir = os.path.relpath(dirpath, root_str)
        parts: tuple[str, ...] = ()
        if rel_dir != ".":
            parts = tuple(rel_dir.replace(os.sep, "/").split("/"))
        kept: list[str] = []
        for directory in sorted(dirnames):
            if directory in IGNORED_DIRS:
                continue
            if _is_link_dir(os.path.join(dirpath, directory)):
                stats["symlinks"] += 1
                continue
            if visible_dirs is not None and "/".join((*parts, directory)) not in visible_dirs:
                continue
            kept.append(directory)
        dirnames[:] = kept
        stats["dirs"] += len(kept)

        vendored_index = next((i for i, p in enumerate(parts) if p in VENDORED_DIRS), None)
        vendored = vendored_index is not None
        vendored_key = "/".join(parts[: (vendored_index or 0) + 1]) if vendored else ""
        if vendored and vendored_counts[vendored_key] >= MAX_VENDORED_PER_DIR:
            if audit_admission:
                pruned_vendor_dirs.add("/".join(parts))
            dirnames[:] = []
            if vendored_key not in stats["vendored_dirs_capped"]:
                stats["vendored_dirs_capped"].append(vendored_key)
            stats["vendored_capped_files"] += len(filenames)
            continue
        build_output = any(p in BUILD_OUTPUT_DIRS for p in parts)

        for name in sorted(filenames):
            rel = "/".join((*parts, name))
            if is_personal_agent_file(rel) or (
                visible_files is not None and rel not in visible_files
            ):
                continue
            full = os.path.join(dirpath, name)
            if os.path.islink(full):
                stats["symlinks"] += 1
                continue
            try:
                st = os.stat(full)
            except OSError:
                stats["stat_errors"] += 1
                continue
            if not stat.S_ISREG(st.st_mode):
                stats["special_files"] += 1
                continue
            if len(files) >= max_files:
                stats["truncated"] = True
                dirnames[:] = []
                break
            if vendored:
                vendored_counts[vendored_key] += 1
            files.append(
                describe_file(
                    full,
                    rel,
                    name,
                    len(parts),
                    st.st_size,
                    vendored=vendored,
                    build_output=build_output,
                    unreadable=unreadable,
                )
            )
    stats["read_errors"] = len(unreadable)
    if audit_admission:
        stats["admission_pruned_vendor_dirs"] = pruned_vendor_dirs
        stats["admission_unreadable"] = set(unreadable)
    return files, stats


def mark_build_outputs(files: list[FileInfo]) -> None:
    """``bin``/``obj`` are build output in .NET repositories, ``target`` in Rust/JVM ones."""
    kinds = {f.manifest_kind for f in files if f.manifest_kind}
    outputs: set[str] = set()
    if "dotnet" in kinds:
        outputs |= {"bin", "obj"}
    if kinds & {"rust", "maven", "gradle"}:
        outputs.add("target")
    if not outputs:
        return
    for info in files:
        parts = info.path.split("/")[:-1]
        if any(part in outputs for part in parts):
            info.generated = True
            info.exclusion = "build-output"


def mark_sample_corpora(files: list[FileInfo]) -> None:
    """A test corpus is not the repository's own code.

    ``github-linguist/linguist`` is 3390 sample files in four hundred languages against 32 files
    of Ruby, and the crab read it as an Objective-C project with four ecosystems, none of them
    Ruby: every manifest it found was a sample. The guard is the second clause — a repository
    whose corpus really is its content keeps it, and is described by it.
    """
    marked = [
        info
        for info in files
        if not info.vendored and any(p in CORPUS_DIRS for p in info.path.split("/")[:-1])
    ]
    if not marked:
        return
    own = sum(1 for f in files if f.counted) - sum(1 for f in marked if f.counted)
    if own < MIN_OWN_FILES:
        return
    for info in marked:
        info.vendored = True
        info.exclusion = "corpus"


def mark_example_trees(files: list[FileInfo]) -> None:
    """A project's examples are documentation, not the stack it is written in.

    ``promptfoo/promptfoo`` is a TypeScript project that read as four ecosystems: ``go`` came from
    ``examples/provider-golang/go.mod``, and every Python dependency came from an
    ``examples/*/requirements.txt``. The manifest cap was reached at the same time, and it was
    spent on the examples rather than on the project.

    ``mark_sample_corpora`` cannot catch this. It is keyed on one large corpus under one
    directory, and promptfoo's examples are forty small directories with a manifest each, so the
    "would this empty the repository" size guard never fires. The guard here is a different
    question — does the repository declare itself anywhere else? — which keeps the escape hatch
    for a repository whose examples really are its content, such as
    ``modelcontextprotocol/servers``, where every manifest lives under one.
    """
    marked = [
        info
        for info in files
        if not info.vendored and any(p in EXAMPLE_DIRS for p in info.path.split("/")[:-1])
    ]
    if not marked:
        return
    inside = {info.path for info in marked}
    declares_itself = any(
        not info.vendored
        and info.path not in inside
        and (info.manifest_kind is not None or info.lockfile)
        for info in files
    )
    if not declares_itself:
        return
    for info in marked:
        info.vendored = True
        info.exclusion = "examples"


def _test_fixture_case(path: str) -> tuple[str, bool] | None:
    """Return a nested fixture case and whether it uses the legacy tests/packages layout."""
    parents = path.casefold().split("/")[:-1]
    for index, part in enumerate(parents):
        if (
            part in TEST_PACKAGE_ROOTS
            and index + 2 < len(parents)
            and parents[index + 1] == "packages"
        ):
            return "/".join(parents[: index + 3]), True
        if (
            part in CORPUS_DIRS
            and index + 1 < len(parents)
            and (
                part in {"testdata", "test-data", "test_data"}
                or index == 0
                or any(p in TEST_PACKAGE_ROOTS for p in parents[:index])
            )
        ):
            return "/".join(parents[: index + 2]), False
    return None


def mark_test_package_fixtures(files: list[FileInfo]) -> None:
    """Keep nested test fixtures out of the reported project stack.

    Projects under ``tests/packages/<case>/``, ``tests/fixtures/<case>/``,
    ``src/test/fixtures/<case>/`` and ``testdata/<case>/`` are test inputs, not
    the checked-out project's dependencies. Keep first-party test projects such
    as ``tests/Crustacean.Tests/*.csproj`` and non-test ``src/fixtures/``.
    A fixture-only repository retains its stack unless it declares itself elsewhere.
    """
    candidates = [
        (info, case)
        for info in files
        if not info.vendored and (case := _test_fixture_case(info.path)) is not None
    ]
    # Only infer new corpus roots from an actual nested Python packaging fixture.
    # A legitimate embedded npm app under tests/fixtures must remain visible as prey
    # unless the caller explicitly ignores it (tests/test_ignore.py).
    python_cases = {
        case[0]
        for info, case in candidates
        if not case[1] and info.path.casefold().endswith("/pyproject.toml")
    }
    marked: list[FileInfo] = []
    for info, (key, legacy) in candidates:
        if legacy or key in python_cases:
            marked.append(info)
    if not marked:
        return
    nested_paths = {info.path for info in marked}
    declares_itself = any(
        not info.vendored
        and info.path not in nested_paths
        and (info.manifest_kind is not None or info.lockfile)
        for info in files
    )
    if not declares_itself:
        return
    for info in marked:
        info.vendored = True
        info.exclusion = "test-package-fixture"


def exclusion_reason(info: FileInfo) -> str | None:
    """Why a file is not analysed, or ``None`` when it counts."""
    if info.counted:
        return None
    if info.exclusion:
        return info.exclusion
    if info.vendored:
        return "vendored"
    if info.generated:
        return "generated"
    if info.binary:
        return "binary"
    return "lfs"


def coverage_block(files: list[FileInfo], stats: dict[str, Any], ignored: int) -> dict[str, Any]:
    """What the crab analysed, what it left out on purpose, and what it could not see (#76).

    Two numbers that used to share one word. The *analysis share* is
    ``files_counted / files_seen``: informational, because a repository that is mostly a sample
    corpus scores low while the crab is doing exactly the right thing, and every excluded file
    is reported beside it by reason. *Visibility* is the other question — did the walk see the
    whole tree? — answered by explicit loss conditions: a list truncated at the miner's cap, a
    path that failed to stat, a directory that could not be listed, a file that could not be
    read. ``healthy`` is visibility, not the share, and it is what a CI gate
    (``crab digest --fail-on-loss``) reads. Symlinks are skipped by policy and files behind a
    capped vendored directory were never going to be analysed; both are reported, neither is a
    loss.
    """
    counted = sum(1 for info in files if info.counted)
    seen = len(files) + ignored
    excluded: dict[str, int] = {}
    for info in files:
        reason = exclusion_reason(info)
        if reason is not None:
            excluded[reason] = excluded.get(reason, 0) + 1
    if ignored:
        excluded["ignored"] = ignored
    loss = {
        "truncated": bool(stats.get("truncated")),
        "max_files": stats.get("max_files"),
        "stat_errors": int(stats.get("stat_errors", 0)),
        "walk_errors": int(stats.get("walk_errors", 0)),
        "read_errors": int(stats.get("read_errors", 0)),
        "special_files": int(stats.get("special_files", 0)),
        "symlinks_skipped": int(stats.get("symlinks", 0)),
        # Legacy numeric field remains a lower bound: pruned descendants are not visited.
        "vendored_capped_files": int(stats.get("vendored_capped_files", 0)),
        "vendored_capped_files_at_least": int(stats.get("vendored_capped_files", 0)),
        "vendored_capped_total_known": not bool(stats.get("vendored_dirs_capped")),
    }
    return {
        "files_seen": seen,
        "files_counted": counted,
        "analysis_share": round(counted / seen, 4) if seen else None,
        "excluded": dict(sorted(excluded.items())),
        "loss": loss,
        "healthy": not loss["truncated"]
        and not any(loss[key] for key in ("stat_errors", "walk_errors", "read_errors")),
    }


def admitted_coverage(
    admitted: frozenset[str],
    files: list[FileInfo],
    ignored_paths: set[str],
    stats: dict[str, Any],
    *,
    walk_healthy: bool,
) -> dict[str, Any]:
    """Partition the exact admitted regular-file set, without exporting private paths."""
    by_path = {info.path: info for info in files}
    if (
        len(by_path) != len(files)
        or not by_path.keys() <= admitted
        or not ignored_paths <= admitted
        or by_path.keys() & ignored_paths
    ):
        raise CrabError("committed inventory contains unexpected or duplicate paths")
    excluded: dict[str, int] = defaultdict(int)
    analyzed = 0
    unexplained = 0
    for path in admitted:
        parents = path.split("/")[:-1]
        if is_personal_agent_file(path):
            excluded["personal"] += 1
        elif any(part in IGNORED_DIRS for part in parents):
            excluded["vcs"] += 1
        elif path in stats["admission_unreadable"]:
            unexplained += 1
        elif path in ignored_paths:
            excluded["ignored"] += 1
        elif path in by_path:
            reason = exclusion_reason(by_path[path])
            if reason is None:
                analyzed += 1
            else:
                excluded[reason] += 1
        elif any(
            "/".join(parents[:index]) in stats["admission_pruned_vendor_dirs"]
            for index in range(1, len(parents) + 1)
        ):
            excluded["vendored-cap"] += 1
        else:
            unexplained += 1
    return {
        "admitted": len(admitted),
        "analyzed": analyzed,
        "excluded": dict(sorted(excluded.items())),
        "unexplained": unexplained,
        "complete": unexplained == 0 and walk_healthy,
    }


def describe_coverage(coverage: dict[str, Any]) -> str:
    """One line for a manifest summary or a terminal: the share, the reasons, the health."""
    excluded = coverage.get("excluded") or {}
    reasons = ", ".join(f"{name} {count}" for name, count in excluded.items())
    line = f"{coverage.get('files_counted')} of {coverage.get('files_seen')} files analysed"
    if reasons:
        line += f" (excluded: {reasons})"
    loss = coverage.get("loss") or {}
    if loss.get("vendored_capped_total_known") is False:
        line += (
            f"; at least {loss.get('vendored_capped_files_at_least', 0)} vendored entries omitted"
            " (pruned subtree total unknown)"
        )
    if coverage.get("healthy"):
        return line + "; visibility healthy"
    problems = []
    if loss.get("truncated"):
        problems.append(f"file list truncated at {loss.get('max_files')}")
    if loss.get("stat_errors"):
        problems.append(f"{loss['stat_errors']} path(s) failed to stat")
    if loss.get("walk_errors"):
        problems.append(f"{loss['walk_errors']} directory(ies) could not be listed")
    if loss.get("read_errors"):
        problems.append(f"{loss['read_errors']} file(s) could not be read")
    return line + "; visibility LOSS: " + ", ".join(problems)


def _first_str(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for item in value.values():
            found = _first_str(item)
            if found:
                return found
    if isinstance(value, list):
        for item in value:
            found = _first_str(item)
            if found:
                return found
    return None


def entry_points(root: Path, files: list[FileInfo]) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    by_path = {f.path: f for f in files}

    def add(kind: str, value: str, source: str) -> None:
        if len(found) < 25 and not any(e["value"] == value for e in found):
            found.append({"kind": kind, "value": value, "source": source})

    if "package.json" in by_path:
        try:
            pkg = json.loads((root / "package.json").read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError, RecursionError, MemoryError):
            pkg = None
        if isinstance(pkg, dict):
            for key in ("main", "module", "browser"):
                value = pkg.get(key)
                if isinstance(value, str):
                    add(f"npm:{key}", value, "package.json")
            bins = pkg.get("bin")
            if isinstance(bins, str):
                add("npm:bin", bins, "package.json")
            elif isinstance(bins, dict):
                for name, target in list(bins.items())[:10]:
                    if isinstance(target, str):
                        add("npm:bin", f"{name} -> {target}", "package.json")
            exports = pkg.get("exports")
            main_export = _first_str(exports.get(".") if isinstance(exports, dict) else exports)
            if main_export:
                add("npm:exports", main_export, "package.json")
    if "pyproject.toml" in by_path:
        try:
            project = tomllib.loads(
                (root / "pyproject.toml").read_text(encoding="utf-8", errors="replace")
            ).get("project", {})
        except (OSError, tomllib.TOMLDecodeError, RecursionError, MemoryError):
            project = {}
        for section in ("scripts", "gui-scripts"):
            scripts = project.get(section) if isinstance(project, dict) else None
            if isinstance(scripts, dict):
                for name, target in list(scripts.items())[:10]:
                    add(f"python:{section}", f"{name} -> {target}", "pyproject.toml")
    for info in files:
        if info.vendored or info.generated:
            continue
        name = info.name
        path = info.path
        if name == "__main__.py":
            add("python:__main__", path, "tree")
        elif name == "Program.cs":
            add("dotnet:Program", path, "tree")
        elif name == "main.go" and (path == "main.go" or path.startswith("cmd/")):
            add("go:main", path, "tree")
        elif path in ("src/main.rs",) or path.startswith("src/bin/"):
            add("rust:bin", path, "tree")
        elif path in (
            "src/index.ts", "src/index.js", "index.ts", "index.js", "src/main.ts",
            "src/main.tsx", "src/main.js", "src/app.ts", "server.js", "app.js", "main.py",
            "app.py", "manage.py", "cli.py", "src/cli.py",
        ):  # fmt: skip
            add("well-known", path, "tree")
    return found


def top_level_layout(files: list[FileInfo]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for info in files:
        head, _, rest = info.path.partition("/")
        is_dir = bool(rest)
        entry = groups.setdefault(
            head,
            {"path": head, "kind": "dir" if is_dir else "file", "files": 0, "loc": 0, "langs": {}},
        )
        entry["files"] += 1
        if info.counted:
            entry["loc"] += info.loc
            if info.language:
                entry["langs"][info.language] = entry["langs"].get(info.language, 0) + info.loc
    rows: list[dict[str, Any]] = []
    for entry in groups.values():
        langs: dict[str, int] = entry.pop("langs")
        main_lang = max(langs, key=lambda k: langs[k]) if langs else None
        role = ROLE_BY_NAME.get(entry["path"])
        if role is None:
            if entry["kind"] == "file":
                role = "file"
            elif main_lang in CODE_LANGUAGES:
                role = "source (guess)"
            else:
                role = "?"
        entry["language"] = main_lang
        entry["role"] = role
        rows.append(entry)
    rows.sort(key=lambda r: (r["kind"] != "dir", -r["files"], r["path"]))
    return rows


def summarize(
    root: Path, files: list[FileInfo], stats: dict[str, Any], root_entries: list[str]
) -> tuple[dict[str, Any], dict[str, Any]]:
    from .attributes import classify_attributes

    attributes = ""
    if any(f.path == ".gitattributes" for f in files):
        raw_attributes = read_head(str(root / ".gitattributes"), 64 * 1024 + 1) or b""
        if len(raw_attributes) > 64 * 1024:
            raw_attributes = raw_attributes[: 64 * 1024].rsplit(b"\n", 1)[0]
        attributes = raw_attributes.decode("utf-8", "replace")
    attribute_omissions = classify_attributes(attributes, files)
    if any(f.path == ".gitattributes" and f.size > 64 * 1024 for f in files):
        attribute_omissions.append({"reason": "attribute-byte-limit"})
    counted = [f for f in files if f.counted]
    loc_total = sum(f.loc for f in counted)
    bytes_total = sum(f.size for f in files)
    languages: dict[str, dict[str, int]] = {}
    for info in counted:
        if not info.language:
            continue
        bucket = languages.setdefault(info.language, {"files": 0, "loc": 0, "bytes": 0})
        bucket["files"] += 1
        bucket["loc"] += info.loc
        bucket["bytes"] += info.size
    ordered = dict(sorted(languages.items(), key=lambda kv: (-kv[1]["loc"], kv[0])))
    code_langs = [name for name in ordered if name in CODE_LANGUAGES]
    primary = code_langs[0] if code_langs else (next(iter(ordered), None))

    manifests = [
        {"path": f.path, "kind": f.manifest_kind}
        for f in sorted(files, key=lambda f: (f.depth, f.path))
        if f.manifest_kind and not f.vendored and not f.generated
    ][:60]
    lockfiles = [
        {"path": f.path, "ecosystem": LOCKFILES[f.name]}
        for f in files
        if f.lockfile and not f.vendored and f.depth <= 2
    ][:20]
    largest = [
        {"path": f.path, "bytes": f.size, "loc": f.loc, "generated": f.generated}
        for f in sorted((f for f in files if not f.vendored), key=lambda f: -f.size)[:10]
    ]
    noise: dict[str, int] = defaultdict(int)
    for info in files:
        if info.vendored or info.generated:
            head = info.path.split("/")[0]
            key = head if "/" in info.path else info.name
            noise[key] += 1
    noise_rows = sorted(noise.items(), key=lambda kv: -kv[1])[:20]

    gitattributes = attributes
    entries_lower = {e.lower() for e in root_entries}
    flags = {
        "has_gitignore": ".gitignore" in entries_lower,
        "has_gitattributes": ".gitattributes" in entries_lower,
        "has_gitmodules": ".gitmodules" in entries_lower,
        "has_lfs": "filter=lfs" in gitattributes,
        "has_editorconfig": ".editorconfig" in entries_lower,
    }
    data: dict[str, Any] = {
        "files": len(files),
        # Files that are actually this repository's content. `files` also counts vendored and
        # generated trees, which a fresh clone of a prey does not have, so comparing the raw
        # count against a prey's makes a maw with a .venv look enormous.
        "files_counted": len(counted),
        "attribute_omissions": attribute_omissions,
        "classification_declarations": [
            {
                "path": f.path,
                "origin": f.classification_origin,
                "declared": f.classification_declared,
                "applied": {"generated": f.generated, "vendored": f.vendored},
            }
            for f in files
            if f.classification_origin
        ][:500],
        "classification_coverage": "partial" if attribute_omissions else "supported-root-subset",
        "dirs": stats["dirs"],
        "bytes": bytes_total,
        "loc": loc_total,
        "primary_language": primary,
        "languages": dict(list(ordered.items())[:30]),
        "top_level": top_level_layout(files)[:60],
        "manifests": manifests,
        "lockfiles": lockfiles,
        "entry_points": entry_points(root, files),
        "largest_files": largest,
        "vendored_or_generated": [{"path": k, "files": v} for k, v in noise_rows],
        "binary_files": sum(1 for f in files if f.binary),
        # Tracked by LFS and deliberately not fetched, so the digest describes a repository whose
        # content it has partly never seen. The byte total is what the pointers claim.
        "lfs_files": sum(1 for f in files if f.lfs),
        "lfs_bytes": sum(f.lfs_size or 0 for f in files if f.lfs),
        "symlinks": stats["symlinks"],
        "truncated": stats["truncated"],
        "vendored_dirs_capped": stats["vendored_dirs_capped"],
        "flags": flags,
    }
    extra = {"files": files, "root_entries": root_entries, "languages": ordered}
    return data, extra


class InventoryMiner:
    name = "inventory"
    requires: tuple[str, ...] = ()
    json_file = "inventory.json"
    md_file = "inventory.md"

    def run(self, ctx: MineContext) -> MinerResult:
        ctx.validate_committed_inventory()
        snapshot = ctx.committed_snapshot
        files, stats = walk_tree(
            ctx.root,
            max_files=MAX_FILES["deep" if ctx.deep else "normal"],
            visible_files=ctx.visible_files,
            audit_admission=snapshot is not None,
        )
        ctx.validate_committed_inventory()
        mark_build_outputs(files)
        mark_sample_corpora(files)
        mark_example_trees(files)
        mark_test_package_fixtures(files)
        ignored = 0
        ignored_paths: set[str] = set()
        if ctx.ignore:
            kept = [f for f in files if not is_ignored(f.path, ctx.ignore)]
            ignored = len(files) - len(kept)
            if snapshot is not None:
                ignored_paths = {f.path for f in files if is_ignored(f.path, ctx.ignore)}
            files = kept
        root_entries = sorted({info.path.split("/")[0] for info in files})
        stats["dirs"] = len(
            {
                parent.as_posix()
                for info in files
                for parent in Path(info.path).parents
                if parent.as_posix() != "."
            }
        )
        data, extra = summarize(ctx.root, files, stats, root_entries)
        data["ignored"] = {"patterns": list(ctx.ignore), "files": ignored}
        data["coverage"] = coverage_block(files, stats, ignored)
        if snapshot is not None:
            data["admission_coverage"] = admitted_coverage(
                frozenset(entry.path for entry in snapshot.snapshot.inventory.files),
                files,
                ignored_paths,
                stats,
                walk_healthy=data["coverage"]["healthy"],
            )
        # Selected regular paths travel with the digest. Comparison must never
        # silently depend on the acquisition runner's absolute working-tree path.
        data["evidence_files"] = sorted(
            info.path for info in files if not (info.vendored or info.generated or info.lfs)
        )
        evidence_paths = set(data["evidence_files"])
        data["evidence_lines"] = {
            info.path: info.loc for info in files if info.path in evidence_paths
        }
        warnings: list[str] = []
        if snapshot is not None and not data["admission_coverage"]["complete"]:
            warnings.append("committed inventory coverage is incomplete")
        if stats["truncated"]:
            warnings.append("file list truncated; use --depth deep for more")
        if stats["stat_errors"]:
            warnings.append(f"{stats['stat_errors']} path(s) could not be stat-ed and were skipped")
        if stats["walk_errors"]:
            warnings.append(
                f"{stats['walk_errors']} directory(ies) could not be listed; nothing under them "
                "was seen"
            )
        if stats["read_errors"]:
            warnings.append(f"{stats['read_errors']} file(s) could not be read")
        if stats["vendored_dirs_capped"]:
            warnings.append(
                "vendored directories capped: " + ", ".join(stats["vendored_dirs_capped"])
            )
        return MinerResult(
            self.name, data, doc=self._doc(ctx, data), extra=extra, warnings=warnings
        )

    def _doc(self, ctx: MineContext, data: dict[str, Any]) -> MdDoc:
        doc = MdDoc(f"Inventory: {ctx.display_label}", source=ctx.source_line())
        summary = doc.section("Summary", priority=1)
        summary.kv(
            [
                ("Files", f"{data['files_counted']} ({data['files']} including excluded trees)"),
                ("Coverage", describe_coverage(data["coverage"])),
                ("Directories", data["dirs"]),
                ("Size", f"{data['bytes'] / 1024:.0f} KB"),
                ("Lines of code (excluding vendored, sample, generated, binary)", data["loc"]),
                ("Primary language", data["primary_language"] or "unknown"),
                ("Binary files", data["binary_files"]),
                (
                    "LFS files (not fetched)",
                    f"{data['lfs_files']} ({_human_bytes(data['lfs_bytes'])})"
                    if data["lfs_files"]
                    else 0,
                ),
                ("Manifests", len(data["manifests"])),
                (
                    "Lock files",
                    ", ".join(safe_name(lock["path"], "path") for lock in data["lockfiles"])
                    or "none",
                ),
                ("Git flags", ", ".join(k for k, v in data["flags"].items() if v) or "none"),
            ]
        )
        languages = doc.section("Languages", priority=1)
        total = data["loc"] or 1
        languages.table(
            ["Language", "Files", "LOC", "Share"],
            (
                [name, info["files"], info["loc"], f"{info['loc'] * 100 / total:.0f}%"]
                for name, info in data["languages"].items()
            ),
            max_rows=15,
        )
        layout = doc.section("Top-level layout", priority=2)
        layout.table(
            ["Entry", "Role", "Files", "LOC", "Main language"],
            (
                [
                    safe_name(row["path"] + ("/" if row["kind"] == "dir" else ""), "path"),
                    row["role"],
                    row["files"],
                    row["loc"],
                    row["language"] or "",
                ]
                for row in data["top_level"]
            ),
            max_rows=40,
        )
        manifests = doc.section("Manifests and entry points", priority=2)
        manifests.bullets(
            (f"{safe_name(m['path'], 'path')} ({m['kind']})" for m in data["manifests"]),
            max_items=25,
        )
        if data["entry_points"]:
            manifests.line("Entry points:")
            manifests.bullets(
                (
                    f"{e['kind']}: {safe_name(e['value'], 'entry point')}"
                    for e in data["entry_points"]
                ),
                max_items=15,
            )
        largest = doc.section("Largest files", priority=3)
        largest.table(
            ["Path", "KB", "LOC", "Generated"],
            (
                [safe_name(f["path"], "path"), f"{f['bytes'] / 1024:.0f}", f["loc"], f["generated"]]
                for f in data["largest_files"]
            ),
        )
        if data["vendored_or_generated"]:
            noise = doc.section("Vendored, sample corpus, generated or build output", priority=3)
            noise.bullets(
                (
                    f"{safe_name(n['path'], 'path')}: {n['files']} files"
                    for n in data["vendored_or_generated"]
                ),
                max_items=15,
            )
        notes = doc.section("Notes", priority=4)
        note_lines = []
        if data["truncated"]:
            note_lines.append("The file list was truncated at the miner's limit.")
        if data["coverage"]["loss"]["stat_errors"]:
            note_lines.append(
                f"{data['coverage']['loss']['stat_errors']} path(s) could not be stat-ed."
            )
        if data["coverage"]["loss"]["walk_errors"]:
            note_lines.append(
                f"{data['coverage']['loss']['walk_errors']} directory(ies) could not be listed."
            )
        if data["coverage"]["loss"]["read_errors"]:
            note_lines.append(
                f"{data['coverage']['loss']['read_errors']} file(s) could not be read."
            )
        if data["symlinks"]:
            note_lines.append(f"{data['symlinks']} symlinks were skipped.")
        if data["vendored_dirs_capped"]:
            note_lines.append(
                "Vendored directories capped: " + ", ".join(data["vendored_dirs_capped"])
            )
        if not note_lines:
            note_lines.append("Nothing unusual.")
        notes.bullets(note_lines)
        return doc
