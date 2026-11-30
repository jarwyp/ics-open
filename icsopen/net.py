"""Tiny JSON-over-HTTPS helper on top of urllib."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

USER_AGENT = f"ics-open/{__version__}"
TIMEOUT = 30


class HttpError(Exception):
    def __init__(self, status: int, payload, text: str):
        self.status = status
        self.payload = payload if isinstance(payload, dict) else {}
        self.text = text
        super().__init__(f"HTTP {status}: {self.message}")

    @property
    def message(self) -> str:
        err = self.payload.get("error")
        if isinstance(err, dict):
            return err.get("message") or json.dumps(err)
        if isinstance(err, str):
            desc = self.payload.get("error_description", "")
            return f"{err}: {desc}" if desc else err
        return (self.text or "").strip()[:300]

    @property
    def error_code(self) -> str:
        err = self.payload.get("error")
        return err if isinstance(err, str) else ""

    @property
    def reason(self) -> str:
        err = self.payload.get("error")
        if isinstance(err, dict):
            errors = err.get("errors") or [{}]
            return errors[0].get("reason", "") or err.get("status", "")
        return ""


def request(method: str, url: str, *, params=None, json_body=None, form=None, headers=None,
            timeout: int = TIMEOUT):
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params, doseq=True)
    data = None
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("ascii")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            payload = json.loads(text)
        except ValueError:
            payload = None
        raise HttpError(e.code, payload, text) from None
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))
