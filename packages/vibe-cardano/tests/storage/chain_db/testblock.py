"""A port of the storage-test ``TestBlock`` and the generators the ChainDB tests share.

Haskell: ``Test.Ouroboros.Storage.TestBlock``
(vendor/ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Ouroboros/Storage/TestBlock.hs).
Only what ``Test.Ouroboros.Storage.ChainDB.Paths``, ``...ChainDB.Iterator`` and
the ChainDB model use is ported: the header and body records (:161-230),
``headerIsEBB`` (:241-243), ``hashBody`` and ``hashHeader`` (:295-299),
``ChainLength`` (:384-386), ``mkBlock``, ``firstBlock``, ``mkNextBlock'``,
``firstEBB``, ``mkNextEBB'`` and ``mkNextBlock`` (:392-491), and the disk
codec the real ImmutableDB and VolatileDB need to store it
(:317-333, :847-880; see :class:`ImmTestBlockCodec`). ``tbPerasCert`` is always
``Nothing`` here (Peras is NEW).
Haskell's ``hash`` (``hashable``) becomes BLAKE2b-256 over the same fields,
so header hashes are 32-byte ``bytes`` like Cardano's.

The generators are those of ``Test/Ouroboros/Storage/ChainDB/Paths.hs``
(``genFirstBlock``, ``genSuccessor``, ``genChainHelper``, :69-149) as
Hypothesis strategies, plus ``successors``, ``chains`` and
``getFragmentBetween`` of the ChainDB reference model
(``Test/Ouroboros/Storage/ChainDB/Model.hs:970-994, 1044-1055, 1334-1355``),
which the Paths tests use as oracles.
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import cbor2
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import DecoderErrorCustom, DecoderErrorLeftover
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    AnchorOrGenesis,
    anchor_to_hash,
)
from vibe.cardano.network.block import (
    GENESIS_HASH,
    BlockHash,
    ChainHash,
    GenesisHash,
    HeaderFields,
    HeaderHash,
)
from vibe.cardano.storage.immutable_db.api import BinaryBlockInfo
from vibe.cardano.storage.volatile_db.api import BlockInfo


@dataclass(frozen=True, slots=True)
class TestBody:
    """``TestBody`` (TestBlock.hs:208-230) without the Peras certificate."""

    __test__ = False

    fork_no: int
    is_valid: bool = True


@dataclass(frozen=True, slots=True)
class TestHeader:
    """``TestHeader`` (TestBlock.hs:178-195); ``ebb_epoch`` is ``EBB epoch`` or ``None``."""

    __test__ = False

    hash: HeaderHash
    prev_hash: ChainHash
    body_hash: bytes
    slot: int
    block_no: int
    chain_length: int
    ebb_epoch: int | None

    def get_header_fields(self) -> HeaderFields:
        """``instance HasHeader (Header TestBlock)`` (TestBlock.hs:260-266)."""
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)

    @property
    def is_ebb(self) -> bool:
        """``headerToIsEBB`` via ``headerIsEBB`` (TestBlock.hs:241-243)."""
        return self.ebb_epoch is not None

    def header_is_ebb(self) -> int | None:
        """``headerIsEBB`` (TestBlock.hs:241-243): the EBB's epoch, or ``None``."""
        return self.ebb_epoch


@dataclass(frozen=True, slots=True)
class TestBlock:
    """``TestBlock`` (TestBlock.hs:161-166)."""

    __test__ = False

    header: TestHeader
    body: TestBody

    def get_header(self) -> TestHeader:
        """``getHeader`` (TestBlock.hs:235-236)."""
        return self.header

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


def header_to_is_ebb(hdr: TestHeader) -> bool:
    return hdr.is_ebb


def hash_body(body: TestBody) -> bytes:
    """``hashBody`` (TestBlock.hs:295-296)."""
    return hashlib.blake2b(b"body|%d|%d" % (body.fork_no, body.is_valid), digest_size=32).digest()


