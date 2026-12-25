import pytest

from incident.redact import mask_secrets


@pytest.mark.parametrize(
    "line, secret",
    [
        ("key AKIAIOSFODNN7EXAMPLE denied", "AKIAIOSFODNN7EXAMPLE"),
        ("Authorization: Bearer abc.def-ghi_123", "abc.def-ghi_123"),
        ("password=hunter2xyz", "hunter2xyz"),
        ("PASSWORD: hunter2xyz", "hunter2xyz"),
        ('{"api_key": "sk-123456"}', "sk-123456"),
        ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG", "wJalrXUtnFEMI/K7MDENG"),
        ("token=t0ps3cret&user=bob", "t0ps3cret"),
        ("postgres://app:SuperSecret123@db:5432/app", "SuperSecret123"),
        ("-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----", "MIIabc"),
    ],
)
def test_secret_is_masked(line, secret):
    masked = mask_secrets(line)
    assert secret not in masked
    assert "REDACTED" in masked


def test_normal_text_unchanged():
    line = "2026-12-21 ERROR db: Connection attempt 3 failed: connection refused (host db:5432)"
    assert mask_secrets(line) == line


def test_url_user_kept():
    assert mask_secrets("postgres://app:pw1@db/app") == "postgres://app:[REDACTED]@db/app"
