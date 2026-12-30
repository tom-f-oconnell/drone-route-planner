"""Every restriction in a box, from the public services that the B4UFLY apps get theirs from. No keys are needed.

A service that can't be read is reported as missing, never as "nothing there". What a service leaves unclear (a height, a time,
a new kind of area) is taken the careful way: from the ground up, always in force, closed.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from shapely.affinity import affine_transform
from shapely.geometry import Point, box as rectangle, shape
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.validation import make_valid

NM = 1852.0
FT = 0.3048
FAA = "https://services6.arcgis.com/ssFJjBXIUyZDrSYZ/ArcGIS/rest/services"
TFRS = "https://tfr.faa.gov/geoserver/TFR/ows?service=WFS&version=1.1.0&request=GetFeature&typeName=TFR:V_TFR_LOC&maxFeatures=5000&outputFormat=application/json&srsName=EPSG:4326"
TFR_LIST = "https://tfr.faa.gov/tfrapi/getTfrList"
TFR_DETAIL = "https://tfr.faa.gov/download/detail_{}_{}.xml"
PARKS = "https://services1.arcgis.com/fBc8EJBxQRMcHlei/arcgis/rest/services/NPS_Land_Resources_Division_Boundary_and_Tract_Data_Service/FeatureServer/2"
WILDERNESS = "https://services1.arcgis.com/ERdCHt0sNM6dENSD/arcgis/rest/services/Wilderness_Areas_in_the_United_States/FeatureServer/0"
# where fires burned: the country's big ones (Monitoring Trends in Burn Severity, by the USGS and the Forest Service: 1,000 acres or more in the west, 500 in
# the east, up to two years behind), and California's own list of all sizes (CAL FIRE), which is quicker
BURNED = "https://apps.fs.usda.gov/arcx/rest/services/EDW/EDW_MTBS_01/MapServer/63"
BURNED_CA = "https://services1.arcgis.com/jUJYIo9tSA7EHvfZ/arcgis/rest/services/California_Historic_Fire_Perimeters/FeatureServer/0"
FIRES_SINCE = 2000  # no laser scan that's read here is older
# airfields and helipads of the whole world, kept by volunteers and free to use (OurAirports). It has helipads of the fire service and for rescues in the
# mountains that the FAA's list lacks: 8 within 3 km of the route from Pasadena to Horse Flats
PADS = "https://raw.githubusercontent.com/davidmegginson/ourairports-data/main/airports.csv"
VOLUNTEERS = "Not on the FAA's list. From OurAirports, which volunteers keep: it may be out of date, or a little off its place"
SAME = 300.0  # metres: an airfield this near one on the FAA's list is the same one
OUT = 90  # days: a fire is taken to have been out this long after it began, where a list doesn't say when

AVOID, SKIRT, NOTE, ABOVE = "avoid", "skirt", "note", "above"


@dataclass(frozen=True)
class Kind:
    name: str
    group: str  # which colour it's drawn in
    rule: str  # AVOID: never entered if there's any way round. SKIRT: kept out of where it costs little. NOTE: only shown.
    # ABOVE: a wire or a tall thing, never flown under or beside: crossed only with room over the highest it could reach
    why: str
    no_landing: bool = False


KINDS = {
    "prohibited": Kind("Prohibited area", "security", AVOID, "Closed to all aircraft (14 CFR 107.45)."),
    "restricted": Kind("Restricted area", "security", AVOID, "Military firing and the like. Needs the permission of whoever controls it (107.45). Treated as always in use."),
    "security": Kind("National security drone restriction", "security", AVOID, "Drones are banned from the ground to 400 ft over this site (99.7)."),
    "security-part": Kind("Part-time national security drone restriction", "security", AVOID, "Drones are banned over this site while it's in force (99.7)."),
    "defense": Kind("National defense airspace", "security", AVOID, "Closed whenever a notice says so (99.7). Treated as always closed."),
    "tfr": Kind("Temporary flight restriction", "tfr", AVOID, "Closed by a notice to pilots: for a fire, an event, a VIP or a hazard (107.47)."),
    "class-b": Kind("Class B airspace", "controlled", AVOID, "Controlled airspace of a major airport: needs FAA authorization (107.41)."),
    "class-c": Kind("Class C airspace", "controlled", AVOID, "Controlled airspace of a busy airport: needs FAA authorization (107.41)."),
    "class-d": Kind("Class D airspace", "controlled", AVOID, "Controlled airspace round an airport with a tower: needs FAA authorization (107.41)."),
    "class-e-surface": Kind("Class E surface area", "controlled", AVOID, "Controlled down to the ground for an airport: needs FAA authorization (107.41). Its extensions don't, and aren't shown."),
    "stadium": Kind("Stadium", "stadium", AVOID, "No drones within 3 nautical miles, up to 3,000 ft, from an hour before to an hour after a major league baseball, NFL or top college football game, or a big motor race (99.7). There's no public list of game times, so it's treated as if there were always a game."),
    "airport": Kind("Airport", "airport", SKIRT, "Outside controlled airspace an airport isn't closed to drones, but you may not get in the way of its traffic (107.43). The route keeps 2 km off where that costs little: our own margin."),
    "heliport": Kind("Helipad", "airport", SKIRT, "Helicopters come and go low (107.43). The route keeps 500 m off where that costs little: our own margin."),
    "security-asked": Kind("National security area", "security", SKIRT, "Pilots are asked, not ordered, to keep out."),
    "wilderness": Kind("Wilderness", "land", SKIRT, "Aircraft may not take off or land in it (the Wilderness Act; in national forests, 36 CFR 261.18). Flying over isn't banned, but coming down in it would be. The route goes round where that costs little.", True),
    "park": Kind("National park land", "land", SKIRT, "Drones may not take off, land or be flown from it (36 CFR 1.5, in the parks' rules since 2014). Flying over isn't banned, but coming down in it would be. The route goes round where that costs little.", True),
    "military": Kind("Military operations area", "notice", NOTE, "Military training. Legal to fly in; look out."),
    "warning": Kind("Warning area", "notice", NOTE, "Military hazards off the coast. Legal to fly in, but not wise while it's in use."),
    "alert": Kind("Alert area", "notice", NOTE, "Lots of training flights. Legal to fly in; look out."),
    "military-route": Kind("Military training route", "notice", NOTE, "Fast military aircraft, as low as its floor. Legal to fly in; look out."),
    "power-high": Kind("High-voltage power line", "wires", ABOVE, "100,000 volts or more, or a line whose voltage isn't mapped. Hitting one can start a fire and cut the power to a city. "
                       "Nobody publishes how high the wires hang. Where a government laser scan has looked, the route crosses with room over the wires it saw. Elsewhere over the highest "
                       "they could be: a straight line between the tops of two towers, each as tall as one may be built without telling the FAA (200 ft). Our own margin.", True),
    "power-low": Kind("Power line", "wires", ABOVE, "Under 100,000 volts, on towers or tall poles. Crossed only with room over its wires, known as for high-voltage lines. Our own margin.", True),
    "power-minor": Kind("Small power line", "wires", ABOVE, "Local lines on wooden poles, taken to be up to 25 m (82 ft) tall. Only some are on any map, so more will be there than are drawn: "
                        "it's the room kept over the ground, and over whatever a laser scan saw, that keeps the route off the rest.", True),
    "power-seen": Kind("Wires on no map", "wires", ABOVE, "Picked out of a government laser scan by their shape: points that hang in clear air in a long straight line, and in a smooth curve "
                       "seen from the side. A local power or telephone line, mostly. They're looked for round the two ends of a route, and along it if asked, where the scan has enough "
                       "points (about 4 to the square metre). Wires among trees and over roofs are often missed, so finding none doesn't mean there are none. Two wires less than a metre apart can count as one.", True),
    "burned": Kind("Burned since the laser scan", "notice", NOTE, "A wildfire burned here after the laser scan of the place was flown, so what the scan saw standing there may be gone, or new. "
                   "Burnt trees are lower than the scan has them, which errs the safe way. But power lines that burn are built again, sometimes on taller poles or another way, and what was "
                   "built since, the scan can't have seen: look at the place before trusting the heights here. From the country's list of big fires (1,000 acres or more in the west, "
                   "500 in the east, and up to two years behind) and California's own of all sizes."),
    "obstacle": Kind("Tower, mast or high wire", "wires", ABOVE, "From the FAA's obstacle file: masts, towers, and power lines that hang high over valleys, with how each is marked and lit. "
                     "Each is taken as high and as far off its place as the file says it may be. Masts have guy wires, so the route stays as far from one as it is tall unless it's well over the top.", True),
}

GROUND, SKY = (0.0, "ground"), (math.inf, "sea")


@dataclass
class Restriction:
    kind: str
    name: str
    shape: BaseGeometry  # longitude and latitude
    floor: tuple[float, str] = GROUND  # feet, above "ground" or "sea"
    top: tuple[float, str] = SKY
    note: str = ""
    point: tuple[float, float] | None = None  # (lng, lat) of the thing itself, where the shape is only our own ring round it
    start: float | None = None  # when it's in force, in seconds since 1970, where that's known
    end: float | None = None
    zone: str = "UTC"  # the time zone its notice is written in
    quiet: bool = False  # not in force at the time asked about: plan.py leaves it alone
    when: float | None = None  # for a fire: when it was out, in seconds since 1970 (three months after it began, where no list says)
    stands: list = field(default_factory=list)  # for a power line: the poles and towers that a map has on it, as (lng, lat, "pole" or "tower")
    wire: "Wire | None" = None  # for a power line or a tall thing: how tall, how wide
    n: int = 0  # its number on the map
    found: dict = field(default_factory=dict)  # filled in by plan.py

    @property
    def rule(self) -> str:
        return KINDS[self.kind].rule


@dataclass(frozen=True)
class Wire:
    """What's known of a power line, or of a tall thing, besides where it is."""

    volts: float | None = None
    tall: float = 61.0  # metres. No tower is taken to stand taller over its foot: over 200 ft it must be reported to the FAA before it's built (14 CFR 77.9).
    # An assumption, used only where no laser scan has looked: the FAA's file isn't complete, and lacks one in six of the places where the big lines near Pasadena hang over 61 m
    span: float = 1600.0  # metres. No two of its towers are taken to be further apart
    wide: float = 25.0  # metres to each side of where it's mapped that it could be: cross-arms, guy wires, and the map being off
    source: str = ""


