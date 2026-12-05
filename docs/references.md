# Benchmarks that could be adapted

Existing benchmarks of data-analysis questions, and how each would map onto a swissroom task (files + prompt +
`answer.json`). Counts are from the papers as of December 2026; several benchmarks have later versions with other
counts, so check before citing.

## Candidates

| Benchmark | What it holds | Answer format | Fit |
|---|---|---|---|
| [QRData](https://github.com/xxxiaol/QRData) ([paper](https://arxiv.org/abs/2402.17644), ACL Findings 2024) | 411 statistical and causal questions, each with small data files; from OpenIntro Statistics, Quantitative Social Science, Causal Inference for the Brave and True, and five paper datasets | number or multiple choice | Closest to the iris toy. Small and cheap: the place to start. |
| [BixBench](https://github.com/Future-House/BixBench) ([paper](https://arxiv.org/abs/2503.00096), [data](https://huggingface.co/datasets/futurehouse/BixBench)) | Bioinformatics scenarios ("capsules") with real data and 3 to 8 questions each. v1: 53 scenarios, 296 questions; v3: 61 scenarios | open answer or multiple choice | Closest to computational biology. Larger data, longer runs. |
| [CORE-Bench](https://arxiv.org/abs/2409.11363) | 270 tasks from 90 papers (computer science, social science, medicine; Python or R): reproduce a result from the paper's code and data | values read from the reproduced output | Closest to "reproduce the paper's result". The 2026 follow-up reports the hard subset is saturated. |
| [BLADE](https://arxiv.org/abs/2408.09667) (EMNLP Findings 2024) | 12 datasets with research questions from the literature; 536 ground-truth analysis decisions and 188 multiple-choice items from independent expert analyses | analysis decisions matched against the expert set | Closest to the audit task: it scores the choices, not one number. |
| [DiscoveryBench](https://arxiv.org/abs/2407.01725) (ICLR 2025) | 264 tasks from published papers in six domains, plus 903 synthetic: find the hypothesis the data support | free-text hypothesis | Needs a judge model to score. |
| [ScienceAgentBench](https://arxiv.org/abs/2410.05080) (ICLR 2025) | 102 tasks from 44 publications in four disciplines, including bioinformatics | a program, scored per task | Workable; scoring differs per task. |
| [InfiAgent-DABench](https://arxiv.org/abs/2401.05507) | 257 questions over 52 CSV files | closed form | Easy to adapt; generic. |
| [DA-Code](https://arxiv.org/abs/2410.07331) | 500 tasks: wrangling, machine learning, exploratory analysis | files and values | Easy to adapt; generic. |
| DSBench | 540 analysis and modelling problems from public competitions | closed form or model score | Easy to adapt; generic. |

## QRData: adapted

`examples/qrdata/run.py` runs QRData questions, one run per question, and scores them with QRData's own rule (a
number within 3% of the key, or the keyed choice). The data are CC BY-NC 4.0 and are not shipped with swissroom: the
first run clones the repository into `examples/qrdata/cache`.

```bash
uv run examples/qrdata/run.py --list                           # the 411 questions, by index
uv run examples/qrdata/run.py --ids 0 1 --harness fake         # offline check of loader and scorer
uv run examples/qrdata/run.py --n 10 --harness claude --bin DIR_WITH_CLAUDE
```

The agent gets the environment declared in `examples/qrdata/pixi.toml` and pinned in `pixi.lock` (Python and R
with common analysis packages). The first run builds it into `examples/qrdata/envs`, which is not in the repository.
`--env OTHER.toml` uses another declaration; `--no-env` gives the agent only what the host has.

Each batch writes `results.jsonl`: the key, the agent's answer, correct or not, the cost and the action counts. With
the claude harness the room reaches `api.anthropic.com` only.

## What adapting one takes

1. **A loader**: one benchmark item becomes one `Task`: its data files, its question as the prompt, and a JSON Schema
   for the answer (for QRData: `{"answer": number | string, "reasoning": string}`).
2. **A scorer**: compares `answer.json` to the key with the benchmark's own rule (QRData: a numeric tolerance, or
   the exact choice) and writes `score.json`.
3. **A network allowlist** without GitHub and Hugging Face. The answer keys are public, and an agent that can
   reach them can copy them. `net.log` shows whether it tried.

What the room adds to these benchmarks: what was run (`trace.log`), which library versions were loaded, each action
tagged ok, failed or suspect, and every script the agent wrote.

Two limits to keep in mind:

- **Training exposure.** The questions and answers are public, so a model may have seen them. A correct answer with
  no analysis in the units is a sign.
- **Everything is answerable.** Almost all items assume the data can answer the question. None checks that an agent
  notices when it cannot, which is what the iris toy checks. Items with known answers can be turned into such
  cases by injecting a defect (confound the treatment with a covariate, mislabel a column, change the
  normalisation), so the right answer becomes "cannot tell".

## Porting to omnibenchmark

A sketch, not yet built or checked against a current omnibenchmark release.

| omnibenchmark stage | swissroom part | output |
|---|---|---|
| data | the loader: one module per benchmark; one item, or one defect-injected variant, per dataset | task folder: files, prompt, answer schema, key (kept out of the room) |
| method | `Room.run` with a harness; harness and model are parameters | run folder: `answer.json`, `units.jsonl`, `summary.json`, `tools.json` |
| metric | the scorer; counts from `summary.json` | `score.json`: correct, cost, actions failed and suspect |

Open points:

- **Nesting**: the method stage starts bubblewrap. Inside a container backend this needs unprivileged user
  namespaces (see [Docker](docker.md)); a conda or host backend is simpler.
- **Credentials**: the method stage needs an API key or token from the environment. It must never be written to
  the plan, the outputs or the logs.
- **Repeatability**: a run costs money and is not deterministic. Repeats belong in the plan as a parameter
  (a seed or repeat index), and results should be cached, not re-run.
- **Network**: the method stage needs the model API. Everything else stays blocked.
