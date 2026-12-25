"""`uv run incident-eval`: run the sample logs through the real model and score the answers.

With `--compare`, logs that matched a runbook are also run without runbooks. Pass file names
to run only those logs. Checks are whole-word regexes (JARVIS D44); every answer is also printed for a manual read.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from pathlib import Path

from incident.graph import analyze, build_graph

# logs of a real outage, saved with Docker's timestamps in front of each line
DOCKER_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z ", re.M)
FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"

# file -> (word expected in the top issue, patterns that must all appear in the explanation)
CASES: dict[str, tuple[str, list[str]]] = {
    "python_app.log": (
        "connection refused",
        [r"\b(database|postgres(ql)?|db)\b", r"\b(running|down|host|port|reachable|network|firewall|started)\b"],
    ),
    "nginx_error.log": (
        "upstream timed out",
        [r"\b(upstream|backend|application|app|server|service)\b", r"\b(slow|down|timeouts?|timed out|overload\w*|unresponsive|responding)\b"],
    ),
    "k8s_pod.log": ("OOMKilled", [r"\bmemory\b", r"\b(limits?|leak|increase|raise)\b"]),
    "docker_build.log": ("ENOENT", [r"package\.json", r"\b(COPY|context|path|directory|WORKDIR|copied)\b"]),
    "secrets.log": ("AccessDenied", [r"\b(permissions?|credentials?|access|IAM|policy|key)\b"]),
    "trendify_backend.log": (
        "MongoServerSelectionError",
        [r"\b(mongo(db)?|mern-mongo|database)\b", r"\b(stopped|down|not running|start|reach\w*|resolve\w*)\b"],
    ),
}

# file -> (runbook that must match the top issue, facts found only in that runbook)
RUNBOOK_CASES: dict[str, tuple[str, list[str]]] = {
    "python_app.log": ("postgres-down.md", [r"db-primary\.internal", r"make db-restart"]),
    "nginx_error.log": ("nginx-upstream-timeout.md", [r"scale-shop-api\.sh", r"make reports-pause", r"debug/slow"]),
    "k8s_pod.log": ("k8s-oomkilled.md", [r"CACHE_MAX_ITEMS", r"3Gi", r"make deploy-worker"]),
    "docker_build.log": ("docker-build-context.md", [r"make image", r"package-lock\.json"]),
    "trendify_backend.log": ("mongodb-down.md", [r"docker start mern-mongo", r"localhost:3000/health"]),
}


def read_sample(name: str) -> str:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return DOCKER_STAMP_RE.sub("", text) if name.startswith("trendify_") else text


def facts_found(name: str, text: str) -> str:
    facts = RUNBOOK_CASES[name][1]
    return f"{sum(bool(re.search(f, text, re.I)) for f in facts)}/{len(facts)}"


def main() -> None:
    parser = argparse.ArgumentParser(prog="incident-eval")
    parser.add_argument("files", nargs="*", help="sample logs to run (default: all)")
    parser.add_argument("--compare", action="store_true", help="also run without runbooks")
    args = parser.parse_args()
    unknown = set(args.files) - set(CASES) - {"healthy.log"}
    if unknown:
        parser.error(f"unknown sample logs: {', '.join(sorted(unknown))}")
    names = args.files or [*CASES, "healthy.log"]
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    graph = build_graph()
    plain_graph = build_graph(retriever=lambda queries: []) if args.compare else None
    passed = 0
    for name in names:
        if name not in CASES:
            continue
        top_word, patterns = CASES[name]
        start = time.perf_counter()
        result = analyze(graph, read_sample(name), name)
        seconds = time.perf_counter() - start
        top_ok = bool(result["issues"]) and top_word in result["issues"][0].example
        text = result["explanation"]
        missing = [p for p in patterns if not re.search(p, text, re.I)]
        used = [m.file if m else None for m in result["runbooks"]]
        runbook_ok = True
        if name in RUNBOOK_CASES:  # right runbook, and at least one of its facts in the answer
            wanted = "examples/" + RUNBOOK_CASES[name][0]
            runbook_ok = used[:1] == [wanted] and not facts_found(name, text).startswith("0/")
        ok = top_ok and runbook_ok and not missing
        passed += ok
        print(f"=== {name}: {'PASS' if ok else 'FAIL'}  ({seconds:.0f} s)")
        print(f"top issue ok: {top_ok}; missing patterns: {missing or 'none'}")
        print(f"runbooks: {used}; {result['warning'] or 'no warning'}")
        if name in RUNBOOK_CASES:
            print(f"runbook facts in the answer: {facts_found(name, text)}")
        print(text, "\n")
        if plain_graph and name in RUNBOOK_CASES:
            plain = analyze(plain_graph, read_sample(name), name)
            print(f"--- {name} without runbooks: facts {facts_found(name, plain['explanation'])}")
            print(plain["explanation"], "\n")

    if "healthy.log" in names:
        healthy = analyze(graph, read_sample("healthy.log"), "healthy.log")
        healthy_ok = not healthy["issues"] and not healthy["explanation"]
        passed += healthy_ok
        print(f"=== healthy.log: {'PASS' if healthy_ok else 'FAIL'} (no issues, model not called)")
    print(f"\nScore: {passed}/{len(names)}")


if __name__ == "__main__":
    main()
