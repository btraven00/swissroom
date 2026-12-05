"""Host-side HTTP proxy on a unix socket: the room's only way out when it has no network of its own.

Handles CONNECT (HTTPS, tunnelled, never decrypted) and plain HTTP with an absolute URL. Every connection is one
JSON line in the log: time, host, port, allowed, bytes each way, seconds. The log is written on the host, out of
the agent's reach. The room reaches the socket through bridge.py.
"""

import asyncio
import ipaddress
import json
import socket
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


def allowed(allow, host: str, port: int) -> bool:
    """allow is "*" or a list of entries: "example.org" matches it and its subdomains on any port,
    "example.org:443" only that port, "*" everything."""
    if allow == "*":
        return True
    for entry in allow:
        if entry == "*":
            return True
        h, _, p = entry.rpartition(":") if entry.rsplit(":", 1)[-1].isdigit() else (entry, "", "")
        if (host == h or host.endswith("." + h)) and (not p or int(p) == port):
            return True
    return False


async def _pipe(reader, writer, count: list, i: int):
    try:
        while data := await reader.read(65536):
            count[i] += len(data)
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        writer.close()


class Proxy:
    """with Proxy(sock, allow, log): ... serves in a background thread until the block ends."""

    def __init__(self, sock: Path, allow, log: Path):
        self.sock, self.allow, self.log = Path(sock), allow, Path(log)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)

    def record(self, **row):
        with self.log.open("a") as f:
            f.write(json.dumps({"t": round(time.time(), 3), **row}) + "\n")

    async def handle(self, reader, writer):
        start, count = time.monotonic(), [0, 0]
        try:
            head = await reader.readuntil(b"\r\n\r\n")  # ponytail: 64 KiB limit (asyncio default) on headers
            method, target, _ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ", 2)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            writer.close()
            return
        try:
            if method == "CONNECT":
                host, _, port = target.rpartition(":")
                host, port = host.strip("[]"), int(port or 443)
            else:  # ponytail: plain HTTP: only the first request of a keep-alive connection is checked
                u = urlsplit(target)
                host, port = u.hostname or "", u.port or 80
        except ValueError:  # a port that is not a number
            writer.close()
            return
        named = [] if self.allow == "*" else [e for e in self.allow if e != "*"]
        ok = allowed(self.allow, host, port)
        row = {"method": method, "host": host, "port": port, "allowed": ok}
        addr = host
        if ok and not allowed(named, host, port):
            # let through by "*" only: that means the internet, not this machine or its local network. Resolve
            # once and connect to that address, so the name cannot point somewhere else a moment later.
            try:
                info = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
                addr = info[0][4][0]
                if not ipaddress.ip_address(addr.split("%")[0]).is_global:
                    ok, row["allowed"], row["reason"] = False, False, "local address: list it by name to allow it"
            except OSError as e:
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                writer.close()
                self.record(**row, error=str(e))
                return
        if not ok:
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            writer.close()
            self.record(**row)
            return
        try:
            up_r, up_w = await asyncio.open_connection(addr, port)
        except OSError as e:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
            writer.close()
            self.record(**row, error=str(e))
            return
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        else:
            up_w.write(head)  # absolute-form request line: servers accept it
            count[0] += len(head)
        await asyncio.gather(_pipe(reader, up_w, count, 0), _pipe(up_r, writer, count, 1))
        self.record(**row, up=count[0], down=count[1], secs=round(time.monotonic() - start, 2))

    def __enter__(self):
        self.thread.start()
        self.server = asyncio.run_coroutine_threadsafe(
            asyncio.start_unix_server(self.handle, path=str(self.sock)), self.loop).result()
        return self

    def __exit__(self, *exc):
        async def close():
            self.server.close()
            for t in asyncio.all_tasks():
                if t is not asyncio.current_task():
                    t.cancel()
        asyncio.run_coroutine_threadsafe(close(), self.loop).result()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join()
        self.sock.unlink(missing_ok=True)
