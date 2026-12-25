import pytest

from conftest import RecordingModel, fixture_text, ollama_ready, no_runbooks
from incident.graph import SYSTEM_PROMPT, analyze, build_graph, issues_prompt
from incident.parser import analyze_text
from incident.report import to_text


def test_explains_top_issues(model):
    result = analyze(build_graph(llm=model, retriever=no_runbooks), fixture_text("k8s_pod.log"), "k8s_pod.log")
    assert result["explanation"] == "Likely cause: test."
    system, human = model.calls[0]
    assert system.content == SYSTEM_PROMPT
    assert "OOMKilled" in human.content and "Issue 3:" in human.content and "Issue 4:" not in human.content


def test_healthy_log_skips_model(model):
    result = analyze(build_graph(llm=model, retriever=no_runbooks), fixture_text("healthy.log"), "healthy.log")
    assert model.calls == [] and result["explanation"] == ""
    assert "No errors found." in to_text(result)


def test_model_down_keeps_report():
    down = RecordingModel(error=ConnectionError("Ollama not running"))
    result = analyze(build_graph(llm=down, retriever=no_runbooks), fixture_text("python_app.log"), "python_app.log")
    assert "AI explanation unavailable" in result["explanation"]
    assert len(result["issues"]) == 3


def test_prompt_is_capped():
    long_line = "ERROR " + "x" * 5000
    issues, _ = analyze_text("\n".join(f"{long_line} {chr(97 + k)}" for k in range(3)))
    assert len(issues_prompt("big.log", issues, 1500)) <= 1500


def test_secrets_never_reach_model_or_report(model):
    result = analyze(build_graph(llm=model, retriever=no_runbooks), fixture_text("secrets.log"), "secrets.log")
    sent = model.calls[0][1].content
    report = to_text(result)
    for secret in ["AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI", "SuperSecret123", "eyJhbGci", "hunter2xyz"]:
        assert secret not in sent and secret not in report


@pytest.mark.skipif(not ollama_ready(), reason="Ollama with qwen2.5:1.5b is not running")
def test_live_ollama():
    result = analyze(build_graph(retriever=no_runbooks), fixture_text("k8s_pod.log"), "k8s_pod.log")
    assert result["explanation"] and "unavailable" not in result["explanation"]
