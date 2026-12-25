"""Read logs from a Docker container. Read-only: `docker ps`, `docker inspect`, `docker logs`.

Every command is a fixed argument list, run without a shell, on a container the user names.
"""

from __future__ import annotations

import re
import subprocess
import threading
from dataclasses import dataclass
from datetime import UTC, datetime

from incident.redact import mask_secrets

MAX_BYTES = 50 * 1024 * 1024
TIMEOUT = 30  # seconds per docker command
DEFAULT_TAIL = 5000
MAX_TAIL = 100_000

NAME_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
SINCE_RE = re.compile(
    r"(?:\d+[hms]){1,3}"  # 30m, 1h30m
    r"|\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?"  # ISO time
)
# Only state fields: the full inspect output has environment variables, often with passwords
TIMES_FORMAT = "{{.State.StartedAt}}|{{.State.FinishedAt}}"
STATE_FORMAT = "{{.State.Status}}|{{.State.ExitCode}}|{{.State.OOMKilled}}|{{.State.Error}}"
STOPPED_BY_USER = {130, 143}  # Ctrl+C and `docker stop` (SIGTERM): not a failure


class SourceError(Exception):
    """The log can't be read; the message is shown to the user as it is."""


def _docker(*args: str) -> tuple[int, str]:
    """Run one docker command; returns (exit code, stdout and stderr together)."""
    try:
        process = subprocess.Popen(
            ["docker", *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
    except FileNotFoundError as exc:
        raise SourceError("Docker is not installed (no `docker` command found).") from exc

    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        process.kill()

    timer = threading.Timer(TIMEOUT, stop)
    timer.start()
    try:
        data = process.stdout.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            process.kill()
        code = process.wait()
    finally:
        timer.cancel()
        process.stdout.close()
    if len(data) > MAX_BYTES:
        raise SourceError("The log is larger than 50 MB; use a smaller --tail or --since.")
    if timed_out.is_set():
        raise SourceError(f"Docker did not answer within {TIMEOUT} s.")
    return code, data.decode("utf-8", errors="replace")


def _failure(output: str) -> SourceError:
    if re.search(r"cannot connect to the docker|failed to connect|error during connect", output, re.I):
        return SourceError("Docker is not running. Start Docker Desktop and try again.")
    lines = mask_secrets(output).strip().splitlines()
    return SourceError(f"Docker error: {lines[-1][:300] if lines else 'unknown'}")


def list_containers() -> list[tuple[str, str, str]]:
    """(name, image, status) of all containers, stopped ones included."""
    code, output = _docker("ps", "-a", "--format", "{{.Names}}|{{.Image}}|{{.Status}}")
    if code:
        raise _failure(output)
    rows = [line.split("|", 2) for line in output.splitlines()]
    return [(row[0], row[1], row[2]) for row in rows if len(row) == 3]


def container_state(name: str) -> str:
    """One line when the container has failed, otherwise ''."""
    code, output = _docker("inspect", "--type", "container", "--format", STATE_FORMAT, name)
    if code:
        if "no such container" in output.lower():
            names = ", ".join(row[0] for row in list_containers()) or "none"
            raise SourceError(f"No such container: {name}. Available: {names}")
        raise _failure(output)
    parts = output.strip().split("|", 3)
    if len(parts) != 4 or not parts[1].lstrip("-").isdigit():
        raise _failure(output)
    status, exit_code, oom, error = parts[0], int(parts[1]), parts[2] == "true", parts[3]
    if not (oom or error or (exit_code and exit_code not in STOPPED_BY_USER)):
        return ""
    line = f"Container state: {status}, exit code {exit_code}"
    if oom:
        line += ", OOMKilled"
    if error:
        line += f", error: {' '.join(error.split())}"
    return line


def _check(name: str, since: str | None, tail: int) -> None:
    if not NAME_RE.fullmatch(name):
        raise SourceError(f"Not a valid container name: {name!r}")
    if since is not None and not SINCE_RE.fullmatch(since):
        raise SourceError(f"--since must look like 30m, 2h or 2026-12-25T10:00:00, not {since!r}")
    if not 1 <= tail <= MAX_TAIL:
        raise SourceError(f"--tail must be between 1 and {MAX_TAIL}")


def _read(name: str, since: str | None, tail: int, *options: str) -> str:
    args = ["logs", *options, "--tail", str(tail)]
    if since is not None:
        args += ["--since", since]
    code, output = _docker(*args, name)
    if code:
        raise _failure(output)
    return output


def docker_logs(name: str, since: str | None = None, tail: int = DEFAULT_TAIL) -> str:
    """The container's log, with a state line on top when the container has failed."""
    _check(name, since, tail)
    state = container_state(name)
    output = _read(name, since, tail)
    if not output.strip() and not state:
        raise SourceError(f"No log lines in {name}" + (f" since {since}." if since else "."))
    # the empty line keeps the state from being joined with the first log line (D12)
    return f"{state}\n\n{output}" if state else output


@dataclass
class ContainerLog:
    name: str
    lines: list[str]
    times: list[datetime]  # UTC, one per line
    started: datetime | None
    finished: datetime | None  # the last stop; None when it never stopped
    state: str  # container_state()


def parse_time(text: str) -> datetime | None:
    """Docker's UTC times: '2026-12-25T10:00:00.123456789Z'. Year 1 means 'never'."""
    found = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?Z", text.strip())
    if not found or text.startswith("0001"):
        return None
    return datetime.fromisoformat(found[1] + (found[2] or "")[:7]).replace(tzinfo=UTC)


def timed_logs(name: str, since: str | None = None, tail: int = DEFAULT_TAIL) -> ContainerLog:
    """The log with Docker's own timestamps, for containers that don't write any."""
    _check(name, since, tail)
    state = container_state(name)
    code, output = _docker("inspect", "--type", "container", "--format", TIMES_FORMAT, name)
    if code:
        raise _failure(output)
    started, _, finished = output.strip().partition("|")

    rows: list[tuple[datetime, str]] = []
    for line in _read(name, since, tail, "--timestamps").split("\n"):
        stamp, _, text = line.partition(" ")
        time = parse_time(stamp)
        if time:
            rows.append((time, " ".join(text.splitlines())))
    rows.sort(key=lambda row: row[0])  # puts stdout and stderr in the right order
    return ContainerLog(
        name, [r[1] for r in rows], [r[0] for r in rows], parse_time(started), parse_time(finished), state
    )
