"""Offline tests for ics-open (no Google access). Run: python3 -m unittest discover -s tests"""

import copy
import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from icsopen import model, tz as tzmod  # noqa: E402
from icsopen.processor import Options, Processor, Target  # noqa: E402

WAW = ZoneInfo("Europe/Warsaw")


def outlook_invite(method="REQUEST", seq=0, start="20260306T153000", end="20260306T160000",
                   summary="Follow up", stamp="20260305T021408Z", uid="UID-1", extra=""):
    return f"""BEGIN:VCALENDAR
METHOD:{method}
PRODID:Microsoft Exchange Server 2010
VERSION:2.0
BEGIN:VTIMEZONE
TZID:China Standard Time
BEGIN:STANDARD
DTSTART:16010101T000000
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:16010101T000000
END:DAYLIGHT
END:VTIMEZONE
BEGIN:VEVENT
ORGANIZER;CN=Alex Organizer:mailto:organizer@example.com
ATTENDEE;ROLE=REQ-PARTICIPANT;PARTSTAT=NEEDS-ACTION;RSVP=TRUE;CN="Doe, John":mailto:john@example.com
ATTENDEE;ROLE=OPT-PARTICIPANT;CN=Ann:mailto:ann@example.com
DESCRIPTION;LANGUAGE=en-US:Agenda:\\n\\n  *   item one\\, two
UID:{uid}
SUMMARY;LANGUAGE=en-US:{summary}
DTSTART;TZID=China Standard Time:{start}
DTEND;TZID=China Standard Time:{end}
DTSTAMP:{stamp}
SEQUENCE:{seq}
TRANSP:OPAQUE
STATUS:CONFIRMED
LOCATION;LANGUAGE=en-US:Microsoft Teams Meeting
X-MICROSOFT-SKYPETEAMSMEETINGURL:https://teams.microsoft.com/l/meetup-join/abc
{extra}BEGIN:VALARM
TRIGGER;RELATED=START:-PT15M
ACTION:DISPLAY
END:VALARM
END:VEVENT
END:VCALENDAR
"""


SERIES = """BEGIN:VCALENDAR
METHOD:REQUEST
VERSION:2.0
BEGIN:VEVENT
UID:SERIES-1
SUMMARY:Weekly sync
DTSTART;TZID=W. Europe Standard Time:20260302T100000
DTEND;TZID=W. Europe Standard Time:20260302T103000
RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20260330T090000Z
EXDATE;TZID=W. Europe Standard Time:20260316T100000
SEQUENCE:0
DTSTAMP:20260301T000000Z
END:VEVENT
BEGIN:VEVENT
UID:SERIES-1
RECURRENCE-ID;TZID=W. Europe Standard Time:20260309T100000
SUMMARY:Weekly sync (moved)
DTSTART;TZID=W. Europe Standard Time:20260309T140000
DTEND;TZID=W. Europe Standard Time:20260309T143000
SEQUENCE:1
DTSTAMP:20260301T000000Z
END:VEVENT
END:VCALENDAR
"""


def occurrence(method="REQUEST", start="20260323T150000", end="20260323T153000", status="CONFIRMED"):
    return f"""BEGIN:VCALENDAR
METHOD:{method}
VERSION:2.0
BEGIN:VEVENT
UID:SERIES-1
RECURRENCE-ID;TZID=W. Europe Standard Time:20260323T100000
SUMMARY:Weekly sync
DTSTART;TZID=W. Europe Standard Time:{start}
DTEND;TZID=W. Europe Standard Time:{end}
STATUS:{status}
SEQUENCE:2
DTSTAMP:20260310T000000Z
END:VEVENT
END:VCALENDAR
"""


# --------------------------------------------------------------------------- fakes


def _gtime(v):
    if isinstance(v, datetime):
        return {"dateTime": v.isoformat(), "timeZone": getattr(v.tzinfo, "key", "UTC")}
    return {"date": v.isoformat()}


class FakeCalendar:
    """In-memory stand-in for the Google Calendar API (one per account)."""

    def __init__(self, store):
        self.store = store
        self.calls = []
        self.counter = 0

    def _cal(self, cal_id):
        return self.store.setdefault(cal_id, {})

    def find_by_uid(self, cal_id, uid):
        self.calls.append(("find", cal_id, uid))
        return [copy.deepcopy(e) for e in self._cal(cal_id).values() if e.get("iCalUID") == uid]

    def import_event(self, cal_id, body):
        self.calls.append(("import", cal_id))
        self.counter += 1
        event = copy.deepcopy(body)
        event.update(id=f"ev{len(self.store)}{self.counter}", status=event.get("status", "confirmed"),
                     organizer={"email": cal_id, "self": True})
        self._cal(cal_id)[event["id"]] = event
        return copy.deepcopy(event)

    def patch(self, cal_id, event_id, body):
        self.calls.append(("patch", cal_id, event_id))
        self._cal(cal_id)[event_id].update(copy.deepcopy(body))
        return copy.deepcopy(self._cal(cal_id)[event_id])

    def delete(self, cal_id, event_id):
        self.calls.append(("delete", cal_id, event_id))
        self._cal(cal_id)[event_id]["status"] = "cancelled"
        return True

    def find_instance(self, cal_id, master_id, recid):
        stamp = recid.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        iid = f"{master_id}_{stamp}"
        cal = self._cal(cal_id)
        if iid not in cal:
            master = cal[master_id]
            ms = model.g_time(master["start"])
            dur = model.g_time(master["end"]) - ms
            cal[iid] = {"id": iid, "recurringEventId": master_id, "iCalUID": master["iCalUID"],
                        "summary": master["summary"], "description": master["description"],
                        "location": master.get("location", ""), "status": "confirmed",
                        "start": _gtime(recid), "end": _gtime(recid + dur)}
        return copy.deepcopy(cal[iid])


