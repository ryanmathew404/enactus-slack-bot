# Enactus Slack Bot Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Slack bot that handles event RSVPs, weekly hour totals and LettuceMeet-style availability polls for an Enactus club, storing everything in a Google Sheet.

**Architecture:** One Python process: Bolt (Socket Mode) for Slack, a small Flask server for the availability grid and Google sign-in, and a background thread for the weekly hours prompt. All Sheet access goes through `store.py`; all decision logic is pure functions in `logic.py`.

**Tech Stack:** Python 3.11+, slack-bolt, gspread, Flask, requests, pytest.

**Spec:** `docs/superpowers/specs/2026-11-14-enactus-slack-bot-design.md`

## Global Constraints

- Python 3.11 or newer.
- `store.py` is the only file that imports `gspread`. `logic.py` imports nothing outside the standard library.
- A week runs Monday to Sunday in `CLUB_TIMEZONE`. Weeks are identified by the ISO date of their Monday, e.g. `2026-11-09`.
- Availability slots are 30 minutes, identified by local start time `YYYY-MM-DDTHH:MM`, e.g. `2026-11-16T09:00`.
- A poll covers at most 14 days.
- Hours must be between 0 and 168; decimals allowed.
- Every Slack handler calls `ack()` before any Sheet write.
- Never confirm to a user before the Sheet write has succeeded. On failure the user sees exactly: `Not saved, please try again.`
- Non-VPs who use a VP-only action see exactly: `VPs only.`
- Reasons for not attending are never posted in a channel.
- Google tokens are stored in `tokens.json` on the host, never in the Sheet.
- IDs written to the Sheet carry a letter prefix (`ev_`, `po_`) so they are never read back as numbers.
- Secrets live in `.env`, which is never committed.

## File Map

| File | Responsibility | Created in |
|---|---|---|
| `logic.py` | Pure functions | Tasks 1, 2 |
| `test_logic.py` | Tests for `logic.py` | Tasks 1, 2 |
| `store.py` | Google Sheet reads and writes | Task 3 |
| `app.py` | Slack handlers, weekly timer, process entry point | Tasks 4, 5, 6, 7 |
| `web.py` | Flask routes for the grid and Google sign-in | Tasks 6, 7 |
| `grid.html` | The grid page | Tasks 6, 7 |
| `test_web.py` | Tests for link checking and grid saving | Task 6 |
| `gcal.py` | Google sign-in, token file, free/busy lookup | Task 7 |
| `slack-manifest.yml` | Slack app definition | Task 4 |
| `requirements.txt`, `.env.example`, `.gitignore`, `README.md` | Setup | Tasks 1, 8 |

Steps marked **Human step** need a person with access to the Slack workspace or a Google account. An agent must stop and ask for them.

---

### Task 1: Project setup and hours logic

**Files:**
- Create: `requirements.txt`, `.env.example`, `.gitignore`, `logic.py`, `test_logic.py`

**Interfaces:**
- Produces:
  - `logic.parse_hours(text: str) -> float` — raises `ValueError` with a user-facing message
  - `logic.week_start(now: datetime) -> str` — ISO date of the Monday of `now`'s week
  - `logic.latest_reminder_week(now: datetime, day: int, hour: int) -> str` — week of the most recent scheduled prompt at or before `now`; `day` is 0 for Monday to 6 for Sunday
  - `logic.hours_summary(rows: list[dict], week: str) -> dict[str, dict]` — `{slack_user_id: {"name": str, "week": float | None, "total": float}}`

- [ ] **Step 1: Create the setup files**

`requirements.txt`:

```
slack-bolt>=1.18
gspread>=6.0
flask>=3.0
requests>=2.31
python-dotenv>=1.0
tzdata
pytest>=8.0
```

`.gitignore`:

```
.env
tokens.json
*service-account*.json
__pycache__/
.pytest_cache/
.venv/
```

`.env.example`:

```
# Slack: bot token (xoxb-...) and app-level token (xapp-...)
SLACK_BOT_TOKEN=
SLACK_APP_TOKEN=
# Google service account key file and the ID from the Sheet's address
GOOGLE_CREDENTIALS_FILE=service-account.json
SHEET_ID=
# Club settings
CLUB_TIMEZONE=America/New_York
# Channel ID (starts with C) whose members get the weekly hours prompt
MEMBERS_CHANNEL=
# Weekly prompt: day 0=Monday ... 6=Sunday, hour 0-23
REMINDER_DAY=6
REMINDER_HOUR=18
# Web pages
PUBLIC_URL=http://localhost:8080
PORT=8080
# Any long random string; signs personal grid links
LINK_SECRET=
# Google sign-in for Calendar (Task 7)
GOOGLE_OAUTH_CLIENT_ID=
GOOGLE_OAUTH_CLIENT_SECRET=
```

- [ ] **Step 2: Install**

```bash
git init
```

```bash
python -m venv .venv
```

```bash
.venv/Scripts/python -m pip install -r requirements.txt
```

(On macOS or Linux the interpreter is `.venv/bin/python`. Later steps write `python` for whichever applies.)

- [ ] **Step 3: Write the failing tests**

`test_logic.py`:

```python
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import logic

NY = ZoneInfo("America/New_York")


@pytest.mark.parametrize("text,expected", [("3", 3.0), (" 2.5 ", 2.5), ("0", 0.0), ("168", 168.0)])
def test_parse_hours_accepts_valid(text, expected):
    assert logic.parse_hours(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "-1", "168.5", "nan", "inf"])
def test_parse_hours_rejects_invalid(text):
    with pytest.raises(ValueError):
        logic.parse_hours(text)


def test_week_start_is_monday():
    # 2026-11-14 is a Saturday.
    assert logic.week_start(datetime(2026, 11, 14, 10, 0, tzinfo=NY)) == "2026-11-09"


def test_week_start_uses_the_club_timezone():
    # Monday 04:30 UTC is still Sunday 23:30 in New York.
    now = datetime(2026, 11, 16, 4, 30, tzinfo=timezone.utc).astimezone(NY)
    assert logic.week_start(now) == "2026-11-09"


def test_week_start_across_year_end():
    # 2027-01-01 is a Friday.
    assert logic.week_start(datetime(2027, 1, 1, 9, 0, tzinfo=NY)) == "2026-12-28"


def test_latest_reminder_week_before_and_after_the_scheduled_time():
    # Prompt is Sunday (6) at 18:00. 2026-11-15 is a Sunday.
    assert logic.latest_reminder_week(datetime(2026, 11, 15, 17, 59, tzinfo=NY), 6, 18) == "2026-11-02"
    assert logic.latest_reminder_week(datetime(2026, 11, 15, 18, 0, tzinfo=NY), 6, 18) == "2026-11-09"
    assert logic.latest_reminder_week(datetime(2026, 11, 18, 9, 0, tzinfo=NY), 6, 18) == "2026-11-09"


def test_hours_summary():
    rows = [
        {"week_start": "2026-11-02", "slack_user_id": "U1", "name": "Ana", "hours": "2"},
        {"week_start": "2026-11-09", "slack_user_id": "U1", "name": "Ana", "hours": "3.5"},
        {"week_start": "2026-11-02", "slack_user_id": "U2", "name": "Ben", "hours": "1"},
    ]
    assert logic.hours_summary(rows, "2026-11-09") == {
        "U1": {"name": "Ana", "week": 3.5, "total": 5.5},
        "U2": {"name": "Ben", "week": None, "total": 1.0},
    }
```

- [ ] **Step 4: Run the tests to verify they fail**

Run: `python -m pytest test_logic.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'logic'`

- [ ] **Step 5: Write the implementation**

`logic.py`:

