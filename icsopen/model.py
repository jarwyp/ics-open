"""Events extracted from iCalendar data, Google Calendar request bodies and comparisons."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import ical
from . import tz as tzmod
from .ical import ParseError

UTC = ZoneInfo("UTC")
MARK = "icsOpen"
MARK_SEQ = "icsOpenSequence"
MARK_STAMP = "icsOpenDtstamp"
DETAILS_HEADER = "-- Invitation details (added by ics-open) --"
DESCRIPTION_LIMIT = 8000
INFO_METHODS = {"REPLY", "COUNTER", "DECLINECOUNTER", "REFRESH"}

_DT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?(Z)?)?$")
_DUR_RE = re.compile(r"^([+-])?P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


# --------------------------------------------------------------------------- data


@dataclass
class Person:
    name: str = ""
    email: str = ""
    note: str = ""

    def label(self) -> str:
        if self.name and self.email and self.name.lower() != self.email.lower():
            text = f"{self.name} <{self.email}>"
        else:
            text = self.name or self.email or "(unknown)"
        return f"{text} ({self.note})" if self.note else text


@dataclass
class Event:
    uid: str
    start: date | datetime
    end: date | datetime
    summary: str = ""
    description: str = ""
    location: str = ""
    recurrence_id: date | datetime | None = None
    sequence: int = 0
    dtstamp: str = ""
    rrule: list[str] = field(default_factory=list)
    status: str = "CONFIRMED"
    transparent: bool = False
    private: bool = False
    organizer: Person | None = None
    attendees: list[Person] = field(default_factory=list)
    reminders: list[int] = field(default_factory=list)
    join_url: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def all_day(self) -> bool:
        return not isinstance(self.start, datetime)

    @property
    def cancelled(self) -> bool:
        return self.status == "CANCELLED"

    @property
    def title(self) -> str:
        return self.summary or "(no title)"


@dataclass
class Group:
    """All VEVENTs sharing one UID: the master (or single event) plus changed occurrences."""

    uid: str
    master: Event | None = None
    overrides: list[Event] = field(default_factory=list)

    @property
    def title(self) -> str:
        ev = self.master or (self.overrides[0] if self.overrides else None)
        return ev.title if ev else "(no title)"


@dataclass
class Parsed:
    method: str
    groups: list[Group]
    warnings: list[str]


# --------------------------------------------------------------------------- parsing


def parse_duration(text: str) -> timedelta:
    m = _DUR_RE.match(text.strip())
    if not m or text.strip() in ("P", "PT", "-P", "+P"):
        raise ParseError(f"Bad duration {text!r}")
    weeks, days, hours, minutes, seconds = (int(g or 0) for g in m.groups()[1:])
    td = timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)
    return -td if m.group(1) == "-" else td


_V1_FREQ = {"D": "DAILY", "W": "WEEKLY", "MP": "MONTHLY", "MD": "MONTHLY", "YM": "YEARLY", "YD": "YEARLY"}
_V1_HEAD = re.compile(r"(MP|MD|YM|YD|D|W)(\d+)")
_DAYS = {"MO", "TU", "WE", "TH", "FR", "SA", "SU"}


def vcal1_rrule(rule: str) -> str:
    """Convert a basic vCalendar 1.0 recurrence rule (e.g. 'W1 MO TH #10') to RFC 5545."""
    toks = rule.upper().split()
    m = _V1_HEAD.fullmatch(toks[0]) if toks else None
    if not m:
        raise ParseError(f"Unsupported vCalendar 1.0 recurrence rule {rule!r}")
    kind, interval = m.group(1), int(m.group(2))
    rest = toks[1:]
    count = until = None
    if rest and rest[-1].startswith("#"):
        count = int(rest[-1][1:] or 0)
        rest = rest[:-1]
    elif rest and re.fullmatch(r"\d{8}(T\d{4,6}Z?)?", rest[-1]):
        until = rest[-1]
        rest = rest[:-1]
    if any(_V1_HEAD.fullmatch(t) for t in rest):
        raise ParseError(f"Nested vCalendar 1.0 recurrence rules are not supported: {rule!r}")
    parts = [f"FREQ={_V1_FREQ[kind]}"]
    if interval > 1:
        parts.append(f"INTERVAL={interval}")
    if kind == "W":
        days = [t for t in rest if t in _DAYS]
        if days:
            parts.append("BYDAY=" + ",".join(days))
    elif kind == "MD":
        vals = []
        for t in rest:
            if t == "LD":
                vals.append("-1")
            elif mm := re.fullmatch(r"(\d+)([+-])?", t):
                vals.append(str(-int(mm.group(1)) if mm.group(2) == "-" else int(mm.group(1))))
        if vals:
            parts.append("BYMONTHDAY=" + ",".join(vals))
    elif kind == "MP":
        byday, ordinal = [], None
        for t in rest:
            if mm := re.fullmatch(r"(\d)([+-])", t):
                ordinal = -int(mm.group(1)) if mm.group(2) == "-" else int(mm.group(1))
            elif t in _DAYS and ordinal is not None:
                byday.append(f"{ordinal}{t}")
        if byday:
            parts.append("BYDAY=" + ",".join(byday))
    elif kind in ("YM", "YD"):
        nums = [t for t in rest if t.isdigit()]
        if nums:
            parts.append(("BYMONTH=" if kind == "YM" else "BYYEARDAY=") + ",".join(nums))
    if count:
        parts.append(f"COUNT={count}")
    if until:
        parts.append(f"UNTIL={until}")
    return ";".join(parts)


class _Context:
    """Per-VCALENDAR parsing state (time zones, version quirks)."""

    def __init__(self, cal: ical.Component, local_name: str):
        self.vcal1 = cal.raw("VERSION").startswith("1.")
        vtz = {c.raw("TZID"): c for c in cal.sub("VTIMEZONE") if c.raw("TZID")}
        self.local_name = local_name
        self.resolver = tzmod.TzResolver(vtz, local_name)
        self.warnings: list[str] = []
        self.v1_offsets: set[timedelta] = set()
        if self.vcal1:
            off = tzmod.parse_offset(cal.raw("TZ"))
            if off is not None:
                self.v1_offsets.add(off)
                daylight = cal.raw("DAYLIGHT").split(";")
                if daylight[0].upper() == "TRUE" and len(daylight) > 1:
                    dst = tzmod.parse_offset(daylight[1])
                    if dst is not None:
                        self.v1_offsets.add(dst)
        self._floating_warned = False

    def zone(self, tzid: str, year: int) -> ZoneInfo:
        try:
            return self.resolver.resolve(tzid, year)
        except tzmod.UnknownTimezone as e:
            raise ParseError(f"{e}. Add it to WINDOWS_TO_IANA in icsopen/tz.py.") from None

    def floating(self, year: int) -> ZoneInfo:
        if self.v1_offsets:
            zone = self.resolver.for_offsets(self.v1_offsets, year)
            if zone:
                return zone
        if not self._floating_warned:
            self.warnings.append(f"Some times have no time zone; interpreted as local time ({self.local_name}).")
            self._floating_warned = True
        return ZoneInfo(self.local_name)

    def dt(self, prop: ical.Property, value: str | None = None) -> date | datetime:
        text = (prop.value if value is None else value).strip()
        m = _DT_RE.match(text)
        if not m:
            raise ParseError(f"Bad date/time {text!r} in {prop.name}")
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if prop.param("VALUE").upper() == "DATE" or m.group(4) is None:
            return date(y, mo, d)
        hh, mi, ss = int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
        if m.group(7):
            zone = UTC
        elif prop.param("TZID"):
            zone = self.zone(prop.param("TZID"), y)
        else:
            zone = self.floating(y)
        return datetime(y, mo, d, hh, mi, ss, tzinfo=zone)


def _person(prop: ical.Property) -> Person:
    value = prop.value.strip()
    name = prop.param("CN")
    if value.lower().startswith("mailto:"):
        email = value[7:].strip()
    elif m := re.match(r"\s*(.*?)\s*<([^>]+@[^>]+)>", value):  # vCalendar 1.0: Name <mail>
        name, email = name or m.group(1).strip('"'), m.group(2)
    else:
        email = value if "@" in value else ""
    note = ""
    if prop.param("CUTYPE").upper() in ("ROOM", "RESOURCE"):
        note = "room/resource"
    elif prop.param("ROLE").upper() == "OPT-PARTICIPANT":
        note = "optional"
    elif prop.param("ROLE").upper() == "NON-PARTICIPANT":
        note = "for information"
    return Person(name=name, email=email, note=note)


def _int(text: str) -> int:
    try:
        return int(text.strip())
    except (ValueError, AttributeError):
        return 0


def _fix_until(rule: str, ev: Event) -> str:
    """Google requires UNTIL in UTC for timed series and as a DATE for all-day ones."""
    m = re.search(r"UNTIL=([0-9TZ]+)", rule)
    if not m:
        return rule
    val = m.group(1)
    mm = _DT_RE.match(val)
    if not mm:
        return rule
    y, mo, d = int(mm.group(1)), int(mm.group(2)), int(mm.group(3))
    if ev.all_day:
        new = val[:8]
    elif mm.group(4) is None:
        local_end = datetime.combine(date(y, mo, d), time(23, 59, 59), tzinfo=ev.start.tzinfo)
        new = local_end.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    elif not mm.group(7):
        local = datetime(y, mo, d, int(mm.group(4)), int(mm.group(5)), int(mm.group(6) or 0), tzinfo=ev.start.tzinfo)
        new = local.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    else:
        new = val
    return rule[: m.start(1)] + new + rule[m.end(1):]


def _date_list(name: str, values: list, ev: Event) -> str:
    if ev.all_day:
        days = [(v.date() if isinstance(v, datetime) else v).strftime("%Y%m%d") for v in values]
        return f"{name};VALUE=DATE:" + ",".join(days)
    zone = ev.start.tzinfo
    items = []
    for v in values:
        if not isinstance(v, datetime):
            v = datetime.combine(v, ev.start.time(), tzinfo=zone)
        items.append(v.astimezone(zone).strftime("%Y%m%dT%H%M%S"))
    if zone.key == "UTC":
        return f"{name}:" + ",".join(i + "Z" for i in items)
    return f"{name};TZID={zone.key}:" + ",".join(items)


def _recurrence(comp: ical.Component, ev: Event, ctx: _Context) -> list[str]:
    out = []
    for p in comp.get_all("RRULE"):
        rule = p.value.strip().upper()
        if ctx.vcal1 and not rule.startswith("FREQ="):
            rule = vcal1_rrule(rule)
        out.append("RRULE:" + _fix_until(rule, ev))
    for name in ("EXDATE", "RDATE"):
        for p in comp.get_all(name):
            if p.param("VALUE").upper() == "PERIOD":
                ev.warnings.append("RDATE periods are not supported and were ignored.")
                continue
            values = [ctx.dt(p, v) for v in re.split(r"[,;]", p.value) if v.strip()]
            if values:
                out.append(_date_list(name, values, ev))
    return out


def _reminders(comp: ical.Component, ev: Event, ctx: _Context) -> list[int]:
    minutes = []

    def absolute(prop, value):
        try:
            t = ctx.dt(prop, value)
        except ParseError:
            return
        if isinstance(t, datetime) and isinstance(ev.start, datetime):
            minutes.append(int((ev.start - t).total_seconds() // 60))

    for alarm in comp.sub("VALARM"):
        trig = alarm.get("TRIGGER")
        if trig is None:
            continue
        value = trig.value.strip()
        if trig.param("VALUE").upper() == "DATE-TIME" or _DT_RE.match(value):
            absolute(trig, value)
        elif trig.param("RELATED").upper() != "END":
            try:
                minutes.append(int(-parse_duration(value).total_seconds() // 60))
            except ParseError:
                pass
    for name in ("AALARM", "DALARM"):  # vCalendar 1.0
        for p in comp.get_all(name):
            first = p.value.split(";")[0].strip()
            if first:
                absolute(p, first)
    return sorted({m for m in minutes if 0 <= m <= 40320})[:5]


def _event(comp: ical.Component, ctx: _Context) -> Event:
    summary = comp.value("SUMMARY").strip()
    sp = comp.get("DTSTART")
    if sp is None:
        raise ParseError(f"Event {summary!r} has no start time (DTSTART).")
    start = ctx.dt(sp)
    end = None
    if (ep := comp.get("DTEND")) is not None:
        end = ctx.dt(ep)
    elif comp.raw("DURATION"):
        end = start + parse_duration(comp.raw("DURATION"))

    if (isinstance(start, datetime) and start.time() == time(0)
            and comp.raw("X-MICROSOFT-CDO-ALLDAYEVENT").upper() == "TRUE"):
        start = start.date()
        if isinstance(end, datetime):
            end = end.date() if end.time() == time(0) else end.date() + timedelta(days=1)
    if not isinstance(start, datetime):
        if isinstance(end, datetime):
            end = end.date()
        if end is None or end <= start:
            end = start + timedelta(days=1)
    else:
        if end is not None and not isinstance(end, datetime):
            end = datetime.combine(end, time(0), tzinfo=start.tzinfo)
        if end is None or end < start:
            end = start

    uid = comp.value("UID").strip()
    warnings = []
    if not uid:
        uid = "ics-open-" + hashlib.sha1(f"{summary}|{start.isoformat()}".encode()).hexdigest()[:24]
        warnings.append("The event has no UID; a stable one was generated from title and start time.")

    ev = Event(uid=uid, start=start, end=end, summary=summary,
               description=comp.value("DESCRIPTION").strip(),
               location=comp.value("LOCATION").strip(), warnings=warnings)
    if (rp := comp.get("RECURRENCE-ID")) is not None:
        rid = ctx.dt(rp)
        ev.recurrence_id = rid.date() if ev.all_day and isinstance(rid, datetime) else rid
        if rp.param("RANGE").upper() == "THISANDFUTURE":
            ev.warnings.append("This change is meant for this and all future occurrences; "
                               "only the single occurrence will be updated.")
    ev.sequence = _int(comp.raw("SEQUENCE") or comp.raw("X-MICROSOFT-CDO-APPT-SEQUENCE"))
    ev.dtstamp = (comp.raw("DTSTAMP") or comp.raw("LAST-MODIFIED")).upper()
    ev.status = (comp.raw("STATUS") or "CONFIRMED").upper()
    ev.transparent = (comp.raw("TRANSP").upper() == "TRANSPARENT"
                      or comp.raw("X-MICROSOFT-CDO-INTENDEDSTATUS").upper() == "FREE")
    ev.private = comp.raw("CLASS").upper() in ("PRIVATE", "CONFIDENTIAL")
    if (org := comp.get("ORGANIZER")) is not None:
        ev.organizer = _person(org)
    ev.attendees = [_person(p) for p in comp.get_all("ATTENDEE")]
    ev.join_url = (comp.raw("X-MICROSOFT-SKYPETEAMSMEETINGURL") or comp.raw("X-GOOGLE-CONFERENCE")
                   or comp.raw("URL"))
    ev.reminders = _reminders(comp, ev, ctx)
    if ev.recurrence_id is None:
        ev.rrule = _recurrence(comp, ev, ctx)
    return ev


def parse_text(text: str, local_name: str | None = None) -> Parsed:
    local_name = local_name or tzmod.local_zone_name()
    roots = ical.parse(text)
    cals = [c for c in roots if c.name == "VCALENDAR"]
    if not cals:
        loose = [c for c in roots if c.name == "VEVENT"]
        if not loose:
            raise ParseError("No calendar data (BEGIN:VCALENDAR) found.")
        cals = [ical.Component("VCALENDAR", children=loose)]
    method = ""
    warnings: list[str] = []
    groups: dict[str, Group] = {}
    for cal in cals:
        method = method or cal.raw("METHOD").upper()
        ctx = _Context(cal, local_name)
        unsupported = {c.name for c in cal.children} - {"VEVENT", "VTIMEZONE"}
        if unsupported:
            warnings.append("Ignored unsupported items: " + ", ".join(sorted(unsupported)))
        for comp in cal.sub("VEVENT"):
            ev = _event(comp, ctx)
            group = groups.setdefault(ev.uid, Group(ev.uid))
            if ev.recurrence_id is None:
                if group.master is not None:
                    warnings.append(f"Event {ev.title!r} appears twice in the file; the last copy is used.")
                group.master = ev
            else:
                group.overrides.append(ev)
        warnings.extend(ctx.warnings)
    if not groups:
        raise ParseError("The file contains no events.")
    return Parsed(method, list(groups.values()), list(dict.fromkeys(warnings)))


def load_file(path, local_name: str | None = None) -> Parsed:
    return parse_text(ical.decode_bytes(Path(path).read_bytes()), local_name)


def orphan_uid(uid: str, recurrence_id) -> str:
    """UID for one occurrence imported on its own because its series is not in the calendar."""
    if isinstance(recurrence_id, datetime):
        stamp = recurrence_id.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    else:
        stamp = recurrence_id.strftime("%Y%m%d")
    return f"{uid}-R{stamp}"


# --------------------------------------------------------------------------- Google bodies


def _gtime(value) -> dict:
    if isinstance(value, datetime):
        return {"dateTime": value.isoformat(), "timeZone": value.tzinfo.key}
    return {"date": value.isoformat()}


def description_text(ev: Event) -> str:
    original = ev.description.strip()
    meta = []
    if ev.join_url and ev.join_url not in original:
        meta.append(f"Join: {ev.join_url}")
    if ev.organizer:
        meta.append(f"Organizer: {ev.organizer.label()}")
    people = [f"  - {a.label()}" for a in ev.attendees]

    def build(n_people: int, desc: str) -> str:
        lines = list(meta)
        if ev.attendees:
            lines.append(f"Attendees ({len(ev.attendees)}):")
            lines.extend(people[:n_people])
            if n_people < len(people):
                lines.append(f"  ... and {len(people) - n_people} more")
        parts = [desc] if desc else []
        if lines:
            parts.append(DETAILS_HEADER + "\n" + "\n".join(lines))
        return "\n\n".join(parts)

    n = len(people)
    text = build(n, original)
    while len(text) > DESCRIPTION_LIMIT and n > 0:
        n = max(0, n - 10)
        text = build(n, original)
    if len(text) > DESCRIPTION_LIMIT:
        overflow = len(text) - DESCRIPTION_LIMIT + 20
        text = build(n, original[: max(0, len(original) - overflow)] + " [...]")
    return text


def _marker(ev: Event) -> dict:
    return {MARK: "1", MARK_SEQ: str(ev.sequence), MARK_STAMP: ev.dtstamp}


def _core(ev: Event) -> dict:
    return {
        "summary": ev.summary,
        "description": description_text(ev),
        "location": ev.location,
        "start": _gtime(ev.start),
        "end": _gtime(ev.end),
        "status": "tentative" if ev.status == "TENTATIVE" else "confirmed",
        "transparency": "transparent" if ev.transparent else "opaque",
        "visibility": "private" if ev.private else "default",
    }


def body_for_import(ev: Event, uid: str | None = None) -> dict:
    body = _core(ev)
    body["iCalUID"] = uid or ev.uid
    body["sequence"] = ev.sequence
    if ev.rrule:
        body["recurrence"] = list(ev.rrule)
    if ev.reminders:
        body["reminders"] = {"useDefault": False,
                             "overrides": [{"method": "popup", "minutes": m} for m in ev.reminders]}
    else:
        body["reminders"] = {"useDefault": True}
    body["extendedProperties"] = {"private": _marker(ev)}
    return body


def _merged_marker(ev: Event, existing: dict) -> dict:
    private = dict(((existing.get("extendedProperties") or {}).get("private")) or {})
    private.update(_marker(ev))
    return {"private": private}


def body_for_patch(ev: Event, existing: dict, recurrence: bool = True) -> dict:
    """Fields to PATCH on an existing master/single event (keeps the user's reminders and colour)."""
    body = _core(ev)
    if recurrence and (ev.rrule or existing.get("recurrence")):
        body["recurrence"] = list(ev.rrule)
    body["extendedProperties"] = _merged_marker(ev, existing)
    return body


def body_for_instance(ev: Event, existing: dict) -> dict:
    body = _core(ev)
    body["extendedProperties"] = _merged_marker(ev, existing)
    return body


# --------------------------------------------------------------------------- comparison


def g_time(obj: dict | None):
    """Google start/end object -> date or aware datetime (in the event's own zone when known)."""
    if not obj:
        return None
    if "date" in obj:
        return date.fromisoformat(obj["date"])
    value = datetime.fromisoformat(obj["dateTime"].replace("Z", "+00:00"))
    zone = tzmod.get_zone(obj.get("timeZone") or "")
    return value.astimezone(zone) if zone else value


def _same_time(a, b) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, datetime) != isinstance(b, datetime):
        return False
    return a == b


