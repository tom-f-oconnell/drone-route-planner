"""Finds a way that keeps out of restrictions, stays between a lowest and a highest height above the ground, and climbs no steeper than
the aircraft can. Everything is priced in metres of level flight, and the cheapest way wins.

Breaking a rule has a high price rather than being impossible. So there's an answer wherever the ground allows one at all, and it says
which rules it breaks. Only `clear`, the room over the ground to both sides, is never given up.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
import shapely
from scipy.ndimage import maximum_filter
from scipy.spatial import cKDTree
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra
from shapely.geometry import LineString, Point
from shapely.geometry.base import BaseGeometry

from . import scan
from .feeds import ABOVE, AVOID, FT, KINDS, NOTE, SKIRT, Box, Restriction, grown
from .wires import hung, unmapped

CLOSED, WORSE = 300.0, 4.0  # times the price of flying: inside AVOID, inside SKIRT
BY_WIRES, ALONGSIDE = 3.0, 100.0  # and within this many metres more than its reach of a high-voltage line, however high over it: such a line
# is crossed and left, not flown along. Coming down there on the parachute could end on its wires
EASED = 1.02  # times dearer that easing a way's heights for the wind may make it before a gentler way is looked for too
EARLY = 1000.0  # metres of flying that a turn costs if it's begun within `straight` metres of either end
TOO_HIGH, TOO_LOW = 10.0, 10.0  # and over `highest`, under `lowest`. With real trees and wires counted, steep country has gorges that
# can't be crossed inside the band at all, and at 40 and 15 the search went 7 km further round to be out of it for 90 m less (docs/planner.md)
UNDER, OVER = 24.0, 48.0  # metres that may be flown under `lowest` and over `highest`, at those prices
SIDE = 2 * math.tan(math.pi / 8)  # of an octagon round a circle of radius 1: 0.83
DIRS = ((0, 1), (1, 1), (1, 0), (1, -1), (0, -1), (-1, -1), (-1, 0), (-1, 1))  # cells north and east, each 45 degrees left of the last
CELL, CELLS = 75.0, 250_000  # metres, and at most this many: bigger cells miss gaps in steep ground, and take needless detours
STEP = 10.0  # metres between the places along a way where its height is looked at
NEAR_KM = 5.0  # airports and helipads further from the route than this aren't listed
SEEN = 300.0  # metres: high-voltage lines, wires on no map and the FAA's obstacles further from the route than this aren't listed either
ENDS = 600.0  # metres round each end of a route that a laser scan is searched for wires on no map: it comes down through the height of poles there
ALONG = 20.0  # metres between the places along a power line where the height of its wires is worked out
SLACK = 5.0  # metres that a wire may hang higher on a cold day than on the day a laser scan saw it, or that a thin top wire may be over what the scan caught
ASIDE = 50.0  # metres further to each side of a way than `beside` that a laser scan is looked at, so that the way can be moved a little
TALL = 35.0  # metres: things that a scan saw standing this high under a way, which no map explains, are worth a line on the list: few trees are
COARSE = 16.0  # metres between the points of the coarse look at a scan that the search goes by, away from power lines
ROUGH = 3.0  # metres added to what the coarse look saw. The way found is then put right by a fine look
LEGAL = 400 * FT
G = 9.81
WIND = 5.0  # metres a second at 10 m above the ground: the wind that the carrier's routes are planned for unless another is asked for (__main__).
# About what its battery allows on the way home (docs/simulation.md). `Limits` by itself is for still air
ALOFT = math.log(120 / 0.3 + 1) / math.log(10 / 0.3 + 1)  # 1.7: how much stronger the wind is 120 m up than at the 10 m that forecasts are for, over
# rough ground (the same law as the carrier's simulated flights, flight/wind.py). Over a ridge it can be stronger still


@dataclass(frozen=True)
class Limits:
    """What an aircraft can do and what room it is given. The defaults are those of aircraft/vtol-fixed-wing.toml: a 24.5 kg fixed-wing
    that takes off and lands on rotors, as its simulation flew (the notes beside each say what was measured there)."""

    lowest: float = 75.0  # metres above the ground straight below: what its parachute needs in cruise (docs/simulation.md)
    highest: float = 120.0  # the law stops at 400 ft, 122 m
    clear: float = 30.0  # metres above the highest ground within `beside` metres to any side: trees, and being off the line
    beside: float = 50.0
    steepest: float = 0.13  # metres up or down per metre along: what it holds in still air, and the steepest that a way is anywhere. Wind
    # behind it makes it faster over the ground, and it climbs and sinks no faster for that, so the slope it can hold gets gentler: `gentle`
    turn: float = 100.0  # metres: no corner is tighter than a circle of this radius. It has to be wide enough for the wind planned for,
    # which `flyable` works out. 0 for an aircraft that can turn on the spot
    wind: float = 0.0  # metres a second at 10 m above the ground: the wind, from any side, that a way is planned for
    lag: float = 10.0  # metres that it may fall under its line on a climb with that wind right behind it. A way may be steeper than it then
    # climbs (`slopes`) for as long as that takes and no longer. 0: nowhere steeper, which in steep country can mean a much longer way
    # round (docs/planner.md). Its room over the ground, trees and wires has to cover this, its autopilot's `delay`, and how well it
    # holds a line in still air
    hang: float = 30.0  # metres that it may still be over its line coming down, with that wind right behind it. That costs no room over
    # anything. It can take it over `highest` for a while where the line is near it
    rather: str = "low"  # where a way can't be both over `lowest` and under the law's 400 ft, which is where the ground rises or falls faster than it can follow, at
    # a ridge or a step: "low" keeps the law and passes the high ground under `lowest`, "high" keeps `lowest` and is over 400 ft beside it
    arrive: tuple[float, float] = (75.0, 90.0)  # metres above each end that a way starts and stops between. The carrier goes from wings to rotors
    # there, which needs its parachute's room, and every metre more is a metre to come down on the rotors. Never under `lowest` or over `highest`
    airspeed: float = 23.0  # metres a second through the air in cruise, at the heights flown: the carrier's 21 on its airspeed tube is 23 at 1,800 m
    bank: float = 30.0  # degrees of bank that a turn may need. Its autopilot allows 35: the rest is for getting back to its line, and for the
    # 3 m/s faster than cruise that it gets coming down
    rate: float = 4.0  # metres a second that a way may count on it climbing: half a metre a second under the most that its autopilot may ask
    # for (ArduPlane's TECS_CLMB_MAX, 4.5 on the carrier's route flights). Asked for all of that, it settles about that much short of it
    sink: float | None = 3.0  # metres a second that it comes down with its motors idle: 13% at the carrier's 23 m/s. None: as fast as it climbs
    delay: float = 3.0  # seconds that its autopilot's height trails the line it is given (ArduPlane's TECS_HDEM_TCONST). On a slope that is
    # so many seconds of the slope's climb under the line going up, and as much over it coming down. No way is planned differently for
    # it: `followed` says where that leaves the aircraft, and its room over the ground, trees and wires has to cover it
    straight: float = 400.0  # metres from each end within which a way doesn't turn if it can help it. The carrier gets onto its wings along the
    # first of them, and needs the last to stop: 181 m from cruise in still air, 300 m with 5 m/s behind it (flight/route.py)
    climb: float = 8.0  # metres of level flight that a metre of climb costs: 24.5 kg at 60% efficiency, against 50 J a metre
    margin: float = 200.0  # metres to stay outside of every AVOID
    wires: float = 30.0  # metres above the highest that a power line's wires, or the top of a tall thing, could be
    span: float = 300.0  # metres: where no laser scan has looked, no wire that isn't on a map is taken to span further than this between its supports,
    pole: float = 37.0  # nor to hang from supports taller than this: 120 ft, about the tallest that local lines' poles are. A wire is under the straight line between the tops of its supports, so over any
    # place it is under the highest such line over it, from any two places on the ground within `span` of each other: `pole` on flat ground, and
    # `pole` above the line from rim to rim over a canyon. A way stays `wires` over that wherever no scan has looked. span 0: no such rule
    structures: bool = False  # count the law's room over structures (14 CFR 107.51(b)): within 400 ft of one, up to 400 ft over its top. Only for poles,
    # towers and masts that a map has and a laser scan saw standing there (`Planner.supports`). A way isn't sought differently for it: its
    # heights may use that room, and what is over 400 ft above the ground is counted against the higher limit there
    high: float = 45.0  # and above a high-voltage line's. The carrier ran up to 20 m under its line while climbing (docs/simulation.md)

    def flyable(self, wind: float) -> tuple[float, float]:
        """The steepest slope, up and down, and the tightest turn (its radius in metres) that this aircraft can hold over the ground
        with `wind` metres a second, as forecast for 10 m above the ground, right behind it. A route planned with these can be flown
        in that much wind from any side, and both ways."""
        fast = self.airspeed + ALOFT * max(0.0, wind)
        return self.slower / fast, fast**2 / (G * math.tan(math.radians(self.bank))) if self.bank < 90 else 0.0

    @property
    def slower(self) -> float:
        """Metres a second that it both climbs and comes down."""
        return self.rate if self.sink is None else min(self.rate, self.sink)

    def slopes(self, wind: float | None = None) -> tuple[float, float]:
        """The steepest that it climbs and that it comes down over the ground with a wind right behind it: the one planned for, if
        none is given. `steepest` is the gentler of the two in still air, and both are less by as much as the wind makes it faster."""
        down = self.rate if self.sink is None else self.sink
        k = self.steepest / self.slower * self.airspeed / (self.airspeed + ALOFT * (max(0.0, self.wind) if wind is None else wind))
        return k * self.rate, k * down

    @property
    def eases(self) -> tuple[tuple[float, float], ...]:
        """What `eased` needs to know: each slope that it holds in the wind planned for, and how far it may be from its line where a way is steeper."""
        return tuple(zip(self.slopes(), (self.lag, self.hang)))

    @property
    def gentle(self) -> float:
        """The steepest that it holds both up and down with the wind planned for right behind it."""
        return min(self.slopes())

    def calm(self, steepest: float | None = None, turn: float | None = None) -> float:
        """The other way round: the strongest wind at 10 m, right behind it, with which a slope and a turn can still be held.
        Its own limits', if none are given. Under 0: not even in still air. Infinite: neither holds it back."""
        steepest, turn = self.steepest if steepest is None else steepest, self.turn if turn is None else turn
        fast = min(self.slower / steepest if steepest > 0 else math.inf, math.sqrt(turn * G * math.tan(math.radians(self.bank))) if turn > 0 else math.inf)
        return (fast - self.airspeed) / ALOFT

    @property
    def meant(self) -> float:
        """The wind that these limits are for: the one planned for, or else what their slope and turn come to."""
        return self.wind if self.wind > 0 else self.calm()

    @property
    def ends(self) -> tuple[float, float]:
        """`arrive`, kept inside the heights that may be flown at all."""
        low = min(max(self.lowest, self.arrive[0]), max(self.lowest, self.highest))
        return low, min(max(low, self.arrive[1]), max(low, self.highest))


