"""routeplan/server: the form's settings, the line of plans waiting, and the map's data. No planner is run and nothing is fetched."""

import json
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

import numpy as np
import pytest
from shapely.geometry import box as rectangle

from routeplan.__main__ import STEPS, parser
from routeplan.feeds import Restriction
from routeplan.plan import Limits, Planner, around
from routeplan.server import app, layers

ASKED = {"title": "A to B", "start": [34.2, -118.1], "end": [34.2, -118.0], "names": ["A", "B"], "settings": {"lowest": 60, "arrive": [60, 80], "short": True, "find_wires": "no", "allow": ["Rose Bowl"]}}
# a planner that says its stages, takes as long as its title says, and writes a map
FAKE = """
import json, sys, time
from pathlib import Path
out, title = Path(sys.argv[sys.argv.index("--out") + 1]), sys.argv[sys.argv.index("--title") + 1]
for n in (1, 2, 5, 6, 9):
    print(f"STEP {n}/9 x", file=sys.stderr, flush=True)
    time.sleep(float(title.split()[-1]) / 5 if title.split()[-1].replace(".", "").isdigit() else 0)
if "fail" in title:
    sys.exit("No way through.")
(out / "map.json").write_text(json.dumps({"title": title}))
print("Nothing in the way.")
"""