Box = tuple[float, float, float, float]  # west, south, east, north


class Busy(ValueError):
    """The FAA's map server allows about 6,000 "request units" a minute, and says so when they're used up."""


def fetch(url: str, text: bool = False, timeout: float = 60):
    """An answer, as JSON or as text. Asks three times, and waits a minute first if the server said it was too busy."""
    for tries_left in (2, 1, 0):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "(airspace planner)"}), timeout=timeout) as r:
                body = r.read()
            if text:
                return body.decode("utf-8-sig", "replace")
            a = json.loads(body)
            if isinstance(a, dict) and "error" in a:  # ArcGIS says so with a 200
                raise (Busy if a["error"].get("code") == 429 else ValueError)(str(a["error"])[:200])
            return a
        except (OSError, ValueError) as e:
            if not tries_left:
                raise
            time.sleep(62 if isinstance(e, Busy) or getattr(e, "code", 0) == 429 else 2)


def remembering(get=fetch):
    """The same question isn't asked twice."""
    had = {}

    def asked(url, text=False):
        if (url, text) not in had:
            had[url, text] = get(url, text=True) if text else get(url)
        return had[url, text]

    return asked


def ask(layer: str, box: Box, fields: str = "*", get=fetch, **more) -> list[dict]:
    """All of a map layer's features that touch a box. Outlines come good to about 3 m, which keeps answers small."""
    out: list[dict] = []
    while True:
        q = urllib.parse.urlencode({"where": "1=1", "geometry": ",".join(f"{v:.5f}" for v in box), "geometryType": "esriGeometryEnvelope", "inSR": 4326, "outSR": 4326,
                                    "spatialRel": "esriSpatialRelIntersects", "outFields": fields, "f": "geojson", "geometryPrecision": 5, "maxAllowableOffset": 0.00003,
                                    "resultOffset": len(out), "resultRecordCount": 1000, **more})
        a = get(f"{layer}/query?{q}")
        out += a["features"]
        if not a["features"] or not (a.get("exceededTransferLimit") or (a.get("properties") or {}).get("exceededTransferLimit")):
            return out


