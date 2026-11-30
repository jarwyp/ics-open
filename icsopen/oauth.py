"""Google OAuth for an installed ("Desktop app") client: loopback + PKCE, token storage."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import re
import secrets
import sys
import time
import urllib.parse
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from . import config, net

CAL_SCOPE = "https://www.googleapis.com/auth/calendar.events"                    # required
LIST_SCOPE = "https://www.googleapis.com/auth/calendar.calendarlist.readonly"    # optional: discover
SCOPES = ["openid", "email", CAL_SCOPE, LIST_SCOPE]
AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
REVOKE_URI = "https://oauth2.googleapis.com/revoke"


class AuthError(Exception):
    pass


class ReauthRequired(AuthError):
    def __init__(self, email: str, reason: str):
        self.email = email
        self.reason = reason
        super().__init__(f"Google account {email} needs re-authorization ({reason}). "
                         f"Run: ics-open auth reauth {email}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- client


def load_client() -> dict:
    path = config.client_file()
    if not path.exists():
        raise AuthError("Google OAuth client is not configured. "
                        "Run: ics-open auth set-client /path/to/client_secret_….json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        client = data["installed"]
        client["client_id"], client["client_secret"]
    except (OSError, ValueError, KeyError) as e:
        raise AuthError(f"Invalid OAuth client file {path}: {e}") from None
    return client


def set_client(source: Path) -> dict:
    try:
        data = json.loads(Path(source).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise AuthError(f"Cannot read {source}: {e}") from None
    if "installed" not in data:
        if "web" in data:
            raise AuthError("This is a 'Web application' client. Create an OAuth client of type "
                            "'Desktop app' in Google Cloud Console and download its JSON.")
        raise AuthError("Not a Google OAuth client file (no 'installed' section).")
    client = data["installed"]
    if not client.get("client_id") or not client.get("client_secret"):
        raise AuthError("The client file has no client_id/client_secret.")
    config.write_private(config.client_file(), json.dumps(data, indent=2))
    return client


# --------------------------------------------------------------------------- token store


def _token_file(email: str) -> Path:
    email = email.strip().lower()
    if not re.fullmatch(r"[^/\\\s]+@[^/\\\s]+", email):
        raise AuthError(f"Invalid account e-mail: {email!r}")
    return config.tokens_dir() / f"{email}.json"


def load_token(email: str) -> dict | None:
    path = _token_file(email)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def save_token(record: dict) -> None:
    config.write_private(_token_file(record["email"]), json.dumps(record, indent=2))


def has_scope(email: str, scope: str) -> bool:
    record = load_token(email) or {}
    return scope in record.get("scope", "").split()


def list_accounts() -> list[dict]:
    accounts = []
    directory = config.tokens_dir()
    if not directory.exists():
        return accounts
    for path in sorted(directory.glob("*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            record.setdefault("email", path.stem)
        except (OSError, ValueError):
            record = {"email": path.stem, "error": "unreadable token file"}
        record["file"] = str(path)
        accounts.append(record)
    return accounts


# --------------------------------------------------------------------------- browser flow


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt_claims(token: str) -> dict:
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    timeout = 10

    def do_GET(self):  # noqa: N802
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if "code" not in query and "error" not in query:
            self.send_response(404)
            self.end_headers()
            return
        self.server.result = {k: v[0] for k, v in query.items()}
        title = "Authorization received" if "code" in query else "Authorization failed"
        body = (f"<!doctype html><html><body style='font-family:sans-serif;margin:3em'>"
                f"<h2>ics-open: {title}</h2><p>You can close this tab and return to the terminal.</p>"
                f"</body></html>").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _CallbackServer(http.server.HTTPServer):
    result = None

    def handle_error(self, request, client_address):
        pass  # e.g. browser pre-connects that time out


def interactive_login(login_hint: str | None = None, open_browser: bool = True,
                      timeout: int = 300, out=sys.stderr) -> dict:
    """Run the browser sign-in and store the resulting token. Returns the token record."""
    client = load_client()
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = secrets.token_urlsafe(24)

    server = _CallbackServer(("127.0.0.1", 0), _CallbackHandler)
    server.timeout = 1
    redirect_uri = f"http://127.0.0.1:{server.server_address[1]}/"
    params = {
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "access_type": "offline",
        "prompt": "consent" if login_hint else "select_account consent",
    }
    if login_hint:
        params["login_hint"] = login_hint
    url = client.get("auth_uri", AUTH_URI) + "?" + urllib.parse.urlencode(params)

    print("Sign in with Google in your browser. If it does not open, visit:\n\n  " + url + "\n",
          file=out)
    print("On the 'Google hasn't verified this app' page choose Advanced → Go to … (unsafe), "
          "then allow calendar access.", file=out)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    deadline = time.monotonic() + timeout
    try:
        while server.result is None and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()

    result = server.result
    if result is None:
        raise AuthError("Timed out waiting for the Google sign-in to finish.")
    if result.get("state") != state:
        raise AuthError("OAuth state mismatch; aborting.")
    if "error" in result:
        hint = ""
        if result["error"] == "access_denied":
            hint = (" If Google showed 'Access blocked', add this account as a test user "
                    "(Google Auth Platform → Audience) or publish the app.")
        raise AuthError(f"Google sign-in failed: {result['error']}.{hint}")

    try:
        token = net.request("POST", client.get("token_uri", TOKEN_URI), form={
            "code": result["code"],
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        })
    except net.HttpError as e:
        raise AuthError(f"Token exchange failed: {e.message}") from None

    if CAL_SCOPE not in set(token.get("scope", "").split()):
        raise AuthError("Calendar access was not granted (the calendar checkbox on the consent "
                        "screen must be ticked). Nothing was saved. Run the command again; Google "
                        "will mention that the app already has some access (your e-mail address), "
                        "which is expected. Just tick the calendar checkbox this time.")
    if not token.get("refresh_token"):
        raise AuthError("Google returned no refresh token. Remove the app at "
                        "https://myaccount.google.com/permissions and try again.")
    email = _jwt_claims(token.get("id_token", "")).get("email", "").lower()
    if not email:
        raise AuthError("Could not determine the account e-mail from Google's response.")
    now = time.time()
    record = {
        "email": email,
        "client_id": client["client_id"],
        "refresh_token": token["refresh_token"],
        "access_token": token.get("access_token", ""),
        "expires_at": now + int(token.get("expires_in", 3600)),
        "scope": token.get("scope", ""),
        "created": _now_iso(),
        "updated": _now_iso(),
    }
    save_token(record)
    return record


# --------------------------------------------------------------------------- tokens in use


def get_access_token(email: str, force_refresh: bool = False) -> str:
    record = load_token(email)
    if record is None:
        raise AuthError(f"Google account {email} is not authorized. Run: ics-open auth add --email {email}")
    client = load_client()
    if record.get("client_id") != client["client_id"]:
        raise ReauthRequired(email, "token belongs to a different OAuth client")
    if CAL_SCOPE not in record.get("scope", "").split():
        raise ReauthRequired(email, "calendar permission is not granted")
    if (not force_refresh and record.get("access_token")
            and record.get("expires_at", 0) > time.time() + 60):
        return record["access_token"]
    try:
        token = net.request("POST", client.get("token_uri", TOKEN_URI), form={
            "client_id": client["client_id"],
            "client_secret": client["client_secret"],
            "refresh_token": record["refresh_token"],
            "grant_type": "refresh_token",
        })
    except net.HttpError as e:
        if e.error_code == "invalid_grant":
            raise ReauthRequired(email, "token expired or revoked; apps in 'Testing' status "
                                        "get tokens that expire after 7 days") from None
        if e.error_code in ("invalid_client", "unauthorized_client"):
            raise AuthError(f"Google rejected the OAuth client ({e.error_code}). "
                            "Check it with: ics-open auth set-client FILE") from None
        raise AuthError(f"Token refresh failed for {email}: {e.message}") from None
    record["access_token"] = token["access_token"]
    record["expires_at"] = time.time() + int(token.get("expires_in", 3600))
    if token.get("refresh_token"):
        record["refresh_token"] = token["refresh_token"]
    if token.get("scope"):  # permissions can be withdrawn individually in the Google account
        record["scope"] = token["scope"]
    record["updated"] = _now_iso()
    save_token(record)
    if CAL_SCOPE not in record.get("scope", "").split():
        raise ReauthRequired(email, "calendar permission was withdrawn in the Google account")
    return record["access_token"]


def check(email: str) -> tuple[bool, str]:
    try:
        get_access_token(email, force_refresh=True)
        return True, "OK"
    except AuthError as e:
        return False, str(e)


def remove(email: str, revoke: bool = True) -> list[str]:
    messages = []
    record = load_token(email)
    path = _token_file(email)
    if record is None and not path.exists():
        raise AuthError(f"No stored authorization for {email}.")
    if revoke and record and record.get("refresh_token"):
        try:
            net.request("POST", REVOKE_URI, form={"token": record["refresh_token"]})
            messages.append("Access revoked at Google.")
        except net.HttpError as e:
            messages.append(f"Google did not revoke the token ({e.message}); it may already be invalid.")
        except OSError as e:
            messages.append(f"Could not reach Google to revoke the token ({e}); "
                            "remove access manually at https://myaccount.google.com/permissions")
    path.unlink(missing_ok=True)
    messages.append(f"Deleted {path}.")
    return messages
