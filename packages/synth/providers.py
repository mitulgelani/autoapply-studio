"""The providers offered in the settings screen. All speak the OpenAI chat format."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse

from .groq import DEFAULT_MODEL as GROQ_MODEL


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    model: str     # a default only: providers retire names, so it stays editable
    env_key: str
    keys_url: str


# DeepSeek first: cheap, and it follows JSON instructions well.
PROVIDERS: dict[str, Provider] = {p.id: p for p in (
    Provider("deepseek", "DeepSeek (recommended)", "https://api.deepseek.com", "deepseek-chat",
             "DEEPSEEK_API_KEY", "https://platform.deepseek.com/api_keys"),
    Provider("gemini", "Gemini", "https://generativelanguage.googleapis.com/v1beta/openai",
             "gemini-flash-latest", "GEMINI_API_KEY", "https://aistudio.google.com/apikey"),
    Provider("groq", "Groq", "https://api.groq.com/openai/v1", GROQ_MODEL,
             "GROQ_API_KEY", "https://console.groq.com/keys"),
    Provider("custom", "OpenAI-compatible (custom)", "", "", "AUTOAPPLY_LLM_KEY", ""),
)}
DEFAULT_PROVIDER = "deepseek"


@dataclass(frozen=True)
class ProviderConfig:
    """What to call. Deliberately without the key, so printing or storing it is harmless."""

    provider: str
    base_url: str
    model: str

    @property
    def chat_url(self) -> str:
        return f"{self.base_url}/chat/completions"


def make_config(provider: str, base_url: str = "", model: str = "") -> ProviderConfig:
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}; choose from {', '.join(PROVIDERS)}")
    preset = PROVIDERS[provider]
    base_url = (base_url.strip() or preset.base_url).rstrip("/").removesuffix("/chat/completions")
    model = model.strip() or preset.model
    if not base_url:
        raise ValueError("enter the base URL of the provider")
    if not model:
        raise ValueError("enter a model name")
    parsed = urlparse(base_url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if not parsed.hostname or parsed.username is not None or parsed.query \
            or not (parsed.scheme == "https" or (local and parsed.scheme == "http")):
        raise ValueError("the base URL must start with https:// (http:// only for localhost), "
                         "so that the API key is never sent unencrypted")
    return ProviderConfig(provider, base_url, model)
