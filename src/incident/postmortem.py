"""Incident report: START -> collect -> retrieve -> draft -> write -> END.

Code fills in every time, count and command. The model only drafts the summary and the likely
cause. Without errors, collect goes straight to END and no file is written.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from incident.config import Settings
from incident.graph import runbooks_prompt
from incident.llm import get_llm
from incident.parser import TIMESTAMP_RE, Issue, analyze_text
from incident.redact import mask_secrets
from incident.runbooks import Match, RunbooksUnavailable, get_retriever
from incident.sources import ContainerLog, timed_logs

ACCESS_RE = re.compile(r'"(?:GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS) (\S+) HTTP/[\d.]+" (\d{3})\b')
OWN_TIME_RE = re.compile(rf"\[?(?:{TIMESTAMP_RE.pattern})\]?\s*")
ERROR_LEVEL = 2  # warnings are listed as evidence but don't count as part of the incident
TIMELINE_ISSUES = 3  # error groups per container in the timeline
TODO = "TODO"

SYSTEM_PROMPT = (
    "You write the summary of an incident report for a DevOps team. Use only the facts given. "
    "Do not write times, numbers or commands."
)
# Last in the prompt, like RUNBOOK_RULE (D18): qwen2.5:1.5b left out CAUSE when this stood first
FORM = (
    "Answer with exactly these two lines:\n"
    "SUMMARY: <what users noticed and which containers were involved, 2 sentences>\n"
    "CAUSE: <what stopped or broke first, 1 sentence>"
)


@dataclass
class Entry:
    time: datetime
    container: str
    text: str


@dataclass
class Requests:
    """HTTP requests in one container's access log."""

    container: str
    total: int
    failed: int  # 5xx
    first_failed: datetime
    last_failed: datetime
    recovered: datetime | None  # first success after that on a path that had failed


class ReportState(TypedDict, total=False):
    containers: list[str]
    since: str | None
    tail: int
    issues: dict[str, list[Issue]]  # per container
    top: list[tuple[str, Issue]]  # the issues used for runbooks and the draft
    timeline: list[Entry]
    requests: list[Requests]
    start: datetime | None  # first and last error
    end: datetime | None
    runbooks: list[Match | None]
    warning: str
    summary: str
    cause: str
    path: str


def _time(issue_time: str | None) -> datetime:
    return datetime.fromisoformat(issue_time)


def count_requests(log: ContainerLog) -> Requests | None:
    """Failed requests in an access log, or None when nothing failed."""
    rows = [
        (time, found[1], int(found[2]))
        for time, line in zip(log.times, log.lines)
        if (found := ACCESS_RE.search(line))
    ]
    failed = [(time, path) for time, path, status in rows if status >= 500]
    if not failed:
        return None
    paths = {path for _, path in failed}
    last = failed[-1][0]
    recovered = next((t for t, path, status in rows if t > last and path in paths and status < 400), None)
    return Requests(log.name, len(rows), len(failed), failed[0][0], last, recovered)


def container_issues(log: ContainerLog, top: int) -> list[Issue]:
    lines, times = list(log.lines), [t.isoformat() for t in log.times]
    if log.state and log.finished:  # a failed container may have logged nothing
        lines += ["", log.state]
        times += [log.finished.isoformat()] * 2
    return analyze_text("\n".join(lines), top, times)[0] if lines else []


def build_timeline(
    logs: list[ContainerLog], issues: dict[str, list[Issue]], requests: list[Requests]
) -> list[Entry]:
    entries: list[Entry] = []
    first_lines = [log.times[0] for log in logs if log.times]
    # a container that started long before the logs we read is not part of this incident
    window = min(first_lines) - timedelta(seconds=10) if first_lines else datetime.min.replace(tzinfo=UTC)
    for log in logs:
        for time, text in ((log.finished, "container stopped"), (log.started, "container started")):
            if time and time >= window:
                entries.append(Entry(time, log.name, text))
        errors = [i for i in issues[log.name] if i.level >= ERROR_LEVEL]
        for issue in errors[:TIMELINE_ISSUES]:
            # the example's own time would be wrong on the "last of" line
            text = f"`{_code(OWN_TIME_RE.sub('', issue.example), 120)}`"
            entries.append(Entry(_time(issue.first_seen), log.name, f"first error: {text}"))
            if issue.count > 1:
                entries.append(Entry(_time(issue.last_seen), log.name, f"last of {issue.count}: {text}"))
    for r in requests:
        if r.recovered:
            entries.append(Entry(r.recovered, r.container, "failed requests work again"))
    return sorted(entries, key=lambda e: e.time)


