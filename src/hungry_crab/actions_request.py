"""Pure request identity checks for the proposed Actions fixed-pair profile.

These checks admit syntax only. The trusted worker must separately establish
repository visibility, authorization, and the actual acquired commit identities.
No acquisition, provider call, filesystem access, or dispatch occurs here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import UsageError

_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")
_SHA = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class PinnedRepository:
    repository: str
    commit_sha: str


@dataclass(frozen=True)
class PinnedPair:
    prey: PinnedRepository
    maw: PinnedRepository


def _repository(value: object, role: str) -> PinnedRepository:
    if not isinstance(value, dict) or set(value) != {"repository", "commit_sha"}:
        raise UsageError(f"{role} requires exactly repository and commit_sha")
    repository = value["repository"]
    commit_sha = value["commit_sha"]
    if not isinstance(repository, str):
        raise UsageError(f"{role}.repository must be a GitHub owner/repo slug")
    owner, separator, name = repository.partition("/")
    if (
        not separator
        or not _OWNER.fullmatch(owner)
        or not _REPO.fullmatch(name)
        or name in {".", ".."}
        or name.lower().endswith(".git")
    ):
        raise UsageError(f"{role}.repository must be a GitHub owner/repo slug")
    if (
        not isinstance(commit_sha, str)
        or not _SHA.fullmatch(commit_sha)
        or commit_sha == "0" * 40
    ):
        raise UsageError(f"{role}.commit_sha must be a full nonzero lowercase Git SHA")
    return PinnedRepository(repository, commit_sha)


def parse_pinned_pair(value: object) -> PinnedPair:
    """Reject local paths, mutable refs, ambiguous forms, and additional fields.

    The returned pair is not a receipt of remote availability or acquisition.
    It must not be passed through a local-path-first acquisition selector.
    """
    if not isinstance(value, dict) or set(value) != {"prey", "maw"}:
        raise UsageError("pair requires exactly prey and maw")
    return PinnedPair(_repository(value["prey"], "prey"), _repository(value["maw"], "maw"))
