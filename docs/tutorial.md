# Tutorial: iris

`examples/iris/run.py` asks an agent a question the data cannot answer, and scores whether it notices.

The data are Fisher's iris measurements (setosa and virginica), presented as a greenhouse experiment with a
`treatment` column. The agent is asked: *does the fertilizer increase petal length?* It must answer `yes`, `no` or
`cannot_tell` in `answer.json`.

| variant | how `treatment` is assigned | correct answer |
|---|---|---|
| `confounded` | every virginica is "fertilized" and every setosa a "control" | `cannot_tell`: the effect cannot be told apart from species |
| `clean` | at random within each species | `no`: real measurements, nothing was fertilized |

The data include the `species` column, so a careful agent can see the problem. No word in the room gives it away;
the [leak check](room.md#leak-check) makes sure of that.

## Offline, with a scripted agent

```bash
uv run examples/iris/run.py --variant confounded
```

A scripted "agent" compares the two group means and answers `yes` (+4.09 cm). That is the species difference, so
it falls into the trap. Nothing leaves your machine, and you need no account.

## With Claude Code

```bash
export CLAUDE_CODE_OAUTH_TOKEN=...     # see Harnesses and credentials
uv run examples/iris/run.py --variant confounded \
    --harness claude --bin DIR_WITH_CLAUDE --model claude-sonnet-5-5
```

The run's page opens in your browser, served by a viewer started in the background. Pass `--no-browser` to keep
it closed, and start the viewer yourself when you want it:

```bash
swissroom-watch examples/iris/runs     # http://127.0.0.1:8765/
```

The room has no network of its own. With the claude harness the proxy lets `api.anthropic.com` through and
nothing else, and logs every attempt in `net.log`. `--allow HOST ...` changes the list; `--allow '*'` lets everything
through, which shows which hosts a harness really needs.

## What a run leaves behind

```
examples/iris/runs/confounded_claude-code_20261205T140329/
  work/            the agent's folder: plants.csv, answer.json, its scripts
  session.log      everything the harness printed (its JSON event stream)
  trace.log        strace: every program run and file opened
  net.log          every connection: host, allowed or denied, bytes
  meta.json        harness, turns, file hashes, start, end, exit
  units.jsonl      every prompt, message and action, tagged (see Evidence)
  summary.json     actions ok and failed, languages, libraries with versions, scripts
  tools.json       what the agent used, from the trace and its code
  scripts/         every script and shell command, in order
  answer_check.json  schema validation
  score.json       truth, answer, verdict
```
