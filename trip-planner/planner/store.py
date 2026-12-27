"""Reads and writes for destinations, activities, forecasts and embeddings."""

import json

EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
CHUNK_SIZE, CHUNK_OVERLAP = 800, 100

SNAPSHOT_COLUMNS = ("forecast_date", "lead_days", "precipitation_mm", "rain_chance_pct",
                    "temp_min_c", "temp_max_c", "wind_max_kmh", "us_aqi_max")


def save_destination(cur, dest):
    cur.execute("""INSERT INTO destinations (id, name, country, latitude, longitude, timezone)
                   VALUES (%(id)s, %(name)s, %(country)s, %(latitude)s, %(longitude)s, %(timezone)s)
                   ON CONFLICT (id) DO NOTHING""", dest)


def save_activities(cur, destination_id, activities):
    if activities:
        cur.insert_rows("""
            INSERT INTO activities (destination_id, source_id, name, description, setting, source_url)
            VALUES %s ON CONFLICT (destination_id, source_id) DO UPDATE SET
                name = EXCLUDED.name, description = EXCLUDED.description,
                setting = EXCLUDED.setting, source_url = EXCLUDED.source_url""",
            [(destination_id, a["source_id"], a["name"], a["description"], a["setting"],
              a.get("source_url")) for a in activities])


def save_forecast(cur, destination_id, days):
    """Append a fresh set of snapshots. Old ones stay, so changes can be shown."""
    cur.insert_rows("""
        INSERT INTO weather_snapshots (destination_id, forecast_date, lead_days, precipitation_mm,
            rain_chance_pct, temp_min_c, temp_max_c, wind_max_kmh, us_aqi_max) VALUES %s""",
        [(destination_id, *(d.get(c) for c in SNAPSHOT_COLUMNS)) for d in days])


def latest_forecast(cur, destination_id, start, end):
    """Return {date: newest snapshot} for a date range."""
    cur.execute("""SELECT DISTINCT ON (forecast_date) * FROM weather_snapshots
                   WHERE destination_id = %s AND forecast_date BETWEEN %s AND %s
                   ORDER BY forecast_date, fetched_at DESC, id DESC""", (destination_id, start, end))
    return {row["forecast_date"]: row for row in cur.fetchall()}


def save_raw_weather(cur, destination_id, kind, payload):
    """Keep only the newest response of each kind. The Delta tables hold the results."""
    cur.execute("DELETE FROM raw_weather WHERE destination_id = %s AND kind = %s", (destination_id, kind))
    cur.execute("INSERT INTO raw_weather (destination_id, kind, payload) VALUES (%s, %s, %s)",
                (destination_id, kind, json.dumps(payload)))


def chunk(text):
    step = CHUNK_SIZE - CHUNK_OVERLAP
    return [text[i:i + CHUNK_SIZE] for i in range(0, max(len(text) - CHUNK_OVERLAP, 1), step)]


def _vector(values):
    return "[" + ",".join(str(float(v)) for v in values) + "]"


def embed_new_activities(cur, encode):
    """Embed activities that have no vectors yet. encode: list of texts -> list of vectors."""
    cur.execute("""SELECT id, name, description FROM activities a WHERE NOT EXISTS
                   (SELECT 1 FROM activity_embeddings e WHERE e.activity_id = a.id)""")
    chunks = [(row["id"], i, text) for row in cur.fetchall()
              for i, text in enumerate(chunk(f"{row['name']}. {row['description']}"))]
    if chunks:
        vectors = encode([c[2] for c in chunks])
        cur.insert_rows("""INSERT INTO activity_embeddings
            (activity_id, chunk_index, chunk_text, embedding, model_name) VALUES %s""",
            [(*c, _vector(v), EMBEDDING_MODEL) for c, v in zip(chunks, vectors)],
            template="(%s, %s, %s, %s::vector, %s)")
    return len(chunks)


def search_activities(cur, encode, destination_id, query, setting=None, top_k=5):
    """Semantic search over one destination, optionally only indoor or outdoor places."""
    cur.execute("""
        SELECT a.id, a.name, a.setting, a.description, a.source_url,
               1 - MIN(e.embedding <=> %(v)s::vector) AS similarity
        FROM activity_embeddings e JOIN activities a ON a.id = e.activity_id
        WHERE a.destination_id = %(d)s AND (%(s)s::text IS NULL OR a.setting = %(s)s)
        GROUP BY a.id ORDER BY similarity DESC LIMIT %(k)s""",
        {"v": _vector(encode([query])[0]), "d": destination_id, "s": setting,
         "k": max(1, min(top_k, 20))})
    return cur.fetchall()
