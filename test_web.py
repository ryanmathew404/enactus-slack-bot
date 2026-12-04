import time

import logic
from web import create_app

POLL = {"poll_id": "po_1", "name": "Tabling", "start_date": "2026-11-16", "end_date": "2026-11-16",
        "day_start": "09:00", "day_end": "10:00"}


class FakeStore:
    def __init__(self):
        self.avail = {}

    def find(self, tab, col, value):
        return POLL if value == POLL["poll_id"] else None

    def availability(self, poll_id):
        return {uid: {**row, "slot_list": [s for s in row["slots"].split(",") if s]}
                for (pid, uid), row in self.avail.items() if pid == poll_id}

    def upsert(self, tab, key_cols, row):
        self.avail[(row["poll_id"], row["slack_user_id"])] = row


def make():
    store = FakeStore()
    return store, create_app(store, "secret", lambda uid: {"U1": "Ana", "U2": "Ben"}[uid]).test_client()


def url(uid="U1", poll="po_1", sig=None):
    return f"/api/grid/{poll}?u={uid}&sig={sig or logic.sign('secret', uid, poll)}"


def test_rejects_a_missing_or_wrong_signature():
    _, client = make()
    assert client.get("/api/grid/po_1?u=U1").status_code == 403
    assert client.get(url(sig="bad")).status_code == 403
    assert client.get("/grid/po_1?u=U1&sig=bad").status_code == 403


def test_rejects_a_signature_issued_to_someone_else():
    store, client = make()
    stolen = logic.sign("secret", "U1", "po_1")
    res = client.post(url(uid="U2", sig=stolen), json={"slots": ["2026-11-16T09:00"]})
    assert res.status_code == 403
    assert store.avail == {}


def test_unknown_poll_is_not_found():
    _, client = make()
    assert client.get(url(poll="po_missing")).status_code == 404


def test_save_then_load():
    store, client = make()
    assert client.post(url(), json={"slots": ["2026-11-16T09:30", "2026-11-16T09:00"]}).status_code == 200
    assert client.post(url(uid="U2"), json={"slots": ["2026-11-16T09:00"]}).status_code == 200
    assert store.avail[("po_1", "U1")]["source"] == "manual"

    data = client.get(url()).get_json()
    assert data["name"] == "Tabling"
    assert data["slots"] == ["2026-11-16T09:00", "2026-11-16T09:30"]
    assert data["mine"] == ["2026-11-16T09:00", "2026-11-16T09:30"]
    assert data["group"] == {"2026-11-16T09:00": ["Ana", "Ben"], "2026-11-16T09:30": ["Ana"]}


def test_saving_again_replaces_earlier_choices():
    _, client = make()
    client.post(url(), json={"slots": ["2026-11-16T09:00"]})
    client.post(url(), json={"slots": []})
    assert client.get(url()).get_json()["mine"] == []


def test_rejects_slots_outside_the_poll_and_bad_bodies():
    store, client = make()
    assert client.post(url(), json={"slots": ["2026-11-17T09:00"]}).status_code == 400
    assert client.post(url(), json={"slots": "2026-11-16T09:00"}).status_code == 400
    assert client.post(url(), json={"slots": [{"a": 1}]}).status_code == 400
    assert client.post(url(), data="not json").status_code == 400
    assert store.avail == {}


def test_reports_a_failed_save():
    store, client = make()

    def boom(*args):
        raise RuntimeError("sheet down")

    store.upsert = boom
    res = client.post(url(), json={"slots": []})
    assert res.status_code == 500
    assert res.get_json()["error"] == "Not saved, please try again."


class FakeGcal:
    def __init__(self, connected=(), fail=False, stale=()):
        self.users, self.fail, self.stale, self.calls = set(connected), fail, list(stale), []

    def connected(self):
        return self.users

    def refresh(self, store, poll, tz):
        return self.stale

    def auth_url(self, state):
        return "https://google.example/auth?state=" + state

    def connect(self, uid, code):
        self.calls.append(("connect", uid, code))
        if self.fail:
            raise RuntimeError("google down")

    def fill(self, store, poll, uid, name, tz, overwrite_manual=False):
        self.calls.append(("fill", uid, name, overwrite_manual))


def make_gcal(**kw):
    fake = FakeGcal(**kw)
    app = create_app(FakeStore(), "secret", lambda uid: {"U1": "Ana"}[uid], gcal=fake)
    return fake, app.test_client()


