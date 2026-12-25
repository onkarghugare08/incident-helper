import time

import pytest

from conftest import fixture_text
from incident.parser import analyze_text, classify, signature


@pytest.mark.parametrize(
    "line, level",
    [
        ("2026-12-21 INFO app started", 0),
        ("Nightly sync finished, 0 failed, 312 updated, 0 errors", 0),
        ("2026-12-21 WARN disk 85% full", 1),
        ("2026/12/22 [error] 31#31: upstream timed out", 2),
        ("npm ERR! code ENOENT", 2),
        ("FATAL: could not start", 3),
        ("Reason: OOMKilled", 3),
        ("Reason: CrashLoopBackOff", 2),
        ("Exit Code:    137", 2),
        ("process exited with code 0", 0),
        ("java.lang.IllegalStateException: bad state", 2),
        ('203.0.113.9 - - [22/Dec/2026:14:03:11 +0000] "GET /api HTTP/1.1" 502 157', 2),
        ('203.0.113.9 - - [22/Dec/2026:14:03:11 +0000] "GET /api HTTP/1.1" 200 157', 0),
        ("dial tcp 10.0.0.1:443: connection refused", 2),
    ],
)
def test_classify(line, level):
    assert classify(line) == level


def test_signature_merges_changing_parts():
    a = "2026-12-21 09:00:02 ERROR user 4812 not found from 10.0.0.5:3000 id=3f2a9c1e-1b2c-4d5e-8f90-123456789abc"
    b = "2026-12-22 11:30:59 ERROR user 77 not found from 192.168.1.9:80 id=00000000-aaaa-4bbb-8ccc-dddddddddddd"
    assert signature(a) == signature(b)
    assert signature(a) != signature("2026-12-21 ERROR order 12 not found")


def test_python_log_groups_and_tracebacks():
    issues, stats = analyze_text(fixture_text("python_app.log"))
    assert stats["groups"] == 3
    top, second = issues[0], issues[1]
    assert top.count == 5 and "connection refused" in top.example
    assert top.first_seen == "2026-12-21 09:00:02,460"
    assert top.last_seen == "2026-12-21 09:00:22,490"
    # traceback attached to the log line before it, not a separate group
    assert second.count == 3
    assert second.detail.startswith("psycopg2.OperationalError")
    assert any("pool.py" in c or "_connect" in c for c in second.context)


def test_nginx_repeats_become_one_group():
    issues, stats = analyze_text(fixture_text("nginx_error.log"))
    assert stats == {"lines": 10, "problem_lines": 9, "groups": 3}
    assert "upstream timed out" in issues[0].example and issues[0].count == 6
    assert issues[-1].severity == "WARN"


def test_k8s_oom_ranked_first():
    issues, _ = analyze_text(fixture_text("k8s_pod.log"))
    assert issues[0].severity == "FATAL" and "OOMKilled" in issues[0].example


def test_healthy_log_has_no_issues():
    issues, stats = analyze_text(fixture_text("healthy.log"))
    assert issues == [] and stats["problem_lines"] == 0


def test_secrets_masked_in_issues():
    issues, _ = analyze_text(fixture_text("secrets.log"), top=10)
    dump = repr(issues)
    for secret in ["AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI", "SuperSecret123", "eyJhbGci", "hunter2xyz", "MIIEow"]:
        assert secret not in dump


def test_json_lines():
    text = "\n".join(
        [
            '{"time": "2026-12-21T10:00:00Z", "level": "info", "msg": "ok"}',
            '{"time": "2026-12-21T10:00:01Z", "level": "error", "msg": "payment 17 failed"}',
            '{"time": "2026-12-21T10:00:09Z", "level": "error", "msg": "payment 18 failed"}',
        ]
    )
    issues, _ = analyze_text(text)
    assert len(issues) == 1 and issues[0].count == 2
    assert issues[0].first_seen == "2026-12-21T10:00:01Z"
    assert issues[0].last_seen == "2026-12-21T10:00:09Z"


def test_top_limit_and_ranking():
    lines = ["WARN cache slow"] * 50 + ["ERROR db down"] * 2 + ["ERROR queue full"] * 3
    issues, stats = analyze_text("\n".join(lines), top=2)
    assert stats["groups"] == 3
    assert [i.example for i in issues] == ["ERROR queue full", "ERROR db down"]


def test_colour_codes_are_removed():
    issues, _ = analyze_text("\x1b[31mERROR\x1b[0m db down password=\x1b[1mhunter2xyz\x1b[0m")
    assert issues[0].example == "ERROR db down password=[REDACTED]"


def test_big_log_is_fast():
    lines = [f"2026-12-21 10:{i % 60:02d}:00 INFO request {i} ok" for i in range(100_000)]
    lines[50_000] = "2026-12-21 10:00:00 ERROR worker 9 crashed"
    start = time.perf_counter()
    issues, stats = analyze_text("\n".join(lines))
    assert stats["lines"] == 100_000 and issues[0].count == 1
    assert time.perf_counter() - start < 10


def test_multiline_npm_error_is_one_event():
    issues, stats = analyze_text(fixture_text("docker_build.log"))
    assert stats["groups"] == 3
    npm = issues[0]
    assert "npm ERR! code ENOENT" in npm.example and "/app/package.json" in npm.detail
    assert any("exit code: 254" in i.example for i in issues)


def test_repeats_without_timestamps_are_not_joined():
    issues, _ = analyze_text("\n".join(["worker ERROR queue full"] * 4))
    assert len(issues) == 1 and issues[0].count == 4
