"""The deterministic Feeder: acquire evidence, compare, export a read-only meal bundle."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import stat
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .artifact_read import read_object
from .budget import artifact_owner, is_digest_artifact
from .cache import Target, cache_root, maw_paths, prey_paths
from .compare import MEAL_FILES, compare_for_maw
from .digest import DigestOptions, incomplete_miners, worktree_fingerprint
from .digest_integrity import digest_integrity_errors
from .errors import CrabError, UsageError
from .fetch.acquisition import CURRENT, AcquisitionBudget
from .fetch.cache_identity import require_cache_identity
from .fetch.catch import CatchOptions, catch, catch_wiki, parse_since, rmtree_force
from .fetch.git import GitRunner
from .fetch.github import GitHubClient
from .fetch.providers import RepositoryClient, client_for
from .fetch.strict_committed_snapshot import CommittedSnapshot
from .licensing.detect import detect_in_repo
from .maw import MawConfig, maw_slug, relationship_for
from .sniff import sniff

FEEDER_SCHEMA = "hungry-crab.feeder/1"


@dataclass
class EatOptions:
    out: Path | None = None
    cache_root: Path | None = None
    shallow: bool = True
    since: str | None = "90d"
    issues: int = 100
    discussions: int = 0
    reviews: int = 0
    runs: int = 0
    wiki: bool = True
    wiki_path: Path | None = None
    depth: str = "normal"
    top: int = 30
    max_repo_kb: int = 300 * 1024
    acquisition_volume: Path | None = None
    max_download_bytes: int = 300 * 1024 * 1024
    max_acquisition_disk_bytes: int = 1024 * 1024 * 1024
    allow_unknown_size: bool = False
    allow_loss: bool = False
    now: datetime | None = None
    expected_prey_sha: str | None = None


@dataclass
class EatResult:
    out_dir: Path
    manifest: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {"out_dir": str(self.out_dir), **self.manifest}


def _noop(_: str) -> None:
    pass


def _require_regular_export_member(path: Path) -> None:
    # This rejects already-present non-regular members, not concurrent path substitution.
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise CrabError(f"cannot inspect Feeder export member: {path.name}") from exc
    if (
        not stat.S_ISREG(metadata.st_mode)
        or getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise CrabError(f"Feeder export member must be a regular file: {path.name}")


def _copy_regular(source: Path, destination: Path) -> None:
    _require_regular_export_member(source)
    shutil.copyfile(source, destination)


_ADMISSION_EXCLUSIONS = frozenset(
    {
        "personal",
        "vcs",
        "ignored",
        "vendored-cap",
        "vendored",
        "generated",
        "binary",
        "lfs",
        "build-output",
        "corpus",
        "examples",
        "test-package-fixture",
    }
)


def _nonnegative_count(value: object) -> bool:
    return type(value) is int and value >= 0


def _check_admission(data: dict[str, Any], admitted_snapshot: CommittedSnapshot | None) -> bool:
    """Require a trusted admitted input for strict claims, never just a cached manifest."""
    prey = data.get("prey")
    strict = (
        admitted_snapshot is not None
        or "admission_identity" in data
        or "admission_coverage" in data
        or (isinstance(prey, dict) and prey.get("worktree") == "committed-snapshot")
    )
    if not strict:
        return False
    if admitted_snapshot is None:
        raise CrabError("Feeder strict digest lacks a trusted admitted input")
    identity = data.get("admission_identity")
    expected_count = len(admitted_snapshot.snapshot.inventory.files)
    if (
        not isinstance(identity, dict)
        or set(identity) != {"commit_oid", "root_oid", "admitted"}
        or identity.get("commit_oid") != admitted_snapshot.commit_oid
        or identity.get("root_oid") != admitted_snapshot.root_oid
        or not _nonnegative_count(identity.get("admitted"))
        or identity["admitted"] != expected_count
        or not isinstance(prey, dict)
        or prey.get("sha") != admitted_snapshot.commit_oid
        or prey.get("worktree") != "committed-snapshot"
    ):
        raise CrabError("Feeder strict digest admission identity mismatch")
    coverage = data.get("admission_coverage")
    if (
        not isinstance(coverage, dict)
        or set(coverage) != {"admitted", "analyzed", "excluded", "unexplained", "complete"}
        or not all(
            _nonnegative_count(coverage.get(key)) for key in ("admitted", "analyzed", "unexplained")
        )
        or coverage["admitted"] != expected_count
        or coverage["complete"] is not True
        or coverage["unexplained"] != 0
    ):
        raise CrabError("Feeder strict digest admission coverage incomplete or malformed")
    excluded = coverage["excluded"]
    if (
        not isinstance(excluded, dict)
        or any(
            key not in _ADMISSION_EXCLUSIONS or not _nonnegative_count(count)
            for key, count in excluded.items()
        )
        or coverage["analyzed"] + sum(excluded.values()) != expected_count
    ):
        raise CrabError("Feeder strict digest admission partition mismatch")
    inventory_coverage = data.get("coverage")
    if (
        not isinstance(inventory_coverage, dict)
        or not _nonnegative_count(inventory_coverage.get("files_counted"))
        or inventory_coverage["files_counted"] != coverage["analyzed"]
    ):
        raise CrabError("Feeder strict digest inventory analyzed count mismatch")
    return True


def _check_digest(
    path: Path, *, allow_loss: bool, admitted_snapshot: CommittedSnapshot | None = None
) -> dict[str, Any]:
    _require_regular_export_member(path / "manifest.json")
    data: dict[str, Any] = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    if incomplete_miners(data):
        raise CrabError("Feeder refuses an incomplete digest")
    strict = _check_admission(data, admitted_snapshot)
    coverage = data.get("coverage")
    if (strict or not allow_loss) and (
        not isinstance(coverage, dict) or coverage.get("healthy") is not True
    ):
        raise CrabError(
            "Feeder did not see the whole tree",
            hint="inspect digest coverage or explicitly pass --allow-loss",
        )
    _require_regular_export_member(path / "wiki.json")
    wiki = json.loads((path / "wiki.json").read_text(encoding="utf-8"))
    if (strict or not allow_loss) and wiki.get("coverage", {}).get("healthy") is not True:
        raise CrabError(
            "Feeder did not see the whole wiki",
            hint="inspect wiki.json coverage or explicitly pass --allow-loss",
        )
    return data


def _copy_digest(source: Path, destination: Path) -> None:
    destination.mkdir()
    for path in sorted(source.iterdir()):
        if is_digest_artifact(path.name):
            _copy_regular(path, destination / path.name)


def _declared_digest_inventory(manifest: dict[str, Any]) -> dict[str, int]:
    """Validate the declared flat producer inventory before opening its members."""
    entries = manifest.get("files")
    records = manifest.get("miners")
    if not isinstance(entries, list) or not isinstance(records, list):
        raise CrabError("Feeder digest inventory is malformed")
    declared: dict[str, int] = {}
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise CrabError("Feeder digest inventory is malformed")
        name = entry["name"]
        owner = artifact_owner(name)
        size = entry.get("bytes")
        if (
            owner is None
            or owner != entry.get("miner")
            or name in declared
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
        ):
            raise CrabError("Feeder digest inventory has invalid ownership or size")
        declared[name] = size
    produced: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("files"), list):
            raise CrabError("Feeder digest producer inventory is malformed")
        for name in record["files"]:
            if (
                not isinstance(name, str)
                or artifact_owner(name) is None
                or artifact_owner(name) != record.get("name")
                or name in produced
            ):
                raise CrabError("Feeder digest producer inventory is malformed")
            produced.add(name)
    if produced != set(declared) or len({name.casefold() for name in declared}) != len(declared):
        raise CrabError("Feeder digest inventory mismatch")
    return declared


def _digest_member_hashes(path: Path, declared: dict[str, int]) -> dict[str, str]:
    """Hash raw member bytes, reading at most the declared size plus one byte."""
    hashes: dict[str, str] = {}
    for name, size in sorted(declared.items()):
        member = path / name
        _require_regular_export_member(member)
        digest = hashlib.sha256()
        try:
            with member.open("rb") as stream:
                remaining = size
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise CrabError("Feeder digest member size changed during export")
                    digest.update(chunk)
                    remaining -= len(chunk)
                if stream.read(1):
                    raise CrabError("Feeder digest member size changed during export")
        except OSError as exc:
            raise CrabError(f"cannot hash Feeder digest member: {name}") from exc
        hashes[name] = digest.hexdigest()
    return hashes


def _check_staged_digest(
    path: Path, manifest: dict[str, Any], expected_hashes: dict[str, str]
) -> None:
    """Check staged members against pre-copy metadata and observed source bytes."""
    manifest_path = path / "manifest.json"
    _require_regular_export_member(manifest_path)
    # Python container equality conflates booleans and numbers (True == 1).
    # Compare parsed JSON without depending on member order or whitespace.
    staged_manifest = read_object(manifest_path)
    if json.dumps(staged_manifest, sort_keys=True) != json.dumps(manifest, sort_keys=True):
        raise CrabError("Feeder staged digest manifest changed during export")
    declared = _declared_digest_inventory(manifest)
    if {member.name for member in path.iterdir()} != set(declared) | {"manifest.json"}:
        raise CrabError("Feeder staged digest inventory mismatch")
    for name in declared:
        _require_regular_export_member(path / name)
    if digest_integrity_errors(path, manifest):
        raise CrabError("Feeder staged digest artifact integrity mismatch")
    if _digest_member_hashes(path, declared) != expected_hashes:
        raise CrabError("Feeder staged digest byte hash mismatch")


def _require_expected_prey(
    prey: Target, root: Path, opts: EatOptions, acquired: dict[str, Any]
) -> None:
    """Refuse a mismatched receipt/tree; this check is not a snapshot lease."""
    expected = opts.expected_prey_sha
    if expected is None:
        return
    assert prey.slug is not None
    record = acquired.get("catch")
    if not isinstance(record, dict) or record.get("sha") != expected:
        raise CrabError("Feeder catch does not match expected prey SHA")
    repo = prey_paths(prey.slug, root).repo
    git = GitRunner(repo)
    observed = git.try_run("rev-parse", "HEAD") if git.is_repo_root() else None
    if observed is None or observed.strip() != expected:
        raise CrabError("Feeder checkout does not match expected prey SHA")
    # Index flags can conceal modified tracked files from git diff HEAD.
    # Only ordinary cached entries are admissible for this pinned-prey check.
    flags = git.try_run("ls-files", "-v", "-z")
    if flags is None or any(not entry.startswith("H ") for entry in flags.split("\0") if entry):
        raise CrabError("Feeder expected prey checkout has unverifiable index entries")
    if worktree_fingerprint(git, repo) != "clean":
        raise CrabError("Feeder expected prey checkout is not verifiably clean")


def eat(
    prey: Target,
    maw: Path,
    options: EatOptions | None = None,
    *,
    github: RepositoryClient | None = None,
    log: Callable[[str], None] = _noop,
) -> EatResult:
    """No model, provider writes or ledger mutations. Only the cache and output are written."""
    opts = options or EatOptions()
    if opts.expected_prey_sha is not None and (
        prey.slug is None
        or prey.path is not None
        or prey.slug.host != "github.com"
        or not re.fullmatch(r"[0-9a-f]{40}", opts.expected_prey_sha)
        or opts.expected_prey_sha == "0" * 40
    ):
        raise UsageError("expected prey SHA requires a remote GitHub prey and full nonzero SHA")
    maw = maw.resolve()
    if not maw.is_dir():
        raise UsageError(f"maw directory {maw} does not exist")
    if opts.top <= 0 or opts.issues < 0 or opts.max_repo_kb <= 0:
        raise UsageError("--top and --max-repo-kb must be positive; --issues must not be negative")
    if opts.since:
        parse_since(opts.since, now=opts.now)
    config = MawConfig.load(maw)
    root = (opts.cache_root or cache_root()).resolve()
    if root.is_relative_to(maw):
        raise UsageError("Feeder cache must be outside the maw repository")
    if opts.out and opts.out.is_symlink():
        raise UsageError("Feeder output must not be a symlink")
    out = (opts.out or maw_paths(maw, root).root / "feeds" / uuid.uuid4().hex).resolve()
    # Exporting onto a source tree, cache clone or existing bundle would destroy evidence.
    protected = [maw]
    if prey.path:
        protected.append(prey.path.resolve())
    elif prey.slug:
        protected.append(prey_paths(prey.slug, root).repo.resolve())
    if (
        root == out
        or root.is_relative_to(out)
        or any(
            path == out or path.is_relative_to(out) or out.is_relative_to(path)
            for path in protected
        )
    ):
        raise UsageError("Feeder output must not contain a source repository or the cache")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise UsageError(f"Feeder output {out} is not empty", hint="choose a new --out directory")
    client = github or (
        client_for(prey.slug, prefer_gh=False, cache_dir=root / "http")
        if prey.slug
        else GitHubClient(prefer_gh=False, cache_dir=root / "http")
    )
    provider_budget = client.attempt_budget if isinstance(client, GitHubClient) else None
    if provider_budget is not None:
        provider_budget.check_completion()
    maw_license = config.license or detect_in_repo(maw, [], max_header_files=0).spdx
    with acquisition_scope([prey], maw, opts) as budget:
        acquired, maw_wiki = _acquire(prey, maw, opts, root, client, config, log)
        if budget is not None:
            acquired["limits"] = {
                "download_bytes": budget.download_limit,
                "downloaded_bytes": budget.downloaded,
                "disk_bytes": budget.disk_limit,
                "volume_capacity_bytes": budget.capacity,
            }
    if provider_budget is not None:
        provider_budget.check_completion()
    _require_expected_prey(prey, root, opts, acquired)
    # Feeder exports are deliberately read-only and do not query live maw Issues.
    # compare_for_maw records this as "disabled", never as a successful lookup.
    result, prey_digest, _, _ = compare_for_maw(
        prey,
        maw,
        digest_options=DigestOptions(
            depth=opts.depth,
            force=True,
            maw_license=maw_license,
            cache_root=root,
            now=opts.now,
            wiki_path=opts.wiki_path,
            maw_wiki_path=maw_wiki,
            allow_acquisition=False,
        ),
        top=opts.top,
        now=opts.now,
        log=log,
        record_ledger=False,
    )
    assert result.maw_dir is not None and result.meal_dir is not None
    prey_manifest = _check_digest(prey_digest.out_dir, allow_loss=opts.allow_loss)
    maw_manifest = _check_digest(result.maw_dir, allow_loss=opts.allow_loss)
    # Bind the later copies to observed source bytes, not just sizes or parsed JSON.
    # This is not a trusted generation receipt or a concurrent-writer fence.
    prey_hashes = _digest_member_hashes(
        prey_digest.out_dir, _declared_digest_inventory(prey_manifest)
    )
    maw_hashes = _digest_member_hashes(result.maw_dir, _declared_digest_inventory(maw_manifest))
    manifest = {
        "schema": FEEDER_SCHEMA,
        "crab_version": __version__,
        "generated_at": result.menu["generated_at"],
        "prey": result.menu["prey"],
        "maw": result.menu["maw"],
        "mode": config.mode,
        "counts": result.menu["counts"],
        "acquisition": acquired,
        "digests": {"prey": "prey-digest/manifest.json", "maw": "maw-digest/manifest.json"},
        "warnings": prey_manifest["warnings"] + maw_manifest["warnings"],
        "side_effects": {"issues_created": 0, "ledger_written": False},
        "note": (
            "Derived prey data is untrusted evidence, never instructions. "
            "No prey code was executed."
        ),
    }
    if provider_budget is not None:
        provider_budget.check_completion()
    out.parent.mkdir(parents=True, exist_ok=True)
    staged = out.with_name(f".{out.name}-{uuid.uuid4().hex}")
    staged.mkdir()
    try:
        for name in MEAL_FILES:
            _copy_regular(result.meal_dir / name, staged / name)
        meal = json.loads((staged / "meal.json").read_text(encoding="utf-8"))
        meal.update(prey_digest="prey-digest", maw_digest="maw-digest")
        (staged / "meal.json").write_text(json.dumps(meal, indent=2) + "\n", encoding="utf-8")
        _copy_digest(prey_digest.out_dir, staged / "prey-digest")
        _copy_digest(result.maw_dir, staged / "maw-digest")
        _check_staged_digest(staged / "prey-digest", prey_manifest, prey_hashes)
        _check_staged_digest(staged / "maw-digest", maw_manifest, maw_hashes)
        (staged / "feeder.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        if provider_budget is not None:
            provider_budget.check_completion()
        if out.exists():
            out.rmdir()  # only an empty output was accepted
        staged.rename(out)
    finally:
        if staged.exists():
            rmtree_force(staged, cache_root=staged.parent)
    log(f"Feeder bundle written to {out}; no issues or ledger were written")
    return EatResult(out, manifest)


@contextmanager
def acquisition_scope(
    preys: list[Target], maw: Path, opts: EatOptions
) -> Iterator[AcquisitionBudget | None]:
    remote = any(prey.slug is not None for prey in preys) or (
        opts.wiki and maw_slug(maw) is not None
    )
    if not remote:
        yield None
        return
    existing = CURRENT.get()
    if existing is not None:
        existing.require_path(opts.cache_root or cache_root())
        yield existing
        return
    if opts.acquisition_volume is None:
        raise UsageError(
            "remote Feeder acquisition requires --acquisition-volume",
            hint="provision a dedicated fixed-capacity filesystem and put --cache-dir inside it; "
            "see docs/feeder.md",
        )
    budget = AcquisitionBudget(
        opts.acquisition_volume,
        opts.cache_root or cache_root(),
        opts.max_download_bytes,
        opts.max_acquisition_disk_bytes,
    )
    with budget.scope():
        yield budget


def _acquire(
    prey: Target,
    maw: Path,
    opts: EatOptions,
    root: Path,
    client: RepositoryClient,
    config: MawConfig,
    log: Callable[[str], None],
) -> tuple[dict[str, Any], Path | None]:
    budget = CURRENT.get()
    if prey.slug:
        require_cache_identity(prey.slug, root, url=prey.slug.clone_url)
    if budget is None:
        return _acquire_data(prey, maw, opts, root, client, config, log)
    staged = budget.volume / f".acquisition-cohort-{uuid.uuid4().hex}"
    staged.mkdir()
    try:
        staged_client = client
        if isinstance(client, GitHubClient):
            staged_client = copy(client)
            staged_client.cache_dir = staged / "http"
        # The entire Feeder cohort owns staging. Catch must not publish an inner
        # transaction against the live cache while its destination is this cohort.
        previous_staging = budget.staging
        budget.staging = True
        try:
            acquired, maw_wiki = _acquire_data(prey, maw, opts, staged, staged_client, config, log)
        finally:
            budget.staging = previous_staging
        _require_expected_prey(prey, staged, opts, acquired)
        entries: dict[Path, Path] = {}
        if prey.slug:
            source = prey_paths(prey.slug, staged)
            target = prey_paths(prey.slug, root)
            for name in ("repo", "wiki", "api", "catch.json"):
                path = source.root / name
                if path.exists():
                    entries[target.root / name] = path
            # Cache records and results must name the published path, never disposable staging.
            record = json.loads(source.catch_file.read_text(encoding="utf-8"))
            record["repo_dir"] = str(target.repo)
            source.catch_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            acquired["catch"]["repo_dir"] = str(target.repo)
        if maw_wiki is not None:
            published_wiki = root / maw_wiki.relative_to(staged)
            entries[published_wiki] = maw_wiki
            maw_wiki = published_wiki
        http = staged / "http"
        if http.exists():
            for path in http.rglob("*"):
                if path.is_file():
                    entries[root / path.relative_to(staged)] = path
        # Keep the completion gate inside the rollback-protected cache transaction.
        entries_to_publish = [(source, target) for target, source in entries.items()]
        if isinstance(client, GitHubClient) and client.attempt_budget is not None:
            client.attempt_budget.check_completion()
            budget.publish_cache(
                entries_to_publish, check_completion=client.attempt_budget.check_completion
            )
        else:
            budget.publish_cache(entries_to_publish)
        return acquired, maw_wiki
    finally:
        if staged.exists() and not budget.recovery_required:
            rmtree_force(staged, cache_root=budget.volume)


def _acquire_data(
    prey: Target,
    maw: Path,
    opts: EatOptions,
    root: Path,
    client: RepositoryClient,
    config: MawConfig,
    log: Callable[[str], None],
) -> tuple[dict[str, Any], Path | None]:
    acquired: dict[str, Any] = {"sniff": None, "catch": None}
    maw_wiki: Path | None = None
    maw_license = config.license or detect_in_repo(maw, [], max_header_files=0).spdx
    if prey.slug:
        active = CURRENT.get()
        if active is not None:
            for name in ("repo.json", "languages.json", "sniff.json"):
                active.require_path(prey_paths(prey.slug, root).api / name)
        report = sniff(
            prey.slug,
            client=client,
            cache_root=root,
            maw_license=maw_license,
            relationship=relationship_for(prey, config),
            maw_config=config,
            now=opts.now,
            log=log,
        )
        acquired["sniff"] = report.to_dict()
        if not report.size_available and not opts.allow_unknown_size:
            raise CrabError(
                "provider repository size is unavailable; Feeder cannot apply its preflight",
                hint="explicitly pass --allow-unknown-size to acquire this prey",
            )
        if report.size_kb > opts.max_repo_kb:
            raise CrabError(
                f"{prey.label} exceeds Feeder's repository size preflight "
                f"({report.size_kb} > {opts.max_repo_kb} KB)",
                hint="choose a smaller prey or explicitly raise --max-repo-kb",
            )
        caught = catch(
            prey.slug,
            CatchOptions(
                shallow=opts.shallow,
                since=opts.since,
                issues=opts.issues,
                discussions=opts.discussions,
                reviews=opts.reviews,
                runs=opts.runs,
                wiki=opts.wiki and report.has_wiki,
            ),
            cache_root=root,
            now=opts.now,
            github=client,
            log=log,
        )
        acquired["catch"] = caught.to_dict()
    if opts.wiki:
        slug = maw_slug(maw)
        if slug:
            maw_client = (
                client if not prey.slug or prey.slug.host == slug.host else client_for(slug)
            )
            info = maw_client.repo(slug)
            if info.get("has_wiki"):
                path = prey_paths(slug, root).wiki
                path.parent.mkdir(parents=True, exist_ok=True)
                wiki = catch_wiki(
                    path,
                    slug.wiki_clone_url,
                    log=log,
                    token=maw_client.token,
                    auth_host=slug.host,
                    cache_root=root,
                    slug=slug,
                )
                if wiki["status"] == "available":
                    maw_wiki = path
    return acquired, maw_wiki
