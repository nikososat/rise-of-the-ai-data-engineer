import json
from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest

import app as web
from planner import agent, db, embed, open_meteo, trips, wikimedia

TODAY = date(2027, 2, 26)
MON, TUE = date(2027, 3, 1), date(2027, 3, 2)
ME, OTHER = {"X-Forwarded-Email": "me@example.com"}, {"X-Forwarded-Email": "other@example.com"}


@pytest.fixture
def rain():
    return {MON: 0.0, TUE: 0.0}


@pytest.fixture
def client(monkeypatch, rain):
    monkeypatch.setattr(open_meteo, "local_today", lambda dest: TODAY)
    monkeypatch.setattr(open_meteo, "geocode", lambda name: {
        "id": 1, "name": "Athens", "country": "Greece", "latitude": 37.98, "longitude": 23.73,
        "timezone": "Europe/Athens"})
    monkeypatch.setattr(open_meteo, "fetch_forecast", lambda dest, days, waits=(): [
        {"forecast_date": d, "lead_days": (d - open_meteo.local_today(dest)).days, "precipitation_mm": mm, "rain_chance_pct": 90 if mm else 5,
         "temp_min_c": 8, "temp_max_c": 15, "wind_max_kmh": 10, "us_aqi_max": 40} for d, mm in rain.items()])
    monkeypatch.setattr(wikimedia, "nearby_activities", lambda lat, lon: [
        {"source_id": "1", "name": "Acropolis of Athens", "description": "Ancient citadel.", "setting": "outdoor"},
        {"source_id": "2", "name": "Acropolis Museum", "description": "A museum.", "setting": "indoor"}])
    monkeypatch.setattr(embed, "encode", lambda texts: [[1.0 if "useum" in t else 0.1, 0.5] + [0.0] * 382 for t in texts])
    return web.app.test_client()


@pytest.fixture
def trip_id(client):
    r = client.post("/api/trips", headers=ME, json={"place": "Athens", "start": "2027-03-01", "end": "2027-03-03", "interests": "history"})
    assert r.status_code == 201 and r.json["warnings"] == []
    return r.json["id"]


def tool(trip_id, name, **args):
    with db.transaction() as cur:
        trip = trips.get_trip(cur, trip_id, "me@example.com")
    return json.loads(agent.call_tool(name, json.dumps(args), trip))


def fill(trip_id):
    ids = {p["setting"]: p["activity_id"] for p in tool(trip_id, "search_places", query="x", setting="any")["result"]}
    tool(trip_id, "add_item", activity_id=ids["outdoor"], date="2027-03-01")
    tool(trip_id, "add_item", activity_id=ids["indoor"], date="2027-03-02")
    return ids


def test_whole_story_from_plan_to_approved_swap(client, trip_id, rain):
    fill(trip_id)
    assert client.post(f"/api/trips/{trip_id}/check", headers=ME, json={}).json == {"proposals": 0, "unknown_dates": []}
    rain[MON] = 7.5
    assert client.post(f"/api/trips/{trip_id}/check", headers=ME, json={}).json["proposals"] == 1
    view = client.get(f"/api/trips/{trip_id}", headers=ME).json
    assert [d["known"] for d in view["days"]] == [True, True, False]
    assert [i["name"] for i in view["plan"]] == ["Acropolis of Athens", "Acropolis Museum"]
    pid = view["proposals"][0]["id"]
    assert client.post(f"/api/trips/{trip_id}/proposals/{pid}", headers=OTHER, json={"approve": True}).status_code == 400
    assert client.post(f"/api/trips/{trip_id}/proposals/{pid}", headers=ME, json={"approve": "yes"}).status_code == 400
    assert client.post(f"/api/trips/{trip_id}/proposals/{pid}", headers=ME, json={"approve": True}).json == {"status": "approved"}
    view = client.get(f"/api/trips/{trip_id}", headers=ME).json
    assert [i["name"] for i in view["plan"]] == ["Acropolis Museum", "Acropolis of Athens"] and view["proposals"] == []


def test_people_cannot_reach_each_others_trips(client, trip_id):
    assert client.get("/api/trips", headers=OTHER).json == []
    for call in (client.get(f"/api/trips/{trip_id}", headers=OTHER),
                 client.post(f"/api/trips/{trip_id}/check", headers=OTHER, json={}),
                 client.post(f"/api/trips/{trip_id}/chat", headers=OTHER, json={"message": "hi"})):
        assert call.status_code == 400
    assert client.get("/api/trips").status_code == 401


def test_tools_refuse_bad_requests_cleanly(client, trip_id):
    ids = fill(trip_id)
    assert "outside the trip" in tool(trip_id, "add_item", activity_id=ids["outdoor"], date="2028-01-01")["error"]
    assert "already in the plan" in tool(trip_id, "add_item", activity_id=ids["outdoor"], date="2027-03-02")["error"]
    assert "no place 999" in tool(trip_id, "add_item", activity_id=999, date="2027-03-02")["error"]
    assert "no item" in tool(trip_id, "remove_item", item_id=999)["error"]
    assert "Bad arguments" in tool(trip_id, "add_item", date="soon")["error"]
    assert "no tool" in tool(trip_id, "approve")["error"]


def test_packing_list_follows_forecast(client, trip_id, rain):
    fill(trip_id)
    names = [i["name"] for i in tool(trip_id, "build_packing_list")["result"]]
    assert names == ["Walking shoes", "Warm coat"]
    rain[TUE] = 5
    tool(trip_id, "check_plan")
    assert "Umbrella or rain jacket" in [i["name"] for i in tool(trip_id, "build_packing_list")["result"]]


