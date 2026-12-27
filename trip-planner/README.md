# Self-checking trip planner

Plans a trip around the weather, proposes a swap when the forecast changes, and shows how often its forecasts have been right.

```mermaid
flowchart LR
    U[Traveller] --> A[Databricks App<br/>app.py]
    A --> G[Agent<br/>planner/agent.py]
    G --> L[(Lakebase<br/>trips, vectors, forecasts, proposals)]
    A --> L
    W[Wikipedia] --> A
    O[Open-Meteo] --> A
    O --> J[Daily job<br/>notebooks/run_pipeline.py]
    J --> S[Spark<br/>bronze, silver, gold] --> L
```

## Capstone requirements

| Requirement | Where |
| --- | --- |
| Spark data pipeline | `pipeline/score_forecasts.py` scores a year of past forecasts against actual weather |
| Third-party API | Open-Meteo (weather, air quality, past forecasts) and Wikipedia (places), no keys needed |
| Unstructured data | Wikipedia texts, chunked, embedded with all-MiniLM-L6-v2 and searched with pgvector |
| App with a frontend | `app.py` and `templates/index.html` |
| Agent that acts | `planner/agent.py`: 9 tools that search, add, move, remove, check and pack |

## How the agent stays honest

- It cannot approve its own proposals. Only the buttons on the page can.
- It never sees a trip id, so it cannot reach another person's trip.
- The advice and the scoring share one definition of rain: at least 1 mm in the local day.
- If rain forecasts for a place have been wrong more often than right, it suggests waiting instead of swapping.
- A day without a forecast is shown as unknown, never as good weather.

## Deploy

1. **Tables.** In the Lakebase SQL editor, on the database that your `lakebase-url` secret points to, run `sql/01_schema.sql`. It uses its own `trip_planner` schema and changes nothing else.
2. **Files.** Upload this folder to your Databricks workspace.
3. **App.** Under **Compute > Apps**, create a custom app, deploy it from this folder, and open it. It reads the secret in scope `database`, key `lakebase-url`.
4. **First trip.** Create a trip in the app, so that there is a destination to score.
5. **Job.** Open `notebooks/run_pipeline.py`, change `CATALOG_SCHEMA` if you have no `workspace` catalog, and run it. Then schedule it daily.
6. **Agent.** Ask it "Plan my days around the weather".

## If a weather or place service refuses

Both services limit calls per network address, and cloud addresses are shared.

- **Open-Meteo, in the job:** run the fetch on your own computer, then run the notebook's scoring cell.
  `LAKEBASE_URL=<your Lakebase URL> python -m pipeline.fetch_history`
- **Wikipedia:** set `WIKIMEDIA_CONTACT` in `app.yaml` to your GitHub link, because Wikipedia limits anonymous clients more tightly. **Check the forecast** tries again to load missing places.

A failed fetch keeps the earlier data and scores.

## Database driver

The code uses `pg8000`, a pure Python driver. Do not switch to `psycopg2-binary`: it crashes Databricks serverless notebooks with "FATAL FIPS SELFTEST FAILURE".

## Limitations

- "Actual" weather is the ERA5 dataset, which blends observations with a model. It is not a local rain gauge, and it arrives about five days late.
- Wind, heat and air quality can trigger a swap, but only rain advice is scored.
- Indoor and outdoor labels come from words in the title and description. Places that cannot be labelled are left out.
- Each trip has one destination and lasts up to 16 days.

## Tests

    pip install -r requirements.txt pytest pyspark
    TEST_DATABASE_URL=postgresql://user:password@localhost:5432/scratch python -m pytest

They need Java and a local Postgres with pgvector, and they reset the `trip_planner` schema in it.
