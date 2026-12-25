"""The Byron block and header codecs (m7.2.13a) against Haskell's consensus goldens.

Evidence, all produced by Haskell (ouroboros-consensus 88ae3dbc):

* ``golden/byron/{disk,ByronNodeToNodeVersion2,QueryVersion3/ByronNodeToClientVersion1}``
  and the Byron goldens of ``golden/cardano``: the encodings of ``exampleBlock``
  and ``exampleEBB`` and their headers
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/unstable-byron-testlib/Test/Consensus/Byron/Examples.hs),
  written with ``codecConfig = mkByronCodecConfig CC.dummyConfig`` (Examples.hs:110-111):
  ``dummyK = 10`` (cardano-ledger eras/byron/ledger/impl/testlib/Test/Cardano/Chain/Genesis/Dummy.hs:67-71)
  so ``kEpochSlots`` gives 100 slots per epoch;
* the values those examples are built from: ``exampleEBB = forgeEBB ... (SlotNo 0)
  (BlockNo 0) GenesisHash`` (Examples.hs:176-177), ``exampleBlock`` forged at
  ``BlockNo 1``, ``SlotNo 1`` on the EBB with one transaction (Examples.hs:154-166),
  ``exampleHeader = getHeader exampleBlock`` (Examples.hs:185-189),
  ``exampleHeaderHash = blockHash exampleBlock`` (Examples.hs:259-260), the
  serialised headers' contexts ``CtxtByronRegular 100``/``CtxtByronBoundary 100``
  (Examples.hs:191-199).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    DecoderError,
    DecoderErrorUnknownTag,
    Version,
)
from vibe.cardano.consensus.byron import serialisation as bs
from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported
from vibe.cardano.ledger.eras.byron.chain.block.block import ABlock, ABoundaryBlock
from vibe.cardano.network.block import GENESIS_HASH, BlockHash
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.storage import cardano_disk

pytestmark = [pytest.mark.golden]

REPO = Path(__file__).resolve().parents[4]
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
BYRON_DISK = GOLDEN / "byron/disk"
BYRON_N2N = GOLDEN / "byron/ByronNodeToNodeVersion2"
BYRON_N2C = GOLDEN / "byron/QueryVersion3/ByronNodeToClientVersion1"
CARDANO_DISK = GOLDEN / "cardano/disk"
CARDANO_N2N = GOLDEN / "cardano/CardanoNodeToNodeVersion2"
CARDANO_N2C = GOLDEN / "cardano/QueryVersion3/CardanoNodeToClientVersion19"

pytestmark.append(
    pytest.mark.skipif(
        not BYRON_DISK.is_dir(), reason="vendor/ouroboros-consensus is not checked out"
    )
)

#: ``kEpochSlots dummyK`` = 10 * 10.
EPOCH_SLOTS = 100
CFG = bs.ByronCodecConfig(EPOCH_SLOTS)
LABELS = ("EBB", "regular")


def _decode(dec: Any, data: bytes) -> Any:
    return decode_full(Version(0), "Byron", dec, data)


def _block(label: str) -> bs.ByronBlock:
    return _decode(
        lambda d: bs.decode_byron_block(CFG, d), (BYRON_DISK / f"Block_{label}").read_bytes()
    )


@pytest.fixture
def byron_registered(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fresh HFC registries with Byron's decoders for the golden epoch size."""
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    bs.register_byron_codecs(CFG)


# ---------------------------------------------------------------------------
# The examples' values
# ---------------------------------------------------------------------------


def test_ebb_values() -> None:
    """``exampleEBB``: slot 0, block 0, previous hash ``GenesisHash``, epoch 0."""
    blk = _block("EBB")
    assert isinstance(blk.raw, ABoundaryBlock)
    assert blk.is_ebb
    assert (blk.slot_no, blk.get_header_fields().block_no) == (0, 0)
    assert blk.prev_hash() == GENESIS_HASH
    assert bs.get_header(blk).header_is_ebb() == 0
    assert (
        blk.raw.length == len(blk.annotation) == len((BYRON_DISK / "Block_EBB").read_bytes()) - 2
    )


def test_regular_block_values() -> None:
    """``exampleBlock``: slot 1, block 1, built on ``exampleEBB``, one transaction;
    its hash is the ``HeaderHash`` golden (``exampleHeaderHash = blockHash exampleBlock``).
    """
    blk = _block("regular")
    ebb = _block("EBB")
    assert isinstance(blk.raw, ABlock)
    assert not blk.is_ebb
    assert (blk.slot_no, blk.get_header_fields().block_no) == (1, 1)
    assert blk.raw.header.epoch_and_slot.epoch == 0
    assert blk.raw.header.epoch_and_slot.slot_count == 1
    assert blk.prev_hash() == BlockHash(ebb.hash)
    assert bs.get_header(blk).header_is_ebb() is None
    assert len(blk.raw.body.tx_payload) == 1  # fbTxs = [ValidatedByronTx exampleGenTx]
    header_hash = (BYRON_DISK / "HeaderHash").read_bytes()
    assert header_hash == b"\x58\x20" + blk.hash
    assert (CARDANO_DISK / "HeaderHash_Byron").read_bytes() == header_hash


