"""Weather MCP server (FastMCP, streamable HTTP at /mcp).

The tools stay thin: weather_broker.py fetches and parses, predictions.py decides.
Every tool returns a dict with "ok". When "ok" is false, the dict carries
"error", "message" and "suggestion" instead of weather data.
"""

import functools
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

import predictions
import weather_broker as broker

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("weather-mcp")

mcp = FastMCP(
    name="weather-mcp-server",
    instructions=(
        "Weather tools for any location worldwide. Values are metric. When a result has "
        "ok=false, report the message and follow the suggestion; never invent weather data."
    ),
)


def clean_errors(tool):
    """Return failures as data so that the agent never sees a stack trace."""

    @functools.wraps(tool)
    def wrapper(*args, **kwargs):
        try:
            return {"ok": True, **tool(*args, **kwargs)}
        except broker.WeatherError as error:
            log.info("%s: %s: %s", tool.__name__, error.code, error.message)
            return {"ok": False, "error": error.code, "message": error.message,
                    "suggestion": error.suggestion}
        except Exception:
            log.exception("%s failed", tool.__name__)
            return {"ok": False, "error": "internal_error",
                    "message": "The weather tool failed unexpectedly.",
                    "suggestion": "Say that the weather is unavailable. Do not guess."}

    return wrapper


@mcp.tool
@clean_errors
def get_current_weather(location: str) -> dict:
    """Get the weather right now at a location.

    Args:
        location: City, optionally with state or country ("Austin, TX", "Athens, Greece"),
            a postal code, or "latitude,longitude".

    Returns:
        dict: location (the place that was matched), other_matches (places with the same
        name), source, observed_at_local, conditions, temperature_c, feels_like_c, humidity_pct,
        wind_kmh, wind_gust_kmh, precipitation_mm.
    """
    return broker.current_weather(location)


@mcp.tool
@clean_errors
def get_forecast(location: str, days: int = 7) -> dict:
    """Get the daily forecast, starting today.

    Args:
        location: City, postal code, or "latitude,longitude".
        days: Number of days including today, from 1 to 16.

    Returns:
        dict: location, source, today_local (today's date at the location), and days, a list with
        date, weekday, conditions, high_c, low_c, feels_like_high_c, feels_like_low_c,
        precipitation_chance_pct, precipitation_mm, snowfall_cm, max_wind_gust_kmh.
    """
    return broker.forecast(location, days)


@mcp.tool
@clean_errors
def predict_umbrella_needed(location: str, when: str = "today") -> dict:
    """Decide whether to bring an umbrella. Use for rain and umbrella questions.

    Rule per day: rain gear is needed when the chance of precipitation is at least 40%,
    or when at least 1 mm is expected with a chance of at least 20%. Two exceptions:
    snow calls for a hat and boots, and gusts above 50 km/h call for a hooded raincoat.
    Confidence is high up to 3 days ahead, medium up to 7, and low after that.

    Args:
        location: City, postal code, or "latitude,longitude".
        when: "today", "tomorrow", "this weekend", a weekday name, "YYYY-MM-DD", or
            "YYYY-MM-DD to YYYY-MM-DD". Resolved in the location's time zone.

    Returns:
        dict: location, source, umbrella_needed (true if any day needs one), and days, a list with
        date, weekday, umbrella_needed, bring, reason, confidence.
    """
    data = broker.forecast_for(location, when)
    days = [{"date": d["date"], "weekday": d["weekday"], **predictions.umbrella(d),
             "confidence": predictions.confidence(d["date"], data["today_local"])}
            for d in data["days"]]
    return {"location": data["location"], "other_matches": data["other_matches"],
            "source": data["source"],
            "umbrella_needed": any(d["umbrella_needed"] for d in days), "days": days}


@mcp.tool
@clean_errors
def get_travel_recommendation(location: str, when: str = "today") -> dict:
    """Rate the weather for a trip and say what to wear and pack.

    Use for jacket, packing and "is it a good day to go" questions.

    Rules per day: thunderstorms, freezing rain, 25+ mm of precipitation, 10+ cm of snow,
    75+ km/h gusts, or a feels-like temperature of 40 C and up or -20 C and down make the
    day "poor". Milder rain, snow, wind, heat or frost makes it "fair". Otherwise it is
    "good". Outer layer: a warm coat when the feels-like high is 8 C or below, otherwise a
    jacket when the feels-like low is 15 C or below, otherwise neither. The overall rating is that of the worst day.

    Args:
        location: City, postal code, or "latitude,longitude".
        when: "today", "tomorrow", "this weekend", a weekday name, "YYYY-MM-DD", or
            "YYYY-MM-DD to YYYY-MM-DD". Resolved in the location's time zone.

    Returns:
        dict: location, source, overall_rating, pack (combined list), and days, a list with date,
        weekday, conditions, high_c, low_c, precipitation_chance_pct, rating, problems,
        outer_layer, pack, confidence.
    """
    data = broker.forecast_for(location, when)
    shown = ("date", "weekday", "conditions", "high_c", "low_c", "precipitation_chance_pct")
    days = [{**{key: d[key] for key in shown}, **predictions.travel_day(d),
             "confidence": predictions.confidence(d["date"], data["today_local"])}
            for d in data["days"]]
    worst = max((d["rating"] for d in days), key=predictions.RATING_ORDER.get)
    pack = list(dict.fromkeys(item for d in days for item in d["pack"]))
    if "warm coat" in pack and "jacket" in pack:
        pack.remove("jacket")
    return {"location": data["location"], "other_matches": data["other_matches"],
            "source": data["source"],
            "overall_rating": worst, "pack": pack, "days": days}


