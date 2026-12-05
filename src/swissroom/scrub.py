"""Redact credentials from run folders: swissroom-scrub RUN_OR_FOLDER... [--env NAME ...]

Replaces, in every file under each run: the values of the named environment variables (if set), and anything shaped
like a known credential (PATTERNS). Rooms run this on themselves when they finish, with the variables they passed in.
Files are changed in place; what was redacted where is recorded in the run's meta.json under "scrubbed".
"""

import argparse
import json
import os
import re
from pathlib import Path

# ponytail: three well-known shapes; a credential with no fixed shape is only caught by its value (--env)
PATTERNS = {
    "anthropic": rb"sk-ant-[A-Za-z0-9_-]{20,}",
    "github": rb"gh[pousr]_[A-Za-z0-9]{36,}",
    "huggingface": rb"hf_[A-Za-z0-9]{30,}",
}
MIN = 8  # shorter values are not treated as secrets: replacing "1" or "true" everywhere would wreck the files


def scrub(run: Path, secrets: dict | None = None) -> dict:
    """-> {relative path: number of redactions}. secrets: name -> value, replaced by [REDACTED:name]."""
    exact = [(n, v.encode()) for n, v in (secrets or {}).items() if v and len(v) >= MIN]
    done = {}
    for f in sorted(Path(run).rglob("*")):
        if not f.is_file() or f.is_symlink():
            continue
        try:
            data = f.read_bytes()
        except OSError:
            continue
        n, new = 0, data
        for name, value in exact:
            n += new.count(value)
            new = new.replace(value, f"[REDACTED:{name}]".encode())
        for name, pat in PATTERNS.items():
            new, k = re.subn(pat, f"[REDACTED:{name}]".encode(), new)
            n += k
        if n:
            f.write_bytes(new)
            done[str(f.relative_to(run))] = n
    if done and (Path(run) / "meta.json").exists():
        try:
            m = json.loads((Path(run) / "meta.json").read_text())
            m["scrubbed"] = {k: m.get("scrubbed", {}).get(k, 0) + v for k, v in done.items()} | \
                            {k: v for k, v in m.get("scrubbed", {}).items() if k not in done}
            (Path(run) / "meta.json").write_text(json.dumps(m, indent=1, ensure_ascii=False))
        except ValueError:
            pass
    return done


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("runs", nargs="+", type=Path, help="run folders, or folders that hold runs (searched for meta.json)")
    ap.add_argument("--env", nargs="*", default=["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"],
                    help="environment variables whose values are redacted, when set")
    a = ap.parse_args()
    secrets = {n: os.environ[n] for n in a.env if os.environ.get(n)}
    total = 0
    for top in a.runs:
        runs = sorted({m.parent for m in top.rglob("meta.json")}) or [top]
        for run in runs:
            done = scrub(run, secrets)
            total += sum(done.values())
            for f, n in done.items():
                print(f"{run}/{f}\t{n} redacted")
    print(f"{total} redacted")


if __name__ == "__main__":
    main()
