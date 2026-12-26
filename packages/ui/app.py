"""PySide6 shell. Thin on purpose: every action goes through StudioService.

Browser and network work runs on a worker thread with its own StudioService, because neither
SQLite connections nor Playwright's sync API may cross threads.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .. import __version__
from ..adapters.session import BUNDLED
from ..adapters.signin import GOOGLE_REJECTED, MESSAGES, SIGNED_IN
from ..core.profile_schema import FIELDS
from ..core.resume import IMPORT_KEYS, SUGGESTED, ImportedField, ResumeImport
from ..synth.providers import PROVIDERS, ProviderConfig, make_config
from . import help as texts
from .service import StudioService

try:
    from PySide6 import QtCore, QtWidgets
except ImportError:
    QtCore = QtWidgets = None  # type: ignore[assignment]

SCREENS = ("1  Resume", "2  AI provider", "3  Connect platform", "4  Learn platform",
           "5  Your answers", "6  Dry run and review", "7  Live", "Activity log", "Settings")
RESUME, PROVIDER, CONNECT, LEARN, ANSWERS, REVIEW, LIVE, LOG, SETTINGS = range(len(SCREENS))

STAGE_TEXT = {
    "search": "Search with exactly the job title and location entered above. When the results "
              "show, click Continue.",
    "job": "Open one job you could apply to, then click Continue.",
    "form": "Open its application form. Do NOT submit it. Then click Continue.",
    "challenge": MESSAGES["challenge"] + " Then click Continue.",
}

STYLE = """
QWidget { background: #14171c; color: #e7e9ec; font-size: 13px; }
QListWidget#nav { background: #0f1216; border: none; padding: 8px; }
QListWidget#nav::item { padding: 9px 10px; border-radius: 6px; }
QListWidget#nav::item:selected { background: #262c35; color: #ffffff; }
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget, QListWidget {
  background: #1c2027; border: 1px solid #333a45; border-radius: 5px; padding: 5px; }
QPushButton { background: #2a313b; border: 1px solid #3a4350; border-radius: 6px;
  padding: 7px 14px; }
QPushButton:hover { background: #343d49; }
QPushButton:disabled { color: #6d7582; background: #1c2027; }
QHeaderView::section { background: #1c2027; border: none; padding: 6px; }
QLabel#hint, QLabel#heading { font-size: 14px; font-weight: 600; }
QLabel#detail, QLabel#empty { color: #a9b1bc; }
QLabel#warning { color: #f0c674; }
QFrame#panel { background: #1c2027; border: 1px solid #4a5565; border-radius: 6px; }
QFrame#panel QLabel { background: transparent; }
"""


def run_gui(data_dir: Path | None = None) -> int:
    if QtWidgets is None:
        print("PySide6 is not installed. Install the 'gui' extra, or use the command line: "
              "python -m packages.ui --help", file=sys.stderr)
        return 2
    # The packaged launcher already made one for its first-run window.
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv[:1])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    window = _build_window(data_dir)
    window.show()
    return int(app.exec())


def _as_text(value: Any, kind: str) -> str:
    if isinstance(value, list):
        return ("\n" if kind == "lines" else ", ").join(map(str, value))
    return str(value)


def _build_window(data_dir: Path | None) -> Any:
    class Worker(QtCore.QThread):
        succeeded = QtCore.Signal(object)
        failed = QtCore.Signal(str)
        stage = QtCore.Signal(str)
        signin = QtCore.Signal(str)
        opened = QtCore.Signal(object)

        def __init__(self, job: Callable[[StudioService, Any], Any]) -> None:
            super().__init__()
            self.job = job
            self.resume = threading.Event()
            self.stop = threading.Event()

        def wait_for_user(self, stage: str, page: Any) -> None:
            self.resume.clear()
            self.stage.emit(STAGE_TEXT[stage])
            while not self.resume.is_set():
                if self.stop.is_set():
                    raise RuntimeError("Stopped.")
                page.wait_for_timeout(200)  # keeps Playwright's event loop alive

        def login_state(self, state: str) -> None:
            self.signin.emit(state)

        def browser_opened(self, session: Any) -> None:
            # Text only: the page itself must not leave this thread.
            self.opened.emit((session.browser, session.warning))

        def login_finished(self) -> bool:
            if self.stop.is_set():
                raise RuntimeError("Stopped before you were signed in.")
            return self.resume.is_set()

        def run(self) -> None:
            service = None
            try:
                service = StudioService(data_dir)
                result = self.job(service, self)
            except Exception as exc:  # shown to the user; nothing is swallowed
                self.failed.emit(str(exc) or type(exc).__name__)
            else:
                self.succeeded.emit(result)
            finally:
                if service is not None:
                    service.close()

    class ImportRow:
        """One profile field on the resume screen: an editor, its origin, a confirm box."""

        def __init__(self, spec: Any, form: Any) -> None:
            self.spec = spec
            self.origin = ""
            self.multiline = spec.kind in ("lines", "longtext")
            self.edit = QtWidgets.QPlainTextEdit() if self.multiline else QtWidgets.QLineEdit()
            if self.multiline:
                self.edit.setFixedHeight(84)
            self.note = QtWidgets.QLabel()
            self.note.setFixedWidth(150)
            self.confirm = QtWidgets.QCheckBox("Correct")
            self.confirm.setVisible(False)
            self.changed = False
            self.edit.textChanged.connect(self._edited)
            line = QtWidgets.QHBoxLayout()
            line.addWidget(self.edit, 1)
            line.addWidget(self.note)
            line.addWidget(self.confirm)
            form.addRow(spec.label, line)

        def text(self) -> str:
            return str(self.edit.toPlainText() if self.multiline else self.edit.text()).strip()

        def show(self, value: Any, origin: str) -> None:
            """`origin` is '' for a value that is already stored."""
            text = _as_text(value, self.spec.kind)
            self.edit.blockSignals(True)
            if self.multiline:
                self.edit.setPlainText(text)
            else:
                self.edit.setText(text)
            self.edit.blockSignals(False)
            self.origin = origin
            self.changed = bool(origin)
            self.confirm.setChecked(False)
            self.confirm.setVisible(origin == SUGGESTED)
            self.note.setText("suggested: confirm" if origin == SUGGESTED else origin)

        def _edited(self) -> None:
            """Typing over a suggestion makes it the user's own answer."""
            self.changed = True
            self.origin = "typed"
            self.confirm.setVisible(False)
            self.note.setText("edited")

        def field(self) -> ImportedField:
            return ImportedField(self.spec.key, self.text(), self.origin,
                                 confirmed=self.confirm.isChecked())

    class Window(QtWidgets.QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self.service = StudioService(data_dir)
            self.worker: Any = None
            self.on_done: Callable[[Any], None] | None = None
            self.imported: ResumeImport | None = None
            self.resume_file: Path | None = None
            self.login_portal: str | None = None  # while a login window is open
            self.login_browser = BUNDLED
            self.reopen: str | None = None  # log in again, in the user's own browser
            self.setWindowTitle("AutoApply Studio")
            self.resize(1080, 760)

            self.portal = QtWidgets.QComboBox()
            self.query = QtWidgets.QLineEdit(placeholderText="Job title to search for")
            self.location = QtWidgets.QLineEdit(placeholderText="Location (optional)")
            top = QtWidgets.QHBoxLayout()
            for widget in (self.portal, self.query, self.location):
                top.addWidget(widget)
            self.help_button = self._button("Help", self._show_help)
            top.addWidget(self.help_button)
            self.intro = self._intro()
            self.help = self._help()

            self.nav = QtWidgets.QListWidget(objectName="nav")
            self.nav.addItems(list(SCREENS))
            self.nav.setFixedWidth(190)
            self.stack = QtWidgets.QStackedWidget()
            for build in (self._resume, self._provider, self._connect, self._learn, self._answers,
                          self._review, self._live, self._log, self._settings):
                self.stack.addWidget(build())
            body = QtWidgets.QHBoxLayout()
            body.addWidget(self.nav)
            body.addWidget(self.stack, 1)

            self.status = QtWidgets.QLabel("Ready")
            self.status.setWordWrap(True)
            self.proceed = QtWidgets.QPushButton("Continue")
            self.proceed.clicked.connect(self._continue)
            self.cancel = QtWidgets.QPushButton("Stop")
            self.cancel.clicked.connect(self._stop)
            bottom = QtWidgets.QHBoxLayout()
            bottom.addWidget(self.status, 1)
            bottom.addWidget(self.proceed)
            bottom.addWidget(self.cancel)

            root = QtWidgets.QWidget()
            layout = QtWidgets.QVBoxLayout(root)
            layout.addLayout(top)
            layout.addWidget(self.intro)
            layout.addLayout(body, 1)
            layout.addLayout(bottom)
            self.setCentralWidget(root)

            self._load_portals()
            self._show_profile()
            self._load_provider(self.service.provider_config().provider)
            self.provider.currentIndexChanged.connect(
                lambda _: self._load_provider(self.provider.currentData()))
            self.nav.currentRowChanged.connect(self._show_screen)
            self.portal.currentIndexChanged.connect(lambda _: self._portal_changed())
            self._busy(False)
            self.nav.setCurrentRow(RESUME)

        # -- building blocks -----------------------------------------------------
        @staticmethod
        def _label(text: str = "", name: str = "") -> Any:
            label = QtWidgets.QLabel(text, objectName=name)
            label.setWordWrap(True)
            return label

        def _screen(self, row: int, detail: str = "") -> tuple[Any, Any]:
            """Every screen starts with one line: what it does and what comes next."""
            widget = QtWidgets.QWidget()
            layout = QtWidgets.QVBoxLayout(widget)
            layout.addWidget(self._label(texts.HINTS[row], "hint"))
            if detail:
                layout.addWidget(self._label(detail, "detail"))
            return widget, layout

        def _with_empty(self, layout: Any, view: Any, text: str) -> Any:
            """Show `text` in place of `view` while it has nothing in it."""
            view.empty = self._label(text, "empty")
            view.empty.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop)
            layout.addWidget(view, 1)
            layout.addWidget(view.empty, 1)
            return view

        @staticmethod
        def _show_empty(view: Any, empty: bool) -> None:
            view.setVisible(not empty)
            view.empty.setVisible(empty)

        def _button(self, title: str, action: Callable[[], None]) -> Any:
            button = QtWidgets.QPushButton(title)
            button.clicked.connect(lambda _=False: self._guard(action))
            return button

        @staticmethod
        def _row(layout: Any, *widgets: Any) -> None:
            line = QtWidgets.QHBoxLayout()
            for widget in widgets:
                line.addWidget(widget)
            line.addStretch(1)
            layout.addLayout(line)

        @staticmethod
        def _table(headers: tuple[str, ...]) -> Any:
            table = QtWidgets.QTableWidget(0, len(headers))
            table.setHorizontalHeaderLabels(list(headers))
            table.horizontalHeader().setStretchLastSection(True)
            table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setWordWrap(True)
            return table

        def _fill(self, table: Any, rows: list[tuple[Any, ...]]) -> None:
            self._show_empty(table, not rows)
            table.setRowCount(len(rows))
            for r, row in enumerate(rows):
                for c, value in enumerate(row):
                    item = QtWidgets.QTableWidgetItem(str(value))
                    item.setToolTip(str(value))  # long answers stay readable in full
                    table.setItem(r, c, item)
            table.resizeRowsToContents()

        # -- help ----------------------------------------------------------------
        def _intro(self) -> Any:
            """Shown above the screens until it is dismissed once. Not a dialog, so it never
            blocks the app."""
            panel = QtWidgets.QFrame(objectName="panel")
            layout = QtWidgets.QVBoxLayout(panel)
            layout.addWidget(self._label("How it works", "heading"))
            for line in texts.HOW_IT_WORKS:
                layout.addWidget(self._label(line))
            self._row(layout, self._button("Start with my resume", self._start_intro),
                      self._button("Skip", self._dismiss_intro))
            if self.service.store.setting("seen_how_it_works", False):
                panel.setVisible(False)  # never True here: it would open as its own window
            return panel

        def _dismiss_intro(self) -> None:
            self.service.store.set_setting("seen_how_it_works", True)
            self.intro.setVisible(False)

        def _start_intro(self) -> None:
            self._dismiss_intro()
            self.nav.setCurrentRow(RESUME)

        def _help(self) -> Any:
            """Stays open next to the main window, so it can be read while following a step."""
            dialog = QtWidgets.QDialog(self)
            dialog.setWindowTitle("Help")
            dialog.resize(560, 640)
            content = QtWidgets.QWidget()
            layout = QtWidgets.QVBoxLayout(content)
            layout.addWidget(self._label("The steps, in order", "heading"))
            self.help_steps = []
            for row, step in enumerate(texts.STEPS):
                line = QtWidgets.QHBoxLayout()
                line.addWidget(self._label(f"{row + 1}. {step.title}. {step.text}"), 1)
                link = self._button("Go to step", lambda row=row: self.nav.setCurrentRow(row))
                self.help_steps.append(link)
                line.addWidget(link)
                layout.addLayout(line)
            for title, text in texts.SECTIONS:
                layout.addWidget(self._label(title, "heading"))
                layout.addWidget(self._label(text))
                if title == texts.SIGN_IN_PROBLEMS:
                    self._row(layout, self._button(texts.OWN_BROWSER, self._use_own_browser))
            layout.addStretch(1)
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(content)
            QtWidgets.QVBoxLayout(dialog).addWidget(scroll)
            return dialog

        def _show_help(self) -> None:
            self.help.show()
            self.help.raise_()
            self.help.activateWindow()

        # -- screens -------------------------------------------------------------
        def _resume(self) -> Any:
            widget, layout = self._screen(
                RESUME, "PDF, DOCX or TXT. Nothing is stored before you click Save profile. Empty "
                "fields are asked for later, never guessed.")
            self.fill_gaps = self._button("Suggest missing fields with AI", self._do_suggest)
            self.fill_gaps.setEnabled(False)
            self._row(layout, self._button("Import resume...", self._do_import), self.fill_gaps,
                      self._button("Save profile", self._save_profile))
            form = QtWidgets.QFormLayout()
            self.rows = {spec.key: ImportRow(spec, form) for spec in FIELDS}
            holder = QtWidgets.QWidget()
            holder.setLayout(form)
            scroll = QtWidgets.QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(holder)
            layout.addWidget(scroll, 1)
            return widget

        def _provider(self) -> Any:
            widget, layout = self._screen(
                PROVIDER, "The AI is used to learn a platform and to repair what it learned, never "
                "for each application. The key is stored on this computer and sent only to the "
                "provider you choose.")
            form = QtWidgets.QFormLayout()
            self.provider = QtWidgets.QComboBox()
            for preset in PROVIDERS.values():
                self.provider.addItem(preset.name, preset.id)
            self.api_key = QtWidgets.QLineEdit()
            self.api_key.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
            self.reveal = QtWidgets.QCheckBox("Show")
            self.reveal.toggled.connect(lambda on: self.api_key.setEchoMode(
                QtWidgets.QLineEdit.EchoMode.Normal if on
                else QtWidgets.QLineEdit.EchoMode.Password))
            key_line = QtWidgets.QHBoxLayout()
            key_line.addWidget(self.api_key, 1)
            key_line.addWidget(self.reveal)
            self.model = QtWidgets.QLineEdit()
            self.base_url = QtWidgets.QLineEdit()
            self.key_help = QtWidgets.QLabel()
            self.key_help.setOpenExternalLinks(True)
            form.addRow("Provider", self.provider)
            form.addRow("API key", key_line)
            form.addRow("", self.key_help)
            form.addRow("Model", self.model)
            form.addRow("Base URL", self.base_url)
            layout.addLayout(form)
            self._row(layout, self._button("Test connection", self._do_test),
                      self._button("Save", self._save_provider))
            self.provider_result = QtWidgets.QLabel()
            self.provider_result.setWordWrap(True)
            layout.addWidget(self.provider_result)
            layout.addStretch(1)
            return widget

        def _connect(self) -> Any:
            widget, layout = self._screen(
                CONNECT, "The login window is your own Chrome or Edge, with a separate profile. Your "
                "password is typed there, never here. If a CAPTCHA or one-time code appears, "
                "finish it yourself in that window. Platform not in the list? Add its address.")
            self.custom_url = QtWidgets.QLineEdit(placeholderText="https://jobs.example.com")
            self.custom_url.setMinimumWidth(320)
            self._row(layout, self._button("Open login window", self._do_login))
            self._row(layout, self.custom_url,
                      self._button("Add this platform", self._add_portal))
            self.connection = QtWidgets.QLabel()
            self.connection.setWordWrap(True)
            layout.addWidget(self.connection)
            self.browser_warning = self._label(name="warning")
            self.browser_warning.setVisible(False)
            layout.addWidget(self.browser_warning)

            self.google_panel = QtWidgets.QFrame(objectName="panel")
            inside = QtWidgets.QVBoxLayout(self.google_panel)
            self.google_text = self._label(name="heading")
            inside.addWidget(self.google_text)
            self.own_browser = self._button(texts.OWN_BROWSER, self._use_own_browser)
            self._row(inside, self.own_browser)
            self.email_text = self._label(texts.EMAIL_INSTEAD)
            inside.addWidget(self.email_text)
            self.google_panel.setVisible(False)
            layout.addWidget(self.google_panel)
            layout.addStretch(1)
            return widget

        def _learn(self) -> Any:
            widget, layout = self._screen(
                LEARN, "You open three pages: the results, one job and its application form. The AI "
                "reads their structure, not what you typed into them, and writes an adapter: a "
                "small file that says where each answer goes. Read the result before you go on.")
            self.learn = self._button("Learn this platform", self._do_learn)
            self._row(layout, self.learn,
                      self._button("Import an adapter file...", self._do_import_adapter))
            self.summary = QtWidgets.QPlainTextEdit(readOnly=True)
            layout.addWidget(self.summary, 1)
            return widget

        def _answers(self) -> Any:
            widget, layout = self._screen(
                ANSWERS, "Double-click a question to answer it. Your answer is stored once and "
                "reused word for word.")
            self.questions = QtWidgets.QListWidget()
            self.questions.itemDoubleClicked.connect(
                lambda item: self._guard(lambda: self._answer(item)))
            self._with_empty(layout, self.questions, texts.EMPTY_QUESTIONS)
            return widget

        def _review(self) -> Any:
            widget, layout = self._screen(
                REVIEW, "Approval covers what the app has learned so far. If that changes, you need "
                "a new dry run and a new approval.")
            self.approve = self._button("These answers are correct: allow live", self._approve)
            self._row(layout, self._button("Start dry run (3 jobs)",
                                           lambda: self._do_run(live=False)), self.approve)
            self.preview = self._table(
                ("Job", "Company", "Why it passed", "Question", "Exact text to send", "From"))
            self._with_empty(layout, self.preview, texts.EMPTY_PREVIEW)
            return widget

        def _live(self) -> Any:
            widget, layout = self._screen(
                LIVE, "A run ends at the daily cap, on any CAPTCHA, and after the current job when "
                "you press Stop.")
            self.go_live = self._button("Start live run", lambda: self._do_run(live=True))
            self._row(layout, self.go_live)
            self.live_note = QtWidgets.QLabel()
            self.live_note.setWordWrap(True)
            layout.addWidget(self.live_note)
            self.queue = self._table(("Job", "Company", "Score", "State", "Last status"))
            self._with_empty(layout, self.queue, texts.EMPTY_QUEUE)
            return widget

        def _log(self) -> Any:
            widget, layout = self._screen(
                LOG, "'applied' means the platform confirmed it. 'unknown' means no confirmation was "
                "seen, so it is not counted as applied. It is never sent again.")
            self.log = self._table(("Time", "Platform", "Mode", "Status", "Job", "Detail"))
            self._with_empty(layout, self.log, texts.EMPTY_LOG)
            return widget

        def _settings(self) -> Any:
            widget, layout = self._screen(
                SETTINGS, "The daily cap is for the platform selected above. The pauses apply to "
                "all of them.")
            form = QtWidgets.QFormLayout()
            self.cap = QtWidgets.QSpinBox(minimum=0, maximum=200)
            self.interval = QtWidgets.QDoubleSpinBox(minimum=2, maximum=600)
            self.action_delay = QtWidgets.QDoubleSpinBox(minimum=0, maximum=10, singleStep=0.1)
            form.addRow("Applications per 24 hours", self.cap)
            form.addRow("Seconds between jobs", self.interval)
            form.addRow("Seconds between actions on a page", self.action_delay)
            layout.addLayout(form)
            self._row(layout, self._button("Save", self._save_settings),
                      self._button("About", self._about))
            layout.addStretch(1)
            return widget

        def _about(self) -> None:
            QtWidgets.QMessageBox.about(
                self, "About AutoApply Studio",
                f"AutoApply Studio {__version__}\n\nYour data is stored in\n"
                f"{self.service.data_dir}")

        # -- refresh ---------------------------------------------------------------
        def _show_screen(self, row: int) -> None:
            self.stack.setCurrentIndex(row)
            self._refresh()

        def _load_portals(self, select: str | None = None) -> None:
            select = select or self.portal.currentData()
            self.portal.blockSignals(True)
            self.portal.clear()
            for portal in self.service.portals().values():
                self.portal.addItem(portal.name, portal.id)
            self.portal.setCurrentIndex(max(0, self.portal.findData(select)))
            self.portal.blockSignals(False)

        def _show_profile(self) -> None:
            profile = self.service.store.profile()
            for key, row in self.rows.items():
                row.show(profile.get(key, ""), "")

        def _refresh(self) -> None:
            store, portal = self.service.store, self.portal.currentData()
            connected = self.service.connected(portal)
            self.connection.setText(
                "Connected. Next: Learn platform." if connected
                else "Not connected yet. Log in to enable 'Learn this platform'.")
            self.learn.setEnabled(connected and self.worker is None)

            previews: list[dict[str, Any]] = []
            text = texts.EMPTY_SUMMARY
            version = self.service.adapters.current_version(portal)
            if version:
                try:
                    text = self.service.summary(portal).text()
                    previews = self.service.previews(portal)
                except Exception as exc:  # for example a broken hand edit: show why
                    text = f"This adapter cannot be used: {exc}"
                text += f"\n\nFile: {self.service.adapters.path(portal, version)}"
            self.summary.setPlainText(text)
            self._show_questions(portal)

            approved = self.service.approved(portal)
            self.approve.setEnabled(bool(previews) and not approved and self.worker is None)
            self.go_live.setEnabled(approved and self.worker is None)
            left = self.service.limiter(portal).remaining_today(portal)
            self.live_note.setText(
                f"Approved. {left} more applications allowed in the current 24 hours." if approved
                else "Not approved. Do a dry run and approve its answers first.")
            self._fill(self.preview, [
                (p["job_title"], p["company"], p["reason"], a["question"], a["value"], a["source"])
                for p in previews for a in p["answers"]])
            self._fill(self.queue, [
                (q["title"], q["company"], f"{q['score']:.2f}", q["state"], q["last_status"] or "")
                for q in store.queue_rows(portal)])
            self._fill(self.log, [
                (time.strftime("%Y-%m-%d %H:%M", time.localtime(a["created_at"])), a["portal"],
                 a["mode"], a["status"], a["job_title"], a["detail"])
                for a in store.applications()])
            policy = self.service.limiter(portal).policy
            self.cap.setValue(policy.daily_cap)
            self.interval.setValue(policy.min_interval_s)
            self.action_delay.setValue(self.service.action_delay_s)

        def _show_questions(self, portal: str) -> None:
            self.questions.clear()
            try:
                self.pending = self.service.pending_questions(portal)
            except Exception:  # a broken adapter: the Learn screen already says why
                self.pending = self.service.pending_questions()
            for item in self.pending:
                self.questions.addItem(f"[{item.portal}] {item.prompt}")
            self._show_empty(self.questions, not self.pending)

        # -- resume ------------------------------------------------------------------
        def _guard(self, action: Callable[[], None]) -> None:
            try:
                action()
            except Exception as exc:  # shown to the user; nothing is swallowed
                QtWidgets.QMessageBox.warning(self, "AutoApply Studio", str(exc))

        def _do_import(self) -> None:
            name, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Import resume", "", "Resumes (*.pdf *.docx *.txt *.md)")
            if not name:
                return
            self.imported = self.service.read_resume(Path(name))
            self.resume_file = Path(name)
            for item in self.imported.fields.values():
                self.rows[item.key].show(item.value, item.origin)
            self.rows["resume_path"].show(name, "found")
            missing = len([k for k in IMPORT_KEYS if not self.rows[k].text()])
            self.fill_gaps.setEnabled(missing > 0)
            self.status.setText(f"Read {len(self.imported.fields)} fields; {missing} still empty. "
                                "Check them, then click Save profile.")

        def _do_suggest(self) -> None:
            if self.imported is None:
                raise ValueError("Import a resume first.")
            answer = QtWidgets.QMessageBox.question(
                self, "Send resume text?", "This sends the text of your resume to the AI provider "
                "you configured. Every suggestion must be confirmed before it is saved. Continue?")
            if answer != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            imported = self.imported
            self._start(lambda s, w: s.suggest_resume_gaps(imported), self._show_suggestions)

        def _show_suggestions(self, items: list[ImportedField]) -> None:
            shown = 0
            for item in items:
                if not self.rows[item.key].text():  # never replaces something already there
                    self.rows[item.key].show(item.value, item.origin)
                    shown += 1
            self.status.setText(f"{shown} suggestions. Tick 'Correct' or edit each one."
                                if shown else "The model found nothing more in the resume.")

        def _save_profile(self) -> None:
            fields = [row.field() for row in self.rows.values() if row.changed and row.text()]
            resume = self.rows["resume_path"].text()
            if resume:
                fields = [f for f in fields if f.key != "resume_path"]
                self.service.save_resume(Path(resume), fields)
            else:
                self.service.save_fields(fields)
            self._show_profile()
            self.status.setText("Profile saved")
            self._refresh()

        # -- provider ----------------------------------------------------------------
        def _load_provider(self, provider: str) -> None:
            preset = PROVIDERS[provider]
            setting = self.service.store.setting
            self.provider.blockSignals(True)
            self.provider.setCurrentIndex(self.provider.findData(provider))
            self.provider.blockSignals(False)
            self.model.setText(setting(f"llm_model:{provider}") or preset.model)
            self.base_url.setText(setting(f"llm_base_url:{provider}") or preset.base_url)
            self.api_key.clear()
            self.reveal.setChecked(False)
            self.provider_result.clear()
            saved = ""
            if self.base_url.text() and self.model.text():
                saved = self.service.masked_key(self._provider_form())
            self.api_key.setPlaceholderText(
                f"Saved key {saved}. Leave empty to keep it." if saved else "Paste your API key")
            self.key_help.setText(
                f'<a style="color:#8fb8ff" href="{preset.keys_url}">Get a key</a>'
                if preset.keys_url else "")

        def _provider_form(self) -> ProviderConfig:
            return make_config(self.provider.currentData(), self.base_url.text(),
                               self.model.text())

        def _do_test(self) -> None:
            config, key = self._provider_form(), self.api_key.text()
            self.provider_result.setText("Testing...")
            self._start(lambda s, w: s.test_connection(config, key),
                        lambda _: self._provider_message("Connection works."),
                        self._provider_message)

        def _provider_message(self, message: str) -> None:
            self.provider_result.setText(message)
            self.status.setText("Connection test finished")

        def _save_provider(self) -> None:
            config = self._provider_form()
            warning = self.service.save_provider(config, self.api_key.text())
            self._load_provider(config.provider)  # clears the key field
            self.provider_result.setText(warning or "Saved.")

        # -- platform, learning, answers -----------------------------------------------
        def _add_portal(self) -> None:
            added = self.service.add_portal(self.custom_url.text())
            self.custom_url.clear()
            self._load_portals(added.id)
            self._refresh()

        def _do_login(self) -> None:
            self._login(self.portal.currentData())

        def _login(self, portal: str, own_browser_only: bool = False) -> None:
            self._start(lambda s, w: s.connect(portal, w.login_state, w.login_finished,
                                               own_browser_only=own_browser_only,
                                               on_open=w.browser_opened),
                        self._login_done)
            self.login_portal = portal
            self.google_panel.setVisible(False)
            self.browser_warning.setVisible(False)

        def _login_done(self, ok: bool) -> None:
            if ok:
                self.google_panel.setVisible(False)
            self.status.setText("Connected. Next: Learn platform." if ok
                                else "The window was closed before you were signed in.")

        def _portal_changed(self) -> None:
            if self.login_portal is None:  # what Google said was about another platform
                self.google_panel.setVisible(False)
            self._refresh()

        def _use_own_browser(self) -> None:
            """One click: close the refused login window, open the user's own browser."""
            self.service.system_browser()  # says so when there is none, before closing anything
            self.nav.setCurrentRow(CONNECT)
            if self.worker is None:
                self._login(self.portal.currentData(), own_browser_only=True)
            elif self.login_portal is None:
                raise RuntimeError("Something is already running. Stop it first.")
            else:
                portal = self.login_portal
                self._stop()
                self.reopen = portal  # _on_finished opens it once this window has closed
                self.own_browser.setEnabled(False)
                self.status.setText("Opening your own browser...")

        def _on_opened(self, info: tuple[str, str]) -> None:
            self.login_browser, warning = info
            self.browser_warning.setText(warning)
            self.browser_warning.setVisible(bool(warning))

        def _on_signin(self, state: str) -> None:
            refused = state == GOOGLE_REJECTED
            own = self.login_browser != BUNDLED
            message = texts.GOOGLE_REFUSED_AGAIN if refused and own else MESSAGES[state]
            self._on_stage(message)
            self.google_panel.setVisible(refused)
            if refused:
                portal = self.login_portal or self.portal.currentData()
                self.google_text.setText(message)
                self.own_browser.setVisible(not own)
                self.own_browser.setEnabled(True)
                self.email_text.setVisible(self.service.portal(portal).email_signin)
                self.nav.setCurrentRow(CONNECT)

        def _do_learn(self) -> None:
            portal, query, location = self._search_terms()
            self._start(lambda s, w: s.generate(portal, query, location, w.wait_for_user),
                        lambda _: self.status.setText(
                            "Adapter saved. Read the summary, answer the open questions, then do "
                            "a dry run."))

        def _do_import_adapter(self) -> None:
            name, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Import adapter", "", "Adapters (*.json)")
            if name:
                saved = self.service.import_adapter(
                    json.loads(Path(name).read_text(encoding="utf-8")))
                self._load_portals(saved["portal"])
                self.status.setText(f"Imported as version {saved['version']}. Do a dry run next.")
                self._refresh()

        def _answer(self, row: Any) -> None:
            item = self.pending[self.questions.row(row)]
            if item.options:
                value, ok = QtWidgets.QInputDialog.getItem(
                    self, "Answer", item.prompt, item.options, 0, False)
            else:
                value, ok = QtWidgets.QInputDialog.getText(self, "Answer", item.prompt)
            if ok:
                self.service.answer(item, value)
                if item.canonical:
                    self.rows[item.canonical].show(
                        self.service.store.profile()[item.canonical], "")
                self._refresh()

        # -- running -------------------------------------------------------------------
        def _save_settings(self) -> None:
            self.service.set_daily_cap(self.portal.currentData(), self.cap.value())
            self.service.store.set_setting("min_interval_s", self.interval.value())
            self.service.store.set_setting("action_delay_s", self.action_delay.value())
            self.status.setText("Settings saved")

        def _approve(self) -> None:
            self.service.approve(self.portal.currentData())
            self.status.setText("Live is allowed for this adapter version")
            self._refresh()

        def _do_run(self, live: bool) -> None:
            portal, query, location = self._search_terms()
            limit = max(1, self.service.limiter(portal).remaining_today(portal)) if live else 3
            self._start(
                lambda s, w: s.run(portal, query, location, live=live, limit=limit,
                                   should_stop=w.stop.is_set),
                lambda report: self.status.setText(
                    f"Finished: {report.stop_reason}. "
                    + (", ".join(f"{k} {v}" for k, v in report.counts.items()) or "No jobs.")))

        def _search_terms(self) -> tuple[str, str, str]:
            query = self.query.text().strip()
            if not query:
                raise ValueError("Enter a job title to search for first.")
            return self.portal.currentData(), query, self.location.text().strip()

        # -- worker --------------------------------------------------------------------
        def _start(self, job: Callable[[StudioService, Any], Any],
                   done: Callable[[Any], None],
                   failed: Callable[[str], None] | None = None) -> None:
            if self.worker is not None:
                raise RuntimeError("Something is already running.")
            self.worker = Worker(job)
            self.on_done, self.on_error = done, failed
            # Bound methods, not lambdas: Qt then delivers these on the GUI thread.
            self.worker.stage.connect(self._on_stage)
            self.worker.signin.connect(self._on_signin)
            self.worker.opened.connect(self._on_opened)
            self.worker.failed.connect(self._on_failed)
            self.worker.succeeded.connect(self._on_succeeded)
            self.worker.finished.connect(self._on_finished)
            self._busy(True)
            self.status.setText("Working...")
            self._refresh()
            self.worker.start()

        def _on_failed(self, message: str) -> None:
            self.status.setText(message)
            if self.on_error is not None:
                self.on_error(message)

        def _on_succeeded(self, result: Any) -> None:
            if self.on_done is not None:
                self.on_done(result)

        def _on_stage(self, message: str) -> None:
            self.status.setText(message)
            self.proceed.setEnabled(True)
            signed_in = message == MESSAGES[SIGNED_IN]
            self.proceed.setText("Continue: I am signed in" if signed_in else "Continue")

        def _continue(self) -> None:
            self.proceed.setEnabled(False)
            if self.worker is not None:
                self.worker.resume.set()

        def _stop(self) -> None:
            self.reopen = None
            if self.worker is not None:
                self.worker.stop.set()
                self.status.setText("Stopping after the current job...")

        def _on_finished(self) -> None:
            if self.worker is not None:
                self.worker.wait()
            self.worker = None
            self.login_portal = None  # the refusal panel stays: its button is still the way out
            self._busy(False)
            self._refresh()
            portal, self.reopen = self.reopen, None
            if portal is not None:
                self._guard(lambda: self._login(portal, own_browser_only=True))

        def _busy(self, busy: bool) -> None:
            self.cancel.setEnabled(busy)
            self.proceed.setEnabled(False)
            self.proceed.setText("Continue")

        def closeEvent(self, event: Any) -> None:  # noqa: N802 (Qt name)
            self.help.close()
            if self.worker is not None:
                self._stop()
                self.worker.wait(30_000)
            self.service.close()
            super().closeEvent(event)

    return Window()
