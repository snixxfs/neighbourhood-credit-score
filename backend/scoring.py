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


