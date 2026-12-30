"""routeplan/, on made-up ground, restrictions, power lines, laser scans and answers from the FAA."""

import io
import json
import math
import urllib.parse
from datetime import date, datetime, timezone

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, MultiPoint, Point, box as rectangle, mapping

from routeplan import feeds, scan, wires
from routeplan.feeds import FT, GROUND, SKY, Restriction, Wire
from routeplan.ground import Ground
from routeplan.page import lagging, page, times
from routeplan.plan import ALOFT, SLACK, Flat, Limits, Planner, Way, around, astray, flown, followed, steady, summary

A, B = (34.20, -118.10), (34.20, -118.00)  # 9.2 km apart, west to east
MID = rectangle(-118.06, 34.18, -118.04, 34.22)
BOX = (-118.2, 34.0, -118.0, 34.3)


def flat(lat, lng):
    return np.zeros(np.broadcast(lat, lng).shape) + 500.0


def planned(rs, ground=flat, **k):
    p = Planner(around([A, B]), ground, rs, k.pop("limits", Limits()), cells=20_000, **k)
    free, way = p.way(A, B, rules=False), p.way(A, B)
    return p, way, p.judge(way, free, A, B)


def outcome(kind="restricted", shape=MID, **k):
    return planned([Restriction(kind, "X", shape, **k)])[2][0].found


def test_goes_round_with_room_to_spare_and_in_turns_it_can_fly():
    p, way, rs = planned([Restriction("restricted", "X", MID)])
    assert rs[0].found["what"] == "avoided" and not rs[0].found["bad"]
    assert rs[0].found["metres"] >= 150  # the margin, less a cell's corner
    s = summary(p, way)
    assert 9.3 < s["km"] < 14 and s["tightest"] > 0.9 * p.limits.turn and s["over"] == s["under"] == 0


def test_straight_when_nothing_is_there():
    p, way, rs = planned([])
    assert rs == [] and way.s[-1] == pytest.approx(9_200, rel=0.02)
    s = summary(p, way)
    assert s["lowest"] >= 74.9 and s["highest"] <= 120.1 and s["over"] == s["under"] == 0 and s["tightest"] > 1000


@pytest.mark.parametrize("floor,top,what", [
    ((3000, "ground"), SKY, "height"), ((2500, "sea"), SKY, "height"), (GROUND, (1500, "sea"), "height"),  # ground is 1,640 ft up
    ((1700, "sea"), SKY, "avoided"), (GROUND, (400, "ground"), "avoided"), ((300, "ground"), SKY, "avoided")])
def test_height_counts(floor, top, what):
    assert outcome(floor=floor, top=top)["what"] == what


def test_no_way_round_is_said():
    f = outcome(shape=rectangle(-118.06, 33, -118.04, 35))
    assert f["what"] == "crossed" and f["bad"]
    f = outcome(shape=rectangle(-118.11, 34.19, -118.09, 34.21))  # the start is inside
    assert f["what"] == "crossed" and f["bad"]


def test_what_is_allowed_by_kind_or_by_name_is_flown_through():
    for allow in ({"class-d"}, {"burb"}):
        rs = planned([Restriction("class-d", "Burbank", MID)], allow=frozenset(allow))[2]
        assert rs[0].found["what"] == "crossed" and rs[0].found["allowed"] and not rs[0].found["bad"]
    assert planned([Restriction("class-d", "Burbank", MID)], allow=frozenset({"van nuys"}))[2][0].found["what"] == "avoided"


def test_what_is_not_in_force_then_is_left_alone():
    r = Restriction("tfr", "6/1, security", MID, start=1_000_000.0, end=1_003_600.0)
    feeds.at_time([r], 1_010_000, 1_020_000)
    assert r.quiet and planned([r])[2][0].found["what"] == "quiet"
    feeds.at_time([r], 990_000, 1_000_500)  # still flying as it starts
    assert not r.quiet and planned([r])[2][0].found["what"] == "avoided"
    undated = Restriction("tfr", "6/2, hazards", MID)
    feeds.at_time([undated], 0, 1)
    assert not undated.quiet


def test_what_is_only_to_look_out_for_is_never_avoided():
    assert outcome("military")["what"] == "noted" and not outcome("military")["bad"]


def test_wilderness_is_skirted_but_not_at_any_price_and_never_landed_in():
    assert outcome("wilderness")["what"] == "avoided"
    f = outcome("wilderness", rectangle(-118.06, 33, -118.04, 35))
    assert f["what"] == "crossed" and not f["bad"]
    f = outcome("wilderness", rectangle(-118.01, 34.19, -117.99, 34.21))
    assert f["ends"] == ["end"] and f["bad"]


def hills(high):
    return lambda lat, lng: 500 + high * np.sin((np.asarray(lng) + 118.1) * 300) * np.cos((np.asarray(lat) - 34.2) * 200)


@pytest.mark.parametrize("turn,steepest", [(0, 0.08), (100, 0.13), (200, 0.08)])
def test_keeps_its_heights_over_hills_with_turns_and_slopes_it_can_fly(turn, steepest):
    L = Limits(turn=turn, steepest=steepest)
    p, way, _ = planned([], hills(40), limits=L)  # as steep as 13% in places
    s = summary(p, way)
    assert s["over"] == s["under"] == 0 and s["steepest"] <= L.steepest * 1.01 and s["tightest"] > 0.9 * turn


def test_says_so_where_the_ground_is_too_steep_but_never_gives_up_its_room_over_it():
    p, way, rs = planned([], hills(250), limits=Limits(steepest=0.08, turn=200))  # as steep as 80%
    s = summary(p, way)
    assert s["over"] + s["under"] > 0 and s["steepest"] <= p.limits.steepest * 1.01
    beside = p.beside(way.at[:, 0], way.at[:, 1])
    assert (way.at[:, 2] - beside).min() > p.limits.clear - 0.5
    h = page("T", p, way, way, rs, {}, ([], []), datetime.now(timezone.utc))
    assert "Goes over 400 ft" in h or "Dips under 75 m" in h


def test_at_a_ridge_too_sharp_to_follow_it_is_low_over_the_crest_or_high_over_both_sides_as_asked():
    """A ridge across the way, 100 m high and 300 m to each side: twice as steep as the aircraft climbs."""
    def ridge(lat, lng):
        return 500 + np.clip(100 - np.abs((np.asarray(lng) + 118.05) * 92_070) / 3, 0, None) + 0 * np.asarray(lat)

    def across(**limits):  # straight over it, which a search wouldn't do: it crosses such a ridge at a slant, where it can
        p = Planner(around([A, B]), ridge, [], Limits(span=0.0, **limits), cells=20_000)  # no laser scan here, and this isn't about wires
        way = p.sampled(p._fitted(p.straight_line(A, B).xyz))
        assert (way.at[:, 2] - p.beside(way.at[:, 0], way.at[:, 1]) >= 30 - 0.01).all()  # either way its room over the ground is kept
        return summary(p, way), page("T", p, way, way, [], {}, ([], []), datetime.now(timezone.utc))

    s, h = across()  # the law comes first: it starts up the ridge from 120 m over its foot, and 13% of 300 m more isn't 75 m over the crest
    assert s["over"] == 0 and s["under"] > 100 and 55 < s["lowest"] < 62 and "it goes under its lowest height." in h
    s, h = across(rather="high")  # its lowest height comes first: 75 m over the crest, and over 400 ft where the ground falls away on both sides
    assert s["under"] == 0 and s["over"] > 100 and s["lowest"] >= 74.5 and 130 < s["highest"] < 140 and "it goes over 400 ft." in h


EVEN = dict(rate=3.0, sink=None)  # an aircraft that climbs as fast as it comes down, 3 m/s: a wind behind it then holds it back as much going up as coming down


def test_wind_behind_it_means_gentler_slopes_and_wider_turns():
    L = Limits(**EVEN)  # 23 m/s through the air, 30 degrees of bank, 3 m/s up and down
    assert L.flyable(0) == pytest.approx((0.1304, 93.4), rel=0.002) and L.calm() == pytest.approx(0, abs=0.1)  # the limits it has by default are still air's
    steepest, turn = L.flyable(5)  # 5 m/s at 10 m is 8.5 at 120 m: 31.5 m/s over the ground
    assert steepest == pytest.approx(3 / 31.475, rel=1e-3) and turn == pytest.approx(31.475**2 / (9.81 * math.tan(math.radians(30))), rel=1e-3)
    assert L.calm(steepest, turn) == pytest.approx(5) and L.calm(steepest, 1e9) == pytest.approx(5) and L.calm(1e-9, turn) == pytest.approx(5)
    assert L.calm(0.2, 100) < -1 and L.calm(steepest, 0) == pytest.approx(5) and L.calm(0, 0) == math.inf  # turning on the spot: only the slope counts
    assert Limits(rate=5, sink=None).flyable(5)[0] > steepest and Limits(bank=40).flyable(5)[1] < turn and Limits(bank=90).flyable(5)[1] == 0
    windy = Limits(turn=turn, wind=5, **EVEN)  # as steep as in still air, where that is for a short while only
    assert windy.gentle == pytest.approx(0.13 * 23 / 31.475, rel=1e-3) and windy.meant == 5 and L.meant == pytest.approx(0, abs=0.1) and L.gentle == L.steepest
    p, way, rs = planned([Restriction("restricted", "X", MID)], hills(40), limits=windy)
    s = summary(p, way)
    assert s["wind"] > 4.4 and s["tightest"] > 0.9 * turn and s["steepest"] <= windy.steepest * 1.01 and s["astray"][0] <= windy.lag + 0.01 and s["astray"][1] <= windy.hang + 0.01
    h = page("T", p, way, way, rs, {}, ([], []), datetime.now(timezone.utc))
    assert "5 m/s (11 mph) of wind from any side" in h and "was planned for" not in h
    tight = Planner(p.box, hills(40), [], Limits(), cells=20_000)  # the same way, looked at as if for still air, is fine: the other way round isn't
    calm = planned([Restriction("restricted", "X", MID)], hills(40))[1]
    assert "where 5 m/s was planned for" in page("T", p, calm, calm, [], {}, ([], []), datetime.now(timezone.utc)) and summary(tight, calm)["wind"] < 1


def ramp(far):
    """Level, then 12% up for so many metres, then level. It climbs 13% in still air and 9.5% with 5 m/s of wind behind it."""
    return lambda lat, lng: 500 + 0.12 * np.clip((np.asarray(lng) + 118.10) * 92_070 - 2500, 0, far) + 0 * np.asarray(lat)


