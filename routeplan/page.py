"""The map, the heights along the way and the list, as one web page with nothing to load."""

from __future__ import annotations

import base64
import io
import json
import math
from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape

import numpy as np
import shapely
from PIL import Image
from shapely.geometry import Point, box as rectangle
from shapely.ops import nearest_points

from .feeds import ABOVE, FT, KINDS, Restriction
from .plan import ENDS, LEGAL, SLACK, TALL, Planner, Way, summary

# Five colours that stay apart for people who see colour differently (checked with the dataviz skill's validator, every pair against every
# other, on the map's pale ground), so stadiums share the temporary restrictions' colour and are hatched. Each shape also carries its number.
# Power lines and tall things are a sixth, checked the same way, and are lines and marks where the rest are areas
GROUPS = {"security": ("Security and military", "#D55E00"), "tfr": ("Temporary restriction", "#E69F00"), "controlled": ("Controlled airspace", "#0072B2"),
          "stadium": ("Stadium, at game times", "#E69F00"), "airport": ("Airport or helipad", "#CC79A7"), "land": ("Wilderness or park", "#009E73"),
          "wires": ("Power line, tower or mast", "#882255"), "notice": ("Legal, look out", "#5c6670")}
SAID = {"crossed": "Flown through, or too close over", "avoided": "Avoided", "over": "Flown over, with room", "noted": "To know about on the way", "beside": "Nearby, not in the way", "quiet": "Not in force then", "height": "Over or under us"}
HIGHEST = ("The highest that wires could be is what a laser scan saw of them plus {added:.0f} m, as wires hang higher on a colder day and a scan can miss a thin one. "
           "Where no scan has looked, it's a straight line between the tops of the tallest towers that may be built without telling the FAA (200 ft).")
SAID_WHY = {"avoided": "The straight line, or the way we'd take with no rules, goes through these or too close over their wires. The route doesn't.",
            "crossed": "The route goes into these, or passes with too little room over them.",
            "over": "Power lines and tall things under the route. It passes each with at least the room asked for over the highest that its wires, or its top, could be.",
            "noted": "The route goes through these, and may. Military airspace is for looking out in. Where a fire burned after a laser scan was flown, what the scan saw may have changed.",
            "beside": "On the map, but neither the route nor the straight line touches them. Airports and helipads are listed only within 5 km (3.1 mi), and high-voltage lines, towers and masts within 300 m.",
            "quiet": "Their notices give times, and they aren't in force at the time this was planned for. The route takes no notice of them.",
            "height": "These cover part of the map, but start above the height flown or end below it."}
ZONES = {"UTC": 0, "EST": -5, "EDT": -4, "CST": -6, "CDT": -5, "MST": -7, "MDT": -6, "PST": -8, "PDT": -7, "AKST": -9, "AKDT": -8, "HST": -10, "AST": -4, "SST": -11, "CHST": 10}
ACROSS = 1000  # units of the drawing


def far(m: float) -> str:
    return f"{m:.0f} m" if m < 950 else f"{m / 1000:.1f} km ({m / 1609.344:.1f} mi)"


def heights(r: Restriction) -> str:
    """From the ground to 3,000 ft above the ground. Nothing, where it's from the ground up with no top."""
    def one(h):
        return "the ground" if h == (0.0, "ground") else f"{h[0]:,.0f} ft above {'the ground' if h[1] == 'ground' else 'sea level'}"

    if r.top[0] == math.inf:
        return "" if r.floor == (0.0, "ground") else f"From {one(r.floor)} up"
    return f"From {one(r.floor)} to {one(r.top)}"


def times(r: Restriction) -> str:
    """When a restriction is in force, in the time zone that its notice is written in."""
    if r.start is None:
        return ""
    zone = r.zone.upper() if r.zone.upper() in ZONES else "UTC"

    def one(t, day=True):
        d = datetime.fromtimestamp(t, timezone(timedelta(hours=ZONES[zone])))
        return (f"{d:%b} {d.day}, {d.year}, " if day else "") + f"{d.hour % 12 or 12}:{d:%M} {'am' if d.hour < 12 else 'pm'}"

    if r.end is None:
        return f"In force from {one(r.start)} {zone}, with no end given"
    same = one(r.start)[:-8] == one(r.end)[:-8] and r.end - r.start < 86400
    return f"In force {'' if same else 'from '}{one(r.start)} to {one(r.end, not same)} {zone}"


def shade(p: Planner) -> str:
    """The ground as a pale relief picture."""
    n = max(1, math.ceil(p.cell / 45))
    step = p.cell / n
    X, Y = np.meshgrid(np.arange(p.x[0], p.x[-1] + step, step), np.arange(p.y[-1], p.y[0] - step, -step))
    z = p.height(X, Y)
    gy, gx = np.gradient(z, step)
    lit = (0.7071 + 0.5 * (gx + gy) * 1.4) / np.sqrt(1 + 1.96 * (gx**2 + gy**2))  # sun in the north-west
    v = np.clip(150 + 118 * lit, 120, 246)
    b = io.BytesIO()
    Image.fromarray(v.astype(np.uint8)).save(b, "JPEG", quality=72)
    return base64.b64encode(b.getvalue()).decode()


def _path(g, to) -> str:
    """An outline as SVG, without points nearer than half a unit."""
    def ring(c, shut):
        pts = [f"{x:.1f} {y:.1f}" for x, y in (to(*q[:2]) for q in c)]
        return "M" + "L".join(pts) + ("Z" if shut else "")

    if g.is_empty:
        return ""
    if hasattr(g, "geoms"):
        return "".join(_path(q, to) for q in g.geoms)
    if g.geom_type == "Polygon":
        return ring(g.exterior.coords, True) + "".join(ring(i.coords, True) for i in g.interiors)
    return ring(g.coords, False) if g.geom_type == "LineString" else ""


