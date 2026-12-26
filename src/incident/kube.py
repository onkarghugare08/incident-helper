"""Read a workload's state, events and logs from Kubernetes. Read-only: `kubectl get`, `kubectl logs`.

Every command is a fixed argument list, run without a shell. The context must be set (KUBE_CONTEXT),
because kubectl's own current context may be another, real cluster.
"""

from __future__ import annotations

import json
import re
import subprocess
from datetime import UTC, datetime, timedelta
from typing import Any

from incident.config import Settings
from incident.redact import mask_secrets
from incident.sources import DEFAULT_TAIL, MAX_TAIL, SINCE_RE, STOPPED_BY_USER, ContainerLog, SourceError, parse_time

TIMEOUT = 30  # seconds per kubectl command
MAX_PODS = 6
MAX_LOG_BYTES = 5 * 1024 * 1024  # per container
WORKLOAD_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?")
UNITS = {"h": 3600, "m": 60, "s": 1}


def kubectl(settings: Settings, *args: str) -> str:
    if not settings.kube_context:
        raise SourceError("KUBE_CONTEXT is not set. Name the cluster to read; there is no default.")
    command = ["kubectl", f"--context={settings.kube_context}", f"--namespace={settings.kube_namespace}"]
    if settings.kube_as:
        command.append(f"--as={settings.kube_as}")
    try:
        done = subprocess.run([*command, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT)
    except FileNotFoundError as exc:
        raise SourceError("kubectl is not installed.") from exc
    except subprocess.TimeoutExpired as exc:
        raise SourceError(f"kubectl did not answer within {TIMEOUT} s.") from exc
    if done.returncode:
        lines = mask_secrets(done.stderr.decode("utf-8", errors="replace")).strip().splitlines()
        raise SourceError(f"kubectl error: {lines[-1][:300] if lines else 'unknown'}")
    return done.stdout.decode("utf-8", errors="replace")


def since_time(since: str | None, now: datetime) -> datetime | None:
    """'30m' or an ISO time (UTC when it names no zone)."""
    if since is None:
        return None
    if not SINCE_RE.fullmatch(since):
        raise SourceError(f"--since must look like 30m, 2h or 2026-12-25T10:00:00, not {since!r}")
    if since[-1] in UNITS:
        return now - timedelta(seconds=sum(int(n) * UNITS[u] for n, u in re.findall(r"(\d+)([hms])", since)))
    time = datetime.fromisoformat(since)
    return time if time.tzinfo else time.replace(tzinfo=UTC)


def _event_time(event: dict) -> datetime | None:
    series = event.get("series") or {}
    for value in (series.get("lastObservedTime"), event.get("lastTimestamp"), event.get("eventTime")):
        if value and (time := parse_time(value)):
            return time
    return None


def _ready_condition(pod: dict) -> dict:
    return next((c for c in pod["status"].get("conditions", []) if c["type"] == "Ready"), {})


def _log_rows(text: str) -> list[tuple[datetime, str]]:
    rows = []
    for line in text.split("\n"):
        stamp, _, rest = line.partition(" ")
        if time := parse_time(stamp):
            rows.append((time, " ".join(rest.splitlines())))
    return rows


def workload_log(
    settings: Settings, name: str, since: str | None = None, tail: int = DEFAULT_TAIL
) -> ContainerLog:
    """Logs of all pods with the label app=<name>, plus what Kubernetes knows about them.

    A workload that is down often logs nothing, so missing and unready pods become error lines.
    """
    if not WORKLOAD_RE.fullmatch(name):
        raise SourceError(f"Not a valid workload name: {name!r}")
    if not 1 <= tail <= MAX_TAIL:
        raise SourceError(f"--tail must be between 1 and {MAX_TAIL}")
    now = datetime.now(UTC)
    start = since_time(since, now)
    pods: list[dict[str, Any]] = json.loads(kubectl(settings, "get", "pods", f"--selector=app={name}", "--output=json"))["items"]
    events = json.loads(kubectl(settings, "get", "events", "--output=json"))["items"]

    rows: list[tuple[datetime, str]] = []
    started: datetime | None = None
    finished: datetime | None = None

    for event in events:
        target = event["involvedObject"].get("name", "")
        time = _event_time(event)
        if not time or (start and time < start) or not (target == name or target.startswith(f"{name}-")):
            continue
        if event.get("reason") == "Killing" and not pods:
            finished = max(finished or time, time)
        if event.get("type") == "Warning":
            # A failed health check is a symptom, and an autoscaler without metrics (normal just after a
            # start) stops nothing. The other warnings can be the cause.
            harmless = event.get("reason") == "Unhealthy" or event["involvedObject"].get("kind") == "HorizontalPodAutoscaler"
            level = "WARN" if harmless else "ERROR"
            message = " ".join(event.get("message", "").split())
            rows.append((time, f"{level} Kubernetes event {event.get('reason')}: {message}"))

    if not pods:
        rows.append((finished or now, f"ERROR: no pods are running for {name}"))
    else:
        unready = [p for p in pods if _ready_condition(p).get("status") != "True"]
        if len(unready) == len(pods):
            changed = [t for p in unready if (t := parse_time(_ready_condition(p).get("lastTransitionTime") or ""))]
            rows.append((max(changed, default=now), f"ERROR: 0 of {len(pods)} {name} pods are ready"))

    for pod in pods[:MAX_PODS]:
        for status in pod["status"].get("containerStatuses", []):
            running = status.get("state", {}).get("running") or {}
            if time := parse_time(running.get("startedAt") or ""):
                started = max(started or time, time)
            ended = [s["terminated"] for key in ("state", "lastState") if (s := status.get(key) or {}).get("terminated")]
            for end in ended:
                time, code = parse_time(end.get("finishedAt") or ""), end.get("exitCode", 0)
                if time and (not start or time >= start) and code and code not in STOPPED_BY_USER:
                    finished = max(finished or time, time)
                    rows.append((time, f"ERROR: container {name} stopped: {end.get('reason', '')}, exit code {code}"))

            options = ["--timestamps", f"--tail={tail}", f"--limit-bytes={MAX_LOG_BYTES}"]
            if start:
                options.append(f"--since-time={start.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}")
            target = [f"--container={status['name']}", pod["metadata"]["name"]]
            if running or status.get("state", {}).get("terminated"):
                rows += _log_rows(kubectl(settings, "logs", *options, *target))
            if (status.get("lastState") or {}).get("terminated"):
                try:
                    rows += _log_rows(kubectl(settings, "logs", "--previous", *options, *target))
                except SourceError:
                    pass  # Kubernetes may already have deleted the previous container's log

    rows.sort(key=lambda row: row[0])
    return ContainerLog(name, [r[1] for r in rows], [r[0] for r in rows], started, finished, "")