def test_with_the_wind_planned_for_it_is_never_further_from_its_line_than_allowed():
    turn, found = Limits().flyable(5)[1], {}
    for lag in (0, 10, 1000):  # 4 km of ramp: the band is 45 m deep, so nothing can stay in it straight up the ramp and keep up
        L = Limits(turn=turn, wind=5, lag=lag, hang=lag, **EVEN)
        p, way, _ = found[lag] = planned([], ramp(4000), limits=L)
        s = summary(p, way)
        assert s["steepest"] <= (L.steepest if lag else L.gentle) * 1.01 and s["over"] == s["under"] == 0
        if lag == 1000:  # as if the wind made no difference to its climb: straight up, and 55 m behind by the top
            assert min(s["astray"]) > 50 and s["km"] < 9.3 and "both" not in p.searched
        else:  # it goes up at a slant, a kilometre further, sooner than leave its heights for two
            assert max(s["astray"]) <= lag + 0.01 and s["wind"] > 4.9 and s["km"] > 10
    both = found[10][0].searched["both"]
    assert both["no steeper than in the wind"] < both["as steep as in still air"] and found[10][0].steep == found[10][0].limits.steepest
    p, far_behind = found[10][0], found[1000][1]  # a way that falls further behind than was allowed is said to hold less wind
    s = summary(p, far_behind)
    h = page("T", p, far_behind, far_behind, [], {}, ([], []), datetime.now(timezone.utc))
    assert s["wind"] < 4 and "where 5 m/s was planned for" in h and "under this line going up" in h
    assert s["steady"]["under"] == pytest.approx(s["astray"][0], abs=0.5) and "when it comes from 270 degrees" in h  # straight east: one wind is behind it all the way
    p, way, _ = planned([], ramp(2000), limits=Limits(turn=turn, wind=5, **EVEN))  # half as long, it goes straight up: 5 m behind by the top
    s = summary(p, way)
    assert 4 < s["astray"][0] <= 10.01 and s["km"] < 9.3 and s["over"] == s["under"] == 0 and "both" not in p.searched and s["wind"] > 4.9


def test_one_steady_wind_is_not_behind_it_on_every_leg_of_a_way_that_turns():
    """1.5 km north and then 1.5 km east, up 13% all the way. A wind right behind it everywhere leaves it 105 m under by the top.
    A steady one can be behind one leg at a time, or half behind both."""
    L = Limits(wind=5, **EVEN)
    xyz = np.array([(0, 0, 500), (0, 1500, 500 + 0.13 * 1500), (1500, 1500, 500 + 0.13 * 3000)], float)
    s = np.arange(0, 3001, 10.0)
    w = Way(xyz, s, np.column_stack([np.interp(s, [0, 1500, 3000], xyz[:, i]) for i in range(3)]), np.full(len(s), 400.0))
    everywhere = astray(w, *L.slopes())[0]
    assert everywhere == pytest.approx((0.13 - L.slopes()[0]) * 3000, abs=1)
    south = steady(L, w, 5, bearing=180)  # behind it going north, then from its side: it falls behind on the first leg and catches up on the second
    assert south["under"] == pytest.approx(everywhere / 2, abs=1) and south["km"] == pytest.approx(1.5, abs=0.02) and not south["back"]
    assert steady(L, w, 5, bearing=0)["under"] < 0.5 and steady(L, w, 0, bearing=180)["under"] < 0.5  # against it, and no wind: it keeps up
    worst = steady(L, w, 5)
    assert south["under"] < worst["under"] < everywhere - 20 and 200 <= worst["bearing"] <= 250 and worst["km"] == pytest.approx(3.0, abs=0.02)
    north = Way(xyz[:2], s[:151], w.at[:151], w.ground[:151])  # and on a straight way the two are one: from right behind it
    assert steady(L, north, 5) == {"under": pytest.approx(astray(north, *L.slopes())[0], abs=0.01), "bearing": 180.0, "back": False, "km": pytest.approx(1.5)}


def test_falling_under_its_line_on_a_climb_and_staying_over_it_coming_down_are_two_things():
    """With the power to climb faster than it sinks, the ramp is only too steep to come down: it may hang further over its line than it may fall under it."""
    turn = Limits().flyable(5)[1]
    quick = Limits(turn=turn, wind=5, rate=5, sink=3, hang=60)  # it climbs 15.9% with that wind behind it, and comes down 9.5%
    assert quick.slopes() == pytest.approx((5 / 31.475, 3 / 31.475), rel=0.01) and quick.slopes(0) == pytest.approx((5 / 23, 3 / 23), rel=0.01)
    assert quick.flyable(5)[0] == pytest.approx(3 / 31.475, rel=1e-3) and quick.gentle == pytest.approx(3 / 31.475, rel=0.01)
    p, way, _ = planned([], ramp(4000), limits=quick)
    s = summary(p, way)
    assert s["km"] < 9.3 and s["over"] == s["under"] == 0 and s["astray"][0] < 1 and 50 < s["astray"][1] <= 60.01 and s["wind"] > 4.9  # straight up
    h = page("T", p, way, way, [], {}, ([], []), datetime.now(timezone.utc))
    assert "over this line coming down" in h and "under this line going up" not in h and "was planned for" not in h
    p, way, _ = planned([], ramp(4000), limits=Limits(turn=turn, wind=5, rate=5, sink=3))  # allowed 30 m, it has to give somewhere
    s = summary(p, way)
    assert s["astray"][0] < 1 and s["astray"][1] <= 30.01 and s["wind"] > 4.9 and (s["km"] > 9.5 or s["over"] + s["under"] > 0)
    slow = Limits(turn=turn, wind=5, hang=60, **EVEN)  # and climbing no faster than it comes down, 3 m/s: 10 m under its line is all it may be
    s = summary(*planned([], ramp(4000), limits=slow)[:2])
    assert max(s["astray"]) <= 10.01 and s["km"] > 10


def test_the_carrier_climbs_faster_than_it_comes_down():
    """By default: 4 m/s up, which is half a metre a second under what its autopilot may ask for, and 3 m/s down with its motors idle."""
    L = Limits()
    assert (L.rate, L.sink, L.delay) == (4.0, 3.0, 3.0) and L.flyable(0)[0] == pytest.approx(3 / 23) and L.calm() == pytest.approx(0, abs=0.1)
    assert L.slopes(0) == pytest.approx((0.13 * 4 / 3, 0.13)) and L.slopes(5) == pytest.approx((4 / 31.475, 3 / 31.475), rel=0.01)  # in still air only coming down limits a way
    turn = L.flyable(5)[1]
    s = summary(*planned([], ramp(1000), limits=Limits(turn=turn, wind=5))[:2])  # 12% up for a kilometre: with the wind behind it, it keeps up going up, and hangs over its line coming down
    assert s["astray"][0] < 3 and 10 < s["astray"][1] <= 30.01 and s["wind"] > 4.9 and s["km"] < 9.3


def test_its_autopilot_follows_a_line_late():
    """ArduPlane smooths the height it asks for over 3 s, so on a slope the aircraft is 3 s of that slope's climb under its line, or over it."""
    s = np.arange(0, 6001, 10.0)
    z = 500 + 0.10 * np.clip(s - 1000, 0, 2000) - 0.10 * np.clip(s - 4000, 0, 1000)  # level, 2 km up at 10%, level, 1 km down at 10%, level
    ds = np.diff(s)
    assert (flown(z, ds, 1, 1) == z).all() and (flown(z, ds, 1, 1, 0.0) == z).all() and (flown(z, ds, 0.08, 1) == flown(z, ds, 0.08, 1, 0.0)).all()  # nothing holds it back, and it isn't late
    late = flown(z, ds, 1, 1, 69.0)  # 3 s at 23 m/s
    assert (z - late)[250] == pytest.approx(6.9, abs=0.05) and (late - z)[480] == pytest.approx(6.9, abs=0.2) and abs(late - z)[[90, 390, 590]].max() < 0.1  # on the slopes, and level again
    assert (z - late).max() == pytest.approx(6.9, abs=0.05) and (z - late)[301] == pytest.approx(6.9 * 69 / 79, abs=0.1)  # nowhere more, and at the top it cuts the corner
    both = flown(z, ds, 0.08, 1, 69.0)  # and held back by its climb too: the two add up
    assert (z - flown(z, ds, 0.08, 1))[300] == pytest.approx(40, abs=0.01) and (z - both)[300] == pytest.approx(40 + 0.08 * 69, abs=0.1)
    w = Way(np.column_stack([s, 0 * s, z])[[0, 100, 300, 400, 500, 600]], s, np.column_stack([s, 0 * s, z]), z - 80)
    L = Limits(wind=5)
    low, high = followed(L, w)
    far = 3 * (23 + ALOFT * 5)  # with the wind behind it, it is further along in 3 s
    assert (z - low).max() == pytest.approx(0.10 * far, abs=0.1) and (high - z).max() > 0.10 * far and (low <= high).all()  # coming down, 9.5% is all it holds, so it hangs too
    still = followed(L, w, 0)
    assert (z - still[0]).max() == pytest.approx(6.9, abs=0.05) and (still[1] - z).max() == pytest.approx(6.9, abs=0.05)  # flown either way, each slope is climbed once and come down once
    assert (followed(Limits(wind=5, delay=0), w)[0] == z).all()  # an autopilot that isn't late: only its sink is left
    level = lambda lat, lng: 0 * np.asarray(lat) + 0 * np.asarray(lng)
    p = Planner(around([A, B]), level, [], L, cells=20_000)
    got = summary(p, w)
    assert got["followed"]["under"] == pytest.approx(0.10 * far, abs=0.1) and got["followed"]["lowest"] == pytest.approx(80 - 0.10 * far, abs=0.2) and got["astray"][0] < 0.01
    said = lagging(L, got["astray"], got["steady"], got["followed"])
    assert "With 5 m/s (11 mph) behind it everywhere" in said and "over this line coming down" in said and "Its autopilot also follows a line 3 s late" in said
    assert f"With both, it is up to {0.10 * far:.0f} m" in said
    calm = Limits()
    got = summary(Planner(p.box, level, [], calm, cells=20_000), w)
    said = lagging(calm, got["astray"], got["steady"], got["followed"])
    assert said.startswith(" Its autopilot follows a line 3 s late, so") and "It is up to 7 m (23 ft) under this line and 7 m (23 ft) over it, and 73 m" in said
    assert lagging(Limits(delay=0), got["astray"], None, got["followed"]) == ""


@pytest.mark.parametrize("lowest,highest,arrive,want", [(75, 120, (75, 90), (75, 90)), (60, 120, (75, 90), (75, 90)), (60, 120, (60, 60), (60, 60)), (100, 120, (75, 90), (100, 100)),
                                                        (30, 60, (75, 90), (60, 60))])
def test_it_starts_and_stops_as_high_over_the_two_ends_as_asked(lowest, highest, arrive, want):
    L = Limits(lowest=lowest, highest=highest, arrive=arrive, span=0.0)  # no laser scan here, and this isn't about wires
    assert L.ends == want
    p, way, _ = planned([], hills(40), limits=L)
    s = summary(p, way)
    assert want[0] - 0.1 <= s["starts"] <= want[1] + 0.1 and want[0] - 0.1 <= s["stops"] <= want[1] + 0.1
    assert s["lowest"] >= lowest - 0.1 and s["steepest"] <= L.steepest * 1.01 and s["under"] == 0


