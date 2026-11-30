"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import sys
import traceback
import urllib.error
from datetime import datetime
from pathlib import Path

from . import __version__, config, model, oauth, tbimport
from . import tz as tzmod
from .gcal import CalendarAPI, GoogleError
from .ical import ParseError
from .manage import cmd_calendars, cmd_config
from .processor import Options, Processor, TargetError
from .targets import build_targets
from .ui import CliUI, pick_ui

COMMANDS_HELP = """\
other commands:
  ics-open auth set-client FILE     store the Google OAuth client JSON (Desktop app)
  ics-open auth add [--email E]     authorize a Google account (opens the browser)
  ics-open auth list [--check]      list authorized accounts (--check: verify with Google)
  ics-open auth reauth EMAIL        renew an expired/revoked authorization
  ics-open auth remove EMAIL        revoke and delete an account's authorization
  ics-open calendars [COMMAND]      list/import/discover/add/remove/exclude/include/default/
                                    rename/color calendars (see: ics-open calendars --help)
  ics-open config [show|set|unset]  other settings (display time zone, Thunderbird profile)
  ics-open settings                 dialogs to manage calendars (rename, colour, exclude,
                                    import from Thunderbird)

examples:
  ics-open invite.ics                           interactive (terminal or dialogs)
  ics-open --dry-run invite.ics                 show what would happen, change nothing
  ics-open --target "Work" --yes invite.ics     add/update without questions
  ics-open --yes --yes-cancel cancel.ics        also confirm deletions
"""


# --------------------------------------------------------------------------- process files


def _print_show(parsed: model.Parsed, path: Path, display_tz) -> None:
    print(f"=== {path} (method: {parsed.method or 'none'})")
    for warning in parsed.warnings:
        print(f"Warning: {warning}")
    for group in parsed.groups:
        for ev in ([group.master] if group.master else []) + group.overrides:
            print()
            print(model.describe_event(ev, display_tz))
            print(f"UID: {ev.uid}   SEQUENCE: {ev.sequence}   DTSTAMP: {ev.dtstamp or '-'}")
            if ev.description:
                lines = ev.description.splitlines()
                print("Description:")
                for line in lines[:15]:
                    print(f"  {line}")
                if len(lines) > 15:
                    print(f"  … ({len(lines) - 15} more lines)")
    print()


def _print_json(parsed: model.Parsed) -> None:
    out = []
    for group in parsed.groups:
        if group.master:
            out.append(model.body_for_import(group.master))
        for ov in group.overrides:
            body = model.body_for_instance(ov, {})
            body["recurringEventOriginalStart"] = str(ov.recurrence_id)
            out.append(body)
    print(json.dumps({"method": parsed.method, "events": out}, indent=2, ensure_ascii=False))