def hash_header(
    prev: ChainHash, body_hash: bytes, slot: int, block_no: int, length: int, ebb: int | None
) -> bytes:
    """``hashHeader`` (TestBlock.hs:298-299): a hash of every field but the hash."""
    prev_bytes = b"G" if isinstance(prev, GenesisHash) else b"B" + prev.hash
    ebb_bytes = b"R" if ebb is None else b"E%d" % ebb
    data = b"|".join(
        [prev_bytes, body_hash, b"%d" % slot, b"%d" % block_no, b"%d" % length, ebb_bytes]
    )
    return hashlib.blake2b(data, digest_size=32).digest()


def mk_block(
    body: TestBody, prev: ChainHash, slot: int, block_no: int, length: int, ebb: int | None
) -> TestBlock:
    """``mkBlock`` (TestBlock.hs:392-424); every slot may hold an EBB here."""
    bh = hash_body(body)
    h = hash_header(prev, bh, slot, block_no, length, ebb)
    return TestBlock(TestHeader(h, prev, bh, slot, block_no, length, ebb), body)


def first_block(slot: int, body: TestBody) -> TestBlock:
    """``firstBlock`` (TestBlock.hs:427-436)."""
    return mk_block(body, GENESIS_HASH, slot, 0, 1, None)


def mk_next_block_(prev: HeaderFields, prev_length: int, slot: int, body: TestBody) -> TestBlock:
    """``mkNextBlock'`` (TestBlock.hs:438-452)."""
    return mk_block(body, BlockHash(prev.hash), slot, prev.block_no + 1, prev_length + 1, None)


def first_ebb(body: TestBody) -> TestBlock:
    """``firstEBB (const True)`` (TestBlock.hs:454-459)."""
    return mk_block(body, GENESIS_HASH, 0, 0, 1, 0)


def mk_next_ebb_(
    prev: HeaderFields, prev_length: int, slot: int, epoch: int, body: TestBody
) -> TestBlock:
    """``mkNextEBB' (const True)`` (TestBlock.hs:464-480): the EBB shares its predecessor's number."""
    return mk_block(body, BlockHash(prev.hash), slot, prev.block_no, prev_length + 1, epoch)


def mk_next_block(prev: TestBlock, slot: int, body: TestBody) -> TestBlock:
    """``mkNextBlock`` (TestBlock.hs:484-491): ``mkNextBlock'`` from the whole previous block."""
    return mk_next_block_(prev.get_header_fields(), prev.header.chain_length, slot, body)


def block_real_point(blk: TestBlock) -> RealPoint:
    """``blockRealPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/RealPoint.hs:105-108)."""
    return RealPoint(blk.header.slot, blk.header.hash)


# ---------------------------------------------------------------------------
# Disk codec (TestBlock.hs:317-333, :847-880)
# ---------------------------------------------------------------------------
#
# Haskell stores a ``TestBlock`` as its generic ``Serialise`` encoding: a
# 3-item list, the constructor index ``0``, then the header and the body, so
# the header starts at offset 2 (``testBlockHeaderOffset``) and is as long as
# its own encoding (``testBlockHeaderSize``). The codec below keeps that
# layout with cbor2 terms of its own. These bytes are never seen by a Haskell
# node: the iterator tests compare blocks, and the Haskell-format checks use
# the Haskell-written preview blocks instead.


def _header_term(h: TestHeader) -> list[Any]:
    prev = None if isinstance(h.prev_hash, GenesisHash) else h.prev_hash.hash
    ebb = -1 if h.ebb_epoch is None else h.ebb_epoch
    return [h.hash, prev, h.body_hash, h.slot, h.block_no, h.chain_length, ebb]


def _header_from_term(t: Any) -> TestHeader:
    if not (isinstance(t, list) and len(t) == 7):
        raise DecoderErrorCustom("TestHeader", "not a 7-item list")
    h, prev, body_hash, slot, block_no, length, ebb = t
    prev_hash: ChainHash = GENESIS_HASH if prev is None else BlockHash(prev)
    return TestHeader(h, prev_hash, body_hash, slot, block_no, length, None if ebb < 0 else ebb)


