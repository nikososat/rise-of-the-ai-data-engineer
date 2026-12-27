"""Weather rules. The planner's advice and the scoring both use these definitions."""

WET_DAY_MM = 1.0       # the usual climatology threshold for a "wet day"
MAX_WIND_KMH = 40.0
MAX_TEMP_C = 35.0
MIN_TEMP_C = 0.0
MAX_US_AQI = 100.0     # above this, US AQI is "unhealthy for sensitive groups"

MIN_RAIN_CALLS = 5     # fewer past rain forecasts than this say too little
MIN_PRECISION = 0.5    # below this, a rain forecast is wrong more often than right


def outdoor_problem(day):
    """Return why a day is bad for outdoor plans, or None if it is fine.

    Raises ValueError when rain is unknown, so missing data never reads as good weather.
    """
    if day.get("precipitation_mm") is None:
        raise ValueError(f"No rain forecast for {day.get('forecast_date')}")
    if day["precipitation_mm"] >= WET_DAY_MM:
        return "rain"
    if (day.get("wind_max_kmh") or 0) > MAX_WIND_KMH:
        return "wind"
    if day.get("temp_max_c") is not None:
        if day["temp_max_c"] > MAX_TEMP_C:
            return "heat"
        if day["temp_max_c"] < MIN_TEMP_C:
            return "cold"
    if (day.get("us_aqi_max") or 0) > MAX_US_AQI:
        return "air"
    return None


def pick_score(scores, lead_days):
    """Choose the score for this lead, or the nearest longer one (never flatter)."""
    longer = [s for s in scores if s["lead_days"] >= lead_days]
    return min(longer, key=lambda s: s["lead_days"]) if longer else None


def count(number, noun):
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def track_record(score):
    """Say how past rain forecasts did, in one sentence."""
    if score is None:
        return "I have no track record for forecasts this far ahead here."
    calls = score["rain_hits"] + score["rain_false_alarms"]
    lead = score["lead_days"]
    if calls < MIN_RAIN_CALLS:
        return (f"Rain was forecast {count(lead, 'day')} ahead only {count(calls, 'time')} in "
                f"{score['days_scored']} days here, too few to judge.")
    return (f"When rain was forecast {count(lead, 'day')} ahead here, it rained "
            f"{score['rain_hits']} times out of {calls}.")


def dry_record(score):
    """Say how often a dry forecast was wrong. This is the risk a rain-only record hides."""
    said_dry = score["dry_hits"] + score["rain_misses"]
    return (f"When it was forecast to stay dry {count(score['lead_days'], 'day')} ahead, it rained anyway "
            f"{score['rain_misses']} times out of {said_dry}.")


def rain_call_is_weak(score):
    """True when the record shows rain forecasts here are usually wrong."""
    if score is None:
        return False
    calls = score["rain_hits"] + score["rain_false_alarms"]
    return calls >= MIN_RAIN_CALLS and score["rain_hits"] / calls < MIN_PRECISION
