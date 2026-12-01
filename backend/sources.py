"""Collectors for public, key-free data sources. Each returns plain dicts of raw metrics."""
import asyncio
import io
import math
import statistics
from datetime import date, timedelta

import httpx
from PIL import Image

UA = {"User-Agent": "NeighbourhoodCreditScore/1.0 (open-source demo)"}
PC = "https://planetarycomputer.microsoft.com/api"
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://z.overpass-api.de/api/interpreter",
            "https://lz4.overpass-api.de/api/interpreter", "https://maps.mail.ru/osm/tools/overpass/api/interpreter"]


def box(lat, lon, km):
    dlat = km / 111.0
    dlon = km / (111.0 * math.cos(math.radians(lat)))
    return lon - dlon, lat - dlat, lon + dlon, lat + dlat


def box_geojson(lat, lon, km):
    w, s, e, n = box(lat, lon, km)
    return {"type": "Feature", "properties": {},
            "geometry": {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}}


def haversine_km(a_lat, a_lon, b_lat, b_lon):
    p = math.pi / 180
    h = math.sin((b_lat - a_lat) * p / 2) ** 2 + math.cos(a_lat * p) * math.cos(b_lat * p) * math.sin((b_lon - a_lon) * p / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


async def get_json(c: httpx.AsyncClient, url, **kw):
    r = await c.get(url, headers=UA, **kw)
    r.raise_for_status()
    return r.json()


# ---------- Geocoding (OSM Nominatim) ----------
_nomi_lock = asyncio.Lock()
_nomi_last = 0.0


async def nominatim(c, path, **params):
    """All Nominatim calls go through here: usage policy allows at most 1 request/second."""
    global _nomi_last
    async with _nomi_lock:
        loop = asyncio.get_running_loop()
        await asyncio.sleep(max(0.0, _nomi_last + 1.1 - loop.time()))
        try:
            return await get_json(c, f"https://nominatim.openstreetmap.org/{path}", params={"format": "json", **params}, timeout=20)
        finally:
            _nomi_last = loop.time()


async def geocode(c, q):
    data = await nominatim(c, "search", q=q, limit=6)
    return [{"name": d["display_name"], "lat": float(d["lat"]), "lon": float(d["lon"])} for d in data]


async def place_and_centre(c, lat, lon):
    """Reverse-geocode the point, then geocode its city to get the city-centre coordinate."""
    d = await nominatim(c, "reverse", lat=lat, lon=lon, zoom=18, addressdetails=1)
    a = d.get("address", {})
    city = a.get("city") or a.get("town") or a.get("state_district") or a.get("county")
    centre = None
    if city:
        hits = await geocode(c, ", ".join(x for x in (city, a.get("state"), a.get("country")) if x))
        if hits:
            h = hits[0]
            centre = {"name": city, "lat": h["lat"], "lon": h["lon"], "km": round(haversine_km(lat, lon, h["lat"], h["lon"]), 2)}
    return d.get("display_name", f"{lat:.4f}, {lon:.4f}"), centre


