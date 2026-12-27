"""All Open-Meteo calls. No API key is needed for non-commercial use."""

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

GEOCODING = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY = "https://air-quality-api.open-meteo.com/v1/air-quality"
PREVIOUS_RUNS = "https://previous-runs-api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"

LEADS = (1, 2, 3, 5, 7)   # days ahead that get scored
TRUTH_MODEL = "era5"      # kept separate from the forecast models being scored
TRUTH_DELAY_DAYS = 6      # ERA5 is published about 5 days late
CHUNK_DAYS = 30           # a year of past forecasts in one request times out
BUSY_WAITS = (5, 10, 20, 60)  # seconds to wait after a rate limit, in batch jobs


class WeatherError(RuntimeError):
    """A weather service failed or had no answer. The message is safe to show."""


def _session():
    session = requests.Session()
    # Without respect_retry_after_header=False, urllib3 obeys a rate limit's Retry-After
    # by itself and sleeps, which is hours for the daily limit. _get handles rate limits.
    retry = Retry(total=3, read=1, backoff_factor=1, status_forcelist=(500, 502, 503, 504),
                  respect_retry_after_header=False)
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


_http = _session()


def _get(url, params, waits=()):
    """GET as JSON. Batch jobs pass waits to sit out short rate limits; the app does not."""
    for wait in (*waits, None):
        try:
            response = _http.get(url, params=params, timeout=60 if waits else 20)
            body = response.json()
        except (requests.RequestException, ValueError) as err:
            raise WeatherError(f"Open-Meteo could not be reached ({type(err).__name__}).") from err
        if response.status_code != 429 or wait is None:
            break
        # Limits count per network address, and cloud machines often have several. A new
        # connection may leave from one that still has calls left, even for the daily limit.
        _http.close()
        print(f"Open-Meteo is busy ({body.get('reason')}). Trying again in {wait} seconds.")
        time.sleep(wait)
    if response.status_code != 200 or body.get("error"):
        raise WeatherError(f"Open-Meteo refused the request: {body.get('reason', response.status_code)}")
    return body


def geocode(name):
    """Return the best match for a place name, shaped like a destinations row."""
    results = _get(GEOCODING, {"name": name, "count": 1}).get("results")
    if not results:
        raise WeatherError(f"I could not find a place called {name!r}.")
    top = results[0]
    return {"id": top["id"], "name": top["name"], "country": top.get("country"),
            "latitude": top["latitude"], "longitude": top["longitude"],
            "timezone": top["timezone"]}


def _place(dest):
    return {"latitude": dest["latitude"], "longitude": dest["longitude"],
            "timezone": dest["timezone"]}


def local_today(dest):
    return datetime.now(ZoneInfo(dest["timezone"])).date()


def fetch_forecast(dest, days=14, waits=()):
    """Return one weather_snapshots-shaped dict per day, with air quality where known."""
    daily = _get(FORECAST, _place(dest) | {
        "forecast_days": days,
        "daily": "precipitation_sum,precipitation_probability_max,temperature_2m_min,"
                 "temperature_2m_max,wind_speed_10m_max"}, waits)["daily"]
    try:
        air = _daily_max_aqi(dest)
    except WeatherError:
        air = {}   # air quality is a bonus; the forecast is still usable without it
    today = local_today(dest)
    return [{
        "forecast_date": date.fromisoformat(day),
        "lead_days": max((date.fromisoformat(day) - today).days, 0),
        "precipitation_mm": daily["precipitation_sum"][i],
        "rain_chance_pct": daily["precipitation_probability_max"][i],
        "temp_min_c": daily["temperature_2m_min"][i],
        "temp_max_c": daily["temperature_2m_max"][i],
        "wind_max_kmh": daily["wind_speed_10m_max"][i],
        "us_aqi_max": air.get(day),
    } for i, day in enumerate(daily["time"])]


def _daily_max_aqi(dest):
    hourly = _get(AIR_QUALITY, _place(dest) | {"hourly": "us_aqi", "forecast_days": 5})["hourly"]
    worst = {}
    for stamp, value in zip(hourly["time"], hourly["us_aqi"]):
        if value is not None:
            worst[stamp[:10]] = max(value, worst.get(stamp[:10], 0))
    return worst


def fetch_past_forecasts(dest, start, end):
    """Hourly values as they were forecast 1 to 7 days before each hour."""
    fields = [f"{name}_previous_day{lead}" for lead in LEADS
              for name in ("precipitation", "temperature_2m")]
    hourly = {name: [] for name in ("time", *fields)}
    while start <= end:
        print(f"Fetching past forecasts from {start}")
        stop = min(start + timedelta(days=CHUNK_DAYS - 1), end)
        part = _get(PREVIOUS_RUNS, _place(dest) | {
            "hourly": ",".join(fields), "start_date": start.isoformat(),
            "end_date": stop.isoformat()}, BUSY_WAITS)["hourly"]
        for name in hourly:
            hourly[name] += part[name]
        start = stop + timedelta(days=1)
    return {"hourly": hourly}


def fetch_actuals(dest, start, end):
    """Hourly weather that happened, from the ERA5 reanalysis."""
    return _get(ARCHIVE, _place(dest) | {
        "hourly": "precipitation,temperature_2m", "models": TRUTH_MODEL,
        "start_date": start.isoformat(), "end_date": end.isoformat()}, BUSY_WAITS)
