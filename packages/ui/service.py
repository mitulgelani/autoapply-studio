"""Everything the UI can do, without a UI. Create one instance per thread (SQLite, Playwright)."""
from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..adapters.interpreter import PlaywrightError, challenge_on
from ..adapters.runner import Runner, RunReport
from ..adapters.schema import AdapterInvalid, Json, approval_hash
from ..adapters.session import BUNDLED, BrowserUnavailable, Session, open_session
from ..adapters.signin import GOOGLE_REJECTED, SIGNED_IN, UNSURE, signin_state
from ..adapters.store import AdapterStore
from ..adapters.summary import AdapterSummary, summarize
from ..adapters.system_browser import NOT_FOUND, SystemBrowser, find_system_browser
from ..core.keystore import KeyStore, mask
from ..core.limits import CapPolicy, RateLimiter
from ..core.matching import Criteria, build_criteria
from ..core.portals import PORTALS, Portal, custom_portal
from ..core.profile_schema import BY_KEY, is_job_dependent, normalize_question
from ..core.resolver import NeedsAnswer, Question, Resolver
from ..core.resume import (FOUND, ImportedField, ResumeError, ResumeImport, extract_text,
                           parse_resume, values_to_store)
from ..core.store import Store
from ..synth.generator import STAGES, AdapterGenerator, SelectorRepairer, capture
from ..synth.interview import InterviewItem, build_interview
from ..synth.llm import ChatClient, LLMError, Transport, urllib_transport
from ..synth.providers import DEFAULT_PROVIDER, PROVIDERS, ProviderConfig, make_config
from ..synth.resume_fill import suggest_missing
from ..synth.snapshot import private_values

# Called before each capture with the stage name; returns when the user has that page open.
WaitForUser = Callable[[str, Any], None]

NO_KEY = ("No API key is set. Add one in the AI provider screen, or import a hand-written "
          "adapter: everything else works without a key.")


def default_data_dir() -> Path:
    override = os.environ.get("AUTOAPPLY_DATA")
    if override:
        return Path(override)
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "AutoApplyStudio"
    return Path.home() / ".local" / "share" / "autoapply-studio"


@dataclass(frozen=True)
class PendingQuestion:
    """Something a form asks that nothing stored can answer yet."""

    prompt: str
    question: str
    portal: str
    options: list[str] = field(default_factory=list)
    canonical: str | None = None  # stored in the profile when set, else as an exact answer


