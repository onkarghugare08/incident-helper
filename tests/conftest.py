from pathlib import Path

import httpx
import pytest
from langchain_core.messages import AIMessage

FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class RecordingModel:
    """Fake chat model: records the messages, returns a fixed reply (or raises)."""

    def __init__(self, reply: str = "Likely cause: test.", error: Exception | None = None):
        self.calls: list = []
        self.reply = reply
        self.error = error

    def invoke(self, messages):
        self.calls.append(messages)
        if self.error:
            raise self.error
        return AIMessage(self.reply)


def no_runbooks(queries):
    """Retriever for offline tests: never matches."""
    return [None] * len(queries)


def ollama_ready(model: str = "qwen2.5:1.5b") -> bool:
    try:
        tags = httpx.get("http://127.0.0.1:11434/api/tags", timeout=2).json()
    except Exception:
        return False
    return any(m.get("name") == model for m in tags.get("models", []))


@pytest.fixture
def model():
    return RecordingModel()
