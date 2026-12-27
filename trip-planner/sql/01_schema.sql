-- Trip planner schema. Safe to re-run: it only creates what is missing.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS trip_planner;
SET search_path TO trip_planner, public;

CREATE TABLE IF NOT EXISTS users (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email       TEXT NOT NULL UNIQUE,
    interests   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS destinations (
    id          BIGINT PRIMARY KEY,              -- Open-Meteo geocoding id
    name        TEXT NOT NULL,
    country     TEXT,
    latitude    DOUBLE PRECISION NOT NULL,
    longitude   DOUBLE PRECISION NOT NULL,
    timezone    TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS trips (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id        BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    destination_id BIGINT NOT NULL REFERENCES destinations(id),
    start_date     DATE NOT NULL,
    end_date       DATE NOT NULL,
    notes          TEXT NOT NULL DEFAULT '',
    CHECK (end_date >= start_date)
);

CREATE TABLE IF NOT EXISTS activities (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    destination_id BIGINT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
    source_id      TEXT NOT NULL,                -- e.g. Wikipedia page id
    name           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    setting        TEXT NOT NULL CHECK (setting IN ('indoor', 'outdoor')),
    source_url     TEXT,
    UNIQUE (destination_id, source_id)
);

CREATE TABLE IF NOT EXISTS activity_embeddings (
    activity_id BIGINT NOT NULL REFERENCES activities(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    chunk_text  TEXT NOT NULL,
    embedding   VECTOR(384) NOT NULL,
    model_name  TEXT NOT NULL,
    PRIMARY KEY (activity_id, chunk_index)
);
CREATE INDEX IF NOT EXISTS activity_embeddings_hnsw
    ON activity_embeddings USING hnsw (embedding vector_cosine_ops);

-- Append-only. Every forecast the planner sees is kept, so it can be checked later.
CREATE TABLE IF NOT EXISTS weather_snapshots (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    destination_id   BIGINT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
    forecast_date    DATE NOT NULL,
    fetched_at       TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    lead_days        INTEGER NOT NULL CHECK (lead_days >= 0),
    precipitation_mm DOUBLE PRECISION,
    rain_chance_pct  DOUBLE PRECISION,
    temp_min_c       DOUBLE PRECISION,
    temp_max_c       DOUBLE PRECISION,
    wind_max_kmh     DOUBLE PRECISION,
    us_aqi_max       DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS weather_snapshots_latest
    ON weather_snapshots (destination_id, forecast_date, fetched_at DESC);

CREATE TABLE IF NOT EXISTS itinerary_items (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id           BIGINT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    activity_id       BIGINT NOT NULL REFERENCES activities(id),
    item_date         DATE NOT NULL,
    basis_snapshot_id BIGINT REFERENCES weather_snapshots(id)  -- forecast it was planned on
);

CREATE TABLE IF NOT EXISTS packing_items (
    id      BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id BIGINT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    name    TEXT NOT NULL,
    reason  TEXT NOT NULL DEFAULT '',
    packed  BOOLEAN NOT NULL DEFAULT FALSE,
    UNIQUE (trip_id, name)
);

-- The agent writes here. Nothing in the itinerary moves until a person approves.
CREATE TABLE IF NOT EXISTS change_proposals (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    trip_id         BIGINT NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
    item_id         BIGINT NOT NULL REFERENCES itinerary_items(id) ON DELETE CASCADE,
    swap_item_id    BIGINT REFERENCES itinerary_items(id) ON DELETE CASCADE,
    from_date       DATE NOT NULL,
    to_date         DATE,
    action          TEXT NOT NULL CHECK (action IN ('swap', 'hold')),
    problem         TEXT NOT NULL,               -- rain, wind, heat, cold, air
    reason          TEXT NOT NULL,
    old_snapshot_id BIGINT REFERENCES weather_snapshots(id),
    new_snapshot_id BIGINT NOT NULL REFERENCES weather_snapshots(id),
    status          TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected', 'expired')),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at      TIMESTAMPTZ,
    CHECK (action = 'hold' OR (swap_item_id IS NOT NULL AND to_date IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_proposal_per_item
    ON change_proposals (item_id) WHERE status = 'pending';

-- Raw API responses. Fetching is separate from Spark, so it can run wherever
-- the network allows it (the app or the job).
CREATE TABLE IF NOT EXISTS raw_weather (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    destination_id BIGINT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('past_forecasts', 'actuals')),
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    payload        JSONB NOT NULL
);

-- Written by the Spark pipeline.
CREATE TABLE IF NOT EXISTS daily_actuals (
    destination_id   BIGINT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
    actual_date      DATE NOT NULL,
    precipitation_mm DOUBLE PRECISION NOT NULL,
    temp_max_c       DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (destination_id, actual_date)
);

CREATE TABLE IF NOT EXISTS forecast_scores (
    destination_id   BIGINT NOT NULL REFERENCES destinations(id) ON DELETE CASCADE,
    lead_days        INTEGER NOT NULL,
    days_scored      INTEGER NOT NULL,
    rain_hits        INTEGER NOT NULL,           -- said rain, it rained
    rain_false_alarms INTEGER NOT NULL,          -- said rain, stayed dry
    rain_misses      INTEGER NOT NULL,           -- said dry, it rained
    dry_hits         INTEGER NOT NULL,           -- said dry, stayed dry
    temp_max_mae_c   DOUBLE PRECISION NOT NULL,
    first_date       DATE NOT NULL,
    last_date        DATE NOT NULL,
    scored_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (destination_id, lead_days)
);

-- Was each piece of advice right? One row per rain proposal, once the day is known.
CREATE OR REPLACE VIEW advice_checks AS
SELECT p.id AS proposal_id, p.trip_id, p.action, p.status, p.from_date, p.to_date,
       a.precipitation_mm AS rain_on_from_date_mm,
       b.precipitation_mm AS rain_on_to_date_mm,
       a.precipitation_mm >= 1.0 AS rain_call_was_right,
       CASE WHEN p.action = 'swap' THEN
            a.precipitation_mm >= 1.0 AND b.precipitation_mm < 1.0
       END AS swap_was_worth_it
FROM change_proposals p
JOIN trips t ON t.id = p.trip_id
JOIN daily_actuals a ON a.destination_id = t.destination_id AND a.actual_date = p.from_date
LEFT JOIN daily_actuals b ON b.destination_id = t.destination_id AND b.actual_date = p.to_date
WHERE p.problem = 'rain';
