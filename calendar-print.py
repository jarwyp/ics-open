#!/usr/bin/env python3
"""
Print VCS (iCalendar) file contents in readable form. Uses only standard library.
"""

import argparse
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # Python < 3.9

# Common Windows TZID -> IANA (for conversion when VTIMEZONE has no offset)
WINDOWS_TZ_TO_IANA = {
    "china standard time": "Asia/Shanghai",
    "central european standard time": "Europe/Warsaw",
    "central european summer time": "Europe/Warsaw",
    "eastern standard time": "America/New_York",
    "pacific standard time": "America/Los_Angeles",
    "utc": "UTC",
    "gmt standard time": "Europe/London",
}

# CET/CEST fallback when local timezone cannot be determined
CET_FALLBACK = "Europe/Warsaw"


def unfold_lines(lines):
    """Unfold iCalendar lines (lines starting with space/tab continue previous)."""
    result = []
    for line in lines:
        line = line.rstrip("\r\n")
        if line.startswith((" ", "\t")) and result:
            result[-1] += line[1:]
        else:
            result.append(line)
    return result


def parse_ical_content(lines):
    """Parse unfolded iCal lines into a list of components (each is a dict of key->[values])."""
    components = []
    stack = []
    current = None
    current_key = None

    for raw in lines:
        # Split key;params:value (params and value may contain colons)
        colon = raw.find(":")
        if colon == -1:
            continue
        key_part = raw[:colon]
        value = raw[colon + 1 :]

        # Key may have params: KEY;PARAM1=V1;PARAM2=V2
        semicolon = key_part.find(";")
        if semicolon != -1:
            key = key_part[:semicolon].strip()
            # params = key_part[semicolon+1:]
        else:
            key = key_part.strip()

        key_upper = key.upper()

        if key_upper == "BEGIN":
            if current is not None:
                stack.append(current)
            current = {"_type": value.upper(), "_raw": []}
            continue
        if key_upper == "END":
            if stack:
                parent = stack.pop()
                if "_children" not in parent:
                    parent["_children"] = []
                parent["_children"].append(current)
                current = parent
            else:
                components.append(current)
                current = None
            continue

        if current is not None:
            # Store full key (with params) for parsing TZID etc.
            current["_raw"].append((key_part.strip(), value))
            # Normalize common keys for easy lookup (key without params)
            key_norm = key_upper.split(";")[0]
            if key_norm not in current:
                current[key_norm] = []
            current[key_norm].append(value)

    return components


def get_first(component, key, default=""):
    """Get first value for key in component (keys are uppercase)."""
    key_upper = key.upper().split(";")[0]
    vals = component.get(key_upper, [])
    return vals[0] if vals else default


def parse_offset_string(offset_str):
    """Parse iCal TZOFFSETTO/TZOFFSETFROM e.g. +0800, -0500 -> timedelta."""
    offset_str = (offset_str or "").strip()
    if len(offset_str) < 5 or offset_str[0] not in "+-":
        return None
    sign = 1 if offset_str[0] == "+" else -1
    try:
        hours = int(offset_str[1:3])
        minutes = int(offset_str[3:5])
        return sign * timedelta(hours=hours, minutes=minutes)
    except (ValueError, IndexError):
        return None


def build_tz_map_from_vtimezones(components):
    """
    Build TZID -> (display_name, tzinfo) from VTIMEZONE components.
    Uses TZOFFSETTO from STANDARD/DAYLIGHT so any TZID in the file is respected.
    """
    tz_map = {}
    for root in components:
        if root.get("_type") != "VCALENDAR":
            continue
        for child in root.get("_children", []):
            if child.get("_type") != "VTIMEZONE":
                continue
            tzid = get_first(child, "TZID", "").strip()
            if not tzid:
                continue
            # Get offset from STANDARD or DAYLIGHT (first one found)
            offset_td = None
            for sub in child.get("_children", []):
                if sub.get("_type") in ("STANDARD", "DAYLIGHT"):
                    off = get_first(sub, "TZOFFSETTO", "") or get_first(sub, "TZOFFSETFROM", "")
                    offset_td = parse_offset_string(off)
                    if offset_td is not None:
                        break
            if offset_td is not None:
                tz_map[tzid] = (tzid, timezone(offset_td))
            else:
                # No offset in file: try Windows -> IANA
                tzid_lower = tzid.lower()
                iana = WINDOWS_TZ_TO_IANA.get(tzid_lower)
                if iana and ZoneInfo:
                    try:
                        tz_map[tzid] = (tzid, ZoneInfo(iana))
                    except Exception:
                        pass
    return tz_map