class ScriptedUI:
    gui = False

    def __init__(self, confirms=(), choice=None):
        self.confirms = list(confirms)
        self.choice = choice
        self.asked = []
        self.notes = []
        self.warnings = []

    def note(self, m):
        self.notes.append(m)

    def warn(self, m):
        self.warnings.append(m)

    def info(self, title, text):
        self.notes.append(title)

    def error(self, title, text):
        self.notes.append("ERROR " + title)

    def confirm(self, title, text, default):
        self.asked.append(title)
        return self.confirms.pop(0) if self.confirms else default

    def choose(self, title, text, options, default):
        self.asked.append(title)
        return self.choice if self.choice is not None else default

    def finish(self, proc):
        pass


class Env:
    def __init__(self):
        self.store = {}
        self.api = FakeCalendar(self.store)
        self.targets = [Target("Work", "work@group", "me@example.com", default=True),
                        Target("Private", "private@group", "me@example.com")]

    def run(self, text, ui=None, **opts):
        ui = ui or ScriptedUI()
        options = Options(display_tz=WAW, **opts)
        proc = Processor(ui, self.targets, lambda account: self.api, options)
        proc.process(model.parse_text(text, "Europe/Warsaw"), "test.ics")
        return proc, ui

    def events(self, cal="work@group"):
        return list(self.store.get(cal, {}).values())


# --------------------------------------------------------------------------- tests


