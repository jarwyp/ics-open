"""Google Calendar API v3 calls used by ics-open."""

from __future__ import annotations

import time
from datetime import datetime
from urllib.parse import quote

from zoneinfo import ZoneInfo

from . import net, oauth

BASE = "https://www.googleapis.com/calendar/v3"
UTC = ZoneInfo("UTC")


class GoogleError(Exception):
    def __init__(self, status: int, message: str, reason: str = ""):
        self.status = status
        self.reason = reason
        super().__init__(f"Google Calendar error {status}: {message}")

    @classmethod
    def from_http(cls, e: net.HttpError) -> "GoogleError":
        message = e.message
        if e.reason == "accessNotConfigured" or "has not been used in project" in message:
            message = "the Google Calendar API is not enabled in your Google Cloud project. " + message
        return cls(e.status, message, e.reason)


class CalendarAPI:
    def __init__(self, account: str, token_getter=oauth.get_access_token):
        self.account = account
        self._token = token_getter

    def _call(self, method: str, path: str, params=None, body=None):
        force = False
        for attempt in range(3):
            token = self._token(self.account, force_refresh=force)
            try:
                return net.request(method, BASE + path, params=params, json_body=body,
                                   headers={"Authorization": f"Bearer {token}"})
            except net.HttpError as e:
                if e.status == 401 and not force:
                    force = True
                    continue
                if e.status in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise GoogleError.from_http(e) from None
        raise GoogleError(0, "request failed after retries")

    @staticmethod
    def _events(cal_id: str, event_id: str = "") -> str:
        path = f"/calendars/{quote(cal_id, safe='')}/events"
        return path + (f"/{quote(event_id, safe='')}" if event_id else "")

    def list_calendars(self, min_role: str = "writer") -> list[dict]:
        """Calendars in the account's list (needs the calendarlist.readonly permission)."""
        items, page = [], None
        while True:
            params = {"minAccessRole": min_role, "maxResults": 250, "showHidden": "true"}
            if page:
                params["pageToken"] = page
            result = self._call("GET", "/users/me/calendarList", params=params) or {}
            items.extend(result.get("items", []))
            page = result.get("nextPageToken")
            if not page:
                return items

    def calendar_info(self, cal_id: str) -> dict:
        """Name ('summary') and this account's 'accessRole' for a calendar (events permission only)."""
        result = self._call("GET", self._events(cal_id), params={"maxResults": 1}) or {}
        return {"summary": result.get("summary", ""), "accessRole": result.get("accessRole", ""),
                "timeZone": result.get("timeZone", "")}

    def find_by_uid(self, cal_id: str, uid: str) -> list[dict]:
        result = self._call("GET", self._events(cal_id),
                            params={"iCalUID": uid, "showDeleted": "true", "maxResults": 50})
        return (result or {}).get("items", [])

    def get(self, cal_id: str, event_id: str) -> dict | None:
        try:
            return self._call("GET", self._events(cal_id, event_id))
        except GoogleError as e:
            if e.status in (404, 410):
                return None
            raise

    def find_instance(self, cal_id: str, master_id: str, recurrence_id) -> dict | None:
        if isinstance(recurrence_id, datetime):
            utc = recurrence_id.astimezone(UTC)
            original, suffix = utc.strftime("%Y-%m-%dT%H:%M:%SZ"), utc.strftime("%Y%m%dT%H%M%SZ")
        else:
            original, suffix = recurrence_id.isoformat(), recurrence_id.strftime("%Y%m%d")
        try:
            result = self._call("GET", self._events(cal_id, master_id) + "/instances",
                                params={"originalStart": original, "showDeleted": "true",
                                        "maxResults": 5})
            items = (result or {}).get("items", [])
        except GoogleError as e:
            if e.status not in (400, 404):
                raise
            items = []
        if items:
            return items[0]
        return self.get(cal_id, f"{master_id}_{suffix}")

    def import_event(self, cal_id: str, body: dict) -> dict:
        return self._call("POST", self._events(cal_id) + "/import", body=body)

    def patch(self, cal_id: str, event_id: str, body: dict) -> dict:
        return self._call("PATCH", self._events(cal_id, event_id),
                          params={"sendUpdates": "none"}, body=body)

    def delete(self, cal_id: str, event_id: str) -> bool:
        try:
            self._call("DELETE", self._events(cal_id, event_id), params={"sendUpdates": "none"})
            return True
        except GoogleError as e:
            if e.status in (404, 410):
                return False
            raise
