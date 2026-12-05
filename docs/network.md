# Network

| `net=` | the room can reach |
|---|---|
| `None` (default) | nothing |
| `"host"` | whatever the host can, including services on the host's `127.0.0.1` |
| `Net(allow=[...], forward=[...])` | only the hosts in `allow`, through a proxy, and the `forward` ports |
| `Net(allow="*")` | the whole internet, through the proxy, logged; not this machine or its local network |

## How the proxy works

```
 room (no network, loopback only)                    host
 harness ── HTTPS_PROXY ──► 127.0.0.1:3128 ─┐       ┌──────────────────────┐
                                     bridge ┼─unix──►│ proxy                │──► allowed hosts
 opencode ──► 127.0.0.1:8001 ───────────────┘ socket │ allowlist + net.log  │──► host 127.0.0.1:8001
                                                     └──────────────────────┘
```

- The room has no network namespace of its own beyond loopback. Its only way out is a unix socket bound into it.
- A small bridge (`bridge.py`, run by the room's `python3`) listens on `127.0.0.1:3128` and passes connections to
  the socket. `HTTPS_PROXY`/`HTTP_PROXY` point at it.
- The proxy on the host handles `CONNECT` (HTTPS, tunnelled, never decrypted) and plain HTTP. It checks each host
  against `allow` and writes one JSON line per connection to `net.log`: time, host, port, allowed, bytes up and
  down, seconds.
- `forward=[8001]` makes `127.0.0.1:8001` inside reach `127.0.0.1:8001` on the host: a local model server, say. It
  goes through the same proxy, so it is allowlisted and logged too.

**`"*"` is the internet only.** A host let through by `"*"` is refused when its name resolves to a loopback,
private or link-local address (`localhost`, `192.168.…`, the cloud metadata address `169.254.169.254`), so an open
room cannot reach services on your machine or network. To allow one, list it by name, or use `forward=[port]`.

**It fails closed.** A program that ignores the proxy variables gets no network, rather than a way around the
proxy. Claude Code, curl, pip, uv and pixi honour them.

## Allowlist entries

- `"example.org"` matches `example.org` and every subdomain (`files.example.org`), on any port.
- `"example.org:443"` matches only that port.

## Finding the hosts a harness needs

Do one run with `Net(allow="*")` and read its `net.log`. Then freeze that list for the runs that count. Harnesses
also contact telemetry and update hosts, so a guessed list is usually wrong.

## Limits

- The proxy sees host names and byte counts, not content, because HTTPS is not decrypted. So it cannot count tokens.
- For plain HTTP, only the first request of a kept-alive connection is checked.
