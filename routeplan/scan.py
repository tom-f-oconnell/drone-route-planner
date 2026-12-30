"""What the government's laser scans saw standing over the ground: wires, towers, trees, anything. Public, no key.

The USGS publishes each of its scans of the country (3DEP lidar) as a tree of files on Amazon's public storage, in which every level
down holds the same ground with points twice as close together. `look` fetches only the files over the places asked about, down to the
level where points are about 4 m apart, and keeps the highest point in each 10 m square. A power line's wires are in that: at five
places near Pasadena, of the 13.8 million points that the scan has there, 16 are more than 3 m over the highest that this kept
within 25 m of them, and each of those is one point alone in the air (docs/planner.md).

A scan shows what stood there on the days it was flown, so a line built since isn't in it, and a wire hangs higher on a cold day than
a hot one. plan.py adds room for the second, and shows the days so that a person can judge the first.

`strung` picks the wires themselves out of a scan, for the lines that no map has: local power and telephone lines mostly. It reads
the points closer together (1.6 m apart: about 8 to the square metre where the scan has that many), so it's for small areas: round
the places to take off and land, or a strip along a way that was found. A wire is points that hang in clear air, in a long
straight line seen from above, and a smooth curve seen from the side. `lines` sorts the wires into lines, and leaves out what
could as well be the tips of trees in a row. `followed` goes on along the wires that run out of the place searched.

    python -m routeplan.scan 34.3318,-118.0048 --within 500                  the wires within 500 m of a place, mapped or not
    python -m routeplan.scan 34.3318,-118.0048 --within 300 --follow 6000    and on along them, up to 6 km from there
"""

from __future__ import annotations

import os
import io
import json
import math
import re
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import shapely
from scipy.ndimage import distance_transform_edt, maximum_filter, minimum_filter, uniform_filter
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree
from shapely.geometry import LineString, MultiLineString, Point, box as rectangle, shape

BUCKET = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public"
INDEX = "https://raw.githubusercontent.com/hobuinc/usgs-lidar/master/boundaries/resources.geojson"  # the outline of every scan, as the USGS's own viewer has them
KEPT = Path(os.environ.get("ROUTEPLAN_CACHE", "out")) / "scan"  # what was fetched is kept here: out/ where it is run, unless ROUTEPLAN_CACHE says otherwise
EARTH = 6378137.0  # the scans are stored in "web Mercator" metres, on a ball of this radius
GROUND, LOW, HIGH = 2, 7, 18  # the classes that a scan's makers give to the ground, and to points they took for faults: under the ground, and up in the air
VOXEL = 4.0  # metres between the points asked for
SQUARE = 10.0  # metres: the highest point is kept for each square this wide
LINK = 20.0  # metres: points that the makers took for faults in the air are one thing if they're no further apart than this
FEW, MANY = 3, 6  # such a thing is kept if it has this many points and touches something the makers kept, or this many anyway
GPS = datetime(1980, 1, 6)
# for finding wires:
FINE = 1.6  # metres between the points asked for
TILE, EDGE = 480.0, 60.0  # metres: wires are looked for in one square this wide at a time, with this much more round it, so that a wire across two squares is whole in both
UNDER, LOWEST, HIGHEST = 0.5, 4.0, 150.0  # metres over the ground: from where a thing counts as standing under a wire, and how low and how high a wire is looked for
CLEAR = 2.5  # metres that a wire is over all the ground within 3 m of it
AROUND, UNDER_IT, OVER_IT = 45, 6, 6  # of the one-metre boxes round a point, how many may have anything in them if it's to hang in clear air: see `hanging`
ANGLE, ACROSS = 0.25, 0.5  # degrees and metres: how finely straight lines are told apart
LEAST, FEWEST = 30.0, 10  # metres and points: nothing shorter, or of fewer, is taken for a wire
GAP, FILLED = 12.0, 0.5  # metres that a wire may go unseen, as under a tree, and the share of every 4 m along it that must have a point
NEAR, STEEP = 0.4, 0.6  # metres, and metres per metre along: how far up or down the next point of a wire may be
PLACES = 8  # a wire has points in at least this many different 2 m lengths of it
WINDOW, ROUGH = 32.0, 0.35  # metres: over any such length a wire hangs in a curve, and its points are no further from that curve than this
THIN = 0.2  # metres: nor further than this to either side of a straight line, if it's one wire alone: see Line.sure
BESIDE, JOINED, SAME_WAY = 8.0, 20.0, 15.0  # metres, metres, degrees: wires this near each other that run the same way are one line, and so are wires whose ends are this near


def mercator(lng, lat):
    return EARTH * np.radians(lng), EARTH * np.log(np.tan(np.pi / 4 + np.radians(lat) / 2))


def degrees(x, y):
    return np.degrees(np.asarray(x) / EARTH), np.degrees(2 * np.arctan(np.exp(np.asarray(y) / EARTH)) - np.pi / 2)


def kept(url: str, days: float | None = None, folder: Path | None = None) -> bytes:
    """A file, from the disk if it was fetched before: a scan's files never change. Asks three times.

    days: fetch it again when the copy is older than this, for the one file that does change."""
    p = (folder or KEPT) / url.split("://", 1)[1].split("/", 1)[1]
    if p.exists() and (days is None or time.time() - p.stat().st_mtime < days * 86400):
        return p.read_bytes()
    for tries_left in (2, 1, 0):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "(airspace planner)"}), timeout=120) as r:
                b = r.read()
            break
        except OSError:
            if not tries_left:
                if p.exists():
                    return p.read_bytes()  # an old copy is better than none
                raise
            time.sleep(2)
    p.parent.mkdir(parents=True, exist_ok=True)
    part = p.with_name(f"{p.name}.{threading.get_ident()}.part")
    part.write_bytes(b)
    part.replace(p)
    return b


