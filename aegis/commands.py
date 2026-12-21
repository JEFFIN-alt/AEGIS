from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class CommandSpec:
    name: str
    argv_template: list[str]
    timeout_s: float = 10
    max_stdout_bytes: int = 65536
    max_stderr_bytes: int = 16384


@dataclass(frozen=True)
class CommandResult:
    name: str
    returncode: int
    stdout_sha256: str
    stderr_sha256: str
    stdout_bytes: int
    stderr_bytes: int
    stdout_truncated: bool
    stderr_truncated: bool
    timed_out: bool
    duration_ms: int
    error: str | None


ALLOWLIST: dict[str, CommandSpec] = {
    "git.is_repo": CommandSpec(
        "git.is_repo",
        ["git", "-C", "{workspace}", "rev-parse", "--is-inside-work-tree"],
    ),
    "git.branch": CommandSpec(
        "git.branch",
        ["git", "-C", "{workspace}", "rev-parse", "--abbrev-ref", "HEAD"],
    ),
    "git.status": CommandSpec(
        "git.status", ["git", "-C", "{workspace}", "status", "--porcelain"]
    ),
    "git.head": CommandSpec(
        "git.head", ["git", "-C", "{workspace}", "rev-parse", "HEAD"]
    ),
    "git.log5": CommandSpec(
        "git.log5",
        ["git", "-C", "{workspace}", "log", "-n", "5", "--oneline"],
    ),
}


@dataclass
class _Capture:
    digest: object
    size: int = 0
    truncated: bool = False

    def __init__(self) -> None:
        import hashlib

        self.digest = hashlib.sha256()
        self.size = 0
        self.truncated = False


def _reader(stream, limit: int, capture: _Capture) -> None:
    while True:
        chunk = stream.read(65536)
        if not chunk:
            return
        remaining = max(0, limit - capture.size)
        take = chunk[:remaining] if remaining else b""
        if take:
            capture.digest.update(take)
            capture.size += len(take)
        if len(chunk) > remaining:
            capture.truncated = True


def _error_result(name: str, error: str, spec: CommandSpec, start: float) -> CommandResult:
    empty = hashlib.sha256(b"").hexdigest()
    return CommandResult(
        name,
        -1,
        empty,
        empty,
        0,
        0,
        False,
        False,
        False,
        int((time.perf_counter() - start) * 1000),
        error,
    )


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    if sys.platform.startswith("win"):
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        except (OSError, AttributeError):
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            return
        except (AttributeError, OSError, ProcessLookupError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _run_allowlisted(
    name: str, workspace: Path, include_output: bool = False
) -> tuple[CommandResult, str | None]:
    start = time.perf_counter()
    spec = ALLOWLIST.get(name)
    if spec is None:
        return _error_result(name, "Command is not allowlisted", CommandSpec(name, []), start), None

    try:
        workspace = Path(workspace)
    except (TypeError, ValueError) as exc:
        return _error_result(name, f"Invalid workspace: {exc}", spec, start), None
    if workspace.is_symlink() or not workspace.exists():
        return _error_result(name, "Workspace missing or linked", spec, start), None
    if not workspace.is_dir():
        return _error_result(name, "Workspace is not a directory", spec, start), None
    try:
        workspace = workspace.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        return _error_result(name, f"Workspace resolution failed: {exc}", spec, start), None

    argv = [str(workspace) if item == "{workspace}" else item for item in spec.argv_template]
    popen_kwargs = {
        "cwd": str(workspace),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "shell": False,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(argv, **popen_kwargs)
    except (OSError, ValueError) as exc:
        return _error_result(name, f"Process start failed: {exc}", spec, start), None

    stdout_capture = _Capture()
    stderr_capture = _Capture()
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []

    def capture_stream(stream, capture: _Capture, chunks: list[bytes]) -> None:
        limit = spec.max_stdout_bytes if stream is proc.stdout else spec.max_stderr_bytes
        while True:
            chunk = stream.read(65536)
            if not chunk:
                return
            remaining = max(0, limit - capture.size)
            take = chunk[:remaining]
            if take:
                capture.digest.update(take)
                capture.size += len(take)
                if include_output:
                    chunks.append(take)
            if len(chunk) > remaining:
                capture.truncated = True

    threads = [
        threading.Thread(
            target=capture_stream,
            args=(proc.stdout, stdout_capture, stdout_chunks),
            daemon=True,
        ),
        threading.Thread(
            target=capture_stream,
            args=(proc.stderr, stderr_capture, stderr_chunks),
            daemon=True,
        ),
    ]
    for thread in threads:
        thread.start()

    timed_out = False
    deadline = time.monotonic() + spec.timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
    if proc.poll() is None:
        timed_out = True
        _terminate_process_tree(proc)

    proc.wait()
    for thread in threads:
        thread.join(timeout=1)
    try:
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()
    except (OSError, AttributeError):
        pass

    duration_ms = int((time.perf_counter() - start) * 1000)
    result = CommandResult(
        name=name,
        returncode=-1 if timed_out else proc.returncode,
        stdout_sha256=stdout_capture.digest.hexdigest(),
        stderr_sha256=stderr_capture.digest.hexdigest(),
        stdout_bytes=stdout_capture.size,
        stderr_bytes=stderr_capture.size,
        stdout_truncated=stdout_capture.truncated,
        stderr_truncated=stderr_capture.truncated,
        timed_out=timed_out,
        duration_ms=duration_ms,
        error="timed out" if timed_out else None,
    )
    output = b"".join(stdout_chunks).decode("utf-8", errors="replace")[:2000] if include_output else None
    return result, output


def run_command(name: str, workspace: Path) -> CommandResult:
    result, _ = _run_allowlisted(name, workspace)
    return result


def run_command_output(name: str, workspace: Path) -> tuple[CommandResult, str | None]:
    return _run_allowlisted(name, workspace, include_output=True)


def run_git_metadata(workspace: Path) -> dict[str, CommandResult]:
    return {name: run_command(name, workspace) for name in (
        "git.is_repo",
        "git.branch",
        "git.status",
        "git.head",
        "git.log5",
    )}
