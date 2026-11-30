"""`ics-open calendars …` and `ics-open config …`: settings without editing JSON."""

from __future__ import annotations

import argparse
import re
import sys
import urllib.error
from pathlib import Path

from . import colors, config, oauth, tbimport, thunderbird
from . import tz as tzmod
from .gcal import CalendarAPI, GoogleError
from .processor import TargetError
from .targets import build_targets, entry_name, find_entry, find_target

CALENDARS_HELP = """\
commands:
  list [--ids] [--all]          calendars events can go to (default command)
  import [--profile DIR]        import Google calendars (names, colours, accounts) from Thunderbird
  discover [--account E]        show writable calendars of your Google accounts, pick ones to add
  add ID|primary [--account E] [--name N]
                                add a calendar by its Google id (or change its account)
  remove CAL                    remove a calendar from ics-open
  exclude CAL / include CAL     keep a calendar but do not use it / use it again
  default [CAL | --clear]       calendar preselected for new events
  rename CAL NAME | --reset     name shown by ics-open (--reset: Thunderbird's/Google's name)
  color CAL COLOR | --reset     colour shown by ics-open: #RRGGBB or red, orange, yellow, green,
                                blue, purple, pink, brown, gray, black, white

CAL is a calendar name (also its Thunderbird or Google name) or its Google id.
Thunderbird calendars are imported automatically on first use; run 'import' again to pick up
calendars, names and colours changed in Thunderbird. Your own names and colours are kept.
"""


def _fail(message: str) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return 1


def _authorized() -> list[str]:
    return [a["email"] for a in oauth.list_accounts() if "error" not in a]


def _status(t) -> str:
    if t.excluded:
        return "excluded"
    return "ok" if t.available else t.problem


def _origin(t) -> str:
    if t.source != "thunderbird":
        return "added"
    if t.tb_missing:
        return "no longer in Thunderbird"
    return f"Thunderbird: {t.alias!r}" if t.alias else "Thunderbird"


def _print_targets(cfg: dict, targets, show_ids: bool) -> None:
    imported = cfg.get("thunderbird_import") or {}
    if imported.get("profile"):
        print(f"Thunderbird import: {imported.get('date', '?')[:16].replace('T', ' ')} from {imported['profile']}"
              f"\n  (refresh: ics-open calendars import)\n")
    if not targets:
        print("No calendars. Import them from Thunderbird (ics-open calendars import) or pick some\n"
              "from your Google accounts (ics-open calendars discover).")
        return
    ansi = sys.stdout.isatty()
    width = max(len(t.name) for t in targets)
    acc_width = max(len(t.account or "?") for t in targets)
    org_width = max(len(_origin(t)) for t in targets)
    for t in targets:
        mark = "*" if t.default else " "
        print(f" {mark} {colors.swatch(t.color, ansi)} {t.name:<{width}}  {t.account or '?':<{acc_width}}  "
              f"{_origin(t):<{org_width}}  {_status(t)}")
        if show_ids:
            print(f"     {'':<{width}}  id: {t.cal_id}" + (f"   colour: {t.color}" if t.color else ""))
    print("\n* = preselected for new events (ics-open calendars default CAL)")
    if any(t.tb_missing for t in targets):
        print("Calendars no longer in Thunderbird are kept; remove one with: ics-open calendars remove CAL")


def _offer_auth(accounts: list[str]) -> None:
    """After an import in a terminal: authorize the accounts right away."""
    if not accounts or not sys.stdin.isatty():
        return
    try:
        oauth.load_client()
    except oauth.AuthError:
        print("\nTo authorize them, first store the OAuth client: ics-open auth set-client FILE")
        return
    for account in accounts:
        try:
            answer = input(f"\nAuthorize {account} now? Opens the browser. [Y/n] ").strip().lower()
        except EOFError:
            return
        if answer not in ("", "y", "yes"):
            continue
        try:
            record = oauth.interactive_login(login_hint=account)
        except oauth.AuthError as e:
            print(f"  {account}: {e}")
            continue
        if record["email"] != account:
            print(f"  You signed in as {record['email']}, not {account}; {account} is still not authorized.")
        else:
            print(f"  Authorized {account}.")


# --------------------------------------------------------------------------- operations
# Shared by the command line and the settings dialog: change cfg, save it, return a message.
# Problems raise TargetError.


def _target(cfg: dict, cal_id: str):
    return next(t for t in build_targets(cfg, check_tokens=False, include_excluded=True)
                if t.cal_id.lower() == cal_id.lower())


