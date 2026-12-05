# The room

```python
Room(files={}, ro={}, path=[], pass_env=[], net=None, trace=True, banned=[], show="pretty", browser=True)
    .run(harness, turns, out, meta=None) -> Path
```

| argument | meaning |
|---|---|
| `files` | name in the workdir → host file or folder, **copied** in |
| `ro` | path inside → host path, bound **read-only** (a toolchain, reference data) |
| `path` | folders put first on `PATH` inside |
| `pass_env` | host environment variables copied in, e.g. `["CLAUDE_CODE_OAUTH_TOKEN"]`; nothing else is |
| `net` | `None` (no network), `"host"`, or `Net(...)`, see [Network](network.md) |
| `trace` | strace `execve`/`openat` from outside, into `trace.log` |
| `banned` | words that must not appear in the room, see [leak check](#leak-check) |
| `show` | what the terminal shows: `"pretty"` (below), `"raw"` (the harness's own output), `"none"` |
| `browser` | with `"pretty"`: start the viewer if none serves the run, and open the run's page |

`turns` is a list of messages. The first starts the conversation; each later one continues it, the way a person
would reply. `out` must not exist yet. `meta` is merged into `meta.json`.

## In the terminal

```
swissroom  claude-code · 1 turn · network allowlist: api.anthropic.com
  run   runs/first
  live  http://127.0.0.1:8765/run/first
  ● claude-sonnet-5-5 · Claude Code · 2.1.334
  ↗ api.anthropic.com
  $ python3 -c "import pandas as pd; print(pd.read_csv('data.csv').describe())"
    ✗ missing-package: ModuleNotFoundError: No module named 'pandas'
  ⊘ denied pypi.org:443
  $ cat > analyse.py <<'EOF' …
    ✎ wrote analyse.py (python, 24 lines)
  ✓ turn done · 16 steps · $0.17 · 108s
✓ done in 1m48s · 15 actions: 13 ok, 2 failed (missing-package 2) · 1 script · $0.17 · 1 host · 1 denied
  used      python 3.12  ·  csv, statistics
```

One line per unit: the agent's commands, its messages (dimmed), failed actions with their category (red; amber
for suspect ones), scripts as they are written, denied connections, each new host, and each finished turn with its
cost. The last lines sum up the actions, the languages and the libraries with their versions. A status line with the elapsed time, tool calls and cost
updates while the agent works. Colours are used only on a terminal and are off with `NO_COLOR`.

**The browser.** On a terminal in a desktop session, the run's page opens in your browser. If no viewer serves the
run yet, one is started in the background on the runs folder. It keeps running after the run, so the page stays
readable; the banner prints its pid, and `kill PID` stops it. Its port is remembered in `.swissroom-watch.json` in
the runs folder, so later runs reuse it. Only the first run of a process opens a page, so a loop over many runs does
not open many tabs. Nothing is started or opened with `browser=False`, without a terminal (tests, CI, pipes), or
without a graphical session (plain SSH): then `live` is the link to a viewer that already serves the run, or the
command to start one.

## Inside

| path | what |
|---|---|
| `/usr` | the host's, read-only (so the room has the host's programs: record `dpkg -l` once if that matters) |
| `/etc` | only TLS certificates, `hosts`, `alternatives`, and `resolv.conf` with `net="host"` |
| `/home/user` | `$HOME`: empty at the start, kept as `out/home/` (package caches deleted) |
| `/home/user/work` | the working folder: only the copied `files`; kept as `out/work/` |
| `/tmp` | kept as `out/tmp/`, so scripts written there are not lost |
| `/opt/harness` | the harness binary folder, read-only |

The room has its own user, process, IPC, UTS and cgroup namespaces and an empty environment except `HOME`, `PATH`,
`LANG`, the turns and `pass_env`. A terminal multiplexer on the host stays invisible: its variables and socket are
not passed in.

## Outside

Written by the host, out of the agent's reach: `session.log` (the harness's output through a private pty, so
terminal UIs work), `trace.log`, `net.log`, `meta.json`, `units.jsonl` (as the agent works), then `summary.json`,
`tools.json` and `scripts/` after the run. See [Evidence](evidence.md).

## Errors

- `LeakError`: a banned word was found before the run started. Nothing ran.
- `RoomError`: the sandbox itself failed (bwrap, strace or script). The harness's own failures do not raise: the
  runner always exits 0, so a failed agent and a failed room are never confused. The run folder is kept either way.

## Leak check

Before a run, every file in the workdir, the text of every PDF there, and every turn are searched for the `banned`
words. ASCII words match as whole words, case-insensitive, so a gene symbol like TRAPPC1 passes `"trap"`. Other
words, such as Chinese, match anywhere, since they have no word boundaries. Avoid very short words: they match
random bytes in binary files.

## Building an environment for rooms

```python
import shutil
from swissroom import build
build("toolchain", "/opt/toolchain", ["/opt/pixi/bin/pixi", "install"],
      ro={"/opt/pixi/bin/pixi": shutil.which("pixi")})
```

`build` runs a command in the same kind of sandbox, with the host network and `toolchain/` writable at
`/opt/toolchain`: the path rooms will mount it at, so absolute prefixes in the environment match. Then mount it
read-only with `Room(ro={"/opt/toolchain": "toolchain"}, path=["/opt/toolchain/.pixi/envs/default/bin"])`.

## A pre-built environment

By default the agent finds only what the host has in `/usr`, and often spends its first steps discovering that
pandas is missing. `environment()` builds a Python venv and an R library once and mounts them read-only:

```python
from swissroom import Room, environment

env = environment("envs", python=["pandas", "scipy", "statsmodels"], r=["dplyr", "broom"])
room = Room(files=..., environment=env)
prompt = question + "\n" + env.describe()   # "Installed and ready to use: Python 3.12.3 with pandas 2.3.1, ..."
```

- Built once per distinct list of packages under the given folder, then reused. Building needs the network; the
  rooms that use it do not.
- It uses the host's `/usr/bin/python3` and `Rscript`, and needs `uv` for Python. R packages come pre-compiled
  from Posit Package Manager on Ubuntu jammy and noble and Debian bookworm, and are compiled from CRAN sources
  elsewhere (slow); `r_repos=` overrides.
- The exact versions installed are in `lock.json` in the environment's folder and are copied into each run's
  `meta.json` under `environment`. `summary.json` still reports what was actually loaded, from the trace.
- Inside the room it is at `/opt/env`, read-only: the agent cannot change it.

### Declared with pixi

To keep the declaration in your repository and the environment out of it, write a `pixi.toml` and build from it:

```python
from swissroom import pixi_environment

env = pixi_environment("envs", "pixi.toml")     # conda packages: its own Python and R, nothing from the host
room = Room(files=..., environment=env)
```

- With a `pixi.lock` next to the manifest, exactly those versions are installed. Without one, pixi resolves the
  versions and writes `pixi.lock` next to the manifest. Commit both files; ignore the `envs/` folder.
- The environment is rebuilt only when the manifest or the lock changes.
- Needs `pixi` on the host. Only `bin/` is put on `PATH`: packages that need conda's activation scripts to set
  variables are not supported.
- `examples/qrdata/pixi.toml` is an example: Python with pandas, scipy, statsmodels and scikit-learn, and R with
  dplyr, tidyr, readr and broom (about 1.7 GB built).
