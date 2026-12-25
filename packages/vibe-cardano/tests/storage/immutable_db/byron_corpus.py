"""The Haskell-written preprod Byron chunks and the corrupted copies made from
them, shared by the replay test (``test_byron_chunks.py``) and the oracle
capture (``capture_byron_db_analyser.py``).

* ``tests/fixtures/haskell-db/preprod/immutable``: chunks ``00000``-``00003``
  (every Byron block of preprod: one EBB, 45 main blocks) exactly as
  cardano-node 11.2.4 wrote them (see the README there).
* ``tests/fixtures/haskell-db/preprod/db-analyser-validate-all.jsonl.gz``:
  for each mutation below, what ``db-analyser --db-validation
  validate-all-blocks`` (11.2.4) left: the ImmutableDB tip, the
  ImmutableDB trace and the SHA-256 of every file that differs from the
  fixture (``changed``) or is gone (``removed``).
* ``tests/fixtures/haskell-db/preprod/db-analyser-show-slot-block-no.txt``:
  db-analyser's ``BlockNo``/``SlotNo``/hash row of every block of the
  untouched chunks.

A mutation changes one chunk file of the four: ``bump`` adds 1 to one byte
and ``cut`` truncates the file, Haskell's ``Corrupt`` and ``DropLastBytes``
file corruptions (``corruptFile``,
vendor/ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Ouroboros/Storage/TestBlock.hs:913-944). Block
boundaries come from Haskell's secondary index, read here with
``int.from_bytes`` (no code under test).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

TESTS = Path(__file__).resolve().parents[2]
REPO = TESTS.parents[2]
PREPROD_DIR = TESTS / "fixtures/haskell-db/preprod"
FIXTURE_DIR = PREPROD_DIR / "immutable"
VECTORS = PREPROD_DIR / "db-analyser-validate-all.jsonl.gz"
META = PREPROD_DIR / "db-analyser-validate-all.meta.json"
ROWS = PREPROD_DIR / "db-analyser-show-slot-block-no.txt"
PREPROD_CONFIG = REPO / "tests/conformance/vectors/node/configs/preprod/config.json"

PREPROD_K = 2160
"""``protocolConsts.k`` of the preprod Byron genesis."""

EPOCH_SLOTS = 10 * PREPROD_K
"""``kEpochSlots`` (cardano-ledger Cardano/Chain/ProtocolConstants.hs:44-45)."""

CHUNKS = (0, 1, 2, 3)
EXTS = ("chunk", "primary", "secondary")

#: Blocks swept byte by byte: (chunk, block index): the EBB, a block with
#: transactions and an empty main block.
SWEPT = ((0, 0), (0, 2), (0, 1))


def name(chunk: int, ext: str) -> str:
    return f"{chunk:05d}.{ext}"


def fixture_files() -> dict[str, bytes]:
    return {name(c, e): (FIXTURE_DIR / name(c, e)).read_bytes() for c in CHUNKS for e in EXTS}


@dataclass(frozen=True, slots=True)
class RawEntry:
    """One 56-byte secondary entry, field by field (Secondary.hs ``Entry``)."""

    block_offset: int
    header_offset: int
    header_size: int
    checksum: int
    header_hash: bytes
    block_or_ebb: int
    """The slot of a block, or the epoch of an EBB."""


def entries(chunk: int) -> list[RawEntry]:
    data = (FIXTURE_DIR / name(chunk, "secondary")).read_bytes()
    assert len(data) % 56 == 0
    return [
        RawEntry(
            int.from_bytes(data[i : i + 8]),
            int.from_bytes(data[i + 8 : i + 10]),
            int.from_bytes(data[i + 10 : i + 12]),
            int.from_bytes(data[i + 12 : i + 16]),
            data[i + 16 : i + 48],
            int.from_bytes(data[i + 48 : i + 56]),
        )
        for i in range(0, len(data), 56)
    ]


def spans(chunk: int) -> list[tuple[int, int]]:
    """``(start, end)`` of every block of ``chunk``."""
    size = (FIXTURE_DIR / name(chunk, "chunk")).stat().st_size
    starts = [e.block_offset for e in entries(chunk)]
    return list(zip(starts, [*starts[1:], size], strict=True))


@dataclass(frozen=True, slots=True)
class Mutation:
    """``kind`` ``bump`` adds 1 to the byte at ``offset`` of the chunk file;
    ``cut`` keeps its first ``offset`` bytes.
    """

    chunk: int
    kind: str
    offset: int

    @property
    def id(self) -> str:
        return f"{self.kind}-{self.chunk}-{self.offset}"

    def apply(self, files: dict[str, bytes]) -> dict[str, bytes]:
        out = dict(files)
        key = name(self.chunk, "chunk")
        data = out[key]
        if self.kind == "bump":
            out[key] = (
                data[: self.offset]
                + bytes([(data[self.offset] + 1) % 256])
                + data[self.offset + 1 :]
            )
        elif self.kind == "cut":
            out[key] = data[: self.offset]
        else:
            raise ValueError(self.kind)
        return out


def _sampled(chunk: int, i: int) -> list[int]:
    """Offsets inside block ``i`` of ``chunk``: the envelope, the tag, the list
    heads, quarters of the header, the first body byte, the body's middle and
    its last two bytes.
    """
    start, end = spans(chunk)[i]
    e = entries(chunk)[i]
    h, hs = start + e.header_offset, e.header_size
    rel = {0, 1, 2, 3, 4, 5, hs // 4, hs // 2, 3 * hs // 4, hs - 1}
    out = {start + r for r in range(6)} | {h + r for r in rel if r < hs}
    body = h + hs
    out |= {body, body + (end - body) // 2, end - 2, end - 1}
    return sorted(o for o in out if start <= o < end)


def mutations() -> Iterator[Mutation]:
    """Every case: each byte of the swept blocks, the sampled offsets of every
    other block, and every block cut in its middle.
    """
    for chunk in CHUNKS:
        for i, (start, end) in enumerate(spans(chunk)):
            offsets = range(start, end) if (chunk, i) in SWEPT else _sampled(chunk, i)
            for off in offsets:
                yield Mutation(chunk, "bump", off)
            yield Mutation(chunk, "cut", start + (end - start) // 2)


def digests(files: dict[str, bytes]) -> dict[str, str]:
    return {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}


def file_changes(base: dict[str, str], left: dict[str, bytes]) -> dict[str, object]:
    """``left`` (the files after an open) against the fixture's digests ``base``:
    the files whose bytes differ or are new, and the files removed.
    """
    now = digests(left)
    return {
        "changed": {k: v for k, v in now.items() if base.get(k) != v},
        "removed": sorted(set(base) - set(now)),
    }
