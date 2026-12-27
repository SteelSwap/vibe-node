"""``getHeader`` of the extended ledger's block (m7.3.8e, VNODE-646, CPH-M1 prep).

``consensus.ledger.extended._get_header`` is ``getHeader`` of the hard fork
block (``HardForkHeader . oneEraBlockHeader . getHardForkBlock``,
HardFork/Combinator/Block.hs:58-60; ``getHeader`` of ``ShelleyBlock``,
Shelley/Ledger/Block.hs:211-216) for every block shape the ledger is handed:
a raw ``CardanoBlock`` (the era block's bytes), a decoded block-fetch
``HardForkBlock``, and a block with its own ``get_header()`` (ChainSel's
``HardForkDbBlock``).

Evidence (frozen, Haskell-written; no live oracle):

* the Shelley-based blocks of the preview ImmutableDB fixture (Alonzo and
  Conway) and of the devnet Conway chain (``tests/conformance/vectors/block``),
  both written by an 11.2.4 node. For each, the header ``_get_header`` gives
  has the bytes the secondary index locates (``headerOffset``/``headerSize``,
  written by Haskell's ``getHfcBinaryBlockInfo``), equals what the era's header
  decoder (``decodeShelleyHeader``, through the VolatileDB codec's
  ``decodeDiskDep``) gives for those bytes, and its hash is the index's
  ``headerHash``;
* the three block shapes give the same header;
* a preprod Byron block in a decoded hard fork block gives Byron's
  ``getHeader``; a raw Byron ``CardanoBlock`` raises ``ByronBlockNotSupported``
  (DEFER-LOW) and a Dijkstra one ``UnsupportedEra``.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.consensus.byron import serialisation as bs
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    UnsupportedEra,
    era_name,
)
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.ledger.extended import _get_header
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block
from vibe.cardano.consensus.shelley.block import ShelleyHeader, p_header_hash
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.serialization.cardano_block import CardanoBlock, NestedCtxt
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

pytestmark = pytest.mark.golden

REPO = Path(__file__).resolve().parents[4]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/haskell-db"
PREVIEW = FIXTURES / "preview/immutable"
PREPROD = FIXTURES / "preprod/immutable"
DEVNET = REPO / "tests/conformance/vectors/block/devnet-conway-chain/immutable"

#: A secondary-index entry (Index/Secondary.hs:62-75): ``blockOffset`` Word64,
#: ``headerOffset`` Word16, ``headerSize`` Word16, ``checksum`` Word32,
#: ``headerHash`` 32 bytes, ``blockOrEBB`` Word64; big-endian.
ENTRY = struct.Struct(">QHHI32sQ")


@dataclass(frozen=True, slots=True)
class IndexedBlock:
    """A block an 11.2.4 node wrote, with what its secondary index says of it."""

    label: str
    raw: bytes  # the disk encoding ``[tag, era block]``
    header_offset: int
    header_size: int
    header_hash: bytes
    slot: int

    @property
    def header_bytes(self) -> bytes:
        return self.raw[self.header_offset : self.header_offset + self.header_size]


def _read(directory: Path, name: str) -> list[IndexedBlock]:
    out = []
    for sec in sorted(directory.glob("*.secondary")):
        index = sec.read_bytes()
        chunk = sec.with_suffix(".chunk").read_bytes()
        entries = [ENTRY.unpack_from(index, i) for i in range(0, len(index), ENTRY.size)]
        for j, (off, h_off, h_size, _crc, h_hash, slot) in enumerate(entries):
            end = entries[j + 1][0] if j + 1 < len(entries) else len(chunk)
            out.append(
                IndexedBlock(f"{name}/{sec.stem}/{j}", chunk[off:end], h_off, h_size, h_hash, slot)
            )
    return out


def _cardano_block(b: IndexedBlock) -> CardanoBlock:
    return decode_full(Version(0), "CardanoBlock", cb.decode_disk_block, b.raw)


@pytest.fixture(scope="module")
def shelley_based() -> list[tuple[IndexedBlock, CardanoBlock]]:
    """Every Shelley-based block of the preview fixture and of the devnet chain."""
    out = []
    for directory, name in ((PREVIEW, "preview"), (DEVNET, "devnet")):
        if not directory.is_dir():
            pytest.skip(f"{directory} is missing")
        for b in _read(directory, name):
            blk = _cardano_block(b)
            if blk.era_index != 0:
                out.append((b, blk))
    return out


def _era_header_from_bytes(era_index: int, header_bytes: bytes) -> HardForkHeader:
    """``decodeDiskDep`` of the header bytes alone (``decodeShelleyHeader``)."""
    return HardForkVolatileCodec().decode_disk_dep(NestedCtxt(era_index), header_bytes)


def test_raw_cardano_block_header_is_the_header_decoders(
    shelley_based: list[tuple[IndexedBlock, CardanoBlock]],
) -> None:
    """Bytes, value and hash: those of the era header decoder over the index's header slice."""
    eras: dict[int, int] = {}
    sources: set[str] = set()
    for b, blk in shelley_based:
        hdr = _get_header(blk)
        assert isinstance(hdr, HardForkHeader) and isinstance(hdr.header, ShelleyHeader), b.label
        assert hdr.era_index == blk.era_index, b.label
        raw_hdr = hdr.header.shelley_header_raw
        assert raw_hdr.memo.original_bytes == b.header_bytes, b.label
        theirs = _era_header_from_bytes(blk.era_index, b.header_bytes)
        assert hdr == theirs, b.label
        assert hdr.header.shelley_header_hash == p_header_hash(raw_hdr) == b.header_hash, b.label
        fields = hdr.get_header_fields()
        assert (fields.slot, fields.hash) == (b.slot, b.header_hash), b.label
        eras[blk.era_index] = eras.get(blk.era_index, 0) + 1
        sources.add(b.label.split("/")[0])
    assert sources == {"preview", "devnet"}
    assert set(eras) == {4, 6}  # Alonzo (TPraos) and Conway (Praos)


