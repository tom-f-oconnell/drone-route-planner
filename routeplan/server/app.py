"""A small web server for the planner: a map of each plan that can be zoomed and switched, and a form that makes new plans.

    python3 -m routeplan.server                 then open http://127.0.0.1:8765
    python3 -m routeplan.server --plans DIR     where plans are kept (out/plans)

It needs nothing beyond what the planner needs: Python's own web server, and a map library (Leaflet) that is kept in static/.
The map's background pictures come from the USGS, Esri and OpenStreetMap as the browser asks for them.

Plans are made by running `python -m routeplan` as a program of its own, one at a time: a 35 km plan takes six to nine minutes
and up to 11 GB. The rest wait their turn. Each plan is a folder under --plans, with what was asked for (request.json), how it
went (status.json, log.txt) and what the planner wrote. Any folder there that holds a plan is listed, whoever made it.

It listens on this computer only unless --host says otherwise. It has no sign-in: anyone who can reach it can start plans and
delete them.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import mimetypes
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..__main__ import STEPS, parser

STATIC = Path(__file__).parent / "static"
FILES = ("index.html", "route.geojson", "route.csv", "route.waypoints", "map.json", "wires.geojson", "drafts.json", "log.txt", "request.json", "status.json")
NOT_ASKED = ("help", "places", "check", "out", "aircraft", "title", "names")  # the form has its own fields for the ends and names, and the rest make no sense from a page
GROUPS = {  # where each setting goes on the form. One that is added to the planner later, and isn't here, goes under "Other"
    "Aircraft": ("airspeed", "bank", "turn", "rate", "sink", "steepest", "delay", "straight", "arrive"),
    "Heights, rules and permissions": ("lowest", "highest", "rather", "margin", "clear", "beside", "allow", "when", "hours"),
    "Wind": ("wind", "lag", "hang", "short"),
    "Power lines and laser scans": ("over_wires", "over_high", "longest_span", "tallest_pole", "structures", "find_wires", "no_scan"),
    "The search": ("cell", "room"),
}
# seconds that each stage takes, as (at least, and for each kilometre between the two ends), until this server has plans of its own to go by.
# From a 2 km and a 19 km plan in the San Gabriel Mountains, California, on four cores with their laser scans already fetched. The first plan of a place also has to fetch them
GUESS = {1: (40, 0.5), 2: (2, 0.1), 3: (65, 0), 4: (5, 2.4), 5: (1, 2.3), 6: (3, 3), 7: (3, 0.6), 8: (10, 14.5), 9: (1, 0.1)}


def settings() -> list[dict]:
    """Every setting of the planner that a form can ask for, read off its own parser: name, kind, default, choices and what it means."""
    where = {dest: group for group, dests in GROUPS.items() for dest in dests}
    out = []
    for a in parser()._actions:
        if a.dest in NOT_ASKED or not a.option_strings:
            continue
        kind = ("flag" if isinstance(a, argparse._StoreTrueAction) else "choice" if a.choices else "list" if a.nargs == "*" else "pair" if a.nargs == 2
                else "time" if a.dest == "when" else "number" if a.type is float else "text")
        default = list(a.default) if isinstance(a.default, (tuple, list)) else a.default
        text = (a.help or "").replace("%(default)g", "{}").replace("%(default)s", "{}").format(*[a.default] * 4) if a.help else ""
        unit = "m/s" if re.match(r"metres a second", text) else "" if re.match(r"metres up or down per metre", text) else "m" if re.match(r"metres", text) else "km" if re.match(r"kilometres", text) else "degrees" if re.match(r"degrees", text) else "s" if re.match(r"seconds", text) else ""
        out.append({"name": a.dest, "flag": a.option_strings[0], "kind": kind, "default": default, "choices": list(a.choices) if a.choices else None, "help": text, "unit": unit,
                    "group": where.get(a.dest, "Other")})
    order = {dest: i for i, dest in enumerate(d for dests in GROUPS.values() for d in dests)}
    return sorted(out, key=lambda s: order.get(s["name"], 999))


def aircraft(folders: list[Path]) -> list[dict]:
    """The aircraft files there are to start from: each one's name and its settings, by the form's names."""
    out = []
    for folder in folders:
        for file in sorted(folder.glob("*.toml")) if folder.is_dir() else []:
            try:
                had = tomllib.loads(file.read_text())
            except (OSError, ValueError):
                continue
            out.append({"file": file.name, "name": had.get("name", file.stem), "values": {k.replace("-", "_"): v for k, v in had.items() if k not in ("name", "notes")}})
    return out


def arguments(asked: dict) -> list[str]:
    """What was asked for on the form, as the planner's own arguments. Raises ValueError for anything it wouldn't take."""
    def number(v, what):
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{what}: {v!r} isn't a number") from None
        if not math.isfinite(v):
            raise ValueError(f"{what}: {v!r} isn't a number")
        return f"{v:.7g}"

    ends = []
    for name in ("start", "end"):
        at = asked.get(name)
        if not isinstance(at, (list, tuple)) or len(at) != 2:
            raise ValueError(f"give the {name} as a latitude and a longitude")
        lat, lng = float(number(at[0], name)), float(number(at[1], name))
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError(f"the {name} isn't a place on Earth: {lat}, {lng}")
        ends.append(f"{lat:.6f},{lng:.6f}")
    out = [*ends]
    if asked.get("title"):
        out += ["--title", str(asked["title"])[:120]]
    names = asked.get("names") or []
    if len(names) == 2 and all(isinstance(n, str) and n.strip() for n in names):
        out += ["--names", names[0].strip()[:40], names[1].strip()[:40]]
    known = {s["name"]: s for s in settings()}
    for name, v in (asked.get("settings") or {}).items():
        if name not in known:
            raise ValueError(f"no setting called {name}")
        s = known[name]
        if v is None or v == "" or v == []:
            continue
        if s["kind"] == "flag":
            out += [s["flag"]] if v is True else []
        elif s["kind"] == "choice":
            if v not in s["choices"]:
                raise ValueError(f"{name}: {v!r} isn't one of {', '.join(s['choices'])}")
            out += [s["flag"], v]
        elif s["kind"] == "pair":
            if not isinstance(v, (list, tuple)) or len(v) != 2:
                raise ValueError(f"{name} takes two numbers")
            out += [s["flag"], number(v[0], name), number(v[1], name)]
        elif s["kind"] == "list":
            out += [s["flag"], *[str(x)[:80] for x in (v if isinstance(v, list) else [v]) if str(x).strip() and not str(x).startswith("-")]]
        elif s["kind"] == "number":
            out += [f"{s['flag']}={number(v, name)}"]  # with =, so that a number under zero isn't taken for another setting
        else:
            out += [f"{s['flag']}={str(v)[:80]}"]
    return out


def checked(args: list[str]) -> None:
    """Has the planner's own parser read the arguments, so that what it would refuse is refused before anything is started."""
    said = io.StringIO()
    old, sys.stderr = sys.stderr, said
    try:
        parser().parse_args(args)
    except SystemExit:
        raise ValueError(said.getvalue().strip().splitlines()[-1].split("error: ")[-1] or "the planner wouldn't take that") from None
    finally:
        sys.stderr = old


