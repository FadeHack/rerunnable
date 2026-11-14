"""Install-phase egress proxy. Runs in its own container, standard library only.

Usage: python proxy.py LOG PORT HOST [HOST...]
Allows CONNECT to port 443 on the listed hosts and refuses everything else.
Every request is logged as one JSON line. A "ready" file next to the log
appears once the port is open.
"""

import asyncio
import json
import os
import sys
import time
from typing import TextIO
from urllib.parse import urlsplit

DENIED = b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
BAD_GATEWAY = b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
OK = b"HTTP/1.1 200 Connection established\r\n\r\n"
TIMEOUT = 30
MAX_HEAD = 16 * 1024


def target(method: str, t: str) -> tuple[str, int]:
    if method == "CONNECT":
        host, _, port = t.rpartition(":")
        return host.strip("[]").lower(), int(port) if port.isdigit() else 0
    u = urlsplit(t)
    return (u.hostname or "").lower(), u.port or 80


async def pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await r.read(65536)
            if not data:
                break
            w.write(data)
            await w.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        w.close()


class Proxy:
    def __init__(self, log: TextIO, allow: list[str], ports: set[int] | None = None) -> None:
        self.log = log
        self.allow = {h.lower() for h in allow}
        self.ports = ports or {443}

    def note(self, method: str, host: str, port: int, allowed: bool) -> None:
        rec = {"t": round(time.time(), 3), "method": method, "host": host, "port": port}
        self.log.write(json.dumps({**rec, "allowed": allowed}) + "\n")
        self.log.flush()

    async def handle(self, r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), TIMEOUT)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            w.close()
            return
        parts = head.split(b"\r\n", 1)[0].decode("latin-1").split()
        if len(parts) < 2:
            w.close()
            return
        method = parts[0].upper()
        host, port = target(method, parts[1])
        ok = method == "CONNECT" and port in self.ports and host in self.allow
        self.note(method, host, port, ok)
        if not ok:
            w.write(DENIED)
            await w.drain()
            w.close()
            return
        try:
            ur, uw = await asyncio.wait_for(asyncio.open_connection(host, port), TIMEOUT)
        except (TimeoutError, OSError):
            w.write(BAD_GATEWAY)
            await w.drain()
            w.close()
            return
        w.write(OK)
        await w.drain()
        await asyncio.gather(pipe(r, uw), pipe(ur, w))

    async def serve(self, port: int, ready: str | None = None) -> None:
        server = await asyncio.start_server(self.handle, "0.0.0.0", port, limit=MAX_HEAD)
        if ready:
            with open(ready, "w") as f:
                f.write("ready\n")
        async with server:
            await server.serve_forever()


def main() -> None:
    log, port, *hosts = sys.argv[1:]
    with open(log, "a") as f:
        ready = os.path.join(os.path.dirname(log), "ready")
        asyncio.run(Proxy(f, hosts).serve(int(port), ready))


if __name__ == "__main__":
    main()