def fake(args, folder):
    return subprocess.Popen([sys.executable, "-c", FAKE, *args, "--out", str(folder)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def until(done, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if got := done():
            return got
        time.sleep(0.05)
    raise AssertionError("still waiting")


def test_the_form_has_every_setting_of_the_planner():
    names = {s["name"] for s in app.settings()}
    assert names == {a.dest for a in parser()._actions if a.option_strings} - set(app.NOT_ASKED)
    by = {s["name"]: s for s in app.settings()}
    assert by["airspeed"]["unit"] == "m/s" and by["lowest"]["unit"] == "m" and by["steepest"]["unit"] == "" and by["arrive"]["kind"] == "pair"
    assert by["rather"]["choices"] == ["low", "high"] and by["short"]["kind"] == "flag" and by["lowest"]["default"] == Limits().lowest
    assert all(s["group"] != "Other" for s in app.settings()), "a new setting of the planner has no place on the form yet: add it to app.GROUPS"


def test_what_is_asked_for_becomes_the_planners_own_arguments():
    args = app.arguments(ASKED)
    a = parser().parse_args(args)
    assert a.places == [(34.2, -118.1), (34.2, -118.0)] and a.lowest == 60 and a.arrive == [60.0, 80.0] and a.short and a.find_wires == "no" and a.allow == ["Rose Bowl"] and a.names == ["A", "B"]
    assert parser().parse_args(app.arguments({**ASKED, "settings": {"lag": -1}})).lag == -1  # a number under zero isn't taken for a setting
    for bad in ({"start": [100, 0]}, {"settings": {"lowest": "high"}}, {"settings": {"nonsense": 1}}, {"settings": {"rather": "sideways"}}, {"settings": {"arrive": [1]}}, {"end": None}):
        with pytest.raises(ValueError):
            app.arguments({**ASKED, **bad})
    assert "--out" not in app.arguments({**ASKED, "settings": {"allow": ["--out", "x"]}})  # nothing asked for can pass as another setting


def test_the_stages_to_expect_follow_the_settings():
    assert app.expected({"settings": {}}) == [1, 2, 3, 4, 5, 6, 7, 9]
    assert app.expected({"settings": {"find_wires": "route"}}) == list(range(1, 10))
    assert app.expected({"settings": {"no_scan": True}}) == [1, 2, 5, 6, 9] and app.expected({"settings": {"find_wires": "no"}}) == [1, 2, 4, 5, 6, 7, 9]


def test_plans_are_made_one_at_a_time_and_say_how_far_they_are(tmp_path):
    plans = app.Plans(tmp_path, fake)
    first, second = plans.add({**ASKED, "title": "slow 2"}), plans.add({**ASKED, "title": "quick 0"})
    seen = until(lambda: (s := plans.one(first))["progress"] and s)
    assert plans.one(second)["status"]["state"] == "waiting" and plans.one(second)["ahead"] == 1
    p = seen["progress"]
    assert 0 <= p["fraction"] < 1 and p["left"] > 0 and [s["n"] for s in p["steps"]] == [1, 2, 4, 5, 6, 7, 9] and "first guess" in p["from"]
    done = until(lambda: (s := plans.one(second))["status"]["state"] == "done" and s)
    assert plans.one(first)["status"]["state"] == "done" and done["status"]["clean"] and "map.json" in done["files"] and "Nothing in the way" in done["log"]
    assert set(plans.one(first)["status"]["took"]) == {"1", "2", "5", "6", "9"}
    third = plans.add({**ASKED, "title": "slow 1"})
    assert "earlier plans" in until(lambda: (s := plans.one(third))["progress"] and s)["progress"]["from"]
    assert [p["id"] for p in plans.all()][0] == third


def test_a_plan_can_fail_be_stopped_and_be_deleted(tmp_path):
    plans = app.Plans(tmp_path, fake)
    bad = plans.add({**ASKED, "title": "fail"})
    failed = until(lambda: (s := plans.one(bad))["status"]["state"] == "failed" and s)
    assert failed["status"]["error"] == "No way through."
    slow, waits = plans.add({**ASKED, "title": "slow 30"}), plans.add({**ASKED, "title": "quick 0"})
    until(lambda: plans.one(slow)["status"]["state"] == "running")
    assert not plans.delete(slow) and plans.cancel(waits) and plans.one(waits)["status"]["state"] == "cancelled"
    assert plans.cancel(slow)
    until(lambda: plans.one(slow)["status"]["state"] == "cancelled")
    assert plans.delete(slow) and plans.one(slow) is None and not plans.delete("..") and plans.folder("../x") is None


def test_a_plan_left_unfinished_by_a_server_that_stopped_is_said_to_have_failed(tmp_path):
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "status.json").write_text(json.dumps({"state": "running", "made": 1}))
    assert app.Plans(tmp_path, fake).one("old")["status"]["state"] == "failed"


def test_over_the_web(tmp_path):
    (tmp_path / "hangar").mkdir()
    (tmp_path / "hangar" / "kite.toml").write_text('name = "Kite"\nover-wires = 12\n')
    server = app.serving(tmp_path / "plans", port=0, hangars=[tmp_path / "hangar"], run=fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{server.server_address[1]}"

    def ask(path, body=None, method=None, headers=None):
        r = urllib.request.Request(at + path, None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json", **(headers or {})}, method=method)
        try:
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=10) as got:
                return got.status, got.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        assert b"Route planner" in ask("/")[1] and ask("/static/app.js")[0] == 200 and ask("/static/../app.py")[0] == 404
        s = json.loads(ask("/api/settings")[1])
        assert s["aircraft"] == [{"file": "kite.toml", "name": "Kite", "values": {"over_wires": 12}}] and s["steps"] == list(STEPS)
        assert ask("/api/plans", {**ASKED, "settings": {"rather": "sideways"}})[0] == 400
        assert ask("/api/plans", ASKED, headers={"Origin": "http://elsewhere.example"})[0] == 403
        code, made = ask("/api/plans", ASKED)
        name = json.loads(made)["id"]
        until(lambda: json.loads(ask(f"/api/plans/{name}")[1])["status"]["state"] == "done")
        assert json.loads(ask(f"/api/plans/{name}/map.json")[1])["title"] == "A to B"
        assert b"lowest = 60" in ask(f"/api/plans/{name}/aircraft.toml")[1] and ask(f"/api/plans/{name}/all.zip")[1][:2] == b"PK"
        assert ask(f"/api/plans/{name}/secrets.txt")[0] == 404 and ask("/api/plans/..%2F..")[0] == 404
        assert json.loads(ask(f"/api/plans/{name}", method="DELETE")[1])["ok"] and json.loads(ask("/api/plans")[1])["plans"] == []
    finally:
        server.shutdown()


def test_the_maps_data_is_plain_and_whole(tmp_path):
    a, b = (34.20, -118.10), (34.20, -118.00)
    p = Planner(around([a, b]), lambda lat, lng: np.zeros(np.broadcast(lat, lng).shape) + 500.0, [Restriction("restricted", "X", rectangle(-118.06, 34.18, -118.04, 34.22))], Limits(), cells=20_000)
    free, way = p.way(a, b, rules=False), p.way(a, b)
    rs = p.judge(way, free, a, b)
    layers.draft(tmp_path, p, "with no rules", free)
    layers.draft(tmp_path, p, "with no rules", free)
    assert [d["name"] for d in json.loads((tmp_path / "drafts.json").read_text())] == ["with no rules"]
    got = json.loads(json.dumps(layers.extra(p, way, free, rs, None, "A to B", ("A", "B"), datetime.now(timezone.utc), {"x": "y"}), allow_nan=False))
    assert got["headline"].startswith("Not cleared") and got["free"] and len(got["profile"]["s"]) == len(got["profile"]["ll"]) == len(got["profile"]["g"])
    r = got["restrictions"][0]
    assert (r["what"], r["group"], r["n"], r["geometry"]["type"]) == ("avoided", "security", 1, "Polygon") and "Route passes" in r["text"]
    assert abs(got["route"][0][0] - a[0]) < 1e-3 and abs(got["route"][-1][1] - b[1]) < 1e-3 and got["unscanned"]  # no scan was read, so none has looked anywhere
