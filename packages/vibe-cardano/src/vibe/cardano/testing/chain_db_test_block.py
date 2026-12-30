"""The storage-test ``TestBlock`` and its ``ExtLedgerState`` dictionaries, for the ChainDB tests.

Haskell: ``Test.Ouroboros.Storage.TestBlock``
(vendor/ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Ouroboros/Storage/TestBlock.hs,
``TB`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc). Moved here from the
ChainDB unit tests (m7.6.6a) so the chain-selection replay of Haskell's
ChainDB state-machine traces can use the same dictionaries.

The block (TB:161-243), ``hashBody`` and ``hashHeader`` (TB:295-299),
``ChainLength`` (TB:384-386), ``mkBlock``, ``firstBlock``, ``mkNextBlock'``,
``firstEBB``, ``mkNextEBB'`` and ``mkNextBlock`` (TB:392-491) and the disk
codec the real ImmutableDB and VolatileDB need (TB:317-333, :847-880; see
:class:`ImmTestBlockCodec`). Haskell's ``hash`` (``hashable``) becomes
BLAKE2b-256 over the same fields, so header hashes are 32-byte ``bytes``
like Cardano's. A body may carry a mock Peras certificate (``tbPerasCert``,
TB:208-230), given here by its round number only.

What chain selection needs of the block type (m7.6.6a), each with its
Haskell instance:

* ``BftWithEBBsTiebreakerView`` and its ``Ord`` (TB:509-539), with the
  ``ChainOrder`` of ``SimpleChainOrder`` (Abstract.hs:291-307):
  :func:`compare_bft_with_ebbs`, :func:`prefer_bft_with_ebbs`;
* ``BlockProtocol TestBlock = ModChainSel (Bft BftMockCrypto)
  BftWithEBBsTiebreakerView`` (TB:541-543): :func:`select_view`
  (``tiebreakerView``, TB:570-575) and :class:`BftMock`, the BFT header
  check with mock signatures (``validateView``, TB:553-568; Protocol/BFT.hs);
* ``ApplyBlock LedgerState TestBlock`` (TB:633-660): ``InvalidHash`` and
  ``InvalidBlock`` (:class:`TestBlockError`);
* ``HasAnnTip`` (``TipInfoIsEBB``, TB:684-687), ``BasicEnvelopeValidation``
  (TB:693-709) and ``additionalEnvelopeChecks`` (``UnexpectedEBBInSlot``,
  TB:711-735), through :class:`EnvelopeView`;
* the ``ExtLedgerState`` application (``Ledger.Extended.applyHelper``,
  Extended.hs:288-333): ledger, then header, then the Peras certificate;
  :class:`TestExtLedger` is that ``ApplyBlock`` dictionary for the generic
  LedgerDB;
* ``BlockSupportsDiffusionPipelining`` via ``SelectViewDiffusionPipelining``
  (TB:905-907);
* ``HasHardForkHistory`` (``neverForksHardForkSummary``, TB:745-747): slot
  times are ``slot * 20 s`` (``mkTestConfig``'s slot length, TB:811-812) and
  the epoch size is the chunk size (``eraEpochSize = EpochSize
  numRegularBlocks``, TB:818-820).

Peras in 5.5.0.0: the Peras state starts as ``PerasEpochContextResolver
NoPerasEnabled NoPerasEnabled`` and ticking it is disabled ("HOTFIX",
Extended.hs:247-258), so ``resolveRoundNo`` fails for every round
(Peras/Context.hs:382-420) and a block that carries a certificate is
invalid with ``ExtValidationErrorPerasEpochContextResolver``. Cardano blocks
carry no certificate, so this rule matters to the TestBlock only
(``docs/specs/gaps/storage.md``).
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

import cbor2

from vibe.cardano.binary.decoding import DecoderErrorCustom, DecoderErrorLeftover
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    SelectViewDiffusionPipelining,
)
from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.header_validation import (
    HeaderError,
    HeaderState,
    HeaderWithTime,
    genesis_header_state,
    revalidate_header,
    tick_header_state,
    validate_header,
)
from vibe.cardano.consensus.ledger.extended import (
    ExtLedgerState,
    ExtValidationError,
    ExtValidationErrorHeader,
    ExtValidationErrorLedger,
    ExtValidationErrorPerasEpochContextResolver,
    PerasEpochContextNotFoundForRound,
    TopLevelConfig,
)
from vibe.cardano.consensus.protocol.abstract import (
    SelectView,
    ShouldNotSwitch,
    ShouldSwitch,
    ShouldSwitchOutcome,
    compare_select_view,
    prefer_candidate_select_view,
)
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    BlockHash,
    ChainHash,
    GenesisHash,
    HeaderFields,
    HeaderHash,
    Origin,
    Point,
    PointOrOrigin,
)
from vibe.cardano.storage.immutable_db.api import BinaryBlockInfo
from vibe.cardano.storage.volatile_db.api import BlockInfo

__all__ = [
    "SLOT_LENGTH_S",
    "BftMock",
    "BftValidationErr",
    "BftWithEBBsTiebreakerView",
    "EnvelopeView",
    "ImmTestBlockCodec",
    "InvalidBlock",
    "InvalidHash",
    "TestBlock",
    "TestBlockConfig",
    "TestBlockError",
    "TestBody",
    "TestExtLedger",
    "TestHeader",
    "TestLedger",
    "TipInfoIsEBB",
    "UnexpectedEBBInSlot",
    "VolTestBlockCodec",
    "block_real_point",
    "chain_sel_config",
    "compare_bft_with_ebbs",
    "decode_test_block",
    "encode_test_block",
    "encode_test_header",
    "first_block",
    "first_ebb",
    "hash_body",
    "hash_header",
    "header_prev_info",
    "header_to_block_info",
    "header_to_is_ebb",
    "headers_to_block_info",
    "mk_block",
    "mk_next_block",
    "mk_next_block_",
    "mk_next_ebb_",
    "prefer_bft_with_ebbs",
    "select_view",
    "test_block_chain_sync_header_checks",
    "test_block_hard_fork_summary",
    "test_block_is_valid",
    "test_block_ledger_view_forecast_at",
    "test_ext_genesis",
    "tie_break_hash",
]


@dataclass(frozen=True, slots=True)
class TestBody:
    """``TestBody`` (TestBlock.hs:208-230).

    ``peras_cert_round`` stands for ``tbPerasCert``: ``None`` is ``Nothing``,
    otherwise the round of the mock certificate (``MockPerasCert``,
    Peras/Cert/Mock.hs:54); the rest of the certificate does not matter
    because no round resolves in 5.5.0.0 (see the module docstring).
    """

    __test__ = False

    fork_no: int
    is_valid: bool = True
    peras_cert_round: int | None = None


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


def header_to_is_ebb(hdr: Any) -> bool:
    return hdr.is_ebb


def hash_body(body: TestBody) -> bytes:
    """``hashBody`` (TestBlock.hs:295-296)."""
    data = b"body|%d|%d" % (body.fork_no, body.is_valid)
    if body.peras_cert_round is not None:
        data += b"|cert|%d" % body.peras_cert_round
    return hashlib.blake2b(data, digest_size=32).digest()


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
    body: list[Any] = [blk.body.fork_no, blk.body.is_valid]
    if blk.body.peras_cert_round is not None:
        body.append(blk.body.peras_cert_round)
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
    if not (isinstance(body_term, list) and len(body_term) in (2, 3)):
        raise DecoderErrorCustom("TestBody", "not a 2- or 3-item list")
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
# Chain order (TB:509-543; Abstract.hs:291-307)
# ---------------------------------------------------------------------------


def tie_break_hash(h: bytes) -> int:
    """The ``Int`` a header hash orders by: the last 8 bytes, signed big-endian.

    A ``TestHeaderHash`` is an ``Int`` (TB:169) and the replay of Haskell's
    traces stores it as its 8-byte big-endian form behind 24 zero bytes, so
    this recovers Haskell's value there. For the BLAKE2b hashes of this
    module it is an arbitrary but fixed order, as ``hashable``'s is.
    """
    return int.from_bytes(h[-8:], "big", signed=True)


@dataclass(frozen=True, slots=True)
class BftWithEBBsTiebreakerView:
    """Haskell: ``data BftWithEBBsTiebreakerView`` (TB:509-516)."""

    bebb_is_ebb: bool
    bebb_chain_length: int
    bebb_hash: int


def compare_bft_with_ebbs(a: BftWithEBBsTiebreakerView, b: BftWithEBBsTiebreakerView) -> int:
    """An EBB first (it is longer than the block with its number), then the chain length, then the hash.

    Haskell: ``instance Ord BftWithEBBsTiebreakerView`` (TB:518-539):
    ``score lIsEBB `compare` score rIsEBB <> lChainLength `compare`
    rChainLength <> lHash `compare` rHash`` with ``score IsEBB = 1``.
    """
    ka = (int(a.bebb_is_ebb), a.bebb_chain_length, a.bebb_hash)
    kb = (int(b.bebb_is_ebb), b.bebb_chain_length, b.bebb_hash)
    return (ka > kb) - (ka < kb)


class _SimpleChainOrder:
    """``ChainOrder`` of ``SimpleChainOrder sv``: switch iff ``ours < cand``.

    Haskell: ``instance Ord sv => ChainOrder (SimpleChainOrder sv)``
    (Abstract.hs:296-307); the reason is ``()``.
    """

    __slots__ = ()

    def prefer_candidate(
        self, cfg: object, ours: BftWithEBBsTiebreakerView, cand: BftWithEBBsTiebreakerView
    ) -> ShouldSwitchOutcome[tuple[()]]:
        c = compare_bft_with_ebbs(ours, cand)
        return ShouldSwitch(()) if c < 0 else ShouldNotSwitch(c)


_SIMPLE_CHAIN_ORDER = _SimpleChainOrder()


def select_view(bcfg: TestBlockConfig, hdr: Any) -> SelectView[BftWithEBBsTiebreakerView]:
    """``selectView bcfg hdr = SelectView (blockNo hdr) (tiebreakerView bcfg hdr)``.

    Haskell: ``selectView`` (SupportsProtocol.hs:53-62) and ``tiebreakerView``
    (TB:570-575).
    """
    f = hdr.get_header_fields()
    return SelectView(
        f.block_no,
        BftWithEBBsTiebreakerView(
            header_to_is_ebb(hdr), bcfg.chain_length_of(hdr), tie_break_hash(f.hash)
        ),
    )


def compare_select_views(
    a: SelectView[BftWithEBBsTiebreakerView], b: SelectView[BftWithEBBsTiebreakerView]
) -> int:
    """``compare`` on ``SelectView (BlockProtocol TestBlock)`` (Abstract.hs:358-363)."""
    return compare_select_view(compare_bft_with_ebbs, a, b)


def prefer_bft_with_ebbs(
    ours: SelectView[BftWithEBBsTiebreakerView], cand: SelectView[BftWithEBBsTiebreakerView]
) -> ShouldSwitchOutcome[Any]:
    """``preferCandidate`` on select views (Abstract.hs:376-385) over ``SimpleChainOrder``."""
    return prefer_candidate_select_view(_SIMPLE_CHAIN_ORDER, None, ours, cand)


# ---------------------------------------------------------------------------
# Configuration (TB:270-290, :785-830)
# ---------------------------------------------------------------------------

#: ``slotLengthFromSec 20`` of ``mkTestConfig`` (TB:811-812).
SLOT_LENGTH_S = 20


def _chain_length(hdr: Any) -> int:
    return hdr.chain_length  # type: ignore[no-any-return]


def _test_block_body(blk: Any) -> tuple[bool, int | None]:
    return blk.body.is_valid, blk.body.peras_cert_round


@dataclass(frozen=True, slots=True)
class TestBlockConfig:
    """``TestBlockConfig`` (TB:270-290) plus what ``mkTestConfig`` fixes (TB:785-830).

    Attributes:
        k: ``SecurityParam``.
        epoch_size: ``eraEpochSize = EpochSize numRegularBlocks``.
        ebbs_allowed: ``testBlockEBBsAllowed = chunkCanContainEBB``.
        num_core_nodes: ``testBlockNumCoreNodes = NumCoreNodes 1``.
        chain_length_of: ``thChainLength . unTestHeader`` of a header
            (vibe-only: the trace replay reads it from Haskell's header bytes).
        body_of: ``(tbIsValid, round of tbPerasCert)`` of a block (vibe-only,
            likewise).
    """

    __test__ = False

    k: int
    epoch_size: int
    ebbs_allowed: bool
    num_core_nodes: int = 1
    chain_length_of: Callable[[Any], int] = _chain_length
    body_of: Callable[[Any], tuple[bool, int | None]] = _test_block_body
    checkpoints: Mapping[int, bytes] = field(default_factory=dict)

    def top_level_config(self) -> TopLevelConfig:
        """The ``TopLevelConfig`` ``validateHeader`` reads (``configBlock``, ``configConsensus``)."""
        return TopLevelConfig(
            protocol=self,
            ledger=self,
            block=self,
            codec=None,
            storage=None,
            checkpoints=self.checkpoints,
        )


# ---------------------------------------------------------------------------
# The BFT header check with mock signatures (TB:549-568; Protocol/BFT.hs)
# ---------------------------------------------------------------------------


class BftValidationErr(Exception):
    """Haskell: ``data BftValidationErr = BftInvalidSignature String`` (BFT.hs:175)."""


@dataclass(frozen=True, slots=True)
class _BftValidateView:
    """``BftValidateView`` with a mock signature: the signing key's number (``SignKeyMockDSIGN n``)."""

    sign_key: int


class BftMock:
    """``ConsensusProtocol (ModChainSel (Bft BftMockCrypto) ...)``, the parts header validation uses.

    ``ModChainSel`` changes only the chain order (``ModChainSel.hs``); the
    chain-dependent state of ``Bft`` is ``()``. ``updateChainDepState``
    verifies the mock signature against the expected leader's key
    (``slot mod numNodes``, BFT.hs:146-162): ``validateView`` signs with key
    ``slot mod numCore`` (TB:553-568), and with one core node both are 0, so
    a TestBlock header always passes, as in Haskell.
    """

    __slots__ = ()

    def tick_chain_dep_state(self, cfg: TestBlockConfig, lv: object, slot: int, st: None) -> None:
        """Haskell: ``tickChainDepState _ _ _ _ = TickedTrivial`` (BFT.hs:165)."""
        return None

    def update_chain_dep_state(
        self, cfg: TestBlockConfig, view: _BftValidateView, slot: int, st: None
    ) -> None:
        """Haskell: ``updateChainDepState`` (BFT.hs:146-162)."""
        expected_leader = slot % cfg.num_core_nodes
        if view.sign_key != expected_leader:
            raise BftValidationErr(
                f"BftInvalidSignature: key {view.sign_key} != {expected_leader}"
            )
        return None

    def reupdate_chain_dep_state(
        self, cfg: TestBlockConfig, view: _BftValidateView, slot: int, st: None
    ) -> None:
        """Haskell: ``reupdateChainDepState _ _ _ _ = ()`` (BFT.hs:164)."""
        return None


_BFT = BftMock()


# ---------------------------------------------------------------------------
# Envelope (TB:684-735)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TipInfoIsEBB:
    """``TipInfoIsEBB (HeaderHash blk) IsEBB``, ``TipInfo TestBlock`` (TB:684-687)."""

    hash: bytes
    is_ebb: bool

    def tip_info_hash(self) -> bytes:
        """Haskell: ``tipInfoHash _ (TipInfoIsEBB h _) = h`` (TB:686)."""
        return self.hash


class UnexpectedEBBInSlot(Exception):
    """Haskell: ``TestBlockOtherHeaderEnvelopeError = UnexpectedEBBInSlot !SlotNo`` (TB:689-691)."""

    def __init__(self, slot: int) -> None:
        super().__init__(f"UnexpectedEBBInSlot {slot}")
        self.slot = slot


class EnvelopeView:
    """A TestBlock header seen through ``ValidateEnvelope`` and ``BlockSupportsProtocol``.

    :func:`~vibe.cardano.consensus.header_validation.validate_header` takes
    the class methods from ``type(hdr)``, so the TestBlock instances live on
    this wrapper; it also carries the configuration
    ``additionalEnvelopeChecks`` reads.
    """

    __slots__ = ("_cfg", "_hdr")

    def __init__(self, hdr: Any, cfg: TestBlockConfig) -> None:
        self._hdr = hdr
        self._cfg = cfg

    def get_header_fields(self) -> HeaderFields:
        return self._hdr.get_header_fields()  # type: ignore[no-any-return]

    def header_prev_hash(self) -> ChainHash:
        """Haskell: ``headerPrevHash`` (``thPrevHash``, TB:254-258)."""
        return self._hdr.prev_hash  # type: ignore[no-any-return]

    def get_tip_info(self) -> TipInfoIsEBB:
        """Haskell: ``getTipInfo b = TipInfoIsEBB (blockHash b) (headerToIsEBB b)`` (TB:687)."""
        return TipInfoIsEBB(self.get_header_fields().hash, header_to_is_ebb(self._hdr))

    @classmethod
    def expected_first_block_no(cls) -> int:
        """Haskell: ``expectedFirstBlockNo _ = BlockNo 0`` (TB:703)."""
        return 0

    @classmethod
    def expected_next_block_no(cls, old_tip: TipInfoIsEBB, new: TipInfoIsEBB, prev: int) -> int:
        """An EBB shares its predecessor's block number (TB:706-709)."""
        if not old_tip.is_ebb and new.is_ebb:
            return prev
        return prev + 1

    @classmethod
    def minimum_possible_slot_no(cls) -> int:
        """Haskell: ``minimumPossibleSlotNo _ = SlotNo 0`` (TB:694)."""
        return 0

    @classmethod
    def minimum_next_slot_no(cls, old_tip: TipInfoIsEBB, new: TipInfoIsEBB, prev: int) -> int:
        """An EBB shares its slot with its successor (TB:697-700)."""
        if old_tip.is_ebb and not new.is_ebb:
            return prev
        return prev + 1

    @classmethod
    def other_header_envelope_error(cls) -> type[Exception]:
        return UnexpectedEBBInSlot

    def additional_envelope_checks(self, cfg: TopLevelConfig, ledger_view: object) -> None:
        """An EBB only where the chunks allow one and at an epoch start.

        Haskell: ``additionalEnvelopeChecks`` (TB:714-735): ``when (fromIsEBB
        newIsEBB && not (canBeEBB actualSlotNo)) $ throwError
        (UnexpectedEBBInSlot actualSlotNo)``, ``canBeEBB s =
        testBlockEBBsAllowed && s `mod` epochSlots == 0``.
        """
        slot = self.get_header_fields().slot
        if header_to_is_ebb(self._hdr) and not (
            self._cfg.ebbs_allowed and slot % self._cfg.epoch_size == 0
        ):
            raise UnexpectedEBBInSlot(slot)

    @classmethod
    def block_protocol(cls) -> BftMock:
        return _BFT

    @classmethod
    def protocol_validation_err(cls) -> type[Exception]:
        return BftValidationErr

    def validate_view(self, block_cfg: TestBlockConfig) -> _BftValidateView:
        """Haskell: ``validateView`` (TB:553-568): signed with ``SignKeyMockDSIGN (slot mod numCore)``."""
        return _BftValidateView(self.get_header_fields().slot % block_cfg.num_core_nodes)


# ---------------------------------------------------------------------------
# The ledger (TB:577-680) and ExtLedgerState (Extended.hs:288-333)
# ---------------------------------------------------------------------------


class TestBlockError(Exception):
    """Haskell: ``data TestBlockError`` (TB:577-586)."""

    __test__ = False


class InvalidHash(TestBlockError):
    """Haskell: ``InvalidHash expected actual`` (TB:579-583)."""

    def __init__(self, expected: ChainHash, actual: ChainHash) -> None:
        super().__init__(f"InvalidHash {expected!r} {actual!r}")
        self.expected = expected
        self.actual = actual


class InvalidBlock(TestBlockError):
    """Haskell: ``InvalidBlock``, the block itself is invalid (TB:584-585)."""


@dataclass(frozen=True, slots=True)
class TestLedger:
    """``LedgerState TestBlock``: the last applied block, as point and hash (TB:665-675).

    Attributes:
        last_applied_point: ``lastAppliedPoint``.
        last_applied_hash: ``lastAppliedHash``.
        latest_peras_cert_round: ``latestPerasCertRound``; always ``None``,
            since a block with a certificate never applies (module docstring).
    """

    __test__ = False

    last_applied_point: PointOrOrigin
    last_applied_hash: ChainHash
    latest_peras_cert_round: int | None = None


def test_ext_genesis() -> tuple[ExtLedgerState[TestLedger], dict[Any, Any]]:
    """``testInitExtLedger`` with its (empty) tables.

    Haskell: ``testInitLedger = TestLedger GenesisPoint GenesisHash Nothing``
    and ``testInitExtLedger`` (TB:772-783): ``genesisHeaderState ()`` and the
    initial Peras state.
    """
    return ExtLedgerState(TestLedger(ORIGIN, GENESIS_HASH), genesis_header_state(None)), {}


test_ext_genesis.__test__ = False  # type: ignore[attr-defined]

_PERAS_NOT_ENABLED = (
    "no current epoch context available because Peras isn't enabled; "
    "no previous epoch context available because Peras isn't enabled"
)


class TestExtLedger:
    """The ``ApplyBlock ExtLedgerState TestBlock`` dictionary for the generic LedgerDB.

    The tables are trivial (``LedgerTablesAreTrivial``, TB:606-631): no
    keys, no diffs. Applying a block is ``applyHelper`` (Extended.hs:288-333)
    after the tick (``tickThenApply``): the ledger rule (``InvalidHash``,
    ``InvalidBlock``), then ``validateHeader``, then the Peras certificate.
    Ticking changes nothing (TB:601-604; BFT.hs:165; the Peras tick is
    disabled, Extended.hs:247-258).
    """

    __test__ = False

    ledger_error = ExtValidationError

    def __init__(
        self, cfg: TestBlockConfig, get_header: Callable[[Any], Any] | None = None
    ) -> None:
        self.cfg = cfg
        self._top = cfg.top_level_config()
        self._get_header = get_header or (lambda b: b.get_header())

    def get_tip(self, state: ExtLedgerState[TestLedger]) -> PointOrOrigin:
        """Haskell: ``getTip = castPoint . lastAppliedPoint`` (TB:590-591)."""
        return state.ledger_state.last_applied_point

    def get_block_key_sets(self, blk: Any) -> Collection[Any]:
        """Haskell: ``getBlockKeySets _blk = emptyLedgerTables`` (TB:662-663)."""
        return ()

    def _apply(
        self, blk: Any, st: ExtLedgerState[TestLedger], *, validate: bool
    ) -> ExtLedgerState[TestLedger]:
        hdr = self._get_header(blk)
        f = hdr.get_header_fields()
        ticked = tick_header_state(_BFT, self.cfg, None, f.slot, st.header_state)
        if validate:
            led = st.ledger_state
            if hdr.prev_hash != led.last_applied_hash:
                raise ExtValidationErrorLedger(InvalidHash(led.last_applied_hash, hdr.prev_hash))
            is_valid, cert_round = self.cfg.body_of(blk)
            if not is_valid:
                raise ExtValidationErrorLedger(InvalidBlock())
            try:
                hs: HeaderState[None] = validate_header(
                    self._top, None, EnvelopeView(hdr, self.cfg), ticked
                )
            except HeaderError as e:
                raise ExtValidationErrorHeader(e) from e
            if cert_round is not None:
                # ``extractAndValidatePerasCertFromBlock`` with the initial
                # resolver: ``resolveRoundNo`` fails (Peras/Context.hs:382-420).
                raise ExtValidationErrorPerasEpochContextResolver(
                    PerasEpochContextNotFoundForRound(cert_round, _PERAS_NOT_ENABLED)
                )
        else:
            hs = revalidate_header(self._top, None, EnvelopeView(hdr, self.cfg), ticked)
        return ExtLedgerState(
            TestLedger(Point(slot=f.slot, hash=f.hash), BlockHash(f.hash)),
            hs,
            st.peras_state,
        )

    def tick_then_apply(
        self, evs: Any, blk: Any, state: ExtLedgerState[TestLedger], values: Mapping[Any, Any]
    ) -> tuple[ExtLedgerState[TestLedger], dict[Any, Any]]:
        """Haskell: ``tickThenApply`` (Abstract.hs:244-252) of ``ExtLedgerState TestBlock``."""
        return self._apply(blk, state, validate=True), {}

    def tick_then_reapply(
        self, evs: Any, blk: Any, state: ExtLedgerState[TestLedger], values: Mapping[Any, Any]
    ) -> tuple[ExtLedgerState[TestLedger], dict[Any, Any]]:
        """Haskell: ``tickThenReapply`` (Abstract.hs:254-262): no checks."""
        return self._apply(blk, state, validate=False), {}


# ---------------------------------------------------------------------------
# The ChainSel dictionaries (m7.6.6a)
# ---------------------------------------------------------------------------


def mk_header_with_time(ext: object, hdr: Any) -> HeaderWithTime[Any]:
    """``mkHeaderWithTime`` with the never-forking summary: slot ``s`` starts at ``20 s``.

    Haskell: ``mkHeaderWithTime`` (HeaderValidation.hs) over
    ``neverForksHardForkSummary`` (TB:745-747) with ``eraSlotLength =
    slotLengthFromSec 20`` (TB:811-812) and system start 0.
    """
    return HeaderWithTime(
        hdr, RelativeTime(Fraction(hdr.get_header_fields().slot * SLOT_LENGTH_S))
    )


def test_block_hard_fork_summary(cfg: TestBlockConfig) -> Any:
    """``hardForkSummary = neverForksHardForkSummary id`` of the TestBlock (TB:745-747).

    One unbounded era: ``eraEpochSize``, ``eraSlotLength = slotLengthFromSec
    20`` and ``eraGenesisWin = 2k`` of ``mkTestConfig`` (TB:811-826).
    """
    from vibe.cardano.consensus.blockchain_time import SlotLength
    from vibe.cardano.consensus.hardfork.history.summary import never_forks_summary

    return never_forks_summary(
        cfg.epoch_size, SlotLength(Fraction(SLOT_LENGTH_S)), 2 * cfg.k, None
    )


test_block_hard_fork_summary.__test__ = False  # type: ignore[attr-defined]


def test_block_ledger_view_forecast_at(_cfg: object, st: TestLedger) -> Any:
    """``ledgerViewForecastAt _ = trivialForecast`` (TB:737-739): ``()`` at every slot."""
    from vibe.cardano.consensus.forecast import constant_forecast_of

    p = st.last_applied_point
    return constant_forecast_of(None, ORIGIN if isinstance(p, Origin) else p.slot)


test_block_ledger_view_forecast_at.__test__ = False  # type: ignore[attr-defined]


def test_block_chain_sync_header_checks(
    cfg: TestBlockConfig,
    system_time: Any,
    *,
    get_past_ledger: Callable[[Any], Any],
    get_is_invalid_block: Callable[[], Any],
    get_current_chain: Callable[[Any], Any],
    pipelining: Any,
    prefer_theirs: Callable[[Any, Any], bool] | None = None,
    ledger_view_forecast_at: Callable[[Any, Any], Any] = test_block_ledger_view_forecast_at,
) -> Any:
    """The chain-sync client's header checks (M7.7.13) over the TestBlock's instances.

    The node's checks
    (:class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`)
    with the TestBlock dictionaries Haskell's ``TestBlock`` gives them:
    ``realHeaderInFutureCheck defaultClockSkew system_time`` over
    ``neverForksHardForkSummary`` (TB:745-747), ``trivialForecast``
    (TB:737-739; a test may pass a bounded one), ``validateHeader`` through
    :class:`EnvelopeView` (the envelope, TB:694-735, and ``Bft`` with mock
    signatures, TB:549-568), ``headerPrevHash = thPrevHash``.
    ``prefer_theirs`` (``checkPreferTheirsOverOurs``) defaults to the
    longer chain (``preferAnchoredCandidate`` by block number, without the
    TestBlock's tiebreaker).
    """
    from vibe.cardano.consensus.header_validation import validate_header_history
    from vibe.cardano.consensus.in_future_check import (
        DEFAULT_CLOCK_SKEW,
        real_header_in_future_check,
    )
    from vibe.cardano.network.chainsync_header_checks import (
        ChainSyncHeaderChecks,
        wait_for_our_chain_to_move,
    )

    top = cfg.top_level_config()

    def validate(ledger_view: Any, hdr: Any, slot_time: Any, history: Any) -> Any:
        return validate_header_history(
            top, ledger_view, EnvelopeView(hdr, cfg), slot_time, history
        )

    def prefer(ours: Any, theirs: Any) -> bool:
        # The longer chain; the TestBlock's tiebreaker plays no part in these tests.
        def length(frag: Any) -> int:
            n = frag.head_block_no()
            return -1 if isinstance(n, Origin) else int(n)

        return length(theirs) > length(ours)

    return ChainSyncHeaderChecks(
        in_future_check=real_header_in_future_check(
            DEFAULT_CLOCK_SKEW,
            system_time,
            hard_fork_summary=lambda _lcfg, _lst: test_block_hard_fork_summary(cfg),
        ),
        ledger_config=cfg,
        ledger_view_forecast_at=ledger_view_forecast_at,
        validate_header=validate,
        get_past_ledger=get_past_ledger,
        get_is_invalid_block=get_is_invalid_block,
        prefer_theirs=prefer if prefer_theirs is None else prefer_theirs,
        wait_our_chain_moved=wait_for_our_chain_to_move(get_current_chain),
        pipelining=pipelining,
        header_prev_hash=lambda hdr: hdr.prev_hash,
    )


test_block_chain_sync_header_checks.__test__ = False  # type: ignore[attr-defined]


def chain_sel_config(cfg: TestBlockConfig, get_header: Callable[[Any], Any] | None = None) -> Any:
    """The :class:`~vibe.cardano.storage.chain_db.chain_sel.ChainSelConfig` of the TestBlock.

    ``SelectViewDiffusionPipelining`` is the TestBlock's pipelining (TB:905-907).
    """
    from vibe.cardano.storage.chain_db.chain_sel import ChainSelConfig

    return ChainSelConfig(
        k=cfg.k,
        block_config=cfg,
        select_view=select_view,
        compare_select_views=compare_select_views,
        prefer_candidate=prefer_bft_with_ebbs,
        header_to_is_ebb=header_to_is_ebb,
        get_header=get_header or (lambda b: b.get_header()),
        pipelining=SelectViewDiffusionPipelining(select_view, compare_select_views),
        mk_header_with_time=mk_header_with_time,
        slot_to_epoch=lambda _st, slot: divmod(slot, cfg.epoch_size),
    )
