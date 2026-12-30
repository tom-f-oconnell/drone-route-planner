# drone-route-planner

Draft flight routes for drones between two places in the United States. A route keeps out of airspace that drones may not enter,
crosses power lines with room over their wires, stays clear of the ground and of what government laser scans saw standing on it,
and asks for no slope or turn that your aircraft can't fly in the wind you plan for. Everything near the route is drawn on a map
with a number and listed by what became of it: avoided, flown over, flown through, nearby.

**A draft, for a person to inspect.** It is not a clearance, not a preflight briefing and not a substitute for looking at the place.
Nothing here has been flown: it has been tested on made-up data and against a flight simulator only. See "What it gets wrong" below
before you trust any line it draws.

![The map and list for the worked example](docs/media/airspace.jpg)

## Use

    pip install -e .            # Python 3.11 or newer
    python3 -m routeplan 35.040,-85.380 34.990,-85.325 --aircraft aircraft/multirotor.toml --title "Lookout Valley to Chattanooga Valley"
    python3 -m routeplan --check out/route/route.csv      # the same route again, against today's restrictions
    python3 -m routeplan.scan 34.3318,-118.0048 --within 300   # the wires that a laser scan saw round a place

It writes `out/route/index.html` (map, heights and list in one file), `map.json` (the same as data, for the server's map), `route.geojson`, `route.csv` (lat, lon, metres above the sea) and
`route.waypoints` for ArduPilot ground stations. It exits with 1 if the route breaks a rule or a height or anything couldn't be checked.
No keys or accounts are needed. `python3 -m routeplan --help` lists every setting, and [docs/planner.md](docs/planner.md) says where each rule and
number comes from.

## In a browser

    python3 -m routeplan.server        # then open http://127.0.0.1:8765

A map of each plan that can be zoomed, with every kind of airspace, pole and wire switched on and off by where it is known from
(published maps or laser scans) and how sure it is, and a form that makes new plans with every setting, shows how far each has
come and how long it has left, and offers its files to download. [docs/server.md](docs/server.md).

## Your aircraft

Settings go in a TOML file, one per aircraft: cruise speed, climb and sink, bank or turn radius, how late its autopilot follows a
height, the lowest and highest height above the ground, the room it wants over wires and beside closed areas, and the wind to plan for.
Two examples are in `aircraft/`:

- `vtol-fixed-wing.toml`: a 24.5 kg fixed-wing that takes off on rotors (the planner's defaults), from simulated flights of one design.
- `multirotor.toml`: a small multirotor that turns on the spot. Round guesses, not measurements of any model.

Anything given on the command line wins over the file.

## What it reads

| What | From | Where |
|---|---|---|
| Controlled airspace, special use and security airspace, stadiums, airports, facility maps | FAA's open data (the data behind B4UFLY) | US |
| Temporary flight restrictions | tfr.faa.gov | US |
| National park and wilderness boundaries | National Park Service, wilderness.net | US |
| Power lines | OpenStreetMap (through Overture Maps), federal transmission-line data, the FAA's obstacle file | US, as complete as their mappers |
| Heights of wires, trees and buildings | USGS 3DEP laser scans | most of the US, with very different point densities and ages |
| Ground | Terrain tiles on AWS | world |
| Helipads the FAA list lacks | OurAirports | world |
| Fires since a scan was flown | MTBS (large fires, up to two years behind) and CAL FIRE (all sizes) | US, recent small fires in California only |

## What it gets wrong

- **The rules are Part 107's**, as read by a program: a 400 ft ceiling, authorization in controlled airspace, stadiums, parks and wilderness.
  It doesn't know your waiver, state and local rules, or land owners. It suits drones. A crewed aircraft has minimum heights, which aren't here.
- **Power lines that no map has.** Maps are fairly complete for transmission lines and poor for the small lines to houses, camps and wells.
  Where a laser scan covers the route, the route keeps its room over everything the scan saw, mapped or not, so an unmapped wire that the
  scan hit is still cleared. Scans miss thin wires, and anything built since.
- **The wire finder is only partly tested** ([docs/wire-test.md](docs/wire-test.md)). On scans dense enough for it, it saw 6 of 6 mapped big
  lines whole and one of two small lines. In three of six wilderness squares it reported wires that almost certainly aren't there. Under
  4 points to the square metre, as it reads a scan, it is a coin toss, so it stands down and says so. Half the places tried across the
  country had no usable scan.
- **Where no scan has looked**, every mapped line is taken as high as a line of its kind could be, and trees aren't known. For wires on no map the
  route keeps its room over the highest that one could hang, from the terrain alone: no such wire is taken to span more than `--longest-span`
  (300 m) between supports taller than `--tallest-pole` (37 m, 120 ft), so it is under the pole's height on flat ground and under the pole's height above
  the rim-to-rim line over a canyon. That covers local lines. It does not cover a long span that no map has, nor the straight climb and
  descent at the two ends below that height: the planner says what a scan saw within 30 m of each end, or that nothing is known there.
- **Poles found in a scan alone aren't trusted** ([docs/pole-test.md](docs/pole-test.md)). Against poles that a map has, a scan showed about one
  wooden pole in four, from none to three in four by place, and in one wilderness square it reported 79 poles along a wire that isn't
  there. So they are drawn (`wires.geojson`: published, confirmed, detected, suspected) and nothing else. Only a pole or tower that a map has
  and a scan saw standing counts as sure, and with `--structures` the law's room over those (14 CFR 107.51(b)) is counted. That is off unless asked for.
- **Wind** is one number from any side, and the wind over ridges can be stronger than it. Turbulence isn't modelled.
- **Time and memory.** The 35 km worked example takes 4 to 9 minutes and up to 11 GB. Much longer routes need a coarser `--cell` or more memory.

## What is tied to one place or one aircraft

- The defaults are one aircraft's (`aircraft/vtol-fixed-wing.toml`). Give your own file.
- Some margins come from what that aircraft did in simulation: how far it fell under its line on climbs, how wide it ran at turns.
- The guess that the FAA's obstacle file lacks about one in six stretches of high line was measured in the San Gabriel Mountains.
- [docs/planner.md](docs/planner.md) is written round that one route.

Tried elsewhere so far: one 9 km route over Lookout Mountain, Tennessee (75 seconds). It went round the national military park, found the
500 kV and 161 kV lines and Chattanooga's Class C, and said that the scans there were too sparse to search for wires.

## Fire

Whether fire danger says no to flying today is a separate, smaller tool: [weather-fire-risk](https://github.com/tom-f-oconnell/weather-fire-risk).

## Tests

    pip install -e .[test] && python3 -m pytest -q      # about 2.5 minutes, no network
