"""Entry point of the packaged Windows app.

It fixes where the browser lives, offers to download Chromium when it is missing, then opens
the normal window. A failed download never stops the app: the user's own Chrome or Edge is tried
first anyway.

    AutoApplyStudio.exe                        open the app
    AutoApplyStudio.exe --self-test FILE       check the build, write a report, exit 0 or 1
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from typing import Any

from packages import __version__
from packages.ui.__main__ import build_parser
from packages.ui.__main__ import main as run_app
from packages.ui.service import default_data_dir

TITLE = "AutoApply Studio"
BROWSERS_ENV = "PLAYWRIGHT_BROWSERS_PATH"


# -- environment ------------------------------------------------------------------------
def prepare_environment() -> None:
    """A windowed build has no output streams, and a frozen Playwright looks for browsers
    inside the install folder. Both are settled here, before anything uses them."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))  # noqa: SIM115
    os.environ.setdefault(BROWSERS_ENV, str(default_data_dir() / "playwright-browsers"))


def chromium_folder() -> Path:
    """Where this Playwright version expects its Chromium."""
    from playwright._impl._driver import compute_driver_executable
    _, cli = compute_driver_executable()
    listing = json.loads((Path(cli).parent / "browsers.json").read_text(encoding="utf-8"))
    revision = next(b["revision"] for b in listing["browsers"] if b["name"] == "chromium")
    return Path(os.environ[BROWSERS_ENV]) / f"chromium-{revision}"


def chromium_installed() -> bool:
    # Playwright writes this file last, so a broken download does not count.
    return (chromium_folder() / "INSTALLATION_COMPLETE").is_file()


def edge_installed() -> bool:
    roots = (os.environ.get(name) for name in ("ProgramFiles(x86)", "ProgramFiles",
                                               "LOCALAPPDATA"))
    return any((Path(root) / "Microsoft/Edge/Application/msedge.exe").is_file()
               for root in roots if root)


def skip_marker() -> Path:
    return default_data_dir() / "chromium-skipped"


def needs_chromium() -> bool:
    if os.environ.get("AUTOAPPLY_BROWSER_CHANNEL"):
        return False  # the user picked an installed browser
    if chromium_installed():
        return False
    return not (skip_marker().exists() and edge_installed())


def install_command() -> list[str]:
    """`python -m playwright install chromium`, without needing a python.exe.

    In the packaged app sys.executable is the app itself, so the driver is called directly,
    which is all that `python -m playwright` does.
    """
    from playwright._impl._driver import compute_driver_executable
    return [*compute_driver_executable(), "install", "chromium"]


def manual_command() -> str:
    """The same thing for a person to paste into a Command Prompt or shell."""
    if not getattr(sys, "frozen", False):
        return f'"{sys.executable}" -m playwright install chromium'
    return (f'set "{BROWSERS_ENV}={os.environ[BROWSERS_ENV]}" && '
            + subprocess.list2cmdline(install_command()))


