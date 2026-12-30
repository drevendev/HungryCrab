"""Verify a private complete decision inventory against a trusted runner receipt."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from .action_contract import READABLE, SCHEMA, expanded_cards, require, validate_projection
from .action_operations import BY_KEY
from .action_order import LIMITS, digest, encode, parse_order
from .errors import CrabError


def verified_cards(review: dict[str, Any], fingerprint: str, sha256: str) -> list[dict[str, Any]]:
    result = review["result"]
    order = parse_order(encode(result["order"]))
    receipt = review["receipt"]
    require(
        result["schema"] in READABLE
        and result["status"] == "complete"
        and result["attempt"] == 1
        and result["rights"]["transfer"] == "hold"
        and result["usage"]["model_calls"] == 0
        and digest(encode(result)) == sha256 == receipt["sha256"]
        and order.fingerprint == fingerprint == receipt["order_hash"],
        "review or decision binding",
    )
    validate_projection(order, result)
    return expanded_cards(result)


def reconcile(
    review: dict[str, Any], decisions: dict[str, Any], fingerprint: str, sha256: str
) -> dict[str, Any]:
    result = review["result"]
    require(
        fingerprint == decisions["order_hash"] and sha256 == decisions["sha256"], "decision binding"
    )
    cards = verified_cards(review, fingerprint, sha256)
    rows = decisions["decisions"]
    require(isinstance(rows, list) and len(rows) == len(cards), "missing or extra decisions")
    counts: Counter[str] = Counter()
    for card, row in zip(cards, rows, strict=True):
        require(row["id"] == card["id"], "missing, repeated, foreign or reordered ID")
        choice = row["decision"]
        require(choice in ("keep", "reject", "duplicate", "hold"), "unknown decision")
        if row.get("exact_target") is not None:
            require(
                row["exact_target"] in {link["url"] for link in card["receiving"]},
                "foreign location",
            )
        fields = ["reason"]
        if choice == "keep":
            require(card["source_status"] == "linked", "unsubstantiated keep")
            require(row.get("kind", "unknown") in ("prior", "new", "unknown"), "novelty")
            if result["schema"] == SCHEMA:
                require(row.get("relevance") in ("direct", "adjacent", "structural"), "relevance")
                require(
                    row.get("location") == ("delivered" if row.get("exact_target") else "manual"),
                    "location origin",
                )
            fields.extend(("target", "check"))
        for key in fields:
            require(isinstance(row.get(key), str) and row[key].strip(), f"missing {key}")
        counts[choice] += 1
    return {
        "run": result["run"],
        "visible": len(cards),
        "reviewed": len(rows),
        "unread": 0,
        "hidden": result["hidden"],
        "decisions": dict(counts),
        "transfer": "hold",
    }


def series(entries: list[tuple[dict[str, Any], dict[str, Any], str, str]]) -> dict[str, Any]:
    """Group only complete reviews, preserving the original per-run order and judgments."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    runs = []
    seen: set[str | int] = set()
    for review, decisions, fingerprint, sha256 in entries:
        summary = reconcile(review, decisions, fingerprint, sha256)
        require(fingerprint not in seen and summary["run"] not in seen, "repeated run")
        seen.update((fingerprint, summary["run"]))
        runs.append(summary)
        result = review["result"]
        maw = parse_order(encode(result["order"])).pair.maw
        for position, (card, row) in enumerate(
            zip(result["candidates"], decisions["decisions"], strict=True), 1
        ):
            groups.setdefault((maw.repository, card["id"]), []).append(
                {
                    "commit": maw.commit_sha,
                    "run": summary["run"],
                    "position": position,
                    "rank": card["rank"],
                    "decision": row["decision"],
                    "kind": row.get("kind") if row["decision"] == "keep" else None,
                    "exact_target": row.get("exact_target"),
                    "relevance": row.get("relevance"),
                    "location": row.get("location"),
                }
            )
    return {
        "runs": runs,
        "groups": [
            {"maw": repo, "id": key, "votes": votes} for (repo, key), votes in groups.items()
        ],
    }


def operation_matrix(result: dict[str, Any]) -> dict[str, Any]:
    """Render a verified review without inferring which keys policy suppressed."""
    probes = result.get("probes", {})
    checks = probes.get("checks", {})
    return {
        "schema": result["schema"],
        "coverage": "aggregate-only"
        if "checks" not in probes
        else "visible-only"
        if probes["withheld"]
        else "all",
        "outcomes": probes.get("outcomes", {}),
        "withheld": probes.get("withheld"),
        "checks": {
            key: {**row, "check": BY_KEY[key].check if key in BY_KEY else None}
            for key, row in checks.items()
        },
    }


def _unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    data = dict(items)
    require(len(data) == len(items), "duplicate JSON field")
    return data


def _read(path: Path) -> dict[str, Any]:
    limit = LIMITS.artifact_unpacked_bytes + 65536
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "oversized review file")
    doc = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(doc, dict):
        raise CrabError("expected review object")
    return doc


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--decisions", type=Path)
    mode.add_argument("--view", action="store_true", help="expand verified links without voting")
    mode.add_argument("--matrix", action="store_true", help="show verified operation outcomes")
    parser.add_argument(
        "--also", nargs=4, action="append", metavar=("REVIEW", "DECISIONS", "HASH", "SHA256")
    )
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        review = _read(args.review)
        if args.view or args.matrix:
            require(not args.also, "view one review at a time")
            cards = verified_cards(review, args.fingerprint, args.sha256)
            print(
                encode(operation_matrix(review["result"]) if args.matrix else cards).decode("ascii")
            )
            return
        entry = review, _read(args.decisions), args.fingerprint, args.sha256
        if args.also:
            entries = [entry] + [(_read(Path(r)), _read(Path(d)), h, s) for r, d, h, s in args.also]
            summary = series(entries)
        else:
            summary = reconcile(*entry)
        print(encode(summary).decode("ascii"))
    except CrabError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        raise SystemExit(f"Review held ({type(error).__name__})") from None


if __name__ == "__main__":
    main()
