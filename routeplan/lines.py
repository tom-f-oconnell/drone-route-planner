"""Every pole and wire that a plan knows of, as GeoJSON: what maps publish, what a laser scan measured, and what is only taken to be there.

Each feature has `what` ("pole" or "wire"), `source` ("map" or "scan") and `status`.

Poles are Points. status: "published" (on a map; no scan saw it, or none looked), "confirmed" (on a map and seen in a scan),
"detected" (seen in a scan with a wire at its top, on no map), "suspected" (a tall thin thing by a line, on no map, with no wire seen
at its top). Also `kind` ("pole", "tower" or "mast") and `height_m` over the ground where a scan measured it, else null.

Wires are LineStrings. status: "published" (a map's line, not measured), "measured" (a scan's own points: coordinates carry metres above
the sea; `on_map` says whether a map has that line, `over_ground_m` is its highest), "assumed" (a straight line between two poles that a map
has with no line through them, each to the nearest one or two within 150 m: nobody measured or mapped a wire there). Also `kind`, `volts` or null, `name`, and
`doubtful` for rows of points that could be treetops.
"""

from __future__ import annotations

import numpy as np
import shapely
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point, mapping

from .wires import OWN

LINK = 150.0  # metres: poles with no line mapped that stand this near each other are taken to have a wire between them


def collection(p) -> dict:
    """p: a plan.Planner, after its searches."""
    def trim(g):  # six decimals of a degree are a decimetre
        return mapping(shapely.set_precision(g, 1e-6, mode="pointwise"))

    def back(g):
        return trim(shapely.transform(g, p.flat.back, interleaved=False))

    out, supports = [], p.supports()
    for s in supports:
        out.append({"type": "Feature", "geometry": back(Point(s["x"], s["y"])),
                    "properties": {"what": "pole", "source": s["source"], "status": s["status"], "kind": s["kind"], "height_m": None if s["tall"] is None else round(s["tall"], 1)}})
    known = []
    for r, g in zip(p.restrictions, p.shapes):
        if r.wire is None or r.kind == "power-seen" or shapely.get_dimensions(g) != 1:
            continue
        known.append(g.buffer(r.wire.wide + OWN))
        out.append({"type": "Feature", "geometry": trim(r.shape), "properties": {"what": "wire", "source": "map", "status": "published", "kind": r.kind, "volts": r.wire.volts, "name": r.name, "doubtful": False}})
    known = shapely.unary_union(known) if known else None
    for doubtful, lines in ((False, p.lines), (True, p.doubts)):
        for line in lines:
            on_map = bool(known is not None and line.shape.intersection(known).length >= 0.5 * line.shape.length)
            for s in line.strands:
                lng, lat = p.flat.back(s.xyz[:, 0], s.xyz[:, 1])
                keep = np.unique(np.r_[np.arange(0, len(lng), max(1, len(lng) // 40)), len(lng) - 1])
                out.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[round(float(lng[i]), 6), round(float(lat[i]), 6), round(float(s.xyz[i, 2]), 1)] for i in keep]},
                            "properties": {"what": "wire", "source": "scan", "status": "measured", "kind": "power-seen", "volts": None, "name": s.scan, "on_map": on_map,
                                           "over_ground_m": round(float(s.over.max()), 1), "doubtful": doubtful}})
    lone = np.array([[s["x"], s["y"]] for s in supports if s["source"] == "map" and s["of"] in ("power-minor", "power-high") and s.get("alone")]).reshape(-1, 2)
    if len(lone) >= 2:
        far, to = cKDTree(lone).query(lone, k=min(3, len(lone)), distance_upper_bound=LINK)  # a pole carries a wire on to the next one or two, not to every pole near
        for a, b in sorted({(min(i, int(j)), max(i, int(j))) for i in range(len(lone)) for d, j in zip(far[i][1:], to[i][1:]) if np.isfinite(d)}):
            out.append({"type": "Feature", "geometry": back(LineString([lone[a], lone[b]])),
                        "properties": {"what": "wire", "source": "map", "status": "assumed", "kind": "power-minor", "volts": None, "name": "between poles with no line mapped", "doubtful": False}})
    return {"type": "FeatureCollection", "features": out}
