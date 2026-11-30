"""Paths, user configuration, private file writing and the activity log."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

APP = "ics-open"


def config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP


def state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / APP


def client_file() -> Path:
    return config_dir() / "client_secret.json"


def tokens_dir() -> Path:
    return config_dir() / "tokens"


def config_file() -> Path:
    return config_dir() / "config.json"


def ensure_private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)


def write_private(path: Path, data: str) -> None:
    """Atomically write a file readable only by the user."""
    ensure_private_dir(path.parent)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(data)
    os.replace(tmp, path)


def load_config() -> dict:
    """~/.config/ics-open/config.json, maintained by `ics-open calendars …` / `ics-open config …`:
    {
      "calendars": [<entry>, …],                 # see targets.py for the entry format
      "default_calendar": "<calendar id>",
      "thunderbird_import": {"profile": …, "date": …, "seen": [<calendar ids>]},
      "thunderbird_profile": "/path/to/profile",
      "display_timezone": "Europe/Warsaw"
    }
    """
    path = config_file()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SystemExit(f"Cannot read {path}: {e}")
    return data if isinstance(data, dict) else {}


def save_config(cfg: dict) -> None:
    cleaned = {k: v for k, v in cfg.items() if v not in (None, "", [], {})}
    write_private(config_file(), json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n")


def load_state() -> dict:
    try:
        return json.loads((state_dir() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**values) -> None:
    state = load_state()
    state.update(values)
    try:
        write_private(state_dir() / "state.json", json.dumps(state, indent=2))
    except OSError:
        pass


def log(message: str) -> None:
    try:
        ensure_private_dir(state_dir())
        path = state_dir() / "ics-open.log"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now().isoformat(timespec='seconds')} {message}\n")
    except OSError:
        pass
