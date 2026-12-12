from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import FIXED_NOW
from helpers import read_json

from hungry_crab import maw as maw_module
from hungry_crab.cache import Slug, Target
from hungry_crab.compare import (
    CompareOptions,
    _compare_loaded_sides,
    apply_hunger,
    compare_digests,
    load_menu,
    menu_candidates,
    run_compare,
    write_meal,
)
from hungry_crab.compare.candidates import Side
from hungry_crab.digest import DigestOptions, DigestResult
from hungry_crab.maw import MawConfig, TrustSettings
from hungry_crab.nutrients import Candidate, Evidence
from hungry_crab.tokens import estimate_tokens


def _ids(candidates: list[Candidate]) -> set[str]:
    return {c.id for c in candidates}


def test_other_stack_uptake_override_changes_cross_stack_scores(
    npm_digest: DigestResult, py_digest: DigestResult
) -> None:
    baseline = compare_digests(
        npm_digest.out_dir,
        py_digest.out_dir,
        options=CompareOptions(maw_license="MIT", scoring={"uptake": {"other_stack": 1.0}}),
    )
    zero = compare_digests(
        npm_digest.out_dir,
        py_digest.out_dir,
        options=CompareOptions(maw_license="MIT", scoring={"uptake": {"other_stack": 0.0}}),
    )
    cross = [
        card for card in baseline.candidates if card.uptake_kind == "other_stack" and card.score > 0
    ]
    assert cross, "the fixture must exercise a real cross-stack test nutrient"
    by_id = {card.id: card for card in zero.candidates}
    assert all(by_id[card.id].uptake == 0 and by_id[card.id].score < card.score for card in cross)


def test_compare_loaded_sides_preserves_output_without_reloading(
    npm_digest: DigestResult, py_digest: DigestResult, monkeypatch: pytest.MonkeyPatch
) -> None:
    opts = CompareOptions(now=FIXED_NOW)
    expected = compare_digests(npm_digest.out_dir, py_digest.out_dir, options=opts)
    prey = Side.load(npm_digest.out_dir)
    maw = Side.load(py_digest.out_dir)

    def refuse_reload(*args: object, **kwargs: object) -> Side:
        pytest.fail("loaded-side comparison must not reload the digest")

    monkeypatch.setattr(Side, "load", refuse_reload)
    result = _compare_loaded_sides(
        prey, maw, prey_dir=npm_digest.out_dir, maw_dir=py_digest.out_dir, opts=opts
    )
    assert result.prey is prey and result.maw is maw
    assert result.menu == expected.menu
    assert result.gap_md == expected.gap_md
    assert result.menu_md == expected.menu_md
    assert result.prey_dir == expected.prey_dir and result.maw_dir == expected.maw_dir


@pytest.mark.parametrize(
    ("owner", "trusted", "repository", "expected"),
    [
        ("acme", [], {"fork": False}, "own"),
        ("other", [], {"fork": False}, "foreign"),
        (None, [], {"fork": False}, "foreign"),
        (None, ["acme"], {"fork": False}, "own"),
        ("acme", [], {"fork": True}, "foreign"),
        (
            "acme",
            [],
            {
                "fork": True,
                "parent": {"full_name": "acme/parent"},
                "source": {"full_name": "stranger/source"},
            },
            "foreign",
        ),
    ],
)
def test_strict_compare_uses_only_admitted_maw_owner(
    npm_digest: DigestResult,
    py_digest: DigestResult,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    owner: str | None,
    trusted: list[str],
    repository: dict[str, object],
    expected: str,
) -> None:
    prey = Side.load(npm_digest.out_dir)
    prey = replace(
        prey,
        url="https://github.com/acme/prey",
        manifest={
            **prey.manifest,
            "prey": {**prey.manifest["prey"], "repository": repository},
        },
    )
    maw = Side.load(py_digest.out_dir)
    config = MawConfig(root=tmp_path, trust=TrustSettings(owners=trusted))

    def refuse_origin(root: Path) -> Slug:
        pytest.fail("strict Compare must not inspect the live maw origin")

    monkeypatch.setattr(maw_module, "maw_slug", refuse_origin)
    result = _compare_loaded_sides(
        prey,
        maw,
        prey_dir=npm_digest.out_dir,
        maw_dir=py_digest.out_dir,
        opts=CompareOptions(now=FIXED_NOW, maw_config=config),
        strict_admitted=True,
        admitted_maw_owner=owner,
    )
    assert result.verdict["relationship"] == expected
    assert result.verdict["admitted_maw_owner"] == owner
    assert result.menu["verdict"] == result.verdict