def test_the_three_block_shapes_give_one_header(
    shelley_based: list[tuple[IndexedBlock, CardanoBlock]],
) -> None:
    """Raw ``CardanoBlock``, block-fetch ``HardForkBlock``, ChainSel's ``HardForkDbBlock``."""
    codec = HardForkVolatileCodec()
    picked = shelley_based[:8] + shelley_based[-8:]
    for b, blk in picked:
        from_raw = _get_header(blk)
        era = era_name(blk.era_index)
        ledger_block = decode_full(
            lb.era_version(era), "Block", lambda d, era=era: lb.decode_block(d, era), blk.raw
        )
        fetched = hard_fork_block(blk.era_index, ledger_block, blk)
        assert not hasattr(fetched, "get_header")
        db_block = codec.decode_disk(b.raw)
        assert from_raw == _get_header(fetched) == _get_header(db_block) == db_block.get_header()


def test_a_block_with_get_header_answers_itself() -> None:
    sentinel = object()

    class Blk:
        era_index = 6

        def get_header(self) -> Any:
            return sentinel

    assert _get_header(Blk()) is sentinel


def test_byron_block_in_a_hard_fork_block_gives_byrons_get_header() -> None:
    """Byron's ``getHeader`` (BB:154-174) through the combinator; the hash is the index's."""
    if not PREPROD.is_dir():
        pytest.skip(f"{PREPROD} is missing")
    b = _read(PREPROD, "preprod")[1]  # block 1, a regular Byron block
    cfg = bs.ByronCodecConfig(21600)  # preprod: 10 k = 21,600 epoch slots
    byron = decode_full(Version(0), "ByronBlock", lambda d: bs.decode_byron_block(cfg, d), b.raw)

    @dataclass(frozen=True)
    class OneEra:
        era_index: int
        block: Any

    hdr = _get_header(OneEra(0, byron))
    assert hdr == HardForkHeader(0, bs.get_header(byron))
    assert hdr.header.hash == b.header_hash


def test_raw_byron_and_dijkstra_blocks_raise() -> None:
    """A raw Byron block needs the Byron codec config (DEFER-LOW); Dijkstra is not supported."""
    if PREPROD.is_dir():
        byron = _cardano_block(_read(PREPROD, "preprod")[1])
        assert byron.era_index == 0
        with pytest.raises(ByronBlockNotSupported):
            _get_header(byron)
    with pytest.raises(UnsupportedEra):
        _get_header(CardanoBlock(7, b"\x80"))


def test_undecodable_era_block_raises_decoder_error(
    shelley_based: list[tuple[IndexedBlock, CardanoBlock]],
) -> None:
    """Haskell has no block value for bytes that do not decode; neither is there a header."""
    _b, blk = shelley_based[-1]
    with pytest.raises(DecoderError):
        _get_header(CardanoBlock(blk.era_index, blk.raw[:-1]))