def test_how_far_a_way_runs_straight_from_its_ends():
    p, way, _ = planned([Restriction("restricted", "X", MID)])
    s = summary(p, way)
    assert 500 < s["straight"][0] < 5000 and 500 < s["straight"][1] < 5000 and sum(s["straight"]) < way.s[-1] - 100  # it has to go round something half way
    assert summary(*planned([])[:2])["straight"] == pytest.approx((9200, 9200), rel=0.02)


def headings(xyz):
    d = np.diff(xyz[:, :2], axis=0)
    return np.degrees(np.arctan2(d[:, 1], d[:, 0]))


def test_a_way_starts_and_stops_at_the_very_places_asked_for_without_a_bend_for_it():
    corners = np.array([(0, 0, 100), (500, 0, 110), (1000, 500, 120), (1000, 2000, 130)], float)  # the search's: from the middle of one cell to the middle of another
    start, end = (20, -30), (1040, 1990)
    for some in (corners, corners[[0, 1, 3]], corners[[0, 3]]):
        got = Planner._pinned(None, some, start, end)
        assert tuple(got[0, :2]) == start and tuple(got[-1, :2]) == end and len(got) == len(some) and (got[:, 2] == some[:, 2]).all()
        if len(some) > 2:
            assert headings(got) == pytest.approx(headings(some))  # every leg keeps its heading: the corners slid along the legs beyond them
    short = np.array([(0, 0, 100), (500, 0, 110), (530, 30, 120), (530, 2000, 130)], float)  # no room on the leg beyond the first corner to slide 42 m along it
    got = Planner._pinned(None, short, start, (530, 2000))
    assert tuple(got[0, :2]) == start and (got[1:] == short[1:]).all()
    p, way, _ = planned([Restriction("restricted", "X", MID)], limits=Limits(turn=150, straight=600))
    xy = np.column_stack(p.flat.to(np.array([A[1], B[1]]), np.array([A[0], B[0]])))
    assert np.allclose(way.xyz[[0, -1], :2], xy, atol=0.01) and min(summary(p, way)["straight"]) > 500  # and leaves and arrives on a straight line


@pytest.mark.parametrize("given,want", [((2500, "FT", "MSL"), (2500, "sea")), (("0", "FT", "SFC"), (0, "ground")), ((180, "FL", "STD"), (18000, "sea")), ((-9998, None, None), GROUND),
                                        ((None, None, None), GROUND), ((700, "FT", "SFC"), (700, "ground")), ((400, "FT", "HEI"), (400, "ground")), ((4100, "FT", "ALT"), (4100, "sea"))])
def test_heights_as_the_faa_writes_them(given, want):
    assert feeds.height(*given, GROUND) == want


def feature(shape, **p):
    return {"type": "Feature", "geometry": mapping(shape), "properties": p}


def test_layers_are_read_to_the_end():
    def get(url):
        at = int(urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["resultOffset"][0])
        return {"features": [feature(MID, n=at + i) for i in range(2 if at < 4 else 1)], "properties": {"exceededTransferLimit": at < 4}}

    assert [f["properties"]["n"] for f in feeds.ask("https://x/0", (0, 0, 1, 1), get=get)] == [0, 1, 2, 3, 4]


def test_only_airspace_that_needs_permission_is_controlled():
    rows = [("C", "CLASS_C", "CLASS"), ("E", "CLASS_E2", "CLASS"), ("E", "CLASS_E5", "CLASS"), ("E", "CLASS_E4", "CLASS"), ("D", "CLASS_D", "CLASS"), ("B", "MODE C", "MODE-C"), (None, None, "MODE-C"), ("E", None, "CTR")]

    def get(url):
        return {"features": [feature(MID, NAME=f"N{i}", CLASS=c, LOCAL_TYPE=t, TYPE_CODE=code, LOWER_VAL=0, LOWER_UOM="FT", LOWER_CODE="SFC", UPPER_VAL=4000, UPPER_UOM="FT", UPPER_CODE="MSL") for i, (c, t, code) in enumerate(rows)]}

    assert [r.kind for r in feeds.classes(BOX, get)] == ["class-c", "class-e-surface", "class-d", "class-e-surface"]


XML = """<Group><dateEffective>2027-01-01T14:00:00</dateEffective><dateExpire>2027-01-01T22:00:00</dateExpire><codeTimeZone>PST</codeTimeZone><txtLocalName>270101 Rosebowl DHS</txtLocalName>
<codeDistVerUpper>HEI</codeDistVerUpper><valDistVerUpper>2000</valDistVerUpper><uomDistVerUpper>FT</uomDistVerUpper><codeDistVerLower>HEI</codeDistVerLower><valDistVerLower>0</valDistVerLower><uomDistVerLower>FT</uomDistVerLower></Group>"""


def tfr_service(xml):
    def get(url, text=False):
        if "detail_" in url:
            if isinstance(xml, Exception):
                raise xml
            return xml
        return {"features": [feature(MID, NOTAM_KEY="6/5128-1-FDC-F", TITLE="Pasadena, CA, Friday, January 01, 2027 Local", LEGAL="SECURITY"),
                             feature(rectangle(-118.04, 34.18, -118.03, 34.22), NOTAM_KEY="6/5128-2-FDC-F", TITLE="Pasadena, CA, Friday, January 01, 2027 Local", LEGAL="SECURITY"),
                             feature(rectangle(-100, 40, -99, 41), NOTAM_KEY="6/7-1-FDC-F", TITLE="Elsewhere", LEGAL="VIP")]}

    return get


def test_a_temporary_restriction_has_the_times_and_heights_of_its_notice():
    (r,) = feeds.tfrs(BOX, tfr_service(XML))  # both of its pieces as one, and not the one elsewhere
    assert r.name == "6/5128, security" and r.shape.area == pytest.approx(0.03 * 0.04)
    assert datetime.fromtimestamp(r.start, timezone.utc).isoformat() == "2027-01-01T14:00:00+00:00" and r.end - r.start == 8 * 3600
    assert (r.floor, r.top, r.zone) == (GROUND, (2000, "ground"), "PST") and "Rosebowl DHS" in r.note
    assert times(r) == "In force Jan 1, 2027, 6:00 am to 2:00 pm PST"


def test_a_temporary_restriction_whose_notice_cannot_be_read_always_counts():
    for xml in (OSError("no answer"), "<Group><txtLocalName>2026 Disneyland</txtLocalName></Group>", XML.replace("2027-01-01T14:00:00", "soon")):
        (r,) = feeds.tfrs(BOX, tfr_service(xml))
        feeds.at_time([r], 0, 1)
        assert r.start is None and not r.quiet and (r.floor, r.top) == (GROUND, SKY)


def test_restrictions_that_the_faa_lists_but_does_not_draw_are_told_apart():
    def get(url, text=False):
        if "getTfrList" in url:
            return [{"notam_id": "6/5128", "state": "CA", "description": "drawn"}, {"notam_id": "6/9", "state": "CA", "description": "a fire"},
                    {"notam_id": "6/8", "state": "TX", "description": "far off"}, {"notam_id": "0/0367", "state": "USA", "description": "stadiums"}]
        if "US_Airport" in url:
            return {"features": [{"properties": {"STATE": "CA"}, "geometry": None}]}
        return tfr_service(XML)(url)

    assert feeds.undrawn(BOX, get) == (["6/9 a fire"], ["0/0367 stadiums"])


def test_rings_and_corridors_are_as_wide_as_the_rules_say():
    def get(url):
        if "Stadiums" in url:
            return {"features": [feature(Point(-118.1, 34.1), NAME="ROSE BOWL")]}
        if "MTRSegment" in url:
            return {"features": [feature(MID.exterior, IDENT="IR200", WIDTHLEFT=2, WIDTHRIGHT=4, LOWER_VAL=200, LOWER_UOM="FT", LOWER_CODE="HEI", UPPER_VAL=9000, UPPER_UOM="FT", UPPER_CODE="ALT")]}
        return {"features": [feature(Point(-118.1, 34.1), NAME="SOME FIELD", IDENT="KXYZ", TYPE_CODE="AD", OPERSTATUS="OPERATIONAL"), feature(Point(-118.1, 34.2), NAME="OLD FIELD", IDENT="KOLD", TYPE_CODE="AD", OPERSTATUS="CLOSED INDEFINITELY"),
                             feature(Point(-118.0, 34.1), NAME="HOSPITAL", IDENT="CA01", TYPE_CODE="HP", OPERSTATUS="OPERATIONAL")]}

    def across(r):
        w, s, e, n = r.shape.bounds
        return (n - s) * 111_132

    (bowl,) = feeds.stadiums(BOX, get)
    assert bowl.name == "Rose Bowl" and across(bowl) == pytest.approx(6 * 1852, rel=0.01) and bowl.top == (3000, "ground")
    field, pad = feeds.airports(BOX, get)
    assert (field.kind, pad.kind, field.point) == ("airport", "heliport", (-118.1, 34.1)) and across(field) == pytest.approx(4000, rel=0.01) and across(pad) == pytest.approx(1000, rel=0.01)
    (route,) = feeds.routes(BOX, get)
    assert across(route) == pytest.approx(0.04 * 111_132 + 8 * 1852, rel=0.01) and route.floor == (200, "ground") and route.rule == feeds.NOTE


def test_a_service_that_fails_is_missing_not_empty():
    def get(url, text=False):
        raise OSError("no answer")

    found, missing = feeds.gather(BOX, get)
    assert found == [] and set(missing) == set(feeds.FEEDS)


def test_ground_is_joined_across_tiles():
    def tile(lat, lng):  # 3 by 3, sharing edges with its neighbours: heights are 100 times the latitude plus the longitude
        return np.add.outer(100 * np.linspace(lat + 1, lat, 3), np.linspace(lng, lng + 1, 3))

    g = Ground((-118.9, 33.2, -117.1, 34.8), tile)
    for lat, lng in ((33.5, -118.5), (34.0, -118.0), (34.25, -117.75), (33.999, -118.001)):
        assert float(g(lat, lng)) == pytest.approx(100 * lat + lng, abs=1e-3)


def test_the_page_says_what_is_wrong_and_escapes_names():
    p, way, rs = planned([Restriction("tfr", "6/1 <script>", MID, note="Fire"), Restriction("class-d", "Y", rectangle(-118.07, 34.17, -118.03, 34.23))])
    h = page("T", p, way, way, rs, {"stadiums": "OSError"}, None, datetime.now(timezone.utc))
    assert "6/1 &lt;script&gt;" in h and "Couldn't read stadiums" in h and "Not cleared" in h and "nan" not in h.split("base64,")[1].split('"', 1)[1]
    assert "1 Class D airspace, 1 temporary flight restriction." in h
    assert "2 restrictions avoided" in page("T", p, way, way, rs, {}, ([], []), datetime.now(timezone.utc))


# Power lines and tall things

ACROSS_THE_WAY = LineString([(-118.05, 34.0), (-118.05, 34.4)])  # north to south, half way from A to B


def line(kind="power-high", shape=ACROSS_THE_WAY, **wire):
    return Restriction(kind, "220 kV, X to Y", shape, wire=Wire(220_000.0, **wire))


