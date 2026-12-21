"""Runs in a container on two networks. The only way from the host to an app that has no way out itself."""

import asyncio
import sys


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def serve(reader, writer):
    try:
        verb, target, _ = (await reader.readuntil(b"\r\n\r\n")).split(b"\r\n")[0].decode().split(" ")
        host, port = target.rsplit(":", 1)
        if verb != "CONNECT" or not host.startswith(sys.argv[1]) or "." in host:
            raise OSError("refused")
        far_reader, far_writer = await asyncio.open_connection(host, int(port))
    except (OSError, ValueError, asyncio.IncompleteReadError):
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
        writer.close()
        return
    writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
    await asyncio.gather(pipe(reader, far_writer), pipe(far_reader, writer))


async def main():
    async with await asyncio.start_server(serve, "0.0.0.0", 8888, backlog=256) as server:
        await server.serve_forever()


asyncio.run(main())
