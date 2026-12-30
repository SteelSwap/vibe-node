"""Byron blocks as the ported ChainDB's block type, ``HardForkBlock`` (M7.7.9c), against Haskell.

The preprod chunks ``00000``-``00003`` (:mod:`.byron_corpus`: one EBB, 45
main blocks, as cardano-node 11.2.4 wrote them) go through the codecs of
``HardForkBlock (CardanoEras c)`` (``storage/volatile_db/hard_fork_codec.py``)
with Byron's decoders registered for the preprod epoch size. The expected
values are Haskell's:

* hash, header offset and header size of each block: Haskell's secondary
  index entry (``getBinaryBlockInfo`` and ``blockHash`` of the block,
  ImmutableDB/Impl/Index/Secondary.hs:97-136); the EBB's epoch: the entry's
  ``blockOrEBB`` (``headerIsEBB``); block number and slot: db-analyser
  11.2.4's ``--show-slot-block-no`` rows;
* the previous hash of each block: ``GenesisHash`` for the first, then the
  hash before it, as Haskell's ``ValidateAllChunks`` checks it from
  ``GenesisHash`` on (ImmutableDB/Impl/Validation.hs:203-226) and db-analyser
  validated these chunks;
* the files: ``appendBlock`` of the 46 decoded blocks writes the chunk and
  secondary files cardano-node wrote, and the primary indexes Haskell leaves
  after opening them (db-analyser's ``untouched`` run rewrites the last,
  unfinalised one; its digest is in the vectors);
* the size hint and nested context: Byron's ``getHeader`` (the block's
  annotation plus ``7 + 2``, Byron/Ledger/Block.hs:154-174) for a header
  taken from its block, the stored size for one the ImmutableDB rebuilds
  (``reconstructNestedCtxt``, Byron/Node/Serialisation.hs:206-214, then
  ``nest``, Byron/Ledger/Serialisation.hs:120-124); ``estimateBlockSize`` is
  that hint, with no wrapper bytes (Cardano/Node.hs:250-251);
* a sample of the corrupted copies: ``ValidateAllChunks`` through the hard
  fork codec leaves db-analyser's tip, files and validation events.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.byron import serialisation as bs
from vibe.cardano.consensus.hardfork.cardano.chain_sel import get_header, header_to_is_ebb
from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    HardForkBlock,
    block_matches_header,
    estimate_block_size,
    hard_fork_block,
)
from vibe.cardano.network.block import GENESIS_HASH, BlockHash, ChainHash
from vibe.cardano.serialization import cardano_block as cb
from vibe.cardano.serialization.cardano_block import ByronHeaderCtxt, NestedCtxt
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import chunks
from vibe.cardano.storage.immutable_db.api import (
    ORIGIN,
    BlockComponent,
    iterator_to_list,
    stream_all,
    tuple_component,
)
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, ImmutableDBImpl, open_db
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db.hard_fork_codec import (
    HardForkImmutableCodec,
    HardForkVolatileCodec,
    unnest_header,
)

from .byron_corpus import (
    CHUNKS,
    EPOCH_SLOTS,
    PREPROD_K,
    ROWS,
    RawEntry,
    digests,
    entries,
    file_changes,
    fixture_files,
    name,
    spans,
)
from .db_analyser import our_rows, parse_show_slot_block_no

pytestmark = pytest.mark.conformance

CHUNK_INFO = cardano_chunk_info(PREPROD_K)


@pytest.fixture
def codec(monkeypatch: pytest.MonkeyPatch) -> HardForkImmutableCodec:
    """Fresh HFC registries with the Shelley-based decoders and Byron's for preprod."""
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    imm = HardForkImmutableCodec()
    bs.register_byron_codecs(bs.ByronCodecConfig(EPOCH_SLOTS))
    return imm


def _blocks() -> list[tuple[bytes, RawEntry]]:
    files = fixture_files()
    out = []
    for c in CHUNKS:
        data = files[name(c, "chunk")]
        out += [(data[s:e], entry) for (s, e), entry in zip(spans(c), entries(c), strict=True)]
    return out


