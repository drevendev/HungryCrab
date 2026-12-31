"""One model-free fixed-pair meal inside the trusted Actions worker."""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .action_contract import SCHEMA, compact_cards, validate_projection
from .action_failure import ProducerError, Side, Stage, phase
from .action_index import PairIndex
from .action_order import (
    LEDGER_BYTES,
    LIMITS,
    PROVIDER_ATTEMPTS,
    Order,
    digest,
    encode,
    parse_order,
)
from .actions_request import PinnedRepository
from .cache import Slug
from .compare import CompareOptions, CompareResult, compare_admitted_digests
from .compare.scoring import Scoring
from .digest import DigestOptions, run_admitted_digest
from .digest_integrity import digest_integrity_errors
from .errors import CrabError
from .feeder import _check_digest
from .fetch.acquisition import AcquisitionBudget
from .fetch.git import GitRunner
from .fetch.github import GitHubClient
from .fetch.provider_budget import ProviderAttemptBudget
from .fetch.strict_committed_snapshot import CommittedSnapshot, stage_committed_snapshot
from .licensing.matrix import _CANONICAL
from .memory import learn
from .sniff import build_report
from .strict_maw_controls import load_strict_maw_controls


def comparison_options(maw: CommittedSnapshot, label: str, now: datetime) -> CompareOptions:
    config, ledger = load_strict_maw_controls(
        maw.snapshot, maw_label=label, max_ledger_bytes=LEDGER_BYTES
    )
    if config.license is not None and config.license not in _CANONICAL.values():
        raise CrabError("unsupported fixed-pair licence override")
    learned, memory = learn(
        ledger, Scoring.default().merged(config.scoring), config.memory, overrides=config.scoring
    )
    return CompareOptions(
        hunger=config.hunger,
        scoring=learned.to_dict(),
        memory=memory.to_dict(),
        ignore=config.ignore,
        dependency_scope_exclusions=config.dependency_scope_exclusions,
        maw_license=config.license,
        hidden_ids=dict.fromkeys(ledger.hidden_ids(), "ledger decision"),
        now=now,
        maw_config=config,
        mode=config.mode,
    )


def compare_pair(
    order: Order,
    prey: CommittedSnapshot,
    maw: CommittedSnapshot,
    root: Path,
    metadata: dict[str, dict[str, Any]],
    index: PairIndex | None = None,
) -> CompareResult:
    if (prey.commit_oid, maw.commit_oid) != (order.pair.prey.commit_sha, order.pair.maw.commit_sha):
        raise CrabError("pair identity mismatch")
    now = datetime.fromtimestamp(order.created, UTC)
    with phase(Stage.CONTROLS, Side.MAW):
        opts = comparison_options(maw, order.pair.maw.repository, now)
        assert opts.maw_config is not None
    results = []
    for role, pin, snapshot in (
        (Side.PREY, order.pair.prey, prey),
        (Side.MAW, order.pair.maw, maw),
    ):
        with phase(Stage.DIGEST, role):
            result = run_admitted_digest(
                snapshot,
                DigestOptions(
                    out=root / role,
                    ignore=opts.ignore if role == "maw" else [],
                    allow_acquisition=False,
                    maw_license=opts.maw_license,
                    budget_policy=opts.maw_config.budget.policy,
                    now=now,
                ),
                label=pin.repository,
                url=f"https://github.com/{pin.repository}",
                repository=metadata[role],
            )
            manifest = _check_digest(result.out_dir, allow_loss=False, admitted_snapshot=snapshot)
            if (
                encode(manifest) != encode(result.manifest)
                or manifest["dropped_pages"]
                or digest_integrity_errors(result.out_dir, manifest)
            ):
                raise CrabError("incomplete strict digest")
            results.append(result)
    return compare_admitted_digests(
        results[0],
        results[1],
        options=opts,
        admitted_maw_owner=order.pair.maw.repository.split("/")[0],
        review_leads=index.leads if index else None,
    )


@contextmanager
def acquire(
    pin: PinnedRepository,
    root: Path,
    budget: AcquisitionBudget,
    attempts: ProviderAttemptBudget,
    *,
    side: Side,
) -> Iterator[CommittedSnapshot]:
    with phase(Stage.ACQUISITION, side):
        url = Slug.parse(pin.repository).clone_url
        budget.require_url(url)
        root.mkdir()
        git = GitRunner(root, lazy_fetch=False)
        git.run("init", "--bare", "--quiet")
        git.run(
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            "--depth=1",
            url,
            pin.commit_sha,
            timeout=attempts.reserve(180),
        )
        budget.check()

    def read(oid: str, limit: int, timeout: float) -> tuple[str, bytes]:
        kind = (
            git.run_bytes(
                "--no-replace-objects", "cat-file", "-t", oid, stdout_limit=32, timeout=timeout
            )
            .decode("ascii")
            .strip()
        )
        if kind not in {"tree", "blob", "commit"}:
            raise CrabError("unsupported Git object")
        return kind, git.run_bytes(
            "--no-replace-objects", "cat-file", kind, oid, stdout_limit=limit, timeout=timeout
        )

    # Restrict the snapshot diagnostic to admission. The consumer may fail independently.
    with ExitStack() as stack:
        with phase(Stage.SNAPSHOT, side):
            snapshot = stack.enter_context(
                stage_committed_snapshot(
                    pin.commit_sha,
                    read,
                    parent=root.parent,
                    max_commit_bytes=1 << 20,
                    max_entries=20000,
                    max_depth=48,
                    max_tree_reads=5000,
                    max_tree_bytes=8 << 20,
                    max_file_bytes=192 << 20,
                    timeout_seconds=480,
                )
            )
            attempts.check_completion()
        yield snapshot


