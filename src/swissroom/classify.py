"""Classify a run as it happens: the harness's event stream becomes units, each action tagged.

Units (one JSON object per line in units.jsonl; a unit that changes is appended again, the last line per id wins):
  prompt   what the agent was given for a turn
  message  what the agent said
  action   one tool call and its result: tool, kind, what it ran (programs, code snippets with language and
           libraries), scripts it wrote or ran, status (running | ok | failed | suspect) and, when not ok, an error
           category with the line that decided it
  result   the end of a turn: steps, cost, duration
  note     harness output that is not an event (usually an error)

Rules only: instant and the same every time. The error categories are provisional (TAXONOMY) until a real taxonomy
of failures exists. summary.json adds tools, programs, languages, libraries with the versions actually loaded
(read from the package metadata in the folders the trace shows were opened), and scripts.

  swissroom-classify runs/*      # rebuild units.jsonl and summary.json; one TSV row per run
"""

import argparse
import hashlib
import json
import re
import shlex
import sys
from collections import Counter
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from swissroom import evidence

TAXONOMY = "provisional-0"
# first match wins; searched in the output of a failed or suspect action
RULES = [
    ("missing-package", r"ModuleNotFoundError|No module named|there is no package called|command not found|: not found$|cannot find package"),
    ("wrong-api", r"has no attribute|unexpected keyword argument|got an unexpected|could not find function|unused argument|missing \d+ required positional|is not an exported object"),
    ("install-failed", r"Could not find a version|No matching distribution|ResolvePackageNotFound|failed to solve|had non-zero exit status|externally-managed-environment|Failed to build|unsat"),
    ("network", r"Could not resolve host|Connection refused|Network is unreachable|Temporary failure in name resolution|ProxyError|403 Forbidden|Tunnel connection failed|ECONNRESET"),
    ("timeout", r"timed out|Timeout|TimeoutError|exit code 124"),
    ("out-of-memory", r"MemoryError|Killed|cannot allocate|Out of memory"),
    ("permission", r"Permission denied|Read-only file system|Operation not permitted"),
    ("file-not-found", r"No such file or directory|FileNotFoundError|cannot open file|does not exist"),
    ("syntax", r"SyntaxError|IndentationError|unexpected symbol|unexpected token|parse error|unexpected end of input"),
    ("data-error", r"KeyError|ValueError|IndexError|TypeError|subscript out of bounds|object '.*' not found|non-numeric argument"),
]
RULES = [(c, re.compile(p, re.M)) for c, p in RULES]
# an action that exited 0 but printed one of these is "suspect" (errors hidden by `|| true`, `2>&1 | tail`, try/except)
SUSPECT = re.compile(r"Traceback \(most recent call last\)|^Error in |^Error: |command not found|ModuleNotFoundError", re.M)

KINDS = {"bash": "shell", "shell": "shell", "write": "write", "edit": "edit", "multiedit": "edit", "notebookedit": "edit",
         "patch": "edit", "read": "read", "glob": "search", "grep": "search", "list": "search", "ls": "search",
         "webfetch": "web", "websearch": "web", "task": "agent", "agent": "agent", "todowrite": "plan"}
LANG = {".py": "python", ".ipynb": "python", ".R": "R", ".r": "R", ".Rmd": "R", ".qmd": "R", ".sh": "shell",
        ".bash": "shell", ".jl": "julia", ".js": "javascript", ".pl": "perl"}
RUNNERS = {"python": "python", "python3": "python", "Rscript": "R", "R": "R", "bash": "shell", "sh": "shell",
           "zsh": "shell", "node": "javascript", "julia": "julia", "perl": "perl"}
WRAPPERS = {"timeout", "time", "nohup", "sudo", "env", "nice", "stdbuf", "xargs", "exec"}
HEREDOC = re.compile(r"^(?P<head>[^\n]*?)<<-?\s*(['\"]?)(?P<tag>\w+)\2(?P<tail>[^\n]*)\n(?P<body>.*?)\n[ \t]*(?P=tag)[ \t]*$", re.M | re.S)
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\r")
MAX_OUT, MAX_CODE = 6000, 40000


