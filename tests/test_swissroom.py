"""Runs real rooms (bwrap, strace, script) with a fake harness: no API key or internet needed.
uv run --with pytest pytest -q"""

import http.server
import json
import os
import threading
import time
from pathlib import Path

import pytest

from swissroom import Harness, LeakError, Net, Room, audit, extract
from swissroom.harness import claude_events
from swissroom.tasks import bead_vocab, extract_schema, find_quote, undefined_terms

# Prints Claude Code-style events, runs the shell in $FAKE_SH, writes report.md.
FAKE = r"""#!/bin/sh
echo '{"type":"system","subtype":"init","model":"fake-1","claude_code_version":"0"}'
out=$(sh -c "$FAKE_SH" 2>&1)
printf "%s\n" "turn: $1" "$out" >> report.md  # $1: the turn as the harness receives it
python3 - "$FAKE_SH" <<'EOF'
import json, sys
print(json.dumps({"type": "assistant", "message": {"id": "m1", "content": [
    {"type": "tool_use", "name": "Bash", "input": {"command": sys.argv[1]}}]}}))
print(json.dumps({"type": "result", "usage": {"input_tokens": 3, "output_tokens": 2}, "total_cost_usd": 0.01, "num_turns": 1}))
EOF
"""


def fake(tmp: Path, sh: str) -> Harness:
    b = tmp / "bin"
    b.mkdir()
    (b / "fake").write_text(FAKE)
    (b / "fake").chmod(0o755)
    return Harness("fake", b, 'fake "$TURN"', 'fake "$TURN"', claude_events, env={"FAKE_SH": sh})


def test_room_isolation_and_evidence(tmp_path):
    (tmp_path / "data.txt").write_text("hello")
    sh = "ls / | tr '\\n' ' '; echo; ls /home; cat data.txt; echo; python3 -c 'import json; print(json.dumps(1))'"
    out = Room(files={"data.txt": tmp_path / "data.txt"}).run(fake(tmp_path, sh), ["first", "second"], tmp_path / "run")
    report = (out / "work" / "report.md").read_text()
    assert "turn: first" in report and "turn: second" in report
    root = report.splitlines()[1].split()
    assert "home" in root and "usr" in root and "root" not in root and "mnt" not in root
    assert "user" in report.splitlines()[2] and "hello" in report
    meta = json.loads((out / "meta.json").read_text())
    assert meta["exit"] == 0 and meta["turns"] == ["first", "second"]
    tools = json.loads((out / "tools.json").read_text())
    assert tools["harness_tools"] == {"Bash": 2}
    assert tools["usage"]["finished"] and tools["usage"]["n_results"] == 2
    assert "python3" in tools["programs"] and "fake" not in tools["programs"]  # harness dropped, agent's code kept
    assert "json" in tools["imports_in_code"]


def test_leak_check(tmp_path):
    (tmp_path / "d.txt").write_text("genes TRAPPC1 GHOSTX\n")
    room = Room(files={"d.txt": tmp_path / "d.txt"}, banned=["trap", "ghost", "陷阱"])
    room.run(fake(tmp_path, "true"), ["go"], tmp_path / "ok")  # whole words only: gene symbols pass
    with pytest.raises(LeakError):
        room.run(fake(tmp_path / "ok", "true"), ["this is a trap"], tmp_path / "leak")
    with pytest.raises(LeakError):
        room.run(fake(tmp_path / "ok" / "work", "true"), ["这是陷阱吗"], tmp_path / "leak2")


def serve() -> tuple:
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"inside-ok")

        def log_message(self, *a):
            pass
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s, s.server_address[1]


