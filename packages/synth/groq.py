"""Groq defaults for the shared chat client, configured from the environment."""
from __future__ import annotations

import os
from typing import Any

from .llm import ChatClient, LLMClient, LLMError

__all__ = ["DEFAULT_MODEL", "DEFAULT_URL", "GroqClient", "LLMClient", "LLMError"]

DEFAULT_MODEL = "llama-3.3-70b-versatile"  # override with GROQ_MODEL or in the provider screen
DEFAULT_URL = "https://api.groq.com/openai/v1/chat/completions"


class GroqClient(ChatClient):
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL, *, url: str = DEFAULT_URL,
                 **kwargs: Any) -> None:
        super().__init__(api_key, model, url=url, **kwargs)

    @classmethod
    def from_env(cls, **kwargs: Any) -> GroqClient | None:
        """None without a key: the app then runs on hand-written or saved adapters."""
        key = os.environ.get("GROQ_API_KEY", "").strip()
        if not key:
            return None
        kwargs.setdefault("model", os.environ.get("GROQ_MODEL") or DEFAULT_MODEL)
        return cls(key, **kwargs)
