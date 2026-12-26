"""Command line: `python -m packages.ui <command>`. Without a command it opens the window."""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from pathlib import Path
from typing import Any

from ..adapters.schema import AdapterInvalid
from ..adapters.session import BrowserUnavailable
from ..adapters.signin import GOOGLE_REJECTED, MESSAGES
from ..core.profile_schema import BY_KEY
from ..core.resume import ResumeImport
from ..synth.llm import LLMError
from ..synth.providers import PROVIDERS, make_config
from .service import StudioService

STAGE_HELP = {
    "login": "Log in in the browser window (including any CAPTCHA or one-time code).",
    "search": "Search with exactly the query and location you gave, until results show.",
    "job": "Open one job you could apply to.",
    "form": "Open the application form. Do NOT submit it.",
    "challenge": "The site shows a CAPTCHA or code. Finish this yourself in the window.",
}


def _wait(stage: str, page: Any) -> None:
    input(f"{STAGE_HELP[stage]}\nPress Enter here when done... ")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="packages.ui")
    parser.add_argument("--data", type=Path, help="data folder (default: per-user app data)")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("gui", help="open the desktop window (needs PySide6)")
    sub.add_parser("portals")
    cmd = sub.add_parser("add-portal", help="add a platform by its web address")
    cmd.add_argument("url")
    cmd.add_argument("--name", default="")
    cmd = sub.add_parser("import-resume", help="read a PDF, DOCX or TXT resume")
    cmd.add_argument("file", type=Path)
    cmd.add_argument("--ai", action="store_true",
                     help="ask the model for fields the rules missed (sends it the resume text)")
    sub.add_parser("profile", help="show the profile")
    cmd = sub.add_parser("set", help="set a profile field")
    cmd.add_argument("key")
    cmd.add_argument("value")
    cmd = sub.add_parser("provider", help="show or choose the AI provider")
    cmd.add_argument("name", nargs="?", choices=sorted(PROVIDERS))
    cmd.add_argument("--model", default="")
    cmd.add_argument("--base-url", default="")
    cmd.add_argument("--key", action="store_true", help="ask for the API key (typed unseen)")
    sub.add_parser("test-connection", help="one tiny real call to the provider")
    cmd = sub.add_parser("questions", help="questions still waiting for an answer")
    cmd.add_argument("--portal")
    cmd = sub.add_parser("answer", help="answer a waiting question by its number")
    cmd.add_argument("number", type=int)
    cmd.add_argument("value")
    cmd.add_argument("--portal", help="the same value as given to 'questions'")
    cmd = sub.add_parser("login")
    cmd.add_argument("portal")
    cmd.add_argument("--url")
    cmd = sub.add_parser("generate", help="learn a platform: three pages, then an adapter")
    cmd.add_argument("portal")
    cmd.add_argument("--query", required=True)
    cmd.add_argument("--location", default="")
    cmd = sub.add_parser("import-adapter")
    cmd.add_argument("file", type=Path)
    cmd = sub.add_parser("summary", help="what the current adapter does, in words")
    cmd.add_argument("portal")
    cmd = sub.add_parser("run", help="dry run by default")
    cmd.add_argument("portal")
    cmd.add_argument("--query", required=True)
    cmd.add_argument("--location", default="")
    cmd.add_argument("--limit", type=int, default=3)
    cmd.add_argument("--live", action="store_true")
    cmd.add_argument("--headless", action="store_true")
    cmd = sub.add_parser("review", help="show what the dry runs would have sent")
    cmd.add_argument("portal")
    cmd = sub.add_parser("approve", help="allow live submits for the reviewed adapter")
    cmd.add_argument("portal")
    sub.add_parser("log")
    return parser


def _show(rows: Any) -> None:
    print(json.dumps(rows, indent=2, ensure_ascii=False, default=str))