def height(value, unit, code, unknown: tuple[float, str]) -> tuple[float, str]:
    """A height as the FAA writes it: 2500 FT MSL, 0 FT SFC, 180 FL STD, 400 FT HEI. Anything unclear gives `unknown`."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return unknown
    if v < 0:  # -9998: none given
        return unknown
    if (unit or "").strip().upper() == "FL":
        v *= 100
    c = (code or "").strip().upper()
    if c in ("SFC", "AGL", "HEI"):
        return v, "ground"
    if c in ("MSL", "STD", "FL", "ALT"):
        return v, "sea"
    return unknown


def grown(box: Box, metres: float) -> Box:
    dy = metres / 111_000
    dx = dy / math.cos(math.radians((box[1] + box[3]) / 2))
    return box[0] - dx, box[1] - dy, box[2] + dx, box[3] + dy


def widened(g: BaseGeometry, metres: float, corners: int = 8) -> BaseGeometry:
    """Everything within some metres of a shape that's in longitude and latitude."""
    kx, ky = 111_320.0 * math.cos(math.radians(g.centroid.y)), 111_132.0
    return affine_transform(affine_transform(g, [kx, 0, 0, ky, 0, 0]).buffer(metres, corners), [1 / kx, 0, 0, 1 / ky, 0, 0])


