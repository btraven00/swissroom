# Evidence and the live viewer

After each run, swissroom writes `tools.json` and copies every script into `scripts/`, without asking the agent.
Asking would change the task and could itself prompt more care.

## tools.json

| key | source | meaning |
|---|---|---|
| `harness_tools` | `session.log` | the harness's tool calls by name (Bash, Read, Edit, WebSearch, …) |
| `shell_commands` | `session.log` | every shell command the agent issued, in order |
| `usage` | `session.log` | input, output and cache tokens, cost, turns, duration, finished; summed over turns |
| `programs` | `trace.log` execve | every program that ran in the room |
| `install_commands` | `trace.log` execve | pixi, pip, uv, conda, apt, git, curl and R install-like commands |
| `python_packages_loaded` | `trace.log` openat | top-level packages whose `site-packages` files were opened |
| `r_packages_loaded` | `trace.log` openat | R packages whose `library/<pkg>/` files were opened |
| `imports_in_code` | the agent's code | Python imports, R `library()`/`require()` |
| `calls_in_code` | the agent's code | calls into imported modules, resolved through aliases (`sc.tl.leiden` → `scanpy.tl.leiden`), `pkg::fn` |

What the agent *chose* is `shell_commands`, `harness_tools` and `calls_in_code`. `programs` is what actually ran,
including children of tools (pixi runs `git`, `ldd`). The harness itself, swissroom's runner and bridge, and bwrap
are left out.

Limits: calls made through `getattr`, or notebooks executed by other means, are missed. Tokens and cost are the
harness's own report.

## scripts/

- `files/<work|tmp|home>/…`: every code file (`.py .R .Rmd .qmd .sh .ipynb`) the agent wrote anywhere it could
  write. Environments and caches are skipped.
- `inline_NNN.txt`: every `python -c` and `Rscript -e`, in execution order.
- `command_NNN.sh`: every shell command, including scripts piped into python or R with heredocs.

## Aggregating

```bash
swissroom-evidence runs/*        # rebuilds tools.json; one TSV row per (run, kind, name, count)
```

## Watching live

```bash
swissroom-watch runs/            # http://127.0.0.1:8765/
```

It lists the runs, newest first, with their state. A run's page shows:

- the agent's messages, commands and their output
- every network connection, with denied ones in red
- the files in `work/`

New lines arrive as the agent works. The viewer reads the run folders on the host and listens on `127.0.0.1` only.
The room never sees it, and watching does not change the run.