def test_ordinary_relationship_still_infers_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        maw_module, "maw_slug", lambda root: Slug.parse("https://github.com/acme/maw")
    )
    relationship = maw_module.relationship_for(
        Slug.parse("https://github.com/acme/prey"),
        MawConfig(root=tmp_path),
        repository={"fork": False},
    )
    assert relationship.value == "own"


def test_side_loads_a_digest(npm_digest: DigestResult, npm_app: Path) -> None:
    side = Side.load(npm_digest.out_dir, root=npm_app)
    assert side.label == "npm-app"
    assert side.spdx == "MIT"
    assert side.ecosystems == {"npm"}
    assert side.trait("has_dependabot") is True
    assert side.find_files(".github/workflows/*") == [
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
    ]
    assert side.blob_url("README.md") is None  # local prey has no URL


def test_python_maw_eats_npm_prey(
    npm_digest: DigestResult, py_digest: DigestResult, npm_app: Path, pyproject_cli: Path
) -> None:
    result = compare_digests(
        npm_digest.out_dir,
        py_digest.out_dir,
        prey_root=npm_app,
        maw_root=pyproject_cli,
        options=CompareOptions(now=FIXED_NOW),
    )
    ids = _ids(result.candidates)
    expected = {
        "crab:ci:ci.cache",
        "crab:ci:ci.concurrency",
        "crab:ci:ci.timeouts",
        "crab:tooling:tooling.dependabot",
        "crab:tooling:tooling.editorconfig",
        "crab:ai-config:ai-config.claude-md",
        "crab:ai-config:ai-config.skills",
        "crab:ai-config:ai-config.claude-settings",
        "crab:hygiene:hygiene.contributing",
        "crab:tests:tests.e2e",
    }
    assert expected <= ids
    # different ecosystems: no tool or dependency candidates, e2e is only transferable
    assert not any(i.startswith("crab:deps:") for i in ids)
    assert not any(i.startswith("crab:tooling:tooling.linter") for i in ids)
    e2e = next(c for c in result.candidates if c.id == "crab:tests:tests.e2e")
    assert e2e.uptake_kind == "other_stack" and e2e.uptake == 0.25
    assert "Playwright" in e2e.what
    architecture = next(c for c in result.candidates if c.category == "architecture")
    assert architecture.id == "crab:architecture:architecture.npm-app.raw"
    assert "src/lib/store.ts" in architecture.what and architecture.serve_as == "idea"
    # both sides are permissive: COPY, and scores are ranked
    assert result.verdict["mode"] == "COPY"
    assert all(c.license_mode == "COPY" for c in result.candidates)
    scores = [c.score for c in result.candidates]
    assert scores == sorted(scores, reverse=True)
    assert result.candidates[0].score >= 0.7
    cache = next(c for c in result.candidates if c.id == "crab:ci:ci.cache")
    assert [e.path for e in cache.evidence] == [
        ".github/workflows/ci.yml",
        ".github/workflows/release.yml",
    ]
    dependabot = next(c for c in result.candidates if c.id == "crab:tooling:tooling.dependabot")
    assert dependabot.evidence[0].path == ".github/dependabot.yml"
    assert "github-actions, npm" in dependabot.what
    assert dependabot.trace["prey"] == "npm-app"
    assert dependabot.trace["maw"] == "pyproject-cli"