def flown(name: str) -> int:
    """The year of a scan, as far as its name says: CA_LosAngeles_1_B23 is 2023, USGS_LPC_CA_LosAngeles_2016_LAS_2018 is 2016."""
    batch = re.search(r"_B(\d\d)(?:_|$)", name)
    year = re.search(r"(?<!\d)(19[89]\d|20[0-4]\d)(?!\d)", name)
    return 2000 + int(batch.group(1)) if batch else int(year.group(1)) if year else 0


def scans(where, get=kept) -> list[tuple[str, object]]:
    """The scans that cover any of a shape (in longitude and latitude), newest first, each with its outline."""
    index = json.loads(get(INDEX, days=30))
    found = [(f["properties"]["name"], shape(f["geometry"])) for f in index["features"] if f.get("geometry")]
    return sorted(((n, shapely.make_valid(g)) for n, g in found if g.intersects(where)), key=lambda s: flown(s[0]), reverse=True)


def points(laz: bytes) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """One file of a scan as x, y, z, class and the time of each point."""
    try:
        import laspy
    except ImportError as e:
        raise ValueError("reading laser scans needs laspy and lazrs: pip install -r requirements.txt") from e
    las = laspy.read(io.BytesIO(laz))
    when = np.asarray(las.gps_time) if "gps_time" in las.point_format.dimension_names else np.zeros(len(las.x))
    return np.asarray(las.x), np.asarray(las.y), np.asarray(las.z), np.asarray(las.classification), when


def day(gps: float) -> date | None:
    """The day of a point. Scans since about 2010 count seconds from 1980, less a thousand million; older ones only within a week."""
    return (GPS + timedelta(seconds=gps + 1e9)).date() if abs(gps) > 1e7 else None


