"""Offline controls for the shared provider admission primitive."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from hungry_crab.fetch.provider_budget import ProviderAttemptBudget, ProviderBudgetError


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_attempt_limit_is_positive_integer(limit: int) -> None:
    with pytest.raises(ValueError):
        ProviderAttemptBudget(limit, 10)


@pytest.mark.parametrize("duration", [0, -1, True, float("nan"), float("inf")])
def test_duration_is_finite_positive(duration: float) -> None:
    with pytest.raises(ValueError):
        ProviderAttemptBudget(1, duration)


def test_failed_attempt_still_consumes_budget() -> None:
    budget = ProviderAttemptBudget(1, 10, clock=Clock())
    assert budget.reserve(5) == 5
    with pytest.raises(ProviderBudgetError, match="attempt budget exhausted"):
        budget.admit_retry_wait(0)
    with pytest.raises(ProviderBudgetError, match="attempt budget exhausted"):
        budget.reserve(5)
    assert budget.attempts == budget.limit == 1


def test_deadline_caps_timeout_and_refuses_late_admission() -> None:
    clock = Clock()
    budget = ProviderAttemptBudget(3, 10, clock=clock)
    clock.now += 7
    assert budget.reserve(120) == 3
    with pytest.raises(ProviderBudgetError, match="retry delay"):
        budget.admit_retry_wait(3)
    budget.admit_retry_wait(2)
    clock.now += 3
    with pytest.raises(ProviderBudgetError, match="deadline exhausted"):
        budget.reserve(120)
    assert budget.attempts == 1


def test_retry_wait_is_not_a_reservation() -> None:
    budget = ProviderAttemptBudget(2, 10, clock=Clock())
    budget.reserve(1)
    budget.admit_retry_wait(0)
    assert budget.attempts == 1
    budget.reserve(1)
    with pytest.raises(ProviderBudgetError):
        budget.reserve(1)


def test_shared_concurrent_admission_cannot_overshoot() -> None:
    budget = ProviderAttemptBudget(5, 10, clock=Clock())

    def attempt(_: int) -> bool:
        try:
            budget.reserve(1)
        except ProviderBudgetError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=8) as pool:
        admitted = list(pool.map(attempt, range(30)))
    assert sum(admitted) == budget.attempts == 5
