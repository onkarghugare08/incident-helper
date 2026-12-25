"""START -> parse -> retrieve -> explain -> END (parse goes straight to END without issues)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from incident.config import Settings
from incident.llm import get_llm
from incident.parser import Issue, analyze_text
from incident.runbooks import Match, RunbooksUnavailable, get_retriever

SYSTEM_PROMPT = (
    "You are a DevOps incident helper. You are given the top error groups found in a log file. "
    "For each issue write the likely cause in one sentence, then 2-3 short next steps "
    "to check or fix it. Use only the evidence given. If the cause is unclear, say so."
)
RUNBOOK_PROMPT = " The team's runbooks are given below the issues."
# Last in the prompt: qwen2.5:1.5b ignores this when it stands before the runbook text
RUNBOOK_RULE = (
    "For an issue that has a runbook, the next steps are the runbook's numbered Fix steps: "
    "copy them, with the exact commands in backticks, and name the runbook file."
)


class State(TypedDict, total=False):
    log_text: str
    source: str
    issues: list[Issue]
    stats: dict[str, int]
    runbooks: list[Match | None]  # one entry per issue sent to the model
    warning: str  # why runbooks were not used
    explanation: str


def issues_prompt(source: str, issues: list[Issue], max_chars: int = 1500) -> str:
    """The text the model sees: header + issues, at most max_chars in total (D6)."""
    header = f"Log file: {source}\n\n"
    budget = max(100, (max_chars - len(header)) // max(len(issues), 1) - 2)
    parts = []
    for k, issue in enumerate(issues, 1):
        seen = f", first {issue.first_seen}, last {issue.last_seen}" if issue.first_seen else ""
        lines = [f"Issue {k}: {issue.severity}, {issue.count} times{seen}", f"Example: {issue.example}"]
        if issue.detail:
            lines.append(f"Exception: {issue.detail}")
        if issue.context:
            lines.append("Lines before it: " + " / ".join(issue.context))
        parts.append("\n".join(lines)[:budget])
    return (header + "\n\n".join(parts))[:max_chars]


def runbooks_prompt(matches: list[Match | None], max_chars: int = 1200) -> str:
    """The matched runbooks, each once, at most max_chars in total. Empty without matches."""
    issues_by_file: dict[str, list[str]] = {}
    by_file: dict[str, Match] = {}
    for k, match in enumerate(matches, 1):
        if match:
            issues_by_file.setdefault(match.file, []).append(str(k))
            by_file[match.file] = match
    if not by_file:
        return ""
    budget = max_chars // len(by_file) - 2
    return "\n\n".join(
        f"Runbook {file} (for issue {', '.join(issues_by_file[file])}): {m.title}\n{m.text}"[:budget]
        for file, m in by_file.items()
    )


def build_graph(
    llm: Any = None,
    settings: Settings | None = None,
    retriever: Callable[[list[str]], list[Match | None]] | None = None,
):
    settings = settings or Settings()
    retriever = retriever or get_retriever(settings)
    model = llm if llm is not None else get_llm(settings)

    def parse(state: State) -> dict:
        issues, stats = analyze_text(state["log_text"], settings.top_issues)
        return {"issues": issues, "stats": stats}

    def route(state: State) -> str:
        return "retrieve" if state["issues"] else END

    def retrieve(state: State) -> dict:
        issues = state["issues"][: settings.explain_issues]
        try:
            return {"runbooks": retriever([f"{i.example}\n{i.detail}".strip() for i in issues])}
        except RunbooksUnavailable as exc:
            return {"warning": f"Runbooks not used: {exc}"}
        except Exception as exc:  # e.g. the embedding model is down: continue without runbooks
            return {"warning": f"Runbooks not used ({type(exc).__name__}: {exc})"}

    def explain(state: State) -> dict:
        runbooks = runbooks_prompt(state["runbooks"], settings.max_runbook_chars)
        prompt = issues_prompt(
            state.get("source", "log"),
            state["issues"][: settings.explain_issues],
            settings.max_issue_chars_with_runbooks if runbooks else settings.max_prompt_chars,
        )
        system = SYSTEM_PROMPT
        if runbooks:
            system += RUNBOOK_PROMPT
            prompt += f"\n\n{runbooks}\n\n{RUNBOOK_RULE}"
        try:
            reply = model.invoke([SystemMessage(system), HumanMessage(prompt)])
            text = str(reply.content).strip()
        except Exception as exc:  # D11: keep the grouped report when the model is down
            text = f"AI explanation unavailable ({type(exc).__name__}: {exc})"
        return {"explanation": text}

    builder = StateGraph(State)
    builder.add_node("parse", parse)
    builder.add_node("retrieve", retrieve)
    builder.add_node("explain", explain)
    builder.add_edge(START, "parse")
    builder.add_conditional_edges("parse", route, {"retrieve": "retrieve", END: END})
    builder.add_edge("retrieve", "explain")
    builder.add_edge("explain", END)
    return builder.compile()


def analyze(graph, text: str, source: str = "log") -> State:
    return graph.invoke(
        {
            "log_text": text,
            "source": source,
            "issues": [],
            "stats": {},
            "runbooks": [],
            "warning": "",
            "explanation": "",
        }
    )
