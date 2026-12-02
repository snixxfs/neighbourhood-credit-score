"""Turns raw metrics into 0-100 factor scores and a 300-900 composite. Pure functions, no I/O."""

WEIGHTS = {"flood": 0.25, "air": 0.25, "water": 0.20, "power": 0.15, "commute": 0.15}


def lin(v, good, bad):
    """100 at `good`, 0 at `bad`, linear and clamped. Works whether good < bad or good > bad."""
    if v is None:
        return None
    t = (v - bad) / (good - bad)
    return round(100 * min(1.0, max(0.0, t)), 1)


def weighted(parts, min_cov=0.6):
    """parts: (score|None, weight) pairs. Missing scores are dropped and weights renormalised,
    but if under `min_cov` of the weight has data the result is None rather than a guess."""
    parts = list(parts)
    live = [(s, w) for s, w in parts if s is not None]
    if not live or sum(w for _, w in live) < min_cov * sum(w for _, w in parts):
        return None
    return round(sum(s * w for s, w in live) / sum(w for _, w in live), 1)


def m(label, value, sub=None, fmt="{}"):
    return {"label": label, "value": None if value is None else fmt.format(value), "score": sub}


def air(a):
    s1, s2, s3 = lin(a["mean_aqi"], 50, 200), lin(a["p90_aqi"], 100, 300), lin(a["unhealthy_share"], 0, 0.4)
    return weighted([(s1, .6), (s2, .2), (s3, .2)]), [
        m("Avg US AQI, 92 days (city-scale model)", a["mean_aqi"], s1, "{:.0f}"),
        m("Bad-day AQI (90th pct)", a["p90_aqi"], s2, "{:.0f}"),
        m("Hours 'Unhealthy' (AQI>150)", a["unhealthy_share"] * 100, s3, "{:.0f}%"),
        m("Avg PM2.5 (WHO limit 15)", a["mean_pm25"], None, "{:.0f} µg/m³"),
    ]


def flood(gsw, s2, elev, clim, s1=None):
    f = (gsw or {}).get("fractions", {})
    seasonal = sum(f.get(k, 0) for k in ("seasonal", "new_seasonal", "ephemeral_seasonal", "ephemeral_permanent",
                                         "permanent_to_seasonal")) if gsw else None
    lost = (f.get("lost_seasonal", 0) + f.get("lost_permanent", 0)) if gsw else None
    # monsoon water growth: radar (cloud-proof) and optical; trust whichever saw more
    exps = [x["expansion"] for x in (s1, s2) if x]
    exp = max(exps) if exps else None
    rel = elev["relative_to_surroundings"] if elev else None
    heavy = clim["very_heavy_days_10y"] if clim else None
    parts = [lin(seasonal, 0, 0.04), lin(lost, 0, 0.01), lin(exp, 0, 0.05), lin(rel, 5, -10), lin(heavy, 1, 12)]
    avg = weighted(zip(parts, (.25, .2, .2, .2, .15)))
    # flooding is worst-signal driven: one built-over lake shouldn't be averaged away by flat terrain
    score = None if avg is None else round(0.6 * avg + 0.4 * min(p for p in parts if p is not None), 1)
    return score, [
        m("Seasonally flooded land, 1984-2021", None if seasonal is None else seasonal * 100, parts[0], "{:.1f}% of area"),
        m("Water bodies built over / lost", None if lost is None else lost * 100, parts[1], "{:.2f}% of area"),
        m("Monsoon water growth (Sentinel-1 radar + Sentinel-2)", None if exp is None else exp * 100, parts[2], "+{:.1f} pts"),
        m("Height vs surroundings", rel, parts[3], "{:+.0f} m"),
        m("Very heavy rain days (≥115 mm), 10 y", heavy, parts[4], "{}"),
    ]