def _norm_text(value) -> str:
    return (value or "").replace("\r\n", "\n").strip()


def _norm_rec(lines) -> list[str]:
    out = []
    for line in lines or []:
        line = line.strip().upper()
        if line.startswith("RRULE:"):
            line = "RRULE:" + ";".join(sorted(line[6:].split(";")))
        out.append(line)
    return sorted(out)


def diff(existing: dict, body: dict, display_tz, recurrence: bool = True) -> list[tuple[str, str, str]]:
    changes = []
    for key, label in (("summary", "Title"), ("location", "Location")):
        old, new = _norm_text(existing.get(key)), _norm_text(body.get(key))
        if old != new:
            changes.append((label, old or "(none)", new or "(none)"))
    es, ee = g_time(existing.get("start")), g_time(existing.get("end"))
    ns, ne = g_time(body.get("start")), g_time(body.get("end"))
    if not (_same_time(es, ns) and _same_time(ee, ne)):
        changes.append(("Time", fmt_range(es, ee, display_tz), fmt_range(ns, ne, display_tz)))
    if recurrence:
        old_r, new_r = _norm_rec(existing.get("recurrence")), _norm_rec(body.get("recurrence"))
        if old_r != new_r:
            changes.append(("Repeats", "; ".join(old_r) or "(none)", "; ".join(new_r) or "(none)"))
    if _norm_text(existing.get("description")) != _norm_text(body.get("description")):
        changes.append(("Description / attendees", "", "changed"))
    if existing.get("status") == "cancelled":
        changes.append(("Status", "deleted", "restored"))
    return changes


