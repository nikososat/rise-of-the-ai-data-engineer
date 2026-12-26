"""Weather adapter: every HTTP call and all response parsing lives here.

Sources (neither needs an API key):
  * Open-Meteo - geocoding, current conditions, 16-day forecast, history
  * US National Weather Service (NWS) - severe-weather alerts, and a backup
    forecast when Open-Meteo is down or rate limited. US only.

Values are metric throughout: Celsius, km/h, mm, cm.
Every expected failure is raised as a WeatherError with a message that is safe
to show to an agent.
"""

import re
import threading
import time
from datetime import date, datetime, timedelta

import requests

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
NWS_ALERTS_URL = "https://api.weather.gov/alerts/active"
NWS_POINTS_URL = "https://api.weather.gov/points"
NWS_COUNTRIES = (None, "US", "PR", "GU", "VI", "AS", "MP")  # None: plain coordinates

USER_AGENT = "weather-mcp-server/1.0"
TIMEOUT_SECONDS = 6
MAX_ATTEMPTS = 3
MAX_FORECAST_DAYS = 16
MAX_HISTORY_DAYS = 31
GEOCODE_TTL_SECONDS = 24 * 3600
FORECAST_TTL_SECONDS = 10 * 60

WMO_CONDITIONS = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Freezing fog",
    51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle",
    56: "Light freezing drizzle", 57: "Freezing drizzle",
    61: "Light rain", 63: "Rain", 65: "Heavy rain",
    66: "Light freezing rain", 67: "Freezing rain",
    71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains",
    80: "Light rain showers", 81: "Rain showers", 82: "Violent rain showers",
    85: "Light snow showers", 86: "Heavy snow showers",
    95: "Thunderstorm", 96: "Thunderstorm with light hail",
    97: "Heavy thunderstorm", 99: "Thunderstorm with heavy hail",
}

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}
COUNTRY_ALIASES = {"usa": "us", "u.s.": "us", "u.s.a.": "us", "uk": "gb"}
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

_COORDINATES = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


