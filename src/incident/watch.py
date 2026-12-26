"""Ask Alertmanager for alerts and write one report per incident (`uv run incident watch`).

It asks through the Kubernetes API, so the cluster never has to reach this computer.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from incident.config import Settings
from incident.kube import kubectl
from incident.sources import SourceError

BEFORE_ALERT = timedelta(minutes=10)  # an alert fires minutes after the problem starts
STATE_FILE = ".watch.json"


def active_alerts(settings: Settings) -> dict[str, dict]:
    """Firing alerts of our namespace that ask for a report, by a key that is stable while they fire."""
    path = (
        f"/api/v1/namespaces/{settings.alertmanager_namespace}/services/{settings.alertmanager_service}"
        "/proxy/api/v2/alerts?active=true&silenced=false&inhibited=false"
    )
    alerts = json.loads(kubectl(settings, "get", "--raw", path))
    return {
        f"{a['fingerprint']}@{a['startsAt']}": a
        for a in alerts
        if a["labels"].get("namespace") == settings.kube_namespace and a["labels"].get("incident_report") == "true"
    }


def _load(path: Path) -> set[str]:
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return set()


def _save(path: Path, keys: set[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(sorted(keys)), encoding="utf-8")
    temporary.replace(path)


def check(settings: Settings, write_report: Callable[[str], dict]) -> str:
    """One round. An incident lasts until no alert is active; later alerts in it get no new report."""
    path = Path(settings.reports_dir) / STATE_FILE
    known = _load(path)
    alerts = active_alerts(settings)
    message = ""
    if alerts and not known & alerts.keys():
        first = min(datetime.fromisoformat(a["startsAt"]) for a in alerts.values())
        since = (first.astimezone(UTC) - BEFORE_ALERT).strftime("%Y-%m-%dT%H:%M:%SZ")
        result = write_report(since)  # the alerts are saved only after this worked
        names = ", ".join(sorted({a["labels"]["alertname"] for a in alerts.values()}))
        message = f"{names}: " + (f"report written: {result['path']}" if result["path"] else "no errors found, no report")
        if result["warning"]:
            message += f" ({result['warning']})"
        known = set()
    updated = known | alerts.keys() if alerts else set()
    if updated != _load(path):
        _save(path, updated)
    return message


def watch(settings: Settings, write_report: Callable[[str], dict]) -> None:
    print(f"Watching alerts in {settings.kube_namespace} every {settings.watch_seconds} s. Ctrl+C stops.", flush=True)
    last_error = ""
    while True:
        try:
            if message := check(settings, write_report):
                print(f"{datetime.now():%H:%M:%S} {message}", flush=True)
            last_error = ""
        except (SourceError, OSError, ValueError, KeyError) as exc:
            if str(exc) != last_error:  # an outage of the cluster itself shouldn't fill the screen
                print(f"{datetime.now():%H:%M:%S} {exc}; trying again", file=sys.stderr, flush=True)
            last_error = str(exc)
        time.sleep(settings.watch_seconds)
