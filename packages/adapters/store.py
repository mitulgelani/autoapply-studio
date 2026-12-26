"""Versioned adapter files: <root>/<user>/<portal>/v0001.json plus a 'current' pointer."""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

from .schema import AdapterInvalid, Json, rank_candidates, validate


def _write_atomic(path: Path, text: str) -> None:
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)


class AdapterStore:
    def __init__(self, root: str | Path, user_id: str = "local") -> None:
        self.root = Path(root)
        self.user_id = user_id

    def folder(self, portal: str) -> Path:
        for part in (portal, self.user_id):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", part):
                raise ValueError(f"unsafe folder name: {part!r}")
        return self.root / self.user_id / portal

    def versions(self, portal: str) -> list[int]:
        return sorted(int(p.stem[1:]) for p in self.folder(portal).glob("v[0-9]*.json"))

    def path(self, portal: str, version: int) -> Path:
        return self.folder(portal) / f"v{version:04d}.json"

    def current_version(self, portal: str) -> int | None:
        pointer = self.folder(portal) / "current"
        return int(pointer.read_text(encoding="utf-8")) if pointer.exists() else None

    def load(self, portal: str, version: int | None = None) -> Json:
        """Read and validate. A hand-edited file goes through exactly the same checks."""
        version = version or self.current_version(portal)
        if version is None:
            raise FileNotFoundError(f"no adapter for portal '{portal}'")
        path = self.path(portal, version)
        try:
            adapter = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise AdapterInvalid([f"{path.name}: not valid JSON: {exc}"]) from exc
        validate(adapter)
        if adapter["portal"] != portal or adapter["version"] != version:
            raise AdapterInvalid([f"{path}: portal/version do not match the file location"])
        return adapter

    def save(self, adapter: Json, note: str = "") -> Json:
        """Store as the next version and make it current. Older versions are never modified."""
        saved = copy.deepcopy(adapter)
        portal = str(saved.get("portal", ""))
        folder = self.folder(portal)
        parent = self.current_version(portal)
        saved["version"] = max(self.versions(portal), default=0) + 1
        saved.pop("parent_version", None)
        if parent is not None:
            saved["parent_version"] = parent
        if note:
            saved["note"] = note
        validate(saved)
        saved = rank_candidates(saved)
        folder.mkdir(parents=True, exist_ok=True)
        _write_atomic(self.path(portal, saved["version"]),
                      json.dumps(saved, indent=2, ensure_ascii=False) + "\n")
        _write_atomic(folder / "current", str(saved["version"]))
        return saved

    def rollback(self, portal: str, version: int) -> Json:
        adapter = self.load(portal, version)
        _write_atomic(self.folder(portal) / "current", str(version))
        return adapter
