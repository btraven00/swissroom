# swissroom

Run a coding agent in a sealed room and keep the evidence of what it did.

The name joins Searle's *Chinese room* (an agent works on what is passed in, and is judged by what it passes back
out) with the bunkers in Swiss mountains (sealed, with one guarded way out).

## What it does

- **[The room](room.md)**: a [bubblewrap](https://github.com/containers/bubblewrap) sandbox that holds only the files
  you give it. Host `/usr` is read-only and `$HOME` is empty: no host home directory, no harness config, no memory,
  no skills. Everything is recorded from outside the room, on the host, where the agent cannot read or edit it.
- **[Network](network.md)**: none, the host's, or only a proxy that allowlists hosts and logs every connection.
- **[Harnesses](harnesses.md)**: Claude Code and opencode, each with its own event-stream parser. You can add more.
- **[Tasks](tasks.md)**: `extract` (bibliographic metadata plus a knowledge graph in [BEAD](https://purl.org/bead/)
  terms) and `audit` (verdicts and findings on a paper's claims from an evidence pack). Answers are validated
  against a JSON Schema, and every PDF quote is looked up in the paper.
- **[Evidence](evidence.md)**: the tools, packages, commands and scripts the agent used, tokens and cost, and a live
  viewer in the browser.

## Install

swissroom needs Linux with `bwrap`, `strace`, `script` (util-linux) and `pdftotext` (poppler):

```bash
sudo apt install bubblewrap strace util-linux poppler-utils
uv add swissroom          # or: pip install swissroom
```

On other systems, or to keep the host clean, use the [Docker image](docker.md).

## Quick start

```python
from swissroom import Room, Net, claude

room = Room(files={"data.csv": "data.csv"}, pass_env=["CLAUDE_CODE_OAUTH_TOKEN"],
            net=Net(allow=["api.anthropic.com"]))
out = room.run(claude("claude-sonnet-5-5", bin="harness/"),
               ["Analyse data.csv and write report.md."], "runs/first")
```

`runs/first/` then holds the agent's files in `work/`, the transcript, the trace, the network log, `tools.json` and
every script it ran. See the [tutorial](tutorial.md) for a complete example that runs offline.
