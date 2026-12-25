import re
import time

import pytest

from conftest import FIXTURES, RecordingModel, fixture_text, ollama_ready
from incident import runbooks
from incident.config import Settings
from incident.eval import RUNBOOK_CASES, read_sample
from incident.graph import RUNBOOK_RULE, SYSTEM_PROMPT, analyze, build_graph, runbooks_prompt
from incident.parser import analyze_text
from incident.report import to_json, to_text
from incident.runbooks import Match, RunbooksUnavailable, chunk_markdown, ingest, load_chunks, search

EXAMPLES = FIXTURES.parents[1] / "runbooks"
VOCABULARY = ["postgres", "refused", "nginx", "upstream", "oomkilled", "memory", "npm", "package", "disk"]


class FakeEmbeddings:
    """Bag of words over a tiny vocabulary; the last value avoids zero vectors."""

    def __init__(self):
        self.embedded: list[str] = []

    def embed_documents(self, texts):
        self.embedded += texts
        return [
            [float(len(re.findall(w, t.lower()))) for w in VOCABULARY] + [0.1] for t in texts
        ]


class FakeCollection:
    """The part of a Chroma collection that the app uses, in memory."""

    def __init__(self):
        self.rows: dict[str, tuple] = {}

    def get(self, where=None, include=()):
        rows = {k: r for k, r in self.rows.items() if not where or r[2]["file"] == where["file"]}
        return {
            "ids": list(rows),
            "documents": [r[1] for r in rows.values()],
            "metadatas": [r[2] for r in rows.values()],
        }

    def add(self, ids, embeddings, documents, metadatas):
        self.rows.update(zip(ids, zip(embeddings, documents, metadatas), strict=True))

    def delete(self, ids):
        for k in ids:
            del self.rows[k]

    def query(self, query_embeddings, n_results, include):
        def distance(a, b):
            dot = sum(x * y for x, y in zip(a, b))
            return 1 - dot / (sum(x * x for x in a) * sum(y * y for y in b)) ** 0.5

        out = {"documents": [], "metadatas": [], "distances": []}
        for q in query_embeddings:
            best = sorted(((distance(q, r[0]), r[1], r[2]) for r in self.rows.values()), key=lambda x: x[0])
            best = best[:n_results]
            out["distances"].append([b[0] for b in best])
            out["documents"].append([b[1] for b in best])
            out["metadatas"].append([b[2] for b in best])
        return out


def test_chunks_follow_headings():
    text = "# DB down\nintro\n## Symptoms\nrefused\n## Fix\n```\n## not a heading\nmake x\n```\n"
    chunks = chunk_markdown(text, "db.md")
    assert [(c.title, c.section) for c in chunks] == [
        ("DB down", "Overview"), ("DB down", "Symptoms"), ("DB down", "Fix"),
    ]
    assert "## not a heading" in chunks[2].text


def test_long_section_is_split_without_loss():
    lines = [f"{k}. step number {k}" for k in range(200)]
    chunks = chunk_markdown("# T\n## Fix\n" + "\n".join(lines) + "\n" + "x" * 2000, "a.md")
    assert all(len(c.text) <= runbooks.MAX_CHUNK for c in chunks)
    assert [c.part for c in chunks] == list(range(1, len(chunks) + 1))
    joined = "\n".join(c.text for c in chunks)
    assert all(line in joined for line in lines) and joined.count("x") == 2000


def test_ids_are_stable_and_depend_on_model():
    text = "# T\n## Fix\ndo it"
    first = chunk_markdown(text, "a.md", "m1")[0].id
    assert first == chunk_markdown(text, "a.md", "m1")[0].id
    assert first != chunk_markdown(text, "a.md", "m2")[0].id
    assert first != chunk_markdown(text, "b.md", "m1")[0].id


def test_secrets_in_runbooks_are_masked():
    chunk = chunk_markdown("# T\n## Fix\nlogin with password=hunter2xyz", "a.md")[0]
    assert "hunter2xyz" not in chunk.text and "REDACTED" in chunk.text


def test_ingest_is_idempotent_and_removes_stale():
    collection, embeddings = FakeCollection(), FakeEmbeddings()
    old = chunk_markdown("# T\n## Cause\nmemory\n## Fix\nold", "a.md")
    assert ingest(old, collection, embeddings) == {"added": 2, "unchanged": 0, "removed": 0}
    assert all(t.startswith("search_document: ") for t in embeddings.embedded)
    assert ingest(old, collection, embeddings) == {"added": 0, "unchanged": 2, "removed": 0}
    new = chunk_markdown("# T\n## Cause\nmemory\n## Fix\nnew", "a.md")
    assert ingest(new, collection, embeddings) == {"added": 1, "unchanged": 1, "removed": 1}
    assert set(collection.rows) == {c.id for c in new}
    assert len(embeddings.embedded) == 3  # unchanged sections are not embedded again


