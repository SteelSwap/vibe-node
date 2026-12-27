"""The VolatileDB codec of ``HardForkBlock`` (m7.6.9b) on a chain Haskell wrote.

Evidence: the 109 blocks of the frozen 11.2.4 devnet chain
(``tests/conformance/vectors/block/devnet-conway-chain``), an ImmutableDB
written by Haskell's db-synthesizer. Haskell's secondary index records, per
block, its ``headerOffset`` and ``headerSize`` (``getBinaryBlockInfo`` of the
block, ``Storage/ImmutableDB/Impl/Index/Secondary.hs:97-136``) and the
header hash; ``chain.json`` lists each block's slot and block number. The
codec (``hard_fork_codec``) has to reproduce them, re-write the bytes Haskell
wrote (``encodeDiskHfcBlock``, ``Cardano/Node.hs:159-180`` at
ouroboros-consensus ``88ae3dbc``), and reconstruct the nested context the
ImmutableDB would (``reconstructHfcNestedCtxt``, ``Cardano/Node.hs:209-222``).

Byron (M7.7.9c): ouroboros-consensus's own goldens ``disk/Block_Byron_regular``
and ``disk/Block_Byron_EBB`` decode, with Byron's decoders registered for the
goldens' epoch size, to ``HardForkBlock`` over ``ByronBlock`` and re-encode to
their bytes. The 46 preprod Byron blocks, as a VolatileDB file and as an
ImmutableDB, are checked in ``immutable_db/test_byron_hard_fork_codec.py``
(next to their corpus helpers). Before
``register_byron_codecs`` runs a Byron block is still refused with
``ByronBlockNotSupported``, which stops a VolatileDB open rather than
truncating its file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported, CardanoEra
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock
from vibe.cardano.network.block import GENESIS_HASH, BlockHash
from vibe.cardano.serialization.cardano_block import NestedCtxt, reconstruct_nested_ctxt
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    ReadMode,
    WriteMode,
    h_put_all,
    mk_fs_path,
    with_file,
)
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec, unnest_header
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.tools.conformance.blockdiff import ChainBlock, read_immutable

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[5]
CHAIN = ROOT / "tests/conformance/vectors/block/devnet-conway-chain"
BYRON_DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"


@pytest.fixture(scope="module")
def chain() -> list[ChainBlock]:
    return read_immutable(CHAIN / "immutable")


@pytest.fixture(scope="module")
def codec() -> HardForkVolatileCodec:
    return HardForkVolatileCodec()


def test_codec_reproduces_haskells_index_for_every_block(
    chain: list[ChainBlock], codec: HardForkVolatileCodec
) -> None:
    listed = json.loads((CHAIN / "chain.json").read_text())["blocks"]
    assert len(chain) == len(listed) == 109
    for b, want in zip(chain, listed, strict=True):
        blk = codec.decode_disk(b.raw)
        # The codec decodes into the block type block fetch delivers (m7.6.9c: no subclass).
        assert type(blk) is HardForkBlock
        assert blk.era_index == CardanoEra.CONWAY
        # encodeDiskHfcBlock re-writes the bytes Haskell wrote.
        assert codec.encode_disk(blk) == b.raw, b.index
        # getHfcBinaryBlockInfo: Haskell's secondary-index headerOffset/headerSize.
        assert codec.get_binary_block_info(blk) == (b.header_offset, b.header_size), b.index
        assert codec.block_hash(blk) == b.hash
        assert (codec.block_slot(blk), codec.block_no(blk)) == (want["slot"], want["block_no"])
        want_prev = GENESIS_HASH if b.index == 0 else BlockHash(chain[b.index - 1].hash)
        assert codec.block_prev_hash(blk) == want_prev, b.index
        assert codec.block_to_is_ebb(blk) is False
        # unnest (getHeader blk) is the context the ImmutableDB reconstructs from the prefix.
        ctxt = codec.get_nested_ctxt(blk)
        assert ctxt == reconstruct_nested_ctxt(b.raw[:2], len(b.raw)) == NestedCtxt(6)
        hdr = codec.decode_disk_dep(ctxt, b.header)
        assert isinstance(hdr, HardForkHeader)
        assert hdr.get_header_fields().hash == b.hash
        # The followers' unnest (Follower.hs:342-348): GetNestedCtxt and GetRawHeader are
        # the ImmutableDB's context and Haskell's header slice (secondary index), for the
        # decoded header and for getHeader of the block alike.
        assert unnest_header(hdr) == (NestedCtxt(6), b.header), b.index
        assert unnest_header(blk.get_header()) == (NestedCtxt(6), b.header), b.index
        # getHeader (HardFork/Combinator/Block.hs:58-60) as the ledger reads it: the
        # header the ImmutableDB decodes from the header bytes, in the same era.
        assert blk.get_header() == hdr
        assert blk.get_header().header_is_ebb() is None
        # Equal to the block fetch value of the same bytes (block_fetch_client decodes so).
        assert blk == HardForkBlock(blk.era_index, blk.block, blk.envelope)


def test_codec_refuses_what_haskells_decoder_refuses(
    chain: list[ChainBlock], codec: HardForkVolatileCodec
) -> None:
    """``decodeDiskHfcBlock``: ``enforceSize "CardanoBlock" 2``, trailing bytes, a bad tag."""
    from vibe.cardano.binary.decoding import DecoderError, DecoderErrorLeftover

    raw = chain[1].raw
    with pytest.raises(DecoderErrorLeftover):
        codec.decode_disk(raw + b"\x00")
    with pytest.raises(DecoderError):
        codec.decode_disk(b"\x83" + raw[1:])
    with pytest.raises(DecoderError, match="CardanoBlock"):
        codec.decode_disk(b"\x82\x09" + raw[2:])
    with pytest.raises(ValueError, match="envelope"):
        codec.encode_disk(HardForkBlock(6, codec.decode_disk(raw).block))
    with pytest.raises(TypeError, match="NestedCtxt"):
        codec.decode_disk_dep(6, chain[1].header)


def _open(fs: SimHasFS, codec: HardForkVolatileCodec, per_file: int = 8):  # noqa: ANN202
    return open_db(
        VolatileDbArgs(
            check_integrity=lambda _b: True,
            codec=codec,
            has_fs=fs,
            max_blocks_per_file=mk_blocks_per_file(per_file),
        )
    )


def test_volatile_db_round_trips_the_chain_across_files(
    chain: list[ChainBlock], codec: HardForkVolatileCodec
) -> None:
    """Put all 109 blocks (8 per file), close, reopen: every block parses back as written."""
    fs = SimHasFS()
    db = _open(fs, codec)
    for b in chain:
        db.put_block(codec.decode_disk(b.raw))
    db.close_db()
    assert len(fs.list_directory(mk_fs_path([]))) == 14  # ceil(109 / 8) files
    db = _open(fs, codec)
    info = db.get_block_info()
    succ = db.filter_by_predecessor()
    for b in chain:
        bi = info(b.hash)
        assert bi is not None, b.index
        assert (bi.slot_no, bi.block_no, bi.header_offset, bi.header_size) == (
            b.slot,
            b.index,
            b.header_offset,
            b.header_size,
        )
        assert bi.prev_hash == (
            GENESIS_HASH if b.index == 0 else BlockHash(chain[b.index - 1].hash)
        )
        nxt = frozenset({chain[b.index + 1].hash}) if b.index + 1 < len(chain) else frozenset()
        assert succ(BlockHash(b.hash)) == nxt, b.index
        assert db.get_block_component(BlockComponent.GET_RAW_BLOCK, b.hash) == b.raw
        assert db.get_block_component(BlockComponent.GET_RAW_HEADER, b.hash) == b.header
        hdr = db.get_block_component(BlockComponent.GET_HEADER, b.hash)
        assert hdr.get_header_fields().hash == b.hash
    assert succ(GENESIS_HASH) == frozenset({chain[0].hash})
    db.close_db()


def _byron_block(kind: str = "regular") -> bytes:
    path = BYRON_DISK / f"Block_Byron_{kind}"
    if not path.is_file():
        pytest.skip(f"{path.name} not checked out (git submodule update)")
    return path.read_bytes()


@pytest.fixture
def fresh_registry(monkeypatch: pytest.MonkeyPatch) -> HardForkVolatileCodec:
    """Fresh HFC registries with the Shelley-based decoders and no Byron decoders."""
    from vibe.cardano.serialization import cardano_block as cb

    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    return HardForkVolatileCodec()


@pytest.fixture
def byron_codec(fresh_registry: HardForkVolatileCodec) -> HardForkVolatileCodec:
    """:func:`fresh_registry` plus Byron's decoders for the goldens' 100-slot epochs
    (``kEpochSlots dummyK``, the ``codecConfig`` of Byron/Examples.hs:110-111).
    """
    from vibe.cardano.consensus.byron import serialisation as bs

    bs.register_byron_codecs(bs.ByronCodecConfig(100))
    return fresh_registry


def test_a_byron_block_is_refused_before_the_byron_codecs_are_registered(
    fresh_registry: HardForkVolatileCodec,
) -> None:
    raw = _byron_block()
    assert raw[:2] == b"\x82\x01"
    with pytest.raises(ByronBlockNotSupported):
        fresh_registry.decode_disk(raw)
    with pytest.raises(ByronBlockNotSupported):
        fresh_registry.decode_disk_dep(reconstruct_nested_ctxt(raw[:2], len(raw)), b"\x80")


def test_a_byron_block_on_disk_stops_the_open_without_truncating(
    chain: list[ChainBlock], fresh_registry: HardForkVolatileCodec
) -> None:
    """Unregistered, ``ByronBlockNotSupported`` is not a ``DecoderError``: the parser lets it out, the file stays."""
    data = chain[0].raw + _byron_block()
    fs = SimHasFS()
    path = mk_fs_path(["blocks-0.dat"])
    with with_file(fs, path, WriteMode(AllowExisting.MUST_BE_NEW)) as h:
        h_put_all(fs, h, data)
    with pytest.raises(ByronBlockNotSupported):
        _open(fs, fresh_registry)
    with with_file(fs, path, ReadMode()) as h:
        assert fs.h_get_size(h) == len(data)


@pytest.mark.parametrize("kind", ["regular", "EBB"])
def test_byron_golden_blocks_round_trip(kind: str, byron_codec: HardForkVolatileCodec) -> None:
    """``decodeDiskHfcBlock`` of the golden (tag 1 or 0, Byron's own
    ``[0|1, block]``), ``encodeDiskHfcBlock`` back to its bytes
    (``encodeByronBlock``, no HFC tag added), ``byronBinaryBlockInfo``
    unshifted (``(3, header annotation)``), ``unnest`` of ``getHeader`` with
    the size hint ``len + 7``, and ``decodeDiskDep`` of the header slice under
    the context the ImmutableDB rebuilds (the stored size as the hint).
    """
    from vibe.cardano.consensus.byron import serialisation as bs
    from vibe.cardano.serialization.cardano_block import ByronHeaderCtxt

    raw = _byron_block(kind)
    is_ebb = kind == "EBB"
    assert raw[:2] == (b"\x82\x00" if is_ebb else b"\x82\x01")
    blk = byron_codec.decode_disk(raw)
    assert type(blk) is HardForkBlock and blk.era_index == CardanoEra.BYRON
    assert isinstance(blk.block, bs.ByronBlock) and blk.block.is_ebb is is_ebb
    assert byron_codec.encode_disk(blk) == raw
    # Byron writes the block itself, so the envelope is not needed to re-encode it.
    assert byron_codec.encode_disk(HardForkBlock(0, blk.block)) == raw
    offset, size = byron_codec.get_binary_block_info(blk)
    assert offset == 3 and raw[offset : offset + size] == blk.block.raw.header.annotation
    own = NestedCtxt(0, ByronHeaderCtxt(is_ebb, len(raw) + 7))
    assert byron_codec.get_nested_ctxt(blk) == own
    assert unnest_header(blk.get_header()) == (own, raw[offset : offset + size])
    stored = reconstruct_nested_ctxt(raw[:2], len(raw))
    hdr = byron_codec.decode_disk_dep(stored, raw[offset : offset + size])
    assert isinstance(hdr, HardForkHeader) and hdr.era_index == 0
    assert hdr.get_header_fields() == blk.get_header_fields()
    assert hdr.header.block_size_hint == len(raw)
    assert byron_codec.block_to_is_ebb(blk) is is_ebb
    assert byron_codec.block_prev_hash(blk) == hdr.header_prev_hash()


def test_the_immutable_codec_rewrites_haskells_chunks_byte_for_byte(
    chain: list[ChainBlock],
) -> None:
    """``appendBlock`` of the 109 decoded blocks through :class:`HardForkImmutableCodec`
    (m7.6.9c) writes the 37 chunk, primary and secondary files Haskell's
    db-synthesizer wrote; reopening with ``ValidateAllChunks`` streams the same
    blocks back as ``HardForkBlock`` with Haskell's headers.

    ``encodeDiskHfcBlock`` (N:159-180), ``getHfcBinaryBlockInfo`` (N:224-248),
    ``reconstructHfcNestedCtxt`` (N:211-222) and the chunk parser's framing of
    one block (``disk_block_size``).
    """
    from vibe.cardano.storage.immutable_db.api import iterator_to_list, stream_all
    from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
    from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
    from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
    from vibe.cardano.storage.immutable_db.types import ValidationPolicy
    from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkImmutableCodec

    codec = HardForkImmutableCodec()
    fs = SimHasFS()

    def args(policy: ValidationPolicy) -> ImmutableDbArgs:
        return ImmutableDbArgs(
            has_fs=fs,
            chunk_info=cardano_chunk_info(5),
            codec_config=codec,
            check_integrity=lambda _b: False,
            validation_policy=policy,
            spawn=None,
        )

    db = open_immutable_db(args(ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK))
    for b in chain:
        db.append_block(codec.decode_disk(b.raw))
    db.close_db()
    haskell = sorted((CHAIN / "immutable").iterdir())
    assert sorted(fs.list_directory(mk_fs_path([]))) == [p.name for p in haskell]
    for p in haskell:
        with with_file(fs, mk_fs_path([p.name]), ReadMode()) as h:
            mine = fs.h_get_some(h, fs.h_get_size(h) + 1) if fs.h_get_size(h) else b""
        assert mine == p.read_bytes(), p.name
    # check_integrity is False: every block must pass on its CRC alone.
    db = open_immutable_db(args(ValidationPolicy.VALIDATE_ALL_CHUNKS))
    try:
        got = iterator_to_list(stream_all(db, BlockComponent.GET_BLOCK))
        assert [type(x) for x in got] == [HardForkBlock] * len(chain)
        assert [x.get_header_fields().hash for x in got] == [b.hash for b in chain]
        headers = iterator_to_list(stream_all(db, BlockComponent.GET_HEADER))
        assert headers == [x.get_header() for x in got]
        assert iterator_to_list(stream_all(db, BlockComponent.GET_NESTED_CTXT)) == [
            NestedCtxt(6)
        ] * len(chain)
    finally:
        db.close_db()
