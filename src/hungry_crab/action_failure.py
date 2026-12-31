"""Public, bounded failure vocabulary for the fixed-pair worker."""

from __future__ import annotations

import errno
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum

from .errors import CrabError, ExternalCommandError, SnapshotLimitError, ToolMissingError
from .fetch.acquisition import AcquisitionLimitError
from .fetch.bounded import ResponseTooLargeError
from .fetch.provider_budget import ProviderBudgetError
from .fetch.strict_tree import UnsupportedModeError, UnsupportedPathError


class Stage(StrEnum):
    ORDER = "order"
    METADATA = "metadata"
    ACQUISITION = "acquisition"
    SNAPSHOT = "snapshot"
    CONTROLS = "controls"
    DIGEST = "digest"
    COMPARISON = "comparison"
    PROJECTION = "projection"
    BOUNDS = "bounds"
    TRANSPORT = "transport"


class Side(StrEnum):
    PAIR = "pair"
    PREY = "prey"
    MAW = "maw"


def _reason(exc: Exception) -> str:
    # GitRunner wraps the bounded reader. Inspect the type, never command text or stderr.
    if isinstance(exc, ExternalCommandError):
        if isinstance(exc.__cause__, ResponseTooLargeError):
            return "capture-limit"
        if isinstance(exc.__cause__, subprocess.TimeoutExpired):
            return "timeout"
        return "command-failed"
    if isinstance(exc, UnsupportedModeError):
        return "unsupported-mode"
    if isinstance(exc, UnsupportedPathError):
        return "unsupported-path"
    if isinstance(exc, SnapshotLimitError):
        return "snapshot-limit"
    if isinstance(exc, ProviderBudgetError):
        return "provider-limit"
    if isinstance(exc, AcquisitionLimitError):
        return "acquisition-limit"
    if isinstance(exc, ToolMissingError):
        return "missing-tool"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, OSError):
        return "disk-limit" if exc.errno in (errno.ENOSPC, errno.EDQUOT) else "io"
    if isinstance(exc, CrabError):
        return "refused"
    return "internal"


class ProducerError(CrabError):
    """Only allowlisted public values may be interpolated in the Actions log."""

    def __init__(self, stage: Stage, side: Side, cause: Exception) -> None:
        super().__init__(f"stage={Stage(stage)} side={Side(side)} reason={_reason(cause)}")


@contextmanager
def phase(stage: Stage, side: Side = Side.PAIR) -> Iterator[None]:
    """Retain the innermost known boundary when scopes unwind."""
    try:
        yield
    except ProducerError:
        raise
    except Exception as exc:
        raise ProducerError(stage, side, exc) from exc
