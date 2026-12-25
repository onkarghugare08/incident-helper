from incident.viz import DOCS_FILE, render_docs


def test_diagram_has_nodes():
    text = render_docs()
    for node in ("parse", "retrieve", "explain", "__start__", "__end__"):
        assert node in text


def test_docs_graph_is_fresh():
    assert DOCS_FILE.exists(), "run `uv run incident-graph`"
    assert DOCS_FILE.read_text(encoding="utf-8") == render_docs(), "docs/graph.md is stale: run `uv run incident-graph`"
