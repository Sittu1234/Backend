import json
import math
import os
import urllib.parse
import urllib.request
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings


def round_coord(value, places=7):
    if value is None or value == "":
        return None
    q = Decimal("1e-%d" % places)
    return Decimal(str(value)).quantize(q, rounding=ROUND_HALF_UP)


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(min(1.0, a)))


def reverse_geocode(lat, lng, provider="auto"):
    """Return a readable address or empty string. Never invent an address."""
    if lat is None or lng is None:
        return ""
    mode = (provider or "auto").lower()
    key = getattr(settings, "GOOGLE_GEOCODING_API_KEY", "") or os.getenv("GOOGLE_GEOCODING_API_KEY") or os.getenv("GEOCODING_API_KEY") or ""
    if mode in ("auto", "google") and key:
        addr = _google(lat, lng, key)
        if addr:
            return addr
        if mode == "google":
            return ""
    if mode in ("auto", "nominatim"):
        return _nominatim(lat, lng)
    return ""


def _google(lat, lng, key):
    qs = urllib.parse.urlencode(
        {"latlng": f"{lat},{lng}", "key": key, "language": "en"}
    )
    url = f"https://maps.googleapis.com/maps/api/geocode/json?{qs}"
    try:
        with urllib.request.urlopen(url, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results = data.get("results") or []
        if results:
            return (results[0].get("formatted_address") or "")[:255]
    except Exception:
        return ""
    return ""


def _nominatim(lat, lng):
    qs = urllib.parse.urlencode(
        {"lat": lat, "lon": lng, "format": "jsonv2", "zoom": 18, "addressdetails": 0}
    )
    url = f"https://nominatim.openstreetmap.org/reverse?{qs}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": getattr(settings, "GEOCODING_USER_AGENT", "SPARS-ERP/1.0 (attendance)"),
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        name = data.get("display_name") or ""
        return name[:255]
    except Exception:
        return ""
