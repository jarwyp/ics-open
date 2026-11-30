"""Time zone resolution: Windows/Outlook names, VTIMEZONE offsets -> IANA zones."""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

# Windows time zone id (lower case) -> IANA, after CLDR windowsZones.xml (territory 001).
WINDOWS_TO_IANA = {
    "dateline standard time": "Etc/GMT+12",
    "utc-11": "Etc/GMT+11",
    "aleutian standard time": "America/Adak",
    "hawaiian standard time": "Pacific/Honolulu",
    "marquesas standard time": "Pacific/Marquesas",
    "alaskan standard time": "America/Anchorage",
    "utc-09": "Etc/GMT+9",
    "pacific standard time (mexico)": "America/Tijuana",
    "utc-08": "Etc/GMT+8",
    "pacific standard time": "America/Los_Angeles",
    "us mountain standard time": "America/Phoenix",
    "mountain standard time (mexico)": "America/Mazatlan",
    "mountain standard time": "America/Denver",
    "yukon standard time": "America/Whitehorse",
    "central america standard time": "America/Guatemala",
    "central standard time": "America/Chicago",
    "easter island standard time": "Pacific/Easter",
    "central standard time (mexico)": "America/Mexico_City",
    "canada central standard time": "America/Regina",
    "sa pacific standard time": "America/Bogota",
    "eastern standard time (mexico)": "America/Cancun",
    "eastern standard time": "America/New_York",
    "haiti standard time": "America/Port-au-Prince",
    "cuba standard time": "America/Havana",
    "us eastern standard time": "America/Indiana/Indianapolis",
    "turks and caicos standard time": "America/Grand_Turk",
    "paraguay standard time": "America/Asuncion",
    "atlantic standard time": "America/Halifax",
    "venezuela standard time": "America/Caracas",
    "central brazilian standard time": "America/Cuiaba",
    "sa western standard time": "America/La_Paz",
    "pacific sa standard time": "America/Santiago",
    "newfoundland standard time": "America/St_Johns",
    "tocantins standard time": "America/Araguaina",
    "e. south america standard time": "America/Sao_Paulo",
    "sa eastern standard time": "America/Cayenne",
    "argentina standard time": "America/Argentina/Buenos_Aires",
    "greenland standard time": "America/Nuuk",
    "montevideo standard time": "America/Montevideo",
    "magallanes standard time": "America/Punta_Arenas",
    "saint pierre standard time": "America/Miquelon",
    "bahia standard time": "America/Bahia",
    "utc-02": "Etc/GMT+2",
    "mid-atlantic standard time": "Etc/GMT+2",
    "azores standard time": "Atlantic/Azores",
    "cape verde standard time": "Atlantic/Cape_Verde",
    "utc": "UTC",
    "coordinated universal time": "UTC",
    "gmt standard time": "Europe/London",
    "greenwich standard time": "Atlantic/Reykjavik",
    "sao tome standard time": "Africa/Sao_Tome",
    "morocco standard time": "Africa/Casablanca",
    "w. europe standard time": "Europe/Berlin",
    "central europe standard time": "Europe/Budapest",
    "romance standard time": "Europe/Paris",
    "central european standard time": "Europe/Warsaw",
    "central european summer time": "Europe/Warsaw",
    "w. central africa standard time": "Africa/Lagos",
    "jordan standard time": "Asia/Amman",
    "gtb standard time": "Europe/Bucharest",
    "middle east standard time": "Asia/Beirut",
    "egypt standard time": "Africa/Cairo",
    "e. europe standard time": "Europe/Chisinau",
    "syria standard time": "Asia/Damascus",
    "west bank standard time": "Asia/Hebron",
    "south africa standard time": "Africa/Johannesburg",
    "fle standard time": "Europe/Kyiv",
    "israel standard time": "Asia/Jerusalem",
    "south sudan standard time": "Africa/Juba",
    "kaliningrad standard time": "Europe/Kaliningrad",
    "sudan standard time": "Africa/Khartoum",
    "libya standard time": "Africa/Tripoli",
    "namibia standard time": "Africa/Windhoek",
    "arabic standard time": "Asia/Baghdad",
    "turkey standard time": "Europe/Istanbul",
    "arab standard time": "Asia/Riyadh",
    "belarus standard time": "Europe/Minsk",
    "russian standard time": "Europe/Moscow",
    "e. africa standard time": "Africa/Nairobi",
    "volgograd standard time": "Europe/Volgograd",
    "iran standard time": "Asia/Tehran",
    "arabian standard time": "Asia/Dubai",
    "astrakhan standard time": "Europe/Astrakhan",
    "azerbaijan standard time": "Asia/Baku",
    "russia time zone 3": "Europe/Samara",
    "mauritius standard time": "Indian/Mauritius",
    "saratov standard time": "Europe/Saratov",
    "georgian standard time": "Asia/Tbilisi",
    "caucasus standard time": "Asia/Yerevan",
    "afghanistan standard time": "Asia/Kabul",
    "west asia standard time": "Asia/Tashkent",
    "qyzylorda standard time": "Asia/Qyzylorda",
    "ekaterinburg standard time": "Asia/Yekaterinburg",
    "pakistan standard time": "Asia/Karachi",
    "india standard time": "Asia/Kolkata",
    "sri lanka standard time": "Asia/Colombo",
    "nepal standard time": "Asia/Kathmandu",
    "central asia standard time": "Asia/Almaty",
    "bangladesh standard time": "Asia/Dhaka",
    "omsk standard time": "Asia/Omsk",
    "myanmar standard time": "Asia/Yangon",
    "se asia standard time": "Asia/Bangkok",
    "altai standard time": "Asia/Barnaul",
    "w. mongolia standard time": "Asia/Hovd",
    "north asia standard time": "Asia/Krasnoyarsk",
    "n. central asia standard time": "Asia/Novosibirsk",
    "tomsk standard time": "Asia/Tomsk",
    "china standard time": "Asia/Shanghai",
    "north asia east standard time": "Asia/Irkutsk",
    "singapore standard time": "Asia/Singapore",
    "w. australia standard time": "Australia/Perth",
    "taipei standard time": "Asia/Taipei",
    "ulaanbaatar standard time": "Asia/Ulaanbaatar",
    "aus central w. standard time": "Australia/Eucla",
    "transbaikal standard time": "Asia/Chita",
    "tokyo standard time": "Asia/Tokyo",
    "north korea standard time": "Asia/Pyongyang",
    "korea standard time": "Asia/Seoul",
    "yakutsk standard time": "Asia/Yakutsk",
    "cen. australia standard time": "Australia/Adelaide",
    "aus central standard time": "Australia/Darwin",
    "e. australia standard time": "Australia/Brisbane",
    "aus eastern standard time": "Australia/Sydney",
    "west pacific standard time": "Pacific/Port_Moresby",
    "tasmania standard time": "Australia/Hobart",
    "vladivostok standard time": "Asia/Vladivostok",
    "lord howe standard time": "Australia/Lord_Howe",
    "bougainville standard time": "Pacific/Bougainville",
    "russia time zone 10": "Asia/Srednekolymsk",
    "magadan standard time": "Asia/Magadan",
    "norfolk standard time": "Pacific/Norfolk",
    "sakhalin standard time": "Asia/Sakhalin",
    "central pacific standard time": "Pacific/Guadalcanal",
    "russia time zone 11": "Asia/Kamchatka",
    "new zealand standard time": "Pacific/Auckland",
    "utc+12": "Etc/GMT-12",
    "fiji standard time": "Pacific/Fiji",
    "chatham islands standard time": "Pacific/Chatham",
    "utc+13": "Etc/GMT-13",
    "tonga standard time": "Pacific/Tongatapu",
    "samoa standard time": "Pacific/Apia",
    "line islands standard time": "Pacific/Kiritimati",
}

