"""Exercise the initial snapshot admission boundary independently of continuation."""

from datetime import UTC, datetime, tzinfo
from pathlib import Path

import pytest
from test_mcp_snapshots import service_pair

from hungry_crab import mcp_snapshot
from hungry_crab.errors import CrabError


def test_utc_day_changes_before_initial_snapshot_admission(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service, prey, _ = service_pair(tmp_path)
    current = datetime(2026, 1, 1, 23, 59, 59, tzinfo=UTC)
    original_evidence = mcp_snapshot.evidence_identity

    class Clock:
        @staticmethod
        def now(tz: tzinfo | None = None) -> datetime:
            assert tz is UTC
            return current

    def cross_midnight(value: mcp_snapshot.Analysis) -> str:
        nonlocal current
        evidence = original_evidence(value)
        current = datetime(2026, 1, 2, 0, 0, 0, tzinfo=UTC)
        return evidence

    # Advance only the identity day, after real analysis and evidence validation
    # but before the final live input check. Keep the monotonic TTL untouched.
    monkeypatch.setattr(mcp_snapshot, "datetime", Clock)
    monkeypatch.setattr(mcp_snapshot, "evidence_identity", cross_midnight)
    with pytest.raises(CrabError, match="MCP inputs changed during analysis"):
        service.digest(str(prey))
    assert not service.snapshots.entries
    assert service.snapshots.counters == {"analyses": 1, "hits": 0, "validations": 0}

    with pytest.raises(CrabError, match="snapshot changed, expired or is unavailable"):
        service.digest(str(prey), page="inventory.md")
    assert not service.snapshots.entries
    assert service.snapshots.counters == {"analyses": 1, "hits": 0, "validations": 0}

    restarted = service.digest(str(prey))
    assert not restarted["snapshot"]["reused"]
    page = service.digest(str(prey), page="inventory.md")
    assert page["snapshot"]["reused"]
    assert page["snapshot"]["id"] == restarted["snapshot"]["id"]
    assert service.snapshots.counters == {"analyses": 2, "hits": 1, "validations": 1}