def _spots(shapes: list, to, tall: float) -> list[tuple[float, float]]:
    """Where each number goes: inside its shape, and off the other numbers if it can be."""
    out = []
    for g in shapes:
        minx, miny, maxx, maxy = g.bounds
        c = g.representative_point()
        tries = [(c.x, c.y)] + [(minx + (maxx - minx) * i / 8, miny + (maxy - miny) * j / 8) for i, j in ((4, 4), (4, 6), (4, 2), (2, 4), (6, 4), (3, 6), (5, 6), (3, 2), (5, 2), (4, 7), (4, 1))]
        spots = [to(x, y) for x, y in tries if g.distance(Point(x, y)) == 0] or [to(c.x, c.y)]
        spots = [(min(max(x, 14), ACROSS - 14), min(max(y, 14), tall - 14)) for x, y in spots]
        out.append(max(spots, key=lambda s: min([math.hypot(s[0] - o[0], s[1] - o[1]) for o in out] + [26.0])))
    return out


def profile(p: Planner, w: Way, rs: list[Restriction] = (), scans: dict | None = None) -> str:
    """Two charts along the way: heights above the sea with the ground, and height above the ground with the band allowed.
    Each power line or tall thing under the way stands on both, as high as it could be. And where laser scans looked, the highest
    thing they saw within `beside` of the way: trees, wires, the hillside."""
    W, H, left, right, up, down = 1000, 260, 62, 10, 14, 34
    L, above = p.limits, w.at[:, 2] - w.ground
    band, under = w.ground + L.highest, w.ground + L.lowest
    lo, hi = math.floor(w.ground.min() / 100) * 100, math.ceil(max(band.max(), w.at[:, 2].max()) / 100) * 100
    x = left + (W - left - right) * w.s / w.s[-1]

    def y(v):
        return H - down - (H - up - down) * (np.asarray(v) - lo) / (hi - lo)

    def line(v, to=y):
        return "L".join(f"{a:.1f} {b:.1f}" for a, b in zip(x, to(v)))

    step = next(s for s in (50, 100, 200, 500, 1000) if (hi - lo) / s <= 6)
    grid = "".join(f'<path d="M{left} {y(v):.1f}H{W - right}" class="grid"/><text x="{left - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{v:,} m</text>' for v in range(int(math.ceil(lo / step) * step), hi + 1, step))
    km = w.s[-1] / 1000
    each = next(s for s in (1, 2, 5, 10, 20, 50, 100) if km / s <= 10)
    ticks = "".join(f'<text x="{left + (W - left - right) * k / km:.1f}" y="{{0}}" text-anchor="middle">{k}{" km" if k == 0 else ""}</text>' for k in range(0, int(km) + 1, each))
    back = "L".join(f"{a:.1f} {b:.1f}" for a, b in zip(x[::-1], y(under)[::-1]))
    passed = [(left + (W - left - right) * r.found["km"] * 1000 / w.s[-1], float(np.interp(r.found["km"] * 1000, w.s, w.ground)), r.found["top"]) for r in rs if r.found.get("top", 0) > 1]
    stood = "".join(f'<path d="M{a:.1f} {y(g):.1f}V{y(g + t):.1f}m-4 0h8" class="stood"/>' for a, g, t in passed)
    top = None if scans is None or not np.isfinite(scans["top"]).any() else scans["top"]

    def tops(to, v):
        """The scan's line, broken where it didn't look."""
        ok = np.isfinite(v)
        return "".join(("L" if i and ok[i - 1] else "M") + f"{x[i]:.1f} {float(to(v[i])):.1f}" for i in np.flatnonzero(ok))

    saw = f'<path d="{tops(y, top)}" class="saw"/>' if top is not None else ""
    sea = (f'<svg class="along" viewBox="0 0 {W} {H}" role="img" aria-label="Height flown and the ground below it">{grid}{ticks.format(H - 12)}'
           f'<path d="M{line(band)}L{back}Z" class="band"/><path d="M{line(w.ground)}L{x[-1]:.1f} {y(lo):.1f}L{left} {y(lo):.1f}Z" class="soil"/>'
           f'{saw}{stood}<path d="M{line(w.at[:, 2])}" class="flown"/><path class="hair" data-to="{H - down}"/></svg>')

    H2, most = 190, max(150, math.ceil((above.max() + 5) / 50) * 50)

    def y2(v):
        return H2 - down - (H2 - up - down) * np.asarray(v) / most

    grid = "".join(f'<path d="M{left} {y2(v):.1f}H{W - right}" class="grid"/><text x="{left - 8}" y="{y2(v) + 4:.1f}" text-anchor="end">{v} m</text>' for v in range(0, most + 1, 50))
    out = (above > LEGAL + 0.5) | (above < L.lowest - 0.5)
    out = out | np.roll(out, 1) | np.roll(out, -1)  # so that a single place still draws
    wrong = "".join(("L" if i and out[i - 1] else "M") + f"{x[i]:.1f} {y2(above[i]):.1f}" for i in np.flatnonzero(out))
    stood = "".join(f'<path d="M{a:.1f} {y2(0):.1f}V{y2(min(t, most)):.1f}m-4 0h8" class="stood"/>' for a, _, t in passed)
    saw = f'<path d="{tops(y2, np.clip(top - w.ground, 0, most))}" class="saw"/>' if top is not None else ""
    ground = (f'<svg class="along" viewBox="0 0 {W} {H2}" role="img" aria-label="Height above the ground along the way">{grid}{ticks.format(H2 - 12)}'
              f'<rect x="{left}" y="{y2(L.highest):.1f}" width="{W - left - right}" height="{y2(L.lowest) - y2(L.highest):.1f}" class="band"/>'
              f'<path d="M{left} {y2(LEGAL):.1f}H{W - right}" class="law"/><text x="{W - right - 4}" y="{y2(LEGAL) - 5:.1f}" text-anchor="end">400 ft</text>'
              f'{saw}{stood}<path d="M{line(above, y2)}" class="flown"/>{f"""<path d="{wrong}" class="wrong"/>""" if wrong else ""}<path class="hair" data-to="{H2 - down}"/></svg>')
    return sea, ground


def windy(wind: float) -> str:
    """What a way's slopes and turns mean for the wind that an aircraft can hold them in (plan.holds, Limits.calm)."""
    if not math.isfinite(wind):
        return "no wind is too much for its slopes and turns"
    if wind < -0.25:
        return "too steep or too tight for the aircraft to hold even in still air"
    if wind < 0.25:
        return "what the aircraft can hold in still air, and not with wind behind it"
    return f"what the aircraft can hold with up to {wind:.0f} m/s ({wind * 2.23694:.0f} mph) of wind, as forecast for 10 m above the ground, right behind it"


