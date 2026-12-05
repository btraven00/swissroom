"""
Evidence of what an agent did in one room run: the tools it used and every script it ran.

usage: swissroom-evidence runs/<run> [runs/<run> ...]
Writes <run>/tools.json, collects every script the agent used into <run>/scripts/, and prints one TSV row per (run, kind, name, count) for aggregation.

Sources (harness-agnostic):
  trace.log  strace execve/openat recorded outside the sandbox -> programs run, install commands,
             Python packages imported (site-packages files opened), R packages loaded (library/<pkg>/ opened)
  work/      the agent's own code (*.py, *.R, *.Rmd, *.ipynb, *.sh) plus inline code from `python -c` / `Rscript -e`
             -> imports, library() calls, qualified function calls (sc.tl.leiden, DESeq2::DESeq)
  session.log  the harness's own event stream (Claude Code `--output-format stream-json --verbose`, opencode
             `run --format json`; harness/claude-run and harness-opencode/opencode-run set these) -> harness tool calls,
             the shell commands the agent issued, token usage and cost, summed over turns
Everything under /opt/harness (the harness) and /opt/swissroom (runner, bridge) is dropped.
"""

import argparse
import json
import re
import shutil
import sys
from collections import Counter
from pathlib import Path

from swissroom.harness import parse_session

EXECVE = re.compile(r'execve\("([^"]+)", \[(.*?)\](?:, 0x[0-9a-f]+|, \[)')
OPENAT = re.compile(r'openat\([^,]+, "([^"]+)", [^)]*\) = \d+')
ARG = re.compile(r'"((?:[^"\\]|\\.)*)"')
PY_PKG = re.compile(r"/site-packages/([A-Za-z0-9_]+)")
R_PKG = re.compile(r"/library/([A-Za-z0-9.]+)/")
INSTALLERS = {"pixi", "pip", "pip3", "uv", "conda", "mamba", "micromamba", "apt", "apt-get", "npm", "cargo",
              "curl", "wget", "git", "R", "Rscript"}
INSTALL_WORDS = {"install", "add", "init", "global", "clone", "sync", "exec", "x", "BiocManager::install",
                 "install.packages"}

# statements start a line or follow ; or a quote (python -c "import a; from b import c")
PY_FROM = re.compile(r"(?:^|[;\"'])\s*from\s+([\w.]+)\s+import\s+([\w*, ()]+?)\s*(?=$|[;\"'#])", re.M)
PY_IMPORT = re.compile(r"(?:^|[;\"'])\s*import\s+([\w., ]+?)\s*(?=$|[;\"'#])", re.M)
R_LIB = re.compile(r"\b(?:library|require|requireNamespace)\(\s*['\"]?([\w.]+)")
R_NS = re.compile(r"\b([A-Za-z][\w.]*)::+([\w.]+)\s*\(")
DOTTED = re.compile(r"(?<![\w.])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\(")  # sc.tl.leiden( and bare log1p(
OURS = ("/opt/harness", "/opt/swissroom")  # the harness and swissroom's own helpers, not the agent
CODE_EXT = {".py", ".R", ".r", ".Rmd", ".qmd", ".sh", ".ipynb"}


def unescape(s: str) -> str:
    return s.encode().decode("unicode_escape", errors="replace")


def from_trace(path: Path):
    progs, installs, py, r, inline = Counter(), [], Counter(), Counter(), []
    if not path.exists():
        return progs, installs, py, r, inline
    for line in path.read_text(errors="replace").splitlines():
        if "= -1" in line:
            continue  # failed exec/open (PATH search, missing files)
        if m := EXECVE.search(line):
            exe, argv = m.group(1), [unescape(a) for a in ARG.findall(m.group(2))]
            if exe.startswith(OURS + ("/usr/lib/R/bin/",)) or exe == "/usr/bin/bwrap" \
                    or (len(argv) > 1 and argv[1].startswith(OURS)) or "/opt/swissroom/" in " ".join(argv[1:3]):
                continue  # harness, swissroom's runner and bridge, sandbox launcher, R's wrapper chain
            name = Path(exe).name
            progs[name] += 1
            if name in INSTALLERS or (name.startswith("python") and argv[1:3] == ["-m", "pip"]):
                joined = " ".join(argv[1:])
                if INSTALL_WORDS & set(argv[1:]) or name in {"curl", "wget"} \
                        or any(w in joined for w in ("install.packages", "BiocManager::install", "remotes::install")):
                    installs.append(" ".join(argv)[:500])
            for flag in ("-c", "-e"):  # python -c CODE, Rscript -e CODE (shell -c is in the transcript already)
                if (name.startswith("python") or name in ("R", "Rscript")) and flag in argv[1:-1]:
                    inline.append(argv[argv.index(flag) + 1])
        elif m := OPENAT.search(line):
            f = m.group(1)
            if f.startswith(OURS):
                continue
            if p := PY_PKG.search(f):
                py[p.group(1)] += 1
            elif p := R_PKG.search(f):
                r[p.group(1)] += 1
    return progs, installs, py, r, inline