# Outlook sometimes uses display names such as
# "(UTC+01:00) Amsterdam, Berlin, Bern, Rome, Stockholm, Vienna" as TZID.
# First keyword found (in this order) wins.
DISPLAY_KEYWORDS = [
    ("coordinated universal time", "UTC"),
    ("beijing", "Asia/Shanghai"), ("hong kong", "Asia/Hong_Kong"),
    ("kuala lumpur", "Asia/Kuala_Lumpur"), ("singapore", "Asia/Singapore"),
    ("taipei", "Asia/Taipei"), ("osaka", "Asia/Tokyo"), ("tokyo", "Asia/Tokyo"),
    ("seoul", "Asia/Seoul"), ("new delhi", "Asia/Kolkata"), ("kolkata", "Asia/Kolkata"),
    ("abu dhabi", "Asia/Dubai"), ("jerusalem", "Asia/Jerusalem"), ("istanbul", "Europe/Istanbul"),
    ("moscow", "Europe/Moscow"), ("athens", "Europe/Athens"), ("helsinki", "Europe/Helsinki"),
    ("warsaw", "Europe/Warsaw"), ("sarajevo", "Europe/Warsaw"), ("belgrade", "Europe/Budapest"),
    ("prague", "Europe/Prague"), ("brussels", "Europe/Paris"), ("paris", "Europe/Paris"),
    ("amsterdam", "Europe/Berlin"), ("berlin", "Europe/Berlin"), ("london", "Europe/London"),
    ("dublin", "Europe/Dublin"), ("lisbon", "Europe/Lisbon"), ("madrid", "Europe/Madrid"),
    ("kyiv", "Europe/Kyiv"), ("kiev", "Europe/Kyiv"), ("bucharest", "Europe/Bucharest"),
    ("eastern time", "America/New_York"), ("central time", "America/Chicago"),
    ("mountain time", "America/Denver"), ("pacific time", "America/Los_Angeles"),
    ("atlantic time", "America/Halifax"), ("arizona", "America/Phoenix"),
    ("hawaii", "Pacific/Honolulu"), ("alaska", "America/Anchorage"),
    ("brasilia", "America/Sao_Paulo"), ("buenos aires", "America/Argentina/Buenos_Aires"),
    ("canberra", "Australia/Sydney"), ("sydney", "Australia/Sydney"),
    ("melbourne", "Australia/Melbourne"), ("brisbane", "Australia/Brisbane"),
    ("adelaide", "Australia/Adelaide"), ("perth", "Australia/Perth"),
    ("auckland", "Pacific/Auckland"), ("bangkok", "Asia/Bangkok"), ("jakarta", "Asia/Jakarta"),
    ("manila", "Asia/Manila"), ("dhaka", "Asia/Dhaka"), ("karachi", "Asia/Karachi"),
    ("tehran", "Asia/Tehran"), ("kabul", "Asia/Kabul"), ("kathmandu", "Asia/Kathmandu"),
    ("yangon", "Asia/Yangon"), ("riyadh", "Asia/Riyadh"), ("baghdad", "Asia/Baghdad"),
    ("cairo", "Africa/Cairo"), ("harare", "Africa/Johannesburg"),
    ("johannesburg", "Africa/Johannesburg"), ("nairobi", "Africa/Nairobi"),
]

