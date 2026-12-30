"""Versioned result checks shared by the dependency-free host commands."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import quote

from .action_operations import BY_ID, V4_BY_ID
from .action_order import LIMITS, Order, digest, encode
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


LEGACY = "hungry-crab.action-result/2"
PAIRED = "hungry-crab.action-result/3"
AGGREGATE = "hungry-crab.action-result/4"
SCHEMA = "hungry-crab.action-result/5"
READABLE = (LEGACY, PAIRED, AGGREGATE, SCHEMA)
_TARGETS = {
    "crab:tests:tests.install-variants": {"install-command", "two-install-pairs"},
    "crab:tests:tests.parallel-pytest": {"pytest-command"},
    "crab:code:code.offset-roundtrip": {"offset-map"},
    "crab:code:code.csv-width": {"csv-read"},
    "crab:code:code.csv-output": {"csv-write"},
    "crab:code:code.display-width": {"text-renderer"},
    "crab:code:code.snippet-boundary": {"markdown-block", "inline-span"},
}


def reference(role: str, link: dict[str, Any]) -> str:
    return role[0] + digest(encode(link))


def _cards(cards: list[dict[str, Any]], *, expand: bool) -> list[dict[str, Any]]:
    """First occurrence defines a role-scoped reference to the complete canonical link."""
    table: dict[str, dict[str, Any]] = {}
    lengths: dict[str, int] = {}
    result = []
    remaining = LIMITS.artifact_unpacked_bytes
    for card in cards:
        copy = card.copy()
        for role in ("sources", "receiving"):
            values: list[Any] = []
            require(isinstance(card[role], list), "link list")
            for item in card[role]:
                if isinstance(item, dict):
                    key = reference(role, item)
                    if key in table:
                        require(not expand and item == table[key], "ambiguous link")
                        values.append(key)
                    else:
                        table[key] = item
                        lengths[key] = len(encode(item))
                        values.append(item)
                else:
                    require(
                        expand
                        and isinstance(item, str)
                        and item in table
                        and item.startswith(role[0]),
                        "unknown link reference",
                    )
                    key = item
                    values.append(table[key])
                remaining -= lengths[key]
                require(remaining >= 0, "link expansion limit")
            copy[role] = values
        result.append(copy)
    require(
        len(encode(result if expand else cards)) <= LIMITS.artifact_unpacked_bytes,
        "card expansion limit",
    )
    return result


def compact_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _cards(cards, expand=False)


def expanded_cards(result: dict[str, Any]) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = result["candidates"]
    require(isinstance(cards, list), "candidate list")
    if result.get("schema") in (PAIRED, AGGREGATE, SCHEMA):
        return _cards(cards, expand=True)
    return cards


def _check_inventory(result: dict[str, Any], cards: list[dict[str, Any]], known: set[str]) -> None:
    probes = result["probes"]
    checks = probes["checks"]
    visible = {c["id"].split(":", 2)[2]: c for c in cards if c["id"] in known}
    keys = {key.split(":", 2)[2] for key in known}
    require(
        isinstance(checks, dict) and set(checks) == (set(visible) if probes["withheld"] else keys),
        "operation inventory",
    )
    remaining: Counter[str] = Counter(probes["outcomes"])
    for key, row in checks.items():
        require(isinstance(row, dict) and set(row) == {"source", "target", "outcome"}, "check")
        for field, role in (("source", "prey"), ("target", "maw")):
            missing = "incomplete" if result["observations"][role]["skipped"] else "unobserved"
            require(row[field] in ("observed", missing), "observation coverage")
        outcome = row["outcome"]
        if row["source"] != "observed":
            valid = outcome == "source-" + row["source"]
        elif row["target"] != "observed":
            valid = (
                outcome in ("same-evidence", "unresolved")
                if key == "code.snippet-boundary"
                else outcome == "target-" + row["target"]
            )
        else:
            valid = (
                outcome in ("paired", "same-evidence")
                or (outcome == "target-ineligible" and key == "tests.parallel-pytest")
                or (
                    outcome == "already-observed"
                    and key in ("tests.parallel-pytest", "tests.install-variants")
                )
            )
        require(valid and remaining[outcome] > 0, "operation outcome")
        remaining[outcome] -= 1
        card = visible.get(key)
        require((card is not None) == (outcome in ("paired", "unresolved")), "operation visibility")
        if card is not None:
            require(bool(card["receiving"]) == (outcome == "paired"), "paired operation")
    require(
        remaining["paired"] + remaining["unresolved"] == probes["withheld"]
        and (probes["withheld"] or not any(remaining.values())),
        "operation totals",
    )


def _hub_counts(card: dict[str, Any]) -> None:
    hubs = card.get("hubs")
    require(
        isinstance(hubs, dict)
        and set(hubs) == {"declared", "selected", "resolved", "usable"}
        and all(type(n) is int for n in hubs.values())
        and 1 <= hubs["declared"] <= 5
        and hubs["selected"] == min(hubs["declared"], 3)
        and 0 <= hubs["usable"] == len(card["sources"]) <= hubs["resolved"] <= hubs["selected"]
        and card["prey_state"] == f"{hubs['declared']} hubs"
        and (hubs["usable"] == hubs["declared"]) == (card["source_status"] == "linked"),
        "hub evidence",
    )


def _diagnostics(order: Order, result: dict[str, Any], cards: list[dict[str, Any]]) -> None:
    probes = result["probes"]
    counts = probes["outcomes"]
    install = probes["install"]
    workers = probes["workers"]
    current = result["schema"] == SCHEMA
    extended = current or result["schema"] == AGGREGATE
    operations = BY_ID if current else V4_BY_ID
    expected = {"outcomes", "install", "workers", "withheld"}
    known = set(_TARGETS)
    if current:
        expected.add("checks")
    if extended:
        expected.add("definitions")
        known.update(operations)
        definitions = probes.get("definitions")
        require(
            isinstance(definitions, dict)
            and set(definitions) == {"prey", "maw"}
            and all(
                value in ("unseen", "unresolved", "ambiguous", "unsupported", "composite")
                for value in definitions.values()
            ),
            "Action definition scope",
        )
    require(
        set(probes) == expected
        and set(install) == {"build", "install", "pairs"}
        and install["build"] in ("build-backend", "build-wrapper", "unseen")
        and install["install"] in ("direct", "indirect", "unseen")
        and install["pairs"] in ("unknown", "two-install-pairs", "four-install-pairs")
        and (install["pairs"] == "unknown" or install["install"] == "direct")
        and set(workers) == {"prey", "maw"}
        and all(
            v in ("direct", "configured", "wrapper", "declaration", "unseen")
            for v in workers.values()
        ),
        "probe observations",
    )
    require(
        set(counts)
        <= {
            "source-incomplete",
            "source-unobserved",
            "target-incomplete",
            "target-unobserved",
            "same-evidence",
            "already-observed",
            "paired",
            "unresolved",
        }
        | ({"target-ineligible"} if current else set())
        and all(type(v) is int and v > 0 for v in counts.values())
        and sum(counts.values()) == len(known)
        and type(probes["withheld"]) is int
        and 0 <= probes["withheld"] <= result["hidden"]
        and counts.get("paired", 0) + counts.get("unresolved", 0)
        == probes["withheld"] + sum(c["id"] in known for c in cards),
        "probe counts",
    )
    for role, pin in (("prey", order.pair.prey), ("maw", order.pair.maw)):
        stats = result["observations"][role]
        require(
            set(stats) == {"scanned", "skipped", "bytes"}
            and all(type(v) is int and v >= 0 for v in stats.values())
            and stats["scanned"] <= 1536
            and stats["bytes"] <= 12 << 20,
            "index counts",
        )
        for row in result["matrices"][role]:
            platforms = row["platforms"]
            steps = row["test_steps"]
            require(
                type(row["job_index"]) is int
                and row["job_index"] > 0
                and type(row["conditional_job"]) is bool
                and isinstance(steps, list)
                and len(steps) <= 32
                and all(type(v) is int and v > 0 for v in steps)
                and steps == sorted(set(steps))
                and all(type(v) is int and v in steps for v in row["conditional_tests"])
                and (
                    (platforms is None and row["platform_count"] is None)
                    or (
                        isinstance(platforms, list)
                        and type(row["platform_count"]) is int
                        and row["platform_count"] == len(platforms) <= 64
                        and all(
                            isinstance(pair, list)
                            and len(pair) == 2
                            and re.fullmatch(
                                r"(ubuntu|windows|macos)(-(latest|[\d.]+)(-arm)?)?", pair[0]
                            )
                            and re.fullmatch(r"(?:pypy-?)?\d{1,2}(?:\.\d{1,2}){0,2}t?", pair[1])
                            for pair in platforms
                        )
                    )
                ),
                "matrix observations",
            )
            for name, signal, limit in (
                ("matrix_links", "matrix-value", 1),
                ("test_links", "run-step", len(steps)),
            ):
                links = row[name]
                _links(pin, links, observed=True)
                require(
                    len(links) <= limit
                    and all(
                        link["path"] == row["path"] and link["signal"] == signal for link in links
                    ),
                    "matrix witness",
                )
    if current:
        _check_inventory(result, cards, known)
    for card in cards:
        key = card["id"]
        if current:
            if key.startswith("crab:architecture:") and key.endswith(".raw"):
                _hub_counts(card)
            else:
                require("hubs" not in card, "unrelated hub counts")
        reason = card["source_reason"]
        require(
            reason in ("complete", "partial", "unavailable", "unobserved", "index-incomplete")
            and (reason == "complete") == (card["source_status"] == "linked")
            and (reason in ("complete", "partial")) == bool(card["sources"]),
            "source reason",
        )
        require(
            card["target_reason"] in ("observed", "unsupported", "index-incomplete", "unobserved")
            and (card["target_reason"] == "observed") == bool(card["receiving"]),
            "target reason",
        )
        signals = {link["signal"] for link in card["receiving"]}
        if extended and key in operations:
            op = operations[key]
            sources = card["sources"]
            targets = card["receiving"]
            require(
                card["prey_state"] in op.sources
                and 0 < len(sources) <= 3
                and card["source_reason"] == "complete"
                and (
                    not card["prey_state"].startswith("action-dist-")
                    or (
                        probes["definitions"]["prey"] == "composite"
                        and all(link["path"] in ("action.yml", "action.yaml") for link in sources)
                    )
                )
                and all(
                    link.get("scope") == "observation" and link.get("signal") == card["prey_state"]
                    for link in sources
                ),
                "operation source",
            )
            require(
                card["target_status"] == "mechanism"
                and 0 < len(targets) <= 3
                and targets[0]["signal"] == card["maw_state"]
                and card["maw_state"] in op.targets
                and (
                    not current
                    or op.key not in {"code.git-range", "code.history-cap"}
                    or (len(targets) >= 2 and targets[1]["signal"] == op.companion)
                )
                and all(
                    link["signal"] == card["maw_state"]
                    or (
                        op.companion
                        and pos == 1
                        and link["signal"] == op.companion
                        and link["path"] == targets[0]["path"]
                        and link["file_sha256"] == targets[0]["file_sha256"]
                    )
                    for pos, link in enumerate(targets)
                ),
                "operation target",
            )
        elif key in _TARGETS:
            require(
                signals <= _TARGETS[key]
                and ("inline-span" not in signals or signals == {"inline-span"})
                and (card["target_status"] == "mechanism") == bool(signals - {"inline-span"}),
                "probe target",
            )
        else:
            require(card["target_status"] != "mechanism", "unknown mechanism")


def validate_projection(order: Order, result: dict[str, Any]) -> None:
    cards = expanded_cards(result)
    if result.get("schema") in (PAIRED, AGGREGATE, SCHEMA):
        _diagnostics(order, result, cards)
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
