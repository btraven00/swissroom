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
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from swissroom import evidence
from swissroom.classify import Classifier
from swissroom.console import Console, net_label
from swissroom.harness import Harness
from swissroom.proxy import Proxy
from swissroom.scrub import scrub

HERE = Path(__file__).parent
PROXY_PORT = 3128
CACHES = (".cache", ".npm", ".bun")  # package caches in $HOME, deleted after a run (can be GBs)


@dataclass
class Net:
    allow: list | str = field(default_factory=list)  # "*" = the whole internet (logged), but not this machine or its local network; entries as in proxy.allowed
    forward: list = field(default_factory=list)  # host 127.0.0.1 ports reachable at the same port inside

    @classmethod
    def for_url(cls, url: str) -> "Net":
        """The way to one server and nothing else: a port forward when it is on this machine, else its host."""
        u = urlsplit(url)
        port = u.port or (443 if u.scheme == "https" else 80)
        if u.hostname in ("127.0.0.1", "localhost", "::1"):
            return cls(forward=[port])
        return cls(allow=[f"{u.hostname}:{port}"])


class LeakError(Exception):
    pass


class RoomError(Exception):
    """The sandbox itself failed (the runner always exits 0, so any other exit is bwrap, strace or script)."""


def tool(name: str) -> str:
    """Absolute path of a host program: rooms are started with the room's own environment, so not through PATH."""
    path = shutil.which(name)
    if not path:
        raise RoomError(f"{name} is not installed on the host")
    return path


def unlock_root() -> list:
    """A command prefix for bwrap where the root mount is "unbindable" (inside Apptainer), which makes every
    bind fail with EINVAL: a private copy of the mount table, same user, lifts it. Empty elsewhere."""
    with open("/proc/self/mountinfo") as f:
        if not any(l.split()[4] == "/" and "unbindable" in l.split(" - ")[0] for l in f):
            return []
    return [tool("unshare"), "--user", "--map-current-user", "--mount", "--propagation", "private"]


def base_args(net) -> list:
    """bwrap arguments shared by every room: the filesystem skeleton and the network mode.
    The environment is NOT here: bwrap inherits it from the process that starts it, which is given exactly the
    room's variables. On the command line (--setenv) a credential would show in `ps`, trace.log and session.log."""
    a = ["--unshare-all", "--die-with-parent",
         "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
         "--symlink", "usr/lib64", "/lib64",
         "--ro-bind-try", "/etc/ssl", "/etc/ssl", "--ro-bind-try", "/etc/ca-certificates", "/etc/ca-certificates",
         "--ro-bind-try", "/etc/hosts", "/etc/hosts",
         "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",  # Debian resolves awk & co through it
         "--ro-bind-try", "/etc/R", "/etc/R",
         "--proc", "/proc", "--dev", "/dev"]
    if net == "host":
        a += ["--share-net", "--ro-bind-try", "/etc/resolv.conf", "/etc/resolv.conf"]
    return a


def build(host_dir: Path, at: str, cmd: list, path: str = "/usr/bin", ro: dict | None = None, env: dict | None = None):
    """Run cmd with host_dir writable at `at` and the host network, e.g. install an environment at the path
    rooms will mount it at, so absolute prefixes match."""
    a = base_args("host")
    a += ["--tmpfs", "/tmp", "--tmpfs", "/home", "--dir", "/home/builder", "--bind", str(host_dir), at, "--chdir", at]
    for inside, host in (ro or {}).items():
        a += ["--ro-bind", str(host), inside]
    subprocess.run([*unlock_root(), tool("bwrap"), *a, "--", *cmd], check=True,
                   env={"HOME": "/home/builder", "PATH": path, "LANG": "C.UTF-8", **(env or {})})


ENV_AT = "/opt/env"  # where a pre-built environment sits inside the room