class ParsingTests(unittest.TestCase):
    def test_outlook_invite(self):
        parsed = model.parse_text(outlook_invite(), "Europe/Warsaw")
        self.assertEqual(parsed.method, "REQUEST")
        ev = parsed.groups[0].master
        self.assertEqual(ev.start, datetime(2026, 3, 6, 15, 30, tzinfo=ZoneInfo("Asia/Shanghai")))
        self.assertEqual(ev.start.astimezone(WAW).hour, 8)
        self.assertEqual(ev.reminders, [15])
        self.assertEqual(ev.attendees[0].name, "Doe, John")
        body = model.body_for_import(ev)
        self.assertNotIn("attendees", body)
        self.assertNotIn("organizer", body)
        self.assertIn("Doe, John <john@example.com>", body["description"])
        self.assertIn("Ann <ann@example.com> (optional)", body["description"])
        self.assertIn("Join: https://teams.microsoft.com/l/meetup-join/abc", body["description"])
        self.assertIn("item one, two", body["description"])
        self.assertEqual(body["start"]["timeZone"], "Asia/Shanghai")

    def test_series_recurrence_lines(self):
        group = model.parse_text(SERIES, "Europe/Warsaw").groups[0]
        self.assertEqual(group.master.rrule[0], "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20260330T090000Z")
        self.assertEqual(group.master.rrule[1], "EXDATE;TZID=Europe/Berlin:20260316T100000")
        self.assertEqual(len(group.overrides), 1)

    def test_floating_until_converted_to_utc(self):
        text = SERIES.replace("UNTIL=20260330T090000Z", "UNTIL=20260330T100000")
        rule = model.parse_text(text, "Europe/Warsaw").groups[0].master.rrule[0]
        self.assertIn("UNTIL=20260330T080000Z", rule)  # 10:00 CEST

    def test_all_day_outlook(self):
        text = outlook_invite(start="20260306T000000", end="20260307T000000",
                              extra="X-MICROSOFT-CDO-ALLDAYEVENT:TRUE\n")
        ev = model.parse_text(text, "Europe/Warsaw").groups[0].master
        self.assertEqual((ev.start, ev.end), (date(2026, 3, 6), date(2026, 3, 7)))
        self.assertEqual(model.body_for_import(ev)["start"], {"date": "2026-03-06"})

    def test_vcalendar_1(self):
        text = ("BEGIN:VCALENDAR\r\nVERSION:1.0\r\nTZ:+01\r\nDAYLIGHT:TRUE;+02;20260329T020000;"
                "20261025T030000;CEST;CET\r\nBEGIN:VEVENT\r\nUID:v1\r\nSUMMARY:Old style\r\n"
                "DESCRIPTION;ENCODING=QUOTED-PRINTABLE;CHARSET=UTF-8:Za=C5=BC=C3=B3=C5=82=C4=87 =\r\n"
                "g=C4=99=C5=9Bl=C4=85\r\nDTSTART:20260701T090000\r\nDTEND:20260701T100000\r\n"
                "RRULE:W1 MO TH #4\r\nAALARM:20260701T084500\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        ev = model.parse_text(text, "Europe/Warsaw").groups[0].master
        self.assertEqual(ev.description, "Zażółć gęślą")
        self.assertEqual(ev.start.tzinfo.key, "Europe/Warsaw")
        self.assertEqual(ev.rrule, ["RRULE:FREQ=WEEKLY;BYDAY=MO,TH;COUNT=4"])
        self.assertEqual(ev.reminders, [15])

    def test_vcal1_rrules(self):
        self.assertEqual(model.vcal1_rrule("MP1 1+ MO #0"), "FREQ=MONTHLY;BYDAY=1MO")
        self.assertEqual(model.vcal1_rrule("MD2 1 LD 20261231T000000Z"),
                         "FREQ=MONTHLY;INTERVAL=2;BYMONTHDAY=1,-1;UNTIL=20261231T000000Z")
        self.assertEqual(model.vcal1_rrule("YM1 6 #3"), "FREQ=YEARLY;BYMONTH=6;COUNT=3")

    def test_description_limit(self):
        attendees = "".join(f"ATTENDEE;CN=Person {i}:mailto:p{i}@example.com\n" for i in range(400))
        ev = model.parse_text(outlook_invite(extra=attendees), "Europe/Warsaw").groups[0].master
        text = model.description_text(ev)
        self.assertLessEqual(len(text), model.DESCRIPTION_LIMIT)
        self.assertIn("more", text)


FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


class OutlookFixtureTests(unittest.TestCase):
    """Anonymized real Outlook/Exchange invitations (forwarded as .vcs and as .ics)."""

    def load(self, name):
        return model.load_file(os.path.join(FIXTURES, name), "Europe/Warsaw")

    def test_forwarded_vcs(self):
        parsed = self.load("outlook-forwarded.vcs")
        self.assertEqual(parsed.method, "REQUEST")
        self.assertEqual(parsed.warnings, [])
        ev = parsed.groups[0].master
        self.assertEqual(ev.summary, "Project Alpha - Kickoff")
        self.assertEqual(ev.start.tzinfo.key, "Asia/Shanghai")
        self.assertEqual(model.fmt_range(ev.start, ev.end, WAW).split("   ")[0], "Thu 2026-02-26 08:00–08:30 CET")
        self.assertEqual(len(ev.attendees), 5)
        self.assertEqual(ev.reminders, [15])

    def test_request_ics_body(self):
        ev = self.load("outlook-request.ics").groups[0].master
        body = model.body_for_import(ev)
        self.assertEqual(body["start"], {"dateTime": "2026-03-06T15:30:00+08:00", "timeZone": "Asia/Shanghai"})
        self.assertTrue(body["iCalUID"].startswith("040000008200E00074C5B7101A82E008"))
        self.assertIn("Attendees (7):", body["description"])
        self.assertIn("Organizer: Alex Organizer <organizer@example.com>", body["description"])
        self.assertEqual(body["description"].count("meetup-join"), 1)  # link not duplicated
        self.assertEqual(body["transparency"], "opaque")


class TimezoneTests(unittest.TestCase):
    def test_all_mapped_zones_exist(self):
        for name in set(tzmod.WINDOWS_TO_IANA.values()) | {z for _, z in tzmod.DISPLAY_KEYWORDS}:
            self.assertIsNotNone(tzmod.get_zone(name), name)

    def test_names(self):
        r = tzmod.TzResolver({}, "Europe/Warsaw")
        self.assertEqual(r.resolve("China Standard Time", 2026).key, "Asia/Shanghai")
        self.assertEqual(r.resolve('"Europe/Paris"', 2026).key, "Europe/Paris")
        self.assertEqual(r.resolve("/mozilla.org/20050126_1/America/New_York", 2026).key, "America/New_York")
        self.assertEqual(r.resolve("(UTC+01:00) Sarajevo, Skopje, Warsaw, Zagreb", 2026).key, "Europe/Warsaw")
        self.assertEqual(r.resolve("Customized Time Zone (GMT+0530)", 2026).key, "Asia/Kolkata")

    def test_vtimezone_offsets(self):
        vtz = model.ical.parse("BEGIN:VTIMEZONE\nTZID:Custom\nBEGIN:STANDARD\nTZOFFSETTO:+0100\n"
                               "END:STANDARD\nBEGIN:DAYLIGHT\nTZOFFSETTO:+0200\nEND:DAYLIGHT\n"
                               "END:VTIMEZONE\n")[0]
        self.assertEqual(tzmod.TzResolver({"Custom": vtz}, "Europe/Warsaw").resolve("Custom", 2026).key,
                         "Europe/Warsaw")
        fixed = model.ical.parse("BEGIN:VTIMEZONE\nTZID:X\nBEGIN:STANDARD\nTZOFFSETTO:+0800\n"
                                 "END:STANDARD\nEND:VTIMEZONE\n")[0]
        self.assertEqual(tzmod.TzResolver({"X": fixed}, "Europe/Warsaw").resolve("X", 2026).key, "Etc/GMT-8")

    def test_unknown_zone_is_an_error(self):
        with self.assertRaises(model.ParseError):
            model.parse_text(outlook_invite().replace("China Standard Time", "Nowhere Time"), "Europe/Warsaw")


class FlowTests(unittest.TestCase):
    def test_new_then_duplicate(self):
        env = Env()
        proc, ui = env.run(outlook_invite(), ui=ScriptedUI(choice="1"))
        self.assertEqual(proc.changes, 1)
        self.assertEqual(len(env.events("private@group")), 1)
        imported = env.events("private@group")[0]
        self.assertEqual(imported["iCalUID"], "UID-1")
        self.assertEqual(proc.last_target.name, "Private")

        proc, ui = env.run(outlook_invite())
        self.assertEqual(proc.changes, 0)
        self.assertEqual(ui.asked, [])
        self.assertTrue(any("already up to date in Private" in n for n in ui.notes))

    def test_update_older_and_cancel(self):
        env = Env()
        env.run(outlook_invite(), target="Work", yes=True)
        event_id = env.events()[0]["id"]

        ui = ScriptedUI(confirms=[True])
        proc, ui = env.run(outlook_invite(seq=1, start="20260306T163000", end="20260306T170000",
                                          stamp="20260306T000000Z"), ui=ui)
        self.assertEqual(proc.changes, 1)
        self.assertEqual(ui.asked, ["Update 'Follow up' in Work?"])
        stored = env.events()[0]
        self.assertEqual(stored["id"], event_id)
        self.assertEqual(model.g_time(stored["start"]).hour, 16)
        self.assertEqual(stored["extendedProperties"]["private"]["icsOpenSequence"], "1")

        # The original (older) invitation opened again: not applied without explicit consent.
        proc, ui = env.run(outlook_invite(), ui=ScriptedUI(confirms=[False]))
        self.assertEqual(proc.changes, 0)
        self.assertEqual(ui.asked, ["Older invitation for 'Follow up'"])
        self.assertEqual(model.g_time(env.events()[0]["start"]).hour, 16)

        # Cancellation asks first; answering "no" keeps the event.
        proc, ui = env.run(outlook_invite(method="CANCEL", seq=2), ui=ScriptedUI(confirms=[False]))
        self.assertEqual(env.events()[0]["status"], "confirmed")
        proc, ui = env.run(outlook_invite(method="CANCEL", seq=2), ui=ScriptedUI(confirms=[True]))
        self.assertEqual(env.events()[0]["status"], "cancelled")

        # Same cancellation again: nothing to do.
        proc, ui = env.run(outlook_invite(method="CANCEL", seq=2))
        self.assertEqual(ui.asked, [])
        self.assertTrue(any("already deleted" in n for n in ui.notes))

    def test_yes_does_not_confirm_cancellation(self):
        env = Env()
        env.run(outlook_invite(), target="Work", yes=True)
        ui = ScriptedUI(confirms=[False])
        env.run(outlook_invite(method="CANCEL", seq=1), ui=ui, yes=True)
        self.assertEqual(ui.asked, ["Delete 'Follow up' from Work?"])
        self.assertEqual(env.events()[0]["status"], "confirmed")
        env.run(outlook_invite(method="CANCEL", seq=1), yes_cancel=True)
        self.assertEqual(env.events()[0]["status"], "cancelled")

    def test_reimport_after_delete_restores(self):
        env = Env()
        env.run(outlook_invite(), target="Work", yes=True)
        env.run(outlook_invite(method="CANCEL", seq=1), yes_cancel=True)
        proc, ui = env.run(outlook_invite(seq=2))
        self.assertEqual(ui.asked, ["Add event to Google Calendar"])
        self.assertEqual(len(env.events()), 1)
        self.assertEqual(env.events()[0]["status"], "confirmed")

    def test_series_with_override_and_later_occurrence_changes(self):
        env = Env()
        env.run(SERIES, target="Work", yes=True)
        masters = [e for e in env.events() if not e.get("recurringEventId")]
        self.assertEqual(len(masters), 1)
        moved = [e for e in env.events() if e.get("recurringEventId")]
        self.assertEqual(len(moved), 1)
        self.assertEqual(model.g_time(moved[0]["start"]).hour, 14)
        self.assertEqual(moved[0]["summary"], "Weekly sync (moved)")

        proc, ui = env.run(SERIES)
        self.assertEqual(proc.changes, 0, ui.notes)

        proc, ui = env.run(occurrence(), ui=ScriptedUI(confirms=[True]))
        self.assertEqual(proc.changes, 1)
        self.assertTrue(ui.asked[0].startswith("Update occurrence Mon 2026-03-23 10:00"))

        proc, ui = env.run(occurrence(method="CANCEL"), ui=ScriptedUI(confirms=[True]))
        self.assertEqual(proc.changes, 1)
        cancelled = [e for e in env.events() if e.get("status") == "cancelled"]
        self.assertEqual(len(cancelled), 1)

    def test_orphan_occurrence(self):
        env = Env()
        proc, ui = env.run(occurrence(), target="Work", yes=True)
        self.assertEqual(proc.changes, 1)
        self.assertTrue(env.events()[0]["iCalUID"].startswith("SERIES-1-R2026"))
        proc, ui = env.run(occurrence(method="CANCEL"), yes_cancel=True)
        self.assertEqual(env.events()[0]["status"], "cancelled")

    def test_foreign_invitation_left_alone(self):
        env = Env()
        env.store["work@group"] = {"g1": {"id": "g1", "iCalUID": "UID-1", "status": "confirmed",
                                           "summary": "Follow up", "organizer": {"email": "organizer@example.com"},
                                           "start": {"dateTime": "2026-03-06T08:30:00+01:00"},
                                           "end": {"dateTime": "2026-03-06T09:00:00+01:00"}}}
        proc, ui = env.run(outlook_invite(seq=3))
        self.assertEqual(proc.changes, 0)
        self.assertTrue(any("managed by its organizer" in n for n in ui.notes))

    def test_newer_copy_from_thunderbird_is_not_overwritten(self):
        env = Env()
        env.store["work@group"] = {"t1": {"id": "t1", "iCalUID": "UID-1", "status": "confirmed",
                                           "sequence": 2, "summary": "Follow up",
                                           "organizer": {"email": "work@group", "self": True},
                                           "start": {"dateTime": "2026-03-09T09:30:00+01:00"},
                                           "end": {"dateTime": "2026-03-09T10:00:00+01:00"}}}
        proc, ui = env.run(outlook_invite(seq=0), ui=ScriptedUI(confirms=[False]))
        self.assertEqual(ui.asked, ["Older invitation for 'Follow up'"])
        self.assertEqual(proc.changes, 0)
        proc, ui = env.run(outlook_invite(seq=3), ui=ScriptedUI(confirms=[True]))
        self.assertEqual(ui.asked, ["Update 'Follow up' in Work?"])
        self.assertEqual(proc.changes, 1)

    def test_dry_run_changes_nothing(self):
        env = Env()
        proc, ui = env.run(outlook_invite(), dry_run=True)
        self.assertEqual(env.events(), [])
        self.assertTrue(any("[dry-run]" in n for n in ui.notes))

    def test_reply_is_ignored(self):
        env = Env()
        proc, ui = env.run(outlook_invite(method="REPLY"))
        self.assertEqual(env.api.calls, [])

    def test_unavailable_calendar_is_reported(self):
        env = Env()
        env.targets.append(Target("Other", "other@group", "x@example.com", available=False,
                                  problem="account x@example.com not authorized"))
        proc, ui = env.run(outlook_invite(), target="Work", yes=True)
        self.assertTrue(any("Not searched: Other" in w for w in ui.warnings))


    def test_target_by_thunderbird_name_and_choice_shows_it(self):
        env = Env()
        env.targets[0] = Target("Job", "work@group", "me@example.com", default=True, tb_name="Work",
                                color="#4986E7")
        env.run(outlook_invite(), target="work", yes=True)  # Thunderbird name still selects it
        self.assertEqual(len(env.events("work@group")), 1)

        seen = []

        class Recorder(ScriptedUI):
            def choose(self, title, text, options, default):
                seen.extend(options)
                return default

        env.run(outlook_invite(uid="UID-2"), ui=Recorder(), yes=True)
        job = next(c for c in seen if c.label == "Job")
        self.assertEqual((job.alias, job.color), ("Work", "#4986E7"))
        self.assertEqual(next(c for c in seen if c.label == "Private").alias, "")


class ColorAndPickTests(unittest.TestCase):
    def test_normalize_and_emoji(self):
        from icsopen import colors
        self.assertEqual(colors.normalize("#9fe1e7"), "#9FE1E7")
        self.assertEqual(colors.normalize("abc"), "#AABBCC")
        self.assertEqual(colors.normalize("Blue"), colors.NAMED["blue"])
        self.assertIsNone(colors.normalize("bluish"))
        expected = {"#FF7537": "🟠", "#D06B64": "🔴", "#7BD148": "🟢", "#16A765": "🟢",
                    "#4986E7": "🔵", "#9FE1E7": "🔵", "#8E24AA": "🟣", "#F6BF26": "🟡",
                    "#795548": "🟤", "#616161": "⚫", "#EEEEEE": "⚪", "": ""}
        self.assertEqual({c: colors.emoji(c) for c in expected}, expected)

    def test_cli_pick_by_number_name_alias_prefix(self):
        from icsopen.ui import Choice, CliUI
        options = [Choice("0", "Job", "a", "Work"), Choice("1", "Private", "a"), Choice("2", "Project", "b")]
        pick = CliUI._pick
        self.assertEqual(pick(options, "2").key, "1")
        self.assertEqual(pick(options, "work").key, "0")     # Thunderbird name
        self.assertEqual(pick(options, "priv").key, "1")     # unique prefix
        self.assertIsNone(pick(options, "pr"))               # ambiguous prefix
        self.assertIsNone(pick(options, "9"))


class DesktopEnvTests(unittest.TestCase):
    def test_snap_leaks_removed_even_without_SNAP(self):
        from unittest import mock
        from icsopen.ui import desktop_env
        leaked = {
            "GSETTINGS_SCHEMA_DIR": "/home/u/snap/code/281/.local/share/glib-2.0/schemas",
            "LOCPATH": "/snap/code/281/usr/lib/locale",
            "GTK_PATH": "/snap/code/281/usr/lib/x86_64-linux-gnu/gtk-3.0",
            "XDG_DATA_DIRS": "/home/u/snap/code/281/.local/share:/snap/code/281/usr/share:/usr/share",
            "XDG_CONFIG_DIRS_VSCODE_SNAP_ORIG": "/etc/xdg/xdg-ubuntu:/etc/xdg",
            "XDG_CONFIG_DIRS": "/snap/code/281/etc/xdg",
            "GTK_IM_MODULE_FILE_VSCODE_SNAP_ORIG": "",
            "GTK_IM_MODULE_FILE": "/home/u/snap/code/common/.cache/immodules/immodules.cache",
            "LANG": "en_US.UTF-8",
        }
        with mock.patch.dict(os.environ, leaked, clear=True):
            env = desktop_env()
        for key in ("GSETTINGS_SCHEMA_DIR", "LOCPATH", "GTK_PATH", "GTK_IM_MODULE_FILE"):
            self.assertNotIn(key, env)
        self.assertEqual(env["XDG_DATA_DIRS"], "/usr/share")
        self.assertEqual(env["XDG_CONFIG_DIRS"], "/etc/xdg/xdg-ubuntu:/etc/xdg")
        self.assertEqual(env["LANG"], "en_US.UTF-8")
        with mock.patch.dict(os.environ, {"GTK_PATH": "/usr/lib/gtk-3.0"}, clear=True):
            self.assertEqual(desktop_env()["GTK_PATH"], "/usr/lib/gtk-3.0")  # normal values kept


class ManagementTests(unittest.TestCase):
    """`ics-open calendars …` / `config …` against a temporary config dir and fake Thunderbird profile."""

    GOOGLE = "https://apidata.googleusercontent.com/caldav/v2/{}/events/"
    PREFS = {
        "a": {"name": "Work", "uri": GOOGLE.format("work%40group"), "username": "me@example.com",
              "color": "#4986E7", "calendar-main-default": True},
        "b": {"name": "own", "uri": GOOGLE.format("me%40example.com"), "username": "me@example.com",
              "color": "#7BD148"},
        "c": {"name": "Shared", "uri": GOOGLE.format("shared%40group"), "username": "me@example.net"},
        "d": {"name": "Holidays", "uri": GOOGLE.format("holidays%40group"), "username": "me@example.com",
              "readOnly": True},
        "e": {"name": "Team", "uri": GOOGLE.format("team%40group"), "username": "other@example.org"},
        "f": {"name": "Home", "type": "storage", "uri": "moz-storage-calendar://"},
        "g": {"name": "Nextcloud", "uri": "https://cloud.example.org/remote.php/dav/calendars/x/",
              "username": "x"},
    }

    def setUp(self):
        import contextlib
        import io
        import json
        import tempfile
        import time
        from icsopen import config, manage, targets
        self.json = json
        self.config, self.manage, self.targets = config, manage, targets
        self.io, self.redirect = io, contextlib.redirect_stdout
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        self.old_env = {k: os.environ.get(k) for k in ("XDG_CONFIG_HOME", "XDG_STATE_HOME")}
        os.environ["XDG_CONFIG_HOME"] = os.path.join(root, "cfg")
        os.environ["XDG_STATE_HOME"] = os.path.join(root, "state")
        self.profile = os.path.join(root, "profile")
        os.makedirs(self.profile)
        self.write_prefs(self.PREFS)
        config.write_private(config.client_file(), json.dumps({"installed": {"client_id": "cid", "client_secret": "s"}}))
        for email in ("me@example.com", "me@example.net"):
            config.write_private(config.tokens_dir() / f"{email}.json", json.dumps({
                "email": email, "client_id": "cid", "refresh_token": "r", "access_token": "a",
                "expires_at": time.time() + 3600, "scope": "openid https://www.googleapis.com/auth/calendar.events"}))
        config.save_config({"thunderbird_profile": self.profile})

    def write_prefs(self, prefs):
        with open(os.path.join(self.profile, "prefs.js"), "w") as fh:
            for key, fields in prefs.items():
                for field, value in {"type": "caldav", **fields}.items():
                    fh.write(f'user_pref("calendar.registry.{key}.{field}", {self.json.dumps(value)});\n')

    def tearDown(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def cal(self, *argv):
        out = self.io.StringIO()
        with self.redirect(out):
            rc = self.manage.cmd_calendars(list(argv))
        return rc, out.getvalue()

    def all_targets(self, include_excluded=False):
        return self.targets.build_targets(self.config.load_config(), check_tokens=False,
                                          include_excluded=include_excluded)

    def names(self, include_excluded=False):
        return [t.name for t in self.all_targets(include_excluded)]

    def test_first_use_imports_from_thunderbird(self):
        self.assertEqual(self.names(), [])  # nothing is read from Thunderbird at run time
        rc, out = self.cal("--ids")
        self.assertEqual(rc, 0, out)
        self.assertIn("Imported calendars from Thunderbird", out)
        self.assertIn("id: work@group   colour: #4986E7", out)
        self.assertIn("Home (local Thunderbird calendar)", out)
        self.assertIn("Nextcloud (CalDAV at cloud.example.org)", out)
        self.assertIn("added as excluded (read-only or disabled in Thunderbird): Holidays", out)
        self.assertIn("ics-open auth add --email other@example.org", out)
        self.assertEqual(self.names(), ["Work", "own", "Shared", "Team"])
        self.assertEqual(self.names(include_excluded=True), ["Work", "own", "Shared", "Holidays", "Team"])
        team = next(t for t in self.all_targets() if t.name == "Team")
        self.assertIn("auth add --email other@example.org", team.problem)
        self.assertEqual([t.name for t in self.all_targets() if t.default], ["Work"])  # Thunderbird's default
        self.assertNotIn("Imported", self.cal("list")[1])  # only once

    def test_reimport_keeps_own_settings_and_reports_changes(self):
        self.cal("list")
        self.assertEqual(self.cal("rename", "Work", "Job")[0], 0)
        self.assertEqual(self.cal("color", "job", "red")[0], 0)
        self.assertEqual(self.cal("exclude", "Shared")[0], 0)
        self.assertEqual(self.cal("remove", "Team")[0], 0)
        prefs = copy.deepcopy(self.PREFS)
        prefs["a"].update(name="Office", color="#16A765")
        del prefs["b"]
        prefs["h"] = {"name": "New", "uri": self.GOOGLE.format("new%40group"), "username": "me@example.net"}
        self.write_prefs(prefs)
        rc, out = self.cal("import", "--no-auth")
        self.assertEqual(rc, 0, out)
        self.assertIn("added: New", out)
        self.assertIn("Job: name 'Work' -> 'Office' (shown as your name 'Job')", out)
        self.assertIn("(your colour kept)", out)
        self.assertIn("no longer in Thunderbird, kept: own", out)
        self.assertIn("not added again: Team", out)
        self.assertEqual(self.names(), ["Job", "own", "New"])
        job = self.all_targets()[0]
        self.assertEqual((job.tb_name, job.color, job.alias), ("Office", "#D50000", "Office"))
        self.assertTrue(next(t for t in self.all_targets() if t.name == "own").tb_missing)
        self.assertIn("no longer in Thunderbird", self.cal("list")[1])
        self.assertEqual(self.cal("default", "office")[0], 0)  # Thunderbird name selects it
        self.assertEqual(self.config.load_config()["default_calendar"], "work@group")
        self.assertEqual(self.cal("color", "Job", "--reset")[0], 0)
        self.assertEqual(self.all_targets()[0].color, "#16A765")

    def test_exclude_include(self):
        self.cal("list")
        self.assertEqual(self.cal("exclude", "shared")[0], 0)
        self.assertEqual(self.names(), ["Work", "own", "Team"])
        self.assertIn("excluded", self.cal("list", "--all")[1])
        self.assertEqual(self.cal("include", "Shared")[0], 0)
        self.assertEqual(self.names(), ["Work", "own", "Shared", "Team"])

    def test_default_rename_and_default_survives_rename(self):
        self.cal("list")
        self.assertEqual(self.cal("default", "Work")[0], 0)
        self.assertEqual(self.config.load_config()["default_calendar"], "work@group")
        self.assertEqual(self.cal("rename", "own", "Private")[0], 0)
        self.assertEqual(self.names(), ["Work", "Private", "Shared", "Team"])
        self.assertEqual(self.cal("default", "private")[0], 0)  # new name works
        self.assertEqual(self.cal("rename", "Private", "--reset")[0], 0)
        self.assertEqual(self.names(), ["Work", "own", "Shared", "Team"])
        self.assertEqual([t.name for t in self.all_targets() if t.default], ["own"])
        self.assertEqual(self.cal("default", "--clear")[0], 0)
        self.assertNotIn("default_calendar", self.config.load_config())

    def test_add_remove_calendar(self):
        from unittest import mock
        self.cal("list")
        info = {"summary": "Team B", "accessRole": "writer", "timeZone": "Europe/Warsaw"}
        with mock.patch.object(self.manage.CalendarAPI, "calendar_info", return_value=info):
            rc, out = self.cal("add", "teamb@group", "--account", "me@example.net")
            self.assertEqual(rc, 0, out)
            rc, out = self.cal("add", "team@group", "--account", "me@example.com")  # fix the account
            self.assertIn("now uses me@example.com", out)
        self.assertEqual(self.names()[-1], "Team B")
        self.assertTrue(next(t for t in self.all_targets() if t.name == "Team").available)
        with mock.patch.object(self.manage.CalendarAPI, "calendar_info",
                               return_value=dict(info, accessRole="reader")):
            rc, _ = self.cal("add", "other@group", "--account", "me@example.net")
        self.assertEqual(rc, 1)  # read-only calendars are refused
        self.assertEqual(self.cal("remove", "team b")[0], 0)
        rc, out = self.cal("remove", "Work")  # imported calendars can be removed too
        self.assertEqual(rc, 0)
        self.assertIn("will not add it again", out)
        self.cal("import", "--no-auth")
        self.assertEqual(self.names(), ["own", "Shared", "Team"])

    def test_discover_adds_and_switches_account(self):
        from unittest import mock
        self.cal("list")
        rows = {"me@example.com": [{"id": "work@group", "summary": "Work", "accessRole": "owner"},
                                   {"id": "me@example.net", "summary": "Personal", "accessRole": "writer"}],
                "me@example.net": [{"id": "me@example.net", "summary": "Mine", "accessRole": "owner",
                                  "backgroundColor": "#16a765"},
                                 {"id": "fam@group", "summary": "Family", "accessRole": "owner"}]}
        cfg = self.config.load_config()
        self.manage._store_calendar(cfg, "me@example.net", "me@example.com", {"name": "Personal"})
        self.config.save_config(cfg)
        fake = lambda account: mock.Mock(list_calendars=lambda: rows[account])
        with mock.patch.object(self.manage, "CalendarAPI", side_effect=fake), \
                mock.patch.object(self.manage.oauth, "has_scope", return_value=True), \
                mock.patch.object(self.manage.sys.stdin, "isatty", return_value=True), \
                mock.patch("builtins.input", return_value="1,2,3,4,9"):
            rc, out = self.cal("discover")
        self.assertEqual(rc, 0, out)
        self.assertIn("owner   in use as 'Personal' via me@example.com", out)
        self.assertIn("1: already in ics-open as 'Personal' via me@example.com", out)
        self.assertIn("2: already in ics-open as 'Work' via me@example.com", out)
        self.assertIn("3: added 'Family' (me@example.net)", out)
        self.assertIn("4: 'Personal' now uses me@example.net (was me@example.com); now shown as 'Mine'", out)
        self.assertIn("9: no such row", out)
        own = next(t for t in self.all_targets() if t.cal_id == "me@example.net")
        self.assertEqual(own.account, "me@example.net")
        self.cal("import", "--no-auth")  # a re-import keeps the chosen account
        own = next(t for t in self.all_targets() if t.cal_id == "me@example.net")
        self.assertEqual(own.account, "me@example.net")

    def test_settings_dialog(self):
        import subprocess
        from icsopen.settings_gui import IMPORT_BUTTON, SettingsDialog
        answers = [
            (0, ""),                           # info: calendars imported on first use
            (0, "work@group"),                 # list: edit Work
            (0, "rename"), (0, "Job\n"),       # rename -> entry
            (0, "color"), (0, "rgb(255,0,0)"), # colour picker
            (0, "exclude"),
            (1, ""),                           # back
            (1, IMPORT_BUTTON), (0, ""),       # import from Thunderbird -> report
            (0, "work@group"),
            (0, "include"), (0, "default"), (0, "remove"), (0, ""),  # remove -> confirm
            (1, ""),                           # close
        ]
        calls = []

        def run(args):
            calls.append(args)
            rc, out = answers.pop(0)
            return subprocess.CompletedProcess(args, rc, out, "")

        self.assertEqual(SettingsDialog(run).main(), 0)
        self.assertEqual(answers, [])
        kinds = [a[0] for a in calls]
        self.assertEqual(kinds.count("--color-selection"), 1)
        self.assertIn("--color=#4986E7", calls[4 + 1])           # picker starts at the current colour
        self.assertIn("--entry-text=Work", calls[3])
        first_list = calls[1]
        self.assertIn("🔵 Work  ★", first_list)                   # colour + Thunderbird default
        edit_after_rename = calls[4]
        self.assertTrue(any("Use the Thunderbird name 'Work'" in a for a in edit_after_rename))
        list_after_rename = calls[8]
        self.assertIn("🔴 Job", list_after_rename)                # renamed, own colour, excluded: no ★
        self.assertIn("Work", list_after_rename)                  # Thunderbird name column
        self.assertIn("excluded", list_after_rename)
        self.assertTrue(any("no changes" in a for a in calls[9]))  # import report
        self.assertEqual(self.names(include_excluded=True), ["own", "Shared", "Holidays", "Team"])
        self.assertNotIn("default_calendar", self.config.load_config())

    def test_ambiguous_name_needs_id(self):
        self.cal("list")
        cfg = self.config.load_config()
        cfg["calendars"].append({"name": "Work", "id": "work2@group", "account": "me@example.net"})
        self.config.save_config(cfg)
        rc, _ = self.cal("exclude", "work")
        self.assertEqual(rc, 1)
        self.assertEqual(self.cal("exclude", "work2@group")[0], 0)

    def test_no_thunderbird(self):
        self.config.save_config({"thunderbird_profile": os.path.join(self.tmp.name, "nothing")})
        rc, out = self.cal("list")
        self.assertEqual(rc, 0)
        self.assertIn("No calendars", out)
        rc, _ = self.cal("import")
        self.assertEqual(rc, 1)

    def test_config_set_unset(self):
        out = self.io.StringIO()
        with self.redirect(out):
            self.assertEqual(self.manage.cmd_config(["set", "display-timezone", "Asia/Tokyo"]), 0)
            self.assertEqual(self.manage.cmd_config(["set", "display-timezone", "Mars/Base"]), 1)
            self.assertEqual(self.manage.cmd_config(["show"]), 0)
        self.assertEqual(self.config.load_config()["display_timezone"], "Asia/Tokyo")
        with self.redirect(out):
            self.manage.cmd_config(["unset", "display-timezone"])
        self.assertNotIn("display_timezone", self.config.load_config())


if __name__ == "__main__":
    unittest.main()