def runner(prog: str):
    """python3.12 -> python; None if prog does not run code in a language we name."""
    return RUNNERS.get(re.sub(r"[\d.]+$", "", prog)) or RUNNERS.get(prog)


def snippet(how: str, code: str, language, path=None) -> dict:
    imports, calls = evidence.from_code([code]) if language in ("python", "R") else (Counter(), Counter())
    s = {"how": how, "language": language, "code": code[:MAX_CODE], "lines": code.count("\n") + 1,
         "libraries": sorted(imports), "calls": [c for c, _ in calls.most_common(12)]}
    if path:
        s["path"] = path
    return s


def outside_quotes(cmd: str, fn) -> str:
    """Apply fn to the parts of a shell command that are not inside quotes; quoted text (code given to
    python -c, say) passes through untouched."""
    out, buf, i = [], [], 0
    while i < len(cmd):
        ch = cmd[i]
        if ch == "\\" and i + 1 < len(cmd):  # an escaped character is never a quote
            buf.append(cmd[i:i + 2])
            i += 2
        elif ch in "'\"":
            j = i + 1
            while j < len(cmd) and cmd[j] != ch:
                j += 2 if cmd[j] == "\\" and ch == '"' else 1
            out += [fn("".join(buf)), cmd[i:j + 1]]
            buf, i = [], j + 1
        else:
            buf.append(ch)
            i += 1
    return "".join(out) + fn("".join(buf))


def plain_shell(text: str) -> str:
    """Unquoted shell text without what is not a command: redirections dropped, line ends made separators."""
    text = text.replace("\\\n", " ")  # \<newline> continues the line
    text = re.sub(r"\d*(?:>>?|<)&?\s*(?:\d+|[^\s;&|()<>'\"]+)?", " ", text)  # 2>&1, > file, < file
    return text.replace("\n", " ; ")


