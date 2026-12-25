from langchain_core.language_models import BaseChatModel
from langchain_ollama import ChatOllama

from incident.config import Settings


def get_llm(settings: Settings | None = None) -> BaseChatModel:
    """Return the chat model chosen by LLM_PROVIDER (D2)."""
    s = settings or Settings()
    if s.llm_provider == "ollama":
        return ChatOllama(
            model=s.ollama_model,
            base_url=s.ollama_base_url,
            temperature=s.temperature,
            num_ctx=s.num_ctx,
        )
    raise ValueError(f"Unknown LLM_PROVIDER: {s.llm_provider!r}")
