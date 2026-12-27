from datetime import date

import pytest

from planner import replan, rules, store, wikimedia, open_meteo

MON, TUE, WED = date(2027, 3, 1), date(2027, 3, 2), date(2027, 3, 3)
TODAY = date(2027, 2, 26)


def day(d, rain, **kw):
    return {"forecast_date": d, "lead_days": (d - TODAY).days, "precipitation_mm": rain,
            "temp_min_c": 8, "temp_max_c": 16, "wind_max_kmh": 10, **kw}


@pytest.fixture
def trip(cur, athens):
    store.save_activities(cur, 1, [
        {"source_id": "1", "name": "Filopappou Hill", "description": "A hill.", "setting": "outdoor"},
        {"source_id": "2", "name": "Acropolis Museum", "description": "A museum.", "setting": "indoor"}])
    store.save_forecast(cur, 1, [day(MON, 0), day(TUE, 0)])
    basis = store.latest_forecast(cur, 1, MON, TUE)
    cur.execute("INSERT INTO users (email) VALUES ('t@example.com') RETURNING id")
    cur.execute("INSERT INTO trips (user_id, destination_id, start_date, end_date) VALUES (%s,1,%s,%s) RETURNING id",
                (cur.fetchone()["id"], MON, WED))
    trip_id = cur.fetchone()["id"]
    cur.execute("SELECT id, setting FROM activities")
    ids = {r["setting"]: r["id"] for r in cur.fetchall()}
    for setting, d in (("outdoor", MON), ("indoor", TUE)):
        cur.execute("INSERT INTO itinerary_items (trip_id, activity_id, item_date, basis_snapshot_id) VALUES (%s,%s,%s,%s)",
                    (trip_id, ids[setting], d, basis[d]["id"]))
    return trip_id


def add_score(cur, hits, false_alarms, lead=3):
    cur.execute("INSERT INTO forecast_scores VALUES (1,%s,100,%s,%s,5,50,1.2,'2026-01-01','2026-04-10')",
                (lead, hits, false_alarms))


def dates(cur, trip_id):
    cur.execute("SELECT a.setting, i.item_date FROM itinerary_items i JOIN activities a ON a.id=i.activity_id WHERE trip_id=%s", (trip_id,))
    return {r["setting"]: r["item_date"] for r in cur.fetchall()}


def test_no_proposal_while_forecast_is_fine(cur, trip):
    assert replan.check_trip(cur, trip, TODAY) == {"proposals": [], "unknown_dates": []}


def test_rain_shift_proposes_swap_and_moves_only_after_approval(cur, trip):
    add_score(cur, 7, 3)
    store.save_forecast(cur, 1, [day(MON, 6.2), day(TUE, 0.1)])
    [p] = replan.check_trip(cur, trip, TODAY)["proposals"]
    assert p["action"] == "swap" and "7 times out of 10" in p["reason"]
    assert "When you planned it, the forecast was 0.0 mm" in p["reason"]
    assert dates(cur, trip) == {"outdoor": MON, "indoor": TUE}
    replan.decide(cur, p["id"], True)
    assert dates(cur, trip) == {"outdoor": TUE, "indoor": MON}
    with pytest.raises(replan.StaleProposal):
        replan.decide(cur, p["id"], True)
    assert replan.check_trip(cur, trip, TODAY)["proposals"] == []


def test_reject_moves_nothing(cur, trip):
    store.save_forecast(cur, 1, [day(MON, 6), day(TUE, 0)])
    [p] = replan.check_trip(cur, trip, TODAY)["proposals"]
    replan.decide(cur, p["id"], False)
    assert dates(cur, trip) == {"outdoor": MON, "indoor": TUE}


def test_poor_track_record_holds_instead_of_swapping(cur, trip):
    add_score(cur, 3, 7)
    store.save_forecast(cur, 1, [day(MON, 6), day(TUE, 0)])
    [p] = replan.check_trip(cur, trip, TODAY)["proposals"]
    assert p["action"] == "hold" and "waiting for a newer forecast" in p["reason"]


def test_edited_plan_makes_approval_fail_without_half_a_swap(cur, trip):
    store.save_forecast(cur, 1, [day(MON, 6), day(TUE, 0)])
    [p] = replan.check_trip(cur, trip, TODAY)["proposals"]
    cur.execute("UPDATE itinerary_items SET item_date=%s WHERE id=%s", (WED, p["swap_item_id"]))
    cur.connection.commit()
    cur.execute("SET search_path TO trip_planner, public")
    with pytest.raises(replan.StaleProposal):
        replan.decide(cur, p["id"], True)
    cur.connection.rollback()
    cur.execute("SET search_path TO trip_planner, public")
    assert dates(cur, trip) == {"outdoor": MON, "indoor": WED}


def test_missing_forecast_is_reported_not_assumed_fine(cur, trip):
    cur.execute("UPDATE itinerary_items SET item_date=%s WHERE item_date=%s", (WED, MON))
    assert replan.check_trip(cur, trip, TODAY)["unknown_dates"] == [WED]


