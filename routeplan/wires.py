"""Power lines and other tall things: where they are, from three public sources that need no key.

- OpenStreetMap's power lines, with the towers and poles mapped on them, as Overture Maps republishes them every month in files on
  Amazon's public storage. Only the pieces of those files that cover the box are fetched.
- The federal map of transmission lines (HIFLD), for lines that OpenStreetMap lacks. It has no towers.
- The FAA's obstacle file: masts, towers, and wires that hang high over valleys, with how each is marked and lit.

Nobody publishes how high wires hang. A hanging wire is nowhere above the straight line between its two ends, so `hung` gives the
highest that it could be: the line from tower top to tower top, for towers as tall as the law lets one be without telling the FAA,
standing wherever along the line makes it worst. plan.py keeps the route over that, with room, until a laser scan (scan.py) has
shown where the wires really are.
"""

from __future__ import annotations

import io
import math
import re
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import numpy as np
import shapely
from shapely.geometry import MultiLineString, MultiPoint, Point, shape
from shapely.ops import linemerge, substring

from . import feeds
from .feeds import FAA, FT, KINDS, Box, Restriction, Wire, ask, fetch, grown, tidy

OVERTURE = "https://overturemaps-us-west-2.s3.amazonaws.com/"
HIFLD = "https://services1.arcgis.com/Hp6G80Pky0om7QvQ/arcgis/rest/services/Electric_Power_Transmission_Lines/FeatureServer/0"
OBSTACLES = f"{FAA}/Digital_Obstacle_File/FeatureServer/0"
HIGH = 100_000.0  # volts: from here up a line counts as high voltage
POLE = 25.0  # metres: the tallest that a wooden pole is taken to be
SAME = 120.0  # metres: lines on two maps that run this near each other are one line
LONE = 500.0  # metres: how far a wire span in the FAA's file is taken to reach when no map shows the line it's part of
OWN = 15.0  # metres further from a mapped line than its own width that a wire seen by a laser scan may be, and still be that line's
EXACT = 5.0  # metres to each side that a wire seen by a laser scan is taken to reach: the scan is good to well under a metre, wind moves a wire more


def hung(top: np.ndarray, most: int) -> np.ndarray:
    """The highest that a wire could be at evenly spaced places along a line, given the highest that a tower top could be at each.

    Any two places up to `most` steps apart could be the two ends of a span, and a hanging wire is nowhere above the straight line
    between its ends."""
    out, n = np.asarray(top, float).copy(), len(top)
    most = min(most, n - 1)
    for back in range(1, most):  # steps back to one end of a span,
        for on in range(1, most - back + 1):  # and on to the other
            np.maximum(out[back:n - on], (on * top[:n - back - on] + back * top[back + on:]) / (back + on), out=out[back:n - on])
    return out


def called(volts: float | None, name: str | None = "") -> str:
    """500 kV, Vincent - Mesa."""
    name = re.sub(r"\s*\b\d+(\.\d+)?\s*kV\b", "", " ".join((name or "").split()), flags=re.I).strip(" ,-")
    return ", ".join(x for x in (f"{volts / 1000:g} kV" if volts else "", name) if x)


def piece(url: str, first: int, last: int) -> bytes:
    """Bytes first to last of a file somewhere else. Asks three times."""
    wanted = urllib.request.Request(url, headers={"Range": f"bytes={first}-{last}", "User-Agent": "(airspace planner)"})
    for tries_left in (2, 1, 0):
        try:
            with urllib.request.urlopen(wanted, timeout=120) as r:
                return r.read()
        except OSError:
            if not tries_left:
                raise
            time.sleep(2)


class Far(io.RawIOBase):
    """A file somewhere else, read a piece at a time. `hold` fetches a stretch at once, and reading inside it asks for nothing more."""

    def __init__(self, url: str, size: int, part=piece):
        super().__init__()
        self.url, self.size, self.part, self.at, self.held = url, size, part, 0, (0, b"")

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.at

    def seek(self, to: int, whence: int = 0) -> int:
        self.at = to if whence == 0 else self.at + to if whence == 1 else self.size + to
        return self.at

    def hold(self, first: int, last: int) -> None:
        self.held = (first, self.part(self.url, first, last))

    def read(self, n: int = -1) -> bytes:
        a = self.at
        b = self.size if n is None or n < 0 else min(a + n, self.size)
        if b <= a:
            return b""
        if not (self.held[0] <= a and b <= self.held[0] + len(self.held[1])):
            self.hold(a, b - 1)
        first, had = self.held
        self.at = b
        return had[a - first:b - first]

    def readinto(self, into) -> int:
        got = self.read(len(into))
        into[:len(got)] = got
        return len(got)


