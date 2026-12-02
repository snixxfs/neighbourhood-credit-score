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


# ---------- Climate archive (ERA5 via Open-Meteo), shared by flood + water ----------
async def climate(c, lat, lon):
    end = date.today() - timedelta(days=6)
    d = await get_json(c, "https://archive-api.open-meteo.com/v1/archive", params={
        "latitude": lat, "longitude": lon, "start_date": str(end.replace(year=end.year - 10)),
        "end_date": str(end), "daily": "precipitation_sum,et0_fao_evapotranspiration", "timezone": "auto"}, timeout=60)
    days = d["daily"]["time"]
    p = [v or 0 for v in d["daily"]["precipitation_sum"]]
    et = [v or 0 for v in d["daily"]["et0_fao_evapotranspiration"]]
    last_p, last_et, last_days = p[-365:], et[-365:], days[-365:]
    # wettest / driest 90-day windows of the last year -> when to look at satellite scenes
    wet = [sum(last_p[i:i + 30]) for i in range(0, 365 - 30)]
    dry = [sum(last_p[i:i + 60]) for i in range(0, 365 - 60)]
    wet_i, dry_i = wet.index(max(wet)), dry.index(min(dry))
    # look for standing water from the start of the wettest month to 3 weeks after it
    wet_end = min(date.fromisoformat(last_days[wet_i + 29]) + timedelta(days=21), end)
    return {
        "annual_precip": sum(last_p),
        "annual_et0": sum(last_et),
        "very_heavy_days_10y": sum(v >= 115.6 for v in p),  # IMD "very heavy rainfall" threshold
        "max_1day_10y": max(p),
        "wet_window": (last_days[wet_i], str(wet_end)),
        "dry_window": (last_days[dry_i], last_days[dry_i + 59]),
        "monthly_precip": _monthly(last_days, last_p),
    }


def _monthly(days, vals):
    m = {}
    for d, v in zip(days, vals):
        m[d[:7]] = m.get(d[:7], 0) + v
    return [{"m": k, "mm": round(v)} for k, v in m.items()]


# ---------- Elevation (Copernicus DEM via Open-Meteo) ----------
async def relative_elevation(c, lat, lon):
    pts = [(lat, lon)]
    for r_km in (1.0, 2.0):
        for k in range(8):
            a = k * math.pi / 4
            pts.append((lat + r_km / 111 * math.sin(a), lon + r_km / (111 * math.cos(math.radians(lat))) * math.cos(a)))
    d = await get_json(c, "https://api.open-meteo.com/v1/elevation", params={
        "latitude": ",".join(f"{p[0]:.5f}" for p in pts), "longitude": ",".join(f"{p[1]:.5f}" for p in pts)})
    el = d["elevation"]
    return {"elevation": el[0], "relative_to_surroundings": el[0] - statistics.median(el[1:])}


# ---------- Satellite: JRC Global Surface Water (Landsat 1984-2021) ----------
GSW_CLASSES = {0: "none", 1: "permanent", 2: "new_permanent", 3: "lost_permanent", 4: "seasonal", 5: "new_seasonal",
               6: "lost_seasonal", 7: "seasonal_to_permanent", 8: "permanent_to_seasonal", 9: "ephemeral_permanent",
               10: "ephemeral_seasonal"}


async def _pc_stats(c, collection, item, geo, **params):
    r = await c.post(f"{PC}/data/v1/item/statistics", params={"collection": collection, "item": item, "max_size": 1024, **params},
                     json=geo, timeout=90)
    r.raise_for_status()
    return next(iter(r.json()["properties"]["statistics"].values()))


async def _stac(c, body):
    r = await c.post(f"{PC}/stac/v1/search", json=body, timeout=60)
    r.raise_for_status()
    return r.json()["features"]


async def surface_water_history(c, lat, lon, km=1.5):
    items = await _stac(c, {"collections": ["jrc-gsw"], "intersects": {"type": "Point", "coordinates": [lon, lat]}, "limit": 1})
    if not items:
        raise ValueError("no GSW tile")
    stats = await _pc_stats(c, "jrc-gsw", items[0]["id"], box_geojson(lat, lon, km), assets="transitions", categorical="true")
    counts, classes = stats["histogram"]
    total = sum(counts) or 1
    frac = {GSW_CLASSES.get(int(k), str(k)): n / total for n, k in zip(counts, classes)}
    return {"fractions": frac, "radius_km": km}