def analyse_shell(cmd: str) -> dict:
    """Programs the command starts, code it runs inline, scripts it writes or runs. Heuristic, not a shell parser."""
    programs, snippets, wrote, ran = [], [], [], []

    def heredoc(m):
        head, body = m["head"] + m["tail"], m["body"]
        target = re.search(r"(?:>+|\btee(?:\s+-a)?)\s*([^\s;&|<>]+)", head)
        run = re.search(r"(?:^|[|;&(\s])(python[\d.]*|Rscript|R|bash|sh|node|julia|perl)\b(?![^|;&]*>)", head)
        if target and re.search(r"\b(cat|tee)\b", head):
            wrote.append(target[1])
            snippets.append(snippet("written", body, LANG.get(Path(target[1]).suffix), target[1]))
        elif run:
            snippets.append(snippet("heredoc", body, runner(run[1])))
        return head  # keep the command line, drop the body, so the tokenizer below sees plain shell

    flat = HEREDOC.sub(heredoc, cmd)
    def redirected(text):  # echo … > run.sh
        wrote.extend(m[1] for m in re.finditer(r"(?<![<>&\d])>>?\s*([^\s;&|()<>]+)", text) if Path(m[1]).suffix in LANG)
        return plain_shell(text)

    flat = outside_quotes(flat, redirected)
    try:
        lex = shlex.shlex(flat, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:  # unbalanced quotes: fall back to a crude split
        tokens = re.split(r"\s+", flat)
    seg = []
    for tok in tokens + [";"]:
        if not re.fullmatch(r"[;&|()]+", tok):
            seg.append(tok)
            continue
        while seg and (re.match(r"^\w+=", seg[0]) or seg[0] in WRAPPERS or re.fullmatch(r"[\d.]+[smh]?|-\S+", seg[0])):
            seg = seg[1:]  # VAR=x, timeout 60, sudo -E …
        if seg:
            prog, args = Path(seg[0]).name, seg[1:]
            lang = runner(prog)
            if prog not in ("cd", "export", "set", "source", ".", "true", "false", "then", "do", "fi", "done", "else"):
                programs.append(prog)
            if lang:
                flag = {"python": "-c", "R": "-e", "shell": "-c", "javascript": "-e", "julia": "-e", "perl": "-e"}[lang]
                inline = [args[i + 1] for i, a in enumerate(args[:-1]) if a == flag]
                for code in inline:
                    snippets.append(snippet("inline", code, lang))
                if "-m" in args[:-1] and lang == "python":
                    programs.append(args[args.index("-m") + 1])  # python -m pip -> pip
                elif not inline:
                    script = next((a for a in args if not a.startswith("-")), None)
                    if script and (Path(script).suffix in LANG or prog != "R"):
                        ran.append(script)
            elif Path(seg[0]).suffix in LANG or seg[0].startswith("./"):
                ran.append(seg[0])
        seg = []
    return {"programs": programs, "snippets": snippets, "wrote": list(dict.fromkeys(wrote)), "ran": ran}


def provenance() -> dict:
    """What produced the tags: needed to compare runs classified at different times."""
    try:
        v = version("swissroom")
    except PackageNotFoundError:
        v = None
    return {"kind": "rules", "taxonomy": TAXONOMY, "swissroom": v,
            "rules_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}  # this file: rules and parsing


def classify_output(failed: bool, kind: str, output: str):
    """-> (status, error category or None, the line that decided it or None, the rule's pattern or None)"""
    if not failed and not (kind == "shell" and SUSPECT.search(output)):
        return "ok", None, None, None
    for cat, pat in RULES:
        if m := pat.search(output):
            start = output.rfind("\n", 0, m.start()) + 1
            end = output.find("\n", m.end())
            return ("failed" if failed else "suspect"), cat, output[start: end if end != -1 else None].strip()[:300], pat.pattern
    lines = output.strip().splitlines() or [""]
    signal = next((l for l in lines if re.search(r"\b[Ee]rror\b|Traceback", l)), lines[-1])  # the error line, not "Execution halted"
    return ("failed" if failed else "suspect"), "other", signal.strip()[:300], None


def text_of(content) -> str:
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict))
    return "" if content is None else str(content)


