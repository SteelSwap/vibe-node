"""The M7.0.11c live devnet chain's ImmutableDB and the damaged copies made from
it, shared by the replay test (``test_conway_live_chunks.py``) and the oracle
capture (``capture_conway_live_db_analyser.py``): the held "db-analyser
validate-all-blocks cross-check of the block chain" (M7.0.11c, VNODE-748).

* ``tests/conformance/vectors/block/devnet-live-chain/immutable``: node 1's
  ImmutableDB from M7.0.11c's two-node capture (``chaindb_capture.sh``):
  32 chunks of 50 slots (the devnet's Byron ``k = 5``), 45 Conway blocks,
  20 of them with a transaction, as cardano-node 11.2.4 wrote them
  (``chain.meta.json`` there).
* ``tests/conformance/vectors/block/devnet-live-validate-all/``: for each
  mutation below, what ``db-analyser --db-validation validate-all-blocks``
  (11.2.4) left: the ImmutableDB tip, the ImmutableDB trace and the SHA-256
  of every file that differs from the fixture (``changed``) or is gone
  (``removed``); and the untouched chain's ``--show-slot-block-no`` rows.

A mutation changes one file of the ImmutableDB:

* ``bump`` adds 1 to one byte and ``cut`` truncates the file, Haskell's
  ``Corrupt`` and ``DropLastBytes`` file corruptions (``corruptFile``,
  vendor/ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Ouroboros/Storage/TestBlock.hs:913-944);
  on a chunk file: every byte of the first block with a transaction (slot
  189), sampled offsets of every other block (more of a transaction's body)
  and every block cut in its middle; on an index file: the first entry's CRC
  byte (secondary) or offset byte (primary), and the last secondary entry cut;
* ``rm`` deletes the file (Haskell's ``DeleteFile``, the same module).

Block boundaries come from Haskell's secondary index, read here with
``int.from_bytes`` (no code under test).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

TESTS = Path(__file__).resolve().parents[2]
REPO = TESTS.parents[2]
CHAIN_DIR = REPO / "tests/conformance/vectors/block/devnet-live-chain"
FIXTURE_DIR = CHAIN_DIR / "immutable"
CONFIG = CHAIN_DIR / "env/configuration.yaml"
OUT_DIR = REPO / "tests/conformance/vectors/block/devnet-live-validate-all"
VECTORS = OUT_DIR / "validate-all.jsonl.gz"
META = OUT_DIR / "validate-all.meta.json"
ROWS = OUT_DIR / "show-slot-block-no.txt"

DEVNET_K = 5
"""``protocolConsts.k`` of the devnet's Byron genesis (``env/byron-genesis.json``)."""

EPOCH_SLOTS = 10 * DEVNET_K
"""``kEpochSlots``, the chunk size (``nodeImmutableDbChunkInfo``, InitStorage.hs:21-28)."""

EXTS = ("chunk", "primary", "secondary")
ENTRY = 56
"""A secondary index entry's size (Secondary.hs ``entrySize``)."""

SWEPT_SLOT = 189
"""The block swept byte by byte: the chain's first block with a transaction."""

#: Chunks whose index files are damaged: the first with blocks, one with three
#: blocks, one with four, and the last (the chunk being appended to).
INDEX_CHUNKS = (2, 8, 19, 31)


def name(chunk: int, ext: str) -> str:
    return f"{chunk:05d}.{ext}"


def chunks() -> tuple[int, ...]:
    return tuple(sorted(int(p.stem) for p in FIXTURE_DIR.glob("*.chunk")))


def fixture_files() -> dict[str, bytes]:
    return {name(c, e): (FIXTURE_DIR / name(c, e)).read_bytes() for c in chunks() for e in EXTS}


@dataclass(frozen=True, slots=True)
class RawEntry:
    """One 56-byte secondary entry, field by field (Secondary.hs ``Entry``)."""

    block_offset: int
    header_offset: int
    header_size: int
    checksum: int
    header_hash: bytes
    slot: int


