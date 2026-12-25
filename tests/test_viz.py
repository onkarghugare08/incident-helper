from incident.viz import DOCS_FILE, REPORT_DOCS_FILE, render_docs, render_report_docs


def test_diagram_has_nodes():
    text = render_docs()
    for node in ("parse", "retrieve", "explain", "__start__", "__end__"):
        assert node in text


def test_docs_graph_is_fresh():
    assert DOCS_FILE.exists(), "run `uv run incident-graph`"
    assert DOCS_FILE.read_text(encoding="utf-8") == render_docs(), "docs/graph.md is stale: run `uv run incident-graph`"


def test_report_graph_is_fresh():
    text = render_report_docs()
    assert all(node in text for node in ("collect", "retrieve", "draft", "write"))
    assert REPORT_DOCS_FILE.read_text(encoding="utf-8") == text, "stale: run `uv run incident-graph`"