@dataclass
class Seen:
    """The highest thing that scans saw in each square of a grid, in a planner's own metres. -inf where they didn't look."""

    x0: float
    y0: float
    top: np.ndarray  # metres above the sea; the first row is the southmost
    res: float = SQUARE
    loose: float = VOXEL  # metres that a top may be higher than what was kept of it
    days: dict = field(default_factory=dict)  # for each scan used: the first and last day of its points here
    had: set = field(default_factory=set)  # the files read so far
    ground: np.ndarray | None = None  # the highest point in each square that the scan's makers took for ground

    @classmethod
    def over(cls, corners: tuple[float, float, float, float], res: float = SQUARE) -> "Seen":
        """Nothing seen yet, between the west, south, east and north of an area in metres."""
        return cls(corners[0], corners[1], np.full((math.ceil((corners[3] - corners[1]) / res), math.ceil((corners[2] - corners[0]) / res)), -np.inf, np.float32), res)

    @property
    def looked(self) -> np.ndarray:
        return np.isfinite(self.top)

    def _square(self, x, y):
        i, j = np.floor((np.asarray(y) - self.y0) / self.res).astype(int), np.floor((np.asarray(x) - self.x0) / self.res).astype(int)
        return i, j, (i >= 0) & (i < self.top.shape[0]) & (j >= 0) & (j < self.top.shape[1])

    def add(self, x, y, z, ground=None) -> None:
        """Points, and which of them are ground."""
        i, j, ok = self._square(x, y)
        np.maximum.at(self.top, (i[ok], j[ok]), np.asarray(z)[ok].astype(np.float32))
        if ground is not None and ground.any():
            if self.ground is None:
                self.ground = np.full(self.top.shape, -np.inf, np.float32)
            ok &= ground
            np.maximum.at(self.ground, (i[ok], j[ok]), np.asarray(z)[ok].astype(np.float32))
        self.__dict__.pop("_near", None)

    def stands(self) -> np.ndarray:
        """How tall the highest thing in each square stands over the ground there: 0 for bare ground, and for squares not looked
        at. Where a square has no ground point, under thick trees or wires over a gorge, the highest ground within 30 m counts."""
        if self.ground is None:
            return np.zeros(self.top.shape, np.float32)
        ground = np.where(np.isfinite(self.ground), self.ground, maximum_filter(self.ground, size=7, mode="nearest"))
        ok = np.isfinite(self.top) & np.isfinite(ground)
        return np.where(ok, self.top - np.where(ok, ground, 0), 0).astype(np.float32)

    def near(self, x, y, reach: float, square: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """The highest thing within `reach` metres of each place (-inf where nothing was looked at), and whether most of what's
        that near was looked at. square: within a square that holds the circle, which is quicker for a long reach."""
        k = math.ceil(reach / self.res)
        key = (k, square)
        cache = self.__dict__.setdefault("_near", {})
        if key not in cache:
            yy, xx = np.ogrid[-k:k + 1, -k:k + 1]
            most = maximum_filter(self.top, size=2 * k + 1, mode="nearest") if square else maximum_filter(self.top, footprint=yy**2 + xx**2 <= (reach / self.res + 0.71) ** 2, mode="nearest")
            cache[key] = most, uniform_filter(self.looked.astype(np.float32), 2 * k + 1, mode="constant")
        most, share = cache[key]
        i, j, ok = self._square(x, y)
        i, j = np.clip(i, 0, self.top.shape[0] - 1), np.clip(j, 0, self.top.shape[1] - 1)
        return np.where(ok, most[i, j], -np.inf), ok & (share[i, j] > 0.6)


def each(name: str, where, flat, get=kept, voxel: float = VOXEL):
    """The points of one scan over some places, a file at a time: the file's name, then x and y in the planner's metres, metres
    above the sea, the class that the scan's makers gave each point, and its time. Points that they took for faults under the
    ground are left out. where: a shape in longitude and latitude. voxel: about how far apart the points are to be."""
    about = json.loads(get(f"{BUCKET}/{name}/ept.json"))
    if str((about.get("srs") or {}).get("horizontal")) != "3857" or about.get("dataType") != "laszip":
        raise ValueError(f"the scan {name} is stored in a way this can't read")
    b, span = about["bounds"], about["span"]
    size = b[3] - b[0]
    area = shapely.transform(where, lambda c: np.column_stack(mercator(c[:, 0], c[:, 1])))
    shapely.prepare(area)
    lat = math.radians((where.bounds[1] + where.bounds[3]) / 2)
    deepest = max(0, math.ceil(math.log2(size * math.cos(lat) / span / voxel)))  # a Mercator metre is cos(latitude) of a real one

    def over(key: str) -> bool:
        d, x, y, _ = map(int, key.split("-"))
        s = size / 2**d
        return d <= deepest and area.intersects(rectangle(b[0] + x * s, b[1] + y * s, b[0] + (x + 1) * s, b[1] + (y + 1) * s))

    def read(key: str):
        x, y, z, kind, when = points(get(f"{BUCKET}/{name}/ept-data/{key}.laz"))
        ok = (kind != LOW) & shapely.contains_xy(area, x, y)
        x, y = flat.to(*degrees(x[ok], y[ok]))
        return x, y, z[ok], kind[ok], when[ok]

    keys, pages = [], ["0-0-0-0"]
    with ThreadPoolExecutor(16) as at_once:
        while pages:
            listed = list(at_once.map(lambda k: json.loads(get(f"{BUCKET}/{name}/ept-hierarchy/{k}.json")), pages))
            pages = []
            for page in listed:
                for key, n in page.items():
                    if n and over(key):
                        (pages if n == -1 else keys).append(key)
        keys = list(dict.fromkeys(keys))
        for key, got in zip(keys, at_once.map(read, keys)):
            yield (key, *got)


def seen(name: str, where, flat, into: Seen, get=kept, voxel: float = VOXEL) -> Seen:
    """Adds what one scan saw over some places. where: a shape in longitude and latitude, such as strips along power lines.
    flat: the planner's own metres (.to and .back).

    Points that the scan's makers took for faults in the air are kept where several of them make one thing: in the 2023 scan of
    Los Angeles every return more than about 150 m over the ground was filed as such a fault, and the highest wires over the
    canyons with them. One or two alone in the air, birds mostly, are dropped: there are some over every ridge."""
    if where.is_empty:
        return into
    loose, first, last = [], math.inf, -math.inf
    for key, x, y, z, kind, when in each(name, where, flat, get, voxel):  # a file read before for other places is read again: only its points over the places asked about were kept
        fault, ground = kind == HIGH, kind == GROUND
        into.add(x[~fault], y[~fault], z[~fault], ground[~fault])
        loose.append(np.column_stack([x[fault], y[fault], z[fault]]))
        if len(when):
            first, last = min(first, float(when.min())), max(last, float(when.max()))
        into.had.add((name, key))
    loose = np.vstack(loose) if loose else np.zeros((0, 3))
    if len(loose):
        near, _ = into.near(loose[:, 0], loose[:, 1], LINK)
        touches = loose[:, 2] <= near + LINK  # something kept is no more than LINK to the side of it and LINK under it
        pairs = cKDTree(loose).query_pairs(LINK, output_type="ndarray")
        _, group = connected_components(coo_matrix((np.ones(len(pairs), bool), (pairs[:, 0], pairs[:, 1])), shape=(len(loose),) * 2), directed=False)
        size = np.bincount(group)[group]
        into.add(*loose[(size >= MANY) | (size >= FEW) & np.isin(group, group[touches])].T)
    if math.isfinite(first) and day(first):
        had = into.days.get(name)
        into.days[name] = (min(day(first), had[0]) if had else day(first), max(day(last), had[1]) if had else day(last))
    into.loose = max(into.loose, voxel)
    return into


def look(where, flat, into: Seen, get=kept, voxel: float = VOXEL) -> Seen:
    """Adds what the scans saw over some places, taking each place from the newest scan that covers it."""
    for name, outline in scans(where, get):
        part = where.intersection(outline)
        if not part.is_empty:
            seen(name, part, flat, into, get, voxel)
        where = where.difference(outline)
        if where.is_empty or where.area < 1e-9:
            break
    return into


def heights(x, y, z, ground, west: float, south: float, size: float, res: float = 2.0) -> tuple[np.ndarray, np.ndarray] | None:
    """How far over the ground each point is, twice: over the lowest ground point of its 2 m square, smoothed, and over the
    highest ground point within 3 m or so. The second is what tells a wire from the edge of a cliff, which is high over the
    ground at its foot and no height at all over the ground behind it. A square with no ground point takes the nearest that
    has one. Where the scan's makers marked no ground, the lowest point of any kind within 10 m stands in."""
    n = math.ceil(size / res)
    i, j = np.clip(((y - south) / res).astype(int), 0, n - 1), np.clip(((x - west) / res).astype(int), 0, n - 1)
    marked = ground.sum() > 0.01 * len(x)
    low, high = np.full((n, n), np.inf), np.full((n, n), -np.inf)
    np.minimum.at(low, (i[ground], j[ground]) if marked else (i, j), z[ground] if marked else z)
    if not np.isfinite(low).any():
        return None
    if marked:
        np.maximum.at(high, (i[ground], j[ground]), z[ground])
    else:
        low = minimum_filter(low, 5, mode="nearest")
        high = low
    nearest = tuple(distance_transform_edt(~np.isfinite(low), return_distances=False, return_indices=True))
    return z - uniform_filter(low[nearest], 3, mode="nearest")[i, j], z - maximum_filter(high[nearest], 3, mode="nearest")[i, j]


def hanging(x, y, h, west: float, south: float, size: float) -> np.ndarray:
    """Which points hang in clear air, as a wire's do and a tree's don't. Space is cut into one-metre boxes, and a point hangs if:

    - at most 45 of the 243 boxes within 4 m to each side and 1 m up and down have anything in them. A wire fills 9 of them,
      three wires on one cross-arm 27, the crown of a tree most;
    - at most 6 of the 50 boxes within 2 m to each side and from 2 to 3 m under it have, and at most 6 of the 75 from 2 to 4 m
      over it: empty air, or one more wire. So the top of a tree isn't hanging, nor its lowest branch, nor the tips of brush.
      Nor are the lower wires on a pole that has several over them: the line is found by its top wires."""
    ok = (h >= UNDER) & (h < HIGHEST)
    n, up = math.ceil(size) + 1, int(h[ok].max() - UNDER) + 1 if ok.any() else 1
    i, j, k = np.clip((y - south).astype(int), 0, n - 1), np.clip((x - west).astype(int), 0, n - 1), np.clip((h - UNDER).astype(int), 0, up - 1)
    full = np.zeros((n, n, up), np.float32)
    full[i[ok], j[ok], k[ok]] = 1
    out = ok & (h >= LOWEST) & (uniform_filter(full, size=(9, 9, 3), mode="constant")[i, j, k] * 243 <= AROUND + 0.5)
    layer = uniform_filter(full, size=(5, 5, 1), mode="constant") * 25
    for steps, most in (((-3, -2), UNDER_IT), ((2, 3, 4), OVER_IT)):
        out &= sum(np.where((k + step >= 0) & (k + step < up), layer[i, j, np.clip(k + step, 0, up - 1)], 0) for step in steps) <= most + 0.5
    return out


TALL, FULL, ALONE = 6.0, 0.6, 0.06  # metres, and two shares: what stands this tall, with points in this share of every 2 m of its height, and with
# no more than this share of the boxes round it filled, is a column: a pole, a tower's leg or mast, a dead tree, a lamp post


def columns(x, y, h, z, west: float, south: float, size: float) -> np.ndarray:
    """Thin things that stand alone: x, y, metres above the sea at the top, and how tall. Space is cut into one-metre boxes. A
    column is a square metre (with the eight round it, as a pole seldom stands in the middle of one) that has points from 2 m
    over the ground up to TALL or more with few gaps, while from 2.5 to 4.5 m to every side of it, between 3 m up and 2 m under
    its top, nearly all boxes are empty. So a tree isn't one, for its crown, nor a wall. The top 2 m are left out of that, as
    that's where a pole's wires and cross-arms are."""
    ok = (h >= 2.0) & (h < HIGHEST)
    if ok.sum() < 3:
        return np.zeros((0, 4))
    n, up = math.ceil(size) + 1, int(h[ok].max()) + 2
    i, j, k = np.clip((y - south).astype(int), 0, n - 1), np.clip((x - west).astype(int), 0, n - 1), np.clip(h.astype(int), 0, up - 1)
    full = np.zeros((n, n, up), np.float32)
    full[i[ok], j[ok], k[ok]] = 1
    own = maximum_filter(full, size=(3, 3, 1), mode="constant")
    twos = np.maximum(own[:, :, 2:up - (up % 2):2], own[:, :, 3:up - (up % 2) + 1:2]) if up >= 4 else np.zeros((n, n, 0), np.float32)  # every 2 m from 2 m up
    if twos.shape[2] < 2:
        return np.zeros((0, 4))
    filled = np.cumsum(twos, axis=2) / np.arange(1, twos.shape[2] + 1)
    good = (twos > 0) & (filled >= FULL) & (2 * np.arange(1, twos.shape[2] + 1) + 2 >= TALL)
    levels = np.where(good.any(axis=2), twos.shape[2] - 1 - np.argmax(good[:, :, ::-1], axis=2), -1)  # the highest 2 m that it reaches with few gaps
    ring = uniform_filter(full, size=(9, 9, 1), mode="constant") * 81 - uniform_filter(full, size=(5, 5, 1), mode="constant") * 25
    below = np.cumsum(ring, axis=2)
    top = 2 * levels + 3  # the box its top is in, about
    upto = np.clip(top - 2, 3, up - 1)
    ii, jj = np.indices(levels.shape)
    around = below[ii, jj, upto] - below[ii, jj, 2]
    is_one = (levels >= 0) & (around <= ALONE * 56 * np.maximum(upto - 2, 1))
    best = maximum_filter(np.where(is_one, levels, -1), size=5, mode="constant")
    at_i, at_j = np.nonzero(is_one & (levels == best))
    if not len(at_i):
        return np.zeros((0, 4))
    keep, out = np.ones(len(at_i), bool), []
    seen = cKDTree(np.column_stack([at_i, at_j]))
    for a, b in seen.query_pairs(2.9):  # one column, found in two of its nine squares
        keep[max(a, b)] = False
    pts = cKDTree(np.column_stack([x[ok], y[ok]]))
    for a, b in zip(at_i[keep], at_j[keep]):
        cx, cy = west + b + 0.5, south + a + 0.5
        mine = np.flatnonzero(ok)[pts.query_ball_point([cx, cy], 1.6)]
        if len(mine) >= 3:
            t = mine[np.argmax(h[mine])]
            high = mine[h[mine] >= 0.5 * h[t]]
            out.append((float(np.median(x[high])), float(np.median(y[high])), float(z[t]), float(h[t])))
    return np.array(out).reshape(-1, 4)


def chained(s: np.ndarray, z: np.ndarray) -> np.ndarray:
    """Sorts points along a straight line into strands, by how far along (s, ascending) and how high (z) each is: a point joins
    the strand whose last point is within GAP behind it and nearest it in height, if that's no further up or down than a wire
    could go. Returns each point's strand."""
    strand, tips = -np.ones(len(s), int), []
    for i in range(len(s)):
        best, least = -1, np.inf
        for k, j in enumerate(tips):
            ds = s[i] - s[j]
            if ds <= GAP:
                dz = abs(z[i] - z[j])
                if dz <= NEAR + STEEP * ds and dz < least:
                    best, least = k, dz
        if best < 0:
            best = len(tips)
            tips.append(i)
        strand[i], tips[best] = best, i
    return strand


def rough(s: np.ndarray, z: np.ndarray, curve: int = 2) -> float:
    """How far a strand is from the curve that a hanging wire makes. Its points are first averaged over every 2 m along it. Then,
    for every 32 m of it that has six or more of those, their spread about the best parabola through them; and of those spreads
    the middle one, since where a wire passes a pole it isn't one curve. Infinite if no 32 m of it has six: a few clumps of
    points in a row, such as the tips of four trees, are no wire however well a curve can be put through them.

    curve: 2 for heights. With 1 and how far to one side each point is, it's how far the strand is from straight, seen from above."""
    _, place = np.unique(((s - s[0]) // 2).astype(int), return_inverse=True)
    n = np.bincount(place)
    s, z, each = np.bincount(place, s) / n, np.bincount(place, z) / n, []
    for a in np.arange(s[0], max(s[-1] - WINDOW / 2, s[0] + 1e-6), WINDOW / 2):
        m = (s >= a) & (s < a + WINDOW)
        if m.sum() >= 6 and np.ptp(s[m]) >= WINDOW / 2:
            t = s[m] - s[m].mean()
            each.append(math.sqrt(float(((z[m] - np.polyval(np.polyfit(t, z[m], curve), t)) ** 2).sum()) / (m.sum() - curve - 1)))
    return float(np.median(each)) if each else math.inf


SPARSE = 4.0  # points to the square metre: under this no wires are looked for (Strung.thin)


def strands(x, y, z, tries: int = 20000) -> list[tuple[np.ndarray, float]]:
    """The wires among points that hang in the air: for each, the numbers of its points in order along it, and how far it is from
    straight seen from above (`rough`, of how far to one side its points are).

    Seen from above, each span of a wire is a straight line, so every straight line that many of the points are on is tried, the
    fullest first (a Hough transform, over the half-metre squares that have a point). The points along one are then sorted into
    strands by height, and a strand is a wire if it's long, has few gaps and hangs in a curve. Two wires half a metre apart on
    one cross-arm come out as one strand a metre wide, and so can the tips of trees in a row down a slope: Line.sure tells
    those apart, by the company each keeps."""
    if len(x) < FEWEST:
        return []
    mx, my = (x.min() + x.max()) / 2, (y.min() + y.max()) / 2
    px, py = x - mx, y - my
    _, first, place = np.unique((np.floor(px * 2).astype(np.int64) << 32) + np.floor(py * 2).astype(np.int64), return_index=True, return_inverse=True)
    cx, cy = (np.floor(px[first] * 2) + 0.5) / 2, (np.floor(py[first] * 2) + 0.5) / 2  # the squares
    order, starts = np.argsort(place, kind="stable"), np.r_[0, np.cumsum(np.bincount(place, minlength=len(cx)))]
    angle = np.radians(np.arange(0, 180, ANGLE))
    co, si = np.cos(angle), np.sin(angle)
    reach = float(np.hypot(cx, cy).max()) + 2
    across = int(2 * reach / ACROSS) + 3
    alive, out = np.ones(len(cx), bool), []
    for _ in range(3):  # and again with the squares that are left: of wires a metre apart, only the fullest line between them is tried the first time
        before, ax, ay = len(out), cx[alive], cy[alive]
        if len(ax) < FEWEST:
            break
        votes = np.zeros((len(angle), across), np.int32)
        for k in range(len(angle)):
            votes[k] = np.bincount(((ax * co[k] + ay * si[k] + reach) / ACROSS).astype(int) + 1, minlength=across)
        votes[:, 1:-1] += votes[:, :-2] + votes[:, 2:]  # each line taken 1.5 m wide
        peaks = np.flatnonzero(((votes >= FEWEST) & (votes == maximum_filter(votes, size=(5, 5), mode="wrap"))).ravel())
        peaks = peaks[np.argsort(-votes.ravel()[peaks], kind="stable")][:tries]
        for k, r in zip(*np.unravel_index(peaks, votes.shape)):
            near = np.flatnonzero(alive & (np.abs(cx * co[k] + cy * si[k] - ((r - 0.5) * ACROSS - reach)) < 1.5))
            if len(near) < FEWEST:
                continue
            s = cy[near] * co[k] - cx[near] * si[k]
            o = np.argsort(s)
            s, near = s[o], near[o]
            cut = np.flatnonzero(np.diff(s) > 2 * GAP)
            for a, e in zip(np.r_[0, cut + 1], np.r_[cut + 1, len(s)]):
                if e - a < FEWEST or s[e - 1] - s[a] < LEAST:
                    continue
                q = near[a:e]
                for _ in range(2):  # the straight line fitted to these squares, not the nearest of the angles tried, and all the squares along that
                    p = np.column_stack([cx[q], cy[q]])
                    m = p.mean(axis=0)
                    _, v = np.linalg.eigh((p - m).T @ (p - m))
                    q = np.flatnonzero(alive & (np.abs((cx - m[0]) * v[0, 0] + (cy - m[1]) * v[1, 0]) < 0.9))
                    t = (cx[q] - m[0]) * v[0, 1] + (cy[q] - m[1]) * v[1, 1]
                    o = np.argsort(t)
                    q, t = q[o], t[o]
                    gaps = np.flatnonzero(np.diff(t) > 2 * GAP)
                    lo, hi = np.r_[0, gaps + 1], np.r_[gaps + 1, len(t)]
                    mid = min(int(np.searchsorted(t[hi - 1], 0.0)), len(lo) - 1)  # the stretch of them that the middle is in
                    q = q[lo[mid]:hi[mid]]
                    if len(q) < FEWEST:
                        break
                if len(q) < FEWEST:
                    continue
                pts = np.concatenate([order[starts[c]:starts[c + 1]] for c in q])
                off = np.column_stack([px[pts], py[pts]]) - m
                along, aside = off @ v[:, 1], off @ v[:, 0]
                o = np.argsort(along)
                pts, along, aside = pts[o], along[o], aside[o]
                high = z[pts]
                which = chained(along, high)
                for w in np.flatnonzero(np.bincount(which) >= FEWEST):
                    mine = which == w
                    sw = along[mine]
                    length, twos = sw[-1] - sw[0], np.unique(((sw - sw[0]) // 2).astype(int))
                    if length >= LEAST and len(twos) >= PLACES and len(np.unique(twos // 2)) * 4 >= FILLED * length and rough(sw, high[mine]) <= ROUGH:
                        out.append((pts[mine], rough(sw, aside[mine], 1)))
                        alive[place[pts[mine]]] = False
        if len(out) == before:
            break
    return out


@dataclass(eq=False)
class Strand:
    """One wire as a scan saw it."""

    xyz: np.ndarray  # its points in order along it: x and y in the planner's metres, and metres above the sea
    over: np.ndarray  # how far over the ground each is
    scan: str = ""
    side: float = 0.0  # metres that its points are to either side of a straight line: about 0.1 for one wire, 0.3 or more for two taken as one, and for treetops

    @property
    def line(self) -> LineString:
        return LineString(self.xyz[[0, -1], :2])

    @property
    def length(self) -> float:
        return float(np.hypot(*(self.xyz[-1, :2] - self.xyz[0, :2])))


@dataclass
class Line:
    """Wires that run side by side or end to end: a power line with its three wires, over however many poles."""

    strands: list[Strand]

    @property
    def shape(self) -> MultiLineString:
        return MultiLineString([s.line for s in self.strands])

    def _places(self) -> tuple[np.ndarray, np.ndarray]:
        """Places every 10 m or so along each of its wires: how many metres of wire each stands for, and how many of the wires
        pass within 8 m of it, itself among them."""
        at, each = [], []
        for s in self.strands:
            along = np.hypot(*(s.xyz[:, :2] - s.xyz[0, :2]).T)
            n = max(1, round(s.length / 10.0))
            k = np.unique(np.searchsorted(along, (np.arange(n) + 0.5) * s.length / n).clip(0, len(along) - 1))
            at.append(s.xyz[k, :2])
            each.append(np.full(len(k), s.length / len(k)))
        at, tips = np.vstack(at), np.array([s.xyz[[0, -1], :2] for s in self.strands])
        way = tips[:, 1] - tips[:, 0]
        t = ((at[:, None] - tips[None, :, 0]) * way[None]).sum(axis=2) / np.maximum((way**2).sum(axis=1), 1e-9)[None]  # how far along each wire the place is, from 0 to 1
        off = np.hypot(*np.moveaxis(at[:, None] - tips[None, :, 0] - t[..., None] * way[None], 2, 0))
        return np.concatenate(each), ((t >= 0) & (t <= 1) & (off <= BESIDE)).sum(axis=1)  # beside it, not on from its end

    @property
    def wires(self) -> int:
        """How many run side by side, along most of it. Two that are less than a metre apart can have been taken for one."""
        return max(1, int(np.median(self._places()[1])))

    @property
    def length(self) -> float:
        """Of the line, not of all its wires together: where three run side by side, each counts for a third."""
        each, beside = self._places()
        return float((each / beside).sum())

    @property
    def sure(self) -> bool:
        """Whether these are surely wires: two or more side by side, or one that is thin seen from above. The tips of trees in a
        row down a slope can pass for one wire seen from the side, but they're a metre wide, and there aren't two such rows
        together. Of the 12 lines found round Chilao and Pasadena that were checked by eye, the two that weren't wires were the
        two that this leaves out (docs/planner.md)."""
        return min(s.side for s in self.strands) <= THIN or self.wires >= 2

    @property
    def over(self) -> np.ndarray:
        return np.concatenate([s.over for s in self.strands])

    @property
    def ends(self) -> np.ndarray:
        """The two of its wires' ends that are furthest apart."""
        tips = np.vstack([s.xyz[[0, -1]] for s in self.strands])
        d = np.hypot(tips[:, None, 0] - tips[None, :, 0], tips[:, None, 1] - tips[None, :, 1])
        return tips[list(np.unravel_index(np.argmax(d), d.shape))]


@dataclass
class Pole:
    """A pole or tower as a scan saw it: a column with a wire at its top."""

    x: float
    y: float
    top: float  # metres above the sea
    tall: float  # metres over the ground


def poles(got: "Strung", reach: float = 4.0) -> list[Pole]:
    """The columns that a wire runs to: one of the scan's wires passes within `reach` metres of it, no more than 3 m over its
    top and no more than a third of its height under it. A column with no wire is a dead tree or a lamp post as likely as a pole."""
    if not len(got.columns) or not got.strands:
        return []
    wire = np.vstack([s.xyz for s in got.strands])
    tree, out = cKDTree(wire[:, :2]), []
    for x, y, top, tall in got.columns:
        near = wire[tree.query_ball_point([x, y], reach), 2]
        if len(near) and ((near <= top + 3.0) & (near >= top - max(3.0, tall / 3))).any():
            out.append(Pole(float(x), float(y), float(top), float(tall)))
    return out


def lines(found: list[Strand], unsure: bool = False) -> list[Line]:
    """Wires sorted into lines, the longest first. Only those that are surely wires (Line.sure), unless `unsure`."""
    if not found:
        return []
    shapes = np.array([s.line for s in found])
    a, b = shapely.STRtree(shapes).query(shapes, predicate="dwithin", distance=JOINED)
    a, b = a[a < b], b[a < b]
    tips = np.array([s.xyz[[0, -1], :2] for s in found])
    way = tips[:, 1] - tips[:, 0]
    way /= np.maximum(np.hypot(way[:, 0], way[:, 1]), 1e-9)[:, None]
    beside = (np.abs((way[a] * way[b]).sum(axis=1)) >= math.cos(math.radians(SAME_WAY))) & (shapely.distance(shapes[a], shapes[b]) <= BESIDE)
    touch = np.min([np.hypot(*(tips[a, i] - tips[b, j]).T) for i in (0, 1) for j in (0, 1)], axis=0) <= JOINED
    link = beside | touch
    n, group = connected_components(coo_matrix((np.ones(int(link.sum()), bool), (a[link], b[link])), shape=(len(found),) * 2), directed=False)
    out = (Line([found[i] for i in np.flatnonzero(group == g)]) for g in range(n))
    return sorted((line for line in out if unsure or line.sure), key=lambda line: -line.length)


@dataclass
class Strung:
    """The wires that scans saw over some places."""

    strands: list[Strand] = field(default_factory=list)
    looked: object = None  # where they were looked for, in the planner's metres
    points: int = 0  # how many points the scans had there, at the spacing asked for
    days: dict = field(default_factory=dict)  # for each scan used: the first and last day of its points there
    columns: np.ndarray = field(default_factory=lambda: np.zeros((0, 4)))  # thin things that stand alone there (`columns`): x, y, top above the sea, how tall
    thin: float = 0.0  # square metres of `looked` where the scan has under SPARSE points to the square metre, and no wires were looked for

    @property
    def dense(self) -> float:
        """Points to the square metre."""
        return self.points / self.looked.area if self.looked is not None and self.looked.area > 0 else 0.0


def wires(x, y, z, ground, west: float, south: float, size: float) -> list[tuple[np.ndarray, np.ndarray, float]]:
    """The wires among the points of one square: for each, its points in order along it (x, y, metres above the sea), how far
    each is over the ground, and how far it is from straight seen from above. ground: which points the scan's makers took for
    ground."""
    h = heights(x, y, z, ground, west, south, size)
    if h is None:
        return []
    h, clear = h
    ok = ~ground & (clear >= CLEAR) & hanging(x, y, h, west, south, size)
    x, y, z, h = x[ok], y[ok], z[ok], h[ok]
    _, one = np.unique((np.floor(x * 2).astype(np.int64) << 42) + (np.floor(y * 2).astype(np.int64) << 21) + np.floor(z * 2).astype(np.int64), return_index=True)
    x, y, z, h = x[one], y[one], z[one], h[one]  # one point for each half-metre cube is plenty
    return [(np.column_stack([x[q], y[q], z[q]]), h[q], side) for q, side in strands(x, y, z)]


def strung(where, flat, get=kept, voxel: float = FINE, say=None) -> Strung:
    """The wires that scans saw over some places, each place from the newest scan that covers it. where: a shape in longitude and
    latitude. It's worked through a square of 480 m at a time, so keep it small: 8 million points to the square kilometre are read."""
    out = Strung(looked=shapely.transform(where, flat.to, interleaved=False))
    for name, outline in scans(where, get):
        part = where.intersection(outline)
        if not part.is_empty:
            _strung(name, shapely.transform(part, flat.to, interleaved=False), flat, out, get, voxel, say)
        where = where.difference(outline)
        if where.is_empty or where.area < 1e-9:
            break
    return out


def followed(where, flat, get=kept, voxel: float = FINE, say=None, far: float = 3000.0, most: float = 12e6) -> Strung:
    """`strung`, and then on along every wire that runs out of the places searched: the 400 m square ahead of each such end is
    searched next, and so on, until the wires end, or are `far` metres from where the search began, or `most` square metres
    have been searched. That's how to see where a line found near a route comes from and goes to."""
    got = strung(where, flat, get, voxel, say)
    first = got.looked
    while got.strands and got.looked.area < most:
        edge, ahead = got.looked.boundary, []
        for s in got.strands:
            for tip, other in ((s.xyz[0, :2], s.xyz[-1, :2]), (s.xyz[-1, :2], s.xyz[0, :2])):
                if edge.distance(Point(tip)) <= GAP:
                    c = tip + (tip - other) / max(float(np.hypot(*(tip - other))), 1e-6) * 200.0
                    if first.distance(Point(c)) <= far:
                        ahead.append(rectangle(c[0] - 200, c[1] - 200, c[0] + 200, c[1] + 200))
        more = shapely.unary_union(ahead).difference(got.looked.buffer(1.0)) if ahead else None
        if more is None or more.area < 400.0:
            break
        new = strung(shapely.transform(more, flat.back, interleaved=False), flat, get, voxel, say)
        got = Strung(got.strands + new.strands, got.looked.union(more).buffer(1.0).buffer(-1.0), got.points + new.points, {**got.days, **new.days}, np.vstack([got.columns, new.columns]), got.thin + new.thin)
    return got


def _strung(name: str, area, flat, into: Strung, get, voxel: float, say) -> None:
    w, s, e, n = area.bounds
    first, last, block = math.inf, -math.inf, 4 * TILE
    for bs in np.arange(s, n, block):  # the scan is read 2 km square at a time, and each of those worked through in squares of 480 m
        for bw in np.arange(w, e, block):
            part = rectangle(bw, bs, bw + block, bs + block).intersection(area)
            if part.is_empty:
                continue
            read = rectangle(bw - EDGE, bs - EDGE, bw + block + EDGE, bs + block + EDGE).intersection(area.buffer(EDGE))
            got = [g[1:] for g in each(name, shapely.transform(read, flat.back, interleaved=False), flat, get, voxel)]
            if not got or not sum(len(g[0]) for g in got):
                continue
            x, y, z, kind, when = (np.concatenate(v) for v in zip(*got))
            del got
            first, last = min(first, float(when.min())), max(last, float(when.max()))
            ground, count = kind == GROUND, 0
            inside = int(shapely.contains_xy(part, x, y).sum())
            into.points += inside
            if inside < SPARSE * part.area and part.area >= 50_000:  # slivers at the edge of what was asked for are searched anyway  # too few to tell a wire from roofs and treetops in a row: a search of a town at 2 to the
                into.thin += part.area  # square metre came back with 10 km of "wires" in a circle of 300 m, after minutes
                continue
            for south in np.arange(bs, min(bs + block, n), TILE):
                rows = np.flatnonzero((y >= south - EDGE) & (y < south + TILE + EDGE))
                for west in np.arange(bw, min(bw + block, e), TILE):
                    core = rectangle(west, south, west + TILE, south + TILE).intersection(part)
                    if core.is_empty:
                        continue
                    q = rows[(x[rows] >= west - EDGE) & (x[rows] < west + TILE + EDGE)]
                    hq = heights(x[q], y[q], z[q], ground[q], west - EDGE, south - EDGE, TILE + 2 * EDGE)
                    if hq is not None:
                        c = columns(x[q][~ground[q]], y[q][~ground[q]], hq[0][~ground[q]], z[q][~ground[q]], west - EDGE, south - EDGE, TILE + 2 * EDGE)
                        if len(c):
                            into.columns = np.vstack([into.columns, c[shapely.contains_xy(core, c[:, 0], c[:, 1])]])
                    for xyz, over, side in wires(x[q], y[q], z[q], ground[q], west - EDGE, south - EDGE, TILE + 2 * EDGE):
                        ok = shapely.contains_xy(core, xyz[:, 0], xyz[:, 1])  # the rest of it is in the next square's own part
                        if ok.sum() >= 2:
                            into.strands.append(Strand(xyz[ok], over[ok], name, side))
                            count += 1
            if say:
                lng, lat = flat.back(*part.centroid.coords[0])
                say(f"{name}: {len(x):,} points round {lat:.4f}, {lng:.4f}, {count} wires")
    if math.isfinite(first) and day(first):
        had = into.days.get(name)
        into.days[name] = (min(day(first), had[0]) if had else day(first), max(day(last), had[1]) if had else day(last))


def main(args=None) -> int:
    import argparse

    from .plan import Flat

    said = argparse.ArgumentParser(prog="python -m routeplan.scan", description="The wires that a government laser scan saw near a place, whether a map has them or not.")
    said.add_argument("place", help="latitude,longitude")
    said.add_argument("--within", type=float, default=500.0, help="metres to each side of the place (default 500)")
    said.add_argument("--follow", type=float, default=0.0, metavar="METRES", help="go on along every wire that runs out of that square, up to this far from it")
    said.add_argument("--out", help="a GeoJSON file to write them to")
    said = said.parse_args(args)
    lat, lng = (float(v) for v in said.place.split(","))
    up, across = said.within / 111_132.0, said.within / (111_320.0 * math.cos(math.radians(lat)))
    flat, where = Flat((lng - across, lat - up, lng + across, lat + up)), rectangle(lng - across, lat - up, lng + across, lat + up)
    got = followed(where, flat, say=print, far=said.follow) if said.follow > 0 else strung(where, flat, say=print)
    if not got.points:
        print("No laser scan covers that place, or none could be read.")
        return 1
    print(f"{got.points:,} points, {got.dense:.1f} to the square metre" + "".join(f", from the scan {n} flown {a:%B %-d, %Y} to {b:%B %-d, %Y}" for n, (a, b) in got.days.items()))
    if got.thin:
        print(f"NOT SEARCHED: {got.thin / 1e6:.2f} km2 where the scan has under {SPARSE:g} points to the square metre. That is too few to tell wires from roofs and treetops.")
    found, features = lines(got.strands), []
    for line in found:
        over, (a, b) = line.over, line.ends
        (lng_a, lat_a), (lng_b, lat_b) = flat.back(a[0], a[1]), flat.back(b[0], b[1])
        print(f"{line.wires} wire{'s side by side' if line.wires > 1 else ''}, {line.length:,.0f} m, mostly {np.percentile(over, 10):.0f} to {np.percentile(over, 90):.0f} m over the ground, up to {over.max():.0f} m: "
              f"{lat_a:.5f},{lng_a:.5f} to {lat_b:.5f},{lng_b:.5f}")
        features.append({"type": "Feature", "properties": {"wires": line.wires, "metres": round(line.length), "highest_m_over_ground": round(float(over.max()), 1), "usual_m_over_ground": round(float(np.median(over)), 1)},
                         "geometry": shapely.geometry.mapping(shapely.transform(line.shape, flat.back, interleaved=False))})
    print(f"{len(found)} lines of wires, {sum(line.length for line in found):,.0f} m" if found else "No wires seen.")
    if said.out:
        Path(said.out).write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
