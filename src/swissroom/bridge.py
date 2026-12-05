"""Runs inside the room (stdlib only, any python3 >= 3.8): TCP on 127.0.0.1 -> the proxy's unix socket.

usage: python3 bridge.py SOCKET PROXY_PORT [FORWARD_PORT ...]
PROXY_PORT speaks the proxy protocol (HTTPS_PROXY points at it). Each FORWARD_PORT is a plain port forward to the
same port on the host's 127.0.0.1, done as a CONNECT through the proxy, so it is allowlisted and logged like the rest.
Returns once every port listens; a forked child keeps serving until the room ends.
"""

import asyncio
import os
import socket
import sys


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()


def handler(path, forward):
    async def handle(reader, writer):
        try:
            up_r, up_w = await asyncio.open_unix_connection(path)
        except OSError:
            writer.close()
            return
        if forward:
            up_w.write(f"CONNECT 127.0.0.1:{forward} HTTP/1.1\r\n\r\n".encode())
            reply = await up_r.readuntil(b"\r\n\r\n")
            if b" 200 " not in reply.split(b"\r\n", 1)[0]:
                writer.close()
                up_w.close()
                return
        await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))
    return handle


def main():
    path, proxy_port, forwards = sys.argv[1], int(sys.argv[2]), [int(p) for p in sys.argv[3:]]
    listeners = []
    for port in [proxy_port] + forwards:  # bind before forking, so the caller can connect as soon as we return
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        s.listen(128)
        listeners.append((s, None if port == proxy_port else port))
    if os.fork():
        return
    os.setsid()

    async def serve():
        for s, fwd in listeners:
            await asyncio.start_server(handler(path, fwd), sock=s)
        await asyncio.Event().wait()
    asyncio.run(serve())


if __name__ == "__main__":
    main()
