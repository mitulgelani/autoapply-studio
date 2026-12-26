from __future__ import annotations

import json
from pathlib import Path

import pytest

from packages.ui.__main__ import main
from tests.fakes import make_adapter


def test_cli_works_without_qt_browser_or_key(
        tmp_path: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    base = ["--data", str(tmp_path / "data")]
    source = tmp_path / "adapter.json"
    source.write_text(json.dumps(make_adapter()), encoding="utf-8")

    assert main([*base, "set", "full_name", "Asha Example"]) == 0
    assert main([*base, "import-adapter", str(source)]) == 0
    assert main([*base, "profile"]) == 0
    assert "Asha Example" in capsys.readouterr().out
    assert main([*base, "set", "nonsense", "x"]) == 1
    assert main([*base, "approve", "fixture"]) == 1  # no dry run yet
    assert "no completed dry run" in capsys.readouterr().err


def test_window_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    widgets = pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)
    from packages.ui import app as gui
    qt = widgets.QApplication.instance() or widgets.QApplication([])
    window = gui._build_window(tmp_path / "data")
    for row in range(len(gui.SCREENS)):
        window.nav.setCurrentRow(row)
        qt.processEvents()
        assert window.stack.currentIndex() == row
    window.close()