def cmd_process(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="ics-open", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=COMMANDS_HELP,
        description="Add, update or cancel events from .ics/.vcs invitations in Google Calendar.")
    p.add_argument("files", nargs="+", type=Path, metavar="FILE", help=".ics or .vcs file(s)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--gui", action="store_true", help="use dialogs (zenity)")
    mode.add_argument("--cli", action="store_true", help="use terminal prompts")
    p.add_argument("--show", action="store_true", help="only print the parsed events (no Google access)")
    p.add_argument("--json", action="store_true", help="only print the Google API bodies (no Google access)")
    p.add_argument("-n", "--dry-run", action="store_true", help="look up and report actions, change nothing")
    p.add_argument("-t", "--target", metavar="CAL", help="calendar (name or Google id) for new events")
    p.add_argument("-y", "--yes", action="store_true", help="confirm adding, updating and restoring events")
    p.add_argument("--yes-cancel", action="store_true", help="confirm deleting cancelled events")
    p.add_argument("--overwrite-older", action="store_true",
                   help="allow an older invitation to overwrite a newer calendar entry")
    p.add_argument("--tz", metavar="ZONE", help="time zone for display (default: system)")
    p.add_argument("--debug", action="store_true", help="print tracebacks")
    p.add_argument("--version", action="version", version=f"ics-open {__version__}")
    args = p.parse_args(argv)

    cfg = config.load_config()
    tz_name = args.tz or cfg.get("display_timezone") or tzmod.local_zone_name()
    display_tz = tzmod.get_zone(tz_name)
    if display_tz is None:
        p.error(f"unknown time zone {tz_name!r}")
    ui = CliUI() if (args.show or args.json) else pick_ui(args.gui, args.cli)
    local_name = getattr(display_tz, "key", None) or tzmod.local_zone_name()

    parsed_files = []
    rc = 0
    for path in args.files:
        try:
            parsed_files.append((path, model.load_file(path, local_name)))
        except (OSError, ParseError) as e:
            ui.error(f"Cannot read {path.name}", str(e))
            config.log(f"ERROR reading {path}: {e}")
            rc = 1
    if args.show or args.json:
        for path, parsed in parsed_files:
            _print_json(parsed) if args.json else _print_show(parsed, path, display_tz)
        return rc
    if not parsed_files:
        return rc

    opts = Options(target=args.target, yes=args.yes, yes_cancel=args.yes_cancel,
                   overwrite_older=args.overwrite_older, dry_run=args.dry_run, display_tz=display_tz)
    report = tbimport.auto_import(cfg)
    if report:
        ui.info("ics-open: calendars imported from Thunderbird", "\n".join(report.lines(first=True)))
    proc = None
    try:
        targets = build_targets(cfg)
        proc = Processor(ui, targets, CalendarAPI, opts, log=config.log)
        for path, parsed in parsed_files:
            config.log(f"processing {path} (method {parsed.method or 'none'})")
            proc.process(parsed, path.name)
    except (TargetError, oauth.AuthError, GoogleError) as e:
        ui.error("ics-open", str(e))
        config.log(f"ERROR: {e}")
        return 1
    except urllib.error.URLError as e:
        ui.error("ics-open", f"Cannot reach Google: {e.reason}")
        config.log(f"ERROR network: {e}")
        return 1
    except Exception as e:  # show something useful in dialog mode
        config.log("ERROR unexpected:\n" + traceback.format_exc())
        if args.debug or not ui.gui:
            raise
        ui.error("ics-open: unexpected error", f"{type(e).__name__}: {e}\n\nDetails in "
                                               f"{config.state_dir() / 'ics-open.log'}")
        return 1
    finally:
        if proc is not None:
            ui.finish(proc)
            if proc.last_target is not None and not args.dry_run:
                config.save_state(last_target=proc.last_target.cal_id)
    return 1 if (rc or proc.errors) else 0


# --------------------------------------------------------------------------- auth


def _usage_by_account(cfg: dict) -> dict[str, list[str]]:
    usage: dict[str, list[str]] = {}
    try:
        targets = build_targets(cfg, check_tokens=False)
    except Exception:
        return usage
    for t in targets:
        if t.account:
            usage.setdefault(t.account, []).append(t.name)
    return usage


def _age(iso: str) -> str:
    try:
        days = (datetime.now().astimezone() - datetime.fromisoformat(iso)).days
        return f"{iso[:10]} ({days} d ago)"
    except (TypeError, ValueError):
        return "?"