```python
"""Pure decision logic. No Slack or Google calls."""
import hashlib
import hmac
from datetime import date, datetime, time, timedelta

SLOT_MINUTES = 30
MAX_POLL_DAYS = 14


def parse_hours(text):
    try:
        hours = float(text.strip())
    except ValueError:
        raise ValueError("Hours must be a number, like 3 or 2.5.")
    if not 0 <= hours <= 168:  # also rejects nan and inf
        raise ValueError("Hours must be between 0 and 168.")
    return hours


def week_start(now):
    return (now.date() - timedelta(days=now.weekday())).isoformat()


def latest_reminder_week(now, day, hour):
    monday = now.date() - timedelta(days=now.weekday())
    scheduled = datetime.combine(monday + timedelta(days=day), time(hour), tzinfo=now.tzinfo)
    if now < scheduled:
        monday -= timedelta(days=7)
    return monday.isoformat()


def hours_summary(rows, week):
    out = {}
    for r in rows:
        member = out.setdefault(r["slack_user_id"], {"name": r["name"], "week": None, "total": 0.0})
        hours = float(r["hours"])
        member["total"] += hours
        if r["week_start"] == week:
            member["week"] = hours
    return out
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `python -m pytest test_logic.py -q`
Expected: all tests pass

- [ ] **Step 7: Commit**

```bash
git add requirements.txt .env.example .gitignore logic.py test_logic.py docs
```

```bash
git commit -m "feat: project setup and hours logic"
```

---

### Task 2: Availability logic

**Files:**
- Modify: `logic.py` (append), `test_logic.py` (append)

**Interfaces:**
- Consumes: the imports and constants `SLOT_MINUTES`, `MAX_POLL_DAYS` already at the top of `logic.py`
- Produces:
  - `logic.validate_poll(start: str, end: str, day_start: str, day_end: str) -> str | None` — dates `YYYY-MM-DD`, times `HH:MM`; returns an error message or `None`
  - `logic.poll_slots(start: str, end: str, day_start: str, day_end: str) -> list[str]`
  - `logic.rank_slots(availability: dict[str, list[str]], top: int = 5) -> list[tuple[str, list[str]]]` — `availability` maps a member's name to their free slots
  - `logic.free_slots(slots: list[str], busy: list[tuple[datetime, datetime]], tz) -> list[str]` — `busy` holds timezone-aware datetimes
  - `logic.sign(secret: str, user_id: str, poll_id: str) -> str`
  - `logic.verify(secret: str, user_id: str, poll_id: str, sig: str | None) -> bool`

- [ ] **Step 1: Write the failing tests**

Append to `test_logic.py`:

```python
def test_validate_poll():
    assert logic.validate_poll("2026-11-16", "2026-11-20", "09:00", "17:00") is None
    assert logic.validate_poll("2026-11-16", "2026-11-29", "09:00", "17:00") is None  # 14 days
    assert "14 days" in logic.validate_poll("2026-11-16", "2026-11-30", "09:00", "17:00")
    assert "End date" in logic.validate_poll("2026-11-16", "2026-11-15", "09:00", "17:00")
    assert "half hour" in logic.validate_poll("2026-11-16", "2026-11-16", "09:15", "17:00")
    assert "Latest time" in logic.validate_poll("2026-11-16", "2026-11-16", "17:00", "09:00")
    assert "Latest time" in logic.validate_poll("2026-11-16", "2026-11-16", "09:00", "09:00")


def test_poll_slots():
    assert logic.poll_slots("2026-11-16", "2026-11-17", "09:00", "10:00") == [
        "2026-11-16T09:00", "2026-11-16T09:30", "2026-11-17T09:00", "2026-11-17T09:30",
    ]


def test_rank_slots_orders_by_count_then_time():
    a, b, c = "2026-11-16T09:00", "2026-11-16T09:30", "2026-11-16T10:00"
    availability = {"Ana": [a, b], "Ben": [b, c], "Cy": [b, a]}
    assert logic.rank_slots(availability) == [
        (b, ["Ana", "Ben", "Cy"]),
        (a, ["Ana", "Cy"]),
        (c, ["Ben"]),
    ]


def test_rank_slots_breaks_ties_by_earliest_and_respects_top():
    a, b = "2026-11-16T09:00", "2026-11-17T09:00"
    assert logic.rank_slots({"Ana": [b, a]}, top=1) == [(a, ["Ana"])]


def test_rank_slots_empty_poll():
    assert logic.rank_slots({}) == []
    assert logic.rank_slots({"Ana": []}) == []


def test_free_slots_removes_overlaps():
    slots = logic.poll_slots("2026-11-16", "2026-11-17", "09:00", "11:00")
    busy = [
        # 09:15-10:00 on the 16th blocks 09:00 and 09:30.
        (datetime(2026, 11, 16, 9, 15, tzinfo=NY), datetime(2026, 11, 16, 10, 0, tzinfo=NY)),
        # Spans midnight; blocks 09:00 on the 17th.
        (datetime(2026, 11, 16, 22, 0, tzinfo=NY), datetime(2026, 11, 17, 9, 30, tzinfo=NY)),
        # Outside the poll window; blocks nothing.
        (datetime(2026, 11, 18, 9, 0, tzinfo=NY), datetime(2026, 11, 18, 10, 0, tzinfo=NY)),
    ]
    assert logic.free_slots(slots, busy, NY) == [
        "2026-11-16T10:00", "2026-11-16T10:30",
        "2026-11-17T09:30", "2026-11-17T10:00", "2026-11-17T10:30",
    ]


def test_free_slots_compares_across_timezones():
    # 14:00-15:00 UTC is 09:00-10:00 in New York in November.
    busy = [(datetime(2026, 11, 16, 14, 0, tzinfo=timezone.utc), datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc))]
    slots = logic.poll_slots("2026-11-16", "2026-11-16", "09:00", "11:00")
    assert logic.free_slots(slots, busy, NY) == ["2026-11-16T10:00", "2026-11-16T10:30"]


def test_sign_and_verify():
    sig = logic.sign("secret", "U1", "po_1")
    assert logic.verify("secret", "U1", "po_1", sig)
    assert not logic.verify("secret", "U2", "po_1", sig)
    assert not logic.verify("secret", "U1", "po_2", sig)
    assert not logic.verify("other", "U1", "po_1", sig)
    assert not logic.verify("secret", "U1", "po_1", None)
    assert not logic.verify("secret", "U1", "po_1", "")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest test_logic.py -q`
Expected: the new tests FAIL with `AttributeError: module 'logic' has no attribute 'validate_poll'` (and similar); Task 1's tests still pass

- [ ] **Step 3: Write the implementation**

Append to `logic.py`:

```python
def validate_poll(start, end, day_start, day_end):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if last < first:
        return "End date must be on or after the start date."
    if (last - first).days >= MAX_POLL_DAYS:
        return "A poll can cover at most 14 days."
    if day_start[3:] not in ("00", "30") or day_end[3:] not in ("00", "30"):
        return "Times must be on the hour or half hour."
    if day_end <= day_start:
        return "Latest time must be after the earliest time."
    return None


def poll_slots(start, end, day_start, day_end):
    slots = []
    day, last = date.fromisoformat(start), date.fromisoformat(end)
    while day <= last:
        t = datetime.combine(day, time.fromisoformat(day_start))
        stop = datetime.combine(day, time.fromisoformat(day_end))
        while t < stop:
            slots.append(t.strftime("%Y-%m-%dT%H:%M"))
            t += timedelta(minutes=SLOT_MINUTES)
        day += timedelta(days=1)
    return slots


def rank_slots(availability, top=5):
    by_slot = {}
    for name, slots in availability.items():
        for slot in slots:
            by_slot.setdefault(slot, []).append(name)
    ranked = sorted(by_slot.items(), key=lambda item: (-len(item[1]), item[0]))
    return [(slot, sorted(names)) for slot, names in ranked[:top]]


def free_slots(slots, busy, tz):
    free = []
    for slot in slots:
        start = datetime.fromisoformat(slot).replace(tzinfo=tz)
        end = start + timedelta(minutes=SLOT_MINUTES)
        if not any(busy_start < end and start < busy_end for busy_start, busy_end in busy):
            free.append(slot)
    return free


def sign(secret, user_id, poll_id):
    return hmac.new(secret.encode(), f"{user_id}:{poll_id}".encode(), hashlib.sha256).hexdigest()


def verify(secret, user_id, poll_id, sig):
    return hmac.compare_digest(sign(secret, user_id, poll_id), sig or "")
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest test_logic.py -q`
Expected: all tests pass

- [ ] **Step 5: Commit**

```bash
git add logic.py test_logic.py
```

```bash
git commit -m "feat: availability logic"
```

---

### Task 3: Google Sheet store

**Files:**
- Create: `store.py`

**Interfaces:**
- Produces:
  - `store.TABS: dict[str, list[str]]` — tab name to column names
  - `Store(creds_file: str, sheet_id: str)` — opens the Sheet and creates any missing tab with its header row
  - `Store.rows(tab: str) -> list[dict[str, str]]` — every value is a string
  - `Store.find(tab: str, col: str, value: str) -> dict | None`
  - `Store.append(tab: str, row: dict) -> None` — `row` has every column of the tab
  - `Store.upsert(tab: str, key_cols: tuple[str, ...], row: dict) -> None` — replaces the row whose key columns match, else appends
  - `Store.is_vp(user_id: str) -> bool`
  - `Store.get_meta(key: str) -> str` — `""` when absent
  - `Store.set_meta(key: str, value: str) -> None`
  - `Store.availability(poll_id: str) -> dict[str, dict]` — `{slack_user_id: row}`; each row has an extra key `"slot_list": list[str]`

- [ ] **Step 1: Human step — create the Sheet and service account**

1. Create a Google Sheet named "Enactus Bot". Copy the ID from its address (the part between `/d/` and `/edit`).
2. In Google Cloud Console, create a project and enable the Google Sheets API.
3. Create a service account, create a JSON key for it, and save the file in the project folder as `service-account.json`.
4. Share the Sheet with the service account's email address as Editor.
5. Copy `.env.example` to `.env` and fill in `GOOGLE_CREDENTIALS_FILE`, `SHEET_ID` and `CLUB_TIMEZONE`.

- [ ] **Step 2: Write the store**

`store.py`:

```python
"""All Google Sheet access. Nothing else imports gspread."""
import threading
import time