def test_npm_maw_eats_python_prey(
    npm_digest: DigestResult, py_digest: DigestResult, npm_app: Path, pyproject_cli: Path
) -> None:
    result = compare_digests(
        py_digest.out_dir, npm_digest.out_dir, prey_root=pyproject_cli, maw_root=npm_app
    )
    ids = _ids(result.candidates)
    expected = {
        "crab:tooling:tooling.pre-commit",
        "crab:hygiene:hygiene.security-md",
        "crab:hygiene:hygiene.codeowners",
        "crab:hygiene:hygiene.issue-templates",
        "crab:hygiene:hygiene.pr-template",
        "crab:docs:docs.site",
        "crab:docs:docs.adr",
        "crab:docs:docs.directory",
        "crab:ai-config:ai-config.agents-md",
        "crab:ai-config:ai-config.cursor-rules",
        "crab:tests:tests.coverage-threshold",
        "crab:ci:ci.macos-runner",
    }
    assert expected <= ids
    assert "crab:tooling:tooling.python-version-file" not in ids, "npm maw cannot use it"
    assert "crab:hygiene:hygiene.contributing" not in ids, "the maw already has one"
    threshold = next(c for c in result.candidates if c.id == "crab:tests:tests.coverage-threshold")
    assert "80%" in threshold.title
    assert result.verdict["mode"] == "COPY"
    assert result.verdict["notice_required"] is True


def test_gpl_prey_lowers_every_score(
    npm_digest: DigestResult, dotnet_digest: DigestResult, npm_app: Path, dotnet_lib: Path
) -> None:
    result = compare_digests(
        dotnet_digest.out_dir, npm_digest.out_dir, prey_root=dotnet_lib, maw_root=npm_app
    )
    assert result.verdict["mode"] == "REIMPLEMENT"
    ids = _ids(result.candidates)
    assert {"crab:hygiene:hygiene.code-of-conduct", "crab:tests:tests.bench"} <= ids
    bench = next(c for c in result.candidates if c.id == "crab:tests:tests.bench")
    assert bench.uptake_kind == "other_stack" and bench.uptake == 0.25
    assert bench.license_mode == "REIMPLEMENT"
    assert max(c.score for c in result.candidates) < 0.5


def test_hunger_hides_and_downgrades() -> None:
    cards = [
        Candidate("ci", "ci.cache", "Cache", "caches", serve_as="pr"),
        Candidate("deps", "deps.npm.zod", "zod", "uses zod", serve_as="issue"),
        Candidate("docs", "docs.site", "Docs", "docs", serve_as="issue"),
    ]
    kept, hidden = apply_hunger(cards, {"deps": False, "ci": "issues-only", "docs": "ideas-only"})
    assert [c.id for c in kept] == ["crab:ci:ci.cache", "crab:docs:docs.site"]
    assert kept[0].serve_as == "issue" and kept[1].serve_as == "idea"
    assert hidden == [{"id": "crab:deps:deps.npm.zod", "reason": "hunger: deps is off"}]


def test_hidden_ids_and_scoring_overrides(
    npm_digest: DigestResult, py_digest: DigestResult
) -> None:
    options = CompareOptions(
        hidden_ids={"crab:ci:ci.cache": "ledger: rejected"},
        scoring={"categories": {"ci": 0.1}},
        top=5,
        now=FIXED_NOW,
    )
    result = compare_digests(npm_digest.out_dir, py_digest.out_dir, options=options)
    assert "crab:ci:ci.cache" not in _ids(result.candidates)
    assert {"id": "crab:ci:ci.cache", "reason": "ledger: rejected"} in result.hidden
    assert result.menu["scoring"]["categories"]["ci"] == 0.1
    assert not any(c.category == "ci" for c in result.candidates[:3])
    assert result.menu["counts"]["top"] == 5
    assert len(result.shown) == 5
    assert result.menu["generated_at"].startswith("2025-06-01")


