"""Ground heights for a box, about 30 m apart, from the public elevation tiles on AWS (for the US they're USGS and SRTM data)."""

from __future__ import annotations

import os
import gzip
import math
import urllib.request
from pathlib import Path

import numpy as np
from scipy.ndimage import map_coordinates

TILES = "https://s3.amazonaws.com/elevation-tiles-prod/skadi"
KEPT = Path(os.environ.get("ROUTEPLAN_CACHE", "out")) / "ground"  # what was fetched is kept here: out/ where it is run, unless ROUTEPLAN_CACHE says otherwise


def _tile(lat: int, lng: int) -> np.ndarray:
    row = f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}"
    name = f"{row}{'E' if lng >= 0 else 'W'}{abs(lng):03d}.hgt.gz"
    p = KEPT / name
    if not p.exists():
        with urllib.request.urlopen(f"{TILES}/{row}/{name}", timeout=120) as r:
            b = r.read()
        KEPT.mkdir(parents=True, exist_ok=True)
        part = p.with_suffix(".part")
        part.write_bytes(b)
        part.replace(p)
    a = np.frombuffer(gzip.decompress(p.read_bytes()), ">i2").astype(np.float32)
    n = round(math.sqrt(a.size))
    a = a.reshape(n, n)
    return np.where(a < -1000, 0, a)  # no data: the sea


class Ground:
    """Heights in metres above sea level. Call it with latitudes and longitudes."""

    def __init__(self, box: tuple[float, float, float, float], tile=_tile):
        west, south, east, north = (math.floor(v) for v in box)
        rows = []
        for lat in range(north, south - 1, -1):  # neighbours share their edge: drop it
            row = [tile(lat, lng) for lng in range(west, east + 1)]
            rows.append(np.hstack([t[:-1, :-1] for t in row[:-1]] + [row[-1][:-1]]))
            last = np.hstack([t[-1:, :-1] for t in row[:-1]] + [row[-1][-1:]])
        self.a = np.vstack([*rows, last])
        self.per_deg = (self.a.shape[0] - 1) / (north - south + 1)
        self.north, self.west = north + 1, west

    def __call__(self, lat, lng) -> np.ndarray:
        lat, lng = np.broadcast_arrays(np.asarray(lat, float), np.asarray(lng, float))
        return map_coordinates(self.a, [np.atleast_1d((self.north - lat) * self.per_deg), np.atleast_1d((lng - self.west) * self.per_deg)], order=1, mode="nearest").reshape(lat.shape)