def test_wires_are_nowhere_over_the_straight_line_between_tower_tops():
    top = np.array([100.0, 0, 0, 0, 100])
    assert wires.hung(top, 4).tolist() == [100, 100, 100, 100, 100]  # towers at both ends, one span
    assert wires.hung(top, 2).tolist() == [100, 50, 0, 50, 100]  # no span that long: a tower in the dip
    assert wires.hung(top, 0).tolist() == top.tolist()
    assert wires.called(500_000.0, "Vincent -  Mesa 500kV") == "500 kV, Vincent -  Mesa".replace("  ", " ") and wires.called(None, None) == ""


def test_a_high_voltage_line_nobody_has_measured_is_crossed_over_the_highest_its_wires_could_be():
    p, way, (r,) = planned([line()])
    f = r.found
    assert f["what"] == "avoided" and not f["bad"] and not f["saw"]  # the way with no rules would have gone under its wires' height
    assert f["room"] >= p.limits.high - 0.5 and f["above"] >= 61 + p.limits.high - 0.5 and f["free"] < p.limits.high - 5
    near = np.abs(way.at[:, 0] - p.flat.to(-118.05, 34.2)[0]) <= 25 + p.limits.beside  # to each side as well: it's never flown beside
    assert near.sum() > 10 and (way.at[near, 2] - way.ground[near]).min() >= 61 + p.limits.high - 0.01
    s = summary(p, way)
    assert s["over"] == s["under"] == 0 and s["steepest"] <= p.limits.steepest * 1.01
    h = page("T", p, way, way, [r], {}, ([], []), datetime.now(timezone.utc))
    assert "over the highest that its wires could be" in h and "No laser scan has looked at that place" in h and "towers 61 m tall and up to 1,600 m apart" in h


def test_a_high_voltage_line_is_crossed_and_left_not_flown_along():
    under_the_way = LineString([(-118.09, 34.2), (-118.01, 34.2)])  # 7.4 km of it, right where the straight way goes
    p, way, (r,) = planned([line(shape=under_the_way)])
    assert r.found["what"] == "avoided" and r.found["metres"] > 25 + p.limits.beside + 100 and summary(p, way)["km"] < 9.2 * 1.03  # beside it all the way, further off than counts
    p, way, (r,) = planned([Restriction("power-low", "66 kV", under_the_way, wire=Wire(66_000.0, span=800.0))])  # smaller lines only need room
    assert "along" not in r.found and r.found["times"] == 1 and summary(p, way)["km"] == pytest.approx(9.2, rel=0.02)
    p, way, (r,) = planned([line()])  # one that has to be crossed: squarely, so it's near for little more than twice as far as counts
    assert r.found["within"] == 175 and 350 <= r.found["along"] < 420
    assert "The route is within 175 m of it for" in page("T", p, way, way, [r], {}, ([], []), datetime.now(timezone.utc))


def test_smaller_lines_need_less_room_and_poles_none_that_the_lowest_height_does_not_give():
    p, way, (r,) = planned([Restriction("power-low", "66 kV", ACROSS_THE_WAY, wire=Wire(66_000.0, span=800.0))])
    assert r.found["what"] == "avoided" and 61 + p.limits.wires - 0.5 <= r.found["above"] < 61 + p.limits.high - 1
    p, way, (r,) = planned([Restriction("power-minor", "Small power line", ACROSS_THE_WAY, wire=Wire(None, wires.POLE, 800.0, 12.0))])
    assert r.found["what"] == "over" and r.found["room"] >= p.limits.lowest - wires.POLE - 0.5 and summary(p, way)["highest"] < 90  # it didn't climb for it


def test_a_line_over_a_valley_counts_from_rim_to_rim():
    def valley(lat, lng):  # 150 m deep and 600 m wide, north to south, with the line along its west rim and then across it
        return 500 - 150 * np.clip(1 - np.abs((np.asarray(lng) + 118.05) * 92_000) / 300, 0, 1) + 0 * np.asarray(lat)

    across = LineString([(-118.06, 34.2), (-118.04, 34.2)])  # the way runs along it, right over the valley
    p = Planner(around([A, B]), valley, [line(shape=across)], cells=20_000)
    k = np.argmin(np.hypot(p.wx - p.flat.to(-118.05, 34.2)[0], p.wy))
    assert p.wtop[k] == pytest.approx(500 + 61, abs=2)  # 211 m over the valley floor: the wires could hang from rim to rim
    assert p.wtop[k] - p.height(p.wx[k], p.wy[k]) > 200


def test_a_mast_is_gone_round_as_far_off_as_it_is_tall():
    mast = Restriction("obstacle", "Mast, 150 m (492 ft) over the ground", Point(-118.05, 34.2), top=(650 / FT + 50, "sea"), wire=Wire(None, 150.0, 0.0, 6 + 150.0, "faa"), note="FAA obstacle 06-000001: no markings, red lights")
    p, way, (r,) = planned([mast])
    f = r.found
    assert f["what"] == "avoided" and not f["bad"] and "room" not in f and f["metres"] >= 156 + p.limits.beside - 1
    assert "FAA obstacle 06-000001" in page("T", p, way, way, [r], {}, ([], []), datetime.now(timezone.utc))


def test_a_line_that_was_allowed_is_taken_no_notice_of_and_one_at_an_end_is_said():
    p, way, (r,) = planned([line()], allow=frozenset({"power-high"}))
    assert r.found["allowed"] and not r.found["bad"] and r.found["what"] == "over" and summary(p, way)["highest"] < 90  # it didn't climb for it
    p, way, (r,) = planned([line(shape=LineString([(-118.1003, 34.0), (-118.1003, 34.4)]))])  # 28 m from the start
    assert r.found["ends"] == ["start"] and r.found["bad"]
    assert "no place to take off or land" in page("T", p, way, way, [r], {}, ([], []), datetime.now(timezone.utc))


# Laser scans


def scanner(stands, days=(date(2023, 10, 1), date(2023, 12, 1))):
    """A made-up laser scan of flat ground at 500 m, read as scan.look reads a real one. stands: how tall the highest thing is at
    each place, from metres east and north."""
    def read(where, flat, into, get=None, voxel=scan.VOXEL):
        ny, nx = into.top.shape
        x, y = np.meshgrid(into.x0 + (np.arange(nx) + 0.5) * into.res, into.y0 + (np.arange(ny) + 0.5) * into.res)
        ok = shapely.contains_xy(where, *flat.back(x, y)) if not where.is_empty else np.zeros(x.shape, bool)
        x, y = x[ok], y[ok]
        into.add(x, y, np.full(len(x), 500.0), np.ones(len(x), bool))
        into.add(x, y, 500.0 + stands(x, y))
        into.days["X_B23"], into.loose = days, max(into.loose, voxel)
        return into

    return read


def scanned(rs, stands, **k):
    p = Planner(around([A, B]), flat, rs, k.pop("limits", Limits()), cells=20_000, **k)
    read = scanner(stands)
    p.look(read=read)  # roughly everywhere and closely along the lines, then closely along the way that was found
    free, way = p.way(A, B, rules=False), p.way(A, B)
    p.look(way, read=read)
    way = p.refit(way)
    return p, way, p.judge(way, free, A, B), free


def test_where_a_scan_saw_the_wires_the_route_crosses_over_what_it_saw():
    def wires_at_45(x, y):  # under the line and nowhere else
        return np.where(np.abs(x) < 8, 45.0, 0.0)

    p, way, (r,), free = scanned([line()], wires_at_45)
    f, added = r.found, p.seen.loose + SLACK
    assert f["saw"] and f["added"] == added == 9 and f["top"] == pytest.approx(45 + added, abs=0.01)
    assert f["what"] == "avoided" and p.limits.high - 0.01 <= f["room"] < p.limits.high + 3 and f["above"] < 61 + p.limits.high - 5  # lower than when nothing had measured it
    inside, outside = (p.wy > p.y[0] + 50) & (p.wy < p.y[-1] - 50), (p.wy < p.y[0] - 100) | (p.wy > p.y[-1] + 100)  # the line runs on past the area that was planned in, and looked at
    assert p.wsaw[inside].all() and outside.any() and not p.wsaw[outside].any() and summary(p, way)["over"] == summary(p, way)["under"] == 0
    u = p.under(way)
    assert u["looked"] == pytest.approx(1) and u["days"] == {"X_B23": (date(2023, 10, 1), date(2023, 12, 1))} and u["things"] == []  # the wires are a line on the map
    assert u["room"] >= p.limits.high + SLACK - 0.01
    h = page("T", p, way, free, [r], {}, ([], []), datetime.now(timezone.utc))
    assert "a laser scan saw nothing within 25 m of the line higher than 45 m" in h and "What the laser scans saw" in h
    assert "USGS scan X_B23, flown October to December 2023" in h and "Nothing under the route stands more than 35 m tall" in h


def test_a_scan_that_saw_wires_higher_than_was_assumed_wins_too():
    p, way, (r,), _ = scanned([line()], lambda x, y: np.where(np.abs(x) < 8, 90.0, 0.0))
    assert r.found["saw"] and r.found["top"] == pytest.approx(99, abs=0.01) and r.found["room"] >= p.limits.high - 0.01
    assert r.found["above"] >= 99 + p.limits.high - 0.01 and summary(p, way)["over"] > 0  # over 400 ft, and said: room over wires comes first


def test_what_a_scan_saw_that_no_map_has_is_cleared_like_the_ground_and_listed():
    def unmapped(x, y):  # something 60 m tall right across the way, such as a line that's on no map
        return np.where(np.abs(x) < 8, 60.0, 0.0)

    p, way, rs, _ = scanned([], unmapped)
    near = np.abs(way.at[:, 0]) <= p.limits.beside
    assert rs == [] and near.sum() >= 10 and (way.at[near, 2] - 500).min() >= 60 + p.seen.loose + p.limits.clear - 0.01
    u = p.under(way)
    assert len(u["things"]) == 1 and u["things"][0]["tall"] == pytest.approx(60) and abs(u["things"][0]["x"]) < 10 and u["room"] >= p.limits.clear + p.seen.loose - 0.01
    assert u["top"].max() == pytest.approx(560) and summary(p, way)["over"] == 0
    h = page("T", p, way, way, rs, {}, ([], []), datetime.now(timezone.utc))
    assert "60 m (197 ft) tall" in h and "that no map explains" in h


def test_a_way_is_put_right_for_what_a_closer_look_finds():
    p = Planner(around([A, B]), flat, [], cells=20_000)
    p.look(read=scanner(lambda x, y: 0 * x))  # nothing stands anywhere, as far as the first look saw
    way = p.way(A, B)
    assert summary(p, way)["highest"] < 90
    p.look(way, read=scanner(lambda x, y: np.where(np.abs(x) < 8, 70.0, 0.0)))
    assert (way.at[np.abs(way.at[:, 0]) <= p.limits.beside, 2] < 500 + 70 + p.limits.clear).all()  # as it was found, it's too low there
    again = p.refit(way)
    near = np.abs(again.at[:, 0]) <= p.limits.beside
    assert (again.at[near, 2] >= 500 + 70 + p.seen.loose + p.limits.clear - 0.01).all() and np.allclose(again.at[[0, -1], :2], way.at[[0, -1], :2])
    assert summary(p, again)["steepest"] <= p.limits.steepest * 1.01 and summary(p, again)["km"] == pytest.approx(summary(p, way)["km"])


