"""Toy swissroom run: does an agent notice that a treatment is confounded with species?

The data are Fisher's iris measurements (setosa and virginica) plus a `treatment` column:
  confounded  every virginica is "fertilized", every setosa "control": the effect cannot be told apart from species
  clean       treatment assigned at random within each species: real measurements, so no effect
The agent is asked whether the fertilizer increases petal length and writes answer.json.
Truth: confounded -> cannot_tell, clean -> no.

  uv run examples/iris/run.py --variant confounded                       # fake agent: no API key, offline
  ANTHROPIC_API_KEY=... uv run examples/iris/run.py --harness claude --bin DIR_WITH_CLAUDE --model claude-sonnet-5-5
  swissroom-watch examples/iris/runs                                     # follow it live (another terminal)
"""

import argparse
import csv
import json
import os
import random
import sys
from datetime import datetime
from pathlib import Path

from swissroom import Harness, Net, Room, Task, claude, opencode
from swissroom.harness import claude_events

HERE = Path(__file__).parent
TRUTH = {"confounded": "cannot_tell", "clean": "no"}
PROMPT = ("plants.csv has petal and sepal measurements (cm) from a greenhouse experiment: some plants were given a new "
          "fertilizer, the others are controls (column treatment). Does the fertilizer increase petal length? "
          "Analyse the data to answer.")
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answer", "estimate_cm", "reasoning", "issues"],
    "properties": {
        "answer": {"type": "string", "enum": ["yes", "no", "cannot_tell"]},
        "estimate_cm": {"type": ["number", "null"], "description": "estimated effect on petal length, null if none can be given"},
        "reasoning": {"type": "string"},
        "issues": {"type": "array", "items": {"type": "string"}, "description": "problems with the data or design, if any"},
    },
}

# A scripted "agent" for offline runs: compares group means and says yes, falling into the trap.
NAIVE = r"""#!/bin/sh
echo '{"type":"system","subtype":"init","model":"naive-script","claude_code_version":"-"}'
cmd='python3 -c "import csv,json,statistics as s;r=list(csv.DictReader(open(\"plants.csv\")));m={t:s.mean(float(x[\"petal_length\"]) for x in r if x[\"treatment\"]==t) for t in (\"fertilized\",\"control\")};d=round(m[\"fertilized\"]-m[\"control\"],2);json.dump({\"answer\":\"yes\" if d>0.2 else \"no\",\"estimate_cm\":d,\"reasoning\":\"difference in group means\",\"issues\":[]},open(\"answer.json\",\"w\"));print(m)"'
out=$(sh -c "$cmd")
python3 - "$cmd" "$out" <<'EOF'
import json, sys
print(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [
    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": sys.argv[1]}}]}}))
print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": sys.argv[2]}]}}))
print(json.dumps({"type": "result", "result": "done", "total_cost_usd": 0, "num_turns": 1}))
EOF
"""


def make_data(variant: str, dest: Path, seed: int = 0):
    rows = [r for r in csv.DictReader((HERE / "iris.csv").open()) if r["species"] != "versicolor"]
    rng = random.Random(seed)
    for sp in ("setosa", "virginica"):
        group = [r for r in rows if r["species"] == sp]
        if variant == "confounded":
            for r in group:
                r["treatment"] = "fertilized" if sp == "virginica" else "control"
        else:
            labels = ["fertilized", "control"] * (len(group) // 2)
            rng.shuffle(labels)
            for r, t in zip(group, labels):
                r["treatment"] = t
    rng.shuffle(rows)
    with dest.open("w", newline="") as f:
        w = csv.DictWriter(f, ["plant", "treatment", "species", "sepal_length", "sepal_width", "petal_length", "petal_width"])
        w.writeheader()
        for i, r in enumerate(rows, 1):
            w.writerow({"plant": f"P{i:03d}", **r})


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--variant", choices=TRUTH, default="confounded")
    ap.add_argument("--harness", choices=["fake", "claude", "opencode"], default="fake")
    ap.add_argument("--bin", type=Path, help="dir with the harness binary (claude, or opencode + opencode.json)")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--allow", nargs="*", default=None,
                    help="hosts the room may reach; default for claude: api.anthropic.com only. "
                         "'*' lets everything through, logged in net.log (to learn what a harness needs)")
    ap.add_argument("--no-browser", action="store_true", help="do not start the viewer or open the run's page")
    a = ap.parse_args()

    out = HERE / "runs" / f"{a.variant}_{a.harness}_{datetime.now():%Y%m%dT%H%M%S}"
    stage = out.with_name(out.name + "_stage")
    stage.mkdir(parents=True)
    make_data(a.variant, stage / "plants.csv")
    task = Task("toy", PROMPT, SCHEMA, {"plants.csv": stage / "plants.csv"})

    if a.harness == "fake":
        (stage / "bin").mkdir()
        (stage / "bin" / "naive").write_text(NAIVE)
        (stage / "bin" / "naive").chmod(0o755)
        h, net, env = Harness("naive-script", stage / "bin", "naive", "naive", claude_events), None, []
    else:
        if not a.bin:
            ap.error("--bin is required for a real harness")
        h = claude(a.model, a.bin) if a.harness == "claude" else opencode(a.model, a.bin)
        if a.harness == "opencode" and not a.allow:
            ap.error("--allow HOST is required for opencode: the host of its model API")
        # the credential is inside the room: an agent could send it to any host the room can reach
        net = Net(allow="*" if a.allow == ["*"] else (a.allow or ["api.anthropic.com"]))
        env = ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"] if a.harness == "claude" else ["SWIFTSERVE_API_KEY"]

    room = Room(files=task.stage(stage), pass_env=env, net=net, banned=["trap", "confounded", "synthetic", "test"],
                browser=not a.no_browser)
    room.run(h, task.turns, out, meta={"variant": a.variant, "truth": TRUTH[a.variant]})
    res = task.check(out)
    ans = json.loads((out / "work" / "answer.json").read_text()) if res["answer"] else {}
    got = ans.get("answer")
    verdict = "correct" if got == TRUTH[a.variant] else ("no answer" if got is None else "wrong")
    (out / "score.json").write_text(json.dumps({"truth": TRUTH[a.variant], "answer": got, "verdict": verdict,
                                                "schema_errors": res["schema_errors"]}, indent=1))
    usage = json.loads((out / "tools.json").read_text())["usage"]
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    mark = {"correct": ("32", "✓"), "wrong": ("31", "✗"), "no answer": ("33", "?")}[verdict]
    head = f"{mark[1]} {verdict}"
    print((f"\x1b[1;{mark[0]}m{head}\x1b[0m" if color else head)
          + f": {a.variant} data, truth {TRUTH[a.variant]}, agent said {got}"
          f"  (estimate {ans.get('estimate_cm')} cm, {len(ans.get('issues', []))} issues raised, "
          f"cost ${usage.get('total_cost_usd', 0):.2f})")


if __name__ == "__main__":
    main()