def test_advice_is_checked_against_actual_weather(cur, trip):
    store.save_forecast(cur, 1, [day(MON, 6), day(TUE, 0)])
    replan.check_trip(cur, trip, TODAY)
    cur.execute("INSERT INTO daily_actuals VALUES (1,%s,4,15),(1,%s,2,15)", (MON, TUE))
    cur.execute("SELECT * FROM advice_checks")
    row = cur.fetchone()
    assert row["rain_call_was_right"] is True and row["swap_was_worth_it"] is False


def test_search_filters_by_setting(cur, trip):
    def encode(texts):
        return [[1.0 if "useum" in t else 0.0, 0.5] + [0.0] * 382 for t in texts]
    assert store.embed_new_activities(cur, encode) == 2
    assert store.embed_new_activities(cur, encode) == 0
    assert store.search_activities(cur, encode, 1, "museum")[0]["name"] == "Acropolis Museum"
    assert [r["setting"] for r in store.search_activities(cur, encode, 1, "museum", "outdoor")] == ["outdoor"]


def test_rules():
    assert rules.outdoor_problem(day(MON, 1.0)) == "rain"
    assert rules.outdoor_problem(day(MON, 0.9)) is None
    assert rules.outdoor_problem(day(MON, 0, us_aqi_max=150)) == "air"
    with pytest.raises(ValueError):
        rules.outdoor_problem(day(MON, None))
    assert rules.pick_score([{"lead_days": 3}, {"lead_days": 5}], 4)["lead_days"] == 5
    assert rules.pick_score([{"lead_days": 3}], 4) is None


def test_chunks_cover_text_with_overlap():
    text = "".join(chr(65 + i % 26) for i in range(1700))
    parts = store.chunk(text)
    assert parts[0] + "".join(p[store.CHUNK_OVERLAP:] for p in parts[1:]) == text
    assert store.chunk("short") == ["short"]


def test_classify():
    assert wikimedia.classify("Acropolis Museum", "archaeological museum") == "indoor"
    assert wikimedia.classify("National Garden, Athens", "public park") == "outdoor"
    assert wikimedia.classify("National Archaeological Museum, Athens", "museum in Greece") == "indoor"
    assert wikimedia.classify("Acropolis of Athens", "Ancient citadel above the city") == "outdoor"
    assert wikimedia.classify("Outdoor Sculpture Gallery of Psychiko", "") == "outdoor"
    assert wikimedia.classify("Siege of the Acropolis (1821–1822)", "siege") is None
    assert wikimedia.classify("Embassy of France", "diplomatic mission") is None


def test_quota_message_is_clean(monkeypatch):
    class R:
        status_code = 429
        def json(self):
            return {"error": True, "reason": "Daily API request limit exceeded."}
    monkeypatch.setattr(open_meteo._http, "get", lambda *a, **k: R())
    with pytest.raises(open_meteo.WeatherError, match="Daily API request limit"):
        open_meteo.geocode("Athens")


def test_past_forecasts_are_fetched_in_pieces_and_wait_out_bursts(monkeypatch):
    calls, waits = [], []

    class R:
        def __init__(self, status, body):
            self.status_code, self.body = status, body
        def json(self):
            return self.body

    def get(url, params, timeout):
        calls.append((params["start_date"], params["end_date"]))
        if len(calls) == 1:
            return R(429, {"error": True, "reason": "Too many concurrent requests"})
        names = ["time", *params["hourly"].split(",")]
        return R(200, {"hourly": {n: [params["start_date"]] for n in names}})

    monkeypatch.setattr(open_meteo._http, "get", get)
    monkeypatch.setattr(open_meteo.time, "sleep", waits.append)
    dest = {"latitude": 1, "longitude": 2, "timezone": "Europe/Athens"}
    out = open_meteo.fetch_past_forecasts(dest, date(2026, 1, 1), date(2026, 2, 5))
    assert calls == [("2026-01-01", "2026-01-30")] * 2 + [("2026-01-31", "2026-02-05")]
    assert waits == [5] and out["hourly"]["time"] == ["2026-01-01", "2026-01-31"]


def test_rate_limit_with_a_long_retry_after_does_not_hang(monkeypatch):
    """Runs the real HTTP client against a local server that says 'come back in 6 hours'."""
    import json
    import threading
    import time
    from http.server import BaseHTTPRequestHandler, HTTPServer
    answers = [429, 200]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status = answers.pop(0)
            body = json.dumps({"reason": "Daily API request limit exceeded.", "error": True} if status == 429
                              else {"results": []}).encode()
            self.send_response(status)
            self.send_header("Retry-After", "21600")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    session = open_meteo._session()
    session.mount("http://", session.get_adapter("https://"))
    monkeypatch.setattr(open_meteo, "_http", session)
    started = time.monotonic()
    try:
        assert open_meteo._get(url, {}, waits=(0,)) == {"results": []}
        answers.append(429)
        with pytest.raises(open_meteo.WeatherError, match="Daily"):
            open_meteo._get(url, {})
    finally:
        server.shutdown()
    assert time.monotonic() - started < 5
