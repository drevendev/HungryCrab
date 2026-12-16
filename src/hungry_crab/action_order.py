"""Fixed, non-executable wire profile shared with the stdlib-only local transport."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass
from typing import Any

from .actions_limits import PhysicalLimits, parse_physical_limits
from .actions_request import PinnedPair, parse_pinned_pair
from .actions_request_json import decode_request_metadata
from .errors import UsageError

WORKFLOW = ".github/workflows/action-crabbing.yml"
PRODUCER = "drevendev/HungryCrab"
LIMITS = PhysicalLimits(
    download_bytes=300 << 20,
    acquisition_disk_bytes=1 << 30,
    job_seconds=1200,
    investigation_seconds=2700,
    artifact_archive_bytes=8 << 20,
    artifact_unpacked_bytes=7 << 20,
    artifact_members=1,
    source_window_lines=60,
    source_window_bytes=8192,
)
PROVIDER_ATTEMPTS = 12
LEDGER_BYTES = 4 << 20


def encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class Order:
    pair: PinnedPair
    request: str
    producer: str
    revision: str
    created: int
    default_sha: str | None = None
    ref: str = "master"

    @property
    def full_ref(self) -> str:
        return "refs/heads/master" if self.ref == "master" else f"refs/tags/{self.ref}"

    def wire(self) -> dict[str, Any]:
        return {
            "schema": "hungry-crab.action-order/1",
            "operation": "fixed-pair",
            "investigation": self.request,
            "request": self.request,
            "parent": None,
            "pair": asdict(self.pair),
            "context": {"default": self.default_sha, "pending": "unknown"},
            "producer": self.producer,
            "ref": self.ref,
            "revision": self.revision,
            "created": self.created,
            "limits": asdict(LIMITS),
            "provider_attempts": PROVIDER_ATTEMPTS,
            "ledger_bytes": LEDGER_BYTES,
            "continuations": 0,
        }

    @property
    def fingerprint(self) -> str:
        return digest(encode(self.wire()))

    def check_time(self) -> None:
        if not -60 <= time.time() - self.created < LIMITS.investigation_seconds:
            raise UsageError("order outside its investigation window")


def parse_order(raw: bytes) -> Order:
    data = decode_request_metadata(raw)
    parse_physical_limits(data.get("limits"))
    pair = parse_pinned_pair(data.get("pair"))
    revision, producer = data.get("revision"), data.get("producer")
    tool = {"repository": producer, "commit_sha": revision}
    parse_pinned_pair({"prey": tool, "maw": tool})
    request = data.get("request")
    created = data.get("created")
    context = data.get("context")
    ref = data.get("ref")
    if (
        not isinstance(request, str)
        or not re.fullmatch("[0-9a-f]{32}", request)
        or type(created) is not int
        or not 0 < created < 10**11
        or not isinstance(context, dict)
        or not isinstance(producer, str)
        or producer != PRODUCER
        or not isinstance(ref, str)
        or not re.fullmatch(r"master|v[0-9]+\.[0-9]+\.[0-9]+", ref)
        or not isinstance(revision, str)
    ):
        raise UsageError("invalid Action Crabbing order")
    default = context.get("default")
    if default is not None:
        parse_pinned_pair({"prey": tool, "maw": {"repository": producer, "commit_sha": default}})
    order = Order(pair, request, producer, revision, created, default, ref)
    if encode(data) != encode(order.wire()):
        raise UsageError("unsupported Action Crabbing order or limits")
    return order
