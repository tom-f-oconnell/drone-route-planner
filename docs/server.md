# The server: a map that switches, and a form that plans

    python3 -m routeplan.server                  # then open http://127.0.0.1:8765
    python3 -m routeplan.server --plans DIR      # where plans are kept (out/plans)
    python3 -m routeplan.server --port 9000 --aircraft my-aircraft/

It needs nothing that the planner doesn't: the web server is Python's own, and the map library (Leaflet 1.9.4, BSD) is kept in
`routeplan/server/static/`. The background pictures are fetched by the browser as it shows them, from the USGS, Esri or
OpenStreetMap, so those need the internet. Everything else is on your computer.

It listens on this computer only. `--host 0.0.0.0` opens it to the network, and it has no sign-in: whoever can reach it can start
plans, read them and delete them.

## The map

Each plan is drawn from two files that the planner writes beside its route: `map.json` (route, heights, restrictions, where laser
scans looked) and `wires.geojson` (every pole and wire). Under "Show on the map" each of these switches on and off:

- the route, the way it would take with no rules, and the stretches of it where no laser scan has looked;
- each kind of airspace and land, in the colours of the planner's own page;
- poles and wires. One that is drawn has both of its switches on: where it is known from, and what it is.

| Switch | What it shows |
| --- | --- |
| From: published maps | OpenStreetMap, the federal map of big lines, the FAA's obstacle file. Purple |
| From: laser scans | What was found in the government's laser scans. Orange |
| Poles: on a map | Not seen in a scan, or no scan there |
| Poles: on a map and seen in a scan | Ringed in black |
| Poles: detected in a scan | On no map |
| Poles: suspected | Not seen: taken to be where a measured wire ends or bends. Hollow |
| Wires: on a map | Where a map draws the line. Nobody measured it |
| Wires: measured | The wire itself, as a scan saw it. Thick |
| Wires: assumed between poles | Not measured: a straight line between two mapped poles that stand near each other with no line mapped between them. Dashed |
| Wires: doubtful | A row of points that could be one wire, or treetops. Dotted |

Where a plan has more than 1,500 poles, as one with a town in it has, they are drawn only once the map is zoomed in.

"Where scans were searched for wires" draws the area that was searched. Outside it, a wire on no map can't have been found, so
its absence from the map says nothing.

A plan made before the planner wrote `wires.geojson` has no such file. The map then draws only the power lines and tall things on
the plan's list, and says so.

Under the map are the heights along the way. Moving over them moves a mark along the route. The list beside the map is the
planner's own: a click goes to the thing on the map, and a click on a number on the map goes to its place in the list.

## New plans

"New plan" opens a form with every setting that `python3 -m routeplan --help` lists, made from the planner's own list, so a
setting added there appears here by itself. They are grouped: the aircraft, heights and rules and permissions (the lowest and highest
height, the margin round closed areas, what you have permission for, when the flight is), wind, power lines and laser scans, and
the search. The two ends are typed as latitude and longitude or picked on the map. Speeds are shown in mph and heights in feet
beside what is typed.

- **Start from an aircraft file** fills the form in from a file in `aircraft/`, or in a folder given with `--aircraft`.
- **Save these settings as my defaults** keeps them in this browser (localStorage), and the form starts from them from then on. The
  time of a flight and what it has permission for aren't kept: they belong to one flight.
- **Download these settings as an aircraft file** gives a TOML file that `--aircraft` reads.

One plan is made at a time, by running `python3 -m routeplan` as a program of its own, and the rest wait their turn: a 35 km plan
takes six to nine minutes and up to 11 GB. While one is made, the page shows the stage it is at, a bar, and a guess at the time
left. The guess comes from how long each stage took in the plans this server has made before, scaled to the distance between the
two ends. Before it has made any, it comes from a rough table in `app.py` (`GUESS`), and the page says which. The first plan of a
place also has to fetch its laser scans, which the guess doesn't know. The planner doesn't work out a route bit by bit, so there
is no line growing across the map: what is drawn as it goes is each whole way as it is found, first the way with no rules, then
the way before the close look at the laser scans, then the plan.

"Stop this plan" ends the planner that was started for it. A plan that fails keeps what the planner said, and can be changed and
tried again.

## What a plan's folder holds

`out/plans/<time>-<title>/`: `request.json` (what was asked, and the planner's arguments for it), `status.json` (how it went and how
long each stage took), `log.txt` (what the planner said), and the planner's own files: `index.html`, `map.json`, `wires.geojson`,
`route.geojson`, `route.csv`, `route.waypoints`, `drafts.json`. A folder of a plan made on the command line can be put there too:
`python3 -m routeplan A B --out out/plans/mine`.

## Where it stops

- One computer, one plan at a time, no accounts. It is a tool for the person running it, not a public site.
- The time left is a guess. In steep country the search for a way can take several times longer than in flat country of the same length.
- It can't check a route from before against today's restrictions (`--check`): that is still for the command line.
