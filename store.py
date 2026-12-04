"""All Google Sheet access. Nothing else imports gspread."""
import threading
import time

import gspread
from gspread.exceptions import APIError, WorksheetNotFound
from gspread.utils import rowcol_to_a1

TABS = {
    "VPs": ["slack_user_id", "name"],
    "Events": ["event_id", "name", "starts_at", "details", "channel_id", "message_ts", "created_by",
               "location"],
    "RSVPs": ["event_id", "event_name", "slack_user_id", "name", "attending", "reason", "updated_at"],
    "Hours": ["week_start", "slack_user_id", "name", "hours", "submitted_at"],
    "Polls": ["poll_id", "name", "start_date", "end_date", "day_start", "day_end",
              "channel_id", "message_ts", "created_by"],
    "Availability": ["poll_id", "slack_user_id", "name", "source", "slots", "updated_at"],
    "Meta": ["key", "value"],
}


class HeaderMismatch(RuntimeError):
    """A tab's header row no longer matches TABS; writing would corrupt it."""


def _check_header(tab, actual):
    expected = TABS[tab]
    if actual[:len(expected)] != expected:
        raise HeaderMismatch(f"Tab {tab!r} header changed: expected {expected}, found {actual}")


def _add_new_columns(tab, ws):
    """Columns added to TABS later go on the end: write their headers into an older Sheet."""
    expected, actual = TABS[tab], ws.row_values(1)
    if actual and len(actual) < len(expected) and actual == expected[:len(actual)]:
        if ws.col_count < len(expected):
            ws.add_cols(len(expected) - ws.col_count)
        cells = f"{rowcol_to_a1(1, len(actual) + 1)}:{rowcol_to_a1(1, len(expected))}"
        ws.update(range_name=cells, values=[expected[len(actual):]], value_input_option="RAW")
        actual = expected
    _check_header(tab, actual)


class Store:
    def __init__(self, creds, sheet_id):
        """creds: path to the service-account key file, or the key itself as a dict."""
        client = (gspread.service_account_from_dict(creds) if isinstance(creds, dict)
                  else gspread.service_account(filename=creds))
        sheet = client.open_by_key(sheet_id)
        # ponytail: one global lock serialises every Sheet call, which also keeps
        # upserts from racing. Split per tab if the bot ever feels slow.
        self.lock = threading.Lock()
        self.ws = {}
        for tab, header in TABS.items():
            try:
                self.ws[tab] = sheet.worksheet(tab)
                _add_new_columns(tab, self.ws[tab])
            except WorksheetNotFound:
                self.ws[tab] = sheet.add_worksheet(title=tab, rows=100, cols=len(header))
                self.ws[tab].append_row(header, value_input_option="RAW")

    def _call(self, fn, *args, **kwargs):
        """Run a Sheet call, retrying on rate limits and Google server errors for up to 30 seconds."""
        deadline = time.monotonic() + 30
        delay = 1
        while True:
            try:
                return fn(*args, **kwargs)
            except APIError as e:
                if e.response.status_code not in (429, 500, 502, 503) or time.monotonic() + delay > deadline:
                    raise
                time.sleep(delay)
                delay = min(delay * 2, 8)

    def rows(self, tab):
        with self.lock:
            # numericise_ignore keeps IDs and Slack timestamps as exact strings.
            return self._call(self.ws[tab].get_all_records, numericise_ignore=["all"])

    def find(self, tab, col, value):
        return next((r for r in self.rows(tab) if r[col] == value), None)

    def append(self, tab, row):
        with self.lock:
            _check_header(tab, self._call(self.ws[tab].row_values, 1))
            self._call(self.ws[tab].append_row, [row[c] for c in TABS[tab]], value_input_option="RAW")

    def upsert(self, tab, key_cols, row, skip_if=None):
        header = TABS[tab]
        values = [row[c] for c in header]
        with self.lock:
            ws = self.ws[tab]
            existing = self._call(ws.get_all_values)
            _check_header(tab, existing[0] if existing else [])
            for number, cells in enumerate(existing[1:], start=2):
                record = dict(zip(header, cells))
                if all(record.get(k) == str(row[k]) for k in key_cols):
                    if skip_if and skip_if(record):
                        return
                    cell_range = f"A{number}:{rowcol_to_a1(number, len(header))}"
                    self._call(ws.update, range_name=cell_range, values=[values], value_input_option="RAW")
                    return
            self._call(ws.append_row, values, value_input_option="RAW")

    def is_vp(self, user_id):
        return any(r["slack_user_id"] == user_id for r in self.rows("VPs"))

    def get_meta(self, key):
        row = self.find("Meta", "key", key)
        return row["value"] if row else ""

    def set_meta(self, key, value):
        self.upsert("Meta", ("key",), {"key": key, "value": value})

    def availability(self, poll_id):
        out = {}
        for r in self.rows("Availability"):
            if r["poll_id"] == poll_id:
                r["slot_list"] = [s for s in r["slots"].split(",") if s]
                out[r["slack_user_id"]] = r
        return out
