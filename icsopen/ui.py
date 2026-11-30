"""User interaction: terminal prompts or zenity dialogs."""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import sys
from typing import NamedTuple

from . import colors


class Choice(NamedTuple):
    key: str
    label: str            # name shown by ics-open
    account: str = ""
    alias: str = ""       # Thunderbird name, when different
    color: str = ""


_SNAP_LEAKED = ("GSETTINGS_SCHEMA_DIR", "GTK_PATH", "GTK_EXE_PREFIX", "GTK_IM_MODULE_FILE",
                "GIO_MODULE_DIR", "GDK_PIXBUF_MODULE_FILE", "GDK_PIXBUF_MODULEDIR", "LOCPATH")


def desktop_env() -> dict:
    """Environment for desktop helpers. A terminal inside a snapped app (e.g. the VS Code snap)
    leaks GTK/GIO/locale variables pointing into the snap, and zenity aborts on them (GSettings
    schema errors). Restore VS Code's saved originals and drop whatever still points into a snap.
    Done whether or not SNAP is set: not every such terminal exports it."""
    env = dict(os.environ)
    for key, value in list(env.items()):
        if key.endswith("_VSCODE_SNAP_ORIG"):
            original = key[: -len("_VSCODE_SNAP_ORIG")]
            if value:
                env[original] = value
            else:
                env.pop(original, None)
    for key in _SNAP_LEAKED:
        if "/snap/" in env.get(key, ""):
            env.pop(key)
    for key, fallback in (("XDG_DATA_DIRS", "/usr/local/share:/usr/share"), ("XDG_CONFIG_DIRS", "/etc/xdg")):
        if key in env:
            kept = [p for p in env[key].split(":") if p and "/snap/" not in p]
            env[key] = ":".join(kept) or fallback
    return env


class CliUI:
    gui = False

    def __init__(self, interactive: bool | None = None):
        self.interactive = sys.stdin.isatty() if interactive is None else interactive

    def note(self, message: str) -> None:
        print(message)

    def warn(self, message: str) -> None:
        print(f"Warning: {message}", file=sys.stderr)

    def info(self, title: str, text: str) -> None:
        print(f"\n{title}\n{'-' * min(len(title), 78)}\n{text}\n")

    def error(self, title: str, text: str) -> None:
        print(f"Error: {title}\n{text}", file=sys.stderr)

    def _ask(self, prompt: str) -> str | None:
        try:
            return input(prompt).strip()
        except EOFError:
            print()
            return None

    def confirm(self, title: str, text: str, default: bool) -> bool:
        print(f"\n{text}\n")
        if not self.interactive:
            print(f"{title} -> not confirmed (no terminal to ask; use --yes / --yes-cancel / "
                  f"--overwrite-older)", file=sys.stderr)
            return False
        hint = "Y/n" if default else "y/N"
        while True:
            answer = self._ask(f"{title} [{hint}] ")
            if answer is None:
                return False
            if not answer:
                return default
            if answer.lower() in ("y", "yes"):
                return True
            if answer.lower() in ("n", "no"):
                return False

    @staticmethod
    def _pick(options: list[Choice], answer: str) -> Choice | None:
        if answer.isdigit():
            no = int(answer)
            return options[no - 1] if 1 <= no <= len(options) else None
        low = answer.lower()
        exact = [c for c in options if low in (c.label.lower(), c.alias.lower())]
        if len(exact) == 1:
            return exact[0]
        prefix = [c for c in options if c.label.lower().startswith(low) or c.alias.lower().startswith(low)]
        return prefix[0] if len(prefix) == 1 else None

    def choose(self, title: str, text: str, options: list[Choice], default: str) -> str | None:
        print(f"\n{title}\n{'-' * min(len(title), 78)}\n{text}")
        ansi = sys.stdout.isatty()
        width = max(len(c.label) for c in options)
        acc_width = max(len(c.account) for c in options)
        default_no = 1
        for no, c in enumerate(options, 1):
            mark = "*" if c.key == default else " "
            if c.key == default:
                default_no = no
            alias = f"  (Thunderbird: {c.alias})" if c.alias else ""
            print(f" {mark}{no:>2}) {colors.swatch(c.color, ansi)} {c.label:<{width}}  "
                  f"{c.account:<{acc_width}}{alias}".rstrip())
        if not self.interactive:
            print("No calendar chosen: no terminal to ask (use --target NAME).", file=sys.stderr)
            return None
        while True:
            answer = self._ask(f"Calendar number or name [{default_no}; 0 = skip]: ")
            if answer is None or answer == "0":
                return None
            if not answer:
                return default
            picked = self._pick(options, answer)
            if picked:
                return picked.key
            print(f"  {answer!r}: no such calendar (or more than one matches)")

    def finish(self, proc) -> None:
        if proc.errors:
            print(f"\n{len(proc.errors)} error(s); see messages above.", file=sys.stderr)