def toml(asked: dict) -> str:
    """The settings asked for as an aircraft file that `--aircraft` reads."""
    lines = [f"# Made by the planner's server from the plan \"{asked.get('title') or 'untitled'}\".", f"name = {json.dumps(asked.get('title') or 'From the server')}", ""]
    known = {s["name"]: s for s in settings()}
    for name, v in (asked.get("settings") or {}).items():
        if name not in known or known[name]["kind"] in ("list", "time") or name in ("hours", "room") or v is None or v == "":
            continue
        lines.append(f"{name.replace('_', '-')} = {json.dumps(v)}")
    return "\n".join(lines) + "\n"


def between(a, b) -> float:
    """Kilometres between two places, as (lat, lng)."""
    la, lb = math.radians(a[0]), math.radians(b[0])
    h = math.sin((lb - la) / 2) ** 2 + math.cos(la) * math.cos(lb) * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def expected(asked: dict) -> list[int]:
    """The stages that a plan will go through: fewer without laser scans, or without the search for wires."""
    s = asked.get("settings") or {}
    scans, find = not s.get("no_scan"), s.get("find_wires") or "ends"
    return [n for n in range(1, len(STEPS) + 1) if not (n in (3, 4, 7, 8) and not scans or n == 3 and find == "no" or n == 8 and find != "route")]


