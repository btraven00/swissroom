"""Watch runs live in a browser: swissroom-watch RUNS_DIR [--port 8765]

A run's page is a notebook: what the agent was given, then one cell per unit (prompt, message, action, result) as
the classifier tags them, with a strip of the run's actions on top and a summary, the scripts, the network and the
files beside it. Reads the run directories on the host (session.log, net.log, meta.json, work/); the room never
sees it. Listens on 127.0.0.1 by default (--host to change). Updates arrive by server-sent events.
"""

import argparse
import html
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).parent
MAX_FILE = 300_000


class Tail:
    """New complete lines of a file since the last call."""

    def __init__(self, path: Path):
        self.path, self.pos, self.rest = path, 0, ""

    def lines(self) -> list:
        if not self.path.exists():
            return []
        with self.path.open(errors="replace") as f:
            f.seek(self.pos)
            data = f.read()
            self.pos = f.tell()
        *full, self.rest = (self.rest + data).split("\n")
        return full


def meta_of(d: Path) -> dict:
    try:
        return json.loads((d / "meta.json").read_text())
    except (OSError, ValueError):
        return {}


STALLED = 600  # seconds without a write in the run folder before a run with no exit is shown as stalled


def state_of(m: dict, d: Path | None = None) -> str:
    if m.get("interrupted"):
        return "interrupted"
    if "exit" in m:
        return "finished" if m["exit"] == 0 else f"room failed (exit {m['exit']})"
    # no exit recorded: still going, or the host process was killed before it could write one
    # ponytail: judged by file times; record the host pid if viewers and runs always share a machine
    if d:
        idle = time.time() - max((p.stat().st_mtime for p in d.iterdir() if p.is_file()), default=time.time())
        if idle > STALLED:
            return f"stalled (nothing written for {int(idle // 60)} min)"
    return "running"


def runs_index(root: Path) -> str:
    rows = []
    for d in sorted((p for p in root.iterdir() if (p / "meta.json").exists()), key=lambda p: p.stat().st_mtime, reverse=True):
        m = meta_of(d)
        st = state_of(m, d)
        cls = "run" if st == "running" else ("ok" if st == "finished" else "bad")
        rows.append(f"<tr><td><a href='/run/{html.escape(d.name)}'>{html.escape(d.name)}</a></td>"
                    f"<td>{html.escape(str(m.get('harness', '')))}</td><td>{html.escape(str(m.get('started', '')))}</td>"
                    f"<td class='{cls}'>{st}</td></tr>")
    body = "".join(rows) or "<tr><td>No runs here yet. Start one and it shows up.</td></tr>"
    return (f"<!doctype html><meta charset=utf-8><title>swissroom runs</title><link rel=stylesheet href=/watch.css>"
            f"<header><a class=brand href=/>swissroom</a>{REPO}</header><main class=index><h1>Runs</h1><table>{body}</table></main>"
            f"<script>setTimeout(()=>location.reload(),5000)</script>")


# GitHub's mark, in the page's ink colour; the label is what a screen reader says and what shows on hover
REPO = ('<a class=repo href=https://github.com/btraven00/swissroom target=_blank rel=noopener '
        'aria-label="GitHub repo for swissroom" title="GitHub repo for swissroom">'
        '<svg viewBox="0 0 16 16" width=20 height=20 fill=currentColor role=img aria-hidden=true>'
        '<path fill-rule=evenodd d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z"/></svg></a>')

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>%s</title><link rel=stylesheet href=/watch.css>
<header><a class=brand href=/>swissroom</a><a href=/>Runs</a><h1>%s</h1><span id=state></span>{REPO}</header>
<nav id=strip aria-label="Actions in this run"></nav>
<div class=layout>
<main>
 <section class=given><h2>Given</h2><div id=files></div><div id=prompts></div></section>
 <div id=cells></div>
 <div id=working role=status>working<span class=dots>...</span></div>
</main>
<aside>
 <section><h2>Summary</h2><div id=summary><p class=quiet>Appears as the agent works.</p></div></section>
 <section><h2>Scripts</h2><div id=scripts><p class=quiet>None written yet.</p></div></section>
 <section><h2>Network</h2><div id=net><p class=quiet>No connections.</p></div></section>
 <section><h2>Files in work/</h2><div id=work></div></section>