def test_header_hash_is_the_wrapped_annotation() -> None:
    """``headerHashAnnotated``/``boundaryHeaderHashAnnotated``: Blake2b-256 of
    ``0x82 0x01|0x00`` and the header bytes (Chain/Block/Header.hs:489-500, 539-540, 633-634).
    """
    import hashlib

    for label, prefix in (("EBB", b"\x82\x00"), ("regular", b"\x82\x01")):
        blk = _block(label)
        expected = hashlib.blake2b(prefix + blk.raw.header.annotation, digest_size=32).digest()
        assert blk.hash == expected


# ---------------------------------------------------------------------------
# Byron's own codecs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", LABELS)
def test_disk_block_round_trips(label: str) -> None:
    """``encodeByronBlock`` writes the annotation it read (BL:172-185)."""
    data = (BYRON_DISK / f"Block_{label}").read_bytes()
    assert bs.encode_byron_block(_block(label)) == data
    assert (CARDANO_DISK / f"Block_Byron_{label}").read_bytes() == data


@pytest.mark.parametrize("directory", (BYRON_N2N, BYRON_N2C), ids=("n2n", "n2c"))
@pytest.mark.parametrize("label", LABELS)
def test_wire_block_round_trips(label: str, directory: Path) -> None:
    """``wrapCBORinCBOR encodeByronBlock`` / ``unwrapCBORinCBOR decodeByronBlock``
    (BS:84-89, 162-167).
    """
    data = (directory / f"Block_{label}").read_bytes()
    blk = _decode(lambda d: bs.decode_byron_n2n_block(CFG, d), data)
    assert blk == _block(label)
    assert bs.encode_byron_n2n_block(blk) == data


@pytest.mark.parametrize("label", LABELS)
def test_header_is_get_header_of_the_block(label: str) -> None:
    """``Header_X`` is ``getHeader`` of ``Block_X`` at ``ByronNodeToNodeVersion2``
    (``encodeDisk ccfg . unnest``, BS:90-96): its context carries the size
    hint, the block's length plus 7 + 2 (BB:154-174).
    """
    data = (BYRON_N2N / f"Header_{label}").read_bytes()
    blk = _block(label)
    hdr = bs.get_header(blk)
    assert hdr.block_size_hint == len(blk.annotation) + 9
    assert bs.encode_byron_n2n_header(hdr) == data
    assert _decode(lambda d: bs.decode_byron_n2n_header(CFG, d), data) == hdr
    is_ebb, size, raw = _decode(bs.decode_gen_dep_pair, data)
    assert (is_ebb, size, raw) == (label == "EBB", hdr.block_size_hint, blk.raw.header.annotation)


def test_ebb_header_size_hint_golden() -> None:
    """The EBB golden is 87 bytes (a block of 85 inside ``[0, ...]``); its header's
    context says 94 (``0x18 0x5e``), as ``getHeader`` computes.
    """
    assert len((BYRON_DISK / "Block_EBB").read_bytes()) == 87
    assert (BYRON_N2N / "Header_EBB").read_bytes()[:5] == bytes.fromhex("828200185e")


@pytest.mark.parametrize("directory", (BYRON_N2N, BYRON_N2C), ids=("n2n", "n2c"))
def test_serialised_block_goldens(directory: Path) -> None:
    """``Serialised "<BLOCK>"``/``"<EBB>"`` (Examples.hs:179-183): tag 24, not decoded."""
    for label, payload in (("regular", b"<BLOCK>"), ("EBB", b"<EBB>")):
        data = (directory / f"SerialisedBlock_{label}").read_bytes()
        assert _decode(cb.decode_serialised, data) == payload
        assert cb.encode_serialised(payload) == data


def test_serialised_header_goldens() -> None:
    """``GenDepPair (NestedCtxt (CtxtByronRegular 100)) (Serialised "<HEADER>")`` and
    the boundary one (Examples.hs:191-199), at ``ByronNodeToNodeVersion2`` (BS:113-140).
    """
    for label, payload in (("regular", b"<HEADER>"), ("EBB", b"<EBB_HEADER>")):
        data = (BYRON_N2N / f"SerialisedHeader_{label}").read_bytes()
        assert _decode(bs.decode_gen_dep_pair, data) == (label == "EBB", 100, payload)
        assert bs.encode_gen_dep_pair(label == "EBB", 100, payload) == data


@pytest.mark.parametrize("label", LABELS)
def test_binary_block_info_slices_the_header(label: str) -> None:
    """``byronBinaryBlockInfo`` (BL:280-291): offset 3, the header annotation's size;
    the slice is the contents of ``Header_X``'s tag 24.
    """
    data = (BYRON_DISK / f"Block_{label}").read_bytes()
    blk = _block(label)
    offset, size = bs.byron_binary_block_info(blk)
    assert offset == 3
    _, _, raw = _decode(bs.decode_gen_dep_pair, (BYRON_N2N / f"Header_{label}").read_bytes())
    assert data[offset : offset + size] == raw == blk.raw.header.annotation
    assert cb.binary_block_info(cb.decode_disk_block_bytes(data)) == (offset, size)


