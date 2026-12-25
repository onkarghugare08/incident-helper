"""Find, group and rank problem lines in a log. Plain Python, no LLM (D6)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from incident.redact import mask_secrets

MAX_LINE = 2000  # longer lines are cut before matching
EXAMPLE_CHARS = 300
CONTEXT_CHARS = 200
SEVERITY_NAMES = {3: "FATAL", 2: "ERROR", 1: "WARN"}

TIMESTAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"  # ISO
    r"|\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}"  # nginx error log
    r"|\d{2}/[A-Z][a-z]{2}/\d{4}:\d{2}:\d{2}:\d{2} [+-]\d{4}"  # access log
    r"|\b[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2}\b"  # syslog
)
LEVEL_RE = re.compile(r"\b(fatal|critical|panic|error|err|warn|warning)\b", re.I)
LEVEL_SEVERITY = {"fatal": 3, "critical": 3, "panic": 3, "error": 2, "err": 2, "warn": 1, "warning": 1}
RULES: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"\bOOMKilled\b"), 3),
    # CrashLoopBackOff is a symptom: kept below the reason (e.g. OOMKilled)
    (re.compile(r"\bCrashLoopBackOff\b"), 2),
    (re.compile(r"\bBack-off restarting failed container\b", re.I), 2),
    (re.compile(r"\bconnection refused\b", re.I), 2),
    (re.compile(r"\btimed out\b|\bdeadline exceeded\b", re.I), 2),
    (re.compile(r"\b\w+(?:Exception|Error):"), 2),
    (re.compile(r'HTTP/[\d.]+"\s+5\d\d\b'), 2),  # 5xx in access logs
]
EXIT_CODE_RE = re.compile(r"\bexit(?:ed with)?\s*(?:code|status)\b[:=]?\s*(-?\d+)", re.I)
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")  # terminal colours, common in container logs
NODE_FRAME_RE = re.compile(r"\s+at \S")  # "    at listOnTimeout (node:internal/timers:588:17)"
NODE_CAUSE_RE = re.compile(r"\s*\[cause\]: (.+)")
MONGO_LEVELS = {"F": "FATAL", "E": "ERROR", "W": "WARN", "I": "INFO"}
TRACEBACK = "Traceback (most recent call last)"

UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
IP_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")
QUOTED_RE = re.compile(r"\"[^\"]*\"|(?<!\w)'[^'\n]*'(?!\w)")
HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b")
NUM_RE = re.compile(r"\d+(?:\.\d+)?")


@dataclass
class Event:
    severity: int
    line_no: int
    text: str
    timestamp: str | None = None
    detail: str = ""  # e.g. the exception line of a traceback that follows
    context: list[str] = field(default_factory=list)
    line_no_last: int = 0  # last line of a multi-line event

    def __post_init__(self) -> None:
        self.line_no_last = self.line_no_last or self.line_no


@dataclass
class Issue:
    signature: str
    severity: str
    level: int
    count: int
    first_seen: str | None
    last_seen: str | None
    first_line: int
    example: str
    detail: str
    context: list[str]


def classify(text: str) -> int:
    """Severity of one line: 0 = not a problem, 1 = WARN, 2 = ERROR, 3 = FATAL."""
    severity = 0
    for match in LEVEL_RE.finditer(text):
        severity = max(severity, LEVEL_SEVERITY[match.group(1).lower()])
    for pattern, level in RULES:
        if pattern.search(text):
            severity = max(severity, level)
    exit_code = EXIT_CODE_RE.search(text)
    if exit_code and exit_code.group(1) != "0":
        severity = max(severity, 2)
    return severity


def signature(text: str) -> str:
    """Replace the parts that change between repeats, so repeats group together."""
    s = TIMESTAMP_RE.sub("", text)
    s = UUID_RE.sub("<uuid>", s)
    s = QUOTED_RE.sub("<s>", s)
    s = IP_RE.sub("<ip>", s)
    s = HEX_RE.sub("<hex>", s)
    s = NUM_RE.sub("<n>", s)
    s = re.sub(r"\s+", " ", s).strip(" -:|")
    return s[:200]


def _json_line(line: str) -> tuple[str, str | None] | None:
    """One-JSON-object-per-line logs: return ("LEVEL message", timestamp)."""
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None

    if isinstance(obj.get("t"), dict) and "s" in obj:  # MongoDB: {"t": {"$date": ...}, "s": "E", ...}
        level = MONGO_LEVELS.get(str(obj["s"]), "DEBUG")
        attr = obj.get("attr")
        reason = attr.get("error") if isinstance(attr, dict) else None
        message = f"{level} {obj.get('c', '')}: {obj.get('msg', '')}" + (f" ({reason})" if reason else "")
        return message, obj["t"].get("$date")

    def first(*keys: str) -> str | None:
        return next((str(obj[k]) for k in keys if obj.get(k) is not None), None)

    level = first("level", "severity", "lvl", "levelname") or ""
    message = first("msg", "message", "error", "err") or ""
    if not (level or message):
        return None
    return f"{level.upper()} {message}".strip(), first("time", "timestamp", "ts", "@timestamp")


def _prefix(text: str) -> str:
    """The text before the level word, e.g. '#7 1.204 npm' in '#7 1.204 npm ERR! code ENOENT'."""
    match = LEVEL_RE.search(text)
    return signature(text[: match.start()]) if match else ""


def _continues(events: list[Event], i: int, text: str, timestamp: str | None) -> bool:
    """D12: a multi-line error message without timestamps (npm ERR!, Go panic ...) is one event.

    Joined only when the line directly follows the previous event's last line, neither has
    a timestamp, both have the same non-empty prefix, and the text is not an exact repeat.
    """
    if not events or timestamp is not None:
        return False
    previous = events[-1]
    if previous.timestamp is not None or previous.line_no_last != i:
        return False
    prefix = _prefix(text)
    return bool(prefix) and prefix == _prefix(previous.text) and signature(text) != signature(previous.text)


def _node_stack(lines: list[str], i: int) -> tuple[list[str], str, int]:
    """The Node.js stack below error line i: (frames, innermost [cause], index after the stack)."""
    frames: list[str] = []
    cause = ""
    j = i + 1
    if j >= len(lines) or not NODE_FRAME_RE.match(lines[j]):
        return frames, cause, j
    while j < len(lines) and (lines[j][:1] in (" ", "\t") or lines[j].strip() == "}"):
        found = NODE_CAUSE_RE.match(lines[j])
        if found:
            cause = found.group(1).strip()[:MAX_LINE]
        elif NODE_FRAME_RE.match(lines[j]):
            frames.append(lines[j].strip()[:CONTEXT_CHARS])
        j += 1
    return frames, cause, j


def find_events(lines: list[str]) -> list[Event]:
    events: list[Event] = []
    i, n = 0, len(lines)
    while i < n:
        raw = lines[i][:MAX_LINE]
        stripped = raw.strip()

        if TRACEBACK in raw:
            # Python traceback: indented frames, then the exception line
            j, frames = i + 1, []
            while j < n and lines[j][:1] in (" ", "\t") and lines[j].strip():
                frames.append(lines[j].strip()[:CONTEXT_CHARS])
                j += 1
            exception = lines[j].strip()[:MAX_LINE] if j < n else ""
            if events and events[-1].line_no_last == i:  # attach to the log line just before
                events[-1].detail = exception
                events[-1].context = frames[-2:]
            else:
                events.append(Event(2, i + 1, exception or stripped, context=frames[-2:]))
            i = j + 1
            continue

        parsed = _json_line(stripped)
        text, timestamp = parsed if parsed else (stripped, None)
        severity = classify(text)
        if severity:
            if timestamp is None:
                found = TIMESTAMP_RE.search(text)
                timestamp = found.group(0) if found else None
            if _continues(events, i, text, timestamp):
                previous = events[-1]
                previous.detail = (previous.detail + " / " if previous.detail else "") + text
                previous.line_no_last = i + 1
                i += 1
                continue
            context = [c.strip()[:CONTEXT_CHARS] for c in lines[max(0, i - 2) : i] if c.strip()]
            frames, cause, after = _node_stack(lines, i)
            events.append(
                Event(severity, i + 1, text, timestamp, cause, frames[:2] or context, line_no_last=after)
            )
            i = after
            continue
        i += 1
    return events


def group_and_rank(events: list[Event]) -> list[Issue]:
    """Group by signature; rank by severity, then count, then first seen."""
    groups: dict[str, Issue] = {}
    for event in events:
        key = signature(event.text)
        if event.detail:
            key += " | " + signature(event.detail)
        issue = groups.get(key)
        if issue is None:
            groups[key] = Issue(
                signature=key,
                severity=SEVERITY_NAMES[event.severity],
                level=event.severity,
                count=1,
                first_seen=event.timestamp,
                last_seen=event.timestamp,
                first_line=event.line_no,
                example=event.text[:EXAMPLE_CHARS],
                detail=event.detail[:EXAMPLE_CHARS],
                context=event.context,
            )
            continue
        issue.count += 1
        if event.timestamp:
            issue.first_seen = issue.first_seen or event.timestamp
            issue.last_seen = event.timestamp
        if event.severity > issue.level:
            issue.level, issue.severity = event.severity, SEVERITY_NAMES[event.severity]
    return sorted(groups.values(), key=lambda g: (-g.level, -g.count, g.first_line))


def analyze_text(
    text: str, top: int = 5, times: list[str] | None = None
) -> tuple[list[Issue], dict[str, int]]:
    """Mask secrets, find problem lines, group them. Returns (top issues, stats).

    `times` holds one timestamp per line and replaces the timestamps found in the text.
    """
    lines = mask_secrets(ANSI_RE.sub("", text)).splitlines()
    events = find_events(lines)
    for event in events if times else []:
        event.timestamp = times[event.line_no - 1]
    issues = group_and_rank(events)
    stats = {"lines": len(lines), "problem_lines": len(events), "groups": len(issues)}
    return issues[:top], stats
