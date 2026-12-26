#!/usr/bin/env python3
"""Run cardano-cli 11.2.4 against a live cardano-node 11.2.4 over N2C and record what it saw.

Module m7.8.1c (EVID-1), the Haskell half of the cardano-cli differential.
The vibe half, ``tests/conformance/network_oracle/capture_n2c_cli.py``, runs
the same :data:`CASES` with the same binary against vibe's N2C listener;
``tests/conformance/test_n2c_cli_vectors.py`` compares the two. This module is
also where both halves take the case list and the SDU splitter from, so they
cannot drift apart.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
Debian's python3; standard library only), through ``n2c_cli_devnet.sh``
under the devnet lock, like m7.8.1a's ``n2c_handshake_capture.py``:

1. ``apply_tx_corpus.chain`` and ``apply_tx_corpus.observer``: a fresh
   ``conway`` environment at network magic 42, a short forged chain and a
   peerless, non-forging node on it;
2. the recording relay (``unix_tcp_relay.py``, mounted at ``/relay``) listens
   on :data:`SOCKET` and forwards to the node's socket, so cardano-cli sees an
   ``AF_UNIX`` address at the same path as on the vibe half (``WithHost``
   prints ``show`` of it, Ping.hs:1420-1432);
3. per case: ``cardano-cli <args>``, its exit code, stdout and stderr, and the
   relay's record of the connection (both directions, who ended first).

Output in ``--out``: ``n2c_cli_haskell.json``. Copy it to
``tests/conformance/vectors/network/``.

What cardano-cli does (vendor/ouroboros-network at the 11.2.4 pin,
cardano-diffusion/ping/Cardano/Network/Ping.hs): an ``AF_UNIX`` address is
``NodeToClient`` (:1158-1162); it proposes ``foldMapVersions`` over every
``NodeToClientVersion`` (``[minBound .. maxBound]`` = ``[NodeToClientV_23]``)
with ``NodeToClientVersionData {networkMagic = -m, query = mode == query}``
(:1258-1270); a refusal is ``HandshakeException`` (:1276-1281); a
``MsgQueryReply`` prints one ``LogNodeToClientVersionData`` per version
(:1285-1298); after an accept N2C ``ping`` mode does nothing more
(:1389-1392). ``query tip`` and ``transaction submit`` connect through
cardano-api with the same handshake client.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

MAGIC = 42
#: The socket path cardano-cli is given on both halves.
SOCKET = "/ipc/node.socket"
#: The transaction file ``submit-wrong-magic`` reads on both halves.
TX_FILE = "/tx/tx.json"
#: Where both halves mount ``unix_tcp_relay.py``.
RELAY = "/relay/unix_tcp_relay.py"
#: The image both halves run cardano-cli from.
IMAGE = "vibe-devnet-init:11.2.4"
#: Seconds to wait for a connection to end after cardano-cli exits. A version
#: query is held 20 s by the server (``handshake_QUERY_SHUTDOWN_DELAY``,
#: ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake.hs:279-283).
CONN_WAIT_S = 30.0
#: Seconds cardano-cli may run (coreutils ``timeout``, exit code 124). Only
#: ``query-tip`` against a vibe listener with no ledger can hit it: the
#: handshake is all that case compares.
CLI_TIMEOUT_S = 20

#: label -> cardano-cli arguments. Magic 42 is the server's; 2 and 43 are not.
CASES: dict[str, list[str]] = {
    "ping-query": ["ping", "--mode", "query", "-m", str(MAGIC), "-j", "-q", SOCKET],
    "ping-query-text": ["ping", "--mode", "query", "-m", str(MAGIC), "-q", SOCKET],
    "ping-query-wrong-magic": ["ping", "--mode", "query", "-m", "2", "-j", SOCKET],
    "ping-handshake": ["ping", "--mode", "ping", "-m", str(MAGIC), "-j", SOCKET],
    "ping-handshake-wrong-magic": ["ping", "--mode", "ping", "-m", "2", "-j", SOCKET],
    "query-tip-wrong-magic": ["query", "tip", "--socket-path", SOCKET, "--testnet-magic", "43"],
    "submit-wrong-magic": [
        "conway",
        "transaction",
        "submit",
        "--socket-path",
        SOCKET,
        "--testnet-magic",
        "43",
        "--tx-file",
        TX_FILE,
    ],
    "query-tip": ["query", "tip", "--socket-path", SOCKET, "--testnet-magic", str(MAGIC)],
}


def tx_envelope(tx_cbor: bytes) -> str:
    """cardano-api's text envelope of a Conway tx, as ``vibe.tools.oracle.toolbox.text_envelope_tx``."""
    return json.dumps({"type": "Tx ConwayEra", "description": "", "cborHex": tx_cbor.hex()})