class Flat:
    """Metres east and north of the middle of a box. Good to 0.5% or so over 100 km."""

    def __init__(self, box: Box):
        self.lat, self.lng = (box[1] + box[3]) / 2, (box[0] + box[2]) / 2
        self.ky, self.kx = 111_132.0, 111_320.0 * math.cos(math.radians(self.lat))

    def to(self, lng, lat, *_):
        return (np.asarray(lng) - self.lng) * self.kx, (np.asarray(lat) - self.lat) * self.ky

    def back(self, x, y):
        return np.asarray(x) / self.kx + self.lng, np.asarray(y) / self.ky + self.lat


@dataclass
class Way:
    xyz: np.ndarray  # corners: metres east, north, above sea level
    s: np.ndarray = field(default=None)  # samples every 10 m and at each corner: distance along,
    at: np.ndarray = field(default=None)  # place and height,
    ground: np.ndarray = field(default=None)  # and the ground under them
    tight: float | None = None  # the radius of its tightest turn, in metres, where the planner drew its turns itself

    @property
    def line(self) -> LineString:
        return LineString(self.xyz[:, :2])


def around(places: list[tuple[float, float]], room_km: float | None = None) -> Box:
    """A box round (lat, lng) places with room to go round things."""
    lats, lngs = zip(*places)
    b = (min(lngs), min(lats), max(lngs), max(lats))
    across = math.hypot((b[2] - b[0]) * 92_000, (b[3] - b[1]) * 111_000)
    return grown(b, max(6000.0, 0.3 * across) if room_km is None else room_km * 1000)


