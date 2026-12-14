"""Dependencies miner: normalized packages, lock-file and pinning policy per ecosystem."""

from __future__ import annotations

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from typing import Any

from ..typeutil import as_dict
from .base import FileInfo, MineContext, MinerResult
from .inventory import LOCKFILES
from .ruby_lock import ruby_lock

_NPM_EXACT_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][\w.]+)?$")
# Possessive whitespace and a specifier that ends on a non-space: `\s*(\[...\])?\s*(.*?)\s*$`
# split each whitespace run quadratically many ways, minutes for one long requirement line.
_PY_REQ_RE = re.compile(
    r"^\s*+([A-Za-z0-9][A-Za-z0-9._-]*+)\s*+(?:(\[[^\]]*\])\s*+)?((?:.*\S)?)\s*$"
)
_DOTNET_EXACT_RE = re.compile(r"^\d+(?:\.\d+){1,3}(?:-[\w.]+)?$")
# ``require`` is optional because go.mod has two spellings: a block, and a bare line per
# requirement, which is what `go get` writes and what a module with one or two dependencies
# keeps. Without the prefix, group 1 matched the literal `require` on those lines, _GO_KEYWORDS
# correctly discarded it, and the module path was never looked at.
_GO_REQUIRE_RE = re.compile(
    r"^\s*(?:require\s+)?([\w./~-]+)\s+(v[\w.+-]+)(\s*//\s*indirect)?", re.MULTILINE
)
_GO_KEYWORDS = frozenset({"module", "go", "require", "toolchain", "replace", "exclude", "retract"})

MAX_MANIFESTS = 40
MAX_PACKAGES = 800
# Every ecosystem the miner reads names packages from this alphabet: npm scopes (`@a/b`), Go
# module paths, Maven coordinates, NuGet and Python names. A manifest key outside it — a line
# break, a space, a bracket, a Markdown image — is not a package, and it is prey text that would
# otherwise travel into cards, `gap.md` and served issues.
_PACKAGE_NAME_RE = re.compile(r"[A-Za-z0-9@][A-Za-z0-9@._/+:~^-]{0,213}")


def plausible_package_name(name: str) -> bool:
    return _PACKAGE_NAME_RE.fullmatch(name) is not None


@dataclass
class Package:
    name: str
    spec: str
    kind: str
    ecosystem: str
    manifest: str
    pinned: bool | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def npm_pinned(spec: str) -> bool | None:
    text = spec.strip()
    if not text or text in ("*", "latest", "next"):
        return False
    prefixes = ("npm:", "workspace:", "file:", "link:", "git", "http", "github:", "catalog:")
    if text.startswith(prefixes) or "/" in text:
        return None
    return bool(_NPM_EXACT_RE.match(text.lstrip("=v")))


def split_python_requirement(req: str) -> tuple[str, str] | None:
    body = req.split(";", 1)[0].split("#", 1)[0].strip()
    if not body or body.startswith(("-", "git+", "http", "file:", ".")):
        return None
    match = _PY_REQ_RE.match(body)
    if not match:
        return None
    return match.group(1).lower(), match.group(3)


def python_pinned(spec: str) -> bool:
    return "==" in spec and not spec.strip().startswith(("~=", ">=", "<", ">", "!="))