def cmd_auth(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="ics-open auth", description="Manage Google account authorization.")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    s = sub.add_parser("set-client", help="store the OAuth client JSON downloaded from Google Cloud")
    s.add_argument("file", type=Path)
    s = sub.add_parser("add", help="authorize a Google account")
    s.add_argument("--email", help="pre-select this account on Google's sign-in page")
    s.add_argument("--no-browser", action="store_true", help="only print the sign-in URL")
    s = sub.add_parser("list", help="list authorized accounts")
    s.add_argument("--check", action="store_true", help="verify each authorization with Google")
    s = sub.add_parser("reauth", help="renew the authorization of an account")
    s.add_argument("email")
    s.add_argument("--no-browser", action="store_true", help="only print the sign-in URL")
    s = sub.add_parser("remove", help="revoke and delete an account's authorization")
    s.add_argument("email")
    s.add_argument("--no-revoke", action="store_true", help="only delete the local token")
    args = p.parse_args(argv)
    cfg = config.load_config()
    if args.cmd != "set-client":
        report = tbimport.auto_import(cfg)
        if report:
            print("\n".join(report.lines(first=True)) + "\n")

    try:
        if args.cmd == "set-client":
            client = oauth.set_client(args.file)
            print(f"OAuth client saved to {config.client_file()} (mode 600).")
            print(f"  project: {client.get('project_id', '?')}\n  client id: {client['client_id']}")
            print(f"You can now delete {args.file} (do not commit it).")
            print("Next: ics-open auth add")
            return 0

        if args.cmd in ("add", "reauth"):
            wanted = (args.email or "").lower() or None
            if args.cmd == "reauth" and oauth.load_token(wanted) is None:
                print(f"No existing authorization for {wanted}; creating a new one.")
            record = oauth.interactive_login(login_hint=wanted, open_browser=not args.no_browser)
            print(f"Authorized {record['email']}.")
            used = _usage_by_account(cfg).get(record["email"])
            if used:
                print("Calendars using this account: " + ", ".join(used))
            else:
                print("No calendar uses this account yet. Import them from Thunderbird "
                      "(ics-open calendars import) or pick some: ics-open calendars discover")
            if oauth.LIST_SCOPE not in record.get("scope", "").split():
                print("Note: permission to list calendars was not granted, so 'ics-open calendars "
                      "discover' will not work for this account (adding by id still does).")
            if wanted and record["email"] != wanted:
                print(f"Warning: you signed in as {record['email']}, not {wanted}; "
                      f"the authorization for {wanted} was not changed.", file=sys.stderr)
                return 1
            return 0

        if args.cmd == "remove":
            for message in oauth.remove(args.email, revoke=not args.no_revoke):
                print(message)
            used = _usage_by_account(cfg).get(args.email.lower())
            if used:
                print(f"Calendars using this account are now unavailable: {', '.join(used)}\n"
                      f"(re-authorize, or: ics-open calendars exclude/remove CAL)")
            return 0

        if args.cmd == "list":
            accounts = oauth.list_accounts()
            usage = _usage_by_account(cfg)
            if not accounts:
                print("No authorized Google accounts. Run: ics-open auth add")
            else:
                print(f"Authorized accounts (tokens in {config.tokens_dir()}):")
            failed = False
            for acc in accounts:
                email = acc["email"]
                line = f"  {email:<32} authorized {_age(acc.get('created', ''))}"
                if acc.get("error"):
                    line += f"   ERROR: {acc['error']}"
                elif args.check:
                    ok, message = oauth.check(email)
                    failed |= not ok
                    line += "   OK" if ok else f"\n      {message}"
                print(line)
                if usage.get(email):
                    print(f"      calendars: {', '.join(usage[email])}")
            missing = {a: names for a, names in usage.items() if a not in {x["email"] for x in accounts}}
            if missing:
                print("\nUsed by calendars but not authorized:")
                for account, names in sorted(missing.items()):
                    print(f"  {account:<32} calendars: {', '.join(names)}")
                    print(f"      ics-open auth add --email {account}")
            return 1 if failed else 0
    except oauth.AuthError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError) as e:
        print(f"Error: cannot reach Google: {getattr(e, 'reason', e)}", file=sys.stderr)
        return 1
    return 2


# --------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "auth":
        return cmd_auth(argv[1:])
    if argv and argv[0] == "calendars":
        return cmd_calendars(argv[1:])
    if argv and argv[0] == "config":
        return cmd_config(argv[1:])
    if argv and argv[0] == "settings":
        from .settings_gui import run_settings
        return run_settings()
    if argv and argv[0] == "process":
        argv = argv[1:]
    if not argv:
        cmd_process(["--help"])
    try:
        return cmd_process(argv)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