def encode_test_header(h: TestHeader) -> bytes:
    """The header's bytes in a stored block (``serialise . testHeader``, TestBlock.hs:320-321)."""
    return cbor2.dumps(_header_term(h))


def encode_test_block(blk: TestBlock) -> bytes:
    """``testBlockToLazyByteString`` (TestBlock.hs:323-324): ``[0, header, body]``."""
    body = [blk.body.fork_no, blk.body.is_valid]
    return b"\x83\x00" + encode_test_header(blk.header) + cbor2.dumps(body)


def _decode_term(raw: Any, pos: int) -> tuple[Any, int]:
    """One CBOR term of ``raw`` at ``pos`` and the offset after it."""
    fp = io.BytesIO(raw)
    fp.seek(pos)
    try:
        term = cbor2.CBORDecoder(fp).decode()
    except (ValueError, EOFError, cbor2.CBORDecodeError) as e:
        raise DecoderErrorCustom("TestBlock", str(e)) from e
    return term, fp.tell()


def decode_test_block(raw: bytes) -> TestBlock:
    """``testBlockFromLazyByteString`` (TestBlock.hs:326-333), leftovers rejected."""
    if raw[:2] != b"\x83\x00":
        raise DecoderErrorCustom("TestBlock", "not [0, header, body]")
    hdr_term, end = _decode_term(raw, 2)
    body_term, body_end = _decode_term(raw, end)
    if body_end != len(raw):
        raise DecoderErrorLeftover("TestBlock", raw[body_end:])
    if not (isinstance(body_term, list) and len(body_term) == 2):
        raise DecoderErrorCustom("TestBody", "not a 2-item list")
    return TestBlock(_header_from_term(hdr_term), TestBody(*body_term))


def test_block_is_valid(blk: TestBlock) -> bool:
    """``testBlockIsValid`` (TestBlock.hs:309-313): both hashes match their contents."""
    h = blk.header
    return h.body_hash == hash_body(blk.body) and h.hash == hash_header(
        h.prev_hash, h.body_hash, h.slot, h.block_no, h.chain_length, h.ebb_epoch
    )


test_block_is_valid.__test__ = False  # type: ignore[attr-defined]


class ImmTestBlockCodec:
    """The :class:`~vibe.cardano.storage.immutable_db.impl.ImmutableDbCodec` of :class:`TestBlock`.

    Haskell: ``EncodeDisk``/``DecodeDisk``/``HasBinaryBlockInfo``/
    ``ReconstructNestedCtxt`` of ``TestBlock`` (TestBlock.hs:847-880): the
    nested context is trivial (``CtxtTestBlock``).
    """

    def encode_disk(self, blk: TestBlock) -> bytes:
        return encode_test_block(blk)

    def get_binary_block_info(self, blk: TestBlock) -> BinaryBlockInfo:
        return BinaryBlockInfo(2, len(encode_test_header(blk.header)))

    def decode_disk(self, raw: bytes) -> TestBlock:
        return decode_test_block(raw)

    def reconstruct_prefix_len(self) -> int:
        return 0

    def reconstruct_nested_ctxt(self, prefix: bytes, block_size: int) -> object:
        return "CtxtTestBlock"

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> TestHeader:
        term, end = _decode_term(raw_header, 0)
        if end != len(raw_header):
            raise DecoderErrorLeftover("TestHeader", raw_header[end:])
        return _header_from_term(term)

    def disk_block_size(self, buf: Any, offset: int) -> int:
        """The extent of ``[0, header, body]`` at ``offset``: the prefix and two terms."""
        if bytes(buf[offset : offset + 2]) != b"\x83\x00":
            raise DecoderErrorCustom("TestBlock", "not [0, header, body]")
        data = bytes(buf)
        _hdr, end = _decode_term(data, offset + 2)
        _body, body_end = _decode_term(data, end)
        return body_end - offset

    def block_prev_hash(self, blk: TestBlock) -> ChainHash:
        return blk.header.prev_hash