def _chain() -> list[tuple[bytes, RawEntry, tuple[int, int, str], ChainHash]]:
    """Each block with its secondary entry, db-analyser row and Haskell's previous hash."""
    rows = parse_show_slot_block_no(ROWS.read_text())
    blocks = _blocks()
    assert len(blocks) == len(rows) == 46
    prevs: list[ChainHash] = [GENESIS_HASH] + [BlockHash(e.header_hash) for _, e in blocks[:-1]]
    return [(raw, e, row, prev) for (raw, e), row, prev in zip(blocks, rows, prevs, strict=True)]


def test_every_byron_block_has_haskells_header_fields(codec: HardForkImmutableCodec) -> None:
    """``decodeDiskHfcBlock`` then ``getHeaderFields``, ``headerPrevHash``,
    ``headerIsEBB``, ``getBinaryBlockInfo`` and ``encodeDiskHfcBlock`` of all
    46 blocks: Haskell's index, db-analyser's rows, the bytes Haskell wrote.
    """
    for i, (raw, entry, (block_no, slot, h), prev) in enumerate(_chain()):
        blk = codec.decode_disk(raw)
        assert type(blk) is HardForkBlock and blk.era_index == 0, i
        assert isinstance(blk.block, bs.ByronBlock), i
        assert blk.block.is_ebb == (i == 0), i
        # The block fetch value of the same block is the same value.
        assert hard_fork_block(0, blk.block, blk.envelope) == blk
        fields = blk.get_header_fields()
        assert fields.hash == entry.header_hash == bytes.fromhex(h), i
        assert (fields.slot, fields.block_no) == (slot, block_no), i
        assert codec.encode_disk(blk) == raw, i
        info = codec.get_binary_block_info(blk)
        assert (info.header_offset, info.header_size) == (entry.header_offset, entry.header_size)
        assert codec.block_prev_hash(blk) == prev, i
        hdr = blk.get_header()
        assert isinstance(hdr, HardForkHeader) and hdr == get_header(blk)
        assert hdr.get_header_fields() == fields, i
        assert hdr.header_prev_hash() == prev, i
        # headerIsEBB: the EBB's epoch, which is its secondary entry's blockOrEBB.
        assert hdr.header_is_ebb() == (entry.block_or_ebb if i == 0 else None), i
        assert header_to_is_ebb(hdr) is (i == 0), i
        # Byron's blockMatchesHeader (m7.3.8d) through the HFC, on the pair.
        assert block_matches_header(_Hwt(hdr), blk) is blk, i


class _Hwt:
    """A ``HeaderWithTime`` stand-in: only ``hwtHeader`` is read."""

    def __init__(self, hdr: Any) -> None:
        self.hwt_header = hdr


def test_headers_nest_and_unnest_as_haskells(codec: HardForkImmutableCodec) -> None:
    """``unnest . getHeader`` is the block's context with Byron's size hint (the
    annotation plus 9) and the header's bytes in its block (Haskell's
    secondary-index slice); ``decodeDiskDep`` of the context the ImmutableDB
    rebuilds from the first two bytes and the stored size gives the same
    header with the stored size as its hint. ``estimateBlockSize`` is the hint.
    """
    vol = HardForkVolatileCodec()
    for i, (raw, entry, _row, prev) in enumerate(_chain()):
        blk = codec.decode_disk(raw)
        sliced = raw[entry.header_offset : entry.header_offset + entry.header_size]
        hint = len(raw) - 2 + bs.BYRON_BLOCK_SIZE_HINT_OVERHEAD
        own = NestedCtxt(0, ByronHeaderCtxt(i == 0, hint))
        assert unnest_header(blk.get_header()) == (own, sliced), i
        assert vol.get_nested_ctxt(blk) == own, i
        assert estimate_block_size(blk.get_header()) == hint, i
        stored = codec.reconstruct_nested_ctxt(raw[:2], len(raw))
        assert stored == NestedCtxt(0, ByronHeaderCtxt(i == 0, len(raw))), i
        hdr = codec.decode_disk_dep(stored, sliced)
        assert hdr.get_header_fields() == blk.get_header_fields(), i
        assert hdr.header_prev_hash() == prev, i
        assert hdr.header_is_ebb() == blk.get_header().header_is_ebb(), i
        assert unnest_header(hdr) == (stored, sliced), i
        assert estimate_block_size(hdr) == len(raw), i


