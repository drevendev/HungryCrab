"""Static transfer questions shared by the producer and dependency-free reviewer.

Signals are ordered by specificity. A matching pair locates a check, never a defect.
"""

from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Operation:
    key: str
    sources: tuple[str, ...]
    targets: tuple[str, ...]
    title: str
    check: str
    companion: str = ""

    @property
    def id(self) -> str:
        return f"crab:{self.key.partition('.')[0]}:{self.key}"


_V4_OPERATIONS = (
    Operation(
        "code.output-publication",
        ("atomic-replace",),
        ("direct-write",),
        "Check whether interrupted writes expose a partial file",
        "Confirm the destination is a published file. Interrupt an owned overwrite "
        "after the first chunk. Check the last complete version and retry. Preserve "
        "intentional create-only or disposable output semantics.",
    ),
    Operation(
        "code.process-timeout",
        ("process-timeout",),
        ("process-capture",),
        "Bound a stalled child process at the capture boundary",
        "Check for an outer deadline first. With an owned child that writes partial "
        "output and stalls, verify bounded termination, cleanup and rejection of partial "
        "results. Keep deliberately interactive operations separate.",
    ),
    Operation(
        "code.path-boundary",
        ("pattern-compile", "path-match"),
        ("path-match",),
        "Check path segment boundaries in ignore rules",
        "Compare a directory, a descendant, a same-prefix sibling and a deeper occurrence. "
        "Check the documented slash and case rules on both platforms with the same inventory.",
    ),
    Operation(
        "code.lock-lifetime",
        ("lock-acquire",),
        ("lock-acquire",),
        "Verify ownership across competing processes",
        "While a writer holds the lock, try a second process. Then terminate the first "
        "without cleanup. Require a fresh owner to acquire safely without losing a committed "
        "write. A constructor alone does not establish acquisition.",
        "lock-release",
    ),
    Operation(
        "code.command-directory",
        ("cwd-field", "workflow-cwd", "cwd-lookup"),
        ("cwd-lookup", "workflow-cwd"),
        "Check which directory supplies a relative command",
        "Give the root and a subdirectory different definitions of one command. "
        "Check step, job and workflow precedence. Dynamic directories should stay unknown.",
    ),
    Operation(
        "tests.distribution-check",
        ("action-dist-inspect", "workflow-dist-inspect", "action-dist-build"),
        ("workflow-dist-inspect", "workflow-dist-build"),
        "Compare the distributions that actually reach the release step",
        "Build an owned wheel and source archive. Change one metadata field in a copy. "
        "Require the release check to identify the mismatch before upload. A build step "
        "alone does not demonstrate validation.",
    ),
    Operation(
        "tests.timing-history",
        ("duration-order", "duration-lookup"),
        ("duration-order", "duration-lookup", "pytest-durations"),
        "Check the effect of missing test durations",
        "Compare a fixed inventory with cold, stale and complete timings. Verify the "
        "slowest group, deterministic tie handling and exact membership. A timings report "
        "alone does not demonstrate scheduling.",
    ),
    Operation(
        "code.url-components",
        ("url-decode", "url-split"),
        ("url-split",),
        "Separate URL components before decoding a local path",
        "Exercise a literal fragment, an encoded delimiter and a doubly encoded escape. "
        "Verify the resolved local file and out-of-scope targets without a network call.",
        "url-decode",
    ),
    Operation(
        "code.csv-dialect",
        ("csv-dialect",),
        ("csv-writer-call", "csv-reader-call"),
        "Verify the declared CSV dialect with an independent reader",
        "Use supported values with a separator, doubled quote and newline. Verify the "
        "exact fields, empty versus zero and line endings with the documented dialect. "
        "Do not infer that a fixed-format export needs automatic detection.",
    ),
    Operation(
        "code.table-projection",
        ("table-format", "table-row"),
        ("table-row",),
        "Keep cells and links attached to the right record",
        "Render two distinct records with an empty value and different link targets. "
        "Check column count, row identity and link destinations against the structured "
        "records. A swapped-cell control should fail.",
    ),
    Operation(
        "code.git-range",
        ("git-revert", "git-history"),
        ("git-diff",),
        "Reconcile a commit range with its net diff",
        "Create a change, revert it and retain an unrelated change. Compare the selected "
        "commits with the net file evidence. Check a partial revert separately before "
        "describing a feature as present.",
        "git-history",
    ),
)

V4_BY_ID = {op.id: op for op in _V4_OPERATIONS}
_REFINED = {
    "code.url-components": ("url-local", ""),
    "code.git-range": ("range-diff", "range-history"),
}


def _current(op: Operation) -> Operation:
    if op.key == "code.table-projection":
        return replace(op, targets=("table-assembly", "table-row"))
    if op.key in _REFINED:
        primary, companion = _REFINED[op.key]
        return replace(op, targets=(primary,), companion=companion)
    return op


OPERATIONS = (
    *map(_current, _V4_OPERATIONS),
    Operation(
        "code.history-cap",
        ("git-revert", "git-history"),
        ("limited-diff",),
        "Check whether a capped history can describe the entire diff",
        "A commit count limit may truncate the history. Check for an overflow guard. "
        "Exercise the last accepted range and the first rejected one. Include a partial "
        "revert crossing the boundary. Never infer complete coverage from the endpoints.",
        "limited-history",
    ),
    Operation(
        "code.process-streams",
        ("separate-pipes",),
        ("separate-pipes",),
        "Verify independent child output streams under backpressure",
        "Have an owned child fill one pipe before writing a marker on the other. "
        "Reverse the order and exceed each stream limit independently. Check bounded "
        "termination, cleanup and rejection of partial output without mixing channels.",
    ),
    Operation(
        "code.archive-members",
        ("archive-policy", "archive-members"),
        ("archive-policy",),
        "Check required and excluded archive members by path",
        "Replace one required member with a same-count sibling. Exercise an excluded "
        "root component, a same-prefix sibling and a nested occurrence separately. "
        "Compare missing and forbidden paths in an owned fixture.",
        "archive-members",
    ),
    Operation(
        "code.diff-fragments",
        ("diff-hunk", "diff-fragment"),
        ("diff-fragment",),
        "Check fragment boundaries against the original diff",
        "Reassemble a multi-file UTF-8 diff split at hunk boundaries. Check offsets, "
        "context, path changes and omissions. A dropped or repeated fragment must fail.",
    ),
)
BY_KEY = {op.key: op for op in OPERATIONS}
BY_ID = {op.id: op for op in OPERATIONS}
