"""Host-only dispatch and inert artifact verification. Standard library plus gh."""

from __future__ import annotations

import argparse
import io
import json
import re
import secrets
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .action_order import LIMITS, PRODUCER, WORKFLOW, Order, digest, encode, parse_order
from .actions_request import PinnedPair, PinnedRepository
from .artifact_zip import ExpectedMember, check_zip_members
from .errors import CrabError
from .fetch.bounded import run_bounded


def require(condition: object, reason: str) -> None:
    if not condition:
        raise CrabError(f"Action Crabbing held: {reason}")


def api(path: str, body: object = None) -> bytes:
    command = ["gh", "api", "--hostname", "github.com", path]
    if body is not None:
        command.extend(["--method", "POST", "--input", "-"])
    result = run_bounded(
        command,
        timeout=45,
        stdout_limit=LIMITS.artifact_archive_bytes,
        input_data=encode(body) if body is not None else None,
    )
    require(result.returncode == 0, "provider request failed")
    return result.stdout


def record(path: str) -> dict[str, Any]:
    value = json.loads(api(path))
    if not isinstance(value, dict):
        raise CrabError("invalid GitHub record")
    return value


def receipt(
    order: Order, run: dict[str, Any], jobs: dict[str, Any], artifact: dict[str, Any]
) -> ExpectedMember:
    """Bind the untrusted upload to a second, provider-observed job on attempt one."""
    run_id = run["id"]
    require(
        run["repository"]["full_name"] == order.producer
        and run["head_repository"]["id"] == run["repository"]["id"]
        and run["head_sha"] == order.revision
        and run["head_branch"] == order.ref
        and run["path"] == WORKFLOW
        and run["event"] == "workflow_dispatch"
        and run["display_title"] == f"Meal {order.fingerprint}"
        and run["run_attempt"] == 1
        and run["status"] == "completed"
        and run["conclusion"] == "success",
        "wrong or unsuccessful workflow run",
    )
    rows = jobs["jobs"]
    require(jobs["total_count"] == len(rows) == 2, "unexpected producer jobs")
    for row in rows:
        require(
            row["run_id"] == run_id
            and row["run_attempt"] == 1
            and row["head_sha"] == order.revision
            and row["status"] == "completed"
            and row["conclusion"] == "success",
            "wrong job, attempt or conclusion",
        )
    names = {row["name"] for row in rows}
    require("Produce" in names and len(names) == 2, "missing producer")
    witness = re.fullmatch(
        r"Receipt ([1-9][0-9]*) (?:sha256:)?([a-f0-9]{64}) ([a-f0-9]{64}) ([1-9][0-9]*)",
        (names - {"Produce"}).pop(),
    )
    if not witness:
        raise CrabError("missing upload receipt")
    provider = artifact["workflow_run"]
    require(
        provider["id"] == run_id
        and provider["head_sha"] == order.revision
        and provider["repository_id"] == run["repository"]["id"]
        and provider["head_repository_id"] == run["head_repository"]["id"]
        and artifact["id"] == int(witness[1])
        and artifact["digest"] == "sha256:" + witness[2]
        and artifact["name"] == "meal"
        and artifact["expired"] is False
        and 0 < artifact["size_in_bytes"] <= LIMITS.artifact_archive_bytes
        and 0 < int(witness[4]) <= LIMITS.artifact_unpacked_bytes,
        "expired, oversized or unrelated upload",
    )
    return ExpectedMember("meal.json", int(witness[4]), witness[3], "review")


def admit(
    order: Order, run_id: int, artifact: dict[str, Any], member: ExpectedMember, raw: bytes
) -> dict[str, Any]:
    require(
        len(raw) == artifact["size_in_bytes"] and "sha256:" + digest(raw) == artifact["digest"],
        "archive digest mismatch",
    )
    check_zip_members(raw, [member])
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        payload = archive.read(member.path)
    result = json.loads(payload)
    if not isinstance(result, dict) or encode(result) != payload:
        raise CrabError("noncanonical result")
    require(
        result["schema"] == "hungry-crab.action-result/1"
        and encode(result["order"]) == encode(order.wire())
        and result["run"] == run_id
        and result["attempt"] == 1
        and result["status"] == "complete"
        and result["usage"]["model_calls"] == 0
        and result["rights"]["transfer"] == "hold"
        and result["capabilities"]
        == {"review": True, "transfer": False, "publication": False, "continuations": 0},
        "result contract mismatch",
    )
    for role in ("prey", "maw"):
        coverage = result["coverage"][role]
        require(coverage["complete"] is True and coverage["unexplained"] == 0, "coverage")
    for name in ("menu", "gap"):
        pages = result["pages"][name]
        require(isinstance(pages, list) and pages and all(isinstance(p, str) for p in pages), name)
    prey = order.pair.prey
    prefix = f"https://github.com/{prey.repository}/blob/{prey.commit_sha}/"
    links = list(result["rights"]["notices"])
    for card in result["candidates"]:
        require(card["transfer"] == "hold", "unsupported transfer")
        require(card["source_status"] == "hold" or card["sources"], "missing evidence")
        links.extend(card["sources"])
    for link in links:
        start, end = link["first"], link["last"]
        path = link["path"]
        require(
            type(start) is int
            and type(end) is int
            and 1 <= start <= end
            and re.fullmatch(r"[a-zA-Z0-9._ /-]+", path)
            and not set(path.split("/")) & {"", ".", "..", ".git"}
            and link["url"] == f"{prefix}{quote(path)}#L{start}-L{end}",
            "source link mismatch",
        )
    return result


