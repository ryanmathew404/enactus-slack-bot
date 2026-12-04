"""Web pages: the availability grid and the Google Calendar sign-in routes."""
import hmac
import os
import secrets
import time
from datetime import datetime

from flask import Flask, abort, jsonify, make_response, redirect, request, send_from_directory

import logic

HERE = os.path.dirname(os.path.abspath(__file__))
SIGN_IN_SECONDS = 600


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

    def state_mac(uid, poll_id, exp, nonce):
        return logic.sign(secret, uid, f"gcal|{poll_id}|{exp}|{nonce}")

    @web.get("/gcal/start")
    def gcal_start():
        uid, poll_id, sig = request.args.get("u", ""), request.args.get("poll", ""), request.args.get("sig")
        if not gcal or not logic.verify(secret, uid, poll_id, sig):
            abort(403)
        # The state sent to Google carries no grid-link signature; the cookie ties
        # the sign-in to this browser, and the expiry stops old links being replayed.
        nonce = secrets.token_urlsafe(16)
        exp = int(time.time()) + SIGN_IN_SECONDS
        res = redirect(gcal.auth_url(f"{nonce}:{uid}:{poll_id}:{exp}:{state_mac(uid, poll_id, exp, nonce)}"))
        res.set_cookie("gcal_nonce", nonce, max_age=SIGN_IN_SECONDS, path="/gcal", httponly=True,
                       samesite="Lax",
                       secure=request.is_secure or request.headers.get("X-Forwarded-Proto") == "https")
        return res

    @web.get("/gcal/callback")
    def gcal_callback():
        parts = request.args.get("state", "").split(":")
        if not gcal or len(parts) != 5:
            abort(403)
        nonce, uid, poll_id, exp, mac = parts
        if (not nonce or not (exp.isascii() and exp.isdigit()) or int(exp) < time.time()
                or not hmac.compare_digest(mac.encode(), state_mac(uid, poll_id, exp, nonce).encode())
                or not hmac.compare_digest(request.cookies.get("gcal_nonce", "").encode(), nonce.encode())):
            abort(403)
        back = redirect(f"/grid/{poll_id}?u={uid}&sig={logic.sign(secret, uid, poll_id)}")
        back.delete_cookie("gcal_nonce", path="/gcal")
        if "code" not in request.args:  # the member pressed Cancel at Google
            return back
        try:
            gcal.connect(uid, request.args["code"])
            poll = store.find("Polls", "poll_id", poll_id)
            if poll:
                gcal.fill(store, poll, uid, name_of(uid), tz, overwrite_manual=True)
        except Exception:
            web.logger.exception("connecting calendar failed")
            res = make_response("Google Calendar could not be connected. Go back to Slack and try again.", 502)
            res.delete_cookie("gcal_nonce", path="/gcal")
            return res
        return back

    return web
