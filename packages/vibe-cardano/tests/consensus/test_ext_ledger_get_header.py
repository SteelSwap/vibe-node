"""``getHeader`` of the extended ledger's block (m7.3.8e, VNODE-646, CPH-M1 prep).

``consensus.ledger.extended._get_header`` is ``getHeader`` of the hard fork
block (``HardForkHeader . oneEraBlockHeader . getHardForkBlock``,
HardFork/Combinator/Block.hs:58-60; ``getHeader`` of ``ShelleyBlock``,
Shelley/Ledger/Block.hs:211-216) for every block shape the ledger is handed:
a raw ``CardanoBlock`` (the era block's bytes), a decoded block-fetch
``HardForkBlock`` (which has its own ``get_header()`` since m7.6.9c, Haskell's
``getHeader`` of the hard fork block), and ChainSel's ``HardForkDbBlock``.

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
* the raw block is decoded in full (``decodeFull``: truncated or trailing
  bytes fail) at its own era's ``eraProtVerLow`` (a Conway block whose
  aux-data map repeats an index fails, as ``decodeIntMap`` does from version 9);
* a preprod Byron block in a decoded hard fork block gives Byron's
  ``getHeader``; a raw Byron ``CardanoBlock`` raises ``ByronBlockNotSupported``
  (DEFER-LOW) and a Dijkstra one ``UnsupportedEra``.
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, DecoderErrorLeftover, Version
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
    """Raw ``CardanoBlock``, block-fetch ``HardForkBlock``, ChainSel's ``HardForkDbBlock``.

    Since m7.6.9c the block-fetch ``HardForkBlock`` answers ``getHeader`` itself
    (HardFork/Combinator/Block.hs:58-60); it gives the same header.
    """
    codec = HardForkVolatileCodec()
    picked = shelley_based[:8] + shelley_based[-8:]
    for b, blk in picked:
        from_raw = _get_header(blk)
        era = era_name(blk.era_index)
        ledger_block = decode_full(
            lb.era_version(era), "Block", lambda d, era=era: lb.decode_block(d, era), blk.raw
        )
        fetched = hard_fork_block(blk.era_index, ledger_block, blk)
        db_block = codec.decode_disk(b.raw)
        assert from_raw == fetched.get_header() == _get_header(fetched)
        assert from_raw == _get_header(db_block) == db_block.get_header()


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


def test_era_block_with_trailing_bytes_raises_leftover(
    shelley_based: list[tuple[IndexedBlock, CardanoBlock]],
) -> None:
    """``decodeFull`` over the era block: bytes after it are ``DecoderErrorLeftover``."""
    _b, blk = shelley_based[-1]
    with pytest.raises(DecoderErrorLeftover):
        _get_header(CardanoBlock(blk.era_index, blk.raw + b"\x00"))


def test_raw_block_is_decoded_at_the_eras_prot_ver_low(
    shelley_based: list[tuple[IndexedBlock, CardanoBlock]],
) -> None:
    """A Conway block whose aux-data map repeats an index has no header.

    ``decodeShelleyBlock`` runs at Conway's ``eraProtVerLow`` (9), where
    ``decodeIntMap`` rejects a repeated key ("Final number of elements ...",
    cardano-ledger-binary Decoder.hs:848-868); below 9 the last entry wins, so
    a decode at any other era's version would give a header here.
    """
    blk = next(
        blk
        for _b, blk in shelley_based
        if blk.era_index == 6 and _split_items(blk.raw)[3][:1] == b"\xa1"
    )
    header, bodies, wits, aux, is_valid = _split_items(blk.raw)
    entry = aux[1:]  # the one ``index: aux data`` pair of a definite map of one
    raw = b"\x85" + header + bodies + wits + b"\xa2" + entry + entry + is_valid
    assert _get_header(CardanoBlock(6, blk.raw)).era_index == 6
    with pytest.raises(DecoderError, match="Final number of elements"):
        _get_header(CardanoBlock(6, raw))


def _split_items(era_block: bytes) -> list[bytes]:
    """The original bytes of each item of a definite CBOR array of at most 23 items."""
    assert 0x80 <= era_block[0] <= 0x97
    n = era_block[0] - 0x80
    out, offset = [], 1
    for _ in range(n):
        with io.BytesIO(era_block[offset:]) as f:
            cbor2.CBORDecoder(f).decode()
            size = f.tell()
        out.append(era_block[offset : offset + size])
        offset += size
    assert offset == len(era_block)
    return out
