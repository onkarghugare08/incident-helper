import pytest

from conftest import FIXTURES, RecordingModel, no_runbooks
from incident import cli
from incident.graph import build_graph


def test_cli_prints_report(monkeypatch, capsys):
    monkeypatch.setattr(cli, "build_graph", lambda settings: build_graph(llm=RecordingModel("cause"), retriever=no_runbooks))
    cli.main(["analyze", str(FIXTURES / "k8s_pod.log")])
    out = capsys.readouterr().out
    assert "Incident report: k8s_pod.log" in out and "[FATAL]" in out and "cause" in out


def test_cli_missing_file():
    with pytest.raises(SystemExit, match="File not found"):
        cli.main(["analyze", "no-such-file.log"])
