"""Model-free fixed-pair admission controls (no Git or network access)."""

import pytest

from hungry_crab.actions_request import PinnedPair, PinnedRepository, parse_pinned_pair
from hungry_crab.errors import UsageError

PREY_SHA = "a" * 40
MAW_SHA = "b" * 40


def pair() -> dict[str, dict[str, str]]:
    return {
        "prey": {"repository": "Example-Org/prey.repo", "commit_sha": PREY_SHA},
        "maw": {"repository": "Example-Org/maw_repo", "commit_sha": MAW_SHA},
    }


def test_accepts_exact_pinned_pair() -> None:
    assert parse_pinned_pair(pair()) == PinnedPair(
        PinnedRepository("Example-Org/prey.repo", PREY_SHA),
        PinnedRepository("Example-Org/maw_repo", MAW_SHA),
    )


@pytest.mark.parametrize("role", ["prey", "maw"])
@pytest.mark.parametrize(
    "repository",
    [
        "../prey",
        "/tmp/prey",
        "C:/prey",
        "owner/repo/extra",
        "owner/..",
        "owner/.",
        "owner/repo.git",
        "owner/repo@main",
        "https://github.com/owner/repo",
        "git@github.com:owner/repo",
        "owner/repo?ref=main",
        "owner/repo\n",
        "owner/%2e%2e",
        "owner\\repo",
        "owner/repo;command",
        "",
        None,
    ],
)
def test_rejects_non_slug(role: str, repository: object) -> None:
    request = pair()
    request[role]["repository"] = repository  # type: ignore[assignment]
    with pytest.raises(UsageError, match="repository"):
        parse_pinned_pair(request)


@pytest.mark.parametrize("role", ["prey", "maw"])
@pytest.mark.parametrize(
    "sha",
    ["main", "refs/heads/main", "a" * 7, "a" * 41, "A" * 40, "0" * 40, True, 1, None],
)
def test_rejects_unpinned_sha(role: str, sha: object) -> None:
    request = pair()
    request[role]["commit_sha"] = sha  # type: ignore[assignment]
    with pytest.raises(UsageError, match="commit_sha"):
        parse_pinned_pair(request)


def test_rejects_missing_or_extra_fields() -> None:
    request = pair()
    del request["prey"]["commit_sha"]
    with pytest.raises(UsageError, match="requires exactly"):
        parse_pinned_pair(request)
    request = pair()
    request["maw"]["command"] = "arbitrary"
    with pytest.raises(UsageError, match="requires exactly"):
        parse_pinned_pair(request)
    with pytest.raises(UsageError, match="requires exactly"):
        parse_pinned_pair({**pair(), "extra": True})


@pytest.mark.parametrize("value", [None, [], True, "owner/repo", {"prey": {}, "maw": []}])
def test_rejects_non_pair_shape(value: object) -> None:
    with pytest.raises(UsageError):
        parse_pinned_pair(value)