def is_foreign(existing: dict) -> bool:
    """True for a Google-managed invitation copy (someone else organizes it; not created by ics-open)."""
    private = ((existing.get("extendedProperties") or {}).get("private")) or {}
    organizer = existing.get("organizer") or {}
    return MARK not in private and bool(organizer) and not organizer.get("self")


def classify(existing: dict, ev: Event, body: dict, display_tz, recurrence: bool = True):
    """-> (kind, changes); kind is foreign | restore | duplicate | older | update."""
    if existing.get("status") != "cancelled" and is_foreign(existing):
        return "foreign", []
    changes = diff(existing, body, display_tz, recurrence)
    if existing.get("status") == "cancelled":
        return "restore", changes
    if not changes:
        return "duplicate", []
    private = ((existing.get("extendedProperties") or {}).get("private")) or {}
    if MARK_SEQ in private:
        old_seq = _int(private.get(MARK_SEQ, "0"))
        old_stamp = private.get(MARK_STAMP, "")
        if ev.sequence < old_seq or (ev.sequence == old_seq and ev.dtstamp and old_stamp
                                     and ev.dtstamp < old_stamp):
            return "older", changes
    elif ev.sequence < _int(str(existing.get("sequence", 0))):
        # Not created by ics-open (e.g. Thunderbird/CalDAV import): Google's own sequence holds
        # the invitation's SEQUENCE (also raised by manual time edits; erring on "older" is safe).
        return "older", changes
    return "update", changes


