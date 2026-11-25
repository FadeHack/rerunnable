import asyncio
import io
import json
from collections.abc import Awaitable, Callable

from rerunnable.proxy import Conn, Proxy, target


def test_target() -> None:
    assert target("CONNECT", "PyPI.org:443") == ("pypi.org", 443)
    assert target("GET", "http://example.com/x") == ("example.com", 80)
    assert target("CONNECT", "[::1]:8443") == ("::1", 8443)
    assert target("CONNECT", "nonsense") == ("", 0)


async def echo(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    w.write(await r.read(100))
    await w.drain()
    w.close()


async def ask(port: int, head: bytes, body: bytes = b"") -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(head)
    await w.drain()
    reply = await r.readuntil(b"\r\n\r\n")
    if body:
        w.write(body)
        await w.drain()
        reply += await r.read(100)
    w.close()
    return reply


async def scenario() -> tuple[list[bytes], list[dict[str, object]]]:
    up = await asyncio.start_server(echo, "127.0.0.1", 0)
    up_port = up.sockets[0].getsockname()[1]
    log = io.StringIO()
    p = Proxy(log, ["127.0.0.1"], ports={up_port})
    srv = await asyncio.start_server(p.handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    replies = [
        await ask(port, f"CONNECT 127.0.0.1:{up_port} HTTP/1.1\r\n\r\n".encode(), b"hello"),
        await ask(port, b"CONNECT evil.example:443 HTTP/1.1\r\n\r\n"),
        await ask(port, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n"),
    ]
    srv.close()
    up.close()
    return replies, [json.loads(x) for x in log.getvalue().splitlines()]


def test_allow_and_deny() -> None:
    replies, log = asyncio.run(scenario())
    assert replies[0].startswith(b"HTTP/1.1 200") and replies[0].endswith(b"hello")
    assert replies[1].startswith(b"HTTP/1.1 403")
    assert replies[2].startswith(b"HTTP/1.1 403")
    assert [(x["host"], x["allowed"]) for x in log] == [
        ("127.0.0.1", True),
        ("evil.example", False),
        ("example.com", False),
    ]


def flaky(fails: int, up_port: int) -> tuple[Callable[[str, int], Awaitable[Conn]], list[str]]:
    calls: list[str] = []

    async def connect(host: str, port: int) -> Conn:
        calls.append(host)
        if len(calls) <= fails:
            raise OSError("connection refused")
        return await asyncio.open_connection(host, up_port)

    return connect, calls


async def retried(fails: int) -> tuple[bytes, list[dict[str, object]], int]:
    up = await asyncio.start_server(echo, "127.0.0.1", 0)
    up_port = up.sockets[0].getsockname()[1]
    log = io.StringIO()
    connect, calls = flaky(fails, up_port)
    p = Proxy(log, ["127.0.0.1"], ports={up_port}, delay=0, connect=connect)
    srv = await asyncio.start_server(p.handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    reply = await ask(port, f"CONNECT 127.0.0.1:{up_port} HTTP/1.1\r\n\r\n".encode(), b"hi")
    srv.close()
    up.close()
    return reply, [json.loads(x) for x in log.getvalue().splitlines()], len(calls)


def test_upstream_connect_is_retried() -> None:
    reply, log, calls = asyncio.run(retried(2))
    assert reply.startswith(b"HTTP/1.1 200") and reply.endswith(b"hi")
    assert calls == 3
    assert [x["allowed"] for x in log] == [True]
    assert "error" not in log[0]


def test_upstream_failure_is_logged() -> None:
    reply, log, calls = asyncio.run(retried(10))
    assert reply.startswith(b"HTTP/1.1 502")
    assert calls == 3
    assert log[-1]["host"] == "127.0.0.1"
    assert "connection refused" in str(log[-1]["error"])