def test_search_returns_fix_first_and_applies_threshold():
    collection, embeddings = FakeCollection(), FakeEmbeddings()
    ingest(load_chunks(EXAMPLES / "examples"), collection, embeddings)
    hit, miss = search(["Reason: OOMKilled", "disk is full"], collection, embeddings, 0.3)
    assert hit.file == "k8s-oomkilled.md" and hit.distance <= 0.3
    assert hit.text.startswith("Fix: 1.") and "\nCause: " in hit.text and "Symptoms" not in hit.text
    assert hit.fix.startswith("1. Set `CACHE_MAX_ITEMS=500000`") and "Cause" not in hit.fix
    assert miss is None


def match(file="db.md", text="Fix: run make db-restart"):
    return Match(file, "DB down", "Symptoms", 0.2, text)


def test_runbooks_prompt_lists_each_file_once_and_is_capped():
    text = runbooks_prompt([match(), None, match()])
    assert text.count("make db-restart") == 1 and "db.md (for issue 1, 3)" in text
    long = [match(f"{k}.md", "x" * 5000) for k in range(3)]
    assert len(runbooks_prompt(long, 1200)) <= 1200
    assert runbooks_prompt([None, None]) == ""


def test_runbook_reaches_model_report_and_json():
    model = RecordingModel()
    graph = build_graph(llm=model, retriever=lambda queries: [match()] + [None] * (len(queries) - 1))
    result = analyze(graph, fixture_text("python_app.log"), "python_app.log")
    system, human = model.calls[0]
    assert "runbook" in system.content and "make db-restart" in human.content
    assert human.content.endswith(RUNBOOK_RULE)
    assert len(human.content) <= 1200 + 1200 + len(RUNBOOK_RULE) + 4
    assert "issue 1: db.md (matched Symptoms, distance 0.20)" in to_text(result)
    assert [(r["issue"], r["file"]) for r in to_json(result)["runbooks"]] == [(1, "db.md")]


def test_report_shows_exact_fix_once_before_the_ai_text():
    fix = "1. Run `make db-restart`.\n2. Check `/ready`."
    found = Match("db.md", "DB down", "Symptoms", 0.2, "Fix: ...", fix)
    no_fix = Match("other.md", "Other", "Overview", 0.3, "text")
    graph = build_graph(llm=RecordingModel("AI text"), retriever=lambda queries: [found, found, no_fix])
    result = analyze(graph, fixture_text("k8s_pod.log"), "k8s_pod.log")
    report = to_text(result)
    assert report.count("   1. Run `make db-restart`.\n   2. Check `/ready`.") == 1
    assert report.index("Fix steps from db.md") < report.index("AI text")
    assert "Fix steps from other.md" not in report
    assert to_json(result)["runbooks"][0]["fix"] == fix


@pytest.mark.parametrize("error", [RunbooksUnavailable("start Chroma"), ConnectionError("start Ollama")])
def test_fallback_keeps_phase_1_behaviour(error):
    def down(queries):
        raise error

    model = RecordingModel()
    result = analyze(build_graph(llm=model, retriever=down), fixture_text("k8s_pod.log"), "k8s_pod.log")
    assert result["explanation"] == "Likely cause: test."
    assert model.calls[0][0].content == SYSTEM_PROMPT
    assert "Runbooks not used" in to_text(result) and str(error) in to_json(result)["warning"]


def test_chroma_down_fails_fast():
    start = time.perf_counter()
    with pytest.raises(RunbooksUnavailable, match="docker compose up -d chroma"):
        runbooks.connect(Settings(chroma_port=1))
    assert time.perf_counter() - start < 8  # localhost may try IPv6 then IPv4


def index_ready() -> bool:
    try:
        runbooks.get_retriever(Settings())(["test"])
    except Exception:
        return False
    return True


@pytest.mark.skipif(
    not ollama_ready("nomic-embed-text:latest") or not index_ready(),
    reason="needs Ollama, Chroma and `uv run incident-ingest`",
)
def test_live_top_issue_finds_the_right_runbook():
    unrelated = ["ERROR disk: No space left on device /var/log", "ERROR tls: certificate has expired"]
    issues = [analyze_text(read_sample(name))[0][0] for name in RUNBOOK_CASES]
    queries = [f"{i.example}\n{i.detail}".strip() for i in issues]
    found = runbooks.get_retriever(Settings())(queries + unrelated)
    assert [m and m.file for m in found] == [
        *(f"examples/{runbook}" for runbook, _ in RUNBOOK_CASES.values()), None, None,
    ]
