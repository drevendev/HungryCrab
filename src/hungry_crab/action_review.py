"""Verify a private complete decision inventory against a trusted runner receipt."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from .action_contract import require, validate_projection
from .action_order import LIMITS, digest, encode, parse_order
from .errors import CrabError


def reconcile(
    review: dict[str, Any], decisions: dict[str, Any], fingerprint: str, sha256: str
) -> dict[str, Any]:
    result = review["result"]
    order = parse_order(encode(result["order"]))
    receipt = review["receipt"]
    require(
        result["schema"] == "hungry-crab.action-result/2"
        and result["status"] == "complete"
        and result["attempt"] == 1
        and result["rights"]["transfer"] == "hold"
        and result["usage"]["model_calls"] == 0
        and digest(encode(result)) == sha256 == receipt["sha256"] == decisions["sha256"]
        and order.fingerprint == fingerprint == receipt["order_hash"] == decisions["order_hash"],
        "review or decision binding",
    )
    validate_projection(order, result)
    cards = result["candidates"]
    rows = decisions["decisions"]
    require(isinstance(rows, list) and len(rows) == len(cards), "missing or extra decisions")
    counts: Counter[str] = Counter()
    for card, row in zip(cards, rows, strict=True):
        require(row["id"] == card["id"], "missing, repeated, foreign or reordered ID")
        choice = row["decision"]
        require(choice in ("keep", "reject", "duplicate", "hold"), "unknown decision")
        fields = ["reason"]
        if choice == "keep":
            require(card["source_status"] == "linked", "unsubstantiated keep")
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
    parser.add_argument("--decisions", type=Path, required=True)
    parser.add_argument("--fingerprint", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    try:
        summary = reconcile(
            _read(args.review), _read(args.decisions), args.fingerprint, args.sha256
        )
        print(encode(summary).decode("ascii"))
    except CrabError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        raise SystemExit(f"Review held ({type(error).__name__})") from None


if __name__ == "__main__":
    main()