@mcp.tool
@clean_errors
def compare_locations(locations: list[str], when: str = "today") -> dict:
    """Compare the weather in 2 to 5 places and rank them, best first.

    Ranked by the ratings of get_travel_recommendation (worst day first, then the number
    of problems), then by the highest chance of precipitation. Temperature preference is
    personal, so it is not scored beyond the extreme heat and cold rules.

    Args:
        locations: 2 to 5 cities, postal codes, or "latitude,longitude" strings.
        when: Same formats as get_travel_recommendation.

    Returns:
        dict: ranking (best first) with location, dates, source, overall_rating, problems, high_c, low_c,
        max_precipitation_chance_pct; and failed, the places that could not be compared.
    """
    if not 2 <= len(locations) <= 5:
        raise broker.WeatherError("invalid_input", "Give between 2 and 5 locations.")

    def fetch(location):
        try:
            return broker.forecast_for(location, when)
        except broker.WeatherError as error:
            return error

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(fetch, locations))

    ranking, failed = [], []
    for location, data in zip(locations, results):
        if isinstance(data, broker.WeatherError):
            failed.append({"location": location, "message": data.message,
                           "suggestion": data.suggestion})
            continue
        rated = [predictions.travel_day(d) for d in data["days"]]
        chances = [d["precipitation_chance_pct"] for d in data["days"]
                   if d["precipitation_chance_pct"] is not None]
        ranking.append({
            "location": data["location"],
            "dates": [d["date"] for d in data["days"]],
            "source": data["source"],
            "overall_rating": max((r["rating"] for r in rated), key=predictions.RATING_ORDER.get),
            "problems": [p for r in rated for p in r["problems"]],
            "high_c": max(d["high_c"] for d in data["days"]),
            "low_c": min(d["low_c"] for d in data["days"]),
            "max_precipitation_chance_pct": max(chances) if chances else None,
        })
    if not ranking:
        raise broker.WeatherError("no_results", "None of the locations could be compared. "
                                  + " ".join(dict.fromkeys(f["message"] for f in failed)))
    ranking.sort(key=lambda r: (predictions.RATING_ORDER[r["overall_rating"]],
                                len(r["problems"]), r["max_precipitation_chance_pct"] or 0))
    return {"ranking": ranking, "failed": failed}


@mcp.tool
@clean_errors
def get_weather_alerts(location: str) -> dict:
    """Get active severe-weather alerts from the US National Weather Service.

    US locations only. For anywhere else the result is ok=false with error "not_covered",
    which means unknown, not "no alerts".

    Args:
        location: US city, ZIP code, or "latitude,longitude".

    Returns:
        dict: location, alert_count, and alerts, a list with event, severity, headline,
        ends_at, instruction.
    """
    return broker.active_alerts(location)


@mcp.tool
@clean_errors
def get_historical_weather(location: str, start_date: str, end_date: str = "") -> dict:
    """Get the recorded daily weather for past dates.

    Args:
        location: City, postal code, or "latitude,longitude".
        start_date: First day, YYYY-MM-DD.
        end_date: Last day, YYYY-MM-DD. Leave empty for one day. At most 31 days.

    Returns:
        dict: location and days, with the same fields as get_forecast except the
        precipitation chance.
    """
    return broker.history(location, start_date, end_date)


@mcp.custom_route("/", methods=["GET"])
async def index(_: Request) -> JSONResponse:
    """Landing page, so that opening the app URL shows that the server is up."""
    return JSONResponse({"status": "running", "mcp_endpoint": "/mcp"})


if __name__ == "__main__":
    mcp.run(
        transport="http",
        host="0.0.0.0",
        port=int(os.environ.get("DATABRICKS_APP_PORT", "8000")),
        path="/mcp",
        # Each request stands alone, because some Databricks clients send no session id.
        stateless_http=True,
    )
