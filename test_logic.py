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
    assert logic.hours_summary(rows, "2026-11-09") == ({
        "U1": {"name": "Ana", "week": 3.5, "total": 5.5},
        "U2": {"name": "Ben", "week": None, "total": 1.0},
    }, [])


def test_hours_summary_skips_unreadable_cells():
    rows = [{"week_start": "2026-11-09", "slack_user_id": "U1", "name": "Ana", "hours": h}
            for h in ["4", "abc", "", "-1", "169", "nan", "inf"]]
    summary, skipped = logic.hours_summary(rows, "2026-11-09")
    assert summary["U1"]["total"] == 4.0 and summary["U1"]["week"] == 4.0
    assert skipped == ["Ana (week of 2026-11-09)"] * 6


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
    assert not logic.verify("secret", "U1", "po_1", "café")


@pytest.mark.parametrize("body,expected", [
    ({"user_id": "U1", "command": "/hours"}, "U1"),
    ({"type": "block_actions", "user": {"id": "U2"}}, "U2"),
    ({"type": "view_submission", "user": {"id": "U3", "name": "x"}}, "U3"),
    ({}, None),
    ({"user": "x"}, None),
])
def test_user_of(body, expected):
    assert logic.user_of(body) == expected


@pytest.mark.parametrize("text,expected", [
    ("line one\n* fake: 99 hours", "line one * fake: 99 hours"),
    ("  <!channel>  ", "&lt;!channel&gt;"),
    ("a & b", "a &amp; b"),
    ("a &lt; b", "a &amp;lt; b"),
    ("", ""),
])
def test_plain(text, expected):
    assert logic.plain(text) == expected


def test_rank_slots_counts_distinct_keys_with_identical_slots():
    assert logic.rank_slots({"U1": ["a"], "U2": ["a"]}) == [("a", ["U1", "U2"])]


def test_best_times_counts_members_who_share_a_display_name():
    rows = {"U1": {"name": "Sam", "slot_list": ["2026-11-16T09:00"]},
            "U2": {"name": "Sam", "slot_list": ["2026-11-16T09:00", "2026-11-16T09:30"]}}
    assert logic.best_times(rows) == [("2026-11-16T09:00", ["Sam", "Sam"]),
                                      ("2026-11-16T09:30", ["Sam"])]


def test_best_times_is_empty_without_availability():
    assert logic.best_times({}) == []
    assert logic.best_times({"U1": {"name": "Sam", "slot_list": []}}) == []


def test_maps_link_encodes_query_and_escapes_label():
    assert logic.maps_link("Student Union, Rm 2") == (
        "<https://www.google.com/maps/search/?api=1&query=Student+Union%2C+Rm+2|Student Union, Rm 2>")
    assert logic.maps_link("A<b>|c&d") == (
        "<https://www.google.com/maps/search/?api=1&query=A%3Cb%3E%7Cc%26d|A&lt;b&gt; c&amp;d>")


def test_slots_by_day_groups_in_order():
    slots = logic.poll_slots("2026-11-24", "2026-11-25", "09:00", "10:00")
    assert logic.slots_by_day(slots) == [
        ("2026-11-24", ["2026-11-24T09:00", "2026-11-24T09:30"]),
        ("2026-11-25", ["2026-11-25T09:00", "2026-11-25T09:30"]),
    ]
