# Tasks: extract and audit

A task is a brief (instructions plus the JSON Schema of the answer), a pack of files placed in the room, and an
`answer.json` checked after the run. The two tasks are separate layers. `audit` can read what `extract` produced
but does not need it.

```python
from swissroom import Room, Net, claude, extract

task = extract("paper.pdf", bead=["bead-core.ttl", "bead-software.ttl"], doi="10.1101/2024.01.01.000001")
room = Room(files=task.stage("staging/paper1"), pass_env=["CLAUDE_CODE_OAUTH_TOKEN"],
            net=Net(allow=["api.anthropic.com"]))
out = room.run(claude("claude-sonnet-5-5", bin="harness/"), task.turns, "runs/paper1")
task.check(out)        # -> runs/paper1/answer_check.json
```

- `task.stage(folder)` writes the generated files (the schema, prefill, vocabulary) and returns the mapping for
  `Room(files=...)`.
- `task.turns` is the prompt: the instructions, plus where to write the answer and which schema it must match.

## extract

```python
extract(pdf, bead, doi=None, prefill=None, claims_schema=None, lookup=False)
```

The agent extracts:

- **metadata**: title, DOI, authors, journal, year. Each has `value`, `source` and `confidence`.
    - With `doi`, the values OpenAlex knows are fetched before the run and given in `prefill.json` (source
      `openalex`). The agent fills only the missing ones, from the paper (source `paper`).
    - With `lookup=True` the agent may also query the OpenAlex API itself (source `agent_lookup`). Add
      `api.openalex.org` to the room's allowlist.
- **paper_type**: a BEAD paper class (`MethodPaper`, `BenchmarkPaper`, `ResourcePaper`, `Paper`).
- **entities**: methods, tools, repositories, packages, datasets, metrics, tasks and comparisons, named as the
  paper writes them, with identifiers (doi, github, pypi, …) where the paper gives them.
- **relations**: `subject`, `predicate`, `object` between entities, `"paper"` for the paper itself. Each carries
  `confidence` (high, medium, low), `explicitness` (explicit, inferred) and evidence (page and a verbatim quote).
- **proposed_terms**: what BEAD cannot express yet.

### BEAD, and extending it

The vocabulary is read from the BEAD `.ttl` files you pass: classes, object properties with their domain and range,
and datatype properties. Subproperties inherit their parent's domain and range, and `owl:unionOf` ranges are read
as alternatives. Entity classes and predicates must be BEAD terms.

When the paper states something BEAD cannot express, the agent does not bend an existing term. It uses `new:Name`
and defines it once in `proposed_terms`: kind, label, comment, domain, range, and *why*. `check` lists any `new:`
term used without a definition. The agent never edits BEAD itself: you review the proposals, add the good ones to
the `.ttl`, and the next runs pick them up.

### Embedding another schema

`claims_schema` puts a schema owned elsewhere, such as glassbead's claims, under `"claims"`, unchanged. The schema
stays where it is maintained, and swissroom only runs it.

## audit

```python
audit(pdf, pack=None, claims=None)
```

- `pack`: more evidence, as name in the room → host file or folder: supplements, code checked out at a pinned
  commit, data. Fetching and pinning is up to you: swissroom places what it is given.
- `claims`: extract's `answer.json` for the same paper. The audit then refers to each claim by its JSON path there,
  and adds claims extract missed. Without it, the audit names each claim by a short verbatim quote.

The answer has **verdicts**, one per claim (`supported`, `partial`, `unsupported`, `unverifiable`), and
**findings**:

| field | values |
|---|---|
| `kind` | `concordance` (paper, code and data agree?), `premise`, `logic`, `analysis`, `reproducibility` |
| `severity` | `blocking` (the claim cannot stand), `major` (needs qualifying), `minor` |
| `evidence` | `source` pdf (page, quote), code (`path:Lstart-Lend`, quote), data, link |

Missing material makes a claim `unverifiable`, not `unsupported`. The schema is a draft in
`swissroom/audit.schema.json`.

## Your own task

```python
from swissroom import Task
Task(kind="toy", instructions="...", schema={...}, pack={"data.csv": "data.csv"})
```

The [iris tutorial](tutorial.md) is one.

## check

`task.check(out)` writes `answer_check.json`:

| key | meaning |
|---|---|
| `answer` | whether `answer.json` exists |
| `schema_errors` | every validation error, with its JSON path |
| `quotes` | every object with a `quote` and a `page` (unless its `source` is not `pdf`), looked up in the paper's text: `verified`, `found_page` |
| `quotes_verified` | e.g. `"41/44"` |
| `undefined_terms` | `new:` terms used without a definition (extract) |

Quotes are compared after undoing hyphenation at line ends, flattening typographic quotes, dashes and ligatures,
and removing all whitespace (PDF text breaks lines inside URLs and names). A quote given the wrong page is still
found, and `found_page` says where.

An answer that fails the schema is recorded, not repaired: the agent gets no second chance in the same run.