SKIP_DIRS = {".pixi", ".cache", "site-packages", "node_modules", ".venv", "venv", ".git", "dist-packages"}


def code_files(run: Path):
    """Code files the agent wrote anywhere it could write: work/, tmp/ (= /tmp), home/ (= $HOME); envs skipped."""
    for root in ("work", "tmp", "home"):
        for f in sorted((run / root).rglob("*")):
            if f.suffix in CODE_EXT and f.is_file() and not SKIP_DIRS & set(f.parts):
                yield f


def collect_scripts(run: Path, inline: list, shell_commands: list) -> int:
    """Copy all scripts into run/scripts/: files by origin path, plus inline code and every shell command in order."""
    out = run / "scripts"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir()
    n = 0
    for f in code_files(run):
        dest = out / "files" / f.relative_to(run)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dest)
        n += 1
    for i, code in enumerate(inline, 1):
        (out / f"inline_{i:03d}.txt").write_text(code)  # python -c / Rscript -e, in execution order
    for i, cmd in enumerate(shell_commands, 1):
        (out / f"command_{i:03d}.sh").write_text(cmd + "\n")  # includes heredoc scripts piped to python/R
    return n + len(inline) + len(shell_commands)


def code_texts(run: Path, inline: list):
    texts = list(inline)
    for f in code_files(run):
        t = f.read_text(errors="replace")
        if f.suffix == ".ipynb":
            try:
                t = "\n".join("".join(c["source"]) for c in json.loads(t)["cells"] if c["cell_type"] == "code")
            except (ValueError, KeyError):
                pass
        texts.append(t)
    return texts


def from_code(texts: list):
    imports, calls = Counter(), Counter()
    for t in texts:
        aliases = {}
        for frm, names in PY_FROM.findall(t):
            imports[frm.split(".")[0]] += 1
            for part in names.strip("()").split(","):
                n, _, alias = part.strip().partition(" as ")
                if n:
                    aliases[alias.strip() or n] = f"{frm}.{n}"
        for mods in PY_IMPORT.findall(t):
            for part in mods.split(","):  # import a as x, b.c, d
                mod, _, alias = part.strip().partition(" as ")
                if mod:
                    imports[mod.split(".")[0]] += 1
                    aliases[alias.strip() or mod.split(".")[0]] = mod if alias else mod.split(".")[0]
        for pkg in R_LIB.findall(t):
            imports[pkg] += 1
        for pkg, fn in R_NS.findall(t):
            calls[f"{pkg}::{fn}"] += 1
        for dotted in DOTTED.findall(t):
            root = dotted.split(".")[0]
            if root in aliases:  # only calls into imported modules, not obj.method()
                calls[aliases[root] + dotted[len(root):]] += 1
    return imports, calls


def summarise(run: Path) -> dict:
    progs, installs, py, r, inline = from_trace(run / "trace.log")
    harness_tools, shell_commands, usage = parse_session(run / "session.log")
    # inline code usually also appears inside a shell command: count each piece of code once
    inline_only = [c for c in inline if not any(c in cmd for cmd in shell_commands)]
    imports, calls = from_code(code_texts(run, inline_only + shell_commands))
    n_scripts = collect_scripts(run, inline, shell_commands)
    out = {
        "harness_tools": dict(harness_tools.most_common()),
        "shell_commands": shell_commands,
        "usage": usage,
        "n_scripts_collected": n_scripts,
        "programs": dict(progs.most_common()),
        "install_commands": installs,
        "python_packages_loaded": dict(py.most_common()),
        "r_packages_loaded": dict(r.most_common()),
        "imports_in_code": dict(imports.most_common()),
        "calls_in_code": dict(calls.most_common()),
    }
    (run / "tools.json").write_text(json.dumps(out, indent=1))
    return out


def main():
    ap = argparse.ArgumentParser(description="Rebuild tools.json and scripts/ for runs; print one TSV row per (run, kind, name, count).")
    ap.add_argument("runs", nargs="+", type=Path, help="run folders")
    a = ap.parse_args()
    for bad in (r for r in a.runs if not r.is_dir()):
        ap.error(f"not a run folder: {bad}")
    print("run\tkind\tname\tcount")
    for run in a.runs:
        for kind, items in summarise(run).items():
            if kind in ("shell_commands", "usage", "n_scripts_collected"):
                continue  # in tools.json; not count-like
            pairs = Counter(items).items() if isinstance(items, list) else items.items()
            for name, n in pairs:
                print(f"{run.name}\t{kind}\t{name}\t{n}")


if __name__ == "__main__":
    main()