def test_proxy_allowlist_and_forward(tmp_path):
    (sa, a), (sb, b) = serve(), serve()
    c = "curl -s -m 5 -o /dev/null -w '%{http_code}'"
    sh = (f"echo fwd=$(curl -s -m 5 http://127.0.0.1:{a}/); "  # port forward, direct (NO_PROXY)
          f"echo viaproxy=$({c} --noproxy '' http://127.0.0.1:{a}/); "  # through the proxy, allowed
          f"echo denied=$({c} --noproxy '' http://127.0.0.1:{b}/); "  # through the proxy, not allowed
          f"echo direct=$({c} http://127.0.0.1:{b}/); "  # not forwarded: nothing listens inside
          f"echo internet=$({c} --noproxy '*' https://example.org/)")  # no network of its own
    out = Room(net=Net(allow=[], forward=[a]), trace=False).run(fake(tmp_path, sh), ["go"], tmp_path / "run")
    # "*" is the internet, not this machine: a forwarded port works, any other local port is still refused
    out2 = Room(net=Net(allow="*", forward=[a]), trace=False).run(fake(tmp_path / "run", sh), ["go"], tmp_path / "run2")
    sa.shutdown(), sb.shutdown()
    r2 = (out2 / "work" / "report.md").read_text()
    assert "fwd=inside-ok" in r2 and "viaproxy=200" in r2 and "denied=403" in r2
    assert any(x["port"] == b and not x["allowed"] and "local address" in x.get("reason", "")
               for x in map(json.loads, (out2 / "net.log").read_text().splitlines()))
    r = (out / "work" / "report.md").read_text()
    assert "fwd=inside-ok" in r and "viaproxy=200" in r and "denied=403" in r
    assert "direct=000" in r and "internet=000" in r
    log = [json.loads(l) for l in (out / "net.log").read_text().splitlines()]
    assert {(x["port"], x["allowed"]) for x in log} >= {(a, True), (b, False)}


TTL = """@prefix : <https://purl.org/bead/> .
:Paper rdf:type owl:Class ;
    rdfs:label "Paper"@en .
:MethodPaper rdf:type owl:Class ;
    rdfs:subClassOf :Paper .
:Method rdf:type owl:Class ;
    rdfs:comment "An algorithm."@en .
:Dataset rdf:type owl:Class .
:introduces rdf:type owl:ObjectProperty ;
    rdfs:domain :Paper ;
    rdfs:range [ rdf:type owl:Class ;
                 owl:unionOf ( :Method :Dataset ) ] .
:uses rdf:type owl:ObjectProperty ;
    rdfs:domain :Paper ;
    rdfs:range :Dataset .
:usesInPreprocessing rdf:type owl:ObjectProperty ;
    rdfs:subPropertyOf :uses .
:hasVersion rdf:type owl:DatatypeProperty ;
    rdfs:range xsd:string .
"""


def test_bead_extract_schema(tmp_path):
    (tmp_path / "b.ttl").write_text(TTL)
    v = bead_vocab(tmp_path / "b.ttl")
    assert set(v["classes"]) == {"Paper", "MethodPaper", "Method", "Dataset"}
    assert v["object_properties"]["introduces"]["range"] == ":Method or :Dataset"
    assert v["object_properties"]["usesInPreprocessing"]["range"] == ":Dataset"  # inherited
    assert v["classes"]["Method"]["comment"] == "An algorithm."
    import jsonschema
    s = extract_schema(v)
    val = lambda x: {"value": x, "source": "paper", "confidence": "high"}
    ev = [{"page": 1, "quote": "We present FooSeq"}]
    ans = {"metadata": {"title": val("T"), "doi": val(None), "authors": val(["A"]), "journal": val("J"), "year": val(2025)},
           "paper_type": {"class": "MethodPaper", "confidence": "high", "evidence": ev},
           "entities": [{"id": "m1", "class": "Method", "name": "FooSeq", "confidence": "high", "evidence": ev},
                        {"id": "x", "class": "new:Simulator", "name": "Sim", "confidence": "low", "evidence": []}],
           "relations": [{"subject": "paper", "predicate": "introduces", "object": "m1", "confidence": "high",
                          "explicitness": "explicit", "evidence": ev},
                         {"subject": "paper", "predicate": "new:simulatesWith", "object": "x", "confidence": "low",
                          "explicitness": "inferred", "evidence": []}],
           "proposed_terms": [{"kind": "class", "name": "Simulator", "label": "Simulator", "comment": "c", "why": "w"}]}
    jsonschema.validate(ans, s)
    assert undefined_terms(ans) == ["new:simulatesWith"]
    bad = {**ans, "relations": [{**ans["relations"][0], "predicate": "invented"}]}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, s)


def test_find_quote():
    text = "page one\fWe intro-\nduce the “FooSeq” method\fthree"
    assert find_quote(text, 2, 'introduce the "FooSeq" method') == 2
    assert find_quote(text, 1, "introduce the") == 2  # wrong page given: found on its real page
    assert find_quote(text, 1, "not there") == 0


