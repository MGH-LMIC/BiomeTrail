"""One-host egress proxy for the ask worker: `CONNECT generativelanguage.googleapis.com:443` only.

The worker sits on an internal Docker network with no route out; this proxy is the only container
attached to both that network and an egress network. It relays TLS bytes without terminating
them (it never sees the key or the payload), refuses every other method or destination, bounds
concurrent tunnels and idle time, and logs nothing about requests.
"""
from __future__ import annotations

import asyncio
import os

ALLOWED = (b"generativelanguage.googleapis.com", 443)
MAX_TUNNELS = 16
IDLE_SECONDS = 60
HEADER_LIMIT = 8192


async def _pipe(reader, writer):
    try:
        while True:
            chunk = await asyncio.wait_for(reader.read(65536), IDLE_SECONDS)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (asyncio.TimeoutError, ConnectionError, OSError):
        pass
    finally:
        writer.close()


def target_of(head: bytes):
    """`CONNECT host:port HTTP/1.1` for the allowed host only, else None."""
    first = head.split(b"\r\n", 1)[0].split(b" ")
    if len(first) != 3 or first[0] != b"CONNECT" or not first[2].startswith(b"HTTP/1."):
        return None
    host, _, port = first[1].rpartition(b":")
    if (host.lower(), int(port) if port.isdigit() else -1) != ALLOWED:
        return None
    return ALLOWED[0].decode(), ALLOWED[1]


class EgressProxy:
    def __init__(self):
        self.slots = asyncio.Semaphore(MAX_TUNNELS)

    async def handle(self, reader, writer):
        if self.slots.locked():
            writer.write(b"HTTP/1.1 503 Busy\r\n\r\n"); writer.close(); return
        async with self.slots:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
                writer.close(); return
            target = target_of(head) if len(head) <= HEADER_LIMIT else None
            if target is None:
                writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"); writer.close(); return
            try:
                upstream_reader, upstream_writer = await asyncio.wait_for(asyncio.open_connection(*target), 10)
            except (asyncio.TimeoutError, OSError):
                writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n"); writer.close(); return
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))


async def main():
    proxy = EgressProxy()
    server = await asyncio.start_server(proxy.handle, "0.0.0.0", int(os.environ.get("EGRESS_PORT", "3128")),
                                        limit=HEADER_LIMIT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
