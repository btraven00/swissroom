# Benchmarks to port

Data-analysis benchmarks whose items fit a room: some files, a question, an answer that can be scored. Counts are
from the papers; some benchmarks have newer versions.

| Benchmark | Items | Answer | Why port it |
|---|---|---|---|
| [QRData](https://github.com/xxxiaol/QRData) ([paper](https://arxiv.org/abs/2402.17644)) | 411 statistical and causal questions over small CSV files, from three textbooks and five paper datasets | number or choice | Ported: see below. Seconds per question. |
| [BixBench](https://github.com/Future-House/BixBench) ([paper](https://arxiv.org/abs/2503.00096)) | 53 bioinformatics scenarios with real data, 296 questions (v1) | open or choice | Real computational biology; large data, long runs. |
| [CORE-Bench](https://arxiv.org/abs/2409.11363) | 270 tasks from 90 papers: rerun the paper's code and read off a result | values from the output | Reproduction from code and data. The hard subset is reported saturated in 2026. |
| [BLADE](https://arxiv.org/abs/2408.09667) | 12 datasets with research questions; 536 analysis decisions from independent expert analyses | decisions, matched to the experts' | Scores how the analysis was done, which is what `audit` is about. |
| [DiscoveryBench](https://arxiv.org/abs/2407.01725) | 264 tasks from papers in six domains: state the hypothesis the data support | free text | Scoring needs a judge model. |
| [ScienceAgentBench](https://arxiv.org/abs/2410.05080) | 102 tasks from 44 publications, some in bioinformatics | a program | Each task has its own scoring. |

[InfiAgent-DABench](https://arxiv.org/abs/2401.05507) (257 questions over 52 CSV files),
[DA-Code](https://arxiv.org/abs/2410.07331) (500 tasks) and DSBench (540 problems) would port the same way as
QRData, but their questions are generic table exercises.

## QRData

`examples/qrdata/run.py` runs one question per room and scores it with QRData's rule: a number within 3% of the
key, or the keyed choice.

```bash
uv run examples/qrdata/run.py --list                           # the 411 questions, by index
uv run examples/qrdata/run.py --ids 0 1 --harness fake         # loader and scorer, offline
uv run examples/qrdata/run.py --n 10 --harness claude --bin DIR_WITH_CLAUDE
```

- The data are CC BY-NC 4.0, so they are not in this repository. The first run clones them into
  `examples/qrdata/cache`.
- The agent's Python and R packages are declared in `examples/qrdata/pixi.toml` and pinned in `pixi.lock`. The
  first run builds them into `examples/qrdata/envs`. `--env OTHER.toml` or `--no-env` change that.
- The prompt asks the agent to compute from the files, to list its steps, and to say whether it recognises the
  question. `answer.json` carries `answer`, `steps`, `reasoning` and `recognised`.
- Each batch writes `results.jsonl`: key, answer, correct or not, steps, cost, action counts.
- 200 of the 411 questions are causal-discovery choices from three datasets. Pick with `--ids` to avoid a sample
  made mostly of those.

## Porting another one

A port is a loader and a scorer. The loader turns one item into a `Task`: its files, its question, a JSON Schema
for the answer. The scorer compares `answer.json` to the key with the benchmark's own rule.

Keep GitHub and Hugging Face off the allowlist. The answer keys are public there, and `net.log` shows whether the
agent tried.

The keys are also in training data. A correct answer from a run with no actions was recalled, not computed;
`summary.json` has the action count.

None of these benchmarks has a question the data cannot answer, which is the case the iris example tests. To get
such items, take one with a known answer and break it: confound the treatment with a covariate, mislabel a column,
change the normalisation. The correct answer becomes "cannot tell".

## omnibenchmark

Not built. The mapping would be:

| Stage | swissroom part | Output |
|---|---|---|
| data | the loader, one module per benchmark; one item or one broken variant per dataset | files, prompt, answer schema; the key stays outside the room |
| method | `Room.run`; harness and model are parameters | `answer.json`, `units.jsonl`, `summary.json`, `tools.json` |
| metric | the scorer | `score.json`: correct, cost, failed and suspect actions |

To settle first:

- The method stage starts bubblewrap. In a container backend that needs unprivileged user namespaces
  ([Docker](docker.md)).
- The credential comes from the environment and must not reach the plan or the outputs.
- Runs cost money and differ between repeats, so repeats are a plan parameter and results are cached.
