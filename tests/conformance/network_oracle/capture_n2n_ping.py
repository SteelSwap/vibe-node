#!/usr/bin/env python3
"""Run cardano-cli 11.2.4 ``ping`` against vibe's N2N listener and freeze what it saw.

Module m7.7.4b (VNODE-691). ``cardano-cli ping`` is Haskell's own handshake
client (``cardano-diffusion/ping/Cardano/Network/Ping.hs``, the ``cardano-ping``
library 11.2.4 links): it proposes every ``NodeToNodeVersion`` it knows (V14,
V15 and a 5-field V16) with ``InitiatorOnlyDiffusionMode``,
``PeerSharingDisabled``, ``query`` in query mode and ``PerasSupported`` from
V16 (Ping.hs:1240-1257), decodes the reply with ``nodeToNodeHandshakeCodec``
and ``nodeToNodeVersionDataCodec`` (:1227-1235), and prints the version table
of a ``MsgQueryReply`` (:1280-1296) or runs keep-alive after an accept.

The script starts vibe's real listener (``vibe.cardano.node.inbound_server.
run_n2n_server``, no chain, magic ``MAGIC``, peer sharing on) behind a
recording TCP proxy on this machine, runs ``cardano-cli ping`` from the local
11.2.4 node image once per case, and writes, per case: the arguments, the
exit code, stdout and stderr, and every SDU on the wire both ways. So the
vectors hold Haskell-written bytes (the proposals) and Haskell's decode of
vibe's bytes (the printed tables and errors).

Run it under the docker lock, from the repository root::

    uv run python tests/conformance/network_oracle/capture_n2n_ping.py \\
        --out tests/conformance/vectors/network/n2n_ping.json

The container reaches the proxy as ``host.docker.internal``.
``tests/conformance/test_n2n_ping_vectors.py`` checks the frozen file and
skips while it is absent.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import socket
import struct
import subprocess
import time
from pathlib import Path

MAGIC = 42
IMAGE = "vibe-devnet-init:11.2.4"

#: label -> cardano-cli ping arguments (the address is appended).
CASES: dict[str, list[str]] = {
    "query": ["--mode", "query", "-m", str(MAGIC), "-j", "-q"],
    "query-wrong-magic": ["--mode", "query", "-m", "2", "-j"],
    "ping": ["--mode", "ping", "-c", "1", "-m", str(MAGIC), "-j", "-q"],
    "ping-wrong-magic": ["--mode", "ping", "-c", "1", "-m", "2", "-j"],
}


_ADDRESS = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b")


def _scrub(text: str) -> str:
    """Replace the proxy address ping prints (the container's view of this machine)."""
    return _ADDRESS.sub("<proxy>", text)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _sdus(stream: bytes, client: bool) -> list[dict]:
    """Split one direction's bytes into SDUs (network-mux Codec.hs:39-53)."""
    out, at = [], 0
    while at + 8 <= len(stream):
        _ts, word, n = struct.unpack(">IHH", stream[at : at + 8])
        out.append(
            {
                "from": "cli" if client else "vibe",
                "num": word & 0x7FFF,
                "initiator_dir": not word & 0x8000,
                "payload_hex": stream[at + 8 : at + 8 + n].hex(),
            }
        )
        at += 8 + n
    return out


class Proxy:
    """A TCP proxy that keeps both directions of every connection."""

    def __init__(self, target_port: int) -> None:
        self.target_port = target_port
        self.conns: list[dict] = []

    async def handle(self, cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
        rec = {"up": b"", "down": b"", "t0": time.monotonic(), "closed_by": None}
        self.conns.append(rec)
        sr, sw = await asyncio.open_connection("127.0.0.1", self.target_port)

        async def pump(r, w, key, who):
            try:
                while data := await r.read(65536):
                    rec[key] += data
                    w.write(data)
                    await w.drain()
                rec["closed_by"] = rec["closed_by"] or who
            except ConnectionError, OSError:
                rec["closed_by"] = rec["closed_by"] or who
            finally:
                w.close()

        await asyncio.gather(pump(cr, sw, "up", "cli"), pump(sr, cw, "down", "vibe"))


async def _run(out: Path, image: str) -> None:
    from vibe.cardano.node.inbound_server import run_n2n_server

    vibe_port, proxy_port = _free_port(), _free_port()
    shutdown = asyncio.Event()
    server = asyncio.create_task(
        run_n2n_server(
            "127.0.0.1", vibe_port, MAGIC, None, None, shutdown, None, peer_sharing=True
        )
    )
    proxy = Proxy(vibe_port)
    listener = await asyncio.start_server(proxy.handle, "127.0.0.1", proxy_port)
    await asyncio.sleep(0.5)
    version = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "cardano-cli", image, "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    rows = []
    for label, args in CASES.items():
        n = len(proxy.conns)
        cmd = [
            "docker",
            "run",
            "--rm",
            "--entrypoint",
            "cardano-cli",
            image,
            "ping",
            *args,
            f"host.docker.internal:{proxy_port}",
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), 120)
        await asyncio.sleep(0.5)
        conns = proxy.conns[n:]
        rows.append(
            {
                "label": label,
                "args": args,
                "exit_code": proc.returncode,
                "stdout": _scrub(stdout.decode(errors="replace")),
                "stderr": _scrub(stderr.decode(errors="replace")),
                "connections": [
                    {
                        "closed_by": c["closed_by"],
                        "sdus": _sdus(c["up"], True) + _sdus(c["down"], False),
                    }
                    for c in conns
                ],
            }
        )
        print(json.dumps({k: rows[-1][k] for k in ("label", "exit_code", "stdout", "stderr")}))
    listener.close()
    shutdown.set()
    await asyncio.wait_for(server, 30)
    doc = {
        "captured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "cardano_cli_version": version,
        "image": image,
        "vibe_network_magic": MAGIC,
        "vibe_peer_sharing": True,
        "script": "tests/conformance/network_oracle/capture_n2n_ping.py",
        "cases": rows,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--image", default=IMAGE)
    args = ap.parse_args()
    asyncio.run(_run(args.out, args.image))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