def test_grid_data_reports_calendar_connection_and_stale_names():
    _, client = make_gcal(stale=["Cy"])
    data = client.get(url()).get_json()
    assert data["calendar"]["connected"] is False
    assert data["calendar"]["url"].startswith("/gcal/start")
    assert data["stale"] == ["Cy"]
    _, client = make_gcal(connected={"U1"})
    assert client.get(url()).get_json()["calendar"]["connected"] is True


def start(client, uid="U1", poll="po_1"):
    """Begin sign-in; returns the state Google would send back (the cookie stays in the client)."""
    sig = logic.sign("secret", uid, poll)
    res = client.get(f"/gcal/start?u={uid}&poll={poll}&sig={sig}")
    assert res.status_code == 302
    return res, res.headers["Location"].split("state=", 1)[1]


def signed_state(nonce, uid="U1", poll="po_1", exp=None):
    exp = int(time.time()) + 600 if exp is None else exp
    return f"{nonce}:{uid}:{poll}:{exp}:{logic.sign('secret', uid, f'gcal|{poll}|{exp}|{nonce}')}"


def test_gcal_start_checks_signature_sets_cookie_and_hides_the_link_signature():
    _, client = make_gcal()
    sig = logic.sign("secret", "U1", "po_1")
    assert client.get("/gcal/start?u=U1&poll=po_1&sig=bad").status_code == 403
    assert client.get("/gcal/start?u=U1&poll=po_1").status_code == 403
    res, state = start(client)
    nonce, uid, poll, exp, mac = state.split(":")
    assert (uid, poll) == ("U1", "po_1") and int(exp) > time.time()
    assert sig not in state and sig not in res.headers["Location"]
    cookie = res.headers["Set-Cookie"]
    assert f"gcal_nonce={nonce}" in cookie and "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie and "Max-Age=600" in cookie and "Path=/gcal" in cookie
    assert "Secure" not in cookie
    secure = client.get(f"/gcal/start?u=U1&poll=po_1&sig={sig}", base_url="https://bot.example.org")
    assert "Secure" in secure.headers["Set-Cookie"]


def test_gcal_callback_connects_fills_and_returns_to_the_grid():
    fake, client = make_gcal()
    _, state = start(client)
    res = client.get("/gcal/callback", query_string={"state": state, "code": "abc"})
    assert res.status_code == 302
    assert res.headers["Location"] == f"/grid/po_1?u=U1&sig={logic.sign('secret', 'U1', 'po_1')}"
    assert "gcal_nonce=;" in res.headers["Set-Cookie"]
    assert fake.calls == [("connect", "U1", "abc"), ("fill", "U1", "Ana", True)]


def test_gcal_callback_rejects_bad_states_and_cookies():
    fake, client = make_gcal()
    _, state = start(client)
    nonce = state.split(":")[0]
    cases = [
        signed_state("othernonce"),                       # cookie differs from the state's nonce
        signed_state(nonce, exp=int(time.time()) - 1),    # expired
        signed_state(nonce, exp=int(time.time()) - 1).replace(":U1:", ":U2:"),  # tampered uid
        state.replace(":U1:", ":U2:"),
        state.rsplit(":", 1)[0] + ":deadbeef",            # bad mac
        "garbage", "", state + ":extra", signed_state(nonce).replace(":po_1:", ":po_9:"),
    ]
    for bad in cases:
        res = client.get("/gcal/callback", query_string={"state": bad, "code": "c"})
        assert res.status_code == 403, bad
    assert fake.calls == []


def test_gcal_callback_needs_the_cookie():
    fake, client = make_gcal()
    res = client.get("/gcal/callback", query_string={"state": signed_state("n1"), "code": "c"})
    assert res.status_code == 403
    client.set_cookie("gcal_nonce", "different", path="/gcal")
    res = client.get("/gcal/callback", query_string={"state": signed_state("n1"), "code": "c"})
    assert res.status_code == 403
    assert fake.calls == []


def test_gcal_callback_cancel_returns_without_connecting():
    fake, client = make_gcal()
    _, state = start(client)
    res = client.get("/gcal/callback", query_string={"state": state, "error": "access_denied"})
    assert res.status_code == 302
    assert res.headers["Location"] == f"/grid/po_1?u=U1&sig={logic.sign('secret', 'U1', 'po_1')}"
    assert fake.calls == []


def test_gcal_callback_reports_a_failed_connect():
    fake, client = make_gcal(fail=True)
    _, state = start(client)
    res = client.get("/gcal/callback", query_string={"state": state, "code": "abc"})
    assert res.status_code == 502
    assert res.get_data(as_text=True) == "Google Calendar could not be connected. Go back to Slack and try again."
    assert [c[0] for c in fake.calls] == ["connect"]
