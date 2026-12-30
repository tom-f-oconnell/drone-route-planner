"""How well the wire finder (routeplan/scan.py) sees wires, against two things that say where wires are without it:
power lines that maps already have, and scans whose makers labelled points as wires (class 14).

    python -m study.wire_test out/wire_test.jsonl [first [last]]

For each region below it takes the mapped lines within 1.5 km, and searches a square of 500 m round the middle of up to two of
them: a small line and a big one. Then squares in wilderness, where there should be nothing. One line of JSON a square.
"""

from __future__ import annotations

import json
import signal
import sys
import time

import numpy as np
import shapely
from scipy.spatial import cKDTree
from shapely.geometry import box as rectangle

from routeplan import scan, wires
from routeplan.plan import Flat

HALF = 250.0  # metres
NEAR = 25.0  # metres that a mapped line may be off, or its wires to the side of it
WIRE = 14  # the class for wire conductors (ASPRS LAS 1.4)
REGIONS = {"Chilao CA": (34.332, -118.005), "Boulder CO": (40.02, -105.33), "Bend OR": (44.00, -121.42), "Flagstaff AZ": (35.24, -111.72), "Asheville NC": (35.52, -82.65),
           "Austin TX": (30.33, -97.95), "Stowe VT": (44.47, -72.72), "Ocala FL": (29.20, -81.75), "Ely MN": (47.88, -91.85), "Leavenworth WA": (47.60, -120.70),
           "Moab UT": (38.55, -109.50), "Lawrence KS": (38.93, -95.30), "Bozeman MT": (45.62, -111.05), "Santa Fe NM": (35.70, -105.88), "Poconos PA": (41.05, -75.35)}
EMPTY = {"Indian Peaks CO": (40.06, -105.62), "Three Sisters OR": (44.08, -121.83), "Linville Gorge NC": (35.92, -81.90), "Kachina Peaks AZ": (35.33, -111.69),
         "Alpine Lakes WA": (47.55, -121.10), "Breadloaf VT": (44.00, -72.93), "Boundary Waters MN": (47.95, -91.50), "San Gabriel CA": (34.28, -117.95)}


def square(lat: float, lng: float, half: float):
    up, across = half / 111_132.0, half / (111_320.0 * np.cos(np.radians(lat)))
    return (lng - across, lat - up, lng + across, lat + up)


def mapped(lat: float, lng: float) -> list:
    b = square(lat, lng, 1500.0)
    return [r for read in (wires.osm, wires.federal) for r in read(b) if r.shape.geom_type in ("LineString", "MultiLineString")]


def sampled(line, every: float = 10.0) -> np.ndarray:
    return np.array([line.interpolate(d).coords[0] for part in shapely.get_parts(line) for d in np.arange(0, part.length, every) for line in [part]]).reshape(-1, 2)


def look(lat: float, lng: float, lines: list) -> dict:
    b = square(lat, lng, HALF)
    flat, where = Flat(b), rectangle(*b)
    t = time.time()
    got = scan.strung(where, flat)
    out = {"points": got.points, "dense": round(got.dense, 2), "thin": bool(got.thin), "scans": {n: [str(a), str(b_)] for n, (a, b_) in got.days.items()}, "seconds": round(time.time() - t, 1)}
    sure, all_ = scan.lines(got.strands), scan.lines(got.strands, unsure=True)
    spots = {k: np.vstack([s.xyz[:, :2] for line in ls for s in line.strands]) if ls else np.zeros((0, 2)) for k, ls in (("sure", sure), ("all", all_))}
    out["found"] = {"sure_lines": len(sure), "sure_m": round(sum(line.length for line in sure)), "doubtful_lines": len(all_) - len(sure), "doubtful_m": round(sum(line.length for line in all_ if not line.sure)),
                    "highest_m": round(max((float(line.over.max()) for line in sure), default=0.0), 1)}
    core = shapely.transform(where, flat.to, interleaved=False)
    out["mapped"] = []
    truth = []
    for r in lines:
        here = shapely.transform(r.shape, flat.to, interleaved=False).intersection(core)
        if here.is_empty or here.length < 100:
            continue
        pts = sampled(here)
        truth.append(pts)
        hit = {k: float((cKDTree(v).query(pts)[0] <= NEAR).mean()) if len(v) else 0.0 for k, v in spots.items()}
        out["mapped"].append({"kind": r.kind, "name": r.name[:40], "metres": round(here.length), "seen_sure": round(hit["sure"], 2), "seen_all": round(hit["all"], 2)})
    if len(spots["sure"]):
        far = cKDTree(np.vstack(truth)).query(spots["sure"])[0] > 2 * NEAR if truth else np.ones(len(spots["sure"]), bool)
        out["found"]["sure_points_off_any_map"] = round(float(far.mean()), 2)
    labelled, n = [], 0
    for name in got.days:  # the scan's own labels, where its makers gave any
        for _, x, y, z, kind, _ in scan.each(name, where, flat, voxel=scan.FINE):
            n += len(x)
            labelled.append(np.column_stack([x, y])[kind == WIRE])
    labelled = np.vstack(labelled) if labelled else np.zeros((0, 2))
    out["labelled_wire_points"] = len(labelled)
    if len(labelled) >= 20:
        out["labelled_seen_sure"] = round(float((cKDTree(spots["sure"]).query(labelled)[0] <= 5.0).mean()), 2) if len(spots["sure"]) else 0.0
        out["labelled_seen_all"] = round(float((cKDTree(spots["all"]).query(labelled)[0] <= 5.0).mean()), 2) if len(spots["all"]) else 0.0
        out["found_on_labelled"] = round(float((cKDTree(labelled).query(spots["all"])[0] <= 5.0).mean()), 2) if len(spots["all"]) else None
    return out


