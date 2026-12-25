"""`uv run incident analyze <file>` (or a piped log) and `uv run incident docker <container>`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from incident.config import Settings
from incident.graph import analyze, build_graph
from incident.report import to_text
from incident.sources import DEFAULT_TAIL, SourceError, docker_logs, list_containers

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
    docker_cmd.add_argument("--since", help="only newer lines, e.g. 30m, 2h or 2026-12-25T10:00:00")
    docker_cmd.add_argument("--tail", type=int, default=DEFAULT_TAIL, help="last N lines (default: %(default)s)")
    args = parser.parse_args(argv)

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