def _import_resume(service: StudioService, path: Path, ai: bool) -> None:
    result: ResumeImport = service.read_resume(path)
    if ai:
        service.suggest_resume_gaps(result)
    keep = []
    for item in result.fields.values():
        print(f"[{item.origin:10}] {BY_KEY[item.key].label}: {item.value}")
        if item.needs_confirmation:
            item.confirmed = input("  suggested - is this correct? [y/N] ").strip().lower() == "y"
            if not item.confirmed:
                continue
        keep.append(item)
    if input("Save these values to the profile? [y/N] ").strip().lower() != "y":
        print("nothing saved")
        return
    service.save_resume(path, keep)
    print(f"saved {len(keep)} fields; correct any of them with: set <field> <value>")


def _provider(service: StudioService, args: argparse.Namespace) -> None:
    if args.name:
        config = make_config(args.name, args.base_url, args.model)
        warning = service.save_provider(config, getpass.getpass("API key: ") if args.key else "")
        if warning:
            print(f"warning: {warning}", file=sys.stderr)
    elif args.key or args.model or args.base_url:
        raise ValueError("name the provider too, for example: provider deepseek --key")
    config = service.provider_config()
    print(f"{PROVIDERS[config.provider].name}\n  model {config.model}\n  url   {config.base_url}\n"
          f"  key   {service.masked_key(config) or 'not set'}")


def dispatch(service: StudioService, args: argparse.Namespace) -> int:
    command = args.command
    if command == "portals":
        for portal in service.portals().values():
            print(f"{portal.id:10} adapter v{service.adapters.current_version(portal.id) or '-'}"
                  f"  {portal.home_url}")
    elif command == "add-portal":
        print(f"added {service.add_portal(args.url, args.name).id}")
    elif command == "import-resume":
        _import_resume(service, args.file, args.ai)
    elif command == "profile":
        _show(service.store.profile())
    elif command == "set":
        service.store.set_profile(args.key, args.value)
    elif command == "provider":
        _provider(service, args)
    elif command == "test-connection":
        service.test_connection(service.provider_config())
        print("connection works")
    elif command == "questions":
        for i, item in enumerate(service.pending_questions(args.portal), 1):
            options = f"  options: {item.options}" if item.options else ""
            print(f"{i}. [{item.portal}] {item.prompt}{options}")
    elif command == "answer":
        waiting = service.pending_questions(args.portal)
        if not 1 <= args.number <= len(waiting):
            raise ValueError(f"there is no waiting question number {args.number}")
        service.answer(waiting[args.number - 1], args.value)
    elif command == "login":
        state = service.login(args.portal, _wait, args.url)
        print(MESSAGES[state])
        if service.session is not None and service.session.warning:
            print(f"warning: {service.session.warning}", file=sys.stderr)
        return 1 if state == GOOGLE_REJECTED else 0
    elif command == "generate":
        adapter, _ = service.generate(args.portal, args.query, args.location, _wait)
        print(f"saved {service.adapters.path(args.portal, adapter['version'])}\n")
        print(service.summary(args.portal).text())
        print(f"\nAnswer what is open with: questions --portal {args.portal}")
    elif command == "import-adapter":
        saved = service.import_adapter(json.loads(args.file.read_text(encoding="utf-8")))
        print(f"imported {saved['portal']} as v{saved['version']}")
    elif command == "summary":
        print(service.summary(args.portal).text())
    elif command == "run":
        report = service.run(args.portal, args.query, args.location, live=args.live,
                             limit=args.limit, headless=args.headless)
        _show(vars(report))
    elif command == "review":
        _show(service.previews(args.portal))
    elif command == "approve":
        service.approve(args.portal)
        print("live submits enabled for this adapter version")
    elif command == "log":
        for row in service.store.applications():
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(row["created_at"]))
            print(f"{when} {row['portal']:10} {row['mode']:4} {row['status']:28} "
                  f"{row['job_title']}  {row['detail']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in (None, "gui"):
        from .app import run_gui
        return run_gui(args.data)
    service = StudioService(args.data)
    try:
        return dispatch(service, args)
    except (ValueError, FileNotFoundError, AdapterInvalid, BrowserUnavailable, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        service.close()


if __name__ == "__main__":
    raise SystemExit(main())
