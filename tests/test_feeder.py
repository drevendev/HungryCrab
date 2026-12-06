from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from helpers import copy_repo

from hungry_crab import digest as digest_module
from hungry_crab import feeder as feeder_module
from hungry_crab.cache import Slug, Target, maw_paths, prey_paths
from hungry_crab.cli import main
from hungry_crab.errors import CrabError, UsageError
from hungry_crab.feeder import EatOptions, eat
from hungry_crab.fetch.git import GitRunner
from hungry_crab.fetch.github import GitHubClient
from hungry_crab.fetch.provider_budget import ProviderAttemptBudget, ProviderBudgetError
from hungry_crab.ledger import Ledger
from hungry_crab.miners import MINER_NAMES, inventory


def test_eat_exports_complete_bundle_and_preserves_maw_and_ledger(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
) -> None:
    maw = copy_repo(pyproject_cli, tmp_path / "maw")
    (maw / ".crab.yml").write_text("license: MIT\nmode: strict\nledger: repo\n", encoding="utf-8")
    ledger_path = maw / ".crab" / "ledger.json"
    ledger = Ledger.load(ledger_path, maw=maw.name)
    ledger.save()
    before = {p.relative_to(maw): p.read_bytes() for p in maw.rglob("*") if p.is_file()}
    result = eat(
        Target(path=npm_app),
        maw,
        EatOptions(out=tmp_path / "bundle", cache_root=tmp_path / "cache", wiki=False),
    )
    after = {p.relative_to(maw): p.read_bytes() for p in maw.rglob("*") if p.is_file()}
    assert before == after
    assert result.manifest["side_effects"] == {"issues_created": 0, "ledger_written": False}
    menu = json.loads((result.out_dir / "menu.json").read_text(encoding="utf-8"))
    assert menu["analysis_inputs"]["issue_lookup_status"] == "disabled"
    assert result.manifest["mode"] == "strict"
    assert {
        "menu.md",
        "gap.md",
        "menu.json",
        "meal.json",
        "feeder.json",
        "prey-digest",
        "maw-digest",
    } == {p.name for p in result.out_dir.iterdir()}
    for side in ("prey", "maw"):
        manifest = json.loads((result.out_dir / f"{side}-digest" / "manifest.json").read_text())
        assert len(manifest["miners"]) == len(MINER_NAMES) and all(
            m["ok"] for m in manifest["miners"]
        )
    meal = json.loads((result.out_dir / "meal.json").read_text())
    assert meal["prey_digest"] == "prey-digest" and meal["maw_digest"] == "maw-digest"


@pytest.mark.parametrize("role", ["meal", "digest", "manifest"])
@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_feeder_refuses_non_regular_export_member(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    kind: str,
) -> None:
    sentinel = tmp_path / "outside.txt"
    sentinel.write_bytes(b"not part of the generated bundle")
    compare = feeder_module.compare_for_maw

    def compare_with_unsafe_member(*args: Any, **kwargs: Any) -> Any:
        result, prey_digest, ledger, config = compare(*args, **kwargs)
        assert result.meal_dir is not None
        if role == "meal":
            member = result.meal_dir / "menu.md"
        elif role == "digest":
            member = prey_digest.out_dir / "inventory.json"
        else:
            member = prey_digest.out_dir / "manifest.json"
        assert member.is_file()
        member.unlink()
        if kind == "directory":
            member.mkdir()
        else:
            try:
                member.symlink_to(sentinel)
            except OSError:
                pytest.skip("file symlinks are unavailable on this runner")
        return result, prey_digest, ledger, config

    monkeypatch.setattr(feeder_module, "compare_for_maw", compare_with_unsafe_member)
    out = tmp_path / "bundle"
    with pytest.raises(CrabError, match="Feeder export member must be a regular file"):
        eat(
            Target(path=npm_app),
            pyproject_cli,
            EatOptions(out=out, cache_root=tmp_path / "cache", wiki=False),
        )
    assert not out.exists()
    assert not list(tmp_path.glob(".bundle-*"))
    assert sentinel.read_bytes() == b"not part of the generated bundle"


