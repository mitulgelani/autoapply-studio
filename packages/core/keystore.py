"""API keys: the operating system's keyring when it works, otherwise a private file.

A key is filed under provider *and* host, so pointing a provider at another server does not
quietly send it the old key. Keys never go into SQLite, the event log or an error message.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

SERVICE = "AutoApplyStudio"
FILE_WARNING = ("No system keyring is available, so the key is saved in a plain file that only "
                "your user account should be able to read: {path}. "
                "Install 'keyring' for encrypted storage.")


def mask(key: str) -> str:
    """Enough to recognise a key, never enough to use it."""
    return "••••" + key[-4:] if len(key) >= 16 else "••••"


def scrub(text: str, key: str) -> str:
    """Remove a key from text that came back from a server."""
    return text.replace(key, "<key>") if key else text


def system_keyring() -> Any | None:
    try:
        import keyring
        backend = keyring.get_keyring()
        usable = "fail" not in type(backend).__module__ and float(backend.priority) > 0
    except Exception:  # a missing or broken backend only means: use the file
        return None
    return keyring if usable else None


class KeyStore:
    def __init__(self, data_dir: Path, user_id: str = "local", keyring: Any = ...) -> None:
        self.path = data_dir / "keys.json"
        self.user_id = user_id
        self.keyring = system_keyring() if keyring is ... else keyring

    def _name(self, provider: str, base_url: str) -> str:
        return f"{self.user_id}:{provider}:{urlparse(base_url).netloc.lower()}"

    def set(self, provider: str, base_url: str, key: str) -> str:
        """Save a key. Returns a warning to show the user, or ''."""
        key = key.strip()
        if not key or re.search(r"\s", key) or not key.isascii():
            raise ValueError("that does not look like an API key")
        name = self._name(provider, base_url)
        if self.keyring is not None:
            try:
                self.keyring.set_password(SERVICE, name, key)
            except Exception:  # locked or unavailable keyring: fall back, with the warning
                pass
            else:
                self._write({k: v for k, v in self._read().items() if k != name})
                return ""
        self._write({**self._read(), name: key})
        return FILE_WARNING.format(path=self.path)

    def get(self, provider: str, base_url: str) -> str | None:
        name = self._name(provider, base_url)
        saved = self._read().get(name)  # present only when the keyring was not usable
        if saved is None and self.keyring is not None:
            try:
                saved = self.keyring.get_password(SERVICE, name)
            except Exception:
                saved = None
        return saved or None

    def delete(self, provider: str, base_url: str) -> None:
        name = self._name(provider, base_url)
        self._write({k: v for k, v in self._read().items() if k != name})
        if self.keyring is not None:
            try:
                self.keyring.delete_password(SERVICE, name)
            except Exception:  # it was not stored there
                pass

    def _read(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):  # damaged: the user enters the key again
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, keys: dict[str, str]) -> None:
        if not keys:
            self.path.unlink(missing_ok=True)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name("keys.json.tmp")
        temp.unlink(missing_ok=True)
        # Created 0600 rather than tightened afterwards, so it is never readable by others.
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(keys, handle)
        os.replace(temp, self.path)