def pick_top(issues: dict[str, list[Issue]], limit: int) -> list[tuple[str, Issue]]:
    """The worst issue of each container first, then the rest. Worst first, then earliest: the
    container that failed first is closest to the cause and gives the report its name."""
    ranked = [
        (rank > 0, -issue.level, _time(issue.first_seen), name, issue)
        for name, group in issues.items()
        for rank, issue in enumerate(group)
        if issue.level >= ERROR_LEVEL
    ]
    ranked.sort(key=lambda row: row[:3])
    return [(row[3], row[4]) for row in ranked[:limit]]


def draft_prompt(state: ReportState, settings: Settings) -> str:
    facts = [f"Containers: {', '.join(state['containers'])}", "", "What happened, in order:"]
    facts += [f"- {e.container}: {e.text}" for e in state["timeline"]]
    if state["requests"]:
        facts.append("- users got HTTP 5xx errors from " + ", ".join(r.container for r in state["requests"]))
    facts += ["", "Main errors:"]
    for name, issue in state["top"]:
        facts.append(f"- {name}: {issue.example[:200]}" + (f" (cause: {issue.detail[:150]})" if issue.detail else ""))
    text = "\n".join(facts)[: settings.max_issue_chars_with_runbooks]
    runbooks = runbooks_prompt(state["runbooks"], settings.max_runbook_chars)
    return "\n\n".join(part for part in (text, runbooks, FORM) if part)


def parse_draft(text: str) -> tuple[str, str]:
    """(summary, cause) from the model's answer; TODO for a missing part."""
    clean = text.replace("*", "").replace("#", "")
    summary, _, cause = re.sub(r"SUMMARY:", "", clean, flags=re.I).partition("CAUSE:")
    parts = (summary, cause)
    summary, cause = (" ".join(part.split()) for part in parts)
    return summary or TODO, cause or TODO


def _code(text: str, limit: int = 300) -> str:
    """Log text that is safe inside Markdown code."""
    return text.replace("`", "'")[:limit]


