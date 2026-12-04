import json
import logging
import os
import re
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

import gcal
import logic
from store import Store
from web import create_app

logging.basicConfig(level=logging.INFO)
logging.getLogger("werkzeug").setLevel(logging.WARNING)  # request lines carry link signatures and sign-in codes
log = logging.getLogger("enactus")

TZ = ZoneInfo(os.environ["CLUB_TIMEZONE"])
NOT_SAVED = "Not saved, please try again."

app = App(token=os.environ["SLACK_BOT_TOKEN"])
# On a host, paste the whole key file into GOOGLE_CREDENTIALS_JSON instead of shipping the file.
creds = os.environ.get("GOOGLE_CREDENTIALS_JSON")
store = Store(json.loads(creds) if creds else os.environ["GOOGLE_CREDENTIALS_FILE"], os.environ["SHEET_ID"])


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


EVERYONE_VP = os.environ.get("EVERYONE_VP") == "on"  # testing: anyone can use VP commands


def is_vp(user_id):
    return EVERYONE_VP or store.is_vp(user_id)


def whisper(channel, user, text):
    app.client.chat_postEphemeral(channel=channel, user=user, text=text)


def bullets(items, sort=True):
    return "\n".join(f"• {logic.plain(i)}" for i in (sorted(items) if sort else items)) or "_none_"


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
        if e.response["error"] not in ("not_in_channel", "channel_not_found", "no_permission"):
            raise
        client.chat_postMessage(
            channel=user,
            text="I'm not in that channel. Run `/invite @Enactus Bot` there, then try again.")
        return None


def undo_post(client, channel, ts, user):
    """The Sheet write failed after the announcement went up: remove it and always tell the VP."""
    text = NOT_SAVED
    try:
        client.chat_delete(channel=channel, ts=ts)
    except Exception:
        log.exception("removing the announcement failed")
        text += " I could not remove the announcement, so please delete it by hand."
    client.chat_postMessage(channel=user, text=text)


@app.error
def on_error(error, body, client):
    log.exception("handler failed", exc_info=error)
    try:
        user = logic.user_of(body)
        if user:
            client.chat_postMessage(channel=user, text="Something went wrong, please try again.")
    except Exception:
        log.exception("could not tell the user about the failure")


# ---------- events ----------

def event_blocks(ev, rsvps):
    yes = sum(1 for r in rsvps if r["attending"] == "yes")
    no = sum(1 for r in rsvps if r["attending"] == "no")
    when = datetime.fromisoformat(ev["starts_at"]).strftime("%A, %B %d at %I:%M %p")
    text = f"*{ev['name']}*\n{when}"
    if ev.get("location"):
        text += f"\n:round_pushpin: {logic.maps_link(ev['location'])}"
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
    if command.get("text", "").strip() not in ("", "new"):
        return respond("Usage: `/event`")
    if not is_vp(command["user_id"]):
        return respond("VPs only.")
    client.views_open(trigger_id=command["trigger_id"], view={
        "type": "modal", "callback_id": "event_new", "private_metadata": command["channel_id"],
        "title": {"type": "plain_text", "text": "New event"},
        "submit": {"type": "plain_text", "text": "Post"},
        "blocks": [
            input_block("name", "Event name", {"type": "plain_text_input", "action_id": "v"}),
            input_block("when", "Date and time", {"type": "datetimepicker", "action_id": "v"}),
            input_block("location", "Location",
                        {"type": "plain_text_input", "action_id": "v", "max_length": 200}, optional=True),
            input_block("details", "Details",
                        {"type": "plain_text_input", "action_id": "v", "multiline": True,
                         "max_length": 2500}, optional=True),
        ]})


@app.view("event_new")
def event_new(ack, body, view, client):
    ack()
    user, channel = body["user"]["id"], view["private_metadata"]
    starts = datetime.fromtimestamp(field(view, "when", "selected_date_time"), TZ)
    ev = {"event_id": "ev_" + uuid.uuid4().hex[:8], "name": field(view, "name"),
          "starts_at": starts.strftime("%Y-%m-%dT%H:%M"), "details": field(view, "details") or "",
          "channel_id": channel, "message_ts": "", "created_by": user,
          "location": field(view, "location") or ""}
    msg = post_or_explain(client, channel, user, f"New event: {ev['name']}", event_blocks(ev, []))
    if not msg:
        return
    ev["message_ts"] = msg["ts"]
    try:
        store.append("Events", ev)
    except Exception:
        log.exception("saving event failed")
        undo_post(client, channel, msg["ts"], user)


