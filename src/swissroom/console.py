"""What a run shows in the terminal while it works: one readable line per event, a status line, a summary.

Renders the classifier's units and net.log as they grow, the same data the browser viewer shows. Colours only on a terminal
and without NO_COLOR.
"""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from swissroom.watch import Tail

WATCH_PORT = 8765
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class Console:
    """Renders the classifier's units: one line when an action starts, one more if it fails or writes a script."""

    def __init__(self, out: Path, classifier, stream=sys.stdout):
        self.out, self.s, self.k = Path(out), stream, classifier
        self.tty = stream.isatty()
        self.color = self.tty and not os.environ.get("NO_COLOR")
        self.net = Tail(self.out / "net.log")
        self.start, self.hosts, self.denied, self.frame = time.monotonic(), set(), 0, 0
        self.unreachable = set()
        self.shown, self.judged, self.status_shown, self.said_harness = set(), set(), False, False

    def c(self, code: str, text: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.color else text

    def line(self, text: str):
        if self.status_shown:
            self.s.write("\r\x1b[K")
            self.status_shown = False
        self.s.write(text + "\n")
        self.s.flush()

    def banner(self, harness: str, net, turns: int, browser: bool = True):
        """browser: start the viewer if none serves this run, and open the run's page (first run of the process
        only; only on a terminal with a graphical session)."""
        global opened
        self.line(self.c("1", "swissroom") + f"  {harness} · {plural(turns, 'turn')} · network {net_label(net)}")
        self.line(self.c("2", f"  run   {short(self.out)}"))
        url, note = viewer_url(self.out), ""
        want = browser and self.tty and graphical()
        if not url and want:
            url, pid = start_viewer(self.out)
            note = f"  (viewer started, pid {pid}; it keeps running: kill {pid} to stop it)" if url else ""
        if url:
            self.line(self.c("2", "  live  ") + self.c("4;36", url) + self.c("2", note))
            if want and not opened:
                opened = True
                webbrowser.open(url)
        else:
            self.line(self.c("2", "  live  ") + self.c("36", f"swissroom-watch {short(self.out.parent)}")
                      + self.c("2", f"  then open http://127.0.0.1:{WATCH_PORT}/run/{self.out.name}"))

    # ---- units ----

    def poll(self):
        units = self.k.poll()
        if self.k.harness and not self.said_harness:
            self.said_harness = True
            h = self.k.harness
            self.line(self.c("2", "  ● " + " · ".join(str(x) for x in (h.get("model"), h.get("name"), h.get("version")) if x)))
        for u in units:
            self.unit(u)
        for raw in self.net.lines():
            try:
                x = json.loads(raw)
            except ValueError:
                continue
            if not x.get("allowed"):
                self.denied += 1
                self.line(self.c("31", f"  ⊘ denied {x['host']}:{x['port']}"))
            elif x.get("error"):  # allowed, but the connection failed (no DNS, host down): say it once per host
                if x["host"] not in self.unreachable:
                    self.line(self.c("31", f"  ✗ cannot reach {x['host']}: {x['error']}"))
                self.unreachable.add(x["host"])
                continue
            elif x["host"] not in self.hosts:
                self.line(self.c("2", f"  ↗ {x['host']}"))
            self.hosts.add(x["host"])

    def unit(self, u: dict):
        t = u["type"]
        if t == "prompt" and u["turn"] > 1:
            self.line(self.c("1", f"  turn {u['turn']}: ") + self.c("2", clip(u.get("text") or "")))
        elif t == "message":
            self.line(self.c("2", "  " + clip(u["text"])))
        elif t == "note":
            self.line(self.c("33", "  ! " + clip(u["text"])))  # harness output that is not an event: often the error
        elif t == "result":
            bad = u.get("is_error")
            self.line(self.c("31" if bad else "32", f"  {'✗' if bad else '✓'} turn done · {u.get('steps', '?')} steps"
                                                    f" · ${u.get('cost') or 0:.2f} · {u.get('seconds', 0)}s"))
        elif t == "action":
            if u["id"] not in self.shown:
                self.shown.add(u["id"])
                head = "$ " + clip(u["command"]) if u.get("command") else f"{u['tool']} {clip(u.get('path') or u.get('input') or '')}"
                self.line("  " + self.c("36", head))
                for s in u["snippets"]:
                    if s["how"] == "written" and s.get("language"):
                        self.line(self.c("35", f"    ✎ wrote {s['path']} ({s['language']}, {plural(s['lines'], 'line')})"))
            if u["status"] in ("failed", "suspect") and u["id"] not in self.judged:
                self.judged.add(u["id"])
                mark, col = ("✗", "31") if u["status"] == "failed" else ("?", "33")
                self.line(self.c(col, f"    {mark} {u['error']}: {clip(u.get('signal') or '', 120)}"))

    # ---- status and summary ----

    def actions(self) -> list:
        return [u for u in self.k.units.values() if u["type"] == "action"]

    def status(self):
        if not self.tty:
            return
        self.frame += 1
        s = (f"{SPIN[self.frame % len(SPIN)]} {elapsed(time.monotonic() - self.start)} · {plural(len(self.actions()), 'action')}"
             f" · ${self.k.cost:.2f} · {plural(len(self.hosts), 'host')}")
        self.s.write("\r\x1b[K" + self.c("2", s))
        self.s.flush()
        self.status_shown = True

    def summary(self, code: int, summary: dict):
        self.poll()
        took = elapsed(time.monotonic() - self.start)
        if code != 0:
            self.line(self.c("1;31", f"✗ room failed (exit {code}) after {took}") + self.c("2", f"  {short(self.out / 'session.log')}"))
            return
        a = summary["actions"]
        bad = a["failed"] + a["suspect"]
        errors = ", ".join(f"{k} {v}" for k, v in a["errors"].items())
        self.line(self.c("1;32", "✓ done") + f" in {took} · {plural(a['total'], 'action')}: {a['ok']} ok"
                  + (self.c("31", f", {a['failed']} failed") if a["failed"] else "")
                  + (self.c("33", f", {a['suspect']} suspect") if a["suspect"] else "")
                  + (f" ({errors})" if bad else "")
                  + f" · {plural(len(summary['scripts']), 'script')} · ${summary['cost_usd']:.2f} · {plural(len(self.hosts), 'host')}"
                  + (f" · {self.denied} denied" if self.denied else ""))
        libs = ", ".join(x["name"] + (f" {x['version']}" if x.get("version") else "") for x in summary["libraries"][:8])
        langs = ", ".join(k + (f" {v['version']}" if v.get("version") else "") for k, v in summary["languages"].items())
        if langs or libs:
            self.line(self.c("2", f"  used      {langs}" + (f"  ·  {libs}" if libs else "")))
        self.line(self.c("2", f"  evidence  {short(self.out / 'summary.json')}  ·  agent's files  {short(self.out / 'work')}"))


opened = False  # the browser is opened once per process, not once per run


def graphical() -> bool:
    """A desktop session to open a browser in (otherwise webbrowser may start a text browser in this terminal)."""
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


STATE = ".swissroom-watch.json"  # in the runs folder: the port and pid of the viewer started for it


def viewer_url(out: Path):
    """The run's page on a viewer that is up: the one remembered for this runs folder, or one on the default
    port. None if neither serves it."""
    ports = [WATCH_PORT]
    try:
        ports.insert(0, json.loads((out.parent / STATE).read_text())["port"])
    except (OSError, ValueError, KeyError):
        pass
    for port in ports:
        url = f"http://127.0.0.1:{port}/run/{out.name}"
        if serves(url):
            return url
    return None


def free_port() -> int:
    """The default viewer port, or any free one when something else already listens there."""
    with socket.socket() as s:
        if s.connect_ex(("127.0.0.1", WATCH_PORT)) != 0:
            return WATCH_PORT
    with socket.socket() as f:
        f.bind(("127.0.0.1", 0))
        return f.getsockname()[1]


def start_viewer(out: Path):
    """Start swissroom-watch on the run's parent folder, detached, so it outlives this process, and remember
    it in the runs folder. Returns (url of the run's page, pid), or (None, None) if it did not come up."""
    port = free_port()
    p = subprocess.Popen([sys.executable, "-m", "swissroom.watch", str(out.parent), "--port", str(port)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    url = f"http://127.0.0.1:{port}/run/{out.name}"
    for _ in range(30):
        if serves(url):
            (out.parent / STATE).write_text(json.dumps({"port": port, "pid": p.pid}))
            return url, p.pid
        time.sleep(0.1)
    p.kill()
    return None, None


def serves(url: str) -> bool:
    """Is a swissroom-watch running that serves this run's page (not just something on the port)?"""
    try:
        with urllib.request.urlopen(url, timeout=0.3) as r:
            return r.status == 200
    except (OSError, ValueError):
        return False


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def short(p: Path) -> str:
    """Relative to the current folder when the path is under it."""
    try:
        return str(Path(p).resolve().relative_to(Path.cwd()))
    except ValueError:
        return str(p)


def net_label(net) -> str:
    if net is None:
        return "none"
    if net == "host":
        return "host"
    if net.allow == "*":
        return "all, logged"
    return "allowlist: " + (", ".join(net.allow) or "nothing") + (f" + ports {net.forward}" if net.forward else "")


def clip(s: str, n: int = 150) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def elapsed(secs: float) -> str:
    m, s = divmod(int(secs), 60)
    return f"{m}m{s:02d}s" if m else f"{s}s"
