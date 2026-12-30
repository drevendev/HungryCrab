"""Project the private strict meal into a bounded, review-only result."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any
from urllib.parse import quote

from .action_contract import reference
from .action_index import PairIndex, auxiliary_path, matrices
from .action_order import digest
from .compare import CompareResult
from .compare.render import gap_doc
from .errors import CrabError
from .fetch.strict_committed_snapshot import CommittedSnapshot
from .mdutil import MdDoc
from .nutrients import CATEGORIES, Candidate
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
    if (
        path.lower() == ".crab.yml"
        or path.lower().startswith(".crab/")
        or not re.fullmatch(r"[a-zA-Z0-9._ /-]+", path)
    ):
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


def suppressions(hidden: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: Counter[tuple[str, str]] = Counter()
    for row in hidden:
        category = str(row["id"]).partition(":")[2].partition(":")[0]
        reason = str(row["reason"])
        code = (
            "ledger"
            if reason == "ledger decision"
            else "hunger"
            if reason.startswith("hunger:")
            else "scope"
            if reason.startswith("owner dependency scope exclusion")
            else "unknown"
        )
        counts[category if category in CATEGORIES else "unknown", code] += 1
    return [
        {"category": cat, "reason": code, "count": count, "redacted": True}
        for (cat, code), count in sorted(counts.items())
    ]


_FILES = {
    "tooling.pre-commit": r"\.pre-commit-config\.ya?ml",
    "tooling.dependabot": r"\.github/dependabot\.ya?ml",
    "tooling.python-version-file": r"\.python-version",
    "tooling.task-runner": r"(?:Makefile|Justfile|Taskfile\.yml|tox\.ini|noxfile\.py)",
    "hygiene.funding": r"\.github/FUNDING\.ya?ml",
    "tests.fuzz": r"(?:.*/)?(?:fuzz|fuzzing|fuzzers)/[^/]+\.\w+",
    "tests.bench": r"(?:.*/)?(?:(?:benchmarks?|bench)/[^/]+|[^/]+\.bench)\.\w+",
    "docs.site": r"(?:(?:doc|docs)(?:/source)?/conf\.py|mkdocs\.ya?ml|\.readthedocs\.ya?ml)",
}


def _witnesses(result: CompareResult, paths: set[str]) -> dict[str, list[str]]:
    docs = result.prey.docs
    files = {
        key: sorted(p for p in paths if re.fullmatch(pattern, p, re.I))[:3]
        for key, pattern in _FILES.items()
    }
    for name, key in (
        ("changelog", "changelog"),
        ("contributing", "contributing"),
        ("security", "security-md"),
        ("code_of_conduct", "code-of-conduct"),
    ):
        path = as_dict(docs.get("community")).get(name)
        if path in paths:
            files["hygiene." + key] = [path]
    log = as_dict(docs.get("changelog")).get("path")
    if log and "hygiene.changelog" not in files:
        files["hygiene.changelog"] = sorted(
            p for p in paths if p == log or p.startswith(str(log) + "/")
        )[:3]
    files["hygiene.issue-templates"] = [
        p for p in as_list(docs.get("issue_templates")) if p in paths
    ][:3]
    files["tooling.lockfile"] = [p for p in as_list(result.prey.trait("lockfiles")) if p in paths][
        :3
    ]
    return files


_CHECKS = {
    "tests.coverage-threshold": (
        "tests.coverage",
        "Check which minimum is active for this coverage invocation and test a below-limit run.",
    ),
    "ci.windows-runner": (
        "test-command",
        "Run this suite on Windows and compare the same fixtures, paths and output bytes.",
    ),
    "ci.cache": (
        "test-command",
        "Compare cold and warm runs with identical dependency inputs and test counts.",
    ),
    "ci.runs-lint": (
        "test-command",
        "Check that a deliberate lint violation fails in this workflow before tests.",
    ),
    "ci.matrix": ("runner", "Compare the supported interpreter and OS combinations with this job."),
    "ci.schedule": ("test-command", "Check whether this suite detects drift without a new commit."),
    "tests.coverage": (
        "test-command",
        "Verify this test invocation records an uncovered branch with an explicit baseline.",
    ),
    "tests.fuzz": (
        "test-command",
        "Decide whether a generated boundary case adds coverage to this suite.",
    ),
    "tests.bench": (
        "test-command",
        "Identify a repeatable workload and compare variance before setting a performance gate.",
    ),
    "security.codeql": (
        "checkout",
        "Check the languages, workflow paths and alert settings for this checkout.",
    ),
    "tooling.dependabot": (
        "checkout",
        "Inventory pinned Actions in this workflow before enabling automated updates.",
    ),
    "tooling.lockfile": (
        "dependency-group",
        "Compare two clean resolutions of this dependency set.",
    ),
    "tooling.pre-commit": (
        "test-command",
        "Check an offline hook and CI against the same failing fixture.",
    ),
    "tooling.type_checker.mypy": (
        "test-command",
        "Confirm a deliberate annotation mismatch fails the check for the tested package.",
    ),
}


def _card(
    candidate: Candidate,
    snapshot: CommittedSnapshot,
    url: str,
    hygiene: dict[str, list[str]],
    index: PairIndex,
    admitted: set[str],
) -> dict[str, Any]:
    key = candidate.key
    probe = index.probes.get(key)
    paths = [item.path for item in candidate.evidence] or hygiene.get(key, [])
    hubs: dict[str, int] | None = None
    if candidate.category == "architecture" and key.endswith(".raw"):
        declared = hygiene["architecture.hubs"]
        paths = sorted(declared, key=lambda p: (p not in admitted, auxiliary_path(p)))[:3]
        hubs = {
            "declared": len(declared),
            "selected": len(paths),
            "resolved": sum(p in admitted for p in paths),
            "usable": 0,
        }
    if key.startswith("deps.") and key.endswith(".others"):
        paths = as_list(candidate.trace.get("group_manifests"))
    links = index.source.pick(candidate.prey_state if probe else key)
    if not links and key == "tooling.formatter.ruff-format":
        links = index.source.pick("ruff-configuration")
    if links and not candidate.evidence:
        paths = []
    if probe and probe.support:
        links += index.source.pick(probe.support)[:1]
    unresolved = bool(candidate.trace.get("group_partial"))
    for path in paths:
        if any(link["path"] == path for link in links):
            continue
        witness = source_link(snapshot, url, path, candidate.key) if path in admitted else None
        if witness and key == "tests.coverage-threshold":
            minimum = as_dict(candidate.trace.get("minimum_observation"))
            number = minimum.get("line")
            if (
                minimum.get("path") != path
                or type(number) is not int
                or not 1 <= number <= witness["last"]
                or index.source.checksums.get(path) != witness["file_sha256"]
            ):
                unresolved = True
                continue
            witness.update(
                first=number,
                last=number,
                scope="observation",
                signal=minimum["signal"],
                url=f"{witness['url'].partition('#')[0]}#L{number}-L{number}",
            )
        if witness:
            links.append(witness)
        else:
            unresolved = True
    if hubs is not None:
        hubs["usable"] = len(links)
        unresolved = hubs["usable"] < hubs["declared"]
    signal, check = _CHECKS.get(key, ("", ""))
    if probe:
        signal, check = probe.target, probe.check
    elif key.startswith(("tooling.formatter.", "tooling.linter.")):
        signal, check = (
            "test-command",
            "Verify the proposed check on the tested files and compare with existing style checks.",
        )
    if probe:
        receiving = index.receiving(probe)
    elif key == "ci.windows-runner":
        receiving = index.target.pick("csv-output-check", "full-suite", signal)
    elif key.startswith("tooling.formatter."):
        receiving = index.target.pick(
            "tooling.formatter.ruff-format", "tooling.formatter.black", "tooling.formatter.isort"
        )
    elif key.startswith("tooling.linter."):
        receiving = index.target.pick("ci.runs-lint", "tooling.linter.ruff")
    elif key in ("tooling.type_checker.mypy", "tooling.pre-commit"):
        receiving = index.target.pick(key)
    elif signal == "test-command":
        receiving = index.target.pick("full-suite", "pytest-command", signal)
    else:
        receiving = index.target.pick(signal)
    status = (
        "unresolved"
        if not receiving
        else "mechanism"
        if probe and receiving[0]["signal"] != "inline-span"
        else "context"
    )
    target_reason = (
        "observed"
        if receiving
        else "unsupported"
        if not signal
        else "index-incomplete"
        if index.target.skipped
        else "unobserved"
    )
    reason = (
        "partial"
        if links and unresolved
        else "complete"
        if links
        else "unavailable"
        if paths
        else "index-incomplete"
        if index.source.skipped
        else "unobserved"
    )
    return {
        "id": candidate.id,
        **({"hubs": hubs} if hubs is not None else {}),
        "title": candidate.title,
        "what": candidate.what,
        "prey_state": candidate.prey_state,
        "maw_state": candidate.maw_state,
        "receiving_paths": [link["path"] for link in receiving],
        "receiving": receiving,
        "target_status": status,
        "target_reason": target_reason,
        "check": check
        if receiving
        else f"Receiving evidence {target_reason}. Check scope manually.",
        "score": candidate.score,
        "effort": candidate.effort,
        "risk": candidate.risk,
        "origin": candidate.origin,
        "mode": candidate.license_mode,
        "material": candidate.material,
        "sources": links,
        "source_reason": reason,
        "source_status": "linked" if links and not unresolved else "hold",
        "transfer": "hold",
    }


def evidence(
    result: CompareResult,
    prey: CommittedSnapshot,
    maw: CommittedSnapshot,
    index: PairIndex | None = None,
) -> dict[str, Any]:
    url = result.prey.url
    if not url or result.prey.sha != prey.commit_oid or result.maw.sha != maw.commit_oid:
        raise CrabError("unbound source evidence")
    if index is None:
        index = PairIndex(prey, maw)
        index.leads(result.prey, result.maw)
    paths = set(result.prey.inventory["evidence_files"])
    readme = as_dict(result.prey.docs.get("readme")).get("path")
    hygiene = {
        **_witnesses(result, paths),
        "architecture.hubs": [
            str(as_dict(hub).get("path"))
            for hub in as_list(as_dict(result.prey.architecture.get("graph")).get("hubs"))[:5]
        ],
        "hygiene.readme": [readme] if isinstance(readme, str) and readme in paths else [],
        "hygiene.gitignore": [p for p in paths if p.lower() == ".gitignore"],
        "hygiene.license": [
            p
            for p in as_list(result.prey.license.get("license_files"))
            if isinstance(p, str) and p in paths
        ],
    }
    hygiene["hygiene.readme-badges"] = hygiene["hygiene.readme"]
    cards = [_card(c, prey, url, hygiene, index, paths) for c in result.candidates]
    diagnostics = index.diagnostics({c.key for c in result.candidates})
    for rank, card in enumerate(cards, 1):
        card["rank"] = rank
    cards.sort(
        key=lambda c: (
            c["target_status"] != "mechanism",
            not c["receiving"],
            c["source_status"] == "hold",
        )
    )
    hidden = suppressions(result.hidden)
    shared = index.shared()
    required = bool(
        result.verdict["human_review"]
        or any(
            not value or value in ("NOASSERTION", "NONE", "unknown")
            for value in (result.prey.spdx, result.menu["maw"]["license"])
        )
    )
    gap = gap_doc(
        result.prey,
        result.maw,
        result.candidates,
        result.facts,
        {**result.verdict, "human_review": required},
        history_available=False,
    )
    menu = MdDoc("Action Crabbing menu", source="Untrusted evidence for review only.")
    state = (
        "visible"
        if cards
        else "suppressed"
        if hidden
        else "shared-only"
        if shared
        else "no-candidates"
    )
    total = len(cards) + len(result.hidden)
    for view in (menu, gap):
        summary = view.section("Action coverage")
        summary.line(
            f"{state} · {total} before filtering, {len(cards)} visible, "
            f"{len(result.hidden)} hidden."
        )
        summary.line("Inventory verified. History, issues, wiki and pending work were omitted.")
        summary.line(
            f"Shared signals {len(shared)}. Equivalence unknown. "
            f"Licence review required {required}. Transfer held."
        )
        summary.line(
            f"Skipped observation files (prey/maw) {index.source.skipped}/{index.target.skipped}."
        )
        summary.line(
            "Paired checks · "
            + ", ".join(f"{key} {count}" for key, count in sorted(diagnostics["outcomes"].items()))
            + f" · withheld {diagnostics['withheld']}."
        )
        summary.line(
            "Root Action definitions (prey/maw) · "
            + " / ".join(diagnostics["definitions"].values())
            + ". Only static, supported steps are indexed. A definition is not a run."
        )
        if view is menu:
            for key, check in sorted(diagnostics["checks"].items()):
                summary.line(
                    f"- {key} · {check['outcome']} · "
                    f"source {check['source']}, target {check['target']}"
                )
            if diagnostics["withheld"]:
                summary.line("Only visible checks are named to protect withheld identities.")
        summary.line(
            "Build and install · "
            + " / ".join(diagnostics["install"].values())
            + ". Worker evidence (prey/maw) · "
            + " / ".join(diagnostics["workers"].values())
            + "."
        )
        for item in hidden:
            summary.line(
                f"- {item['category']} · {item['reason']} · {item['count']} (IDs withheld)"
            )
    labels: dict[str, int] = {}
    counts = Counter(reference("receiving", link) for card in cards for link in card["receiving"])
    for card in cards:
        section = menu.section(safe_name(card["title"]))
        section.line(f"{safe_name(card['id'])} · {card['mode']} · transfer held")
        section.line(safe_name(card["what"]))
        if "hubs" in card:
            section.line(
                "Hub links · " + ", ".join(f"{key} {count}" for key, count in card["hubs"].items())
            )
        if any(link.get("signal") == "ruff-configuration" for link in card["sources"]):
            section.line("Formatter inferred from configuration. Confirm actual use.")
        if card["check"] != card["what"]:
            section.line(card["check"])
        for role in ("sources", "receiving"):
            for link in card[role]:
                key = reference(role, link)
                label = link.get("signal", link["scope"])
                if key in labels and role == "receiving":
                    section.line(f"- {role} · {label} · see R{labels[key]}")
                else:
                    prefix = ""
                    if role == "receiving" and counts[key] > 1:
                        labels[key] = len(labels) + 1
                        prefix = f"R{labels[key]} · "
                    section.line(f"- {role} · {label} · {prefix}{link['url']}")
        if card["source_status"] == "hold":
            section.line(f"Source evidence {card['source_reason']}. Hold this lead.")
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
            "review_required": required,
            "diagnostics": {
                role: side.license.get("diagnostics", [])
                for role, side in (("prey", result.prey), ("maw", result.maw))
            },
            "notices": [link for link in notices if link],
            "transfer": "hold",
        },
        "hidden": len(result.hidden),
        "suppressed": hidden,
        "before_filter": total,
        "state": state,
        "shared_checks": shared,
        "observations": {"prey": index.source.stats(), "maw": index.target.stats()},
        "probes": diagnostics,
        "matrices": {
            "prey": matrices(result.prey, index.source),
            "maw": matrices(result.maw, index.target),
        },
        "candidates": cards,
        "pages": {
            name: [page.text for page in doc.render_pages(3500, f"{name}.md")]
            for name, doc in (("gap", gap), ("menu", menu))
        },
    }
