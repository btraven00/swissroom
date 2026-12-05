# The classifier

The classifier is the helper that reads what the agent does and tags it. It is not a model: it is a set of rules
in `swissroom/classify.py`. It costs nothing, takes a fraction of a second per run, and gives the same tags every
time it is run on the same logs.

## When it runs

- **During a run.** The room polls the harness's event stream and writes each unit to `units.jsonl` as it
  happens. The terminal output and the viewer are drawn from these units.
- **At the end.** It writes `summary.json`. The run is over once the last action is classified.
- **Afterwards**, on any run folder, to rebuild both files after the rules change:

```bash
swissroom-classify runs/*        # one TSV row per run: actions, ok, failed, suspect, errors, scripts, libraries
```

It reads `session.log` (the events), `meta.json` (the prompts) and, for versions, `trace.log`.

## Units

`units.jsonl` has one JSON object per line. A unit that changes (an action that gets its result) is written again,
and the last line per `id` wins.

| unit | what |
|---|---|
| `prompt` | what the agent was given for a turn |
| `message` | what the agent said |
| `action` | one tool call with its result, tagged (below) |
| `result` | the end of a turn: steps, cost, seconds |
| `note` | harness output that is not an event, usually an error |

## Tags on an action

| tag | meaning |
|---|---|
| `tool`, `kind` | the harness tool (Bash, Write, …) and its kind: shell, write, edit, read, search, web, agent, plan |
| `programs` | the programs a shell command starts (`python3`, `grep`, `pip`), without `cd`, wrappers such as `timeout`, and redirections |
| `snippets` | the code it runs or writes: `how` (inline `-c`/`-e`, heredoc, written, edit), `language`, `libraries`, `calls`, `lines`, the code |
| `wrote`, `ran` | files it wrote (a Write call, `cat > x.py <<EOF`, `> run.sh`) and scripts it ran |
| `status` | `running`, `ok`, `failed` or `suspect` |
| `error`, `signal` | for failed and suspect actions: the category, and the output line that decided it |
| `rule` | the pattern that matched, so a tag can be traced to its rule; empty for `other` |

Code is found in three places: after `-c` or `-e` of an interpreter, in heredocs (`python3 - <<EOF`,
`cat > x.py <<EOF`), and in the content of Write and Edit calls. Libraries and calls are read from Python and R
code only.

## Status

| status | when |
|---|---|
| `ok` | the tool reported success and the output shows no error |
| `failed` | the tool reported an error |
| `suspect` | a shell command exited 0, but its output has a traceback, `Error in …`, `Error: …`, `command not found` or `ModuleNotFoundError` |

Suspect actions are errors the agent hid from the harness, with `2>&1 | tail`, `|| true` or a `try`/`except`. The
harness counts them as successes.

## Failure categories

For a failed or suspect action, the output is searched for these patterns, in this order; the first match gives
the category. The list is provisional (`"taxonomy": "provisional-0"`), to be replaced by a proper taxonomy of
failures.

| category | examples of what matches |
|---|---|
| `missing-package` | `No module named`, `there is no package called`, `command not found` |
| `wrong-api` | `has no attribute`, `unexpected keyword argument`, `could not find function` |
| `install-failed` | `No matching distribution`, `failed to solve`, `externally-managed-environment` |
| `network` | `Could not resolve host`, `Connection refused`, `403 Forbidden`, `ProxyError` |
| `timeout` | `timed out`, `TimeoutError`, `exit code 124` |
| `out-of-memory` | `MemoryError`, `Killed`, `cannot allocate` |
| `permission` | `Permission denied`, `Read-only file system` |
| `file-not-found` | `No such file or directory`, `FileNotFoundError` |
| `syntax` | `SyntaxError`, `unexpected symbol`, `parse error` |
| `data-error` | `KeyError`, `ValueError`, `TypeError`, `subscript out of bounds` |
| `other` | nothing above matched |

## summary.json

| key | meaning |
|---|---|
| `actions` | total, ok, failed, suspect, and failures by category |
| `tools`, `programs` | counts of harness tools and of programs the agent started |
| `languages` | per language: snippets, lines, and the version that ran |
| `libraries` | each library the agent's code imports: language, uses, the version actually loaded and from where |
| `scripts` | each script: language, lines, the action that wrote it, the actions that ran it |
| `harness`, `cost_usd` | harness name, version, model; total cost |
| `classifier` | what produced the tags (below) |

Versions come from the trace, not from asking the agent. The trace shows which package folders were opened, and
each folder's metadata (`*.dist-info`, R's `DESCRIPTION`) gives the version. A library the code imports that has no
version never loaded, which usually means the import failed. This needs `trace=True`, the default.

## Provenance

Tags depend on the rules, and the rules will change. `summary.json` records what produced them:

```json
"classifier": {"kind": "rules", "taxonomy": "provisional-0", "swissroom": "0.1.0",
               "rules_sha256": "0bd35e…", "classified": "2026-12-05T15:35:08+01:00"}
```

`rules_sha256` is the hash of `classify.py`. Two runs can be compared tag for tag only when it is the same;
otherwise rerun `swissroom-classify` on both. Rerunning replaces the earlier tags; no history is kept.

## Limits

- A first match on a pattern is a guess at the cause. A `KeyError` inside a failed install is tagged `data-error`
  if no earlier pattern matches. Read `signal` before trusting a category.
- `suspect` has false positives: a command that prints the word `Error: ` in normal output is flagged.
- Shell commands are parsed with simple rules: code built up in shell variables or run through `eval` is not seen.
- opencode marks no turn boundaries, so its later turns are not split.
- Libraries are named as imported (`sklearn`), which is not always the package name (`scikit-learn`).

## From Python

```python
from swissroom.classify import Classifier, analyse_shell, classify_output

k = Classifier("runs/first", write=False)   # write=False: nothing is written to the run folder
units = k.poll()                            # new and changed units since the last call
summary = k.summary()

analyse_shell("cat > a.py <<'EOF'\nimport pandas\nEOF\npython3 a.py")   # programs, snippets, wrote, ran
classify_output(False, "shell", "Traceback (most recent call last):\nKeyError: 'x'")
# -> ("suspect", "data-error", "KeyError: 'x'", <the pattern>)
```
