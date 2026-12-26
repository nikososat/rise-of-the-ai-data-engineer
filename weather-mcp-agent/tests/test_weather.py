"""Offline tests: requests.get is replaced by canned Open-Meteo and NWS responses."""

import asyncio
from datetime import date, timedelta

import pytest
import requests
from fastmcp import Client

import predictions
import weather_broker as broker
from weather_mcp_server import mcp

TODAY = date(2026, 12, 23)  # a Wednesday

AUSTINS = [
    {"name": "Austin", "latitude": 30.27, "longitude": -97.74, "country_code": "US",
     "admin1": "Texas", "country": "United States"},
    {"name": "Austin", "latitude": 43.67, "longitude": -92.97, "country_code": "US",
     "admin1": "Minnesota", "country": "United States"},
]
PARIS = {"name": "Paris", "latitude": 48.85, "longitude": 2.35, "country_code": "FR",
         "admin1": "Île-de-France", "country": "France"}


class Reply:
    def __init__(self, body, status=200):
        self.body, self.status_code = body, status

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


def forecast_body(**overrides):
    n = 16
    daily = {
        "time": [(TODAY + timedelta(days=i)).isoformat() for i in range(n)],
        "weather_code": [2] * n, "temperature_2m_max": [18.0] * n,
        "temperature_2m_min": [9.0] * n, "apparent_temperature_max": [17.0] * n,
        "apparent_temperature_min": [8.0] * n, "precipitation_probability_max": [10] * n,
        "precipitation_sum": [0.0] * n, "snowfall_sum": [0.0] * n,
        "wind_gusts_10m_max": [20.0] * n,
    }
    daily.update(overrides)
    return {"timezone": "America/Chicago", "daily": daily,
            "current": {"time": "2026-12-23T09:00", "temperature_2m": 12.0,
                        "relative_humidity_2m": 60, "apparent_temperature": 11.0,
                        "precipitation": 0.0, "weather_code": 3, "wind_speed_10m": 9.0,
                        "wind_gusts_10m": 15.0}}


@pytest.fixture
def api(monkeypatch):
    """Route fake requests by URL; tests override entries to simulate failures."""
    calls = []

    def nws_hour(i):
        rainy = 24 <= i < 48
        return {"startTime": f"2026-12-{23 + i // 24}T{i % 24:02}:00:00-06:00",
                "temperature": 5 + i % 24, "windSpeed": "10 to 15 km/h",
                "shortForecast": "Rain Showers Likely" if rainy else "Mostly Cloudy",
                "probabilityOfPrecipitation": {"value": 70 if rainy else 5},
                "relativeHumidity": {"value": 55}}

    routes = {
        broker.GEOCODING_URL: lambda p: Reply(
            {"results": AUSTINS} if p["name"] == "Austin"
            else {"results": [PARIS]} if p["name"] == "Paris" else {}),
        broker.FORECAST_URL: lambda p: Reply(forecast_body()),
        broker.NWS_POINTS_URL: lambda p: Reply({"properties": {
            "timeZone": "America/Chicago", "forecastHourly": "https://nws/hourly"}}),
        "https://nws/hourly": lambda p: Reply(
            {"properties": {"periods": [nws_hour(i) for i in range(77)]}}),
        broker.NWS_ALERTS_URL: lambda p: Reply({"features": [{"properties": {
            "event": "Flood Watch", "severity": "Severe", "headline": "Flood Watch until 6 PM",
            "ends": "2026-12-23T18:00:00-06:00", "instruction": "Move to higher ground."}}]}),
    }

    def fake_get(url, params, **_):
        calls.append(url)
        if url.startswith(broker.NWS_POINTS_URL):
            url = broker.NWS_POINTS_URL
        return routes[url](params)

    monkeypatch.setattr(requests, "get", fake_get)
    routes["calls"] = calls
    return routes


def call(tool, **arguments):
    async def go():
        async with Client(mcp) as client:
            return (await client.call_tool(tool, arguments)).data
    return asyncio.run(go())


def test_all_tools_are_listed_and_documented():
    async def go():
        async with Client(mcp) as client:
            return await client.list_tools()
    tools = asyncio.run(go())
    assert {t.name for t in tools} == {
        "get_current_weather", "get_forecast", "predict_umbrella_needed",
        "get_travel_recommendation", "compare_locations", "get_weather_alerts",
        "get_historical_weather"}
    # FastMCP moves each "Args" entry into the schema, where the agent reads it.
    for tool in tools:
        assert tool.description
        parameters = tool.model_dump(by_alias=True)["inputSchema"]["properties"]
        assert all(p.get("description") for p in parameters.values()), tool.name