def inspect_public(client: GitHubClient, pin: PinnedRepository) -> dict[str, Any]:
    slug = Slug.parse(pin.repository)
    repo = client.repo(slug)
    if (
        repo.get("private") is not False
        or repo.get("visibility") != "public"
        or repo.get("full_name") != pin.repository
        or type(repo.get("fork")) is not bool
        or type(repo.get("size")) is not int
        or not 0 <= repo["size"] <= 307200
    ):
        raise CrabError("public snapshot unavailable")
    return repo


def produce(order: Order, volume: Path) -> dict[str, Any]:
    from .action_evidence import evidence

    with phase(Stage.BOUNDS):
        order.check_time()
    started = time.monotonic()
    attempts = ProviderAttemptBudget(PROVIDER_ATTEMPTS, LIMITS.job_seconds)
    budget = AcquisitionBudget(
        volume, volume / "cache", LIMITS.download_bytes, LIMITS.acquisition_disk_bytes
    )
    with budget.scope(), tempfile.TemporaryDirectory(dir=volume) as directory:
        root = Path(directory)
        client = GitHubClient(prefer_gh=False, attempt_budget=attempts, retries=1, timeout=30)
        prey, maw = order.pair.prey, order.pair.maw
        with phase(Stage.METADATA, Side.PREY):
            metadata = {"prey": inspect_public(client, prey)}
        with phase(Stage.METADATA, Side.MAW):
            metadata["maw"] = inspect_public(client, maw)
        with phase(Stage.METADATA, Side.PREY):
            slug = Slug.parse(prey.repository)
            report = build_report(slug, metadata["prey"], client.languages(slug))
        with (
            acquire(prey, root / "prey.git", budget, attempts, side=Side.PREY) as source,
            acquire(maw, root / "maw.git", budget, attempts, side=Side.MAW) as target,
        ):
            with phase(Stage.COMPARISON):
                index = PairIndex(source, target)
                result = compare_pair(order, source, target, root, metadata, index)
            with phase(Stage.PROJECTION):
                bundle = evidence(result, source, target, index)
                bundle["sniff"] = {"size_kb": report.size_kb, "fork": report.fork}
                bundle["usage"] = {
                    "provider_attempts": attempts.attempts,
                    "git_download_bytes": budget.downloaded,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "model_calls": 0,
                }
            with phase(Stage.BOUNDS):
                budget.check()
                attempts.check_completion()
                order.check_time()
            return bundle


def main() -> None:
    try:
        with phase(Stage.ORDER):
            order = parse_order(os.environ["CRAB_ORDER"].encode())
            if (
                order.producer != os.environ["GITHUB_REPOSITORY"]
                or order.full_ref != os.environ["GITHUB_REF"]
                or order.revision != os.environ["GITHUB_SHA"]
                or order.revision != os.environ["CRAB_WORKFLOW_SHA"]
                or order.fingerprint != os.environ["CRAB_FINGERPRINT"]
                or os.environ["GITHUB_RUN_ATTEMPT"] != "1"
            ):
                raise CrabError("unexpected producer")
        with phase(Stage.ACQUISITION):
            bundle = produce(order, Path(os.environ["CRAB_VOLUME"]))
        with phase(Stage.PROJECTION):
            bundle["candidates"] = compact_cards(bundle["candidates"])
            wire = {
                "schema": SCHEMA,
                "order": order.wire(),
                "run": int(os.environ["GITHUB_RUN_ID"]),
                "attempt": 1,
                "status": "complete",
                **bundle,
            }
            validate_projection(order, wire)
            payload = encode(wire)
        with phase(Stage.BOUNDS):
            if len(payload) > LIMITS.artifact_unpacked_bytes:
                raise CrabError("result too large")
            order.check_time()
        with phase(Stage.TRANSPORT):
            with (Path(os.environ["RUNNER_TEMP"]) / "meal.json").open("xb") as output:
                output.write(payload)
            with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as handle:
                handle.write(f"sha={digest(payload)}\nbytes={len(payload)}\n")
    except ProducerError as exc:
        print(f"Action Crabbing stopped: {exc.message}")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