def tidy(name: str | None) -> str:
    """SHERIFF'S STATION -> Sheriff's Station. Names that aren't all capitals are left alone."""
    name = " ".join((name or "").split())
    return re.sub(r"[A-Za-z]+('[A-Za-z]+)?", lambda m: m.group(0).capitalize(), name) if name.isupper() else name


def _heights(p: dict) -> dict:
    return {"floor": height(p.get("LOWER_VAL"), p.get("LOWER_UOM"), p.get("LOWER_CODE"), GROUND), "top": height(p.get("UPPER_VAL"), p.get("UPPER_UOM"), p.get("UPPER_CODE"), SKY)}


def _text(*parts) -> str:
    return ". ".join(dict.fromkeys(s.rstrip(".") for x in parts if x is not None and (s := " ".join(str(x).split())) and s.lower() != "none"))


def _merged(found: list[Restriction]) -> list[Restriction]:
    """One entry for each name: some things come in several pieces."""
    out: dict[tuple, Restriction] = {}
    for r in found:
        key = (r.kind, r.name, r.floor, r.top)
        if key in out:
            out[key].shape = unary_union([out[key].shape, r.shape])
        else:
            out[key] = r
    return list(out.values())


HEIGHTS = "LOWER_VAL,LOWER_UOM,LOWER_CODE,UPPER_VAL,UPPER_UOM,UPPER_CODE"