def _stamp(time: datetime) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _duration(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


def fix_checklist(fix: str) -> list[str]:
    """The runbook's Fix text unchanged, with a checkbox in place of each step number."""
    return [
        re.sub(r"^\d+[.)] ", "- [ ] ", line) if re.match(r"\d+[.)] ", line) else f"  {line.strip()}".rstrip()
        for line in fix.splitlines()
    ]


def render(state: ReportState, model_name: str = "") -> str:
    ai = f"*AI draft ({model_name or 'local model'}), check before sharing.*"
    start, end = state["start"], state["end"]
    main = state["top"][0][0]
    out = [
        f"# Incident: {main}, {start:%Y-%m-%d %H:%M} UTC",
        "",
        f"- **Containers:** {', '.join(state['containers'])}",
        f"- **Errors from / to:** {_stamp(start)} / {_stamp(end)} UTC",
        f"- **Owner:** {TODO}",
        "",
        "## Summary",
        "",
        *([] if state["summary"] == TODO else [ai, ""]),
        state["summary"],
        "",
        "## Impact",
        "",
        f"- **Duration (first to last error):** {_duration((end - start).total_seconds())}",
    ]
    for r in state["requests"]:
        out.append(
            f"- **Failed requests:** {r.failed} of {r.total} in the {r.container} access log (HTTP 5xx), "
            f"{r.first_failed:%H:%M:%S} to {r.last_failed:%H:%M:%S}"
        )
    out += [f"- **Users affected:** {TODO}", "", "## Timeline (UTC)", ""]
    out += [f"- {_stamp(e.time)} **{e.container}** {e.text}" for e in state["timeline"]]
    out += ["", "## Likely cause", ""]
    out += [*([] if state["cause"] == TODO else [ai, ""]), state["cause"], "", "## Evidence"]
    for name, issues in state["issues"].items():
        out += ["", f"### {name}", ""]
        if not issues:
            out.append("No errors found.")
        for issue in issues:
            out.append(f"- **{issue.severity}** x{issue.count}: `{_code(issue.example)}`")
            if issue.detail:
                out.append(f"  - cause: `{_code(issue.detail)}`")
    out += ["", "## Actions", ""]
    fixes = {m.file: m.fix for m in state["runbooks"] if m and m.fix}
    for file, fix in fixes.items():
        out += [f"From runbook `{file}` (exact text):", "", *fix_checklist(fix), ""]
    if state["warning"]:
        out += [state["warning"], ""]
    elif not fixes:
        out += ["No matching runbook found.", ""]
    out += [f"Follow-ups: {TODO}", ""]
    return "\n".join(out)


def save_report(text: str, folder: Path, name: str) -> Path:
    """Write a new file; an existing report is never overwritten."""
    folder.mkdir(parents=True, exist_ok=True)
    for k in range(1, 1000):
        path = folder / (f"{name}.md" if k == 1 else f"{name}-{k}.md")
        try:
            with path.open("x", encoding="utf-8", newline="\n") as f:
                f.write(text)
            return path
        except FileExistsError:
            continue
    raise FileExistsError(f"Too many reports named {name}")


def build_report_graph(
    llm: Any = None,
    settings: Settings | None = None,
    retriever: Callable[[list[str]], list[Match | None]] | None = None,
    reader: Callable[[str, str | None, int], ContainerLog] = timed_logs,
):
    settings = settings or Settings()
    model = llm if llm is not None else get_llm(settings)
    retriever = retriever or get_retriever(settings)

    def collect(state: ReportState) -> dict:
        logs = [reader(name, state["since"], state["tail"]) for name in state["containers"]]
        issues = {log.name: container_issues(log, settings.top_issues) for log in logs}
        requests = [r for log in logs if (r := count_requests(log))]
        errors = [i for group in issues.values() for i in group if i.level >= ERROR_LEVEL]
        return {
            "issues": issues,
            "requests": requests,
            "timeline": build_timeline(logs, issues, requests),
            "top": pick_top(issues, settings.explain_issues),
            "start": min((_time(i.first_seen) for i in errors), default=None),
            "end": max((_time(i.last_seen) for i in errors), default=None),
        }

    def route(state: ReportState) -> str:
        return "retrieve" if state["top"] else END

    def retrieve(state: ReportState) -> dict:
        try:
            return {"runbooks": retriever([f"{i.example}\n{i.detail}".strip() for _, i in state["top"]])}
        except RunbooksUnavailable as exc:
            return {"warning": f"Runbooks not used: {exc}"}
        except Exception as exc:  # e.g. the embedding model is down: continue without runbooks
            return {"warning": f"Runbooks not used ({type(exc).__name__}: {exc})"}

    def draft(state: ReportState) -> dict:
        try:
            reply = model.invoke([SystemMessage(SYSTEM_PROMPT), HumanMessage(draft_prompt(state, settings))])
        except Exception as exc:  # D11: the facts are still worth writing down
            note = f"AI draft unavailable ({type(exc).__name__})"
            return {"summary": TODO, "cause": TODO, "warning": " ".join([state["warning"], note]).strip()}
        summary, cause = parse_draft(mask_secrets(str(reply.content)))
        return {"summary": summary, "cause": cause}

    def write(state: ReportState) -> dict:
        name = f"{state['start']:%Y-%m-%d-%H%M}-{state['top'][0][0]}"
        return {"path": str(save_report(render(state, settings.ollama_model), Path(settings.reports_dir), name))}

    builder = StateGraph(ReportState)
    for name, node in (("collect", collect), ("retrieve", retrieve), ("draft", draft), ("write", write)):
        builder.add_node(name, node)
    builder.add_edge(START, "collect")
    builder.add_conditional_edges("collect", route, {"retrieve": "retrieve", END: END})
    builder.add_edge("retrieve", "draft")
    builder.add_edge("draft", "write")
    builder.add_edge("write", END)
    return builder.compile()


def create_report(graph, containers: list[str], since: str | None = None, tail: int = 5000) -> ReportState:
    return graph.invoke(
        {
            "containers": list(dict.fromkeys(containers)),
            "since": since,
            "tail": tail,
            "runbooks": [],
            "warning": "",
            "path": "",
        }
    )