def lagging(L, astray: tuple[float, float], steady: dict | None = None, followed: dict | None = None) -> str:
    """A sentence on how far from its line's heights the wind planned for takes it, or nothing. Where that is more than was
    allowed, one on what a steady wind does, which is less: `astray` is for a wind that is behind it everywhere. And one on where
    its autopilot's delay leaves it, with that wind or without one."""
    under, over = astray
    said = ""
    if L.wind > 0 and max(under, over) >= 0.5:
        up, down = L.slopes()
        both = [f"up to {v:.0f} m ({v / FT:.0f} ft) {where}" for v, where in ((under, "under this line going up"), (over, f"over {'it' if under >= 0.5 else 'this line'} coming down")) if v >= 0.5]
        said = (f" With {L.wind:.0f} m/s ({L.wind * 2.23694:.0f} mph) behind it everywhere, it climbs {up * 100:.1f}% and comes down {down * 100:.1f}% at the steepest, so on the "
                f"steepest stretches it is {', and '.join(both)}.")
        if steady and under > L.lag + 0.5 and steady["bearing"] is not None:
            said += (f" No one wind is behind it everywhere on a route that turns: a steady {L.wind:.0f} m/s takes it {steady['under']:.0f} m ({steady['under'] / FT:.0f} ft) under at the "
                     f"most, when it comes from {steady['bearing']:.0f} degrees, {steady['km']:.1f} km into the way {'back' if steady['back'] else 'out'}.")
    if followed and L.delay > 0 and max(followed["under"], followed["over"]) >= 0.5:
        u, o, least = followed["under"], followed["over"], followed["lowest"]
        said += (f" Its autopilot {'also ' if said else ''}follows a line {L.delay:g} s late, so it is lower than the line on every climb and higher on every way down. "
                 f"{'With both, it' if said else 'It'} is up to {u:.0f} m ({u / FT:.0f} ft) under this line and {o:.0f} m ({o / FT:.0f} ft) over it, and {least:.0f} m ({least / FT:.0f} ft) "
                 f"over the ground at its lowest. Its room over the ground, trees and wires has to cover that.")
    return said


def meant(L) -> str:
    """What the slopes and turns asked for are for."""
    if L.wind <= 0:
        return f" ({windy(L.calm())})"
    wind = f"{L.wind:.0f} m/s ({L.wind * 2.23694:.0f} mph) of wind from any side, as forecast for 10 m above the ground"
    sink = L.rate if L.sink is None else L.sink
    craft = (f", for an aircraft that flies {L.airspeed:.0f} m/s ({L.airspeed * 2.23694:.0f} mph) through the air, banks {L.bank:.0f} degrees in its turns, climbs {L.rate:g} m/s "
             f"and comes down {sink:g} m/s")
    if max(L.lag, L.hang) <= 0:
        return f": slopes and turns that the aircraft can hold with {wind}{craft}"
    return (f": turns that the aircraft can make with {wind}, and slopes that it can hold in still air and that leave it no more than "
            f"{L.lag:.0f} m ({L.lag / FT:.0f} ft) under its line going up, and {L.hang:.0f} m ({L.hang / FT:.0f} ft) over it coming down, in that wind{craft}")


def headline(rs: list[Restriction], missing: dict, s: dict, lowest: float = 0) -> str:
    bad, avoided = [r for r in rs if r.found["bad"]], [r for r in rs if r.found["what"] == "avoided"]
    if bad:
        return f"No clear way: {len(bad)} restriction{'s' if len(bad) > 1 else ''} can't be avoided"
    if missing:
        return f"Not cleared: {len(missing)} kind{'s' if len(missing) > 1 else ''} of restriction couldn't be checked"
    if s["over"] > 0:
        return f"Goes over 400 ft for {far(s['over'])}"
    if s["under"] > 0:
        return f"Dips under {lowest:.0f} m for {far(s['under'])}"
    return f"{len(avoided)} restriction{'s' if len(avoided) != 1 else ''} avoided" if avoided else "Nothing in the way"


MANY = {"Wilderness": "wilderness areas", "National park land": "pieces of national park land", "Tower, mast or high wire": "towers, masts or high wires"}


def by_kind(rs: list[Restriction]) -> str:
    """2 Class D airspace, 3 stadiums."""
    def some(k, n):
        k = k if n == 1 else MANY.get(k, k if k.endswith("airspace") else k + "s")
        return k if k.split()[0] in ("Class", "National") else k[0].lower() + k[1:]

    return ", ".join(f"{n} {some(k, n)}" for k, n in Counter(KINDS[r.kind].name for r in rs).items())


def passing(r: Restriction) -> list[str]:
    """What the list says of a power line or a tall thing: how much room the route has over it, where, and how its height is known."""
    f, wires = r.found, "it" if r.kind == "obstacle" else "they" if r.kind == "power-seen" else "its wires"
    out = [f"The {' and the '.join(f['ends'])} of the route is within {f['reach']:.0f} m of it: "
           + ("no place to take off or land" if f["bad"] else "look where its wires run before taking off or landing here")] if f["ends"] else []

    def room(m):
        return f"{abs(m):.0f} m ({abs(m) / FT:.0f} ft) {'over' if m >= 0 else 'UNDER'} the highest that {wires} could be"

    if "room" in f:
        out.append(f"Route passes {room(f['room'])}, {f['km']:.1f} km along" + (f": {f['need']:.0f} m is asked for" if f["what"] == "crossed" else ""))
        if f.get("saw"):
            out.append(f"It's {f['above']:.0f} m over the ground there, and a laser scan saw nothing within {f['reach'] - f['beside']:.0f} m of the line higher than {max(0, f['top'] - f['added']):.0f} m")
        elif shapely.get_dimensions(r.shape) == 1 and r.wire.span > 0:
            out.append(f"It's {f['above']:.0f} m over the ground there. No laser scan has looked at that place, so the wires are taken to be as high as {f['top']:.0f} m: "
                       f"as if on towers {r.wire.tall:.0f} m tall and up to {r.wire.span:,.0f} m apart")
        else:
            out.append(f"It's {f['above']:.0f} m over the ground there" + (f", and {wires} at most {f['top']:.0f} m" if f["top"] > 1 else ""))
        if f.get("times", 0) > 1:
            out.append(f"It crosses {f['times']} times, and that is where it has least room")
    elif f["metres"]:
        out.append(f"Route passes {far(f['metres'])} from it")
    if f.get("along", 0) > 0 and not f["allowed"]:
        out.append(f"The route is within {f['within']:.0f} m of it for {far(f['along'])}")
    if f["what"] == "avoided" and "free" in f:
        out.append(f"With no rules it would pass {room(f['free'])}")
    if f["allowed"]:
        out.append("You said it's allowed, so the route takes no notice of it")
    return out