import gspread
from gspread.exceptions import APIError, WorksheetNotFound
from gspread.utils import rowcol_to_a1

TABS = {
    "VPs": ["slack_user_id", "name"],
    "Events": ["event_id", "name", "starts_at", "details", "channel_id", "message_ts", "created_by"],
    "RSVPs": ["event_id", "event_name", "slack_user_id", "name", "attending", "reason", "updated_at"],
    "Hours": ["week_start", "slack_user_id", "name", "hours", "submitted_at"],
    "Polls": ["poll_id", "name", "start_date", "end_date", "day_start", "day_end",
              "channel_id", "message_ts", "created_by"],
    "Availability": ["poll_id", "slack_user_id", "name", "source", "slots", "updated_at"],
    "Meta": ["key", "value"],
}


class Store:
    def __init__(self, creds_file, sheet_id):
        sheet = gspread.service_account(filename=creds_file).open_by_key(sheet_id)
        # ponytail: one global lock serialises every Sheet call, which also keeps
        # upserts from racing. Split per tab if the bot ever feels slow.
        self.lock = threading.Lock()
        self.ws = {}
        for tab, header in TABS.items():
            try:
                self.ws[tab] = sheet.worksheet(tab)
            except WorksheetNotFound:
                self.ws[tab] = sheet.add_worksheet(title=tab, rows=100, cols=len(header))
                self.ws[tab].append_row(header, value_input_option="RAW")

    def _call(self, fn, *args, **kwargs):
        """Run a Sheet call, retrying on Google's rate limit for up to 30 seconds."""
        deadline = time.monotonic() + 30
        delay = 1
        while True:
            try:
                return fn(*args, **kwargs)
            except APIError as e:
                if e.response.status_code != 429 or time.monotonic() + delay > deadline:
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
            self._call(self.ws[tab].append_row, [row[c] for c in TABS[tab]], value_input_option="RAW")

    def upsert(self, tab, key_cols, row):
        header = TABS[tab]
        values = [row[c] for c in header]
        with self.lock:
            ws = self.ws[tab]
            existing = self._call(ws.get_all_values)
            for number, cells in enumerate(existing[1:], start=2):
                record = dict(zip(header, cells))
                if all(record.get(k) == str(row[k]) for k in key_cols):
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
```

- [ ] **Step 3: Verify against the real Sheet**

Create `smoke_store.py`:

```python
import os

from dotenv import load_dotenv

load_dotenv()
from store import TABS, Store

s = Store(os.environ["GOOGLE_CREDENTIALS_FILE"], os.environ["SHEET_ID"])
assert set(s.ws) == set(TABS)

s.set_meta("smoke", "one")
s.set_meta("smoke", "two")
assert s.get_meta("smoke") == "two"
assert sum(1 for r in s.rows("Meta") if r["key"] == "smoke") == 1, "upsert must not duplicate"

row = {"week_start": "2000-01-03", "slack_user_id": "USMOKE", "name": "Smoke", "hours": 2.5, "submitted_at": "x"}
s.upsert("Hours", ("week_start", "slack_user_id"), row)
s.upsert("Hours", ("week_start", "slack_user_id"), {**row, "hours": 4})
mine = [r for r in s.rows("Hours") if r["slack_user_id"] == "USMOKE"]
assert len(mine) == 1 and mine[0]["hours"] == "4", mine
assert s.is_vp("USMOKE") is False
print("store OK")
```

Run: `python smoke_store.py`
Expected: prints `store OK`. The Sheet now has all seven tabs with header rows, and the `hours` cell for USMOKE is a number (right-aligned), not text.

Then delete the `smoke` row from `Meta` and the `USMOKE` row from `Hours` by hand, and delete `smoke_store.py`.

- [ ] **Step 4: Commit**

```bash
git add store.py
```

```bash
git commit -m "feat: Google Sheet store"
```

---

### Task 4: Slack app and events

**Files:**
- Create: `slack-manifest.yml`, `app.py`

**Interfaces:**
- Consumes: `Store` (Task 3), `logic` (Tasks 1, 2)
- Produces, in `app.py`, for later tasks:
  - `app` (Bolt `App`), `store` (`Store`), `TZ` (`ZoneInfo`), `log`, `NOT_SAVED: str`
  - `now() -> datetime` in `TZ`
  - `humans() -> dict[str, str]` — `{user_id: name}` for real, active workspace members
  - `name_of(user_id: str) -> str`
  - `channel_humans(channel: str) -> dict[str, str]`
  - `whisper(channel: str, user: str, text: str) -> None` — message only that user sees
  - `bullets(items: list[str]) -> str`
  - `button(text, action_id, value, style=None) -> dict`
  - `input_block(block_id, label, element, optional=False) -> dict`
  - `field(view: dict, block_id: str, key: str = "value")`
  - `post_or_explain(client, channel, user, text, blocks) -> dict | None` — posts in a channel; if the bot is not in it, tells the user and returns `None`
  - The file ends with an `if __name__ == "__main__":` block; later tasks insert code above it.

- [ ] **Step 1: Write the Slack manifest**

`slack-manifest.yml`:

```yaml
display_information:
  name: Enactus Bot
features:
  bot_user:
    display_name: Enactus Bot
    always_online: true
  slash_commands:
    - command: /event
      description: Announce an event
      usage_hint: new
    - command: /hours
      description: Report weekly Enactus hours
      usage_hint: "submit <number> | me | report"
    - command: /availability
      description: Start an availability poll
      usage_hint: new
    - command: /calendar
      description: Manage your Google Calendar connection
      usage_hint: disconnect
oauth_config:
  scopes:
    bot:
      - commands
      - chat:write
      - im:write
      - users:read
      - channels:read
      - groups:read
settings:
  interactivity:
    is_enabled: true
  socket_mode_enabled: true
  org_deploy_enabled: false
  token_rotation_enabled: false
```

- [ ] **Step 2: Human step — create the Slack app in a test workspace**

1. Create a free Slack workspace for testing.
2. At api.slack.com/apps choose "Create New App" → "From a manifest", pick the test workspace, and paste `slack-manifest.yml`.
3. Under "Basic Information" → "App-Level Tokens", generate a token with the `connections:write` scope. Put it in `.env` as `SLACK_APP_TOKEN`.
4. Under "Install App", install to the workspace. Put the Bot User OAuth Token in `.env` as `SLACK_BOT_TOKEN`.
5. Create a channel `#bot-test`, run `/invite @Enactus Bot` in it, and put its channel ID in `.env` as `MEMBERS_CHANNEL`.
6. Put a long random string in `.env` as `LINK_SECRET`.
7. In the Sheet's `VPs` tab add a row with your own Slack member ID and name.

- [ ] **Step 3: Write the app with the events feature**

`app.py`:

