import re
import threading

import pytest
from gspread.exceptions import APIError

import store
from store import TABS, Store


class FakeWorksheet:
    def __init__(self, header):
        self.data = [list(header)]

    def get_all_values(self):
        return [[str(c) for c in r] for r in self.data]  # real Sheet returns strings

    def get_all_records(self, numericise_ignore=None):
        head = self.data[0]
        # gspread pads short rows to the header width (pad_values=True)
        return [dict(zip(head, [str(c) for c in r] + [""] * (len(head) - len(r)))) for r in self.data[1:]]

    def row_values(self, n):
        return [str(c) for c in self.data[n - 1]] if len(self.data) >= n else []

    def append_row(self, values, value_input_option=None):
        self.data.append(list(values))

    def update(self, range_name=None, values=None, value_input_option=None):
        n = int(re.match(r"A(\d+):", range_name).group(1))
        self.data[n - 1] = list(values[0])


@pytest.fixture
def s():
    st = Store.__new__(Store)
    st.lock = threading.Lock()
    st.ws = {tab: FakeWorksheet(h) for tab, h in TABS.items()}
    return st


def hours(h):
    return {"week_start": "2026-01-05", "slack_user_id": "U1", "name": "A", "hours": h, "submitted_at": "x"}


def test_append_then_rows_are_strings(s):
    s.append("Hours", hours(2.5))
    assert s.rows("Hours") == [{"week_start": "2026-01-05", "slack_user_id": "U1", "name": "A",
                                "hours": "2.5", "submitted_at": "x"}]


def test_upsert_same_key_replaces(s):
    s.upsert("Hours", ("week_start", "slack_user_id"), hours(2.5))
    s.upsert("Hours", ("week_start", "slack_user_id"), hours(4))
    assert [r["hours"] for r in s.rows("Hours")] == ["4"]


def test_upsert_different_key_appends(s):
    s.upsert("Hours", ("week_start", "slack_user_id"), hours(2.5))
    s.upsert("Hours", ("week_start", "slack_user_id"), {**hours(1), "slack_user_id": "U2"})
    assert len(s.rows("Hours")) == 2


def test_upsert_matches_non_string_key(s):
    s.upsert("Hours", ("hours",), hours(2.5))
    s.upsert("Hours", ("hours",), {**hours(2.5), "name": "B"})
    assert [r["name"] for r in s.rows("Hours")] == ["B"]


def test_find(s):
    s.append("VPs", {"slack_user_id": "U1", "name": "A"})
    assert s.find("VPs", "slack_user_id", "U1")["name"] == "A"
    assert s.find("VPs", "slack_user_id", "U9") is None


def test_meta(s):
    assert s.get_meta("k") == ""
    s.set_meta("k", "one")
    s.set_meta("k", "two")
    assert s.get_meta("k") == "two"
    assert len(s.rows("Meta")) == 1


def test_is_vp(s):
    s.append("VPs", {"slack_user_id": "U1", "name": "A"})
    assert s.is_vp("U1") is True
    assert s.is_vp("U2") is False


def test_availability(s):
    def row(p, u, slots):
        return {"poll_id": p, "slack_user_id": u, "name": u, "source": "slack", "slots": slots, "updated_at": "x"}
    s.append("Availability", row("P1", "U1", "a,b"))
    s.append("Availability", row("P1", "U2", ""))
    s.append("Availability", row("P2", "U3", "c"))
    out = s.availability("P1")
    assert set(out) == {"U1", "U2"}
    assert out["U1"]["slot_list"] == ["a", "b"]
    assert out["U2"]["slot_list"] == []


class FakeResponse:
    def __init__(self, code):
        self.status_code = code
        self.text = ""

    def json(self):
        return {"error": {"code": self.status_code, "message": "m", "status": "s"}}


def test_call_retries_on_429(s, monkeypatch):
    sleeps = []
    monkeypatch.setattr(store.time, "sleep", sleeps.append)
    calls = []

    def fn():
        calls.append(1)
        if len(calls) < 3:
            raise APIError(FakeResponse(429))
        return "ok"

    assert s._call(fn) == "ok"
    assert len(calls) == 3 and sleeps == [1, 2]


def test_call_reraises_other_errors(s, monkeypatch):
    monkeypatch.setattr(store.time, "sleep", lambda d: pytest.fail("should not sleep"))
    calls = []

    def fn():
        calls.append(1)
        raise APIError(FakeResponse(400))

    with pytest.raises(APIError):
        s._call(fn)
    assert len(calls) == 1


@pytest.mark.parametrize("code", [500, 502, 503])
def test_call_retries_on_server_errors(s, monkeypatch, code):
    sleeps = []
    monkeypatch.setattr(store.time, "sleep", sleeps.append)
    calls = []

    def fn():
        calls.append(1)
        if len(calls) < 2:
            raise APIError(FakeResponse(code))
        return "ok"

    assert s._call(fn) == "ok" and sleeps == [1]