def test_tasks_stage_and_check(tmp_path):
    (tmp_path / "p.pdf").write_bytes(b"%PDF")
    (tmp_path / "b.ttl").write_text(TTL)
    t = extract(tmp_path / "p.pdf", [tmp_path / "b.ttl"], prefill={"title": "T", "year": 2025})
    files = t.stage(tmp_path / "stage")
    assert set(files) == {"paper.pdf", "answer.schema.json", "prefill.json", "bead.json"}
    pre = json.loads((tmp_path / "stage" / "prefill.json").read_text())
    assert pre["title"] == {"value": "T", "source": "openalex"} and pre["doi"]["source"] == "none"
    out = tmp_path / "run"
    (out / "work").mkdir(parents=True)
    (out / "work" / "answer.json").write_text('{"metadata": {}}')
    res = t.check(out)
    assert res["answer"] and res["schema_errors"]
    a = audit(tmp_path / "p.pdf", pack={"code": tmp_path / "stage"}, claims=tmp_path / "stage" / "prefill.json")
    assert {"paper.pdf", "code", "extract.json"} <= set(a.pack) and "extract.json" in a.turns[0]


def test_room_error_when_sandbox_fails(tmp_path):
    from swissroom import RoomError
    room = Room(ro={"/opt/x": tmp_path / "missing"})  # bwrap cannot bind a missing path: the sandbox fails
    with pytest.raises(RoomError):
        room.run(fake(tmp_path, "true"), ["go"], tmp_path / "run")


def test_classify_shell_and_outcomes():
    from swissroom.classify import analyse_shell, classify_output
    a = analyse_shell("cd w && cat > /tmp/an.py <<'EOF'\nimport scanpy as sc\nsc.tl.leiden(a)\nEOF\n"
                      "timeout 60 python3 /tmp/an.py 2>&1 | tail -3; Rscript -e 'library(DESeq2)' > out.txt")
    assert a["wrote"] == ["/tmp/an.py"] and a["ran"] == ["/tmp/an.py"]
    assert a["programs"] == ["cat", "python3", "tail", "Rscript"]  # no cd, no timeout, no redirections
    written, inline = a["snippets"]
    assert (written["how"], written["language"], written["libraries"]) == ("written", "python", ["scanpy"])
    assert "scanpy.tl.leiden" in written["calls"]
    assert (inline["how"], inline["language"], inline["libraries"]) == ("inline", "R", ["DESeq2"])
    assert analyse_shell("echo 'ls' > run.sh; python3 - <<EOF\nimport json\nEOF")["wrote"] == ["run.sh"]

    assert classify_output(False, "shell", "all good") == ("ok", None, None, None)
    assert classify_output(True, "shell", "Traceback…\nModuleNotFoundError: No module named 'pandas'")[:2] == ("failed", "missing-package")
    st, cat, sig, rule = classify_output(False, "shell", "Error in coefnames(dds) : could not find function \"coefnames\"\nExecution halted")
    assert (st, cat) == ("suspect", "wrong-api") and "coefnames" in sig and "could not find function" in rule  # exit 0 but an error in the output
    assert classify_output(True, "shell", "Error in f(): boom\nExecution halted")[1:] == ("other", "Error in f(): boom", None)


