"""Actual miner/compare call counts and invalidation of one shallow MCP meal."""

from __future__ import annotations

import os
import shutil
import time
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest
from fixture_builder import git
from test_discovery_inputs import repository

from hungry_crab import digest as digest_module
from hungry_crab import mcp_service, mcp_snapshot
from hungry_crab.errors import CrabError
from hungry_crab.mcp_service import AnalysisService


@pytest.fixture(autouse=True)
def snapshot_day(monkeypatch: pytest.MonkeyPatch) -> list[datetime]:
    """Control only the snapshot identity's UTC date, not the monotonic TTL."""
    current = [datetime(2026, 1, 1, 23, 59, tzinfo=UTC)]

    class SnapshotClock:
        @staticmethod
        def now(tz: tzinfo) -> datetime:
            return current[0].astimezone(tz)

    monkeypatch.setattr(mcp_snapshot, "datetime", SnapshotClock)
    return current


ServicePair = tuple[AnalysisService, Path, Path]


def _donor(root: Path) -> Path:
    return repository(
        root,
        {
            "app.py": "pass\n",
            ".github/dependabot.yml": "version: 2\nupdates: []\n",
            ".editorconfig": "root = true\n",
        },
    )


def _maw(root: Path) -> Path:
    return repository(root, {"app.py": "pass\n", ".crab.yml": "ledger: none\n"})


@pytest.fixture(scope="session")
def service_templates(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path] | None:
    mode = os.environ.get("CRAB_MCP_FIXTURE_MODE", "baseline")
    if mode == "baseline":
        return None
    if mode != "copy":
        pytest.fail(f"Unknown CRAB_MCP_FIXTURE_MODE: {mode}")
    root = tmp_path_factory.mktemp("mcp-source-templates")
    return _donor(root / "donor"), _maw(root / "maw")


def service_pair(
    tmp_path: Path, service_templates: tuple[Path, Path] | None = None
) -> ServicePair:
    """Build an isolated pair; callers outside this module retain baseline behavior."""
    if service_templates is None:
        donor = _donor(tmp_path / "donor")
    else:
        donor = shutil.copytree(service_templates[0], tmp_path / "donor")
    shallow = tmp_path / "shallow"
    git(tmp_path, "clone", "--depth", "1", donor.as_uri(), str(shallow))
    if service_templates is None:
        maw = _maw(tmp_path / "maw")
    else:
        maw = shutil.copytree(service_templates[1], tmp_path / "maw")
    return AnalysisService([shallow, maw], tmp_path / "cache"), shallow, maw


@pytest.fixture(name="service_pair")
def _service_pair_fixture(
    tmp_path: Path, service_templates: tuple[Path, Path] | None
) -> ServicePair:
    return service_pair(tmp_path, service_templates)


