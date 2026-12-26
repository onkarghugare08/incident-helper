"""`uv run incident analyze <file>` (or a piped log), `docker <container>`, `report <containers>`,
`k8s-report <workloads>`, `watch`."""

from __future__ import annotations

import argparse
import sys
from functools import partial
from pathlib import Path

from incident.config import Settings
from incident.graph import analyze, build_graph
from incident.kube import workload_log
from incident.postmortem import build_report_graph, create_report
from incident.report import to_text
from incident.sources import DEFAULT_TAIL, SourceError, docker_logs, list_containers
from incident.watch import watch

MAX_BYTES = 50 * 1024 * 1024


def read_input(name: str) -> tuple[str, str]:
    if name == "-":
        return sys.stdin.read(), "stdin"
    path = Path(name)
    if not path.is_file():
        raise SystemExit(f"File not found: {name}")
    if path.stat().st_size > MAX_BYTES:
        raise SystemExit(f"File is larger than {MAX_BYTES // (1024 * 1024)} MB: {name}")
    return path.read_text(encoding="utf-8", errors="replace"), path.name


def read_container(name: str, since: str | None, tail: int) -> tuple[str, str]:
    text = docker_logs(name, since, tail)
    return text, f"container {name} (last {tail:,} lines{f', since {since}' if since else ''})"


def print_containers() -> None:
    containers = list_containers()
    if not containers:
        print("No containers found.")
        return
    rows = [("NAME", "IMAGE", "STATUS"), *containers]
    widths = [max(len(row[k]) for row in rows) for k in range(2)]
    for name, image, status in rows:
        print(f"{name:<{widths[0]}}  {image:<{widths[1]}}  {status}")


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="incident", description="Group log errors and explain them.")
    commands = parser.add_subparsers(dest="command", required=True)
    analyze_cmd = commands.add_parser("analyze", help="analyze a log file")
    analyze_cmd.add_argument("file", nargs="?", default="-", help="log file (default: read stdin)")
    docker_cmd = commands.add_parser("docker", help="analyze a container's logs (read-only)")
    docker_cmd.add_argument("container", nargs="?", help="container name (default: list containers)")
    report_cmd = commands.add_parser("report", help="write an incident report about containers")
    report_cmd.add_argument("containers", nargs="+", help="container names")
    k8s_cmd = commands.add_parser("k8s-report", help="write an incident report about Kubernetes workloads")
    k8s_cmd.add_argument("containers", nargs="+", metavar="workload", help="value of the pods' `app` label")
    commands.add_parser("watch", help="write a report whenever an alert fires (Kubernetes)")
    for cmd in (docker_cmd, report_cmd, k8s_cmd):
        cmd.add_argument("--since", help="only newer lines, e.g. 30m, 2h or 2026-12-25T10:00:00")
        cmd.add_argument("--tail", type=int, default=DEFAULT_TAIL, help="last N lines (default: %(default)s)")
    args = parser.parse_args(argv)

    if args.command == "watch":
        settings = Settings()
        workloads = [name.strip() for name in settings.kube_workloads.split(",") if name.strip()]
        if not settings.kube_context or not workloads:
            raise SystemExit("Set KUBE_CONTEXT and KUBE_WORKLOADS first.")
        graph = build_report_graph(settings=settings, reader=partial(workload_log, settings))
        try:
            watch(settings, lambda since: create_report(graph, workloads, since))
        except KeyboardInterrupt:
            print("Stopped.")
        return

    if args.command in ("report", "k8s-report"):
        print("Reading logs and writing the report...", file=sys.stderr)
        try:
            if args.command == "k8s-report":
                graph = build_report_graph(reader=partial(workload_log, Settings()))
            else:
                graph = build_report_graph()
            result = create_report(graph, args.containers, args.since, args.tail)
        except SourceError as exc:
            raise SystemExit(str(exc)) from exc
        if result["warning"]:
            print(result["warning"], file=sys.stderr)
        print(f"Report written: {result['path']}" if result["path"] else "No errors found; no report written.")
        return

    if args.command == "docker":
        try:
            if args.container is None:
                print_containers()
                return
            text, source = read_container(args.container, args.since, args.tail)
        except SourceError as exc:
            raise SystemExit(str(exc)) from exc
    else:
        text, source = read_input(args.file)
    settings = Settings()
    print("Analyzing...", file=sys.stderr)
    result = analyze(build_graph(settings=settings), text, source)
    print(to_text(result, settings.ollama_model))


if __name__ == "__main__":
    main()
