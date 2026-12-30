"""How well poles and towers are found in laser scans (routeplan.scan.poles), against the poles and towers that OpenStreetMap has.

    python -m study.pole_test out/pole_test.jsonl

For each region it takes the mapped poles and towers within 1.5 km, searches a square of 500 m round the place where most of
them are, and counts how many have a pole found within 8 m. Then wilderness squares, where there should be none.
"""

from __future__ import annotations

import json
import signal
import sys
import time

import numpy as np
from scipy.spatial import cKDTree
from shapely.geometry import box as rectangle

from routeplan import scan, wires
from routeplan.plan import Flat
from study.wire_test import EMPTY, HALF, TooLong, square

OFF = 8.0  # metres that a mapped pole may be from where it stands
REGIONS = {"Chilao CA": (34.332, -118.005), "Altadena CA": (34.20, -118.13), "Big Bear CA": (34.24, -116.91), "Tahoe CA": (39.17, -120.14), "Santa Cruz CA": (37.05, -122.07),
           "Marin CA": (37.90, -122.55), "Portland OR": (45.52, -122.75), "Issaquah WA": (47.53, -122.03), "Sedona AZ": (34.87, -111.76), "Flagstaff AZ": (35.20, -111.65),
           "Asheville NC": (35.52, -82.65), "Boone NC": (36.21, -81.67), "Ely MN": (47.90, -91.86), "Duluth MN": (46.80, -92.10), "Burlington VT": (44.48, -73.20), "Stowe VT": (44.47, -72.70)}


def look(lat: float, lng: float, mapped: np.ndarray, kinds: list[str]) -> dict:
    b = square(lat, lng, HALF)
    flat, t = Flat(b), time.time()
    got = scan.strung(rectangle(*b), flat)
    found = scan.poles(got)
    out = {"dense": round(got.dense, 2), "thin": bool(got.thin), "seconds": round(time.time() - t, 1), "columns": len(got.columns), "poles": len(found),
           "wires_m": round(sum(line.length for line in scan.lines(got.strands))), "tall": sorted(round(p.tall) for p in found)}
    if len(mapped):
        x, y = flat.to(mapped[:, 0], mapped[:, 1])
        inside = (np.abs(x) < HALF - 10) & (np.abs(y) < HALF - 10)
        at, kinds = np.column_stack([x, y])[inside], [k for k, i in zip(kinds, inside) if i]
        out["mapped"] = {"poles": kinds.count("power_pole"), "towers": kinds.count("power_tower")}
        if len(at):
            for name, spots in (("pole", np.array([[p.x, p.y] for p in found]).reshape(-1, 2)), ("column", got.columns[:, :2])):
                hit = cKDTree(spots).query(at)[0] <= OFF if len(spots) else np.zeros(len(at), bool)
                out[f"mapped_with_{name}"] = {k: [int(hit[[q == k for q in kinds]].sum()), kinds.count(k)] for k in ("power_pole", "power_tower")}
            if found:
                out["poles_on_no_map"] = int((cKDTree(at).query(np.array([[p.x, p.y] for p in found]))[0] > 2 * OFF).sum())
    return out


def main() -> None:
    def stop(*_):
        raise TooLong()

    signal.signal(signal.SIGALRM, stop)
    with open(sys.argv[1], "a") as f:
        for what, places in (("region", REGIONS), ("empty", EMPTY)):
            for name, (lat, lng) in places.items():
                row = {"region": name, "site": what}
                try:
                    signal.alarm(200)
                    mapped, kinds = np.zeros((0, 2)), []
                    if what == "region":
                        rows = [r for r in wires.overture(square(lat, lng, 1500.0)) if r["class"] in ("power_pole", "power_tower") and r["shape"].geom_type == "Point"]
                        if len(rows) < 3:
                            f.write(json.dumps({**row, "note": f"{len(rows)} mapped poles or towers within 1.5 km"}) + "\n")
                            continue
                        mapped, kinds = np.array([[r["shape"].x, r["shape"].y] for r in rows]), [r["class"] for r in rows]
                        near = cKDTree(mapped * [111_320 * np.cos(np.radians(lat)), 111_132]).query_ball_point(mapped * [111_320 * np.cos(np.radians(lat)), 111_132], 200.0, return_length=True)
                        lng, lat = mapped[int(np.argmax(near))]
                    row.update(lat=round(float(lat), 5), lng=round(float(lng), 5), **look(lat, lng, mapped, kinds))
                except TooLong:
                    row["note"] = "stopped after 200 s"
                except (OSError, ValueError, KeyError) as e:
                    row["note"] = f"{type(e).__name__}: {e}"[:160]
                finally:
                    signal.alarm(0)
                f.write(json.dumps(row) + "\n")
                f.flush()
                print(row, flush=True)


if __name__ == "__main__":
    main()
