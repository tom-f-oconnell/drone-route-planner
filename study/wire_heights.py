"""How high over the ground the government's laser scan saw the mapped power lines between the foothills and Horse Flats, and whether the
FAA's obstacle file has the high places: python -m study.wire_heights route.csv

Two things hang on it. A wire more than 200 ft (61 m) over the ground has to be reported to the FAA (14 CFR 77.9), so one could hope that
every wire that high is in its obstacle file. Here it isn't: the file has nothing within a kilometre of about one in six of the stretches
where a big line hangs that high. And the lowest height a route keeps over the ground is the only cover against a small line that no map
and no scan has, so it says how high the small lines that are mapped get.

It reads what the route planner reads (routeplan/: the maps of power lines, the FAA's file, the laser scans along every line) for the same
box round the route, so it needs the network the first time, a minute, and about 2 GB of memory. A height here is the highest thing the
scan saw within the line's own width, over the ground straight under that place of the line: a tower, or a tree beside a small line,
counts as wire, so the heights of small lines are upper bounds.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

REPORTED = 61.0  # m: 200 ft, over which 14 CFR 77.9 asks for notice to the FAA
ROUTE = "out/route/route.csv"  # what the planner wrote last. Only its two ends and the box round them count


def runs(mask: np.ndarray, breaks: np.ndarray) -> list[tuple[int, int]]:
    """(first, one past the last) of each run of True in `mask`. Where `breaks[k]` is True, a run can't go on from k to k + 1."""
    out, start = [], None
    for k in range(len(mask)):
        if start is not None and (not mask[k] or breaks[k - 1]):
            out.append((start, k))
            start = None
        if mask[k] and start is None:
            start = k
    if start is not None:
        out.append((start, len(mask)))
    return out


def looked(route: str = ROUTE):
    """The planner for the box round a route, with the laser scans read along every power line; the height over its own ground of what
    the scan saw at each place of each line (nan where it didn't look); and the route as metres east and north."""
    from airspace import feeds, wires
    from routeplan.__main__ import old
    from routeplan.ground import Ground
    from routeplan.plan import SLACK, Limits, Planner, around

    line, _ = old(Path(route))
    box = around([(y, x) for x, y, _ in line], None)
    found, missing = feeds.gather(box, feeds.remembering(), wires.FEEDS)
    if missing:
        print("NOT READ:", missing)
    p = Planner(box, Ground(box), wires.joined(found), Limits(), frozenset())
    p.look()
    over = p.wtop - (p.seen.loose + SLACK) - p.height(p.wx, p.wy)
    return p, np.where(p.wline & p.wsaw, over, np.nan), np.column_stack(p.flat.to(line[:, 0], line[:, 1]))


def stretches(p, over: np.ndarray, way: np.ndarray, least: float = REPORTED) -> list[dict]:
    """Each stretch of a line that the scan saw more than `least` m over the ground: how long, how high, where, how far from the nearest
    thing in the FAA's obstacle file and from the nearest wire span in it, and how far from the route."""
    listed = [r for r in p.restrictions if r.kind == "obstacle"]
    ox, oy = p.flat.to(np.array([r.shape.x for r in listed]), np.array([r.shape.y for r in listed]))
    span = np.array(["span" in r.name.lower() for r in listed])
    out = []
    for i in np.unique(p.whose[np.isfinite(over)]):
        m = np.flatnonzero((p.whose == i) & p.wline)
        apart = np.hypot(np.diff(p.wx[m]), np.diff(p.wy[m]))
        step = float(np.median(apart)) if len(apart) else 20.0
        for a, b in runs(np.nan_to_num(over[m], nan=-1.0) > least, np.append(apart > 3 * step, False)):
            s = m[a:b]
            d = np.hypot(ox[None, :] - p.wx[s][:, None], oy[None, :] - p.wy[s][:, None])
            top = s[int(np.argmax(over[s]))]
            lng, lat = p.flat.back(p.wx[top], p.wy[top])
            out.append(dict(kind=p.restrictions[i].kind, name=p.restrictions[i].name, metres=len(s) * step, highest=float(over[top]), lat=float(lat), lng=float(lng),
                            listed_m=float(d.min()), listed=listed[int(np.argmin(d.min(0)))].name, span_m=float(d[:, span].min()) if span.any() else float("inf"),
                            route_m=float(np.hypot(way[:, 0] - p.wx[top], way[:, 1] - p.wy[top]).min())))
    return out


def main(route: str = ROUTE) -> int:
    p, over, way = looked(route)
    S = stretches(p, over, way)
    n = sum(r.kind == "obstacle" for r in p.restrictions)
    print(f"The FAA's obstacle file has {n} things in the box, {sum(r.kind == 'obstacle' and 'span' in r.name.lower() for r in p.restrictions)} of them wire spans. "
          f"The scan looked at {np.isfinite(over[p.wline]).mean():.0%} of the places along the mapped lines.")
    for kind, what in (("power-high", "Big lines (100 kV and up, or voltage unknown)"), ("power-low", "Small lines")):
        for least in (REPORTED, 80.0, 100.0):
            q = [s for s in S if s["kind"] == kind and s["highest"] > least and s["metres"] >= 60]
            if q:
                print(f"{what}: {len(q)} stretches of 60 m or more with something over {least:.0f} m over the ground ({sum(s['metres'] for s in q) / 1000:.1f} km of line). "
                      f"The FAA's file has something within 500 m of {sum(s['listed_m'] < 500 for s in q)} of them, within 1 km of {sum(s['listed_m'] < 1000 for s in q)}, "
                      f"and a wire span within 1 km of {sum(s['span_m'] < 1000 for s in q)}.")
            else:
                print(f"{what}: no stretch of 60 m or more over {least:.0f} m.")
    print("Over 80 m, with nothing from the FAA's file within 1 km, nearest the route first:")
    for s in sorted((s for s in S if s["highest"] > 80 and s["metres"] >= 60 and s["listed_m"] > 1000), key=lambda s: s["route_m"])[:12]:
        print(f"    {s['name'][:32]:32} {s['highest']:4.0f} m up, {s['metres']:4.0f} m of line over {REPORTED:.0f} m, at {s['lat']:.4f}, {s['lng']:.4f}: nearest listed thing {s['listed_m']:5.0f} m away, "
              f"{s['route_m']:5.0f} m from the route")
    low = np.isfinite(over) & np.array([p.restrictions[i].kind == "power-low" for i in p.whose])
    a = over[low]
    each = np.array([np.nanmax(over[low & (p.whose == i)]) for i in np.unique(p.whose[low])])
    heights = (30, 40, 45, 50, 55, 61, 65, 70, 75)
    print(f"Small lines: {len(each)} lines, {len(a) * 20 / 1000:.0f} km seen, highest {a.max():.0f} m. Share of their length over " + ", ".join(f"{h} m: {(a > h).mean():.1%}" for h in heights))
    print("    lines whose highest place is over " + ", ".join(f"{h} m: {int((each > h).sum())}" for h in heights))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:2]))
