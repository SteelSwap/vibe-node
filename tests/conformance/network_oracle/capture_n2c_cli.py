#!/usr/bin/env python3
"""Run cardano-cli 11.2.4 against vibe's N2C listener and freeze what it saw.

Module m7.8.1c (EVID-1), the vibe half of the cardano-cli handshake
differential. The same :data:`CASES` (``infra/ledger-oracle/scripts/n2c_cli_capture.py``,
whose one capture run also records them against a live 11.2.4 node, the
Haskell half) are run with the same binary against vibe's real listener
(:func:`vibe.cardano.node.inbound_server.run_n2c_server`, magic 42, no chain).

The wire path, per case::

    cardano-cli --AF_UNIX--> relay (container, /ipc/node.socket)
        --TCP host.docker.internal:<port>--> recording relay (this side)
        --AF_UNIX--> run_n2c_server

Both relays are ``unix_tcp_relay.py`` (byte-transparent, half-closes passed
on): a host Unix socket does not cross into a container on every Docker host,
so the capture script's ``RecordingProxy`` (Unix to Unix, which the Haskell
half uses inside its container) cannot be used here. The host relay's record
is split into SDUs by the capture script's own parser
(``relay_connection``) and written in its row format
(``handshake_connection``), so both halves' rows are made by the same code.
cardano-cli connects to an ``AF_UNIX`` address, so it speaks N2C
(Ping.hs:1158-1162), at the same path as on the Haskell half. Per case: the
arguments, exit code, stdout and stderr, every SDU on the wire both ways and
which side ended its stream first.

Run it under the docker lock, from the repository root::

    uv run python tests/conformance/network_oracle/capture_n2c_cli.py \\
        --out tests/conformance/vectors/network/n2c_cli_vibe.json

``tests/conformance/test_n2c_cli_handshake_vectors.py`` checks the frozen file
and skips while it is absent.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from vibe.tools.oracle.n2c_cli import capture_module

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))

import unix_tcp_relay as relay_mod  # noqa: E402

cases = capture_module()

#: cardano-ledger's Conway golden tx (tests/conformance/helpers.py ``CONWAY_GOLDEN_TX``).
GOLDEN_TX = ROOT / "vendor/cardano-ledger/eras/conway/impl/golden/tx.cbor"

#: In the container: start the relay, wait for its socket, run cardano-cli and
#: give the relay a moment to pass the close on before the container ends.
_SHELL = (
    'python3 "$RELAY" "$SOCK" "$TARGET" >/dev/null 2>&1 & '
    'i=0; while [ ! -S "$SOCK" ] && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i+1)); done; '
    'timeout "$CLI_TIMEOUT" cardano-cli "$@"; rc=$?; sleep 1; exit "$rc"'
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _docker(image: str, port: int, relay_dir: Path, tx_dir: Path, args: list[str]) -> list[str]:
    return [
        "docker",
        "run",
        "--rm",
        "-e",
        "HOME=/tmp",
        "--tmpfs",
        "/ipc:mode=1777",
        "-v",
        f"{relay_dir}:/relay:ro",
        "-v",
        f"{tx_dir}:/tx:ro",
        "-e",
        f"RELAY={cases.RELAY}",
        "-e",
        f"SOCK={cases.SOCKET}",
        "-e",
        f"TARGET=host.docker.internal:{port}",
        "-e",
        f"CLI_TIMEOUT={cases.CLI_TIMEOUT_S}",
        "--entrypoint",
        "sh",
        image,
        "-c",
        _SHELL,
        "sh",
        *args,
    ]


async def _run(out: Path, image: str) -> None:
    from vibe.cardano.node.inbound_server import run_n2c_server

    work = Path(tempfile.mkdtemp(prefix="n2c-cli-"))
    try:
        vibe_sock = str(work / "vibe.socket")
        relay_dir = work / "relay"
        relay_dir.mkdir()
        shutil.copy(HERE / "unix_tcp_relay.py", relay_dir / "unix_tcp_relay.py")
        tx_dir = work / "tx"
        tx_dir.mkdir()
        (tx_dir / Path(cases.TX_FILE).name).write_text(cases.tx_envelope(GOLDEN_TX.read_bytes()))

        shutdown = asyncio.Event()
        server = asyncio.create_task(
            run_n2c_server(vibe_sock, cases.MAGIC, None, None, None, shutdown)
        )
        while not os.path.exists(vibe_sock):
            await asyncio.sleep(0.05)
        port = _free_port()
        proxy = relay_mod.Relay((socket.AF_INET, ("127.0.0.1", port)), (socket.AF_UNIX, vibe_sock))
        proxy.start()

        def cli(*argv: str) -> str:
            return subprocess.run(
                ["docker", "run", "--rm", "--entrypoint", "cardano-cli", image, *argv],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

        cli_version = cli("--version")
        image_id = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        rows = []
        for label, args in cases.CASES.items():
            before = len(proxy.records)
            proc = await asyncio.create_subprocess_exec(
                *_docker(image, port, relay_dir, tx_dir, args),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), cases.CLI_TIMEOUT_S + 60)
            deadline = time.monotonic() + cases.DRAIN_TIMEOUT
            while len(proxy.records) <= before and time.monotonic() < deadline:
                await asyncio.sleep(0.2)
            await asyncio.sleep(0.5)
            rows.append(
                {
                    "label": label,
                    "args": args,
                    "exit_code": proc.returncode,
                    "timed_out": proc.returncode == 124,
                    "stdout": stdout.decode(errors="replace"),
                    "stderr": stderr.decode(errors="replace"),
                    "connections": [
                        cases.handshake_connection(cases.relay_connection(c))
                        for c in proxy.records[before:]
                    ],
                    "server_running": not server.done(),
                }
            )
            print({k: rows[-1][k] for k in ("label", "exit_code", "stdout", "stderr")})
        proxy.close()
        shutdown.set()
        await asyncio.wait_for(server, 30)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    doc = {
        "captured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "half": "vibe",
        "server": "vibe.cardano.node.inbound_server.run_n2c_server",
        "cardano_cli_version": cli_version,
        "image": image,
        "image_id": image_id,
        "network_magic": cases.MAGIC,
        "script": "tests/conformance/network_oracle/capture_n2c_cli.py",
        "cases": rows,
    }
    import json

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--image", default=cases.IMAGE)
    args = ap.parse_args()
    asyncio.run(_run(args.out, args.image))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