def test_shallow_pages_use_one_analysis_and_preserve_sources(
    service_pair: ServicePair, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, prey, maw = service_pair
    miners, compares = 0, 0
    original = digest_module.run_miners
    original_compare = mcp_service.compare_for_maw

    def count_miners(*args: object, **kwargs: object) -> object:
        nonlocal miners
        miners += 1
        return original(*args, **kwargs)

    def count_compare(*args: object, **kwargs: object) -> object:
        nonlocal compares
        compares += 1
        return original_compare(*args, **kwargs)

    monkeypatch.setattr(digest_module, "run_miners", count_miners)
    monkeypatch.setattr(mcp_service, "compare_for_maw", count_compare)
    first = service.menu(str(prey), str(maw), limit=1)
    assert first["next_offset"] == 1
    # Mutating a response cannot poison the session snapshot.
    first["candidates"][0]["title"] = "client mutation"
    rest = service.menu(str(prey), str(maw), offset=1, limit=100)
    again = service.menu(str(prey), str(maw), limit=1)
    assert rest["snapshot"]["id"] == first["snapshot"]["id"]
    assert again["candidates"][0]["title"] != "client mutation"
    assert miners == 2 and compares == 1
    assert not (maw / ".crab" / "ledger.json").exists()
    assert service.snapshots.counters == {"analyses": 1, "hits": 2, "validations": 2}


@pytest.mark.parametrize(
    "change", ["source", "policy", "receiving", "detached", "refs", "shallow", "expired", "corrupt"]
)
def test_changed_inputs_refuse_continuation_and_rebuild_from_zero(
    service_pair: ServicePair, change: str
) -> None:
    service, prey, maw = service_pair
    first = service.menu(str(prey), str(maw), limit=1)
    if change == "source":
        (prey / "app.py").write_text("pass # changed\n", encoding="utf-8")
    elif change == "policy":
        (maw / ".crab.yml").write_text(
            "ledger: none\nscoring: {categories: {ci: 0.1}}\n", encoding="utf-8"
        )
    elif change == "receiving":
        (maw / "app.py").write_text("pass # receiving change\n", encoding="utf-8")
    elif change == "detached":
        git(maw, "checkout", "--detach", "-q", "HEAD")
    elif change == "refs":
        git(prey, "branch", "new-observed-ref")
    elif change == "shallow":
        (prey / ".git" / "shallow").unlink()
    elif change == "expired":
        service.snapshots.ttl = 0
    else:
        saved = next(iter(service.snapshots.entries.values())).value
        (saved.prey_dir / "inventory.json").write_text("{}", encoding="utf-8")
    with pytest.raises(CrabError, match="snapshot"):
        service.menu(str(prey), str(maw), offset=1)
    current = service.menu(str(prey), str(maw), limit=1)
    assert not current["snapshot"]["reused"]
    assert current["meal_dir"] is None and first["meal_dir"] is None


def test_digest_pages_reuse_snapshot_and_keep_shallow_truth(
    service_pair: ServicePair, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, prey, _ = service_pair
    first = service.digest(str(prey))
    saved = next(iter(service.snapshots.entries.values()), None)
    observations: list[str] = []
    original_inputs = mcp_service.input_identity
    original_evidence = mcp_snapshot.evidence_identity

    def age() -> str:
        if saved is None:
            return "no_entry"
        elapsed = time.monotonic() - saved.created
        return f"{elapsed:.3f}s (expired={elapsed >= service.snapshots.ttl})"

    def observe_inputs(*args: Any, **kwargs: Any) -> str | None:
        identity = original_inputs(*args, **kwargs)
        observations.append(
            f"input available={identity is not None}, "
            f"matches={saved is not None and identity == saved.inputs}, age={age()}"
        )
        return identity

    def observe_evidence(value: mcp_snapshot.Analysis) -> str:
        try:
            evidence = original_evidence(value)
        except CrabError:
            observations.append(f"evidence refused, age={age()}")
            raise
        observations.append(
            f"evidence matches={saved is not None and evidence == saved.evidence}, age={age()}"
        )
        return evidence

    # Observe only calls already made by the continuation; no extra Git/evidence reads.
    # Keep the real monotonic clock, real miners and fail-closed production behavior.
    monkeypatch.setattr(mcp_service, "input_identity", observe_inputs)
    monkeypatch.setattr(mcp_snapshot, "evidence_identity", observe_evidence)
    try:
        page = service.digest(str(prey), page="inventory.md")
    except CrabError as exc:
        if "snapshot changed, expired or is unavailable" not in str(exc):
            raise
        pytest.fail(
            f"snapshot continuation refused: admitted={saved is not None}, "
            f"age={age()}, observations={observations}, counters={service.snapshots.counters}",
            pytrace=False,
        )
    assert page["snapshot"]["reused"]
    assert page["manifest"]["prey"]["shallow"] is True
    assert first["snapshot"]["id"] == page["snapshot"]["id"]


def test_utc_day_change_refuses_continuation_and_requires_restart(
    service_pair: ServicePair, snapshot_day: list[datetime]
) -> None:
    service, prey, _ = service_pair
    first = service.digest(str(prey))
    assert service.snapshots.counters["analyses"] == 1
    assert service.digest(str(prey), page="inventory.md")["snapshot"]["reused"]
    before = dict(service.snapshots.counters)

    snapshot_day[0] = datetime(2026, 1, 2, 0, 0, tzinfo=UTC)
    with pytest.raises(CrabError, match="snapshot"):
        service.digest(str(prey), page="inventory.md")
    assert service.snapshots.counters == before

    restarted = service.digest(str(prey))
    assert not restarted["snapshot"]["reused"]
    assert restarted["snapshot"]["id"] != first["snapshot"]["id"]
    assert service.snapshots.counters["analyses"] == 2
    assert service.digest(str(prey), page="inventory.md")["snapshot"]["reused"]


def test_ledger_vote_invalidates_snapshot_without_counting_a_read_timestamp(
    service_pair: ServicePair,
) -> None:
    from hungry_crab.ledger import Ledger
    from hungry_crab.nutrients import Candidate

    service, prey, maw = service_pair
    (maw / ".crab.yml").write_text("ledger: repo\n", encoding="utf-8")
    (maw / ".gitignore").write_text(".crab/\n", encoding="utf-8")
    git(maw, "add", ".crab.yml", ".gitignore")
    git(maw, "commit", "-qm", "test: synthetic ledger policy")
    first = service.menu(str(prey), str(maw), limit=1)
    assert service.menu(str(prey), str(maw), offset=1)["snapshot"]["reused"]
    ledger = Ledger(maw / ".crab" / "ledger.json")
    card = Candidate.from_dict(first["candidates"][0])
    ledger.ensure(card)
    ledger.mark(card.id, "rejected", reason="authored synthetic owner feedback")
    ledger.save()
    with pytest.raises(CrabError, match="snapshot"):
        service.menu(str(prey), str(maw), offset=1)
    assert service.menu(str(prey), str(maw))["total"] == first["total"] - 1


def test_category_filter_reuses_analysis_and_eviction_requires_restart(
    service_pair: ServicePair,
) -> None:
    service, prey, maw = service_pair
    first = service.menu(str(prey), str(maw), limit=1)
    filtered = service.menu(str(prey), str(maw), category=first["candidates"][0]["category"])
    assert filtered["snapshot"]["reused"]
    assert service.snapshots.counters["analyses"] == 1
    service.snapshots.capacity = 1
    service.digest(str(prey))
    with pytest.raises(CrabError, match="unavailable"):
        service.menu(str(prey), str(maw), offset=1)


def test_evicted_digest_page_cannot_silently_start_another_snapshot(
    service_pair: ServicePair,
) -> None:
    service, prey, maw = service_pair
    service.snapshots.capacity = 1
    service.digest(str(prey))
    service.menu(str(prey), str(maw))
    analyses = service.snapshots.counters["analyses"]
    (prey / "app.py").write_text("pass # changed after eviction\n", encoding="utf-8")
    with pytest.raises(CrabError, match="snapshot"):
        service.digest(str(prey), page="inventory.md")
    assert service.snapshots.counters["analyses"] == analyses
    assert not service.digest(str(prey))["snapshot"]["reused"]
    assert service.digest(str(prey), page="inventory.md")["snapshot"]["reused"]


def test_receiving_edit_during_hit_validation_refuses_continuation(
    service_pair: ServicePair, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, prey, maw = service_pair
    service.menu(str(prey), str(maw), limit=1)
    original = mcp_snapshot.evidence_identity

    def edit_during_validation(value: mcp_snapshot.Analysis) -> str:
        evidence = original(value)
        (maw / "app.py").write_text("pass # edit during validation\n", encoding="utf-8")
        return evidence

    monkeypatch.setattr(mcp_snapshot, "evidence_identity", edit_during_validation)
    with pytest.raises(CrabError, match="snapshot"):
        service.menu(str(prey), str(maw), offset=1)
    assert service.snapshots.counters["analyses"] == 1