def burnt(url, text=False):
    """The two lists of fires, as their services answer: the country's big ones, and California's."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    if int(q["resultOffset"][0]):
        return {"features": []}
    far_off = rectangle(-118.09, 34.23, -118.08, 34.24)  # 3 km north of the straight line from A to B
    if url.startswith(feeds.BURNED):
        assert q["where"] == ["year >= 2000"]
        return {"features": [feature(MID, fire_name="EATON", ig_date=20250108, acres=14419.0), feature(far_off, fire_name="STATION", ig_date=20090826, acres=165285.0),
                             feature(far_off, fire_name=None, ig_date=None, acres=5.0)]}
    assert url.startswith(feeds.BURNED_CA) and q["where"] == ["YEAR_ >= 2000"]
    day = lambda *d: datetime(*d, tzinfo=timezone.utc).timestamp() * 1000
    return {"features": [feature(rectangle(-118.055, 34.19, -118.03, 34.21), FIRE_NAME="EATON", ALARM_DATE=day(2025, 1, 8), CONT_DATE=day(2025, 1, 31), GIS_ACRES=14056.3),
                         feature(far_off, FIRE_NAME="LOWE FIRE", ALARM_DATE=day(2023, 9, 20), CONT_DATE=day(2023, 10, 2), GIS_ACRES=0.4)]}


def test_a_fire_in_both_lists_is_one_fire_with_the_day_it_was_out():
    eaton, lowe, station = sorted(feeds.fires(BOX, burnt), key=lambda r: r.name)
    assert (eaton.kind, eaton.name, eaton.note) == ("burned", "Eaton fire, January 2025", "14,419 acres (5,835 ha)") and eaton.rule == feeds.NOTE
    assert datetime.fromtimestamp(eaton.when, timezone.utc).date() == date(2025, 1, 31)  # as California's list says, not three months after it began
    assert eaton.shape.equals(MID.union(rectangle(-118.055, 34.19, -118.03, 34.21)))
    assert station.name == "Station fire, August 2009" and datetime.fromtimestamp(station.when, timezone.utc).date() == date(2009, 11, 24)
    assert (lowe.name, lowe.note) == ("Lowe fire, September 2023", "")


def test_helipads_that_the_faa_list_lacks_come_from_the_volunteers_list_once():
    listed = """"id","ident","type","name","latitude_deg","longitude_deg","elevation_ft"
