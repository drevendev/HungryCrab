"""Project the private strict meal into a bounded, review-only result."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from .action_order import digest
from .compare import CompareResult
from .compare.render import gap_doc
from .errors import CrabError
from .fetch.strict_committed_snapshot import CommittedSnapshot
from .mdutil import MdDoc
from .nutrients import Candidate
from .safety import safe_name
from .typeutil import as_dict, as_list

# These narrow anchors aid navigation. A file-level observation does not
# establish a particular line's behavior or grant permission to copy it.
_ANCHORS = {
    "ci.cache": rb"^\s*(?:-\s*)?uses:\s*actions/cache@",
    "ci.matrix": rb"^\s*matrix\s*:",
    "ci.timeouts": rb"^\s*timeout-minutes\s*:",
    "ci.permissions": rb"^\s*permissions\s*:",
    "ci.concurrency": rb"^\s*concurrency\s*:",
}


def source_link(
    snapshot: CommittedSnapshot, url: str, path: str, key: str
) -> dict[str, Any] | None:
    if path.lower() == ".crab.yml" or path.lower().startswith(".crab/"):
        return None
    content = snapshot.snapshot.read_control_file(path, max_bytes=8 << 20)
    if not content or b"\0" in content:
        return None
    lines = content.rstrip(b"\n").split(b"\n")
    first = 1
    last = len(lines)
    scope = "file"
    pattern = _ANCHORS.get(key)
    if pattern:
        for i, line in enumerate(lines, 1):
            if not line.lstrip().startswith(b"#") and re.search(pattern, line, re.I):
                first = last = i
                scope = "navigation-only"
                break
    return {
        "path": path,
        "url": f"{url}/blob/{snapshot.commit_oid}/{quote(path)}#L{first}-L{last}",
        "scope": scope,
        "first": first,
        "last": last,
        "file_sha256": digest(content),
    }


def _card(
    candidate: Candidate,
    snapshot: CommittedSnapshot,
    url: str,
    targets: set[str],
    hygiene: dict[str, list[str]],
) -> dict[str, Any]:
    # These presence rules have no Evidence objects in ordinary Compare.
    # Recover only the miner's actual file within its admitted selection.
    paths = [item.path for item in candidate.evidence] or hygiene.get(candidate.key, [])
    links = []
    for path in paths:
        witness = source_link(snapshot, url, path, candidate.key)
        if witness:
            links.append(witness)
    return {
        "id": candidate.id,
        "title": candidate.title,
        "what": candidate.what,
        "prey_state": candidate.prey_state,
        "maw_state": candidate.maw_state,
        "receiving_paths": [path for path in paths if path in targets],
        "score": candidate.score,
        "effort": candidate.effort,
        "risk": candidate.risk,
        "origin": candidate.origin,
        "mode": candidate.license_mode,
        "material": candidate.material,
        "sources": links,
        "source_status": "linked" if links and len(links) == len(paths) else "hold",
        "transfer": "hold",
    }


def evidence(
    result: CompareResult, prey: CommittedSnapshot, maw: CommittedSnapshot
) -> dict[str, Any]:
    url = result.prey.url
    if not url or result.prey.sha != prey.commit_oid or result.maw.sha != maw.commit_oid:
        raise CrabError("unbound source evidence")
    targets = set(result.maw.inventory["evidence_files"])
    paths = set(result.prey.inventory["evidence_files"])
    readme = as_dict(result.prey.docs.get("readme")).get("path")
    hygiene = {
        "hygiene.readme": [readme] if isinstance(readme, str) and readme in paths else [],
        "hygiene.gitignore": [p for p in paths if p.lower() == ".gitignore"],
        "hygiene.license": [
            p
            for p in as_list(result.prey.license.get("license_files"))
            if isinstance(p, str) and p in paths
        ],
    }
    cards = [_card(c, prey, url, targets, hygiene) for c in result.candidates]
    menu = MdDoc("Action Crabbing menu", source="Untrusted evidence for review only.")
    menu.section("Summary").line(f"{len(cards)} visible, {len(result.hidden)} hidden.")
    for card in cards:
        section = menu.section(safe_name(card["title"]))
        section.line(f"{safe_name(card['id'])} · {card['mode']} · transfer held")
        section.line(safe_name(card["what"]))
        for link in card["sources"]:
            section.line(f"- {link['scope']}: {link['url']}")
        if card["source_status"] == "hold":
            section.line("Missing source evidence. Hold this lead.")
    gap = gap_doc(result.prey, result.maw, result.candidates, result.facts, result.verdict)
    controls = {
        file.path: file.oid
        for file in maw.snapshot.inventory.files
        if file.path in {".crab.yml", ".crab/ledger.json"}
    }
    notices = [
        source_link(prey, url, file.path, "")
        for file in prey.snapshot.inventory.files
        if re.fullmatch(r"(LICENSE|LICENCE|COPYING|NOTICE)(\.[a-z]+)?", file.path, re.I)
    ]
    return {
        "capabilities": {
            "review": True,
            "transfer": False,
            "publication": False,
            "continuations": 0,
        },
        "omitted": ["history", "issues", "wiki", "pending work", "source text", "transfer grants"],
        "controls": controls,
        "coverage": {
            role: side.manifest["admission_coverage"]
            for role, side in (("prey", result.prey), ("maw", result.maw))
        },
        "rights": {
            "prey": result.prey.spdx,
            "maw": result.menu["maw"]["license"],
            "review_required": result.verdict["human_review"],
            "notices": [link for link in notices if link],
            "transfer": "hold",
        },
        "hidden": len(result.hidden),
        "candidates": cards,
        "pages": {
            name: [page.text for page in doc.render_pages(3500, f"{name}.md")]
            for name, doc in (("gap", gap), ("menu", menu))
        },
    }