def test_decode_byron_block_unknown_tag() -> None:
    """``decCBORABlockOrBoundary``: ``DecoderErrorUnknownTag "Block"`` (Block.hs:413-419)."""
    data = bytearray((BYRON_DISK / "Block_EBB").read_bytes())
    data[1] = 2
    with pytest.raises(DecoderError) as info:
        _decode(lambda d: bs.decode_byron_block(CFG, d), bytes(data))
    cause: BaseException | None = info.value
    while cause is not None and not isinstance(cause, DecoderErrorUnknownTag):
        cause = cause.__cause__
    assert isinstance(cause, DecoderErrorUnknownTag)
    assert (cause.label, cause.tag) == ("Block", 2)


def test_codec_config_is_a_positive_word64() -> None:
    with pytest.raises(ValueError):
        bs.ByronCodecConfig(0)
    with pytest.raises(ValueError):
        bs.ByronCodecConfig(1 << 64)


# ---------------------------------------------------------------------------
# The HFC's strict codecs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dec", "directory"),
    (
        (cb.decode_disk_block_strict, CARDANO_DISK),
        (cb.decode_n2n_block_strict, CARDANO_N2N),
        (cb.decode_n2c_block_strict, CARDANO_N2C),
    ),
    ids=("disk", "n2n", "n2c"),
)
@pytest.mark.parametrize("label", LABELS)
def test_cardano_strict_block(
    label: str, dec: Any, directory: Path, byron_registered: None
) -> None:
    """``decodeDiskHfcBlock`` runs ``decodeByronBoundaryBlock``/``decodeByronRegularBlock``
    after tag 0/1 (Cardano/Node.hs:181-207).
    """
    envelope, value = _decode(dec, (directory / f"Block_Byron_{label}").read_bytes())
    assert envelope.is_ebb is (label == "EBB")
    assert value == _block(label)


@pytest.mark.parametrize("label", LABELS)
def test_cardano_strict_header(label: str, byron_registered: None) -> None:
    """The N2N header ``[0, GenDepPair]`` runs ``decodeDiskDep`` inside ``fromSerialised``."""
    data = (CARDANO_N2N / f"Header_Byron_{label}").read_bytes()
    hdr, value = _decode(cb.decode_n2n_header_strict, data)
    assert hdr.ctxt.byron == cb.ByronHeaderCtxt(label == "EBB", value.block_size_hint)
    assert value == bs.get_header(_block(label))
    assert cb.encode_n2n_header(0, hdr) == data


def test_register_twice_is_an_error(byron_registered: None) -> None:
    with pytest.raises(ValueError, match="already registered"):
        bs.register_byron_codecs(CFG)


# ---------------------------------------------------------------------------
# The storage adapter's Byron arm
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", LABELS)
def test_storage_adapter_decodes_byron(label: str) -> None:
    """With the epoch size the adapter decodes a Byron block in full: Haskell's
    header offset 3, the header annotation, the wrapped hash, the difficulty as
    block number, ``headerIsEBB``; the sliced header decodes to the same fields
    (``decodeDiskDep``, BS:255-276).
    """
    data = (CARDANO_DISK / f"Block_Byron_{label}").read_bytes()
    blk = _block(label)
    got = cardano_disk.decode_cardano_disk_block(data, byron_epoch_slots=EPOCH_SLOTS)
    assert got.raw == data
    assert got.header_offset == 3
    hdr = got.header
    assert hdr.raw == blk.raw.header.annotation == data[3 : 3 + len(hdr.raw)]
    assert hdr.get_header_fields() == blk.get_header_fields()
    assert hdr.prev_hash == blk.prev_hash()
    assert hdr.header_is_ebb() == (0 if label == "EBB" else None)
    assert hdr.disk_tag == (0 if label == "EBB" else 1)
    ctxt = cardano_disk.CardanoNestedCtxt(hdr.disk_tag, len(data))
    again = cardano_disk.decode_cardano_disk_header(ctxt, hdr.raw, byron_epoch_slots=EPOCH_SLOTS)
    assert again == hdr


@pytest.mark.parametrize("label", LABELS)
def test_storage_adapter_without_epoch_size_still_refuses_byron(label: str) -> None:
    data = (CARDANO_DISK / f"Block_Byron_{label}").read_bytes()
    with pytest.raises(ByronBlockNotSupported):
        cardano_disk.decode_cardano_disk_block(data)
    with pytest.raises(ByronBlockNotSupported):
        cardano_disk.decode_cardano_disk_header(
            cardano_disk.CardanoNestedCtxt(0 if label == "EBB" else 1, len(data)), b""
        )
