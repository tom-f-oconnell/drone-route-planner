# Poles and towers: what is known of them, and how far to trust it

December 30, 2026. The planner now keeps every pole, tower and mast it knows of, writes them to `wires.geojson` beside the route, and
can count the law's extra room over the ones that are certain. This page says how each kind is found and how well that was tested.
`study/pole_test.py` makes the numbers; its results are in `study/results/pole_test_2026-12-30.jsonl`.

## Four kinds

| In the file | What it is | What the planner does with it |
|---|---|---|
| `published` | A map has it (OpenStreetMap's poles and towers, the FAA's obstacle file). No laser scan saw it standing, or none looked. | Its line is crossed with room over the wires, as before. |
| `confirmed` | A map has it, and a scan saw it standing there: for a pole a thin column within 8 m, for a tower or mast something 10 m or taller within 15 m. | The same, and with `--structures` the law's room over it counts. |
| `detected` | On no map. A scan shows a thin column with one of the scan's wires at its top. | Drawn. The route already keeps its room over everything a scan hit. |
| `suspected` | On no map. A thin column 8 m or taller with no wire seen at its top, within 15 m of a line. | Drawn. |

Wires are `published` (a map's line), `measured` (the scan's own points, with heights) or `assumed` (a straight line between two mapped
poles with no line mapped through them, each to its nearest one or two within 150 m: nobody measured or mapped a wire there).

## How a pole is found in a scan

Space is cut into one-metre boxes. A column is a square metre with points from 2 m over the ground up to 6 m or more, with few gaps,
while the boxes 2.5 to 4.5 m to every side of it are nearly all empty. A tree fails that for its crown, a wall for its length. A
column alone is no pole: dead trees, lamp posts and snags are columns too. It counts as a pole when one of the wires that the wire
finder found passes within 4 m of it near its top.

## How well: against poles that a map has

Sixteen places across the country, a square of 500 m in each, where OpenStreetMap has poles or towers. Eight had a scan that the finder
reads at 4 points to the square metre or more.

| Place | Mapped wooden poles | Found as a pole | A column there at all | Mapped towers | Found | Poles reported that no map has |
|---|---|---|---|---|---|---|
| Chilao, California | 2 | 2 | 2 | | | 12 |
| Altadena, California | | | | 4 | 1 | 40 |
| Santa Cruz, California | 15 | 8 | 9 | 3 | 0 | 14 |
| Marin, California | 33 | 0 | 21 | | | 0 |
| Portland, Oregon | 6 | 3 | 3 | | | 93 |
| Flagstaff, Arizona | 62 | 5 | 34 | | | 41 |
| Asheville, North Carolina | | | | 3 | 1 | 25 |
| Duluth, Minnesota | 19 | 14 | 15 | | | 36 |
| **All** | **137** | **32 (23%)** | **84 (61%)** | **10** | **2** | **261** |

Tahoe, Boone, Ely and Stowe had scans too thin to search; Issaquah and Burlington had none; Big Bear and Sedona had no mapped poles.

- **Misses.** It finds about one mapped wooden pole in four. Two things fail. The scan shows a column at only six in ten (the rest
  stand among trees, or the scan put too few points on them). And a column needs a found wire: at Marin 21 poles showed as columns and
  no wire was found at all, at Flagstaff 34 and 5. Lattice towers are not thin columns, so the pole finder misses most (2 of 10); a
  tower is confirmed another way, by anything 10 m or taller where the map puts it.
- **By place it runs from none to three in four**, so the one-in-four is no promise for the next place.
- **Poles on no map: not checkable here.** OpenStreetMap has few poles, so most of the 261 may well be real, and some are not. There
  was nothing to hold them against.

## Where there should be none

Six wilderness squares with a dense enough scan (Indian Peaks was too thin, Three Sisters had none):

| Place | Columns | Poles reported | Wires reported |
|---|---|---|---|
| Linville Gorge, North Carolina | 5 | 0 | 0 m |
| Kachina Peaks, Arizona | 275 | 0 | 0 m |
| San Gabriel, California | 435 | 0 | 0 m |
| Boundary Waters, Minnesota | 303 | 1 | 152 m |
| Alpine Lakes, Washington | 659 | 3 | 261 m |
| Breadloaf, Vermont | 371 | 79 | 656 m |

- **False poles follow false wires.** Forest is full of columns (snags and bare trunks: 275 to 659 in a quarter of a square
  kilometre), so every false wire the finder reports turns the trunks under it into poles. Breadloaf's 79 are along its one false line.
- **A column alone says nothing**: there are as many in wilderness as in a town.

## What follows

- A pole that only a scan found is **not sure enough to act on**: it misses three in four, and where the wire finder is wrong it is
  wrong with it. So nothing in the route depends on `detected` or `suspected`. They are drawn, and that is all.
- `confirmed` is the only kind that is sure: two sources that don't share their mistakes.
- Poles are no help yet in guessing wires that the scan missed. Drawing an `assumed` wire between two `detected` poles would mostly
  draw lines through forest. It is drawn only between poles that a map has.

## The law's room over a structure (`--structures`)

14 CFR 107.51(b): a small unmanned aircraft may be over 400 ft above the ground if it is within 400 ft of a structure and no more than
400 ft over the structure's top. With `--structures` the planner counts that at `confirmed` poles, towers and masts, with the top that
the scan measured.

- It is **off unless asked for**. Whether a wooden pole is the kind of structure the rule means, and whether a flight that passes one
  on its way elsewhere may use it, is for whoever flies to settle. This is a draft-plan tool, not legal advice.
- **No route is sought differently for it.** The same way is found. Where it passes within 400 ft of a confirmed structure, its
  heights may rise into that room, and what is over 400 ft there is reported apart from what breaks the limit.
- A route isn't drawn towards poles to gain height. A pole stands under its wires, the room over those is still kept, and a 12 m pole
  gives 12 m. A 40 m tower gives 40 m within 122 m of it, which at 23 m/s is ten seconds of flight. That is little to bend a route for.
- It never counts at `detected` or `suspected` poles, nor along wires between poles.
- **On the worked example it is worth 48 m.** Foothills to Horse Flats is over 400 ft for 1.7 km, where it crosses canyons and big lines.
  With `--structures`, 48 m of that is within the rule (538 confirmed poles and towers in the area, nearly all towers of the big lines near
  the start). The rest is over ground with no structure near.

## The tallest pole (`--tallest-pole`)

Where no scan has looked, the route stays `--over-wires` above the highest that a wire on no map could hang
([wire-test.md](wire-test.md#where-there-is-no-usable-scan)). The pole in that sum was 15 m. It is now **37 m (120 ft)**, about the
tallest that local lines' poles reach. On flat unscanned ground that makes the least height 67 m, not 45 m, so a plan with `--highest`
under about 70 m finds no way over unscanned ground unless a smaller pole is given, or `--longest-span 0` turns the rule off.
