"""Creating trips and editing their plans. Web calls never happen inside a transaction."""

from datetime import date

from planner import db, embed, open_meteo, replan, store, wikimedia
from planner.rules import count, outdoor_problem

FORECAST_DAYS = 16      # the furthest Open-Meteo looks ahead
MAX_TRIP_DAYS = 16


class TripError(ValueError):
    """The request cannot be done. The message is safe to show."""


def create_trip(email, place, start, end, interests=""):
    """Create a trip, with real places and a first forecast. Returns (trip id, warnings)."""
    if end < start:
        raise TripError("The trip ends before it starts.")
    if (end - start).days >= MAX_TRIP_DAYS:
        raise TripError(f"Trips can be up to {MAX_TRIP_DAYS} days long.")
    dest = open_meteo.geocode(place)
    if start < open_meteo.local_today(dest):
        raise TripError("The trip starts in the past.")
    with db.transaction() as cur:
        store.save_destination(cur, dest)
        cur.execute("""INSERT INTO users (email, interests) VALUES (%s, %s)
                       ON CONFLICT (email) DO UPDATE SET interests = EXCLUDED.interests
                       RETURNING id""", (email, interests))
        cur.execute("""INSERT INTO trips (user_id, destination_id, start_date, end_date, notes)
                       VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                    (cur.fetchone()["id"], dest["id"], start, end, interests))
        trip_id = cur.fetchone()["id"]
    warnings = []
    try:
        ensure_places(dest)
    except (wikimedia.PlacesError, embed.EmbeddingError) as err:
        warnings.append(f"No places loaded yet. Check the forecast to try again. {err}")
    try:
        refresh_forecast(dest)
    except open_meteo.WeatherError as err:
        warnings.append(f"No forecast loaded yet. {err}")
    return trip_id, warnings


def ensure_places(dest):
    """Load places the first time a destination is used."""
    with db.transaction() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM activities WHERE destination_id = %s) AS found", (dest["id"],))
        if cur.fetchone()["found"]:
            return
    places = wikimedia.nearby_activities(dest["latitude"], dest["longitude"])
    with db.transaction() as cur:
        store.save_activities(cur, dest["id"], places)
        store.embed_new_activities(cur, embed.encode)


def refresh_forecast(dest, waits=()):
    days = open_meteo.fetch_forecast(dest, FORECAST_DAYS, waits)
    with db.transaction() as cur:
        store.save_forecast(cur, dest["id"], days)


def get_trip(cur, trip_id, email):
    """Return the trip with its destination, only if it belongs to this person."""
    cur.execute("""SELECT t.id, t.start_date, t.end_date, t.notes, t.destination_id,
                          d.name AS place, d.country, d.latitude, d.longitude, d.timezone
                   FROM trips t JOIN users u ON u.id = t.user_id
                   JOIN destinations d ON d.id = t.destination_id
                   WHERE t.id = %s AND u.email = %s""", (trip_id, email))
    trip = cur.fetchone()
    if trip is None:
        raise TripError("That trip does not exist.")
    return trip


def destination(trip):
    return {"id": trip["destination_id"], "name": trip["place"], "latitude": trip["latitude"],
            "longitude": trip["longitude"], "timezone": trip["timezone"]}


def plan(cur, trip_id):
    cur.execute("""SELECT i.id AS item_id, i.item_date, a.id AS activity_id, a.name, a.setting,
                          a.source_url
                   FROM itinerary_items i JOIN activities a ON a.id = i.activity_id
                   WHERE i.trip_id = %s ORDER BY i.item_date, i.id""", (trip_id,))
    return cur.fetchall()


def forecast_days(cur, trip):
    """One entry per trip day. problem is None for a good day; known says if we have data."""
    found = store.latest_forecast(cur, trip["destination_id"], trip["start_date"], trip["end_date"])
    days = []
    for offset in range((trip["end_date"] - trip["start_date"]).days + 1):
        day = date.fromordinal(trip["start_date"].toordinal() + offset)
        row = found.get(day)
        known = row is not None and row["precipitation_mm"] is not None
        days.append({"date": day, "known": known, "problem": outdoor_problem(row) if known else None,
                     **({k: row[k] for k in ("precipitation_mm", "rain_chance_pct", "temp_min_c",
                                             "temp_max_c", "wind_max_kmh", "us_aqi_max")} if known else {})})
    return days


def _check_day(trip, day):
    if not trip["start_date"] <= day <= trip["end_date"]:
        raise TripError(f"{day} is outside the trip ({trip['start_date']} to {trip['end_date']}).")


def _basis(cur, trip, day):
    row = store.latest_forecast(cur, trip["destination_id"], day, day).get(day)
    return row["id"] if row else None


def add_item(cur, trip, activity_id, day):
    _check_day(trip, day)
    cur.execute("SELECT name FROM activities WHERE id = %s AND destination_id = %s",
                (activity_id, trip["destination_id"]))
    activity = cur.fetchone()
    if activity is None:
        raise TripError(f"There is no place {activity_id} in {trip['place']}. Search for places first.")
    cur.execute("SELECT 1 FROM itinerary_items WHERE trip_id = %s AND activity_id = %s",
                (trip["id"], activity_id))
    if cur.fetchone():
        raise TripError(f"{activity['name']} is already in the plan.")
    cur.execute("""INSERT INTO itinerary_items (trip_id, activity_id, item_date, basis_snapshot_id)
                   VALUES (%s, %s, %s, %s) RETURNING id""",
                (trip["id"], activity_id, day, _basis(cur, trip, day)))
    return {"item_id": cur.fetchone()["id"], "name": activity["name"], "date": day}


def move_item(cur, trip, item_id, day):
    _check_day(trip, day)
    cur.execute("""UPDATE itinerary_items SET item_date = %s, basis_snapshot_id = %s
                   WHERE id = %s AND trip_id = %s""",
                (day, _basis(cur, trip, day), item_id, trip["id"]))
    if cur.rowcount == 0:
        raise TripError(f"There is no item {item_id} in this plan.")
    _expire_proposals(cur, item_id)
    return {"item_id": item_id, "date": day}


def remove_item(cur, trip, item_id):
    cur.execute("DELETE FROM itinerary_items WHERE id = %s AND trip_id = %s", (item_id, trip["id"]))
    if cur.rowcount == 0:
        raise TripError(f"There is no item {item_id} in this plan.")
    return {"removed_item_id": item_id}


def _expire_proposals(cur, item_id):
    cur.execute("""UPDATE change_proposals SET status = 'expired', decided_at = now()
                   WHERE status = 'pending' AND %s IN (item_id, swap_item_id)""", (item_id,))


def build_packing_list(cur, trip):
    """Fill the packing list from the forecast. Items already ticked stay ticked."""
    days = [d for d in forecast_days(cur, trip) if d["known"]]
    if not days:
        raise TripError("There is no forecast for these dates yet, so I cannot suggest what to pack.")
    low = min(d["temp_min_c"] for d in days if d["temp_min_c"] is not None)
    high = max(d["temp_max_c"] for d in days if d["temp_max_c"] is not None)
    wet = [d for d in days if d["problem"] == "rain" or (d["rain_chance_pct"] or 0) >= 40]
    items = []
    if any(i["setting"] == "outdoor" for i in plan(cur, trip["id"])):
        items.append(("Walking shoes", "There are outdoor places in your plan."))
    if wet:
        items.append(("Umbrella or rain jacket", f"Rain is likely on {count(len(wet), 'day')}."))
    if low < 10:
        items.append(("Warm coat", f"It gets down to {low:.0f}°C."))
    elif low < 16:
        items.append(("Light jacket", f"It gets down to {low:.0f}°C."))
    if high >= 25:
        items.append(("Sun hat, sunscreen and a water bottle", f"It gets up to {high:.0f}°C."))
    if any((d["us_aqi_max"] or 0) > 100 for d in days):
        items.append(("Face mask", "Poor air quality is forecast."))
    cur.execute("DELETE FROM packing_items WHERE trip_id = %s AND NOT packed", (trip["id"],))
    for name, reason in items:
        cur.execute("""INSERT INTO packing_items (trip_id, name, reason) VALUES (%s, %s, %s)
                       ON CONFLICT (trip_id, name) DO UPDATE SET reason = EXCLUDED.reason""",
                    (trip["id"], name, reason))
    return [{"name": n, "reason": r} for n, r in items]


def refresh_and_check(trip):
    """Get the newest forecast, then look for plans it spoils."""
    dest = destination(trip)
    refresh_forecast(dest)
    with db.transaction() as cur:
        return replan.check_trip(cur, trip["id"], open_meteo.local_today(dest))
