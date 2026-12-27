"""Step 2: Spark pipeline that scores past forecasts against what happened.

raw_weather (Lakebase) -> bronze -> silver_hourly -> silver_daily -> gold_scores -> Lakebase

Spark does the transformations and Delta tables. The small results go back to Lakebase
through planner/db.py, because Spark JDBC writes do not work reliably there.
"""

import json

from pyspark.sql import functions as F

from planner import db
from planner.open_meteo import LEADS
from planner.rules import WET_DAY_MM

# A local day has 23 to 25 hours when the clocks change.
MIN_HOURS = 23
BRONZE_SCHEMA = "destination_id long, kind string, fetched_at timestamp, payload string"


def load_raw():
    """Read the newest response of each kind for each destination."""
    with db.transaction() as cur:
        cur.execute("""SELECT DISTINCT ON (destination_id, kind)
                              destination_id, kind, fetched_at, payload
                       FROM raw_weather ORDER BY destination_id, kind, fetched_at DESC""")
        return [(r["destination_id"], r["kind"], r["fetched_at"], json.dumps(r["payload"]))
                for r in cur.fetchall()]


def _hourly(bronze, kind, fields):
    """Turn each response's parallel arrays into one row per hour."""
    schema = "hourly struct<time:array<string>," + ",".join(f"{f}:array<double>" for f in fields) + ">"
    arrays = ["time", *fields]
    return (bronze.where(F.col("kind") == kind)
            .select("destination_id", F.from_json("payload", schema).alias("p"))
            .select("destination_id",
                    F.explode(F.arrays_zip(*[F.col(f"p.hourly.{a}").alias(a) for a in arrays])).alias("h"))
            .select("destination_id", F.to_date(F.substring("h.time", 1, 10)).alias("day"),
                    *[F.col(f"h.{f}").alias(f) for f in fields]))


def silver_hourly(bronze):
    """One row per destination, hour and lead. Lead 0 is what really happened."""
    actual = _hourly(bronze, "actuals", ["precipitation", "temperature_2m"]).select(
        "destination_id", "day", F.lit(0).alias("lead_days"), "precipitation", "temperature_2m")
    fields = [f"{name}_previous_day{n}" for n in LEADS for name in ("precipitation", "temperature_2m")]
    wide = _hourly(bronze, "past_forecasts", fields)
    per_lead = F.explode(F.array(*[
        F.struct(F.lit(n).alias("lead_days"),
                 F.col(f"precipitation_previous_day{n}").alias("precipitation"),
                 F.col(f"temperature_2m_previous_day{n}").alias("temperature_2m"))
        for n in LEADS])).alias("f")
    return actual.unionByName(wide.select("destination_id", "day", per_lead)
                              .select("destination_id", "day", "f.*"))


def silver_daily(hourly):
    """Daily totals. Days with missing hours are dropped, because a gap would look dry."""
    return (hourly.groupBy("destination_id", "day", "lead_days")
            .agg(F.sum("precipitation").alias("precipitation_mm"),
                 F.max("temperature_2m").alias("temp_max_c"),
                 F.count("precipitation").alias("rain_hours"),
                 F.count("temperature_2m").alias("temp_hours"))
            .where((F.col("rain_hours") >= MIN_HOURS) & (F.col("temp_hours") >= MIN_HOURS))
            .drop("rain_hours", "temp_hours"))


def gold_scores(daily):
    """Count hits, false alarms and misses for each destination and lead."""
    actual = daily.where("lead_days = 0").select(
        "destination_id", "day", (F.col("precipitation_mm") >= WET_DAY_MM).alias("rained"),
        F.col("temp_max_c").alias("actual_max_c"))
    joined = (daily.where("lead_days > 0")
              .withColumn("said_rain", F.col("precipitation_mm") >= WET_DAY_MM)
              .join(actual, ["destination_id", "day"]))

    def count(condition):
        return F.sum(F.when(condition, 1).otherwise(0)).cast("int")

    said, rained = F.col("said_rain"), F.col("rained")
    return joined.groupBy("destination_id", "lead_days").agg(
        F.count("*").cast("int").alias("days_scored"),
        count(said & rained).alias("rain_hits"),
        count(said & ~rained).alias("rain_false_alarms"),
        count(~said & rained).alias("rain_misses"),
        count(~said & ~rained).alias("dry_hits"),
        F.avg(F.abs(F.col("temp_max_c") - F.col("actual_max_c"))).alias("temp_max_mae_c"),
        F.min("day").alias("first_date"), F.max("day").alias("last_date"))


SAVE_ACTUALS = """
    INSERT INTO daily_actuals (destination_id, actual_date, precipitation_mm, temp_max_c) VALUES %s
    ON CONFLICT (destination_id, actual_date) DO UPDATE SET
        precipitation_mm = EXCLUDED.precipitation_mm, temp_max_c = EXCLUDED.temp_max_c"""

SAVE_SCORES = """
    INSERT INTO forecast_scores (destination_id, lead_days, days_scored, rain_hits, rain_false_alarms,
                                 rain_misses, dry_hits, temp_max_mae_c, first_date, last_date) VALUES %s
    ON CONFLICT (destination_id, lead_days) DO UPDATE SET
        days_scored = EXCLUDED.days_scored, rain_hits = EXCLUDED.rain_hits,
        rain_false_alarms = EXCLUDED.rain_false_alarms, rain_misses = EXCLUDED.rain_misses,
        dry_hits = EXCLUDED.dry_hits, temp_max_mae_c = EXCLUDED.temp_max_mae_c,
        first_date = EXCLUDED.first_date, last_date = EXCLUDED.last_date, scored_at = now()"""


def run(spark, table_prefix, fmt="delta"):
    """Run every layer. table_prefix is like 'workspace.trip_planner.'."""
    raw = load_raw()
    if not raw:
        raise RuntimeError("raw_weather is empty. Run fetch_history first.")

    def save(df, name):
        df.write.format(fmt).mode("overwrite").option("overwriteSchema", "true") \
            .saveAsTable(table_prefix + name)
        return spark.table(table_prefix + name)

    bronze = save(spark.createDataFrame(raw, BRONZE_SCHEMA), "bronze_weather")
    hourly = save(silver_hourly(bronze), "silver_hourly")
    daily = save(silver_daily(hourly), "silver_daily")
    gold = save(gold_scores(daily), "gold_forecast_scores")

    actuals = daily.where("lead_days = 0").select(
        "destination_id", F.col("day").alias("actual_date"), "precipitation_mm", "temp_max_c").collect()
    scores = gold.select(
        "destination_id", "lead_days", "days_scored", "rain_hits", "rain_false_alarms", "rain_misses",
        "dry_hits", "temp_max_mae_c", "first_date", "last_date").collect()
    with db.transaction() as cur:
        cur.insert_rows(SAVE_ACTUALS, [tuple(r) for r in actuals])
        cur.insert_rows(SAVE_SCORES, [tuple(r) for r in scores])
    return len(scores)

