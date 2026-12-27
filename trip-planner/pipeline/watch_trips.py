"""Step 3: refresh forecasts for upcoming trips and propose changes for spoiled plans."""

from planner import db, open_meteo, replan, trips


def watch_trips():
    """Return {"proposals": count, "failed": [places whose forecast could not be fetched]}."""
    with db.transaction() as cur:
        cur.execute("""SELECT DISTINCT d.* FROM destinations d JOIN trips t ON t.destination_id = d.id
                       WHERE t.end_date >= current_date - 1 ORDER BY d.id""")
        destinations = cur.fetchall()
    count, failed = 0, []
    for dest in destinations:
        try:
            trips.refresh_forecast(dest, open_meteo.BUSY_WAITS)
        except open_meteo.WeatherError as err:
            print(f"{dest['name']}: {err}")
            failed.append(dest["name"])
            continue
        today = open_meteo.local_today(dest)
        with db.transaction() as cur:
            cur.execute("SELECT id FROM trips WHERE destination_id = %s AND end_date >= %s", (dest["id"], today))
            for row in cur.fetchall():
                count += len(replan.check_trip(cur, row["id"], today)["proposals"])
    return {"proposals": count, "failed": failed}
