#!/usr/bin/env python3
"""Record what a live Haskell node does with each adversarial mux script.

Runs every script of ``mux_peer.SCRIPTS`` against a Haskell node's
node-to-node port (a fresh connection per script: an accepted handshake, the
script's SDUs, then up to ``--settle`` seconds watching the connection) and
writes the outcomes as JSON. ``test_mux_teardown.py`` compares vibe-node's
outcomes with this file, and skips while it is absent.

Standard library only; runs on the devnet host's own python3 (3.11+), under
the devnet lock, against one of the devnet's Haskell 11.2.4 nodes::

    python3 tests/conformance/network_oracle/capture_mux_teardown.py \\
        --target <haskell-host>:<n2n-port> --magic <devnet-magic> \\
        --node-version 11.2.4 \\
        --out tests/conformance/network_oracle/vectors/mux_teardown.json

The Haskell node's own trace should show one ``MuxErrored`` (or
``ConnectionHandler`` error) line per torn-down script, naming the mux error:
``UnknownMiniProtocol``, ``IngressQueueOverRun`` or ``SDUDecodeError``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mux_peer  # noqa: E402


async def _capture(host: str, port: int, magic: int, settle: float) -> list[dict]:
    out = []
    for script in mux_peer.SCRIPTS:
        try:
            result = await mux_peer.run_script(host, port, magic, script, settle=settle)
        except (OSError, TimeoutError, RuntimeError) as exc:
            result = {"script": script.name, "error": f"{type(exc).__name__}: {exc}"}
        result["haskell_ref"] = script.haskell_ref
        out.append(result)
        # Let the node's connection manager settle between connections.
        await asyncio.sleep(1.0)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", required=True, help="host:port of a Haskell N2N listener")
    ap.add_argument("--magic", type=int, required=True)
    ap.add_argument("--settle", type=float, default=5.0)
    ap.add_argument("--node-version", default="")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    host, _, port = args.target.rpartition(":")
    results = asyncio.run(_capture(host, int(port), args.magic, args.settle))
    doc = {
        "captured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "node_version": args.node_version,
        "settle_s": args.settle,
        "results": results,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=2) + "\n")
    print(json.dumps(doc, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