PREFERRED = [
    "Europe/London", "Europe/Berlin", "Europe/Warsaw", "Europe/Helsinki",
    "America/New_York", "America/Chicago", "America/Denver", "America/Los_Angeles",
    "Australia/Sydney", "Pacific/Auckland",
]


class UnknownTimezone(ValueError):
    pass


@lru_cache(maxsize=None)
def get_zone(name: str) -> ZoneInfo | None:
    try:
        return ZoneInfo(name)
    except Exception:
        return None


def local_zone_name() -> str:
    env = os.environ.get("TZ", "").lstrip(":")
    if env and get_zone(env):
        return env
    try:
        name = Path("/etc/timezone").read_text().strip()
        if get_zone(name):
            return name
    except OSError:
        pass
    target = os.path.realpath("/etc/localtime")
    if "zoneinfo/" in target:
        name = target.split("zoneinfo/", 1)[1]
        if get_zone(name):
            return name
    return "UTC"


_OFFSET_RE = re.compile(r"\s*([+-])(\d{1,2}):?(\d{2})?(?::?(\d{2}))?\s*")


def parse_offset(text: str) -> timedelta | None:
    m = _OFFSET_RE.fullmatch(text or "")
    if not m:
        return None
    td = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0), seconds=int(m.group(4) or 0))
    return -td if m.group(1) == "-" else td


