import json
import subprocess
from datetime import UTC, datetime
from functools import partial

import pytest

from conftest import RecordingModel, no_runbooks
from incident import cli, kube
from incident.config import Settings
from incident.kube import since_time, workload_log
from incident.postmortem import build_report_graph, create_report
from incident.sources import SourceError
from incident.watch import check

SINCE = "2026-12-26T10:00:00Z"
READER = "system:serviceaccount:shop:incident-reader"


def settings(**extra):
    return Settings(_env_file=None, **{"kube_context": "test", "kube_namespace": "shop", "kube_as": READER, **extra})


def pod(name, ready="True", changed="2026-12-26T09:00:00Z", state=None, last=None):
    return {
        "metadata": {"name": name},
        "spec": {"containers": [{"env": [{"name": "PASSWORD", "value": "hunter2"}]}]},
        "status": {
            "conditions": [{"type": "Ready", "status": ready, "lastTransitionTime": changed}],
            "containerStatuses": [{
                "name": "main",
                "state": state or {"running": {"startedAt": "2026-12-26T09:00:00Z"}},
                "lastState": last or {},
            }],
        },
    }


def event(target, reason, message, time, kind="Warning"):
    return {"involvedObject": {"name": target}, "reason": reason, "message": message, "type": kind, "lastTimestamp": time}


class FakeKubectl:
    def __init__(self, pods=None, events=(), logs=None, alerts=()):
        self.pods, self.events, self.logs, self.alerts = pods or {}, list(events), logs or {}, list(alerts)
        self.calls = []

    def __call__(self, args, **kwargs):
        assert not kwargs.get("shell")
        self.calls.append(args)
        assert args[:4] == ["kubectl", "--context=test", "--namespace=shop", f"--as={READER}"]
        verb, rest = args[4], args[5:]
        assert verb in ("get", "logs")
        if verb == "logs":
            text = self.logs.get(rest[-1] + (":previous" if "--previous" in rest else ""))
            if text is None:
                return subprocess.CompletedProcess(args, 1, b"", b"Error from server (BadRequest): not found")
            return subprocess.CompletedProcess(args, 0, text.encode(), b"")
        if rest[0] == "--raw":
            reply = self.alerts
        elif rest[0] == "events":
            reply = {"items": self.events}
        else:
            reply = {"items": self.pods.get(rest[1].removeprefix("--selector=app="), [])}
        return subprocess.CompletedProcess(args, 0, json.dumps(reply).encode(), b"Warning: ignored")


@pytest.fixture
def fake(monkeypatch):
    def install(**kwargs):
        f = FakeKubectl(**kwargs)
        monkeypatch.setattr(kube.subprocess, "run", f)
        return f

    return install


def mongo_outage():
    return {
        "pods": {
            "backend": [pod("backend-1", "False", "2026-12-26T10:05:20Z"), pod("backend-2", "False", "2026-12-26T10:05:25Z")],
            "mongo": [],
        },
        "events": [
            event("mongo-0", "Killing", "Stopping container mongo", "2026-12-26T10:05:00Z", "Normal"),
            event("backend-1", "Unhealthy", "Readiness probe failed: statuscode: 503", "2026-12-26T10:05:20Z"),
            event("redis-0", "BackOff", "not about these workloads", "2026-12-26T10:05:20Z"),
            event("backend-1", "Failed", "too old", "2026-12-26T09:00:00Z"),
        ],
        "logs": {"backend-1": "2026-12-26T10:05:10.123456789Z Error in login controller buffering timed out\n", "backend-2": ""},
    }


def test_stopped_database_is_named_first(fake, tmp_path):
    fake(**mongo_outage())
    s = settings(reports_dir=str(tmp_path))
    graph = build_report_graph(
        RecordingModel("SUMMARY: s\nCAUSE: c"), s, no_runbooks, partial(workload_log, s)
    )
    result = create_report(graph, ["backend", "mongo"], SINCE)
    text = open(result["path"], encoding="utf-8").read()
    assert text.startswith("# Incident: mongo, 2026-12-26 10:05 UTC")
    assert "no pods are running for mongo" in text and "0 of 2 backend pods are ready" in text
    assert "buffering timed out" in text
    assert "not about these" not in text and "too old" not in text and "hunter2" not in text


