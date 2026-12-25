"""Turn a graph result into terminal text or JSON."""

from __future__ import annotations

from dataclasses import asdict

from incident.graph import State


def to_json(result: State) -> dict:
    return {
        "source": result.get("source", ""),
        "stats": result.get("stats", {}),
        "issues": [asdict(i) for i in result.get("issues", [])],
        "runbooks": [
            {"issue": k, **asdict(m)} for k, m in enumerate(result.get("runbooks", []), 1) if m
        ],
        "warning": result.get("warning", ""),
        "explanation": result.get("explanation", ""),
    }


def to_text(result: State, model_name: str = "") -> str:
    stats = result.get("stats", {})
    issues = result.get("issues", [])
    out = [
        f"Incident report: {result.get('source', '')}",
        f"Lines scanned: {stats.get('lines', 0)} | problem lines: {stats.get('problem_lines', 0)}"
        f" | error groups: {stats.get('groups', 0)}",
        "",
    ]
    if not issues:
        out.append("No errors found.")
        return "\n".join(out)

    out.append(f"Top issues (showing {len(issues)} of {stats.get('groups', len(issues))})")
    for k, issue in enumerate(issues, 1):
        seen = ""
        if issue.first_seen:
            seen = f"  first {issue.first_seen}"
            if issue.last_seen != issue.first_seen:
                seen += f", last {issue.last_seen}"
        out.append(f"{k}. [{issue.severity}] x{issue.count}  line {issue.first_line}{seen}")
        out.append(f"   {issue.example}")
        if issue.detail:
            out.append(f"   -> {issue.detail}")
    matches = [(k, m) for k, m in enumerate(result.get("runbooks", []), 1) if m]
    if matches:
        out += ["", "Runbooks used"]
        out += [f"   issue {k}: {m.file} (matched {m.section}, distance {m.distance:.2f})" for k, m in matches]
    for file, fix in {m.file: m.fix for _, m in matches if m.fix}.items():  # D21: each once
        out += ["", f"Fix steps from {file} (exact text)"]
        out += [f"   {line}" for line in fix.splitlines()]
    if result.get("warning"):
        out += ["", result["warning"]]
    out += ["", f"Likely cause and next steps (AI{', ' + model_name if model_name else ''}; check before acting)"]
    out.append(result.get("explanation", ""))
    return "\n".join(out)
