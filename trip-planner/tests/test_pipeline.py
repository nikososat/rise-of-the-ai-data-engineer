from datetime import date, timedelta

import pytest
from pyspark.sql import SparkSession

from pipeline import score_forecasts
from planner import store
from planner.open_meteo import LEADS

START = date(2026, 3, 1)


@pytest.fixture(scope="session")
def spark(tmp_path_factory):
    session = (SparkSession.builder.master("local[2]")
               .config("spark.sql.shuffle.partitions", 2).config("spark.ui.enabled", False)
               .config("spark.sql.warehouse.dir", str(tmp_path_factory.mktemp("wh"))).getOrCreate())
    yield session
    session.stop()


def series(daily_values):
    return [v / 24 if v is not None else None for v in daily_values for _ in range(24)]


def test_scores_match_hand_counted_days(cur, athens, spark):
    # day:       hit, false alarm, miss, dry, incomplete
    actual =    [5.0, 0.0, 3.0, 0.0, 9.0]
    forecast =  [4.0, 2.0, 0.0, 0.5, 9.0]
    times = [f"{START + timedelta(days=d)}T{h:02d}:00" for d in range(5) for h in range(24)]
    past = {"time": times}
    for lead in LEADS:
        rain = series(forecast)
        rain[-1] = None
        rain[-2] = None      # the fifth day misses two hours
        past[f"precipitation_previous_day{lead}"] = rain
        past[f"temperature_2m_previous_day{lead}"] = [12.0] * 120
    store.save_raw_weather(cur, 1, "past_forecasts", {"hourly": {"time": []}})   # older, ignored
    store.save_raw_weather(cur, 1, "past_forecasts", {"hourly": past})
    store.save_raw_weather(cur, 1, "actuals", {"hourly": {
        "time": times, "precipitation": series(actual), "temperature_2m": [10.0] * 120}})
    cur.connection.commit()

    for _ in range(2):       # a second run must not duplicate anything
        assert score_forecasts.run(spark, "default.", fmt="parquet") == len(LEADS)
    cur.execute("SELECT * FROM trip_planner.forecast_scores WHERE lead_days = 3")
    s = cur.fetchone()
    assert (s["days_scored"], s["rain_hits"], s["rain_false_alarms"], s["rain_misses"], s["dry_hits"]) == (4, 1, 1, 1, 1)
    assert s["temp_max_mae_c"] == pytest.approx(2.0)
    cur.execute("SELECT count(*) AS n FROM trip_planner.daily_actuals")
    assert cur.fetchone()["n"] == 5
