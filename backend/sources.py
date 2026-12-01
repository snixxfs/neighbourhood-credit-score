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


# ---------- Air quality (Open-Meteo / CAMS) ----------
async def air_quality(c, lat, lon):
    d = await get_json(c, "https://air-quality-api.open-meteo.com/v1/air-quality", params={
        "latitude": lat, "longitude": lon, "hourly": "us_aqi,pm2_5,pm10,nitrogen_dioxide",
        "past_days": 92, "forecast_days": 0, "timezone": "auto"})
    h = d["hourly"]
    aqi = [v for v in h["us_aqi"] if v is not None]
    pm25 = [v for v in h["pm2_5"] if v is not None]
    no2 = [v for v in h["nitrogen_dioxide"] if v is not None]
    if not aqi:
        raise ValueError("no AQI data")
    daily = {}
    for t, v in zip(h["time"], h["us_aqi"]):
        if v is not None:
            daily.setdefault(t[:10], []).append(v)
    return {
        "mean_aqi": statistics.fmean(aqi),
        "p90_aqi": sorted(aqi)[int(len(aqi) * 0.9)],
        "unhealthy_share": sum(v > 150 for v in aqi) / len(aqi),
        "mean_pm25": statistics.fmean(pm25),
        "mean_no2": statistics.fmean(no2) if no2 else None,
        "daily": [{"d": k, "aqi": round(statistics.fmean(v))} for k, v in sorted(daily.items())],
    }


