"""Read-only access to a Haskell cardano-node database already on this machine.

The benchmarks take their shapes from real chain data: a preview (or any network)
``db`` directory written by a Haskell node, passed with ``--db`` or the
``VIBE_BENCH_DB`` environment variable. Nothing here writes to it, and nothing from it
is copied into the repository; only counts and timings are recorded.

Layout read (ouroboros-consensus, 11.2.4 pins):

* ``ledger/<slot>/tables/tvar``: the ``utxohd-mem`` LedgerDB V2 tables file, a CBOR
  list of one map from MemPack ``TxIn`` bytes to MemPack ``TxOut`` bytes
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs,
  ``implTakeHandleSnapshot`` / ``valuesMKEncoder``;
  vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding.hs:109-110).
* ``ledger/<slot>/state``: the ``ExtLedgerState`` without its UTxO.
* ``immutable/NNNNN.{chunk,primary,secondary}``: ImmutableDB chunks.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path


def db_path(arg: str | None) -> Path:
    """The Haskell ``db`` directory from ``--db`` or ``VIBE_BENCH_DB``."""
    p = arg or os.environ.get("VIBE_BENCH_DB")
    if not p:
        raise SystemExit("pass --db <haskell-node db dir> or set VIBE_BENCH_DB")
    path = Path(p).expanduser()
    if not (path / "immutable").is_dir():
        raise SystemExit(f"{path} has no immutable/ directory")
    return path


def latest_snapshot(db: Path) -> Path:
    """The newest ``ledger/<slot>`` snapshot directory."""
    snaps = sorted(
        (p for p in (db / "ledger").iterdir() if p.name.isdigit()), key=lambda p: int(p.name)
    )
    if not snaps:
        raise SystemExit(f"no ledger snapshot under {db / 'ledger'}")
    return snaps[-1]


def _head(buf: bytes | memoryview, i: int) -> tuple[int, int, int]:
    """CBOR initial byte: (major, argument, next offset). Indefinite → argument -1."""
    ib = buf[i]
    major, ai = ib >> 5, ib & 0x1F
    i += 1
    if ai < 24:
        return major, ai, i
    if ai == 31:
        return major, -1, i
    n = 1 << (ai - 24)
    return major, int.from_bytes(buf[i : i + n], "big"), i + n


def iter_tables(snapshot: Path) -> Iterator[tuple[bytes, bytes]]:
    """Yield (MemPack TxIn, MemPack TxOut) pairs from ``tables/tvar`` in file order."""
    buf = (snapshot / "tables" / "tvar").read_bytes()
    major, n, i = _head(buf, 0)
    if major != 4 or n != 1:
        raise ValueError("tvar: expected a one-element list")
    major, count, i = _head(buf, i)
    if major != 5:
        raise ValueError("tvar: expected a map")
    seen = 0
    while count < 0 or seen < count:
        if count < 0 and buf[i] == 0xFF:
            return
        _, kn, i = _head(buf, i)
        k = buf[i : i + kn]
        i += kn
        _, vn, i = _head(buf, i)
        v = buf[i : i + vn]
        i += vn
        seen += 1
        yield k, v


def iter_chunk_blocks(db: Path, chunk: int) -> Iterator[bytes]:
    """Raw block bytes of one ImmutableDB chunk, split with its secondary index.

    Secondary entry (56 bytes): blockOffset Word64, headerOffset Word16,
    headerSize Word16, checksum Word32, headerHash 32 bytes, blockOrEBB Word64
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index/Secondary.hs).
    """
    sec = (db / "immutable" / f"{chunk:05d}.secondary").read_bytes()
    data = (db / "immutable" / f"{chunk:05d}.chunk").read_bytes()
    offs = [int.from_bytes(sec[j : j + 8], "big") for j in range(0, len(sec), 56)]
    offs.append(len(data))
    for a, b in zip(offs, offs[1:], strict=False):
        yield data[a:b]


def secondary_entries(db: Path, chunk: int) -> list[tuple[int, int, int, int, bytes, int]]:
    """Decoded secondary index entries of one chunk (same layout as above)."""
    sec = (db / "immutable" / f"{chunk:05d}.secondary").read_bytes()
    out = []
    for j in range(0, len(sec), 56):
        e = sec[j : j + 56]
        out.append(
            (
                int.from_bytes(e[0:8], "big"),
                int.from_bytes(e[8:10], "big"),
                int.from_bytes(e[10:12], "big"),
                int.from_bytes(e[12:16], "big"),
                bytes(e[16:48]),
                int.from_bytes(e[48:56], "big"),
            )
        )
    return out


def chunk_numbers(db: Path) -> list[int]:
    return sorted(int(p.stem) for p in (db / "immutable").glob("*.chunk"))