def test_agent_loop_runs_tools_and_reads_list_content(client, trip_id):
    call = NS(id="c1", function=NS(name="get_forecast", arguments="{}"))
    replies = [NS(content=[{"type": "reasoning", "summary": []}], tool_calls=[call]),
               NS(content=[{"type": "reasoning", "summary": []}, {"type": "text", "text": "Both days look dry."}], tool_calls=None)]
    seen = []

    def create(**kwargs):
        seen.append(list(kwargs["messages"]))
        return NS(choices=[NS(message=replies.pop(0))])
    fake = NS(chat=NS(completions=NS(create=create)))
    with db.transaction() as cur:
        trip = trips.get_trip(cur, trip_id, "me@example.com")
    assert agent.answer(trip, [], "Will it rain?", fake) == {"reply": "Both days look dry.", "tools": ["get_forecast"]}
    result = json.loads(seen[1][-1]["content"])
    assert result["ok"] and result["result"][2]["known"] is False
    assert "2027-02-26" in seen[0][0]["content"] and "history" in seen[0][0]["content"]


def test_trip_is_still_created_when_wikipedia_and_weather_fail(client, monkeypatch):
    def fail(error):
        def inner(*a, **k):
            raise error
        return inner
    monkeypatch.setattr(wikimedia, "nearby_activities", fail(wikimedia.PlacesError("Busy.")))
    monkeypatch.setattr(open_meteo, "fetch_forecast", fail(open_meteo.WeatherError("Limit.")))
    r = client.post("/api/trips", headers=ME, json={"place": "Athens", "start": "2027-03-01", "end": "2027-03-01"})
    assert r.status_code == 201 and len(r.json["warnings"]) == 2


def test_watch_job_proposes_for_upcoming_trips(client, rain, monkeypatch):
    from pipeline.watch_trips import watch_trips
    soon = date.today() + timedelta(days=3)
    monkeypatch.setattr(open_meteo, "local_today", lambda dest: date.today())
    rain.clear(); rain.update({soon: 0.0, soon + timedelta(days=1): 0.0})
    r = client.post("/api/trips", headers=ME, json={"place": "Athens", "start": str(soon), "end": str(soon + timedelta(days=1))})
    ids = {p["setting"]: p["activity_id"] for p in tool(r.json["id"], "search_places", query="x", setting="any")["result"]}
    tool(r.json["id"], "add_item", activity_id=ids["outdoor"], date=str(soon))
    tool(r.json["id"], "add_item", activity_id=ids["indoor"], date=str(soon + timedelta(days=1)))
    rain[soon] = 9
    assert watch_trips() == {"proposals": 1, "failed": []}


def test_check_loads_places_that_failed_earlier(client, monkeypatch):
    good = wikimedia.nearby_activities

    def busy(*a, **k):
        raise wikimedia.PlacesError("Busy.")
    monkeypatch.setattr(wikimedia, "nearby_activities", busy)
    r = client.post("/api/trips", headers=ME, json={"place": "Athens", "start": "2027-03-01", "end": "2027-03-02"})
    monkeypatch.setattr(wikimedia, "nearby_activities", good)
    client.post(f"/api/trips/{r.json['id']}/check", headers=ME, json={})
    assert len(tool(r.json["id"], "search_places", query="x", setting="any")["result"]) == 2


def test_partial_wikipedia_answers_are_kept(monkeypatch):
    pages = [{"query": {"pages": [{"pageid": 7, "index": 1, "title": "Acropolis Museum", "description": "museum"}]},
              "continue": {"excontinue": 1}}]

    def get(params):
        if not pages:
            raise wikimedia.PlacesError("Busy.")
        return pages.pop()
    monkeypatch.setattr(wikimedia, "_get", get)
    assert [p["description"] for p in wikimedia.nearby_activities(1, 2)] == ["museum"]
    with pytest.raises(wikimedia.PlacesError):
        wikimedia.nearby_activities(1, 2)


def test_real_client_calls_databricks_model_serving(client, trip_id, monkeypatch):
    """Uses the installed openai and databricks-sdk packages against a local stand-in server."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.update(path=self.path, auth=self.headers["Authorization"],
                        body=json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            reply = json.dumps({"id": "1", "object": "chat.completion", "created": 1, "model": "m", "choices": [
                {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": [
                    {"type": "reasoning", "summary": []}, {"type": "text", "text": "Hello."}]}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("DATABRICKS_HOST", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("DATABRICKS_TOKEN", "test-token")
    try:
        r = client.post(f"/api/trips/{trip_id}/chat", headers=ME, json={"message": "hi"})
    finally:
        server.shutdown()
    assert r.json == {"reply": "Hello.", "tools": []}
    assert seen["path"] == "/serving-endpoints/chat/completions" and seen["auth"] == "Bearer test-token"
    assert len(seen["body"]["tools"]) == 9


def test_trip_survives_a_failed_model_download(client, monkeypatch):
    def fail(texts):
        raise embed.EmbeddingError("No model.")
    monkeypatch.setattr(embed, "encode", fail)
    r = client.post("/api/trips", headers=ME, json={"place": "Athens", "start": "2027-03-01", "end": "2027-03-02"})
    assert r.status_code == 201 and "No model." in r.json["warnings"][0]
    assert tool(r.json["id"], "search_places", query="x", setting="any") == {"ok": False, "error": "No model."}