def test_upsert_skip_if(s):
    key = ("week_start", "slack_user_id")
    s.upsert("Hours", key, hours(2.5))
    s.upsert("Hours", key, hours(9), skip_if=lambda rec: rec["hours"] == "2.5")
    assert [r["hours"] for r in s.rows("Hours")] == ["2.5"]
    s.upsert("Hours", key, hours(9), skip_if=lambda rec: False)
    assert [r["hours"] for r in s.rows("Hours")] == ["9"]
    s.upsert("Hours", key, {**hours(1), "slack_user_id": "U2"}, skip_if=lambda rec: True)
    assert len(s.rows("Hours")) == 2


def test_append_refuses_drifted_header(s):
    ws = s.ws["Hours"]
    ws.data[0][0], ws.data[0][1] = ws.data[0][1], ws.data[0][0]
    before = [list(r) for r in ws.data]
    with pytest.raises(store.HeaderMismatch, match="Hours"):
        s.append("Hours", hours(1))
    assert ws.data == before


def test_upsert_refuses_swapped_header(s):
    ws = s.ws["Hours"]
    ws.data[0][0], ws.data[0][1] = ws.data[0][1], ws.data[0][0]
    ws.data.append(["a", "b", "c", "d", "e"])
    before = [list(r) for r in ws.data]
    with pytest.raises(store.HeaderMismatch, match="Hours"):
        s.upsert("Hours", ("week_start", "slack_user_id"), hours(1))
    assert ws.data == before


def test_upsert_refuses_empty_tab(s):
    s.ws["Hours"].data.clear()
    with pytest.raises(store.HeaderMismatch):
        s.upsert("Hours", ("week_start",), hours(1))
    assert s.ws["Hours"].data == []


def test_upsert_allows_extra_columns_right(s):
    ws = s.ws["Meta"]
    ws.data[0].append("notes")
    s.upsert("Meta", ("key",), {"key": "k", "value": "1"})
    s.upsert("Meta", ("key",), {"key": "k", "value": "2"})
    assert s.get_meta("k") == "2" and len(ws.data) == 2


class FakeSheet:
    def __init__(self, existing):
        self.tabs = existing
        self.added = []

    def worksheet(self, title):
        from gspread.exceptions import WorksheetNotFound
        if title not in self.tabs:
            raise WorksheetNotFound(title)
        return self.tabs[title]

    def add_worksheet(self, title, rows, cols):
        self.tabs[title] = FakeWorksheet([])
        self.tabs[title].data = []
        self.added.append(title)
        return self.tabs[title]


class RV(FakeWorksheet):
    def row_values(self, n):
        return self.data[n - 1] if len(self.data) >= n else []


def _patch_sheet(monkeypatch, sheet):
    class C:
        def open_by_key(self, _):
            return sheet
    monkeypatch.setattr(store.gspread, "service_account", lambda filename: C())


def test_init_raises_on_drifted_tab(monkeypatch):
    tabs = {t: RV(h) for t, h in TABS.items()}
    tabs["RSVPs"].data[0].reverse()
    _patch_sheet(monkeypatch, FakeSheet(tabs))
    with pytest.raises(store.HeaderMismatch, match="RSVPs"):
        Store("f", "id")


def test_init_creates_missing_tab_with_header(monkeypatch):
    tabs = {t: RV(h) for t, h in TABS.items() if t != "Meta"}
    sheet = FakeSheet(tabs)
    sheet.tabs["Meta"] = None
    del sheet.tabs["Meta"]
    orig = sheet.add_worksheet

    def add(title, rows, cols):
        orig(title, rows, cols)
        sheet.tabs[title] = RV([])
        sheet.tabs[title].data = []
        return sheet.tabs[title]
    sheet.add_worksheet = add
    _patch_sheet(monkeypatch, sheet)
    st = Store("f", "id")
    assert sheet.added == ["Meta"] and st.ws["Meta"].data == [TABS["Meta"]]


class GrowWS(RV):
    """Worksheet with a column count, for adding new header columns."""
    def __init__(self, header):
        super().__init__(header)
        self.col_count = len(header)

    def add_cols(self, n):
        self.col_count += n

    def update(self, range_name=None, values=None, value_input_option=None):
        assert range_name.endswith("1") and self.col_count >= len(self.data[0]) + len(values[0])
        self.data[0] += values[0]


def test_init_adds_new_columns_to_old_tab(monkeypatch):
    tabs = {t: RV(h) for t, h in TABS.items()}
    tabs["Events"] = GrowWS(TABS["Events"][:-1])
    tabs["Events"].data.append(["ev_1", "Old", "2026-01-01T10:00", "", "C1", "1.2", "U1"])
    _patch_sheet(monkeypatch, FakeSheet(tabs))
    st = Store("f", "id")
    assert st.ws["Events"].data[0] == TABS["Events"]
    assert st.rows("Events")[0]["location"] == ""


def test_init_accepts_key_as_dict(monkeypatch):
    tabs = {t: RV(h) for t, h in TABS.items()}
    seen = {}

    class C:
        def open_by_key(self, _):
            return FakeSheet(tabs)
    monkeypatch.setattr(store.gspread, "service_account_from_dict", lambda info: seen.setdefault("info", info) and C())
    Store({"type": "service_account"}, "id")
    assert seen["info"] == {"type": "service_account"}