def test_volatile_file_parses_to_haskells_fields(codec: HardForkImmutableCodec) -> None:
    """A ``blocks-0.dat`` of the 46 blocks (``encodeDisk`` of a Byron block is its
    own bytes, as in the ImmutableDB) parsed with :class:`HardForkVolatileCodec`:
    each block's extent, hash, slot, block number, previous hash, EBB flag,
    header offset and size are Haskell's, and its nested context is ``unnest
    (getHeader blk)``, the annotation plus 9 (VolatileDB/Impl/Parser.hs:98),
    not the stored size the ImmutableDB rebuilds.
    """
    from vibe.cardano.storage.fs.api import (
        AllowExisting,
        WriteMode,
        h_put_all,
        mk_fs_path,
        with_file,
    )
    from vibe.cardano.storage.volatile_db.parser import parse_block_file
    from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
    from vibe.cardano.testing.fakes.fs import SimHasFS

    chain = _chain()
    fs = SimHasFS()
    path = mk_fs_path(["blocks-0.dat"])
    with with_file(fs, path, WriteMode(AllowExisting.MUST_BE_NEW)) as h:
        h_put_all(fs, h, b"".join(raw for raw, *_ in chain))
    parsed, err = parse_block_file(
        HardForkVolatileCodec(), fs, lambda _b: True, BlockValidationPolicy.NO_VALIDATION, path
    )
    assert err is None and len(parsed) == 46
    offset = 0
    for i, (p, (raw, entry, (block_no, slot, h), prev)) in enumerate(
        zip(parsed, chain, strict=True)
    ):
        bi = p.block_info
        assert (p.block_offset, p.block_size) == (offset, len(raw)), i
        assert bi.hash == entry.header_hash == bytes.fromhex(h), i
        assert (bi.slot_no, bi.block_no) == (slot, block_no), i
        assert (bi.header_offset, bi.header_size) == (entry.header_offset, entry.header_size), i
        assert bi.prev_hash == prev, i
        assert bi.is_ebb == (i == 0), i
        assert p.nested_ctxt == NestedCtxt(0, ByronHeaderCtxt(i == 0, len(raw) - 2 + 9)), i
        offset += len(raw)


def _open(
    d: Path, codec: HardForkImmutableCodec, policy: ValidationPolicy, tracer: Any = None
) -> ImmutableDBImpl[Any, Any]:
    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            chunk_info=CHUNK_INFO,
            codec_config=codec,
            check_integrity=lambda _b: True,  # db-analyser's const True (Run.hs:195-201)
            validation_policy=policy,
            tracer=tracer,
            spawn=None,
        )
    )


def test_append_writes_haskells_files(tmp_path: Path, codec: HardForkImmutableCodec) -> None:
    """``appendBlock`` of the 46 decoded blocks: the chunk and secondary files
    cardano-node wrote; the primary files as Haskell's open of them leaves
    them (db-analyser's ``untouched`` case: only ``00003.primary`` differs
    from the fixture).
    """
    from .test_byron_chunks import vectors

    db = _open(tmp_path, codec, ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK)
    for raw, _e in _blocks():
        db.append_block(codec.decode_disk(raw))
    db.close_db()
    base = fixture_files()
    mine = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    want = vectors()["untouched"]
    assert file_changes(digests(base), mine) == {
        "changed": want["changed"],
        "removed": want["removed"],
    }