def classes(box: Box, get) -> list[Restriction]:
    """Controlled airspace that drones need permission for: B, C, D, and E where it reaches the ground for an airport (the FAA's "E2").
    Not E's extensions (E3, E4), nor E that starts higher up, nor the rings where aircraft must carry transponders."""
    out = []
    for f in ask(f"{FAA}/Class_Airspace/FeatureServer/0", box, f"OBJECTID,NAME,CLASS,LOCAL_TYPE,TYPE_CODE,{HEIGHTS}", get):
        p = f["properties"]
        c, local, name = (p.get("CLASS") or "").strip().upper(), (p.get("LOCAL_TYPE") or "").upper(), p.get("NAME") or ""
        if not f["geometry"] or "MODE" in local or "MODE" in (p.get("TYPE_CODE") or "").upper():
            continue
        h = _heights(p)
        kind = {"B": "class-b", "C": "class-c", "D": "class-d"}.get(c)
        # a few, at the borders and in the Pacific, have no type: take E as reaching the ground for an airport if it's a control zone from the ground up
        if c == "E" and (local == "CLASS_E2" or not local and p.get("TYPE_CODE") == "CTR" and h["floor"] == GROUND and not re.search(r"\bE[3-6]\b", name)):
            kind = "class-e-surface"
        if kind:
            out.append(Restriction(kind, tidy(name), shape(f["geometry"]), **h))
    return _merged(out)


SPECIAL = {"P": "prohibited", "R": "restricted", "W": "warning", "A": "alert", "MOA": "military", "NSA": "security-asked"}


def special(box: Box, get) -> list[Restriction]:
    out = []
    for layer in ("Special_Use_Airspace", "Prohibited_Areas"):
        for f in ask(f"{FAA}/{layer}/FeatureServer/0", box, f"OBJECTID,NAME,TYPE_CODE,TIMESOFUSE,{HEIGHTS}", get):
            p = f["properties"]
            kind = "prohibited" if layer == "Prohibited_Areas" else SPECIAL.get((p.get("TYPE_CODE") or "").strip().upper(), "restricted")  # a new type is taken as closed
            if f["geometry"]:
                out.append(Restriction(kind, p.get("NAME") or KINDS[kind].name, shape(f["geometry"]), note=_text(p.get("TIMESOFUSE") and f"In use: {p['TIMESOFUSE']}"), **_heights(p)))
    return _merged(out)


def security(box: Box, get) -> list[Restriction]:
    out = []
    for f in ask(f"{FAA}/DoD_Mar_13/FeatureServer/0", box, "OBJECTID,Base,Facility,County,State", get):
        p = f["properties"]
        if f["geometry"]:
            name = _text(p.get("Base"), p.get("Facility") not in ("Installation", p.get("Base")) and p.get("Facility")).replace(". ", ", ")
            out.append(Restriction("security", name or KINDS["security"].name, shape(f["geometry"]), note=_text(p.get("County") and f"{p['County']} County, {p.get('State') or ''}".strip(", "))))
    return _merged(out)


def part_time(box: Box, get) -> list[Restriction]:
    out = []
    for f in ask(f"{FAA}/Part_Time_National_Security_UAS_Flight_Restrictions/FeatureServer/0", box, "OBJECTID,Base,Facility,County,State,ACTIVETIME,ENDTIME", get):
        p = f["properties"]
        if f["geometry"]:
            a, b = (v / 1000 if isinstance(v, (int, float)) and v > 0 else None for v in (p.get("ACTIVETIME"), p.get("ENDTIME")))
            out.append(Restriction("security-part", _text(p.get("Facility") or p.get("Base")) or KINDS["security-part"].name, shape(f["geometry"]), start=a, end=b if a else None))
    return out


def defense(box: Box, get) -> list[Restriction]:
    return _merged([Restriction("defense", tidy(re.sub(r"\s*NATIONAL DEFENSE AIRSPACE( TFR)?\s*$", "", f["properties"].get("NAME") or "")) or KINDS["defense"].name, shape(f["geometry"]))
                    for f in ask(f"{FAA}/National_Defense_Airspace_TFR_Areas/FeatureServer/0", box, "OBJECTID,NAME", get) if f["geometry"]])


DAYS = r",?\s*(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day,"


