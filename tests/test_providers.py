from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from packages.core.keystore import KeyStore, mask
from packages.synth.llm import LLMError
from packages.synth.providers import DEFAULT_PROVIDER, PROVIDERS, make_config
from packages.ui.__main__ import main
from packages.ui.service import StudioService

KEY = "sk-test-0123456789abcdef"
DEEPSEEK = "https://api.deepseek.com"


@pytest.fixture(autouse=True)
def no_keys_in_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [p.env_key for p in PROVIDERS.values()] + ["GROQ_MODEL"]:
        monkeypatch.delenv(name, raising=False)


class Server:
    """Stands in for the network: records requests, returns one fixed answer."""

    def __init__(self, status: int, body: Any) -> None:
        self.status, self.body = status, body
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    def __call__(self, url: str, headers: dict[str, str], body: bytes,
                 timeout: float) -> tuple[int, dict[str, str], bytes]:
        self.requests.append((url, headers, json.loads(body)))
        return self.status, {}, json.dumps(self.body).encode()


@pytest.fixture
def server() -> Server:
    return Server(200, {"choices": [{"message": {"content": "OK"}}]})


@pytest.fixture
def service(tmp_path: Path, server: Server) -> Iterator[StudioService]:
    s = StudioService(tmp_path, transport=server, keyring=None)
    yield s
    s.close()


# -- configuration ------------------------------------------------------------------------
def test_deepseek_is_the_default(service: StudioService) -> None:
    config = service.provider_config()
    assert DEFAULT_PROVIDER == next(iter(PROVIDERS)) == "deepseek"
    assert (config.provider, config.base_url, config.model) == (
        "deepseek", DEEPSEEK, "deepseek-chat")
    assert config.chat_url == "https://api.deepseek.com/chat/completions"


@pytest.mark.parametrize("provider, url, model, problem", [
    ("nope", "", "", "unknown provider"),
    ("custom", "", "m", "base URL"),
    ("custom", "https://llm.example/v1", "", "model name"),
    ("custom", "http://llm.example/v1", "m", "https://"),
    ("custom", "https://user:pw@llm.example", "m", "https://"),
])
def test_bad_configuration_is_refused(provider: str, url: str, model: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        make_config(provider, url, model)


def test_model_and_url_are_editable() -> None:
    assert make_config("deepseek", model=" deepseek-reasoner ").model == "deepseek-reasoner"
    assert make_config("custom", "http://localhost:11434/v1/", "m").chat_url \
        == "http://localhost:11434/v1/chat/completions"


# -- test connection -------------------------------------------------------------------------
def test_connection_makes_one_tiny_call(service: StudioService, server: Server) -> None:
    service.test_connection(service.provider_config(), KEY)
    (url, headers, body), = server.requests
    assert url == "https://api.deepseek.com/chat/completions"
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert body["model"] == "deepseek-chat" and body["max_tokens"] <= 16


def test_connection_failure_shows_the_providers_message(
        service: StudioService, server: Server) -> None:
    server.status, server.body = 402, {"error": {"message": "Insufficient Balance"}}
    with pytest.raises(LLMError, match="HTTP 402: Insufficient Balance"):
        service.test_connection(service.provider_config(), KEY)
    assert len(server.requests) == 1  # no retries
    server.status, server.body = 400, {"error": {"message": "Model Not Exist"}}
    with pytest.raises(LLMError, match="check the model name 'deepseek-chat'"):
        service.test_connection(service.provider_config(), KEY)


# -- the key ------------------------------------------------------------------------------------
def test_key_never_reaches_a_log_an_error_or_the_database(
        service: StudioService, server: Server, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    config = service.provider_config()
    service.save_provider(config, KEY)
    server.status, server.body = 401, {"error": {"message": f"bad key {KEY} supplied"}}
    with pytest.raises(LLMError) as caught:
        service.test_connection(config)
    client = service.llm()
    assert client is not None
    with pytest.raises(LLMError):
        client.complete_json("test", "json", "x")
    assert KEY not in str(caught.value) and "<key>" in str(caught.value)
    assert KEY not in repr(client) + repr(config) + service.masked_key(config)

    calls = [dict(r) for r in service.store.db.execute("SELECT * FROM llm_calls")]
    assert len(calls) == 2 and KEY not in json.dumps(calls)
    assert KEY not in json.dumps(service.store.events())
    service.close()
    for path in tmp_path.glob("studio.db*"):
        assert KEY.encode() not in path.read_bytes()

    assert main(["--data", str(tmp_path), "provider"]) == 0
    assert KEY not in "".join(capsys.readouterr())


def test_key_file_is_private_and_comes_with_a_warning(tmp_path: Path) -> None:
    keys = KeyStore(tmp_path, keyring=None)
    assert "plain file" in keys.set("deepseek", DEEPSEEK, KEY)
    assert keys.get("deepseek", DEEPSEEK) == KEY
    if os.name == "posix":
        assert keys.path.stat().st_mode & 0o777 == 0o600
    keys.delete("deepseek", DEEPSEEK)
    assert keys.get("deepseek", DEEPSEEK) is None and not keys.path.exists()


def test_key_is_not_reused_for_another_server(tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    keys = KeyStore(tmp_path, keyring=None)
    keys.set("deepseek", DEEPSEEK, KEY)
    assert keys.get("deepseek", "https://elsewhere.example") is None
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    service = StudioService(tmp_path, keyring=None)
    assert service._key(make_config("deepseek", "https://elsewhere.example")) is None
    service.close()


class FakeKeyring:
    def __init__(self, broken: bool = False) -> None:
        self.saved: dict[tuple[str, str], str] = {}
        self.broken = broken

    def set_password(self, service: str, name: str, key: str) -> None:
        if self.broken:
            raise RuntimeError("locked")
        self.saved[service, name] = key

    def get_password(self, service: str, name: str) -> str | None:
        return self.saved.get((service, name))


def test_keyring_is_preferred_and_a_broken_one_falls_back(tmp_path: Path) -> None:
    good = KeyStore(tmp_path / "a", keyring=FakeKeyring())
    assert good.set("deepseek", DEEPSEEK, KEY) == ""
    assert good.get("deepseek", DEEPSEEK) == KEY and not good.path.exists()
    broken = KeyStore(tmp_path / "b", keyring=FakeKeyring(broken=True))
    assert "plain file" in broken.set("deepseek", DEEPSEEK, KEY)
    assert broken.get("deepseek", DEEPSEEK) == KEY


def test_mask() -> None:
    assert mask(KEY) == "••••cdef" and mask("short") == "••••"
    with pytest.raises(ValueError):
        KeyStore(Path("unused"), keyring=None).set("deepseek", DEEPSEEK, "two words")
