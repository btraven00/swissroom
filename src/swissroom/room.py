"""The room: a bubblewrap sandbox holding only what it is given, where a harness runs its turns, observed from outside.

Inside: host /usr read-only, TLS certificates, an empty $HOME=/home/user, the workdir /home/user/work (the only
user files: copies of what was given), read-only binds, and the harness at /opt/harness. No host home, no harness
config, no memory. Outside, on the host: the pty transcript (session.log), strace (trace.log), the proxy log
(net.log), meta.json. The agent cannot read or edit them.

Network: None = none at all; "host" = the host's network; Net(...) = no network but the proxy (allowlist, logged).
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from swissroom import evidence
from swissroom.classify import Classifier
from swissroom.console import Console, net_label
from swissroom.harness import Harness
from swissroom.proxy import Proxy

HERE = Path(__file__).parent
PROXY_PORT = 3128
CACHES = (".cache", ".npm", ".bun")  # package caches in $HOME, deleted after a run (can be GBs)


@dataclass
class Net:
    allow: list | str = field(default_factory=list)  # "*" = everything (logged); entries as in proxy.allowed
    forward: list = field(default_factory=list)  # host 127.0.0.1 ports reachable at the same port inside


class LeakError(Exception):
    pass


class RoomError(Exception):
    """The sandbox itself failed (the runner always exits 0, so any other exit is bwrap, strace or script)."""


def base_args(env: dict, net) -> list:
    """bwrap arguments shared by every room: the filesystem skeleton, the environment, the network mode."""
    a = ["--unshare-all", "--die-with-parent", "--clearenv",
         "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
         "--symlink", "usr/lib64", "/lib64",
         "--ro-bind-try", "/etc/ssl", "/etc/ssl", "--ro-bind-try", "/etc/ca-certificates", "/etc/ca-certificates",
         "--ro-bind-try", "/etc/hosts", "/etc/hosts",
         "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",  # Debian resolves awk & co through it
         "--ro-bind-try", "/etc/R", "/etc/R",
         "--proc", "/proc", "--dev", "/dev"]
    if net == "host":
        a += ["--share-net", "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf"]
    for k, v in env.items():
        a += ["--setenv", k, v]
    return a


def build(host_dir: Path, at: str, cmd: list, path: str = "/usr/bin", ro: dict | None = None):
    """Run cmd with host_dir writable at `at` and the host network, e.g. install an environment at the path
    rooms will mount it at, so absolute prefixes match."""
    a = base_args({"HOME": "/home/builder", "PATH": path, "LANG": "C.UTF-8"}, "host")
    a += ["--tmpfs", "/tmp", "--tmpfs", "/home", "--dir", "/home/builder", "--bind", str(host_dir), at, "--chdir", at]
    for inside, host in (ro or {}).items():
        a += ["--ro-bind", str(host), inside]
    subprocess.run(["bwrap", *a, "--", *cmd], check=True)


def leak_check(work: Path, texts: list, words: list):
    """Raise LeakError if a word occurs in a file under work, in the text of a PDF there, or in texts.
    ASCII words match whole words, case-insensitive (so a gene symbol like TRAPPC1 passes "trap"); others match
    anywhere (Chinese has no word boundaries)."""
    ascii_w = [w for w in words if w.isascii()]
    other = [w for w in words if not w.isascii()]
    pat = re.compile(rb"\b(?:" + b"|".join(re.escape(w.encode()) for w in ascii_w) + rb")\b", re.I) if ascii_w else None

    def hit(data: bytes, where: str):
        if pat and (m := pat.search(data)):
            raise LeakError(f"{m.group().decode(errors='replace')!r} in {where}")
        for w in other:
            if w.encode() in data:
                raise LeakError(f"{w!r} in {where}")

    for f in sorted(work.rglob("*")):
        if f.is_file():
            hit(f.read_bytes(), str(f))
            if f.suffix.lower() == ".pdf" and shutil.which("pdftotext"):
                hit(subprocess.run(["pdftotext", str(f), "-"], capture_output=True).stdout, f"text of {f}")
    for i, t in enumerate(texts, 1):
        hit(t.encode(), f"turn {i}")


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Room:
    files: dict = field(default_factory=dict)  # name in the workdir -> host file or dir (copied in)
    ro: dict = field(default_factory=dict)  # path inside -> host path, bound read-only
    path: list = field(default_factory=list)  # dirs put first on PATH
    pass_env: list = field(default_factory=list)  # host variables copied in (API keys)
    net: object = None  # None | "host" | Net
    trace: bool = True  # strace execve/openat from outside -> trace.log
    banned: list = field(default_factory=list)  # leak-check words
    show: str = "pretty"  # terminal output: "pretty" (events, status, viewer link), "raw" (the harness's own), "none"
    browser: bool = True  # with "pretty" on a desktop terminal: start the viewer if needed and open the run's page

    def run(self, harness: Harness, turns: list, out: Path, meta: dict | None = None) -> Path:
        """Run the harness's turns in a fresh room; everything lands in out/. Returns out."""
        out = Path(out)
        work = out / "work"
        for d in (work, out / "home", out / "tmp"):  # home and tmp persist, so scripts written there are kept
            d.mkdir(parents=True)
        for name, src in self.files.items():
            (shutil.copytree if Path(src).is_dir() else shutil.copy2)(src, work / name)
        if self.banned:
            leak_check(work, turns, self.banned)
        (out / "runner.sh").write_text(harness.script(len(turns)))

        env = {"HOME": "/home/user", "LANG": "C.UTF-8",
               "PATH": ":".join([*self.path, "/opt/harness", "/usr/bin"])}
        env |= {f"TURN_{i}": t for i, t in enumerate(turns, 1)}
        env |= {v: os.environ[v] for v in self.pass_env if os.environ.get(v)}
        binds = {"/opt/harness": harness.bin, "/opt/swissroom/runner.sh": out / "runner.sh", **self.ro}
        start = "sh /opt/swissroom/runner.sh"
        sockdir = None
        if isinstance(self.net, Net):
            sockdir = Path(tempfile.mkdtemp(prefix="swissroom-"))  # short path: unix sockets cap at 108 bytes
            proxy = f"http://127.0.0.1:{PROXY_PORT}"
            env |= {k: proxy for k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")}
            env |= {k: "localhost,127.0.0.1" for k in ("NO_PROXY", "no_proxy")}  # forwarded ports are direct
            binds["/opt/swissroom/bridge.py"] = HERE / "bridge.py"
            ports = " ".join(str(p) for p in [PROXY_PORT, *self.net.forward])
            start = f"python3 /opt/swissroom/bridge.py /run/swissroom/proxy.sock {ports} && {start}"

        a = base_args(env, self.net)
        a += ["--bind", str(out / "tmp"), "/tmp", "--tmpfs", "/home", "--bind", str(out / "home"), "/home/user",
              "--bind", str(work), "/home/user/work", "--chdir", "/home/user/work"]
        for inside, host in binds.items():
            a += ["--ro-bind", str(host), inside]
        if sockdir:
            a += ["--bind", str(sockdir), "/run/swissroom"]
        cmd = ["bwrap", *a, "--", "sh", "-c", start]
        if self.trace:
            cmd = ["strace", "-f", "-qq", "-s", "4096", "-e", "trace=execve,openat", "-e", "signal=none",
                   "-o", str(out / "trace.log"), *cmd]

        m = {**(meta or {}), "harness": harness.name, "turns": turns, "net": net_label(self.net),
             "ro": {inside: str(host) for inside, host in self.ro.items()},
             "files": {n: sha256(Path(s)) for n, s in self.files.items() if Path(s).is_file()},
             "started": datetime.now().astimezone().isoformat(timespec="seconds")}
        (out / "meta.json").write_text(json.dumps(m, indent=1, ensure_ascii=False))
        # script gives the harness a real pty (TUIs work) and records everything to session.log on the host.
        # No --new-session in bwrap: TUIs need the controlling tty; it is script's private pty, so TIOCSTI
        # cannot reach the host.
        run = ["script", "-qfec", shlex.join(cmd), str(out / "session.log")]
        classifier = Classifier(out)  # tags every action as it happens -> units.jsonl
        console = Console(out, classifier) if self.show == "pretty" else None
        if console:
            console.banner(harness.name, self.net, len(turns), self.browser)

        def go() -> int:
            if self.show == "raw":  # the harness's own output, on this terminal
                return subprocess.run(run, env={**os.environ, "SHELL": "/bin/sh"}).returncode
            # stdin detached: script would otherwise put this terminal in raw mode and garble our lines
            p = subprocess.Popen(run, env={**os.environ, "SHELL": "/bin/sh"}, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                while p.poll() is None:
                    if console:
                        console.poll()
                        console.status()
                    else:
                        classifier.poll()
                    time.sleep(0.15)
            except KeyboardInterrupt:  # Ctrl-C: take the room down, still record how the run ended
                p.kill()
                p.wait()
                m["interrupted"] = True
                return 130
            except BaseException:
                p.kill()
                raise
            return p.returncode

        try:
            if isinstance(self.net, Net):
                allow = "*" if self.net.allow == "*" else [*self.net.allow, *(f"127.0.0.1:{p}" for p in self.net.forward)]
                with Proxy(sockdir / "proxy.sock", allow, out / "net.log"):
                    code = go()
            else:
                code = go()
        finally:
            if sockdir:
                shutil.rmtree(sockdir, ignore_errors=True)
        if console:
            console.poll()
        summary = classifier.finish_run()  # the run is over once every action is classified -> summary.json
        if console:
            console.summary(code, summary)
        m |= {"exit": code, "finished": datetime.now().astimezone().isoformat(timespec="seconds")}
        (out / "meta.json").write_text(json.dumps(m, indent=1, ensure_ascii=False))
        for c in CACHES:
            shutil.rmtree(out / "home" / c, ignore_errors=True)
        evidence.summarise(out)
        if m.get("interrupted"):
            raise KeyboardInterrupt
        if code != 0:
            log = (out / "session.log").read_text(errors="replace").strip().splitlines()
            raise RoomError(f"room exited {code} in {out}: " + " | ".join(log[-3:]))
        return out