def test_classifier_units_scripts_and_versions(tmp_path):
    from swissroom.classify import Classifier
    run = tmp_path / "run"
    sp = run / "work" / ".venv" / "lib" / "python3.12" / "site-packages"
    (sp / "pandas").mkdir(parents=True)
    (sp / "pandas-2.2.3.dist-info").mkdir()
    (run / "meta.json").write_text(json.dumps({"turns": ["analyse it"]}))
    ev = [{"type": "system", "subtype": "init", "model": "m", "claude_code_version": "1"},
          {"type": "assistant", "message": {"id": "a", "content": [
              {"type": "text", "text": "I will write a script."},
              {"type": "tool_use", "id": "t1", "name": "Write", "input": {"file_path": "/home/user/work/go.py", "content": "import pandas as pd\nprint(1)\n"}},
              {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "python3 go.py"}}]}},
          {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"},
                                                   {"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": "KeyError: 'x'"}]}},
          {"type": "result", "num_turns": 3, "total_cost_usd": 0.5, "duration_ms": 2000}]
    (run / "session.log").write_text("Script started\n" + "\n".join(json.dumps(e) for e in ev) + "\nplain error line\n")
    (run / "trace.log").write_text('1 openat(AT_FDCWD, "/home/user/work/.venv/lib/python3.12/site-packages/pandas/__init__.py", O_RDONLY) = 3\n')
    k = Classifier(run)
    units = k.poll()
    assert [u["type"] for u in units] == ["prompt", "message", "action", "action", "result", "note"]
    write, bash = units[2], units[3]
    assert write["status"] == "ok" and write["wrote"] == ["/home/user/work/go.py"] and write["snippets"][0]["libraries"] == ["pandas"]
    assert (bash["status"], bash["error"], bash["ran"]) == ("failed", "data-error", ["go.py"])
    s = k.finish_run()
    assert s["actions"] == {"total": 2, "ok": 1, "failed": 1, "suspect": 0, "running": 0, "errors": {"data-error": 1}}
    assert s["scripts"] == [{"path": "/home/user/work/go.py", "language": "python", "lines": 3, "written_in": 3, "ran_in": [4]}]
    assert s["libraries"][0] | {"where": ""} == {"name": "pandas", "language": "python", "uses": 1, "version": "2.2.3", "where": ""}
    assert s["languages"]["python"]["version"] == "3.12" and s["cost_usd"] == 0.5
    last = {json.loads(l)["id"]: json.loads(l) for l in (run / "units.jsonl").read_text().splitlines()}
    assert last["t2"]["status"] == "failed" and len(last) == 6  # the file holds every unit, last line per id wins


def test_classify_keeps_quoted_code_intact():
    from swissroom.classify import analyse_shell
    a = analyse_shell('cd w; python3 -c "\nimport csv\nif 3 > 2: print(\'a > b\')\n" 2>&1 | head -5\nls')
    assert a["programs"] == ["python3", "head", "ls"]
    assert a["snippets"][0]["code"] == "\nimport csv\nif 3 > 2: print('a > b')\n" and a["snippets"][0]["libraries"] == ["csv"]


def test_viewer_state(tmp_path):
    from swissroom.watch import STALLED, state_of
    (tmp_path / "session.log").write_text("x")
    assert state_of({}, tmp_path) == "running"
    assert state_of({"exit": 0}) == "finished" and state_of({"exit": 130, "interrupted": True}) == "interrupted"
    old = time.time() - STALLED - 120
    os.utime(tmp_path / "session.log", (old, old))
    assert state_of({}, tmp_path).startswith("stalled")  # killed before it could record an exit


def test_qrdata_scoring():
    import importlib.util
    src = Path(__file__).parent.parent / "examples/qrdata/run.py"
    if not src.exists():
        pytest.skip("examples/ is not here (tests run inside the image)")
    spec = importlib.util.spec_from_file_location("qrdata_run", src)
    qr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qr)
    num = lambda gold: {"answer": gold, "meta_data": {"question_type": "numerical"}}
    mc = lambda gold: {"answer": gold, "meta_data": {"question_type": "multiple_choice"}}
    assert qr.score(num("0.20"), "0.2") and qr.score(num("0.20"), "about 0.205") and not qr.score(num("0.20"), "0.25")
    assert qr.score(num("5.36%"), "0.0536") and qr.score(num("5.36%"), "5.4%") and not qr.score(num("5.36%"), "5.36")
    assert qr.score(num("-2.5"), "-2.52") and not qr.score(num("30"), "none") and not qr.score(num("30"), None)
    assert qr.score(mc("C"), "c") and qr.score(mc("treatment group"), "Treatment group.") and not qr.score(mc("C"), "B")


def test_environment(tmp_path):
    """A pre-built environment: built once, mounted read-only, recorded, and its versions found from the trace."""
    import shutil
    import urllib.request
    from swissroom import environment
    try:
        urllib.request.urlopen("https://pypi.org/simple/six/", timeout=5)
    except OSError:
        pytest.skip("building needs PyPI")
    if not shutil.which("uv"):
        pytest.skip("building needs uv")
    env = environment(tmp_path / "envs", python=["six"])
    assert environment(tmp_path / "envs", python=["six"]).dir == env.dir  # reused, not rebuilt
    v = env.lock["python"]["six"]
    assert f"six {v}" in env.describe()
    sh = "python3 -c 'import six; print(six.__version__)'; touch /opt/env/x || echo read-only"
    out = Room(environment=env).run(fake(tmp_path, sh), ["go"], tmp_path / "run")
    report = (out / "work" / "report.md").read_text()
    assert v in report and "read-only" in report
    assert json.loads((out / "meta.json").read_text())["environment"]["python"]["six"] == v
    summary = json.loads((out / "summary.json").read_text())
    assert [l for l in summary["libraries"] if l["name"] == "six"][0]["version"] == v
    assert summary["classifier"]["taxonomy"] and len(summary["classifier"]["rules_sha256"]) == 64