```python
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from slack_sdk.errors import SlackApiError

import logic
from store import Store

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("enactus")

TZ = ZoneInfo(os.environ["CLUB_TIMEZONE"])
NOT_SAVED = "Not saved, please try again."

app = App(token=os.environ["SLACK_BOT_TOKEN"])
store = Store(os.environ["GOOGLE_CREDENTIALS_FILE"], os.environ["SHEET_ID"])


# ---------- shared helpers ----------

def now():
    return datetime.now(TZ)


_people = {"at": 0.0, "names": {}}


def humans():
    """{user_id: name} for every real, active workspace member. Cached for 10 minutes."""
    if time.time() - _people["at"] > 600:
        names, cursor = {}, None
        while True:
            page = app.client.users_list(cursor=cursor, limit=200)
            for u in page["members"]:
                if not (u.get("is_bot") or u.get("deleted") or u["id"] == "USLACKBOT"):
                    names[u["id"]] = u.get("real_name") or u["name"]
            cursor = page.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                break
        _people.update(at=time.time(), names=names)
    return _people["names"]


def name_of(user_id):
    return humans().get(user_id, user_id)


def channel_humans(channel):
    ids, cursor = [], None
    while True:
        page = app.client.conversations_members(channel=channel, cursor=cursor, limit=200)
        ids += page["members"]
        cursor = page.get("response_metadata", {}).get("next_cursor")
        if not cursor:
            break
    people = humans()
    return {u: people[u] for u in ids if u in people}


def whisper(channel, user, text):
    app.client.chat_postEphemeral(channel=channel, user=user, text=text)


def bullets(items):
    return "\n".join(f"• {i}" for i in sorted(items)) or "_none_"


def button(text, action_id, value, style=None):
    b = {"type": "button", "text": {"type": "plain_text", "text": text},
         "action_id": action_id, "value": value}
    if style:
        b["style"] = style
    return b


def input_block(block_id, label, element, optional=False):
    return {"type": "input", "block_id": block_id, "optional": optional,
            "label": {"type": "plain_text", "text": label}, "element": element}


def field(view, block_id, key="value"):
    return view["state"]["values"][block_id]["v"].get(key)


def post_or_explain(client, channel, user, text, blocks):
    try:
        return client.chat_postMessage(channel=channel, text=text, blocks=blocks)
    except SlackApiError as e:
        if e.response["error"] not in ("not_in_channel", "channel_not_found"):
            raise
        client.chat_postMessage(
            channel=user,
            text="I'm not in that channel. Run `/invite @Enactus Bot` there, then try again.")
        return None


# ---------- events ----------

def event_blocks(ev, rsvps):
    yes = sum(1 for r in rsvps if r["attending"] == "yes")
    no = sum(1 for r in rsvps if r["attending"] == "no")
    when = datetime.fromisoformat(ev["starts_at"]).strftime("%A, %B %d at %I:%M %p")
    text = f"*{ev['name']}*\n{when}"
    if ev["details"]:
        text += f"\n{ev['details']}"
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "context", "elements": [
            {"type": "mrkdwn", "text": f"Attending: {yes}  |  Can't attend: {no}"}]},
        {"type": "actions", "elements": [
            button("I can attend", "rsvp_yes", ev["event_id"], "primary"),
            button("I can't attend", "rsvp_no", ev["event_id"]),
            button("View responses", "rsvp_view", ev["event_id"]),
        ]},
    ]


@app.command("/event")
def event_command(ack, command, client, respond):
    ack()
    if command.get("text", "").strip() != "new":
        return respond("Usage: `/event new`")
    if not store.is_vp(command["user_id"]):
        return respond("VPs only.")
    client.views_open(trigger_id=command["trigger_id"], view={
        "type": "modal", "callback_id": "event_new", "private_metadata": command["channel_id"],
        "title": {"type": "plain_text", "text": "New event"},
        "submit": {"type": "plain_text", "text": "Post"},
        "blocks": [
            input_block("name", "Event name", {"type": "plain_text_input", "action_id": "v"}),
            input_block("when", "Date and time", {"type": "datetimepicker", "action_id": "v"}),
            input_block("details", "Details",
                        {"type": "plain_text_input", "action_id": "v", "multiline": True}, optional=True),
        ]})


@app.view("event_new")
def event_new(ack, body, view, client):
    ack()
    user, channel = body["user"]["id"], view["private_metadata"]
    starts = datetime.fromtimestamp(field(view, "when", "selected_date_time"), TZ)
    ev = {"event_id": "ev_" + uuid.uuid4().hex[:8], "name": field(view, "name"),
          "starts_at": starts.strftime("%Y-%m-%dT%H:%M"), "details": field(view, "details") or "",
          "channel_id": channel, "message_ts": "", "created_by": user}
    msg = post_or_explain(client, channel, user, f"New event: {ev['name']}", event_blocks(ev, []))
    if not msg:
        return
    ev["message_ts"] = msg["ts"]
    try:
        store.append("Events", ev)
    except Exception:
        log.exception("saving event failed")
        client.chat_delete(channel=channel, ts=msg["ts"])
        client.chat_postMessage(channel=user, text=NOT_SAVED)


def save_rsvp(client, event_id, channel, user, attending, reason):
    try:
        ev = store.find("Events", "event_id", event_id)
        store.upsert("RSVPs", ("event_id", "slack_user_id"), {
            "event_id": event_id, "event_name": ev["name"], "slack_user_id": user,
            "name": name_of(user), "attending": attending, "reason": reason,
            "updated_at": now().isoformat(timespec="seconds")})
        rsvps = [r for r in store.rows("RSVPs") if r["event_id"] == event_id]
    except Exception:
        log.exception("saving RSVP failed")
        return whisper(channel, user, NOT_SAVED)
    client.chat_update(channel=channel, ts=ev["message_ts"],
                       text=f"New event: {ev['name']}", blocks=event_blocks(ev, rsvps))
    if attending == "yes":
        whisper(channel, user, f"Got it, you're attending {ev['name']}.")
    else:
        whisper(channel, user, f"Got it, you can't attend {ev['name']}. Only the VPs can see your reason.")


@app.action("rsvp_yes")
def rsvp_yes(ack, body, client):
    ack()
    save_rsvp(client, body["actions"][0]["value"], body["channel"]["id"], body["user"]["id"], "yes", "")


@app.action("rsvp_no")
def rsvp_no(ack, body, client):
    ack()
    client.views_open(trigger_id=body["trigger_id"], view={
        "type": "modal", "callback_id": "rsvp_reason",
        "private_metadata": f"{body['actions'][0]['value']}|{body['channel']['id']}",
        "title": {"type": "plain_text", "text": "Can't attend"},
        "submit": {"type": "plain_text", "text": "Send"},
        "blocks": [input_block("reason", "Why can't you attend?",
                               {"type": "plain_text_input", "action_id": "v", "multiline": True})]})


@app.view("rsvp_reason")
def rsvp_reason(ack, body, view, client):
    ack()
    event_id, channel = view["private_metadata"].split("|")
    save_rsvp(client, event_id, channel, body["user"]["id"], "no", field(view, "reason"))


@app.action("rsvp_view")
def rsvp_view(ack, body):
    ack()
    user, channel, event_id = body["user"]["id"], body["channel"]["id"], body["actions"][0]["value"]
    if not store.is_vp(user):
        return whisper(channel, user, "VPs only.")
    rsvps = {r["slack_user_id"]: r for r in store.rows("RSVPs") if r["event_id"] == event_id}
    yes = [r["name"] for r in rsvps.values() if r["attending"] == "yes"]
    no = [f"{r['name']}: {r['reason']}" for r in rsvps.values() if r["attending"] == "no"]
    silent = [name for uid, name in channel_humans(channel).items() if uid not in rsvps]
    whisper(channel, user,
            f"*Attending ({len(yes)})*\n{bullets(yes)}\n\n"
            f"*Can't attend ({len(no)})*\n{bullets(no)}\n\n"
            f"*No response yet ({len(silent)})*\n{bullets(silent)}")


if __name__ == "__main__":
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
```

- [ ] **Step 4: Verify in the test workspace**

Run: `python app.py`
Expected: logs `Bolt app is running!` and stays running.

In `#bot-test`, check each of these:

1. `/event` → private reply ``Usage: `/event new` ``.
2. `/event new` → a form opens. Submit a name, a date and time, and details → an announcement appears showing `Attending: 0  |  Can't attend: 0`. The `Events` tab has one new row.
3. Press "I can attend" → private confirmation; counts show `Attending: 1`. `RSVPs` has one row with `attending` = `yes`.
4. Press "I can't attend" → a form requires a reason. Submit one → counts show `Attending: 0  |  Can't attend: 1`. `RSVPs` still has one row for you, now `no` with the reason. The reason does not appear in the channel.
5. Press "View responses" → three private lists; your reason appears under "Can't attend"; other channel members appear under "No response yet".
6. Remove your row from the `VPs` tab → "View responses" replies `VPs only.` and `/event new` replies `VPs only.`. Restore the row.
7. In a channel the bot has not been invited to, run `/event new` and submit → the bot sends you a direct message explaining how to invite it; no row is added to `Events`.

- [ ] **Step 5: Commit**

```bash
git add slack-manifest.yml app.py
```

```bash
git commit -m "feat: Slack app with event announcements and RSVPs"
```

---

### Task 5: Weekly hours

**Files:**
- Modify: `app.py` — insert the block below immediately above `if __name__ == "__main__":`, and replace the `__main__` block

**Interfaces:**
- Consumes from `app.py` (Task 4): `app`, `store`, `log`, `now()`, `name_of()`, `channel_humans()`, `bullets()`, `button()`, `input_block()`, `field()`, `NOT_SAVED`
- Consumes from `logic` (Task 1): `parse_hours`, `week_start`, `latest_reminder_week`, `hours_summary`
- Produces: `reminder_loop()` started from `__main__`

- [ ] **Step 1: Add the hours feature**

Insert above `if __name__ == "__main__":` in `app.py`:

