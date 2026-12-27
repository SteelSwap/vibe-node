"""Decode speed of Conway blocks with typed transaction parts (plan module m7.1.12b).

Input: the 460 Conway blocks of the Haskell-written preview ImmutableDB chunks
30380-30382 (``packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable``),
as stored on disk (``[7, block]``). Best of ``--runs`` passes over all of them.

Modes (one process each, so the libraries never share an interpreter):

* default: vibe's decoders. ``strict`` is the node's strict block codec
  (``decode_disk_block_strict`` with Conway's ``TX_PARTS``: header, segments and
  every transaction part decoded and typed); ``raw_parts`` is the same block decoder
  with the parts kept as raw slices (m7.1.12a); ``skip_term`` only walks each
  block's CBOR.
* ``--cbor2pure``: ``cbor2pure.loads`` of the same bytes, the generic-term baseline
  that module 1.1 measured before 1.1c removed it
  (docs/development/subsystems/serialization.md, "Decode speed"). Run it in an
  environment that has ``cbor2pure`` and nothing of vibe, e.g.
  ``uv run --no-project --with cbor2pure python benchmarks/block_decode/conway_block_decode.py --cbor2pure``.

Prints one JSON object: bytes, blocks, transactions and, per mode, the best time
in milliseconds and MB/s.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from collections.abc import Callable
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
CHUNKS = (30380, 30381, 30382)


def conway_blocks() -> list[bytes]:
    out = []
    for c in CHUNKS:
        data = (IMMUTABLE / f"{c:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{c:05d}.secondary").read_bytes()
        offs = [int.from_bytes(sec[i : i + 8], "big") for i in range(0, len(sec), 56)]
        offs.append(len(data))
        for a, b in zip(offs, offs[1:], strict=False):
            if data[a] == 0x82 and data[a + 1] == 7:
                out.append(data[a:b])
    return out


def best(fn: Callable[[], object], runs: int) -> float:
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t0)
    return min(times)


def vibe_modes(blocks: list[bytes]) -> tuple[dict[str, Callable[[], object]], int]:
    from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.ledger.eras import block as lb
    from vibe.cardano.ledger.eras.conway.block_body import conway_block_txs
    from vibe.cardano.protocol.praos.header import decode_header
    from vibe.cardano.serialization import cardano_block as cb

    if cb._HEADER_DECODERS[CardanoEra.CONWAY] is cb._DEFAULT_HEADER_DECODERS[CardanoEra.CONWAY]:
        cb.register_header_decoder(CardanoEra.CONWAY, lambda d, _c: decode_header(d))
    lb.register_block_decoders()
    v0, v9 = Version(0), lb.era_version("Conway")
    ledger = [decode_full(v0, "CardanoBlock", cb.decode_disk_block, b).raw for b in blocks]
    ntx = sum(
        len(
            conway_block_txs(
                decode_full(v0, "CardanoBlock", cb.decode_disk_block_strict, b)[1].block_body
            )
        )
        for b in blocks
    )

    def strict() -> None:
        for b in blocks:
            decode_full(v0, "CardanoBlock", cb.decode_disk_block_strict, b)

    def raw_parts() -> None:
        for r in ledger:
            decode_full(v9, "Block", lambda d: lb.decode_block(d, "Conway"), r)

    def skip_term() -> None:
        for b in blocks:
            VersionedDecoder(b, v9).skip_term()  # type: ignore[attr-defined]

    return {"strict": strict, "raw_parts": raw_parts, "skip_term": skip_term}, ntx


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cbor2pure", action="store_true", help="time cbor2pure.loads only")
    p.add_argument("--runs", type=int, default=5)
    args = p.parse_args(argv)
    blocks = conway_blocks()
    size = sum(map(len, blocks))
    if args.cbor2pure:
        import cbor2pure

        modes = {"cbor2pure_loads": lambda: [cbor2pure.loads(b) for b in blocks]}
        ntx = None
    else:
        modes, ntx = vibe_modes(blocks)
    out: dict[str, object] = {
        "python": platform.python_version(),
        "blocks": len(blocks),
        "transactions": ntx,
        "bytes": size,
        "runs": args.runs,
    }
    for name, fn in modes.items():
        t = best(fn, args.runs)
        out[name] = {"ms": round(t * 1e3, 1), "mb_per_s": round(size / t / 1e6, 2)}
    json.dump(out, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
