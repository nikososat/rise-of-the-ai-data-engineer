"""Self-checking trip planner: a Flask app for Databricks Apps."""

import logging
import os
from datetime import date

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import HTTPException

from planner import agent, db, embed, open_meteo, replan, trips, wikimedia
from planner.rules import dry_record, track_record

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("trip-planner")
app = Flask(__name__)
app.json.sort_keys = False


def current_user():
    """Databricks Apps sets this header after sign-in. DEV_USER_EMAIL is for local runs."""
    email = request.headers.get("X-Forwarded-Email") or os.environ.get("DEV_USER_EMAIL")
    if not email:
        raise PermissionError
    return email.lower()


@app.errorhandler(Exception)
def on_error(err):
    if isinstance(err, PermissionError):
        return jsonify(error="Please sign in."), 401
    if isinstance(err, (trips.TripError, replan.StaleProposal)):
        return jsonify(error=str(err)), 400
    if isinstance(err, (open_meteo.WeatherError, wikimedia.PlacesError, embed.EmbeddingError)):
        return jsonify(error=str(err)), 503
    if isinstance(err, HTTPException):
        return jsonify(error=err.description), err.code
    log.exception("Unexpected error")
    return jsonify(error="Something went wrong. The app log has the details."), 500


def _json(rows):
    """Dates as YYYY-MM-DD, everything else as is."""
    if isinstance(rows, list):
        return [_json(r) for r in rows]
    if isinstance(rows, dict):
        return {k: _json(v) for k, v in rows.items()}
    return rows.isoformat() if hasattr(rows, "isoformat") else rows


def _day(value):
    try:
        return date.fromisoformat(value or "")
    except (TypeError, ValueError):
        raise trips.TripError("Dates must look like 2027-03-01.") from None


def _load_trip(trip_id):
    with db.transaction() as cur:
        return trips.get_trip(cur, trip_id, current_user())


@app.get("/")
def home():
    return render_template("index.html")


@app.get("/healthz")
def healthz():
    return jsonify(status="ok")


@app.get("/api/trips")
def list_trips():
    with db.transaction() as cur:
        cur.execute("""SELECT t.id, d.name AS place, t.start_date, t.end_date FROM trips t
                       JOIN users u ON u.id = t.user_id JOIN destinations d ON d.id = t.destination_id
                       WHERE u.email = %s ORDER BY t.start_date DESC, t.id DESC""", (current_user(),))
        return jsonify(_json(cur.fetchall()))


@app.post("/api/trips")
def new_trip():
    body = request.get_json()
    place = str(body.get("place") or "").strip()
    if not place:
        raise trips.TripError("Where are you going?")
    trip_id, warnings = trips.create_trip(
        current_user(), place, _day(body.get("start")), _day(body.get("end")),
        str(body.get("interests") or "").strip()[:500])
    return jsonify(id=trip_id, warnings=warnings), 201


@app.get("/api/trips/<int:trip_id>")
def show_trip(trip_id):
    with db.transaction() as cur:
        trip = trips.get_trip(cur, trip_id, current_user())
        cur.execute("""SELECT id, action, problem, reason, from_date, to_date FROM change_proposals
                       WHERE trip_id = %s AND status = 'pending' ORDER BY from_date""", (trip_id,))
        proposals = cur.fetchall()
        cur.execute("SELECT name, reason, packed FROM packing_items WHERE trip_id = %s ORDER BY id", (trip_id,))
        packing = cur.fetchall()
        cur.execute("SELECT * FROM forecast_scores WHERE destination_id = %s ORDER BY lead_days",
                    (trip["destination_id"],))
        scores = cur.fetchall()
        cur.execute("SELECT * FROM advice_checks WHERE trip_id = %s ORDER BY from_date", (trip_id,))
        checks = cur.fetchall()
        return jsonify(_json({
            "trip": trip, "days": trips.forecast_days(cur, trip), "plan": trips.plan(cur, trip_id),
            "proposals": proposals, "packing": packing, "advice_checks": checks,
            "scores": [{**s, "rain_text": track_record(s), "dry_text": dry_record(s)} for s in scores]}))


@app.post("/api/trips/<int:trip_id>/check")
def check(trip_id):
    trip = _load_trip(trip_id)
    try:
        trips.ensure_places(trips.destination(trip))
    except (wikimedia.PlacesError, embed.EmbeddingError) as err:
        log.warning("Places are still missing: %s", err)   # the forecast check does not need them
    result = trips.refresh_and_check(trip)
    return jsonify(proposals=len(result["proposals"]), unknown_dates=_json(result["unknown_dates"]))


@app.post("/api/trips/<int:trip_id>/proposals/<int:proposal_id>")
def decide(trip_id, proposal_id):
    approve = request.get_json().get("approve")
    if not isinstance(approve, bool):
        raise trips.TripError("Say whether you approve: true or false.")
    with db.transaction() as cur:
        trips.get_trip(cur, trip_id, current_user())
        cur.execute("SELECT 1 FROM change_proposals WHERE id = %s AND trip_id = %s", (proposal_id, trip_id))
        if cur.fetchone() is None:
            raise trips.TripError("That proposal does not exist.")
        return jsonify(status=replan.decide(cur, proposal_id, approve)["status"])


@app.post("/api/trips/<int:trip_id>/chat")
def chat(trip_id):
    body = request.get_json()
    message = str(body.get("message") or "").strip()[:2000]
    if not message:
        raise trips.TripError("Write a message first.")
    history = [{"role": m["role"], "content": str(m.get("content", ""))[:4000]}
               for m in (body.get("history") or [])[-10:]
               if isinstance(m, dict) and m.get("role") in ("user", "assistant")]
    return jsonify(agent.answer(_load_trip(trip_id), history, message))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("DATABRICKS_APP_PORT", 8000)))
