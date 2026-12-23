"""Print the chain tip of each node, as the node itself reports it over N2N.

Runs inside the devnet-init container (stdlib only, Debian's python3 3.13) on
the compose network, next to ``probe_header_pv.py``, whose mux and CBOR code
it reuses. For each ``HOST:PORT`` it does the N2N handshake (V14/V15,
initiator-only) and one chain-sync ``MsgFindIntersect [Origin]``; the reply,
``MsgIntersectFound [5, point, tip]`` (or ``MsgIntersectNotFound [6, tip]``),
carries the server's tip ``[[slot, hash], blockNo]``
(ouroboros-network ``Ouroboros.Network.Protocol.ChainSync.Codec``,
``encodeTip``). The same question is asked of the Haskell nodes and of
vibe-node, so the answers compare directly.

Usage: probe_tip.py MAGIC HOST:PORT [HOST:PORT ...]
Prints one JSON object ``{"tips": {HOST: {"slot", "hash", "block_no"} |
{"error": ...}}}``; an empty chain is ``{"origin": true}``.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_header_pv import CHAIN_SYNC, HANDSHAKE, Mux, enc  # noqa: E402

TIMEOUT_S = 10.0


def tip_of(host: str, port: int, magic: int) -> dict:
    """The tip ``host:port`` reports, or ``{"error": ...}``."""
    try:
        mux = Mux(host, port)
    except OSError as exc:
        return {"error": f"connect: {exc}"}
    try:
        mux.sock.settimeout(TIMEOUT_S)
        params = [magic, True, 0, False]
        mux.send(HANDSHAKE, enc([0, {14: params, 15: params}]))
        reply = mux.recv(HANDSHAKE)
        if not (isinstance(reply, list) and reply[0] == 1):
            return {"error": f"handshake refused: {reply!r}"[:300]}
        mux.send(CHAIN_SYNC, enc([4, [[]]]))  # FindIntersect [Origin]
        msg = mux.recv(CHAIN_SYNC)
        if not isinstance(msg, list) or msg[0] not in (5, 6):
            return {"error": f"unexpected chain-sync reply: {msg!r}"[:300]}
        tip = msg[2] if msg[0] == 5 else msg[1]
        point, block_no = tip[0], tip[1]
        if not point:
            return {"origin": True, "block_no": block_no}
        slot, block_hash = point[0], point[1]
        return {"slot": slot, "hash": block_hash.hex(), "block_no": block_no}
    except (TimeoutError, OSError, ConnectionError, ValueError, IndexError, TypeError) as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        try:
            mux.sock.close()
        except OSError:
            pass


def main(argv: list[str]) -> int:
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    magic = int(argv[1])
    tips = {}
    for target in argv[2:]:
        host, _, port = target.rpartition(":")
        tips[host] = tip_of(host, int(port), magic)
    print(json.dumps({"tips": tips}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
