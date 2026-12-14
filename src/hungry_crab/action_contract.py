"""Version two result checks shared by the dependency-free host commands."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from .action_order import Order
from .actions_request import PinnedRepository
from .errors import CrabError

_CATEGORIES = {
    "security",
    "ci",
    "tests",
    "tooling",
    "ai-config",
    "hygiene",
    "docs",
    "deps",
    "history-lesson",
    "issue-lesson",
    "architecture",
    "code",
    "unknown",
}


def require(condition: object, reason: str) -> None:
    if not condition:
        raise CrabError(f"Action Crabbing held: {reason}")


def _links(pin: PinnedRepository, links: list[dict[str, Any]], *, observed: bool = False) -> None:
    prefix = f"https://github.com/{pin.repository}/blob/{pin.commit_sha}/"
    require(isinstance(links, list), "link list")
    for link in links:
        start, end = link["first"], link["last"]
        path = link["path"]
        scope = link["scope"]
        require(
            type(start) is int
            and type(end) is int
            and 1 <= start <= end
            and re.fullmatch(r"[a-zA-Z0-9._ /-]+", path)
            and not set(path.lower().split("/")) & {"", ".", "..", ".git", ".crab"}
            and path.lower() != ".crab.yml"
            and re.fullmatch("[0-9a-f]{64}", link["file_sha256"])
            and scope in ("file", "navigation-only", "observation")
            and (not observed or scope == "observation")
            and (
                scope != "observation"
                or (start == end and re.fullmatch(r"[a-z0-9._-]{1,64}", link["signal"]))
            )
            and link["url"] == f"{prefix}{quote(path)}#L{start}-L{end}",
            "source link mismatch",
        )


def validate_projection(order: Order, result: dict[str, Any]) -> None:
    cards = result["candidates"]
    require(isinstance(cards, list), "candidate list")
    seen = set()
    ranks = []
    _links(order.pair.prey, result["rights"]["notices"])
    for card in cards:
        key = card["id"]
        require(isinstance(key, str) and key.startswith("crab:") and key not in seen, "identity")
        seen.add(key)
        require(type(card["rank"]) is int, "rank")
        ranks.append(card["rank"])
        require(card["transfer"] == "hold", "unsupported transfer")
        require(
            card["source_status"] == "hold"
            or (card["source_status"] == "linked" and card["sources"]),
            "missing evidence",
        )
        _links(order.pair.prey, card["sources"])
        _links(order.pair.maw, card["receiving"], observed=True)
        require(
            card["receiving_paths"] == [x["path"] for x in card["receiving"]]
            and card["target_status"] in ("mechanism", "context", "unresolved")
            and (card["target_status"] == "unresolved") == (not card["receiving"]),
            "target",
        )
    require(sorted(ranks) == list(range(1, len(cards) + 1)), "rank inventory")
    shared = result["shared_checks"]
    require(isinstance(shared, list), "shared checks")
    for item in shared:
        for role, pin in (("sources", order.pair.prey), ("receiving", order.pair.maw)):
            links = item[role]
            _links(pin, links, observed=True)
            require(
                links and all(link["signal"] == item["signal"] for link in links), "shared signal"
            )
    hidden = 0
    groups = set()
    require(isinstance(result["suppressed"], list), "suppression list")
    for row in result["suppressed"]:
        group = (row["category"], row["reason"])
        require(
            set(row) == {"category", "reason", "redacted", "count"}
            and row["category"] in _CATEGORIES
            and row["redacted"] is True
            and row["reason"] in ("ledger", "hunger", "scope", "unknown")
            and type(row["count"]) is int
            and row["count"] > 0
            and group not in groups,
            "suppression",
        )
        groups.add(group)
        hidden += row["count"]
    state = (
        "visible"
        if cards
        else "suppressed"
        if hidden
        else "shared-only"
        if shared
        else "no-candidates"
    )
    require(
        type(result["hidden"]) is int
        and type(result["before_filter"]) is int
        and hidden == result["hidden"]
        and result["before_filter"] == hidden + len(cards)
        and result["state"] == state,
        "inventory mismatch",
    )
