"""Watch a trip, propose changes, and apply only what the person approves."""

from planner.rules import outdoor_problem, pick_score, rain_call_is_weak, track_record
from planner.store import latest_forecast

LABELS = {"rain": "rain", "wind": "strong wind", "heat": "extreme heat",
          "cold": "freezing cold", "air": "poor air quality"}


class StaleProposal(RuntimeError):
    """The plan changed after the proposal was made."""


def _describe(day):
    text = f"{day['precipitation_mm']:.1f} mm of rain"
    if day["temp_max_c"] is not None:
        text += f", high of {day['temp_max_c']:.0f}°C"
    if day["wind_max_kmh"] is not None:
        text += f", wind up to {day['wind_max_kmh']:.0f} km/h"
    if day["us_aqi_max"] is not None:
        text += f", AQI {day['us_aqi_max']:.0f}"
    return text


def check_trip(cur, trip_id, today):
    """Create proposals for outdoor plans that the newest forecast spoils.

    Returns {"proposals": [...], "unknown_dates": [...]}. Unknown dates are planned
    days with no usable forecast, which must be reported and never treated as fine.
    """
    cur.execute("SELECT * FROM trips WHERE id = %s FOR UPDATE", (trip_id,))
    trip = cur.fetchone()
    if trip is None:
        raise ValueError(f"There is no trip {trip_id}.")
    forecast = latest_forecast(cur, trip["destination_id"], trip["start_date"], trip["end_date"])
    cur.execute("SELECT * FROM forecast_scores WHERE destination_id = %s", (trip["destination_id"],))
    scores = cur.fetchall()
    cur.execute("""SELECT i.*, a.name, a.setting FROM itinerary_items i
                   JOIN activities a ON a.id = i.activity_id
                   WHERE i.trip_id = %s AND i.item_date >= %s ORDER BY i.item_date, i.id""",
                (trip_id, today))
    items = cur.fetchall()
    # Older open proposals were based on an older forecast, so this check replaces them.
    cur.execute("""UPDATE change_proposals SET status = 'expired', decided_at = now()
                   WHERE trip_id = %s AND status = 'pending'""", (trip_id,))

    problems, unknown = {}, set()
    for item in items:
        day = item["item_date"]
        try:
            problems[day] = outdoor_problem(forecast.get(day, {"forecast_date": day}))
        except ValueError:
            unknown.add(day)

    proposals, used = [], set()
    for item in items:
        day = item["item_date"]
        if item["setting"] != "outdoor" or not problems.get(day):
            continue
        problem, now = problems[day], forecast[day]
        score = pick_score(scores, (day - today).days) if problem == "rain" else None
        partner = next((other for other in items
                        if other["setting"] == "indoor" and other["id"] not in used
                        and other["item_date"] != day
                        and other["item_date"] in problems
                        and problems[other["item_date"]] is None), None)

        reason = [f"{item['name']} is outdoors, and {day:%a %d %b} now shows "
                  f"{LABELS[problem]}: {_describe(now)}."]
        before = None
        if item["basis_snapshot_id"] and item["basis_snapshot_id"] != now["id"]:
            cur.execute("SELECT * FROM weather_snapshots WHERE id = %s", (item["basis_snapshot_id"],))
            before = cur.fetchone()
            if before and before["forecast_date"] == day and before["precipitation_mm"] is not None:
                reason.append(f"When you planned it, the forecast was {_describe(before)}.")
        if problem == "rain":
            reason.append(track_record(score))

        weak = problem == "rain" and rain_call_is_weak(score)
        if weak or partner is None:
            action, swap_id, to_date = "hold", None, None
            reason.append("Rain forecasts this far ahead are wrong here more often than right, "
                          "so I suggest waiting for a newer forecast." if weak else
                          "There is no indoor plan on a good day to swap with, "
                          "so you may want to pick an indoor alternative.")
        else:
            used.add(partner["id"])
            action, swap_id, to_date = "swap", partner["id"], partner["item_date"]
            reason.append(f"I suggest swapping it with {partner['name']} on {to_date:%a %d %b}, "
                          f"which shows {_describe(forecast[to_date])}.")
        cur.execute("""
            INSERT INTO change_proposals (trip_id, item_id, swap_item_id, from_date, to_date, action,
                                          problem, reason, old_snapshot_id, new_snapshot_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *""",
            (trip_id, item["id"], swap_id, day, to_date, action, problem, " ".join(reason),
             before["id"] if before else None, now["id"]))
        proposals.append(cur.fetchone())
    return {"proposals": proposals, "unknown_dates": sorted(unknown)}


def decide(cur, proposal_id, approve):
    """Record the person's answer. An approved swap moves both items, or neither."""
    cur.execute("SELECT * FROM change_proposals WHERE id = %s FOR UPDATE", (proposal_id,))
    proposal = cur.fetchone()
    if proposal is None or proposal["status"] != "pending":
        raise StaleProposal("This proposal is no longer open.")
    if approve and proposal["action"] == "swap":
        cur.execute("SELECT destination_id FROM trips WHERE id = %s", (proposal["trip_id"],))
        dates = (proposal["from_date"], proposal["to_date"])
        forecast = latest_forecast(cur, cur.fetchone()["destination_id"], min(dates), max(dates))
        for item_id, old, new in ((proposal["item_id"], dates[0], dates[1]),
                                  (proposal["swap_item_id"], dates[1], dates[0])):
            cur.execute("""UPDATE itinerary_items SET item_date = %s, basis_snapshot_id = %s
                           WHERE id = %s AND item_date = %s""",
                        (new, forecast[new]["id"], item_id, old))
            if cur.rowcount != 1:
                raise StaleProposal("The plan changed since this was proposed. Check the trip again.")
    cur.execute("""UPDATE change_proposals SET status = %s, decided_at = now()
                   WHERE id = %s RETURNING *""", ("approved" if approve else "rejected", proposal_id))
    return cur.fetchone()