def scanned(p: Planner, under: dict | None, way: Way | None = None, rs: list[Restriction] = ()) -> str:
    """What the laser scans add, as a section of the page: when they were flown, how much of the route they looked at, the least
    room over anything they saw, the tall things under the route that no map explains, and the fires since that the route crosses."""
    if under is None:
        return ""
    L = p.limits
    if not under["looked"]:
        return ('<section><h2>What a laser scan would add</h2><p>No government laser scan covers this route, or none could be read. So every power line is taken as high as it '
                'could be, trees and buildings aren\'t known, and a line that no map shows can\'t be found.</p></section>')

    def days(a, b):
        return f"{a:%B %Y}" if (a.year, a.month) == (b.year, b.month) else f"{a:%B} to {b:%B %Y}" if a.year == b.year else f"{a:%B %Y} to {b:%B %Y}"

    when = "; ".join(f"USGS scan {escape(n)}, flown {days(*d)}" for n, d in under["days"].items()) or "date not recorded"
    out = (f'<section><h2>What the laser scans saw</h2><p>The government\'s laser scans of the ground ({when}) looked at {under["looked"] * 100:.0f}% of this route. '
           f'The route stays at least {L.clear:.0f} m above everything they saw within {L.beside:.0f} m to each side, trees and unmapped wires included: '
           f'the least is {under["room"]:.0f} m ({under["room"] / FT:.0f} ft), {under["km"]:.1f} km along. A line put up since the scan isn\'t in it. {escape(HIGHEST.format(added=p.seen.loose + SLACK))}</p>')
    if under["things"]:
        rows = "".join(f'<li>{t["tall"]:.0f} m ({t["tall"] / FT:.0f} ft) tall, {t["km"]:.1f} km along, {t["room"]:.0f} m under the route. '
                       f'<a href="https://www.google.com/maps/@?api=1&map_action=map&center={t["at"][0]:.5f},{t["at"][1]:.5f}&zoom=19&basemap=satellite" target="_blank" rel="noopener">See it from above</a></li>'
                       for t in under["things"])
        out += (f'<p>The tallest things standing under the route that no map explains. Most will be big trees, but a wire that no map has would show up here too, so each is worth a look:</p>'
                f'<ul class="things">{rows}</ul>')
    else:
        out += f"<p>Nothing under the route stands more than {TALL:.0f} m tall that the maps don't explain.</p>"
    burned = [r for r in rs if r.kind == "burned" and r.found["what"] == "noted"]
    if burned:
        fires = " and ".join("the " + escape(r.name.replace(",", " of")) + f" burned along {far(r.found['inside'])} of the route (number {r.n} on the map)" for r in burned)
        out += (f"<p><b>Burned since.</b> {fires[0].upper() + fires[1:]}, after the scan was flown. Trees there are likely lower than the scan has them, which errs the safe way. "
                "Power lines that burned will have been built again, perhaps on taller poles or another way, and those the scan can't show: that stretch needs a look "
                "before the heights here are trusted.</p>")
    got = p.sought
    if got is not None and got.points:
        new = sum(r.kind == "power-seen" for r in p.restrictions)
        thin = " That is too few to show small wires: a wire is hit by about one point in fifteen of those round it." if got.dense < 4 else ""
        out += (f'<p>The scans were also searched for the wires themselves, over {got.looked.area / 1e6:.1f} km² round the two ends{" and along the route" if got.looked.area > 2.5 * math.pi * ENDS ** 2 else ""}, '
                f'where they have {got.dense:.0f} points to the square metre.{thin} A wire shows as points hanging in clear air, in a long straight line. '
                f'{len(p.lines)} lines of wires were found, {sum(line.length for line in p.lines) / 1000:.1f} km in all, and {"none of them is" if not new else "one of them is" if new == 1 else f"{new} of them are"} on no map'
                f'{": drawn dotted, and listed as wires on no map" if new else ""}. Wires among trees and over roofs are often missed, so this finds lines, not every wire.</p>')
        doubts = p.doubtful(way) if way is not None else []
        if doubts:
            rows = "".join(f'<li>{t["metres"]:.0f} m long, {t["low"]:.0f} to {t["high"]:.0f} m over the ground, {t["km"]:.1f} km along'
                           + (f', {far(t["away"])} from the route' if t["away"] >= 1 else ", under the route") + ". "
                           f'<a href="https://www.google.com/maps/@?api=1&map_action=map&center={t["at"][0]:.5f},{t["at"][1]:.5f}&zoom=19&basemap=satellite" target="_blank" rel="noopener">See it from above</a></li>'
                           for t in doubts)
            out += (f'<p>{"One more row" if len(doubts) == 1 else f"{len(doubts)} more rows"} of points could be a single wire, or the tips of trees in a row, which look the same from the side. '
                    f'Not listed as wires, but the route is kept as far over {"it" if len(doubts) == 1 else "them"} as over anything else the scans saw:</p><ul class="things">{rows}</ul>')
    return out + "</section>"


