# Databricks notebook source
# MAGIC %md
# MAGIC # Trip planner pipeline
# MAGIC Fetches weather history, scores the forecasts with Spark, then checks upcoming trips.
# MAGIC Schedule this notebook as a daily job.

# COMMAND ----------

# MAGIC %pip install -q pg8000==1.31.8

# COMMAND ----------

dbutils.library.restartPython()   # so that nothing from an earlier run stays loaded

# COMMAND ----------

import os
import sys

sys.path.insert(0, os.path.dirname(os.getcwd()))   # the folder that holds planner/ and pipeline/

from pipeline.fetch_history import fetch_history
from pipeline.score_forecasts import run
from pipeline.watch_trips import watch_trips

# COMMAND ----------

failed = fetch_history()   # a failed place keeps its earlier data and score

# COMMAND ----------

CATALOG_SCHEMA = "workspace.trip_planner"
spark.sql("CREATE SCHEMA IF NOT EXISTS IDENTIFIER(:name)", args={"name": CATALOG_SCHEMA})
print(run(spark, f"{CATALOG_SCHEMA}."), "score rows written")
display(spark.table(f"{CATALOG_SCHEMA}.gold_forecast_scores"))

# COMMAND ----------

result = watch_trips()
print(result)
failed += result["failed"]
if failed:
    raise RuntimeError(f"Weather could not be fetched for: {', '.join(sorted(set(failed)))}")
