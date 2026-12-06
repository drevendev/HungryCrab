from __future__ import annotations

import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from helpers import copy_repo

from hungry_crab import feeder as feeder_module
from hungry_crab.cache import Slug, Target, prey_paths
from hungry_crab.errors import ExternalCommandError, UsageError
from hungry_crab.feeder import EatOptions, eat
from hungry_crab.fetch.acquisition import AcquisitionBudget, AcquisitionLimitError
from hungry_crab.fetch.bounded import run_bounded
from hungry_crab.fetch.catch import CatchOptions
from hungry_crab.fetch.git import GitRunner, git_env
from hungry_crab.fetch.github import GitHubClient
from hungry_crab.fetch.provider_budget import ProviderAttemptBudget, ProviderBudgetError
from hungry_crab.sniff import build_report


@contextmanager
def _serving(server: socketserver.BaseServer) -> Iterator[threading.Thread]:
    """Stop the listener before its socket closes, including on failed assertions."""
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield worker
    finally:
        server.shutdown()
        worker.join(timeout=2)
        assert not worker.is_alive()


@pytest.fixture
def quota(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AcquisitionBudget:
    monkeypatch.setattr("hungry_crab.fetch.acquisition.os.path.ismount", lambda _: True)
    monkeypatch.setattr("hungry_crab.fetch.acquisition.volume_capacity", lambda _: 4096)
    return AcquisitionBudget(tmp_path, tmp_path / "cache", 10, 4096)


def test_remote_feeder_refuses_an_unbounded_filesystem_before_network(
    npm_app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("network was reached before the quota boundary")

    monkeypatch.setattr("hungry_crab.feeder.sniff", unexpected)
    with pytest.raises(UsageError, match="acquisition-volume"):
        eat(
            Target(slug=Slug("fixture", "prey")),
            npm_app,
            EatOptions(cache_root=tmp_path / "cache", wiki=False, out=tmp_path / "out"),
        )
    assert not (tmp_path / "out").exists()


def test_capacity_and_path_are_real_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hungry_crab.fetch.acquisition.os.path.ismount", lambda _: True)
    monkeypatch.setattr("hungry_crab.fetch.acquisition.volume_capacity", lambda _: 4096)
    with pytest.raises(UsageError, match="capacity"):
        AcquisitionBudget(tmp_path, tmp_path / "cache", 10, 1)
    with pytest.raises(UsageError, match="inside"):
        AcquisitionBudget(tmp_path, tmp_path.parent / "outside", 10, 1)


def test_concurrent_acquisitions_of_one_volume_fail_before_network(
    quota: AcquisitionBudget,
) -> None:
    from hungry_crab.errors import CrabError

    with quota.scope(), pytest.raises(CrabError, match="another process"), quota.scope():
        pytest.fail("a second acquisition entered the same finite storage domain")
    with quota.scope():
        assert quota._server is not None


@pytest.mark.parametrize("reason", ["download budget exceeded", "disk capacity exhausted"])
def test_feeder_never_exports_a_success_bundle_after_a_quota_refusal(
    quota: AcquisitionBudget, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    maw = tmp_path / "maw"
    maw.mkdir()
    (maw / ".crab.yml").write_text("license: MIT\n", encoding="utf-8")
    slug = Slug("fixture", "prey")
    monkeypatch.setattr("hungry_crab.feeder.relationship_for", lambda *_: "foreign")
    monkeypatch.setattr(
        "hungry_crab.feeder.sniff",
        lambda *_args, **_kwargs: build_report(slug, {"size": 1}, {}, maw_license="MIT"),
    )

    def refused(*args: object, **kwargs: object) -> None:
        raise AcquisitionLimitError(reason)

    monkeypatch.setattr("hungry_crab.feeder.catch", refused)
    out = tmp_path / "bundle"
    with pytest.raises(AcquisitionLimitError, match=reason), quota.scope():
        eat(Target(slug=slug), maw, EatOptions(cache_root=quota.cache, out=out, wiki=False))
    assert not out.exists()


def test_git_cannot_bypass_the_relay_or_write_to_inherited_directories(
    quota: AcquisitionBudget,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", "outside")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "http.https://github.com/fixture/prey.git.proxy")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "http://127.0.0.1:1")
    with quota.scope():
        env = quota.git_env(git_env())
        assert env["NO_PROXY"] == env["no_proxy"] == ""
        assert "GIT_OBJECT_DIRECTORY" not in env
        assert env["TEMP"] == str(quota.volume)
        values = {
            env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"]
            for i in range(int(env["GIT_CONFIG_COUNT"]))
        }
        assert values["http.proxy"].startswith("http://127.0.0.1:")
        assert values["protocol.allow"] == "never"
        assert values["protocol.https.allow"] == "always"
        assert values["http.followRedirects"] == "false"
        assert not any(key.startswith("http.https://") for key in values)


@pytest.mark.parametrize(
    "url",
    [
        "file:///repo",
        "ssh://github.com/a/b",
        "https://other.test/a",
        "https://user:secret@github.com/a/b",
    ],
)
def test_only_audited_https_transports_are_accepted(quota: AcquisitionBudget, url: str) -> None:
    with pytest.raises(UsageError, match="HTTPS"):
        quota.require_url(url)


def test_main_and_wiki_connections_share_one_real_stream_limit(
    quota: AcquisitionBudget, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Remote(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            self.request.sendall(b"123456")

    actual_connect = socket.create_connection
    with (
        socketserver.ThreadingTCPServer(("127.0.0.1", 0), Remote) as remote,
        _serving(remote),
    ):

        def connect(address: tuple[str, int], **kwargs: object) -> socket.socket:
            return actual_connect(
                remote.server_address if address[1] == 443 else address, timeout=3
            )

        monkeypatch.setattr("hungry_crab.fetch.acquisition.socket.create_connection", connect)
        with pytest.raises(AcquisitionLimitError, match="download budget"), quota.scope():
            assert quota._server is not None
            received = []
            for _ in range(2):
                with actual_connect(quota._server.server_address, timeout=3) as client:
                    client.sendall(b"CONNECT github.com:443 HTTP/1.1\r\n\r\n")
                    header = b""
                    while not header.endswith(b"\r\n\r\n"):
                        header += client.recv(1)
                    body = b""
                    while chunk := client.recv(64):
                        body += chunk
                    received.append(body)
            assert received == [b"123456", b""]
            assert quota.downloaded == 6
            quota.check()


def test_remote_fixture_stops_before_socket_close_on_assertion_failure() -> None:
    with socketserver.ThreadingTCPServer(
        ("127.0.0.1", 0), socketserver.BaseRequestHandler
    ) as remote:
        with (
            pytest.raises(AssertionError, match="owned failing assertion"),
            _serving(remote) as worker,
        ):
            raise AssertionError("owned failing assertion")
        assert not worker.is_alive()


def test_concurrent_reads_cannot_each_spend_the_remaining_allowance(
    quota: AcquisitionBudget,
) -> None:
    received = []
    failures = []

    class Stream:
        def recv(self, size: int) -> bytes:
            chunk = b"x" * min(size, 6)
            received.append(len(chunk))
            time.sleep(0.01)
            return chunk

    def read() -> None:
        try:
            quota.read_upstream(Stream())
        except AcquisitionLimitError as exc:
            failures.append(exc)

    workers = [threading.Thread(target=read) for _ in range(4)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=2)
        assert not worker.is_alive()
    assert sum(received) == quota.download_limit + 1
    assert quota.downloaded == 6 and len(failures) == 3


@pytest.mark.skipif(
    os.name != "posix" and sys.platform != "win32", reason="requires process-tree cancellation"
)
def test_timeout_reaps_git_style_descendants_before_staging_cleanup(tmp_path: Path) -> None:
    spawned, escaped = tmp_path / "spawned", tmp_path / "escaped"
    program = (
        "import subprocess,sys,time;from pathlib import Path;"
        "subprocess.Popen([sys.executable,'-c',"
        "'import sys,time;from pathlib import Path;time.sleep(3);"
        'Path(sys.argv[1]).write_text("bad")\',sys.argv[2]]);'
        "Path(sys.argv[1]).write_text('spawned');time.sleep(10)"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        run_bounded(
            [sys.executable, "-c", program, str(spawned), str(escaped)],
            timeout=1,
            process_group=True,
        )
    assert spawned.exists()
    time.sleep(3)
    assert not escaped.exists()


@pytest.mark.parametrize(
    "failure", [AcquisitionLimitError("wiki exceeded budget"), KeyboardInterrupt()]
)
def test_wiki_failure_or_cancellation_preserves_the_whole_previous_cache(
    quota: AcquisitionBudget, monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    # import_module avoids the package's exported catch function.
    import importlib

    catch_module = importlib.import_module("hungry_crab.fetch.catch")
    slug = Slug("fixture", "prey")
    previous = prey_paths(slug, quota.cache)
    previous.root.mkdir(parents=True)
    old = {"slug": str(slug), "sha": "old"}
    previous.catch_file.write_text(json.dumps(old), encoding="utf-8")
    previous.digests.mkdir()
    (previous.digests / "sentinel").write_text("keep", encoding="utf-8")
    original = catch_module.catch

    def partial(*args: object, **kwargs: object) -> None:
        root = kwargs["cache_root"]
        assert isinstance(root, Path)
        staged = prey_paths(slug, root)
        staged.root.mkdir(parents=True)
        (staged.root / "partial-main").write_text("new main", encoding="utf-8")
        raise failure

    monkeypatch.setattr(catch_module, "catch", partial)
    with pytest.raises(type(failure)), quota.scope():
        original(slug, CatchOptions(), cache_root=quota.cache)
    assert json.loads(previous.catch_file.read_text()) == old
    assert (previous.digests / "sentinel").read_text() == "keep"
    assert not list(quota.volume.glob(".acquisition-*"))


@pytest.mark.parametrize("expiry", ["acquisition", "publication"])
def test_feeder_preserves_cache_when_deadline_expires_during_acquisition(
    quota: AcquisitionBudget, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, expiry: str
) -> None:
    maw = tmp_path / "maw"
    maw.mkdir()
    (maw / ".crab.yml").write_text("license: MIT\n", encoding="utf-8")
    slug = Slug("fixture", "prey")
    now = [0.0]
    provider_budget = ProviderAttemptBudget(1, 10.0, clock=lambda: now[0])
    client = GitHubClient(prefer_gh=False, attempt_budget=provider_budget)
    previous = quota.cache / "http" / "fixture.json"
    previous.parent.mkdir(parents=True)
    previous.write_bytes(b"previous")
    other = previous.with_name("other.json")
    other.write_bytes(b"other previous")
    out = tmp_path / "bundle"
    live_moves: list[Path] = []
    original_rename = Path.rename

    def rename_and_expire(source: Path, target: str | os.PathLike[str]) -> Path:
        result = original_rename(source, target)
        if Path(target) in (previous, other) and source.parent.name == "http":
            live_moves.append(Path(target))
            if expiry == "publication":
                now[0] = 10.0
        return result

    monkeypatch.setattr(Path, "rename", rename_and_expire)

    def acquire_data(
        _prey: object,
        _maw: object,
        _opts: object,
        root: Path,
        _client: object,
        _config: object,
        _log: object,
    ) -> tuple[dict[str, object], None]:
        staged = prey_paths(slug, root)
        staged.root.mkdir(parents=True)
        record = {"slug": str(slug), "repo_dir": str(staged.repo)}
        staged.catch_file.write_text(json.dumps(record), encoding="utf-8")
        http = root / "http"
        http.mkdir(exist_ok=True)
        (http / previous.name).write_bytes(b"replacement")
        (http / other.name).write_bytes(b"other replacement")
        if expiry == "acquisition":
            now[0] = 10.0
        return {"catch": record.copy()}, None

    monkeypatch.setattr(feeder_module, "_acquire_data", acquire_data)
    with pytest.raises(ProviderBudgetError, match="deadline exhausted"), quota.scope():
        eat(
            Target(slug=slug),
            maw,
            EatOptions(cache_root=quota.cache, out=out, wiki=False),
            github=client,
        )
    assert previous.read_bytes() == b"previous"
    assert other.read_bytes() == b"other previous"
    assert len(live_moves) == (1 if expiry == "publication" else 0)
    assert not prey_paths(slug, quota.cache).catch_file.exists()
    assert not out.exists()
    assert not list(quota.volume.glob(".acquisition-cohort-*"))
    assert not list(quota.volume.glob(".acquisition-backup-*"))
    assert provider_budget.attempts == 0


@pytest.mark.parametrize("case", ["receipt", "checkout", "matching"])
def test_expected_prey_staging_publication_is_identity_guarded(
    quota: AcquisitionBudget,
    npm_app: Path,
    pyproject_cli: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    from hungry_crab.errors import CrabError

    slug = Slug("fixture", "prey")
    live = prey_paths(slug, quota.cache)
    fixture = pyproject_cli if case == "checkout" else npm_app
    old_repo = copy_repo(fixture, live.repo, with_git=True)
    old_git = GitRunner(old_repo)
    old_git.run("config", "--local", "remote.origin.url", slug.clone_url)
    expected = old_git.head_sha()
    staged_sha = GitRunner(npm_app).head_sha()
    if case == "checkout":
        assert staged_sha != expected
    wrong = "a" * 40 if expected != "a" * 40 else "b" * 40
    record = {"slug": str(slug), "url": slug.clone_url, "sha": expected}
    live.catch_file.write_text(json.dumps(record), encoding="utf-8")
    live.api.mkdir()
    api_file = live.api / "repo.json"
    api_file.write_bytes(b"previous API evidence")
    http = quota.cache / "http" / "fixture.json"
    http.parent.mkdir()
    http.write_bytes(b"previous HTTP evidence")
    before = live.catch_file.read_bytes()
    out = tmp_path / "bundle"

    def acquire_data(
        _prey: object,
        _maw: object,
        _opts: object,
        root: Path,
        _client: object,
        _config: object,
        _log: object,
    ) -> tuple[dict[str, object], None]:
        staged = prey_paths(slug, root)
        repo = copy_repo(npm_app, staged.repo, with_git=True)
        GitRunner(repo).run("config", "--local", "remote.origin.url", slug.clone_url)
        marker = {"schema": 1, "url": slug.clone_url}
        (repo / ".git" / "crab-catch.json").write_text(json.dumps(marker), encoding="utf-8")
        receipt = {**record, "sha": wrong if case == "receipt" else expected}
        staged.catch_file.write_text(json.dumps(receipt), encoding="utf-8")
        staged.api.mkdir()
        (staged.api / api_file.name).write_bytes(b"replacement API evidence")
        (root / "http").mkdir()
        (root / "http" / http.name).write_bytes(b"replacement HTTP evidence")
        return {"catch": receipt.copy()}, None

    class ComparisonReachedError(Exception):
        """Stop after admission without running the comparison pipeline."""

    comparison_calls = 0

    def compare_sentinel(*_args: object, **_kwargs: object) -> None:
        nonlocal comparison_calls
        comparison_calls += 1
        if case != "matching":
            pytest.fail("mismatched prey reached comparison")
        assert GitRunner(live.repo).head_sha() == expected
        published = json.loads(live.catch_file.read_text(encoding="utf-8"))
        assert published == {**record, "repo_dir": str(live.repo)}
        assert api_file.read_bytes() == b"replacement API evidence"
        assert http.read_bytes() == b"replacement HTTP evidence"
        assert not list(quota.volume.glob(".acquisition-cohort-*"))
        assert not list(quota.volume.glob(".acquisition-backup-*"))
        raise ComparisonReachedError

    monkeypatch.setattr(feeder_module, "_acquire_data", acquire_data)
    monkeypatch.setattr(feeder_module, "compare_for_maw", compare_sentinel)
    message = (
        "catch does not match expected prey SHA"
        if case == "receipt"
        else "checkout does not match expected prey SHA"
    )
    client = GitHubClient(prefer_gh=False)
    opts = EatOptions(cache_root=quota.cache, out=out, wiki=False, expected_prey_sha=expected)
    if case == "matching":
        with pytest.raises(ComparisonReachedError), quota.scope():
            eat(Target(slug=slug), pyproject_cli, opts, github=client)
        assert comparison_calls == 1
    else:
        with pytest.raises(CrabError, match=message), quota.scope():
            eat(Target(slug=slug), pyproject_cli, opts, github=client)
        assert comparison_calls == 0
        assert GitRunner(live.repo).head_sha() == expected
        assert live.catch_file.read_bytes() == before
        assert api_file.read_bytes() == b"previous API evidence"
        assert http.read_bytes() == b"previous HTTP evidence"
    assert not out.exists()
    assert not list(quota.volume.glob(".acquisition-cohort-*"))
    assert not list(quota.volume.glob(".acquisition-backup-*"))


def test_raw_git_stdout_preserves_bytes_and_checks_capture_limit(
    tmp_path: Path, quota: AcquisitionBudget
) -> None:
    repo = tmp_path / "raw-objects"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    payload = b"\x00\xff\xfe\r\n"
    blob = (
        subprocess.run(
            ["git", "hash-object", "-w", "--stdin"],
            cwd=repo,
            input=payload,
            check=True,
            capture_output=True,
        )
        .stdout.decode("ascii")
        .strip()
    )
    runner = GitRunner(repo, lazy_fetch=False)

    def verify() -> None:
        assert runner.run_bytes("cat-file", "blob", blob, stdout_limit=len(payload)) == payload
        with pytest.raises(ExternalCommandError, match="captured-output limit"):
            runner.run_bytes("cat-file", "blob", blob, stdout_limit=len(payload) - 1)
        assert runner.run("cat-file", "blob", blob) == payload.decode("utf-8", errors="replace")

    verify()
    with quota.scope():
        verify()
    assert quota.downloaded == 0


@pytest.mark.parametrize("limit", [True, 0, -1])
def test_raw_git_requires_positive_byte_limit(tmp_path: Path, limit: int) -> None:
    runner = GitRunner(tmp_path)
    with pytest.raises(ValueError, match="positive integer"):
        runner.run_bytes("cat-file", "blob", "unused", stdout_limit=limit)


def test_raw_git_rejects_partial_stdout_on_nonzero_exit(
    pyproject_cli: Path, quota: AcquisitionBudget
) -> None:
    args = ("rev-parse", "HEAD", "refs/heads/crab-missing-raw-test")
    control = subprocess.run(
        ["git", *args], cwd=pyproject_cli, check=False, capture_output=True
    )
    assert control.returncode != 0
    assert control.stdout.startswith(
        subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=pyproject_cli).strip()
    )
    runner = GitRunner(pyproject_cli, lazy_fetch=False)

    def verify() -> None:
        with pytest.raises(ExternalCommandError, match=r"failed \(exit [1-9][0-9]*\)"):
            runner.run_bytes(*args, stdout_limit=1024)

    verify()
    with quota.scope():
        verify()


def test_raw_git_cannot_raise_scoped_capture_ceiling(
    tmp_path: Path, quota: AcquisitionBudget
) -> None:
    repo = tmp_path / "raw-ceiling"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    ceiling = 8 * 1024 * 1024

    def store(payload: bytes) -> str:
        return (
            subprocess.run(
                ["git", "hash-object", "-w", "--stdin"],
                cwd=repo,
                input=payload,
                check=True,
                capture_output=True,
            )
            .stdout.decode("ascii")
            .strip()
        )

    exact = b"x" * ceiling
    oversized = exact + b"y"
    exact_blob, oversized_blob = store(exact), store(oversized)
    runner = GitRunner(repo, lazy_fetch=False)
    actual = runner.run_bytes("cat-file", "blob", oversized_blob, stdout_limit=ceiling + 1)
    assert actual == oversized
    with quota.scope():
        assert runner.run_bytes("cat-file", "blob", exact_blob, stdout_limit=ceiling + 1) == exact
        with pytest.raises(ExternalCommandError, match="captured-output limit"):
            runner.run_bytes("cat-file", "blob", oversized_blob, stdout_limit=ceiling + 1)
    assert quota.downloaded == 0
