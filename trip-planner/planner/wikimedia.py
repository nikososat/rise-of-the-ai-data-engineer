"""Nearby attractions from Wikipedia, with an indoor or outdoor label."""

import os
import re
import time

import requests

API = "https://en.wikipedia.org/w/api.php"
# Wikipedia limits clients that give no contact more tightly. Set this to a public link,
# such as the project's GitHub page.
CONTACT = os.environ.get("WIKIMEDIA_CONTACT", "student project")
HEADERS = {"User-Agent": f"TripPlannerCapstone/1.0 ({CONTACT})"}

TRIES, MAX_WAIT_S = 4, 20


class PlacesError(RuntimeError):
    """Wikipedia failed. The message is safe to show."""


MUSEUM = re.compile(r"\b(museum|gallery)\b", re.I)
INDOOR = re.compile(r"\b(theat(?:re|er)|cinema|library|church|cathedral|mosque|synagogue|aquarium|"
                    r"opera|concert hall|shopping|arcade|market hall|palace)\b", re.I)
OUTDOOR = re.compile(r"\b(park|gardens?|beach|hill|mountain|mount|lake|river|trail|square|"
                     r"archaeological site|ruins?|temple|monument|acropolis|citadel|agora|castle|"
                     r"fortress|ancient|open-air|outdoor|zoo|stadium|viewpoint|forest|island|bridge|"
                     r"cemetery|neighbou?rhood)\b", re.I)
NOT_A_PLACE = re.compile(r"\b(siege|battle|war|olympics|championships?|contest|festival|club|"
                         r"ministry|university|institute|embassy|company|municipality|railway|"
                         r"metro|station)\b", re.I)


def classify(title, short_description):
    """Return 'indoor', 'outdoor', or None when the text does not say.

    The title wins over the description. When an indoor and an outdoor word appear in
    the same text, outdoor wins, because wrongly calling a place indoor would leave
    someone in the rain. Museums and galleries are the exception, unless open-air.
    """
    description = short_description or ""
    if NOT_A_PLACE.search(f"{title} {description}"):
        return None
    for text in (title, description):
        if MUSEUM.search(text) and not re.search(r"open-air|outdoor", text, re.I):
            return "indoor"
        if OUTDOOR.search(text):
            return "outdoor"
        if INDOOR.search(text):
            return "indoor"
    return None


def _get(params):
    """GET as JSON, waiting as long as Wikipedia asks when it is busy, up to a cap."""
    for attempt in range(TRIES):
        try:
            response = requests.get(API, params=params, headers=HEADERS, timeout=30)
        except requests.RequestException as err:
            raise PlacesError(f"Wikipedia could not be reached ({type(err).__name__}).") from err
        if response.status_code == 200:
            return response.json()
        if response.status_code not in (429, 503) or attempt == TRIES - 1:
            break
        asked = response.headers.get("Retry-After", "")
        time.sleep(min(int(asked) + 1 if asked.isdigit() else 5, MAX_WAIT_S))
    raise PlacesError(f"Wikipedia refused the request ({response.status_code}). Try again later.")


def nearby_activities(latitude, longitude, radius_km=8, limit=60):
    """Return activities-shaped dicts, best known places first.

    Wikipedia's search ranks by popularity, so this finds the Acropolis before a side
    street. Places that cannot be labelled are left out.
    """
    params = {
        "action": "query", "format": "json", "formatversion": 2, "generator": "search",
        "gsrsearch": f"nearcoord:{radius_km}km,{latitude},{longitude}", "gsrlimit": limit,
        "prop": "extracts|description|info", "exintro": 1, "explaintext": 1,
        "exlimit": "max", "inprop": "url"}
    pages, cont = {}, {}
    while True:
        try:
            body = _get(params | cont)
        except PlacesError:
            if not pages:
                raise
            break       # keep the places found so far, some with only a short description
        for page in body.get("query", {}).get("pages", []):
            pages.setdefault(page["pageid"], {}).update(page)
        cont = body.get("continue")
        if not cont:
            break
    found = []
    for page in sorted(pages.values(), key=lambda p: p.get("index", limit)):
        setting = classify(page["title"], page.get("description"))
        text = page.get("extract") or page.get("description") or ""
        if setting and text:
            found.append({"source_id": str(page["pageid"]), "name": page["title"],
                          "description": text, "setting": setting,
                          "source_url": page.get("fullurl")})
    return found