class VolTestBlockCodec:
    """The :class:`~vibe.cardano.storage.volatile_db.types.VolatileDbCodec` of :class:`TestBlock`."""

    _imm = ImmTestBlockCodec()

    def encode_disk(self, blk: TestBlock) -> bytes:
        return encode_test_block(blk)

    def decode_disk(self, raw: bytes) -> TestBlock:
        return decode_test_block(raw)

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> TestHeader:
        return self._imm.decode_disk_dep(ctxt, raw_header)

    def get_nested_ctxt(self, blk: TestBlock) -> object:
        return "CtxtTestBlock"

    def get_binary_block_info(self, blk: TestBlock) -> tuple[int, int]:
        info = self._imm.get_binary_block_info(blk)
        return info.header_offset, info.header_size

    def block_hash(self, blk: TestBlock) -> bytes:
        return blk.header.hash

    def block_slot(self, blk: TestBlock) -> int:
        return blk.header.slot

    def block_no(self, blk: TestBlock) -> int:
        return blk.header.block_no

    def block_prev_hash(self, blk: TestBlock) -> ChainHash:
        return blk.header.prev_hash

    def block_to_is_ebb(self, blk: TestBlock) -> bool:
        return blk.header.is_ebb


#: ``(HeaderFields, IsEBB, ChainLength)`` of the previous block.
type PrevInfo = tuple[HeaderFields, bool, int]


def header_prev_info(hdr: TestHeader) -> PrevInfo:
    """``headerToPrevInfo`` (Paths.hs:196-203)."""
    return hdr.get_header_fields(), hdr.is_ebb, hdr.chain_length


def header_to_block_info(hdr: TestHeader) -> BlockInfo:
    """``headerToBlockInfo`` (Paths.hs:235-249): the offsets do not matter."""
    return BlockInfo(
        hash=hdr.hash,
        slot_no=hdr.slot,
        block_no=hdr.block_no,
        prev_hash=hdr.prev_hash,
        is_ebb=hdr.is_ebb,
        header_offset=0,
        header_size=0,
    )


def headers_to_block_info(hdrs: Iterable[TestHeader]) -> dict[HeaderHash, BlockInfo]:
    """``headersToBlockInfo`` (Paths.hs:251-256)."""
    return {h.hash: header_to_block_info(h) for h in hdrs}


# ---------------------------------------------------------------------------
# Generators (Test/Ouroboros/Storage/ChainDB/Paths.hs:64-149)
# ---------------------------------------------------------------------------

#: ``currentChainBody`` (Paths.hs:64-67).
CURRENT_CHAIN_BODY = TestBody(0, True)
#: ``genBody`` of ``generateFork`` (Paths.hs:191-194): fork number 1 to 3.
FORK_BODY = st.builds(TestBody, st.integers(1, 3), st.just(True))


def gen_first_block(draw, gen_body) -> TestBlock:
    """``genFirstBlock`` (Paths.hs:69-76)."""
    body = draw(gen_body)
    return draw(st.sampled_from([first_block(0, body), first_ebb(body)]))


def gen_successor(draw, prev: PrevInfo, gen_body) -> TestBlock:
    """``genSuccessor`` (Paths.hs:78-106): an EBB (weight 1, never after an EBB) or a block (3)."""
    flds, prev_was_ebb, prev_length = prev
    prev_slot = flds.slot
    weights = ([] if prev_was_ebb else ["ebb"]) + ["block"] * 3
    if draw(st.sampled_from(weights)) == "ebb":
        slot = draw(st.integers(prev_slot + 1, prev_slot + 2))
        return mk_next_ebb_(flds, prev_length, slot, 0, draw(gen_body))
    slot = draw(st.integers(prev_slot + (0 if prev_was_ebb else 1), prev_slot + 2))
    return mk_next_block_(flds, prev_length, slot, draw(gen_body))


