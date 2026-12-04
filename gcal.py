"""Google Calendar: sign-in, the token file, and free/busy lookups."""
import json
import logging
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlencode

import requests

import logic

log = logging.getLogger("enactus.gcal")

SCOPE = "https://www.googleapis.com/auth/calendar.freebusy"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tokens.json")  # {slack_user_id: refresh_token}; never stored in the Sheet
REFRESH_SECONDS = 600
_lock = threading.Lock()
_last = {}  # (poll_id, user_id) -> time.monotonic() of the last successful lookup


def _client():
    return {"client_id": os.environ["GOOGLE_OAUTH_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_OAUTH_CLIENT_SECRET"]}


def _redirect_uri():
    return os.environ["PUBLIC_URL"].rstrip("/") + "/gcal/callback"


def _load():
    try:
        with open(TOKENS_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save(tokens):
    # Write beside the real file, then swap: a crash mid-write cannot corrupt every token.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(TOKENS_FILE)))
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(tokens, f)
        try:
            os.chmod(tmp, 0o600)  # owner only; a no-op on Windows
        except OSError:
            pass
        os.replace(tmp, TOKENS_FILE)
    except BaseException:
        os.unlink(tmp)
        raise


def auth_url(state):
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({
        "client_id": _client()["client_id"], "redirect_uri": _redirect_uri(),
        "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state})


def connect(user_id, code):
    res = requests.post(TOKEN_URL, timeout=10, data={
        **_client(), "code": code, "redirect_uri": _redirect_uri(),
        "grant_type": "authorization_code"})
    res.raise_for_status()
    refresh_token = res.json()["refresh_token"]
    with _lock:
        tokens = _load()
        tokens[user_id] = refresh_token
        _save(tokens)


def connected():
    return set(_load())


def disconnect(user_id):
    with _lock:
        tokens = _load()
        token = tokens.pop(user_id, None)
        if token is not None:
            _save(tokens)
    if token:
        try:  # best effort: also withdraw the bot's access at Google
            requests.post("https://oauth2.googleapis.com/revoke", data={"token": token}, timeout=10)
        except requests.RequestException:
            log.error("revoking token failed")  # no traceback: it could echo the token URL
    return token is not None


def _parse(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def busy(user_id, start, end):
    refresh_token = _load()[user_id]
    res = requests.post(TOKEN_URL, timeout=10, data={
        **_client(), "refresh_token": refresh_token, "grant_type": "refresh_token"})
    if res.status_code == 400 and res.json().get("error") == "invalid_grant":
        with _lock:  # the member revoked access (or it expired): let them reconnect
            tokens = _load()
            if tokens.pop(user_id, None) is not None:
                _save(tokens)
    res.raise_for_status()
    res = requests.post(
        "https://www.googleapis.com/calendar/v3/freeBusy", timeout=10,
        headers={"Authorization": "Bearer " + res.json()["access_token"]},
        json={"timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": "primary"}]})
    res.raise_for_status()
    return [(_parse(b["start"]), _parse(b["end"])) for b in next(iter(res.json()["calendars"].values()))["busy"]]


def fill(store, poll, user_id, name, tz, overwrite_manual=False, current=None):
    slots = logic.poll_slots(poll["start_date"], poll["end_date"], poll["day_start"], poll["day_end"])
    start = datetime.fromisoformat(slots[0]).replace(tzinfo=tz)
    end = datetime.fromisoformat(slots[-1]).replace(tzinfo=tz) + timedelta(minutes=logic.SLOT_MINUTES)
    free = ",".join(logic.free_slots(slots, busy(user_id, start, end), tz))
    if not (current and current["slots"] == free):
        store.upsert("Availability", ("poll_id", "slack_user_id"), {
            "poll_id": poll["poll_id"], "slack_user_id": user_id, "name": name,
            "source": "calendar", "slots": free,
            "updated_at": datetime.now(tz).isoformat(timespec="seconds")},
            skip_if=None if overwrite_manual else (lambda rec: rec.get("source") == "manual"))
    _last[(poll["poll_id"], user_id)] = time.monotonic()


def refresh(store, poll, tz):
    stale = []
    linked = connected()
    for user_id, row in store.availability(poll["poll_id"]).items():
        if row["source"] != "calendar" or user_id not in linked:
            continue
        seen = _last.get((poll["poll_id"], user_id))
        if seen is not None and time.monotonic() - seen < REFRESH_SECONDS:
            continue
        try:
            fill(store, poll, user_id, row["name"], tz, current=row)
        except Exception as e:
            log.error("calendar lookup for %s failed: %s", user_id, type(e).__name__)
            stale.append(row["name"])
    return stale
