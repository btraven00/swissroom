# swissroom

Run a coding agent in a sealed room and keep the evidence of what it did. Named after Searle's Chinese room (an
agent works on what comes in, judged by what it passes out) and the bunkers in Swiss mountains (sealed, one guarded
way out).

- **room**: a bubblewrap sandbox holding only the files it is given: host `/usr` read-only, an empty `$HOME`, no
  host home, harness config or memory. Outside the sandbox, on the host: the pty transcript (`session.log`), strace
  (`trace.log`), the network log (`net.log`) and `meta.json`, where the agent cannot read or edit them.
- **network**: `None` (none), `"host"`, or `Net(allow=[...], forward=[ports])`: no network of its own, only a proxy on
  a unix socket that allowlists hosts and logs every connection. HTTPS is tunnelled, never decrypted.
  `Net(allow="*")` lets everything through and logs it.
- **harness**: how to run each turn (Claude Code, opencode) and how to parse its event stream.
- **classifier**: every action tagged as it happens (`units.jsonl`): programs, code snippets with language and
  libraries, scripts written and run, ok / failed / suspect with a provisional failure category; `summary.json` with
  languages, libraries and the versions actually loaded. Rules only: instant and repeatable.
- **viewer**: `swissroom-watch` shows a run as a notebook in the browser, live. Runs open it by default.
- **evidence**: `tools.json` per run (harness tool calls, shell commands, tokens and cost, programs run, installs,
  packages loaded, imports and calls in the agent's code) and `scripts/` (every script it used).
- **tasks**: `extract` (bibliographic metadata prefilled from OpenAlex + a knowledge graph in
  [BEAD](https://purl.org/bead/) terms; missing terms are proposed as `new:Name`, never invented silently) and
  `audit` (an evidence pack → verdicts and findings on the paper's claims). Each writes `answer.json`; `check()`
  validates it against the schema and looks every PDF quote up in the paper.

Full documentation in `docs/` ([Zensical](https://zensical.org/)): credentials, network, tasks, Docker.
A Claude subscription works through `claude setup-token` and `CLAUDE_CODE_OAUTH_TOKEN`; no API key needed.

Needs Linux with `bwrap`, `strace`, `script` (util-linux) and `pdftotext` (poppler).

```python
from swissroom import Room, Net, claude, extract

h = claude("claude-opus-5-5", bin="/path/to/dir/with/claude")
task = extract("paper.pdf", bead=["bead-core.ttl", "bead-software.ttl"], doi="10.1101/2024.01.01.000001")
room = Room(files=task.stage("staging"), pass_env=["ANTHROPIC_API_KEY"],
            net=Net(allow=["api.anthropic.com"]))
out = room.run(h, task.turns, "runs/paper1")
task.check(out)  # -> runs/paper1/answer_check.json
```

Find which hosts a harness really needs with one `Net(allow="*")` run and its `net.log`, then freeze that list.

`swissroom-watch runs/` serves http://127.0.0.1:8765/ to follow runs live: the agent's messages, commands
and outputs, every network connection, and the files in `work/`. It reads the run directories on the host; the room
never sees it.

`swissroom-evidence runs/*` rebuilds `tools.json` and prints one TSV row per (run, kind, name, count).

## Toy example: iris

`examples/iris/run.py` asks an agent whether a fertilizer increases petal length. The data are Fisher's iris
measurements with a `treatment` column. In the `confounded` variant the treatment coincides with species (correct
answer: cannot tell); in `clean` it is assigned at random within species (correct answer: no).

```bash
uv run examples/iris/run.py --variant confounded          # a scripted naive agent: offline, no API key
CLAUDE_CODE_OAUTH_TOKEN=... uv run examples/iris/run.py --variant confounded \
    --harness claude --bin DIR_WITH_CLAUDE --model claude-sonnet-5-5
swissroom-watch examples/iris/runs                        # in another terminal, to follow it live
```

Each run writes `score.json` (truth, answer, verdict) next to the usual evidence. With the claude harness the room
reaches `api.anthropic.com` only, through the proxy. `--allow HOST ...` changes the list; `--allow '*'` lets everything
through and logs it in `net.log`.

`examples/qrdata/run.py` runs questions from the QRData benchmark the same way; see `docs/references.md`.

## What the room does not protect

The credential you pass in (`pass_env`) is inside the room, where the agent can read it, and the agent can send data
to every host on the allowlist. Keep the allowlist to the model API. The credential is not written to any file of
the run and is not on any command line. Each run ends with a scrub that redacts it from the records if the agent
printed it; `swissroom-scrub runs/` does the same for existing runs.

## Development

```bash
uv sync            # .venv with the package (editable) and the dev group (pytest)
uv run pytest      # real rooms with a fake harness: no API key (one test builds an environment from PyPI; skipped offline)
uv build           # dist/swissroom-*.whl and .tar.gz
uv run --only-group docs zensical serve    # the docs at http://127.0.0.1:8000/
docker build -t swissroom:dev . && tests/in-image.sh   # the image, tested
uv publish         # needs a PyPI token (UV_PUBLISH_TOKEN) or trusted publishing
```