```python
# ---------- hours ----------

MEMBERS_CHANNEL = os.environ["MEMBERS_CHANNEL"]
REMINDER_DAY = int(os.environ.get("REMINDER_DAY", "6"))
REMINDER_HOUR = int(os.environ.get("REMINDER_HOUR", "18"))


def save_hours(user, week, hours):
    store.upsert("Hours", ("week_start", "slack_user_id"), {
        "week_start": week, "slack_user_id": user, "name": name_of(user),
        "hours": hours, "submitted_at": now().isoformat(timespec="seconds")})


@app.command("/hours")
def hours_command(ack, command, respond):
    ack()
    user = command["user_id"]
    parts = command.get("text", "").split()
    sub = parts[0] if parts else ""
    week = logic.week_start(now())

    if sub == "submit" and len(parts) == 2:
        try:
            hours = logic.parse_hours(parts[1])
        except ValueError as e:
            return respond(str(e))
        try:
            save_hours(user, week, hours)
        except Exception:
            log.exception("saving hours failed")
            return respond(NOT_SAVED)
        return respond(f"Saved {hours:g} hours for the week of {week}.")

    if sub == "me":
        me = logic.hours_summary(store.rows("Hours"), week).get(user)
        this_week = f"{me['week']:g} hours" if me and me["week"] is not None else "not submitted yet"
        total = me["total"] if me else 0
        return respond(f"Week of {week}: {this_week}\nTotal so far: {total:g} hours")

    if sub == "report":
        if not store.is_vp(user):
            return respond("VPs only.")
        summary = logic.hours_summary(store.rows("Hours"), week)
        lines = []
        for m in sorted(summary.values(), key=lambda m: -m["total"]):
            this_week = f"{m['week']:g}" if m["week"] is not None else "none"
            lines.append(f"{m['name']}: {this_week} this week, {m['total']:g} total")
        missing = [name for uid, name in channel_humans(MEMBERS_CHANNEL).items()
                   if uid not in summary or summary[uid]["week"] is None]
        return respond(f"*Hours, week of {week}*\n{bullets(lines)}\n\n"
                       f"*Not submitted this week ({len(missing)})*\n{bullets(missing)}")

    respond("Usage: `/hours submit <number>`, `/hours me` or `/hours report`")


def send_prompts(week):
    text = f"How many hours did you spend on Enactus this week (week of {week})?"
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "actions", "elements": [button("Submit hours", "hours_open", week, "primary")]},
    ]
    for uid in channel_humans(MEMBERS_CHANNEL):
        try:
            app.client.chat_postMessage(channel=uid, text=text, blocks=blocks)
        except Exception:
            log.exception("hours prompt to %s failed", uid)
        time.sleep(1)  # stay under Slack's posting rate limit


def reminder_loop():
    while True:
        try:
            latest = logic.latest_reminder_week(now(), REMINDER_DAY, REMINDER_HOUR)
            last = store.get_meta("last_reminder_week")
            if last != latest:
                # Record first: a crash mid-send must not re-message everyone.
                store.set_meta("last_reminder_week", latest)
                if last:  # empty on first ever run: do not prompt for a week before install
                    send_prompts(latest)
        except Exception:
            log.exception("reminder check failed")
        time.sleep(60)


@app.action("hours_open")
def hours_open(ack, body, client):
    ack()
    week = body["actions"][0]["value"]
    client.views_open(trigger_id=body["trigger_id"], view={
        "type": "modal", "callback_id": "hours_submit", "private_metadata": week,
        "title": {"type": "plain_text", "text": "Weekly hours"},
        "submit": {"type": "plain_text", "text": "Submit"},
        "blocks": [input_block("hours", f"Total Enactus hours, week of {week}",
                               {"type": "plain_text_input", "action_id": "v"})]})


@app.view("hours_submit")
def hours_submit(ack, body, view, client):
    try:
        hours = logic.parse_hours(field(view, "hours") or "")
    except ValueError as e:
        return ack(response_action="errors", errors={"hours": str(e)})
    ack()
    user, week = body["user"]["id"], view["private_metadata"]
    try:
        save_hours(user, week, hours)
        text = f"Saved {hours:g} hours for the week of {week}."
    except Exception:
        log.exception("saving hours failed")
        text = NOT_SAVED
    client.chat_postMessage(channel=user, text=text)
```

Replace the `__main__` block at the bottom of `app.py` with:

```python
if __name__ == "__main__":
    threading.Thread(target=reminder_loop, daemon=True).start()
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
```

- [ ] **Step 2: Verify in the test workspace**

Run: `python app.py`

1. `/hours` → the usage line.
2. `/hours submit abc` → `Hours must be a number, like 3 or 2.5.` `/hours submit 200` → `Hours must be between 0 and 168.`
3. `/hours submit 3` → `Saved 3 hours for the week of <this Monday>.` `Hours` has one row for you.
4. `/hours submit 4.5` → the same row now reads 4.5; no second row.
5. `/hours me` → shows 4.5 for the week and the total.
6. `/hours report` → your line, plus other `#bot-test` members under "Not submitted this week".
7. Weekly prompt: after the first run, `Meta` has `last_reminder_week`. Stop the bot, change that value by hand to a Monday two weeks ago, start the bot. Within a minute every human member of `#bot-test` gets a direct message with a "Submit hours" button, and `Meta` shows the latest week again. No second message arrives a minute later.
8. Press "Submit hours", enter `2` → a direct message confirms, and `Hours` has a row for the week named in the prompt.
9. Press "Submit hours" again, enter `-1` → the form shows the error and stays open.

- [ ] **Step 3: Commit**

```bash
git add app.py
```

```bash
git commit -m "feat: weekly hours with end-of-week prompt"
```

---

### Task 6: Availability polls and the grid page

**Files:**
- Create: `web.py`, `grid.html`, `test_web.py`
- Modify: `app.py` — add one import, insert the block below above `if __name__ == "__main__":`, and replace the `__main__` block

**Interfaces:**
- Consumes from `app.py`: `app`, `store`, `TZ`, `log`, `now()`, `name_of()`, `whisper()`, `bullets()`, `button()`, `input_block()`, `field()`, `post_or_explain()`, `NOT_SAVED`
- Consumes from `logic` (Task 2): `validate_poll`, `poll_slots`, `rank_slots`, `sign`, `verify`
- Consumes from `Store` (Task 3): `find`, `append`, `upsert`, `availability`
- Produces:
  - `web.create_app(store, secret: str, name_of, gcal=None, tz=None) -> Flask`
  - Routes: `GET /grid/<poll_id>`, `GET /api/grid/<poll_id>`, `POST /api/grid/<poll_id>`, each requiring query parameters `u` (Slack user ID) and `sig` (`logic.sign(secret, u, poll_id)`)
  - `GET /api/grid/<poll_id>` returns JSON `{"name": str, "slots": [str], "mine": [str], "group": {slot: [name]}, "stale": [name], "calendar": null}`
  - `POST /api/grid/<poll_id>` takes JSON `{"slots": [str]}`
  - In `app.py`: `grid_link(user_id, poll_id) -> str`, `best_times_text(poll_id) -> str`

- [ ] **Step 1: Write the failing web tests**

`test_web.py`:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -m pytest test_web.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'web'`

- [ ] **Step 3: Write the web server**

`web.py`:

```python
"""Web pages: the availability grid. Google sign-in routes are added in Task 7."""
import os
from datetime import datetime

from flask import Flask, abort, jsonify, request, send_from_directory

import logic

HERE = os.path.dirname(os.path.abspath(__file__))


