"""Client for any OpenAI-compatible chat endpoint. Standard library only.

The key is sent in one header to one host. It is removed from every error text, and redirects
are refused, because following one would carry the key to another server.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol

from ..core.keystore import scrub

MAX_PROMPT_CHARS = 40_000
MAX_REPLY_TOKENS = 8000


class LLMError(Exception):
    pass


class LLMClient(Protocol):
    def complete_json(self, purpose: str, system: str, user: str) -> dict[str, Any]: ...


# (url, headers, body, timeout) -> (status, headers, body)
Transport = Callable[[str, dict[str, str], bytes, float], tuple[int, dict[str, str], bytes]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # urllib then reports the 3xx as an HTTPError


_opener = urllib.request.build_opener(_NoRedirect)


def urllib_transport(url: str, headers: dict[str, str], body: bytes,
                     timeout: float) -> tuple[int, dict[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with _opener.open(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, \
                response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()


class ChatClient:
    def __init__(self, api_key: str, model: str, *, url: str,
                 on_call: Callable[[dict[str, Any]], None] | None = None,
                 price_per_mtok: tuple[float, float] | None = None, max_attempts: int = 4,
                 timeout_s: float = 60.0, transport: Transport = urllib_transport,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if not api_key:
            raise LLMError("no API key is set")
        self._key = api_key
        self.model = model
        self.url = url
        self.on_call = on_call or (lambda record: None)
        self.price = price_per_mtok  # (input, output) USD; None logs the cost as unknown
        self.max_attempts = max_attempts
        self.timeout_s = timeout_s
        self.transport = transport
        self.sleep = sleep

    def _post(self, payload: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
                   "User-Agent": "llm-json-client/1.0"}
        return self.transport(self.url, headers, json.dumps(payload).encode("utf-8"),
                              self.timeout_s)

    def ping(self) -> None:
        """One tiny real call, no retries. Raises LLMError with the provider's own words."""
        started = time.monotonic()
        error = ""
        try:
            status, _, raw = self._post({
                "model": self.model, "max_tokens": 16,
                "messages": [{"role": "user", "content": "Reply with OK."}]})
            if status != 200:
                error = self._error(status, raw)
        except (OSError, ValueError) as exc:
            error = scrub(f"network: {exc}", self._key)
        self._log("test_connection", not error, started, {}, error)
        if error:
            raise LLMError(error)

    def complete_json(self, purpose: str, system: str, user: str) -> dict[str, Any]:
        if len(system) + len(user) > MAX_PROMPT_CHARS:
            raise LLMError(f"prompt is over {MAX_PROMPT_CHARS} characters")
        payload = {
            "model": self.model, "temperature": 0, "max_tokens": MAX_REPLY_TOKENS,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }
        error = "no attempt made"
        for attempt in range(self.max_attempts):
            started = time.monotonic()
            retry_after, usage, result, retryable = 0.0, {}, None, True
            try:
                status, reply_headers, raw = self._post(payload)
            except OSError as exc:  # includes URLError and timeouts
                error = scrub(f"network: {exc}", self._key)
            else:
                if status == 200:
                    result, usage, error = _parse(raw)
                else:
                    error = self._error(status, raw)
                    # Groq answers 400 json_validate_failed when the model broke JSON mode.
                    retryable = status == 429 or status >= 500 \
                        or b"json_validate_failed" in raw
                    try:
                        retry_after = float(reply_headers.get("retry-after", 0))
                    except ValueError:
                        retry_after = 0.0
            self._log(purpose, result is not None, started, usage,
                      "" if result is not None else error)
            if result is not None:
                return result
            if not retryable:
                break
            if attempt + 1 < self.max_attempts:
                self.sleep(min(max(retry_after, 2.0 ** attempt), 60.0))
        raise LLMError(f"{purpose}: {error}")

    def _error(self, status: int, raw: bytes) -> str:
        message = _provider_message(raw)
        hint = ""
        if status in (400, 404) and "model" in message.lower():
            hint = f" (check the model name '{self.model}' in the provider's current model list)"
        return scrub(f"HTTP {status}: {message}", self._key)[:400] + hint

    def _log(self, purpose: str, ok: bool, started: float, usage: dict[str, Any],
             error: str) -> None:
        tokens_in, tokens_out = usage.get("prompt_tokens"), usage.get("completion_tokens")
        cost = None
        if self.price and tokens_in is not None and tokens_out is not None:
            cost = (tokens_in * self.price[0] + tokens_out * self.price[1]) / 1e6
        self.on_call({"purpose": purpose, "model": self.model, "ok": ok,
                      "latency_ms": int((time.monotonic() - started) * 1000),
                      "prompt_tokens": tokens_in, "completion_tokens": tokens_out,
                      "cost_usd": cost, "error": error})


def _provider_message(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace")
    try:
        data = json.loads(text)
        if isinstance(data, list):  # Gemini wraps its error in a list
            data = data[0]
        return str(data["error"]["message"])
    except (ValueError, KeyError, IndexError, TypeError):
        return text.strip() or "(empty reply)"


def _parse(raw: bytes) -> tuple[dict[str, Any] | None, dict[str, Any], str]:
    try:
        reply = json.loads(raw)
        usage = reply.get("usage") or {}
        choice = reply["choices"][0]
        content = choice["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        return None, {}, f"unexpected response shape: {exc!r}"
    try:
        parsed = json.loads(content)
    except (ValueError, TypeError) as exc:
        if choice.get("finish_reason") == "length":
            return None, usage, "the model's answer was cut off at its length limit"
        return None, usage, f"model returned invalid JSON: {exc}"
    if not isinstance(parsed, dict):
        return None, usage, "model returned JSON that is not an object"
    return parsed, usage, ""
