from datetime import UTC, datetime, timedelta

import pytest

from conftest import RecordingModel, fixture_text, no_runbooks
from incident import cli, sources
from incident.config import Settings
from incident.parser import analyze_text
from incident.postmortem import build_report_graph, create_report, fix_checklist, parse_draft, save_report
from incident.runbooks import Match
from incident.sources import ContainerLog, parse_time, timed_logs

T0 = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
FIX = "1. Start it with `docker start db`.\n2. Check `/health`."
NODE_ERROR = """Error fetching products MongoServerSelectionError: getaddrinfo ENOTFOUND mongo
    at Topology.selectServer (/app/topology.js:327:38)
    at async startServer (/app/server.js:40:5) {
  reason: TopologyDescription {
    type: 'Unknown',
  },
  [cause]: MongoNetworkError: getaddrinfo ENOTFOUND mongo
      at Socket.<anonymous> (/app/connection.js:1:1) {
    [cause]: Error: getaddrinfo ENOTFOUND mongo
  }
}
""".splitlines()


def access(status, path="/products/"):
    return f'172.18.0.1 - - [x] "GET {path} HTTP/1.1" {status} 157 "-" "curl"'


def log(name, rows, **state):
    """rows: (seconds after T0, line)"""
    return ContainerLog(
        name, [r[1] for r in rows], [T0 + timedelta(seconds=r[0]) for r in rows],
        state.get("started"), state.get("finished"), state.get("state", ""),
    )


LOGS = {
    "web": log("web", [(0, access(200)), (20, access(500)), (80, access(500)), (90, access(200, "/")), (95, access(200))]),
    "api": log("api", [(0, "Server is running"), *[(20, x) for x in NODE_ERROR], *[(80, x) for x in NODE_ERROR]]),
    "db": log("db", [(0, "ready")], finished=T0 + timedelta(seconds=10), started=T0 + timedelta(seconds=85)),
}


def report(tmp_path, logs=LOGS, model=None, retriever=None):
    model = model or RecordingModel("SUMMARY: The shop failed.\nCAUSE: The database stopped.")
    graph = build_report_graph(
        llm=model, settings=Settings(reports_dir=str(tmp_path)), retriever=retriever or no_runbooks,
        reader=lambda name, since, tail: logs[name],
    )
    result = create_report(graph, list(logs))
    text = open(result["path"], encoding="utf-8").read() if result["path"] else ""
    return result, text


def test_report_facts_come_from_the_logs(tmp_path):
    match = Match("db.md", "DB", "Symptoms", 0.2, "Fix: " + FIX, FIX)
    _, text = report(tmp_path, retriever=lambda q: [match] * len(q))
    assert "2 of 5 in the web access log (HTTP 5xx), 10:00:20 to 10:01:20" in text
    assert "**Duration (first to last error):** 1 min 0 s" in text
    assert "The shop failed." in text and "The database stopped." in text and "AI draft" in text
    assert "- [ ] Start it with `docker start db`.\n- [ ] Check `/health`." in text
    order = ["**db** container stopped", "**api** first error", "**api** last of 2", "**db** container started", "**web** failed requests work again"]
    positions = [text.index(x) for x in order]
    assert positions == sorted(positions)
    assert "10:01:35 **web** failed requests work again" in text  # "/" at 90 s never failed


def test_node_error_with_causes_is_one_event():
    issues, stats = analyze_text("\n".join([*NODE_ERROR, "Server is running", *NODE_ERROR]))
    assert stats["groups"] == 1 and issues[0].count == 2
    assert issues[0].detail == "Error: getaddrinfo ENOTFOUND mongo"
    assert issues[0].context[0].startswith("at Topology.selectServer")


def test_mongodb_json_log():
    line = '{{"t":{{"$date":"2026-12-25T10:00:0{}.000+00:00"}},"s":"{}","c":"STORAGE","ctx":"x","msg":"{}","attr":{{"error":"disk full"}}}}'
    issues, _ = analyze_text("\n".join([line.format(1, "I", "ok"), line.format(2, "E", "Write failed"), line.format(3, "F", "Aborting")]))
    assert [(i.severity, i.example) for i in issues] == [
        ("FATAL", "FATAL STORAGE: Aborting (disk full)"), ("ERROR", "ERROR STORAGE: Write failed (disk full)"),
    ]
    assert issues[0].first_seen == "2026-12-25T10:00:03.000+00:00"


def test_model_down_still_writes_the_report(tmp_path):
    result, text = report(tmp_path, model=RecordingModel(error=ConnectionError("down")))
    assert "## Summary\n\nTODO" in text and "## Likely cause\n\nTODO" in text
    assert "2 of 5" in text and "AI draft unavailable (ConnectionError)" in result["warning"]


def test_failed_container_without_log_lines(tmp_path):
    dead = log("dead", [(0, "INFO start")], finished=T0 + timedelta(seconds=5), state="Container state: exited, exit code 137, OOMKilled")
    result, text = report(tmp_path, {"dead": dead})
    assert "**FATAL** x1: `Container state: exited, exit code 137, OOMKilled`" in text
    assert result["path"].endswith("2026-12-25-1000-dead.md")


