# The way there, round restricted airspace and over power lines

> This was written while planning one route for one aircraft: from the foothills above Pasadena, California to Horse Flats in the San Gabriel
> Mountains, for "the carrier", a 24.5 kg fixed-wing that takes off on rotors (`aircraft/vtol-fixed-wing.toml`). Its numbers come from
> simulated flights, and nothing has been built or flown. Read it as a worked example. What is known to hold only there is listed in the
> README under "What is tied to one place or one aircraft".

`routeplan/` plans a flight between any two places in the United States. It keeps out of the airspace that drones may not enter, crosses power lines only
with room over their wires, stays clear of whatever the government's laser scans saw standing on the ground, keeps between a lowest and a highest height
above the ground, and asks for no slope or turn that the aircraft can't fly. Then it draws every restriction and power line near the route on a map, each
with a number, and lists them by what became of them: avoided, flown over with room, flown through, nearby, not in force at that time, or over or under us.

```
make example     # foothills to Horse Flats, to out/route/index.html
python3 -m routeplan 34.206,-118.130 34.342,-118.009 --title "Foothills to Horse Flats" --names Foothills "Horse Flats"
python3 -m routeplan 34.206,-118.130 34.342,-118.009 --when 2026-12-30T09:00   # only what's in force for the three hours from then
python3 -m routeplan 34.206,-118.130 34.342,-118.009 --allow "Rose Bowl"       # no game today
python3 -m routeplan --check out/route/route.csv                             # the same route again, against today's restrictions
python3 -m routeplan 34.206,-118.130 34.342,-118.009 --lowest 60 --wind 3 --rate 3 --delay 1    # other limits, and another wind to plan for: see below
python3 -m routeplan --check out/route/route.csv --wind 7                    # can that route be held with 7 m/s of wind behind it?
python3 -m routeplan 34.206,-118.130 34.342,-118.009 --no-scan                  # without the laser scans: every wire as high as it could be
python3 -m routeplan 34.206,-118.130 34.342,-118.009 --find-wires route         # search the scans for wires on no map all along the route, not only round its ends
python3 -m routeplan.scan 34.3318,-118.0048 --within 300 --follow 6000 --out wires.geojson   # the wires a scan saw round a place, mapped or not, followed where they lead
```

It writes `index.html` (the map, the heights and the list, in one file), `route.geojson`, `route.csv` (lat, lon and metres above the sea, with turns
already rounded: this is what the flight simulation reads) and `route.waypoints` for ArduPilot's ground stations. It ends with 1 if the
route breaks a rule or a height, or anything couldn't be checked, so that other programs can refuse to fly on it. The first run for a place fetches
the laser scans along its power lines and its route into `out/scan`, about 0.6 GB for this one, and later runs read them from the disk. A run takes
about four minutes and up to 8 GB of memory, and about eight minutes with `--find-wires route`, which is how `make example` runs it. Where the long way
round is searched too it is 11 GB. `--wind 0`, for still air, takes 5 GB.

![The map and list for the foothills to Horse Flats](media/airspace.jpg)

## Where the restrictions come from

The B4UFLY apps have no public service of their own: the FAA [licenses companies](https://www.faa.gov/uas/getting_started/b4ufly) to make them,
and one of them (Aloft) sells access. But nearly all the data behind them is published by the FAA itself, free and without a key, and that is what this reads, new
each time it runs. A source that can't be read is reported as not checked, never as "nothing there". Where the data leaves something unclear (a height, a time, a new
kind of area) it is taken the careful way: from the ground up, always in force, closed.