def reaches(r: Restriction, ground: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
    """Whether a restriction covers any of the heights from lo to hi (metres above the sea) over this ground."""

    def sea(h):
        return h[0] * FT + (ground if h[1] == "ground" else 0.0)

    return (sea(r.floor) < hi) & (sea(r.top) > lo)


def lifted(floor: np.ndarray, ds: np.ndarray, k: float) -> np.ndarray:
    """The lowest heights that are over a floor everywhere and never steeper than k."""
    out = floor.astype(float).copy()
    for i in range(1, len(out)):
        out[i] = max(out[i], out[i - 1] - k * ds[i - 1])
    for i in range(len(out) - 2, -1, -1):
        out[i] = max(out[i], out[i + 1] - k * ds[i])
    return out


def eased(floor: np.ndarray, ds: np.ndarray, k: float, eases: tuple[tuple[float, float], ...] = ()) -> np.ndarray:
    """The lowest heights that are over a floor everywhere, never steeper than k, and that an aircraft can keep up with. For each
    (slope, lag) in `eases`: no two places differ by more than that slope times their distance, plus that lag. An aircraft that
    climbs no steeper than the slope is then never more than the lag under these heights on a climb, whichever way it flies them,
    and one that comes down no steeper is never more than the lag over them.

    Every line put together from such heights by taking the higher or the lower of two has that property too, which is what
    `Planner._fitted` does. So does a straight line between any two of its places."""
    k = min([k] + [slope for slope, lag in eases if lag <= 0])
    out = lifted(floor, ds, k)
    for slope, lag in eases:
        if lag > 0 and slope < k:
            out = np.maximum(out, lifted(floor, ds, slope) - lag)
    return out


def flown(z: np.ndarray, ds: np.ndarray, up, down, late=0.0) -> np.ndarray:
    """The heights of an aircraft that starts on a line and follows it as closely as it can, climbing no steeper than `up` and coming down no steeper than `down`:
    one slope each, or one for each piece of the line. With `late`, the metres that it flies while its autopilot's delay passes (one
    length, or one for each piece), its heights trail those by that far, as a first order lag: ArduPlane limits how fast the
    height it asks for may change and then smooths it so (AP_TECS, TECS_HDEM_TCONST), and flown in simulation the carrier was on
    that height to 2 m."""
    out = np.empty(len(z))
    out[0] = a = b = float(z[0])
    rises, falls = ((np.broadcast_to(k, ds.shape) * ds).tolist() for k in (up, down))
    weights = (ds / (ds + np.broadcast_to(np.maximum(late, 0.0), ds.shape))).tolist()
    for i, (target, rise, fall, weight) in enumerate(zip(z[1:].tolist(), rises, falls, weights), 1):
        a = min(max(target, a - fall), a + rise)
        out[i] = b = a if weight >= 1.0 else b + (a - b) * weight
    return out


class Planner:
    def __init__(self, box: Box, ground, restrictions: list[Restriction], limits: Limits = Limits(), allow: frozenset[str] = frozenset(), cells: int = CELLS, cell: float = CELL):
        self.box, self.ground_at, self.limits, self.allow = box, ground, limits, allow
        self.flat = Flat(box)
        (w, e), (s, n) = self.flat.to(np.array([box[0], box[2]]), np.array([box[1], box[3]]))
        self.cell, self.held = max(cell, math.sqrt((e - w) * (n - s) / cells)), 1
        self.steep = min([limits.steepest] + [slope for slope, lag in limits.eases if lag <= 0])  # the steepest that a way is anywhere
        if limits.turn > 0:  # a heading is held for as many cells as make the side of an octagon that a circle of radius `turn` fits in.
            # Rather a cell more than cells much bigger: at 145 m, for turns of 175 m, the search missed the gaps in steep ground
            self.held = max(1, math.ceil(SIDE * limits.turn / (1.15 * self.cell)))
            self.cell = max(self.cell, SIDE * limits.turn / self.held)
        self.x, self.y = np.arange(w, e, self.cell), np.arange(s, n, self.cell)
        self.X, self.Y = np.meshgrid(self.x, self.y)
        self.ground = self.height(self.X, self.Y)
        # the highest ground near each cell, sampled finer than the cells so that ridges between them count
        k = max(1, math.ceil(self.cell / 30)) | 1
        fine = self.height(*np.meshgrid((np.arange(len(self.x) * k) - k // 2) * self.cell / k + w, (np.arange(len(self.y) * k) - k // 2) * self.cell / k + s))
        reach = max(k // 2, math.ceil(limits.beside / (self.cell / k)))
        self.peak = np.maximum(maximum_filter(fine, size=2 * reach + 1)[k // 2::k, k // 2::k], self.ground)
        self.inset = min(3.0, (limits.highest - limits.lowest) / 8)
        self.restrictions = restrictions
        self.shapes = [shapely.transform(r.shape, self.flat.to, interleaved=False) for r in restrictions]
        self.price = np.ones(self.ground.shape)
        lo, hi = self.ground + min(limits.lowest, limits.clear), self.ground + limits.highest
        for r, g in zip(restrictions, self.shapes):
            if r.rule in (NOTE, ABOVE) or r.quiet or self.allowed(r):
                continue
            # a rounded corner comes up to 0.4 of its radius nearer than a sharp one, and corners here are seldom that sharp
            g = g.buffer(max(limits.margin + limits.turn / 4, self.cell) if r.rule == AVOID else self.cell)
            shapely.prepare(g)
            inside = shapely.contains_xy(g, self.X, self.Y) & reaches(r, self.ground, lo, hi)
            self.price[inside] = np.maximum(self.price[inside], CLOSED if r.rule == AVOID else WORSE)
        for r, g in zip(restrictions, self.shapes):
            if r.kind == "power-high" and shapely.get_dimensions(g) == 1 and not r.quiet and not self.allowed(r):
                g = g.buffer(max(r.wire.wide + limits.beside + ALONGSIDE, self.cell))
                shapely.prepare(g)
                inside = shapely.contains_xy(g, self.X, self.Y)
                self.price[inside] = np.maximum(self.price[inside], BY_WIRES)
        self.seen = self.rough = None
        self.strings = self._strings()
        self.strung, self.sought = [], None  # the wires that a laser scan saw (scan.Strand), and where and how closely it was searched for them (scan.Strung)
        self.lines, self.doubts = [], []  # those wires as lines (scan.Line), mapped or not, and the rows of points that could be a wire or treetops, on no map
        self._wires()

    def learn(self, got) -> None:
        """Takes on the wires that a laser scan saw somewhere (scan.Strung): those that no map has become restrictions, and the
        points of all of them count as seen, whatever the coarser look at the scan caught of them. Call it again when more places
        have been searched: wires found in two goes that are one line are then listed as one. Put a way right with `refit` after."""
        self.strung += got.strands
        self.sought = got if self.sought is None else scan.Strung(self.strung, self.sought.looked.union(got.looked), self.sought.points + got.points, {**self.sought.days, **got.days}, np.vstack([self.sought.columns, got.columns]), self.sought.thin + got.thin)
        self.lines = scan.lines(self.strung)
        mapped = [(r, g) for r, g in zip(self.restrictions, self.shapes) if r.kind != "power-seen"]
        more, self.doubts = unmapped(self.sought, [r for r, _ in mapped], self.flat)
        self.restrictions = [r for r, _ in mapped] + more
        self.shapes = [g for _, g in mapped] + [shapely.transform(r.shape, self.flat.to, interleaved=False) for r in more]
        self._wires()
        self._lifts = None
        if self.seen is not None:
            self._strung(self.seen)
            self.measure(self.seen, self.rough)

    def _strung(self, seen) -> None:
        for s in self.strung:
            seen.add(s.xyz[:, 0], s.xyz[:, 1], s.xyz[:, 2])

    def ends(self, start, end, reach: float = ENDS) -> BaseGeometry:
        """Where to search a laser scan for wires before a way is sought, in longitude and latitude: round the two ends."""
        edge = shapely.box(self.x[0], self.y[0], self.x[-1], self.y[-1])
        spots = shapely.MultiPoint([tuple(float(v) for v in self.flat.to(lng, lat)) for lat, lng in (start, end)]).buffer(reach)
        return shapely.transform(spots.intersection(edge), self.flat.back, interleaved=False)

    def flanks(self, w: Way) -> BaseGeometry:
        """And where to search for them along a way that was found: as far to each side as counts, less what was searched before."""
        L, edge = self.limits, shapely.box(self.x[0], self.y[0], self.x[-1], self.y[-1])
        strip = w.line.buffer(L.beside + ASIDE).intersection(edge)
        if self.sought is not None:
            strip = strip.difference(self.sought.looked)
        return shapely.transform(strip, self.flat.back, interleaved=False)

    def _wires(self) -> None:
        """Every power line and tall thing as places: where, the highest it could reach there, how far to each side that counts, and
        whose it is. From those, the lowest that may be flown over each cell: `hard`, which is never given up."""
        L, got = self.limits, []
        edge = shapely.box(self.x[0], self.y[0], self.x[-1], self.y[-1])
        for i, (r, g) in enumerate(zip(self.restrictions, self.shapes)):
            if r.rule != ABOVE or r.wire is None or r.quiet:
                continue
            w = r.wire
            g = g.intersection(edge.buffer(w.span + w.wide + L.beside))
            if g.is_empty:
                continue
            if shapely.get_dimensions(g) == 0:
                x, y = shapely.get_coordinates(g).T
                top = np.full(len(x), r.top[0] * FT) if r.top[1] == "sea" and math.isfinite(r.top[0]) else self.height(x, y) + w.tall
            else:
                parts = [self._hung(part, w) for part in shapely.get_parts(g) if part.geom_type == "LineString"]
                if not parts:
                    continue
                x, y, top = (np.concatenate(v) for v in zip(*parts))
            got.append((x, y, top, np.full(len(x), w.wide + L.beside), np.full(len(x), i), np.full(len(x), L.high if r.kind == "power-high" else L.wires),
                        np.full(len(x), not self.allowed(r)), np.full(len(x), shapely.get_dimensions(g) == 1)))
        self.wx, self.wy, self.wtop, self.wreach, self.whose, self.wneed, self.wcounts, self.wline = (np.concatenate(v) for v in zip(*got)) if got else (np.zeros(0),) * 8
        self.whose, self.wcounts, self.wline = self.whose.astype(int), self.wcounts.astype(bool), self.wline.astype(bool)
        self.wassumed, self.wsaw = self.wtop.copy(), np.zeros(len(self.wx), bool)
        self.wtree = cKDTree(np.column_stack([self.wx, self.wy])) if len(self.wx) else None
        self.open = self.peak + L.clear
        self._floors()

    def _strings(self) -> np.ndarray | None:
        """For each cell, metres above the sea under which every wire hangs that spans no more than `span` between supports no
        taller than `pole` (Limits.span). None where that isn't asked for."""
        L = self.limits
        if L.span <= 0:
            return None
        step = min(self.cell, max(30.0, L.span / 8))
        d = np.arange(step, L.span + 1e-6, step)
        best = self.peak.astype(np.float32).copy()
        for turn in np.arange(12) * math.pi / 12:
            east, north = math.sin(turn), math.cos(turn)
            one = [self.height(self.X + a * east, self.Y + a * north).astype(np.float32) for a in d]
            other = [self.height(self.X - a * east, self.Y - a * north).astype(np.float32) for a in d]
            for i, a in enumerate(d):
                for j, b in enumerate(d):
                    if a + b <= L.span + 1e-6:
                        np.maximum(best, (one[i] * b + other[j] * a) / (a + b), out=best)
        return best + np.float32(L.pole)

    def unseen(self, x, y) -> np.ndarray:
        """Whether no laser scan has looked at each place, so that wires on no map are only bounded by `strings`."""
        if self.strings is None:
            return np.zeros(len(x), bool)
        if self.seen is None:
            return np.ones(len(x), bool)
        return ~np.isfinite(self.surface.near(x, y, 2 * COARSE)[0])  # the coarse look leaves most squares of a scanned place empty: nothing looked at this near

    def supports(self) -> list[dict]:
        """Every pole, tower and mast that is known of: x, y, kind ("pole", "tower" or "mast"), source ("map" or "scan"), status, tall
        (metres over the ground, where a scan measured it) and top (metres above the sea, likewise).

        status: "published", a map has it and no scan saw it standing, or none looked. "confirmed", a map has it and a scan saw it:
        for a pole a thin column within 8 m of where the map puts it, for a tower or mast something 10 m or taller within 15 m.
        "detected", on no map: a column with one of the scan's wires at its top (scan.poles). "suspected", on no map: a column 8 m
        or taller with no wire seen at its top, within 15 m of a line that a map has or that the scan saw.

        Measured against poles that OpenStreetMap has (study/pole_test.py), "detected" finds about one wooden pole in four and few
        towers, and follows the wire finder into its mistakes. So only "confirmed" counts for anything but drawing."""
        out, cols = [], self.sought.columns if self.sought is not None else np.zeros((0, 4))
        tree = cKDTree(cols[:, :2]) if len(cols) else None
        tall = self.seen.stands() if self.seen is not None else None
        used = np.zeros(len(cols), bool)
        for r in self.restrictions:
            spots = [(lng, lat, kind) for lng, lat, kind in r.stands] + ([(r.shape.x, r.shape.y, "mast")] if r.kind == "obstacle" and r.shape.geom_type == "Point" and "span" not in r.name.lower() else [])
            for lng, lat, kind in spots:
                x, y = (float(v) for v in self.flat.to(lng, lat))
                one = {"x": x, "y": y, "kind": kind, "source": "map", "status": "published", "tall": None, "top": None, "of": r.kind, "alone": shapely.get_dimensions(r.shape) == 0}
                if kind == "pole" and tree is not None:
                    d, k = tree.query([x, y])
                    if d <= 8.0:
                        one.update(status="confirmed", tall=float(cols[k, 3]), top=float(cols[k, 2]), x=float(cols[k, 0]), y=float(cols[k, 1]))
                        used[k] = True
                elif kind != "pole" and tall is not None:
                    i, j, ok = self.seen._square(np.array([x]), np.array([y]))
                    if ok[0]:
                        n = math.ceil(15.0 / self.seen.res)
                        a, b = np.s_[max(0, i[0] - n):i[0] + n + 1], np.s_[max(0, j[0] - n):j[0] + n + 1]
                        if tall[a, b].max() >= 10.0:
                            q = np.unravel_index(np.argmax(tall[a, b]), tall[a, b].shape)
                            one.update(status="confirmed", tall=float(tall[a, b][q]), top=float(self.seen.top[a, b][q]))
                out.append(one)
        if len(cols):
            for q in scan.poles(self.sought):
                d, k = tree.query([q.x, q.y])
                if not used[k]:
                    used[k] = True
                    out.append({"x": q.x, "y": q.y, "kind": "pole", "source": "scan", "status": "detected", "tall": q.tall, "top": q.top, "of": None})
            lines = [g for r, g in zip(self.restrictions, self.shapes) if r.wire is not None and shapely.get_dimensions(g) == 1] + [line.shape for line in self.doubts]
            rest = np.flatnonzero(~used & (cols[:, 3] >= 8.0))
            if lines and len(rest):
                near = shapely.distance(shapely.unary_union(lines), shapely.points(cols[rest, :2])) <= 15.0
                out += [{"x": float(c[0]), "y": float(c[1]), "kind": "pole", "source": "scan", "status": "suspected", "tall": float(c[3]), "top": float(c[2]), "of": None} for c in cols[rest[near]]]
        return out

    def lift(self, x, y) -> np.ndarray:
        """How many metres over `highest` the law allows at each place for the structures near it (Limits.structures): 0 away from them."""
        out = np.zeros(len(x))
        if not self.limits.structures:
            return out
        if self.__dict__.get("_lifts") is None:
            self._lifts = [(s["x"], s["y"], s["top"]) for s in self.supports() if s["status"] == "confirmed"]
        if self._lifts:
            sx, sy, top = np.array(self._lifts).T
            tree = cKDTree(np.column_stack([sx, sy]))
            ground = self.height(np.asarray(x), np.asarray(y))
            for i, near in enumerate(tree.query_ball_point(np.column_stack([x, y]), LEGAL)):
                if near:
                    out[i] = max(0.0, float(top[near].max()) + LEGAL - (ground[i] + self.limits.highest))
        return out

    def _floors(self) -> None:
        # by more than `beside`, as a cell stands for all the places in it
        self.wired = self.floor(self.X.ravel(), self.Y.ravel(), 0.71 * self.cell).reshape(self.ground.shape)
        self.hard = np.maximum(self.open, self.wired)

    def measure(self, seen, rough=None) -> None:
        """Takes what laser scans saw (scan.Seen) in place of what's assumed, wherever they looked. Of each power line, the highest
        thing within its own width, and a little more as wires move: that's its wires, or its towers. And everything else that stands
        there, trees too, is something to stay `clear` over, like the ground. Call it again when more has been looked at.

        rough: a coarse look at the whole area, which stands in wherever the fine one hasn't looked. It has the trees and most
        wires, so a search that uses it seldom finds a way that the fine look then spoils."""
        self.seen, self.wtop, self.wsaw, self._lifts = seen, self.wassumed.copy(), np.zeros(len(self.wx), bool), None
        top = seen.top + np.float32(seen.loose)
        if rough is not None:
            top = np.where(np.isfinite(top), top, rough.top + np.float32(ROUGH))
        self.surface = type(seen)(seen.x0, seen.y0, top, seen.res, 0.0)
        wide = self.wreach - self.limits.beside
        for one in np.unique(wide[self.wline]):
            at = np.flatnonzero(self.wline & (wide == one))
            top, looked = seen.near(self.wx[at], self.wy[at], float(one))
            ok = looked & np.isfinite(top)
            self.wtop[at[ok]], self.wsaw[at[ok]] = top[ok] + seen.loose + SLACK, True
        self._floors()

    def strips(self, kinds: tuple[str, ...] = ("power-high", "power-low", "power-seen")) -> BaseGeometry:
        """Where to look at a laser scan before a way is sought, in longitude and latitude: along the lines whose wires could be
        high, as far to each side as they count."""
        L, edge = self.limits, shapely.box(self.x[0], self.y[0], self.x[-1], self.y[-1])
        parts = [g.buffer(r.wire.wide + L.beside + 15) for r, g in zip(self.restrictions, self.shapes)
                 if r.rule == ABOVE and r.wire is not None and not r.quiet and r.kind in kinds and shapely.get_dimensions(g) == 1]
        return shapely.transform(shapely.unary_union(parts).intersection(edge), self.flat.back, interleaved=False)

    def along(self, w: Way, more: float = 0.0) -> BaseGeometry:
        """Where to look at a laser scan for a way that was found: a strip along it, and further round its two ends."""
        L, edge = self.limits, shapely.box(self.x[0], self.y[0], self.x[-1], self.y[-1])
        ends = shapely.MultiPoint([w.at[0, :2], w.at[-1, :2]]).buffer(max(more, L.beside + ASIDE))
        return shapely.transform(w.line.buffer(L.beside + ASIDE).union(ends).intersection(edge), self.flat.back, interleaved=False)

    def _hung(self, line, w) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Places every 20 m or so along a power line, and the highest that its wires could be at each: any two places up to a long
        span apart could be where towers stand, and wires are nowhere over the straight line between the tops of their towers.

        The towers that a map shows on a line aren't used for this. Near Pasadena a laser scan shows wires passing 50 m and more
        over places where OpenStreetMap has a tower on the line: lines share their corridors, and a tower there may be another's."""
        c = shapely.get_coordinates(line)
        d = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(c, axis=0).T))])
        every = np.linspace(0, d[-1], max(1, math.ceil(d[-1] / ALONG)) + 1)
        x, y = np.interp(every, d, c[:, 0]), np.interp(every, d, c[:, 1])
        step = every[1] - every[0] if len(every) > 1 else 0
        return x, y, hung(self.height(x, y) + w.tall, int(w.span / step) if step > 0 else 0)

    def near(self, x, y, slack: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
        """Which places of wires and tall things each of some places is within reach of: (which place, which of the wires' places)."""
        if self.wtree is None or not len(x):
            return np.zeros(0, int), np.zeros(0, int)
        pairs = cKDTree(np.column_stack([x, y])).sparse_distance_matrix(self.wtree, float(self.wreach.max()) + slack, output_type="ndarray")
        ok = pairs["v"] <= self.wreach[pairs["j"]] + slack
        return pairs["i"][ok], pairs["j"][ok]

    def floor(self, x, y, slack: float = 0.0) -> np.ndarray:
        """The lowest that may be flown at each place for the wires and tall things within reach of it. Minus infinity where none is."""
        out = np.full(len(x), -np.inf)
        i, j = self.near(x, y, slack)
        ok = self.wcounts[j]
        np.maximum.at(out, i[ok], (self.wtop + self.wneed)[j[ok]])
        if self.seen is not None:  # and for whatever else a laser scan saw near it: as for the ground, within `beside` and no more
            top, _ = self.surface.near(x, y, self.limits.beside, square=slack > 0)
            out = np.maximum(out, top + self.limits.clear)
        if self.strings is not None:  # and where no scan has looked: over every wire that could hang there
            blind = self.unseen(x, y)
            if blind.any():
                out[blind] = np.maximum(out[blind], self.strings[self._cell(np.asarray(x)[blind], np.asarray(y)[blind])] + self.limits.wires)
        return out

    def rooms(self, w: Way) -> dict[int, tuple[float, int, float]]:
        """For each power line or tall thing that a way comes within reach of: the least room between the way and the highest it
        could be, at which sample of the way that is, and how high the thing could be there."""
        i, j = self.near(w.at[:, 0], w.at[:, 1])
        room, out = w.at[i, 2] - self.wtop[j], {}
        for k in np.unique(self.whose[j]):
            m = np.flatnonzero(self.whose[j] == k)
            a = m[np.argmin(room[m])]
            out[int(k)] = (float(room[a]), int(i[a]), float(self.wtop[j[a]]), bool(self.wsaw[j[a]]))
        return out

    def refit(self, w: Way) -> Way:
        """The same line over the ground, with its heights put right for what has been learnt since it was found."""
        new = self.sampled(self._fitted(w.xyz))
        new.tight = w.tight
        return new

    def look(self, way: Way | None = None, read=scan.look) -> None:
        """Reads the laser scans. First a coarse look at the whole area and a fine one along the power lines, for the search. Then,
        with a way that was found, a fine look along it: put its heights right with `refit` after that."""
        corners = (self.x[0] - self.cell / 2, self.y[0] - self.cell / 2, self.x[-1] + self.cell / 2, self.y[-1] + self.cell / 2)
        fine = self.seen
        if fine is None:
            whole = shapely.transform(shapely.box(*corners), self.flat.back, interleaved=False)
            self.rough = read(whole, self.flat, scan.Seen.over(corners), voxel=COARSE)
            fine = read(self.strips(), self.flat, scan.Seen.over(corners))
        if way is not None:
            read(self.along(way), self.flat, fine)
        self._strung(fine)
        self.measure(fine, self.rough)

    def under(self, w: Way) -> dict | None:
        """What the laser scans saw under a way, within `beside` metres to each side: how much of the way they looked at, the highest
        thing at each sample, the least room over any of it, and the tallest things standing there that no map explains."""
        if self.seen is None:
            return None
        L, x, y = self.limits, w.at[:, 0], w.at[:, 1]
        top, _ = self.seen.near(x, y, L.beside)
        step, looked = np.gradient(w.s), np.isfinite(self.seen.near(x, y, 0.0)[0])
        out = {"looked": float(step[looked].sum() / step.sum()), "days": dict(self.seen.days), "top": np.where(np.isfinite(top), top, np.nan), "things": []}
        if not looked.any():
            return out
        room = np.where(np.isfinite(top), w.at[:, 2] - top, np.inf)
        k = int(np.argmin(room))
        out.update(room=float(room[k]), km=float(w.s[k] / 1000), at=tuple(float(v) for v in self.flat.back(x[k], y[k])[::-1]))
        # the tall things: squares near the way where something stands high, that aren't within the width of a line or thing on a map
        tall = self.seen.stands()
        i, j = np.nonzero(tall >= TALL)
        sx, sy = self.seen.x0 + (j + 0.5) * self.seen.res, self.seen.y0 + (i + 0.5) * self.seen.res
        if not len(sx):
            return out
        d, k = cKDTree(np.column_stack([x, y])).query(np.column_stack([sx, sy]), distance_upper_bound=L.beside)
        ok = np.isfinite(d)
        if self.wtree is not None and ok.any():
            wide = self.wreach - L.beside
            pairs = cKDTree(np.column_stack([sx, sy])).sparse_distance_matrix(self.wtree, float(wide.max()) + self.seen.res, output_type="ndarray")
            ok[pairs["i"][pairs["v"] <= wide[pairs["j"]] + self.seen.res]] = False
        for q in sorted(np.flatnonzero(ok), key=lambda q: -tall[i[q], j[q]]):
            if any(math.hypot(sx[q] - t["x"], sy[q] - t["y"]) < 300 for t in out["things"]):
                continue
            lng, lat = self.flat.back(sx[q], sy[q])
            out["things"].append({"tall": float(tall[i[q], j[q]]), "km": float(w.s[k[q]] / 1000), "room": float(w.at[k[q], 2] - self.seen.top[i[q], j[q]]), "at": (float(lat), float(lng)), "x": float(sx[q]), "y": float(sy[q])})
            if len(out["things"]) == 5:
                break
        return out

    def doubtful(self, w: Way, ends: float = ENDS) -> list[dict]:
        """The rows of points near a way that could be one wire and could be the tips of trees (scan.Line.sure): within `beside`
        of the way, or within `ends` metres of where it starts or stops. For each: how long it is, how far over the ground, where,
        how far along the way and how far from it. The way is kept over them either way, as over all that a scan saw."""
        out = []
        for line in self.doubts:
            shape, over = line.shape, line.over
            mid = shape.interpolate(0.5, normalized=True)
            d, far = float(w.line.distance(shape)), min(float(shapely.Point(w.at[k, :2]).distance(shape)) for k in (0, -1))
            if d > self.limits.beside and far > ends:
                continue
            lng, lat = self.flat.back(mid.x, mid.y)
            out.append({"metres": float(line.length), "low": float(np.percentile(over, 10)), "high": float(over.max()), "at": (float(lat), float(lng)),
                        "km": float(w.line.project(mid) / 1000), "away": d})
        return sorted(out, key=lambda t: t["km"])

    def since(self, r: Restriction) -> bool:
        """Whether a fire was still burning on the first day of any laser scan read here, or began later: then what that scan saw in
        its place may no longer stand. Never, where no scan was read: nothing is taken from one then."""
        days = {**(self.rough.days if self.rough is not None else {}), **(self.seen.days if self.seen is not None else {})}
        return r.when is not None and bool(days) and datetime.fromtimestamp(r.when, timezone.utc).date() >= min(d[0] for d in days.values())

    def allowed(self, r: Restriction) -> bool:
        """Whether the person said to fly through it: by its kind, or by the start of its name."""
        return r.kind in self.allow or any(r.name.lower().startswith(a.lower()) for a in self.allow if a not in KINDS)

    def height(self, x, y) -> np.ndarray:
        lng, lat = self.flat.back(x, y)
        return self.ground_at(lat, lng)

    def _cell(self, x, y):
        return (np.clip(np.rint((np.asarray(y) - self.y[0]) / self.cell).astype(int), 0, len(self.y) - 1),
                np.clip(np.rint((np.asarray(x) - self.x[0]) / self.cell).astype(int), 0, len(self.x) - 1))

    def _band(self, z, ground):
        """What a height costs: more over `highest` and under `lowest`, and more the further over or under. A little inside both,
        as the search only looks every half cell."""
        above, L = z - ground, self.limits
        over, under = above - (L.highest - self.inset), L.lowest + self.inset - above
        return np.where(over > 0, TOO_HIGH * (1 + over / 20), np.where(under > 0, TOO_LOW * (1 + under / 20), 1.0)).astype(np.float32)

    def beside(self, x, y) -> np.ndarray:
        """The highest ground within `beside` metres of each place."""
        x, y, top = np.asarray(x), np.asarray(y), self.height(x, y)
        for r in (self.limits.beside / 2, self.limits.beside):
            for a in np.arange(8) * math.pi / 4:
                top = np.maximum(top, self.height(x + r * math.cos(a), y + r * math.sin(a)))
        return top

    def way(self, start: tuple[float, float], end: tuple[float, float], rules: bool = True, second: bool = True) -> Way:
        """The cheapest way between two (lat, lng) places. With rules=False restrictions are ignored, to see what they change.

        Where a wind is planned for and the aircraft may lag a little (`lag`), there are two ways to look for one. The first is found
        as steep as the aircraft climbs in still air, and its heights are then eased until it can keep up in the wind. That is
        the shortest, and nearly free where the steep stretches are short. Where they are long it has to start its climbs early and
        its descents late, out of the band. If easing made the way more than 2% dearer, a second is found that is nowhere steeper
        than the aircraft climbs in that wind, which goes further round instead, and the cheaper of the two is kept. With
        second=False only the first is found: `searched["eased"]` then says how much dearer easing made it."""
        L, steep = self.limits, self.steep
        w = self._way(start, end, rules)
        if L.gentle < 0.999 * steep:
            paid, free = self.paid(w, rules), self.paid(self.sampled(self._fitted(w.xyz, rules, eases=())), rules)
            self.searched["eased"] = paid / free
            if second and paid > EASED * free:
                first, self.steep = self.searched, L.gentle
                try:
                    other = self._way(start, end, rules)
                finally:
                    self.steep = steep
                both = {"as steep as in still air": paid, "no steeper than in the wind": self.paid(other, rules)}
                if both["no steeper than in the wind"] < paid:
                    w = other
                else:
                    self.searched = first
                self.searched["both"] = both
        return w

    def paid(self, w: Way, rules: bool = True) -> float:
        """What a way costs, as the search counts it: its length, more where a rule makes flying dearer and where it's out of its
        heights, and its climb."""
        at, step = self._cell(w.at[:, 0], w.at[:, 1]), np.gradient(w.s)
        price = self.price[at] if rules else 1.0
        return float((step * price * self._band(w.at[:, 2], w.ground)).sum() + self.limits.climb * np.maximum(0, np.diff(w.at[:, 2])).sum())

    def _way(self, start: tuple[float, float], end: tuple[float, float], rules: bool = True) -> Way:
        """A search over places and heights, first as if it could turn on the spot. Where turns are limited, a second search also keeps
        the heading, one of eight, which may change by 45 degrees only after it has been held for a while: long enough for a turn
        of radius `turn` to fit in each corner. A turn within `straight` metres of either end costs as much as a kilometre more of
        flying, so the way leaves and arrives on a straight line unless the ground won't have it. The second search looks only where
        the first shows that a way could be cheap enough."""
        L, price = self.limits, (self.price if rules else np.ones_like(self.price)).astype(np.float32)
        (x0, x1), (y0, y1) = self.flat.to(np.array([start[1], end[1]]), np.array([start[0], end[0]]))
        ny, nx = self.ground.shape
        # levels are heights of whole steps of dz above the sea. Each cell has some, from a bit under `lowest` to a bit over `highest`
        dz = self.steep * self.cell
        under, over = math.ceil(UNDER / dz), math.ceil(OVER / dz)
        hard = self.hard if rules else self.open  # wires and tall things are rules too
        base = np.ceil(np.maximum(hard, self.ground + L.lowest - under * dz) / dz).astype(np.int32)
        K = max(2, math.ceil((L.highest - L.lowest) / dz) + under + over + 1)
        cells = np.arange(ny * nx, dtype=np.int32).reshape(ny, nx)
        near = np.hypot(self.X - x0, self.Y - y0) + np.hypot(self.X - x1, self.Y - y1) < 2 * math.hypot(x1 - x0, y1 - y0) + 10_000
        j, t = np.arange(K, dtype=np.int32)[:, None], (0, 0.5, 1)
        moves = []  # for each direction: from which cell and level, to which, at what cost
        for dy, dx in DIRS:
            a = np.s_[max(0, -dy):ny - max(0, dy), max(0, -dx):nx - max(0, dx)]
            b = np.s_[max(0, dy):ny - max(0, -dy), max(0, dx):nx - max(0, -dx)]
            ok = (near[a] & near[b]).ravel()
            ca, cb, ba, bb = (v.ravel()[ok] for v in (cells[a], cells[b], base[a], base[b]))
            xs, ys = (v[a].ravel()[ok] + np.array(t)[:, None] * step * self.cell for v, step in ((self.X, dx), (self.Y, dy)))
            at = self._cell(xs, ys)
            g, paid, floor, za = self.height(xs, ys), price[at], hard[at], (ba + j) * dz
            froms, tos, costs = [], [], []
            for up in (-1, 0, 1):
                to = ba + j + up - bb
                good = (to >= 0) & (to < K) & (za + up * dz / 2 >= floor[1] - 0.01)
                cost = sum(w * paid[k] * self._band(za + t[k] * up * dz, g[k]) for k, w in enumerate((0.25, 0.5, 0.25)))
                froms.append((ca * K + j)[good])
                tos.append((cb * K + to)[good])
                costs.append((self.cell * math.hypot(dx, dy) * cost + max(0, up) * dz * L.climb)[good].astype(np.float32))
            moves.append([np.concatenate(v) for v in (froms, tos, costs)])
        first, last = (int(cells[self._cell(x, y)]) for x, y in ((x0, y0), (x1, y1)))
        z = (base.ravel()[first] + np.arange(K)) * dz  # going straight up on the rotors, at the start, costs twice as much
        lift = (0.001 + 2 * L.climb * np.maximum(0, z - self.ground.ravel()[first] - L.ends[0] - self.inset)).astype(np.float32)

        def searched(rows, cols, costs, n, starts, lift, ends):
            """The cheapest way through a graph of n places, from one more place joined to `starts` to another joined to `ends`."""
            g = csr_matrix((np.concatenate(costs + [lift, np.full(len(ends), 0.001, np.float32)]), (np.concatenate(rows + [np.full(len(starts), n, np.int32), ends]),
                            np.concatenate(cols + [starts, np.full(len(ends), n + 1, np.int32)]))), shape=(n + 2, n + 2))
            rows.clear(), cols.clear(), costs.clear()  # these graphs are big: nothing is kept twice for longer than it must be
            graph = csr_matrix((g.data.astype(np.float64), g.indices, g.indptr), shape=g.shape)
            del g
            dist, before = dijkstra(graph, indices=n, return_predecessors=True)
            nodes = [int(before[n + 1])] if np.isfinite(dist[n + 1]) else []
            while nodes and before[nodes[-1]] != n:
                nodes.append(int(before[nodes[-1]]))
            return graph, dist, np.array(nodes[::-1])

        n, levels = ny * nx * K, np.arange(K, dtype=np.int32)
        graph, dist, nodes = searched(*([v[i] for v in moves] for i in range(3)), n, first * K + levels, lift, last * K + levels)
        if not len(nodes):
            raise ValueError("no way found: the ground is too steep for these limits")
        cell, level, paid = nodes // K, nodes % K, dist[nodes]
        self.searched = {"cost": float(dist[n + 1])}
        if L.turn > 0 and first != last:
            best, m = dist[n + 1], self.held
            through = dist[:n] + dijkstra(graph.T.tocsr(), indices=n + 1)[:n]  # the cheapest way through each cell and level, turning on the spot
            del graph, dist
            close = (np.minimum(np.hypot(self.X - x0, self.Y - y0), np.hypot(self.X - x1, self.Y - y1)) < L.straight).ravel()  # a turn begun in these cells costs more
            for wide in (1.2, 2.0, math.inf):
                kept = through <= wide * best
                new, n = (np.cumsum(kept, dtype=np.int32) - 1) * (8 * m), int(kept.sum()) * 8 * m
                rows, cols, costs = [], [], []
                for d, (a, b, cost) in enumerate(moves):
                    ok = kept[a] & kept[b]
                    off, early, a, b, cost = a[ok] // K == first, close[a[ok] // K] * np.float32(EARLY), new[a[ok]] + d * m, new[b[ok]] + d * m, cost[ok]
                    for held in range(m):  # straight on
                        rows.append(a + held)
                        cols.append(b + min(held + 1, m - 1))
                        costs.append(cost)
                    for h in (-m, m):  # or a turn, if the heading before has been held for long enough. Near an end it costs more
                        rows.append((a + h) % (8 * m) + a // (8 * m) * (8 * m) + m - 1)
                        cols.append(b)
                        costs.append(cost + early)
                    rows.append(np.full(off.sum(), n, np.int32))  # the first move, in any direction, from above the start
                    cols.append(b[off])
                    costs.append(cost[off] + lift[moves[d][0][ok][off] % K])
                ends = np.flatnonzero(kept[last * K:(last + 1) * K]) + last * K
                ends = (new[ends][:, None] + np.arange(8) * m + m - 1).ravel()  # having held its heading: no turn right at the end
                _, dist, nodes = searched(rows, cols, costs, n, np.zeros(0, np.int32), lift[:0], ends)
                self.searched = {"cost": float(dist[n + 1]), "turning on the spot": float(best), "looked at": float(kept.mean()), "wide": wide}
                if len(nodes) and dist[n + 1] <= wide * best:  # then nothing outside of what was looked at can be cheaper
                    break
            if not len(nodes):
                raise ValueError("no way found with turns this wide: the ground is too steep for these limits")
            at = np.flatnonzero(kept)[nodes // (8 * m)]
            cell, level, paid = np.concatenate([[first], at // K]), np.concatenate([at[:1] % K, at % K]), np.concatenate([[0], dist[nodes]])
        i = np.unravel_index(cell, (ny, nx))
        xyz = np.column_stack([self.X[i], self.Y[i], (base[i] + level) * dz])
        xyz = self._straight(xyz, paid, price, hard) if len(xyz) > 3 else xyz[[0, -1]]
        self.tight = math.inf
        w = self.sampled(self._fitted(self._rounded(self._pinned(xyz, (x0, y0), (x1, y1))), rules))
        w.tight = self.tight if L.turn > 0 else None  # as it was drawn: `tightest` can only measure, to about a tenth
        return w

    def _cost(self, p: np.ndarray, q: np.ndarray, price: np.ndarray, hard: np.ndarray) -> float:
        """What flying straight from p to q costs. Infinite if it's too steep, or too near the ground."""
        L, far = self.limits, math.hypot(*(q - p)[:2])
        if far == 0 or abs(q[2] - p[2]) > self.steep * far * 1.001:
            return math.inf
        k = max(2, math.ceil(far / 30) + 1)
        x, y, z = (np.linspace(p[i], q[i], k) for i in range(3))
        at = self._cell(x, y)
        if (z < hard[at]).any():
            return math.inf
        return far * float(np.mean(price[at] * self._band(z, self.height(x, y)))) + max(0.0, q[2] - p[2]) * L.climb

    def _straight(self, xyz: np.ndarray, dist: np.ndarray, price: np.ndarray, hard: np.ndarray) -> np.ndarray:
        """Cuts corners wherever that costs no more. Where turns are limited, only from one corner to another, so that the straights
        stay long enough to turn in, and it leaves no corner sharper than the search may make."""
        def bend(u, v):
            return abs((math.atan2(v[1], v[0]) - math.atan2(u[1], u[0]) + math.pi) % (2 * math.pi) - math.pi)

        most = math.radians(46) if self.limits.turn > 0 else math.inf
        if self.limits.turn > 0 and len(xyz) > 2:
            d = np.diff(xyz[:, :2], axis=0)
            at = np.concatenate([[0], 1 + np.flatnonzero([bend(u, v) > 0.01 for u, v in zip(d, d[1:])]), [len(xyz) - 1]])
            xyz, dist = xyz[at], dist[at]
        keep, i, n, before = [0], 0, len(xyz), None
        while i < n - 1:
            for j in range(min(n - 1, i + 120), i, -1):
                line = xyz[j, :2] - xyz[i, :2]
                if j == i + 1 or ((before is None or bend(before, line) <= most) and (j == n - 1 or bend(line, xyz[j + 1, :2] - xyz[j, :2]) <= most)
                                  and self._cost(xyz[i], xyz[j], price, hard) <= (dist[j] - dist[i]) * 1.001):
                    break
            keep.append(j)
            i, before = j, line
        return xyz[keep]

    def _pinned(self, xyz: np.ndarray, start: tuple[float, float], end: tuple[float, float]) -> np.ndarray:
        """The same corners, from the very places asked for and not the middles of their cells. The first and the last leg are moved
        sideways onto those places, and keep their headings: the corner next to each end slides along the leg beyond it. Where
        that leg is too short for it, only the end moves, and the way has a small bend there."""
        p = xyz.astype(float).copy()
        for at, (i, j, k) in ((start, (0, 1, 2)), (end, (-1, -2, -3))):
            if len(p) > 2:
                d, e = p[j, :2] - p[i, :2], p[k, :2] - p[j, :2]
                across = e[0] * d[1] - e[1] * d[0]
                if abs(across) > 0.05 * math.hypot(*d) * math.hypot(*e):  # they meet at more than 3 degrees
                    u = ((at[0] - p[j, 0]) * d[1] - (at[1] - p[j, 1]) * d[0]) / across  # how far along the leg beyond, as a share of it
                    if -1 < u < 0.7:
                        p[j, :2] += u * e
            p[i, :2] = at
        return p

    def _rounded(self, xyz: np.ndarray) -> np.ndarray:
        """Each corner becomes part of a circle of radius `turn`. Where the straights to both sides are too short for that, of the
        biggest circle that fits, each straight being shared between its two corners by what they need. A point every 8 degrees round."""
        R = self.limits.turn
        if R <= 0 or len(xyz) < 3:
            return xyz
        p, z = xyz[:, :2], xyz[:, 2]
        legs = np.hypot(*np.diff(p, axis=0).T)
        u = np.diff(p, axis=0) / legs[:, None]
        bend = np.arctan2(u[:-1, 0] * u[1:, 1] - u[:-1, 1] * u[1:, 0], (u[:-1] * u[1:]).sum(axis=1))  # at each corner; to the left is positive
        need = np.concatenate([[0], R * np.tan(np.abs(bend) / 2), [0]])  # how far before and after a corner its turn reaches
        fits = np.minimum(1, legs / np.maximum(need[:-1] + need[1:], 1e-9))
        reach = need[1:-1] * np.minimum(fits[:-1], fits[1:])
        out, self.tight = [xyz[0]], math.inf  # the smallest circle used
        for i in range(1, len(p) - 1):
            b, t = bend[i - 1], reach[i - 1]
            if abs(b) < math.radians(0.5):
                out.append(xyz[i])
                continue
            r, side = t / math.tan(abs(b) / 2), math.copysign(1, b)
            self.tight = min(self.tight, r)
            centre = p[i] - t * u[i - 1] + r * side * np.array([-u[i - 1, 1], u[i - 1, 0]])
            a = math.atan2(-side * u[i - 1, 0], side * u[i - 1, 1]) + b * np.linspace(0, 1, max(2, math.ceil(abs(b) / math.radians(8)) + 1))
            za, zb = z[i] + (z[i - 1] - z[i]) * t / legs[i - 1], z[i] + (z[i + 1] - z[i]) * t / legs[i]
            out += zip(centre[0] + r * np.cos(a), centre[1] + r * np.sin(a), np.linspace(za, zb, len(a)))
        return np.array([*out, xyz[-1]], float)

    def _fitted(self, xyz: np.ndarray, rules: bool = True, eases: tuple | None = None) -> np.ndarray:
        """The same line over the ground with its heights put right: in the band wherever this line can be, looked at every 10 m,
        and starting and stopping at the heights asked for (`arrive`). Where it can't, room over the ground and over wires comes
        first, then the law's 400 ft, then `lowest` (the other way round with `rather` "high"), then how high it arrives. Nowhere steeper than the aircraft holds in still air,
        and nowhere so steep for so long that the wind planned for would take it further from the line than `lag` and `hang` allow (`eased`)."""
        L, eases = self.limits, self.limits.eases if eases is None else eases
        along = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(xyz[:, :2], axis=0).T))])
        s = np.unique(np.concatenate([along, np.arange(0, along[-1], STEP)]))
        x, y, z = (np.interp(s, along, xyz[:, i]) for i in range(3))
        ground, ds = self.height(x, y), np.diff(s)
        floor, top = ground + L.lowest, ground + L.highest + self.lift(x, y)
        cap = np.full(len(s), np.inf)
        for k in (0, -1):  # the two ends, where it goes up and comes down on its rotors
            floor[k], cap[k] = ground[k] + L.ends[0], ground[k] + L.ends[1]
        hard = self.beside(x, y) + L.clear
        if rules:
            hard = np.maximum(hard, self.floor(x, y))

        def over(v):  # the lowest line over these heights that it can fly, and keep up with in the wind planned for
            return eased(v, ds, L.steepest, eases)

        def under(v):
            return -eased(-v, ds, L.steepest, eases)

        z = np.minimum(over(z), under(cap))  # no higher at an end than asked: the first thing to give way
        bounds = [(np.maximum, over, floor), (np.minimum, under, top)]  # where the two can't both be kept, the later one is
        for put, ease, bound in bounds if L.rather == "low" else bounds[::-1]:
            z = put(z, ease(bound))
        z = np.maximum(z, over(hard))
        low, high = np.minimum(np.maximum(floor, hard), z), np.maximum(top, z)  # a straight piece may be no worse than this
        corner = np.isin(s, along)
        keep, i = [0], 0
        while i < len(s) - 1:
            j = i + 1
            while j < len(s) - 1 and not corner[j]:
                t = (s[i + 1:j + 1] - s[i]) / (s[j + 1] - s[i])
                line = z[i] + t * (z[j + 1] - z[i])
                if (line < low[i + 1:j + 1] - 0.01).any() or (line > high[i + 1:j + 1] + 0.01).any():
                    break
                j += 1
            keep.append(j)
            i = j
        return np.column_stack([x, y, z])[keep]

    def sampled(self, xyz: np.ndarray) -> Way:
        w = Way(xyz)
        along = np.concatenate([[0], np.cumsum(np.hypot(*np.diff(xyz[:, :2], axis=0).T))])
        w.s = np.unique(np.concatenate([along, np.arange(0, along[-1], STEP)]))  # the same places as in _fitted
        w.at = np.column_stack([np.interp(w.s, along, xyz[:, i]) for i in range(3)])
        w.ground = self.height(w.at[:, 0], w.at[:, 1])
        return w

    def same(self, a: Way, b: Way) -> bool:
        return a.xyz.shape == b.xyz.shape and bool(np.allclose(a.xyz, b.xyz))

    def touches(self, w: Way) -> bool:
        """Whether a way that was found without the rules goes anywhere that they make dearer. If not, it's the cheapest with them too."""
        return bool((self.price[self._cell(w.at[:, 0], w.at[:, 1])] > 1).any() or (w.at[:, 2] < self.floor(w.at[:, 0], w.at[:, 1]) - 0.01).any())

    def inside(self, r: Restriction, g, w: Way, low: float | None = None) -> np.ndarray:
        """Which samples of a way are in a restriction: at the height flown, or anywhere from `low` metres up to the highest allowed."""
        shapely.prepare(g)
        lo, hi = (w.at[:, 2], w.at[:, 2] + 0.01) if low is None else (w.ground + low, w.ground + self.limits.highest)
        return shapely.intersects_xy(g, w.at[:, 0], w.at[:, 1]) & reaches(r, w.ground, lo, hi)

    def straight_line(self, start, end) -> Way:
        """As the crow flies, only to see what's in the way. Its heights mean nothing."""
        x, y = self.flat.to(np.array([start[1], end[1]]), np.array([start[0], end[0]]))
        return self.sampled(np.column_stack([x, y, [0, 0]]))

    def judge(self, way: Way, freely: Way, start, end) -> list[Restriction]:
        """Says of each restriction what became of it. Numbered by what matters most, then by how near.

        crossed: the way goes through it. noted: and it's only something to know about. avoided: a way that ignored airspace, or
        the straight line, would have gone through it. beside: neither does. height: over or under it, but not in it. Power lines and tall things: see `_over`."""
        L, direct = self.limits, self.straight_line(start, end)
        mine, theirs = self.rooms(way), self.rooms(freely)
        ground = self.ground[::2, ::2]
        edge = shapely.box(self.x[0], self.y[0], self.x[-1], self.y[-1])
        low = min(L.lowest, L.clear)
        out = []
        for i, (r, g) in enumerate(zip(self.restrictions, self.shapes)):
            if not g.intersects(edge) or r.kind == "burned" and not self.since(r):
                continue
            if r.rule == ABOVE:
                if found := self._over(r, g, way, mine.get(i), theirs.get(i)):
                    r.found = found
                    out.append(r)
                continue
            here = self.inside(r, g, way)
            spot = None if r.point is None else Point(*self.flat.to(*r.point))
            d = way.line.distance(g if spot is None else spot)
            if spot is not None and not here.any() and d > NEAR_KM * 1000:
                continue
            ends = [n for n, p in (("start", way.at[0]), ("end", way.at[-1])) if shapely.intersects_xy(g, p[0], p[1])] if KINDS[r.kind].no_landing else []
            if r.quiet:
                what = "quiet"
            elif here.any():
                what = "noted" if r.rule == NOTE else "crossed"
            elif r.rule != NOTE and not self.allowed(r) and any(self.inside(r, g, w, low).any() for w in (freely, direct)):
                what = "avoided"
            elif shapely.intersects_xy(g, way.at[:, 0], way.at[:, 1]).any():
                what = "height"
            else:
                shapely.prepare(g)
                m = shapely.intersects_xy(g, self.X[::2, ::2], self.Y[::2, ::2])
                what = "height" if m.any() and not (m & reaches(r, ground, ground + low, ground + L.highest)).any() else "beside"
            r.found = {"what": what, "metres": round(float(d)), "inside": round(float(here.mean() * way.s[-1])), "ends": ends, "allowed": self.allowed(r),
                       "bad": r.rule == AVOID and what == "crossed" and not self.allowed(r) or bool(ends)}
            out.append(r)
        order = {"crossed": 0, "avoided": 1, "over": 2, "noted": 3, "beside": 4, "quiet": 5, "height": 6}
        rules = {AVOID: 0, ABOVE: 1, SKIRT: 2, NOTE: 3}
        out.sort(key=lambda r: (not r.found["bad"], order[r.found["what"]], rules[r.rule], r.found.get("km", 0), r.found["metres"]))
        for i, r in enumerate(out, 1):
            r.n = i
        return out

    def _over(self, r: Restriction, g, way: Way, room, free) -> dict | None:
        """What became of a power line or a tall thing. Nothing, if it isn't worth a line on the list.

        over: the way passes over it with the room asked for. crossed: with less. avoided: with room, or not at all, where a way that
        ignored it would have had less. beside: it's near, and not under the way."""
        L, ok = self.limits, self.allowed(r)
        need, reach = L.high if r.kind == "power-high" else L.wires, r.wire.wide + L.beside
        d = float(way.line.distance(g))
        ends = [] if ok else [n for n, q in (("start", way.at[0]), ("end", way.at[-1])) if g.distance(Point(q[0], q[1])) <= reach]

        def tight(v):
            return v is not None and v[0] < need - 0.5 and not ok

        if room is not None:
            what = "crossed" if tight(room) else "avoided" if tight(free) else "over"
        elif tight(free):
            what = "avoided"
        elif ends or d <= SEEN and r.kind in ("power-high", "power-seen", "obstacle"):
            what = "beside"
        else:
            return None
        found = {"what": what, "metres": round(d), "inside": 0, "ends": ends, "allowed": ok, "need": need, "reach": reach,
                 "bad": what == "crossed" or bool(ends) and r.kind != "power-minor"}  # a pole near a place to land is for a person to look at
        if free is not None:
            found["free"], found["free_saw"] = free[0], free[3]
        if room is not None:
            k = room[1]
            lng, lat = self.flat.back(way.at[k, 0], way.at[k, 1])
            found.update(room=room[0], km=float(way.s[k]) / 1000, above=float(way.at[k, 2] - way.ground[k]), top=float(room[2] - way.ground[k]), at=(float(lat), float(lng)), saw=room[3],
                         beside=L.beside, added=(self.seen.loose + SLACK) if room[3] else 0.0)
            if shapely.get_dimensions(g) == 1:
                found["times"] = len(shapely.get_parts(way.line.intersection(g)))
        if r.kind == "power-high" and shapely.get_dimensions(g) == 1 and d <= reach + ALONGSIDE:
            found["along"], found["within"] = float(way.line.intersection(g.buffer(reach + ALONGSIDE)).length), reach + ALONGSIDE
        return found


def tightest(w: Way, off: float = 2.0, noise: float = 0.2) -> float:
    """The radius of the tightest turn, in metres. A turn is drawn as corners on a circle, so at each corner it's the radius of the
    circle through it and the corners before and after. A corner that stands alone, between two long straights, counts as the widest
    turn that cuts it by no more than `off` metres. A point less than `noise` metres from the straight line between the corners
    before and after it is no corner: the points that only change the height, and a file's rounding."""
    p = w.xyz[:, :2]
    for _ in range(3):  # first the points that are on the line exactly, so that no corner is ever taken for one of them
        if len(p) < 3:
            return math.inf
        u, v = p[1:-1] - p[:-2], p[2:] - p[1:-1]
        on = np.abs(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]) <= 1e-7 * np.hypot(*u.T) * np.hypot(*v.T)
        p = p[np.concatenate([[True], ~on | ((u * v).sum(axis=1) < 0), [True]])]
    keep = [0]
    for i in range(1, len(p)):
        while len(keep) > 1:
            a, b, c = p[keep[-2]], p[keep[-1]], p[i]
            t = float(np.clip((b - a) @ (c - a) / max(float((c - a) @ (c - a)), 1e-12), 0, 1))
            if math.hypot(*(b - a - t * (c - a))) >= noise:
                break
            keep.pop()
        keep.append(i)
    p = p[keep]
    if len(p) < 3:
        return math.inf
    u, v = p[1:-1] - p[:-2], p[2:] - p[1:-1]
    bend = np.abs(np.arctan2(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0], (u * v).sum(axis=1)))
    with np.errstate(divide="ignore"):
        circle, cut = np.hypot(*(p[2:] - p[:-2]).T) / (2 * np.sin(bend)), off / (1 / np.maximum(np.cos(bend / 2), 1e-12) - 1)
    return float(np.minimum(circle, cut).min())


def straight(w: Way, end: bool = False) -> float:
    """How far a way runs straight from its start, or to its end, in metres: until its heading is more than 3 degrees off."""
    d = np.diff((w.at[::-1] if end else w.at)[:, :2], axis=0)
    far = np.hypot(d[:, 0], d[:, 1])
    d, far = d[far > 1e-6], far[far > 1e-6]
    if not len(far):
        return 0.0
    heading = np.unwrap(np.arctan2(d[:, 1], d[:, 0]))
    off = np.flatnonzero(np.abs(heading - heading[0]) > math.radians(3))
    return float(far[:off[0]].sum() if len(off) else far.sum())


def astray(w: Way, up: float, down: float) -> tuple[float, float]:
    """How far an aircraft gets from a way's heights, in metres, if it can climb no steeper than `up` and come down no steeper than
    `down`: under them on its climbs, and over them coming down. The most of each, flown either way. Its autopilot's delay isn't in
    this: `followed` counts it."""
    z, ds = w.at[:, 2], np.diff(w.s)
    off = np.concatenate([z - flown(z, ds, up, down), z[::-1] - flown(z[::-1], ds[::-1], up, down)])
    return float(off.max()), float(-off.min())


def followed(L: Limits, w: Way, wind: float | None = None) -> tuple[np.ndarray, np.ndarray]:
    """The lowest and the highest that the aircraft is at each place of a way, flown out or back with a wind right behind it
    everywhere (the one planned for, if none is given): as far from the way's heights as its climb and its sink leave it, and
    `delay` seconds behind them besides. Wind behind it is the worst for both, as it is then furthest along in every second."""
    z, ds = w.at[:, 2], np.diff(w.s)
    late = L.delay * (L.airspeed + ALOFT * max(0.0, L.wind if wind is None else wind))
    out, back = flown(z, ds, *L.slopes(wind), late), flown(z[::-1], ds[::-1], *L.slopes(wind), late)[::-1]
    return np.minimum(out, back), np.maximum(out, back)


def steady(L: Limits, w: Way, wind: float, bearing: float | None = None, every: float = 5.0) -> dict:
    """How far under a way's heights one steady wind takes the aircraft at the worst. `astray` counts a wind that is right behind it
    everywhere, which is the most that a wind turning with the ground could do, and more than any one wind does on a way that
    turns. Here the wind comes from one bearing, in degrees, at `wind` m/s at 10 m: the one given, or the worst of all, tried every
    `every` degrees. A side wind is counted too: the aircraft points into it, and is slower over the ground for that.

    under: metres, the most. bearing: where the wind comes from then. back: whether that is flying the way backwards. km: how far
    into that flight."""
    z, ds, aloft = w.at[:, 2], np.diff(w.s), ALOFT * max(0.0, wind)
    head = np.arctan2(*np.diff(w.at[:, :2], axis=0).T)  # of each piece, clockwise from north
    up, down = L.slopes(0.0)
    best = {"under": 0.0, "bearing": bearing, "back": False, "km": 0.0}
    for back in (False, True):
        zz, dd, hh = (z[::-1], ds[::-1], head[::-1] + math.pi) if back else (z, ds, head)
        for b in np.arange(0.0, 360.0, every) if bearing is None else (bearing,):
            off = hh - math.radians(b + 180.0)  # between where a piece heads and where the wind blows to
            over_ground = np.sqrt(np.maximum(L.airspeed**2 - (aloft * np.sin(off)) ** 2, 0.0)) + aloft * np.cos(off)
            slower = L.airspeed / np.maximum(over_ground, 0.2 * L.airspeed)
            under = zz - flown(zz, dd, up * slower, down * slower)
            i = int(under.argmax())
            if under[i] > best["under"]:
                best = {"under": float(under[i]), "bearing": float(b), "back": back, "km": float((w.s[-1] - w.s[::-1][i] if back else w.s[i]) / 1000)}
    return best


def holds(L: Limits, w: Way, tight: float) -> float:
    """The strongest wind at 10 m, right behind it, in which the aircraft can hold a way: make its tightest turn, and be no further
    under its heights than `lag` and no further over them than `hang` (a metre, where none is allowed). Under 0: not even in still
    air. Infinite: nothing holds it back."""
    def held(wind):
        under, over = astray(w, *L.slopes(wind))
        return under <= max(L.lag, 1.0) and over <= max(L.hang, 1.0)

    low, high = -0.4 * L.airspeed / ALOFT, 60.0
    if not held(low):
        slopes = low
    elif held(high):
        slopes = math.inf
    else:
        for _ in range(24):
            mid = (low + high) / 2
            low, high = (mid, high) if held(mid) else (low, mid)
        slopes = low
    return min(slopes, L.calm(0.0, tight))


def summary(p: Planner, w: Way) -> dict:
    """Heights above the ground, and lengths, in metres. Going straight up at the start and down at the end isn't in it.

    steepest: over any 20 m of it. wind: the strongest wind at 10 m, right behind it, in which the aircraft can still hold this way (`holds`). astray: how far under
    the way's heights it gets, and how far over them, in the wind planned for, right behind it everywhere. steady: the same for one steady wind of that strength,
    from its worst side (`steady`), or None where no wind was planned for. followed: the same as astray with its autopilot's delay counted too (`followed`), and
    how high over the ground that leaves it at its lowest and its highest. starts, stops: how high over the ground. straight: how far it runs straight from the
    start, and to the end."""
    above, L = w.at[:, 2] - w.ground, p.limits
    low, high = followed(L, w)
    j = np.minimum(np.searchsorted(w.s, w.s + 20.0), len(w.s) - 1)  # over 20 m or more, so that a file's rounding of two points close together isn't a slope
    far = w.s[j] - w.s
    steep = float(np.max(np.abs(w.at[j, 2] - w.at[:, 2])[far >= 20.0] / far[far >= 20.0], initial=0.0))
    tight = tightest(w) if w.tight is None else w.tight
    rise, step = np.diff(w.at[:, 2]), np.gradient(w.s)  # step: the length that each sample stands for
    climb, drop = float(rise[rise > 0].sum()), float(-rise[rise < 0].sum())
    lift = p.lift(w.at[:, 0], w.at[:, 1])
    return {"km": w.s[-1] / 1000, "lowest": float(above.min()), "highest": float(above.max()), "over": float(step[above > LEGAL + lift + 0.5].sum()),
            "by_structures": float(step[(above > LEGAL + 0.5) & (above <= LEGAL + lift + 0.5)].sum()),
            "under": float(step[above < L.lowest - 0.5].sum()), "climb": climb, "drop": drop, "steepest": steep, "level_km": (w.s[-1] + L.climb * climb) / 1000,
            "back_km": (w.s[-1] + L.climb * drop) / 1000, "corners": len(w.xyz), "tightest": tight, "starts": float(above[0]), "stops": float(above[-1]),
            "wind": holds(L, w, tight if L.turn > 0 else 0.0), "astray": astray(w, *L.slopes()), "steady": steady(L, w, L.wind) if L.wind > 0 else None,
            "followed": {"under": float((w.at[:, 2] - low).max()), "over": float((high - w.at[:, 2]).max()), "lowest": float((low - w.ground).min()), "highest": float((high - w.ground).max())},
            "straight": (straight(w), straight(w, True))}