def test_no_errors_writes_nothing(tmp_path):
    model = RecordingModel()
    result, _ = report(tmp_path, {"db": log("db", [(0, "ready"), (1, "WARN slow")])}, model)
    assert result["path"] == "" and model.calls == [] and list(tmp_path.iterdir()) == []


def test_secrets_never_reach_the_report_or_model(tmp_path):
    key = ["-----BEGIN PRIVATE KEY-----", "MIIabc", "-----END PRIVATE KEY-----"]
    rows = [(1, "ERROR key"), *[(2, k) for k in key], (30, "ERROR login password=hunter2xyz")]
    model = RecordingModel("SUMMARY: password=hunter2xyz leaked.\nCAUSE: x")
    _, text = report(tmp_path, {"api": log("api", rows)}, model)
    assert "hunter2xyz" not in text and "MIIabc" not in text
    assert "hunter2xyz" not in model.calls[0][1].content
    assert "10:00:30 **api** first error: `ERROR login" in text  # masking keeps lines and times aligned


def test_existing_report_is_never_overwritten(tmp_path):
    names = [save_report(str(k), tmp_path, "a").name for k in range(3)]
    assert names == ["a.md", "a-2.md", "a-3.md"] and (tmp_path / "a.md").read_text() == "0"


def test_draft_and_checklist_parsing():
    assert parse_draft("**SUMMARY:** a\nb\n\n**CAUSE:** c") == ("a b", "c")
    assert parse_draft("just text") == ("just text", "TODO") and parse_draft("SUMMARY: a") == ("a", "TODO") and parse_draft("") == ("TODO", "TODO")
    assert fix_checklist("1. one\ntwo\n2. three") == ["- [ ] one", "  two", "- [ ] three"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("2026-12-25T10:00:00.123456789Z", T0.replace(microsecond=123456)),
        ("2026-12-25T10:00:00Z", T0), ("0001-01-01T00:00:00Z", None), ("nonsense", None),
    ],
)
def test_parse_time(text, expected):
    assert parse_time(text) == expected


def test_timed_logs_sorts_streams_and_strips_the_prefix(monkeypatch):
    def docker(*args):
        if args[0] == "logs":
            assert args == ("logs", "--timestamps", "--tail", "50", "--since", "1h", "app")
            return 0, "2026-12-25T10:00:02.000000000Z     at frame\n2026-12-25T10:00:01.000000000Z ERROR x\r\n"
        return 0, "exited|0|false|" if args[4] == sources.STATE_FORMAT else "2026-12-25T10:00:00Z|0001-01-01T00:00:00Z\n"

    monkeypatch.setattr(sources, "_docker", docker)
    result = timed_logs("app", "1h", 50)
    assert result.lines == ["ERROR x", "    at frame"]
    assert result.started == T0 and result.finished is None and result.state == ""


def test_real_trendify_outage(monkeypatch, tmp_path):
    """Logs of the outage of 2026-12-25; the outage script saw 31 of 58 requests fail."""
    stop_start = {"mongo": "2026-12-25T07:13:55.7Z|2026-12-25T07:11:55.2Z"}

    def docker(*args):
        part = args[-1].removeprefix("mern-")
        if args[0] == "logs":
            return 0, fixture_text(f"trendify_{part}.log")
        never = "2026-12-25T07:11:20Z|0001-01-01T00:00:00Z"
        return 0, "running|0|false|" if args[4] == sources.STATE_FORMAT else stop_start.get(part, never)

    monkeypatch.setattr(sources, "_docker", docker)
    graph = build_report_graph(
        llm=RecordingModel(), settings=Settings(reports_dir=str(tmp_path)), retriever=no_runbooks
    )
    result = create_report(graph, ["mern-frontend", "mern-backend", "mern-mongo"])
    assert result["path"].endswith("2026-12-25-0712-mern-backend.md")
    requests = result["requests"][0]
    assert (requests.failed, requests.total) == (31, 58)
    events = [(e.container, e.text.split(":")[0]) for e in result["timeline"]]
    order = [("mern-mongo", "container stopped"), ("mern-backend", "first error"), ("mern-mongo", "container started"), ("mern-frontend", "failed requests work again")]
    assert [e for e in events if e in order] == order
    assert not any("25/Dec/2026" in e.text for e in result["timeline"])
    backend = result["issues"]["mern-backend"]
    assert len(backend) == 1 and backend[0].detail == "Error: getaddrinfo ENOTFOUND mongo"


def test_cli_report(monkeypatch, capsys):
    seen = []

    def fake(graph, containers, since, tail):
        seen.append((containers, since, tail))
        return {"path": "" if since else "reports/x.md", "warning": ""}

    monkeypatch.setattr(cli, "build_report_graph", lambda: None)
    monkeypatch.setattr(cli, "create_report", fake)
    cli.main(["report", "a", "b"])
    cli.main(["report", "a", "--since", "30m", "--tail", "9"])
    assert seen == [(["a", "b"], None, 5000), (["a"], "30m", 9)]
    out = capsys.readouterr().out
    assert "Report written: reports/x.md" in out and "no report written" in out