| Kind | Read from | The rule | What the route does |
|---|---|---|---|
| Class B, C and D airspace, and Class E where it reaches the ground for an airport | FAA [drone data](https://udds-faa.opendata.arcgis.com/), `Class_Airspace` | needs FAA authorization ([14 CFR 107.41](https://www.ecfr.gov/current/title-14/section-107.41)) | stays 200 m outside. The list says what the FAA's facility map would approve there, and how |
| Prohibited and restricted areas | the same, `Special_Use_Airspace` and `Prohibited_Areas` | closed, or needs the permission of whoever controls it (107.45) | stays out. Treated as always in use |
| National security drone restrictions, full and part time, and national defense airspace | the same: `DoD_Mar_13` and two more | no drones from the ground to 400 ft (99.7) | stays out |
| Temporary flight restrictions: fires, events, VIPs, hazards | [tfr.faa.gov](https://tfr.faa.gov/): the shapes, and each notice's own file for its times and heights | closed while in force (107.47) | stays out. With `--when`, only of those in force then |
| Stadiums | FAA `Stadiums` | no drones within 3 nautical miles up to 3,000 ft, from an hour before to an hour after big games and races (99.7) | stays out, as if there were always a game: nobody publishes the times. `--allow "Rose Bowl"` on other days |
| Airports and helipads outside controlled airspace | FAA `US_Airport`, and those it lacks from [OurAirports](https://ourairports.com/data/), which volunteers keep | not closed, but don't get in the way (107.43) | keeps 2 km from airports and 500 m from helipads where that costs little. Our own margin |
| Wilderness | [Wilderness Connect](https://wilderness.net/), all four agencies | no taking off or landing ([36 CFR 261.18](https://www.ecfr.gov/current/title-36/section-261.18) in national forests) | goes round where that costs little: flying over is legal, coming down in it isn't. An end of the route inside one is an error |
| National park land | the Park Service's boundaries | no taking off, landing or flying from it (36 CFR 1.5) | the same |
| Military operations areas and training routes, warning and alert areas | FAA `Special_Use_Airspace`, `MTRSegment` | legal to fly in | only drawn and listed |

Class E's extensions and Class E that starts higher up need no authorization, so they are left out, and so are the rings where aircraft must carry transponders.
The FAA also lists temporary restrictions that it doesn't draw. Those for the states the route is in stop the program with 1 until a person has read them. A dozen
standing ones for the whole country are named at the foot of the page.

The colours on the map are five that stay apart for people who see colour differently, so stadiums share the temporary restrictions' colour and are hatched.
Every shape also carries its number from the list.

## Power lines, and what stands on the ground

Three public sources say where power lines are. None needs a key, and all three are read on every run:

| Source | What it has | What it lacks |
|---|---|---|
| OpenStreetMap, as [Overture Maps](https://docs.overturemaps.org/) republishes it every month | lines of every size, with their voltage where someone mapped it, and towers and poles. In the 23 by 27 km round this route: 218 km of high-voltage line, 9 km of smaller lines on towers and 24 km of small ones on poles | most small lines on wooden poles, and any heights |
| The federal map of [transmission lines](https://services1.arcgis.com/Hp6G80Pky0om7QvQ/arcgis/rest/services/Electric_Power_Transmission_Lines/FeatureServer/0) (HIFLD) | lines of 69,000 volts and up, with the stations at their two ends | anything smaller. Here it adds names and voltages, and 600 m of line that OpenStreetMap lacks |
| The FAA's obstacle file, `Digital_Obstacle_File` | masts, towers, and wire spans that hang high over valleys: how high, how exactly that's known, and how each is marked and lit | nearly everything under 200 ft, and some of what's over it: of the 318 stretches where a big line here hangs more than 61 m over the ground, it has nothing within 1 km of 53 (`python -m study.wire_heights`) |

A line that two maps have is counted once. A line whose voltage nobody mapped counts as high voltage. A wire span in the FAA's file with no line near it
on either map is taken to reach 500 m to every side, as nothing says which way it runs.

**How high the wires hang** is published by nobody. So there are two answers, and the page says which one it used at every crossing:

- **Measured.** The USGS scans the country with lasers from aircraft ([3DEP](https://www.usgs.gov/3d-elevation-program)) and publishes every point on
  [Amazon's public storage](https://registry.opendata.aws/usgs-lidar/). Wires and towers are in those points. `routeplan/scan.py` reads only the files
  over the places it needs, at points about 4 m apart: roughly over the whole area, closely along every power line before the route is sought, and
  closely along the route once it's found. Of each line it takes the highest thing within the line's own width, and adds 9 m: 4 m because it reads
  only some of the points, and 5 m because wires hang higher on a colder day and a thin top wire can be missed.
- **Assumed**, where no scan has looked. A hanging wire is nowhere above the straight line between its two ends. A tower more than 200 ft (61 m) tall has
  to be reported to the FAA before it's built ([14 CFR 77.9](https://www.ecfr.gov/current/title-14/section-77.9)), so towers are taken to be no taller.
  That is an assumption: the rule is about the tower where it stands, not about how high its wires end up over a valley, and the FAA's file doesn't
  claim to be complete. A line's wires are taken to be as high as the straight line between the tops of two 61 m towers, standing wherever along the
  line makes it worst, up to 1,600 m apart (800 m for lines under 100,000 volts). That is higher than the wires really are: at half of the places
  that the scan measured, by more than 45 m. The towers that OpenStreetMap has on a line aren't used for this. At two places here the scan shows wires 113 and 128 m over the ground
  where the map has a tower on the line, which is 50 m and more over the tallest that a tower there is taken to be: lines share their corridors, and that
  tower is another line's.

**What the route does with them:**

- Within the line's width and 50 m more to each side (`--beside`), it is at least 45 m over the highest that a high-voltage line's wires could be
  (`--over-high`), and 30 m over a smaller line's or a mast's top (`--over-wires`). Like `--clear`, this is never given up: if the room can only be had
  over 400 ft, the route goes over 400 ft there and says so.
- A high-voltage line is crossed and left, not flown along: being within 175 m of one costs three times as much as flying elsewhere. From the foothills
  to Horse Flats the route crosses seven of them, in three places, each once and at 73 to 87 degrees.
- An end of the route that near a line is an error: no place to take off or land.
- Everything else that the scan saw within 50 m of the route, trees and wires that no map has, counts like the ground: the route stays 30 m over it.
- The five tallest things under the route that no map explains are listed with a link to look at each from above. Most are big trees. A line on no
  map would show up there too.

High-voltage lines get more room because they are much the worse to hit: a fire, and the power for a city. And the carrier has been up to 20 m under its
line while climbing in simulation. The numbers 45, 30 and 9 are ours, not from any rule.

**What has burned since.** A scan is a picture of the days it was flown. So the planner also reads two lists of wildfires, the country's list of big ones
([MTBS](https://www.mtbs.gov/)) and California's of every size (CAL FIRE), and names each fire along the route that was out after the scans it read
were begun, with the length of route inside it. It changes nothing about the route. Burnt trees are lower than the scan has them, which errs the safe
way, but power lines that burn are built again, sometimes on taller poles or another way, and those no scan from before can show. Here it names the
Eaton fire of January 2025, a year after the scan: it burned the place to take off and the first 3.2 km of the route.

### Wires that no map has

Small lines on wooden poles are mostly on no map, so the scan is searched for the wires themselves (`scan.strung`). That takes the scan's points
1.6 m apart, about 8 to the square metre here, which is too many for a whole region. So it's done where it counts: within 600 m of each end of the
route always, where the aircraft comes down through the height of poles, and within 100 m of the whole route with `--find-wires route`. A wire is
picked out by its shape:

- its points hang in clear air: little within 4 m to any side at their own height, next to nothing from 2 to 3 m under them or 2 to 4 m over them,
  and all the ground within 3 m is at least 2.5 m below. So not the top of a tree, the tips of brush, or the rim of a cliff;
- seen from above they are on one straight line for 30 m or more, with no gap over 12 m;
- seen from the side they are on the smooth curve of a hanging wire: over a typical 32 m of it, no more than 0.35 m off a parabola.

Wires side by side or end to end are one line. A line that runs along one the maps have is that line's own wires. The rest are drawn dotted and
listed as "Wires on no map" with the heights the scan saw, and the route keeps 30 m over the highest of them, as over a small line on a map.

One row of points alone is only listed as a wire if it is also thin seen from above, within 0.2 m of straight. The tips of trees in a row down a
slope can pass every test above, but they are a metre wide. Such a row is shown apart, as something that could be a wire, with a link to look at
the place from above. The route keeps 30 m over it either way, as over everything else the scan saw.

![Wires on no map round Chilao, on an aerial photo with the route](media/chilao-wires.jpg)

**What it found here.** Round Chilao, 9.5 km of line that none of the three maps has: mostly three wires side by side, 9 to 23 m over the ground,
and up to 46 m where they cross a gully. The route crosses them three times in its last 4 km, 34 m or more over the wires, and the nearest is
1.1 km from the landing place at Horse Flats. By the place to take off, a line of two wires 13 to 15 m up runs for 850 m along the edge of the
houses, 214 m away. Along the whole route it found 17 lines of wires, 10 km of line, 7 of them on no map, and 4 rows that could be a wire.

**What it can't do.** Wires among trees and over roofs are often missed: by the place to take off it finds the line along the edge of the houses
and few of the wires along the tree-lined streets behind it. So it finds lines, not every wire, and finding none proves nothing. It needs about 4
points to the square metre and says so when a scan has fewer. Two wires less than a metre apart can be taken for one, so "3 side by side" is three
or more. And a line built since the scan isn't in it.

**Marker balls** are no guide to where lines are. The FAA's file says how each of its obstacles is marked: of the 99 wire spans it lists round this
route, 91 carry balls, and they are the spans high over the canyons. Lower lines, and every small one, have none. The list on the page says for each FAA
obstacle whether it has balls or lights, for a person who goes to look. Nothing aboard looks for them.

### What was checked

All against the 2023 scan of Los Angeles County (`CA_LosAngeles_1_B23`, flown September 2023 to January 2024), on December 29, 2026:

- **The scan agrees with the FAA** at the four wire spans compared: for one that the FAA gives as 152 and 158 m over the ground, the scan has 152 m.
- **Reading only some of the points loses little.** At five places 500 to 600 m across, with 13.8 million points in all, 16 points are more than 3 m
  over the highest that the reader kept within 25 m of them. Each of those is one point alone in the air.
- **The assumption holds.** At 11,450 places along the lines that the scan measured, its highest point is over the assumed height at three, by 1.9 m at
  most. With the towers on OpenStreetMap trusted, it had been 31 places, by up to 32 m.
- **A trap in this scan.** Its makers filed every point more than about 150 m over the ground as a fault, "high noise", and the highest wires with
  them: 2,490 such points at one crossing. Dropping that class, as is usual, hides the highest wires. Keeping all of it keeps birds. So the reader keeps
  such points where six or more make one thing, or three that touch something else, and drops the rest. Another scan may have another trap.
- **The maps against a year of helicopters.** The other-aircraft work has 3,819 positions here of the two operators that patrol power
  lines, flying low and slow. 58% are within 50 m of a mapped line and 78% within 300 m, so the big lines are where the maps say. Of the rest, one
  cluster of 549 positions on four days is at one spot in Altadena (34.205, -118.154), about 1 km from the route, and looks more like a place to
  land than a line. Three smaller ones, all on December 27, 2026, are in the mountains where no map has a line: at 34.258, -118.093, at 34.249, -118.067
  and at 34.332, -118.005, which is 1.2 km south of Horse Flats.
- **All three of those places have wires in the scan.** The third is at a bend of the line round Chilao in the picture above: the helicopter
  hovered 17 m over the ground there, 60 m from the bend. At 34.249, -118.067 there is 1.1 km of line with two or three wires, up to 39 m over the
  ground and 1.7 km from the nearest line on a map. At 34.258, -118.093 a line of three wires is on a map for part of its way, and beyond
  that only its poles are: there it crosses a canyon 68 m over the ground. Neither is within 900 m of the route.
- **The wire search finds nothing where there is nothing.** In three squares of forested wilderness, a square kilometre each, it found no wire
  (round 34.300, -117.960, round 34.262, -117.985 and round 34.365, -117.935). With its two counts of what may be under and over a point loosened
  from 6 to 10, it found four there, each a clump of points on a few treetops.
- **It finds the lines that maps have.** Within 700 m of the place to take off: all three 220 and 230 kV lines from edge to edge, 26 to 107 m over
  the ground and up to 150 m.
- **What it first listed along the route was checked.** Of ten lines, six are stretches of the lines in the picture above, or of the line along
  the houses by the place to take off. Two were looked at from the side, in all the scan's points near them, and were not wires but the tips of
  trees in a row down a steep slope, 36 and 41 m long, 26.6 and 26.9 km along. Each was one row alone and a metre wide, which is where the rule
  above comes from. Two short single wires weren't settled: one at the end of a line round Chilao, the other among the houses. With the rule, the
  two rows of treetops are among the four that are shown apart.

## Lines that no data has

Every big line is on two maps, and the laser scan has its real wires. What the data misses is small lines on wooden poles, lines built since the scan,
and wires too thin for it. This is the plan for those:

| What could be missed | What covers it | Who |
|---|---|---|
| A small line on no map | The scan first. It is [searched for the wires themselves](#wires-that-no-map-has) round both ends, and all along the route when asked: what that finds is drawn, listed and flown over with 30 m. And the route stays 30 m over everything else the scan saw within 50 m, so a wire that the search missed but the scan caught still counts like the ground. Then height: wooden poles are under 25 m, and the route is at least `--lowest` over the ground. But no height is over every wire that could be there. Across a gully a wire hangs far higher over the ground than its poles are tall: the 36 small lines that are mapped here (15 km of them seen by the scan) reach 69 m, 1.3% of their length is over 61 m and 6% over 50 m, counting a tree beside a line as wire (`python -m study.wire_heights`). So 70 and 75 m are over all of those, and 60 m isn't. The FAA's file doesn't help: it lacks one in six of the high places of the big lines | the planner |
| A line on no map across a gorge, below its rims | The scan again, and the tallest unexplained things it saw are listed to be looked at | the planner, then a person once for each route |
| A line built since the scan, or a wire too thin for it | Nothing in the data. Before a route is first used, look at each crossing and each listed thing from above (the page links to them), and fly it once at the top of its heights with a camera recording, to look through for poles and cut lines through the trees. Plan again before each flight: the maps are read new every run, and `--check` holds an old route against them | a person |
| The two ends, where it comes down through the height of poles | An end near a mapped line is an error, and the scan is searched for wires within 600 m of each end. That search misses wires among trees, so a person still walks 200 m round each place once, and looks up | the planner, then a person |
| The Mini's flights at the crag, far under pole height | Not this planner's. The crag has its own survey flight, and the Mini can't see wires | the person flying it |

Not worth adding to the aircraft, so far: nothing cheap sees a thin wire far enough ahead at 23 m/s (51 mph), when stopping or turning away takes 200 to 300 m.
Helicopters carry a receiver that hears the hum of a live line. A coil and an amplifier could do that for a few dollars, but nobody here has tried it,
and a dead line is silent.

## How high, how steep, how tight

The settings are the carrier's unless told otherwise:

| Setting | By default | Why |
|---|---|---|
| `--lowest` | 75 m above the ground straight below | its parachute needs about that in cruise. `make example` asks for 70 m, which was chosen for the carrier on December 29, 2026 |
| `--highest` | 120 m | the law stops at 400 ft, 122 m (107.51) |
| `--rather` | `low` | where a route can't be both over its lowest height and under 400 ft, which is where the ground rises or falls faster than it can follow, at a ridge or a step: `low` keeps the law and passes the high ground under its lowest height, `high` keeps its lowest height and is over 400 ft beside it. `make example` asks for `high`: see [below](#foothills-to-horse-flats) |
| `--arrive` | 75 to 90 m above each end | it goes from its wings to its rotors there, which needs the parachute's 75 m whatever `--lowest` is, and every metre more is a metre to come down on the rotors |
| `--straight` | 400 m | within that of either end the route doesn't turn if it can help it: the carrier gets onto its wings along the first of them, and needs up to 300 m to stop |
| `--clear` | 30 m above the highest ground, and above whatever a laser scan saw standing, within 50 m to any side | being off the line, and trees where no scan has looked. Never given up |
| `--beside` | 50 m to each side | how far off its line it may be. In simulation the carrier was within 29 m of it in still air, and up to 86 m off it at turns that were too tight for the wind behind it |
| `--over-high`, `--over-wires` | 45 m over a high-voltage line's wires, 30 m over other lines and masts | see [above](#power-lines-and-what-stands-on-the-ground). Never given up |
| `--airspeed`, `--bank` | 23 m/s through the air, banking 30 degrees | its cruise at these heights (21 m/s on its airspeed tube), and 5 degrees less than its autopilot allows, which is what it gets back to its line with. They make its tightest turn: 93 m radius in still air |
| `--rate`, `--sink` | 4 m/s up, 3 m/s down | what a route may count on it climbing, which is half a metre a second under the most that its autopilot may ask for (`TECS_CLMB_MAX`, 4.5 on its route flights), and what it sinks with its motors idle. In still air only the second limits a route: 13%. See [Wind](#wind) |
| `--delay` | 3 s | how late its autopilot follows the line it is given (`TECS_HDEM_TCONST`). No route is planned differently for it: the page says where it leaves the aircraft, and the room over the ground, trees and wires has to cover that. See [Wind](#the-autopilot-follows-its-line-late) |
| `--wind` | 5 m/s (11 mph), as forecast for 10 m above the ground | the wind from any side that the route has to be flyable in: about what the battery allows on the way home. See [Wind](#wind) |
| `--lag`, `--hang` | 10 m under its line going up, 30 m over it coming down | how far that wind may take it from its line where the route is steeper than it can then climb or come down |
| `--margin` | 200 m outside closed areas | being off the line |

`--steepest` and `--turn` give the slope and the turn that an aircraft holds in still air directly, in place of the numbers they are worked out from.

Everything is priced in metres of level flight, and the cheapest way wins: a metre of climb costs 8, a metre inside a closed area 300, a metre over the highest
allowed height or under the lowest 10, both rising with how far, and a metre near a high-voltage line 3. So there is an answer wherever the ground allows one at
all, and it says which limits it breaks.
The search goes over places 75 to 85 m apart and heights a few metres apart. First it looks as if the aircraft could turn on the spot. Then, where turns are limited, it
also keeps the heading, one of eight, and lets it change by 45 degrees only after it has been held long enough for a turn of that radius to fit in the corner. Corners
are cut where that costs no more, then rounded, and last the heights are put right every 10 m along the line.

### Wind

Wind behind an aircraft makes it faster over the ground. It banks no further and climbs no faster for that, so its turns get wider and the slopes it can
hold get gentler. A forecast is for 10 m above the ground, and a wind of 5 m/s (11 mph) there is 8.5 m/s at cruise height (`ALOFT` in `plan.py`). With
that behind it the carrier does 31.5 m/s (70 mph) over the ground: its 93 m turn becomes 175 m, and its 13% becomes 9.5%.

The routes that were planned for still air have been flown in simulation with that wind from the south-west. The
carrier was thrown up to 86 m to the side at turns, where the planner had looked 50 m. That is the first thing that planning for wind cures: flown in
the same wind, a route planned for it was at most 34 m to the side.

Slopes are the second. The planner's sums (`plan.astray`, `plan.steady`) take an aircraft that follows its line exactly, except that it climbs no
faster than `--rate` and comes down no faster than `--sink`. A 13% line asks for 3 m/s in still air and for 4.1 m/s with that wind behind it, so
everything turns on which of the two the aircraft has to spare:

- **Coming down, the carrier has 3 m/s,** with its motors idle. With the wind right behind it on every way down, the still-air routes leave it 47 to
  50 m over its line on their longest descent.
- **Going up, it has 4 m/s,** and the same routes then leave it 1 to 2 m under its line. An aircraft with 3 m/s would be 47 to 50 m under on their
  longest climbs (25 to 30 m in one steady wind from its worst side).

"Right behind it everywhere" is `plan.astray`: wind in mountains isn't steady. It follows the ground, and by day it tends to blow up the canyons that
a route climbs through, turning as they turn. `plan.steady` is one steady wind from one bearing, which on a route that turns is behind it on some
legs only. `--wind` plans for the first: a wind of that strength right behind the aircraft everywhere, flown either way. That is the careful end. A
route that only had to hold a steady wind would need less height, and the planner can't yet plan for that.

Which climb the carrier has was got wrong here twice on December 29, 2026, so:

- **`--rate` is half a metre a second under the most that its autopilot may ask for** (ArduPlane's `TECS_CLMB_MAX`). Asked for a climb at that
  limit, the carrier settles about that much short of it. Flown with a limit of 3 m/s on a route whose line asked for 3 to 4, it climbed 2.4 to
  2.6 m/s, fell 44 m under its line and was 16 m over the ground at its lowest.
- **The carrier's flights along routes have a limit of 4.5 m/s, so 4 is what a route may count on.** All of them have had it but three, which
  were flown to try 3 and 4. `flight/carrier.parm` says 3 as this is written, which only its other flights use, and this page first took 3 for the
  routes too. The routes below that were planned for a climb of 3 m/s start their climbs earlier than the carrier needs.
- **A sum is as good as the climb it is given.** For that flight, the sum with 3 m/s says 27 m under its line and the sum with 2.5 m/s says 50 m.
  Flown, it was 44 m.
- **Late on the way home it has little more than that.** By the carrier's performance sums it climbs 4.2 m/s at full power with a quarter of its
  battery left, and 3.6 m/s with 15%.

What the planner does about the wind:

- **Turns are as wide as that wind needs.** That costs little length and a good deal of height: a wide turn can't follow a canyon, so more of the
  route is over 400 ft or under its lowest.
- **Slopes stay as steep as it holds in still air, but only for as long as it can keep up.** Going up, it may fall no more than `--lag` under its
  line, 10 m: its room over the ground, trees and wires has to cover that. Coming down, it may hang up to `--hang` over its line, 30 m: that costs no room
  over anything, and takes it over 400 ft for a while where the line is near that. Where a climb is too long, it starts earlier, and a descent ends
  later (`plan.eased`), which again is height outside the band.
- **Where that makes the route more than 2% dearer, the long way round is tried too:** a route that is nowhere steeper than the aircraft climbs in that
  wind. The cheaper of the two is kept, as the search counts cost. `--short` keeps the first whatever it costs, which is what a battery may want: the
  way round is 41 km here.
- **Climbing and coming down are told apart** (`--rate`, `--sink`). With 4 m/s up and 3 m/s down it is the ways down that have to be eased for
  the wind, and the climbs hardly at all.

#### The autopilot follows its line late

ArduPlane doesn't steer for the height of the line it is given. It limits how fast that height may change, smooths what is left over 3 s
(`TECS_HDEM_TCONST`), and steers for the result. In three flight logs of December 29, 2026 the carrier is on that smoothed height to 1.7 to 1.9 m
(root mean square; 7 m off at the most). So on a slope it is 3 s of that slope's climb under its line going up, and as much over it coming down: 9 m
on 13% in still air, 12 m with 5 m/s behind it. That is in every route, whatever it was planned for, and it was most of the "13 to 17 m under its
line on climbs" that the first flights in wind showed.

- **What it does to the heights.** The route for wind that keeps 70 m is nowhere planned under 70 m, and 1.7 km of it is planned over 400 ft.
  Flown there and back in 5 m/s from the south-west, it was 54 m over the ground at its lowest, up to 14 m under its line, and over 400 ft for 2.9 km
  each way. `plan.followed` works that out for any route, with the wind planned for right behind it everywhere: here up to 15 m under its line and
  39 m over it, and 55 m over the ground at its lowest. The page and the printed summary say so.
- **What it does to the room over wires.** With the route's heights as the autopilot would fly them in that wind, given back to `--check`: the
  three 220 and 230 kV lines 2.6 km along are crossed 41 to 43 m over the highest that their wires could be, where 45 m is planned. A small power
  line 20.4 km along is crossed 18 m over, where 30 m is planned, and wires that no map has, 31.0 km along, 27 m over. The least room over anything
  that the laser scan saw is 18 m, 11.3 km along. That is what the room is for, and it takes 12 of the 30 m.
- **The cure is on the aircraft, and it has it.** Since December 29, 2026 every route flight gives the autopilot each height 3 s of flying early, at
  the speed over the ground that the wind expected gives there (`sooner` in `flight/route.py`; `flight.trip --sooner 0` flies the line as planned).
  The planner can't do that, because one line is flown both ways. Flown so, there and back, this route was at most 8 m under or over its line in
  5 m/s from the south-west and in still air, 57 m over the ground at its lowest (54 m without), and over 400 ft for 3.1 and 2.3 km (2.9 and 2.9 km
  without: it is early over the crests too). So count 8 m off the room over wires in place of 12: about 37 m over the high-voltage wires and 22 m
  over the small line. A shorter `TECS_HDEM_TCONST` did as well and cost 1.9 points of battery, so it stays 3 s. A wind other than the one expected
  takes 3 s of the difference: 2 m of height on a 13% slope for 5 m/s. See the simulation.
- **`--delay` tells the planner what the autopilot has.** It plans no differently for it: the delay is in what the page says of a route, not in the
  route. The page's figures are for a mission that doesn't lead its heights, so for the carrier they are now the careful end.

The page and the printed summary say what wind the route as drawn can be held in, and how far under and over its line the wind planned for takes it,
with the autopilot's delay and without.
If that is less wind than was asked for, the program ends with 1, and it also says what one steady wind of that strength does at the worst, from which
bearing and where: that is the flight to try in simulation. `--check route.csv` says it for any route, and `--wind` there asks about another wind.

### Foothills to Horse Flats

As of December 29, 2026, with power lines, the laser scan and wires on no map counted (`--find-wires route`). Of airspace, only the
Rose Bowl's ring at the start is in the way, and the routes pass about 300 m outside it. They keep 500 m off the helipad at Barley Flats.

| Planned for | Lowest | Length | Climbs | Over 400 ft | Under its lowest | By its climb and sink, with 5 m/s behind it everywhere |
|---|---|---|---|---|---|---|
| Still air | 60 m | 34.5 km | 1,870 m | 0.4 km, by up to 22 m | nowhere | 1 m under its line, 50 m over it on its longest way down |
| | 70 m | 35.3 km | 1,898 m | 0.5 km, by up to 22 m | 0.1 km, down to 65 m | 2 m under, 47 m over |
| | 75 m | 34.8 km | 1,874 m | 0.4 km, by up to 22 m | 0.4 km, down to 59 m | 2 m under, 48 m over |
| 5 m/s (11 mph) from any side, for an aircraft that climbs 3 m/s (`--rate 3`) | 60 m | 35.6 km | 1,950 m | 2.2 km, by up to 60 m | 0.5 km, down to 41 m | 10 m under, 10 m over, if 3 m/s is all it climbs |
| | 70 m | 34.6 km | 1,941 m | 1.9 km, by up to 63 m | 1.2 km, down to 41 m | the same |
| | 75 m | 35.4 km | 1,958 m | 2.3 km, by up to 67 m | 1.5 km, down to 50 m | the same |
| The same wind, for the carrier, which climbs 4 m/s (the default) | 60 m | 35.6 km | 1,991 m | 0.9 km, by up to 55 m | 0.6 km, down to 41 m | 2 m under, 30 m over |
| | 70 m | 34.6 km | 2,006 m | 1.0 km, by up to 63 m | 1.0 km, down to 41 m | 2 m under, 30 m over |
| | 75 m | 35.4 km | 2,019 m | 1.1 km, by up to 67 m | 1.4 km, down to 47 m | 3 m under, 30 m over |
| The same wind, climbing 3 m/s, keeping its lowest height sooner than 400 ft (`--rather high`) | 70 m | 34.6 km | 1,954 m | 2.6 km, by up to 63 m | nowhere | 10 m under, 10 m over, if 3 m/s is all it climbs. For the carrier 1 m under, 10 m over |
| **The same for the carrier: what `make example` makes** | 70 m | 34.6 km | 2,018 m | 1.7 km, by up to 63 m | nowhere | 3 m under, 30 m over |
| 3 m/s (7 mph), climbing 3 m/s | 70 m | 34.8 km | 2,023 m | 1.1 km, by up to 65 m | 1.0 km, down to 41 m | 10 m under, 10 m over |
| 5 m/s, climbing 3 m/s, the long way round | 60 m | 39.2 km | 2,023 m | 0.9 km, by up to 59 m | 0.6 km, down to 41 m | 10 m under, 10 m over |
| | 75 m, without the search for wires along it | 41.1 km | 2,117 m | 0.9 km, by up to 34 m | 1.6 km, down to 54 m | 10 m under, 10 m over |

The three sets of three are in the project's files as `route-60m-still-air.csv`, `route-70m-wind-5-climb-3.csv`, `route-75m-wind-5-climb-4.csv` and so on.
On December 29, 2026 the lowest height chosen for the carrier was 70 m, and `make example` makes the 70 m route that keeps it:
`route-70m-wind-5-climb-4-keeps-70m.csv` (`route-70m-wind-5-climb-3-keeps-70m.csv` is the same for a climb of 3 m/s). At 60 m and 75 m the planner's
own pick for a climb of 3 m/s was the long way round, and `--short` made the ones in the table: 4 to 6 km less to fly, for about 1.4 km more over
400 ft. At 70 m it picked the short one itself. By the planner's count the routes for wind are between 1% less and 5% more work than the still-air
ones, there and back.

The last column is a sum (`plan.astray`), not a flight, and [the autopilot's delay](#the-autopilot-follows-its-line-late) comes on top of it: 9 to 12 m
under the line on steep climbs and as much over it on the way down. The simulation has flown four of these routes there and back,
once each, with a climb limit of 4.5 m/s:

| Route at 70 m | Wind | Battery left | Lowest over the ground | Over 400 ft, out and back | Furthest under its line | Furthest to the side |
|---|---|---|---|---|---|---|
| Planned for still air | none | 23.9% | 60 m | | 9 m | |
| For wind, climbing 3 m/s, 400 ft first | 5 m/s from 223 degrees | 20.0% | 36 m, where its line is 41 m | 2.9 and 2.9 km | 12 m | 32 m |
| For wind, climbing 3 m/s, keeping 70 m | none | 27.3% | 60 m | 2.8 and 4.2 km | 8 m | 19 m |
| | 5 m/s from 223 degrees | 19.4% | 56 m | 3.4 and 4.0 km | 12 m | 34 m |
| **For wind, for the carrier, keeping 70 m** | 5 m/s from 223 degrees | 19.4% | 54 m | 2.9 and 2.9 km | 13 m (14 m with a limit of 4) | |

So a route planned for wind is the cheaper one in still air too, by 3 points of battery. Keeping 70 m buys 20 m at the lowest place for half a point of battery. And
the route planned for the climb that the carrier has is over 400 ft for half to one kilometre less each way than the one that starts its climbs
early, for the same battery. Flown, the carrier is over 400 ft for up to a kilometre and a half more than its line is, each way: that is mostly the delay.

**No way stays between its lowest height and 400 ft all the way** once trees and wires are counted. Before they were, one did, about 37 km long at
75 m. On the still-air route at 75 m, five stretches of 17 to 136 m are more than 400 ft over the ground, by up to 22 m:

- One is where three 220 kV lines cross a canyon together, 2.8 km along: 45 m over their wires is 139 m over the canyon's floor.
- The other four are hops over gullies 40 to 60 m deep, between 7.8 and 8.9 km: the ground falls away faster than 13% and rises again as fast, so the
  route can't dip in and climb out.

**Planning for wind costs height, not length.** The routes for 5 m/s are no longer, and one to three kilometres more of each is outside its heights.
Wide turns are about a kilometre of that: at 70 m lowest, for the carrier's climb, there are 16 stretches over 400 ft where the still-air route has 7, the
worst of them 63 m over for 190 m, 7.7 km along. An aircraft that climbed 3 m/s would have to start its climbs early, which adds about another kilometre
over 400 ft. The carrier needs none of those: by its climb it is never more than 3 m under its line, and what is left is hanging over it on the way down.

**Where the ground is too sharp to follow, something gives.** A route for wind crosses the foothills' ridges in wide turns, and can't climb their
sides or come down them as fast as the ground does. Kept under 400 ft first, the carrier's 70 m route for 5 m/s is planned lower than 70 m at 17 places,
1.0 km in all: ridge crests and steps in the ground, the lowest 41 m over the ground, 3.5 km along. Flown, the one like it for a 3 m/s climb was down to
36 m there, which is lower than the 38 m from which its parachute has opened in time in simulation. Kept over 70 m
first (`--rather high`), it is nowhere planned under 70 m, and is over 400 ft for 0.7 km more: 1.7 km in 22 stretches, and no higher at its highest.
`make example` does the second, because the lowest height was chosen for the parachute and every route is over 400 ft somewhere anyway. A lighter
wind doesn't spare those places: planned for 3 m/s of wind it is still under 70 m for 1.0 km. Which of the two gives way is a choice. For the carrier the lowest height was put first, and `--rather low` turns it round.

A search that was forbidden to go over 400 ft at all still came out 413 m over once its heights were put right. At the old prices (40 over, 15 under)
the search flew 7 km further to save 90 m of this, so the prices came down to 10 and 10. That trade is ours, and can be turned back in `plan.py`.

Three ways out, none of them taken yet. The FAA can be asked for more height in the same waiver that flying out of sight needs: a top of about
200 m (650 ft) covers every route in the table with the wind behind it, and 145 m (475 ft) the still-air ones in still air. Within 400 ft of a structure a drone may fly up to 400 ft over its top
([107.51(b)](https://www.ecfr.gov/current/title-14/section-107.51)), which would cover the power line crossing but not the gorges, and the planner
doesn't count it. Or `--beside` can come down once the carrier is shown to hold its line better, which lowers the rims that count.

The routes planned before power lines were counted (`route-*.csv` from before this date, and `flight/routes/`) pass under or through the height of the
220 kV wires at 2.7 km and of the 500 kV wires near Shortcut Saddle: don't fly them. The routes `*-over-power-lines.csv` clear the wires and can be
held in still air only, as above.

## What it doesn't know

- **Lines built since the laser scan, wires too thin for it or hidden among trees, and small lines where no scan has looked.** See [the plan for those](#lines-that-no-data-has).
  Where there is no scan at all, every mapped line is taken as high as it could be, trees aren't known, and the page says so.
- **Buildings and trees since the scan.** Trees grow about half a metre a year. The scan here is three years old.
- **How the aircraft follows its line.** The planner counts how fast the carrier climbs and comes down, and how late its autopilot is, and says where
  that leaves it with the wind planned for behind it. It doesn't plan the line differently for the delay, and it knows nothing of gusts, of sinking air behind a ridge, or
  of a battery too low to climb 4 m/s. See [Wind](#the-autopilot-follows-its-line-late).
- **The structure rule.** Within 400 ft of a tower a drone may fly higher than 400 ft over the ground (107.51(b)). The page counts those metres as over 400 ft.
- **Game times.** Stadiums always count, unless allowed by name.
- **Notices that aren't temporary flight restrictions**, and anything issued since the last run. Look in a B4UFLY app right before flying.
- **State parks, city and county rules, forest closure orders, wildlife refuges, tribal and private land.**
- **Flying out of sight** needs the FAA's permission in itself (107.31), wherever the route goes.
- **A different way home.** The route is the same both ways, so every stretch has to be one that the aircraft can both climb and come down.
- **Wind on the day, gusts, and wind that the mountains bend or speed up.** A route is for one steady wind, taken as right behind the aircraft
  wherever that is worst, and the page says which. How far it runs under and over its line in that wind is a sum, not a flight, and the first
  flights say that the sum is too careful about climbs for the carrier ([Wind](#wind)): the simulation is the check. `--check route.csv --wind N` says whether a route can be held in another wind.
- **Whether a helipad from the volunteers' list is still there,** or exactly where. The list says which those are.
- **Margins it can't keep.** The search flies in eight headings, so a finer one might find a shorter way, or one with fewer metres outside its heights. In
  steep ground with wide turns it takes four minutes and up to 11 GB of memory. Past about 60 km between the ends the cells get bigger than 85 m.
- **Taking off and landing.** The waypoint file has only the way between: it starts and ends at cruise height over the two places.
