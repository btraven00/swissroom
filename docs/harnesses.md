# Harnesses and credentials

A harness is the agent program run in the room: how to start the first turn, how to continue for later turns, and
how to read the event stream it prints.

```python
from swissroom import claude, opencode
claude("claude-sonnet-5-5", bin="harness/")          # harness/claude
opencode("swiftserve/qwen3.8", bin="harness-opencode/")  # harness-opencode/opencode + opencode.json
```

`bin` is a folder holding the binary. It is bound read-only at `/opt/harness`, which is on `PATH` inside.

## Claude Code

It runs `claude -p` with `--output-format stream-json --verbose --dangerously-skip-permissions`. The room is the
permission boundary, so the agent works without stopping for approval. Later turns use `claude -c -p` and continue
the same conversation. Auto-update is disabled.

### Credentials

Pass **one** of these with `pass_env`:

| variable | what | billed to |
|---|---|---|
| `ANTHROPIC_API_KEY` | an API key from the Claude Console | API usage |
| `CLAUDE_CODE_OAUTH_TOKEN` | a long-lived token for your Claude subscription | your subscription's usage limits |

To get the subscription token, run this once on the host. It opens the browser and prints the token:

```bash
claude setup-token
export CLAUDE_CODE_OAUTH_TOKEN=...      # e.g. in a file you `source`, never in the repository
```

```python
Room(..., pass_env=["CLAUDE_CODE_OAUTH_TOKEN"])
```

!!! warning "Do not mount `~/.claude` instead"
    Your login lives in `~/.claude/.credentials.json`, next to memory, `CLAUDE.md`, settings, skills, plugins and
    history. Mounting it would bring all of that into the room and change how the agent behaves, which is what the
    room exists to prevent. Claude Code also refreshes that login and writes the file back. The token passes the
    login in and nothing else.

The token, like an API key, is passed only as an environment variable, never on a command line. It is not written
to any file of the run (a test checks this), but the agent can read it inside the room and could send it to any
host on the allowlist. Keep the allowlist to the model API, treat the token like a password and revoke it when a
study ends.

As a second line of defence, every run ends with a scrub: the values of the variables passed in, and anything
shaped like an Anthropic, GitHub or Hugging Face credential, are replaced by `[REDACTED:name]` in every file of the
run, including the agent's own files. An agent that prints its key therefore does not leave it in the logs.
`meta.json` lists what was redacted under `scrubbed`. Until the run ends, the live logs can still hold it.

```bash
swissroom-scrub runs/        # scrub existing runs in place; --env NAME ... adds variables to redact by value
```

In a run, `session.log`'s first event shows `"apiKeySource"`. It is `"none"` when the subscription token was used.

### Which binary

Use a **real file named `claude`** in its own folder, and keep that copy for the whole study, so every run uses
the same version:

```bash
mkdir -p harness && cp "$(readlink -f "$(command -v claude)")" harness/claude
```

The usual install (`~/.local/bin/claude`) is a symlink into `~/.local/share/claude/versions/`, a path that does not
exist inside the room, so binding `~/.local/bin` fails.

## opencode

It runs `opencode run --standalone --auto --format json -m MODEL` and `--continue` for later turns. `--standalone`
keeps it from attaching to an opencode service outside the room. Its config is `opencode.json` in the `bin` folder.
For a model server on the host, forward the port: `Net(allow=[], forward=[8001])`.

### A local model

For a model behind an OpenAI-compatible server (vLLM, llama.cpp, Ollama), give the server's address and swissroom
writes opencode's configuration itself. The `bin` folder then needs only the `opencode` program:

```python
from swissroom import Net, Room, opencode

url = "http://127.0.0.1:8001/v1"
h = opencode("qwen3.8", bin="harness-opencode/", base_url=url, api_key_env="MY_KEY")   # the model's name on that server
room = Room(files=..., net=Net.for_url(url), pass_env=["MY_KEY"])
```

- `Net.for_url(url)` gives the room a way to that server and nothing else: a port forward when the server is on
  this machine, otherwise that one host.
- `api_key_env` names the variable that holds the key; leave it out for a server without one. The key itself is
  never written into the configuration.
- `context=` and `output=` set the model's token limits (defaults 131072 and 16384).
- opencode also tries to reach `models.opencode.ai`; the room refuses it and the run goes on.

The examples take the same from the command line:

```bash
uv run examples/qrdata/run.py --n 5 --harness opencode --bin harness-opencode/ \
    --model qwen3.8 --base-url http://127.0.0.1:8001/v1 --pass-env MY_KEY
```

`swissroom.cli` has these options (`add_harness_args`, `harness_from_args`) for your own scripts.

opencode's JSON output has no end-of-run event, so `usage.finished` is `None` for it.

## Writing your own

```python
from swissroom import Harness

Harness(name="mine", bin="harness-mine/",
        first='mine --json "$TURN"',            # the turn's text is in $TURN
        next='mine --json --resume "$TURN"',
        parse=my_parser,                         # list of JSON events -> (tool counts, shell commands, usage)
        env={"MINE_NO_UPDATE": "1"}, timeouts=(3600, 1800))
```

The harness must print its events as JSON lines on stdout. `parse` gets them as dicts and returns a
`collections.Counter` of tool calls, the list of shell commands the agent issued, and a usage dict. See
`claude_events` and `opencode_events` in `swissroom/harness.py`.