def detail(r: Restriction, xml: str) -> None:
    """Fills in when a temporary restriction is in force and how high it reaches, from the FAA's own file for it. Times in it are UTC."""

    def one(tag):
        m = re.search(rf"<{tag}>([^<]*)</{tag}>", xml)
        return m.group(1).strip() if m and m.group(1).strip() else None

    def when(s):
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() if s else None

    def reach(which, unknown):
        got = {height(v, u, c, unknown) for c, v, u in re.findall(rf"<codeDistVer{which}>([^<]*)</codeDistVer{which}>\s*<valDistVer{which}>([^<]*)</valDistVer{which}>\s*<uomDistVer{which}>([^<]*)</uomDistVer{which}>", xml)}
        return got.pop() if len(got) == 1 else unknown  # areas of different heights: the careful answer

    r.start, r.end, r.zone = when(one("dateEffective")), when(one("dateExpire")), one("codeTimeZone") or "UTC"
    if r.start is None:
        r.end = None
    floor, top = reach("Lower", GROUND), reach("Upper", SKY)
    if top[0] > 0 and not (top[1] == floor[1] and top[0] <= floor[0]):  # the standing notices give 0 to 0
        r.floor, r.top = floor, top
    filed = one("txtLocalName")
    r.note = _text(re.split(DAYS, r.note)[0] if r.start else r.note, filed and not re.fullmatch(r"\d/\d+", filed) and f'Filed as "{filed}"')


def tfrs(box: Box, get) -> list[Restriction]:
    here, parts = rectangle(*box), {}
    for f in get(TFRS)["features"]:
        if f["geometry"]:
            g = make_valid(shape(f["geometry"]))
            if g.intersects(here):
                parts.setdefault(f["properties"]["NOTAM_KEY"].split("-")[0], (f["properties"], []))[1].append(g)
    out = []
    for key, (p, shapes) in parts.items():
        r = Restriction("tfr", f"{key}, {(p.get('LEGAL') or 'restriction').lower()}", unary_union(shapes), note=" ".join((p.get("TITLE") or "").split()))
        try:
            detail(r, get(TFR_DETAIL.format(*key.split("/")), text=True))
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            r.start = r.end = None  # then it counts at all times, from the ground up
            r.floor, r.top = GROUND, SKY
        out.append(r)
    return out


def states(box: Box, get=fetch) -> set[str]:
    """The states near a box, by the airports in them."""
    return {f["properties"]["STATE"] for f in ask(f"{FAA}/US_Airport/FeatureServer/0", grown(box, 30_000), "STATE", get, returnDistinctValues="true", returnGeometry="false")} - {None, ""}


def undrawn(box: Box, get=fetch) -> tuple[list[str], list[str]]:
    """Restrictions that the FAA lists but doesn't draw, so a person has to read them: (in this box's states, for the whole country)."""
    drawn = {f["properties"]["NOTAM_KEY"].split("-")[0] for f in get(TFRS)["features"] if f["geometry"]}
    near = states(box, get)
    here, country = [], []
    for t in get(TFR_LIST):
        state = (t.get("state") or "").strip()
        if t["notam_id"] in drawn or near and len(state) == 2 and state not in near:
            continue
        (here if len(state) == 2 else country).append(f"{t['notam_id']} {' '.join((t.get('description') or '').split())}".strip())
    return here, country


def stadiums(box: Box, get) -> list[Restriction]:
    r = 3 * NM
    return [Restriction("stadium", tidy(f["properties"].get("NAME")), widened(Point(f["geometry"]["coordinates"][:2]), r, 32), top=(3000.0, "ground"))
            for f in ask(f"{FAA}/Stadiums/FeatureServer/0", grown(box, r), "OBJECTID,NAME", get) if f["geometry"]]


def airports(box: Box, get) -> list[Restriction]:
    out = []
    for f in ask(f"{FAA}/US_Airport/FeatureServer/0", grown(box, 2000), "OBJECTID,IDENT,NAME,TYPE_CODE,OPERSTATUS", get):
        p = f["properties"]
        if not f["geometry"] or "CLOSED" in (p.get("OPERSTATUS") or "").upper():
            continue
        kind, at = "heliport" if (p.get("TYPE_CODE") or "").upper().startswith("H") else "airport", tuple(f["geometry"]["coordinates"][:2])
        out.append(Restriction(kind, f"{tidy(p.get('NAME'))} ({p.get('IDENT')})", widened(Point(at), 500 if kind == "heliport" else 2000, 16), point=at))
    return out