@dataclass
class Env:
    dir: Path  # on the host; mounted read-only at ENV_AT
    lock: dict  # what was asked for and the exact versions installed

    @property
    def path(self) -> list:
        if "prefix" in self.lock:  # built by pixi
            return [self.lock["prefix"] + "/bin"]
        return [f"{ENV_AT}/py/bin"] if "python" in self.lock else []

    @property
    def env(self) -> dict:
        return {"R_LIBS": f"{ENV_AT}/R"} if "r" in self.lock and "prefix" not in self.lock else {}

    def describe(self) -> str:
        """One paragraph for the prompt: what is installed."""
        ask = self.lock["spec"]
        parts = []
        for lang, key in (("Python", "python"), ("R", "r")):
            if key in self.lock:
                got = {re.sub(r"[-_.]+", "-", n).lower(): v for n, v in self.lock[key].items()}  # pip writes scikit_learn or scikit-learn
                have = ", ".join(f"{n} {got.get(re.sub(r'[-_.]+', '-', n).lower(), '')}".strip() for n in ask[key])
                parts.append(f"{lang} {self.lock[key + '_version']} with {have}")
        return "Installed and ready to use: " + "; ".join(parts) + ". Nothing else can be installed."


def r_repository() -> str:
    """Posit Package Manager serves pre-compiled packages for these Linux releases (minutes become seconds);
    elsewhere CRAN, compiled from source."""
    try:
        rel = dict(l.strip().split("=", 1) for l in Path("/etc/os-release").read_text().splitlines() if "=" in l)
    except OSError:
        rel = {}
    code = rel.get("UBUNTU_CODENAME") or rel.get("VERSION_CODENAME", "")
    if code.strip('"') in ("jammy", "noble", "bookworm"):
        return f"https://packagemanager.posit.co/cran/__linux__/{code.strip(chr(34))}/latest"
    return "https://cloud.r-project.org"


PIXI_PREFIX = f"{ENV_AT}/.pixi/envs/default"


def pixi_environment(cache: Path, manifest: Path) -> Env:
    """The environment declared in a pixi.toml (conda packages: its own Python and R, nothing from the host),
    built once under cache/ and reused. With a pixi.lock next to the manifest, exactly those versions are
    installed; without one, pixi resolves and the new pixi.lock is written next to the manifest: commit it.
    Needs pixi on the host."""
    manifest = Path(manifest).resolve()
    lockfile = manifest.with_name("pixi.lock")
    text = manifest.read_text()

    def folder() -> Path:  # one per manifest + lock
        return Path(cache).resolve() / hashlib.sha256(text.encode() + (lockfile.read_bytes() if lockfile.exists() else b"")).hexdigest()[:12]

    d = folder()
    if (d / "lock.json").exists():
        return Env(d, json.loads((d / "lock.json").read_text()))
    shutil.rmtree(d, ignore_errors=True)  # a build that stopped half-way
    d.mkdir(parents=True)
    shutil.copy2(manifest, d / "pixi.toml")
    if lockfile.exists():
        shutil.copy2(lockfile, d / "pixi.lock")
    flag = "--locked" if lockfile.exists() else ""
    # the download cache goes on disk (the builder's home is in memory) and is deleted afterwards
    build(d, ENV_AT, ["sh", "-c", f"/opt/pixi install {flag} --manifest-path {ENV_AT}/pixi.toml && "
                      f"/opt/pixi list --manifest-path {ENV_AT}/pixi.toml --json > {ENV_AT}/packages.json"],
          ro={"/opt/pixi": Path(tool("pixi")).resolve()}, env={"PIXI_CACHE_DIR": f"{ENV_AT}/.cache", "PIXI_NO_UPDATE_CHECK": "1"})
    shutil.rmtree(d / ".cache", ignore_errors=True)
    if not lockfile.exists():
        shutil.copy2(d / "pixi.lock", lockfile)
        d = d.rename(folder())  # the name now includes the lock, so the next call finds it
    versions = {p["name"]: p["version"] for p in json.loads((d / "packages.json").read_text())}
    asked = [n for n in tomllib.loads(text).get("dependencies", {}) if n not in ("python", "r-base")]
    r = [n[2:] for n in asked if n.startswith("r-")]  # conda names R packages r-dplyr
    py = [n for n in asked if not n.startswith("r-")]
    lock = {"spec": {"pixi": manifest.name, "python": py, "r": r}, "prefix": PIXI_PREFIX,
            "built": datetime.now().astimezone().isoformat(timespec="seconds"), "packages": versions}
    if "python" in versions:
        lock |= {"python": {n: versions.get(n, "") for n in py}, "python_version": versions["python"]}
    if "r-base" in versions:
        lock |= {"r": {n: versions.get("r-" + n, "") for n in r}, "r_version": versions["r-base"]}
    (d / "lock.json").write_text(json.dumps(lock, indent=1))
    return Env(d, lock)