def split_sdus(stream: bytes, from_client: bool) -> list[dict]:
    """Split one direction's bytes into SDUs.

    The header is a u32 timestamp, then a u16 of the direction bit (set for
    the responder) and the mini-protocol number, then a u16 payload length,
    big endian (network-mux/src/Network/Mux/Codec.hs:39-53). Trailing bytes
    of a cut-off SDU are kept as ``partial_hex``.
    """
    out, at = [], 0
    while at + 8 <= len(stream):
        _ts, word, n = struct.unpack(">IHH", stream[at : at + 8])
        out.append(
            {
                "from": "cli" if from_client else "server",
                "num": word & 0x7FFF,
                "initiator_dir": not word & 0x8000,
                "payload_hex": stream[at + 8 : at + 8 + n].hex(),
            }
        )
        at += 8 + n
    if at < len(stream):
        out.append({"from": "cli" if from_client else "server", "partial_hex": stream[at:].hex()})
    return out


def connection_row(rec: dict) -> dict:
    """A relay record as a vectors row: who ended first, and the SDUs both ways."""
    return {
        "closed_by": rec["closed_by"],
        "error": rec["error"],
        "sdus": split_sdus(bytes.fromhex(rec["up_hex"]), True)
        + split_sdus(bytes.fromhex(rec["down_hex"]), False),
    }


# ---------------------------------------------------------------------------
# The Haskell half (inside the devnet-init container)
# ---------------------------------------------------------------------------


def _records(directory: Path) -> list[dict]:
    return [
        json.loads(p.read_text())
        for p in sorted(directory.glob("conn-*.json"), key=lambda p: int(p.stem[5:]))
    ]


def capture(out: Path, tx_cbor: Path) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import apply_tx_corpus as corpus

    Path(TX_FILE).write_text(tx_envelope(tx_cbor.read_bytes()))
    corpus.chain(out)
    with corpus.observer(out) as (node, cli_env, _tip, _log):
        node_socket = cli_env[-1]
        conns = out / "conns"
        relay = subprocess.Popen(
            ["python3", RELAY, SOCKET, "unix:" + node_socket, "--record", str(conns)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.time() + 30
            while not os.path.exists(SOCKET) and time.time() < deadline:
                time.sleep(0.1)
            rows = []
            for label, args in CASES.items():
                before = len(_records(conns)) if conns.exists() else 0
                r = subprocess.run(
                    ["timeout", str(CLI_TIMEOUT_S), "cardano-cli", *args],
                    capture_output=True,
                    text=True,
                    timeout=CLI_TIMEOUT_S + 30,
                )
                deadline = time.time() + CONN_WAIT_S
                while time.time() < deadline:
                    if conns.exists() and len(_records(conns)) > before:
                        break
                    time.sleep(0.2)
                time.sleep(0.5)
                new = _records(conns)[before:] if conns.exists() else []
                rows.append(
                    {
                        "label": label,
                        "args": args,
                        "exit_code": r.returncode,
                        "timed_out": r.returncode == 124,
                        "stdout": r.stdout,
                        "stderr": r.stderr,
                        "connections": [connection_row(c) for c in new],
                        "server_running": node.poll() is None,
                    }
                )
                print(json.dumps({k: rows[-1][k] for k in ("label", "exit_code", "stdout")}))
        finally:
            relay.terminate()
            relay.wait(timeout=10)
        cli_version = corpus.run("cardano-cli", "--version").stdout.strip()
        node_version = corpus.run("cardano-node", "--version").stdout.strip()
    doc = {
        "captured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "half": "haskell",
        "server": "cardano-node",
        "node_version": node_version,
        "cardano_cli_version": cli_version,
        "image": IMAGE,
        "image_id": os.environ.get("VIBE_IMAGE_ID", ""),
        "network_magic": MAGIC,
        "script": "infra/ledger-oracle/scripts/n2c_cli_capture.py",
        "cases": rows,
    }
    (out / "n2c_cli_haskell.json").write_text(json.dumps(doc, indent=2) + "\n")


def main() -> int:
    import argparse

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--tx-cbor", type=Path, required=True, help="the Conway golden tx.cbor")
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    capture(args.out, args.tx_cbor)
    os.system(f"chmod -R a+rX {args.out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    sys.exit(main())