# --------------------------------------------------------------------------- display


def fmt_point(value, display_tz) -> str:
    if value is None:
        return "?"
    if isinstance(value, datetime):
        return value.astimezone(display_tz).strftime("%a %Y-%m-%d %H:%M %Z")
    return value.strftime("%a %Y-%m-%d")


def fmt_range(start, end, display_tz) -> str:
    if start is None:
        return "?"
    if not isinstance(start, datetime):
        last = end - timedelta(days=1) if (end and not isinstance(end, datetime) and end > start) else start
        span = f"{start:%a %Y-%m-%d}" + ("" if last == start else f" – {last:%a %Y-%m-%d}")
        return span + " (all day)"
    end = end or start
    ls, le = start.astimezone(display_tz), end.astimezone(display_tz)
    if ls.date() == le.date():
        text = f"{ls:%a %Y-%m-%d %H:%M}–{le:%H:%M} {ls:%Z}"
    else:
        text = f"{ls:%a %Y-%m-%d %H:%M} – {le:%a %Y-%m-%d %H:%M} {le:%Z}"
    src = getattr(start.tzinfo, "key", None)
    if src and src != getattr(display_tz, "key", None) and start.utcoffset() != ls.utcoffset():
        fmt = "%H:%M" if start.date() == ls.date() else "%a %H:%M"
        text += f"   (organizer: {start:{fmt}}–{end:%H:%M} {src})"
    return text


