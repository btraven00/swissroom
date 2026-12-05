# The room

```python
Room(files={}, ro={}, path=[], pass_env=[], net=None, trace=True, banned=[])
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

`turns` is a list of messages. The first starts the conversation; each later one continues it, the way a person
would reply. `out` must not exist yet. `meta` is merged into `meta.json`.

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
terminal UIs work), `trace.log`, `net.log`, `meta.json`, then `tools.json` and `scripts/` after the run.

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
