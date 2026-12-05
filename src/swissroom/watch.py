"""Watch runs live in a browser: swissroom-watch RUNS_DIR [--port 8765]

Reads the run directories on the host (session.log, net.log, meta.json, work/); the room never sees it. Listens on
127.0.0.1 by default (--host to change). New lines arrive by server-sent events, so a running agent shows up as it works.
"""

import argparse
import html
import json
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")

PAGE = """<!doctype html><meta charset=utf-8><title>%s</title>
<style>body{font:13px/1.4 ui-monospace,monospace;margin:0;display:grid;grid-template-columns:2fr 1fr;height:100vh}
section{overflow:auto;padding:8px;border-right:1px solid #ccc}h3{margin:4px 0}pre{white-space:pre-wrap;margin:2px 0}
.cmd{color:#05a}.out{color:#555}.txt{color:#000}.res{color:#070;font-weight:bold}.deny{color:#b00}.err{color:#b00}
a{color:#05a}</style>
<section id=s><h3><a href=/>runs</a> / %s</h3><div id=meta></div></section>
<section><h3>network</h3><div id=n></div><h3>work/</h3><div id=w></div></section>
<script>
const run=%s, add=(id,cls,t)=>{const p=document.createElement('pre');p.className=cls;p.textContent=t;
 const el=document.getElementById(id);const end=el.scrollHeight-el.scrollTop-el.clientHeight<50;el.append(p);
 if(end)el.scrollTop=el.scrollHeight};
function ev(e){ // Claude Code stream-json and opencode json; anything else as text
 if(e.type==='assistant')for(const b of e.message.content||[]){
  if(b.type==='text')add('s','txt',b.text);
  else if(b.type==='tool_use')add('s','cmd',(b.input.command?'$ '+b.input.command:b.name+' '+JSON.stringify(b.input)));}
 else if(e.type==='user')for(const b of (e.message.content||[]))if(b.type==='tool_result'){
  const c=typeof b.content==='string'?b.content:(b.content||[]).map(x=>x.text||'').join('');
  add('s',b.is_error?'err':'out',c.length>1500?c.slice(0,1500)+' …':c);}
 else if(e.type==='result')add('s','res','result: '+(e.result||'').slice(0,500)+'  ($'+(e.total_cost_usd||0).toFixed(2)+', '+e.num_turns+' turns)');
 else if(e.type==='text'&&e.part)add('s','txt',e.part.text);
 else if(e.type==='tool_use'&&e.part){const i=e.part.state?.input||{};add('s','cmd',i.command?'$ '+i.command:e.part.tool+' '+JSON.stringify(i));
  const o=e.part.state?.output;if(o)add('s','out',o.length>1500?o.slice(0,1500)+' …':o);}}
const es=new EventSource('/events?run='+encodeURIComponent(run));
es.addEventListener('session',m=>{let e;try{e=JSON.parse(m.data)}catch{return add('s','out',m.data)}ev(e)});
es.addEventListener('net',m=>{const x=JSON.parse(m.data);add('n',x.allowed?'out':'deny',
 (x.allowed?'':'DENIED ')+x.method+' '+x.host+':'+x.port+(x.down!=null?'  ↓'+x.down+'B':''))});
es.addEventListener('meta',m=>{document.getElementById('meta').textContent=m.data});
es.addEventListener('work',m=>{document.getElementById('w').innerHTML='';for(const f of JSON.parse(m.data))add('w','out',f)});
</script>"""


def runs_index(root: Path) -> str:
    rows = []
    for d in sorted((p for p in root.iterdir() if (p / "meta.json").exists()), key=lambda p: p.stat().st_mtime, reverse=True):
        m = json.loads((d / "meta.json").read_text())
        state = "running" if "exit" not in m else f"exit {m['exit']}"
        rows.append(f"<li><a href='/run/{html.escape(d.name)}'>{html.escape(d.name)}</a> {html.escape(m.get('harness', ''))} "
                    f"{html.escape(m.get('started', ''))} <b>{state}</b>")
    return "<!doctype html><meta charset=utf-8><title>runs</title><body style='font:14px monospace'><h3>runs</h3><ul>" \
           + "".join(rows) + "</ul><script>setTimeout(()=>location.reload(),5000)</script>"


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


def handler(root: Path):
    class H(BaseHTTPRequestHandler):
        def send(self, body: str, ctype="text/html; charset=utf-8", code=200):
            b = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def run_dir(self, name: str):
            d = (root / name).resolve()
            return d if d.parent == root.resolve() and d.is_dir() else None  # no path traversal

        def do_GET(self):
            u = urlsplit(self.path)
            if u.path == "/":
                return self.send(runs_index(root))
            if u.path.startswith("/run/") and (d := self.run_dir(u.path[5:])):
                return self.send(PAGE % (html.escape(d.name), html.escape(d.name), json.dumps(d.name)))
            if u.path == "/events" and (d := self.run_dir(parse_qs(u.query).get("run", [""])[0])):
                return self.events(d)
            self.send("not found", "text/plain", 404)

        def events(self, d: Path):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            session, net, last_meta, last_work = Tail(d / "session.log"), Tail(d / "net.log"), None, None
            try:
                while True:
                    out = []
                    for line in session.lines():
                        line = ANSI.sub("", line).strip()
                        if line:
                            out.append(("session", line))
                    out += [("net", l) for l in net.lines() if l.strip()]
                    meta = (d / "meta.json").read_text() if (d / "meta.json").exists() else ""
                    if meta != last_meta:
                        m = json.loads(meta or "{}")
                        out.append(("meta", f"{m.get('harness', '')} · started {m.get('started', '')} · "
                                            + (f"exit {m['exit']}" if "exit" in m else "running")))
                        last_meta = meta
                    work = sorted(str(p.relative_to(d / "work")) for p in (d / "work").rglob("*")
                                  if p.is_file() and ".pixi" not in p.parts)[:500] if (d / "work").exists() else []
                    if work != last_work:
                        out.append(("work", json.dumps(work)))
                        last_work = work
                    for kind, data in out:
                        self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode())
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
    ThreadingHTTPServer((a.host, a.port), handler(a.runs)).serve_forever()


if __name__ == "__main__":
    main()
