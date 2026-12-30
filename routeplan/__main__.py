"""Plans a flight round restricted airspace, and draws and lists what it kept out of.

    python3 -m routeplan 34.206,-118.130 34.342,-118.009 --title "Foothills to Horse Flats"

Writes to out/route: a page (map, heights, list), and the route as GeoJSON, as a CSV of lat, lon and metres above the sea, and as a
waypoint file for ArduPilot's ground stations. Restrictions change, so an old route can be looked at again without planning anew:
--check out/route/route.geojson (or a CSV like the one written).

Power lines, towers and masts are restrictions too: the route goes over them with room. How high their wires hang, and what else
stands under the route, comes from the government's laser scans, which are fetched the first time (about 0.6 GB for a 30 km
route, kept in out/scan) and read from the disk after that. --no-scan plans without them, with every line as high as it could be.

Ends with 1 if the route breaks a rule or a limit, or anything couldn't be checked or has to be read by a person.
Rules, sources and limits: docs/planner.md
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tomllib
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from . import feeds, lines, scan, wires
from .ground import Ground
from .page import far, headline, lagging, page, windy
from .server import layers
from .plan import CELL, EASED, G, WIND, Limits, Planner, Way, around, summary


def place(s: str) -> tuple[float, float]:
    a, b = map(float, s.split(","))
    if not (-90 <= a <= 90 and -180 <= b <= 180):
        raise ValueError(s)
    return a, b


def moment(s: str) -> datetime:
    """A time as 2026-12-30T09:00: by this computer's clock, unless it ends with an offset such as -08:00."""
    return datetime.fromisoformat(s).astimezone()


def aircraft(path: Path, ap: argparse.ArgumentParser) -> dict:
    """An aircraft's settings from a TOML file: the names of this program's settings, with - or _ ("over-wires" or "over_wires")."""
    known = {a.dest: a for a in ap._actions if a.option_strings and a.dest not in ("help", "aircraft", "check", "out", "title", "names", "allow", "when", "hours", "room")}
    out = {}
    for k, v in tomllib.loads(path.read_text()).items():
        dest = k.replace("-", "_")
        if dest in ("name", "notes"):
            continue
        if dest not in known:
            raise ValueError(f"no setting called {k}. There are: {', '.join(sorted(d.replace('_', '-') for d in known))}")
        if isinstance(v, bool) != isinstance(known[dest].default, bool) or isinstance(v, str) != isinstance(known[dest].default if known[dest].default is not None else 0.0, str):
            raise ValueError(f"{k} = {v!r} isn't the kind of value that --{k.replace('_', '-')} takes")
        out[dest] = tuple(v) if isinstance(v, list) else v
    return out


def old(path: Path) -> tuple[np.ndarray, str]:
    """A route from before, as longitude, latitude and metres above the sea: a route.geojson, or a CSV of lat, lon and metres."""
    if path.suffix == ".csv":
        rows = [line.split(",") for line in path.read_text().splitlines()[1:] if line.strip()]
        return np.array([[float(r[1]), float(r[0]), float(r[2])] for r in rows]), path.stem
    route = json.loads(path.read_text())["features"][0]
    return np.array(route["geometry"]["coordinates"]), route["properties"]["title"]


def geojson(p: Planner, w: Way, rs, at: datetime, title: str) -> dict:
    lng, lat = p.flat.back(w.xyz[:, 0], w.xyz[:, 1])
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": {"type": "LineString", "coordinates": [[round(float(a), 6), round(float(b), 6), round(float(z), 1)] for a, b, z in zip(lng, lat, w.xyz[:, 2])]},
         "properties": {"title": title, "checked": at.isoformat(), "heights": "metres above mean sea level"}},
        *({"type": "Feature", "geometry": r.shape.__geo_interface__, "properties": {"n": r.n, "kind": feeds.KINDS[r.kind].name, "name": r.name, "outcome": r.found["what"], "metres_from_route": r.found["metres"], "note": r.note}} for r in rs)]}