def format_changes(changes) -> str:
    lines = []
    for label, old, new in changes:
        lines.append(f"  {label}: {new}" if not old else f"  {label}: {old}\n      → {new}")
    return "\n".join(lines)


def describe_event(ev: Event, display_tz) -> str:
    lines = [ev.title, f"When: {fmt_range(ev.start, ev.end, display_tz)}"]
    if ev.recurrence_id is not None:
        lines.append(f"Changed occurrence of a series, originally {fmt_point(ev.recurrence_id, display_tz)}")
    rules = [r[6:] for r in ev.rrule if r.startswith("RRULE:")]
    if rules:
        lines.append("Repeats: " + "; ".join(rules))
    if ev.location:
        lines.append(f"Location: {ev.location}")
    if ev.organizer:
        lines.append(f"Organizer: {ev.organizer.label()}")
    if ev.attendees:
        names = ", ".join(a.name or a.email for a in ev.attendees[:4])
        more = f", … (+{len(ev.attendees) - 4})" if len(ev.attendees) > 4 else ""
        lines.append(f"Attendees ({len(ev.attendees)}): {names}{more}")
    if ev.cancelled:
        lines.append("Status: CANCELLED")
    lines.extend(f"Note: {w}" for w in ev.warnings)
    return "\n".join(lines)


def describe_google(existing: dict, display_tz) -> str:
    lines = [existing.get("summary") or "(no title)",
             f"When: {fmt_range(g_time(existing.get('start')), g_time(existing.get('end')), display_tz)}"]
    rules = [r[6:] for r in existing.get("recurrence") or [] if r.upper().startswith("RRULE:")]
    if rules:
        lines.append("Repeats: " + "; ".join(rules))
    if existing.get("location"):
        lines.append(f"Location: {existing['location']}")
    return "\n".join(lines)