def get_display_timezone():
    """Return tzinfo for 'local' display: actual local or CET/CEST."""
    try:
        local = datetime.now().astimezone().tzinfo
        if local is not None:
            return local
    except Exception:
        pass
    if ZoneInfo:
        try:
            return ZoneInfo(CET_FALLBACK)
        except Exception:
            pass
    return timezone(timedelta(hours=1))  # CET as fixed offset fallback


def get_display_tz_name(tzinfo, dt=None):
    """Human-readable name for tzinfo (e.g. CET, UTC+8). Pass dt for DST-aware names."""
    if tzinfo is None:
        return ""
    if dt is None:
        try:
            dt = datetime.now(tzinfo)
        except Exception:
            pass
    try:
        name = tzinfo.tzname(dt)
        if name:
            return name
    except Exception:
        try:
            name = tzinfo.tzname(None)
            if name:
                return name
        except Exception:
            pass
    if getattr(tzinfo, "utcoffset", None):
        td = tzinfo.utcoffset(dt) if dt is not None else tzinfo.utcoffset(None)
        if td is not None:
            h = int(td.total_seconds()) // 3600
            m = abs(int(td.total_seconds()) % 3600 // 60)
            if m:
                return f"UTC{h:+d}:{m:02d}"
            return f"UTC{h:+d}"
    return ""


def parse_ical_datetime_to_aware(dt_str, tzid=None, tz_map=None):
    """
    Parse iCal datetime to timezone-aware datetime.
    Uses tz_map (from VTIMEZONE) first, then WINDOWS_TZ_TO_IANA, then ZoneInfo.
    Returns (datetime or None, original_tz_label).
    """
    dt_str = (dt_str or "").strip()
    is_utc = dt_str.endswith("Z")
    if is_utc:
        dt_str = dt_str[:-1]

    if len(dt_str) >= 15 and "T" in dt_str:
        date_part, time_part = dt_str.split("T", 1)
        time_part = time_part.replace("Z", "")[:6]
        try:
            year = int(date_part[:4])
            month = int(date_part[4:6])
            day = int(date_part[6:8])
            hour = int(time_part[:2])
            minute = int(time_part[2:4])
            sec = int(time_part[4:6]) if len(time_part) >= 6 else 0
        except (ValueError, IndexError):
            return None, ""
        if is_utc:
            dt = datetime(year, month, day, hour, minute, sec, tzinfo=timezone.utc)
            return dt, "UTC"
        dt = datetime(year, month, day, hour, minute, sec)
        original_label = ""
        if tzid and tz_map and tz_map.get(tzid):
            _name, tzinfo = tz_map[tzid]
            dt = dt.replace(tzinfo=tzinfo)
            original_label = _name
        elif tzid and ZoneInfo:
            tzid_lower = tzid.strip().lower()
            iana = WINDOWS_TZ_TO_IANA.get(tzid_lower)
            if iana:
                try:
                    dt = dt.replace(tzinfo=ZoneInfo(iana))
                    original_label = tzid
                except Exception:
                    pass
            if not dt.tzinfo:
                try:
                    dt = dt.replace(tzinfo=ZoneInfo(tzid.replace(" ", "_")))
                    original_label = tzid
                except Exception:
                    pass
        if dt.tzinfo and not original_label:
            original_label = get_display_tz_name(dt.tzinfo) or tzid or ""
        return dt, original_label
    if len(dt_str) >= 8:
        try:
            year = int(dt_str[:4])
            month = int(dt_str[4:6])
            day = int(dt_str[6:8])
            dt = datetime(year, month, day)
            return dt, ""
        except (ValueError, IndexError):
            pass
    return None, ""


def unescape_ical_value(s):
    """Unescape \\n -> newline, \\, -> comma, \\; -> semicolon."""
    if not s:
        return s
    return s.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";")


def format_description(desc, max_lines=10, max_line_len=80):
    """Truncate and wrap description for display."""
    desc = unescape_ical_value(desc)
    lines = desc.split("\n")
    out = []
    for i, line in enumerate(lines):
        if i >= max_lines:
            out.append("...")
            break
        while len(line) > max_line_len:
            out.append(line[:max_line_len])
            line = line[max_line_len:]
        if line:
            out.append(line)
    return "\n".join(out)


def extract_tzid_from_dtstart(component):
    """Get TZID from DTSTART line if present."""
    for key, value in component.get("_raw", []):
        if key.upper().startswith("DTSTART") and "TZID=" in key.upper():
            # TZID=... up to next : (start of value)
            m = re.search(r"TZID=([^:]+)", key, re.IGNORECASE)
            if m:
                return m.group(1).strip()
    return None