def save_rsvp(client, event_id, channel, user, attending, reason):
    try:
        ev = store.find("Events", "event_id", event_id)
        store.upsert("RSVPs", ("event_id", "slack_user_id"), {
            "event_id": event_id, "event_name": ev["name"], "slack_user_id": user,
            "name": name_of(user), "attending": attending, "reason": reason,
            "updated_at": now().isoformat(timespec="seconds")})
    except Exception:
        log.exception("saving RSVP failed")
        return whisper(channel, user, NOT_SAVED)
    try:
        rsvps = [r for r in store.rows("RSVPs") if r["event_id"] == event_id]
        client.chat_update(channel=channel, ts=ev["message_ts"],
                           text=f"New event: {ev['name']}", blocks=event_blocks(ev, rsvps))
    except Exception:
        log.exception("refreshing RSVP counts failed")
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
    if not is_vp(user):
        return whisper(channel, user, "VPs only.")
    rsvps = {r["slack_user_id"]: r for r in store.rows("RSVPs") if r["event_id"] == event_id}
    yes = [r["name"] for r in rsvps.values() if r["attending"] == "yes"]
    no = [f"{r['name']}: {r['reason']}" for r in rsvps.values() if r["attending"] == "no"]
    silent = [name for uid, name in channel_humans(channel).items() if uid not in rsvps]
    whisper(channel, user,
            f"*Attending ({len(yes)})*\n{bullets(yes)}\n\n"
            f"*Can't attend ({len(no)})*\n{bullets(no)}\n\n"
            f"*No response yet ({len(silent)})*\n{bullets(silent)}")


# ---------- hours ----------

MEMBERS_CHANNEL = os.environ["MEMBERS_CHANNEL"]
REMINDER_DAY = int(os.environ.get("REMINDER_DAY", "6"))
REMINDER_HOUR = int(os.environ.get("REMINDER_HOUR", "18"))


def save_hours(user, week, hours):
    store.upsert("Hours", ("week_start", "slack_user_id"), {
        "week_start": week, "slack_user_id": user, "name": name_of(user),
        "hours": hours, "submitted_at": now().isoformat(timespec="seconds")})


@app.command("/hours")
def hours_command(ack, command, client, respond):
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
        me = logic.hours_summary(store.rows("Hours"), week)[0].get(user)
        this_week = f"{me['week']:g} hours" if me and me["week"] is not None else "not submitted yet"
        total = me["total"] if me else 0
        return respond(f"Week of {week}: {this_week}\nTotal so far: {total:g} hours")

    if sub == "":  # VPs ask everyone for hours; members get the form straight away
        if not store.is_vp(user):  # real VPs only: in EVERYONE_VP mode testers get the form, not an @channel
            return open_hours_form(client, command["trigger_id"], week)
        sub = "request"

    if sub == "request":
        if not is_vp(user):
            return respond("VPs only.")
        text = (f"<!channel> Time to log your Enactus hours for the week of {week}. "
                "Hit the button and enter your total.")
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text}},
                  {"type": "actions", "elements": [button("Submit hours", "hours_open", week, "primary")]}]
        if post_or_explain(client, command["channel_id"], user, text, blocks):
            respond("Hours request posted.")
        return

    if sub == "report":
        if not is_vp(user):
            return respond("VPs only.")
        summary, skipped = logic.hours_summary(store.rows("Hours"), week)
        lines = []
        for m in sorted(summary.values(), key=lambda m: -m["total"]):
            this_week = f"{m['week']:g}" if m["week"] is not None else "none"
            lines.append(f"{m['name']}: {this_week} this week, {m['total']:g} total")
        missing = [name for uid, name in channel_humans(MEMBERS_CHANNEL).items()
                   if uid not in summary or summary[uid]["week"] is None]
        text = (f"*Hours, week of {week}*\n{bullets(lines, sort=False)}\n\n"
                f"*Not submitted this week ({len(missing)})*\n{bullets(missing)}")
        if skipped:
            text += f"\n\n*Unreadable hours cells ({len(skipped)})*\n{bullets(skipped)}"
        return respond(text)

    respond("Usage: `/hours`, `/hours submit <number>`, `/hours me` or `/hours report`")


