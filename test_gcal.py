import json
from datetime import datetime, timezone
from unittest import mock
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
import requests

import gcal

TZ = ZoneInfo("America/New_York")
POLL = {"poll_id": "po_1", "name": "Tabling", "start_date": "2026-11-16", "end_date": "2026-11-16",
        "day_start": "09:00", "day_end": "11:00"}


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    gcal._last.clear()
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "csecret")
    monkeypatch.setenv("PUBLIC_URL", "https://bot.example.org/")
    monkeypatch.setattr(gcal, "TOKENS_FILE", str(tmp_path / "tokens.json"))


def resp(payload, status=200):
    r = mock.Mock()
    r.status_code = status
    r.json.return_value = payload
    if status >= 400:
        r.raise_for_status.side_effect = requests.HTTPError("bad")
    else:
        r.raise_for_status.return_value = None
    return r


def store_tokens(**tokens):
    with open(gcal.TOKENS_FILE, "w") as f:
        json.dump(tokens, f)


def test_auth_url():
    url = urlparse(gcal.auth_url("U1:po_1:sig"))
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert url.netloc == "accounts.google.com"
    assert q["client_id"] == "cid"
    assert q["redirect_uri"] == "https://bot.example.org/gcal/callback"
    assert q["scope"] == "https://www.googleapis.com/auth/calendar.freebusy"
    assert q["access_type"] == "offline" and q["prompt"] == "consent"
    assert q["state"] == "U1:po_1:sig" and q["response_type"] == "code"


def test_connect_stores_token_per_user():
    with mock.patch("requests.post", return_value=resp({"refresh_token": "r1"})) as post:
        gcal.connect("U1", "code1")
        assert post.call_args.kwargs["data"]["code"] == "code1"
        assert post.call_args.kwargs["data"]["redirect_uri"] == "https://bot.example.org/gcal/callback"
    assert gcal.connected() == {"U1"}
    with mock.patch("requests.post", return_value=resp({"refresh_token": "r2"})):
        gcal.connect("U2", "code2")
    assert gcal.connected() == {"U1", "U2"}
    with open(gcal.TOKENS_FILE) as f:
        assert json.load(f) == {"U1": "r1", "U2": "r2"}


def test_connect_without_refresh_token_raises_and_stores_nothing():
    with mock.patch("requests.post", return_value=resp({"access_token": "a"})):
        with pytest.raises(Exception):
            gcal.connect("U1", "code")
    assert gcal.connected() == set()


def test_disconnect_removes_and_revokes():
    store_tokens(U1="r1", U2="r2")
    with mock.patch("requests.post") as post:
        assert gcal.disconnect("U1") is True
    assert post.call_args.args[0] == "https://oauth2.googleapis.com/revoke"
    assert post.call_args.kwargs["data"] == {"token": "r1"}
    assert "params" not in post.call_args.kwargs
    assert gcal.connected() == {"U2"}


def test_disconnect_unknown_user_does_not_revoke():
    store_tokens(U2="r2")
    with mock.patch("requests.post") as post:
        assert gcal.disconnect("U1") is False
    post.assert_not_called()
    assert gcal.connected() == {"U2"}


def test_disconnect_survives_revoke_failure():
    store_tokens(U1="r1")
    with mock.patch("requests.post", side_effect=requests.ConnectionError("down")):
        assert gcal.disconnect("U1") is True
    assert gcal.connected() == set()


def test_busy_calls_google_and_parses_stamps():
    store_tokens(U1="r1")
    calls = [resp({"access_token": "acc"}),
             resp({"calendars": {"primary": {"busy": [
                 {"start": "2026-11-16T14:00:00Z", "end": "2026-11-16T15:00:00+00:00"}]}}})]
    start = datetime(2026, 11, 16, 9, tzinfo=TZ)
    end = datetime(2026, 11, 16, 11, tzinfo=TZ)
    with mock.patch("requests.post", side_effect=calls) as post:
        out = gcal.busy("U1", start, end)
    token_call, busy_call = post.call_args_list
    assert token_call.kwargs["data"]["refresh_token"] == "r1"
    assert token_call.kwargs["data"]["grant_type"] == "refresh_token"
    assert busy_call.args[0] == "https://www.googleapis.com/calendar/v3/freeBusy"
    assert busy_call.kwargs["headers"] == {"Authorization": "Bearer acc"}
    assert busy_call.kwargs["json"]["items"] == [{"id": "primary"}]
    assert busy_call.kwargs["json"]["timeMin"] == start.isoformat()
    assert out == [(datetime(2026, 11, 16, 14, tzinfo=timezone.utc),
                    datetime(2026, 11, 16, 15, tzinfo=timezone.utc))]
    assert all(t.tzinfo for pair in out for t in pair)


class FakeStore:
    def __init__(self, rows=None):
        self.rows = rows or {}
        self.upserts = []

    def upsert(self, tab, key_cols, row, skip_if=None):
        existing = self.rows.get(row["slack_user_id"])
        if skip_if and existing and skip_if(existing):
            return
        self.upserts.append((tab, key_cols, row))
        self.rows[row["slack_user_id"]] = row

    def availability(self, poll_id):
        return self.rows


BUSY = [(datetime(2026, 11, 16, 14, tzinfo=timezone.utc), datetime(2026, 11, 16, 15, tzinfo=timezone.utc))]


