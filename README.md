# swissroom

[![PyPI](https://img.shields.io/pypi/v/swissroom)](https://pypi.org/project/swissroom/)

Run a coding agent in a sealed room and keep the evidence of what it did. Named after Searle's Chinese room (an
agent works on what comes in, judged by what it passes out), with airs of the
Swiss mountains (picture a sealed bunker, with only a guarded way out).

Documentation: <https://btraven00.github.io/swissroom/>

- **room**: a bubblewrap sandbox holding only the files it is given. The transcript, the system-call trace and the
  network log are written outside it, where the agent cannot read or edit them.
- **network**: none, or a proxy that lets through only the hosts you list and logs every connection.
- **harness**: Claude Code or opencode, one command per turn.
- **classifier**: every action tagged as it happens: programs, code, libraries and the versions actually loaded,
  scripts written and run, ok / failed / suspect.
- **viewer**: `swissroom-watch` shows a run as a notebook in the browser, live.
- **environment**: a Python venv and an R library built once and mounted read-only.
- **tasks**: `extract` (metadata and a knowledge graph in [BEAD](https://purl.org/bead/) terms) and `audit`
  (verdicts and findings on a paper's claims), each checked against a JSON Schema.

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

A Claude subscription works through `claude setup-token` and `CLAUDE_CODE_OAUTH_TOKEN`; no API key needed.

## Examples

```bash
uv run examples/iris/run.py --variant confounded          # a scripted naive agent: offline, no API key
CLAUDE_CODE_OAUTH_TOKEN=... uv run examples/iris/run.py --variant confounded \
    --harness claude --bin DIR_WITH_CLAUDE --model claude-sonnet-5-5
```

`examples/iris` asks whether a fertilizer increases petal length, on data where the treatment coincides with
species (correct answer: cannot tell) or is assigned at random (correct answer: no). `examples/qrdata` runs
questions from the QRData benchmark the same way.

## What the room does not protect you from

The credential you pass in (`pass_env`) is inside the room, where the agent can read it, and the agent can send data
to every host on the allowlist. Keep the allowlist to the model API. The credential is not written to any file of
the run and is not on any command line. Each run ends with a scrub that redacts it from the records if the agent
printed it; `swissroom-scrub runs/` does the same for existing runs.

## Development

```bash
uv sync            # .venv with the package (editable) and the dev group (pytest)
uv run pytest      # real rooms with a fake harness: no API key
uv build           # dist/swissroom-*.whl and .tar.gz
```
