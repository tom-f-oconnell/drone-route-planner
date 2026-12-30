"""What the server's map draws besides the route and the wires, as plain data: written by the planner as map.json beside route.geojson.

The standalone page (page.py) is a picture with nothing to load. This is the same plan as data, so that a map which can be zoomed
and switched can draw it: the heights along the way, the way with no rules, each restriction with the colour group it belongs to
and what became of it, where laser scans were searched for wires, and where along the way no scan has looked.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import box as rectangle, mapping

from ..feeds import ABOVE, KINDS
from ..page import GROUPS, SAID, headline, heights, passing, times
from ..plan import LEGAL, summary


def _ll(p, x, y) -> list[list[float]]:
    lng, lat = p.flat.back(np.asarray(x, float), np.asarray(y, float))
    return [[round(float(a), 6), round(float(b), 6)] for a, b in zip(lat, lng)]


def _plain(v):
    """Numbers and the like as JSON can hold them: no numpy, no infinity."""
    if isinstance(v, dict):
        return {str(k): _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, np.ndarray)):
        return [_plain(x) for x in v]
    if isinstance(v, (np.floating, float)):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, (np.integer, np.bool_)):
        return v.item()
    return v


def draft(out: Path, p, name: str, way) -> None:
    """Adds a way that the planner has so far to drafts.json, for a map to draw while the rest is worked out. Never fails a plan."""
    try:
        file = Path(out) / "drafts.json"
        had = json.loads(file.read_text()) if file.exists() else []
        had = [d for d in had if d["name"] != name] + [{"name": name, "km": round(float(way.s[-1]) / 1000, 2), "line": _ll(p, way.xyz[:, 0], way.xyz[:, 1])}]
        file.write_text(json.dumps(had, separators=(",", ":")))
    except (OSError, ValueError, KeyError, TypeError):
        pass


def said(r) -> str:
    """What the list says of a restriction, as the page has it."""
    f = r.found
    if r.rule == ABOVE:
        bits = [*passing(r), r.note[:260]]
    else:
        where = (f"{f['inside']:.0f} m of the route is inside" + (", which you said is allowed" if f["allowed"] else "") if f["inside"] and f["what"] in ("crossed", "noted", "quiet")
                 else f"Route passes {f['metres']:.0f} m {'from' if r.point else 'outside'} it" if f["metres"] else "")
        bits = [where, heights(r), times(r), f.get("approval", ""), r.note[:260]]
        if f["ends"]:
            bits.insert(0, f"The {' and the '.join(f['ends'])} of the route is in it, where drones may not take off or land")
    return ". ".join(x[0].upper() + x[1:].rstrip(".") for x in bits if x)


def extra(p, way, freely, rs, under, title: str, names, at, missing: dict) -> dict:
    L, s = p.limits, summary(p, way)
    w, so, e, n = p.box
    frame = rectangle(w, so, e, n)
    step = max(1, len(way.s) // 2500)
    top = under["top"][::step] if under else []
    blind = p.unseen(way.at[:, 0], way.at[:, 1])
    edges = np.flatnonzero(np.diff(np.concatenate([[False], blind, [False]]).astype(int)))
    listed = []
    for r in rs:
        kind, f = KINDS[r.kind], r.found
        g = r.shape if r.rule == ABOVE else r.shape.intersection(frame).simplify(0.00005)
        listed.append({"n": r.n, "kind": r.kind, "kind_name": kind.name, "name": "" if r.name.lower() == kind.name.lower() else r.name, "group": kind.group, "rule": r.rule,
                       "what": f["what"], "bad": bool(f["bad"]), "metres": f["metres"], "at": f.get("at"), "km": f.get("km"), "room": f.get("room"), "text": said(r),
                       "geometry": None if g.is_empty else mapping(g)})
    out = {
        "title": title, "names": list(names), "checked": at.isoformat(), "headline": headline(rs, missing, s, L.lowest), "box": [w, so, e, n],
        "summary": {k: s[k] for k in ("km", "lowest", "highest", "over", "under", "climb", "drop", "steepest", "tightest", "starts", "stops", "wind", "level_km", "back_km", "by_structures") if k in s},
        "limits": {"lowest": L.lowest, "highest": L.highest, "legal": LEGAL, "clear": L.clear, "beside": L.beside, "wires": L.wires, "high": L.high, "margin": L.margin, "wind": L.wind},
        "route": [[*ll, round(float(z), 1)] for ll, z in zip(_ll(p, way.xyz[:, 0], way.xyz[:, 1]), way.xyz[:, 2])],
        "free": None if p.same(way, freely) else _ll(p, freely.xyz[:, 0], freely.xyz[:, 1]),
        "profile": {"s": np.round(way.s[::step]), "z": np.round(way.at[::step, 2], 1), "g": np.round(way.ground[::step], 1), "t": [None if not np.isfinite(v) else round(float(v), 1) for v in top],
                    "ll": _ll(p, way.at[::step, 0], way.at[::step, 1])},
        "unscanned": [_ll(p, way.at[a:b, 0], way.at[a:b, 1]) for a, b in zip(edges[::2], edges[1::2]) if b - a > 1],
        "scans": None if under is None else {"looked": under["looked"], "room": under.get("room"), "km": under.get("km"), "days": {k: [d.isoformat() for d in v] for k, v in under["days"].items()},
                                             "things": [{k: t[k] for k in ("tall", "km", "room", "at")} for t in under["things"]]},
        "searched": None if p.sought is None or p.sought.looked is None or p.sought.looked.is_empty else
        {"area": mapping(shapely.transform(p.sought.looked.simplify(5), p.flat.back, interleaved=False)), "dense": p.sought.dense, "thin_km2": p.sought.thin / 1e6},
        "doubts": p.doubtful(way), "restrictions": listed, "missing": dict(missing),
        "groups": {g: {"name": name, "colour": colour} for g, (name, colour) in GROUPS.items()}, "said": SAID,
    }
    return _plain(out)