def test_autoscaler_warning_is_not_the_cause(fake, tmp_path):
    """From the first EKS drill: this event came before the outage and gave the report the wrong name."""
    outage = mongo_outage()
    hpa = event("backend", "FailedGetResourceMetric", "failed to get cpu utilization: no metrics", "2026-12-26T10:03:00Z")
    hpa["involvedObject"]["kind"] = "HorizontalPodAutoscaler"
    outage["events"].append(hpa)
    fake(**outage)
    s = settings(reports_dir=str(tmp_path))
    graph = build_report_graph(RecordingModel("SUMMARY: s\nCAUSE: c"), s, no_runbooks, partial(workload_log, s))
    text = open(create_report(graph, ["backend", "mongo"], SINCE)["path"], encoding="utf-8").read()
    assert text.startswith("# Incident: mongo, 2026-12-26 10:05 UTC")


def test_healthy_workload_has_no_errors(fake):
    fake(pods={"mongo": [pod("mongo-0")]}, logs={"mongo-0": "2026-12-26T10:01:00Z ready\n"})
    log = workload_log(settings(), "mongo", SINCE)
    assert log.lines == ["ready"] and log.finished is None


def test_crashed_container_uses_previous_log(fake):
    last = {"terminated": {"reason": "OOMKilled", "exitCode": 137, "finishedAt": "2026-12-26T10:02:00Z"}}
    crashed = pod("mongo-0", "False", state={"waiting": {"reason": "CrashLoopBackOff"}}, last=last)
    f = fake(pods={"mongo": [crashed]}, logs={"mongo-0:previous": "2026-12-26T10:01:59Z out of memory\n"})
    log = workload_log(settings(), "mongo", SINCE)
    assert "ERROR: container mongo stopped: OOMKilled, exit code 137" in log.lines and "out of memory" in log.lines
    assert [c for c in f.calls if c[4] == "logs"][0][5] == "--previous"  # a waiting container has no current log


@pytest.mark.parametrize("name", ["", "--all", "a b", "a;rm", "mongo,app=x", "Mongo"])
def test_bad_names_run_nothing(fake, name):
    f = fake()
    with pytest.raises(SourceError):
        workload_log(settings(), name)
    assert f.calls == []


def test_context_is_required(fake):
    f = fake()
    with pytest.raises(SourceError, match="KUBE_CONTEXT"):
        workload_log(settings(kube_context=""), "mongo")
    assert f.calls == []


def test_since():
    now = datetime(2026, 12, 26, 12, tzinfo=UTC)
    assert since_time("1h30m", now) == datetime(2026, 12, 26, 10, 30, tzinfo=UTC)
    assert since_time("2026-12-26T10:00:00", now) == datetime(2026, 12, 26, 10, tzinfo=UTC)
    assert since_time(None, now) is None
    with pytest.raises(SourceError):
        since_time("yesterday", now)


def alert(name, start="2026-12-26T10:07:00.000Z", **labels):
    return {"fingerprint": name, "startsAt": start,
            "labels": {"alertname": name, "namespace": "shop", "incident_report": "true", **labels}}


def test_one_report_per_incident(fake, tmp_path):
    f = fake()
    s = settings(reports_dir=str(tmp_path))
    reports = []

    def write(since):
        reports.append(since)
        return {"path": "r.md", "warning": ""}

    def round_with(*alerts):
        f.alerts = list(alerts)
        return check(s, write)

    assert round_with() == "" and reports == []
    assert round_with(alert("X", namespace="other"), alert("Y", incident_report="false")) == "" and reports == []
    assert "NotReady: report written: r.md" == round_with(alert("NotReady"))
    assert reports == ["2026-12-26T09:57:00Z"]  # 10 minutes before the alert
    round_with(alert("NotReady"))  # still firing; the state is on disk, so a restart is the same
    round_with(alert("NotReady"), alert("Down", "2026-12-26T10:09:00Z"))
    round_with(alert("Down", "2026-12-26T10:09:00Z"))  # the first alert ended, the incident goes on
    assert len(reports) == 1
    round_with()
    round_with(alert("NotReady", "2026-12-26T11:00:00Z"))
    assert len(reports) == 2


def test_failed_report_is_tried_again(fake, tmp_path):
    fake(alerts=[alert("NotReady")])
    s = settings(reports_dir=str(tmp_path))

    def fail(since):
        raise SourceError("cluster gone")

    with pytest.raises(SourceError):
        check(s, fail)
    assert "report written" in check(s, lambda since: {"path": "r.md", "warning": ""})


def test_watch_needs_settings(monkeypatch):
    monkeypatch.setattr(cli, "Settings", lambda: settings(kube_context=""))
    with pytest.raises(SystemExit, match="KUBE_CONTEXT"):
        cli.main(["watch"])
