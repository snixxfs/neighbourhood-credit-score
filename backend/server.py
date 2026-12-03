import asyncio
import json
import logging
import os
import time
from collections import OrderedDict, defaultdict, deque
from pathlib import Path

import httpx
import truststore
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import scoring
import sources as src

truststore.inject_into_ssl()  # use the OS certificate store (corporate/AV proxies break certifi)
log = logging.getLogger("ncs")
DEV = os.getenv("NCS_DEV") == "1"
app = FastAPI(title="Neighbourhood Credit Score", docs_url="/docs" if DEV else None,
              redoc_url=None, openapi_url="/openapi.json" if DEV else None)

TTL = 6 * 3600
CACHE_MAX = 2000
CACHE: OrderedDict = OrderedDict()
# each score fans out ~40 requests to free public APIs; these limits keep us (and them) alive
LIMITS = {"/api/score": (6, 60), "/api/score/stream": (6, 60), "/api/geocode": (30, 60)}  # requests per window (s), per client IP
HITS: dict = defaultdict(deque)
SCORING = asyncio.Semaphore(int(os.getenv("NCS_MAX_CONCURRENT", "4")))
IN_FLIGHT: dict = {}

CSP = ("default-src 'self'; script-src 'self' https://cdnjs.cloudflare.com; "
       "style-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com https://fonts.googleapis.com; "
       "font-src 'self' https://fonts.gstatic.com; img-src 'self' data: https:; connect-src 'self'; "
       "frame-src https://www.google.com; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def cache_get(key):
    hit = CACHE.get(key)
    if hit and time.time() - hit[0] < TTL:
        CACHE.move_to_end(key)
        return hit[1]
    return None


def cache_put(key, val):
    CACHE[key] = (time.time(), val)
    CACHE.move_to_end(key)
    while len(CACHE) > CACHE_MAX:
        CACHE.popitem(last=False)


@app.middleware("http")
async def guard(request: Request, call_next):
    lim = LIMITS.get(request.url.path)
    if lim:
        # shortcut: per-process, keyed on the socket peer; behind a proxy use its trusted X-Forwarded-For + Redis
        ip = request.client.host if request.client else "?"
        q, now = HITS[(request.url.path, ip)], time.time()
        while q and now - q[0] > lim[1]:
            q.popleft()
        if len(q) >= lim[0]:
            return JSONResponse({"detail": {"message": "Too many lookups, wait a minute and try again."}},
                                status_code=429, headers={"Retry-After": str(lim[1])})
        q.append(now)
        if len(HITS) > 50_000:  # don't let the limiter itself become a memory leak
            HITS.clear()
    resp = await call_next(request)
    resp.headers.update({"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff",
                         "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"})
    return resp


async def safe(coro, errors, name):
    try:
        return await coro
    except Exception as e:  # one dead source must not sink the whole score
        log.warning("source %s failed: %r", name, e)
        errors[name] = "unavailable"  # never echo upstream URLs/exception text to clients
        return None


@app.get("/api/config")
async def config():
    # optional: a Google Maps *Embed* API key is public by design (lock it to your domain in Google Cloud);
    # without one the UI opens Street View in Google Maps instead of embedding it
    return {"gmapsEmbedKey": os.getenv("GOOGLE_MAPS_EMBED_KEY") or None}


@app.get("/api/geocode")
async def geocode(q: str = Query(min_length=2, max_length=200)):
    key = ("g", " ".join(q.lower().split()))
    if (hit := cache_get(key)) is not None:
        return hit
    try:
        async with httpx.AsyncClient() as c:
            res = await src.geocode(c, q)
    except httpx.HTTPError:
        raise HTTPException(503, {"message": "Place search is busy, try again shortly."})
    cache_put(key, res)
    return res


@app.get("/api/score")
async def score(lat: float = Query(ge=-60, le=75), lon: float = Query(ge=-180, le=180)):
    # snap to ~110 m so the cache key and the computed point agree (no near-duplicate fan-outs)
    lat, lon = round(lat, 3), round(lon, 3)
    key = ("s", lat, lon)
    if (hit := cache_get(key)) is not None:
        return hit
    if key in IN_FLIGHT:  # same point already being scored: share the result
        return await asyncio.shield(IN_FLIGHT[key])
    task = asyncio.ensure_future(_compute(lat, lon, _noop))
    IN_FLIGHT[key] = task
    try:
        res = await asyncio.shield(task)
    finally:
        IN_FLIGHT.pop(key, None)
    cache_put(key, res)
    return res


@app.get("/api/score/stream")
async def score_stream(lat: float = Query(ge=-60, le=75), lon: float = Query(ge=-180, le=180)):
    """Server-sent events: one `source` event per data source, one `factor` event as soon as a factor's
    inputs are in, then `result` (the same body /api/score returns) or `error`."""
    lat, lon = round(lat, 3), round(lon, 3)
    key = ("s", lat, lon)
    q: asyncio.Queue = asyncio.Queue()

    async def run():
        try:
            if (hit := cache_get(key)) is None:
                hit = await _compute(lat, lon, q.put)
                cache_put(key, hit)
            await q.put({"type": "result", "data": hit})
        except HTTPException as e:
            await q.put({"type": "error", "status": e.status_code, "message": e.detail.get("message", "Scoring failed")})
        except Exception as e:  # never leave the stream hanging
            log.exception("stream failed: %r", e)
            await q.put({"type": "error", "status": 500, "message": "Scoring failed. Try again in a minute."})

    async def events():
        task = asyncio.create_task(run())
        try:
            while True:
                ev = await q.get()
                yield f"data: {json.dumps(ev, separators=(',', ':'))}\n\n"
                if ev["type"] in ("result", "error"):
                    break
        finally:
            task.cancel()  # client went away: stop fetching

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


async def _noop(_):
    return None


async def _compute(lat, lon, emit):
    async with SCORING:
        return await _score(lat, lon, emit)


SOURCES = {
    "flood": ["JRC Global Surface Water (Landsat 1984-2021, 30 m)", "Sentinel-1 radar RTC (10 m, sees through cloud)",
              "Sentinel-2 L2A scene classification (20 m)", "Copernicus DEM (90 m, surface incl. buildings)", "ERA5 rainfall (~25 km)"],
    "air": ["Copernicus CAMS via Open-Meteo (city-scale grid)"],
    "water": ["ERA5 rainfall & FAO-56 evapotranspiration (~25 km)", "OpenStreetMap"],
    "power": ["NASA VIIRS Black Marble & NOAA-20 Day/Night Band (GIBS)", "OpenStreetMap"],
    "commute": ["OSRM road routing (free-flow, no traffic)", "OpenStreetMap"],
}
DEPS = {"flood": {"jrc_gsw", "elevation", "climate", "sentinel2", "sentinel1"}, "air": {"air"},
        "water": {"climate", "osm", "geocoder"}, "power": {"osm", "night_lights"}, "commute": {"routing", "osm"}}


def _factor(name, R):
    centre = (R.get("geocoder") or (None, None))[1]
    s, metrics = {
        "flood": lambda: scoring.flood(R["jrc_gsw"], R["sentinel2"], R["elevation"], R["climate"], R["sentinel1"]),
        "air": lambda: scoring.air(R["air"]) if R["air"] else (None, []),
        "water": lambda: scoring.water(R["climate"], R["osm"], centre["km"] if centre else None),
        "power": lambda: scoring.power(R["osm"], R["night_lights"]),
        "commute": lambda: scoring.commute(R["routing"] or [], R["osm"]),
    }[name]()
    return {"score": s, "weight": scoring.WEIGHTS[name], "metrics": metrics, "sources": SOURCES[name]}


async def _score(lat, lon, emit):
    errors: dict = {}
    R: dict = {}
    factors: dict = {}
    async with httpx.AsyncClient(follow_redirects=True) as c:
        # water check first (~1.5 s) so a pin in the sea doesn't trigger ~40 upstream calls
        R["jrc_gsw"] = await safe(src.surface_water_history(c, lat, lon), errors, "jrc_gsw")
        await emit({"type": "source", "name": "jrc_gsw", "ok": R["jrc_gsw"] is not None})
        if R["jrc_gsw"] and R["jrc_gsw"]["fractions"].get("permanent", 0) > 0.5:
            raise HTTPException(422, {"message": "That point is in a lake, river or the sea. Pick a spot on land."})

        tasks = {}

        def spawn(name, coro):
            tasks[name] = asyncio.create_task(safe(coro, errors, name))

        for name, coro in (("geocoder", src.place_and_centre(c, lat, lon)), ("air", src.air_quality(c, lat, lon)),
                           ("climate", src.climate(c, lat, lon)), ("elevation", src.relative_elevation(c, lat, lon)),
                           ("osm", src.osm_features(c, lat, lon)), ("night_lights", src.night_lights(c, lat, lon))):
            spawn(name, coro)
        spawned = set(tasks) | {"jrc_gsw"}
        try:
            while tasks:
                finished, _ = await asyncio.wait(tasks.values(), return_when=asyncio.FIRST_COMPLETED)
                for name in [n for n, t in tasks.items() if t in finished]:
                    R[name] = tasks.pop(name).result()
                    await emit({"type": "source", "name": name, "ok": R[name] is not None})
                # second wave: satellite scenes need the rain calendar; routing needs the centre + POIs
                if "climate" in R and "sentinel2" not in spawned:
                    spawned |= {"sentinel2", "sentinel1"}
                    if R["climate"]:
                        w, d = R["climate"]["wet_window"], R["climate"]["dry_window"]
                        spawn("sentinel2", src.sentinel_seasonal_water(c, lat, lon, w, d))
                        spawn("sentinel1", src.sentinel1_flood(c, lat, lon, w, d))
                    else:
                        R["sentinel2"] = R["sentinel1"] = None
                if {"geocoder", "osm"} <= R.keys() and "routing" not in spawned:
                    spawned.add("routing")
                    centre, osm = (R["geocoder"] or (None, None))[1], R["osm"]
                    dests = [{**centre, "kind": "centre"} if centre else None]
                    if osm:
                        dests += [{**osm[k][0], "kind": kind} if osm[k] else None
                                  for k, kind in (("hospitals", "hospital"), ("stations", "station"))]
                    spawn("routing", src.drive_times(c, lat, lon, dests))
                for f, deps in DEPS.items():
                    if f not in factors and deps <= R.keys():
                        factors[f] = _factor(f, R)
                        await emit({"type": "factor", "name": f, "data": factors[f]})
        finally:
            for t in tasks.values():
                t.cancel()

    osm, clim, elev, aq, lights = R["osm"], R["climate"], R["elevation"], R["air"], R["night_lights"]
    place = (R["geocoder"] or (None, None))[0]
    if osm and osm.get("fallback"):
        errors["substations"] = "unavailable"
    total, band, partial = scoring.composite({k: v["score"] for k, v in factors.items()})
    if total is None:
        raise HTTPException(503, {"message": "Too few data sources answered to score this spot fairly. Try again in a minute.",
                                  "unavailable": sorted(errors)})
    return {
        "place": place or f"{lat:.4f}, {lon:.4f}", "lat": lat, "lon": lon,
        "score": total, "band": band, "partial": partial, "factors": {k: factors[k] for k in DEPS}, "errors": errors,
        "evidence": {
            "aqi_daily": aq["daily"] if aq else [],
            "monthly_rain": clim["monthly_precip"] if clim else [],
            "wet_window": clim["wet_window"] if clim else None,
            "elevation": elev["elevation"] if elev else None,
            "sentinel": R["sentinel2"], "radar": R["sentinel1"], "gsw": R["jrc_gsw"],
            "night_series": lights["series"] if lights else [],
            "destinations": R["routing"] or [],
            "pois": {k: (osm.get(k) or [])[:25] for k in ("substations", "water_infra", "tanker_businesses", "hospitals", "stations")} if osm else {},
        },
    }


app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "frontend", html=True), name="ui")
