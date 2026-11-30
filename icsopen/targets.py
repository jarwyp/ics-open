"""Calendars events can go to: the entries of config.json.

Entries come from `ics-open calendars import` (Thunderbird), `discover` or `add`:
    {"id": "<google calendar id>", "account": "me@example.com",
     "name": "own name", "color": "#RRGGBB", "excluded": true,          # set by the user
     "thunderbird": {"name": …, "color": …, "default": true, "missing": true},   # set by import
     "google": {"name": …, "color": …}}                                 # set by discover/add
Own values win over Thunderbird's, Thunderbird's over Google's.
"""

from __future__ import annotations

from . import colors, config, oauth
from .processor import Target, TargetError, find_target

__all__ = ["build_targets", "find_target", "find_entry", "entry_name", "TargetError"]


def entry_name(entry: dict) -> str:
    return (entry.get("name") or (entry.get("thunderbird") or {}).get("name")
            or (entry.get("google") or {}).get("name") or entry["id"])


def entry_color(entry: dict) -> str:
    for value in (entry.get("color"), (entry.get("thunderbird") or {}).get("color"),
                  (entry.get("google") or {}).get("color")):
        if colors.normalize(value):
            return colors.normalize(value)
    return ""


def find_entry(cfg: dict, cal_id: str) -> dict | None:
    return next((e for e in cfg.get("calendars", []) if isinstance(e, dict)
                 and e.get("id", "").lower() == cal_id.lower()), None)


def build_targets(cfg: dict, check_tokens: bool = True, include_excluded: bool = False) -> list[Target]:
    targets: list[Target] = []
    for entry in cfg.get("calendars", []):
        if not isinstance(entry, dict) or not entry.get("id"):
            continue
        tb, google = entry.get("thunderbird") or {}, entry.get("google") or {}
        t = Target(name=entry_name(entry), cal_id=entry["id"],
                   account=(entry.get("account") or "").lower() or None,
                   source="thunderbird" if tb else "added", tb_name=tb.get("name", ""),
                   google_name=google.get("name", ""), color=entry_color(entry),
                   tb_default=bool(tb.get("default")), tb_missing=bool(tb.get("missing")))
        if entry.get("excluded"):
            if not include_excluded:
                continue
            t.excluded, t.available, t.problem = True, False, "excluded"
        targets.append(t)

    active = [t for t in targets if not t.excluded]
    preferred = None
    for key in (cfg.get("default_calendar"), config.load_state().get("last_target")):
        preferred = next((t for t in active if key and t.cal_id.lower() == str(key).lower()), None)
        if preferred:
            break
    preferred = preferred or next((t for t in active if t.tb_default), None)
    if preferred:
        preferred.default = True

    authorized = {a["email"] for a in oauth.list_accounts() if "error" not in a}
    for t in active:
        if not t.account:
            if len(authorized) == 1:
                t.account = next(iter(authorized))
            else:
                t.available, t.problem = False, \
                    f"unknown Google account: ics-open calendars add {t.cal_id} --account EMAIL"
        elif t.account not in authorized:
            t.available, t.problem = False, f"account not authorized: ics-open auth add --email {t.account}"
    if check_tokens:
        for account in sorted({t.account for t in active if t.available}):
            try:
                oauth.get_access_token(account)
            except oauth.AuthError as e:
                problem = (f"needs re-authorization: ics-open auth reauth {account}"
                           if isinstance(e, oauth.ReauthRequired) else str(e))
                for t in active:
                    if t.account == account:
                        t.available, t.problem = False, problem
    return targets