def overture(box: Box, get=fetch, part=piece) -> list[dict]:
    """Everything that OpenStreetMap calls "power" in a box, from the newest of Overture's monthly files: class, name, tags and shape.

    The files are sorted by place and say what each of their parts covers, so only the ends of the files and the parts over the box
    are fetched: about 50 MB for a box 40 km across."""
    try:
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
    except ImportError as e:
        raise ValueError("reading OpenStreetMap's power lines needs pyarrow: pip install -r requirements.txt") from e
    newest = sorted(re.findall(r"<Prefix>(release/[^<]+/)</Prefix>", get(f"{OVERTURE}?list-type=2&prefix=release/&delimiter=/", text=True)))
    if not newest:
        raise ValueError("Overture lists no releases")
    files = re.findall(r"<Key>([^<]+\.parquet)</Key>.*?<Size>(\d+)</Size>", get(f"{OVERTURE}?list-type=2&prefix={newest[-1]}theme=base/type=infrastructure/", text=True), re.S)
    if not files:
        raise ValueError(f"Overture has no infrastructure files under {newest[-1]}")
    w, s, e, n = box

    def one(file) -> list[dict]:
        far = Far(OVERTURE + file[0], int(file[1]), part)
        f = pq.ParquetFile(far)
        about = f.metadata
        column = {about.schema.column(i).path: i for i in range(about.num_columns)}
        out = []
        for g in range(about.num_row_groups):
            group = about.row_group(g)
            xmin, xmax, ymin, ymax = (group.column(column[f"bbox.{k}"]).statistics for k in ("xmin", "xmax", "ymin", "ymax"))
            if all(v is not None and v.has_min_max for v in (xmin, xmax, ymin, ymax)) and (xmin.min > e or xmax.max < w or ymin.min > n or ymax.max < s):
                continue
            chunks = [group.column(i) for i in range(group.num_columns)]
            starts = [min(v for v in (c.dictionary_page_offset, c.data_page_offset) if v) for c in chunks]
            far.hold(min(starts), max(a + c.total_compressed_size for a, c in zip(starts, chunks)) - 1)
            t = f.read_row_group(g, columns=["bbox", "subtype", "class", "names", "source_tags", "geometry"])
            b = {k: pc.struct_field(t["bbox"], k) for k in ("xmin", "xmax", "ymin", "ymax")}
            here = pc.and_(pc.and_(pc.less_equal(b["xmin"], e), pc.greater_equal(b["xmax"], w)), pc.and_(pc.less_equal(b["ymin"], n), pc.greater_equal(b["ymax"], s)))
            for r in t.filter(pc.and_(pc.equal(t["subtype"], "power"), here)).select(["class", "names", "source_tags", "geometry"]).to_pylist():
                out.append({"class": r["class"], "name": (r["names"] or {}).get("primary"), "tags": dict(r["source_tags"] or []), "shape": shapely.from_wkb(r["geometry"])})
        return out

    with ThreadPoolExecutor(8) as at_once:
        return [r for rows in at_once.map(one, files) for r in rows]


def _spot(x: float, y: float) -> tuple[float, float]:
    return round(x, 7), round(y, 7)


