"""``crab compare``: prey digest minus maw digest, scored into a menu.

A digest describes one repository. A **meal** describes a pair, and that is where the outputs
go: ``maws/<maw>/meals/<prey>@<sha>/`` with ``gap.md`` (facts), ``menu.md`` and ``menu.json``
(ranked candidates) and ``meal.json`` (what was eaten, by whom, under which verdict). Two maws
eating the same prey no longer overwrite each other.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..analysis_context import fingerprint, receiving_context
from ..cache import Slug, Target, maw_paths
from ..digest import DigestOptions, DigestResult, run_digest, validate_digest_options
from ..digest_integrity import digest_integrity_errors
from ..digest_reader import locate_digest_sha
from ..errors import CrabError, UsageError
from ..ledger import Ledger
from ..licensing import Relationship, decide
from ..licensing.origin import ContentOrigin
from ..licensing.policy import apply_maw_policy, nutrient_material
from ..maw import MawConfig, maw_slug, relationship_for
from ..memory import learn
from ..miners import ALL_MINERS
from ..nutrients import Candidate
from ..typeutil import as_dict, as_list
from .candidates import Side, build_candidates
from .license_policy import covered_exceptions, review_reasons
from .render import gap_doc, menu_doc
from .rules import TRAIT_RULES
from .scoring import Scoring

MENU_SCHEMA = "hungry-crab.menu/1"
MEAL_FILES = ("gap.md", "menu.md", "menu.json", "meal.json")
MEAL_SCHEMA = "hungry-crab.meal/1"


def _noop(_: str) -> None:
    return None


@dataclass
class CompareOptions:
    hunger: dict[str, Any] = field(default_factory=dict)
    scoring: dict[str, Any] | None = None
    memory: dict[str, Any] = field(default_factory=dict)
    ignore: list[str] = field(default_factory=list)
    dependency_scope_exclusions: list[dict[str, str]] = field(default_factory=list)
    top: int = 30
    maw_license: str | None = None
    hidden_ids: dict[str, str] = field(default_factory=dict)  # id -> reason (ledger, issues)
    now: datetime | None = None
    md_budget: int = 3500
    # `own` when the maw's owner also owns the prey, `bypass` when the maw switched the
    # license engine off on purpose. Resolved by the caller, which knows both slugs.
    relationship: str = "foreign"
    # Compare a digest whose miners did not all succeed. Off, because an absent producer
    # reads as an absent fact, and the menu cannot tell the two apart.
    allow_partial: bool = False
    mode: str = "normal"
    maw_config: MawConfig | None = None


@dataclass
class CompareResult:
    prey: Side
    maw: Side
    candidates: list[Candidate]
    hidden: list[dict[str, Any]]
    verdict: dict[str, Any]
    scoring: Scoring
    facts: dict[str, Any]
    gap_md: str
    menu_md: str
    menu: dict[str, Any]
    prey_dir: Path | None = None
    maw_dir: Path | None = None
    meal_dir: Path | None = None

    @property
    def shown(self) -> list[Candidate]:
        return self.candidates[: int(self.menu["counts"]["top"])]


def apply_hunger(
    candidates: list[Candidate], hunger: dict[str, Any]
) -> tuple[list[Candidate], list[dict[str, Any]]]:
    """``false`` drops a category, ``issues-only``/``ideas-only`` downgrade what it is served as."""
    kept: list[Candidate] = []
    hidden: list[dict[str, Any]] = []
    for candidate in candidates:
        setting = hunger.get(candidate.category, True)
        if setting is False or (
            isinstance(setting, str) and setting.lower() in ("off", "false", "no")
        ):
            hidden.append({"id": candidate.id, "reason": f"hunger: {candidate.category} is off"})
            continue
        if isinstance(setting, str):
            mode = setting.lower()
            if mode == "issues-only" and candidate.serve_as == "pr":
                candidate.serve_as = "issue"
            elif mode == "ideas-only":
                candidate.serve_as = "idea"
        kept.append(candidate)
    return kept, hidden


def _refuse_partial(prey: Side, maw: Side, prey_dir: Path, maw_dir: Path) -> None:
    """Stop before a menu is built out of evidence a producer did not actually provide."""
    broken = [(side.label, side.failed_miners) for side in (prey, maw) if side.failed_miners]
    if broken:
        detail = "; ".join(f"{label}: {', '.join(names)}" for label, names in broken)
        raise CrabError(
            f"the digest is missing a producer that failed ({detail})",
            hint="re-run the digest with --force, or pass --allow-partial to compare it anyway",
        )

    damaged = [
        (side.label, digest_integrity_errors(path, side.manifest))
        for side, path in ((prey, prey_dir), (maw, maw_dir))
    ]
    damaged = [(label, errors) for label, errors in damaged if errors]
    if damaged:
        detail = "; ".join(f"{label}: {', '.join(errors)}" for label, errors in damaged)
        raise CrabError(
            f"the digest has an inconsistent producer artifact ({detail})",
            hint="re-run the digest with --force, or pass --allow-partial to compare it anyway",
        )


def compare_digests(
    prey_dir: Path,
    maw_dir: Path,
    *,
    prey_root: Path | None = None,
    maw_root: Path | None = None,
    prey_objects: Path | None = None,
    options: CompareOptions | None = None,
) -> CompareResult:
    opts = options or CompareOptions()
    prey = Side.load(prey_dir, root=prey_root, objects=prey_objects)
    maw = Side.load(maw_dir, root=maw_root)
    if not opts.allow_partial:
        _refuse_partial(prey, maw, prey_dir, maw_dir)
    return _compare_loaded_sides(
        prey,
        maw,
        prey_dir=prey_dir,
        maw_dir=maw_dir,
        prey_root=prey_root,
        maw_root=maw_root,
        prey_objects=prey_objects,
        opts=opts,
    )


def _require_full_admitted_producers(result: DigestResult) -> None:
    """A full-profile comparison cannot treat an omitted producer as an empty fact."""
    records = result.manifest.get("miners")
    if result.cached or not isinstance(records, list) or len(records) != len(ALL_MINERS):
        raise CrabError("strict Compare requires the complete admitted producer set")
    expected_json: set[str] = set()
    for miner, record in zip(ALL_MINERS, records, strict=True):
        if not isinstance(record, dict) or record.get("name") != miner.name:
            raise CrabError("strict Compare requires the complete admitted producer set")
        if record.get("ok") is not True or record.get("status") != "ok":
            raise CrabError(f"strict Compare refuses incomplete producer: {miner.name}")
        if miner.json_file:
            files = record.get("files")
            if not isinstance(files, list) or miner.json_file not in files:
                raise CrabError(f"strict Compare lacks producer artifact: {miner.name}")
            if miner.json_file != "inventory.json":
                expected_json.add(miner.json_file)
    if (
        result.admitted_inventory_sha256 is None
        or result.admitted_json_sha256 is None
        or set(result.admitted_json_sha256) != expected_json
    ):
        raise CrabError("strict Compare lacks the complete admitted JSON receipts")


def compare_admitted_digests(
    prey_result: DigestResult,
    maw_result: DigestResult,
    *,
    options: CompareOptions | None = None,
    admitted_maw_owner: str | None = None,
    review_leads: Callable[[Side, Side], list[Candidate]] | None = None,
) -> CompareResult:
    """Compare original full-profile admitted results, without live roots or meal writes.

    The caller owns both live admitted snapshot scopes and distinct private digest
    directories, and must verify snapshot admission and final publication separately.
    Policy and scoring options must already be bound to the admitted maw.
    Any admitted_maw_owner must come from the caller's verified repository binding,
    not a digest URL or a mutable worktree origin. Unknown ownership stays unknown.
    """
    opts = options or CompareOptions()
    if opts.allow_partial:
        raise UsageError("strict Compare does not accept partial digests")
    if opts.top < 1:
        raise UsageError("--top must be positive", hint="pass --top N with N >= 1")
    if prey_result.out_dir.resolve() == maw_result.out_dir.resolve():
        raise CrabError("strict Compare requires distinct private digest directories")
    _require_full_admitted_producers(prey_result)
    _require_full_admitted_producers(maw_result)
    prey = Side.load_admitted(prey_result)
    maw = Side.load_admitted(maw_result)
    return _compare_loaded_sides(
        prey,
        maw,
        prey_dir=prey_result.out_dir,
        maw_dir=maw_result.out_dir,
        opts=opts,
        strict_admitted=True,
        admitted_maw_owner=admitted_maw_owner,
        extra=review_leads(prey, maw) if review_leads else None,
    )


def _compare_loaded_sides(
    prey: Side,
    maw: Side,
    *,
    prey_dir: Path,
    maw_dir: Path,
    opts: CompareOptions,
    prey_root: Path | None = None,
    maw_root: Path | None = None,
    prey_objects: Path | None = None,
    strict_admitted: bool = False,
    admitted_maw_owner: str | None = None,
    extra: list[Candidate] | None = None,
) -> CompareResult:
    """Compare already loaded sides; the caller owns loading and integrity checks."""
    maw_spdx = opts.maw_license or maw.spdx
    repository = as_dict(as_dict(prey.manifest.get("prey")).get("repository"))
    relationship = Relationship(opts.relationship)
    if opts.maw_config is not None:
        remote = Slug.parse(prey.url) if prey.url else None
        relationship = relationship_for(
            remote,
            opts.maw_config,
            repository=repository,
            maw_owner=admitted_maw_owner if strict_admitted else None,
            infer_maw_owner=not strict_admitted,
        )
    elif relationship is Relationship.OWN and (
        repository.get("fork") is not False
        or prey.trait("is_fork") is True
        or any(repository.get(key) is not None for key in ("parent", "source"))
    ):
        relationship = Relationship.FOREIGN
    verdict = decide(prey.spdx, maw_spdx, relationship=relationship).to_dict()
    verdict["relationship"] = relationship.value
    if strict_admitted:
        verdict["admitted_maw_owner"] = admitted_maw_owner
    review = review_reasons(prey.license)
    if review:
        verdict["human_review"] = True
        verdict["reason"] = (
            str(verdict["reason"]) + "; licence evidence requires review: " + "; ".join(review)
        )
    verdict["review_reasons"] = review
    scoring = Scoring.default().merged(opts.scoring)
    from ..dependency_scope import partition

    eligible, scope_hidden = partition(
        [as_dict(row) for row in as_list(prey.deps.get("packages"))],
        opts.dependency_scope_exclusions,
    )
    original_candidates, facts = build_candidates(prey, maw)
    if scope_hidden:
        projected = replace(prey, deps={**prey.deps, "packages": eligible})
        candidates, facts = build_candidates(projected, maw)
    else:
        candidates = original_candidates
    if extra:
        # Additional admitted leads must pass the same rights, hunger and ledger
        # checks as every ordinary card, including with a projected dependency set.
        original_candidates = [*original_candidates, *extra]
        candidates = [*candidates, *extra]
    facts["dependency_scope_exclusions"] = scope_hidden
    now = opts.now or datetime.now(UTC)
    inspected = candidates + [c for c in original_candidates if not any(c is p for p in candidates)]
    for candidate in inspected:
        candidate.license_mode = str(verdict["mode"])
        exceptions = covered_exceptions(prey.license, [e.path for e in candidate.evidence])
        if (
            exceptions
            and candidate.origin == ContentOrigin.LICENSED.value
            and relationship is not Relationship.BYPASS
        ):
            candidate.license_mode = "HUMAN"
        candidate.material = nutrient_material(
            candidate.category, [e.path for e in candidate.evidence]
        )
        candidate.license_mode, candidate.license_policy_reason = apply_maw_policy(
            candidate.license_mode, policy=opts.mode, material=candidate.material
        )
        if candidate.category in {"history-lesson", "issue-lesson", "architecture"} and not (
            prey.ecosystems & maw.ecosystems
        ):
            candidate.uptake_kind = "transferable"
        if candidate.category == "ai-config" and not any(
            maw.trait(rule.trait) for rule in TRAIT_RULES if rule.category == "ai-config"
        ):
            candidate.uptake_kind = "transferable"
        candidate.uptake = round(scoring.uptake_for(candidate.uptake_kind), 2)
        candidate.trace = {
            **candidate.trace,
            "prey": prey.label,
            "url": prey.url,
            "sha": prey.sha,
            "license": prey.spdx,
            "maw": maw.label,
            "maw_sha": maw.sha,
            "compared_at": now.isoformat(timespec="seconds"),
            "maw_mode": opts.mode,
            "material": candidate.material,
            "maw_policy_reason": candidate.license_policy_reason,
            "prey_wiki_sha": prey.manifest.get("wiki", {}).get("sha"),
            "maw_wiki_sha": maw.manifest.get("wiki", {}).get("sha"),
            "license_relationship": relationship.value,
            "license_review_required": bool(verdict["human_review"]),
            "license_review_reasons": review,
            "evidence_license_exceptions": exceptions,
        }
    initial_candidates = [candidate.to_dict() for candidate in original_candidates]
    candidates, hidden = apply_hunger(candidates, opts.hunger)
    visible_ids = {c.id for c in candidates}
    for candidate in original_candidates:
        if (
            candidate.category == "deps"
            and candidate.id not in visible_ids
            and scope_hidden
            and not any(item["id"] == candidate.id for item in hidden)
        ):
            hidden.append(
                {
                    "id": candidate.id,
                    "reason": "owner dependency scope exclusion; see scope records",
                }
            )
    still: list[Candidate] = []
    for candidate in candidates:
        reason = opts.hidden_ids.get(candidate.id)
        if reason:
            hidden.append({"id": candidate.id, "reason": reason})
        else:
            still.append(candidate)
    candidates = still
    for candidate in candidates:
        candidate.score = scoring.score(candidate)
    candidates.sort(key=lambda c: (-c.score, c.category, c.key))
    explain = {c.id: scoring.explain(c) for c in candidates[: opts.top]}
    gap_md = gap_doc(prey, maw, candidates, facts, verdict).render(opts.md_budget)
    menu_md = menu_doc(
        prey, maw, candidates, hidden, verdict, top=opts.top, explain=explain
    ).render(opts.md_budget)
    by_category: dict[str, int] = {}
    for candidate in candidates:
        by_category[candidate.category] = by_category.get(candidate.category, 0) + 1
    menu = {
        "schema": MENU_SCHEMA,
        "generated_at": now.isoformat(timespec="seconds"),
        "prey": {
            "label": prey.label,
            "url": prey.url,
            "sha": prey.sha,
            "license": prey.spdx,
            "license_class": prey.license.get("class"),
            "repository": repository,
            "ecosystems": sorted(prey.ecosystems),
            "runtime_ecosystems": sorted(prey.compatible_ecosystems - prey.ecosystems),
            "evidence_capability": prey.evidence_capability,
            "objects": str(prey_objects.resolve()) if prey_objects is not None else None,
            "root": str(prey_root.resolve()) if prey_root is not None else None,
        },
        "maw": {
            "label": maw.label,
            "url": maw.url,
            "sha": maw.sha,
            "license": maw_spdx,
            "ecosystems": sorted(maw.ecosystems),
            "runtime_ecosystems": sorted(maw.compatible_ecosystems - maw.ecosystems),
            "root": str(maw_root) if maw_root else None,
        },
        "verdict": verdict,
        "mode": opts.mode,
        "hunger": opts.hunger,
        "scoring": scoring.to_dict(),
        "memory": opts.memory,
        "counts": {
            "total": len(candidates),
            "top": opts.top,
            "hidden": len(hidden),
            "by_category": by_category,
        },
        "candidates": [c.to_dict() for c in candidates],
        "initial_candidates": initial_candidates,
        "recommendation_scope_exclusions": scope_hidden,
        "hidden": hidden,
    }
    return CompareResult(
        prey=prey,
        maw=maw,
        candidates=candidates,
        hidden=hidden,
        verdict=verdict,
        scoring=scoring,
        facts=facts,
        gap_md=gap_md,
        menu_md=menu_md,
        menu=menu,
        prey_dir=prey_dir,
        maw_dir=maw_dir,
    )


def write_meal(result: CompareResult, out_dir: Path) -> list[str]:
    """Write one meal: this maw, that prey, that commit.

    Not into the prey's digest. A digest describes one repository and is shared by every maw
    that eats it; a menu is about a pair, and the licence verdict in it depends on the maw's
    own licence. Writing pair-specific facts into the prey's digest let a second maw silently
    overwrite the first one's menu.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "gap.md").write_text(result.gap_md, encoding="utf-8", newline="\n")
    (out_dir / "menu.md").write_text(result.menu_md, encoding="utf-8", newline="\n")
    (out_dir / "menu.json").write_text(
        json.dumps(result.menu, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    meal_info = {
        "schema": MEAL_SCHEMA,
        "generated_at": result.menu["generated_at"],
        "prey": result.menu["prey"],
        "maw": result.menu["maw"],
        "prey_digest": str(result.prey_dir) if result.prey_dir else None,
        "maw_digest": str(result.maw_dir) if result.maw_dir else None,
        "candidates": result.menu["counts"]["total"],
        "hidden": result.menu["counts"]["hidden"],
        "verdict": result.verdict,
        "maw_license": as_dict(result.menu["maw"]).get("license"),
    }
    (out_dir / "meal.json").write_text(
        json.dumps(meal_info, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return list(MEAL_FILES)


def locate_meal(
    prey_label: str, prey_sha: str, maw_root: Path, options: DigestOptions | None = None
) -> Path:
    """Where this maw keeps its meal of that prey at that commit."""
    cache_root = (options or DigestOptions()).cache_root
    return maw_paths(maw_root, cache_root).meal(prey_label, prey_sha)


def meal_for(prey: Target, maw_root: Path, options: DigestOptions | None = None) -> Path:
    """The same, for a caller that has a target rather than a digested prey."""
    opts = options or DigestOptions()
    prey_sha = locate_digest_sha(prey, opts)
    return locate_meal(prey.label, prey_sha, maw_root, opts)


def load_menu(meal_dir: Path) -> dict[str, Any] | None:
    path = meal_dir / "menu.json"
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        raise CrabError(
            f"cannot read saved menu {path}",
            hint="the menu is damaged or unreadable; rerun crab compare for this prey and maw",
        ) from exc
    if not isinstance(loaded, dict):
        raise CrabError(f"saved menu {path} must be an object", hint="rerun crab compare")
    try:
        menu_candidates(loaded)
    except CrabError:
        raise CrabError(
            f"saved menu {path} contains malformed candidates", hint="rerun crab compare"
        ) from None
    return loaded


def menu_candidates(menu: dict[str, Any]) -> list[Candidate]:
    rows = menu.get("candidates", [])
    if not isinstance(rows, list):
        raise CrabError("menu candidates must be an array")
    cards: list[Candidate] = []
    for index, item in enumerate(rows):
        try:
            if not isinstance(item, dict) or any(
                not isinstance(item.get(key), str) for key in ("category", "key", "title", "what")
            ):
                raise ValueError("candidate identity shape")
            for name in (
                "prey_state",
                "maw_state",
                "serve_as",
                "effort",
                "risk",
                "uptake_kind",
                "origin",
                "license_reason",
                "license_mode",
                "why",
                "how",
                "status",
                "material",
                "license_policy_reason",
            ):
                if name in item and not isinstance(item[name], str):
                    raise ValueError("candidate string shape")
            for name in ("value", "uptake", "score"):
                if name in item and (
                    isinstance(item[name], bool)
                    or not isinstance(item[name], int | float)
                    or not math.isfinite(item[name])
                ):
                    raise ValueError("candidate number shape")
            if not isinstance(item.get("trace", {}), dict):
                raise ValueError("candidate trace shape")
            tags = item.get("tags", [])
            evidence = item.get("evidence", [])
            if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
                raise ValueError("candidate tags shape")
            if not isinstance(evidence, list) or any(
                not isinstance(row, dict) or not isinstance(row.get("path"), str)
                for row in evidence
            ):
                raise ValueError("candidate evidence shape")
            cards.append(Candidate.from_dict(item))
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError, CrabError):
            raise CrabError(f"malformed menu candidate at position {index + 1}") from None
    return cards


IssueLookup = Callable[[Slug, str], dict[str, dict[str, Any]]]


def compare_for_maw(
    prey_target: Target,
    maw_root: Path,
    *,
    digest_options: DigestOptions | None = None,
    top: int = 30,
    issue_lookup: IssueLookup | None = None,
    now: datetime | None = None,
    log: Callable[[str], None] = _noop,
    allow_partial: bool = False,
    record_ledger: bool = True,
    persist_meal: bool = True,
    prey_digest_dir: Path | None = None,
    prey_objects: Path | None = None,
) -> tuple[CompareResult, DigestResult, Ledger, MawConfig]:
    """The full maw-aware comparison: .crab.yml hunger and scoring, ledger and issue dedup."""
    validate_digest_options(digest_options or DigestOptions())
    if top < 1:
        raise UsageError("--top must be positive", hint="pass --top N with N >= 1")
    config = MawConfig.load(maw_root)
    d_opts = replace(digest_options or DigestOptions(), budget_policy=config.budget.policy)
    ledger = Ledger.load(config.ledger_path(d_opts.cache_root), maw=maw_root.name)
    ledger_input = ledger.to_dict(now=now)
    hidden = ledger.hidden_ids()
    # The Feeder deliberately omits live issue lookup. Preserve that choice rather
    # than presenting a ledger-only fingerprint as a completed GitHub query.
    issue_lookup_status = "disabled" if issue_lookup is None else "unavailable"
    if issue_lookup is not None:
        slug = maw_slug(maw_root)
        if slug is not None:
            try:
                for nutrient_id, info in issue_lookup(slug, config.serve.label).items():
                    hidden.setdefault(
                        nutrient_id, f"issue #{info.get('number')} ({info.get('state')})"
                    )
            except CrabError as exc:
                issue_lookup_status = "failed"
                log(f"warning: could not check existing issues: {exc.message}")
            else:
                issue_lookup_status = "complete"
    learned, memory = learn(
        ledger, Scoring.default().merged(config.scoring), config.memory, overrides=config.scoring
    )
    for key in memory.diagnostics:
        log(f"warning: legacy learning family {key[:120]!r} is retained but not applied")
    options = CompareOptions(
        hunger=config.hunger,
        scoring=learned.to_dict(),
        memory=memory.to_dict(),
        ignore=config.ignore,
        dependency_scope_exclusions=config.dependency_scope_exclusions,
        top=top,
        maw_license=config.license or d_opts.maw_license,
        hidden_ids=hidden,
        now=now,
        maw_config=config,
        allow_partial=allow_partial,
        mode=config.mode,
    )
    result, prey_digest, _ = run_compare(
        prey_target,
        maw_root,
        digest_options=d_opts,
        options=options,
        log=log,
        persist_meal=persist_meal,
        prey_digest_dir=prey_digest_dir,
        prey_objects=prey_objects,
    )
    if result.verdict["relationship"] != Relationship.FOREIGN.value:
        log(f"license relationship: {result.verdict['relationship']} (from .crab.yml trust)")
    # Bind effective hidden decisions without exporting the owner issue inventory.
    result.menu["analysis_inputs"] = {
        "ledger": ledger_input,
        "policy": config.raw,
        "hidden_ids_sha256": fingerprint(hidden),
        "issue_lookup_status": issue_lookup_status,
    }
    assert result.maw_dir is not None
    result.menu["receiving_context"] = receiving_context(
        maw_root, result.maw.manifest, config.raw, ledger_input
    )
    if record_ledger:
        new = ledger.record_meal(result.menu, result.candidates, now=now)
        saved = ledger.save(now=now)
        log(
            f"ledger: {new} new nutrients, {len(ledger.entries)} known"
            + (f", saved to {saved}" if saved else " (ledger mode: none)")
        )
    from ..digest import worktree_fingerprint
    from ..fetch.git import GitRunner

    git = GitRunner(maw_root)
    result.menu["post_comparison_worktree"] = worktree_fingerprint(
        git if git.is_repo_root() else None, maw_root
    )
    if persist_meal and result.meal_dir is not None:
        write_meal(result, result.meal_dir)
    return result, prey_digest, ledger, config


def run_compare(
    prey_target: Target,
    maw_path: Path,
    *,
    digest_options: DigestOptions | None = None,
    options: CompareOptions | None = None,
    log: Callable[[str], None] = _noop,
    persist_meal: bool = True,
    prey_digest_dir: Path | None = None,
    prey_objects: Path | None = None,
) -> tuple[CompareResult, DigestResult, DigestResult]:
    """Digest both sides and compare; only persist the CLI meal when requested."""
    d_opts = digest_options or DigestOptions()
    opts = options or CompareOptions()
    if opts.top < 1:
        # A negative --top would slice all but the last card and a zero one would
        # write an empty meal, so the count is refused before any prey is read.
        raise UsageError("--top must be positive", hint="pass --top N with N >= 1")
    if prey_digest_dir is None:
        if prey_objects is not None:
            raise CrabError("--prey-objects requires --prey-digest")
        prey_result = run_digest(prey_target, d_opts, log=log)
    else:
        side = Side.load(prey_digest_dir, objects=prey_objects)
        if (
            prey_target.slug is None
            or side.url != prey_target.slug.url
            or side.label.casefold() != prey_target.label.casefold()
        ):
            raise CrabError("donor digest identity does not match the requested public repository")
        if (
            not side.sha
            or side.failed_miners
            or digest_integrity_errors(prey_digest_dir, side.manifest)
        ):
            raise CrabError(
                "donor digest is incomplete or inconsistent; reacquire the public artifact"
            )
        prey_result = DigestResult(prey_digest_dir, side.manifest, cached=True)
    maw_options = DigestOptions(
        depth=d_opts.depth,
        force=d_opts.force,
        maw_license=opts.maw_license or d_opts.maw_license,
        now=d_opts.now,
        md_budget=d_opts.md_budget,
        total_budget=d_opts.total_budget,
        budget_policy=d_opts.budget_policy,
        cache_root=d_opts.cache_root,
        ignore=opts.ignore,
        wiki_path=d_opts.maw_wiki_path,
    )
    maw_result = run_digest(Target(path=maw_path), maw_options, log=log)
    prey_root_value = as_dict(prey_result.manifest.get("prey")).get("root")
    prey_root = Path(prey_root_value) if isinstance(prey_root_value, str) else None
    result = compare_digests(
        prey_result.out_dir,
        maw_result.out_dir,
        prey_root=prey_root if prey_root and prey_root.is_dir() else None,
        maw_root=maw_path,
        options=opts,
        prey_objects=prey_objects,
    )
    if persist_meal:
        meal_dir = locate_meal(result.prey.label, result.prey.sha, maw_path, d_opts)
        result.meal_dir = meal_dir
        write_meal(result, meal_dir)
    log(
        f"compared {result.prey.label}@{result.prey.short_sha} with "
        f"{result.maw.label}@{result.maw.short_sha}: {len(result.candidates)} candidates"
    )
    return result, prey_result, maw_result
