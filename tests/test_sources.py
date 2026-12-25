import io
import subprocess
import time
import uuid

import pytest

from conftest import RecordingModel, fixture_text, no_runbooks
from incident import cli, sources
from incident.graph import build_graph
from incident.parser import analyze_text
from incident.sources import SourceError, docker_logs, list_containers


class FakeDocker:
    """Replaces subprocess.Popen: answers by docker subcommand, records the arguments."""

    def __init__(self, **replies):
        self.replies = {"inspect": (0, "running|0|false|\n"), **replies}
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        assert not kwargs.get("shell") and kwargs["stderr"] == subprocess.STDOUT
        self.calls.append(args)
        code, output = self.replies[args[1]]
        process = type("Process", (), {})()
        process.stdout = io.BytesIO(output.encode())
        process.wait = lambda: code
        process.kill = lambda: None
        return process


@pytest.fixture
def docker(monkeypatch):
    def install(**replies):
        fake = FakeDocker(**replies)
        monkeypatch.setattr(sources.subprocess, "Popen", fake)
        return fake

    return install


def test_exact_commands(docker):
    fake = docker(logs=(0, "ERROR x\n"))
    assert docker_logs("my-app", "30m", 500) == "ERROR x\n"
    assert fake.calls == [
        ["docker", "inspect", "--type", "container", "--format", sources.STATE_FORMAT, "my-app"],
        ["docker", "logs", "--tail", "500", "--since", "30m", "my-app"],
    ]
    assert "Env" not in sources.STATE_FORMAT


@pytest.mark.parametrize(
    "args",
    [
        ("--help",), ("-f",), ("a b",), ("a;rm",), ("",), ("app\n",),
        ("app", "yesterday"), ("app", "--follow"), ("app", ""),
        ("app", None, 0), ("app", None, 100_001),
    ],
)
def test_bad_input_runs_nothing(docker, args):
    fake = docker()
    with pytest.raises(SourceError):
        docker_logs(*args)
    assert fake.calls == []


@pytest.mark.parametrize("since", ["30m", "1h30m", "2026-12-25", "2026-12-25T10:00:00Z", "2026-12-25T10:00:00+05:30"])
def test_good_since(docker, since):
    docker(logs=(0, "line"))
    assert docker_logs("app", since) == "line"


@pytest.mark.parametrize(
    "state, line",
    [
        ("running|0|false|", ""),
        ("exited|0|false|", ""),
        ("exited|143|false|", ""),  # docker stop
        ("exited|3|false|", "Container state: exited, exit code 3"),
        ("exited|137|true|", "Container state: exited, exit code 137, OOMKilled"),
        ("created|127|false|exec: \"x\":\n not found", 'Container state: created, exit code 127, error: exec: "x": not found'),
    ],
)
def test_state_line_only_on_failure(docker, state, line):
    docker(inspect=(0, state + "\n"), logs=(0, "INFO ok\n"))
    assert docker_logs("app") == (f"{line}\n\nINFO ok\n" if line else "INFO ok\n")


def test_failed_container_without_log_is_an_issue(docker):
    docker(inspect=(0, "exited|137|true|\n"), logs=(0, ""))
    issues, _ = analyze_text(docker_logs("app"))
    assert issues[0].severity == "FATAL" and "exit code 137, OOMKilled" in issues[0].example


@pytest.mark.parametrize(
    "replies, message",
    [
        ({"inspect": (1, "Error response from daemon: No such container: app"), "ps": (0, "web|nginx|Up 1 hour\n")}, "Available: web"),
        ({"inspect": (1, "Cannot connect to the Docker daemon at x. Is it running?")}, "Docker is not running"),
        ({"logs": (1, "Error: configured logging driver does not support reading")}, "does not support reading"),
        ({"logs": (0, " \n")}, "No log lines in app"),
    ],
)
def test_errors_are_one_clear_line(docker, capsys, replies, message):
    docker(**replies)
    with pytest.raises(SystemExit) as error:
        cli.main(["docker", "app"])
    assert message in str(error.value) and "\n" not in str(error.value)


