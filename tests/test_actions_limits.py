"""Model-free controls for resource declaration admission."""

from dataclasses import asdict

import pytest

from hungry_crab.actions_limits import parse_physical_limits
from hungry_crab.errors import UsageError


def maximums() -> dict[str, int]:
    return {
        "download_bytes": 314572800,
        "acquisition_disk_bytes": 1073741824,
        "job_seconds": 1200,
        "investigation_seconds": 2700,
        "artifact_archive_bytes": 33554432,
        "artifact_unpacked_bytes": 134217728,
        "artifact_members": 4096,
        "source_window_lines": 60,
        "source_window_bytes": 8192,
    }


def test_accepts_explicit_maximums() -> None:
    assert asdict(parse_physical_limits(maximums())) == maximums()


def test_accepts_lower_limits_without_inflating_them() -> None:
    limits = dict.fromkeys(maximums(), 1)
    assert asdict(parse_physical_limits(limits)) == limits


@pytest.mark.parametrize("field", list(maximums()))
def test_rejects_above_profile(field: str) -> None:
    limits = maximums()
    limits[field] += 1
    with pytest.raises(UsageError, match=field):
        parse_physical_limits(limits)


@pytest.mark.parametrize("field", list(maximums()))
@pytest.mark.parametrize("invalid", [True, False, 0, -1, 1.0, "1", None])
def test_rejects_invalid_numeric_limits(field: str, invalid: object) -> None:
    limits: dict[str, object] = dict(maximums())
    limits[field] = invalid
    with pytest.raises(UsageError, match=field):
        parse_physical_limits(limits)


@pytest.mark.parametrize("field", list(maximums()))
def test_rejects_missing_limits(field: str) -> None:
    limits = maximums()
    del limits[field]
    with pytest.raises(UsageError, match="exactly"):
        parse_physical_limits(limits)


def test_rejects_unknown_limits_and_inconsistent_duration() -> None:
    with pytest.raises(UsageError, match="exactly"):
        parse_physical_limits({**maximums(), "extra": 1})
    with pytest.raises(UsageError, match="exceeds"):
        parse_physical_limits({**maximums(), "investigation_seconds": 1})


@pytest.mark.parametrize("value", [None, [], "limits", True])
def test_rejects_wrong_shape(value: object) -> None:
    with pytest.raises(UsageError, match="exactly"):
        parse_physical_limits(value)