def osm(box: Box, get=fetch, part=piece) -> list[Restriction]:
    """OpenStreetMap's power lines, and the poles and towers that it has with no line through them."""
    wider = grown(box, 2000)  # so that a span that starts outside the box still has both its towers
    rows = overture(wider, get, part)
    stands = {_spot(r["shape"].x, r["shape"].y): r["class"] for r in rows if r["class"] in ("power_tower", "power_pole") and r["shape"].geom_type == "Point"}
    groups: dict[tuple, list] = {}
    for r in rows:
        g, tags = r["shape"], r["tags"]
        if r["class"] not in ("power_line", "minor_line") or g.geom_type not in ("LineString", "MultiLineString") or tags.get("location") in ("underground", "underwater", "indoor"):
            continue
        volts = max((float(v) for v in re.findall(r"\d+(?:\.\d+)?", tags.get("voltage", ""))), default=None)
        kind = "power-minor" if r["class"] == "minor_line" else "power-low" if volts and volts < HIGH else "power-high"
        name = called(volts, r["name"] or tags.get("name") or tags.get("ref")) or ("voltage not mapped" if kind == "power-high" else KINDS[kind].name)
        g = shapely.clip_by_rect(g, *wider)  # some lines run on for hundreds of kilometres
        groups.setdefault((kind, volts, name, tags.get("operator") or tags.get("owner") or ""), []).extend(q for q in shapely.get_parts(g) if q.geom_type == "LineString" and q.length > 0)
    out, used = [], set()
    for (kind, volts, name, who), lines in groups.items():
        if not lines:
            continue
        for line in shapely.get_parts(linemerge(MultiLineString(lines)) if len(lines) > 1 else lines[0]):  # ways that join end to end are one line
            on = [q for q in shapely.get_coordinates(line) if _spot(*q) in stands]
            used.update(_spot(*q) for q in on)
            wire = Wire(volts, POLE, 800.0, 12.0, "osm") if kind == "power-minor" else Wire(volts, span=1600.0 if kind == "power-high" else 800.0, source="osm")
            out.append(Restriction(kind, name, line, wire=wire, note=who and f"Run by {who}", stands=[(float(q[0]), float(q[1]), stands[_spot(*q)][6:]) for q in on]))
    alone = {c: [Point(q) for q, has in stands.items() if has == c and q not in used] for c in ("power_pole", "power_tower")}
    why = "OpenStreetMap has these but not the wires between them, which could run any way from each"
    if alone["power_pole"]:
        out.append(Restriction("power-minor", "poles with no line mapped", MultiPoint(alone["power_pole"]), wire=Wire(None, POLE, 0.0, 40.0, "osm"), note=why, stands=[(q.x, q.y, "pole") for q in alone["power_pole"]]))
    if alone["power_tower"]:
        out.append(Restriction("power-high", "towers with no line mapped", MultiPoint(alone["power_tower"]), wire=Wire(None, wide=60.0, span=0.0, source="osm"), note=why, stands=[(q.x, q.y, "tower") for q in alone["power_tower"]]))
    return out


def federal(box: Box, get=fetch) -> list[Restriction]:
    """The federal map's transmission lines: 69,000 volts and up, drawn from tower to tower only where a line bends."""
    out = []
    for f in ask(HIFLD, grown(box, 2000), "ID,TYPE,OWNER,VOLTAGE,SUB_1,SUB_2", get):
        p = f["properties"]
        if not f["geometry"] or "UNDERGROUND" in (p.get("TYPE") or "").upper():
            continue
        v = p.get("VOLTAGE")
        volts = v * 1000.0 if isinstance(v, (int, float)) and v > 0 else None  # -999999: not known
        ends = [tidy(x) for x in (p.get("SUB_1"), p.get("SUB_2")) if x and not re.match(r"(NOT AVAILABLE|UNKNOWN|TAP)\s*\d*$", x.strip(), re.I)]
        kind = "power-low" if volts and volts < HIGH else "power-high"
        who = tidy(p.get("OWNER")) if p.get("OWNER") and "NOT AVAILABLE" not in p["OWNER"].upper() else ""
        for line in shapely.get_parts(shapely.clip_by_rect(shape(f["geometry"]), *grown(box, 2000))):
            if line.geom_type != "LineString" or not line.length:
                continue
            out.append(Restriction(kind, called(volts, " to ".join(ends)) or "voltage not mapped", line, wire=Wire(volts, wide=60.0, source="federal"), note=who and f"Owner on the federal map: {who}"))
    return out