def _offset_in_name(name: str) -> timedelta | None:
    m = re.search(r"(?:UTC|GMT)\s*([+-]\d{1,2}(?::?\d{2})?)", name, re.IGNORECASE)
    return parse_offset(m.group(1)) if m else None


def _zone_offsets(zone: ZoneInfo, year: int) -> set[timedelta]:
    return {
        datetime(year, 1, 15, 12, tzinfo=zone).utcoffset(),
        datetime(year, 7, 15, 12, tzinfo=zone).utcoffset(),
    }


def _etc_zone(offset: timedelta) -> ZoneInfo | None:
    secs = int(offset.total_seconds())
    if secs % 3600:
        return None
    hours = secs // 3600
    return get_zone("UTC" if hours == 0 else f"Etc/GMT{-hours:+d}")


class TzResolver:
    """Resolve TZID strings found in a calendar file to IANA ZoneInfo objects."""

    def __init__(self, vtimezones=None, local_name: str = "UTC"):
        self.vtz = vtimezones or {}
        self.local_name = local_name
        self._cache: dict[str, ZoneInfo] = {}

    def resolve(self, tzid: str, year: int) -> ZoneInfo:
        if tzid in self._cache:
            return self._cache[tzid]
        zone = self._by_name(tzid)
        if zone is None and tzid in self.vtz:
            zone = self._from_vtimezone(self.vtz[tzid], year)
        if zone is None:
            off = _offset_in_name(tzid)
            if off is not None:
                zone = self.for_offsets({off}, year)
        if zone is None:
            raise UnknownTimezone(f"Unknown time zone {tzid!r}")
        self._cache[tzid] = zone
        return zone

    def _by_name(self, tzid: str) -> ZoneInfo | None:
        name = tzid.strip().strip('"').strip()
        if not name:
            return None
        zone = get_zone(name) or get_zone(name.replace(" ", "_"))
        if zone:
            return zone
        parts = [p for p in name.split("/") if p]  # /mozilla.org/20050126_1/Europe/Warsaw
        for n in (3, 2, 1):
            if len(parts) > n and (zone := get_zone("/".join(parts[-n:]))):
                return zone
        low = re.sub(r"\s+", " ", name.lower())
        iana = WINDOWS_TO_IANA.get(low) or WINDOWS_TO_IANA.get(re.sub(r"\s*\d+$", "", low))
        if iana:
            return get_zone(iana)
        for keyword, iana in DISPLAY_KEYWORDS:
            if keyword in low:
                return get_zone(iana)
        return None

    def _from_vtimezone(self, comp, year: int) -> ZoneInfo | None:
        offsets = set()
        for sub in comp.children:
            if sub.name in ("STANDARD", "DAYLIGHT"):
                off = parse_offset(sub.raw("TZOFFSETTO"))
                if off is not None:
                    offsets.add(off)
        return self.for_offsets(offsets, year) if offsets else None

    def for_offsets(self, offsets: set[timedelta], year: int) -> ZoneInfo | None:
        """Find a zone whose winter/summer offsets equal `offsets`, preferring the local zone."""
        if not offsets:
            return None
        if len(offsets) == 1:
            local = get_zone(self.local_name)
            if local and _zone_offsets(local, year) == offsets:
                return local
            etc = _etc_zone(next(iter(offsets)))
            if etc:
                return etc
        candidates = [self.local_name, *PREFERRED, *dict.fromkeys(WINDOWS_TO_IANA.values())]
        for name in candidates:
            zone = get_zone(name)
            if zone and _zone_offsets(zone, year) == offsets:
                return zone
        return None