</aside>
</div>
<dialog id=viewer><form method=dialog><strong id=vname></strong><button>Close</button></form><pre id=vcode></pre></dialog>
<script>const RUN=%s;</script><script src=/watch.js></script>""".replace("{REPO}", REPO)


def handler(root: Path, local_only: bool = True):
    from swissroom.classify import Classifier, host_path  # here: classify imports nothing from watch

    class H(BaseHTTPRequestHandler):
        def send(self, body, ctype="text/html; charset=utf-8", code=200):
            b = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def run_dir(self, name: str):
            d = (root / name).resolve()
            return d if d.parent == root.resolve() and d.is_dir() else None  # no path traversal

        def do_GET(self):
            # a web page elsewhere can point its own domain name at 127.0.0.1 and read this server through the
            # browser; such requests carry that other name in Host
            name = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if local_only and name not in ("127.0.0.1", "localhost", "::1"):
                return self.send("not found", "text/plain", 404)
            u = urlsplit(self.path)
            q = parse_qs(u.query)
            if u.path == "/":
                return self.send(runs_index(root))
            if u.path in ("/watch.css", "/watch.js"):
                ctype = "text/css" if u.path.endswith("css") else "text/javascript"
                return self.send((HERE / u.path[1:]).read_bytes(), ctype + "; charset=utf-8")
            if u.path.startswith("/run/") and (d := self.run_dir(u.path[5:])):
                return self.send(PAGE % (html.escape(d.name), html.escape(d.name), json.dumps(d.name)))
            if u.path == "/events" and (d := self.run_dir(q.get("run", [""])[0])):
                return self.events(d)
            if u.path == "/file" and (d := self.run_dir(q.get("run", [""])[0])):
                return self.file(d, q.get("path", [""])[0])
            self.send("not found", "text/plain", 404)

        def file(self, d: Path, path: str):
            """A text file of the run: a path inside the room (/home/user/work/x.py, /tmp/x.py) or relative to work/."""
            f = (host_path(d, path, {}) if path.startswith("/") else d / "work" / path).resolve()
            if not f.is_relative_to(d) or not f.is_file():  # only files inside this run's folder
                return self.send("not found", "text/plain", 404)
            data = f.read_bytes()[:MAX_FILE]
            if b"\0" in data[:4096]:
                return self.send("(binary file)", "text/plain; charset=utf-8")
            self.send(data, "text/plain; charset=utf-8")

        def events(self, d: Path):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            k, net = Classifier(d, write=False), Tail(d / "net.log")
            last = {"given": None, "work": None, "summary": None}
            versions_done = False

            def emit(kind: str, obj):
                self.wfile.write(f"event: {kind}\ndata: {json.dumps(obj, ensure_ascii=False)}\n\n".encode())

            def once(kind: str, obj):
                if obj != last[kind]:
                    last[kind] = obj
                    emit(kind, obj)

            try:
                while True:
                    m = meta_of(d)
                    state = state_of(m, d)
                    finished = state != "running"
                    once("given", {"state": state, "harness": m.get("harness"), "started": m.get("started"),
                                   "net": m.get("net"), "files": m.get("files", {}), "environment": m.get("environment"),
                                   "turns": m.get("turns") or [t for t in (m.get("prompt"), m.get("followup")) if t]})
                    units = k.poll()
                    for u in units:
                        emit("unit", u)
                    for line in net.lines():
                        if line.strip():
                            self.wfile.write(f"event: net\ndata: {line}\n\n".encode())
                    if units or (finished and not versions_done) or last["summary"] is None:
                        # versions need the whole trace (tens of MB): once, when the run is over
                        once("summary", k.summary(versions=finished))
                        versions_done = finished
                    work = sorted(str(p.relative_to(d / "work")) for p in (d / "work").rglob("*")
                                  if p.is_file() and not {".pixi", ".venv", "node_modules", ".git"} & set(p.parts))[:500] \
                        if (d / "work").exists() else []
                    once("work", work)
                    self.wfile.flush()
                    time.sleep(1)  # ponytail: polls each open run once a second; inotify if many viewers
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *a):
            pass
    return H


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs", type=Path)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1", help="0.0.0.0 only inside a container, published to 127.0.0.1")
    a = ap.parse_args()
    print(f"http://{a.host}:{a.port}/")
    ThreadingHTTPServer((a.host, a.port), handler(a.runs, a.host in ("127.0.0.1", "localhost", "::1"))).serve_forever()


if __name__ == "__main__":
    main()