class TooLong(Exception):
    pass


def main() -> None:
    def stop(*_):
        raise TooLong()

    signal.signal(signal.SIGALRM, stop)
    jobs = [("region", k, v) for k, v in REGIONS.items()] + [("empty", k, v) for k, v in EMPTY.items()]
    first, last = int(sys.argv[2]) if len(sys.argv) > 2 else 0, int(sys.argv[3]) if len(sys.argv) > 3 else len(jobs)
    with open(sys.argv[1], "a") as f:
        for what, name, (lat, lng) in jobs[first:last]:
            try:
                signal.alarm(240)
                if what == "empty":
                    sites = [("empty", lat, lng, [])]
                else:
                    lines = mapped(lat, lng)
                    sites = []
                    for want in (("power-minor",), ("power-low", "power-high")):
                        best = max((r for r in lines if r.kind in want), key=lambda r: r.shape.intersection(rectangle(*square(lat, lng, 1500.0))).length, default=None)
                        if best is not None:
                            inside = best.shape.intersection(rectangle(*square(lat, lng, 1500.0)))
                            if inside.length > 0:
                                p = inside.interpolate(0.5, normalized=True) if inside.geom_type == "LineString" else max(shapely.get_parts(inside), key=lambda q: q.length).interpolate(0.5, normalized=True)
                                sites.append((want[0], p.y, p.x, lines))
                    if not sites:
                        f.write(json.dumps({"region": name, "site": "none", "note": "no mapped line within 1.5 km"}) + "\n")
                for kind, a, b, lines in sites:
                    signal.alarm(240)
                    try:
                        row = look(a, b, lines)
                        if row["thin"]:  # under scan.SPARSE the finder stands down. What it would have said:
                            scan.SPARSE, keep = 0.0, scan.SPARSE
                            try:
                                again = look(a, b, lines)
                                row["ungated"] = {k: again.get(k) for k in ("found", "mapped", "seconds", "labelled_seen_all", "found_on_labelled")}
                            finally:
                                scan.SPARSE = keep
                    except TooLong:
                        row = {"note": "stopped after 240 s"}
                    except (OSError, ValueError, KeyError) as e:
                        row = {"note": f"{type(e).__name__}: {e}"[:160]}
                    f.write(json.dumps({"region": name, "site": kind, "lat": round(a, 5), "lng": round(b, 5), **row}) + "\n")
                    f.flush()
                    print(name, kind, {k: v for k, v in row.items() if k not in ("scans",)}, flush=True)
            except TooLong:
                f.write(json.dumps({"region": name, "note": "the maps took over 240 s"}) + "\n")
            except (OSError, ValueError, KeyError) as e:
                f.write(json.dumps({"region": name, "note": f"{type(e).__name__}: {e}"[:160]}) + "\n")
            finally:
                signal.alarm(0)


if __name__ == "__main__":
    main()
