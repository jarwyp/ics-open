"""Decide what to do with parsed events (new / duplicate / update / cancel) and apply it."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from . import model
from .gcal import GoogleError
from .ui import Choice


@dataclass
class Target:
    name: str                 # name shown by ics-open (own name, else Thunderbird's, else Google's)
    cal_id: str
    account: str | None = None
    source: str = "added"     # "thunderbird" (imported) or "added" (discover/add)
    default: bool = False
    available: bool = True
    problem: str = ""
    excluded: bool = False
    tb_name: str = ""         # name in Thunderbird
    google_name: str = ""     # name in Google Calendar
    color: str = ""           # "#RRGGBB" (own colour, else Thunderbird's, else Google's)
    tb_default: bool = False  # Thunderbird's default calendar
    tb_missing: bool = False  # no longer in Thunderbird at the last import

    @property
    def alias(self) -> str:
        """Thunderbird name when it differs from the shown name."""
        return self.tb_name if self.tb_name and self.tb_name.lower() != self.name.lower() else ""


@dataclass
class Options:
    target: str | None = None
    yes: bool = False            # confirm new events, updates, restores
    yes_cancel: bool = False     # confirm deletions caused by cancellations
    overwrite_older: bool = False
    dry_run: bool = False
    display_tz: object = None


class TargetError(Exception):
    pass


def find_target(targets: list[Target], key: str) -> Target:
    """Find a calendar by Google id, shown name, Thunderbird name or Google name (case-insensitive)."""
    low = key.strip().lower()
    hits = [t for t in targets if t.cal_id.lower() == low] \
        or [t for t in targets if t.name.lower() == low] \
        or [t for t in targets if low in (t.tb_name.lower(), t.google_name.lower())]
    if not hits:
        raise TargetError(f"No calendar {key!r}. See: ics-open calendars list --all")
    if len(hits) > 1:
        raise TargetError(f"{key!r} matches several calendars; use the id instead:\n"
                          + "\n".join(f"  {t.cal_id}   ({t.account})" for t in hits))
    return hits[0]


class Processor:
    def __init__(self, ui, targets: list[Target], api_factory, opts: Options, log=None):
        self.ui = ui
        self.targets = targets
        self.api_factory = api_factory
        self.opts = opts
        self.tz = opts.display_tz
        self.log = log or (lambda message: None)
        self._apis: dict = {}
        self._reported_unavailable = False
        self.last_target: Target | None = None
        self.outcomes: list[str] = []
        self.errors: list[str] = []
        self.changes = 0

    # ------------------------------------------------------------------ helpers

    def api(self, target: Target):
        if target.account not in self._apis:
            self._apis[target.account] = self.api_factory(target.account)
        return self._apis[target.account]

    def live(self) -> list[Target]:
        return [t for t in self.targets if t.available]

    def note(self, message: str) -> None:
        self.outcomes.append(message)
        self.ui.note(message)
        self.log(message)

    def warn(self, message: str) -> None:
        self.ui.warn(message)
        self.log("WARNING: " + message)

    def error(self, message: str) -> None:
        self.errors.append(message)
        self.ui.warn("ERROR: " + message)
        self.log("ERROR: " + message)

    def _do(self, what: str, action):
        if self.opts.dry_run:
            self.note(f"[dry-run] would {what}")
            return None
        result = action()
        self.changes += 1
        self.note(f"Done: {what}")
        return result

    def _confirm(self, kind: str, title: str, text: str, default: bool, what: str) -> bool:
        if self.opts.dry_run:
            self.ui.note(f"[dry-run] {title}\n" + "\n".join("    " + line for line in text.splitlines()))
            return True
        if (kind == "cancel" and self.opts.yes_cancel) or (kind == "older" and self.opts.overwrite_older) \
                or (kind in ("new", "update") and self.opts.yes):
            return True
        if self.ui.confirm(title, text, default):
            return True
        self.note(f"Skipped: {what}")
        return False

    # ------------------------------------------------------------------ entry

    def process(self, parsed: model.Parsed, label: str = "") -> None:
        method = (parsed.method or "PUBLISH").upper()
        for warning in parsed.warnings:
            self.warn(warning)
        if method in model.INFO_METHODS:
            text = "\n\n".join(model.describe_event(g.master or g.overrides[0], self.tz) for g in parsed.groups)
            self.ui.info("Nothing to import", f"{text}\n\nThis file is a {method} message (a response "
                                              f"to an invitation), not an event to add.")
            self.note(f"{label}: {method} message, nothing to import")
            return
        if not self.live():
            problems = "\n".join(f"  {t.name}: {t.problem}" for t in self.targets) \
                or "  no calendars configured (ics-open calendars import / discover / add)"
            raise TargetError("No usable Google calendar:\n" + problems)
        if not self._reported_unavailable:
            by_problem: dict[str, list[str]] = {}
            for t in self.targets:
                if not t.available:
                    by_problem.setdefault(t.problem, []).append(t.name)
            for problem, names in by_problem.items():
                self.warn(f"Not searched: {', '.join(names)} ({problem})")
            self._reported_unavailable = True
        for group in parsed.groups:
            try:
                self._group(group, method)
            except GoogleError as e:
                self.error(f"{group.title!r}: {e}")

    def _lookup(self, uid: str) -> list[tuple[Target, dict]]:
        live = self.live()

        def search(target):
            try:
                return target, self.api(target).find_by_uid(target.cal_id, uid), None
            except GoogleError as e:
                return target, [], e

        with ThreadPoolExecutor(max_workers=min(8, len(live)) or 1) as pool:
            results = list(pool.map(search, live))
        found = []
        for target, items, err in results:
            if err is not None:
                self.warn(f"Could not search {target.name}: {err}")
            found.extend((target, item) for item in items)
        return found

    def _group(self, group: model.Group, method: str) -> None:
        cancel = method == "CANCEL"
        found = self._lookup(group.uid)
        masters = [(t, e) for t, e in found if not e.get("recurringEventId")]
        if group.master is not None:
            if cancel or group.master.cancelled:
                self._cancel_event(group.master, masters)
            else:
                self._request_event(group.master, masters, group.overrides)
            return
        live_masters = [(t, e) for t, e in masters if e.get("status") != "cancelled"]
        for ov in group.overrides:
            if live_masters:
                for target, master in live_masters:
                    self._apply_override(target, master, ov, ask=True, cancel=cancel or ov.cancelled)
            else:
                self._orphan_override(ov, group.uid, cancel or ov.cancelled)

    # ------------------------------------------------------------------ new / update

    def _request_event(self, ev: model.Event, masters, overrides=(), import_uid: str | None = None):
        series = import_uid is None
        live = [(t, e) for t, e in masters if e.get("status") != "cancelled"]
        if not live:
            deleted_in = [t for t, _ in masters]
            target = self._choose_target(ev, deleted_in)
            if target is None:
                return
            previous = next((e for t, e in masters if t is target), None)
            if previous is not None:
                body = model.body_for_patch(ev, previous, recurrence=series)
                created = self._do(f"restore {ev.title!r} in {target.name}",
                                   lambda: self.api(target).patch(target.cal_id, previous["id"], body))
            else:
                body = model.body_for_import(ev, import_uid)
                created = self._do(f"add {ev.title!r} to {target.name}",
                                   lambda: self.api(target).import_event(target.cal_id, body))
            if created:
                self.last_target = target
                for ov in overrides:
                    self._apply_override(target, created, ov, ask=False, cancel=ov.cancelled)
            return

        for target, existing in live:
            body = model.body_for_patch(ev, existing, recurrence=series)
            kind, changes = model.classify(existing, ev, body, self.tz, recurrence=series)
            if kind == "foreign":
                self.note(f"{ev.title!r} is already in {target.name} as a Google invitation managed "
                          f"by its organizer; left unchanged.")
                continue
            if kind == "duplicate":
                self.note(f"{ev.title!r} is already up to date in {target.name}.")
            else:
                text = model.describe_event(ev, self.tz) + "\n\nChanges:\n" + model.format_changes(changes)
                if kind == "older":
                    ok = self._confirm(
                        "older", f"Older invitation for {ev.title!r}",
                        f"{target.name} already holds a newer version of this event.\n"
                        f"Overwrite it with this older one?\n\n{text}",
                        False, f"older version of {ev.title!r} not applied to {target.name}")
                else:
                    ok = self._confirm("update", f"Update {ev.title!r} in {target.name}?", text, True,
                                       f"update of {ev.title!r} in {target.name}")
                if ok:
                    updated = self._do(
                        f"update {ev.title!r} in {target.name}",
                        lambda t=target, e=existing, b=body: self.api(t).patch(t.cal_id, e["id"], b))
                    existing = updated or existing
            for ov in overrides:
                self._apply_override(target, existing, ov, ask=True, cancel=ov.cancelled)

    def _match_target(self, wanted: str) -> Target:
        try:
            target = find_target(self.targets, wanted)
        except TargetError as e:
            raise TargetError(f"{e}\nAvailable: {', '.join(t.name for t in self.live())}") from None
        if not target.available:
            raise TargetError(f"Calendar {target.name!r} is not available: {target.problem}")
        return target

    def _choose_target(self, ev: model.Event, deleted_in=()) -> Target | None:
        if self.opts.target:
            target = self._match_target(self.opts.target)
            if self.opts.yes or self.opts.dry_run:
                return target
            if self.ui.confirm(f"Add {ev.title!r} to {target.name}?", model.describe_event(ev, self.tz), True):
                return target
            self.note(f"Skipped: {ev.title!r} (not confirmed)")
            return None
        if self.opts.dry_run:
            self.note(f"[dry-run] would ask which calendar to add {ev.title!r} to")
            return None
        live = self.live()
        default = (self.last_target if self.last_target in live else None) \
            or next((t for t in deleted_in if t in live), None) \
            or next((t for t in live if t.default), None) or live[0]
        text = model.describe_event(ev, self.tz)
        if deleted_in:
            text += "\n\nThis event was deleted earlier from: " + ", ".join(t.name for t in deleted_in)
        options = [Choice(str(i), t.name, t.account or "", t.alias, t.color) for i, t in enumerate(live)]
        choice = self.ui.choose("Add event to Google Calendar", text + "\n\nChoose the calendar:",
                                options, str(live.index(default)))
        if choice is None:
            self.note(f"Skipped: {ev.title!r} (no calendar chosen)")
            return None
        return live[int(choice)]

    # ------------------------------------------------------------------ occurrences

    def _apply_override(self, target: Target, master: dict, ov: model.Event, ask: bool, cancel: bool):
        when = model.fmt_point(ov.recurrence_id, self.tz)
        if master.get("status") == "cancelled" or not master.get("id"):
            return
        inst = self.api(target).find_instance(target.cal_id, master["id"], ov.recurrence_id)
        if inst is None:
            self.warn(f"Occurrence {when} of {ov.title!r} was not found in {target.name}; skipped.")
            return
        if cancel:
            if inst.get("status") == "cancelled":
                self.note(f"Occurrence {when} of {ov.title!r} is already cancelled in {target.name}.")
                return
            text = "The organizer cancelled this occurrence:\n\n" + model.describe_google(inst, self.tz)
            if not ask or self._confirm("cancel", f"Delete occurrence {when} from {target.name}?", text, False,
                                        f"deletion of occurrence {when} of {ov.title!r} in {target.name}"):
                self._do(f"delete occurrence {when} of {ov.title!r} from {target.name}",
                         lambda: self.api(target).delete(target.cal_id, inst["id"]))
            return
        body = model.body_for_instance(ov, inst)
        changes = model.diff(inst, body, self.tz, recurrence=False)
        if not changes:
            self.note(f"Occurrence {when} of {ov.title!r} is already up to date in {target.name}.")
            return
        text = model.describe_event(ov, self.tz) + "\n\nChanges:\n" + model.format_changes(changes)
        if not ask or self._confirm("update", f"Update occurrence {when} in {target.name}?", text, True,
                                    f"update of occurrence {when} in {target.name}"):
            self._do(f"update occurrence {when} of {ov.title!r} in {target.name}",
                     lambda: self.api(target).patch(target.cal_id, inst["id"], body))

    def _orphan_override(self, ov: model.Event, uid: str, cancel: bool):
        """A changed/cancelled occurrence whose series is not in any calendar."""
        when = model.fmt_point(ov.recurrence_id, self.tz)
        ouid = model.orphan_uid(uid, ov.recurrence_id)
        found = self._lookup(ouid)
        if cancel:
            if found:
                self._cancel_event(ov, found)
            else:
                self.note(f"Occurrence {when} of {ov.title!r} is not in your calendars; nothing to cancel.")
            return
        if not found and not self._confirm(
                "new", "Add a single occurrence?",
                model.describe_event(ov, self.tz) + "\n\nThis changes one occurrence of a recurring meeting, "
                "but the series is not in your calendars.\nAdd this occurrence as a separate event?",
                True, f"single occurrence {when} of {ov.title!r}"):
            return
        self._request_event(ov, found, (), import_uid=ouid)

    # ------------------------------------------------------------------ cancellation

    def _cancel_event(self, ev: model.Event, masters):
        if not masters:
            self.note(f"{ev.title!r} is not in your calendars; nothing to cancel.")
            return
        live = [(t, e) for t, e in masters if e.get("status") != "cancelled"]
        if not live:
            names = ", ".join(t.name for t, _ in masters)
            self.note(f"{ev.title!r} is already deleted from {names}.")
            return
        for target, existing in live:
            text = "The organizer cancelled this meeting.\n\n" + model.describe_google(existing, self.tz)
            if existing.get("recurrence"):
                text += "\n\nAll occurrences of the series will be deleted."
            if model.is_foreign(existing):
                text += "\n\n(This copy is a Google invitation managed by its organizer.)"
            if self._confirm("cancel", f"Delete {ev.title!r} from {target.name}?", text, False,
                             f"deletion of {ev.title!r} from {target.name}"):
                self._do(f"delete {ev.title!r} from {target.name}",
                         lambda t=target, e=existing: self.api(t).delete(t.cal_id, e["id"]))