def environment(cache: Path, python: list = (), r: list = (), r_repos: str | None = None) -> Env:
    """A Python venv and/or an R library with these packages, built once per distinct request under cache/ and
    reused. Built inside bubblewrap at the path rooms mount it at, so its absolute paths hold. Uses the host's
    /usr/bin/python3 and Rscript, and needs uv for Python. Building needs the network; rooms using it do not.
    r_repos: the R package repository; default r_repository()."""
    r_repos = (r_repos or r_repository()) if r else None
    spec = {"python": list(python), "r": list(r), "r_repos": r_repos}
    d = Path(cache).resolve() / hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:12]
    if (d / "lock.json").exists():
        return Env(d, json.loads((d / "lock.json").read_text()))
    shutil.rmtree(d, ignore_errors=True)  # a build that stopped half-way
    d.mkdir(parents=True)
    lock = {"spec": spec, "built": datetime.now().astimezone().isoformat(timespec="seconds")}
    if python:
        uv = shutil.which("uv")
        if not uv:
            raise RoomError("building a Python environment needs uv on the host")
        py = f"{ENV_AT}/py/bin/python"
        build(d, ENV_AT, ["sh", "-c", f"/opt/uv venv -q --python /usr/bin/python3 {ENV_AT}/py && "
                          f"/opt/uv pip install -q --python {py} {shlex.join(python)} && "
                          f"/opt/uv pip freeze --python {py} > {ENV_AT}/python.lock && "
                          f"{py} -c 'import platform; print(platform.python_version())' > {ENV_AT}/python.version"],
              ro={"/opt/uv": Path(uv).resolve()})
        lock["python"] = dict(l.split("==", 1) for l in (d / "python.lock").read_text().split() if "==" in l)
        lock["python_version"] = (d / "python.version").read_text().strip()
    if r:
        names = ", ".join(json.dumps(p) for p in r)
        # install.packages only warns when a package fails: check, and stop if any is missing
        code = (f'lib <- "{ENV_AT}/R"; dir.create(lib); want <- c({names}); '
                'options(HTTPUserAgent = sprintf("R/%s R (%s)", getRversion(), paste(getRversion(), '
                'R.version$platform, R.version$arch, R.version$os))); '  # lets binary repositories serve binaries
                f'install.packages(want, lib = lib, repos = {json.dumps(r_repos)}, Ncpus = parallel::detectCores()); '
                'ip <- installed.packages(lib.loc = lib)[, "Version", drop = TRUE]; names(ip) <- rownames(installed.packages(lib.loc = lib)); '
                'if (!all(want %in% names(ip))) stop("not installed: ", paste(setdiff(want, names(ip)), collapse = ", ")); '
                f'writeLines(paste(names(ip), ip), "{ENV_AT}/R.lock"); '
                f'writeLines(as.character(getRversion()), "{ENV_AT}/R.version")')
        build(d, ENV_AT, ["Rscript", "-e", code])
        lock["r"] = dict(l.split(" ", 1) for l in (d / "R.lock").read_text().splitlines())
        lock["r_version"] = (d / "R.version").read_text().strip()
    (d / "lock.json").write_text(json.dumps(lock, indent=1))
    return Env(d, lock)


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
    env: dict = field(default_factory=dict)  # variables set inside (not secrets: they are recorded)
    environment: Env | None = None  # pre-built packages, from environment(): mounted read-only, recorded in meta
    pass_env: list = field(default_factory=list)  # host variables copied in (API keys)
    net: object = None  # None | "host" | Net
    trace: bool = True  # strace execve/openat from outside -> trace.log
    banned: list = field(default_factory=list)  # leak-check words
    show: str = "pretty"  # terminal output: "pretty" (events, status, viewer link), "raw" (the harness's own), "none"
    browser: bool = True  # with "pretty" on a desktop terminal: start the viewer if needed and open the run's page

    def run(self, harness: Harness, turns: list, out: Path, meta: dict | None = None) -> Path:
        """Run the harness's turns in a fresh room; everything lands in out/. Returns out."""
        if self.pass_env and not any(os.environ.get(v) for v in self.pass_env):  # before anything is created
            raise RoomError(f"no credential to pass in: set one of {', '.join(self.pass_env)} in this shell")
        out = Path(out)
        work = out / "work"
        for d in (work, out / "home", out / "tmp"):  # home and tmp persist, so scripts written there are kept
            d.mkdir(parents=True)
        for name, src in self.files.items():
            (shutil.copytree if Path(src).is_dir() else shutil.copy2)(src, work / name)
        if self.banned:
            leak_check(work, turns, self.banned)
        (out / "runner.sh").write_text(harness.script(len(turns)))

        e = self.environment
        ro = {**self.ro, **({ENV_AT: e.dir} if e else {})}
        env = {"HOME": "/home/user", "LANG": "C.UTF-8", **self.env, **(e.env if e else {}),
               "PATH": ":".join([*self.path, *(e.path if e else []), "/opt/harness", "/usr/bin"])}
        env |= {f"TURN_{i}": t for i, t in enumerate(turns, 1)}
        env |= {v: os.environ[v] for v in self.pass_env if os.environ.get(v)}
        binds = {"/opt/harness": harness.bin, "/opt/swissroom/runner.sh": out / "runner.sh", **ro}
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

        a = base_args(self.net)
        a += ["--bind", str(out / "tmp"), "/tmp", "--tmpfs", "/home", "--bind", str(out / "home"), "/home/user",
              "--bind", str(work), "/home/user/work", "--chdir", "/home/user/work"]
        for inside, host in binds.items():
            a += ["--ro-bind", str(host), inside]
        if sockdir:
            a += ["--ro-bind", str(sockdir), "/run/swissroom"]  # read-only: connecting to the socket still works
        cmd = [tool("bwrap"), *a, "--", "sh", "-c", start]
        if self.trace:
            cmd = [tool("strace"), "-f", "-qq", "-s", "4096", "-e", "trace=execve,openat", "-e", "signal=none",
                   "-o", str(out / "trace.log"), *cmd]
        cmd = [*unlock_root(), *cmd]  # outside strace: the trace still starts at bwrap

        m = {**(meta or {}), "harness": harness.name, "turns": turns, "net": net_label(self.net),
             "ro": {inside: str(host) for inside, host in ro.items()}, "env": self.env,
             **({"environment": e.lock} if e else {}),
             "files": {n: sha256(Path(s)) for n, s in self.files.items() if Path(s).is_file()},
             "started": datetime.now().astimezone().isoformat(timespec="seconds")}
        (out / "meta.json").write_text(json.dumps(m, indent=1, ensure_ascii=False))
        # script gives the harness a real pty (TUIs work) and records everything to session.log on the host.
        # No --new-session in bwrap: TUIs need the controlling tty; it is script's private pty, so TIOCSTI
        # cannot reach the host.
        run = [tool("script"), "-qfec", shlex.join(cmd), str(out / "session.log")]
        env["SHELL"] = "/bin/sh"  # script runs the command with $SHELL; env is the whole environment from here on
        classifier = Classifier(out)  # tags every action as it happens -> units.jsonl
        console = Console(out, classifier) if self.show == "pretty" else None
        if console:
            console.banner(harness.name, self.net, len(turns), self.browser)

        def go() -> int:
            if self.show == "raw":  # the harness's own output, on this terminal
                return subprocess.run(run, env=env).returncode
            # stdin detached: script would otherwise put this terminal in raw mode and garble our lines
            p = subprocess.Popen(run, env=env, stdin=subprocess.DEVNULL,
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
                allow = [*(["*"] if self.net.allow == "*" else self.net.allow), *(f"127.0.0.1:{p}" for p in self.net.forward)]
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
        # last, over everything written: the agent can print a credential, which then sits in the logs and units
        scrub(out, {v: os.environ[v] for v in self.pass_env if os.environ.get(v)})
        if m.get("interrupted"):
            raise KeyboardInterrupt
        if code != 0:
            log = (out / "session.log").read_text(errors="replace").strip().splitlines()
            raise RoomError(f"room exited {code} in {out}: " + " | ".join(log[-3:]))
        return out
