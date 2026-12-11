"""Execute commands declared by a repository and capture their evidence."""

from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import time
import os
import signal


@dataclass(frozen=True)
class CommandResult:
    command: str
    cwd: str
    exit_code: int | None
    stdout: str
    stderr: str
    started_at: str
    ended_at: str
    duration_ms: int
    timed_out: bool
    verdict: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _stop_process_tree(process: subprocess.Popen) -> None:
    if os.name == 'posix':
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        try:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                           capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
    process.wait(timeout=5)


def run_command(command: str, cwd: Path, timeout_seconds: float = 60.0) -> CommandResult:
    """Run one declared command with a hard timeout and captured streams."""
    started = datetime.now(timezone.utc)
    start_clock = time.monotonic()
    process = subprocess.Popen(
            command,
            cwd=cwd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=os.name == 'posix',
        )
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
        exit_code = process.returncode
        timed_out = False
    except subprocess.TimeoutExpired as error:
        _stop_process_tree(process)
        exit_code = None
        try:
            stdout, stderr = process.communicate(timeout=1)
        except subprocess.TimeoutExpired:
            stdout = _as_text(error.stdout)
            stderr = _as_text(error.stderr)
        timed_out = True
    except BaseException:
        _stop_process_tree(process)
        raise

    ended = datetime.now(timezone.utc)
    duration_ms = int((time.monotonic() - start_clock) * 1000)
    return CommandResult(
        command=command,
        cwd=str(cwd),
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        started_at=started.isoformat(),
        ended_at=ended.isoformat(),
        duration_ms=duration_ms,
        timed_out=timed_out,
        verdict="TIMEOUT" if timed_out else ("PASS" if exit_code == 0 else "FAIL"),
    )


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    return value.decode(errors="replace") if isinstance(value, bytes) else value
