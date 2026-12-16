"""Bound captured bytes from trusted API transports and Git object plumbing."""

from __future__ import annotations

import errno
import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from contextlib import suppress
from queue import Empty, Queue
from typing import IO

MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_STDERR_BYTES = 64 * 1024
_CHUNK_BYTES = 64 * 1024


class ResponseTooLargeError(RuntimeError):
    """A transport exceeded its raw-byte budget; no partial response is usable."""


def validate_timeout(timeout: float) -> None:
    if isinstance(timeout, bool) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("API timeout must be finite and positive")


def read_limited(stream: IO[bytes], limit: int, *, label: str) -> bytes:
    """Read through EOF, allowing at most one sentinel byte beyond the limit.

    Do not trust Content-Length or assume a short read means EOF. The caller owns
    the stream and its timeout; this function only enforces the byte budget.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("response byte limit must be a positive integer")
    body = bytearray()
    while True:
        chunk = stream.read(min(_CHUNK_BYTES, limit - len(body) + 1))
        if not chunk:
            return bytes(body)
        if len(chunk) > limit - len(body):
            raise ResponseTooLargeError(f"{label} exceeds {limit} bytes")
        body.extend(chunk)


def _is_windows_incomplete_write(error: OSError, platform: str) -> bool:
    """Classify a pending pipe write without platform-specific type narrowing."""
    return platform == "win32" and error.errno == errno.EINVAL


def run_bounded(
    command: Sequence[str],
    *,
    timeout: float,
    env: dict[str, str] | None = None,
    input_data: bytes | None = None,
    stdout_limit: int = MAX_JSON_BYTES,
    stderr_limit: int = MAX_STDERR_BYTES,
    cwd: str | None = None,
    process_group: bool = False,
) -> subprocess.CompletedProcess[bytes]:
    """Capture both API pipes concurrently, with byte limits and one deadline.

    Only the trusted transport command supplied by the caller is executed. No
    shell, temporary output file, or communicate() buffer is involved. Failure
    kills and reaps the direct child. This is not a process-tree sandbox.

    Pipe readers own their unbuffered streams. If a descendant retains a pipe
    after the direct child exits, the caller still times out: cleanup never waits
    indefinitely for EOF or closes a buffered reader locked by another thread.
    """
    if not command:
        raise ValueError("API transport command must not be empty")
    validate_timeout(timeout)
    for limit in (stdout_limit, stderr_limit):
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("response byte limit must be a positive integer")

    deadline = time.monotonic() + timeout
    from .windows_boundary import CREATE_SUSPENDED, WindowsJob

    job = WindowsJob() if process_group and sys.platform == "win32" else None
    try:
        proc = subprocess.Popen(
            list(command),
            stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
            cwd=cwd,
            start_new_session=process_group and sys.platform != "win32",
            creationflags=CREATE_SUSPENDED if job is not None else 0,
        )
    except BaseException:
        if job is not None:
            job.close()
        raise
    if job is not None:
        try:
            job.assign_and_resume(proc)
        except BaseException:
            job.close()
            proc.kill()
            proc.wait(timeout=5)
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            raise
    assert proc.stdout is not None and proc.stderr is not None
    streams = (proc.stdout, proc.stderr)
    results: list[bytes | None] = [None, None]
    failures: Queue[Exception] = Queue(maxsize=3)
    changed = threading.Event()
    stopped = threading.Event()
    finished = (threading.Event(), threading.Event())
    input_finished = threading.Event()
    input_written = threading.Event()
    input_write_error: OSError | None = None
    if input_data is None:
        input_written.set()
        input_finished.set()

    def send_input() -> None:
        nonlocal input_write_error
        assert proc.stdin is not None and input_data is not None
        try:
            with proc.stdin as sink:
                pending = memoryview(input_data)
                while pending and not stopped.is_set():
                    try:
                        written = sink.write(pending)
                    except OSError as exc:
                        # Windows may report EINVAL on a pipe write when the child
                        # exits before consuming the request. Keep the write
                        # incomplete and retain the child's actual exit status.
                        if not _is_windows_incomplete_write(exc, sys.platform):
                            raise
                        input_write_error = exc
                        break
                    if not written:
                        raise BrokenPipeError("API transport closed stdin")
                    pending = pending[written:]
                if not pending:
                    input_written.set()
        except BrokenPipeError:
            # A failed transport may exit without consuming the request; retain its status.
            pass
        except (OSError, ValueError) as exc:
            failures.put_nowait(exc)
        finally:
            input_finished.set()
            changed.set()

    def drain(index: int, limit: int, label: str) -> None:
        stream = streams[index]
        try:
            # Check cancellation between reads; a blocked OS read can outlive the
            # caller only when a descendant still owns the other end of its pipe.
            data = bytearray()
            while not stopped.is_set():
                chunk = stream.read(min(_CHUNK_BYTES, limit - len(data) + 1))
                if not chunk:
                    results[index] = bytes(data)
                    return
                if len(chunk) > limit - len(data):
                    raise ResponseTooLargeError(f"{label} exceeds {limit} bytes")
                data.extend(chunk)
        except (OSError, ValueError, ResponseTooLargeError) as exc:
            failures.put_nowait(exc)
        finally:
            stream.close()
            finished[index].set()
            changed.set()

    readers = [
        threading.Thread(target=drain, args=(0, stdout_limit, "gh stdout"), daemon=True),
        threading.Thread(target=drain, args=(1, stderr_limit, "gh stderr"), daemon=True),
    ]
    workers = [*readers]
    if input_data is not None:
        workers.append(threading.Thread(target=send_input, daemon=True))
    started: list[threading.Thread] = []
    try:
        for reader in workers:
            reader.start()
            started.append(reader)
        while True:
            try:
                failure = failures.get_nowait()
            except Empty:
                pass
            else:
                raise failure
            if (
                all(event.is_set() for event in finished)
                and input_finished.is_set()
                and proc.poll() is not None
            ):
                # A reader may have failed between the queue check and finished.
                try:
                    failure = failures.get_nowait()
                except Empty:
                    break
                raise failure
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(list(command), timeout)
            changed.wait(min(0.05, remaining))
            changed.clear()
        stdout, stderr = results
        assert stdout is not None and stderr is not None
        returncode = proc.wait(timeout=1)
        if returncode == 0 and not input_written.is_set():
            raise BrokenPipeError(
                "API transport exited before the full request was written"
            ) from input_write_error
        return subprocess.CompletedProcess(list(command), returncode, stdout, stderr)
    finally:
        stopped.set()
        if job is not None:
            job.close()
        if process_group and sys.platform != "win32":
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        if proc.poll() is None:
            with suppress(ProcessLookupError):
                proc.kill()
        proc.wait(timeout=5)
        join_deadline = time.monotonic() + 0.2
        for reader in started:
            reader.join(timeout=max(0.0, join_deadline - time.monotonic()))
        for index, reader in enumerate(readers):
            if reader not in started:
                streams[index].close()
        if input_data is not None and workers[-1] not in started:
            assert proc.stdin is not None
            proc.stdin.close()