# -- first-run window --------------------------------------------------------------------
def _kill(process: Any) -> None:
    """Stop the download and the helper process it started."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.processId())],
                       stdin=subprocess.DEVNULL, capture_output=True, check=False,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        process.kill()
    process.waitForFinished(5000)


def download_chromium() -> tuple[str, str]:
    """Show progress until done. Returns ('installed' | 'skipped' | 'failed', output)."""
    from playwright._impl._driver import get_driver_env
    from PySide6 import QtCore, QtWidgets

    dialog = QtWidgets.QDialog()
    dialog.setWindowTitle(f"{TITLE}: first start")
    dialog.setMinimumWidth(460)
    layout = QtWidgets.QVBoxLayout(dialog)
    label = QtWidgets.QLabel(
        "Downloading the Chromium browser (one time, a few hundred MB).\n"
        "The app opens when this is finished. You can skip it if you have Microsoft Edge.")
    label.setWordWrap(True)
    bar = QtWidgets.QProgressBar()
    bar.setRange(0, 0)  # busy, until the first percentage arrives
    skip = QtWidgets.QPushButton("Skip")
    skip.clicked.connect(dialog.reject)
    for widget in (label, bar, skip):
        layout.addWidget(widget)

    environment = QtCore.QProcessEnvironment()
    for name, value in get_driver_env().items():
        environment.insert(name, value)
    process = QtCore.QProcess(dialog)
    process.setProcessEnvironment(environment)
    process.setProcessChannelMode(QtCore.QProcess.ProcessChannelMode.MergedChannels)
    output: list[str] = []

    def read() -> None:
        text = bytes(process.readAllStandardOutput().data()).decode("utf-8", "replace")
        output.append(text)
        percentages = re.findall(r"(\d{1,3})% of", text)
        if percentages:
            bar.setRange(0, 100)
            bar.setValue(int(percentages[-1]))

    def problem(error: Any) -> None:
        output.append(process.errorString())
        if error == QtCore.QProcess.ProcessError.FailedToStart:  # finished() never comes
            dialog.accept()

    process.readyReadStandardOutput.connect(read)
    process.errorOccurred.connect(problem)
    process.finished.connect(lambda *_: dialog.accept())
    command = install_command()
    QtCore.QTimer.singleShot(0, lambda: process.start(command[0], command[1:]))

    finished = dialog.exec() == QtWidgets.QDialog.DialogCode.Accepted
    if process.state() != QtCore.QProcess.ProcessState.NotRunning:
        _kill(process)
    if chromium_installed():
        return "installed", ""
    return ("failed" if finished else "skipped"), "".join(output)


def show_failure(detail: str) -> None:
    from PySide6 import QtCore, QtWidgets
    try:
        command = manual_command()
    except Exception as exc:  # the driver itself is missing: there is no command to offer
        command = f"(not available: {exc})"
    box = QtWidgets.QMessageBox()
    box.setIcon(QtWidgets.QMessageBox.Icon.Warning)
    box.setWindowTitle(TITLE)
    box.setText("The Chromium browser could not be installed. The app opens anyway and uses "
                "Google Chrome or Microsoft Edge if you have one of them.")
    box.setInformativeText("Check your internet connection and start the app again, or paste "
                           f"this into a Command Prompt:\n\n{command}")
    box.setDetailedText(detail[-4000:] or "No further details.")
    box.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
    box.exec()


def ensure_browser() -> None:
    """Never raises: the app is useful without Chromium."""
    from PySide6 import QtWidgets

    from packages.ui.app import STYLE

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    # Otherwise closing this window queues a quit that would end the main window at once.
    app.setQuitOnLastWindowClosed(False)
    try:
        if needs_chromium():
            result, output = download_chromium()
            if result == "failed":
                show_failure(output)
            elif result == "skipped" and edge_installed():
                skip_marker().parent.mkdir(parents=True, exist_ok=True)
                skip_marker().touch()
    except Exception:
        show_failure(traceback.format_exc())
    finally:
        app.setQuitOnLastWindowClosed(True)


# -- build check -----------------------------------------------------------------------------
def self_test(report: Path) -> int:
    """Used by CI: proves that the parts which only fail at run time are in the build."""
    lines = [f"{TITLE} {__version__}"]
    code = 0
    try:
        import docx  # noqa: F401
        import pypdf  # noqa: F401
        from playwright.sync_api import sync_playwright
        from PySide6 import QtWidgets

        from packages.core.keystore import system_keyring
        from packages.ui.app import _build_window

        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            window = _build_window(Path(folder))
            window.show()
            app.processEvents()
            window.close()
        lines.append(f"window: ok ({app.platformName()})")

        if sys.platform == "win32" and system_keyring() is None:
            raise RuntimeError("Windows Credential Manager is not usable through keyring")
        lines.append("keyring: ok")

        with sync_playwright() as playwright:
            expected = playwright.chromium.executable_path
        if expected and chromium_folder() not in Path(expected).parents:
            raise RuntimeError(f"Playwright expects {expected}, the launcher {chromium_folder()}")
        lines.append(f"playwright driver: ok ({chromium_folder().name})")

        if getattr(sys, "frozen", False):
            sample = Path(sys._MEIPASS) / "samples/sample_adapter.json"  # type: ignore[attr-defined]
            json.loads(sample.read_text(encoding="utf-8"))
            lines.append("sample adapter: ok")
    except Exception:
        lines.append(traceback.format_exc())
        code = 1
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return code


def main() -> int:
    prepare_environment()
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        return self_test(Path(sys.argv[2]))
    if build_parser().parse_args().command in (None, "gui"):
        ensure_browser()
    return run_app()


if __name__ == "__main__":
    sys.exit(main())
