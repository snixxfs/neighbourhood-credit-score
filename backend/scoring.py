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


