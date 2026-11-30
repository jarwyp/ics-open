"""`ics-open settings`: dialogs (zenity) to manage calendars - rename, colour, exclude/include,
preselect, remove, import from Thunderbird. Google accounts are authorized on the command line."""

from __future__ import annotations

import shutil
import subprocess

from . import colors, config, manage, tbimport
from .processor import TargetError
from .targets import build_targets, find_entry
from .ui import ZenityUI

IMPORT_BUTTON = "Import from Thunderbird"


class SettingsDialog:
    def __init__(self, run=None):
        self._zenity = ZenityUI()
        self.run = run or self._zenity._run   # args -> CompletedProcess(returncode, stdout)

    # ------------------------------------------------------------------ zenity helpers

    @staticmethod
    def _esc(text: str) -> str:
        return ZenityUI._escape(text)

    def info(self, title: str, text: str) -> None:
        self.run(["--info", f"--title={title}", f"--text={self._esc(text)}", "--width=640"])

    def error(self, title: str, text: str) -> None:
        self.run(["--error", f"--title={title}", f"--text={self._esc(text)}", "--width=640"])

    def question(self, title: str, text: str, ok: str) -> bool:
        return self.run(["--question", f"--title={title}", f"--text={self._esc(text)}", "--width=560",
                         f"--ok-label={ok}", "--cancel-label=Cancel", "--default-cancel"]).returncode == 0

    def _list(self, title: str, text: str, columns: list[str], rows: list[list[str]], ok: str, cancel: str,
              extra: str | None = None, header: bool = True, width: int = 760, height: int = 480):
        """Returns ("ok", first column of the selected row) / ("extra", None) / ("cancel", None)."""
        args = ["--list", f"--title={title}", f"--text={self._esc(text)}", f"--width={width}",
                f"--height={height}", f"--ok-label={ok}", f"--cancel-label={cancel}"]
        args += [f"--extra-button={extra}"] if extra else []
        args += [f"--column={c}" for c in columns] + ["--hide-column=1", "--print-column=1"]
        args += [] if header else ["--hide-header"]
        for row in rows:
            args += row
        result = self.run(args)
        out = (result.stdout or "").strip()
        if result.returncode == 0:
            return "ok", out.split("|")[0] or None
        if extra and out == extra:
            return "extra", None
        return "cancel", None

    # ------------------------------------------------------------------ dialogs

    def main(self) -> int:
        cfg = config.load_config()
        report = tbimport.auto_import(cfg)
        if report:
            self.info("ics-open: calendars imported", "\n".join(report.lines(first=True)))
        while True:
            cfg = config.load_config()
            targets = build_targets(cfg, check_tokens=False, include_excluded=True)
            what, cal_id = self._calendars(cfg, targets)
            if what == "cancel":
                return 0
            if what == "extra":
                self._import()
            elif cal_id:
                self._edit(cal_id)

    @staticmethod
    def _status(t) -> str:
        if t.excluded:
            return "excluded"
        if not t.available:
            return t.problem
        return "no longer in Thunderbird" if t.tb_missing else "in use"

    def _calendars(self, cfg: dict, targets):
        text = ("Select a calendar and click Edit (or double-click it).\n"
                "★ = preselected for new events.   Google accounts: ics-open auth add / list (terminal).")
        if not targets:
            text += ("\n\nNo calendars yet. Import them from Thunderbird, or add Google calendars in a "
                     "terminal: ics-open calendars discover")
        rows = [[t.cal_id, f"{colors.emoji(t.color)} {t.name}{'  ★' if t.default else ''}".strip(),
                 t.alias, t.account or "?", self._status(t)] for t in targets]
        return self._list("ics-open: calendars", text,
                          ["id", "Calendar", "Thunderbird name", "Account", "Status"], rows,
                          ok="Edit…", cancel="Close", extra=IMPORT_BUTTON)

    def _import(self) -> None:
        cfg = config.load_config()
        try:
            report = tbimport.import_thunderbird(cfg)
        except tbimport.ImportFailed as e:
            self.error("ics-open: import from Thunderbird", str(e))
            return
        config.save_config(cfg)
        lines = report.lines()
        if report.need_auth:
            lines.append("\nAuthorize accounts in a terminal; the browser opens for the Google sign-in.")
        self.info("ics-open: import from Thunderbird", "\n".join(lines))

    def _edit(self, cal_id: str) -> None:
        while True:
            cfg = config.load_config()
            t = next((x for x in build_targets(cfg, check_tokens=False, include_excluded=True)
                      if x.cal_id == cal_id), None)
            entry = find_entry(cfg, cal_id)
            if t is None or entry is None:
                return
            tb, google = entry.get("thunderbird") or {}, entry.get("google") or {}
            source = "Thunderbird" if tb.get("name") else "Google"
            fallback_name = tb.get("name") or google.get("name") or cal_id
            fallback_color = colors.normalize(tb.get("color")) or colors.normalize(google.get("color"))
            configured_default = str(cfg.get("default_calendar", "")).lower() == cal_id.lower()

            actions = [("rename", f"Rename…   (shown as '{t.name}')")]
            if entry.get("name"):
                actions.append(("name-reset", f"Use the {source} name '{fallback_name}'"))
            actions.append(("color", "Change colour…"))
            if entry.get("color"):
                actions.append(("color-reset", f"Use the {'Thunderbird' if tb.get('color') else 'Google'} colour"
                                if fallback_color else "Remove own colour"))
            if t.excluded:
                actions.append(("include", "Include: search and offer it again"))
            else:
                actions.append(("exclude", "Exclude: do not search or offer it"))
                actions.append(("default-clear", "Stop preselecting it for new events") if configured_default
                               else ("default", "Preselect for new events"))
            actions.append(("remove", "Remove from ics-open…"))

            details = [f"{colors.emoji(t.color)} {t.name}".strip(), "",
                       f"Google calendar id:  {t.cal_id}", f"Account:  {t.account or 'unknown'}"]
            if tb.get("name"):
                details.append(f"Thunderbird name:  {tb['name']}"
                               + ("   (no longer in Thunderbird)" if t.tb_missing else ""))
            if google.get("name"):
                details.append(f"Google name:  {google['name']}")
            details.append(f"Colour:  {t.color or 'none'}" + ("   (own)" if entry.get("color") else ""))
            details.append(f"Status:  {self._status(t)}" + ("   ★ preselected" if t.default else ""))

            what, key = self._list(f"ics-open: {t.name}", "\n".join(details), ["key", "Action"],
                                   [list(a) for a in actions], ok="Apply", cancel="Back",
                                   header=False, width=560, height=440)
            if what != "ok" or not key:
                return
            try:
                if not self._apply(cfg, t, key, fallback_name):
                    return
            except TargetError as e:
                self.error("ics-open", str(e))

    def _apply(self, cfg: dict, t, key: str, fallback_name: str) -> bool:
        """Run one action; False when the calendar is gone (back to the list)."""
        if key == "rename":
            result = self.run(["--entry", f"--title=Rename '{t.name}'", "--width=480",
                               f"--text={self._esc(f'Name shown by ics-open. Leave empty to use {fallback_name!r}.')}",
                               f"--entry-text={t.name}"])
            if result.returncode == 0:
                manage.set_name(cfg, t, (result.stdout or "").strip() or None)
        elif key == "name-reset":
            manage.set_name(cfg, t, None)
        elif key == "color":
            args = ["--color-selection", f"--title=Colour of '{t.name}'", "--show-palette"]
            args += [f"--color={t.color}"] if t.color else []
            result = self.run(args)
            if result.returncode == 0 and (result.stdout or "").strip():
                manage.set_color(cfg, t, result.stdout.strip())
        elif key == "color-reset":
            manage.set_color(cfg, t, None)
        elif key in ("exclude", "include"):
            manage.set_excluded(cfg, t, key == "exclude")
        elif key == "default":
            manage.set_default(cfg, t)
        elif key == "default-clear":
            manage.clear_default(cfg)
        elif key == "remove":
            note = ("\n\nIt stays in Thunderbird, but importing from Thunderbird will not add it again. "
                    "To keep it without using it, choose Exclude instead.") \
                if t.source == "thunderbird" and not t.tb_missing else ""
            if self.question("ics-open: remove calendar", f"Remove '{t.name}' from ics-open?{note}", "Remove"):
                manage.remove_calendar(cfg, t)
                return False
        return True


def run_settings() -> int:
    if not shutil.which("zenity"):
        raise SystemExit("zenity not found (sudo apt install zenity); use: ics-open calendars --help")
    try:
        return SettingsDialog().main()
    except subprocess.SubprocessError as e:
        raise SystemExit(f"zenity failed: {e}")
