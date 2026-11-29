"""Pure resource-limit admission for the initial fixed-pair Actions profile.

These are the proposed physical ceilings in design 09, not measured resource
usage or a dispatch permit. Provider request and continuation-count policy must
be sealed separately before a worker can accept a complete order.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import UsageError

_MIB = 1024 * 1024
_MAXIMUMS = {
    "download_bytes": 300 * _MIB,
    "acquisition_disk_bytes": 1024 * _MIB,
    "job_seconds": 20 * 60,
    "investigation_seconds": 45 * 60,
    "artifact_archive_bytes": 32 * _MIB,
    "artifact_unpacked_bytes": 128 * _MIB,
    "artifact_members": 4096,
    "source_window_lines": 60,
    "source_window_bytes": 8 * 1024,
}


@dataclass(frozen=True)
class PhysicalLimits:
    download_bytes: int
    acquisition_disk_bytes: int
    job_seconds: int
    investigation_seconds: int
    artifact_archive_bytes: int
    artifact_unpacked_bytes: int
    artifact_members: int
    source_window_lines: int
    source_window_bytes: int


def parse_physical_limits(value: object) -> PhysicalLimits:
    """Require explicit positive integer limits within the initial profile.

    Missing limits are not filled in, and excess limits are never clamped.
    This validates declarations only; enforcement and metering belong to the
    trusted execution adapter.
    """
    if not isinstance(value, dict) or set(value) != set(_MAXIMUMS):
        raise UsageError("physical limits require exactly the supported fields")
    validated: dict[str, int] = {}
    for key, maximum in _MAXIMUMS.items():
        raw = value[key]
        if type(raw) is not int or not 1 <= raw <= maximum:
            raise UsageError(f"physical limits: {key} must be an integer from 1 to {maximum}")
        validated[key] = raw
    if validated["job_seconds"] > validated["investigation_seconds"]:
        raise UsageError("physical limits: job_seconds exceeds investigation_seconds")
    return PhysicalLimits(**validated)