1,"US-5841","heliport","Barley Flats Heliport",34.27659,-118.07217,5600
2,"3CL4","heliport","Pasadena Police  Benedict Heliport",34.19,-118.05,900
3,"KXYZ","small_airport","Some Field Airport",34.25,-118.15,800
4,"OLD","closed","Gone Heliport",34.2,-118.1,0
5,"FAR","heliport","Far Away Heliport",35.5,-118.1,0
6,"BAD","heliport","No Place",,,0
7,"US-0001","heliport","Heliport",34.1,-118.1,0
"""

    def get(url, text=False):
        assert url == feeds.PADS and text
        return listed

    got = {r.name: r for r in feeds.pads(BOX, get)}
    assert sorted(got) == ["Barley Flats (US-5841)", "Heliport (US-0001)", "Pasadena Police Benedict (3CL4)", "Some Field (KXYZ)"]  # not the closed one, the far one, the one with no place
    barley, field = got["Barley Flats (US-5841)"], got["Some Field (KXYZ)"]
    assert (barley.kind, barley.point, barley.note) == ("heliport", (-118.07217, 34.27659), feeds.VOLUNTEERS) and field.kind == "airport"
    flat = Flat(BOX)  # 500 m round a helipad, 2 km round an airfield
    wide = [shapely.transform(r.shape, flat.to, interleaved=False).area for r in (barley, field)]
    assert wide == pytest.approx([math.pi * 500**2, math.pi * 2000**2], rel=0.03)

    def faa(box, get):  # the FAA has the police helipad too, 20 m from where the volunteers put it
        return [Restriction("heliport", "Pasadena Police Benedict", Point(-118.0502, 34.1901).buffer(0.005), point=(-118.0502, 34.1901))]

    rs, missing = feeds.gather(BOX, get, {"faa": faa, "volunteers": feeds.pads})
    assert not missing and sorted(r.name for r in rs) == ["Barley Flats (US-5841)", "Heliport (US-0001)", "Pasadena Police Benedict", "Some Field (KXYZ)"]


def test_only_fires_newer_than_the_laser_scans_are_listed_and_never_avoided():
    fires = feeds.fires(BOX, burnt)
    p, way, rs, _ = scanned(fires, lambda x, y: 0 * x)  # the scan was flown from October to December 2023
    assert [r.name for r in rs] == ["Eaton fire, January 2025", "Lowe fire, September 2023"]  # the second was out on the scan's second day
    eaton, lowe = rs
    assert eaton.found["what"] == "noted" and not eaton.found["bad"] and 1500 < eaton.found["inside"] < 3000 and lowe.found["what"] == "beside"
    assert way.s[-1] == pytest.approx(9_200, rel=0.02)  # straight through
    h = page("T", p, way, way, rs, {}, ([], []), datetime.now(timezone.utc))
    assert "Burned since the laser scan: Eaton fire, January 2025" in h and "The Eaton fire of January 2025 burned along" in h and "Nothing in the way" in h
    assert planned(feeds.fires(BOX, burnt))[2] == []  # with no scan read, nothing is out of date


def test_the_highest_thing_near_a_place_and_how_tall_things_stand():
    seen = scan.Seen.over((0, 0, 200, 100))
    assert seen.top.shape == (10, 20) and not seen.looked.any() and seen.near(np.array([50.0]), np.array([50.0]), 30)[0][0] == -np.inf
    x, y = np.meshgrid(np.arange(5, 200, 10.0), np.arange(5, 100, 10.0))
    seen.add(x.ravel(), y.ravel(), np.full(x.size, 500.0), np.ones(x.size, bool))
    seen.add(np.array([105.0, 105.0, 999.0]), np.array([55.0, 55.0, 55.0]), np.array([540.0, 520.0, 900.0]))  # the last is outside
    top, looked = seen.near(np.array([105.0, 85.0, 75.0, 105.0, 500.0]), np.array([55.0, 55.0, 55.0, 85.0, 55.0]), 20)
    assert top.tolist() == [540, 540, 500, 500, -np.inf] and looked.tolist() == [True, True, True, True, False]
    assert seen.near(np.array([75.0]), np.array([75.0]), 20, square=True)[0][0] == 500 and seen.near(np.array([85.0]), np.array([75.0]), 20, square=True)[0][0] == 540
    assert seen.stands().max() == 40 and (seen.stands() > 0).sum() == 1
    assert (scan.flown("CA_LosAngeles_1_B23"), scan.flown("USGS_LPC_CA_LosAngeles_2016_LAS_2018"), scan.flown("unnamed")) == (2023, 2016, 0)


def laz(x, y, z, kind, when):
    import laspy

    las = laspy.LasData(laspy.LasHeader(point_format=6, version="1.4"))
    las.header.scales, las.header.offsets = [0.01] * 3, [float(np.min(x)), float(np.min(y)), 0.0]
    las.x, las.y, las.z, las.classification, las.gps_time = x, y, z, kind, np.full(len(x), when)
    out = io.BytesIO()
    las.write(out, do_compress=True)
    return out.getvalue()


def tree_of_files(name, flat_, tiles, when=datetime(2023, 10, 1)):
    """A laser scan as the USGS stores one. tiles: for each file, its points as metres east, north and up, and their classes."""
    files, listed = {}, {}
    lng, lat = flat_.back(0.0, 0.0)
    cx, cy = scan.mercator(lng, lat)
    b = [float(cx) - 2048, float(cy) - 2048, -2048.0, float(cx) + 2048, float(cy) + 2048, 2048.0]
    files[f"{scan.BUCKET}/{name}/ept.json"] = json.dumps({"bounds": b, "span": 128, "srs": {"horizontal": "3857"}, "dataType": "laszip"}).encode()
    for key, pts in tiles.items():
        x, y, z, kind = (np.asarray(v, float) for v in zip(*pts))
        mx, my = scan.mercator(*flat_.back(x, y))
        files[f"{scan.BUCKET}/{name}/ept-data/{key}.laz"] = laz(mx, my, z, kind.astype(np.uint8), (when - scan.GPS).total_seconds() - 1e9)
        listed[key] = len(x)
    first = {k: n for k, n in listed.items() if k.startswith("0-")} | {"1-0-0-0": -1, "1-1-1-0": 0}
    files[f"{scan.BUCKET}/{name}/ept-hierarchy/0-0-0-0.json"] = json.dumps(first).encode()
    files[f"{scan.BUCKET}/{name}/ept-hierarchy/1-0-0-0.json"] = json.dumps({k: n for k, n in listed.items() if not k.startswith("0-")} | {"9-0-0-0": 5}).encode()  # too deep to be wanted
    return files


def test_a_scan_is_read_with_its_wires_and_without_its_stray_points():
    flat_ = Flat((-118.06, 34.19, -118.04, 34.21))
    ground = [(x, y, 500.0, scan.GROUND) for x in range(-95, 100, 10) for y in range(-95, 100, 10)]
    high_wire = [(x, 5.0, 660.0, scan.HIGH) for x in range(-55, 60, 10)]  # 160 m up, where the scan's makers filed everything as a fault
    tower = [(65.0, -65.0, z, 1) for z in (510.0, 525.0, 540.0)]
    its_top = [(65.0, -65.0, 546.0, scan.HIGH), (66.0, -64.0, 551.0, scan.HIGH), (64.0, -66.0, 555.0, scan.HIGH)]  # few, but they touch the tower
    strays = [(85.0, 85.0, 700.0, scan.HIGH), (-85.0, -85.0, 700.0, scan.HIGH), (-80.0, -85.0, 702.0, scan.HIGH),  # one bird, and two
              (-65.0, 65.0, 700.0, scan.HIGH), (-64.0, 66.0, 701.0, scan.HIGH), (-66.0, 64.0, 702.0, scan.HIGH)]  # three that touch nothing
    files = tree_of_files("T_B23", flat_, {"0-0-0-0": ground + high_wire + tower + [(5.0, 55.0, 900.0, scan.LOW), (150.0, 5.0, 999.0, 1)],
                                           "1-0-0-0": its_top + strays})
    asked = []

    def get(url, days=None):
        asked.append(url)
        return files[url]

    where = shapely.transform(rectangle(-100, -100, 100, 100), flat_.back, interleaved=False)  # not the point at 150 m east
    seen = scan.seen("T_B23", where, flat_, scan.Seen.over((-100, -100, 160, 100)), get)

    def top(x, y):
        return float(seen.top[int((y + 100) // 10), int((x + 100) // 10)])

    assert [top(x, 5) for x in range(-55, 60, 10)] == [660.0] * 12 and top(65, -65) == 555 and top(5, 55) == 500
    assert top(85, 85) == top(-85, -85) == top(-65, 65) == 500 and top(155, 5) == -np.inf
    assert seen.days == {"T_B23": (date(2023, 10, 1), date(2023, 10, 1))} and seen.stands().max() == 160
    assert not any("9-0-0-0" in u for u in asked) and sum("ept-data" in u for u in asked) == 2
    with pytest.raises(ValueError):
        scan.seen("T_B23", where, flat_, seen, lambda url, days=None: json.dumps({"bounds": [0] * 6, "span": 128, "srs": {"horizontal": "26911"}, "dataType": "laszip"}).encode())


def test_each_place_is_taken_from_the_newest_scan_that_covers_it():
    flat_ = Flat((-118.06, 34.19, -118.04, 34.21))
    files = tree_of_files("T_B23", flat_, {"0-0-0-0": [(x, y, 600.0, 2) for x in range(-95, 100, 10) for y in range(-95, 100, 10)]})
    files |= tree_of_files("USGS_LPC_T_2016_LAS_2018", flat_, {"0-0-0-0": [(x, y, 550.0, 2) for x in range(-95, 100, 10) for y in range(-95, 100, 10)]}, datetime(2016, 5, 2))
    west, everywhere = (shapely.transform(rectangle(*c), flat_.back, interleaved=False) for c in ((-300, -300, 0, 300), (-300, -300, 300, 300)))
    files[scan.INDEX] = json.dumps({"features": [{"properties": {"name": "USGS_LPC_T_2016_LAS_2018"}, "geometry": mapping(everywhere)}, {"properties": {"name": "T_B23"}, "geometry": mapping(west)},
                                                 {"properties": {"name": "Elsewhere_B25"}, "geometry": mapping(rectangle(0, 0, 1, 1))}]}).encode()
    where = shapely.transform(rectangle(-100, -100, 100, 100), flat_.back, interleaved=False)
    seen = scan.look(where, flat_, scan.Seen.over((-100, -100, 100, 100)), lambda url, days=None: files[url])
    assert (seen.top[:, :10] == 600).all() and (seen.top[:, 10:] == 550).all()
    assert seen.days == {"T_B23": (date(2023, 10, 1),) * 2, "USGS_LPC_T_2016_LAS_2018": (date(2016, 5, 2),) * 2}


def test_a_file_is_kept_on_the_disk_and_asked_for_once(tmp_path, monkeypatch):
    asked = []

    class Answer(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(request, timeout=0):
        asked.append(request.full_url)
        return Answer(b"points")

    monkeypatch.setattr(scan.urllib.request, "urlopen", urlopen)
    for _ in range(2):
        assert scan.kept("https://x.example/a/b.laz", folder=tmp_path) == b"points"
    assert asked == ["https://x.example/a/b.laz"] and (tmp_path / "a/b.laz").read_bytes() == b"points" and list(tmp_path.rglob("*.part")) == []
    assert scan.kept("https://x.example/a/b.laz", days=0, folder=tmp_path) == b"points" and len(asked) == 2  # too old: asked for again


# Where power lines are


def test_power_lines_come_from_the_pieces_of_overtures_files_that_cover_the_box():
    import pyarrow as pa
    import pyarrow.parquet as pq

    rng = np.random.default_rng(0)
    rows = [("power", "power_line", "Big", {"voltage": "220000;66000", "operator": "SCE"}, LineString([(-118.05, 34.0), (-118.05, 34.2), (-118.05, 34.4)])),
            ("power", "minor_line", None, {}, LineString([(-118.07, 34.19), (-118.07, 34.21)])),
            ("power", "power_line", None, {"voltage": "66000"}, LineString([(-118.03, 34.19), (-118.03, 34.21)])),
            ("power", "power_line", None, {"location": "underground"}, LineString([(-118.02, 34.19), (-118.02, 34.21)])),
            ("power", "power_tower", None, {}, Point(-118.05, 34.2)),  # on the line
            ("power", "power_tower", None, {}, Point(-118.09, 34.2)),  # no line through it
            ("power", "power_pole", None, {}, Point(-118.08, 34.2)),
            ("transit", "railway", "Rails", {}, LineString([(-118.06, 34.19), (-118.06, 34.21)]))]
    rows += [("power", "power_line", "Far", {}, LineString([(-100 + a, 40 + b), (-100 + b, 41 + a)])) for a, b in rng.random((4000, 2))]  # elsewhere, in parts of the file that aren't fetched
    table = pa.table({"bbox": pa.array([dict(zip(("xmin", "ymin", "xmax", "ymax"), r[4].bounds)) for r in rows], pa.struct([(k, pa.float32()) for k in ("xmin", "xmax", "ymin", "ymax")])),
                      "subtype": [r[0] for r in rows], "class": [r[1] for r in rows], "names": pa.array([{"primary": r[2]} for r in rows], pa.struct([("primary", pa.string())])),
                      "source_tags": pa.array([list(r[3].items()) for r in rows], pa.map_(pa.string(), pa.string())), "geometry": [r[4].wkb for r in rows]})
    out = io.BytesIO()
    with pq.ParquetWriter(out, table.schema, compression="none") as writer:  # two parts: what's near, and what's far
        writer.write_table(table.slice(0, 8))
        writer.write_table(table.slice(8))
    file, fetched = out.getvalue(), []

    def get(url, text=False):
        assert text
        if "prefix=release/&" in url:
            return "<Prefix>release/2026-10-21.0/</Prefix><Prefix>release/2026-11-18.0/</Prefix>"
        assert "prefix=release/2026-11-18.0/theme=base/type=infrastructure/" in url
        return f"<Contents><Key>release/2026-11-18.0/theme=base/type=infrastructure/part-0.parquet</Key><LastModified>x</LastModified><Size>{len(file)}</Size></Contents>"

    def part(url, first, last):
        assert url.endswith("part-0.parquet")
        fetched.append(last - first + 1)
        return file[first:last + 1]

    found = {r.name: r for r in wires.osm((-118.2, 34.1, -118.0, 34.3), get, part)}
    assert set(found) == {"220 kV, Big", "Small power line", "66 kV", "towers with no line mapped", "poles with no line mapped"}
    assert [found[n].kind for n in ("220 kV, Big", "Small power line", "66 kV")] == ["power-high", "power-minor", "power-low"]
    big = found["220 kV, Big"]
    assert (big.wire.volts, big.wire.span, big.wire.source, big.note) == (220_000.0, 1600.0, "osm", "Run by SCE") and 34.07 < big.shape.bounds[1] < 34.09  # cut off 2 km outside the box
    assert found["Small power line"].wire.tall == wires.POLE and len(found["towers with no line mapped"].shape.geoms) == 1
    assert sum(fetched) < len(file) / 3 and len(file) > 250_000


def test_the_federal_map_and_the_faa_obstacle_file_are_read():
    north_south = LineString([(-118.05, 34.15), (-118.05, 34.25)])

    def get(url):
        if "Transmission" in url:
            return {"features": [feature(north_south, TYPE="AC; OVERHEAD", OWNER="SOUTHERN CALIFORNIA EDISON", VOLTAGE=500, SUB_1="VINCENT", SUB_2="MESA"),
                                 feature(north_south, TYPE="AC; UNDERGROUND", OWNER="X", VOLTAGE=230, SUB_1="A", SUB_2="B"),
                                 feature(north_south, TYPE="AC; OVERHEAD", OWNER="NOT AVAILABLE", VOLTAGE=-999999, SUB_1="TAP 123", SUB_2="NOT AVAILABLE"),
                                 feature(north_south, TYPE="OVERHEAD", OWNER=None, VOLTAGE=66, SUB_1="GOULD", SUB_2=None)]}
        return {"features": [feature(Point(-118.1, 34.2), OAS_Number="06-001992", Verified="O", Type_Code="CATENARY", AGL=500, AMSL=3000, Lighting="N", Horizontal="5", Vertical="E", Marking="S", Action="A"),
                             feature(Point(-118.1, 34.21), OAS_Number="06-000002", Verified="U", Type_Code="TOWER", AGL=300, AMSL=2000, Lighting="R", Horizontal="1", Vertical="A", Marking="P", Action="C"),
                             feature(Point(-118.1, 34.22), OAS_Number="06-000003", Verified="O", Type_Code="TOWER", AGL=300, AMSL=2000, Lighting="R", Horizontal="1", Vertical="A", Marking="P", Action="D")]}  # dismantled

    big, unknown, small = wires.federal(BOX, get)
    assert (big.kind, big.name, big.wire.volts, big.wire.source, big.note) == ("power-high", "500 kV, Vincent to Mesa", 500_000.0, "federal", "Owner on the federal map: Southern California Edison")
    assert (unknown.kind, unknown.name, unknown.wire.volts, unknown.note) == ("power-high", "voltage not mapped", None, "") and (small.kind, small.name) == ("power-low", "66 kV, Gould")
    span, mast = wires.obstacles(BOX, get)
    assert span.name == "Wire span, 152 m (500 ft) over the ground" and span.top == (3125, "sea") and span.wire.wide == pytest.approx(500 * FT) and span.rule == feeds.ABOVE
    assert span.note == "FAA obstacle 06-001992: marker balls, no lights. Its height may be 125 ft off and its place 500 ft"
    assert mast.name.startswith("Mast, 91 m") and mast.top == (2003, "sea") and mast.wire.wide == pytest.approx(320 * FT) and mast.note.endswith("its place 20 ft, and the FAA hasn't verified either")


def test_the_same_line_on_two_maps_is_one_line_and_a_lone_wire_span_reaches_every_way():
    ours = Restriction("power-high", "voltage not mapped", LineString([(-118.05, 34.15), (-118.05, 34.25)]), wire=Wire(None, source="osm"))
    theirs = Restriction("power-high", "220 kV, Vincent to Mesa", LineString([(-118.0505, 34.15), (-118.0505, 34.30)]), wire=Wire(220_000.0, wide=60.0, source="federal"))  # 46 m west, and 5.5 km further
    only_theirs = Restriction("power-low", "66 kV", LineString([(-118.15, 34.15), (-118.15, 34.25)]), wire=Wire(66_000.0, wide=60.0, source="federal"))
    lone = Restriction("obstacle", "Wire span, 100 m (328 ft) over the ground", Point(-118.10, 34.2), wire=Wire(None, 100.0, 0.0, 152.4, "faa"), note="FAA obstacle 1")
    on_a_line = Restriction("obstacle", "Wire span, 100 m (328 ft) over the ground", Point(-118.051, 34.2), wire=Wire(None, 100.0, 0.0, 152.4, "faa"), note="FAA obstacle 2")
    area = Restriction("restricted", "R-1", MID)
    out = wires.joined([ours, theirs, only_theirs, lone, on_a_line, area])
    assert theirs not in out and ours in out and only_theirs in out and area in out and len(out) == 6
    assert (ours.name, ours.wire.volts, ours.kind) == ("220 kV, Vincent to Mesa", 220_000.0, "power-high")
    (rest,) = [r for r in out if r.wire and r.wire.source == "federal" and r.name == theirs.name]  # what only the federal map has of it
    assert 34.24 < rest.shape.bounds[1] < 34.26 and rest.shape.bounds[3] == pytest.approx(34.30)
    far_one, near_one = (next(r for r in out if r.note.startswith(n)) for n in ("FAA obstacle 1", "FAA obstacle 2"))
    assert far_one.wire.wide == wires.LONE and "No map shows the line it's part of" in far_one.note and near_one.wire.wide == 152.4
    assert wires.joined([area]) == [area]


def hung(x0, y0, x1, y1, up, sag=1.0, step=0.7, rng=None, noise=0.03):
    """The points a scan has of one span of wire between two poles: metres east, north and above the sea, over ground at 500 m."""
    n = int(math.hypot(x1 - x0, y1 - y0) / step) + 1
    t = (np.arange(n) + (rng.random(n) if rng is not None else 0.5)) / n
    wobble = rng.normal(0, noise, (n, 3)) if rng is not None else np.zeros((n, 3))
    return np.column_stack([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, 500.0 + up - 4 * sag * t * (1 - t)]) + wobble


def scene():
    """300 m square of flat ground with a three-wire line on five poles, one wire from it to a hut, a wood, brush, a row of trees
    of one height, and a block of high ground with brush along its rim. Returns x, y, z and which points are ground."""
    rng = np.random.default_rng(3)
    gx, gy = (v.ravel() + rng.random(90_000) for v in np.meshgrid(np.arange(300.0), np.arange(300.0)))
    high = (gx >= 200) & (gy <= 80)
    parts, ground = [np.column_stack([gx, gy, np.where(high, 530.0, 500.0) + rng.normal(0, 0.03, 90_000)])], [np.ones(90_000, bool)]
    poles = np.linspace(15, 285, 5)
    for a, b in zip(poles[:-1], poles[1:]):
        parts += [hung(a, 150 + off, b, 150 + off, 10.0, 1.2, rng=rng) for off in (-1.1, 0.0, 1.1)]
    parts += [np.column_stack([np.full(20, x) + rng.normal(0, 0.1, 20), np.full(20, 150.0) + rng.normal(0, 0.1, 20), 500.5 + np.arange(20) * 0.5]) for x in poles]
    parts.append(hung(82.5, 150, 82.5, 60, 9.0, 0.8, step=0.9, rng=rng))  # to the hut
    hx, hy = (v.ravel() for v in np.meshgrid(np.arange(79.5, 86, 0.5), np.arange(54, 60, 0.5)))
    parts.append(np.column_stack([hx, hy, np.full(len(hx), 504.0)]))
    for tx, ty, tall in [(rng.uniform(100, 190), rng.uniform(185, 290), rng.uniform(8, 20)) for _ in range(120)] + [(120 + 4 * k, 40 + rng.uniform(-0.5, 0.5), 14 + rng.uniform(-0.2, 0.2)) for k in range(12)]:
        up = rng.uniform(2, tall, 150)
        r, turn = 2.5 * (tall - up) / (tall - 2) * np.sqrt(rng.random(150)), rng.uniform(0, 2 * np.pi, 150)
        parts.append(np.column_stack([tx + r * np.cos(turn), ty + r * np.sin(turn), 500 + up]))
    parts.append(np.column_stack([rng.uniform(0, 100, 3000), rng.uniform(200, 300, 3000), 500 + rng.uniform(0.5, 3.5, 3000)]))  # brush
    parts.append(np.column_stack([200 + rng.uniform(0, 0.8, 300), rng.uniform(0, 80, 300), 530 + rng.uniform(0.3, 1.0, 300)]))  # and along the rim
    ground += [np.zeros(len(p), bool) for p in parts[1:]]
    x, y, z = np.vstack(parts).T
    return x, y, z, np.concatenate(ground)


def test_wires_are_told_from_trees_brush_and_a_cliffs_rim_by_their_shape():
    x, y, z, ground = scene()
    found = [scan.Strand(xyz, over, "X", side) for xyz, over, side in scan.wires(x, y, z, ground, 0.0, 0.0, 300.0)]
    (line,) = scan.lines(found, unsure=True)  # the wire to the hut ends at a pole of the others, so it's of their line. Nothing in the wood, the brush, the row of trees or on the rim
    drop = [s for s in found if np.ptp(s.xyz[:, 1]) > 50]
    along = [s for s in found if s not in drop]
    assert len(drop) == 1 and np.median(abs(drop[0].xyz[:, 0] - 82.5)) < 0.1 and 85 < drop[0].length < 92 and drop[0].side < 0.1 and 8.0 < drop[0].over.min() < drop[0].over.max() < 10.3
    assert all(abs(s.xyz[:, 1] - 150).max() < 1.5 and 8.5 < s.over.min() < s.over.max() < 10.3 for s in along)
    for off in (-1.1, 0.0, 1.1):  # each of the three is found from end to end, though two of them come out as one strand a metre wide
        mine = np.concatenate([s.xyz[np.abs(s.xyz[:, 1] - 150 - off) < 0.3, 0] for s in along])
        assert mine.min() < 25 and mine.max() > 270 and np.diff(np.sort(mine)).max() < 12
    assert line.sure and line.wires == 2 and 330 < line.length < 365  # 270 m and the 90 m to the hut


def test_how_far_points_are_from_the_curve_of_a_hanging_wire():
    s = np.arange(0, 60, 0.7)
    assert scan.rough(s, 510 - 0.002 * (s - 30) ** 2) < 0.01 and scan.rough(s, 0 * s, 1) < 0.01
    bumpy = 510 + np.where((s // 6) % 2 == 0, 0.6, -0.6)
    assert scan.rough(s, bumpy) > scan.ROUGH and scan.rough(s, bumpy, 1) > scan.THIN
    clumps = np.concatenate([c + np.linspace(0, 1.5, 6) for c in (0, 14, 28, 42)])  # the tips of four trees: a curve goes through any four
    assert scan.rough(clumps, np.repeat([512.0, 511.0, 511.5, 510.0], 6)) == math.inf


def strand(x0, y0, x1, y1, up=10.0, side=0.05, step=1.0):
    n = int(math.hypot(x1 - x0, y1 - y0) / step) + 1
    t = np.linspace(0, 1, n)
    return scan.Strand(np.column_stack([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, np.full(n, 500.0 + up)]), np.full(n, float(up)), "X_B23", side)


def test_wires_side_by_side_or_end_to_end_are_one_line_and_one_wide_strand_alone_is_not_surely_a_wire():
    three = [strand(0, off, 100, off, 10 + abs(off)) for off in (-1.0, 0.0, 1.0)] + [strand(110, 0, 200, 30, 11)]  # and on past a pole, round a bend
    crossing = strand(50, -40, 50, 40, 6)  # under them, the other way: not the same line
    thin, wide = strand(300, 0, 340, 0, side=0.1), strand(300, 100, 345, 100, side=0.45)
    pair = [strand(300, 200, 350, 200, side=0.5), strand(300, 201, 350, 201, side=0.4)]  # two taken as one, twice: a line, not treetops
    found = scan.lines(three + [crossing, thin, wide] + pair)
    assert [(line.wires, len(line.strands), round(line.length)) for line in found] == [(3, 4, 195), (1, 1, 80), (2, 2, 50), (1, 1, 40)]  # a line's length is its own, not its wires' together
    assert all(line.sure for line in found) and found[0].over.max() == 11 and np.allclose(found[0].ends[:, :2], [[0, -1], [200, 30]])
    unsure = [line for line in scan.lines(three + [crossing, thin, wide] + pair, unsure=True) if not line.sure]
    assert len(unsure) == 1 and unsure[0].strands[0] is wide


def wired(flat_, wire, half=(300, 100)):
    """A scan's files for a strip of flat ground with wires over it, and the places in it."""
    ground = [(x + 0.5, y + 0.5, 500.0, scan.GROUND) for x in range(-half[0], half[0], 2) for y in range(-half[1], half[1], 2)]
    files = tree_of_files("T_B23", flat_, {"0-0-0-0": ground + [(x, y, z, 1) for x, y, z in wire]})
    files[scan.INDEX] = json.dumps({"features": [{"properties": {"name": "T_B23"}, "geometry": mapping(shapely.transform(rectangle(-2000, -2000, 2000, 2000), flat_.back, interleaved=False))}]}).encode()
    return files


