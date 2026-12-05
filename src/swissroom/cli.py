"""Command-line options shared by scripts that run a harness in a room: which agent, which model, which network.

    ap = argparse.ArgumentParser()
    add_harness_args(ap)
    a = ap.parse_args()
    harness, net, pass_env = harness_from_args(ap, a)
    Room(files=..., net=net, pass_env=pass_env).run(harness, turns, out)
"""

import argparse
from pathlib import Path

from swissroom.harness import claude, opencode
from swissroom.room import Net

CLAUDE_ENV = ["ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"]


def add_harness_args(ap: argparse.ArgumentParser, harnesses=("claude", "opencode"), default=None):
    ap.add_argument("--harness", choices=list(harnesses), default=default or harnesses[0])
    ap.add_argument("--bin", type=Path, help="folder with the harness program (claude or opencode) as a real file")
    ap.add_argument("--model", help="claude: a model id (default claude-sonnet-5-5). opencode with --base-url: the "
                                    "model's name on that server; without: provider/model from opencode.json in --bin")
    ap.add_argument("--base-url", help="opencode: an OpenAI-compatible server, e.g. http://127.0.0.1:8001/v1 for a "
                                       "local model. The room is given a way to that server and nothing else")
    ap.add_argument("--allow", nargs="*", help="hosts the room may reach. Default: the model's server only "
                                               "(claude: api.anthropic.com). '*' = the whole internet, logged")
    ap.add_argument("--forward", nargs="*", type=int, default=[], help="ports of this machine reachable inside the room")
    ap.add_argument("--pass-env", nargs="*", help="variables copied into the room (credentials). Default for claude: "
                                                  + ", ".join(CLAUDE_ENV) + "; for opencode: none")


def harness_from_args(ap: argparse.ArgumentParser, a) -> tuple:
    """-> (Harness, Net, pass_env)"""
    if not a.bin:
        ap.error("--bin is required: the folder that holds the harness program")
    allow = "*" if a.allow == ["*"] else list(a.allow or [])
    if a.harness == "claude":
        net = Net(allow=allow or ["api.anthropic.com"], forward=a.forward)
        return claude(a.model or "claude-sonnet-5-5", a.bin), net, a.pass_env if a.pass_env is not None else CLAUDE_ENV
    if not a.model:
        ap.error("--model is required for opencode")
    env = a.pass_env or []
    if a.base_url:
        net = Net.for_url(a.base_url)
        if allow == "*":
            net.allow = "*"
        else:
            net.allow += allow
        net.forward += a.forward
        return opencode(a.model, a.bin, base_url=a.base_url, api_key_env=env[0] if env else None), net, env
    if not (allow or a.forward):
        ap.error("opencode needs --base-url, or --allow / --forward for the server named in its opencode.json")
    return opencode(a.model, a.bin), Net(allow=allow, forward=a.forward), env
