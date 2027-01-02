"""Build our package, install it into isolated uv tool homes, and exercise the installed CLI.

Only HungryCrab's own trusted build/install commands run. The synthetic repositories are data;
their workflows and files are never executed. User tool installs and host configuration stay put.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

import anyio
from mcp_probe import probe

ROOT = Path(__file__).resolve().parents[1]


def installer_environment(directory: Path) -> dict[str, str]:
    """Allow only process necessities; npm never inherits developer/cloud credentials."""
    keys = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "SYSTEMDRIVE"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keys}
    home = directory / "installer-home"
    home.mkdir()
    temporary = home / "tmp"
    temporary.mkdir()
    env.update(
        {
            "HOME": str(home),
            "USERPROFILE": str(home),
            "APPDATA": str(home / "appdata"),
            "LOCALAPPDATA": str(home / "localappdata"),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_CACHE_HOME": str(home / "cache"),
            "TEMP": str(temporary),
            "TMP": str(temporary),
            "TMPDIR": str(temporary),
            "NPM_CONFIG_CACHE": str(home / "npm-cache"),
            "NPM_CONFIG_USERCONFIG": str(home / ".npmrc"),
            "NPM_CONFIG_GLOBALCONFIG": str(home / "global.npmrc"),
            "NPM_CONFIG_REGISTRY": "https://registry.npmjs.org",
            "NPM_CONFIG_IGNORE_SCRIPTS": "true",
            "NPM_CONFIG_AUDIT": "false",
            "NPM_CONFIG_FUND": "false",
            "DO_NOT_TRACK": "1",
            "DISABLE_TELEMETRY": "1",
            "CI": "true",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
    )
    return env


def run(args: list[str], *, cwd: Path, env: dict[str, str], code: int = 0) -> str:
    result = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=False,
    )
    if result.returncode != code:
        raise RuntimeError(
            f"{args[0]} exited {result.returncode}, expected {code}: {result.stderr[-2000:]}"
        )
    return result.stdout


def isolated_inventory_smoke(interpreter: Path, directory: Path, env: dict[str, str]) -> None:
    """Qualify installed private A2 modules without network or real credentials."""
    worker_env = {key: value for key, value in env.items() if key.upper() == "SYSTEMROOT"}
    result = subprocess.run(
        [str(interpreter), "-I", "-m", "hungry_crab.artifact_inventory_worker"],
        cwd=directory,
        env=worker_env,
        input=b'["","https://invalid.example/",100,1]',
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode != 1 or result.stdout or result.stderr:
        raise RuntimeError("installed inventory worker did not refuse silently")
    program = (
        "from time import monotonic\n"
        "from hungry_crab.artifact_inventory_supervisor import IsolatedAttestationHTTPS\n"
        "from hungry_crab.errors import CrabError\n"
        "try:\n"
        "    IsolatedAttestationHTTPS('', deadline=monotonic()+15)"
        "('https://invalid.example/', 100)\n"
        "except CrabError as exc:\n"
        "    assert str(exc) == 'REMOTE_VERIFICATION_REQUIRED: isolated inventory worker refused'\n"
        "else:\n"
        "    raise AssertionError('invalid inventory request accepted')\n"
    )
    run([str(interpreter), "-I", "-c", program], cwd=directory, env=worker_env)
    print("PASS: installed isolated inventory worker and supervisor refusal")


def repositories(workspace: Path, env: dict[str, str]) -> None:
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    for name in ("prey", "maw"):
        path = workspace / name
        path.mkdir(parents=True)
        (path / "LICENSE").write_text(license_text, encoding="utf-8")
        (path / "README.md").write_text(f"# {name}\n", encoding="utf-8")
        (path / "pyproject.toml").write_text(
            f'[project]\nname = "{name}"\nversion = "1.0.0"\n', encoding="utf-8"
        )
        if name == "prey":
            workflow = path / ".github" / "workflows" / "ci.yml"
            workflow.parent.mkdir(parents=True)
            workflow.write_text(
                "name: CI\non: [push]\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - run: pytest\n      - run: ruff check .\n",
                encoding="utf-8",
            )
        run(["git", "init", "-b", "main"], cwd=path, env=env)
        run(["git", "add", "."], cwd=path, env=env)
        run(
            [
                "git",
                "-c",
                "user.name=Install Test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "core.hooksPath=",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-m",
                "test: synthetic install fixture",
            ],
            cwd=path,
            env=env,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skills", action="store_true", help="also install our eat skill with npx")
    parser.add_argument(
        "--offline", action="store_true", help="use cached build/install dependencies"
    )
    parser.add_argument(
        "--module-only",
        action="store_true",
        help="exercise interpreter routes when shims are blocked",
    )
    args = parser.parse_args()
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("uv is required for the installation acceptance test")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"GH_TOKEN", "GITHUB_TOKEN", "PYTHONPATH"}
    }
    env.update(PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1")
    if args.offline:
        env["UV_OFFLINE"] = "true"
    with tempfile.TemporaryDirectory(prefix="crab install ") as temporary:
        directory = Path(temporary)
        built = directory / "dist"
        run([uv, "build", "--out-dir", str(built)], cwd=ROOT, env=env)
        wheel = next(built.glob("*.whl"))
        archive = next(built.glob("*.tar.gz"))
        workspace = directory / "workspace"
        repositories(workspace, env)
        for extra, package in (
            ("base", archive),
            ("base", wheel),
            ("mcp", archive),
            ("mcp", wheel),
        ):
            case = f"{extra}-{'wheel' if package == wheel else 'sdist'}"
            home = directory / case
            started = time.monotonic()
            bin_dir = home / "bin"
            tool_env = {
                **env,
                "UV_TOOL_DIR": str(home / "tools"),
                "UV_TOOL_BIN_DIR": str(bin_dir),
                "UV_CACHE_DIR": str(home / "cache"),
            }
            requirement = f"hungry-crab{'[mcp]' if extra == 'mcp' else ''} @ {package.as_uri()}"
            run(
                [uv, "tool", "install", "--python", sys.executable, requirement],
                cwd=directory,
                env=tool_env,
            )
            command = str(bin_dir / ("crab.exe" if os.name == "nt" else "crab"))
            interpreter = (
                home
                / "tools"
                / "hungry-crab"
                / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            )
            module = [str(interpreter), "-m", "hungry_crab"]
            run(
                [
                    str(interpreter),
                    "-I",
                    "-c",
                    (
                        "from importlib.metadata import requires; "
                        "assert any(r.lower().replace(' ', '') == 'pyyaml>=6.0.5' "
                        "for r in requires('hungry-crab') or [])"
                    ),
                ],
                cwd=directory,
                env=tool_env,
            )
            conflict = subprocess.run(
                [
                    uv,
                    "pip",
                    "install",
                    "--dry-run",
                    "--python",
                    str(interpreter),
                    requirement,
                    "pyyaml==6.0.4",
                ],
                cwd=directory,
                env=tool_env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=180,
                check=False,
            )
            diagnostic = (conflict.stdout + conflict.stderr).lower()
            if (
                conflict.returncode == 0
                or "pyyaml" not in diagnostic
                or "6.0.4" not in diagnostic
                or "6.0.5" not in diagnostic
                or "no solution found" not in diagnostic
            ):
                raise RuntimeError("expected a dependency resolution conflict for old PyYAML")
            run(
                [
                    str(interpreter),
                    "-I",
                    "-c",
                    (
                        "from importlib.util import find_spec; "
                        "from importlib.resources import files; "
                        "assert files('hungry_crab').joinpath('data/scoring.yml').is_file(); "
                        f"assert (find_spec('mcp') is not None) == {extra == 'mcp'}"
                    ),
                ],
                cwd=directory,
                env=tool_env,
            )
            if not args.module_only:
                assert (
                    run([command, "--version"], cwd=directory, env=tool_env).strip()
                    == f"crab {version}"
                )
            assert (
                run([*module, "--version"], cwd=directory, env=tool_env).strip()
                == f"crab {version}"
            )
            assert "discover" in run([*module, "--help"], cwd=directory, env=tool_env)
            isolated_inventory_smoke(interpreter, directory, tool_env)
            launcher = directory / f"{case} краб route.py"
            run([*module, "launcher", str(launcher)], cwd=directory, env=tool_env)
            invocation = [str(interpreter), str(launcher)]
            assert (
                run([*invocation, "--version"], cwd=directory, env=tool_env).strip()
                == f"crab {version}"
            )
            run(
                [uv, "tool", "install", "--force", "--python", sys.executable, requirement],
                cwd=directory,
                env=tool_env,
            )
            run([*module, "launcher", str(launcher)], cwd=directory, env=tool_env)
            assert (
                run([*invocation, "--version"], cwd=directory, env=tool_env).strip()
                == f"crab {version}"
            )
            digest = directory / f"{case}-digest"
            run(
                [
                    *invocation,
                    "digest",
                    str(workspace / "prey"),
                    "--out",
                    str(digest),
                    "--maw-license",
                    "MIT",
                    "--fail-on-miner-error",
                    "--fail-on-loss",
                ],
                cwd=directory,
                env=tool_env,
            )
            report = directory / f"{case}-report.html"
            run(
                [*invocation, "report", str(digest), "--out", str(report)],
                cwd=directory,
                env=tool_env,
            )
            assert "Miner health" in report.read_text(encoding="utf-8")
            check = run(
                [*invocation, "mcp", "--check"],
                cwd=directory,
                env=tool_env,
                code=0 if extra == "mcp" else 2,
            )
            if extra == "mcp":
                assert json.loads(check)["tools"] == ["crab_digest", "crab_menu"]
                anyio.run(probe, invocation, workspace, directory / f"{case}-cache")
            print(
                f"PASS: {case}, module/launcher, reinstall, digest and HTML "
                f"in {time.monotonic() - started:.1f}s"
            )
        if args.skills:
            npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
            node = shutil.which("node")
            if npm is None or node is None:
                raise RuntimeError("npm and Node.js are required for --skills")
            installer = directory / "skills-installer"
            installer.mkdir()
            for name in ("package.json", "package-lock.json"):
                shutil.copyfile(ROOT / "scripts" / "skills-installer" / name, installer / name)
            installer_env = installer_environment(directory)
            run(
                [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                cwd=installer,
                env=installer_env,
            )
            project = directory / "skills consumer"
            project.mkdir()
            run(
                [
                    node,
                    str(installer / "node_modules" / "skills" / "bin" / "cli.mjs"),
                    "add",
                    str(ROOT / "skills" / "eat"),
                    "--skill",
                    "eat",
                    "--agent",
                    "codex",
                    "--copy",
                    "--yes",
                ],
                cwd=project,
                env=installer_env,
            )
            assert (project / ".agents" / "skills" / "eat" / "SKILL.md").read_bytes() == (
                ROOT / "skills" / "eat" / "SKILL.md"
            ).read_bytes()
            print(
                "PASS: locked skills installer copies our portable eat skill in an isolated project"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