def page(title: str, p: Planner, way: Way, freely: Way, rs: list[Restriction], missing: dict[str, str], undrawn: tuple[list[str], list[str]] | None, at: datetime, ends=("Start", "End"), when: str = "") -> str:
    under = p.under(way)
    w, h = p.x[-1] - p.x[0], p.y[-1] - p.y[0]
    k = ACROSS / w
    tall = h * k

    def to(x, y):
        return (x - p.x[0]) * k, (p.y[-1] - y) * k

    frame = rectangle(p.x[0], p.y[0], p.x[-1], p.y[-1])
    of = {id(r): g for r, g in zip(p.restrictions, p.shapes)}
    seen = sorted(((r, of[id(r)].intersection(frame).simplify(0.5 / k)) for r in rs if r.rule != ABOVE), key=lambda x: -x[1].area)
    seen = [(r, g) for r, g in seen if not g.is_empty]
    drawn = "".join(f'<path class="r {KINDS[r.kind].group} {r.found["what"]}" data-n="{r.n}" data-g="{KINDS[r.kind].group}" d="{_path(g, to)}"/>' for r, g in seen)
    by_n = sorted(seen, key=lambda x: x[0].n)
    spots = _spots([g for _, g in by_n], to, tall)
    # power lines and tall things: every one is drawn, and those on the list carry a number, near where the route passes
    listed, hung, lone = {id(r) for r in rs if r.rule == ABOVE}, "", []
    for r, g in zip(p.restrictions, p.shapes):
        g = g.intersection(frame) if r.rule == ABOVE else None
        if g is None or g.is_empty:
            continue
        on = id(r) in listed
        tag = f'class="w wires {r.kind} {r.found["what"] if on else "far"}" data-g="wires"' + (f' data-n="{r.n}"' if on else "")
        if shapely.get_dimensions(g) == 1:
            hung += f'<path {tag} d="{_path(g.simplify(0.5 / k), to)}"/>'
        elif on or r.kind == "obstacle":  # poles with no line are too many to draw, unless the route passes them
            for x, y in (to(*q) for q in shapely.get_coordinates(g.intersection(way.line.buffer(600)) if r.kind != "obstacle" else g)):
                hung += f'<path {tag} d="M{x:.1f} {y - 5:.1f}l4.5 8h-9z"/>' if r.kind == "obstacle" else f'<circle {tag} cx="{x:.1f}" cy="{y:.1f}" r="1.8"/>'
        if on:
            f = r.found
            near = nearest_points(g, Point(*p.flat.to(f["at"][1], f["at"][0])) if "at" in f else way.line)[0]
            along = [g.interpolate(g.project(near) + d / k) for d in (22, -22, 44, -44, 0)] if shapely.get_dimensions(g) == 1 else [Point(near.x + a / k, near.y + b / k) for a, b in ((0, 14), (14, 0), (-14, 0), (0, -14))]
            tries = [(min(max(x, 14), ACROSS - 14), min(max(y, 14), tall - 14)) for x, y in (to(q.x, q.y) for q in along)]
            spots.append(max(tries, key=lambda t: min([math.hypot(t[0] - o[0], t[1] - o[1]) for o in spots] + [26.0])))
            lone.append(r)
    numbers = "".join(f'<g class="num {KINDS[r.kind].group}" data-n="{r.n}" data-g="{KINDS[r.kind].group}" transform="translate({x:.1f} {y:.1f})"><rect x="{-6 - 4 * len(str(r.n))}" y="-10" width="{12 + 8 * len(str(r.n))}" height="20" rx="10"/><text y="5">{r.n}</text></g>'
                      for r, (x, y) in zip([r for r, _ in by_n] + lone, spots))

    def line(way):
        return "M" + "L".join("{:.1f} {:.1f}".format(*to(*q[:2])) for q in way.xyz)

    def dot(q, name):
        x, y = to(*q[:2])
        side = "end" if x > ACROSS * 0.75 else "start"
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" class="dot"/><text class="place" x="{x + (-13 if side == "end" else 13):.1f}" y="{y + 5:.1f}" text-anchor="{side}">{escape(name)}</text>'

    bar = next(v for v in (50, 20, 10, 5, 2, 1) if v * 1000 * k < 260)
    scale = f'<g transform="translate(20 {tall - 22:.0f})"><path d="M0 -6V0H{bar * 1000 * k:.1f}V-6" class="scale"/><text x="{bar * 1000 * k / 2:.1f}" y="-8" text-anchor="middle">{bar} km</text></g>'
    used = [g for g in GROUPS if any(KINDS[r.kind].group == g for r, _ in seen) or g == "wires" and hung]
    legend = "".join(f'<label class="{g}"><input type="checkbox" id="show-{g}" data-g="{g}" checked><i></i>{GROUPS[g][0]}</label>' for g in used)

    def item(r):
        kind, f = KINDS[r.kind], r.found
        name = "" if r.name.lower() == kind.name.lower() else r.name
        if r.rule == ABOVE:
            above = f' <a href="https://www.google.com/maps/@?api=1&map_action=map&center={f["at"][0]:.5f},{f["at"][1]:.5f}&zoom=18&basemap=satellite" target="_blank" rel="noopener">See the place from above</a>.' if "at" in f else ""
            return (f'<li data-n="{r.n}" class="{kind.group}{" bad" if f["bad"] else ""}" tabindex="0"><b class="n">{r.n}</b><div><h3>{escape(kind.name)}{": " + escape(name) if name else ""}</h3>'
                    f'<p>{escape(". ".join(x[0].upper() + x[1:].rstrip(".") for x in [*passing(r), r.note[:260]] if x))}.{above}</p></div></li>')
        where = (f"{far(f['inside'])} of the route is inside" + (", which you said is allowed" if f["allowed"] else "") if f["inside"] and f["what"] in ("crossed", "noted", "quiet")
                 else f"Route passes {far(f['metres'])} {'from' if r.point else 'outside'} it" if f["metres"] else "")
        bits = [where, heights(r), times(r), f.get("approval", ""), r.note[:260]]
        if f["ends"]:
            bits.insert(0, f"The {' and the '.join(f['ends'])} of the route is in it, where drones may not take off or land")
        return (f'<li data-n="{r.n}" class="{kind.group}{" bad" if f["bad"] else ""}" tabindex="0"><b class="n">{r.n}</b><div><h3>{escape(kind.name)}{": " + escape(name) if name else ""}</h3>'
                f'<p>{escape(". ".join(x[0].upper() + x[1:].rstrip(".") for x in bits if x))}.</p></div></li>')

    lists = ""
    for what in SAID:
        those = [r for r in rs if r.found["what"] == what]
        if those:
            many = len(those) > 12 and what in ("beside", "height")
            kinds = by_kind(those)
            body = f"<p>{SAID_WHY[what]}{' ' + escape(kinds[0].upper() + kinds[1:]) + '.' if what in ('avoided', 'crossed', 'over') and len(those) > 1 else ''}</p><ol>{''.join(map(item, those))}</ol>"
            lists += f'<section><h2>{SAID[what]} ({len(those)})</h2>' + (f"<details><summary>Show all {len(those)}</summary>{body}</details>" if many else body) + "</section>"
    kinds = "".join(f'<li class="{KINDS[x].group}"><i></i><b>{KINDS[x].name}.</b> {escape(KINDS[x].why)}</li>' for x in KINDS if any(r.kind == x for r in rs))
    s = summary(p, way)
    wired = any(r.rule == ABOVE for r in p.restrictions)
    warn = "".join(f"<li>Couldn't read {escape(n)} ({escape(e[:90])}). The route may go through some.</li>" for n, e in missing.items())
    if undrawn is None:
        warn += "<li>Couldn't check whether the FAA lists temporary restrictions that have no shape on its map.</li>"
    elif undrawn[0]:
        warn += f"<li>The FAA lists temporary restrictions in this state that it doesn't draw, so they aren't on this map. Read them:<ul>{''.join(f'<li>{escape(t)}</li>' for t in undrawn[0])}</ul></li>"
    L = p.limits
    if s["over"] > 0:
        warn += (f"<li>{far(s['over'])} of the route is over 400 ft above the ground, by up to {s['highest'] - LEGAL:.0f} m ({(s['highest'] - LEGAL) / FT:.0f} ft). "
                 f"{'The ground is too steep there, or trees or wires stand too high,' if wired or under else 'The ground is too steep there'} for these limits.</li>")
    if s["under"] > 0:
        warn += f"<li>{far(s['under'])} of the route is under the {L.lowest:.0f} m ({L.lowest / FT:.0f} ft) asked for: down to {s['lowest']:.0f} m ({s['lowest'] / FT:.0f} ft) above the ground.</li>"
    if s["steepest"] > L.steepest * 1.02:
        warn += f"<li>The route is as steep as {s['steepest'] * 100:.1f}%, and {L.steepest * 100:.1f}% was asked for.</li>"
    if L.turn > 0 and s["tightest"] < 0.9 * L.turn:
        warn += f"<li>The tightest turn has a radius of {s['tightest']:.0f} m, and {L.turn:.0f} m was asked for.</li>"
    if s["wind"] < L.meant - 0.5:
        warn += f"<li>The route is {windy(s['wind'])}, where {max(0, L.meant):.0f} m/s was planned for.</li>"
    low, high = L.ends
    for name, above in ((ends[0], s["starts"]), (ends[1], s["stops"])):
        if not low - 1 <= above <= high + 1:
            warn += (f"<li>The route {'starts' if name == ends[0] else 'stops'} {above:.0f} m ({above / FT:.0f} ft) above {escape(name)}, and {low:.0f} to {high:.0f} m was asked for: "
                     f"{'something stands too high near there, or the ground is too steep' if above > high else 'it would be over 400 ft a little further on'}.</li>")
    country = ""
    if undrawn and undrawn[1]:
        country = f'<h2>For the whole country</h2><p class="sub">The FAA lists {"1 standing notice that applies across the US and has" if len(undrawn[1]) == 1 else f"{len(undrawn[1])} standing notices that apply across the US and have"} no shape. This planner can\'t read what they say: <a href="https://tfr.faa.gov/">look them up by number</a>.</p><details><summary>Show their numbers</summary><p>{escape("; ".join(undrawn[1]))}</p></details>'
    data = json.dumps({"s": [round(float(v)) for v in way.s[::2]], "z": [round(float(v)) for v in way.at[::2, 2]], "g": [round(float(v)) for v in way.ground[::2]],
                       "t": [None if not np.isfinite(v) else round(float(v)) for v in under["top"][::2]] if under else [], "b": round(L.beside),
                       "xy": [[round(float(v), 1) for v in to(*q[:2])] for q in way.at[::2]]}, separators=(",", ":"))
    more, charts = s["km"] - freely.s[-1] / 1000, profile(p, way, rs, under)
    differs = not p.same(way, freely)
    colour = "".join(f".{g}{{--c:{c}}}" for g, (_, c) in GROUPS.items())
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>
<meta name="claude:search" content="A drone flight route drawn on a relief map, with every airspace and land restriction near it numbered on the map and explained in a list: which were avoided, which are nearby, and which are above or below. Airspace map, no-fly zone planner.">
<style>
:root{{color-scheme:light dark;--bg:light-dark(#fff,#15181b);--ink:light-dark(#15191d,#eceff1);--soft:light-dark(#56616b,#a5b0b9);--rule:light-dark(#d5dade,#363d44);--soil:light-dark(#b9b2a6,#5a554c);--band:light-dark(#dbe9f6,#25384a);--way:light-dark(#15191d,#fff)}}
:root[data-theme=light]{{color-scheme:light}}:root[data-theme=dark]{{color-scheme:dark}}
{colour}.tfr,.stadium,.airport,.land{{--k:#111}}
*{{box-sizing:border-box;min-width:0}}body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif;overflow-x:clip}}
main{{max-width:1240px;margin:auto;padding:24px 16px 60px}}h1{{font-size:clamp(28px,5vw,42px);line-height:1.08;margin:0 0 6px;text-wrap:balance}}h2{{font-size:21px;margin:30px 0 4px}}h3{{font-size:16px;margin:0}}
p{{margin:2px 0;max-width:75ch}}.sub,section>p,details>p,li p{{color:var(--soft)}}.top{{display:grid;gap:22px;grid-template-columns:minmax(0,1.5fr) minmax(0,1fr);align-items:start;margin-top:16px}}
.map{{position:sticky;top:12px}}svg{{display:block;width:100%;height:auto}}#map{{border-radius:6px;background:#ddd}}#map text{{font:600 15px system-ui,sans-serif;fill:#111}}
.r{{fill:var(--c);fill-opacity:.2;stroke:var(--c);stroke-width:2;vector-effect:non-scaling-stroke}}.r.height,.r.quiet{{fill-opacity:.05;stroke-dasharray:7 5;stroke-width:1.5}}.r.notice{{fill-opacity:.05;stroke-dasharray:2 5}}.r.on{{fill-opacity:.5;stroke-width:4}}
.r.stadium{{fill:url(#hatch);fill-opacity:.6}}.w{{fill:none;stroke:var(--c);stroke-width:2.4;stroke-linejoin:round;vector-effect:non-scaling-stroke}}.w.power-low{{stroke-width:1.6}}.w.power-minor{{stroke-width:1.2;stroke-dasharray:4 3}}.w.power-seen{{stroke-width:2;stroke-dasharray:1.5 3;stroke-linecap:round}}
.w.far{{opacity:.6}}.w.obstacle,circle.w{{fill:var(--c);stroke:#fff;stroke-width:1;stroke-dasharray:none}}.w.on{{stroke-width:5;opacity:1}}.w.obstacle.on,circle.w.on{{stroke:#111;stroke-width:2}}.num rect{{fill:var(--c);stroke:#fff;stroke-width:1.5}}#map .num text{{fill:var(--k,#fff);font-size:13px;text-anchor:middle}}.num{{cursor:pointer}}
.case{{fill:none;stroke:#fff;stroke-width:8;stroke-linejoin:round}}.go{{fill:none;stroke:#111;stroke-width:4;stroke-linejoin:round}}.free{{fill:none;stroke:#111;stroke-width:2;stroke-dasharray:3 6}}
.dot{{fill:#111;stroke:#fff;stroke-width:3}}#map .place,#map .scale+text{{paint-order:stroke;stroke:#fff;stroke-width:4px}}.scale{{fill:none;stroke:#111;stroke-width:2}}
.legend{{display:flex;flex-wrap:wrap;gap:2px 16px;font-size:14px;margin-top:6px}}.legend label,.legend span{{display:flex;align-items:center;gap:6px;min-height:32px}}.legend i,.kinds i{{width:14px;height:14px;border:2px solid var(--c);background:color-mix(in srgb,var(--c) 25%,transparent);border-radius:3px;flex:none}}.legend .l{{width:26px;border-top:4px solid var(--way)}}.legend .d{{width:26px;border-top:2px dashed var(--way)}}
ol,.kinds{{list-style:none;margin:8px 0;padding:0}}ol li{{display:flex;gap:10px;padding:9px 6px;border-top:1px solid var(--rule);cursor:pointer}}ol li:hover,ol li:focus,ol li.on{{background:color-mix(in srgb,var(--c) 14%,transparent);outline:0}}
.legend .stadium i,.kinds .stadium i{{background:repeating-linear-gradient(45deg,var(--c) 0 2px,transparent 2px 5px)}}
.n{{background:var(--c);color:var(--k,#fff);border-radius:11px;font-size:13px;min-width:26px;height:22px;text-align:center;line-height:22px;padding:0 5px;margin-top:1px}}li p{{font-size:14px;overflow-wrap:anywhere}}.bad h3::after{{content:" (breaks a rule)";color:light-dark(#b00020,#ff8a8a)}}
.warn{{border:2px solid light-dark(#b00020,#ff8a8a);border-radius:6px;padding:10px 14px;margin-top:14px}}.warn ul{{margin:4px 0;padding-left:20px}}summary{{cursor:pointer;min-height:36px}}
.along text{{font:13px system-ui,sans-serif;fill:var(--soft)}}.grid{{stroke:var(--rule)}}.soil{{fill:var(--soil)}}.band{{fill:var(--band)}}.flown{{fill:none;stroke:var(--way);stroke-width:2}}.hair{{stroke:var(--soft)}}
.law{{stroke:var(--soft);stroke-dasharray:5 4}}.saw{{fill:none;stroke:light-dark(#4d6b3c,#a9c796);stroke-width:1}}.things{{margin:6px 0;padding-left:20px;font-size:14px;color:var(--soft)}}.stood{{fill:none;stroke:light-dark(#882255,#e3a1bf);stroke-width:2}}.wrong{{fill:none;stroke:light-dark(#b00020,#ff8a8a);stroke-width:4;stroke-linecap:round}}#here{{fill:#fff;stroke:#111;stroke-width:3;visibility:hidden}}
.kinds li{{font-size:14px;margin:5px 0;color:var(--soft)}}.kinds b{{color:var(--ink)}}.kinds i{{display:inline-block;vertical-align:-2px;margin-right:6px}}
@media(max-width:820px){{.top{{grid-template-columns:minmax(0,1fr)}}.map{{position:static}}#map text{{font-size:24px}}#map .num{{scale:1.5}}.along text{{font-size:20px}}}}
</style></head><body><main>
<h1>{escape(headline(rs, missing, s, L.lowest))}</h1>
<p class="sub">{escape(title)}. {s["km"]:.1f} km ({s["km"] / 1.609344:.1f} mi){f", {more:.1f} km longer than with no rules" if more >= 0.1 else ""}, {s["lowest"]:.0f} to {s["highest"]:.0f} m ({s["lowest"] / FT:.0f} to {s["highest"] / FT:.0f} ft) above the ground, {s["climb"]:,.0f} m ({s["climb"] / FT:,.0f} ft) of climb{f", turns no tighter than {s['tightest']:.0f} m" if L.turn > 0 and s["tightest"] < 1e5 else ""}. {escape(when)}Restrictions read <time datetime="{at:%Y-%m-%dT%H:%M:%SZ}">{at:%b %d, %Y, %H:%M} UTC</time>.</p>
{f'<div class="warn"><b>Not everything could be checked, or something is wrong</b><ul>{warn}</ul></div>' if warn else ""}
<div class="top"><div class="map"><svg id="map" viewBox="0 0 {ACROSS} {tall:.0f}" role="img" aria-label="Map of the route and restrictions">
<defs><pattern id="hatch" width="9" height="9" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><path d="M1.5 0V9" stroke="{GROUPS["stadium"][1]}" stroke-width="3"/></pattern></defs>
<image href="data:image/jpeg;base64,{shade(p)}" width="{ACROSS}" height="{tall:.0f}" preserveAspectRatio="none"/>{drawn}{hung}
{f'<path class="free" d="{line(freely)}"/>' if differs else ""}<path class="case" d="{line(way)}"/><path class="go" d="{line(way)}"/>{dot(way.xyz[0], ends[0])}{dot(way.xyz[-1], ends[1])}{numbers}<circle id="here" r="8"/>{scale}</svg>
<div class="legend"><span><i class="l" style="height:0;border-width:4px 0 0;background:none"></i>Route</span>{'<span><i class="d" style="height:0;border-width:2px 0 0;border-style:dashed;background:none"></i>With no rules</span>' if differs else ""}{legend}</div>
<h2>Height along the way</h2><p class="sub" id="say">The pale band is where it may fly: {L.lowest:.0f} to {L.highest:.0f} m ({L.lowest / FT:.0f} to {L.highest / FT:.0f} ft) above the ground. First above the sea, then above the ground{", with what's outside the band in red" if s["over"] + s["under"] > 0 else ""}.{" The marks are the power lines and tall things under the route." if any(r.found.get("top", 0) > 1 for r in rs) else ""}{f" The thin line is the highest thing that a laser scan saw within {L.beside:.0f} m of the route: trees, wires, the hillside." if under and under["looked"] else ""}</p>{charts[0]}{charts[1]}
<p class="sub">Planned to stay {L.lowest:.0f} to {L.highest:.0f} m above the ground and at least {L.clear:.0f} m above the highest ground within {L.beside:.0f} m to each side, no steeper than {L.steepest * 100:.1f}%{f", with turns of {L.turn:.0f} m radius or wider" if L.turn > 0 else ""}{meant(L)}; starting and stopping {L.ends[0]:.0f} to {L.ends[1]:.0f} m above the two ends, and {L.margin:.0f} m outside closed areas{f". Over a high-voltage power line, at least {L.high:.0f} m above its wires, and {L.wires:.0f} m over smaller lines, towers and masts" if wired else ""}{f". And {L.clear:.0f} m above whatever else a laser scan saw standing within those {L.beside:.0f} m" if under and under["looked"] else ""}. Where it can't be both over its lowest height and under 400 ft, because the ground rises or falls faster than it can follow, it {"goes under its lowest height" if L.rather == "low" else "goes over 400 ft"}.{lagging(L, s["astray"], s["steady"], s["followed"])}</p></div>
<div>{lists or "<p>There are no restrictions on this map.</p>"}{scanned(p, under, way, rs)}</div></div>
<h2>What each kind means</h2><ul class="kinds">{kinds}</ul>
{country}
<p class="sub">A plan, not a clearance. Restrictions change by the hour, and some notices to pilots aren't in this data: look in a B4UFLY app right before flying. State parks, city rules, forest closure orders and private land aren't covered. Flying a drone out of sight, as a route this long would be, needs the FAA's permission in itself.</p>
{'<p class="sub">Power lines are those on OpenStreetMap (© OpenStreetMap contributors, through Overture Maps), on the federal HIFLD map and in the FAA obstacle file. Most small local lines are on none of them, and no map says how high any wire hangs. Wires on no map are those that a search of the laser scans found, which it makes only round the two ends unless asked for more. Where a laser scan has looked (USGS 3D Elevation Program), the heights here are what it saw, and elsewhere the highest that each could be.</p>' if wired else ""}
</main><script>{{
const all=(q,f)=>document.querySelectorAll(q).forEach(f),D={data};
const mark=(n,on)=>all(`[data-n="${{n}}"]`,e=>e.classList.toggle('on',on));
all('[data-n]',e=>{{const n=e.dataset.n;e.addEventListener('pointerenter',()=>mark(n,true));e.addEventListener('pointerleave',()=>mark(n,false));e.addEventListener('focus',()=>mark(n,true));e.addEventListener('blur',()=>mark(n,false))}});
all('.num',e=>e.addEventListener('click',()=>{{const li=document.querySelector(`li[data-n="${{e.dataset.n}}"]`);if(!li)return;const d=li.closest('details');if(d)d.open=true;li.scrollIntoView({{block:'center'}});li.focus({{preventScroll:true}})}}));
all('time',e=>{{const d=new Date(e.dateTime);if(!isNaN(d))e.textContent=d.toLocaleString([],{{dateStyle:'medium',timeStyle:'short'}})}});
all('input[data-g]',e=>{{const f=()=>all(`#map [data-g="${{e.dataset.g}}"]`,x=>x.style.display=e.checked?'':'none');e.addEventListener('change',f);f()}});
const say=document.getElementById('say'),was=say.textContent,here=document.getElementById('here'),end=D.s[D.s.length-1];
all('svg.along',v=>{{v.addEventListener('pointermove',e=>{{const b=v.getBoundingClientRect(),x=(e.clientX-b.left)/b.width*1000,t=(x-62)/928;if(t<0||t>1)return;
let i=0,j=D.s.length-1;while(j-i>1){{const m=i+j>>1;D.s[m]<t*end?i=m:j=m}}const h=D.z[i]-D.g[i];
all('svg.along .hair',q=>q.setAttribute('d',`M${{x}} 14V${{q.dataset.to}}`));here.setAttribute('cx',D.xy[i][0]);here.setAttribute('cy',D.xy[i][1]);here.style.visibility='visible';
const u=D.t[i];say.textContent=`${{(D.s[i]/1000).toFixed(1)}} km along: ${{h}} m (${{Math.round(h/.3048)}} ft) above the ground, ${{D.z[i].toLocaleString()}} m above the sea`+(u==null?'':`, ${{D.z[i]-u}} m over the highest thing a scan saw within ${{D.b}} m`)}});
v.addEventListener('pointerleave',()=>{{all('svg.along .hair',q=>q.removeAttribute('d'));here.style.visibility='hidden';say.textContent=was}})}});
}}</script></body></html>
"""