def water(clim, osm, centre_km):
    bal = clim["annual_precip"] - clim["annual_et0"] if clim else None
    infra = len(osm["water_infra"]) if osm else None
    tank = len(osm["tanker_businesses"]) if osm else None
    parts = [lin(bal, 500, -1200), lin(infra, 4, 0), lin(tank, 0, 5), lin(centre_km, 5, 25)]
    return weighted(zip(parts, (.4, .2, .2, .2))), [
        m("Rain minus evaporation, 12 mo (regional)", bal, parts[0], "{:+.0f} mm"),
        m("Water towers / works within 3 km", infra, parts[1]),
        m("Water-tanker businesses within 5 km", tank, parts[2]),
        m("Distance from city core (piped-network proxy)", centre_km, parts[3], "{:.1f} km"),
    ]


def power(osm, lights):
    subs = osm.get("substations") if osm else None  # None when only the Nominatim fallback answered
    near = subs[0]["km"] if subs else (99 if subs == [] else None)
    cnt = len(subs) if subs is not None else None
    bm = lights["black_marble"] if lights else None
    dips = lights["dark_night_share"] if lights else None
    parts = [lin(near, 1, 6), lin(cnt, 3, 0), lin(bm, 0.6, 0.1), lin(dips, 0.05, 0.5)]
    return weighted(zip(parts, (.3, .2, .2, .3))), [
        m("Nearest substation", None if near == 99 else near, parts[0], "{:.1f} km"),
        m("Substations within 3 km", cnt, parts[1]),
        m("Night-light intensity (VIIRS)", None if bm is None else bm * 100, parts[2], "{:.0f}/100"),
        m("Unusually dark nights, last 3 wks", None if dips is None else dips * 100, parts[3], "{:.0f}%"),
    ]


def commute(times, osm):
    t = {d["kind"]: d.get("minutes") for d in times}
    stops = len(osm["bus_stops"]) if osm else None
    needs = len(osm["daily_needs"]) if osm else None
    parts = [lin(t.get("centre"), 15, 75), lin(t.get("hospital"), 5, 30), lin(t.get("station"), 5, 30),
             lin(stops, 8, 0), lin(needs, 15, 0)]
    return weighted(zip(parts, (.35, .15, .15, .15, .2))), [
        m("Drive to city centre", t.get("centre"), parts[0], "{:.0f} min"),
        m("Drive to nearest hospital", t.get("hospital"), parts[1], "{:.0f} min"),
        m("Drive to rail / metro station", t.get("station"), parts[2], "{:.0f} min"),
        m("Bus stops within 800 m", stops, parts[3]),
        m("Schools, clinics, shops within 1.5 km", needs, parts[4]),
    ]


def composite(factor_scores):
    """factor_scores: {name: 0-100|None} -> (300-900 score, band, partial?)."""
    s = weighted([(factor_scores.get(k), w) for k, w in WEIGHTS.items()], min_cov=0.6)
    if s is None:
        return None, "Unavailable", True
    score = round(300 + 6 * s)
    band = "Excellent" if score >= 750 else "Good" if score >= 650 else "Fair" if score >= 550 else "Poor"
    return score, band, any(factor_scores.get(k) is None for k in WEIGHTS)


if __name__ == "__main__":  # self-check
    assert lin(50, 50, 200) == 100 and lin(200, 50, 200) == 0 and lin(125, 50, 200) == 50
    assert lin(-20, 5, -10) == 0 and lin(10, 5, -10) == 100
    assert weighted([(100, 1), (None, 1), (0, 2)]) == 33.3
    assert weighted([(100, 1), (None, 5), (0, 1)]) is None  # too little coverage -> no fake score
    assert composite({k: 100 for k in WEIGHTS}) == (900, "Excellent", False)
    assert composite({"air": 0})[0] is None  # one factor alone is not a neighbourhood score
    assert composite({"air": 0, "flood": 0, "water": 0})[0] == 300 and composite({"air": 0, "flood": 0, "water": 0})[2] is True
    assert composite({}) == (None, "Unavailable", True)
    # Velachery, Chennai (2015/2023 floods): built-over lake + seasonal water must read as high risk
    vel = flood({"fractions": {"seasonal": .024, "lost_seasonal": .0132}}, {"expansion": .002},
                {"relative_to_surroundings": 4}, {"very_heavy_days_10y": 6})[0]
    assert vel < 45, vel
    assert flood({"fractions": {}}, {"expansion": 0}, {"relative_to_surroundings": 6}, {"very_heavy_days_10y": 0})[0] == 100
    print("scoring ok")