@pytest.mark.parametrize(
    "case", ["extra-page", "missing-member", "truncated-copy", "manifest", "manifest-bool-int"]
)
def test_feeder_refuses_inconsistent_staged_digest(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    original_copy = feeder_module._copy_digest

    def copy_and_damage(source: Path, destination: Path) -> None:
        original_copy(source, destination)
        if destination.name != "prey-digest":
            return
        if case == "extra-page":
            (destination / "history.999.md").write_text("stale page", encoding="utf-8")
        elif case == "missing-member":
            (destination / "inventory.json").unlink()
        elif case == "truncated-copy":
            member = destination / "inventory.json"
            member.write_bytes(member.read_bytes()[:1])
        else:
            member = destination / "manifest.json"
            data = json.loads(member.read_text(encoding="utf-8"))
            if case == "manifest-bool-int":
                assert data["miners"][0]["ok"] is True
                data["miners"][0]["ok"] = 1
            else:
                data["warnings"].append("changed after preflight")
            member.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setattr(feeder_module, "_copy_digest", copy_and_damage)
    out = tmp_path / "bundle"
    with pytest.raises(CrabError, match="Feeder staged digest"):
        eat(
            Target(path=npm_app),
            pyproject_cli,
            EatOptions(out=out, cache_root=tmp_path / "cache", wiki=False),
        )
    assert not out.exists()
    assert not list(tmp_path.glob(".bundle-*"))


@pytest.mark.parametrize("damage_source", [False, True])
def test_feeder_refuses_same_size_digest_byte_substitution(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damage_source: bool,
) -> None:
    original_copy = feeder_module._copy_digest

    def change_bytes(member: Path) -> None:
        before = member.read_bytes()
        after = before.replace(b"\n", b" ", 1)
        # Preserve both the byte count and parsed JSON, changing only raw bytes.
        assert after != before and len(after) == len(before)
        assert json.loads(after) == json.loads(before)
        member.write_bytes(after)

    def copy_and_substitute(source: Path, destination: Path) -> None:
        if destination.name == "prey-digest" and damage_source:
            change_bytes(source / "inventory.json")
        original_copy(source, destination)
        if destination.name == "prey-digest" and not damage_source:
            change_bytes(destination / "inventory.json")

    monkeypatch.setattr(feeder_module, "_copy_digest", copy_and_substitute)
    out = tmp_path / "bundle"
    with pytest.raises(CrabError, match="Feeder staged digest byte hash mismatch"):
        eat(
            Target(path=npm_app),
            pyproject_cli,
            EatOptions(out=out, cache_root=tmp_path / "cache", wiki=False),
        )
    assert not out.exists()
    assert not list(tmp_path.glob(".bundle-*"))


def test_feeder_cli_prints_json_and_uses_bounded_defaults(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = main(
        [
            "--cache-dir",
            str(tmp_path / "cache"),
            "eat",
            str(npm_app),
            "--deterministic",
            "--maw",
            str(pyproject_cli),
            "--out",
            str(tmp_path / "bundle"),
            "--no-wiki",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema"] == "hungry-crab.feeder/1"
    assert EatOptions().shallow and EatOptions().since == "90d"
    assert not (maw_paths(pyproject_cli, tmp_path / "cache").ledger_file).exists()


def test_feeder_refuses_visibility_loss_unless_explicitly_allowed(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(inventory, "MAX_FILES", {"normal": 2, "deep": 2})
    opts = EatOptions(out=tmp_path / "bundle", cache_root=tmp_path / "cache", wiki=False)
    with pytest.raises(CrabError, match="whole tree"):
        eat(Target(path=npm_app), pyproject_cli, opts)
    assert not opts.out.exists()  # type: ignore[union-attr]
    opts.allow_loss = True
    result = eat(Target(path=npm_app), pyproject_cli, opts)
    assert result.out_dir.is_dir()


def test_feeder_refuses_existing_artifact_before_doing_work(npm_app: Path, tmp_path: Path) -> None:
    out = tmp_path / "bundle"
    out.mkdir()
    (out / "sentinel").write_text("keep", encoding="utf-8")
    with pytest.raises(UsageError, match="not empty"):
        eat(Target(path=npm_app), npm_app, EatOptions(out=out))
    assert (out / "sentinel").read_text() == "keep"


def test_feeder_does_not_reacquire_missing_prey_after_acquisition(
    pyproject_cli: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate the acquired checkout disappearing before comparison starts.
    # The initial acquisition is outside this regression's scope; no network is used.
    monkeypatch.setattr(feeder_module, "acquisition_scope", lambda *_args: nullcontext())
    monkeypatch.setattr(feeder_module, "_acquire", lambda *_args: ({}, None))

    def forbidden_catch(*_args: object, **_kwargs: object) -> None:
        pytest.fail("comparison attempted unmetered acquisition")

    monkeypatch.setattr(digest_module, "catch", forbidden_catch)
    out = tmp_path / "bundle"
    with pytest.raises(CrabError, match="further acquisition is disabled"):
        eat(
            Target(slug=Slug("example", "prey")),
            pyproject_cli,
            EatOptions(out=out, cache_root=tmp_path / "cache", wiki=False),
            github=GitHubClient(prefer_gh=False),
        )
    assert not out.exists()


@pytest.mark.parametrize("expire", [False, True])
def test_bounded_feeder_checks_deadline_after_bundle_staging(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    expire: bool,
) -> None:
    now = [0.0]
    budget = ProviderAttemptBudget(1, 10.0, clock=lambda: now[0])
    # Simulate the last allowed provider attempt completing on time.
    budget.reserve(1.0)
    client = GitHubClient(prefer_gh=False, attempt_budget=budget)
    original_copy = feeder_module._copy_digest

    def copy_and_advance(source: Path, destination: Path) -> None:
        original_copy(source, destination)
        if expire:
            now[0] = 10.0

    monkeypatch.setattr(feeder_module, "_copy_digest", copy_and_advance)
    out = tmp_path / "bundle"
    opts = EatOptions(out=out, cache_root=tmp_path / "cache", wiki=False)
    if expire:
        with pytest.raises(ProviderBudgetError, match="deadline exhausted"):
            eat(Target(path=npm_app), pyproject_cli, opts, github=client)
        assert not out.exists()
        assert not list(tmp_path.glob(".bundle-*"))
    else:
        result = eat(Target(path=npm_app), pyproject_cli, opts, github=client)
        assert result.out_dir == out
        assert (out / "feeder.json").is_file()
    assert budget.attempts == 1


def test_bounded_feeder_refuses_expired_budget_before_acquisition(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [0.0]
    budget = ProviderAttemptBudget(1, 10.0, clock=lambda: now[0])
    client = GitHubClient(prefer_gh=False, attempt_budget=budget)
    now[0] = 10.0

    def forbidden_acquire(*_args: object, **_kwargs: object) -> None:
        pytest.fail("expired Feeder entered acquisition")

    monkeypatch.setattr(feeder_module, "_acquire", forbidden_acquire)
    out = tmp_path / "bundle"
    with pytest.raises(ProviderBudgetError, match="deadline exhausted"):
        eat(
            Target(path=npm_app),
            pyproject_cli,
            EatOptions(out=out, cache_root=tmp_path / "cache", wiki=False),
            github=client,
        )
    assert budget.attempts == 0
    assert not out.exists()


@pytest.mark.parametrize(
    "case", ["receipt", "checkout", "dirty", "matching", "assume-unchanged", "skip-worktree"]
)
def test_expected_prey_sha_checked_before_comparison(
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    slug = Slug("example", "prey")
    root = tmp_path / "cache"
    repo = copy_repo(npm_app, prey_paths(slug, root).repo, with_git=True)
    observed = GitRunner(repo).head_sha()
    other = "a" * 40 if observed != "a" * 40 else "b" * 40
    expected = other if case == "checkout" else observed
    receipt = other if case == "receipt" else expected
    if case == "dirty":
        (repo / "untracked.txt").write_text("different bytes", encoding="utf-8")
    elif case in {"assume-unchanged", "skip-worktree"}:
        git = GitRunner(repo)
        tracked = "package.json"
        git.run("update-index", f"--{case}", "--", tracked)
        (repo / tracked).write_text("different bytes", encoding="utf-8")
        assert git.run("diff", "HEAD") == ""
    monkeypatch.setattr(feeder_module, "acquisition_scope", lambda *_args: nullcontext())
    monkeypatch.setattr(
        feeder_module, "_acquire", lambda *_args: ({"catch": {"sha": receipt}}, None)
    )
    entered = []

    def compare(*_args: object, **_kwargs: object) -> None:
        entered.append(True)
        raise CrabError("comparison reached")

    monkeypatch.setattr(feeder_module, "compare_for_maw", compare)
    out = tmp_path / "bundle"
    messages = {
        "receipt": "catch does not match expected prey SHA",
        "checkout": "checkout does not match expected prey SHA",
        "dirty": "checkout is not verifiably clean",
        "assume-unchanged": "checkout has unverifiable index entries",
        "skip-worktree": "checkout has unverifiable index entries",
        "matching": "comparison reached",
    }
    with pytest.raises(CrabError, match=messages[case]):
        eat(
            Target(slug=slug),
            pyproject_cli,
            EatOptions(out=out, cache_root=root, wiki=False, expected_prey_sha=expected),
            github=GitHubClient(prefer_gh=False),
        )
    assert entered == ([True] if case == "matching" else [])
    assert not out.exists()


def test_expected_prey_sha_rejects_local_target(npm_app: Path) -> None:
    with pytest.raises(UsageError, match="requires a remote GitHub prey"):
        eat(Target(path=npm_app), npm_app, EatOptions(expected_prey_sha="a" * 40))
