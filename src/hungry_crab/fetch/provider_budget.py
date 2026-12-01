"""Shared admission accounting for bounded provider adapter attempts.

This primitive is not a transport: adapters must reserve immediately before each
outbound attempt, handle redirects explicitly, and enforce the returned timeout.
"""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable

from ..errors import CrabError
from .bounded import validate_timeout


class ProviderBudgetError(CrabError):
    """Provider admission refused before another attempt or retry wait."""


class ProviderAttemptBudget:
    """One mutable counter and monotonic deadline shared by an investigation."""

    def __init__(
        self,
        max_attempts: int,
        duration: float,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
            raise ValueError("provider attempt limit must be a positive integer")
        if max_attempts <= 0:
            raise ValueError("provider attempt limit must be a positive integer")
        validate_timeout(duration)
        self._clock = clock
        self._deadline = clock() + duration
        if not math.isfinite(self._deadline):
            raise ValueError("provider deadline must be finite")
        self._limit = max_attempts
        self._attempts = 0
        self._lock = threading.Lock()

    @property
    def attempts(self) -> int:
        with self._lock:
            return self._attempts

    @property
    def limit(self) -> int:
        return self._limit

    def _remaining(self) -> float:
        if self._attempts >= self._limit:
            raise ProviderBudgetError("provider attempt budget exhausted")
        remaining = self._deadline - self._clock()
        if not math.isfinite(remaining) or remaining <= 0:
            raise ProviderBudgetError("provider deadline exhausted")
        return remaining

    def check_completion(self) -> None:
        """Reject late evidence without charging or requiring another attempt."""
        with self._lock:
            remaining = self._deadline - self._clock()
            if not math.isfinite(remaining) or remaining <= 0:
                raise ProviderBudgetError("provider deadline exhausted")

    def reserve(self, timeout: float) -> float:
        """Charge once, before I/O, even if the attempt subsequently fails."""
        validate_timeout(timeout)
        with self._lock:
            remaining = self._remaining()
            self._attempts += 1
            return min(timeout, remaining)

    def admit_retry_wait(self, delay: float) -> None:
        """Refuse useless waits; never shorten a server-requested retry delay.

        This does not reserve an attempt. The adapter must reserve again after
        sleeping, since time or another client may have exhausted the budget.
        """
        if isinstance(delay, bool) or not math.isfinite(delay) or delay < 0:
            raise ValueError("provider retry delay must be finite and nonnegative")
        with self._lock:
            if delay >= self._remaining():
                raise ProviderBudgetError("provider retry delay exceeds remaining deadline")
