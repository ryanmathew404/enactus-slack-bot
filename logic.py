"""Pure decision logic. No Slack or Google calls."""
import hashlib
import hmac
from urllib.parse import quote_plus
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
    """(summary, skipped): per-member hours, plus the rows whose hours cell is not 0-168."""
    out, skipped = {}, []
    for r in rows:
        try:
            hours = parse_hours(str(r["hours"]))
        except ValueError:
            skipped.append(f"{r['name']} (week of {r['week_start']})")
            continue
        member = out.setdefault(r["slack_user_id"], {"name": r["name"], "week": None, "total": 0.0})
        member["total"] += hours
        if r["week_start"] == week:
            member["week"] = hours
    return out, skipped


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


def slots_by_day(slots):
    """[(day "YYYY-MM-DD", [slots])] in order, for the in-Slack availability form."""
    days = {}
    for slot in slots:
        days.setdefault(slot[:10], []).append(slot)
    return list(days.items())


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
    return hmac.compare_digest(sign(secret, user_id, poll_id).encode(), (sig or "").encode())


def user_of(body):
    """Slack user id from a slash-command, action or view payload, else None."""
    if not isinstance(body, dict):
        return None
    if body.get("user_id"):
        return body["user_id"]
    user = body.get("user")
    return user.get("id") if isinstance(user, dict) else None


def plain(text):
    """One line, safe to show inside a Slack mrkdwn message."""
    text = " ".join(str(text).split())
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def maps_link(place):
    """Slack mrkdwn link that opens a Google Maps search for the place."""
    url = "https://www.google.com/maps/search/?api=1&query=" + quote_plus(" ".join(str(place).split()))
    return f"<{url}|{plain(place).replace('|', ' ')}>"


def best_times(rows, top=5):
    """[(slot, [display names])] for the best slots; rows is {user_id: {"name", "slot_list"}}."""
    return [(slot, sorted(rows[uid]["name"] for uid in uids))
            for slot, uids in rank_slots({uid: r["slot_list"] for uid, r in rows.items()}, top)]