# Locations

def test_state_abbreviation_picks_the_right_city(api):
    assert broker.resolve_location("Austin, MN")["latitude"] == 43.67
    assert broker.resolve_location("Austin, TX, USA")["latitude"] == 30.27


def test_ambiguous_name_lists_other_matches(api):
    place = broker.resolve_location("Austin")
    assert place["name"] == "Austin, Texas, United States"
    assert place["other_matches"] == ["Austin, Minnesota, United States"]


def test_wrong_state_is_an_error_not_another_city(api):
    result = call("get_current_weather", location="Austin, FR")
    assert result["ok"] is False and result["error"] == "location_not_found"
    assert "Austin, Texas" in result["suggestion"]


@pytest.mark.parametrize("bad", ["", " , ", "x", "95,10"])
def test_bad_locations(api, bad):
    assert call("get_current_weather", location=bad)["error"] == "invalid_input"


# Dates

@pytest.mark.parametrize("when, today, start, end", [
    ("today", TODAY, "2026-12-23", "2026-12-23"),
    ("Tomorrow", TODAY, "2026-12-24", "2026-12-24"),
    ("this weekend", TODAY, "2026-12-26", "2026-12-27"),
    ("this weekend", date(2026, 12, 26), "2026-12-26", "2026-12-27"),
    ("this weekend", date(2026, 12, 27), "2026-12-27", "2026-12-27"),
    ("wednesday", TODAY, "2026-12-23", "2026-12-23"),
    ("tuesday", TODAY, "2026-12-29", "2026-12-29"),
    ("2026-12-25 to 2026-12-26", TODAY, "2026-12-25", "2026-12-26"),
])
def test_dates(when, today, start, end):
    assert [d.isoformat() for d in broker.resolve_dates(when, today)] == [start, end]


@pytest.mark.parametrize("when, error", [
    ("someday", "invalid_input"), ("2026-12-01", "invalid_input"),
    ("2026-12-26 to 2026-12-25", "invalid_input"), ("2027-03-01", "out_of_range"),
])
def test_bad_dates(api, when, error):
    assert call("predict_umbrella_needed", location="Austin", when=when)["error"] == error


# Predictions

def day(**overrides):
    base = {"weather_code": 2, "high_c": 20, "low_c": 16, "feels_like_high_c": 20,
            "feels_like_low_c": 16, "precipitation_chance_pct": 0, "precipitation_mm": 0,
            "snowfall_cm": 0, "max_wind_gust_kmh": 10}
    return {**base, **overrides}


@pytest.mark.parametrize("changes, bring", [
    ({"precipitation_chance_pct": 39}, "nothing for rain"),
    ({"precipitation_chance_pct": 40}, "umbrella"),
    ({"precipitation_chance_pct": 25, "precipitation_mm": 3}, "umbrella"),
    ({"precipitation_chance_pct": 5, "precipitation_mm": 3}, "nothing for rain"),
    ({"precipitation_chance_pct": None, "precipitation_mm": 3}, "umbrella"),
    ({"precipitation_chance_pct": 80, "max_wind_gust_kmh": 60}, "hooded raincoat"),
    ({"precipitation_chance_pct": 80, "weather_code": 73}, "hat and waterproof boots"),
])
def test_umbrella_rule(changes, bring):
    assert predictions.umbrella(day(**changes))["bring"] == bring


@pytest.mark.parametrize("high, low, layer", [
    (22, 5, "jacket"), (6, -2, "warm coat"), (28, 19, "no jacket"),
])
def test_clothing_rule(high, low, layer):
    assert predictions.clothing(day(feels_like_high_c=high, feels_like_low_c=low)) == layer


@pytest.mark.parametrize("changes, rating", [
    ({}, "good"), ({"precipitation_mm": 8}, "fair"), ({"weather_code": 95}, "poor"),
    ({"snowfall_cm": 12}, "poor"), ({"feels_like_high_c": 41}, "poor"),
])
def test_travel_rating(changes, rating):
    assert predictions.travel_day(day(**changes))["rating"] == rating