def create_app(store, secret, name_of, gcal=None, tz=None):
    web = Flask(__name__)

    def member_and_poll(poll_id):
        uid = request.args.get("u", "")
        if not logic.verify(secret, uid, poll_id, request.args.get("sig")):
            abort(403)
        poll = store.find("Polls", "poll_id", poll_id)
        if not poll:
            abort(404)
        return uid, poll

    def slots_of(poll):
        return logic.poll_slots(poll["start_date"], poll["end_date"], poll["day_start"], poll["day_end"])

    @web.errorhandler(403)
    @web.errorhandler(404)
    def bad_link(error):
        return ("This link is not valid. Go back to Slack and press "
                "\"Add my availability\" again."), error.code

    @web.get("/grid/<poll_id>")
    def grid(poll_id):
        member_and_poll(poll_id)
        return send_from_directory(HERE, "grid.html")

    @web.get("/api/grid/<poll_id>")
    def grid_data(poll_id):
        uid, poll = member_and_poll(poll_id)
        rows = store.availability(poll_id)
        group = {}
        for row in rows.values():
            for slot in row["slot_list"]:
                group.setdefault(slot, []).append(row["name"])
        return jsonify(
            name=poll["name"],
            slots=slots_of(poll),
            mine=rows[uid]["slot_list"] if uid in rows else [],
            group={slot: sorted(names) for slot, names in group.items()},
            stale=[],
            calendar=None,
        )

    @web.post("/api/grid/<poll_id>")
    def grid_save(poll_id):
        uid, poll = member_and_poll(poll_id)
        slots = (request.get_json(silent=True) or {}).get("slots")
        if (not isinstance(slots, list) or not all(isinstance(s, str) for s in slots)
                or not set(slots) <= set(slots_of(poll))):
            abort(400)
        try:
            store.upsert("Availability", ("poll_id", "slack_user_id"), {
                "poll_id": poll_id, "slack_user_id": uid, "name": name_of(uid),
                "source": "manual", "slots": ",".join(sorted(set(slots))),
                "updated_at": datetime.now(tz).astimezone(tz).isoformat(timespec="seconds")})
        except Exception:
            web.logger.exception("saving availability failed")
            return jsonify(error="Not saved, please try again."), 500
        return jsonify(ok=True)

    return web
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -m pytest -q`
Expected: every test in `test_logic.py` and `test_web.py` passes

- [ ] **Step 5: Write the grid page**

`grid.html`:

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Availability</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 16px; color: #111; background: #fff; }
  .wrap { overflow-x: auto; }
  table { border-collapse: collapse; user-select: none; -webkit-user-select: none; }
  th { font-size: 12px; font-weight: normal; padding: 2px 6px; white-space: nowrap; }
  td { width: 48px; min-width: 48px; height: 24px; border: 1px solid #bbb; }
  td:focus { outline: 2px solid #1565c0; outline-offset: -2px; }
  /* Only the cells block scrolling, so the labels can still be used to scroll on a phone. */
  #mine td { touch-action: none; cursor: pointer; }
  #mine td.on { background: #2e7d32; }
  button { font-size: 16px; padding: 8px 16px; margin: 12px 8px 12px 0; }
</style>
</head>
<body>
<h1 id="title">Loading…</h1>
<p>Drag across the times you are free, then press Save. With a keyboard, Tab to a cell and press Space.</p>
<div class="wrap"><table id="mine"></table></div>
<button id="save" type="button">Save</button><span id="status" role="status"></span>
<p id="cal"></p>
<h2>Group availability</h2>
<p>Darker means more people are free. Select a cell to see who.</p>
<div class="wrap"><table id="group"></table></div>
<p id="who" role="status"></p>
<p id="stale"></p>
<script>
const $ = id => document.getElementById(id);
const api = location.pathname.replace("/grid/", "/api/grid/") + location.search;
const mine = new Set();
let paintTo = null;  // true = marking free, false = clearing, null = not dragging

const label = slot => slot.replace("T", " ");

function build(table, slots, setup) {
  table.replaceChildren();
  const days = [...new Set(slots.map(s => s.slice(0, 10)))];
  const times = [...new Set(slots.map(s => s.slice(11)))].sort();
  const head = table.insertRow();
  head.appendChild(document.createElement("th"));
  for (const day of days) {
    const th = document.createElement("th");
    th.textContent = new Date(day + "T12:00").toLocaleDateString(undefined,
      {weekday: "short", month: "short", day: "numeric"});
    head.appendChild(th);
  }
  for (const time of times) {
    const row = table.insertRow();
    const th = document.createElement("th");
    th.textContent = time;
    row.appendChild(th);
    for (const day of days) {
      const td = row.insertCell();
      td.dataset.slot = day + "T" + time;
      td.tabIndex = 0;
      setup(td);
    }
  }
}

function setCell(td, on) {
  if (on) mine.add(td.dataset.slot); else mine.delete(td.dataset.slot);
  td.classList.toggle("on", on);
  td.setAttribute("aria-pressed", on);
}

async function load() {
  const res = await fetch(api);
  if (!res.ok) { $("title").textContent = "This link is not valid."; return; }
  const data = await res.json();
  $("title").textContent = data.name;
  mine.clear();
  data.mine.forEach(s => mine.add(s));

  build($("mine"), data.slots, td => {
    td.setAttribute("role", "button");
    td.setAttribute("aria-label", label(td.dataset.slot));
    setCell(td, mine.has(td.dataset.slot));
  });

  const most = Math.max(1, ...Object.values(data.group).map(names => names.length));
  build($("group"), data.slots, td => {
    const names = data.group[td.dataset.slot] || [];
    td.style.background = `rgba(46, 125, 50, ${names.length / most})`;
    td.setAttribute("aria-label", `${label(td.dataset.slot)}: ${names.length} free`);
    td.onclick = td.onfocus = () => {
      $("who").textContent = `${label(td.dataset.slot)}: ${names.join(", ") || "no one"}`;
    };
  });

  $("stale").textContent = data.stale.length
    ? `Calendar could not be checked for: ${data.stale.join(", ")}. Their times may be out of date.` : "";
  renderCalendar(data.calendar);
}

function renderCalendar(calendar) {}

$("mine").addEventListener("pointerdown", e => {
  const td = e.target.closest("td");
  if (!td) return;
  paintTo = !mine.has(td.dataset.slot);
  setCell(td, paintTo);
  e.preventDefault();
});
$("mine").addEventListener("pointermove", e => {
  if (paintTo === null) return;
  // On touch the event target stays on the first cell, so look up what is under the finger.
  const under = document.elementFromPoint(e.clientX, e.clientY);
  const td = under && under.closest("#mine td");
  if (td) setCell(td, paintTo);
});
for (const type of ["pointerup", "pointercancel"]) {
  window.addEventListener(type, () => { paintTo = null; });
}
$("mine").addEventListener("keydown", e => {
  if ((e.key === "Enter" || e.key === " ") && e.target.dataset.slot) {
    e.preventDefault();
    setCell(e.target, !mine.has(e.target.dataset.slot));
  }
});

$("save").onclick = async () => {
  $("status").textContent = "Saving…";
  try {
    const res = await fetch(api, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({slots: [...mine]}),
    });
    if (!res.ok) throw new Error();
    await load();
    $("status").textContent = "Saved.";
  } catch {
    $("status").textContent = "Not saved, please try again.";
  }
};

load();
</script>
</body>
</html>
```

- [ ] **Step 6: Add the Slack side**

In `app.py`, add this import beside `from store import Store`:

```python
from web import create_app
```

Insert above `if __name__ == "__main__":`:

```python
# ---------- availability ----------

PUBLIC_URL = os.environ["PUBLIC_URL"].rstrip("/")
LINK_SECRET = os.environ["LINK_SECRET"]


def grid_link(user_id, poll_id):
    return f"{PUBLIC_URL}/grid/{poll_id}?u={user_id}&sig={logic.sign(LINK_SECRET, user_id, poll_id)}"


def poll_blocks(poll):
    text = (f"*Availability: {poll['name']}*\n{poll['start_date']} to {poll['end_date']}, "
            f"{poll['day_start']} to {poll['day_end']}")
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "actions", "elements": [
            button("Add my availability", "avail_add", poll["poll_id"], "primary"),
            button("Show best times", "avail_best", poll["poll_id"]),
        ]},
    ]


@app.command("/availability")
def availability_command(ack, command, client, respond):
    ack()
    if command.get("text", "").strip() != "new":
        return respond("Usage: `/availability new`")
    if not store.is_vp(command["user_id"]):
        return respond("VPs only.")
    client.views_open(trigger_id=command["trigger_id"], view={
        "type": "modal", "callback_id": "avail_new", "private_metadata": command["channel_id"],
        "title": {"type": "plain_text", "text": "New availability poll"},
        "submit": {"type": "plain_text", "text": "Post"},
        "blocks": [
            input_block("name", "Poll name", {"type": "plain_text_input", "action_id": "v"}),
            input_block("start", "First day", {"type": "datepicker", "action_id": "v"}),
            input_block("end", "Last day", {"type": "datepicker", "action_id": "v"}),
            input_block("earliest", "Earliest time",
                        {"type": "timepicker", "action_id": "v", "initial_time": "09:00"}),
            input_block("latest", "Latest time",
                        {"type": "timepicker", "action_id": "v", "initial_time": "17:00"}),
        ]})


@app.view("avail_new")
def avail_new(ack, body, view, client):
    start, end = field(view, "start", "selected_date"), field(view, "end", "selected_date")
    earliest, latest = field(view, "earliest", "selected_time"), field(view, "latest", "selected_time")
    error = logic.validate_poll(start, end, earliest, latest)
    if error:
        return ack(response_action="errors", errors={"latest": error})
    ack()
    user, channel = body["user"]["id"], view["private_metadata"]
    poll = {"poll_id": "po_" + uuid.uuid4().hex[:8], "name": field(view, "name"),
            "start_date": start, "end_date": end, "day_start": earliest, "day_end": latest,
            "channel_id": channel, "message_ts": "", "created_by": user}
    msg = post_or_explain(client, channel, user, f"Availability poll: {poll['name']}", poll_blocks(poll))
    if not msg:
        return
    poll["message_ts"] = msg["ts"]
    try:
        store.append("Polls", poll)
    except Exception:
        log.exception("saving poll failed")
        client.chat_delete(channel=channel, ts=msg["ts"])
        return client.chat_postMessage(channel=user, text=NOT_SAVED)
    after_poll_created(poll)


def after_poll_created(poll):
    """Task 7 fills connected members' availability from Google Calendar here."""


@app.action("avail_add")
def avail_add(ack, body):
    ack()
    user = body["user"]["id"]
    link = grid_link(user, body["actions"][0]["value"])
    whisper(body["channel"]["id"], user,
            f"<{link}|Open your availability grid>. This link is personal, so don't share it.")


def best_times_text(poll_id):
    rows = store.availability(poll_id)
    ranked = logic.rank_slots({r["name"]: r["slot_list"] for r in rows.values()})
    if not ranked:
        return "No one has added availability yet."
    lines = []
    for slot, names in ranked:
        when = datetime.fromisoformat(slot).strftime("%a %b %d, %I:%M %p")
        lines.append(f"• {when}: {len(names)} free ({', '.join(names)})")
    return f"*Best times* ({len(rows)} responded)\n" + "\n".join(lines)


@app.action("avail_best")
def avail_best(ack, body):
    ack()
    whisper(body["channel"]["id"], body["user"]["id"], best_times_text(body["actions"][0]["value"]))
```