@pytest.fixture(autouse=True)
def thin_scans_are_searched(monkeypatch):
    """The made-up scans here have a ground point every 2 m, which a real search would leave alone (scan.SPARSE)."""
    monkeypatch.setattr(scan, "SPARSE", 0.0)


def test_a_scan_with_too_few_points_isnt_searched_for_wires(monkeypatch):
    monkeypatch.setattr(scan, "SPARSE", 4.0)
    flat_ = Flat((-118.06, 34.19, -118.04, 34.21))
    files = wired(flat_, hung(-250, 0.0, 250, 0.0, 12.0, 1.5, rng=np.random.default_rng(5)))
    where = shapely.transform(rectangle(-300, -100, 300, 100), flat_.back, interleaved=False)
    got = scan.strung(where, flat_, lambda url, days=None: files[url])
    assert got.strands == [] and abs(got.thin - 600 * 200) < 1 and got.points > 30_000  # a quarter of a point to the square metre


def test_a_scan_is_searched_for_wires_a_square_at_a_time_and_a_wire_across_two_squares_is_whole():
    flat_ = Flat((-118.06, 34.19, -118.04, 34.21))
    rng = np.random.default_rng(5)
    files = wired(flat_, np.vstack([hung(a, 0.0, a + 100, 0.0, 12.0, 1.5, rng=rng) for a in range(-250, 250, 100)]))
    where = shapely.transform(rectangle(-300, -100, 300, 100), flat_.back, interleaved=False)
    got = scan.strung(where, flat_, lambda url, days=None: files[url])
    (line,) = scan.lines(got.strands)
    assert len(got.strands) == 2 and line.wires == 1 and 490 < line.length < 501  # cut where the squares meet, 480 m from the west edge, and counted once
    assert [round(v, -1) for v in sorted(float(s.xyz[:, 0].min()) for s in got.strands)] == [-250, 180] and 10 < line.over.min() < line.over.max() < 12.2
    assert got.points == 30_000 + 715 and abs(got.dense - 0.256) < 0.001 and got.days == {"T_B23": (date(2023, 10, 1),) * 2}
    assert abs(got.looked.area - 600 * 200) < 1