def pads(box: Box, get) -> list[Restriction]:
    """The airfields and helipads on the volunteers' list. `gather` drops those that the FAA's list has too."""
    west, south, east, north = grown(box, 2000)
    out = []
    for p in csv.DictReader(io.StringIO(get(PADS, text=True))):
        try:
            lat, lng = float(p["latitude_deg"]), float(p["longitude_deg"])
        except (KeyError, TypeError, ValueError):
            continue
        if (p.get("type") or "closed") != "closed" and south <= lat <= north and west <= lng <= east:
            kind = "heliport" if p["type"] == "heliport" else "airport"
            name = re.sub(r"\s+(heliport|helipad|helistop|airport)$", "", " ".join((p.get("name") or "").split()), flags=re.I) or KINDS[kind].name  # as the FAA's list names them
            out.append(Restriction(kind, f"{name} ({p.get('ident')})", widened(Point(lng, lat), 500 if kind == "heliport" else 2000, 16), point=(lng, lat), note=VOLUNTEERS))
    return out


def routes(box: Box, get) -> list[Restriction]:
    """Military training routes, as wide as each stretch is flown and from its own floor up."""
    out = []
    for f in ask(f"{FAA}/MTRSegment/FeatureServer/0", grown(box, 5 * NM), f"OBJECTID,IDENT,WIDTHLEFT,WIDTHRIGHT,{HEIGHTS}", get):
        p = f["properties"]
        if f["geometry"]:
            wide = max(p.get("WIDTHLEFT") or 0, p.get("WIDTHRIGHT") or 0) or 5  # nautical miles to each side; the wider side for both
            out.append(Restriction("military-route", f"route {p.get('IDENT')}", widened(shape(f["geometry"]), wide * NM), **_heights(p)))
    return _merged(out)


AGENCIES = {"FS": "the Forest Service", "BLM": "the Bureau of Land Management", "NPS": "the Park Service", "FWS": "the Fish and Wildlife Service"}


def wilderness(box: Box, get) -> list[Restriction]:
    """Of all four agencies, as Wilderness Connect (the University of Montana, with the agencies) publishes them."""
    return _merged([Restriction("wilderness", f["properties"].get("NAME") or "Wilderness", make_valid(shape(f["geometry"])), note=_text(AGENCIES.get(f["properties"].get("Agency")) and f"Run by {AGENCIES[f['properties']['Agency']]}"))
                    for f in ask(WILDERNESS, box, "NAME,Agency", get) if f["geometry"]])


def parks(box: Box, get) -> list[Restriction]:
    return _merged([Restriction("park", f["properties"].get("UNIT_NAME") or "National park land", make_valid(shape(f["geometry"]))) for f in ask(PARKS, box, "OBJECTID,UNIT_NAME", get) if f["geometry"]])