# ---------- Satellite: Sentinel-2 scene classification, wet vs dry season ----------
async def _s2_water(c, lat, lon, window, km):
    feats = await _stac(c, {
        "collections": ["sentinel-2-l2a"], "intersects": {"type": "Point", "coordinates": [lon, lat]},
        "datetime": f"{window[0]}/{window[1]}", "query": {"eo:cloud_cover": {"lt": 80}},
        "sortby": [{"field": "eo:cloud_cover", "direction": "asc"}], "limit": 6,
        "fields": {"include": ["id", "properties.datetime", "properties.eo:cloud_cover"]}})
    best = None
    geo = box_geojson(lat, lon, km)
    for f in feats:
        try:
            s = await _pc_stats(c, "sentinel-2-l2a", f["id"], geo, assets="SCL", categorical="true")
        except httpx.HTTPError:
            continue
        cnt = dict(zip((int(k) for k in s["histogram"][1]), s["histogram"][0]))
        cloud = sum(cnt.get(k, 0) for k in (3, 8, 9, 10))  # shadow, cloud med/high, cirrus
        valid = sum(cnt.values()) - cloud - cnt.get(0, 0) - cnt.get(1, 0)
        total = sum(cnt.values()) or 1
        cand = {"item": f["id"], "date": f["properties"]["datetime"][:10], "local_cloud": cloud / total,
                "water_frac": cnt.get(6, 0) / valid if valid > 0 else None}
        if cand["water_frac"] is not None and cand["local_cloud"] <= 0.4 and (best is None or cand["local_cloud"] < best["local_cloud"]):
            best = cand
        if best and best["local_cloud"] < 0.05:
            break
    if best:
        w, s_, e, n = box(lat, lon, km)
        best["image"] = (f"{PC}/data/v1/item/bbox/{w:.5f},{s_:.5f},{e:.5f},{n:.5f}/512x512.png"
                         f"?collection=sentinel-2-l2a&item={best['item']}&assets=visual&asset_bidx=visual|1,2,3&nodata=0")
    return best


async def sentinel_seasonal_water(c, lat, lon, wet_window, dry_window, km=1.5):
    wet, dry = await asyncio.gather(_s2_water(c, lat, lon, wet_window, km), _s2_water(c, lat, lon, dry_window, km))
    if not wet or not dry:
        raise ValueError("no usable cloud-free Sentinel-2 scenes")
    return {"wet": wet, "dry": dry, "expansion": max(0.0, wet["water_frac"] - dry["water_frac"])}


# ---------- Satellite: Sentinel-1 radar (sees through monsoon cloud) ----------
S1_WATER = 0.0158  # VV backscatter below -18 dB (linear 0.0158) is the standard open-water threshold


async def _s1_water_frac(c, item, geo):
    st = await _pc_stats(c, "sentinel-1-rtc", item, geo, assets="vv", histogram_bins=f"0,{S1_WATER},100000")
    below, above = st["histogram"][0]
    return below / ((below + above) or 1)


async def sentinel1_flood(c, lat, lon, wet_window, dry_window, km=1.5):
    """Max radar water extent after the heaviest rain minus the minimum in the dry season."""
    geo = box_geojson(lat, lon, km)

    async def window(w):
        feats = await _stac(c, {"collections": ["sentinel-1-rtc"], "intersects": {"type": "Point", "coordinates": [lon, lat]},
                                "datetime": f"{w[0]}/{w[1]}", "limit": 5, "fields": {"include": ["id", "properties.datetime"]}})
        fr = await asyncio.gather(*[_s1_water_frac(c, f["id"], geo) for f in feats], return_exceptions=True)
        return [(f["properties"]["datetime"][:10], x) for f, x in zip(feats, fr) if isinstance(x, float)]

    wet, dry = await asyncio.gather(window(wet_window), window(dry_window))
    if not wet or not dry:
        raise ValueError("no Sentinel-1 scenes in the wet or dry window")
    w, d = max(wet, key=lambda t: t[1]), min(dry, key=lambda t: t[1])
    return {"wet": {"date": w[0], "water_frac": w[1]}, "dry": {"date": d[0], "water_frac": d[1]},
            "expansion": max(0.0, w[1] - d[1]), "scenes": len(wet) + len(dry)}


