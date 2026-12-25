"""Mask obvious secrets before anything is printed or sent to the model (D8)."""

import re
from collections.abc import Callable

# No pattern may change the number of lines: reports match lines to their timestamps
_PATTERNS: list[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]]] = [
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S),
        lambda m: "[REDACTED PRIVATE KEY]" + "\n" * m.group(0).count("\n"),
    ),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED AWS KEY]"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED]"),
    # user:password@ in URLs
    (re.compile(r"(://[^:/\s@]+:)[^@\s]+(@)"), r"\1[REDACTED]\2"),
    # key=value, key: value, "key": "value"
    (
        re.compile(
            r"""(?i)(["']?\b(?:password|passwd|pwd|secret|token|api[_-]?key|"""
            r"""access[_-]?key|secret[_-]?access[_-]?key|aws_secret_access_key)\b["']?"""
            r"""\s*[=:]\s*["']?)([^\s"'&,;}]+)"""
        ),
        r"\1[REDACTED]",
    ),
]


def mask_secrets(text: str) -> str:
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text