def print_events(components, output_tz=None):
    """Find VEVENTs in parsed tree and print them. Shows original TZ and local (or CET/CEST) time."""
    def walk(c, out):
        if c.get("_type") == "VEVENT":
            out.append(c)
        for child in c.get("_children", []):
            walk(child, out)

    events = []
    for root in components:
        if root.get("_type") == "VCALENDAR":
            walk(root, events)
        elif root.get("_type") == "VEVENT":
            events.append(root)

    if not events:
        print("No events found.")
        return

    tz_map = build_tz_map_from_vtimezones(components)
    if output_tz and ZoneInfo:
        try:
            display_tz = ZoneInfo(output_tz)
        except Exception:
            display_tz = get_display_timezone()
    else:
        display_tz = get_display_timezone()

    for i, ev in enumerate(events):
        summary = unescape_ical_value(get_first(ev, "SUMMARY", "(No title)"))
        dtstart_val = get_first(ev, "DTSTART", "")
        dtend_val = get_first(ev, "DTEND", "")
        tzid = extract_tzid_from_dtstart(ev)
        loc = unescape_ical_value(get_first(ev, "LOCATION", ""))
        desc = get_first(ev, "DESCRIPTION", "")
        organizer = get_first(ev, "ORGANIZER", "")
        uid = get_first(ev, "UID", "")

        # Parse ORGANIZER (mailto:... or CN=...:mailto:...)
        org_display = organizer
        if "mailto:" in organizer:
            org_display = organizer.split("mailto:")[-1].strip()
        if "CN=" in organizer:
            m = re.search(r"CN=([^:]+)", organizer, re.IGNORECASE)
            if m:
                org_display = m.group(1).strip()

        start_dt, start_orig_label = parse_ical_datetime_to_aware(dtstart_val, tzid=tzid, tz_map=tz_map)
        end_dt, end_orig_label = parse_ical_datetime_to_aware(dtend_val, tzid=tzid, tz_map=tz_map)

        # Date-only events (no time)
        date_only = start_dt is not None and start_dt.tzinfo is None and "T" not in (dtstart_val or "")

        def fmt_ts(dt):
            if dt is None:
                return "(invalid)"
            if date_only:
                return dt.strftime("%Y-%m-%d")
            return dt.strftime("%Y-%m-%d %H:%M:%S")

        print()
        print("=" * 60)
        print(f"  {summary}")
        print("=" * 60)

        if date_only:
            print(f"  Date time")
            print(f"    start: {fmt_ts(start_dt)}")
            print(f"    end  : {fmt_ts(end_dt)}")
        else:
            orig_tz_label = start_orig_label or "UTC"
            print(f"  Date time ({orig_tz_label})")
            print(f"    start: {fmt_ts(start_dt)}")
            print(f"    end  : {fmt_ts(end_dt)}")
            if start_dt and start_dt.tzinfo:
                local_start = start_dt.astimezone(display_tz)
                local_end = end_dt.astimezone(display_tz) if end_dt and end_dt.tzinfo else None
                local_tz_name = get_display_tz_name(display_tz, local_start) or "local"
                print(f"  Date time ({local_tz_name})")
                print(f"    start: {fmt_ts(local_start)}")
                print(f"    end  : {fmt_ts(local_end)}")
        if loc:
            print(f"  Location: {loc}")
        if org_display:
            print(f"  Organizer: {org_display}")

        attendees = ev.get("ATTENDEE", [])
        if attendees:
            print("  Attendees:")
            for a in attendees:
                a = unescape_ical_value(a)
                disp = a
                if "mailto:" in a:
                    disp = a.split("mailto:")[-1].strip()
                if "CN=" in a:
                    m = re.search(r"CN=([^:]+)", a, re.IGNORECASE)
                    if m:
                        disp = m.group(1).strip()
                print(f"    - {disp}")

        if desc:
            print("  Description:")
            for line in format_description(desc).split("\n"):
                print(f"    {line}")
        print()


def main():
    parser = argparse.ArgumentParser(
        description="Print VCS (iCalendar) file contents in readable form. Uses only standard library."
    )
    parser.add_argument(
        "vcs_file",
        type=Path,
        nargs="?",
        default=None,
        help="Path to .vcs / .ics calendar file",
    )
    parser.add_argument(
        "-t", "--timezone",
        dest="timezone",
        metavar="TZ",
        default=None,
        help="Display times in timezone TZ (e.g. Europe/Warsaw, UTC, America/New_York)",
    )
    args = parser.parse_args()

    if args.vcs_file is None:
        parser.print_help()
        print("\nExample: calendar-print.py -t Europe/Warsaw calendar.vcs", file=sys.stderr)
        sys.exit(1)

    path = args.vcs_file
    if not path.exists():
        print(f"Error: file not found: {path}", file=sys.stderr)
        sys.exit(1)

    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        print(f"Error reading file: {e}", file=sys.stderr)
        sys.exit(1)

    lines = unfold_lines(text.splitlines())
    components = parse_ical_content(lines)
    print_events(components, output_tz=args.timezone)


if __name__ == "__main__":
    main()