def entries(chunk: int) -> list[RawEntry]:
    data = (FIXTURE_DIR / name(chunk, "secondary")).read_bytes()
    assert len(data) % ENTRY == 0
    return [
        RawEntry(
            int.from_bytes(data[i : i + 8]),
            int.from_bytes(data[i + 8 : i + 10]),
            int.from_bytes(data[i + 10 : i + 12]),
            int.from_bytes(data[i + 12 : i + 16]),
            data[i + 16 : i + 48],
            int.from_bytes(data[i + 48 : i + 56]),
        )
        for i in range(0, len(data), ENTRY)
    ]


def spans(chunk: int) -> list[tuple[int, int]]:
    """``(start, end)`` of every block of ``chunk``."""
    size = (FIXTURE_DIR / name(chunk, "chunk")).stat().st_size
    starts = [e.block_offset for e in entries(chunk)]
    if not starts:
        return []
    return list(zip(starts, [*starts[1:], size], strict=True))


@dataclass(frozen=True, slots=True)
class Mutation:
    """``bump`` adds 1 to the byte at ``offset`` of the file; ``cut`` keeps its
    first ``offset`` bytes; ``rm`` deletes it.
    """

    chunk: int
    ext: str
    kind: str
    offset: int = 0

    @property
    def id(self) -> str:
        return f"{self.kind}-{self.ext}-{self.chunk}-{self.offset}"

    def apply(self, files: dict[str, bytes]) -> dict[str, bytes]:
        out = dict(files)
        key = name(self.chunk, self.ext)
        data = out[key]
        if self.kind == "bump":
            out[key] = (
                data[: self.offset]
                + bytes([(data[self.offset] + 1) % 256])
                + data[self.offset + 1 :]
            )
        elif self.kind == "cut":
            out[key] = data[: self.offset]
        elif self.kind == "rm":
            del out[key]
        else:
            raise ValueError(self.kind)
        return out


def _sampled(chunk: int, i: int) -> list[int]:
    """Offsets inside block ``i`` of ``chunk``: the envelope, the tag, the list
    heads, quarters of the header, the first body byte, every 32nd byte of the
    body (a transaction's body, witnesses and validity flags), and its last
    two bytes.
    """
    start, end = spans(chunk)[i]
    e = entries(chunk)[i]
    h, hs = start + e.header_offset, e.header_size
    rel = {0, 1, 2, 3, 4, 5, hs // 4, hs // 2, 3 * hs // 4, hs - 1}
    out = {start + r for r in range(6)} | {h + r for r in rel if r < hs}
    body = h + hs
    out |= set(range(body, end, 32)) | {end - 2, end - 1}
    return sorted(o for o in out if start <= o < end)


def block_of(m: Mutation) -> tuple[int, int] | None:
    """``(chunk, block index)`` of a chunk-file mutation's byte, ``None`` for an
    index-file one.
    """
    if m.ext != "chunk":
        return None
    for i, (s, e) in enumerate(spans(m.chunk)):
        if s <= m.offset < e:
            return m.chunk, i
    raise ValueError(m)


def mutations() -> Iterator[Mutation]:
    """Every case (see the module docstring)."""
    for chunk in chunks():
        for i, (start, end) in enumerate(spans(chunk)):
            swept = entries(chunk)[i].slot == SWEPT_SLOT
            offsets = range(start, end) if swept else _sampled(chunk, i)
            for off in offsets:
                yield Mutation(chunk, "chunk", "bump", off)
            yield Mutation(chunk, "chunk", "cut", start + (end - start) // 2)
    for chunk in INDEX_CHUNKS:
        n = len(entries(chunk))
        yield Mutation(chunk, "secondary", "bump", 15)  # the first entry's CRC, last byte
        yield Mutation(chunk, "secondary", "cut", (n - 1) * ENTRY)
        yield Mutation(chunk, "secondary", "rm")
        yield Mutation(chunk, "primary", "bump", 1 + 4 * 1)  # the second offset's first byte
        yield Mutation(chunk, "primary", "rm")
    # A whole chunk file gone in the middle of the chain.
    yield Mutation(19, "chunk", "rm")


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
