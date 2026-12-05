"""Harnesses: how to run each turn inside the room, and how to read the event stream it prints.

A harness prints a machine-readable event stream to stdout (captured in session.log); its parser turns that into
tool calls, shell commands and usage. The runner script and the parser live together so they cannot drift.
"""

import json
import shlex
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

Parsed = tuple[Counter, list, dict]  # harness tool calls, shell commands, usage


@dataclass
class Harness:
    name: str
    bin: Path  # host dir with the harness binary, bound read-only at /opt/harness
    first: str  # shell command for turn 1; the turn's text is in "$TURN"
    next: str  # shell command for every later turn (continues the same conversation)
    parse: Callable[[list[dict]], Parsed]
    env: dict = field(default_factory=dict)  # set inside the room
    timeouts: tuple = (3600, 1800)  # seconds: turn 1, each later turn

    def script(self, n_turns: int) -> str:
        """sh script run in the room; turns come in as $TURN_1..$TURN_n (set by the room)."""
        lines = [f"export {k}={shlex.quote(v)}" for k, v in self.env.items()]
        for i in range(1, n_turns + 1):
            cmd, t = (self.first, self.timeouts[0]) if i == 1 else (self.next, self.timeouts[1])
            lines.append(f'TURN="$TURN_{i}"; timeout {t} {cmd}')  # separate statement: a prefix assignment would not reach "$TURN" in the arguments
        return "\n".join(lines + ["exit 0"]) + "\n"


def claude_events(events: list[dict]) -> Parsed:
    """Claude Code `--output-format stream-json --verbose`; one result event per turn, summed."""
    tools, commands, usage_by_msg, results, init = Counter(), [], {}, [], {}
    for ev in events:
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            init |= {"harness": "claude-code", "model": ev.get("model"), "harness_version": ev.get("claude_code_version"),
                     "permissionMode": ev.get("permissionMode"), "available_tools": ev.get("tools")}
        elif t == "assistant":
            msg = ev.get("message", {})
            usage_by_msg[msg.get("id")] = msg.get("usage", {})  # same id repeats per block: keep the last
            for block in msg.get("content", []):
                if block.get("type") == "tool_use":
                    tools[block["name"]] += 1
                    if "command" in block.get("input", {}):
                        commands.append(block["input"]["command"])
        elif t == "result":
            results.append(ev)
    keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    if results:  # authoritative
        usage = {k: sum(r.get("usage", {}).get(k, 0) or 0 for r in results) for k in keys}
        usage |= {"total_cost_usd": sum(r.get("total_cost_usd") or 0 for r in results),
                  "num_turns": sum(r.get("num_turns") or 0 for r in results),
                  "duration_ms": sum(r.get("duration_ms") or 0 for r in results),
                  "is_error": any(r.get("is_error") for r in results), "n_results": len(results)}
    else:
        usage = {k: sum(u.get(k, 0) or 0 for u in usage_by_msg.values()) for k in keys}
    usage["finished"] = bool(results)
    return tools, commands, {**usage, **init}


def opencode_events(events: list[dict]) -> Parsed:
    """opencode `run --format json`; token sums over steps. It has no end-of-run event: finished is None."""
    tools, commands, oc = Counter(), [], Counter()
    for ev in events:
        t, part = ev.get("type"), ev.get("part")
        if t == "tool_use" and part:
            tools[part.get("tool")] += 1
            inp = part.get("state", {}).get("input", {})
            if "command" in inp:
                commands.append(inp["command"])
        elif t == "step_finish" and part:
            tok = part.get("tokens", {})
            oc["input_tokens"] += tok.get("input", 0)
            oc["output_tokens"] += tok.get("output", 0)
            oc["reasoning_tokens"] += tok.get("reasoning", 0)
            oc["cache_read_input_tokens"] += tok.get("cache", {}).get("read", 0)
            oc["steps"] += 1
            oc["total_cost_usd"] += part.get("cost", 0) or 0
        elif t == "retry":
            oc["retries"] += 1
    return tools, commands, {"harness": "opencode", **oc, "finished": None}


def read_events(path: Path) -> list[dict]:
    """JSON objects, one per line, out of a pty transcript (other lines skipped)."""
    out = []
    if not path.exists():
        return out
    for line in path.read_text(errors="replace").splitlines():
        line = line.strip().strip("\r")
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def parse_session(path: Path) -> Parsed:
    """Parse session.log with whichever parser matches its events (opencode events carry a "part")."""
    events = read_events(path)
    if not events:
        return Counter(), [], {}
    is_opencode = any(e.get("type") in ("tool_use", "step_finish") and "part" in e for e in events)
    return (opencode_events if is_opencode else claude_events)(events)


CLAUDE_FLAGS = "--output-format stream-json --verbose --dangerously-skip-permissions"


def claude(model: str, bin: Path) -> Harness:
    m = shlex.quote(model)
    return Harness("claude-code", Path(bin), f'claude -p "$TURN" --model {m} {CLAUDE_FLAGS}',
                   f'claude -c -p "$TURN" --model {m} {CLAUDE_FLAGS}', claude_events,
                   env={"DISABLE_AUTOUPDATER": "1"})


def opencode_config(model: str, base_url: str, api_key_env: str | None = None,
                    context: int = 131072, output: int = 16384) -> dict:
    """An opencode configuration for one model on an OpenAI-compatible server (vLLM, llama.cpp, Ollama, ...).
    The key is named, never written: opencode reads it from the variable api_key_env inside the room."""
    return {
        "$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled",
        "permission": {"edit": "allow", "bash": "allow", "webfetch": "allow"},
        "model": f"local/{model}",
        "provider": {"local": {
            "npm": "@ai-sdk/openai-compatible", "name": "local",
            "options": {"baseURL": base_url, "apiKey": f"{{env:{api_key_env}}}" if api_key_env else "none"},
            "models": {model: {"name": model, "tool_call": True, "limit": {"context": context, "output": output}}}}},
    }


def opencode(model: str, bin: Path, base_url: str | None = None, api_key_env: str | None = None, **limits) -> Harness:
    """bin holds the opencode binary. --standalone: never attach to a service outside.
    With base_url: model is the model's name on that OpenAI-compatible server, and the configuration is made here
    (opencode_config; limits: context=, output= in tokens). The room must be able to reach the server:
    Net.for_url(base_url). Without base_url: model is provider/model as in bin/opencode.json."""
    if base_url:
        env = {"OPENCODE_CONFIG_CONTENT": json.dumps(opencode_config(model, base_url, api_key_env, **limits))}
        model = f"local/{model}"
    else:
        env = {"OPENCODE_CONFIG": "/opt/harness/opencode.json"}
    m = shlex.quote(model)
    base = f"opencode run --standalone --auto --format json -m {m}"
    return Harness("opencode", Path(bin), f'{base} "$TURN"', f'{base} --continue "$TURN"', opencode_events, env=env)