def _entry_for(cfg: dict, t) -> dict:
    entry = find_entry(cfg, t.cal_id)
    if entry is None:
        raise TargetError(f"{t.name!r} is no longer configured")
    return entry


def _drop_default(cfg: dict, cal_id: str) -> None:
    if str(cfg.get("default_calendar", "")).lower() == cal_id.lower():
        cfg.pop("default_calendar")


def set_default(cfg: dict, t) -> str:
    if t.excluded:
        raise TargetError(f"{t.name!r} is excluded; include it first.")
    cfg["default_calendar"] = t.cal_id
    config.save_config(cfg)
    return f"New events will preselect {t.name!r}."


def clear_default(cfg: dict) -> str:
    cfg.pop("default_calendar", None)
    config.save_config(cfg)
    return "Default cleared; the last used calendar (else Thunderbird's default) is preselected."


def remove_calendar(cfg: dict, t) -> str:
    entry = _entry_for(cfg, t)
    cfg["calendars"] = [e for e in cfg.get("calendars", []) if e is not entry]
    _drop_default(cfg, t.cal_id)
    config.save_config(cfg)
    message = f"Removed {t.name!r}."
    if t.source == "thunderbird" and not t.tb_missing:
        message += ("\nIt is still in Thunderbird, but 'ics-open calendars import' will not add it again.\n"
                    "(To keep it without using it: ics-open calendars exclude CAL)")
    return message


def set_excluded(cfg: dict, t, excluded: bool) -> str:
    entry = _entry_for(cfg, t)
    if bool(entry.get("excluded")) == excluded:
        return f"{t.name!r} is {'already' if excluded else 'not'} excluded."
    if excluded:
        entry["excluded"] = True
        _drop_default(cfg, t.cal_id)
    else:
        entry.pop("excluded", None)
    config.save_config(cfg)
    return (f"Excluded {t.name!r}; ics-open will neither search nor offer it." if excluded
            else f"{t.name!r} is used again.")


def set_name(cfg: dict, t, name: str | None) -> str:
    """Own display name; None/empty = back to the Thunderbird/Google name."""
    entry = _entry_for(cfg, t)
    entry.pop("name", None)
    name = (name or "").strip()
    if name and name != entry_name(entry):
        entry["name"] = name
    config.save_config(cfg)
    return f"{t.name!r} is now shown as {entry_name(entry)!r}."


def set_color(cfg: dict, t, color: str | None) -> str:
    """Own colour; None/empty = back to the Thunderbird/Google colour."""
    entry = _entry_for(cfg, t)
    value = None
    if color:
        value = colors.normalize(color)
        if not value:
            raise TargetError(f"not a colour: {color!r} (use #RRGGBB or a name like blue)")
    entry.pop("color", None)
    if value:
        entry["color"] = value
    config.save_config(cfg)
    shown = _target(cfg, t.cal_id).color
    return f"{t.name!r}: colour {shown or 'none'}" + ("" if value else " (from Thunderbird/Google)" if shown else "")


# --------------------------------------------------------------------------- calendars