# ---------- Satellite: NASA VIIRS night lights (GIBS tiles) ----------
def _tile_px(lat, lon, z):
    n = 256 * 2 ** z
    x = (lon + 180) / 360 * n
    y = (1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n
    return int(x // 256), int(y // 256), int(x % 256), int(y % 256)


async def _gibs_brightness(c, layer, day, lat, lon, z=8):
    tx, ty, px, py = _tile_px(lat, lon, z)
    url = f"https://gibs.earthdata.nasa.gov/wmts/epsg3857/best/{layer}/default/{day}/GoogleMapsCompatible_Level8/{z}/{ty}/{tx}.png"
    r = await c.get(url, timeout=30)
    if r.status_code != 200:
        return None
    im = Image.open(io.BytesIO(r.content)).convert("RGBA")
    vals = []
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            R, G, B, A = im.getpixel((min(255, max(0, px + dx)), min(255, max(0, py + dy))))
            if A > 0:
                vals.append((0.299 * R + 0.587 * G + 0.114 * B) / 255)
    return statistics.fmean(vals) if vals else None


async def night_lights(c, lat, lon, nights=21):
    base = await _gibs_brightness(c, "VIIRS_Black_Marble", "2016-01-01", lat, lon)
    days = [str(date.today() - timedelta(days=i)) for i in range(2, 2 + nights)]
    series = await asyncio.gather(*[_gibs_brightness(c, "VIIRS_NOAA20_DayNightBand_At_Sensor_Radiance", d, lat, lon) for d in days])
    vals = [v for v in series if v is not None]
    dips = None
    if len(vals) >= 7:
        ref = sorted(vals)[int(len(vals) * 0.75)]  # typical clear-night brightness
        dips = sum(v < 0.5 * ref for v in vals) / len(vals) if ref > 0.05 else None
    return {"black_marble": base, "nights_sampled": len(vals), "dark_night_share": dips,
            "series": [{"d": d, "v": round(v, 3)} for d, v in zip(days, series) if v is not None][::-1]}


# ---------- OpenStreetMap (Overpass) ----------
def overpass_query(lat, lon):
    a = lambda r: f"(around:{r},{lat},{lon})"
    return f"""[out:json][timeout:40];
(
 nwr{a(3000)}["power"="substation"];
 nwr{a(3000)}["man_made"~"^(water_tower|water_works|reservoir_covered|pumping_station)$"];
 nwr{a(3000)}["man_made"="storage_tank"]["content"="water"];
 nwr{a(3000)}["name"~"tanker",i];
 nwr{a(6000)}["amenity"="hospital"];
 nwr{a(6000)}["railway"~"^(station|halt)$"];
 nwr{a(6000)}["station"="subway"];
 node{a(800)}["highway"="bus_stop"];
 nwr{a(1500)}["amenity"~"^(school|clinic|pharmacy|college)$"];
 nwr{a(1500)}["shop"~"^(supermarket|convenience|greengrocer)$"];
);
out center tags;"""


async def osm_features(c, lat, lon):
    # shortcut: public Overpass mirrors are overloaded, so we race them; self-host Overpass for production load
    q = overpass_query(lat, lon)
    last = "no mirror answered"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 25  # hard budget so one slow source can't stall the whole score
    while (left := deadline - loop.time()) > 5:
        tasks = [asyncio.create_task(c.post(u, data={"data": q}, headers=UA, timeout=left)) for u in OVERPASS]
        try:
            for fut in asyncio.as_completed(tasks, timeout=left):
                try:
                    r = await fut
                    body = r.json() if r.status_code == 200 else {}
                except (httpx.HTTPError, ValueError) as e:  # ValueError: mirror sent an HTML error page
                    last = repr(e)
                    continue
                if "elements" in body and not body.get("remark", "").startswith("runtime error"):
                    return _classify_osm(body["elements"], lat, lon)
                last = f"HTTP {r.status_code}"
        except asyncio.TimeoutError:
            last = "timed out"
        finally:
            for t in tasks:
                t.cancel()
        await asyncio.sleep(min(4, max(0, deadline - loop.time() - 5)))
    return await osm_via_nominatim(c, lat, lon, why=last)


NOMI_LAYERS = [  # (bucket, radius km, search params); Nominatim does not index substations
    ("hospitals", 6, {"amenity": "hospital"}), ("stations", 6, {"q": "[railway=station]"}),
    ("bus_stops", 0.8, {"q": "[highway=bus_stop]"}), ("daily_needs", 1.5, {"amenity": "school"}),
    ("daily_needs", 1.5, {"amenity": "clinic"}), ("daily_needs", 1.5, {"amenity": "pharmacy"}),
    ("daily_needs", 1.5, {"q": "[shop=supermarket]"}), ("water_infra", 3, {"q": "[man_made=water_tower]"}),
    ("water_infra", 3, {"q": "[man_made=water_works]"}), ("tanker_businesses", 3, {"q": "water tanker"}),
]


async def osm_via_nominatim(c, lat, lon, why):
    out = {"substations": None, "fallback": f"Overpass unavailable ({why}); used Nominatim, no substation data"}
    for bucket, km, params in NOMI_LAYERS:
        w, s_, e, n = box(lat, lon, km)
        try:
            hits = await nominatim(c, "search", viewbox=f"{w},{n},{e},{s_}", bounded=1, limit=40, **params)
        except httpx.HTTPError:
            hits = []
        seen = {i["name"] + str(i["lat"]) for i in out.get(bucket, [])}
        for h in hits:
            la, lo = float(h["lat"]), float(h["lon"])
            item = {"name": h.get("name", ""), "lat": la, "lon": lo, "km": round(haversine_km(lat, lon, la, lo), 2)}
            if item["km"] <= km and item["name"] + str(la) not in seen:
                out.setdefault(bucket, []).append(item)
    for k in ("hospitals", "stations", "bus_stops", "daily_needs", "water_infra", "tanker_businesses"):
        out[k] = sorted(out.get(k, []), key=lambda i: i["km"])
    return out


def _classify_osm(elements, lat, lon):
    out = {k: [] for k in ("substations", "water_infra", "tanker_businesses", "hospitals", "stations",
                           "bus_stops", "daily_needs")}
    for e in elements:
        t = e.get("tags", {})
        la, lo = e.get("lat") or e.get("center", {}).get("lat"), e.get("lon") or e.get("center", {}).get("lon")
        if la is None:
            continue
        item = {"name": t.get("name", ""), "lat": la, "lon": lo, "km": round(haversine_km(lat, lon, la, lo), 2)}
        if t.get("power") == "substation":
            out["substations"].append(item)
        elif "tanker" in t.get("name", "").lower():
            out["tanker_businesses"].append(item)
        elif t.get("man_made"):
            out["water_infra"].append(item)
        elif t.get("amenity") == "hospital":
            out["hospitals"].append(item)
        elif t.get("railway") in ("station", "halt") or t.get("station") == "subway":
            item["subway"] = t.get("station") == "subway"
            out["stations"].append(item)
        elif t.get("highway") == "bus_stop":
            out["bus_stops"].append(item)
        else:
            out["daily_needs"].append(item)
    for v in out.values():
        v.sort(key=lambda i: i["km"])
    return out


# ---------- Routing (OSRM public server) ----------
async def drive_times(c, lat, lon, dests):
    dests = [d for d in dests if d]
    if not dests:
        return []
    coords = ";".join([f"{lon},{lat}"] + [f"{d['lon']},{d['lat']}" for d in dests])
    d = await get_json(c, f"https://router.project-osrm.org/table/v1/driving/{coords}",
                       params={"sources": 0, "annotations": "duration,distance"}, timeout=30)
    res = []
    for i, dest in enumerate(dests, start=1):
        dur, dist = d["durations"][0][i], d["distances"][0][i]
        res.append({**dest, "minutes": None if dur is None else round(dur / 60, 1),
                    "road_km": None if dist is None else round(dist / 1000, 1)})
    return res