def test_confidence_drops_with_lead_time():
    assert [predictions.confidence(d, "2026-12-23") for d in
            ("2026-12-26", "2026-12-27", "2026-12-31")] == ["high", "medium", "low"]


def test_weekend_jacket(api):
    result = call("get_travel_recommendation", location="Austin, TX", when="this weekend")
    assert result["ok"] and result["pack"] == ["jacket"]
    assert [d["weekday"] for d in result["days"]] == ["Saturday", "Sunday"]


def test_comparison_ranks_the_dry_place_first_and_reports_failures(api):
    def by_place(p):
        wet = p["latitude"] == 48.85
        return Reply(forecast_body(precipitation_sum=[9.0 if wet else 0.0] * 16))
    api[broker.FORECAST_URL] = by_place
    result = call("compare_locations", locations=["Paris", "Austin", "Atlantis"])
    assert [r["location"].split(",")[0] for r in result["ranking"]] == ["Austin", "Paris"]
    assert [f["location"] for f in result["failed"]] == ["Atlantis"]


# API behaviour

def test_forecast_length_and_missing_tail(api):
    assert len(call("get_forecast", location="Austin", days=3)["days"]) == 3
    assert call("get_forecast", location="Austin", days=17)["error"] == "invalid_input"
    broker._cache.clear()
    api[broker.FORECAST_URL] = lambda p: Reply(
        forecast_body(temperature_2m_max=[18.0] * 14 + [None] * 2))
    assert len(call("get_forecast", location="Austin", days=16)["days"]) == 14


def test_outage_is_retried_then_reported_cleanly(api):
    def down(_):
        raise requests.ConnectionError("secret internals")
    api[broker.FORECAST_URL] = down
    result = call("get_current_weather", location="Paris")
    assert result["error"] == "service_unavailable" and "secret" not in str(result)
    assert api["calls"].count(broker.FORECAST_URL) == broker.MAX_ATTEMPTS


def test_us_falls_back_to_nws_when_open_meteo_is_rate_limited(api):
    api[broker.FORECAST_URL] = lambda p: Reply({"error": True}, 429)
    now = call("get_current_weather", location="Austin")
    assert now["temperature_c"] == 5 and now["wind_kmh"] == 15 and "backup" in now["source"]
    rain = call("predict_umbrella_needed", location="Austin", when="tomorrow")
    assert rain["umbrella_needed"] and "amount not available" in rain["days"][0]["reason"]
    days = call("get_forecast", location="Austin")["days"]
    assert [(d["high_c"], d["low_c"]) for d in days] == [(28, 5)] * 3  # partial 4th day dropped
    assert call("get_travel_recommendation", location="Austin")["ok"]


def test_failed_backup_reports_the_original_problem(api):
    api[broker.FORECAST_URL] = lambda p: Reply({"error": True}, 429)
    api[broker.NWS_POINTS_URL] = lambda p: Reply({"detail": "x"}, 404)
    assert call("get_current_weather", location="Austin")["error"] == "rate_limited"


def test_temporary_failure_recovers(api):
    replies = iter([Reply({}, 503), Reply(forecast_body())])
    api[broker.FORECAST_URL] = lambda p: next(replies)
    assert call("get_current_weather", location="Austin")["ok"]


def test_rate_limit_and_html_error_page(api):
    api[broker.FORECAST_URL] = lambda p: Reply({"error": True}, 429)
    assert call("get_current_weather", location="Paris")["error"] == "rate_limited"
    api[broker.FORECAST_URL] = lambda p: Reply(ValueError("not json"), 200)
    assert call("get_current_weather", location="Austin")["error"] == "request_rejected"


def test_repeat_questions_use_the_cache(api):
    call("get_current_weather", location="Austin")
    call("get_forecast", location="Austin")
    assert len(api["calls"]) == 2  # one geocode, one forecast


def test_alerts_us_only(api):
    assert call("get_weather_alerts", location="Austin, TX")["alerts"][0]["event"] == "Flood Watch"
    assert call("get_weather_alerts", location="Paris")["error"] == "not_covered"


def test_history_input_rules(api):
    for start, end in [("2099-01-01", ""), ("2020-01-05", "2020-01-01"),
                       ("2020-01-01", "2020-03-01"), ("yesterday", "")]:
        assert call("get_historical_weather", location="Austin", start_date=start,
                    end_date=end)["error"] == "invalid_input"
