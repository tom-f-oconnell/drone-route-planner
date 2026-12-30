# How far the wire finder can be trusted

Tested December 30, 2026 with `python -m study.wire_test` ([rows](../study/results/wire_test_2026-12-30.jsonl)). At 15 regions across the
country it took power lines that maps already have and asked whether the finder sees them in a 500 m square of the laser scan. In 8
wilderness squares, where there should be no wires, it counted what the finder reported. "Density" is points to the square metre as the
finder reads a scan (about 1.6 m apart), which is well under the scan's full density.

## Lines that maps have: does it see them?

| Region | Density | Mapped line | Share of its length seen |
|---|---|---|---|
| Chilao, California | 7.5 | small line, 176 m | 100% |
| Asheville, North Carolina | 6.3 | two high-voltage lines, 600 m each | 100%, 100% |
| Ely, Minnesota (two squares) | 5.7 | 46 kV and 115 kV | 100% in both squares |
| | | small line, 500 m | **51% and 20%** |
| Boulder, Colorado | 2.1, too sparse | two 115 kV lines | not searched. With the limit off: 25% (49% counting doubtful) |
| Stowe, Vermont | 2.7, too sparse | small line | not searched. With the limit off: 100% |
| Leavenworth, Washington | 1.9, too sparse | small line | not searched. With the limit off: 15% (27%) |
| Moab, Utah | 1.6, too sparse | four high-voltage lines | not searched. With the limit off: two seen whole, two not at all |
| Lawrence, Kansas | 1.1, too sparse | three high-voltage lines | not searched. With the limit off: 100% |
| Bend, Oregon; Santa Fe, New Mexico | no scan read there | | |
| Flagstaff, Austin, Ocala, Bozeman | | no mapped line within 1.5 km of the place tried | |
| Poconos, Pennsylvania | | | stopped after 4 minutes |

- **Big lines on a dense enough scan: 6 of 6 seen whole.** Small lines: one whole, one mostly missed. Two small lines is far too few to
  put a rate on, and the one missed may be among trees, or drawn in the wrong place on the map.
- **Under 4 points to the square metre it is a coin toss**, which is why it stands down there. With the limit off it also reported 0.3 to
  3.4 km of "sure" wires per square that no map has, most of which can't be real.
- **Half the places tried have no usable scan**: six too sparse and three with none, of the eighteen places where a scan was asked for (wilderness squares included).
  The worked example in California is the good case, not the usual one.

## Where there should be nothing: what does it report?

| Wilderness square (0.25 km²) | Density | "Sure" wires reported | Doubtful |
|---|---|---|---|
| Linville Gorge, North Carolina | 16.2 | none | none |
| Kachina Peaks, Arizona | 8.9 | none | none |
| San Gabriel, California | 7.5 | none | none |
| Alpine Lakes, Washington | 11.3 | **2 lines, 261 m** | 4, 218 m |
| Breadloaf, Vermont | 5.4 | **1 line, 656 m** | 1, 80 m |
| Boundary Waters, Minnesota | 5.9 | **2 lines, 152 m** | 3, 113 m |
| Indian Peaks, Colorado | 1.4, too sparse | not searched (none with the limit off) | |
| Three Sisters, Oregon | no scan read there | | |

So in three of six dense squares it called something a wire that almost certainly isn't one (nobody has looked at what: treetops in a
row, a shoreline, a cliff edge). A false wire only costs height. But it means a line that the finder names is not proof of a wire outside
the area it was tuned on.

## What this doesn't test

- **Whether the scan hit a wire at all.** The route's real protection is staying over everything the scan saw, named or not. If no pulse
  hit a thin wire, neither that rule nor the finder knows of it. No scan read here had wire-labelled points (class 14) to check against.
- **Wires that no map has**, which is what the finder is for. The only truth for those is still 12 lines looked at by eye near Chilao.
- Reading sparse scans at a finer level, which might lift some of them over the limit. Not tried.

## Where there is no usable scan

`python -m study.strings route.csv` works out a bound that needs no scan and no visit. A wire hangs below the straight line between the
tops of its two supports. So if no span is longer than L and no support taller than H, a wire over any place is below the highest such
line over it, taken over all pairs of ground points within L of each other. On flat ground that is H. Over a canyon it is H above the
line from rim to rim. For the 34.6 km worked example (steep mountains, flown 70 to 123 m over the ground):

| Spans up to | Supports up to | A wire could be this high over the ground: middle place, one in twenty, most | Route within 10 m of that | Clearing it everywhere would be over 400 ft for |
|---|---|---|---|---|
| 300 m | 15 m | 38 m, 73 m, 116 m | 0 km | 0 km |
| 500 m | 20 m | 60 m, 113 m, 158 m | 4.6 km | 1.4 km |
| 800 m | 25 m | 90 m, 185 m, 228 m | 15.9 km | 10.9 km |
| 800 m | 40 m | 105 m, 200 m, 243 m | 22.6 km | 15.0 km |
| 1,600 m | 61 m | 173 m, 326 m, 396 m | 34.4 km | 29.8 km |

So a route can be made provably clear of every local line (wooden poles, spans to 300 m) from terrain alone, even here. It can't be made
clear of every possible long span in mountains: that has to come from maps of the big lines.

**This is in the planner since December 30, 2026**: wherever no scan has looked, the route stays `--over-wires` above this bound, with
`--longest-span` (300 m) and `--tallest-pole` as settings, and 0 for the span turns it off. (The pole was 15 m when this was written and the
figures here are for that. It is 37 m since version 0.4.0: [pole-test.md](pole-test.md#the-tallest-pole---tallest-pole).) On the Tennessee test route, 2.0 km of 9.3 km
had no scan: there the bound is 28 m over the ground at the middle place and 38 m at the most. With no scans at all it is 31 m and 63 m.
The worked example, which scans cover whole, comes out the same to the byte.

## Reading sparse scans more finely

Five squares that the finder read at under 4 points to the square metre were read again at half and a quarter of the spacing. The points
are there: 5.8 to 38 to the square metre at four of them (Boulder 33, Leavenworth 38, Moab 13, Stowe 5.8), and 2.2 at Lawrence. But the finder
did no better on them: the same lines at Stowe, Moab and Lawrence, and at Boulder and Leavenworth it saw none of the mapped line where the
coarser read had seen 15 to 25%. Its thresholds were set for points 1.6 m apart. So it still reads at 1.6 m and stands down under 4 points,
and making it work on finer reads is open. One thing this did settle: "too sparse" above mostly means sparse as read, not a poor scan.

## The two ends

The route starts and stops 30 to 90 m over each end, and the aircraft goes straight up and down below that. The planner now says, for each
end, the tallest thing a scan saw within 30 m of it, or that no scan has looked and how high a wire on no map could hang there. It doesn't
yet use roads and buildings, which is where service lines run: the open map of those (Overture) can only be read by first fetching about
600 MB of file indexes, against 50 MB for power lines. A lighter source is wanted.