def test_fill_writes_calendar_row_with_free_slots():
    store = FakeStore()
    with mock.patch.object(gcal, "busy", return_value=BUSY):
        gcal.fill(store, POLL, "U1", "Ana", TZ)
    [(tab, key, row)] = store.upserts
    assert tab == "Availability" and key == ("poll_id", "slack_user_id")
    assert row["source"] == "calendar" and row["name"] == "Ana" and row["poll_id"] == "po_1"
    assert row["slots"] == "2026-11-16T10:00,2026-11-16T10:30"


def test_refresh_only_touches_calendar_rows_and_reports_failures():
    store_tokens(U1="r", U2="r", U3="r")
    store = FakeStore({
        "U1": {"name": "Ana", "source": "calendar", "slots": "old1"},
        "U2": {"name": "Ben", "source": "manual", "slots": "mine"},
        "U3": {"name": "Cy", "source": "calendar", "slots": "old3"}})

    def fake_busy(uid, start, end):
        if uid == "U3":
            raise requests.ConnectionError("down")
        return BUSY

    with mock.patch.object(gcal, "busy", side_effect=fake_busy):
        stale = gcal.refresh(store, POLL, TZ)
    assert stale == ["Cy"]
    assert [u[2]["slack_user_id"] for u in store.upserts] == ["U1"]
    assert store.rows["U2"]["slots"] == "mine"
    assert store.rows["U3"]["slots"] == "old3"


def test_fill_never_overwrites_a_row_that_became_manual():
    store = FakeStore({"U1": {"name": "Ana", "source": "manual", "slots": "mine"}})
    with mock.patch.object(gcal, "busy", return_value=BUSY):
        gcal.fill(store, POLL, "U1", "Ana", TZ)
    assert store.upserts == [] and store.rows["U1"]["slots"] == "mine"
    with mock.patch.object(gcal, "busy", return_value=BUSY):
        gcal.fill(store, POLL, "U1", "Ana", TZ, overwrite_manual=True)
    assert store.rows["U1"]["source"] == "calendar"


def cal_store():
    return FakeStore({"U1": {"name": "Ana", "source": "calendar", "slots": "old"}})


def test_refresh_skips_recently_checked_members(monkeypatch):
    store_tokens(U1="r")
    clock = [1000.0]
    monkeypatch.setattr(gcal.time, "monotonic", lambda: clock[0])
    store = cal_store()
    with mock.patch.object(gcal, "busy", return_value=BUSY) as busy:
        gcal.refresh(store, POLL, TZ)
        clock[0] += gcal.REFRESH_SECONDS - 1
        gcal.refresh(store, POLL, TZ)
        assert busy.call_count == 1
        clock[0] += 2
        gcal.refresh(store, POLL, TZ)
        assert busy.call_count == 2


def test_fill_skips_the_write_when_slots_are_unchanged():
    store = FakeStore({"U1": {"name": "Ana", "source": "calendar",
                              "slots": "2026-11-16T10:00,2026-11-16T10:30"}})
    with mock.patch.object(gcal, "busy", return_value=BUSY):
        gcal.fill(store, POLL, "U1", "Ana", TZ, current=store.rows["U1"])
    assert store.upserts == []


def test_refresh_ignores_members_who_disconnected():
    store_tokens(U2="r")
    store = cal_store()
    with mock.patch.object(gcal, "busy", side_effect=AssertionError("no lookup")):
        assert gcal.refresh(store, POLL, TZ) == []
    assert store.rows["U1"]["slots"] == "old"


def test_busy_drops_a_revoked_token():
    store_tokens(U1="r1", U2="r2")
    bad = resp({"error": "invalid_grant"}, status=400)
    with mock.patch("requests.post", return_value=bad):
        with pytest.raises(requests.HTTPError):
            gcal.busy("U1", datetime(2026, 11, 16, 9, tzinfo=TZ), datetime(2026, 11, 16, 11, tzinfo=TZ))
    assert gcal.connected() == {"U2"}


def test_busy_keeps_the_token_on_other_failures():
    store_tokens(U1="r1")
    with mock.patch("requests.post", return_value=resp({"error": "server"}, status=500)):
        with pytest.raises(requests.HTTPError):
            gcal.busy("U1", datetime(2026, 11, 16, 9, tzinfo=TZ), datetime(2026, 11, 16, 11, tzinfo=TZ))
    assert gcal.connected() == {"U1"}


def test_busy_reads_the_only_calendar_whatever_its_key():
    store_tokens(U1="r1")
    calls = [resp({"access_token": "a"}),
             resp({"calendars": {"someone@example.org": {"busy": [
                 {"start": "2026-11-16T14:00:00Z", "end": "2026-11-16T15:00:00Z"}]}}})]
    with mock.patch("requests.post", side_effect=calls):
        out = gcal.busy("U1", datetime(2026, 11, 16, 9, tzinfo=TZ), datetime(2026, 11, 16, 11, tzinfo=TZ))
    assert len(out) == 1


def test_tokens_file_is_anchored_to_the_module_folder():
    import importlib
    import os
    fresh = importlib.reload(gcal)
    assert os.path.isabs(fresh.TOKENS_FILE)
    assert os.path.dirname(fresh.TOKENS_FILE) == os.path.dirname(os.path.abspath(fresh.__file__))