def parse_package_json(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    data = json.loads(text)
    if not isinstance(data, dict):
        return [], {}
    packages: list[Package] = []
    for field_name, kind in (
        ("dependencies", "runtime"),
        ("devDependencies", "dev"),
        ("peerDependencies", "peer"),
        ("optionalDependencies", "optional"),
    ):
        block = data.get(field_name)
        if isinstance(block, dict):
            for name, spec in block.items():
                if isinstance(name, str) and isinstance(spec, str):
                    packages.append(Package(name, spec, kind, "npm", manifest, npm_pinned(spec)))
    scripts = data.get("scripts")
    workspaces = data.get("workspaces")
    if isinstance(workspaces, dict):
        workspaces = workspaces.get("packages")
    info: dict[str, Any] = {
        "path": manifest,
        "ecosystem": "npm",
        "name": data.get("name") if isinstance(data.get("name"), str) else None,
        "version": data.get("version") if isinstance(data.get("version"), str) else None,
        "private": bool(data.get("private")),
        "type": data.get("type") if isinstance(data.get("type"), str) else None,
        "scripts": {
            k: v for k, v in list(scripts.items())[:128] if isinstance(v, str) and len(v) <= 4096
        }
        if isinstance(scripts, dict)
        else {},
        "engines": data.get("engines") if isinstance(data.get("engines"), dict) else {},
        "package_manager": (
            data.get("packageManager") if isinstance(data.get("packageManager"), str) else None
        ),
        "workspaces": workspaces if isinstance(workspaces, list) else [],
    }
    return packages, info


def _iter_requirements(value: object) -> list[str]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def parse_pyproject(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    data = tomllib.loads(text)
    packages: list[Package] = []
    project = as_dict(data.get("project"))
    build = as_dict(data.get("build-system"))
    tool = as_dict(data.get("tool"))

    def add(reqs: list[str], kind: str) -> None:
        for req in reqs:
            parsed = split_python_requirement(req)
            if parsed:
                name, spec = parsed
                packages.append(Package(name, spec, kind, "python", manifest, python_pinned(spec)))

    add(_iter_requirements(project.get("dependencies")), "runtime")
    optional = project.get("optional-dependencies")
    if isinstance(optional, dict):
        for group, reqs in optional.items():
            add(_iter_requirements(reqs), f"optional:{group}")
    groups = data.get("dependency-groups")
    if isinstance(groups, dict):
        for group, reqs in groups.items():
            add(_iter_requirements(reqs), f"group:{group}")
    add(_iter_requirements(build.get("requires")), "build")
    poetry = as_dict(tool.get("poetry"))
    for section, kind in (("dependencies", "runtime"), ("dev-dependencies", "dev")):
        block = poetry.get(section)
        if isinstance(block, dict):
            for name, spec in block.items():
                if name.lower() == "python":
                    continue
                spec_text = (
                    spec
                    if isinstance(spec, str)
                    else str(spec.get("version", ""))
                    if isinstance(spec, dict)
                    else ""
                )
                packages.append(
                    Package(
                        name.lower(),
                        spec_text,
                        kind,
                        "python",
                        manifest,
                        spec_text.startswith("=="),
                    )
                )
    scripts = project.get("scripts")
    info: dict[str, Any] = {
        "path": manifest,
        "ecosystem": "python",
        "name": project.get("name") if isinstance(project.get("name"), str) else None,
        "version": project.get("version") if isinstance(project.get("version"), str) else None,
        "requires_python": project.get("requires-python")
        if isinstance(project.get("requires-python"), str)
        else None,
        "build_backend": build.get("build-backend")
        if isinstance(build.get("build-backend"), str)
        else None,
        "tools": sorted(str(k) for k in tool),
        "scripts": len(scripts) if isinstance(scripts, dict) else 0,
        "dependency_groups": sorted(str(k) for k in groups) if isinstance(groups, dict) else [],
    }
    return packages, info


def parse_requirements(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    packages: list[Package] = []
    lowered = manifest.lower()
    kind = "dev" if any(tag in lowered for tag in ("dev", "test", "lint", "docs")) else "runtime"
    for line in text.splitlines():
        parsed = split_python_requirement(line)
        if parsed:
            name, spec = parsed
            packages.append(Package(name, spec, kind, "python", manifest, python_pinned(spec)))
    info: dict[str, Any] = {"path": manifest, "ecosystem": "python", "kind": "requirements"}
    if kind == "runtime" and re.search(
        r"(?m)^[^#\n]*--(?:require-hashes\b|hash=sha256:[0-9a-fA-F]{64})", text
    ):
        info["hash_pins"] = True
    return packages, info


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_msbuild(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    root = ET.fromstring(text)
    packages: list[Package] = []
    props: dict[str, str] = {}
    project_refs = 0
    for element in root.iter():
        tag = _local(element.tag)
        if tag == "PackageReference":
            name = element.get("Include") or element.get("Update")
            version = element.get("Version") or element.get("VersionOverride")
            if version is None:
                child = next((c for c in element if _local(c.tag) == "Version"), None)
                version = child.text.strip() if child is not None and child.text else None
            if name:
                spec = version or ""
                pinned = bool(_DOTNET_EXACT_RE.match(spec)) if spec else None
                packages.append(Package(name, spec, "runtime", "dotnet", manifest, pinned))
        elif tag == "PackageVersion":
            name = element.get("Include")
            version = element.get("Version") or ""
            if name:
                packages.append(
                    Package(
                        name,
                        version,
                        "central",
                        "dotnet",
                        manifest,
                        bool(_DOTNET_EXACT_RE.match(version)),
                    )
                )
        elif tag == "ProjectReference":
            project_refs += 1
        elif tag in (
            "TargetFramework", "TargetFrameworks", "OutputType", "Nullable", "LangVersion",
            "TreatWarningsAsErrors", "IsPackable", "IsTestProject", "ImplicitUsings",
            "RestorePackagesWithLockFile", "ManagePackageVersionsCentrally",
            "PackageLicenseExpression", "GenerateDocumentationFile", "EnableNETAnalyzers",
            "AnalysisLevel", "Deterministic", "ContinuousIntegrationBuild",
        ) and element.text:  # fmt: skip
            props[tag] = element.text.strip()
    frameworks = props.get("TargetFrameworks") or props.get("TargetFramework") or ""
    info: dict[str, Any] = {
        "path": manifest,
        "ecosystem": "dotnet",
        "target_frameworks": [f for f in frameworks.split(";") if f],
        "output_type": props.get("OutputType"),
        "project_references": project_refs,
        "properties": props,
    }
    return packages, info


def parse_cargo(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    data = tomllib.loads(text)
    packages: list[Package] = []
    groups = [data, *[as_dict(v) for v in as_dict(data.get("target")).values()]]
    for group in groups:
        for section, kind in (
            ("dependencies", "runtime"),
            ("dev-dependencies", "dev"),
            ("build-dependencies", "build"),
        ):
            block = as_dict(group.get(section))
            for name, spec in block.items():
                version = ""
                if isinstance(spec, str):
                    version = spec
                elif isinstance(spec, dict):
                    version = (
                        "workspace"
                        if spec.get("workspace") is True
                        else str(spec.get("version", ""))
                    )
                packages.append(
                    Package(
                        name,
                        version,
                        kind,
                        "rust",
                        manifest,
                        None if version == "workspace" else version.startswith("="),
                    )
                )
    package = as_dict(data.get("package"))
    info = {
        "path": manifest,
        "ecosystem": "rust",
        "name": package.get("name"),
        "edition": package.get("edition"),
        "workspace": isinstance(data.get("workspace"), dict),
        "workspace_members": as_dict(data.get("workspace")).get("members", []),
        "workspace_dependencies": as_dict(as_dict(data.get("workspace")).get("dependencies")),
    }
    return packages, info


def parse_go_mod(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    packages: list[Package] = []
    block = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.endswith("("):
            block = stripped[:-1].strip()
            continue
        if stripped == ")":
            block = ""
            continue
        if block != "require" and not re.match(r"require\s+", stripped):
            continue
        match = _GO_REQUIRE_RE.match(stripped)
        if match and match.group(1) not in _GO_KEYWORDS:
            packages.append(
                Package(
                    match.group(1),
                    match.group(2),
                    "indirect" if match.group(3) else "runtime",
                    "go",
                    manifest,
                    True,
                )
            )
    go_version = re.search(r"^go\s+(\S+)", text, re.MULTILINE)
    return packages, {
        "path": manifest,
        "ecosystem": "go",
        "go_version": go_version.group(1) if go_version else None,
    }


def parse_maven(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    root = ET.fromstring(text)
    # Namespace agnostic; do not expand entities or inherit/fetch a parent POM.
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    props = {e.tag: (e.text or "").strip() for e in root.findall("./properties/*")}
    managed = {
        ((d.findtext("groupId") or "").strip(), (d.findtext("artifactId") or "").strip()): (
            d.findtext("version") or ""
        ).strip()
        for d in root.findall("./dependencyManagement/dependencies/dependency")
    }
    packages: list[Package] = []
    unresolved: list[str] = []
    for dependency in root.findall("./dependencies/dependency"):
        group = (dependency.findtext("groupId") or "").strip()
        artifact = (dependency.findtext("artifactId") or "").strip()
        if not group or not artifact:
            continue
        version = (dependency.findtext("version") or managed.get((group, artifact), "")).strip()
        expanded = _expand_maven_properties(version, props)
        if expanded is None:
            # A property that expands into a huge string is a hostile or broken POM; record the
            # coordinate as unresolved instead of building it.
            version = version[:_MAX_MAVEN_VERSION]
            unresolved.append(f"{group}:{artifact}")
        else:
            version = expanded
            if "${" in version or not version:
                unresolved.append(f"{group}:{artifact}")
        scope = (dependency.findtext("scope") or "compile").strip()
        packages.append(
            Package(
                f"{group}:{artifact}",
                version,
                "dev" if scope == "test" else "runtime",
                "jvm",
                manifest,
                bool(version) and not any(c in version for c in "${[,()]+"),
            )
        )
    return packages, {
        "path": manifest,
        "ecosystem": "jvm",
        "package_manager": "maven",
        "unresolved_versions": sorted(unresolved),
        "modules": [e.text for e in root.findall("./modules/module") if e.text],
    }


_MAVEN_PROPERTY = re.compile(r"\$\{([^}]+)\}")
_MAX_MAVEN_VERSION = 256


def _expand_maven_properties(version: str, props: dict[str, str]) -> str | None:
    """Expand ``${name}`` references, or None once a version would exceed a sane length.

    Properties may reference properties, so a few hundred bytes can describe gigabytes (one
    property naming another 25,000 times). The length of each round is computed from the match
    spans before the string is built.
    """
    for _ in range(8):
        matches = list(_MAVEN_PROPERTY.finditer(version))
        if not matches:
            return version
        length = len(version) + sum(len(props.get(m[1], m[0])) - len(m[0]) for m in matches)
        if length > _MAX_MAVEN_VERSION:
            return None
        replaced = _MAVEN_PROPERTY.sub(lambda m: props.get(m[1], m[0]), version)
        if replaced == version:
            return version
        version = replaced
    return version


# What can start a comment or a string literal in a Groovy or Kotlin build script.
_GRADLE_TOKEN_RE = re.compile(r"/\*|//|'''|\"\"\"|['\"]")
# Each literal runs to its closing quote, past escapes. An unclosed one-line literal ends with
# its line and an unclosed triple-quoted one with the file, so no literal is scanned twice.
_GRADLE_STRING_RES: dict[str, re.Pattern[str]] = {
    "'": re.compile(r"'(?:[^'\\\n]++|\\.)*+'?"),
    '"': re.compile(r'"(?:[^"\\\n]++|\\.)*+"?'),
    "'''": re.compile(r"'''(?:[^'\\]++|\\.|'(?!''))*+(?:'''|\Z)", re.DOTALL),
    '"""': re.compile(r'"""(?:[^"\\]++|\\.|"(?!""))*+(?:"""|\Z)', re.DOTALL),
}


def _strip_gradle_comments(text: str) -> str:
    """Drop `//` and `/* */` comments outside string literals, in one pass over the text.

    `exclude 'META-INF/*.kotlin_module'` is a string, not a comment. A `/*` that never closes
    is not a comment either, as it was for the old pattern, and it is known to be unclosed
    without a scan: no `*/` follows it. `/\\*.*?\\*/` rescanned the rest of the text from every
    unclosed `/*`, which is quadratic in prey bytes (#329).
    """
    last_close = text.rfind("*/")
    kept: list[str] = []
    position = 0
    while (token := _GRADLE_TOKEN_RE.search(text, position)) is not None:
        start, mark = token.start(), token.group()
        if mark == "//":
            end = text.find("\n", start)
            kept.append(text[position:start])
            position = len(text) if end < 0 else end
        elif mark == "/*" and last_close >= start + 2:
            kept.append(text[position:start])
            position = text.index("*/", start + 2) + 2
        elif mark == "/*":
            kept.append(text[position : start + 2])
            position = start + 2
        else:
            literal = _GRADLE_STRING_RES[mark].match(text, start)
            end = literal.end() if literal is not None else start + len(mark)
            kept.append(text[position:end])
            position = end
    kept.append(text[position:])
    return "".join(kept)


# `\s*(?:\(\s*)?` rather than `\s*\(?\s*`: two adjacent `\s*` split one whitespace run in
# quadratically many ways before the quote fails to match.
_GRADLE_COORDINATE_RE = re.compile(
    r"(?m)^[ \t]*(implementation|api|compileOnly|runtimeOnly|"
    r"testImplementation|testRuntimeOnly|annotationProcessor)\s*(?:\(\s*)?"
    r"(['\"])([\w.-]+):([\w.-]+):([^'\"\n]+)\2"
)


def parse_gradle(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    # Only literal coordinates. Gradle is executable: interpolation/catalogs are never run.
    cleaned = _strip_gradle_comments(text)
    packages: list[Package] = []
    for match in _GRADLE_COORDINATE_RE.finditer(cleaned):
        kind, _, group, artifact, spec = match.groups()
        packages.append(
            Package(
                f"{group}:{artifact}",
                spec,
                "dev" if kind.startswith("test") else "runtime",
                "jvm",
                manifest,
                not any(c in spec for c in "$+[,]"),
            )
        )
    declarations = len(
        re.findall(
            r"(?m)^[ \t]*(?:implementation|api|compileOnly|runtimeOnly|"
            r"testImplementation|testRuntimeOnly|annotationProcessor)\b",
            cleaned,
        )
    )
    return packages, {
        "path": manifest,
        "ecosystem": "jvm",
        "package_manager": "gradle",
        "unresolved_declarations": max(0, declarations - len(packages)),
    }


def parse_composer(text: str, manifest: str) -> tuple[list[Package], dict[str, Any]]:
    data = as_dict(json.loads(text))
    packages: list[Package] = []
    platform: dict[str, str] = {}
    for section, kind in (("require", "runtime"), ("require-dev", "dev")):
        for name, value in as_dict(data.get(section)).items():
            if not isinstance(value, str):
                continue
            if name == "php" or name.startswith("ext-"):
                platform[name] = value
            else:
                packages.append(Package(name, value, kind, "php", manifest, npm_pinned(value)))
    return packages, {
        "path": manifest,
        "ecosystem": "php",
        "name": data.get("name"),
        "platform": platform,
        "autoload_kinds": sorted(as_dict(data.get("autoload"))),
    }


def parse_manifest(info: FileInfo, text: str) -> tuple[list[Package], dict[str, Any]] | None:
    name = info.name
    lowered = name.lower()
    if lowered == "gemfile.lock":
        rows, meta = ruby_lock(text, info.path)
        return [Package(**row) for row in rows], meta
    if lowered == "package.json":
        return parse_package_json(text, info.path)
    if lowered == "pyproject.toml":
        return parse_pyproject(text, info.path)
    if lowered.startswith("requirements") and lowered.endswith(".txt"):
        return parse_requirements(text, info.path)
    if info.ext in {".csproj", ".fsproj", ".vbproj"} or name == "Directory.Packages.props":
        return parse_msbuild(text, info.path)
    if lowered == "cargo.toml":
        return parse_cargo(text, info.path)
    if lowered == "go.mod":
        return parse_go_mod(text, info.path)
    if lowered == "pom.xml":
        return parse_maven(text, info.path)
    if lowered in {"build.gradle", "build.gradle.kts"}:
        return parse_gradle(text, info.path)
    if lowered == "composer.json":
        return parse_composer(text, info.path)
    return None


def _package_manager(ecosystem: str, lockfiles: list[str], npm_field: str | None) -> str | None:
    if ecosystem == "npm":
        if npm_field:
            return npm_field.split("@", 1)[0]
        for lock, manager in (
            ("pnpm-lock.yaml", "pnpm"),
            ("yarn.lock", "yarn"),
            ("bun.lock", "bun"),
            ("bun.lockb", "bun"),
            ("package-lock.json", "npm"),
        ):
            if any(path.endswith(lock) for path in lockfiles):
                return manager
        return "npm"
    if ecosystem == "python":
        for lock, manager in (
            ("uv.lock", "uv"),
            ("poetry.lock", "poetry"),
            ("pdm.lock", "pdm"),
            ("Pipfile.lock", "pipenv"),
        ):
            if any(path.endswith(lock) for path in lockfiles):
                return manager
        return "pip"
    if ecosystem == "dotnet":
        return "nuget"
    return {"rust": "cargo", "go": "go", "php": "composer", "jvm": "maven/gradle"}.get(ecosystem)


class DepsMiner:
    name = "deps"
    requires: tuple[str, ...] = ("inventory",)
    json_file = "deps.json"
    md_file = None

    def run(self, ctx: MineContext) -> MinerResult:
        files = ctx.files()
        manifests = sorted(
            (
                f
                for f in files
                if f.manifest_kind
                in {"npm", "python", "dotnet", "rust", "go", "maven", "gradle", "php", "ruby"}
                and not f.vendored
                and not f.generated
                and f.ext not in {".sln", ".slnx"}
                and f.name
                not in {"global.json", "Directory.Build.props", "Pipfile", "setup.py", "setup.cfg"}
            ),
            key=lambda f: (f.depth, f.path),
        )
        packages: list[Package] = []
        infos: list[dict[str, Any]] = []
        warnings: list[str] = []
        for info in manifests[:MAX_MANIFESTS]:
            text = ctx.read(info.path, limit=262_144)
            try:
                parsed = parse_manifest(info, text)
            except (
                ValueError,
                tomllib.TOMLDecodeError,
                ET.ParseError,
                # Hostile nesting exhausts the parser's stack, not its grammar (#330).
                RecursionError,
                MemoryError,
            ) as exc:
                warnings.append(f"could not parse {info.path}: {type(exc).__name__}")
                continue
            if parsed is None:
                continue
            found, meta = parsed
            named = [package for package in found if plausible_package_name(package.name)]
            if len(named) < len(found):
                warnings.append(
                    f"{len(found) - len(named)} dependency name(s) in {info.path} are not package "
                    "names and were dropped"
                )
            packages.extend(named)
            infos.append(meta)
        if len(manifests) > MAX_MANIFESTS:
            warnings.append(f"{len(manifests) - MAX_MANIFESTS} manifests not parsed (limit)")

        lockfiles = [
            {"path": f.path, "ecosystem": LOCKFILES[f.name]}
            for f in files
            if f.lockfile and not f.vendored and f.depth <= 3
        ]
        ecosystems = sorted({p.ecosystem for p in packages} | {m["ecosystem"] for m in infos})
        policies: dict[str, dict[str, Any]] = {}
        root_npm = next(
            (m for m in infos if m.get("ecosystem") == "npm" and m["path"] == "package.json"), None
        )
        for eco in ecosystems:
            own = [p for p in packages if p.ecosystem == eco and p.kind not in {"central"}]
            judged = [p for p in own if p.pinned is not None]
            pinned = sum(1 for p in judged if p.pinned)
            eco_locks = [lock["path"] for lock in lockfiles if lock["ecosystem"] == eco]
            central = any(
                m.get("ecosystem") == "dotnet"
                and str(m.get("properties", {}).get("ManagePackageVersionsCentrally", "")).lower()
                == "true"
                for m in infos
            )
            policies[eco] = {
                "packages": len(own),
                "runtime": sum(1 for p in own if p.kind == "runtime"),
                "dev": sum(1 for p in own if p.kind != "runtime"),
                "pinned_ratio": round(pinned / len(judged), 2) if judged else None,
                "lockfiles": eco_locks,
                "package_manager": _package_manager(
                    eco, eco_locks, root_npm.get("package_manager") if root_npm else None
                ),
                "central_package_management": central if eco == "dotnet" else None,
            }
        names = {
            eco: sorted({p.name.lower() for p in packages if p.ecosystem == eco})
            for eco in ecosystems
        }
        target_frameworks = sorted(
            {
                tf
                for m in infos
                if m.get("ecosystem") == "dotnet"
                for tf in m.get("target_frameworks", [])
            }
        )
        data: dict[str, Any] = {
            "ecosystems": ecosystems,
            "package_count": len(packages),
            "packages": [p.to_dict() for p in packages[:MAX_PACKAGES]],
            "manifests": infos,
            "lockfiles": lockfiles,
            "policies": policies,
            "npm_scripts": root_npm["scripts"] if root_npm else {},
            "engines": root_npm["engines"] if root_npm else {},
            "workspaces": root_npm["workspaces"] if root_npm else [],
            "target_frameworks": target_frameworks,
            "requires_python": next(
                (m["requires_python"] for m in infos if m.get("requires_python")), None
            ),
            "build_backend": next(
                (m["build_backend"] for m in infos if m.get("build_backend")), None
            ),
            "python_tools": sorted({t for m in infos for t in m.get("tools", [])}),
        }
        extra = {"packages": packages, "names": names, "manifests": infos}
        return MinerResult(self.name, data, extra=extra, warnings=warnings)