def table(p: Planner, w: Way) -> str:
    """Each corner, with turns already rounded: a point every 8 degrees."""
    lng, lat = p.flat.back(w.xyz[:, 0], w.xyz[:, 1])
    return "lat,lon,alt_m\n" + "".join(f"{a:.6f},{b:.6f},{z:.1f}\n" for a, b, z in zip(lat, lng, w.xyz[:, 2]))


def waypoints(p: Planner, w: Way) -> str:
    """QGC WPL 110: places to fly through, at heights above the sea. The first line is home, on the ground. No take-off or landing."""
    lng, lat = p.flat.back(w.xyz[:, 0], w.xyz[:, 1])
    z = np.concatenate([w.ground[:1], w.xyz[:, 2]])
    return "QGC WPL 110\n" + "".join(f"{i}\t{int(i == 0)}\t0\t16\t0\t0\t0\t0\t{lat[max(0, i - 1)]:.7f}\t{lng[max(0, i - 1)]:.7f}\t{h:.1f}\t1\n" for i, h in enumerate(z))


def parser() -> argparse.ArgumentParser:
    """Every setting, with its default and what it means. The server's form is made from this (server/app.py)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("places", nargs="*", type=place, metavar="lat,lng", help="start and end")
    ap.add_argument("--check", type=Path, help="a route from before: say what's in its way now, without planning again")
    ap.add_argument("--title", default="")
    ap.add_argument("--names", nargs=2, default=("Start", "End"), help="what to call the two ends on the map")
    ap.add_argument("--allow", nargs="*", default=[], metavar="NAME", help=f"what you have permission for, or know isn't in use: the start of a name on the list, such as \"Rose Bowl\", "
                    f"or a whole kind: {', '.join(k for k, v in feeds.KINDS.items() if v.rule != feeds.NOTE)}")
    ap.add_argument("--when", type=moment, help="when the flight starts, such as 2026-12-30T09:00. Restrictions whose notices say they aren't in force then are left alone. "
                    "Without it, every restriction listed counts, whatever its dates")
    ap.add_argument("--hours", type=float, default=3, help="how long after --when it may still be flying (%(default)g)")
    d = Limits()
    ap.add_argument("--aircraft", type=Path, metavar="FILE.toml", help="the aircraft's settings: any of the settings below by name, as in aircraft/*.toml. What is given here as well wins. Without a file the settings are those of aircraft/vtol-fixed-wing.toml")
    ap.add_argument("--lowest", type=float, default=d.lowest, help="metres above the ground that the route keeps (%(default)g)")
    ap.add_argument("--highest", type=float, default=d.highest, help="metres above the ground (%(default)g; 400 ft is 122)")
    ap.add_argument("--arrive", type=float, nargs=2, default=d.arrive, metavar=("LOW", "HIGH"), help="metres above each end that the route starts and stops between (%(default)s: an aircraft that goes "
                    "from wings to rotors there needs room for that, and comes down on its rotors from there)")
    ap.add_argument("--straight", type=float, default=d.straight, help="metres from each end within which the route doesn't turn if it can help it (%(default)g: for an aircraft that gets onto its "
                    "wings along the first of them and needs the last to stop. 0 for a multirotor)")
    ap.add_argument("--wind", type=float, default=WIND, help="metres a second at 10 m above the ground, as forecasts give it: the strongest wind, from any side, that the route has to be flyable in "
                    "(%(default)g). Wind behind an aircraft makes it faster over the ground, so it needs wider turns and climbs less steeply: both are worked out from this and the three below")
    ap.add_argument("--airspeed", type=float, default=d.airspeed, help="metres a second through the air in cruise, at the heights flown (%(default)g)")
    ap.add_argument("--bank", type=float, default=d.bank, help="degrees of bank that its turns may need (%(default)g: leave some of what its autopilot allows for getting back to its line)")
    ap.add_argument("--rate", type=float, default=d.rate, help="metres a second that the route may count on it climbing (%(default)g). Take about half a metre a second less than the most "
                    "that its autopilot may ask for: asked for all of that, ArduPlane settled about that much short of it in simulation")
    ap.add_argument("--sink", type=float, default=d.sink, help="metres a second that it comes down with its motors idle (%(default)g)")
    ap.add_argument("--delay", type=float, default=d.delay, help="seconds that its autopilot's height trails the line it is given (%(default)g: ArduPlane's TECS_HDEM_TCONST. 0 if it has none). The route "
                    "isn't planned differently for it: the page says where that leaves the aircraft, and its room over the ground, trees and wires has to cover it")
    ap.add_argument("--lag", type=float, default=d.lag, help="metres that it may fall under its line on a climb with that wind behind it (%(default)g). The route may be steeper than "
                    "the aircraft can then climb for as long as that takes. 0: nowhere steeper, which in steep country can mean a much longer way round")
    ap.add_argument("--hang", type=float, default=d.hang, help="metres that it may still be over its line coming down, with that wind behind it (%(default)g)")
    ap.add_argument("--rather", choices=("low", "high"), default=d.rather, help="where the route can't be both over its lowest height and under 400 ft, which is where the ground rises or falls "
                    "faster than it can follow: low keeps the law and passes the high ground under its lowest height, high keeps its lowest height and is over 400 ft beside it (%(default)s)")
    ap.add_argument("--short", action="store_true", help="where that wind would send the route a long way round to keep its climbs gentle, take the short way anyway, "
                    "with its climbs started early and more of it outside its heights. Without this the cheaper of the two is kept, as the search counts cost")
    ap.add_argument("--steepest", type=float, help="metres up or down per metre along that it holds in still air, in place of --rate and --sink")
    ap.add_argument("--turn", type=float, help="metres: the radius of its tightest turn in still air, in place of --bank. 0 for an aircraft that can turn on the spot")
    ap.add_argument("--clear", type=float, default=d.clear, help="metres above the highest ground, and above whatever a laser scan saw standing, within --beside metres to any side. It's never given up (%(default)g)")
    ap.add_argument("--beside", type=float, default=d.beside, help="metres to each side of the route that have to be clear (%(default)g)")
    ap.add_argument("--over-wires", type=float, default=d.wires, help="metres above the wires of a power line under 100 kV, and above towers and masts (%(default)g)")
    ap.add_argument("--over-high", type=float, default=d.high, help="metres above the wires of a high-voltage line (%(default)g)")
    ap.add_argument("--longest-span", type=float, default=d.span, help="metres: where no laser scan has looked, the route stays --over-wires above the highest that a wire on no map could hang, taking no such wire to span further than this between its supports (%(default)g), nor from supports taller than --tallest-pole. On flat ground that is the pole's height, and over a canyon the pole's height above the line from rim to rim. Lines with longer spans are the big ones, which the maps have. 0: no such rule")
    ap.add_argument("--tallest-pole", type=float, default=d.pole, help="metres (%(default)g)")
    ap.add_argument("--structures", action="store_true", help="count the law's room over structures (14 CFR 107.51(b)): within 400 ft of a pole, tower or mast that a map has and a laser scan saw standing there, the route may be up to 400 ft over its top. The route isn't sought differently for it")
    ap.add_argument("--find-wires", choices=("ends", "route", "no"), default="ends", help="search the laser scans for wires that no map has: within 600 m of the two ends (ends, the default), "
                    "along the whole route as well, which takes about 20 s for each square kilometre (route), or not at all (no)")
    ap.add_argument("--no-scan", action="store_true", help="don't read the laser scans: every power line is then taken as high as it could be, and trees aren't known")
    ap.add_argument("--margin", type=float, default=d.margin, help="metres to stay outside of closed areas (%(default)g)")
    ap.add_argument("--cell", type=float, default=CELL, help="metres between the places that the search looks at (%(default)g). Bigger is quicker and takes less memory, and misses gaps in steep ground")
    ap.add_argument("--room", type=float, help="kilometres round the two ends to look in (6, or 0.3 of the distance between them if that's more)")
    ap.add_argument("--out", type=Path, default=Path("out/route"))
    return ap


STEPS = ("reading restrictions and power lines", "reading the ground", "searching laser scans for wires round the two ends", "reading laser scans of the area",
         "finding the way with no rules", "finding the way", "reading laser scans along the way", "searching laser scans for wires along the way", "fitting, judging and writing")


def stage(n: int) -> None:
    """Says on stderr which stage has begun, for whoever is waiting (the server shows it, with a guess at the time left)."""
    print(f"STEP {n}/{len(STEPS)} {STEPS[n - 1]}", file=sys.stderr, flush=True)


def main() -> int:
    ap = parser()
    known, _ = ap.parse_known_args()
    if known.aircraft:
        try:
            ap.set_defaults(**aircraft(known.aircraft, ap))
        except (OSError, ValueError) as e:
            ap.error(f"{known.aircraft}: {e}")
    a = ap.parse_args()
    if a.check:
        line, title = old(a.check)
        places = [(y, x) for x, y, _ in line]
    elif len(a.places) == 2:
        places, title = a.places, ""
    else:
        ap.error("give a start and an end, or --check")
    start, end = places[0], places[-1]
    title = a.title or title or f"{start[0]:.3f}, {start[1]:.3f} to {end[0]:.3f}, {end[1]:.3f}"
    box, at, get = around(places, a.room), datetime.now(timezone.utc), feeds.remembering()
    a.out.mkdir(parents=True, exist_ok=True)
    stage(1)
    found, missing = feeds.gather(box, get, wires.FEEDS)
    found = wires.joined(found)
    try:
        undrawn = feeds.undrawn(box, get)
    except (OSError, ValueError, KeyError, TypeError):
        undrawn = None
    planned_for = ""
    if a.when:
        feeds.at_time(found, a.when.timestamp(), a.when.timestamp() + a.hours * 3600)
        planned_for = f"Planned for {a.when:%b} {a.when.day}, {a.when.year}, {a.when:%H:%M} {a.when:%Z}, and {a.hours:g} hours from then. "
    rate, sink = (a.rate, a.sink) if a.steepest is None else (a.steepest * a.airspeed, None)
    bank = a.bank if a.turn is None else math.degrees(math.atan(a.airspeed**2 / (G * a.turn))) if a.turn > 0 else 90.0
    limits = Limits(lowest=a.lowest, highest=a.highest, clear=a.clear, beside=a.beside, margin=a.margin, wires=a.over_wires, high=a.over_high, arrive=tuple(a.arrive),
                    airspeed=a.airspeed, bank=bank, rate=rate, sink=sink, straight=a.straight, wind=max(0.0, a.wind), lag=max(0.0, a.lag), hang=max(0.0, a.hang), rather=a.rather, delay=max(0.0, a.delay), span=max(0.0, a.longest_span), pole=max(0.0, a.tallest_pole), structures=a.structures)
    limits = replace(limits, steepest=limits.flyable(0)[0], turn=limits.flyable(limits.wind)[1])  # what it holds in still air, and turns for the wind
    stage(2)
    p = Planner(box, Ground(box), found, limits, frozenset(a.allow), cell=a.cell)
    scanned = not a.no_scan

    def search(where, what: str) -> None:
        """Has the planner take on the wires that the laser scans saw somewhere."""
        try:
            p.learn(got := scan.strung(where, p.flat))
            if got.thin:
                missing[f"{what}, where the laser scan has under {scan.SPARSE:g} points to the square metre"] = f"{got.thin / 1e6:.2f} km2 not searched: too few points to tell wires from roofs and treetops"
        except (OSError, ValueError, KeyError) as e:
            missing[what] = f"{type(e).__name__}: {e}"[:200]

    if scanned and a.find_wires != "no":
        stage(3)
        search(p.ends(start, end), "wires on no map round the two ends")
    if scanned:
        stage(4)
        try:
            p.look()
        except (OSError, ValueError, KeyError) as e:  # the plan goes on, with every line as high as it could be
            missing["laser scans of what stands on the ground"], scanned = f"{type(e).__name__}: {e}"[:200], False
    try:
        stage(5)
        freely = p.way(start, end, rules=False, second=False)
        layers.draft(a.out, p, "with no rules", freely)
        stage(6)
        gentler = not a.short and p.searched.get("eased", 1.0) > EASED  # then there may be a cheaper way, further round: Planner.way
        if a.check:
            way = p.sampled(np.column_stack([*p.flat.to(line[:, 0], line[:, 1]), line[:, 2]]))
        else:
            way = p.way(start, end, second=not a.short) if gentler or p.touches(freely) else freely  # where the cheapest way touches nothing, it's the cheapest with the rules too
        layers.draft(a.out, p, "before the close look at the laser scans", way)
        if scanned:
            try:
                stage(7)
                p.look(way)  # now closely, along the way itself
                if a.find_wires == "route":
                    stage(8)
                    search(p.flanks(way), "wires on no map along the route")
                way = way if a.check else p.refit(way)
            except (OSError, ValueError, KeyError) as e:
                missing["laser scans along the route"] = f"{type(e).__name__}: {e}"[:200]
    except ValueError as e:
        print(f"{e}. Try a lower --lowest, a higher --highest, a steeper --steepest or a tighter --turn.")
        return 1
    stage(9)
    rs = p.judge(way, freely, start, end)
    for r in rs:
        if r.found["what"] in ("crossed", "avoided"):
            try:
                r.found["approval"] = feeds.quick_approval(r, get)
            except (OSError, ValueError, KeyError, TypeError):
                pass  # only said beside the list; it opens nothing
    s, L, under = summary(p, way), p.limits, p.under(way)

    (a.out / "index.html").write_text(page(title, p, way, freely, rs, missing, undrawn, at, a.names, planned_for))
    (a.out / "wires.geojson").write_text(json.dumps(lines.collection(p), separators=(",", ":")))
    (a.out / "map.json").write_text(json.dumps(layers.extra(p, way, freely, rs, under, title, a.names, at, missing), separators=(",", ":")))
    if not a.check:
        (a.out / "route.geojson").write_text(json.dumps(geojson(p, way, rs, at, title)))
        (a.out / "route.csv").write_text(table(p, way))
        (a.out / "route.waypoints").write_text(waypoints(p, way))
    print(f"{headline(rs, missing, s, L.lowest)}. {s['km']:.1f} km, {s['lowest']:.0f} to {s['highest']:.0f} m above the ground, {s['climb']:.0f} m up and {s['drop']:.0f} m down, "
          f"no steeper than {s['steepest'] * 100:.1f}%, turns no tighter than {s['tightest']:.0f} m. As much work as {s['level_km']:.1f} km of level flight out, {s['back_km']:.1f} km back.")
    print(f"Its slopes and turns: {windy(s['wind'])}.{lagging(L, s['astray'], s['steady'], s['followed'])} It starts {s['starts']:.0f} m and stops {s['stops']:.0f} m over the ground, and runs straight for the first {s['straight'][0]:.0f} m "
          f"and the last {s['straight'][1]:.0f} m.")
    windy_enough = s["wind"] >= L.meant - 0.5
    if not windy_enough:
        print(f"CAN'T BE HELD IN THE WIND ASKED FOR: {max(0, L.meant):.0f} m/s ({max(0, L.meant) * 2.23694:.0f} mph) was planned for")
    if "both" in p.searched:
        short, round_ = (v / 1000 for v in p.searched["both"].values())
        print(f"Two ways were tried for the wind: one as steep as the aircraft climbs in still air, with its climbs started early enough to keep up, which costs as much as "
              f"{short:.1f} km of level flight in its heights, and one nowhere steeper than it climbs in that wind, {round_:.1f} km. The {'second' if round_ < short else 'first'} was kept"
              + (": --short keeps the first." if round_ < short else "."))
    elif a.short and p.searched.get("eased", 1.0) > EASED:
        print(f"Starting its climbs early enough to keep up in that wind made this way {(p.searched['eased'] - 1) * 100:.0f}% dearer, and no way round was looked for (--short).")
    if s["over"] > 0 or s["under"] > 0:
        print(f"OUT OF ITS HEIGHTS: over 400 ft for {far(s['over'])}, under {L.lowest:g} m for {far(s['under'])}")
    stood = p.supports()
    if stood:
        n = {k: sum(q["status"] == k for q in stood) for k in ("published", "confirmed", "detected", "suspected")}
        print(f"Poles, towers and masts: {n['confirmed']} that a map has and a laser scan saw standing, {n['published']} on a map only, {n['detected']} seen in a scan with a wire at the top and on no map, "
              f"{n['suspected']} more thin tall things by a line that could be poles. They are in wires.geojson. Found this way, a scan shows about one wooden pole in four.")
    if L.structures and s["by_structures"] > 0:
        print(f"{far(s['by_structures'])} of the route is over 400 ft above the ground but within 400 ft of a confirmed pole, tower or mast and no more than 400 ft over its top (14 CFR 107.51(b)).")
    if under and "room" in under:
        print(f"Laser scans looked at {under['looked'] * 100:.0f}% of the route. The least room over anything they saw is {under['room']:.0f} m, {under['km']:.1f} km along.")
    elif not a.no_scan:
        print("NO LASER SCAN covers this route: power lines are taken as high as they could be, and trees aren't known")
    blind = p.unseen(way.at[:, 0], way.at[:, 1])
    if blind.any():
        step, over = np.gradient(way.s), p.strings[p._cell(way.at[:, 0], way.at[:, 1])] - way.ground
        print(f"No laser scan has looked at {far(float(step[blind].sum()))} of the route. There it stays {L.wires:g} m over the highest that a wire on no map could hang, if none spans more than "
              f"{L.span:g} m from supports of up to {L.pole:g} m: {np.median(over[blind]):.0f} m over the ground at the middle place, {over[blind].max():.0f} m at the most. Trees there aren't known.")
    for name, k in zip(a.names, (0, -1)):
        x, y = way.at[k, :1], way.at[k, 1:2]
        if p.unseen(x, y)[0] or p.seen is None:
            high = f"up to {float(p.strings[p._cell(x, y)][0] - way.ground[k]):.0f} m over it" if p.strings is not None else "at any height"
            print(f"{name}: no laser scan has looked here, so nothing is known of what stands at it, and a wire on no map could hang {high}. The straight climb or descent below that isn't covered.")
        else:
            tall = p.seen.stands()
            i, j, ok = p.seen._square(x, y)
            r = max(1, round(30 / p.seen.res))
            near = tall[max(0, i[0] - r):i[0] + r + 1, max(0, j[0] - r):j[0] + r + 1] if ok[0] else np.zeros((1, 1))
            print(f"{name}: within 30 m of it the tallest thing that a laser scan saw stands {float(near.max()):.0f} m over the ground.")
    if p.sought is not None and p.sought.points:
        print(f"Searched {p.sought.looked.area / 1e6:.1f} km2 of the scans for wires ({'round the two ends and along the route' if a.find_wires == 'route' else 'round the two ends'}, "
              f"{p.sought.dense:.1f} points to the square metre): {len(p.lines)} lines of wires, {sum(line.length for line in p.lines) / 1000:.1f} km in all. "
              f"{sum(r.kind == 'power-seen' for r in p.restrictions)} of them are on no map." + (f" {len(doubts)} more that could be a wire or treetops in a row: see the page." if (doubts := p.doubtful(way)) else ""))
    for r in rs:
        f = r.found
        print(f"{r.n:4} {f['what']:8} {feeds.KINDS[r.kind].name}: {r.name}" + (f", {far(f['metres'])} away" if f["metres"] else "")
              + (f", {f['room']:.0f} m over the highest it could be at {f['km']:.1f} km ({'from a laser scan' if f.get('saw') else 'no scan has looked there'})" if "room" in f else "") + ("  BREAKS A RULE" if f["bad"] else ""))
    for n, e in missing.items():
        print(f"NOT CHECKED: {n} ({e})")
    if undrawn is None:
        print("NOT CHECKED: temporary restrictions without a shape")
    for t in undrawn[0] if undrawn else []:
        print("The FAA doesn't draw this one, read it:", t)
    if undrawn and undrawn[1]:
        print(f"{len(undrawn[1])} notices for the whole country have no shape either: they're on the page")
    print(a.out / "index.html")
    return int(bool(missing) or undrawn is None or bool(undrawn[0]) or s["over"] > 0 or s["under"] > 0 or not windy_enough or any(r.found["bad"] for r in rs))


if __name__ == "__main__":
    sys.exit(main())