class WeatherError(Exception):
    """An expected failure: bad input, unknown place, or the API is unavailable."""

    def __init__(self, code: str, message: str, suggestion: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.suggestion = suggestion


# --------------------------------------------------------------------------- HTTP

_cache: dict = {}
_cache_lock = threading.Lock()


def _get_json(url: str, params: dict, service: str) -> dict:
    """GET JSON, retrying timeouts, rate limits and 5xx with a short backoff."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = requests.get(
                url, params=params, timeout=TIMEOUT_SECONDS,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
        except requests.RequestException:
            response = None

        if response is not None and response.status_code < 500 and response.status_code != 429:
            break
        if attempt < MAX_ATTEMPTS:
            time.sleep(0.5 * 2 ** (attempt - 1))
    else:
        if response is not None and response.status_code == 429:
            raise WeatherError("rate_limited", f"{service} is rate limiting requests.",
                               "Try again later.")
        raise WeatherError("service_unavailable", f"{service} could not be reached.",
                           "Try again in a few minutes. Do not guess the weather.")

    try:
        body = response.json()
    except ValueError:
        body = None
    if response.status_code != 200 or not isinstance(body, dict):
        reason = ""
        if isinstance(body, dict):
            reason = str(body.get("reason") or body.get("detail") or "")
        raise WeatherError("request_rejected",
                           f"{service} rejected the request. {reason}".strip())
    return body


def _cached_json(url: str, params: dict, service: str, ttl: int) -> dict:
    key = (url, tuple(sorted(params.items())))
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
    body = _get_json(url, params, service)
    with _cache_lock:
        if len(_cache) > 500:
            _cache.clear()
        _cache[key] = (time.monotonic() + ttl, body)
    return body


# ---------------------------------------------------------------------- Locations

def _matches(place: dict, qualifier: str) -> bool:
    """True if a state/country qualifier such as 'TX' or 'France' fits the place."""
    wanted = qualifier.strip().lower()
    wanted = COUNTRY_ALIASES.get(wanted, wanted)
    state = US_STATES.get(qualifier.strip().upper())
    if state and place.get("country_code") == "US" and place.get("admin1") == state:
        return True
    names = (place.get("admin1"), place.get("admin2"), place.get("country"),
             place.get("country_code"))
    return wanted in {n.lower() for n in names if n}


def _label(place: dict) -> str:
    parts = [place.get("name"), place.get("admin1"), place.get("country")]
    return ", ".join(dict.fromkeys(p for p in parts if p))


def resolve_location(location: str) -> dict:
    """Turn 'Austin, TX', '60601' or '41.88,-87.63' into coordinates.

    Raises WeatherError('location_not_found') rather than falling back to a
    different place when the state or country does not match.
    """
    text = (location or "").strip()
    if not text:
        raise WeatherError("invalid_input", "No location was given.",
                           "Ask the user which city they mean.")

    coordinates = _COORDINATES.match(text)
    if coordinates:
        lat, lon = float(coordinates[1]), float(coordinates[2])
        if abs(lat) > 90 or abs(lon) > 180:
            raise WeatherError("invalid_input", f"'{text}' is not a valid latitude,longitude.")
        return {"name": f"{lat}, {lon}", "latitude": lat, "longitude": lon,
                "country_code": None, "other_matches": []}

    name, *qualifiers = [part.strip() for part in text.split(",") if part.strip()] or [""]
    if len(name) < 2:
        raise WeatherError("invalid_input", f"'{text}' is too short to look up.",
                           "Ask the user for a city name.")
    body = _cached_json(GEOCODING_URL,
                        {"name": name, "count": 20, "language": "en", "format": "json"},
                        "Open-Meteo geocoding", GEOCODE_TTL_SECONDS)
    places = body.get("results") or []
    fitting = [p for p in places if all(_matches(p, q) for q in qualifiers)]
    if not fitting:
        nearby = list(dict.fromkeys(_label(p) for p in places))[:3]
        hint = f"Did they mean: {'; '.join(nearby)}?" if nearby else "Check the spelling."
        raise WeatherError("location_not_found", f"Could not find a place called '{text}'.",
                           f"Ask the user to clarify the location. {hint}")

    best = fitting[0]
    others = [_label(p) for p in fitting[1:] if p.get("name") == best.get("name")]
    return {
        "name": _label(best),
        "latitude": best["latitude"],
        "longitude": best["longitude"],
        "country_code": best.get("country_code"),
        "other_matches": [o for o in dict.fromkeys(others) if o != _label(best)][:3],
    }


# -------------------------------------------------------------------------- Dates

def _iso(text: str) -> date:
    try:
        return date.fromisoformat(text.strip())
    except ValueError:
        raise WeatherError(
            "invalid_input", f"Could not understand the date '{text}'.",
            "Use today, tomorrow, this weekend, a weekday name, YYYY-MM-DD, "
            "or 'YYYY-MM-DD to YYYY-MM-DD'.") from None


def resolve_dates(when: str, today: date) -> tuple[date, date]:
    """Turn a phrase into an inclusive (start, end) range.

    `today` must be the current date at the location, not on the server.
    """
    text = (when or "today").strip().lower()
    if text in ("today", "tonight"):
        return today, today
    if text == "tomorrow":
        return today + timedelta(days=1), today + timedelta(days=1)
    if text in ("weekend", "this weekend", "the weekend"):
        if today.weekday() == 6:
            return today, today
        saturday = today + timedelta(days=5 - today.weekday())
        return saturday, saturday + timedelta(days=1)
    weekday = text.removeprefix("this ").strip()
    if weekday in WEEKDAYS:
        day = today + timedelta(days=(WEEKDAYS.index(weekday) - today.weekday()) % 7)
        return day, day
    if " to " in text:
        first, last = text.split(" to ", 1)
        start, end = _iso(first), _iso(last)
        if end < start:
            raise WeatherError("invalid_input", "The end date is before the start date.")
        return start, end
    day = _iso(text)
    return day, day


# ------------------------------------------------------------------------ Weather

def _at(series: dict, key: str, index: int):
    values = series.get(key) or []
    return values[index] if index < len(values) else None


def _parse_days(daily: dict) -> list[dict]:
    days = []
    for i, day in enumerate(daily.get("time") or []):
        code = _at(daily, "weather_code", i)
        days.append({
            "date": day,
            "weekday": date.fromisoformat(day).strftime("%A"),
            "conditions": WMO_CONDITIONS.get(code, "Unknown"),
            "weather_code": code,
            "high_c": _at(daily, "temperature_2m_max", i),
            "low_c": _at(daily, "temperature_2m_min", i),
            "feels_like_high_c": _at(daily, "apparent_temperature_max", i),
            "feels_like_low_c": _at(daily, "apparent_temperature_min", i),
            "precipitation_chance_pct": _at(daily, "precipitation_probability_max", i),
            "precipitation_mm": _at(daily, "precipitation_sum", i),
            "snowfall_cm": _at(daily, "snowfall_sum", i),
            "max_wind_gust_kmh": _at(daily, "wind_gusts_10m_max", i),
        })
    # Models can run out before day 16; a day without temperatures is not a forecast.
    return [d for d in days if d["high_c"] is not None and d["low_c"] is not None]


def _open_meteo(place: dict) -> dict:
    body = _cached_json(FORECAST_URL, {
        "latitude": place["latitude"], "longitude": place["longitude"],
        "timezone": "auto", "forecast_days": MAX_FORECAST_DAYS,
        "current": "temperature_2m,relative_humidity_2m,apparent_temperature,"
                   "precipitation,weather_code,wind_speed_10m,wind_gusts_10m",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "apparent_temperature_max,apparent_temperature_min,"
                 "precipitation_probability_max,precipitation_sum,snowfall_sum,"
                 "wind_gusts_10m_max",
    }, "Open-Meteo", FORECAST_TTL_SECONDS)
    now = body.get("current") or {}
    if not now.get("time") or not body.get("daily"):
        raise WeatherError("service_unavailable", "Open-Meteo returned an incomplete response.",
                           "Try again in a few minutes. Do not guess the weather.")
    return {
        "source": "Open-Meteo",
        "timezone": body.get("timezone"),
        "now": {
            "observed_at_local": now["time"],
            "conditions": WMO_CONDITIONS.get(now.get("weather_code"), "Unknown"),
            "temperature_c": now.get("temperature_2m"),
            "feels_like_c": now.get("apparent_temperature"),
            "humidity_pct": now.get("relative_humidity_2m"),
            "wind_kmh": now.get("wind_speed_10m"),
            "wind_gust_kmh": now.get("wind_gusts_10m"),
            "precipitation_mm": now.get("precipitation"),
        },
        "days": _parse_days(body["daily"]),
    }


def _code_from_text(text: str) -> int:
    """Closest WMO code for an NWS phrase such as 'Chance Rain Showers'."""
    text = text.lower()
    for words, code in ((("thunderstorm",), 95), (("freezing", "sleet", "ice"), 67),
                        (("snow", "flurries", "blizzard"), 73), (("rain", "shower"), 63),
                        (("drizzle",), 53), (("fog",), 45), (("partly", "mostly sunny"), 2),
                        (("cloudy",), 3)):
        if any(word in text for word in words):
            return code
    return 0


def _national_weather_service(place: dict) -> dict:
    """Backup forecast, built from hourly periods (about 6 days, US only)."""
    service = "The National Weather Service"
    point = _cached_json(
        f"{NWS_POINTS_URL}/{place['latitude']:.4f},{place['longitude']:.4f}", {},
        service, GEOCODE_TTL_SECONDS).get("properties") or {}
    hours = []
    if point.get("forecastHourly"):
        body = _cached_json(point["forecastHourly"], {"units": "si"}, service,
                            FORECAST_TTL_SECONDS)
        hours = (body.get("properties") or {}).get("periods") or []
    if not hours:
        raise WeatherError("service_unavailable", f"{service} returned no forecast.",
                           "Try again in a few minutes. Do not guess the weather.")

    def wind(hour):  # "15 km/h" or "10 to 15 km/h"
        return max((float(n) for n in re.findall(r"\d+", hour.get("windSpeed") or "")),
                   default=None)

    def value(hour, key):
        return (hour.get(key) or {}).get("value")

    by_date: dict = {}
    for hour in hours:
        by_date.setdefault(hour["startTime"][:10], []).append(hour)
    days = []
    for index, (day, group) in enumerate(by_date.items()):
        if index and len(group) < 12:
            continue  # the last day can be cut short, which would skew its high and low
        worst = max(group, key=lambda h: _code_from_text(h.get("shortForecast") or ""))
        temperatures = [h["temperature"] for h in group]
        chances = [value(h, "probabilityOfPrecipitation") for h in group]
        days.append({
            "date": day,
            "weekday": date.fromisoformat(day).strftime("%A"),
            "conditions": worst.get("shortForecast") or "Unknown",
            "weather_code": _code_from_text(worst.get("shortForecast") or ""),
            "high_c": max(temperatures),
            "low_c": min(temperatures),
            "feels_like_high_c": None,
            "feels_like_low_c": None,
            "precipitation_chance_pct": max((c for c in chances if c is not None), default=None),
            "precipitation_mm": None,
            "snowfall_cm": None,
            "max_wind_gust_kmh": max((w for w in map(wind, group) if w is not None),
                                     default=None),
        })
    first = hours[0]
    return {
        "source": "National Weather Service (backup: Open-Meteo was unavailable). "
                  "Hourly forecast; no amounts, feels-like values or gusts, only wind speed.",
        "timezone": point.get("timeZone"),
        "now": {
            "observed_at_local": first["startTime"][:16],
            "conditions": first.get("shortForecast") or "Unknown",
            "temperature_c": first["temperature"],
            "feels_like_c": None,
            "humidity_pct": value(first, "relativeHumidity"),
            "wind_kmh": wind(first),
            "wind_gust_kmh": None,
            "precipitation_mm": None,
        },
        "days": days,
    }


def _fetch(place: dict) -> dict:
    """Weather for a place: Open-Meteo first, then NWS if that fails in the US."""
    try:
        return _open_meteo(place)
    except WeatherError as error:
        temporary = error.code in ("rate_limited", "service_unavailable")
        if not temporary or place["country_code"] not in NWS_COUNTRIES:
            raise
        try:
            return _national_weather_service(place)
        except WeatherError:
            raise error from None


def _place_fields(place: dict, data: dict) -> dict:
    return {"location": place["name"], "other_matches": place["other_matches"],
            "timezone": data.get("timezone"), "source": data.get("source", "Open-Meteo")}


def current_weather(location: str) -> dict:
    """Current conditions for a location."""
    place = resolve_location(location)
    data = _fetch(place)
    return {**_place_fields(place, data), **data["now"]}


def forecast(location: str, days: int = 7) -> dict:
    """Daily forecast for the next `days` days, today included."""
    if not 1 <= days <= MAX_FORECAST_DAYS:
        raise WeatherError("invalid_input", f"days must be from 1 to {MAX_FORECAST_DAYS}.")
    place = resolve_location(location)
    data = _fetch(place)
    return {
        **_place_fields(place, data),
        "today_local": data["now"]["observed_at_local"][:10],
        "days": data["days"][:days],
    }


def forecast_for(location: str, when: str) -> dict:
    """Forecast for the days a phrase like 'tomorrow' or 'this weekend' covers."""
    data = forecast(location, MAX_FORECAST_DAYS)
    today = date.fromisoformat(data["today_local"])
    start, end = resolve_dates(when, today)
    if start < today:
        raise WeatherError("invalid_input", f"{start} is in the past.",
                           "Use get_historical_weather for past dates.")
    available = data["days"]
    if not available or end.isoformat() > available[-1]["date"]:
        last = available[-1]["date"] if available else "unknown"
        raise WeatherError("out_of_range", f"There is no forecast for {end} yet.",
                           f"The last forecast day is {last}. Do not guess beyond it.")
    data["days"] = [d for d in available if start.isoformat() <= d["date"] <= end.isoformat()]
    return data


def history(location: str, start_date: str, end_date: str) -> dict:
    """Recorded daily weather for a past date range."""
    start, end = _iso(start_date), _iso(end_date or start_date)
    if end < start:
        raise WeatherError("invalid_input", "The end date is before the start date.")
    if (end - start).days >= MAX_HISTORY_DAYS:
        raise WeatherError("invalid_input", f"Ask for at most {MAX_HISTORY_DAYS} days at a time.")
    if end >= datetime.now().date():
        raise WeatherError("invalid_input", "Historical weather needs dates in the past.",
                           "Use get_forecast for today and later.")
    place = resolve_location(location)
    body = _cached_json(ARCHIVE_URL, {
        "latitude": place["latitude"], "longitude": place["longitude"], "timezone": "auto",
        "start_date": start.isoformat(), "end_date": end.isoformat(),
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                 "apparent_temperature_max,apparent_temperature_min,"
                 "precipitation_sum,snowfall_sum,wind_gusts_10m_max",
    }, "Open-Meteo archive", GEOCODE_TTL_SECONDS)
    days = _parse_days(body.get("daily") or {})
    for day in days:
        del day["precipitation_chance_pct"]  # a past day has no probability
    if not days:
        raise WeatherError("out_of_range", "No recorded data for those dates yet.",
                           "The archive runs a few days behind. Try earlier dates.")
    return {**_place_fields(place, body), "days": days}


def active_alerts(location: str) -> dict:
    """Active US National Weather Service alerts at a location."""
    place = resolve_location(location)
    if place["country_code"] not in NWS_COUNTRIES:
        raise WeatherError("not_covered", f"Alerts cover the US only, not {place['name']}.",
                           "Say that alerts are unavailable there, not that there are none.")
    body = _get_json(NWS_ALERTS_URL,
                     {"point": f"{place['latitude']:.4f},{place['longitude']:.4f}"},
                     "The National Weather Service")
    alerts = []
    for feature in body.get("features") or []:
        props = feature.get("properties") or {}
        alerts.append({
            "event": props.get("event"),
            "severity": props.get("severity"),
            "headline": props.get("headline"),
            "ends_at": props.get("ends") or props.get("expires"),
            "instruction": (props.get("instruction") or "")[:600] or None,
        })
    return {"location": place["name"], "other_matches": place["other_matches"],
            "alert_count": len(alerts), "alerts": alerts}
