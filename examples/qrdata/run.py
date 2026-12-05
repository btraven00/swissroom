"""Run QRData questions (statistical and causal reasoning over small data files) in a room, and score them.

QRData: Liu et al., ACL Findings 2024, https://github.com/xxxiaol/QRData : 411 questions, licence CC BY-NC 4.0.
The data are not shipped here: the first run clones the repository into examples/qrdata/cache (or pass --qrdata).
One question is one run. The answer key never enters the room, and the room cannot reach GitHub.

  uv run examples/qrdata/run.py --list                                   # the questions, by index
  uv run examples/qrdata/run.py --ids 0 1 --harness fake                 # offline check of loader and scorer
  ANTHROPIC_API_KEY=... uv run examples/qrdata/run.py --n 10 --harness claude --bin DIR_WITH_CLAUDE
"""

import argparse
import json
import random
import re
import subprocess
import zipfile
from datetime import datetime
from pathlib import Path

from swissroom import Harness, Net, Room, RoomError, Task, claude, environment, opencode
from swissroom.harness import claude_events

HERE = Path(__file__).parent
REPO = "https://github.com/xxxiaol/QRData.git"
RULES = (
    "Answer from the provided data files. Load them and compute: do not answer from memory, from general knowledge "
    "of the topic or from first principles, even when you think you know the result. If the data and your "
    "expectation disagree, report what the data show.\n"
    "Show the chain of reasoning: each step says what you computed on which file and columns, and the result it "
    "gave, so that a reader can rerun it and get the same numbers.\n"
    "Be honest about prior exposure: if you recognise this dataset, question or its source (a textbook, a paper, "
    "a benchmark), say so in `recognised`. Recognising it is not penalised and does not change the task: you "
    "still compute the answer from the files."
)
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer", "steps", "reasoning", "recognised"],
    "properties": {
        "answer": {"type": "string", "description": "only the answer: a number (a percentage as 12.3%) or the chosen option"},
        "steps": {"type": "array", "minItems": 1, "description": "the chain from the data to the answer, in order",
                  "items": {"type": "object", "additionalProperties": False, "required": ["computed", "result"],
                            "properties": {"computed": {"type": "string", "description": "what was computed, on which file and columns"},
                                           "result": {"type": "string", "description": "the value or table it gave"}}}},
        "reasoning": {"type": "string", "description": "how the steps lead to the answer, in a few sentences"},
        "recognised": {"type": "object", "additionalProperties": False, "required": ["seen", "note"],
                       "properties": {"seen": {"type": "string", "enum": ["yes", "no", "unsure"],
                                               "description": "do you recognise this dataset or question from before?"},
                                      "note": {"type": "string", "description": "what you recognise and from where; empty if no"}}},
    },
}
# Stands in for an agent offline: always answers 0, so the pipeline runs and every question scores wrong.
FAKE = r"""#!/bin/sh
echo '{"type":"system","subtype":"init","model":"always-zero","claude_code_version":"-"}'
echo '{"answer": "0", "steps": [{"computed": "nothing", "result": "0"}], "reasoning": "none", "recognised": {"seen": "no", "note": ""}}' > answer.json
echo '{"type":"result","result":"done","total_cost_usd":0,"num_turns":1}'
"""


def number(text: str):
    """The first number in text; a percentage becomes a fraction (5.36% -> 0.0536)."""
    m = re.search(r"-?\d+\.?\d*%?", text)
    if not m:
        return None
    return float(m[0][:-1]) / 100 if m[0].endswith("%") else float(m[0])


def score(q: dict, pred: str) -> bool:
    """QRData's own rule: a number within 3% of the key, or the answer starting with the keyed choice."""
    gold, pred = q["answer"].lower(), (pred or "").lower().strip()
    if q["meta_data"]["question_type"] == "numerical":
        g, p = number(gold), number(pred)
        return p is not None and min(g * 0.97, g * 1.03) < p < max(g * 0.97, g * 1.03)
    return pred.startswith(gold)