def _discover(cfg: dict, account: str | None, show_ids: bool = False) -> int:
    accounts = [account.lower()] if account else _authorized()
    if not accounts:
        return _fail("no authorized accounts. Run: ics-open auth add")
    known = {t.cal_id.lower(): t for t in build_targets(cfg, check_tokens=False, include_excluded=True)}
    rows = []
    for acc in accounts:
        if acc not in _authorized():
            print(f"{acc}: not authorized (ics-open auth add --email {acc})")
            continue
        if not oauth.has_scope(acc, oauth.LIST_SCOPE):
            print(f"{acc}: listing calendars needs one more permission; run: ics-open auth reauth {acc}")
            continue
        try:
            calendars = CalendarAPI(acc).list_calendars()
        except (oauth.AuthError, GoogleError) as e:
            print(f"{acc}: {e}")
            continue
        for cal in sorted(calendars, key=lambda c: (not c.get("primary"), c.get("summary", "").lower())):
            rows.append((acc, cal))
    if not rows:
        return 0
    ansi = sys.stdout.isatty()
    name_w = min(40, max(len(c.get("summaryOverride") or c.get("summary") or c["id"]) for _, c in rows))
    acc_w = max(len(a) for a, _ in rows)
    addable = []  # new calendars, or known ones used through another account (picking switches)
    for no, (acc, cal) in enumerate(rows, 1):
        name = (cal.get("summaryOverride") or cal.get("summary") or cal["id"])[:40]
        t = known.get(cal["id"].lower())
        if t is None:
            status = "-"
            addable.append(no)
        elif t.excluded:
            status = f"excluded (as {t.name!r})"
        elif t.account != acc:
            status = f"in use as {t.name!r} via {t.account or '?'}"
            addable.append(no)
        else:
            status = f"in use as {t.name!r}"
        role = cal.get("accessRole", "")
        print(f" {no:>2}) {colors.swatch(cal.get('backgroundColor'), ansi)} {name:<{name_w}}  {acc:<{acc_w}}  "
              f"{role:<6}  {status}")
        if show_ids:
            print(f"     id: {cal['id']}")
    if not addable:
        print("\nAll listed calendars are already in ics-open.")
        return 0
    if not sys.stdin.isatty():
        print("\nRun this in a terminal to pick by number, or: ics-open calendars add ID --account EMAIL"
              "\n(ids: ics-open calendars discover --ids)")
        return 0
    try:
        answer = input("\nAdd which calendars? Numbers, e.g. 1,3-4 (Enter = none). Picking a calendar "
                       "in use via\nanother account switches it to the listed account: ").strip()
    except EOFError:
        return 0
    chosen = set()
    for part in filter(None, re.split(r"[,\s]+", answer)):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            return _fail(f"not a number or range: {part!r}")
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        chosen.update(range(lo, hi + 1))
    picked: dict[str, int] = {}
    for no in sorted(chosen):
        if not 1 <= no <= len(rows):
            print(f"  {no}: no such row")
            continue
        acc, cal = rows[no - 1]
        t = known.get(cal["id"].lower())
        if cal["id"].lower() in picked:
            print(f"  {no}: skipped, same calendar as {picked[cal['id'].lower()]} (one account per calendar)")
            continue
        if t is not None and t.excluded:
            print(f"  {no}: skipped, {t.name!r} is excluded (ics-open calendars include {t.cal_id})")
            continue
        if t is not None and t.account == acc:
            print(f"  {no}: already in ics-open as {t.name!r} via {acc}")
            continue
        picked[cal["id"].lower()] = no
        google = {"name": cal.get("summaryOverride") or cal.get("summary") or cal["id"],
                  "color": colors.normalize(cal.get("backgroundColor")) or ""}
        entry = _store_calendar(cfg, cal["id"], acc, google)
        if t is None:
            print(f"  {no}: added {entry_name(entry)!r} ({acc})")
        else:
            renamed = f"; now shown as {entry_name(entry)!r}" if entry_name(entry) != t.name else ""
            print(f"  {no}: {t.name!r} now uses {acc} (was {t.account or 'unknown'}){renamed}")
    config.save_config(cfg)
    return 0


def _name_taken(cfg: dict, name: str, cal_id: str) -> bool:
    return any(t.name.lower() == name.lower() and t.cal_id.lower() != cal_id.lower()
               for t in build_targets(cfg, check_tokens=False, include_excluded=True))


def _store_calendar(cfg: dict, cal_id: str, account: str, google: dict, name: str | None = None) -> dict:
    """Add a calendar (or update account/Google data of a known one)."""
    google = {k: v for k, v in google.items() if v}
    entry = find_entry(cfg, cal_id)
    if entry is None:
        if not name and _name_taken(cfg, google.get("name") or cal_id, cal_id):
            name = f"{google.get('name') or cal_id} ({account.split('@')[0]})"
        entry = {"id": cal_id}
        cfg.setdefault("calendars", []).append(entry)
    entry["account"] = account
    entry["google"] = {**(entry.get("google") or {}), **google}
    if name:
        entry["name"] = name
    return entry


def _add(cfg: dict, cal_id: str, account: str | None, name: str | None) -> int:
    authorized = _authorized()
    if account:
        account = account.lower()
        if account not in authorized:
            return _fail(f"{account} is not authorized. Run: ics-open auth add --email {account}")
    elif len(authorized) == 1:
        account = authorized[0]
    else:
        return _fail("--account EMAIL is required (authorized: " + ", ".join(authorized or ["none"]) + ")")
    if cal_id.lower() == "primary":
        cal_id = account
    try:
        info = CalendarAPI(account).calendar_info(cal_id)
    except GoogleError as e:
        if e.status in (403, 404):
            return _fail(f"{account} cannot see calendar {cal_id!r} ({e})")
        raise
    role = info.get("accessRole")
    if role not in ("owner", "writer"):
        return _fail(f"{account} has only {role or 'no'!r} access to {cal_id!r}; events cannot be added.")
    existing = find_entry(cfg, cal_id)
    if existing and existing.get("excluded"):
        return _fail(f"{entry_name(existing)!r} is already known but excluded. "
                     f"Use: ics-open calendars include {cal_id}")
    old_account = (existing or {}).get("account")
    entry = _store_calendar(cfg, cal_id, account, {"name": info.get("summary")}, name)
    config.save_config(cfg)
    if existing is None:
        print(f"Added {entry_name(entry)!r} ({role}, via {account}).")
    elif old_account != account:
        print(f"{entry_name(entry)!r} now uses {account} ({role}).")
    else:
        print(f"{entry_name(entry)!r} is already available ({role}, via {account}).")
    return 0


