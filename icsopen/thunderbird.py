"""Read the calendar registry (names, colours, providers, accounts) from a Thunderbird profile.

Used only by `ics-open calendars import`; ics-open never talks to Thunderbird at run time."""

from __future__ import annotations

import configparser
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

BASES = [
    Path.home() / "snap/thunderbird/common/.thunderbird",
    Path.home() / ".thunderbird",
    Path.home() / ".var/app/org.mozilla.Thunderbird/.thunderbird",
]

_PREF_RE = re.compile(r'^\s*user_pref\("((?:[^"\\]|\\.)*)",\s*(.*)\);\s*$')
_CALDAV_RE = re.compile(r"^https://(?:apidata\.googleusercontent\.com/caldav/v2|"
                        r"www\.google\.com/calendar/dav)/([^/]+)/(?:events|user)", re.IGNORECASE)


@dataclass
class TbCalendar:
    key: str
    name: str
    type: str
    uri: str
    username: str
    readonly: bool
    disabled: bool
    main_default: bool
    google_id: str | None
    color: str = ""

    def provider(self) -> str:
        """Human-readable provider, for calendars ics-open cannot write to."""
        host = urlparse(self.uri).hostname or ""
        if self.type == "storage":
            return "local Thunderbird calendar"
        if self.type == "caldav":
            return f"CalDAV at {host}" if host else "CalDAV"
        if self.type == "ics":
            return f"ICS subscription ({host})" if host else "ICS subscription"
        return f"{self.type or 'unknown'} provider"


def find_profile(override: str | None = None) -> Path | None:
    if override:
        path = Path(override).expanduser()
        return path if (path / "prefs.js").exists() else None
    for base in BASES:
        ini = base / "profiles.ini"
        if not ini.exists():
            continue
        parser = configparser.RawConfigParser()
        parser.optionxform = str
        try:
            parser.read(ini, encoding="utf-8")
        except configparser.Error:
            continue
        candidates = []
        for section in parser.sections():  # [Install…] Default= is what Thunderbird really uses
            if section.startswith("Install") and parser.has_option(section, "Default"):
                candidates.append(parser.get(section, "Default"))
        profiles = [s for s in parser.sections() if s.startswith("Profile")]
        candidates += [parser.get(s, "Path") for s in profiles
                       if parser.get(s, "Default", fallback="0") == "1" and parser.has_option(s, "Path")]
        candidates += [parser.get(s, "Path") for s in profiles if parser.has_option(s, "Path")]
        for candidate in candidates:
            for path in (base / candidate, Path(candidate)):
                if (path / "prefs.js").exists():
                    return path
    return None


def read_prefs(profile: Path, prefix: str) -> dict:
    prefs = {}
    try:
        text = (profile / "prefs.js").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return prefs
    for line in text.splitlines():
        m = _PREF_RE.match(line)
        if not m or not m.group(1).startswith(prefix):
            continue
        raw = m.group(2).strip()
        try:
            prefs[m.group(1)] = json.loads(raw)
        except ValueError:
            prefs[m.group(1)] = raw
    return prefs


def google_id(cal_type: str, uri: str) -> str | None:
    if cal_type == "caldav":
        m = _CALDAV_RE.match(uri)
        return unquote(m.group(1)) if m else None
    if cal_type == "gdata":  # "Provider for Google Calendar" add-on
        query = parse_qs(urlparse(uri).query)
        if query.get("calendar"):
            return unquote(query["calendar"][0])
    return None


def calendars(profile: Path) -> list[TbCalendar]:
    prefix = "calendar.registry."
    fields: dict[str, dict] = {}
    for key, value in read_prefs(profile, prefix).items():
        cal_key, _, name = key[len(prefix):].partition(".")
        fields.setdefault(cal_key, {})[name] = value
    result = []
    for cal_key, f in fields.items():
        cal_type, uri = str(f.get("type", "")), str(f.get("uri", ""))
        username = str(f.get("username", ""))
        if not username and cal_type == "gdata":
            username = urlparse(uri).netloc
        result.append(TbCalendar(
            key=cal_key, name=str(f.get("name", cal_key)), type=cal_type, uri=uri,
            username=username.lower(), readonly=bool(f.get("readOnly", False)),
            disabled=bool(f.get("disabled", False)),
            main_default=bool(f.get("calendar-main-default", False)),
            google_id=google_id(cal_type, uri), color=str(f.get("color", ""))))
    return result
