from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from contextlib import closing
from itertools import product
from pathlib import Path
from typing import Final

from jwt.algorithms import ECAlgorithm

LOOPBACK: Final = "127.0.0.1"
GATEWAY: Final = (os.environ["TEST_GATEWAY_IP"], 4000)
REQUEST: Final = json.loads(sys.stdin.buffer.readline())
DENIED: Final = asyncio.Event()
ACTIVE: Final = asyncio.Event()
UPSTREAM: Final = asyncio.Queue[None]()


def _guard(event: str, args: tuple[object, ...]) -> None:
    if event == "socket.bind":
        if ACTIVE.is_set() and args[1] == (LOOPBACK, 0):
            return
    elif event == "socket.connect":
        if ACTIVE.is_set() and args[1] == GATEWAY:
            UPSTREAM.put_nowait(None)
            return
        if ACTIVE.is_set() and args[1] == SERVER.getsockname():
            return
    elif event not in {
        "socket.getaddrinfo", "socket.getnameinfo", "socket.gethostbyname", "socket.gethostbyaddr",
        "socket.sendto", "socket.sendmsg",
    }:
        return
    DENIED.set()
    raise PermissionError("Unexpected network operation")


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with closing(writer):
        try:
            while chunk := await reader.read(65536):
                writer.write(chunk)
                await writer.drain()
        except ConnectionError:
            return


async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    async with asyncio.timeout(5):
        upstream, downstream = await asyncio.open_connection(*GATEWAY, family=socket.AF_INET)
        await asyncio.gather(_copy(reader, downstream), _copy(upstream, writer))


def _catalog() -> dict[str, object]:
    from bench.bridge.lab import scripted_line

    def crop(part: api.Part) -> dict[str, object]:
        body: Final = json.loads(part.body)
        return {
            "messages": body["messages"], "version": part.version, "reserved": part.reserved,
            "answer": scripted_line(body, part.version),
        }

    def profile(account: api.Account) -> dict[str, object]:
        pages: Final = {
            name: api.prepare(line_inputs.fixture(account, name), account, LIMITS).parts
            for name in line_inputs.approved()
        }
        for first, second in product(pages.values(), repeat=2):
            LIMITS.check(first + second)
        return {
            "caller": client.identity(account, client.READER), "service": client.identity(account, client.GATEWAY),
            "pages": {name: tuple(crop(part) for part in parts) for name, parts in pages.items()},
        }

    return {"grants": line_inputs.grants(), "accounts": {a.label: profile(a) for a in api.ACCOUNTS}}


def _binding(account: api.Account) -> client.Binding:
    pair: Final = REQUEST["accounts"][account.label]
    return client.Binding(
        account, ECAlgorithm.from_jwk(pair["caller_key"]), ECAlgorithm.from_jwk(pair["service_key"]), pair["service"],
    )


def _upright(box: list[int], width: int, height: int, clockwise: int) -> list[int]:
    if clockwise == 0:
        return box
    left, top, right, bottom = box
    return _upright([height - bottom, left, height - top, right], height, width, clockwise - 90)


async def _read(port: int) -> dict[str, object]:
    account, = (a for a in api.ACCOUNTS if a.label == REQUEST["label"])
    peer: Final = client.Peer(port, REQUEST["trust"], REQUEST["pin"])
    bindings: Final = tuple(_binding(a) for a in api.ACCOUNTS)
    limits: Final = api.Limits() if REQUEST["mode"] == "preflight" else LIMITS
    signed: Final = client.Client(peer, bindings, limits)
    name: Final = REQUEST["name"]
    source: Final = json.loads(line_inputs.fixture(account, name))
    raw: Final = json.dumps({**source, **REQUEST["trace"]}).encode()
    pending: Final = asyncio.create_task(signed.read(raw, REQUEST["token"]))
    if REQUEST["mode"] == "cancel":
        signal: Final = await asyncio.to_thread(sys.stdin.buffer.read, 1)
        if signal != b"!" or not pending.cancel():
            raise AssertionError("Reader was not in flight on the fourth crop")
        try:
            await pending
        except asyncio.CancelledError:
            return {"status": "cancelled"}
        raise AssertionError("Reader returned a result after cancellation")
    result: Final = await pending
    if result["status"] == "success":
        ref: Final = next(page for key, page, _ in check.pages() if key == name)
        labels: Final = json.loads(Path("bench/bridge/stand_in_words.json").read_bytes())
        boxes: Final = {i: bounds for page, i, bounds in labels.values() if page == name}
        for index, (line, source_line) in enumerate(zip(result["lines"], ref["lines"], strict=True)):
            assert line["text"] == source_line["text"]
            assert line["box"]["bounds"] == source_line["bounds"]
            assert line["original_box"]["bounds"] == source_line["original_bounds"]
            assert [word["text"] for word in line["words"]] == source_line["text"].split()
            for word, box in zip(line["words"], boxes[index], strict=True):
                assert word["box"]["bounds"] == box
                original: Final = word["original_box"]["bounds"]
                assert _upright(original, ref["width"], ref["height"], ref["clockwise"]) == box
        return {k: v for k, v in result.items() if k != "lines"}
    assert result.keys() <= {"status", "code", "call_id", "correlation_id", "reader_version", "gateway_calls"}
    return result


async def _trial() -> dict[str, object]:
    connections: Final = asyncio.Queue[None]()
    async with asyncio.TaskGroup() as group:
        def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            connections.put_nowait(None)
            group.create_task(_relay(reader, writer))

        async with await asyncio.start_server(accept, sock=SERVER) as server:
            result: Final = await _read(server.sockets[0].getsockname()[1])
    assert UPSTREAM.qsize() == connections.qsize()
    return {"result": result, "connections": connections.qsize()}


if __name__ == "__main__":
    if sys.flags.optimize:
        raise SystemExit("The signed trial requires assertions")
    sys.addaudithook(_guard)
    from bench.bridge import client, contract as api, line_inputs
    from bench.line_pages import check

    LIMITS: Final = api.Limits(10, 80_000, 240_000)
    if REQUEST["mode"] == "catalog":
        print(json.dumps(_catalog()))
    else:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            SERVER: Final = listener
            ACTIVE.set()
            SERVER.bind((LOOPBACK, 0))
            print(json.dumps(asyncio.run(_trial())))
    assert not DENIED.is_set()