def test_docker_not_installed(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(sources.subprocess, "Popen", missing)
    with pytest.raises(SourceError, match="not installed"):
        list_containers()


def test_size_limit(docker, monkeypatch):
    monkeypatch.setattr(sources, "MAX_BYTES", 100)
    docker(logs=(0, "x" * 101))
    with pytest.raises(SourceError, match="larger than 50 MB"):
        docker_logs("app")


def test_timeout_stops_the_command(monkeypatch):
    import sys

    real = subprocess.Popen
    monkeypatch.setattr(sources, "TIMEOUT", 0.5)
    monkeypatch.setattr(
        sources.subprocess, "Popen",
        lambda args, **kw: real([sys.executable, "-c", "import time; time.sleep(20)"], **kw),
    )
    start = time.perf_counter()
    with pytest.raises(SourceError, match="did not answer"):
        list_containers()
    assert time.perf_counter() - start < 10


def test_cli_report_masks_secrets_and_lists_containers(docker, monkeypatch, capsys):
    model = RecordingModel("cause")
    monkeypatch.setattr(cli, "build_graph", lambda settings: build_graph(llm=model, retriever=no_runbooks))
    docker(logs=(0, fixture_text("secrets.log")), ps=(0, "web|nginx:1|Up 1 hour\n"))
    cli.main(["docker", "app", "--since", "2h"])
    report = capsys.readouterr().out
    assert "Incident report: container app (last 5,000 lines, since 2h)" in report
    for secret in ["AKIAIOSFODNN7EXAMPLE", "SuperSecret123", "hunter2xyz"]:
        assert secret not in report and secret not in model.calls[0][1].content
    cli.main(["docker"])
    assert "web   nginx:1  Up 1 hour" in capsys.readouterr().out


# --- live: short-lived containers from an image that is already on this machine ---

IMAGE = "postgres:17-alpine"


def image_ready() -> bool:
    try:
        return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


live = pytest.mark.skipif(not image_ready(), reason=f"needs Docker and the {IMAGE} image")


@pytest.fixture
def container():
    names = []

    def run(script, *options):
        name = f"incident-test-{uuid.uuid4().hex[:8]}"
        names.append(name)
        subprocess.run(
            ["docker", "run", "--pull", "never", "--network", "none", "--name", name, *options,
             "--entrypoint", "sh", IMAGE, "-c", script],
            capture_output=True, timeout=60,
        )
        return name

    yield run
    for name in names:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True, timeout=60)


@live
def test_live_both_streams_match_the_same_text_in_a_file(container):
    name = container("echo 'ERROR db: refused 1'; echo 'ERROR queue full' >&2; echo 'ERROR db: refused 2'")
    assert name in [row[0] for row in list_containers()]
    issues, _ = analyze_text(docker_logs(name))
    expected, _ = analyze_text("ERROR db: refused 1\nERROR queue full\nERROR db: refused 2")
    # Docker does not promise the order between the two streams, so compare the groups only
    assert {(i.signature, i.count) for i in issues} == {(i.signature, i.count) for i in expected}


@live
def test_live_silent_failure_and_missing_container(container):
    name = container("exit 3")
    assert docker_logs(name) == "Container state: exited, exit code 3\n\n"
    with pytest.raises(SourceError, match=f"No such container: nope-{name}. Available: .*{name}"):
        docker_logs(f"nope-{name}")


@live
def test_live_out_of_memory_kill(container):
    name = container("tail /dev/zero", "--memory", "24m", "--memory-swap", "24m")
    assert docker_logs(name).startswith("Container state: exited, exit code 137, OOMKilled")


@live
def test_live_docker_not_running(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "tcp://127.0.0.1:1")
    with pytest.raises(SourceError, match="Docker is not running"):
        list_containers()