class StudioService:
    def __init__(self, data_dir: Path | None = None, user_id: str = "local", *,
                 transport: Transport = urllib_transport, keyring: Any = ...) -> None:
        self.data_dir = data_dir or default_data_dir()
        self.user_id = user_id
        self.transport = transport
        self.store = Store(self.data_dir / "studio.db", user_id)
        self.adapters = AdapterStore(self.data_dir / "adapters", user_id)
        self.keys = KeyStore(self.data_dir, user_id, keyring)
        self.session: Session | None = None  # the browser opened last

    def close(self) -> None:
        self.store.close()

    # -- resume ------------------------------------------------------------------
    def read_resume(self, path: Path) -> ResumeImport:
        """Rules only. Nothing is stored until save_resume."""
        return parse_resume(extract_text(path))

    def suggest_resume_gaps(self, result: ResumeImport) -> list[ImportedField]:
        """Optional model call for the empty fields. Sends the resume text to the provider."""
        return suggest_missing(result, self._need_llm())

    def save_resume(self, path: Path, fields: Iterable[ImportedField]) -> None:
        others = [f for f in fields if f.key != "resume_path"]
        self.save_fields([*others, ImportedField("resume_path", str(Path(path).resolve()), FOUND)])

    def save_fields(self, fields: Iterable[ImportedField]) -> None:
        """All or nothing. An unconfirmed suggestion refuses the whole save."""
        values = values_to_store(fields)
        with self.store.transaction():
            for key, value in values.items():
                self.store.set_profile(key, value)

    # -- provider ------------------------------------------------------------------
    def provider_config(self, provider: str | None = None) -> ProviderConfig:
        if provider is None:
            from_env = next((p.id for p in PROVIDERS.values()
                             if p.base_url and os.environ.get(p.env_key)), None)
            provider = self.store.setting("llm_provider") or from_env or DEFAULT_PROVIDER
        model = self.store.setting(f"llm_model:{provider}", "")
        if provider == "groq":
            model = os.environ.get("GROQ_MODEL") or model or self.store.setting("groq_model", "")
        return make_config(provider, self.store.setting(f"llm_base_url:{provider}", ""), model)

    def _key(self, config: ProviderConfig) -> str | None:
        saved = self.keys.get(config.provider, config.base_url)
        if saved:
            return saved
        preset = PROVIDERS[config.provider]
        # A key from the environment belongs to the provider's own server, not to any URL.
        if preset.base_url and urlparse(preset.base_url).netloc != urlparse(config.base_url).netloc:
            return None
        return os.environ.get(preset.env_key, "").strip() or None

    def masked_key(self, config: ProviderConfig) -> str:
        """For display. The full key is never shown again once saved."""
        key = self._key(config)
        return mask(key) if key else ""

    def save_provider(self, config: ProviderConfig, key: str = "") -> str:
        """Returns a warning to show, or ''. An empty key keeps the saved one."""
        warning = self.keys.set(config.provider, config.base_url, key) if key.strip() else ""
        self.store.set_setting("llm_provider", config.provider)
        self.store.set_setting(f"llm_model:{config.provider}", config.model)
        self.store.set_setting(f"llm_base_url:{config.provider}", config.base_url)
        return warning

    def test_connection(self, config: ProviderConfig, key: str = "") -> None:
        """One tiny real call. Raises LLMError with the provider's own message."""
        key = key.strip() or self._key(config) or ""
        if not key:
            raise LLMError("enter an API key first")
        self._client(config, key).ping()

    def _client(self, config: ProviderConfig, key: str) -> ChatClient:
        return ChatClient(key, config.model, url=config.chat_url, transport=self.transport,
                          on_call=self.store.log_llm_call)

    def llm(self) -> ChatClient | None:
        """None without a key: the app then runs on hand-written or saved adapters."""
        config = self.provider_config()
        key = self._key(config)
        return self._client(config, key) if key else None

    def _need_llm(self) -> ChatClient:
        client = self.llm()
        if client is None:
            raise LLMError(NO_KEY)
        return client

    # -- settings --------------------------------------------------------------
    def limiter(self, portal: str) -> RateLimiter:
        defaults = CapPolicy()
        return RateLimiter(self.store, CapPolicy(
            daily_cap=int(self.store.setting(f"daily_cap:{portal}", defaults.daily_cap)),
            min_interval_s=float(self.store.setting("min_interval_s", defaults.min_interval_s))))

    def set_daily_cap(self, portal: str, cap: int) -> None:
        CapPolicy(daily_cap=cap)  # validates
        self.store.set_setting(f"daily_cap:{portal}", cap)

    @property
    def action_delay_s(self) -> float:
        return float(self.store.setting("action_delay_s", 0.4))

    def criteria(self) -> Criteria:
        """Skills named in the resume count too. An unreadable resume only means fewer skills."""
        profile = self.store.profile()
        try:
            text = extract_text(str(profile.get("resume_path", "")))
        except ResumeError:
            text = ""
        return build_criteria(profile, text)

    # -- platforms ---------------------------------------------------------------
    def portals(self) -> dict[str, Portal]:
        """Built-in ones, ones the user added, and any that a hand-written adapter brought."""
        known = dict(PORTALS)
        for entry in self.store.setting("custom_portals", []):
            known[entry["id"]] = custom_portal(entry["url"], entry["name"])
        folder = self.adapters.root / self.user_id
        for path in sorted(folder.iterdir()) if folder.is_dir() else []:
            if path.name in known or not path.is_dir():
                continue
            try:
                adapter = self.adapters.load(path.name)
            except (AdapterInvalid, FileNotFoundError, ValueError):
                continue
            url = urlparse(adapter["search"]["url_template"])
            home = f"{url.scheme}://{url.netloc}/"
            known[path.name] = Portal(path.name, path.name, home, tuple(adapter["allowed_hosts"]))
        return known

    def portal(self, portal: str) -> Portal:
        try:
            return self.portals()[portal]
        except KeyError:
            raise ValueError(f"unknown platform {portal!r}") from None

    def add_portal(self, url: str, name: str = "") -> Portal:
        added = custom_portal(url, name)
        others = [e for e in self.store.setting("custom_portals", []) if e["id"] != added.id]
        self.store.set_setting("custom_portals", [
            *others, {"id": added.id, "name": added.name, "url": added.home_url}])
        return added

    def connected(self, portal: str) -> bool:
        """A login from before 0.3 has no recorded browser, and has to be repeated once."""
        return bool(self.store.setting(f"connected:{self.user_id}:{portal}", False)) \
            and self._session_browser(portal) is not None \
            and self.limiter(portal).blocked(portal) != "skipped_login_expired"

    def _session_browser(self, portal: str) -> str | None:
        """Which browser holds the login: "chrome", "msedge" or "bundled"."""
        saved = self.store.setting(f"session_browser:{self.user_id}:{portal}")
        return str(saved) if saved else None

    @staticmethod
    def system_browser() -> SystemBrowser:
        found = find_system_browser()
        if found is None:
            raise BrowserUnavailable(NOT_FOUND)
        return found

    def connect(self, portal: str, on_state: Callable[[str], None],
                finished: Callable[[], bool], url: str | None = None, *,
                own_browser_only: bool = False,
                on_open: Callable[[Session], None] = lambda session: None) -> bool:
        """Open the login window and watch it until `finished` or the window is closed.

        `finished` is the user pressing Continue, which also overrides a wrong guess. Closing
        the window counts only if the page already looked signed in. `own_browser_only` is the
        way out after Google refused the built-in browser, so it never falls back to that one.
        """
        state = ""
        done = False
        with self._page(portal, headless=False, login=True,
                        own_browser_only=own_browser_only) as page:
            if self.session is not None:
                on_open(self.session)
            page.goto(url or self.portal(portal).home_url, wait_until="domcontentloaded")
            while page.context.pages:
                tab = page.context.pages[-1]  # some sites sign in through a new tab
                now = signin_state(tab)
                # A page that is still loading must not undo what was already seen.
                if now != state and not (now == UNSURE and state):
                    state = now
                    on_state(state)
                done = finished()
                if done:
                    break
                try:
                    tab.wait_for_timeout(500)
                except PlaywrightError:  # that tab was closed
                    continue
        self._signed_in(portal, done or state == SIGNED_IN)
        return done or state == SIGNED_IN

    def login(self, portal: str, wait: WaitForUser, url: str | None = None) -> str:
        """The command-line variant: the user says when they are done. Returns what we saw."""
        with self._page(portal, headless=False, login=True) as page:
            page.goto(url or self.portal(portal).home_url, wait_until="domcontentloaded")
            wait("login", page)
            tabs = page.context.pages  # Google's refusal may be in a tab of its own
            state = signin_state(tabs[-1] if tabs else page)
        self._signed_in(portal, state != GOOGLE_REJECTED)
        return state

    def _signed_in(self, portal: str, yes: bool) -> None:
        self.store.set_setting(f"connected:{self.user_id}:{portal}", yes)
        if yes:
            self.store.set_setting(f"session_browser:{self.user_id}:{portal}",
                                   self.session.browser if self.session else BUNDLED)
            self.limiter(portal).clear(portal)
        self.store.event(portal, "login_window_closed", "signed in" if yes else "not signed in")

    # -- learning ------------------------------------------------------------------
    def generate(self, portal: str, query: str, location: str,
                 wait: WaitForUser) -> tuple[Json, list[InterviewItem]]:
        """The user steps through three pages; we capture each, then ask the model once.

        An invalid answer gets one repair round. After that AdapterInvalid is raised.
        """
        llm = self._need_llm()
        spec = self.portal(portal)
        private = private_values(self.store.profile())
        captures = []
        with self._page(portal, headless=False) as page:
            page.goto(spec.start_url(query, location), wait_until="domcontentloaded")
            for stage in STAGES:
                wait(stage, page)
                tab = page.context.pages[-1]  # job links often open a new tab
                while challenge_on(tab):
                    wait("challenge", page)
                captures.append(capture(tab, stage, private))
        questions = build_interview(self.store, portal, captures[-1].controls, llm)
        adapter = AdapterGenerator(llm, self.adapters).generate(
            portal, spec.hosts, captures, query, location)
        self._ask_adapter_questions(adapter)
        return adapter, questions

    def _ask_adapter_questions(self, adapter: Json) -> None:
        """Queue questions from form pages the capture did not see, such as later steps.

        Choices are left out: their options are unknown here, and the dry run asks for them
        with the real ones.
        """
        waiting = {normalize_question(q["question"]) for q in self.store.open_questions()}
        for plan in summarize(adapter, self.store, self.criteria()).unanswered:
            if plan.canonical is None and plan.kind not in ("select", "radio", "file") \
                    and not is_job_dependent(plan.question) \
                    and normalize_question(plan.question) not in waiting:
                self.store.record_open_question(plan.question, [], adapter["portal"])

    def summary(self, portal: str) -> AdapterSummary:
        return summarize(self.adapters.load(portal), self.store, self.criteria())

    def import_adapter(self, adapter: Json) -> Json:
        saved = self.adapters.save(adapter, note="imported")
        self._ask_adapter_questions(saved)
        return saved

    # -- interview -------------------------------------------------------------------
    def pending_questions(self, portal: str | None = None) -> list[PendingQuestion]:
        """Waiting questions, then empty profile fields that the platform's adapter uses."""
        resolver = Resolver(self.store)
        found: dict[str, PendingQuestion] = {}

        def add(item: PendingQuestion) -> None:
            key = f"profile:{item.canonical}" if item.canonical \
                else f"{item.question}|{item.options}"
            found.setdefault(key, item)

        for entry in self.store.open_questions():
            text, options = entry["question"], entry["options"]
            question = Question(text, "text", options)
            try:
                resolver.resolve(question)
                continue  # answered since, for example through the profile
            except NeedsAnswer as need:
                if need.reason == "depends_on_the_job":
                    continue  # a stored answer would never be used
                key = resolver.canonical_for(question)
                fills_profile = key is not None and not options \
                    and need.reason == f"profile_missing_{key}"
            if fills_profile and key:
                add(PendingQuestion(BY_KEY[key].label, text, entry["portal"], canonical=key))
            else:
                add(PendingQuestion(text, text, entry["portal"], options))
        if portal and self.adapters.current_version(portal):
            for plan in self.summary(portal).unanswered:
                if plan.canonical:
                    add(PendingQuestion(BY_KEY[plan.canonical].label, plan.question, portal,
                                        canonical=plan.canonical))
        return list(found.values())

    def answer(self, item: PendingQuestion, value: str) -> None:
        if not value.strip():
            raise ValueError("the answer must not be empty")
        if item.canonical:
            self.store.set_profile(item.canonical, value)
        else:
            self.store.set_answer(item.question, value, item.options, item.portal)

    # -- running -----------------------------------------------------------------------
    def run(self, portal: str, query: str, location: str = "", *, live: bool = False,
            limit: int = 3, headless: bool = False, repair: bool = True,
            should_stop: Callable[[], bool] = lambda: False) -> RunReport:
        adapter = self.adapters.load(portal)
        llm = self.llm() if repair else None
        repairer = SelectorRepairer(llm, self.adapters, private_values(self.store.profile())) \
            if llm else None
        with self._page(portal, headless=headless) as page:
            return Runner(self.store, adapter, page, self.criteria(), self.limiter(portal),
                          repairer=repairer, action_delay_s=self.action_delay_s,
                          should_stop=should_stop).run(query, location, live=live, limit=limit)

    def previews(self, portal: str) -> list[dict[str, Any]]:
        return self.store.previews(portal, approval_hash(self.adapters.load(portal)))

    def approve(self, portal: str) -> None:
        self.store.approve_live(portal, approval_hash(self.adapters.load(portal)))
        self.store.event(portal, "live_approved")

    def approved(self, portal: str) -> bool:
        """False without a usable adapter, and again after any change to it."""
        try:
            adapter = self.adapters.load(portal)
        except (AdapterInvalid, FileNotFoundError):
            return False
        return self.store.live_approved(portal, approval_hash(adapter))

    @contextmanager
    def _page(self, portal: str, *, headless: bool, login: bool = False,
              own_browser_only: bool = False) -> Iterator[Any]:
        """A login prefers the user's own browser. Everything else uses the browser that the
        login was made in, because no other one is signed in."""
        channel = os.environ.get("AUTOAPPLY_BROWSER_CHANNEL") or None
        saved = None if login else self._session_browser(portal)
        system: SystemBrowser | None
        if own_browser_only:
            system = self.system_browser()
        elif saved not in (None, BUNDLED):
            system = find_system_browser(saved)
            if system is None:
                raise BrowserUnavailable("The browser you signed in with was not found. Open the "
                                         "login window again to sign in with another one.")
        elif saved == BUNDLED or channel:
            system = None
        else:
            system = find_system_browser()
        fallback = not own_browser_only and saved in (None, BUNDLED)
        with open_session(self.data_dir, self.user_id, portal, headless=headless, system=system,
                          fallback=fallback, channel=channel) as session:
            self.session = session
            if session.problem:
                self.store.event(portal, "browser_fallback", session.problem)
            yield session.page