Replace the `__main__` block with:

```python
if __name__ == "__main__":
    threading.Thread(target=reminder_loop, daemon=True).start()
    web = create_app(store, LINK_SECRET, name_of, tz=TZ)
    # ponytail: Flask's built-in server is enough for one club. Put waitress in
    # front of it if the grid page ever feels slow under load.
    threading.Thread(
        target=lambda: web.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080"))),
        daemon=True).start()
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
```

- [ ] **Step 7: Verify in the test workspace**

Run: `python app.py` with `PUBLIC_URL=http://localhost:8080` in `.env`.

1. `/availability new` → a form. Set the last day before the first → the form shows `End date must be on or after the start date.` Set a 15-day range → `A poll can cover at most 14 days.`
2. Submit a valid 5-day poll, 09:00 to 17:00 → a message with two buttons. `Polls` has one row.
3. Press "Show best times" → `No one has added availability yet.`
4. Press "Add my availability" → a private message with a link. Open it → the grid shows 5 day columns and 16 half-hour rows.
5. Drag across several cells → they turn green. Drag again starting on a green cell → they clear. Press Save → `Saved.` `Availability` has one row for you with `source` = `manual`.
6. Reload the page → your cells are still green, and the group grid is shaded in the same cells. Selecting a shaded cell shows your name.
7. Tab to a cell and press Space → it toggles.
8. Open the page in the browser's phone emulation and drag with touch → cells paint; dragging on the time labels scrolls the page.
9. Change one character of `sig` in the address → the "This link is not valid" page with status 403.
10. In Slack, "Show best times" → up to five slots, each with a count and your name.

- [ ] **Step 8: Commit**

```bash
git add web.py grid.html test_web.py app.py
```

```bash
git commit -m "feat: availability polls with drag grid"
```

---

### Task 7: Google Calendar connection

**Files:**
- Create: `gcal.py`
- Modify: `web.py`, `grid.html`, `app.py`

**Interfaces:**
- Consumes: `logic.poll_slots`, `logic.free_slots`, `logic.sign`, `logic.verify` (Task 2); `Store.upsert`, `Store.availability`, `Store.find` (Task 3); `create_app(store, secret, name_of, gcal=None, tz=None)` (Task 6); `after_poll_created(poll)`, `best_times_text(poll_id)`, `channel_humans()`, `name_of()`, `TZ` in `app.py`
- Produces, in `gcal.py`:
  - `auth_url(state: str) -> str`
  - `connect(user_id: str, code: str) -> None` — raises if Google returns no refresh token
  - `connected() -> set[str]` — Slack user IDs with a stored token
  - `disconnect(user_id: str) -> bool` — `True` if a token was removed
  - `busy(user_id: str, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]`
  - `fill(store, poll: dict, user_id: str, name: str, tz) -> None`
  - `refresh(store, poll: dict, tz) -> list[str]` — re-fills every `calendar` row; returns names whose lookup failed
- Produces, in `web.py`: routes `GET /gcal/start` and `GET /gcal/callback`; `GET /api/grid/<poll_id>` now returns `"calendar": {"connected": bool, "url": str}` and a real `"stale"` list

- [ ] **Step 1: Human step — check the risks, then create the Google sign-in app**

1. Read Google's current documentation for the Calendar API `freeBusy.query` method and for OAuth app verification. Confirm three things: that the scope `https://www.googleapis.com/auth/calendar.freebusy` is accepted by `freeBusy.query`; what the user cap and warning screen are for an unverified app; and whether refresh tokens expire while the app's publishing status is "Testing". If any of these differ from the spec's "Known risks", stop and report before building.
2. In the same Google Cloud project as Task 3, enable the Google Calendar API.
3. Configure the OAuth consent screen (user type External) and add the `calendar.freebusy` scope.
4. Create an OAuth client ID of type "Web application" with the authorised redirect URI `<PUBLIC_URL>/gcal/callback` (for local testing, `http://localhost:8080/gcal/callback`).
5. Put the client ID and secret in `.env` as `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`.
6. Try signing in with a university Google account. If the school blocks it, record that in the README's "Known limits" (Task 8).

- [ ] **Step 2: Write the calendar module**

`gcal.py`:

```python
"""Google Calendar: sign-in, the token file, and free/busy lookups."""
import json
import logging
import os
import threading
from datetime import datetime, timedelta
from urllib.parse import urlencode

import requests

import logic

log = logging.getLogger("enactus.gcal")

SCOPE = "https://www.googleapis.com/auth/calendar.freebusy"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENS_FILE = "tokens.json"  # {slack_user_id: refresh_token}; never stored in the Sheet
_lock = threading.Lock()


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
    with open(TOKENS_FILE, "w") as f:
        json.dump(tokens, f)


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
        _save(tokens)
    if token:
        try:  # best effort: also withdraw the bot's access at Google
            requests.post("https://oauth2.googleapis.com/revoke", params={"token": token}, timeout=10)
        except requests.RequestException:
            log.exception("revoking token failed")
    return token is not None


def _parse(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def busy(user_id, start, end):
    refresh_token = _load()[user_id]
    res = requests.post(TOKEN_URL, timeout=10, data={
        **_client(), "refresh_token": refresh_token, "grant_type": "refresh_token"})
    res.raise_for_status()
    res = requests.post(
        "https://www.googleapis.com/calendar/v3/freeBusy", timeout=10,
        headers={"Authorization": "Bearer " + res.json()["access_token"]},
        json={"timeMin": start.isoformat(), "timeMax": end.isoformat(), "items": [{"id": "primary"}]})
    res.raise_for_status()
    return [(_parse(b["start"]), _parse(b["end"])) for b in res.json()["calendars"]["primary"]["busy"]]


def fill(store, poll, user_id, name, tz):
    slots = logic.poll_slots(poll["start_date"], poll["end_date"], poll["day_start"], poll["day_end"])
    start = datetime.fromisoformat(slots[0]).replace(tzinfo=tz)
    end = datetime.fromisoformat(slots[-1]).replace(tzinfo=tz) + timedelta(minutes=logic.SLOT_MINUTES)
    free = logic.free_slots(slots, busy(user_id, start, end), tz)
    store.upsert("Availability", ("poll_id", "slack_user_id"), {
        "poll_id": poll["poll_id"], "slack_user_id": user_id, "name": name,
        "source": "calendar", "slots": ",".join(free),
        "updated_at": datetime.now(tz).isoformat(timespec="seconds")})


def refresh(store, poll, tz):
    stale = []
    for user_id, row in store.availability(poll["poll_id"]).items():
        if row["source"] != "calendar":
            continue
        try:
            fill(store, poll, user_id, row["name"], tz)
        except Exception:
            log.exception("calendar lookup for %s failed", user_id)
            stale.append(row["name"])
    return stale
```

- [ ] **Step 3: Add the sign-in routes and calendar data to `web.py`**

Change the Flask import line in `web.py` to:

```python
from flask import Flask, abort, jsonify, redirect, request, send_from_directory
```

Replace the whole `grid_data` function with:

```python
    @web.get("/api/grid/<poll_id>")
    def grid_data(poll_id):
        uid, poll = member_and_poll(poll_id)
        stale = gcal.refresh(store, poll, tz) if gcal else []
        rows = store.availability(poll_id)
        group = {}
        for row in rows.values():
            for slot in row["slot_list"]:
                group.setdefault(slot, []).append(row["name"])
        calendar = None
        if gcal:
            sig = request.args["sig"]
            calendar = {"connected": uid in gcal.connected(),
                        "url": f"/gcal/start?u={uid}&poll={poll_id}&sig={sig}"}
        return jsonify(
            name=poll["name"],
            slots=slots_of(poll),
            mine=rows[uid]["slot_list"] if uid in rows else [],
            group={slot: sorted(names) for slot, names in group.items()},
            stale=stale,
            calendar=calendar,
        )
```

Add these two routes immediately above `return web`:

```python
    @web.get("/gcal/start")
    def gcal_start():
        uid, poll_id, sig = request.args.get("u", ""), request.args.get("poll", ""), request.args.get("sig")
        if not gcal or not logic.verify(secret, uid, poll_id, sig):
            abort(403)
        return redirect(gcal.auth_url(f"{uid}:{poll_id}:{sig}"))

    @web.get("/gcal/callback")
    def gcal_callback():
        uid, poll_id, sig = (request.args.get("state", "") + "::").split(":")[:3]
        if not gcal or not logic.verify(secret, uid, poll_id, sig):
            abort(403)
        back = f"/grid/{poll_id}?u={uid}&sig={sig}"
        if "code" not in request.args:  # the member pressed Cancel at Google
            return redirect(back)
        try:
            gcal.connect(uid, request.args["code"])
            poll = store.find("Polls", "poll_id", poll_id)
            if poll:
                gcal.fill(store, poll, uid, name_of(uid), tz)
        except Exception:
            web.logger.exception("connecting calendar failed")
            return "Google Calendar could not be connected. Go back to Slack and try again.", 502
        return redirect(back)
```

- [ ] **Step 4: Show the connection on the grid page**

In `grid.html`, replace the line `function renderCalendar(calendar) {}` with:

```javascript
function renderCalendar(calendar) {
  const p = $("cal");
  p.replaceChildren();
  if (!calendar) return;
  if (calendar.connected) {
    p.textContent = "Google Calendar is connected. New polls are filled in for you automatically. " +
      "If you change this grid and press Save, your version is kept for this poll. " +
      "To disconnect, run /calendar disconnect in Slack.";
    return;
  }
  const a = document.createElement("a");
  a.href = calendar.url;
  a.textContent = "Connect Google Calendar";
  p.append(a, " to have this filled in automatically from now on. " +
    "The bot only sees when you are busy, never what your events are.");
}
```

- [ ] **Step 5: Wire calendar into Slack**

In `app.py`, add beside the other local imports:

```python
import gcal
```

Replace the whole `after_poll_created` function with:

```python
def after_poll_created(poll):
    members = channel_humans(poll["channel_id"])
    for uid in gcal.connected() & set(members):
        try:
            gcal.fill(store, poll, uid, members[uid], TZ)
        except Exception:
            log.exception("calendar fill for %s failed", uid)
```

Replace the whole `avail_best` function with:

```python
@app.action("avail_best")
def avail_best(ack, body):
    ack()
    poll_id = body["actions"][0]["value"]
    poll = store.find("Polls", "poll_id", poll_id)
    stale = gcal.refresh(store, poll, TZ)
    text = best_times_text(poll_id)
    if stale:
        text += f"\n_Calendar could not be checked for {', '.join(stale)}; their times may be out of date._"
    whisper(body["channel"]["id"], body["user"]["id"], text)
```

Insert above `if __name__ == "__main__":`:

```python
@app.command("/calendar")
def calendar_command(ack, command, respond):
    ack()
    if command.get("text", "").strip() != "disconnect":
        return respond("Usage: `/calendar disconnect`. To connect, open any availability grid.")
    if gcal.disconnect(command["user_id"]):
        respond("Google Calendar disconnected. Your calendar is no longer read.")
    else:
        respond("You don't have a Google Calendar connected.")
```

In the `__main__` block, change the `create_app` line to:

```python
    web = create_app(store, LINK_SECRET, name_of, gcal=gcal, tz=TZ)
```

- [ ] **Step 6: Run the automated tests**

Run: `python -m pytest -q`
Expected: every test passes (the web tests run with `gcal=None`, so they are unaffected)

- [ ] **Step 7: Verify in the test workspace**

Run: `python app.py`. Use a Google account with a few events in the coming week.

1. Open your grid for an existing poll → a "Connect Google Calendar" link appears under Save.
2. Follow it, sign in, approve → you return to the grid. Cells that overlap your calendar events are clear, the rest are green. Your `Availability` row has `source` = `calendar`. `tokens.json` exists and the Sheet contains no token.
3. Add a calendar event inside the poll window, then press "Show best times" in Slack → your row in the Sheet no longer includes those slots.
4. Create a new poll with `/availability new` → without opening the grid, `Availability` already has a `calendar` row for you.
5. Change a cell in that grid and press Save → `source` becomes `manual`. Add another calendar event and press "Show best times" → your row does not change.
6. Follow the Connect link from a second poll's grid and press Cancel at Google → you return to the grid and nothing changes.
7. `/calendar disconnect` → confirmation; your entry is gone from `tokens.json`; the grid shows the Connect link again.
8. With a `calendar` row still present from step 2's poll, press "Show best times" → the reply ends with the "could not be checked" note naming you, and your saved slots are unchanged.
9. `/calendar disconnect` again → `You don't have a Google Calendar connected.`

- [ ] **Step 8: Commit**

```bash
git add gcal.py web.py grid.html app.py
```

```bash
git commit -m "feat: fill availability from Google Calendar"
```

---

### Task 8: README

**Files:**
- Create: `README.md`

**Interfaces:**
- Consumes: everything above. Produces documentation only.

- [ ] **Step 1: Write the README**

`README.md`:

````markdown
# Enactus Slack Bot

Event RSVPs, weekly hours and availability polls for Enactus, inside Slack.
Data lives in a Google Sheet that VPs can open directly.

## Commands

| Command | Who | What it does |
|---|---|---|
| `/event new` | VPs | Posts an event announcement with attend / can't-attend buttons |
| `/hours submit <number>` | Everyone | Records your total Enactus hours for this week |
| `/hours me` | Everyone | Shows your hours this week and in total |
| `/hours report` | VPs | Everyone's hours, and who has not submitted this week |
| `/availability new` | VPs | Posts an availability poll |
| `/calendar disconnect` | Everyone | Removes your Google Calendar connection |

Every week the bot messages each member of the members channel asking for
their hours. VPs are the people listed in the Sheet's `VPs` tab.

## Setup

1. Install Python 3.11 or newer, then:

   ```bash
   python -m venv .venv
   ```

   ```bash
   .venv/Scripts/python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env`.
3. **Google Sheet:** create a Sheet; create a Google Cloud service account with
   the Sheets API enabled; save its JSON key as `service-account.json`; share
   the Sheet with the service account's email as Editor. Set `SHEET_ID`.
4. **Slack:** at api.slack.com/apps create an app from `slack-manifest.yml`.
   Generate an app-level token with `connections:write` (`SLACK_APP_TOKEN`),
   install the app (`SLACK_BOT_TOKEN`), and invite the bot to every channel it
   will post in. Set `MEMBERS_CHANNEL` to the ID of the channel whose members
   should get the weekly hours prompt.
5. **Google Calendar (optional):** enable the Calendar API, create an OAuth
   web client with redirect URI `<PUBLIC_URL>/gcal/callback`, and set
   `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`.
6. Set `LINK_SECRET` to a long random string and `PUBLIC_URL` to the address
   members will reach the bot at.
7. Add each VP's Slack member ID to the Sheet's `VPs` tab.

## Running

```bash
python app.py
```

The process must stay running, be reachable at `PUBLIC_URL` over HTTPS, and
keep `tokens.json` between restarts. If `tokens.json` is lost, members
reconnect their calendars; nothing else is affected.

## Tests

```bash
python -m pytest -q
```

## Files

| File | Purpose |
|---|---|
| `app.py` | Slack commands, buttons, forms; weekly timer; starts everything |
| `logic.py` | Pure decision logic |
| `store.py` | Google Sheet reads and writes (the only file to change to use another store) |
| `web.py`, `grid.html` | Availability grid and Google sign-in pages |
| `gcal.py` | Google Calendar sign-in and free/busy lookups |

## Known limits

- Events record who said they would attend, not who showed up.
- Availability is in 30-minute blocks and a poll covers at most 14 days.
- A personal grid link lets anyone holding it edit that member's availability
  for that one poll.
- Google shows an "unverified app" warning at sign-in, and an unverified app
  has a cap on users.
- A new semester starts cleanly by clearing the `Hours` tab below its header.
````

If Task 7 Step 1 found that university Google accounts are blocked, add this line to "Known limits": `- University Google accounts cannot connect a calendar; personal Google accounts can.`

- [ ] **Step 2: Final check**

Run: `python -m pytest -q`
Expected: every test passes

Run: `git status --short`
Expected: only `README.md` is listed; `.env`, `tokens.json` and `service-account.json` do not appear

- [ ] **Step 3: Commit**

```bash
git add README.md
```

```bash
git commit -m "docs: README"
```

---

## Not covered by this plan

- Choosing and configuring a host. The spec leaves the host open; the README states what any host must provide.
- Installing in the real Enactus workspace. Do this after every task's verification passes in the test workspace, by repeating Task 4 Step 2 there.
- Writing to the existing Excel workbook. Deferred by the spec.