ACROSS = {"1": 20, "2": 50, "3": 100, "4": 250, "5": 500, "6": 1000, "7": 3038, "8": 6076}  # feet: how far off its place each may be, by the FAA's code
UP = {"A": 3, "B": 10, "C": 20, "D": 50, "E": 125, "F": 250, "G": 500, "H": 1000}  # and how far off its height
WHAT = {"CATENARY": "Wire span", "T-L TWR": "Power line tower", "TOWER": "Mast", "UTILITY POLE": "Utility pole", "POLE": "Pole", "BLDG": "Building", "STACK": "Chimney",
        "WINDMILL": "Wind turbine", "TANK": "Tank", "SIGN": "Sign", "CRANE": "Crane", "RIG": "Rig", "BRIDGE": "Bridge", "ANTENNA": "Antenna", "ELEC SYS": "Electrical works"}
MARKED = {"P": "painted orange and white", "W": "painted white", "M": "marked", "F": "flag markers", "S": "marker balls", "N": "no markings"}
LIT = {"R": "red lights", "D": "white strobes and red lights", "H": "bright white strobes and red lights", "M": "white strobes", "S": "bright white strobes", "F": "floodlit",
       "C": "catenary lights", "W": "red lights that flash together", "L": "lit", "N": "no lights"}


def obstacles(box: Box, get=fetch) -> list[Restriction]:
    """The FAA's obstacle file. Each is taken as high as its height may be off, and as far to each side as its place may be off.
    Anything but a wire span also as far to each side as it is tall: masts have guy wires. Where the file gives no code for how far off
    it may be, the commonest for a thing nobody surveyed is taken: 500 ft across and 125 ft up."""
    out = []
    for f in ask(OBSTACLES, grown(box, 2000), "OAS_Number,Verified,Type_Code,AGL,AMSL,Lighting,Horizontal,Vertical,Marking,Action", get):
        p = f["properties"]
        code, agl, amsl = " ".join((p.get("Type_Code") or "").split()).upper(), p.get("AGL"), p.get("AMSL")
        if not f["geometry"] or (p.get("Action") or "").strip().upper() == "D" or not isinstance(amsl, (int, float)):  # D: dismantled
            continue
        agl = float(agl) if isinstance(agl, (int, float)) and agl > 0 else 0.0
        across, up = ACROSS.get((p.get("Horizontal") or "").strip(), 500), UP.get((p.get("Vertical") or "").strip().upper(), 125)
        what = WHAT.get(code, tidy(code) or "Obstacle")
        said = [MARKED.get((p.get("Marking") or "").strip().upper()), LIT.get((p.get("Lighting") or "").strip().upper())]
        note = (f"FAA obstacle {(p.get('OAS_Number') or '').strip()}: {', '.join(x for x in said if x) or 'markings and lights not recorded'}. Its height may be {up} ft off and its place {across:,} ft"
                + ("" if (p.get("Verified") or "").strip().upper() == "O" else ", and the FAA hasn't verified either"))
        at = tuple(f["geometry"]["coordinates"][:2])
        out.append(Restriction("obstacle", f"{what}, {agl * FT:.0f} m ({agl:.0f} ft) over the ground" if agl else what, Point(at), top=(amsl + up, "sea"), note=note,
                               wire=Wire(None, agl * FT, 0.0, across * FT + (0.0 if code == "CATENARY" else agl * FT), "faa")))
    return out