class Plans:
    """The plans in a folder, and the one that is being made."""

    def __init__(self, root: Path, run=None):
        self.root, self.lock, self.waiting, self.now, self.process = Path(root), threading.RLock(), [], None, None
        self.run = run or (lambda args, folder: subprocess.Popen([sys.executable, "-u", "-m", "routeplan", *args, "--out", str(folder)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace"))
        self.root.mkdir(parents=True, exist_ok=True)
        for folder in self.root.iterdir():  # what a server before this one left unfinished can't be finished now
            status = self._read(folder / "status.json")
            if status and status.get("state") in ("waiting", "running"):
                self._write(folder, {**status, "state": "failed", "error": "The server was stopped while this was being planned."})
        threading.Thread(target=self._work, daemon=True).start()

    @staticmethod
    def _read(file: Path):
        try:
            return json.loads(file.read_text())
        except (OSError, ValueError):
            return None

    def _write(self, folder: Path, status: dict) -> None:
        with self.lock:
            tmp = folder / "status.json.tmp"
            tmp.write_text(json.dumps(status))
            tmp.replace(folder / "status.json")

    def folder(self, name: str) -> Path | None:
        """A plan's folder, if there is one of that name right under the root."""
        folder = self.root / name
        return folder if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", name) and folder.is_dir() and folder.parent.resolve() == self.root.resolve() else None

    def all(self) -> list[dict]:
        out = []
        for folder in self.root.iterdir():
            if not folder.is_dir():
                continue
            status, has = self._read(folder / "status.json"), (folder / "map.json").exists()
            if not status and not has:
                continue
            asked = self._read(folder / "request.json") or {}
            status = status or {"state": "done", "made": (folder / "map.json").stat().st_mtime}
            out.append({"id": folder.name, "title": asked.get("title") or status.get("title") or folder.name, "state": status["state"], "made": status.get("made"), "km": status.get("km"), "has_map": has})
        return sorted(out, key=lambda p: -(p["made"] or 0))

    def history(self) -> list[dict]:
        """How long each stage took in the plans that this folder holds."""
        out = []
        for folder in self.root.iterdir():
            status = self._read(folder / "status.json") if folder.is_dir() else None
            if status and status.get("state") == "done" and status.get("took") and status.get("km"):
                out.append({"km": status["km"], "took": {int(k): v for k, v in status["took"].items()}})
        return out

    def guess(self, n: int, km: float, history: list[dict]) -> float:
        """Seconds that a stage will likely take: as in the plan most like this one in length that went through it, scaled to this
        one's length where that stage grows with it. With no such plan, from GUESS."""
        base, each = GUESS.get(n, (10, 0))
        mine = base + each * km
        had = [h for h in history if n in h["took"]]
        if not had:
            return mine
        like = min(had, key=lambda h: abs(math.log(max(h["km"], 0.1) / max(km, 0.1))))
        theirs = base + each * like["km"]
        return like["took"][n] * (mine / theirs if theirs > 0 else 1.0)

    def progress(self, status: dict, asked: dict) -> dict | None:
        """How far a plan that is being made has come, and a guess at the seconds left."""
        if status.get("state") != "running":
            return None
        km, steps, history, now = status.get("km") or 1.0, expected(asked), self.history(), time.time()
        began = {int(k): v for k, v in (status.get("began") or {}).items()}
        at = max(began) if began else 0
        each = {n: self.guess(n, km, history) for n in steps}
        done = sum(each[n] for n in steps if n < at)
        within = now - began[at] if at else now - status.get("started", now)
        current = each.get(at, 20.0)
        # a stage that has run past its guess is taken to have a quarter of the time it has taken still to go
        left = max(current - within, 0.25 * within if at else 0.0) + sum(each[n] for n in steps if n > at)
        total = done + within + left
        return {"step": at, "name": STEPS[at - 1] if at else "starting", "steps": [{"n": n, "name": STEPS[n - 1], "state": "done" if n < at else "now" if n == at else "to come",
                                                                                 "took": (status.get("took") or {}).get(str(n))} for n in steps],
                "elapsed": now - status.get("started", now), "left": left, "fraction": min(0.99, (done + within) / total) if total > 0 else 0.0,
                "from": "earlier plans made here" if history else "a first guess, which the first plans made here will put right"}

    def one(self, name: str) -> dict | None:
        folder = self.folder(name)
        if folder is None:
            return None
        asked = self._read(folder / "request.json") or {}
        status = self._read(folder / "status.json") or {"state": "done", "made": (folder / "map.json").stat().st_mtime if (folder / "map.json").exists() else None}
        log = ""
        try:
            log = (folder / "log.txt").read_text(errors="replace")[-6000:]
        except OSError:
            pass
        with self.lock:
            ahead = self.waiting.index(name) + (1 if self.now else 0) if name in self.waiting else 0
        return {"id": name, "request": asked, "status": status, "progress": self.progress(status, asked), "ahead": ahead, "log": log,
                "drafts": self._read(folder / "drafts.json") or [], "files": [f for f in FILES if (folder / f).exists()]}

    def add(self, asked: dict) -> str:
        args = arguments(asked)
        checked(args)
        start, end = asked["start"], asked["end"]
        title = str(asked.get("title") or "").strip() or f"{start[0]:.3f}, {start[1]:.3f} to {end[0]:.3f}, {end[1]:.3f}"
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "plan"
        with self.lock:
            name = f"{datetime.now():%Y%m%d-%H%M%S}-{slug}"
            while (self.root / name).exists():
                name += "x"
            folder = self.root / name
            folder.mkdir()
            (folder / "request.json").write_text(json.dumps({**asked, "title": title, "arguments": args}, indent=1))
            self._write(folder, {"state": "waiting", "made": time.time(), "title": title, "km": round(between(start, end), 2)})
            self.waiting.append(name)
        return name

    def cancel(self, name: str) -> bool:
        with self.lock:
            folder = self.folder(name)
            if folder is None:
                return False
            if name in self.waiting:
                self.waiting.remove(name)
                self._write(folder, {**(self._read(folder / "status.json") or {}), "state": "cancelled", "ended": time.time()})
                return True
            if self.now == name and self.process is not None:
                self.process.terminate()  # our own: the planner started for this plan
                return True
        return False

    def delete(self, name: str) -> bool:
        with self.lock:
            folder = self.folder(name)
            if folder is None or name == self.now or name in self.waiting or not ((folder / "request.json").exists() or (folder / "map.json").exists()):
                return False
            shutil.rmtree(folder)
            return True

    def _work(self) -> None:
        while True:
            with self.lock:
                name = self.waiting.pop(0) if self.waiting else None
                self.now = name
            if name is None:
                time.sleep(0.3)
                continue
            try:
                self._make(name)
            except Exception as e:  # the next plan still gets its turn
                folder = self.root / name
                if folder.is_dir():
                    self._write(folder, {**(self._read(folder / "status.json") or {}), "state": "failed", "error": f"{type(e).__name__}: {e}"[:300], "ended": time.time()})
            with self.lock:
                self.now = self.process = None

    def _make(self, name: str) -> None:
        folder = self.root / name
        asked = self._read(folder / "request.json")
        status = {**(self._read(folder / "status.json") or {}), "state": "running", "started": time.time(), "began": {}, "took": {}}
        self._write(folder, status)
        process = self.run(asked["arguments"], folder)
        with self.lock:
            self.process = process
        log, writing = open(folder / "log.txt", "a"), threading.Lock()

        def read(stream):
            for line in stream:
                m = re.match(r"STEP (\d+)/\d+ ", line)
                with writing:
                    if m:
                        n, now = int(m.group(1)), time.time()
                        for k, began in status["began"].items():
                            status["took"].setdefault(k, round(now - began, 1))
                        status["began"][str(n)] = now
                        self._write(folder, status)
                    log.write(line)
                    log.flush()

        readers = [threading.Thread(target=read, args=(s,), daemon=True) for s in (process.stdout, process.stderr)]
        for r in readers:
            r.start()
        code = process.wait()
        for r in readers:
            r.join(5)
        log.close()
        now = time.time()
        for k, began in status["began"].items():
            status["took"].setdefault(k, round(now - began, 1))
        made = (folder / "map.json").exists()
        # the planner ends with 1 where a plan breaks a rule or something couldn't be checked: still a plan, and its page says what
        state = "done" if made and code in (0, 1) else "cancelled" if code < 0 else "failed"
        last = [x for x in (folder / "log.txt").read_text(errors="replace").splitlines() if x.strip() and not x.startswith("STEP")][-1:]
        self._write(folder, {**status, "state": state, "ended": now, "code": code, "clean": code == 0, **({"error": (last or ["The planner stopped without saying why."])[0][:400]} if state == "failed" else {})})


class Handler(BaseHTTPRequestHandler):
    plans: Plans
    hangars: list[Path]
    server_version = "routeplan"

    def log_message(self, *a):
        pass

    def send(self, code: int, body, kind: str = "application/json", name: str | None = None) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode() if kind == "application/json" else str(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + ("; charset=utf-8" if kind.startswith("text/") or kind == "application/json" else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if name:
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 200_000:
            raise ValueError("too much")
        got = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(got, dict):
            raise ValueError("not a form")
        return got

    def ours(self) -> bool:
        """Whether a request that changes something comes from this server's own page: another site open in the same browser can't
        then start plans or delete them here."""
        origin = self.headers.get("Origin")
        return origin is None or urlparse(origin).netloc == self.headers.get("Host")

    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        parts = [x for x in path.split("/") if x]
        try:
            if not parts:
                return self.send(200, (STATIC / "index.html").read_bytes(), "text/html")
            if parts[0] == "static" and len(parts) >= 2:
                file = (STATIC / "/".join(parts[1:])).resolve()
                if STATIC.resolve() not in file.parents or not file.is_file():
                    return self.send(404, {"error": "no such file"})
                return self.send(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            if parts == ["api", "settings"]:
                return self.send(200, {"settings": settings(), "aircraft": aircraft(self.hangars), "steps": list(STEPS)})
            if parts == ["api", "plans"]:
                return self.send(200, {"plans": self.plans.all()})
            if parts[:2] == ["api", "plans"] and len(parts) >= 3:
                folder = self.plans.folder(parts[2])
                if folder is None:
                    return self.send(404, {"error": "no such plan"})
                if len(parts) == 3:
                    return self.send(200, self.plans.one(parts[2]))
                if parts[3] == "aircraft.toml":
                    return self.send(200, toml(self.plans._read(folder / "request.json") or {}), "text/plain", f"{parts[2]}.toml")
                if parts[3] == "all.zip":
                    held = io.BytesIO()
                    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as z:
                        for f in FILES:
                            if (folder / f).exists():
                                z.write(folder / f, f"{parts[2]}/{f}")
                    return self.send(200, held.getvalue(), "application/zip", f"{parts[2]}.zip")
                if parts[3] in FILES and (folder / parts[3]).exists():
                    kind = "text/html" if parts[3].endswith(".html") else "application/json" if parts[3].endswith("json") else "text/plain"
                    return self.send(200, (folder / parts[3]).read_bytes(), kind, f"{parts[2]}-{parts[3]}" if "download" in self.path.partition("?")[2] else None)
            self.send(404, {"error": "nothing here"})
        except (OSError, ValueError) as e:
            self.send(500, {"error": str(e)[:300]})

    def do_POST(self):
        parts = [x for x in unquote(urlparse(self.path).path).split("/") if x]
        if not self.ours():
            return self.send(403, {"error": "not from this server's own page"})
        try:
            if parts == ["api", "plans"]:
                return self.send(200, {"id": self.plans.add(self.body())})
            if parts == ["api", "check"]:
                checked(arguments(self.body()))
                return self.send(200, {"ok": True})
            if parts[:2] == ["api", "plans"] and len(parts) == 4 and parts[3] == "cancel":
                return self.send(200, {"ok": self.plans.cancel(parts[2])})
            self.send(404, {"error": "nothing here"})
        except (ValueError, KeyError, TypeError) as e:
            self.send(400, {"error": str(e)[:300]})

    def do_DELETE(self):
        parts = [x for x in unquote(urlparse(self.path).path).split("/") if x]
        if not self.ours():
            return self.send(403, {"error": "not from this server's own page"})
        if parts[:2] == ["api", "plans"] and len(parts) == 3:
            return self.send(200, {"ok": self.plans.delete(parts[2])})
        self.send(404, {"error": "nothing here"})


def serving(plans: Path, host: str = "127.0.0.1", port: int = 8765, hangars: list[Path] | None = None, run=None) -> ThreadingHTTPServer:
    handler = type("Bound", (Handler,), {"plans": Plans(plans, run), "hangars": hangars if hangars is not None else [Path("aircraft"), Path(__file__).parents[2] / "aircraft"]})
    return ThreadingHTTPServer((host, port), handler)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--plans", type=Path, default=Path("out/plans"), help="the folder that plans are kept in (%(default)s)")
    ap.add_argument("--host", default="127.0.0.1", help="the address to listen on (%(default)s: this computer only. 0.0.0.0 lets anyone on the network make and delete plans)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--aircraft", type=Path, action="append", metavar="FOLDER", help="a folder of aircraft files to offer on the form (aircraft/ here, and the planner's own)")
    a = ap.parse_args()
    hangars = list(dict.fromkeys(p.resolve() for p in (a.aircraft or [Path("aircraft"), Path(__file__).parents[2] / "aircraft"])))
    server = serving(a.plans, a.host, a.port, hangars)
    print(f"Plans are kept in {a.plans.resolve()}. Open http://{'127.0.0.1' if a.host in ('0.0.0.0', '') else a.host}:{a.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