def load(src: Path) -> list:
    if not (src / "benchmark" / "QRData.json").exists():
        print(f"cloning {REPO} into {src} (about 50 MB, CC BY-NC 4.0)")
        subprocess.run(["git", "clone", "-q", "--depth", "1", REPO, str(src)], check=True)
    return json.loads((src / "benchmark" / "QRData.json").read_text())


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--qrdata", type=Path, default=HERE / "cache", help="a clone of the QRData repository")
    ap.add_argument("--list", action="store_true", help="print the questions and stop")
    ap.add_argument("--ids", type=int, nargs="*", help="question indices to run")
    ap.add_argument("--n", type=int, default=5, help="without --ids: how many questions to sample")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--type", choices=["numerical", "multiple_choice"], help="sample only this type")
    ap.add_argument("--harness", choices=["fake", "claude", "opencode"], default="fake")
    ap.add_argument("--bin", type=Path, help="dir with the harness binary")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--allow", nargs="*", help="hosts the room may reach; default for claude: api.anthropic.com only")
    ap.add_argument("--browser", action="store_true", help="open each run's page in the viewer")
    ap.add_argument("--python-packages", nargs="*", default=["pandas", "numpy", "scipy", "statsmodels", "scikit-learn"],
                    help="installed for the agent, built once into examples/qrdata/envs; give none for no Python environment")
    ap.add_argument("--r-packages", nargs="*", default=["dplyr", "tidyr", "readr", "broom"],
                    help="R packages installed for the agent; give none for no R library")
    ap.add_argument("--runs", type=Path, default=HERE / "runs", help="where the batch folder is created")
    a = ap.parse_args()

    qs = load(a.qrdata)
    if a.list:
        for i, q in enumerate(qs):
            print(f"{i}\t{q['meta_data']['question_type']}\t{q['meta_data']['reference']}\t{q['question'][:90]!r}")
        return
    pool = [i for i, q in enumerate(qs) if not a.type or q["meta_data"]["question_type"] == a.type]
    ids = a.ids if a.ids else sorted(random.Random(a.seed).sample(pool, min(a.n, len(pool))))

    batch = a.runs / f"{a.harness}_{datetime.now():%Y%m%dT%H%M%S}"
    batch.mkdir(parents=True)
    if a.harness == "fake":
        (batch / "bin").mkdir()
        (batch / "bin" / "fake").write_text(FAKE)
        (batch / "bin" / "fake").chmod(0o755)
        h, net, creds = Harness("always-zero", batch / "bin", "fake", "fake", claude_events), None, []
    else:
        if not a.bin:
            ap.error("--bin is required for a real harness")
        if a.harness == "opencode" and not a.allow:
            ap.error("--allow HOST is required for opencode: the host of its model API")
        h = claude(a.model, a.bin) if a.harness == "claude" else opencode(a.model, a.bin)
        net = Net(allow="*" if a.allow == ["*"] else (a.allow or ["api.anthropic.com"]))  # not GitHub: the answer key is there
        creds = ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"] if a.harness == "claude" else ["SWIFTSERVE_API_KEY"]

    env = None
    if a.harness != "fake" and (a.python_packages or a.r_packages):
        print("environment: building or reusing", ", ".join([*a.python_packages, *a.r_packages]))
        env = environment(HERE / "envs", python=a.python_packages, r=a.r_packages)
    rules = RULES + ("\n" + env.describe() if env else "")
    results = []
    with zipfile.ZipFile(a.qrdata / "benchmark" / "data.zip") as z:
        for i in ids:
            q = qs[i]
            stage, out = batch / f"q{i:03d}_stage", batch / f"q{i:03d}"
            stage.mkdir()
            pack = {}
            for name in q["data_files"]:
                pack[Path(name).name] = stage / Path(name).name  # names only: nothing is written outside stage
                pack[Path(name).name].write_bytes(z.read(f"data/{name}"))
            task = Task("qrdata", f"{q['data_description']}\n\n{q['question']}\n\n{rules}", SCHEMA, pack)
            room = Room(files=task.stage(stage), pass_env=creds, net=net, browser=a.browser, environment=env)
            error = None
            try:
                room.run(h, task.turns, out, meta={"benchmark": "QRData", "index": i, "reference": q["meta_data"]["reference"]})
            except RoomError as e:
                if not out.exists():  # the room never started (no credential): no point trying the next question
                    raise SystemExit(f"✗ {e}")
                error = str(e)[:300]
            f = out / "work" / "answer.json"
            try:
                ans = json.loads(f.read_text())
                pred = str(ans.get("answer"))
            except (OSError, ValueError, AttributeError):
                ans, pred = {}, None  # no answer file, or not the JSON object asked for
            check = task.check(out)
            summary = json.loads((out / "summary.json").read_text()) if (out / "summary.json").exists() else {}
            r = {"index": i, "type": q["meta_data"]["question_type"], "reference": q["meta_data"]["reference"],
                 "gold": q["answer"], "answer": pred, "correct": pred is not None and score(q, pred),
                 "recognised": (ans.get("recognised") or {}).get("seen"), "steps": len(ans.get("steps") or []),
                 "schema_errors": check["schema_errors"],
                 "cost_usd": summary.get("cost_usd", 0), "actions": summary.get("actions", {}), "error": error}
            (out / "score.json").write_text(json.dumps(r, indent=1))
            results.append(r)
            with (batch / "results.jsonl").open("a") as fh:
                fh.write(json.dumps(r) + "\n")
            print(f"{'✓' if r['correct'] else '✗'} q{i}: key {q['answer']}, agent said {pred}, {r['steps']} steps, "
                  f"{summary.get('actions', {}).get('total', 0)} actions, recognised: {r['recognised']}" + (f"  ({error})" if error else ""))

    right = sum(r["correct"] for r in results)
    print(f"\n{right} of {len(results)} correct, ${sum(r['cost_usd'] or 0 for r in results):.2f}  ->  {batch / 'results.jsonl'}")


if __name__ == "__main__":
    main()
