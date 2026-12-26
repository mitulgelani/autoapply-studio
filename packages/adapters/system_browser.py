"""Find and start the user's own Chrome or Edge, with a separate profile folder of ours.

The browser is started as an ordinary program with a local debugging port, so that Playwright
can attach to it. Nothing here hides automation, and the user's personal profile is never opened.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class BrowserUnavailable(RuntimeError):
    pass


class ProfileInUse(BrowserUnavailable):
    """Another window already has this profile open. A different browser would not help."""


@dataclass(frozen=True)
class SystemBrowser:
    id: str  # "chrome" or "msedge"
    name: str
    path: Path


@dataclass(frozen=True)
class _Known:
    id: str
    name: str
    exe: str
    windows: str  # below Program Files or the user's local app data
    mac: str
    commands: tuple[str, ...]


KNOWN = (
    _Known("chrome", "Google Chrome", "chrome.exe", "Google/Chrome/Application/chrome.exe",
           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
           ("chrome", "google-chrome", "google-chrome-stable")),
    _Known("msedge", "Microsoft Edge", "msedge.exe", "Microsoft/Edge/Application/msedge.exe",
           "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
           ("msedge", "microsoft-edge", "microsoft-edge-stable")),
)
NOT_FOUND = "Google Chrome or Microsoft Edge was not found. Install one of them, then try again."


def _registry_paths(exe: str) -> list[str]:
    """Where Windows itself would look for `exe` (the App Paths keys)."""
    if sys.platform != "win32":
        return []
    import winreg
    found = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        with suppress(OSError):
            found.append(str(winreg.QueryValue(
                root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}")).strip('" '))
    return found


def _candidates(known: _Known) -> Iterator[str]:
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        root = os.environ.get(variable)
        if root:
            yield str(Path(root) / known.windows)
    yield from _registry_paths(known.exe)
    if sys.platform == "darwin":
        yield known.mac
    for command in known.commands:
        yield shutil.which(command) or ""


def find_system_browser(only: str | None = None) -> SystemBrowser | None:
    """Chrome if installed, else Edge, else None. `only` asks for one of them by id."""
    for known in KNOWN:
        if only in (None, known.id):
            for candidate in _candidates(known):
                path = Path(candidate)
                # Absolute only: on Windows a PATH search also looks in the current folder.
                if candidate and path.is_absolute() and path.is_file():
                    return SystemBrowser(known.id, known.name, path)
    return None


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _endpoint(port: int) -> str | None:
    """The browser's debugging address once it listens. Never goes through a proxy."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/json/version", timeout=2) as reply:
            return str(json.load(reply)["webSocketDebuggerUrl"])
    except (OSError, ValueError, KeyError):
        return None


def start(browser: SystemBrowser, folder: Path, *, headless: bool = False,
          timeout_s: float = 20.0) -> tuple[Any, str]:
    """Start it on `folder` and return (process, debugging address)."""
    folder.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    command = [str(browser.path), f"--remote-debugging-port={port}",
               f"--user-data-dir={folder.resolve()}", "--no-first-run",
               "--no-default-browser-check"]
    if headless:
        command.append("--headless=new")
    try:
        process = subprocess.Popen([*command, "about:blank"], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise BrowserUnavailable(f"could not start {browser.name}: {exc}") from exc

    deadline = time.monotonic() + timeout_s
    exited = False
    while time.monotonic() < deadline:
        endpoint = _endpoint(port)
        if endpoint:
            return process, endpoint
        if not exited and process.poll() is not None:
            exited = True  # possibly only a starter, so give the real one a moment
            deadline = min(deadline, time.monotonic() + 3)
        time.sleep(0.2)
    if process.poll() is None:
        stop(process, wait_s=0)
        raise BrowserUnavailable(f"{browser.name} did not allow the app to connect")
    if process.returncode == 0:  # it handed over to a window that already has this profile
        raise ProfileInUse(f"{browser.name} is already open for this platform. Close that "
                           "window, then try again.")
    raise BrowserUnavailable(f"{browser.name} closed right after it started")


def stop(process: Any, wait_s: float = 10.0) -> None:
    """Wait for a browser that was asked to close, so its session is saved, then insist."""
    for insist in (process.terminate, process.kill):
        try:
            process.wait(wait_s)
            return
        except subprocess.TimeoutExpired:
            insist()
            wait_s = 5.0
    with suppress(subprocess.TimeoutExpired):
        process.wait(wait_s)