def send_prompts(week, members):
    text = f"How many hours did you spend on Enactus this week (week of {week})?"
    blocks = [
        {"type": "section", "text": {"type": "mrkdwn", "text": text}},
        {"type": "actions", "elements": [button("Submit hours", "hours_open", week, "primary")]},
    ]
    for uid in members:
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
                # Resolve members before recording, so a Slack failure retries next minute.
                members = channel_humans(MEMBERS_CHANNEL) if last else {}
                # Record before sending: a crash mid-send must not re-message everyone.
                store.set_meta("last_reminder_week", latest)
                if last:  # empty on first ever run: do not prompt for a week before install
                    send_prompts(latest, members)
        except Exception:
            log.exception("reminder check failed")
        time.sleep(60)


@app.action("hours_open")
def hours_open(ack, body, client):
    ack()
    open_hours_form(client, body["trigger_id"], body["actions"][0]["value"])


def open_hours_form(client, trigger_id, week):
    client.views_open(trigger_id=trigger_id, view={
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


# ---------- availability ----------

CALENDAR_ON = bool(os.environ.get("GOOGLE_OAUTH_CLIENT_ID") and os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET"))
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
    if command.get("text", "").strip() not in ("", "new"):
        return respond("Usage: `/availability`")
    if not is_vp(command["user_id"]):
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
    msg = post_or_explain(client, channel, user, f"Availability poll: {poll['name']}",
                          poll_blocks(poll))
    if not msg:
        return
    poll["message_ts"] = msg["ts"]
    try:
        store.append("Polls", poll)
    except Exception:
        log.exception("saving poll failed")
        return undo_post(client, channel, msg["ts"], user)
    after_poll_created(poll)


def after_poll_created(poll):
    if not CALENDAR_ON:
        return
    members = channel_humans(poll["channel_id"])
    for uid in gcal.connected() & set(members):
        try:
            gcal.fill(store, poll, uid, members[uid], TZ)
        except Exception:
            log.exception("calendar fill for %s failed", uid)


def poll_slots(poll):
    return logic.poll_slots(poll["start_date"], poll["end_date"], poll["day_start"], poll["day_end"])


def option(slot, fmt):
    label = datetime.fromisoformat(slot).strftime(fmt).lstrip("0").replace(" 0", " ")
    return {"text": {"type": "plain_text", "text": label}, "value": slot}


@app.action("avail_add")
def avail_add(ack, body, client):
    ack()
    user, channel, poll_id = body["user"]["id"], body["channel"]["id"], body["actions"][0]["value"]
    # ponytail: two Sheet reads before views_open, which must happen within 3 s of the
    # click. Open a "Loading" modal first and views_update it if Sheets ever gets slow.
    poll = store.find("Polls", "poll_id", poll_id)
    if not poll:
        return whisper(channel, user, "That poll no longer exists.")
    mine = set(store.availability(poll_id).get(user, {}).get("slot_list", []))
    blocks = [{"type": "context", "elements": [{"type": "mrkdwn", "text":
               f"Pick the times you're free. Rather drag on a grid? <{grid_link(user, poll_id)}|Open the grid> "
               "(personal link, don't share it)."}]}]
    for day, slots in logic.slots_by_day(poll_slots(poll)):
        element = {"type": "multi_static_select", "action_id": "v",
                   "placeholder": {"type": "plain_text", "text": "Times you're free"},
                   "options": [option(s, "%I:%M %p") for s in slots]}
        chosen = [option(s, "%I:%M %p") for s in slots if s in mine]
        if chosen:
            element["initial_options"] = chosen
        blocks.append(input_block("d_" + day, option(slots[0], "%a, %b %d")["text"]["text"],
                                  element, optional=True))
    client.views_open(trigger_id=body["trigger_id"], view={
        "type": "modal", "callback_id": "avail_form", "private_metadata": f"{poll_id}|{channel}",
        "title": {"type": "plain_text", "text": "My availability"},
        "submit": {"type": "plain_text", "text": "Save"}, "blocks": blocks})


@app.view("avail_form")
def avail_form(ack, body, view):
    ack()
    user = body["user"]["id"]
    poll_id, channel = view["private_metadata"].split("|")
    picked = {o["value"] for block_id, b in view["state"]["values"].items() if block_id.startswith("d_")
              for o in (b["v"].get("selected_options") or [])}
    try:
        poll = store.find("Polls", "poll_id", poll_id)
        store.upsert("Availability", ("poll_id", "slack_user_id"), {
            "poll_id": poll_id, "slack_user_id": user, "name": name_of(user), "source": "manual",
            "slots": ",".join(sorted(picked & set(poll_slots(poll)))),
            "updated_at": datetime.now(TZ).isoformat(timespec="seconds")})
    except Exception:
        log.exception("saving availability failed")
        return whisper(channel, user, NOT_SAVED)
    whisper(channel, user, f"Availability saved for *{logic.plain(poll['name'])}*.")


def best_times_text(poll_id):
    rows = store.availability(poll_id)
    ranked = logic.best_times(rows)
    if not ranked:
        return "No one has added availability yet."
    lines = []
    for slot, names in ranked:
        when = datetime.fromisoformat(slot).strftime("%a %b %d, %I:%M %p")
        lines.append(f"• {when}: {len(names)} free ({', '.join(logic.plain(n) for n in names)})")
    return f"*Best times* ({len(rows)} responded)\n" + "\n".join(lines)


@app.action("avail_best")
def avail_best(ack, body):
    ack()
    poll_id = body["actions"][0]["value"]
    poll = store.find("Polls", "poll_id", poll_id)
    stale = gcal.refresh(store, poll, TZ) if CALENDAR_ON else []
    text = best_times_text(poll_id)
    if stale:
        text += (f"\n_Calendar could not be checked for {', '.join(logic.plain(n) for n in stale)}; "
                 "their times may be out of date._")
    whisper(body["channel"]["id"], body["user"]["id"], text)


@app.command("/vp")
def vp_command(ack, command, respond):
    ack()
    if not is_vp(command["user_id"]):
        return respond("VPs only. Ask a VP to run `/vp add @you`.")
    text = command.get("text", "").strip()
    ids = re.findall(r"<@(U\w+)", text)  # mentions arrive as <@U123|name> (should_escape)
    if text.startswith("add") and ids:
        for uid in ids:
            store.upsert("VPs", ("slack_user_id",), {"slack_user_id": uid, "name": name_of(uid)})
        return respond("Added as VP: " + ", ".join(f"<@{u}>" for u in ids))
    if text in ("", "list"):
        return respond("VPs: " + (", ".join(f"<@{r['slack_user_id']}>" for r in store.rows("VPs")) or "none"))
    respond("Usage: `/vp add @person` or `/vp list`. To remove a VP, delete their row in the Sheet's VPs tab.")


@app.command("/calendar")
def calendar_command(ack, command, respond):
    ack()
    if not CALENDAR_ON:
        return respond("Google Calendar is not set up for this bot.")
    if command.get("text", "").strip() != "disconnect":
        return respond("Usage: `/calendar disconnect`. To connect, open any availability grid.")
    if gcal.disconnect(command["user_id"]):
        respond("Google Calendar disconnected. Your calendar is no longer read.")
    else:
        respond("You don't have a Google Calendar connected.")


if __name__ == "__main__":
    if os.environ.get("WEEKLY_REMINDER") == "on":  # off: VPs ask with /hours instead
        threading.Thread(target=reminder_loop, daemon=True).start()
    web = create_app(store, LINK_SECRET, name_of, gcal=gcal if CALENDAR_ON else None, tz=TZ)
    # ponytail: Flask's built-in server is enough for one club. Put waitress in
    # front of it if the grid page ever feels slow under load.
    threading.Thread(
        target=lambda: web.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080"))),
        daemon=True).start()
    SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"]).start()