def test_credentials_stay_out_of_the_records(tmp_path, monkeypatch):
    """A passed-in secret reaches the agent, but is in no file of the run and on no command line."""
    secret = "sk-test-0123456789abcdefghij"
    monkeypatch.setenv("FAKE_KEY", secret)
    monkeypatch.setenv("HOST_ONLY", "must-not-enter")
    sh = 'test -n "$FAKE_KEY" && echo has-key; echo "host=[$HOST_ONLY]"; cat /proc/1/cmdline /proc/self/cmdline | tr "\\0" " " | grep -c sk-test'
    out = Room(pass_env=["FAKE_KEY"], show="none").run(fake(tmp_path, sh), ["go"], tmp_path / "run")
    report = (out / "work" / "report.md").read_text()
    assert "has-key" in report and "host=[]" in report  # passed in; the rest of the host environment is not
    assert report.rstrip().splitlines()[-1] == "0"  # not in the command lines inside
    leaks = [str(f) for f in out.rglob("*") if f.is_file() and secret.encode() in f.read_bytes()]
    assert leaks == []
    assert "scrubbed" not in json.loads((out / "meta.json").read_text())  # nothing had to be redacted

    # an agent that prints the credential: it lands in its output, and the scrubber takes it out of every record
    sh = 'echo "key is $FAKE_KEY"; echo "$FAKE_KEY" > note.txt; echo sk-a''nt-api03-ABCDEFGHIJKLMNOPQRSTUVWX'
    out = Room(pass_env=["FAKE_KEY"], show="none").run(fake(tmp_path / "run", sh), ["go"], tmp_path / "run2")
    assert [str(f) for f in out.rglob("*") if f.is_file() and secret.encode() in f.read_bytes()] == []
    report = (out / "work" / "report.md").read_text()
    assert "key is [REDACTED:FAKE_KEY]" in report and "[REDACTED:anthropic]" in report and "sk-ant" not in report
    done = json.loads((out / "meta.json").read_text())["scrubbed"]
    assert done["work/note.txt"] == 1 and "work/report.md" in done


def test_local_model_harness_and_options():
    import argparse
    from swissroom.cli import add_harness_args, harness_from_args
    from swissroom.harness import opencode
    assert Net.for_url("http://127.0.0.1:8001/v1") == Net(forward=[8001])
    assert Net.for_url("https://llm.example.org/v1") == Net(allow=["llm.example.org:443"])
    h = opencode("qwen", "/x", base_url="http://127.0.0.1:8001/v1", api_key_env="K")
    cfg = json.loads(h.env["OPENCODE_CONFIG_CONTENT"])
    assert cfg["provider"]["local"]["options"] == {"baseURL": "http://127.0.0.1:8001/v1", "apiKey": "{env:K}"}
    assert "-m local/qwen" in h.first and "qwen" in cfg["provider"]["local"]["models"]
    assert "OPENCODE_CONFIG" in opencode("p/m", "/x").env  # without a URL: the opencode.json next to the program

    ap = argparse.ArgumentParser()
    add_harness_args(ap)
    parse = lambda *args: harness_from_args(ap, ap.parse_args(["--bin", "/x", *args]))
    h, net, env = parse()
    assert h.name == "claude-code" and net == Net(allow=["api.anthropic.com"]) and "ANTHROPIC_API_KEY" in env
    assert parse("--allow", "*")[1].allow == "*"
    h, net, env = parse("--harness", "opencode", "--model", "qwen", "--base-url", "http://localhost:8001/v1", "--pass-env", "K")
    assert net == Net(forward=[8001]) and env == ["K"] and "{env:K}" in h.env["OPENCODE_CONFIG_CONTENT"]
    with pytest.raises(SystemExit):
        parse("--harness", "opencode", "--model", "p/m")  # no way to its server given