def locate(order: Order) -> int:
    path = f"repos/{order.producer}/actions/workflows/action-crabbing.yml/runs"
    for _ in range(6):
        order.check_time()
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(order.created - 120))
        listing = record(f"{path}?event=workflow_dispatch&created=%3E%3D{since}&per_page=100")
        runs = listing["workflow_runs"]
        require(listing["total_count"] == len(runs), "incomplete dispatch inventory")
        matches = [r for r in runs if r["display_title"] == f"Meal {order.fingerprint}"]
        require(len(matches) <= 1, f"duplicate dispatch {[int(r['id']) for r in matches]}")
        if matches:
            return int(matches[0]["id"])
        time.sleep(5)
    raise CrabError("dispatch uncertain, resume with the original order only")


def receive(order: Order, run_id: int) -> dict[str, Any]:
    base = f"repos/{order.producer}/actions"
    path = f"{base}/runs/{run_id}"
    for _ in range(180):
        order.check_time()
        run = record(path)
        require(run["id"] == run_id and run["run_attempt"] == 1, "unexpected run or rerun")
        if run["status"] == "completed":
            break
        time.sleep(15)
    require(run["conclusion"] == "success", "producer failed, cancelled or incomplete")
    jobs = record(f"{path}/attempts/1/jobs")
    listing = record(f"{path}/artifacts")
    require(listing["total_count"] == len(listing["artifacts"]) == 1, "ambiguous upload")
    artifact = listing["artifacts"][0]
    member = receipt(order, run, jobs, artifact)
    raw = api(f"{base}/artifacts/{artifact['id']}/zip")
    result = admit(order, run_id, artifact, member, raw)
    require(record(path)["run_attempt"] == 1, "rerun during download")
    require(locate(order) == run_id, "dispatch identity changed")
    order.check_time()
    return {
        "result": result,
        "receipt": {
            "url": run["html_url"],
            "jobs": {j["name"]: j["id"] for j in jobs["jobs"]},
            "artifact": artifact["id"],
            "archive_digest": artifact["digest"],
            "bytes": len(raw),
            "expires": artifact["expires_at"],
            "sha256": member.sha256,
            "created": run["created_at"],
            "started": run["run_started_at"],
            "finished": run["updated_at"],
            "order_hash": order.fingerprint,
        },
    }


def dispatch(order: Order, path: Path) -> int:
    order.check_time()
    repo = f"repos/{order.producer}"
    target = record(f"{repo}/git/ref/{order.full_ref.removeprefix('refs/')}")["object"]
    if target["type"] == "tag":
        target = record(f"{repo}/git/tags/{target['sha']}")["object"]
    require(target["type"] == "commit" and target["sha"] == order.revision, "producer moved")
    for pin in (order.pair.prey, order.pair.maw):
        data = record(f"repos/{pin.repository}")
        require(
            data["full_name"] == pin.repository
            and data["private"] is False
            and data["visibility"] == "public",
            "only canonical public pairs can be dispatched",
        )
    with path.open("xb") as handle:
        handle.write(encode(order.wire()))
    try:
        response = api(
            f"{repo}/actions/workflows/action-crabbing.yml/dispatches",
            {
                "ref": order.ref,
                "inputs": {
                    "order": encode(order.wire()).decode(),
                    "fingerprint": order.fingerprint,
                },
            },
        )
    except Exception:
        # A failed response can follow a successful POST. Only reconcile by reading.
        response = b""
    run_id = json.loads(response).get("workflow_run_id") if response else None
    return int(run_id) if run_id else locate(order)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--order", type=Path, required=True, help="fresh private receipt file")
    parser.add_argument("--out", type=Path, required=True, help="new local review JSON")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--ref", required=True)
    start.add_argument("--revision", required=True)
    start.add_argument("--prey", nargs=2, required=True, metavar=("SLUG", "SHA"))
    start.add_argument("--maw", nargs=2, required=True, metavar=("SLUG", "SHA"))
    start.add_argument("--default-sha")
    resume = commands.add_parser("resume")
    resume.add_argument("--ref", required=True)
    resume.add_argument("--revision", required=True)
    resume.add_argument("--fingerprint", required=True)
    args = parser.parse_args()
    try:
        require(not args.out.exists() and args.out != args.order, "output path already in use")
        if args.command == "start":
            proposed = Order(
                PinnedPair(PinnedRepository(*args.prey), PinnedRepository(*args.maw)),
                secrets.token_hex(16),
                PRODUCER,
                args.revision,
                int(time.time()),
                args.default_sha,
                args.ref,
            )
            order = parse_order(encode(proposed.wire()))
            print(f"Order {order.fingerprint}", flush=True)
            run_id = dispatch(order, args.order)
        else:
            with args.order.open("rb") as handle:
                order = parse_order(handle.read(32769))
            require(
                (order.ref, order.revision, order.fingerprint)
                == (args.ref, args.revision, args.fingerprint),
                "order changed",
            )
            run_id = locate(order)
        print(f"https://github.com/{order.producer}/actions/runs/{run_id}", flush=True)
        review = receive(order, run_id)
        with args.out.open("xb") as handle:
            handle.write(encode(review))
        print(f"Verified {len(review['result']['candidates'])} candidates. Review only.")
    except CrabError as exc:
        raise SystemExit(str(exc)) from None
    except Exception as exc:
        raise SystemExit(f"Transport held ({type(exc).__name__}). Preserve the order.") from None


if __name__ == "__main__":
    main()