def gen_chain_helper(
    draw, gen_body, n: int, prev: PrevInfo | None
) -> AnchoredFragment[TestHeader]:
    """``genChainHelper`` (Paths.hs:108-149): ``n`` headers after ``prev`` (genesis if ``None``)."""
    if prev is None:
        if n == 0:
            return AnchoredFragment.empty(ANCHOR_GENESIS)
        first = gen_first_block(draw, gen_body)
        headers = [first.header]
        info = header_prev_info(first.header)
        n -= 1
        anchor: AnchorOrGenesis = ANCHOR_GENESIS
    else:
        flds = prev[0]
        anchor = Anchor(slot=flds.slot, hash=flds.hash, block_no=flds.block_no)
        headers, info = [], prev
    for _ in range(n):
        blk = gen_successor(draw, info, gen_body)
        headers.append(blk.header)
        info = header_prev_info(blk.header)
    return AnchoredFragment.from_oldest_first(anchor, headers)


@st.composite
def block_trees(draw, max_blocks: int = 40, disconnect: bool = True):
    """A VolatileDB's worth of headers: random forks, some with a missing predecessor.

    Each block extends a random earlier block (``genSuccessor``) or genesis
    (``genFirstBlock``). With ``disconnect``, a few blocks are then removed,
    so their successors' predecessors are not in the DB (garbage-collected or
    not yet arrived). Returns ``(headers, removed)``.
    """
    n = draw(st.integers(0, max_blocks))
    headers: list[TestHeader] = []
    fork_no = 0
    for _ in range(n):
        fork_no += 1  # unique bodies, so equal slots still give distinct blocks
        body = st.just(TestBody(fork_no, True))
        if not headers or draw(st.integers(0, 9)) == 0:
            headers.append(gen_first_block(draw, body).header)
        else:
            parent = draw(st.sampled_from(headers))
            headers.append(gen_successor(draw, header_prev_info(parent), body).header)
    removed: list[TestHeader] = []
    if disconnect and headers:
        k = draw(st.integers(0, min(3, len(headers))))
        idx = draw(st.lists(st.integers(0, len(headers) - 1), min_size=k, max_size=k, unique=True))
        removed = [headers[i] for i in idx]
        headers = [h for i, h in enumerate(headers) if i not in set(idx)]
    return headers, removed


# ---------------------------------------------------------------------------
# The ChainDB reference model (Test/Ouroboros/Storage/ChainDB/Model.hs)
# ---------------------------------------------------------------------------


def model_successors(hdrs: Iterable[TestHeader]) -> dict[ChainHash, dict[HeaderHash, TestHeader]]:
    """``successors`` (Model.hs:1044-1055): predecessor hash to its successors by hash."""
    out: dict[ChainHash, dict[HeaderHash, TestHeader]] = {}
    for h in hdrs:
        out.setdefault(h.prev_hash, {})[h.hash] = h
    return out


def model_chains_from(hdrs: Iterable[TestHeader], root: ChainHash) -> list[list[TestHeader]]:
    """``chains`` (Model.hs:970-994), started at ``root`` instead of ``Chain.Genesis``.

    ``go ch``: if the head of ``ch`` has successors, the chains through each of
    them (successors in ``Map.elems`` order, ascending hash), else ``[ch]``
    ("Always Extend"). From genesis this is exactly ``chains``.
    """
    fwd = model_successors(hdrs)

    def go(head: ChainHash, ch: list[TestHeader]) -> list[list[TestHeader]]:
        succs = [fwd[head][k] for k in sorted(fwd.get(head, {}))]
        if not succs:
            return [ch]
        out: list[list[TestHeader]] = []
        for b in succs:
            out.extend(go(BlockHash(b.hash), [*ch, b]))
        return out

    return go(root, [])


def model_get_fragment_between(
    bs: dict[HeaderHash, TestHeader], anchor: AnchorOrGenesis, h: ChainHash
) -> AnchoredFragment[TestHeader] | None:
    """``getFragmentBetween`` (Model.hs:1334-1355): the fragment from ``anchor`` to ``h``.

    Matches the anchor by hash only, as the model does.
    """
    blocks: list[TestHeader] = []
    while True:
        if h == anchor_to_hash(anchor):
            return AnchoredFragment.from_newest_first(anchor, blocks)
        if isinstance(h, GenesisHash):
            return None
        block = bs.get(h.hash)
        if block is None:
            return None
        blocks.append(block)
        h = block.prev_hash