def fires(box: Box, get) -> list[Restriction]:
    """Where wildfires burned, each with when it was out. plan.py lists those that are newer than the laser scans it read.
    A fire that's in both lists is one fire: the later end, the bigger size, both outlines."""
    found: dict[str, list] = {}

    def add(name, began: datetime, ended: datetime | None, acres, g):
        name = re.sub(r"\s+fire$", "", tidy(name), flags=re.I)
        name = f"{name if name and name.lower() not in ('unknown', 'unnamed', 'none') else 'Unnamed'} fire, {began:%B %Y}"
        said = ended is not None and ended >= began
        out = (ended if said else began + timedelta(days=OUT)).timestamp()
        had = found.setdefault(name, [said, out, 0.0, []])
        had[:3] = max((had[0], had[1]), (said, out)) + (max(had[2], acres or 0.0),)  # a day that a list gives, before one that's only taken
        had[3].append(make_valid(shape(g)))

    for f in ask(BURNED, box, "fire_name,ig_date,acres", get, where=f"year >= {FIRES_SINCE}"):
        p = f["properties"]
        if f["geometry"] and p.get("ig_date"):
            add(p.get("fire_name"), datetime.strptime(str(p["ig_date"]), "%Y%m%d").replace(tzinfo=timezone.utc), None, p.get("acres"), f["geometry"])
    for f in ask(BURNED_CA, box, "FIRE_NAME,ALARM_DATE,CONT_DATE,GIS_ACRES", get, where=f"YEAR_ >= {FIRES_SINCE}"):
        p = f["properties"]
        if f["geometry"] and p.get("ALARM_DATE"):
            began, ended = (datetime.fromtimestamp(v / 1000, timezone.utc) if v else None for v in (p["ALARM_DATE"], p.get("CONT_DATE")))
            add(p.get("FIRE_NAME"), began, ended, p.get("GIS_ACRES"), f["geometry"])
    return [Restriction("burned", name, unary_union(shapes), note=f"{acres:,.0f} acres ({acres * 0.40468564:,.0f} ha)" if acres >= 1 else "", when=out)
            for name, (_, out, acres, shapes) in found.items()]


FEEDS = {
    "controlled airspace": classes,
    "special use airspace": special,
    "national security drone restrictions": security,
    "part-time national security restrictions": part_time,
    "national defense airspace": defense,
    "temporary flight restrictions": tfrs,
    "stadiums": stadiums,
    "airports and helipads": airports,
    "helipads that the FAA's list lacks": pads,
    "military training routes": routes,
    "wilderness": wilderness,
    "national parks": parks,
    "fires since the laser scans": fires,
}


def quick_approval(r: Restriction, get=fetch) -> str:
    """What the FAA's facility map says of a piece of controlled airspace: how high it may approve drones without a wait."""
    if not r.kind.startswith("class-") or r.floor != GROUND:
        return ""
    inside = [f["properties"] for f in ask(f"{FAA}/FAA_UAS_FacilityMap_Data/FeatureServer/0", r.shape.bounds, "OBJECTID,CEILING,APT1_LAANC", get)
              if f["geometry"] and f["properties"].get("CEILING") is not None and shape(f["geometry"]).centroid.within(r.shape)]
    if not inside:
        return ""
    most = max(p["CEILING"] for p in inside)
    if not most:
        return "The FAA's facility map has 0 ft all over it: permission has to be applied for, and may take weeks"
    how = "at once, through a LAANC app" if any(p.get("APT1_LAANC") for p in inside) else "on application to the FAA, not at once"
    return f"The FAA's facility map allows permission up to {most} ft in parts of it, {how}"


def at_time(found: list[Restriction], first: float, last: float) -> None:
    """Marks as quiet what is known not to be in force at any time from first to last."""
    for r in found:
        r.quiet = r.start is not None and (r.start > last or r.end is not None and r.end < first)


def gather(box: Box, get=fetch, feeds=None) -> tuple[list[Restriction], dict[str, str]]:
    """(restrictions, what couldn't be read and why)."""
    out, missing = [], {}
    with ThreadPoolExecutor(4) as at_once:
        asked = {name: at_once.submit(read, box, get) for name, read in (feeds or FEEDS).items()}
    for name, answer in asked.items():
        try:
            got = answer.result()
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            missing[name] = f"{type(e).__name__}: {e}"[:200]
            continue
        for r in got:
            r.shape = r.shape if r.shape.is_valid else make_valid(r.shape)
            if not r.shape.is_empty:
                out.append(r)
    listed = [r.point for r in out if r.kind in ("airport", "heliport") and r.note != VOLUNTEERS]  # the FAA's

    def same(a, b):
        return math.hypot((a[0] - b[0]) * 111_320 * math.cos(math.radians(a[1])), (a[1] - b[1]) * 111_132) < SAME

    return [r for r in out if r.note != VOLUNTEERS or not any(same(r.point, q) for q in listed)], missing