def cmd_calendars(argv: list[str]) -> int:
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help"):
        argv = ["list", *argv]
    p = argparse.ArgumentParser(prog="ics-open calendars", epilog=CALENDARS_HELP,
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                description="Manage the calendars events can be added to.")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    s = sub.add_parser("list", help="list calendars")
    s.add_argument("--ids", action="store_true", help="show Google calendar ids and colours")
    s.add_argument("--all", action="store_true", help="include excluded calendars")
    s = sub.add_parser("import", help="import Google calendars from Thunderbird")
    s.add_argument("--profile", metavar="DIR", help="Thunderbird profile (default: the configured/detected one)")
    s.add_argument("--no-auth", action="store_true", help="do not offer to authorize new accounts")
    s = sub.add_parser("discover", help="list your accounts' writable calendars and pick ones to add")
    s.add_argument("--account", metavar="EMAIL")
    s.add_argument("--ids", action="store_true", help="show Google calendar ids")
    s = sub.add_parser("add", help="add a calendar by id ('primary' = the account's main calendar)")
    s.add_argument("calendar_id", metavar="ID")
    s.add_argument("--account", metavar="EMAIL")
    s.add_argument("--name")
    s = sub.add_parser("remove", help="remove a calendar from ics-open")
    s.add_argument("calendar", metavar="CAL")
    s = sub.add_parser("exclude", help="do not use a calendar")
    s.add_argument("calendar", metavar="CAL")
    s = sub.add_parser("include", help="use an excluded calendar again")
    s.add_argument("calendar", metavar="CAL")
    s = sub.add_parser("default", help="show/set the calendar preselected for new events")
    s.add_argument("calendar", metavar="CAL", nargs="?")
    s.add_argument("--clear", action="store_true", help="back to 'last used'")
    s = sub.add_parser("rename", help="change the name ics-open shows for a calendar")
    s.add_argument("calendar", metavar="CAL")
    s.add_argument("new_name", metavar="NAME", nargs="?")
    s.add_argument("--reset", action="store_true", help="back to the Thunderbird/Google name")
    s = sub.add_parser("color", aliases=["colour"], help="change the colour ics-open shows for a calendar")
    s.add_argument("calendar", metavar="CAL")
    s.add_argument("color", metavar="COLOR", nargs="?")
    s.add_argument("--reset", action="store_true", help="back to the Thunderbird/Google colour")
    args = p.parse_args(argv)
    cfg = config.load_config()

    try:
        if args.cmd == "import":
            try:
                report = tbimport.import_thunderbird(cfg, args.profile)
            except tbimport.ImportFailed as e:
                return _fail(str(e))
            config.save_config(cfg)
            print("\n".join(report.lines()))
            if not args.no_auth:
                _offer_auth(report.need_auth)
            return 0

        report = tbimport.auto_import(cfg)
        if report:
            print("\n".join(report.lines(first=True)) + "\n")

        if args.cmd == "list":
            _print_targets(cfg, build_targets(cfg, include_excluded=args.all), args.ids)
            return 0
        if args.cmd == "discover":
            return _discover(cfg, args.account, args.ids)
        if args.cmd == "add":
            return _add(cfg, args.calendar_id, args.account, args.name)

        all_targets = build_targets(cfg, check_tokens=False, include_excluded=True)

        if args.cmd == "default":
            if args.clear:
                print(clear_default(cfg))
                return 0
            if not args.calendar:
                current = str(cfg.get("default_calendar") or "").lower()
                t = next((t for t in all_targets if t.cal_id.lower() == current), None)
                print(f"Default: {t.name} ({t.cal_id})" if t else
                      "No default set; the last used calendar (else Thunderbird's default) is preselected.")
                return 0
            print(set_default(cfg, find_target(all_targets, args.calendar)))
            return 0

        t = find_target(all_targets, args.calendar)
        if args.cmd == "remove":
            print(remove_calendar(cfg, t))
        elif args.cmd in ("exclude", "include"):
            print(set_excluded(cfg, t, args.cmd == "exclude"))
        elif args.cmd == "rename":
            if args.reset == bool(args.new_name):
                return _fail("give either a new NAME or --reset")
            print(set_name(cfg, t, args.new_name))
        elif args.cmd in ("color", "colour"):
            if args.reset == bool(args.color):
                return _fail("give either a COLOR or --reset")
            message = set_color(cfg, t, args.color)
            color = _target(cfg, t.cal_id).color
            print(f"{message} {colors.swatch(color, sys.stdout.isatty())}".rstrip())
        return 0
    except TargetError as e:
        return _fail(str(e))
    except urllib.error.URLError as e:
        return _fail(f"cannot reach Google: {e.reason}")
    except (GoogleError, oauth.AuthError) as e:
        return _fail(str(e))