class Classifier:
    """poll() reads what was appended to session.log and returns the new and changed units."""

    def __init__(self, run: Path, write: bool = True):
        self.run, self.write = Path(run), write
        self.pos, self.rest = 0, ""
        self.units, self.turn, self.cost = {}, 0, 0.0
        self.harness = {}
        try:
            m = json.loads((self.run / "meta.json").read_text())
            self.turns = m.get("turns") or [t for t in (m.get("prompt"), m.get("followup")) if t]
        except (OSError, ValueError):
            self.turns = []
        if write:
            (self.run / "units.jsonl").write_text("")

    # ---- reading ----

    def lines(self) -> list:
        f = self.run / "session.log"
        if not f.exists():
            return []
        with f.open(errors="replace") as fh:
            fh.seek(self.pos)
            data = fh.read()
            self.pos = fh.tell()
        *full, self.rest = (self.rest + data).split("\n")
        return full

    def poll(self) -> list:
        changed = {}
        for raw in self.lines():
            text = ANSI.sub("", raw).strip()
            if not text or text.startswith(("Script started", "Script done")):
                continue
            try:
                ev = json.loads(text)
            except ValueError:
                ev = None
            for u in (self.event(ev) if isinstance(ev, dict) else [self.unit("note", f"note{len(self.units)}", text=text[:2000])]):
                changed[u["id"]] = u
        if self.write and changed:
            with (self.run / "units.jsonl").open("a") as f:
                for u in changed.values():
                    f.write(json.dumps(u, ensure_ascii=False) + "\n")
        return list(changed.values())

    def unit(self, type_: str, id_: str, **fields) -> dict:
        u = self.units.get(id_) or {"n": len(self.units) + 1, "id": id_, "type": type_, "turn": self.turn}
        u.update(fields)
        self.units[id_] = u
        return u

    def start_turn(self):
        self.turn += 1
        text = self.turns[self.turn - 1] if self.turn <= len(self.turns) else None
        return [self.unit("prompt", f"prompt{self.turn}", text=text)] if text else []

    # ---- events ----

    def event(self, e: dict):
        t, out = e.get("type"), []
        if t == "system" and e.get("subtype") == "init":  # Claude Code: one per turn
            self.harness = {"name": "Claude Code", "version": e.get("claude_code_version"), "model": e.get("model")}
            out += self.start_turn()
        elif self.turn == 0:  # ponytail: opencode has no turn marker, so its later turns are not split
            out += self.start_turn()
        if t == "assistant":
            for i, b in enumerate(e.get("message", {}).get("content", [])):
                if b.get("type") == "text" and b.get("text", "").strip():
                    out.append(self.unit("message", f"{e['message'].get('id')}:{i}", text=b["text"].strip()))
                elif b.get("type") == "tool_use":
                    out.append(self.action(b.get("id") or f"tool{len(self.units)}", b.get("name"), b.get("input") or {}))
        elif t == "user":
            content = e.get("message", {}).get("content")
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in self.units:
                    out.append(self.finish(b["tool_use_id"], bool(b.get("is_error")), text_of(b.get("content"))))
        elif t == "result":
            self.cost += e.get("total_cost_usd") or 0
            out.append(self.unit("result", f"result{self.turn}", steps=e.get("num_turns"), cost=e.get("total_cost_usd"),
                                 seconds=round((e.get("duration_ms") or 0) / 1000), is_error=bool(e.get("is_error")),
                                 text=(e.get("result") or "")[:2000]))
        elif t == "text" and e.get("part"):  # opencode
            self.harness.setdefault("name", "opencode")
            if e["part"].get("text", "").strip():
                out.append(self.unit("message", e["part"].get("id") or f"text{len(self.units)}", text=e["part"]["text"].strip()))
        elif t == "tool_use" and e.get("part"):
            self.harness.setdefault("name", "opencode")
            p, st = e["part"], e["part"].get("state", {})
            id_ = p.get("id") or p.get("partID") or f"tool{len(self.units)}"
            out.append(self.action(id_, p.get("tool"), st.get("input") or {}))
            if st.get("status") in ("completed", "error"):
                out.append(self.finish(id_, st["status"] == "error", text_of(st.get("output")) or str(st.get("error") or "")))
        elif t == "step_finish" and e.get("part"):
            self.cost += e["part"].get("cost") or 0
        elif t == "retry":
            out.append(self.unit("note", f"note{len(self.units)}", text="retry: " + str((e.get("error") or {}).get("message", ""))[:500]))
        return out

    def action(self, id_: str, tool: str, inp: dict) -> dict:
        kind = KINDS.get(str(tool).lower(), "other")
        f = {"tool": tool, "kind": kind, "status": "running", "programs": [], "snippets": [], "wrote": [], "ran": []}
        path = inp.get("file_path") or inp.get("filePath") or inp.get("path") or inp.get("notebook_path")
        if kind == "shell":
            f["command"] = inp.get("command", "")
            f.update(analyse_shell(f["command"]))
        elif kind == "write" and path:
            f["path"], f["wrote"] = path, [path]
            f["snippets"] = [snippet("written", str(inp.get("content", "")), LANG.get(Path(path).suffix), path)]
        elif kind == "edit" and path:
            f["path"], f["edited"] = path, [path]
            new = inp.get("new_string") or inp.get("newString") or inp.get("new_source")
            if new:
                f["snippets"] = [snippet("edit", str(new), LANG.get(Path(path).suffix), path)]
        else:
            f["input"] = next((str(inp[k]) for k in ("file_path", "filePath", "path", "pattern", "url", "query", "description", "prompt") if inp.get(k)), "")[:500]
            if path:
                f["path"] = path
        return self.unit("action", id_, **f)

    def finish(self, id_: str, failed: bool, output: str) -> dict:
        u = self.units[id_]
        status, error, signal, rule = classify_output(failed, u.get("kind"), output)
        lines = output.count("\n") + 1 if output else 0
        if len(output) > MAX_OUT:  # keep the start and the end: errors are at the end
            output = output[: MAX_OUT // 3] + f"\n… ({lines} lines) …\n" + output[-2 * MAX_OUT // 3:]
        return self.unit("action", id_, status=status, error=error, signal=signal, rule=rule, output=output, output_lines=lines)

    # ---- summary ----

    def summary(self, versions: bool = True) -> dict:
        """versions: read the trace (can be tens of MB) to find which package folders were loaded."""
        actions = [u for u in self.units.values() if u["type"] == "action"]
        langs, libs, scripts = {}, {}, {}
        for u in actions:
            for s in u["snippets"]:
                if s["language"]:
                    L = langs.setdefault(s["language"], {"snippets": 0, "lines": 0})
                    L["snippets"] += 1
                    L["lines"] += s["lines"]
                for lib in s["libraries"]:
                    libs.setdefault((s["language"], lib), {"name": lib, "language": s["language"], "uses": 0})["uses"] += 1
                if s.get("path") and s["how"] == "written" and s["language"]:
                    scripts[s["path"]] = {"path": s["path"], "language": s["language"], "lines": s["lines"],
                                          "written_in": u["n"], "ran_in": []}
            for p in u["wrote"]:
                if Path(p).suffix in LANG:
                    scripts.setdefault(p, {"path": p, "language": LANG[Path(p).suffix], "lines": None,
                                           "written_in": u["n"], "ran_in": []})
        for u in actions:
            for p in u["ran"]:
                for key in scripts:
                    if Path(key).name == Path(p).name:
                        scripts[key]["ran_in"].append(u["n"])
                        langs.setdefault(scripts[key]["language"] or "?", {"snippets": 0, "lines": 0})
        loaded = loaded_versions(self.run) if versions else {}
        for (lang, name), lib in libs.items():
            lib.update(loaded.get((lang, name), {}))
        for lang, L in langs.items():
            if v := loaded.get((lang, None)):
                L.update(v)
        by = Counter(u["status"] for u in actions)
        return {
            "taxonomy": TAXONOMY, "classifier": provenance(), "harness": self.harness, "cost_usd": round(self.cost, 4),
            "actions": {"total": len(actions), **{k: by.get(k, 0) for k in ("ok", "failed", "suspect", "running")},
                        "errors": dict(Counter(u["error"] for u in actions if u.get("error")).most_common())},
            "tools": dict(Counter(u["tool"] for u in actions).most_common()),
            "programs": dict(Counter(p for u in actions for p in u["programs"]).most_common()),
            "languages": langs,
            "libraries": sorted(libs.values(), key=lambda x: (-x["uses"], x["name"])),
            "scripts": list(scripts.values()),
        }

    def finish_run(self) -> dict:
        self.poll()
        s = self.summary()
        s["classifier"]["classified"] = datetime.now().astimezone().isoformat(timespec="seconds")
        if self.write:
            (self.run / "summary.json").write_text(json.dumps(s, indent=1, ensure_ascii=False))
        return s


# ---- versions: which packages were really loaded, and from where ----

SP = re.compile(r'openat\([^,]+, "([^"]*?/(?:site|dist)-packages)/([A-Za-z0-9_]+)[/."][^)]*\) = \d')
# R opens <lib>/<pkg>/R/<pkg>.rdb when it loads a package, wherever the library folder is
RLIB = re.compile(r'openat\([^,]+, "([^"]*?)/([A-Za-z0-9.]+)/R/\2\.rdb"[^)]*\) = \d')


def host_path(run: Path, inside: str, ro: dict) -> Path:
    """Where a path inside the room lives on the host."""
    maps = [("/home/user/work", run / "work"), ("/home/user", run / "home"), ("/tmp", run / "tmp"),
            *((k, Path(v)) for k, v in ro.items())]
    for prefix, host in sorted(maps, key=lambda m: -len(m[0])):
        if inside == prefix or inside.startswith(prefix + "/"):
            return host / inside[len(prefix):].lstrip("/")
    return Path(inside)  # /usr and the rest are the host's own


def dist_versions(sp: Path) -> dict:
    """import name -> version, from the *.dist-info (or *.egg-info) folders of one site-packages."""
    out = {}
    for d in [*sp.glob("*.dist-info"), *sp.glob("*.egg-info")]:
        m = re.match(r"(.+?)-(\d[^-]*)", d.name.rsplit(".", 1)[0])  # name-1.2.3[-py3.12]
        if not m:
            continue
        name, version = m[1], m[2]
        tops = (d / "top_level.txt").read_text().split() if d.is_dir() and (d / "top_level.txt").exists() else []
        for top in tops or [name.replace("-", "_")]:
            out[top] = version
        out.setdefault(name.replace("-", "_").lower(), version)
    return out


def loaded_versions(run: Path) -> dict:
    """(language, library) -> {version, where}; (language, None) -> {version} for the language itself."""
    trace = run / "trace.log"
    if not trace.exists():
        return {}
    try:
        ro = json.loads((run / "meta.json").read_text()).get("ro", {})
    except (OSError, ValueError):
        ro = {}
    seen = set()
    with trace.open(errors="replace") as f:
        for line in f:
            if "-packages/" in line and (m := SP.search(line)):
                seen.add(("python", m[1], m[2]))
            elif ".rdb" in line and (m := RLIB.search(line)):
                seen.add(("R", m[1], m[2]))
    out, cache = {}, {}
    for lang, folder, name in sorted(seen):
        host = host_path(run, folder, ro)
        info = {"where": folder}
        if lang == "python":
            if host not in cache:
                cache[host] = dist_versions(host) if host.is_dir() else {}
            if v := cache[host].get(name) or cache[host].get(name.lower()):
                info["version"] = v
            if m := re.search(r"python(\d+\.\d+)", folder):
                out[("python", None)] = {"version": m[1]}
        else:
            desc = host / name / "DESCRIPTION"
            if desc.exists() and (m := re.search(r"^Version:\s*(\S+)", desc.read_text(errors="replace"), re.M)):
                info["version"] = m[1]
            if name == "base" and "version" in info:
                out[("R", None)] = {"version": info["version"]}
        out.setdefault((lang, name), info)
    for name in getattr(sys, "stdlib_module_names", ()):  # ponytail: this python's list, close enough for the room's
        out.setdefault(("python", name), {"where": "standard library"})
    return out


def main():
    ap = argparse.ArgumentParser(description="Rebuild units.jsonl and summary.json for runs; print one TSV row per run.")
    ap.add_argument("runs", nargs="+", type=Path, help="run folders")
    args = ap.parse_args()
    for bad in (r for r in args.runs if not r.is_dir()):
        ap.error(f"not a run folder: {bad}")
    print("run\tactions\tok\tfailed\tsuspect\terrors\tscripts\tlibraries")
    for arg in args.runs:
        s = Classifier(arg).finish_run()
        a = s["actions"]
        print(f"{Path(arg).name}\t{a['total']}\t{a['ok']}\t{a['failed']}\t{a['suspect']}\t"
              f"{','.join(f'{k}:{v}' for k, v in a['errors'].items())}\t{len(s['scripts'])}\t"
              f"{','.join(x['name'] + ('==' + x['version'] if x.get('version') else '') for x in s['libraries'])}")


if __name__ == "__main__":
    main()
