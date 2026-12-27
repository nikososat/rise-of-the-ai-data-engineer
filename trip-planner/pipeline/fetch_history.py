"""Step 1: save past forecasts and actual weather as raw JSON in Lakebase.

Run it from the job, or from the app if the job's network blocks Open-Meteo.
"""

from datetime import timedelta

from planner import db, open_meteo, store


def fetch_history(days=365):
    """Fetch both histories for every destination. Returns the names that failed."""
    with db.transaction() as cur:
        cur.execute("SELECT * FROM destinations ORDER BY id")
        destinations = cur.fetchall()
    failed = []
    for dest in destinations:
        end = open_meteo.local_today(dest) - timedelta(days=open_meteo.TRUTH_DELAY_DAYS)
        start = end - timedelta(days=days - 1)
        print(f"{dest['name']}: weather history from {start} to {end}. This can take a few minutes.")
        try:
            forecasts = open_meteo.fetch_past_forecasts(dest, start, end)
            actuals = open_meteo.fetch_actuals(dest, start, end)
        except open_meteo.WeatherError as err:
            print(f"{dest['name']}: {err}")
            failed.append(dest["name"])
            continue
        with db.transaction() as cur:
            store.save_raw_weather(cur, dest["id"], "past_forecasts", forecasts)
            store.save_raw_weather(cur, dest["id"], "actuals", actuals)
    return failed


if __name__ == "__main__":
    failures = fetch_history()
    if failures:
        raise SystemExit(f"Failed for: {', '.join(failures)}")
