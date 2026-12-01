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