def test_validate_all_chunks_streams_db_analysers_rows(
    tmp_path: Path, codec: HardForkImmutableCodec
) -> None:
    """``ValidateAllChunks`` over the fixture with the hard fork codec: db-analyser's
    46 rows from ``GET_HEADER``, the blocks as ``HardForkBlock`` over
    ``ByronBlock``, and each nested context the stored size.
    """
    files = fixture_files()
    for file_name, data in files.items():
        (tmp_path / file_name).write_bytes(data)
    db = _open(tmp_path, codec, ValidationPolicy.VALIDATE_ALL_CHUNKS)
    try:
        assert our_rows(db) == parse_show_slot_block_no(ROWS.read_text())
        got = iterator_to_list(
            stream_all(
                db, tuple_component(BlockComponent.GET_BLOCK, BlockComponent.GET_NESTED_CTXT)
            )
        )
        tip = db.get_tip()
    finally:
        db.close_db()
    blocks = _blocks()
    assert [type(b.block) for b, _ in got] == [bs.ByronBlock] * 46
    assert [ctxt for _, ctxt in got] == [
        NestedCtxt(0, ByronHeaderCtxt(i == 0, len(raw))) for i, (raw, _) in enumerate(blocks)
    ]
    assert tip is not ORIGIN and tip.hash == blocks[-1][1].header_hash
    assert not tip.is_ebb


#: A sample of db-analyser's corrupted copies (the whole corpus, 3,599
#: cases, runs with the legacy codec in ``test_byron_chunks.py``): the
#: untouched chunks, every mutation of the EBB and of the last block, and
#: every 16th mutation of the two byte-swept main blocks (the empty block
#: after the EBB and the block with transactions), whose full sweeps take
#: minutes.
_SAMPLE = {
    "untouched": 1,
    "chunk0-block0": 1,
    "chunk0-block1": 16,
    "chunk0-block2": 16,
    "chunk3-block10": 1,
}


def _sample_groups() -> list[tuple[str, list[Any]]]:
    from .test_byron_chunks import BLOCK_GROUPS

    groups = [(g, cases[:: _SAMPLE[g]]) for g, cases in BLOCK_GROUPS if g in _SAMPLE]
    assert [g for g, _ in groups] == list(_SAMPLE)
    return groups


@pytest.mark.parametrize("group", _sample_groups(), ids=list(_SAMPLE))
def test_corrupted_copies_repair_as_db_analyser(
    tmp_path: Path,
    group: tuple[str, list[Any]],
    codec: HardForkImmutableCodec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each corrupted copy of the sample, opened with ``ValidateAllChunks``
    through the hard fork codec, leaves db-analyser's tip and files and traces
    its validation events (the release build's chunk assertions are off, as
    in ``test_byron_chunks.py``).
    """
    from .test_byron_chunks import haskell_validation_events, show_event, vectors

    monkeypatch.setattr(chunks, "ENABLE_ASSERTIONS", False)
    _, cases = group
    base = fixture_files()
    base_digests = digests(base)
    for case_id, mutation in cases:
        want = vectors()[case_id]
        d = tmp_path / case_id
        d.mkdir()
        for file_name, data in (base if mutation is None else mutation.apply(base)).items():
            (d / file_name).write_bytes(data)
        events: list[object] = []
        db = _open(d, codec, ValidationPolicy.VALIDATE_ALL_CHUNKS, events.append)
        tip = db.get_tip()
        db.close_db()
        shown = [s for s in map(show_event, events) if s is not None]
        assert shown == haskell_validation_events(want["events"]), case_id
        left = file_changes(base_digests, {p.name: p.read_bytes() for p in d.iterdir()})
        assert left == {"changed": want["changed"], "removed": want["removed"]}, case_id
        if want["tip"] is not None:
            assert want["tip"] == (
                "Point Origin"
                if tip is ORIGIN
                else f"Point (At (Block {{blockPointSlot = SlotNo {tip.slot_no}, "
                f"blockPointHash = {tip.hash.hex()}}}))"
            ), case_id
