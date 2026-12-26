#!/usr/bin/env python3
"""A byte-transparent stream relay that records both directions of every connection.

Module m7.8.1c (EVID-1). ``cardano-cli`` picks its protocol suite from the
address family of the socket it connects to: an ``AF_UNIX`` address is
``NodeToClient``, anything else ``NodeToNode``
(vendor/ouroboros-network/cardano-diffusion/ping/Cardano/Network/Ping.hs:1158-1162
for ``ping``; ``query`` and ``transaction submit`` only ever open the
``--socket-path``). A host Unix socket cannot be bind-mounted into a container
on every Docker host, so the cli differential (``capture_n2c_cli.py`` here and
``infra/ledger-oracle/scripts/n2c_cli_capture.py`` on the devnet) puts this
relay between ``cardano-cli`` and the server:

* in the container, it listens on ``/ipc/node.socket`` (``AF_UNIX``, so
  cardano-cli still speaks N2C) and forwards to the server: vibe's listener
  through ``host.docker.internal:<port>``, or a live 11.2.4 node's own socket;
* on the vibe half it also runs on this side, TCP in, vibe's Unix socket out,
  as the recording proxy.

Per connection it keeps every byte each way and which side ended its stream
first (``closed_by``: ``"client"`` or ``"server"``). An end of stream is
passed on as a half-close (``shutdown(SHUT_WR)``), so neither side sees the
relay close anything the other side has not. Standard library only, and
Python 3.9 syntax: it runs under the Debian ``python3`` of the devnet-init
image as well as the project's interpreter.

Usage (an address is ``unix:<path>``, ``<host>:<port>`` or a path containing
``/``)::

    python3 unix_tcp_relay.py LISTEN TARGET [--record DIR]

With ``--record`` each finished connection is written to
``DIR/conn-<n>.json`` (``n`` from 0, written atomically).
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
from collections.abc import Callable

Address = tuple[int, object]  # (address family, sockaddr)


def parse_address(text: str) -> Address:
    """``unix:<path>`` or a path with ``/`` is ``AF_UNIX``; ``host:port`` is TCP."""
    if text.startswith("unix:"):
        return socket.AF_UNIX, text[len("unix:") :]
    if "/" in text:
        return socket.AF_UNIX, text
    host, _, port = text.rpartition(":")
    return socket.AF_INET, (host.strip("[]"), int(port))


def _connect(addr: Address) -> socket.socket:
    family, sockaddr = addr
    if family == socket.AF_UNIX:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.connect(sockaddr)  # type: ignore[arg-type]
        return s
    host, port = sockaddr  # type: ignore[misc]
    return socket.create_connection((host, port))


class Relay:
    """Accept on ``listen``, forward each connection to ``target``, record it."""

    def __init__(
        self,
        listen: Address,
        target: Address,
        on_done: Callable[[dict], None] | None = None,
    ) -> None:
        self.target = target
        self.on_done = on_done
        self.records: list[dict] = []
        self._lock = threading.Lock()
        self._done = threading.Condition(self._lock)
        family, sockaddr = listen
        self.sock = socket.socket(family, socket.SOCK_STREAM)
        if family != socket.AF_UNIX:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(sockaddr)  # type: ignore[arg-type]
        self.sock.listen(16)
        self.address = self.sock.getsockname()

    # -- serving --------------------------------------------------------------

    def serve_forever(self) -> None:
        n = 0
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(client, n), daemon=True).start()
            n += 1

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self.serve_forever, daemon=True)
        t.start()
        return t

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass

    def wait_for(self, count: int, timeout: float) -> bool:
        """Wait until ``count`` connections have finished."""
        deadline = time.monotonic() + timeout
        with self._done:
            while len(self.records) < count:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._done.wait(left)
        return True

    # -- one connection -------------------------------------------------------

    def _handle(self, client: socket.socket, n: int) -> None:
        t0 = time.monotonic()
        rec = {"n": n, "up": bytearray(), "down": bytearray(), "closed_by": None, "error": None}
        try:
            server = _connect(self.target)
        except OSError as e:
            rec["error"] = f"connect: {e}"
            client.close()
            self._finish(rec, t0)
            return
        lock = threading.Lock()

        def pump(src: socket.socket, dst: socket.socket, key: str, who: str) -> None:
            while True:
                try:
                    data = src.recv(65536)
                except OSError:
                    data = b""  # a reset is the source ending its stream
                if not data:
                    with lock:
                        rec["closed_by"] = rec["closed_by"] or who
                    break
                rec[key] += data
                try:
                    dst.sendall(data)
                except OSError:
                    break  # the destination is gone; its own pump records it
            try:
                dst.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        up = threading.Thread(target=pump, args=(client, server, "up", "client"), daemon=True)
        down = threading.Thread(target=pump, args=(server, client, "down", "server"), daemon=True)
        up.start()
        down.start()
        up.join()
        down.join()
        client.close()
        server.close()
        self._finish(rec, t0)

    def _finish(self, rec: dict, t0: float) -> None:
        out = {
            "n": rec["n"],
            "up_hex": bytes(rec["up"]).hex(),
            "down_hex": bytes(rec["down"]).hex(),
            "closed_by": rec["closed_by"],
            "error": rec["error"],
            "elapsed_ms": round((time.monotonic() - t0) * 1000),
        }
        with self._done:
            self.records.append(out)
            self._done.notify_all()
        if self.on_done is not None:
            self.on_done(out)


def _writer(directory: str) -> Callable[[dict], None]:
    os.makedirs(directory, exist_ok=True)

    def write(rec: dict) -> None:
        path = os.path.join(directory, f"conn-{rec['n']}.json")
        with open(path + ".tmp", "w") as f:
            json.dump(rec, f)
        os.replace(path + ".tmp", path)

    return write


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("listen")
    p.add_argument("target")
    p.add_argument("--record", help="directory for one conn-<n>.json per connection")
    args = p.parse_args(argv)
    listen = parse_address(args.listen)
    if listen[0] == socket.AF_UNIX and os.path.exists(str(listen[1])):
        os.unlink(str(listen[1]))
    relay = Relay(
        listen, parse_address(args.target), _writer(args.record) if args.record else None
    )
    relay.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