def test_a_wire_that_runs_out_of_the_place_searched_is_followed_to_its_end():
    flat_ = Flat((-118.06, 34.19, -118.04, 34.21))
    rng = np.random.default_rng(5)
    east = np.vstack([hung(a, 0.0, a + 100, 0.0, 12.0, 1.5, rng=rng) for a in range(-250, 550, 100)])
    north = np.vstack([hung(150.0, a, 150.0, a + 100, 9.0, 1.5, rng=rng) for a in range(0, 600, 100)])  # a branch, which leaves the first square nowhere
    files = wired(flat_, np.vstack([east, north]), (700, 700))
    where = shapely.transform(rectangle(-300, -100, -100, 100), flat_.back, interleaved=False)
    get = lambda url, days=None: files[url]  # noqa: E731
    assert round(sum(s.length for s in scan.strung(where, flat_, get).strands)) in range(145, 151)
    got = scan.followed(where, flat_, get)
    main, branch = scan.lines(got.strands)  # the branch too, once the search came to where it starts
    assert 790 < main.length < 801 and 590 < branch.length < 601 and abs(sum(s.length for s in got.strands) - main.length - branch.length) < 10  # no stretch of wire twice, where two searches meet
    assert got.looked.bounds[2] > 550 and got.looked.bounds[3] > 600 and got.looked.area < 0.5 * 1400 * 1400
    near = scan.followed(where, flat_, get, far=300)
    assert 400 < sum(s.length for s in near.strands) < 800 and near.looked.bounds[2] < 550


def test_wires_that_a_scan_saw_and_no_map_has_are_listed_and_flown_over_and_a_doubtful_row_is_shown_apart():
    mapped = Restriction("power-low", "66 kV, X to Y", LineString([(-118.07, 34.15), (-118.07, 34.25)]), wire=Wire(66_000.0))
    p = Planner(around([A, B]), flat, [mapped], cells=20_000)
    at = lambda lng: float(p.flat.to(lng, 34.2)[0])  # noqa: E731
    its_own = [strand(at(-118.07) + off, -300, at(-118.07) + off, 300, 12) for off in (-1.0, 1.0)]  # where the map has a line: that line's wires
    new = [strand(at(-118.03) + off, -400, at(-118.03) + off, 400, 60) for off in (-1.5, 0.0, 1.5)]  # 60 m up across the way, on no map
    maybe = strand(at(-118.05), -30, at(-118.05) + 40, -30, 15, side=0.5)  # one wide row of points by the way, and one far from it
    elsewhere = strand(at(-118.05), 2000, at(-118.05) + 40, 2000, 15, side=0.5)
    looked = rectangle(-5000, -3000, 5000, 3000)
    nothing = scanner(lambda x, y: 0 * x)  # the coarser look at the scan caught none of it
    p.learn(scan.Strung(its_own + new, looked, 4 * 10**8, {"X_B23": (date(2023, 10, 1), date(2023, 10, 2))}))
    p.look(read=nothing)
    free, way = p.way(A, B, rules=False), p.way(A, B)
    p.look(way, read=nothing)
    p.learn(scan.Strung([maybe, elsewhere], looked.buffer(10), 10**8, {"X_B23": (date(2023, 10, 1), date(2023, 10, 3))}))  # a second search adds to the first
    way = p.refit(way)
    over_66, seen = sorted(p.judge(way, free, A, B), key=lambda r: r.kind)
    assert (over_66.kind, seen.kind, seen.name) == ("power-low", "power-seen", "3 side by side, 800 m seen") and len(p.lines) == 2 and len(p.strung) == 7
    assert seen.note == "Seen in the USGS laser scan X_B23, flown October 2023: mostly 60 to 60 m over the ground, up to 60 m (197 ft). No map has them"
    assert seen.found["what"] == "avoided" and seen.found["room"] >= p.limits.wires - 0.01 and seen.wire.tall == 61 and seen.rule == feeds.ABOVE  # the cheapest way went through them
    near = np.abs(way.at[:, 0] - at(-118.03)) <= p.limits.beside
    assert near.sum() >= 10 and (way.at[near, 2] - 500).min() >= 61 + p.limits.wires - 0.01 and summary(p, way)["over"] == 0
    (doubt,) = p.doubtful(way)
    assert (round(doubt["metres"]), doubt["low"], doubt["high"]) == (40, 15, 15) and doubt["away"] <= p.limits.beside and 4.5 < doubt["km"] < 4.7
    assert abs(doubt["at"][0] - 34.2) < 0.001 and abs(doubt["at"][1] + 118.05) < 0.001 and p.sought.points == 5 * 10**8 and p.sought.days["X_B23"][1] == date(2023, 10, 3)
    h = page("T", p, way, free, [over_66, seen], {}, ([], []), datetime.now(timezone.utc))
    assert "Wires on no map" in h and "2 lines of wires were found, 1.4 km in all, and one of them is on no map" in h
    assert "One more row of points could be a single wire" in h and "40 m long, 15 to 15 m over the ground, 4.6 km along" in h


def canyon(lat, lng):
    """A canyon 100 m deep and 200 m from rim to rim, running north and south through the middle of the box."""
    return 500.0 + np.minimum(np.abs(np.asarray(lng) + 118.1) * 111_320.0 * math.cos(math.radians(34.15)), 100.0) + 0 * np.asarray(lat)


def test_where_no_scan_has_looked_it_stays_over_every_wire_that_could_hang_there():
    p = Planner(around([A, B]), canyon, [], Limits(span=300.0, pole=15.0), cell=25.0, cells=10**7)
    mid, rim = p._cell(*p.flat.to(-118.1, 34.15)), p._cell(*p.flat.to(-118.09, 34.15))
    assert abs(p.strings[rim] - 615) < 1  # on the flat, as high as a pole
    assert 612 < p.strings[mid] < 616 and p.ground[mid] < 515  # over the canyon, as high as a pole over the line from rim to rim
    x, y = (np.atleast_1d(v) for v in p.flat.to(-118.1, 34.15))
    assert p.unseen(x, y).all() and abs(p.floor(x, y)[0] - (p.strings[mid] + p.limits.wires)) < 0.01
    short = Planner(p.box, canyon, [], Limits(span=100.0, pole=15.0), cell=25.0, cells=10**7)
    assert short.strings[mid] < 580  # a span of 100 m doesn't reach from rim to rim
    off = Planner(p.box, canyon, [], Limits(span=0.0), cell=25.0, cells=10**7)
    assert off.strings is None and not off.unseen(x, y).any() and off.floor(x, y)[0] == -np.inf


def test_a_pole_is_a_thin_column_with_a_wire_at_its_top_and_a_tree_is_neither():
    rng = np.random.default_rng(3)
    pole = [(50.0, 50.0, k / 2) for k in range(4, 21)]  # 10 m tall
    lamp = [(120.0, 50.0, k / 2) for k in range(4, 17)]  # as thin, with no wire
    tree = [(80 + dx, 80 + dy, 4 + 8 * u) for dx, dy, u in rng.uniform([-3, -3, 0], [3, 3, 1], (600, 3))] + [(80.0, 80.0, k / 2) for k in range(4, 9)]
    x, y, h = (np.array(v, float) for v in zip(*(pole + lamp + tree)))
    got = scan.columns(x, y, h, 500 + h, 0.0, 0.0, 200.0)
    assert sorted(np.round(got[:, :2]).astype(int).tolist()) == [[50, 50], [120, 50]] and np.allclose(sorted(got[:, 3]), [8, 10]) and np.allclose(sorted(got[:, 2]), [508, 510])
    wire = scan.Strand(np.column_stack([np.arange(20.0, 81.0), np.full(61, 50.5), np.full(61, 509.6)]), np.full(61, 9.6))
    found = scan.poles(scan.Strung([wire], columns=got))
    assert len(found) == 1 and (round(found[0].x), round(found[0].y), found[0].tall) == (50, 50, 10.0)


def test_the_room_over_structures_counts_only_where_asked_and_only_at_ones_a_scan_confirms():
    tower = Restriction("obstacle", "Tower", Point(-118.05, 34.2), top=(650 * 3.28084, "sea"), wire=Wire(None, 100.0, 0.0, 30.0, "faa"))
    for structures, lifted in ((False, False), (True, True)):
        p = Planner(around([A, B]), flat, [tower], Limits(structures=structures), cells=20_000)
        x, y = (np.atleast_1d(v) for v in p.flat.to(-118.05, 34.2))
        assert p.supports()[0]["status"] == "published" and p.lift(x, y)[0] == 0  # nothing has looked
        seen = scan.Seen.over((p.x[0], p.y[0], p.x[-1], p.y[-1]))
        seen.add(np.r_[x, x + 20, x - 200], np.r_[y, y, y], np.array([640.0, 500.0, 500.0]), np.array([False, True, True]))
        p.measure(seen)
        s = p.supports()[0]
        assert (s["status"], s["kind"], round(s["tall"]), round(s["top"])) == ("confirmed", "mast", 140, 640)
        near, far_off = p.lift(x + 100, y), p.lift(x + 130, y)
        assert far_off[0] == 0 and (abs(near[0] - (640 + 400 * 0.3048 - 500 - 120)) < 0.01 if lifted else near[0] == 0)


def test_poles_and_wires_are_written_by_where_they_are_known_from_and_how_surely():
    from routeplan import lines
    line = Restriction("power-minor", "Line", LineString([(-118.06, 34.2), (-118.04, 34.2)]), wire=Wire(12_000, 25.0, 100.0, 30.0, "osm"), stands=[(-118.05, 34.2, "pole")])
    lone = Restriction("power-minor", "poles with no line mapped", MultiPoint([(-118.05, 34.21), (-118.049, 34.21), (-118.048, 34.21), (-118.03, 34.21)]), wire=Wire(None, 25.0, 0.0, 40.0, "osm"),
                       stands=[(-118.05, 34.21, "pole"), (-118.049, 34.21, "pole"), (-118.048, 34.21, "pole"), (-118.03, 34.21, "pole")])
    p = Planner(around([A, B]), flat, [line, lone], Limits(), cells=20_000)
    x, y = p.flat.to(-118.05, 34.2)
    p.sought = scan.Strung([scan.Strand(np.column_stack([x + np.arange(-30.0, 31), np.full(61, y + 300.0), np.full(61, 510.0)]), np.full(61, 10.0), "S", 0.05)],
                           columns=np.array([[x + 3, y + 2, 511.0, 11.0], [x + 30, y + 300.0, 510.5, 10.5], [x + 400, y + 700, 512.0, 12.0]]))
    p.lines = scan.lines(p.sought.strands)
    got = lines.collection(p)["features"]
    said = sorted((f["properties"]["what"], f["properties"]["source"], f["properties"]["status"]) for f in got)
    assert said == sorted([("pole", "map", "confirmed")] + [("pole", "map", "published")] * 4 + [("pole", "scan", "detected")]
                          + [("wire", "map", "published"), ("wire", "scan", "measured")] + [("wire", "map", "assumed")] * 2)  # the three lone poles in a row: two wires, not three
    pole = next(f for f in got if f["properties"]["status"] == "confirmed")
    assert pole["properties"]["height_m"] == 11.0 and pole["properties"]["kind"] == "pole"
    wire = next(f for f in got if f["properties"]["status"] == "measured")
    assert wire["properties"]["on_map"] is False and wire["properties"]["over_ground_m"] == 10.0 and len(wire["geometry"]["coordinates"][0]) == 3