def test_markdown_outputs_and_manifest_refresh(
    npm_digest: DigestResult, py_digest: DigestResult, npm_app: Path, tmp_path: Path
) -> None:
    result = compare_digests(npm_digest.out_dir, py_digest.out_dir, prey_root=npm_app)
    assert result.gap_md.startswith("# Gap: pyproject-cli vs npm-app@")
    assert "## Prey has, maw lacks" in result.gap_md
    assert "| has_dependabot | no | yes |" in result.gap_md
    assert result.menu_md.startswith("# Menu: npm-app@")
    assert "| 1 | " in result.menu_md
    assert "crab:ci:ci.cache" in result.menu_md
    assert estimate_tokens(result.menu_md) <= 3500
    out = tmp_path / "meal"
    names = write_meal(result, out)
    assert names == ["gap.md", "menu.md", "menu.json", "meal.json"]
    meal = json.loads((out / "meal.json").read_text(encoding="utf-8"))
    assert meal["schema"] == "hungry-crab.meal/1"
    # the verdict depends on the maw's licence, so it is a fact about the pair
    assert meal["verdict"]["mode"] == "COPY"
    assert meal["maw_license"] == "Apache-2.0"
    assert meal["prey"]["label"] == "npm-app" and meal["maw"]["label"] == "pyproject-cli"
    menu = load_menu(out)
    assert menu is not None and menu["schema"] == "hungry-crab.menu/1"
    cards = menu_candidates(menu)
    assert cards[0].id == result.candidates[0].id
    assert cards[0].evidence == result.candidates[0].evidence


def test_run_compare_end_to_end(npm_app: Path, pyproject_cli: Path, tmp_path: Path) -> None:
    result, prey_digest, maw_digest = run_compare(
        Target(path=npm_app),
        pyproject_cli,
        digest_options=DigestOptions(now=FIXED_NOW, cache_root=tmp_path / "cache"),
        options=CompareOptions(now=FIXED_NOW),
    )
    meal_dir = result.meal_dir
    assert meal_dir is not None
    assert (meal_dir / "menu.json").is_file()
    assert (meal_dir / "gap.md").is_file()
    assert meal_dir.is_relative_to(tmp_path / "cache" / "maws")
    assert meal_dir.parent.name == "meals"
    assert meal_dir.name.startswith("npm-app@")
    # the prey's digest stays about the prey: no menu, no pair-specific verdict
    assert not (prey_digest.out_dir / "menu.json").exists()
    manifest = read_json(prey_digest, "manifest.json")
    assert "menu.md" not in [f["name"] for f in manifest["files"]]
    assert manifest["summary"]["license"]["verdict"] is None
    assert manifest["summary"]["license"]["spdx"] == "MIT"
    assert maw_digest.out_dir.is_relative_to(tmp_path / "cache" / "maws")
    assert result.menu["maw"]["license"] == "Apache-2.0"
    meal_info = json.loads((meal_dir / "meal.json").read_text(encoding="utf-8"))
    assert meal_info["maw"]["label"] == "pyproject-cli"
    # cached digests on the second run, fresh comparison
    again, _, _ = run_compare(
        Target(path=npm_app),
        pyproject_cli,
        digest_options=DigestOptions(now=FIXED_NOW, cache_root=tmp_path / "cache"),
        options=CompareOptions(now=FIXED_NOW),
    )
    assert _ids(again.candidates) == _ids(result.candidates)


def test_candidate_roundtrip() -> None:
    card = Candidate(
        "ci", "ci.cache", "Cache", "caches", evidence=[Evidence("a.yml", "https://x/a.yml")]
    )
    card.score = 0.5
    data = card.to_dict()
    assert data["id"] == "crab:ci:ci.cache"
    restored = Candidate.from_dict({**data, "unknown_field": 1})
    assert restored == card
