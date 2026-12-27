# Self-checking trip planner

An AI agent plans a trip around the weather, suggests a swap when rain threatens an outdoor visit, and shows how often forecasts like that have been right.

- **App:** https://trip-planner-7474644976239612.aws.databricksapps.com
- **Code:** https://github.com/nikososat/rise-of-the-ai-data-engineer/tree/main/trip-planner

The app runs on Databricks Free Edition, which stops apps after about 24 hours, so it may need a restart. Opening it needs a login to the Databricks workspace. The [screenshots](#evidence) show it working.

```mermaid
flowchart LR
    U[Traveller] --> A[Databricks App<br/>app.py]
    A --> G[Agent<br/>planner/agent.py]
    G --> M[GPT OSS 120B<br/>Databricks model serving]
    G --> L[(Lakebase<br/>trips, vectors, forecasts, proposals)]
    A --> L
    W[Wikipedia] --> A
    O[Open-Meteo] --> A
    O --> J[Daily job<br/>notebooks/run_pipeline.py]
    J --> S[Spark<br/>bronze, silver, gold] --> L
```

## Capstone requirements

| Requirement | Code | Evidence |
| --- | --- | --- |
| Spark data pipeline | `pipeline/score_forecasts.py`, run by `notebooks/run_pipeline.py`: raw weather to bronze, silver and gold Delta tables, then to Lakebase | [Pipeline and schedule](#1-the-pipeline-runs-on-databricks-and-is-scheduled-daily), [its results](#2-the-track-record) |
| Third-party API | `planner/open_meteo.py` (geocoding, forecast, air quality, past forecasts, actual weather) and `planner/wikimedia.py` (places) | [Forecast and places in the plan](#2-the-track-record) |
| Unstructured data | `planner/embed.py` and `planner/store.py`: Wikipedia texts are chunked, embedded with all-MiniLM-L6-v2 and searched by meaning with pgvector | The agent's `search_places` tool; the places it chose are in [the plan](#3-the-agent-acts-and-a-swap-is-suggested) |
| Databricks App with a frontend | `app.py` and `templates/index.html` | [Live app](#2-the-track-record) |
| Agent that searches and acts | `planner/agent.py`: 9 tools (below) | [Moves an item](#3-the-agent-acts-and-a-swap-is-suggested), [builds a packing list](#5-the-agent-builds-the-packing-list) |
| Tables for the chosen project | `sql/01_schema.sql`: users, trips, destinations, activities, itinerary_items, weather_snapshots and packing_items, plus tables for embeddings, proposals and scores | [The saved plan after a change](#4-the-approved-change-is-saved) |

**Agent tools**

- Search and read: `search_places`, `get_plan`, `get_forecast`, `get_track_record`
- Write: `add_item`, `move_item`, `remove_item`, `check_plan` (suggests swaps), `build_packing_list`

## Evidence

All screenshots are from the live Databricks workspace on 27 December 2026, for a trip to Athens from 29 December to 2 January.

### 1. The pipeline runs on Databricks and is scheduled daily

![The run_pipeline notebook with finished cells and a daily schedule](evidence/01_schedule.png)

The notebook runs from the Git folder and has a daily schedule at 08:00 Athens time. The runs shown here were started by hand; the first scheduled run was still to come.

### 2. The track record

![The trip plan and a table of how often forecasts were right](evidence/02_track_record.png)

The Spark job compared a year of past Athens forecasts with the actual weather. When rain was forecast one day ahead, it rained on 44 of 49 days. Seven days ahead, it rained on only 43 of 78.

### 3. The agent acts, and a swap is suggested

![The agent moves a visit to a rainy day and the page suggests a swap](evidence/03_swap_proposal.png)

To demonstrate a swap, I asked the agent to move the Temple of Athena Nike to Saturday, which was already forecast to be rainy. **The forecast itself did not change**, so the card shows 1.8 mm both now and at planning time. The app then suggested a drier day and said how far to trust the forecast. The same check runs in the daily job, to catch forecasts that do change.

### 4. The approved change is saved

![The plan after the swap was approved](evidence/04_change_approved.png)

After I approved, the temple moved to Friday and the National Historical Museum took its place on Saturday. Both moves are saved together or not at all.

### 5. The agent builds the packing list

![The packing list with a reason for each item](evidence/05_packing_list.png)

Each item has a reason that comes from the plan or the forecast.

### 6. Security scan

![The Databricks security scan with no open findings](evidence/06_security.png)

The Databricks scan of the deployed version has no open findings. An earlier version had three critical ones, about SQL built from strings, which have been fixed. A clean scan is not a guarantee.

### Not shown yet

**Was my advice right?** is still empty. It fills in when the actual weather for a day arrives, about six days later. For Saturday 2 January, that is around 8 January.

## How the agent stays honest

- It cannot approve its own proposals. Only the buttons on the page can.
- It never sees a trip id, so it cannot reach another person's trip.
- The advice and the scoring share one definition of rain: at least 1 mm in the local day.
- If rain forecasts for a place have been wrong more often than right, it suggests waiting instead of swapping.
- A day without a forecast is shown as unknown, never as good weather.

## Deploy

You need a Lakebase database and its connection URL, stored in a Databricks secret (scope `database`, key `lakebase-url`). The code contains no credentials.

1. **Tables.** In the Lakebase SQL editor, run `sql/01_schema.sql`. It uses its own `trip_planner` schema.
2. **Database access.** If the URL in the secret uses a different login from the one that created the tables, give that login access. Here it is `support_app_user`:

   ```sql
   GRANT USAGE ON SCHEMA trip_planner TO support_app_user;
   GRANT ALL ON ALL TABLES IN SCHEMA trip_planner TO support_app_user;
   ```

3. **Code.** In **Workspace**, create a Git folder from this repository.
4. **App.** In **Apps**, create a custom app named `trip-planner`. Do not deploy it yet.
5. **Secret access.** The app has its own service principal, which needs READ on the secret scope. Run this in a notebook:

   ```python
   from databricks.sdk import WorkspaceClient
   from databricks.sdk.service.workspace import AclPermission

   w = WorkspaceClient()
   app = w.apps.get("trip-planner")
   w.secrets.put_acl(scope="database", principal=app.service_principal_client_id,
                     permission=AclPermission.READ)
   ```

6. **Deploy** the app from the `trip-planner` folder inside the Git folder, then create a trip.
7. **Pipeline.** Run `notebooks/run_pipeline.py` on serverless compute, then schedule it daily. Change `CATALOG_SCHEMA` if you have no `workspace` catalog.

To update, push to GitHub, choose **Pull** in the Git folder, and deploy again.

## Technical choices

- **ONNX Runtime** runs the embedding model, without the much larger PyTorch. The model revision is pinned.
- **Exact versions** in `requirements.txt`. With loose versions, pip tried so many combinations that the app passed the 15-minute start limit.
- **pg8000**, a pure Python database driver. `psycopg2-binary` crashed the serverless notebook with "FATAL FIPS SELFTEST FAILURE".

## If a weather or place service refuses

Both services need no key, but they limit calls per network address, and cloud addresses are shared.

- **Open-Meteo, in the job:** run the fetch on your own computer, then run the notebook's scoring cell.
  `LAKEBASE_URL=<your Lakebase URL> python -m pipeline.fetch_history`
- **Wikipedia:** set `WIKIMEDIA_CONTACT` in `app.yaml` to your GitHub link, because Wikipedia limits anonymous clients more tightly. **Check the forecast** tries again to load missing places.

A failed fetch keeps the earlier data and scores.

## Limitations

- "Actual" weather is the ERA5 dataset, which blends observations with a model. It is not a local rain gauge, and it arrives about five days late.
- Wind, heat and air quality can trigger a swap, but only rain advice is scored.
- Indoor and outdoor labels come from words in the title and description. Places that cannot be labelled are left out.
- Each trip has one destination and lasts up to 16 days.

## Tests

    pip install -r requirements.txt pytest pyspark
    TEST_DATABASE_URL=postgresql://user:password@localhost:5432/scratch python -m pytest

They need Java and a local Postgres with pgvector, and they reset the `trip_planner` schema in it.
