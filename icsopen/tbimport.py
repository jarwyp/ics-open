"""`ics-open calendars import`: copy Google calendars (id, account, name, colour, default) from
Thunderbird into config.json. ics-open writes to Google itself, so only calendars of a provider
it supports (Google) are imported; every account still needs `ics-open auth add`."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import colors, config, oauth, thunderbird
from .targets import entry_name, find_entry


class ImportFailed(Exception):
    pass


@dataclass
class ImportReport:
    profile: Path
    added: list[str] = field(default_factory=list)
    added_excluded: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    not_readded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    need_auth: list[str] = field(default_factory=list)

    def lines(self, first: bool = False) -> list[str]:
        out = [f"{'Imported calendars from' if first else 'Import from'} Thunderbird ({self.profile}):"]
        if not (self.added or self.added_excluded or self.updated or self.missing):
            out.append("  no changes")
        if self.added:
            out.append(f"  added: {', '.join(self.added)}")
        if self.added_excluded:
            out.append(f"  added as excluded (read-only or disabled in Thunderbird): "
                       f"{', '.join(self.added_excluded)}   [ics-open calendars include CAL]")
        if self.updated:
            out += [f"  updated: {u}" for u in self.updated]
        if self.missing:
            out.append(f"  no longer in Thunderbird, kept: {', '.join(self.missing)}"
                       f"   [ics-open calendars remove CAL]")
        if self.not_readded:
            out.append(f"  removed from ics-open earlier, not added again: {', '.join(self.not_readded)}"
                       f"   [ics-open calendars add ID --account EMAIL]")
        if self.skipped:
            out.append("  skipped, not Google calendars (ics-open can only write to Google Calendar): "
                       + ", ".join(self.skipped))
        if self.need_auth:
            out.append("Accounts that still need authorization:")
            out += [f"  ics-open auth add --email {a}" for a in self.need_auth]
        return out


def import_thunderbird(cfg: dict, profile_dir: str | None = None) -> ImportReport:
    """Merge Thunderbird's Google calendars into cfg (the caller saves it). Own names, colours and
    exclusions are never touched; calendars removed with `calendars remove` are not added again."""
    profile = thunderbird.find_profile(profile_dir or cfg.get("thunderbird_profile"))
    if profile is None:
        where = profile_dir or cfg.get("thunderbird_profile")
        raise ImportFailed(f"no Thunderbird profile in {where}" if where else
                           "no Thunderbird profile found (ics-open config set thunderbird-profile DIR)")
    report = ImportReport(profile)
    previous = cfg.get("thunderbird_import") or {}
    seen_before = {str(x).lower() for x in previous.get("seen", [])}
    entries = cfg.setdefault("calendars", [])
    present: set[str] = set()

    for cal in thunderbird.calendars(profile):
        if not cal.google_id:
            report.skipped.append(f"{cal.name} ({cal.provider()})")
            continue
        cal_id = cal.google_id
        if cal_id.lower() in present:
            continue
        present.add(cal_id.lower())
        info = {"name": cal.name, "color": colors.normalize(cal.color) or "", "default": cal.main_default}
        info = {k: v for k, v in info.items() if v}
        entry = find_entry(cfg, cal_id)
        if entry is None:
            if cal_id.lower() in seen_before:
                report.not_readded.append(cal.name)
                continue
            entry = {"id": cal_id, "account": cal.username or None, "thunderbird": info}
            entries.append(entry)
            if cal.readonly or cal.disabled:
                entry["excluded"] = True
                report.added_excluded.append(cal.name)
            else:
                report.added.append(cal.name)
            continue
        old = entry.get("thunderbird") or {}
        changes = []
        if old and old.get("name") != info.get("name"):
            changes.append(f"name {old.get('name')!r} -> {info.get('name')!r}"
                           + (f" (shown as your name {entry['name']!r})" if entry.get("name") else ""))
        if old and old.get("color", "") != info.get("color", ""):
            changes.append(f"colour {old.get('color') or 'none'} -> {info.get('color') or 'none'}"
                           + (" (your colour kept)" if entry.get("color") else ""))
        if old.get("missing"):
            changes.append("back in Thunderbird")
        if changes:
            report.updated.append(f"{entry_name(entry)}: " + ", ".join(changes))
        entry["thunderbird"] = info
        if not entry.get("account") and cal.username:
            entry["account"] = cal.username

    for entry in entries:
        tb = entry.get("thunderbird")
        if tb and entry["id"].lower() not in present:
            tb["missing"] = True
            tb.pop("default", None)
            report.missing.append(entry_name(entry))

    cfg["thunderbird_import"] = {"profile": str(profile), "date": datetime.now().isoformat(timespec="seconds"),
                                 "seen": sorted(seen_before | present)}
    authorized = {a["email"] for a in oauth.list_accounts() if "error" not in a}
    report.need_auth = sorted({e["account"] for e in entries if e.get("thunderbird") and not e.get("excluded")
                               and e.get("account") and e["account"] not in authorized})
    return report


def auto_import(cfg: dict) -> ImportReport | None:
    """First run: import once from Thunderbird. Afterwards only `ics-open calendars import` does."""
    if "thunderbird_import" in cfg:
        return None
    try:
        report = import_thunderbird(cfg)
    except ImportFailed:
        cfg["thunderbird_import"] = {"profile": None, "date": datetime.now().isoformat(timespec="seconds")}
        report = None
    try:
        config.save_config(cfg)
    except OSError:
        return None
    if report:
        config.log("auto-import from Thunderbird: " + " | ".join(report.lines(first=True)))
    return report
