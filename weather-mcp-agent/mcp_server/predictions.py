"""Decision rules that turn forecast days into advice.

Pure functions with no I/O. The thresholds are my own choices, kept in one
place so that they are easy to read, test and change.
"""

from datetime import date

UMBRELLA_CHANCE_PCT = 40       # bring one at or above this chance of precipitation
UMBRELLA_AMOUNT_MM = 1.0       # ...or at or above this expected amount
MIN_WET_CHANCE_PCT = 20        # the amount rule is ignored below this chance
UMBRELLA_MAX_GUST_KMH = 50     # above this an umbrella is likely to blow out

WARM_COAT_C = 8                # feels-like high at or below: warm coat
JACKET_C = 15                  # feels-like low at or below: jacket
HOT_C = 32                     # feels-like high at or above: heat advice

SNOW_CODES = {71, 73, 75, 77, 85, 86}
ICE_CODES = {56, 57, 66, 67}
STORM_CODES = {95, 96, 97, 99}


def confidence(day: str, today: str) -> str:
    """Forecast skill drops with lead time: high to 3 days, medium to 7, then low."""
    lead = (date.fromisoformat(day) - date.fromisoformat(today)).days
    return "high" if lead <= 3 else "medium" if lead <= 7 else "low"


def umbrella(day: dict) -> dict:
    """Decide whether one forecast day calls for an umbrella."""
    chance = day["precipitation_chance_pct"]
    amount = day["precipitation_mm"]
    amount_text = "amount not available" if amount is None else f"{amount} mm expected"
    amount = amount or 0
    gust = day["max_wind_gust_kmh"] or 0

    if chance is None:
        wet = amount >= UMBRELLA_AMOUNT_MM
        facts = f"{amount_text}, chance not available"
    else:
        wet = chance >= UMBRELLA_CHANCE_PCT or (
            amount >= UMBRELLA_AMOUNT_MM and chance >= MIN_WET_CHANCE_PCT)
        facts = f"{chance}% chance of precipitation, {amount_text}"

    if not wet:
        return {"umbrella_needed": False, "bring": "nothing for rain", "reason": facts}
    if day["weather_code"] in SNOW_CODES:
        return {"umbrella_needed": False, "bring": "hat and waterproof boots",
                "reason": f"{facts}, falling as snow"}
    if gust > UMBRELLA_MAX_GUST_KMH:
        return {"umbrella_needed": False, "bring": "hooded raincoat",
                "reason": f"{facts}, but wind of {gust} km/h is too strong for an umbrella"}
    return {"umbrella_needed": True, "bring": "umbrella", "reason": facts}


def _feels_like(day: dict) -> tuple[float, float]:
    """Feels-like (high, low), or the plain temperatures when the source has none."""
    high, low = day["feels_like_high_c"], day["feels_like_low_c"]
    return (day["high_c"] if high is None else high, day["low_c"] if low is None else low)


def clothing(day: dict) -> str:
    """A coat if even the warmest hour is cold, a jacket if only part of the day is."""
    high, low = _feels_like(day)
    if high <= WARM_COAT_C:
        return "warm coat"
    if low <= JACKET_C:
        return "jacket"
    return "no jacket"


def travel_day(day: dict) -> dict:
    """Rate one day as good, fair or poor and say what to pack.

    A 'severe' problem makes the day poor. One or more 'minor' problems make it fair.
    """
    severe, minor = [], []
    code = day["weather_code"]
    rain = day["precipitation_mm"] or 0
    snow = day["snowfall_cm"] or 0
    gust = day["max_wind_gust_kmh"] or 0
    high, low = _feels_like(day)

    if code in STORM_CODES:
        severe.append("thunderstorms")
    if code in ICE_CODES:
        severe.append("freezing rain")
    if snow >= 10:
        severe.append(f"heavy snow ({snow} cm)")
    elif snow >= 1:
        minor.append(f"snow ({snow} cm)")
    if rain >= 25:
        severe.append(f"heavy precipitation ({rain} mm)")
    elif rain >= 5 and snow < 1:
        minor.append(f"rain ({rain} mm)")
    if gust >= 75:
        severe.append(f"damaging gusts ({gust} km/h)")
    elif gust >= UMBRELLA_MAX_GUST_KMH:
        minor.append(f"strong gusts ({gust} km/h)")
    if high >= 40:
        severe.append(f"extreme heat (feels like {high} C)")
    elif high >= HOT_C:
        minor.append(f"heat (feels like {high} C)")
    if low <= -20:
        severe.append(f"extreme cold (feels like {low} C)")
    elif low <= -5:
        minor.append(f"hard frost (feels like {low} C)")

    rain_gear = umbrella(day)
    pack = [clothing(day)] if clothing(day) != "no jacket" else []
    if rain_gear["bring"] != "nothing for rain":
        pack.append(rain_gear["bring"])
    if high >= HOT_C:
        pack.append("water and sun protection")
    return {"rating": "poor" if severe else "fair" if minor else "good",
            "problems": severe + minor, "outer_layer": clothing(day), "pack": pack}


RATING_ORDER = {"good": 0, "fair": 1, "poor": 2}
