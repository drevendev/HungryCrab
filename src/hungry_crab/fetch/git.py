"""A thin, read-mostly wrapper around the git executable.

Only plumbing that cannot execute repository content is used (clone, fetch, log, for-each-ref,
rev-list, rev-parse). Hooks are never installed by the crab, prompts are disabled, and output is
decoded leniently so odd commit messages cannot break a digest.

A repository's own configuration is not the crab's: a local directory eaten as prey brings its
`.git/config` with it (#134), and several keys there make read-only commands start programs.
Every command runs with those keys overridden — the filesystem monitor, signature checks, the
external diff and textconv drivers, and every filter driver the repository configures.

A populated submodule is a repository of its own, with a config (`.git/modules/<name>/config`)
that the filter listing never reads, so no command may start a child git inside one: none
looks into a submodule's working tree, summarises it or recurses into it.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..effect_guard import check_effect
from ..errors import ExternalCommandError, ToolMissingError
from .acquisition import CURRENT, AcquisitionLimitError
from .bounded import ResponseTooLargeError, run_bounded

SAFE_CONFIG: tuple[str, ...] = (
    "-c", "core.quotepath=off",
    "-c", "core.longpaths=true",
    "-c", "i18n.logOutputEncoding=utf-8",
    "-c", "core.pager=cat",
    "-c", "color.ui=never",
    # A filesystem monitor is a program git runs on every index refresh (`diff HEAD`,
    # `ls-files`), and `log.showSignature` runs `gpg.program` for every commit logged.
    "-c", "core.fsmonitor=false",
    "-c", "log.showSignature=false",
    # Whether a submodule is dirty is asked of a child `git status` inside it; a summary
    # (`status.submoduleSummary`, `diff.submodule=diff`) and recursion (`submodule.recurse`,
    # fetch's on-demand default) start child commands there too. Each child reads the
    # submodule's own config, whose filter and diff drivers nothing here has emptied.
    "-c", "diff.ignoreSubmodules=dirty",
    "-c", "diff.submodule=short",
    "-c", "status.submoduleSummary=false",
    "-c", "submodule.recurse=false",
    "-c", "fetch.recurseSubmodules=false",
)  # fmt: skip
# Commands that produce diffs run the external diff and textconv drivers a repository names.
_DIFF_COMMANDS = frozenset({"diff", "log", "show"})
_NO_DIFF_DRIVERS = ("--no-ext-diff", "--no-textconv")
# A submodule's `ignore` setting in `.gitmodules` or the repository config outranks
# `diff.ignoreSubmodules`, and only the command-line option outranks it. `dirty` never looks
# inside a submodule's working tree but still reports the commit a superproject records, so a
# changed or added gitlink stays visible to the diffs the publication guards read.
# The plumbing `diff-files` and `diff-index` read no `diff.*` config at all.
_SUBMODULE_COMMANDS = frozenset({*_DIFF_COMMANDS, "status", "diff-files", "diff-index"})
_NO_SUBMODULE_WORKTREES = "--ignore-submodules=dirty"
# `describe --dirty` and `--broken` compare the working tree with no way to leave submodules out.
_DESCRIBE_WORKTREE = ("--dirty", "--broken")
# Global options before the subcommand that take their value as the next argument.
_GLOBAL_OPTIONS_WITH_VALUE = frozenset({"-c", "-C", "--git-dir", "--work-tree", "--namespace"})
_FILTER_KEYS = ("clean", "smudge", "process")


def guarded_arguments(args: tuple[str, ...]) -> tuple[str, ...]:
    """``args`` with the options that keep a command out of drivers and submodule trees.

    The subcommand is found after any global options, so ``-c key=value diff`` is guarded
    like ``diff``. A command that cannot be kept out of submodule working trees is refused.
    """
    at = 0
    while at < len(args) and args[at].startswith("-"):
        at += 2 if args[at] in _GLOBAL_OPTIONS_WITH_VALUE else 1
    if at >= len(args):
        return args
    name, rest = args[at], args[at + 1 :]
    if name == "describe" and any(arg.startswith(_DESCRIBE_WORKTREE) for arg in rest):
        raise ExternalCommandError(
            "git describe --dirty/--broken would inspect submodule working trees; "
            "the crab does not run it"
        )
    if name not in _SUBMODULE_COMMANDS:
        return args
    drivers = _NO_DIFF_DRIVERS if name in _DIFF_COMMANDS else ()
    return (*args[:at], name, *drivers, _NO_SUBMODULE_WORKTREES, *rest)


def git_executable() -> str:
    exe = shutil.which("git")
    if not exe:
        raise ToolMissingError(
            "git is not installed or not on PATH",
            hint="install Git from https://git-scm.com/downloads",
        )
    return exe


def git_env() -> dict[str, str]:
    env = dict(os.environ)
    if CURRENT.get() is not None:
        # Only credentials and neutral drivers added below may enter the scoped command.
        # Inherited URL-specific proxy settings outrank a general http.proxy setting.
        for key in list(env):
            if key.startswith("GIT_CONFIG_") or key == "GIT_CONFIG":
                env.pop(key)
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_PAGER": "cat",
            "PAGER": "cat",
            "GIT_OPTIONAL_LOCKS": "0",
            # The prey's LFS content is never worth fetching: the miners read files as data and
            # nothing is ever built or run, so a pointer tells them everything a two-gigabyte
            # blob would. Without this, a clone downloads it — and the GitHub `size` field that
            # `sniff` warns on counts only the packed git objects, so no preflight on that number
            # could bound what lands on disk.
            "GIT_LFS_SKIP_SMUDGE": "1",
        }
    )
    return env


def filter_drivers(listing: str) -> list[str]:
    """Driver names from ``git config --null --name-only --get-regexp ^filter\\.`` output."""

    names: list[str] = []
    for key in listing.split("\0"):
        key = key.strip("\n")
        if not key.startswith("filter.") or key.count(".") < 2:
            continue
        name = key[len("filter.") : key.rindex(".")]
        if name not in names:
            names.append(name)
    return names


def neutral_filter_env(names: list[str], base: dict[str, str]) -> dict[str, str]:
    """``GIT_CONFIG_*`` entries that empty each named filter driver; an empty command is none.

    A clean filter runs whenever git hashes a working-tree file it cannot match by stat, as
    `git diff HEAD` does on a copied or dirty tree, and the repository chooses both the driver
    (`.gitattributes`) and its command (`.git/config`). The entries go through the environment
    rather than ``-c`` so that a driver name holding ``=`` cannot split its own key.
    """

    try:
        count = int(base.get("GIT_CONFIG_COUNT", "0") or "0")
    except ValueError:
        count = 0
    env: dict[str, str] = {}
    for name in names:
        for key, value in (*((k, "") for k in _FILTER_KEYS), ("required", "false")):
            env[f"GIT_CONFIG_KEY_{count}"] = f"filter.{name}.{key}"
            env[f"GIT_CONFIG_VALUE_{count}"] = value
            count += 1
    if env:
        env["GIT_CONFIG_COUNT"] = str(count)
    return env


class GitRunner:
    """Run git commands in one working directory."""

    def __init__(
        self,
        cwd: Path,
        *,
        timeout: float = 600.0,
        github_token: str | None = None,
        auth_host: str = "github.com",
        lazy_fetch: bool = True,
    ) -> None:
        self.cwd = cwd
        self.timeout = timeout
        self.lazy_fetch = lazy_fetch
        self._exe: str | None = None
        self._filters: dict[str, list[str]] = {}
        self._github_token = github_token
        if auth_host not in {"github.com", "gitlab.com"}:
            raise ValueError("unsupported git credential host")
        self._auth_host = auth_host

    @staticmethod
    def available() -> bool:
        return shutil.which("git") is not None

    @property
    def exe(self) -> str:
        if self._exe is None:
            self._exe = git_executable()
        return self._exe

    def _filter_drivers(self, where: Path, env: dict[str, str]) -> list[str]:
        """The filter drivers configured where a command runs, listed once per directory.

        Reading configuration runs nothing. Scoped acquisition uses its sanitized environment,
        output caps and process-group deadline here too; a scoped read failure fails closed.
        Outside acquisition, a failed listing retains the existing empty-driver fallback.
        """
        key = str(where)
        if key not in self._filters:
            budget = CURRENT.get()
            try:
                command = [
                    self.exe,
                    "config",
                    "--null",
                    "--name-only",
                    "--get-regexp",
                    r"^filter\.",
                ]
                if budget is not None:
                    proc = budget.run_git(command, where, budget.git_env(env), self.timeout)
                    budget.check()
                else:
                    proc = subprocess.run(
                        command,
                        cwd=key,
                        capture_output=True,
                        env=env,
                        timeout=self.timeout,
                        check=False,
                    )
                ok = proc.returncode == 0
                listing = proc.stdout.decode("utf-8", errors="replace") if ok else ""
            except (OSError, subprocess.TimeoutExpired, ResponseTooLargeError) as exc:
                if budget is not None:
                    budget.check()
                    raise ExternalCommandError(
                        "Git filter configuration exceeds scoped read limits"
                    ) from exc
                listing = ""
            self._filters[key] = filter_drivers(listing)
        return self._filters[key]

    def run(
        self,
        *args: str,
        check: bool = True,
        timeout: float | None = None,
        cwd: Path | None = None,
        stdout_limit: int | None = None,
    ) -> str:
        """Run ``git <args>`` and return stdout as text."""
        return self._run(
            *args, check=check, timeout=timeout, cwd=cwd, stdout_limit=stdout_limit
        ).decode("utf-8", errors="replace")

    def run_bytes(
        self,
        *args: str,
        stdout_limit: int,
        timeout: float | None = None,
        cwd: Path | None = None,
    ) -> bytes:
        """Read exact stdout bytes, with a mandatory capture limit and checked exit status."""
        if isinstance(stdout_limit, bool) or not isinstance(stdout_limit, int) or stdout_limit <= 0:
            raise ValueError("Git output byte limit must be a positive integer")
        return self._run(
            *args, timeout=timeout, cwd=cwd, stdout_limit=stdout_limit, raw_output=True
        )

    def _run(
        self,
        *args: str,
        check: bool = True,
        timeout: float | None = None,
        cwd: Path | None = None,
        stdout_limit: int | None = None,
        raw_output: bool = False,
    ) -> bytes:
        args = guarded_arguments(args)
        command = [self.exe, *SAFE_CONFIG, *args]
        limit = timeout or self.timeout
        where = cwd or self.cwd
        env = git_env()
        if not self.lazy_fetch:
            env["GIT_NO_LAZY_FETCH"] = "1"
        if self._github_token:
            # Process-local credentials never appear in argv, clone URLs or .git/config.
            count = int(env.get("GIT_CONFIG_COUNT", "0") or "0")
            user = "oauth2" if self._auth_host == "gitlab.com" else "x-access-token"
            credential = base64.b64encode(f"{user}:{self._github_token}".encode()).decode()
            env[f"GIT_CONFIG_KEY_{count}"] = f"http.https://{self._auth_host}/.extraheader"
            env[f"GIT_CONFIG_VALUE_{count}"] = f"AUTHORIZATION: basic {credential}"
            env["GIT_CONFIG_COUNT"] = str(count + 1)
        env.update(neutral_filter_env(self._filter_drivers(where, env), env))
        budget = CURRENT.get()
        if budget is not None:
            env = budget.git_env(env)
        at = 0
        while at < len(args) and args[at].startswith("-"):
            at += 2 if args[at] in _GLOBAL_OPTIONS_WITH_VALUE else 1
        hooks: tempfile.TemporaryDirectory[str] | None = None
        if at < len(args) and args[at] in {"fetch", "push", "update-ref"}:
            hooks = tempfile.TemporaryDirectory(
                prefix="crab-no-hooks-", dir=budget.volume if budget is not None else None
            )
            # The last command-line configuration before the subcommand outranks inherited
            # and caller-supplied hook settings. An empty value would re-enable .git/hooks.
            position = 1 + len(SAFE_CONFIG) + at
            command[position:position] = ["-c", f"core.hooksPath={hooks.name}"]
        try:
            if hooks is not None:
                check_effect()
            if budget is not None:
                if raw_output:
                    assert stdout_limit is not None
                    proc = budget.run_git(command, where, env, limit, stdout_limit=stdout_limit)
                else:
                    proc = budget.run_git(command, where, env, limit)
            elif stdout_limit is not None:
                proc = run_bounded(
                    command,
                    cwd=str(where),
                    env=env,
                    timeout=limit,
                    stdout_limit=stdout_limit,
                    stderr_limit=65_536,
                    process_group=True,
                )
            else:
                proc = subprocess.run(
                    command,
                    cwd=str(where),
                    capture_output=True,
                    env=env,
                    timeout=limit,
                    check=False,
                )
        except subprocess.TimeoutExpired as exc:
            if budget is not None:
                budget.check()
            raise ExternalCommandError(f"git {args[0]} timed out after {limit:.0f}s") from exc
        except OSError as exc:
            raise ExternalCommandError(f"failed to run git: {exc}") from exc
        except ResponseTooLargeError as exc:
            if budget is not None:
                budget.check()
            raise ExternalCommandError("Git command exceeded its captured-output limit") from exc
        finally:
            if hooks is not None:
                hooks.cleanup()
        if budget is not None:
            budget.check()
        if check and proc.returncode != 0:
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            if budget is not None and (
                budget.disk_exhausted()
                or any(
                    marker in stderr.lower()
                    for marker in ("no space left", "disk full", "not enough space", "disk quota")
                )
            ):
                raise AcquisitionLimitError(
                    "acquisition disk capacity exhausted",
                    hint="raise the fixed-volume acquisition disk limit "
                    "or choose smaller prey/history",
                )
            shown = " ".join(args[:2])
            raise ExternalCommandError(
                f"git {shown} failed (exit {proc.returncode}): {stderr[-800:]}"
            )
        return proc.stdout

    def try_run(
        self,
        *args: str,
        timeout: float | None = None,
        stdout_limit: int | None = None,
        propagate_spawn_error: bool = False,
    ) -> str | None:
        """Return None for Git command failure, unless a requested process start failed."""
        try:
            if stdout_limit is None:
                return self.run(*args, check=True, timeout=timeout)
            return self.run(*args, check=True, timeout=timeout, stdout_limit=stdout_limit)
        except ExternalCommandError as exc:
            # A process that could not start is not evidence of a non-repository.
            # Keep the old best-effort behavior for callers that do not opt in.
            if propagate_spawn_error and isinstance(exc.__cause__, OSError):
                raise
            return None

    def ok(self, *args: str) -> bool:
        return self.try_run(*args) is not None

    def is_repo(self) -> bool:
        out = self.try_run("rev-parse", "--is-inside-work-tree")
        return out is not None and out.strip() == "true"

    def toplevel(self, *, propagate_spawn_error: bool = False) -> Path | None:
        out = self.try_run(
            "rev-parse", "--show-toplevel", propagate_spawn_error=propagate_spawn_error
        )
        return Path(out.strip()) if out and out.strip() else None

    def is_repo_root(self, *, propagate_spawn_error: bool = False) -> bool:
        """Whether this directory is the worktree root, including a linked worktree."""
        top = self.toplevel(propagate_spawn_error=propagate_spawn_error)
        try:
            return top is not None and self.cwd.samefile(top)
        except OSError:
            return False

    def head_sha(self) -> str:
        return self.run("rev-parse", "HEAD").strip()

    def current_branch(self) -> str | None:
        out = self.try_run("symbolic-ref", "--short", "-q", "HEAD")
        if out is None:
            return None
        return out.strip() or None

    def default_branch(self) -> str:
        """origin/HEAD when there is a remote, else the checked-out branch, else main/master."""
        out = self.try_run("symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
        if out and out.strip():
            return out.strip().removeprefix("origin/")
        current = self.current_branch()
        if current:
            return current
        for candidate in ("main", "master"):
            if self.ok("rev-parse", "--verify", "-q", f"refs/heads/{candidate}"):
                return candidate
        return "HEAD"

    def remote_default_branch(self, remote: str = "origin") -> str:
        """Resolve the remote's current HEAD without trusting the cached origin/HEAD."""

        out = self.run("ls-remote", "--symref", remote, "HEAD")
        prefix = "ref: refs/heads/"
        for line in out.splitlines():
            if "\t" not in line:
                continue
            target, name = line.split("\t", 1)
            if name == "HEAD" and target.startswith(prefix):
                branch = target[len(prefix) :]
                if branch:
                    return branch
        raise ExternalCommandError(f"git ls-remote could not resolve {remote}/HEAD")

    def retarget_single_branch_fetch(self, branch: str, remote: str = "origin") -> bool:
        """Move a clone's narrow fetch refspec when the remote default branch changes."""

        out = self.try_run("config", "--get-all", f"remote.{remote}.fetch")
        if out is None:
            return False
        specs = [line.strip() for line in out.splitlines() if line.strip()]
        if len(specs) != 1:
            return False

        spec = specs[0]
        normalized = spec.removeprefix("+")
        prefix = "refs/heads/"
        middle = f":refs/remotes/{remote}/"
        if not normalized.startswith(prefix) or middle not in normalized:
            return False
        source_branch, dest_branch = normalized[len(prefix) :].split(middle, 1)
        if not source_branch or "*" in source_branch or source_branch != dest_branch:
            return False

        updated = f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}"
        if spec != updated:
            self.run("config", f"remote.{remote}.fetch", updated)
        return True

    def is_shallow(self) -> bool:
        """Whether history provenance is incomplete or cannot be established safely."""
        out = self.try_run("rev-parse", "--is-shallow-repository")
        return (out or "").strip() != "false"

    def has_commits(self, *, propagate_spawn_error: bool = False) -> bool:
        return (
            self.try_run(
                "rev-parse",
                "--verify",
                "-q",
                "HEAD",
                propagate_spawn_error=propagate_spawn_error,
            )
            is not None
        )