class ZenityUI:
    gui = True
    WIDTH = "680"

    def __init__(self):
        self.notes: list[str] = []
        self.warnings: list[str] = []
        self._pending: list[str] = []

    @staticmethod
    def _escape(text: str) -> str:
        # zenity interprets Pango markup and backslash escapes (g_strcompress)
        return html.escape(text, quote=False).replace("\\", "\\\\")

    def _text(self, text: str) -> str:
        if self._pending:
            text += "\n\n" + "\n".join("⚠ " + w for w in self._pending)
            self._pending = []
        return self._escape(text)

    def _run(self, args: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(["zenity", *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, env=desktop_env())

    def note(self, message: str) -> None:
        self.notes.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)
        self._pending.append(message)

    def info(self, title: str, text: str) -> None:
        self._run(["--info", f"--title={title}", f"--text={self._text(text)}", f"--width={self.WIDTH}"])

    def error(self, title: str, text: str) -> None:
        self._run(["--error", f"--title={title}", f"--text={self._text(text)}", f"--width={self.WIDTH}"])

    def confirm(self, title: str, text: str, default: bool) -> bool:
        args = ["--question", f"--title={title}", f"--text={self._text(text)}", f"--width={self.WIDTH}",
                "--ok-label=Yes", "--cancel-label=No"]
        if not default:
            args.append("--default-cancel")
        return self._run(args).returncode == 0

    def choose(self, title: str, text: str, options: list[Choice], default: str) -> str | None:
        with_alias = any(c.alias for c in options)
        args = ["--list", "--radiolist", f"--title={title}", f"--text={self._text(text)}",
                f"--width={self.WIDTH}", "--height=560", "--ok-label=Add", "--cancel-label=Skip",
                "--column=Use", "--column=id", "--column=Calendar"]
        args += ["--column=Thunderbird name"] if with_alias else []
        args += ["--column=Account", "--hide-column=2", "--print-column=2"]
        for c in options:
            label = f"{colors.emoji(c.color)} {c.label}".strip()
            args += ["TRUE" if c.key == default else "FALSE", c.key, label]
            args += [c.alias] if with_alias else []
            args += [c.account]
        result = self._run(args)
        if result.returncode != 0:
            return None
        value = result.stdout.strip().split("|")[0]
        return value or None

    def _notify(self, title: str, body: str) -> bool:
        if not shutil.which("notify-send"):
            return False
        return subprocess.run(["notify-send", "--app-name=ics-open", "--icon=x-office-calendar",
                               title, body], stderr=subprocess.DEVNULL, env=desktop_env()).returncode == 0

    def finish(self, proc) -> None:
        lines = list(proc.outcomes)
        extra = [f"⚠ {w}" for w in self._pending]
        self._pending = []
        if proc.errors:
            self.error("ics-open: errors", "\n".join(proc.errors + [""] + lines + extra))
        elif proc.changes and not extra:
            done = [l[len("Done: "):] for l in lines if l.startswith("Done: ")]
            if not self._notify("Calendar updated", "\n".join(done)):
                self.info("ics-open", "\n".join(lines))
        elif lines or extra:
            self.info("ics-open", "\n".join(lines + extra))


def pick_ui(gui: bool, cli: bool):
    has_zenity = shutil.which("zenity") is not None
    if gui:
        if not has_zenity:
            raise SystemExit("zenity not found (sudo apt install zenity)")
        return ZenityUI()
    if cli or sys.stdin.isatty():
        return CliUI()
    if has_zenity and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return ZenityUI()
    return CliUI()