def joined(found: list[Restriction]) -> list[Restriction]:
    """One list from the three sources. Where OpenStreetMap has a line that the federal map has too, the federal one goes, after giving
    its name to OpenStreetMap's where that has none: the federal map names the two ends of every line. What only the federal map has
    stays. And a wire span in the FAA's file with no line near it on either map is taken to reach 500 m to every side, as nothing
    says which way it runs."""
    lines = [r for r in found if r.wire and shapely.get_dimensions(r.shape) == 1]
    if not lines:
        return found
    west, south, east, north = shapely.total_bounds([r.shape for r in lines])
    scale = np.array([111_320.0 * math.cos(math.radians((south + north) / 2)), 111_132.0])
    flat = {id(r): shapely.transform(r.shape, lambda c: c * scale) for r in lines}
    ours, theirs = ([r for r in lines if r.wire.source == s and r.kind != "power-minor"] for s in ("osm", "federal"))
    gone, more = set(), []
    if ours and theirs:
        tree, votes = shapely.STRtree([flat[id(r)] for r in ours]), [Counter() for _ in ours]
        for r in theirs:
            g = flat[id(r)]
            at = np.linspace(0, g.length, max(2, int(g.length / 100) + 1))
            hit = tree.query_nearest(shapely.line_interpolate_point(g, at), max_distance=SAME, all_matches=False)
            same = np.zeros(len(at), bool)
            same[hit[0]] = True
            for o in hit[1]:
                votes[o][called(None, r.name), r.wire.volts] += 1
            if not same.any():
                continue
            gone.add(id(r))
            edges = np.flatnonzero(np.diff(np.concatenate([[True], same, [True]]).astype(int)))  # where runs that only the federal map has start and end
            for a, b in zip(edges[::2], edges[1::2]):
                part = substring(g, at[max(a - 1, 0)], at[min(b, len(at) - 1)])
                if part.length >= 300 and part.geom_type == "LineString":
                    more.append(replace(r, shape=shapely.transform(part, lambda c: c / scale), found={}))
        for r, v in zip(ours, votes):
            (label, volts), n = max(v.items(), key=lambda x: x[1], default=(("", None), 0))
            if n >= 5 and not called(None, r.name).replace("voltage not mapped", ""):  # the same line for 500 m at least
                if r.wire.volts is None and volts:
                    r.wire, r.kind = replace(r.wire, volts=volts), "power-low" if volts < HIGH else "power-high"
                r.name = called(r.wire.volts, label) or r.name
    every = shapely.STRtree([flat[id(r)] for r in lines])
    out = []
    for r in found:
        if id(r) in gone:
            continue
        if r.kind == "obstacle" and r.name.startswith(WHAT["CATENARY"]) and r.wire.wide < LONE:
            if not len(every.query(shapely.transform(r.shape, lambda c: c * scale), predicate="dwithin", distance=250.0)):
                r = replace(r, wire=replace(r.wire, wide=LONE), note=r.note + ". No map shows the line it's part of, so it's taken to reach 500 m to every side")
        out.append(r)
    return out + more


def unmapped(got, found: list[Restriction], flat) -> tuple[list[Restriction], list]:
    """The wires that a laser scan saw (scan.strung) and no map has, a line of them at a time: wires that run side by side or end to
    end are one line. A line that runs mostly within reach of one that a map does have is that one's own wires, and is left out.
    flat: the planner's own metres (.to and .back).

    Returns the lines that are surely wires as restrictions, and the rest (scan.Line) for a person to look at: each is one row of
    points that could be a wire and could be the tips of trees."""
    from . import scan

    known = [shapely.transform(r.shape, flat.to, interleaved=False).buffer(r.wire.wide + OWN) for r in found if r.wire and r.rule == feeds.ABOVE and shapely.get_dimensions(r.shape) == 1]
    known, out, doubts = shapely.unary_union(known) if known else None, [], []
    for line in scan.lines(got.strands, unsure=True):
        shape = line.shape
        if shape.length < scan.LEAST or known is not None and shape.intersection(known).length >= 0.5 * shape.length:
            continue
        if not line.sure:
            doubts.append(line)
            continue
        over, n, days = line.over, line.wires, got.days.get(line.strands[0].scan)
        flown = f", flown {days[0]:%B %Y}" + (f" to {days[1]:%B %Y}" if (days[1].year, days[1].month) != (days[0].year, days[0].month) else "") if days else ""
        name = (f"{n} side by side" if n > 1 else "one wire") + f", {line.length / 1000:.1f} km seen" if line.length >= 950 else (f"{n} side by side" if n > 1 else "one wire") + f", {line.length:.0f} m seen"
        note = (f"Seen in the USGS laser scan {line.strands[0].scan}{flown}: mostly {np.percentile(over, 10):.0f} to {np.percentile(over, 90):.0f} m over the ground, "
                f"up to {over.max():.0f} m ({over.max() / FT:.0f} ft). No map has them")
        out.append(Restriction("power-seen", name, shapely.transform(shape, flat.back, interleaved=False), note=note, wire=Wire(None, float(over.max()) + 1.0, 0.0, EXACT, "scan")))
    return out, doubts


FEEDS = {**feeds.FEEDS, "power lines on OpenStreetMap": osm, "power lines on the federal map": federal, "towers and high wires in the FAA's obstacle file": obstacles}