# --------------------------------------------------------------------------- config

SETTINGS = {
    "display-timezone": ("display_timezone", "time zone used to show times, e.g. Europe/Warsaw"),
    "thunderbird-profile": ("thunderbird_profile", "Thunderbird profile used by 'ics-open calendars import'"),
}


def cmd_config(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="ics-open config", description="Show or change ics-open settings.",
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="settings:\n" + "\n".join(f"  {k:<22}{d}" for k, (_, d) in SETTINGS.items())
                                + "\n\nCalendars are managed with: ics-open calendars --help")
    sub = p.add_subparsers(dest="cmd", metavar="COMMAND")
    sub.add_parser("show", help="show settings and file locations (default)")
    s = sub.add_parser("set", help="change a setting")
    s.add_argument("key", choices=sorted(SETTINGS))
    s.add_argument("value")
    s = sub.add_parser("unset", help="reset a setting to automatic")
    s.add_argument("key", choices=sorted(SETTINGS))
    args = p.parse_args(argv or ["show"])
    cfg = config.load_config()

    if args.cmd == "set":
        json_key = SETTINGS[args.key][0]
        value = args.value
        if args.key == "display-timezone" and tzmod.get_zone(value) is None:
            return _fail(f"unknown time zone {value!r} (use names like Europe/Warsaw)")
        if args.key == "thunderbird-profile":
            path = Path(value).expanduser().resolve()
            if not (path / "prefs.js").exists():
                return _fail(f"{path} is not a Thunderbird profile (no prefs.js)")
            value = str(path)
        cfg[json_key] = value
        config.save_config(cfg)
        print(f"{args.key} = {value}")
        if args.key == "thunderbird-profile":
            print("Import its calendars with: ics-open calendars import")
        return 0
    if args.cmd == "unset":
        cfg.pop(SETTINGS[args.key][0], None)
        config.save_config(cfg)
        print(f"{args.key} reset to automatic.")
        return 0

    profile = thunderbird.find_profile(cfg.get("thunderbird_profile"))
    imported = cfg.get("thunderbird_import") or {}
    when = imported.get("date", "?")[:16].replace("T", " ") if imported.get("profile") else "never"
    print(f"display-timezone      {cfg.get('display_timezone') or tzmod.local_zone_name() + '  (automatic)'}")
    print(f"thunderbird-profile   {cfg.get('thunderbird_profile') or str(profile) + '  (automatic)'}")
    print(f"Thunderbird import    {when}")
    targets = build_targets(cfg, check_tokens=False, include_excluded=True)
    default = next((t for t in targets if t.default), None)
    last = str(config.load_state().get("last_target", "")).lower()
    if default is None or str(cfg.get("default_calendar", "")).lower() == default.cal_id.lower():
        source = ""
    elif last == default.cal_id.lower():
        source = "  (last used)"
    else:
        source = "  (Thunderbird's default)"
    print(f"default calendar      {default.name if default else '-'}{source}")
    print(f"calendars             {len([t for t in targets if not t.excluded])} in use "
          f"(ics-open calendars list --all)")
    excluded = [t.name for t in targets if t.excluded]
    renamed = [f"{t.tb_name or t.google_name} -> {t.name}" for t in targets
               if (t.tb_name or t.google_name) and (t.tb_name or t.google_name) != t.name]
    print(f"excluded calendars    {', '.join(excluded) or '-'}")
    print(f"renamed calendars     {', '.join(renamed) or '-'}")
    print(f"\nconfig file   {config.config_file()}")
    print(f"OAuth client  {config.client_file()}" + ("" if config.client_file().exists() else "  (missing)"))
    print(f"tokens        {config.tokens_dir()}")
    print(f"log           {config.state_dir() / 'ics-open.log'}")
    return 0
