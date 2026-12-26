"""Report which optional pieces of the toolchain are present on this machine."""
import importlib
import sys

print("python", sys.version.split()[0])
for name in ("pytest", "pydantic", "playwright", "PySide6"):
    try:
        importlib.import_module(name)
        print(name, "present")
    except ImportError as exc:
        print(name, "MISSING:", exc)
try:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        print("chromium", browser.version)
        browser.close()
except Exception as exc:  # diagnostic script: print whatever went wrong
    print("chromium launch failed:", str(exc)[:600])
