"""Header validation: ``Ouroboros.Consensus.HeaderValidation`` and ``.HeaderStateHistory``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a), filled in by
plan module 3.8a (``m7.3.8a-header-validation``). It holds:

* ``AnnTip``, ``HeaderState`` and ``TickedHeaderState``, with their CBOR;
* the envelope checks (``validateEnvelope``: block number, slot number,
  previous hash, checkpoints, then the block's ``additionalEnvelopeChecks``)
  and ``HeaderEnvelopeError``;
* ``validateHeader`` (envelope first, then the protocol's
  ``updateChainDepState``) and ``revalidateHeader``; ``HeaderError``;
* ``HeaderWithTime``;
* ``HeaderStateHistory`` and ``HeaderStateWithTime``
  (``Ouroboros.Consensus.HeaderStateHistory``), used by ChainSync and the
  ChainDB;
* :class:`HeaderValidator`: the seam the node and ``FakeHeaderValidator``
  (``vibe.cardano.testing.fakes.header_validation``) share. It has no Haskell
  record: it is ``validateHeader`` with the configuration applied.

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4):

* ``HV`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HeaderValidation.hs;
* ``HSH`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HeaderStateHistory.hs;
* ``AB`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/Abstract.hs;
* ``SP`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/SupportsProtocol.hs.

Python representation of the type classes. ``blk`` is the header's class: a
header object carries its block type's dictionary, the way a Haskell
instance is chosen by the type. :class:`ValidateEnvelope` lists what
``validateEnvelope`` needs (``HasHeader (Header blk)``, ``GetPrevHash``,
``HasAnnTip``, ``BasicEnvelopeValidation``, ``ValidateEnvelope``) and
:class:`BlockSupportsProtocol` what ``validateHeader`` adds. The class-level
methods (``expectedNextBlockNo`` and the rest take a ``proxy blk`` in
Haskell) are classmethods; :class:`BasicEnvelopeValidationDefaults` holds the
class defaults. The associated types ``OtherHeaderEnvelopeError blk`` and
``ValidationErr (BlockProtocol blk)`` are classmethods returning the exception
class, so only those errors are wrapped and any other exception (a stub's
``NotImplementedError``, a bug) propagates unchanged.

``TipInfo blk`` is the header hash for every Shelley-based block and
``OneEraTipInfo`` for the hard fork block
(``vibe.cardano.consensus.hardfork.combinator.block``). :class:`TipInfoIsEBB` is
Byron's (its ``getTipInfo``); Byron's ``BasicEnvelopeValidation`` is DEFER-LOW. ``Except e a`` is "return ``a`` or raise
``e``". In Haskell the type ``HeaderEnvelopeError`` and the ``HeaderError``
constructor wrapping it share a name; in Python the exception hierarchy for
envelope errors is :class:`HeaderEnvelopeError` and the ``HeaderError``
constructor is :class:`HeaderEnvelopeFailure`.

Plan §4.4: until checkpoint C2 nothing here may make vibe reject a header. No
live call site uses this module; header validation goes live through plan
modules 6.9 and 7.13.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from vibe.cardano.network.block import (
    ORIGIN,
    BlockHash,
    ChainHash,
    GenesisHash,
    HeaderFields,
    Origin,
    Point,
    PointOrOrigin,
    WithOrigin,
)

if TYPE_CHECKING:
    from vibe.cardano.binary.decoding import Decoder
    from vibe.cardano.consensus.blockchain_time import RelativeTime
    from vibe.cardano.consensus.hardfork.combinator.state import (
        HardForkLedgerConfig as LedgerConfig,
    )
    from vibe.cardano.consensus.hardfork.history.summary import Summary
    from vibe.cardano.consensus.ledger.extended import ExtLedgerState, TopLevelConfig
    from vibe.cardano.consensus.protocol.abstract import ConsensusProtocol

__haskell_api__ = "Ouroboros.Consensus.HeaderValidation"

__all__ = [
    "AnnTip",
    "BasicEnvelopeValidationDefaults",
    "BlockSupportsProtocol",
    "CheckpointMismatch",
    "HeaderEnvelopeError",
    "HeaderEnvelopeFailure",
    "HeaderError",
    "HeaderProtocolError",
    "HeaderState",
    "HeaderStateHistory",
    "HeaderStateWithTime",
    "HeaderValidator",
    "HeaderWithTime",
    "OtherHeaderEnvelopeError",
    "TickedHeaderState",
    "TipInfoIsEBB",
    "UnexpectedBlockNo",
    "UnexpectedPrevHash",
    "UnexpectedSlotNo",
    "ValidateEnvelope",
    "ann_tip_hash",
    "ann_tip_point",
    "decode_ann_tip",
    "decode_header_state",
    "encode_ann_tip",
    "encode_header_state",
    "expected_first_block_no",
    "expected_next_block_no",
    "genesis_header_state",
    "get_ann_tip",
    "header_state_block_no",
    "header_state_point",
    "header_state_history_from_chain",
    "mk_header_state_with_time",
    "mk_header_state_with_time_from_summary",
    "mk_header_with_time",
    "minimum_next_slot_no",
    "minimum_possible_slot_no",
    "read_ann_tip",
    "read_header_state",
    "revalidate_header",
    "tick_header_state",
    "validate_envelope",
    "validate_header",
    "validate_header_history",
    "validate_if_checkpoint",
]

_ENABLE_ASSERTIONS = False
"""Haskell's ``assertWithMsg`` is a no-op unless ouroboros-consensus is built
with its ``asserts`` flag, which node release builds leave off
(``Ouroboros.Consensus.Util.Assert``). :func:`revalidate_header` checks its
envelope only when this is set."""


# ---------------------------------------------------------------------------
# Annotated tip and header state
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnnTip[TipInfo = bytes]:
    """The tip of a header chain: slot, block number and the tip info (the header hash).

    Haskell: ``data AnnTip blk`` (HV:116-121).

    Attributes:
        ann_tip_slot_no: ``annTipSlotNo``.
        ann_tip_block_no: ``annTipBlockNo``.
        ann_tip_info: ``annTipInfo``: ``TipInfo blk``, the header hash for Shelley
            blocks, a ``OneEraTipInfo`` for the hard fork block.
    """

    ann_tip_slot_no: int
    ann_tip_block_no: int
    ann_tip_info: TipInfo


@dataclass(frozen=True, slots=True)
class TipInfoIsEBB:
    """The ``TipInfo`` of a block with EBBs: its hash and whether it is an EBB.

    Byron's ``TipInfo`` (ouroboros-consensus-cardano
    ``src/byron/Ouroboros/Consensus/Byron/Ledger/HeaderValidation.hs:29-32``) and
    the ChainDB TestBlock's.

    Haskell: ``data TipInfoIsEBB blk = TipInfoIsEBB !(HeaderHash blk) !IsEBB`` (HV:577-587).

    Attributes:
        hash: The header hash.
        is_ebb: ``IsEBB``.
    """

    hash: bytes
    is_ebb: bool

    def tip_info_hash(self) -> bytes:
        """``tipInfoHash _ (TipInfoIsEBB h _) = h``.

        Haskell: ``instance HasAnnTip ByronBlock``
        (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/HeaderValidation.hs:29-32).
        """
        return self.hash


def _tip_info_hash(info: object) -> bytes:
    """``tipInfoHash``: the default is ``id`` (``TipInfo blk ~ HeaderHash blk``);
    a ``OneEraTipInfo`` collapses to its era's hash (the hard fork ``HasAnnTip``).
    """
    if isinstance(info, bytes):
        return info
    return info.tip_info_hash()  # type: ignore[attr-defined, no-any-return]


def ann_tip_hash(tip: AnnTip[Any]) -> bytes:
    """``tipInfoHash . annTipInfo``.

    Haskell: ``annTipHash`` (HV:127-128); ``tipInfoHash`` default (HV:157-161).
    """
    return _tip_info_hash(tip.ann_tip_info)


def ann_tip_point(tip: AnnTip[Any]) -> Point:
    """``BlockPoint annTipSlotNo (annTipHash tip)``.

    Haskell: ``annTipPoint`` (HV:130-131).
    """
    return Point(slot=tip.ann_tip_slot_no, hash=ann_tip_hash(tip))


def get_ann_tip(hdr: ValidateEnvelope[Any]) -> AnnTip[Any]:
    """The annotated tip of a header: its slot, block number and ``getTipInfo``.

    Haskell: ``getAnnTip`` (HV:168-175).
    """
    f = hdr.get_header_fields()
    return AnnTip(f.slot, f.block_no, hdr.get_tip_info())


@dataclass(frozen=True, slots=True)
class HeaderState[ChainDepState]:
    """The header-level state: the annotated tip and the protocol's chain-dependent state.

    Haskell: ``data HeaderState blk`` (HV:185-189).

    Attributes:
        header_state_tip: ``headerStateTip``: ``WithOrigin (AnnTip blk)``.
        header_state_chain_dep: ``headerStateChainDep``: for Praos a ``PraosState``.
    """

    header_state_tip: WithOrigin[AnnTip[Any]]
    header_state_chain_dep: ChainDepState


@dataclass(frozen=True, slots=True)
class TickedHeaderState[TickedChainDepState]:
    """A header state whose chain-dependent state is ticked to a slot.

    Haskell: ``data instance Ticked (HeaderState blk) = TickedHeaderState`` (HV:226-229).

    Attributes:
        unticked_header_state_tip: ``untickedHeaderStateTip``.
        ticked_header_state_chain_dep: ``tickedHeaderStateChainDep``.
    """

    unticked_header_state_tip: WithOrigin[AnnTip[Any]]
    ticked_header_state_chain_dep: TickedChainDepState


def tick_header_state[S, T, LV, Cfg](
    protocol: ConsensusProtocol[Cfg, S, T, LV, Any, Any, Any],
    cfg: Cfg,
    ledger_view: LV,
    slot: int,
    state: HeaderState[S],
) -> TickedHeaderState[T]:
    """Tick the chain-dependent state inside the header state; the tip is unchanged.

    Haskell: ``tickHeaderState`` (HV:232-244).
    """
    return TickedHeaderState(
        unticked_header_state_tip=state.header_state_tip,
        ticked_header_state_chain_dep=protocol.tick_chain_dep_state(
            cfg, ledger_view, slot, state.header_state_chain_dep
        ),
    )


def genesis_header_state[S](chain_dep_state: S) -> HeaderState[S]:
    """``HeaderState Origin``.

    Haskell: ``genesisHeaderState`` (HV:246-247).
    """
    return HeaderState(ORIGIN, chain_dep_state)


def header_state_block_no(state: HeaderState[object]) -> WithOrigin[int]:
    """``fmap annTipBlockNo . headerStateTip``.

    Haskell: ``headerStateBlockNo`` (HV:249-250).
    """
    tip = state.header_state_tip
    return ORIGIN if isinstance(tip, Origin) else tip.ann_tip_block_no


def header_state_point(state: HeaderState[object]) -> PointOrOrigin:
    """The point of the tip, or genesis.

    Haskell: ``headerStatePoint`` (HV:252-256).
    """
    tip = state.header_state_tip
    return ORIGIN if isinstance(tip, Origin) else ann_tip_point(tip)


# ---------------------------------------------------------------------------
# Envelope errors
# ---------------------------------------------------------------------------


class HeaderEnvelopeError(Exception):
    """A header-envelope failure.

    Haskell: ``data HeaderEnvelopeError blk`` (HV:262-284). One subclass per constructor.
    """


@dataclass(eq=True)
class UnexpectedBlockNo(HeaderEnvelopeError):
    """Haskell: constructor ``UnexpectedBlockNo expected actual`` (HV:263-266)."""

    expected: int
    actual: int


@dataclass(eq=True)
class UnexpectedSlotNo(HeaderEnvelopeError):
    """The slot is below the minimum next slot.

    Haskell: constructor ``UnexpectedSlotNo expected actual`` (HV:267-270).
    """

    expected: int
    actual: int


@dataclass(eq=True)
class UnexpectedPrevHash(HeaderEnvelopeError):
    """The header's previous hash is not the tip's hash.

    Haskell: constructor ``UnexpectedPrevHash oldTip prevHash`` (HV:271-274).

    Attributes:
        old_tip: ``WithOrigin (HeaderHash blk)``: the current tip's hash.
        prev_hash: ``ChainHash blk``: the header's previous hash.
    """

    old_tip: WithOrigin[bytes]
    prev_hash: ChainHash


@dataclass(eq=True)
class CheckpointMismatch(HeaderEnvelopeError):
    """The header's hash differs from the configured checkpoint at its block number.

    Haskell: constructor ``CheckpointMismatch blockNo expected actual`` (HV:275-279).
    """

    block_no: int
    expected: bytes
    actual: bytes


@dataclass(eq=True)
class OtherHeaderEnvelopeError(HeaderEnvelopeError):
    """A block-specific envelope error; for Shelley blocks an ``EnvelopeError``,
    for the hard fork block a ``HardForkEnvelopeErr``.

    Haskell: constructor ``OtherHeaderEnvelopeError`` (HV:280-281).
    """

    error: object


# ---------------------------------------------------------------------------
# Header errors
# ---------------------------------------------------------------------------


class HeaderError(Exception):
    """A header failure: the protocol fields or the envelope.

    Haskell: ``data HeaderError blk`` (HV:448-453).
    """


@dataclass(eq=True)
class HeaderProtocolError(HeaderError):
    """Haskell: constructor ``HeaderProtocolError (ValidationErr (BlockProtocol blk))`` (HV:450)."""

    error: Exception


@dataclass(eq=True)
class HeaderEnvelopeFailure(HeaderError):
    """Haskell: constructor ``HeaderEnvelopeError (HeaderEnvelopeError blk)`` of ``HeaderError`` (HV:452).

    Renamed in Python: the name ``HeaderEnvelopeError`` is the envelope-error type.
    """

    error: HeaderEnvelopeError


# ---------------------------------------------------------------------------
# The block-type dictionaries
# ---------------------------------------------------------------------------


def expected_first_block_no() -> int:
    """Block number of the first block: 0.

    Haskell: ``expectedFirstBlockNo`` default of ``class BasicEnvelopeValidation`` (HV:311-313).
    """
    return 0


def expected_next_block_no(prev: int) -> int:
    """``succ prev``. (Only Byron overrides it, for EBBs; Byron is DEFER-LOW.)

    Haskell: ``expectedNextBlockNo`` default (HV:315-324).
    """
    return prev + 1


def minimum_possible_slot_no() -> int:
    """The minimum slot of the first block: 0.

    Haskell: ``minimumPossibleSlotNo`` default (HV:326-331).
    """
    return 0


def minimum_next_slot_no(prev: int) -> int:
    """``succ prev``: slots strictly increase. (Only Byron overrides it, for EBBs.)

    Haskell: ``minimumNextSlotNo`` default (HV:333-342).
    """
    return prev + 1


class ValidateEnvelope[TipInfo](Protocol):
    """What :func:`validate_envelope` needs from a header and its block type.

    The superclasses of ``class ValidateEnvelope`` folded into one protocol:
    ``HasHeader (Header blk)`` (``get_header_fields``), ``GetPrevHash``
    (``header_prev_hash``, AB:149-151), ``HasAnnTip`` (``get_tip_info``,
    HV:142-166) and ``BasicEnvelopeValidation`` (HV:305-342, the classmethods),
    then ``additionalEnvelopeChecks`` and the ``OtherHeaderEnvelopeError``
    associated type (HV:345-365).
    """

    def get_header_fields(self) -> HeaderFields:
        """``getHeaderFields`` of ``HasHeader (Header blk)``, a superclass of ``GetPrevHash`` (AB:149-151)."""
        ...

    def header_prev_hash(self) -> ChainHash:
        """Haskell: ``headerPrevHash`` (AB:149-151)."""
        ...

    def get_tip_info(self) -> TipInfo:
        """Haskell: ``getTipInfo`` (HV:154-166)."""
        ...

    @classmethod
    def expected_first_block_no(cls) -> int:
        """Haskell: ``expectedFirstBlockNo`` (HV:311-313)."""
        ...

    @classmethod
    def expected_next_block_no(cls, old_tip: TipInfo, new_block: TipInfo, prev: int) -> int:
        """Haskell: ``expectedNextBlockNo`` (HV:315-324)."""
        ...

    @classmethod
    def minimum_possible_slot_no(cls) -> int:
        """Haskell: ``minimumPossibleSlotNo`` (HV:326-331)."""
        ...

    @classmethod
    def minimum_next_slot_no(cls, old_tip: TipInfo, new_block: TipInfo, prev: int) -> int:
        """Haskell: ``minimumNextSlotNo`` (HV:333-342)."""
        ...

    @classmethod
    def other_header_envelope_error(cls) -> type[Exception]:
        """The exception class of ``OtherHeaderEnvelopeError blk`` (HV:355-357)."""
        ...

    def additional_envelope_checks(self, cfg: TopLevelConfig, ledger_view: object) -> None:
        """Raise ``OtherHeaderEnvelopeError blk``; the class default checks nothing.

        Haskell: ``additionalEnvelopeChecks`` (HV:360-365).
        """
        ...


class BasicEnvelopeValidationDefaults:
    """Mixin with the class defaults of ``BasicEnvelopeValidation`` and ``additionalEnvelopeChecks``.

    Haskell: the default methods of ``class BasicEnvelopeValidation`` (HV:305-342)
    and ``additionalEnvelopeChecks _ _ _ = return ()`` (HV:365).
    """

    __slots__ = ()

    @classmethod
    def expected_first_block_no(cls) -> int:
        """Haskell: ``expectedFirstBlockNo _ = BlockNo 0`` (HV:311-313)."""
        return expected_first_block_no()

    @classmethod
    def expected_next_block_no(cls, old_tip: object, new_block: object, prev: int) -> int:
        """Haskell: ``expectedNextBlockNo _ _ _ = succ`` (HV:315-324)."""
        return expected_next_block_no(prev)

    @classmethod
    def minimum_possible_slot_no(cls) -> int:
        """Haskell: ``minimumPossibleSlotNo _ = SlotNo 0`` (HV:326-331)."""
        return minimum_possible_slot_no()

    @classmethod
    def minimum_next_slot_no(cls, old_tip: object, new_block: object, prev: int) -> int:
        """Haskell: ``minimumNextSlotNo _ _ _ = succ`` (HV:333-342)."""
        return minimum_next_slot_no(prev)

    def additional_envelope_checks(self, cfg: TopLevelConfig, ledger_view: object) -> None:
        """Haskell: ``additionalEnvelopeChecks _ _ _ = return ()`` (HV:360-365)."""
        return None


class BlockSupportsProtocol[ValidateView](Protocol):
    """What :func:`validate_header` adds to :class:`ValidateEnvelope`.

    ``block_protocol`` is the ``ConsensusProtocol (BlockProtocol blk)`` dictionary
    and ``protocol_validation_err`` the class of ``ValidationErr (BlockProtocol
    blk)``; ``validate_view`` is the class method.

    Haskell: ``class BlockSupportsProtocol`` (SP:25-30).
    """

    @classmethod
    def block_protocol(cls) -> ConsensusProtocol[Any, Any, Any, Any, Any, Any, Any]:
        """The ``ConsensusProtocol (BlockProtocol blk)`` instance.

        Haskell: a superclass constraint of ``class BlockSupportsProtocol`` (SP:16-25).
        """
        ...

    @classmethod
    def protocol_validation_err(cls) -> type[Exception]:
        """The exception class of ``ValidationErr (BlockProtocol blk)``.

        Haskell: ``BlockSupportsProtocol`` requires ``ConsensusProtocol (BlockProtocol blk)``
        (SP:16-25), whose ``ValidationErr`` this is.
        """
        ...

    def validate_view(self, block_cfg: object) -> ValidateView:
        """Haskell: ``validateView`` (SP:27-30)."""
        ...


# ---------------------------------------------------------------------------
# Envelope validation
# ---------------------------------------------------------------------------


def _check_prev_hash(old_tip_hash: WithOrigin[bytes], prev_hash: ChainHash) -> bool:
    """Haskell: ``checkPrevHash'`` (HV:391-397)."""
    if isinstance(old_tip_hash, Origin):
        return isinstance(prev_hash, GenesisHash)
    return isinstance(prev_hash, BlockHash) and prev_hash.hash == old_tip_hash


def validate_envelope(
    cfg: TopLevelConfig,
    ledger_view: object,
    old_tip: WithOrigin[AnnTip[Any]],
    hdr: ValidateEnvelope[Any],
) -> None:
    """Check block number, slot, previous hash and checkpoint, then the block's
    ``additionalEnvelopeChecks`` (for Shelley blocks ``envelopeChecks``); raises
    :class:`HeaderEnvelopeError`.

    The order is Haskell's: ``UnexpectedBlockNo`` (the block number must equal
    ``expectedFirstBlockNo`` from ``Origin``, else ``expectedNextBlockNo``),
    ``UnexpectedSlotNo`` (the slot must be at least ``minimumPossibleSlotNo``
    from ``Origin``, else ``minimumNextSlotNo``), ``UnexpectedPrevHash``
    (``GenesisHash`` from ``Origin``, else the tip's hash), ``CheckpointMismatch``
    (``validateIfCheckpoint``), and last the block's own checks wrapped in
    :class:`OtherHeaderEnvelopeError`.

    Haskell: ``validateEnvelope`` (HV:368-429); ``additionalEnvelopeChecks`` of
    ``class ValidateEnvelope`` (HV:345-365).
    """
    blk = type(hdr)
    fields = hdr.get_header_fields()
    actual_slot_no = fields.slot
    actual_block_no = fields.block_no
    actual_prev_hash = hdr.header_prev_hash()

    old_tip_hash: WithOrigin[bytes]
    if isinstance(old_tip, Origin):
        expected_block_no = blk.expected_first_block_no()
        expected_slot_no = blk.minimum_possible_slot_no()
        old_tip_hash = ORIGIN
    else:
        new_info = hdr.get_tip_info()
        expected_block_no = blk.expected_next_block_no(
            old_tip.ann_tip_info, new_info, old_tip.ann_tip_block_no
        )
        expected_slot_no = blk.minimum_next_slot_no(
            old_tip.ann_tip_info, new_info, old_tip.ann_tip_slot_no
        )
        old_tip_hash = ann_tip_hash(old_tip)

    if actual_block_no != expected_block_no:
        raise UnexpectedBlockNo(expected_block_no, actual_block_no)
    if not actual_slot_no >= expected_slot_no:
        raise UnexpectedSlotNo(expected_slot_no, actual_slot_no)
    if not _check_prev_hash(old_tip_hash, actual_prev_hash):
        raise UnexpectedPrevHash(old_tip_hash, actual_prev_hash)
    validate_if_checkpoint(cfg.checkpoints, actual_block_no, fields.hash)
    try:
        hdr.additional_envelope_checks(cfg, ledger_view)
    except blk.other_header_envelope_error() as e:
        raise OtherHeaderEnvelopeError(e) from e


def validate_if_checkpoint(checkpoints: Mapping[int, bytes], block_no: int, hash_: bytes) -> None:
    """Raise ``CheckpointMismatch`` if ``block_no`` has a configured checkpoint with a
    different hash. The checkpoint map is empty unless the node configuration sets one.

    Haskell: ``validateIfCheckpoint`` (HV:431-441), with ``headerHash hdr``
    passed as ``hash_``.
    """
    checkpoint = checkpoints.get(block_no)
    if checkpoint is not None and hash_ != checkpoint:
        raise CheckpointMismatch(block_no, checkpoint, hash_)


# ---------------------------------------------------------------------------
# Header validation
# ---------------------------------------------------------------------------


def validate_header[S, T](
    cfg: TopLevelConfig,
    ledger_view: object,
    hdr: Any,
    state: TickedHeaderState[T],
) -> HeaderState[S]:
    """Validate the envelope, then the protocol fields; return the new header state.

    ``hdr`` satisfies :class:`ValidateEnvelope` and :class:`BlockSupportsProtocol`.
    Raises :class:`HeaderEnvelopeFailure` or :class:`HeaderProtocolError`. The
    protocol step is ``updateChainDepState (configConsensus cfg) (validateView
    (configBlock cfg) hdr) (blockSlot hdr)`` on the ticked state.

    Haskell: ``validateHeader`` (HV:514-542).
    """
    try:
        validate_envelope(cfg, ledger_view, state.unticked_header_state_tip, hdr)
    except HeaderEnvelopeError as e:
        raise HeaderEnvelopeFailure(e) from e
    blk = type(hdr)
    try:
        chain_dep_state = blk.block_protocol().update_chain_dep_state(
            cfg.protocol,
            hdr.validate_view(cfg.block),
            hdr.get_header_fields().slot,
            state.ticked_header_state_chain_dep,
        )
    except blk.protocol_validation_err() as e:
        raise HeaderProtocolError(e) from e
    return HeaderState(get_ann_tip(hdr), chain_dep_state)


def revalidate_header[S, T](
    cfg: TopLevelConfig,
    ledger_view: object,
    hdr: Any,
    state: TickedHeaderState[T],
) -> HeaderState[S]:
    """Re-apply a header known to be valid: ``reupdateChainDepState``, no checks.

    The envelope check is an assertion only (``assertWithMsg``), compiled out of
    release builds; here it runs only with ``_ENABLE_ASSERTIONS``.

    Haskell: ``revalidateHeader`` (HV:544-574).
    """
    if _ENABLE_ASSERTIONS:
        try:
            validate_envelope(cfg, ledger_view, state.unticked_header_state_tip, hdr)
        except HeaderEnvelopeError as e:
            raise AssertionError(f"revalidateHeader: envelope check failed: {e!r}") from e
    chain_dep_state = (
        type(hdr)
        .block_protocol()
        .reupdate_chain_dep_state(
            cfg.protocol,
            hdr.validate_view(cfg.block),
            hdr.get_header_fields().slot,
            state.ticked_header_state_chain_dep,
        )
    )
    return HeaderState(get_ann_tip(hdr), chain_dep_state)


class HeaderValidator[H, S, T](Protocol):
    """``validateHeader`` (HV:514-535) with the configuration applied.

    Python-only seam (no Haskell record): the node's real validator and
    ``FakeHeaderValidator`` both satisfy it. Same contract as
    :func:`validate_header`: return the new ``HeaderState`` or raise ``HeaderError``.
    """

    def validate_header(
        self, ledger_view: object, hdr: H, state: TickedHeaderState[T]
    ) -> HeaderState[S]:
        """Haskell: ``validateHeader cfg`` (HV:514-535)."""
        ...


# ---------------------------------------------------------------------------
# Header with time
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HeaderWithTime[H]:
    """A header with the relative time of its slot, computed by the header's own chain.

    Haskell: ``data HeaderWithTime blk`` (HV:599-603).

    Attributes:
        hwt_header: ``hwtHeader``.
        hwt_slot_relative_time: ``hwtSlotRelativeTime``.
    """

    hwt_header: H
    hwt_slot_relative_time: RelativeTime

    def get_header_fields(self):
        """The wrapped header's fields, so a ``HeaderWithTime`` can sit in an ``AnchoredFragment``.

        Haskell: ``instance HasHeader (HeaderWithTime blk)``, ``getHeaderFields
        = castHeaderFields . getHeaderFields . hwtHeader`` (HV:627-638).
        ``castHeaderFields`` only changes the phantom block type.
        """
        return self.hwt_header.get_header_fields()  # type: ignore[attr-defined]


def _slot_time(summary: Summary, slot: int) -> RelativeTime:
    """``fst (runQueryPure (slotToWallclock slot) summary)``; raises ``PastHorizonException``."""
    from vibe.cardano.consensus.hardfork.history.qry import run_query, slot_to_wallclock

    return run_query(slot_to_wallclock(slot), summary)[0]


def mk_header_with_time[H](cfg: LedgerConfig, ledger_state: object, hdr: H) -> HeaderWithTime[H]:
    """The header with ``slotToWallclock`` of its slot, from the ledger's ``hardForkSummary``.

    PREREQ (as Haskell's): the ledger state can translate the header's slot,
    else ``PastHorizonException``.

    Haskell: ``mkHeaderWithTime`` (HV:649-666); takes the ``LedgerConfig``, not the
    ``TopLevelConfig``. ``hardForkSummary`` is the hard fork block's
    (``vibe.cardano.consensus.hardfork.combinator.ledger.hard_fork_summary``).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary

    summary = hard_fork_summary(cfg, ledger_state)  # type: ignore[arg-type]
    slot = hdr.get_header_fields().slot  # type: ignore[attr-defined]
    return HeaderWithTime(hwt_header=hdr, hwt_slot_relative_time=_slot_time(summary, slot))


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------

_DISK_VERSION = 2
"""These are plain cborg codecs: the decoder's version gates nothing used here
(below version 12 byte strings are definite only, as cborg's ``decodeBytes``)."""


def _encoder():  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.decoding import MIN_VERSION
    from vibe.cardano.binary.encoder import Encoder

    return Encoder(MIN_VERSION)


def encode_ann_tip(tip: AnnTip[bytes]) -> bytes:
    """List of 3: slot, hash, block number.

    ``encode annTipSlotNo`` and ``encode annTipBlockNo`` are ``encodeWord64``;
    the Shelley ``encodeHash`` is ``toCBOR`` of the 32-byte ``ShelleyHash``, a
    definite byte string.

    Haskell: ``defaultEncodeAnnTip`` (HV:672-682), used by
    ``encodeShelleyAnnTip = defaultEncodeAnnTip toCBOR``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:776-780).
    """
    e = _encoder()
    e.encode_list_len(3)
    e.encode_word64(tip.ann_tip_slot_no)
    e.encode_bytes(tip.ann_tip_info)
    e.encode_word64(tip.ann_tip_block_no)
    return e.result()  # type: ignore[no-any-return]


def read_ann_tip(d: Decoder) -> AnnTip[bytes]:
    """Read ``[slot, hash, blockNo]`` from ``d``: ``enforceSize "AnnTip" 3``, then the fields.

    The hash is ``fromCBOR`` of ``Hash Blake2b_256``: ``decodeFixedSized``, a
    definite byte string of exactly 32 bytes.

    Haskell: ``defaultDecodeAnnTip`` (HV:684-693), used by ``decodeShelleyAnnTip``.
    """
    from vibe.cardano.binary.decoder import enforce_size

    enforce_size(d, "AnnTip", 3)
    slot = d.decode_word64()
    info = d.decode_fixed_sized(32)
    block_no = d.decode_word64()
    return AnnTip(slot, block_no, info)


def decode_ann_tip(data: bytes) -> AnnTip[bytes]:
    """:func:`read_ann_tip` over all of ``data``.

    Haskell: ``defaultDecodeAnnTip`` (HV:684-693).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version

    return decode_full(Version(_DISK_VERSION), "AnnTip", read_ann_tip, data)


def encode_header_state[S](
    encode_chain_dep_state: Callable[[S], bytes],
    state: HeaderState[S],
    *,
    encode_ann_tip: Callable[[Any], bytes] = encode_ann_tip,
) -> bytes:
    """List of 2: ``WithOrigin`` annotated tip, chain-dependent state.

    ``encodeWithOrigin`` is ``encodeMaybe``: ``[]`` for ``Origin``, ``[tip]``
    otherwise. ``encode_ann_tip`` is the block's ``AnnTip`` codec (the hard fork
    block passes its NS-wrapped one).

    Haskell: ``encodeHeaderState`` (HV:728-740).
    """
    e = _encoder()
    e.encode_list_len(2)
    tip = state.header_state_tip
    if isinstance(tip, Origin):
        e.encode_list_len(0)
    else:
        e.encode_list_len(1)
        e.encode_pre_encoded(encode_ann_tip(tip))
    e.encode_pre_encoded(encode_chain_dep_state(state.header_state_chain_dep))
    return e.result()  # type: ignore[no-any-return]


def read_header_state[S](
    d: Decoder,
    read_chain_dep_state: Callable[[Decoder], S],
    read_ann_tip: Callable[[Decoder], AnnTip[Any]] = read_ann_tip,
) -> HeaderState[S]:
    """Read ``[WithOrigin annTip, chainDepState]`` from ``d``.

    ``enforceSize "HeaderState" 2``; ``decodeWithOrigin`` is cardano-binary's
    ``decodeMaybe``: a list of 0 is ``Origin``, of 1 the tip, any other length
    ``DecoderErrorUnknownTag "Maybe"``.

    Haskell: ``decodeHeaderState`` (HV:742-750).
    """
    from vibe.cardano.binary.decoder import enforce_size
    from vibe.cardano.binary.decoding import DecoderErrorUnknownTag

    enforce_size(d, "HeaderState", 2)
    n = d.decode_list_len()
    tip: WithOrigin[AnnTip[Any]]
    if n == 0:
        tip = ORIGIN
    elif n == 1:
        tip = read_ann_tip(d)
    else:
        raise DecoderErrorUnknownTag("Maybe", n)
    return HeaderState(tip, read_chain_dep_state(d))


def decode_header_state[S](
    decode_chain_dep_state: Callable[[bytes], S],
    data: bytes,
    *,
    decode_ann_tip: Callable[[bytes], Any] = decode_ann_tip,
) -> HeaderState[S]:
    """:func:`read_header_state` over all of ``data``, with whole-term decoders.

    Each of ``decode_chain_dep_state`` and ``decode_ann_tip`` gets the bytes of
    its own CBOR term.

    Haskell: ``decodeHeaderState`` (HV:742-750).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version

    def term(dec: Callable[[bytes], Any]) -> Callable[[Decoder], Any]:
        def read(d: Decoder) -> Any:
            _, raw = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
            return dec(bytes(raw))

        return read

    return decode_full(
        Version(_DISK_VERSION),
        "HeaderState",
        lambda d: read_header_state(d, term(decode_chain_dep_state), term(decode_ann_tip)),
        data,
    )


# ---------------------------------------------------------------------------
# Header state history (Ouroboros.Consensus.HeaderStateHistory)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HeaderStateWithTime[S]:
    """A header state with the relative time of its tip's slot (slot 0's time at ``Origin``).

    Haskell: ``data HeaderStateWithTime blk`` (HSH:156-160).

    Attributes:
        hswt_header_state: ``hswtHeaderState``.
        hswt_slot_time: ``hswtSlotTime``.
    """

    hswt_header_state: HeaderState[S]
    hswt_slot_time: RelativeTime


def _measure(state: HeaderStateWithTime[Any]) -> int:
    """``getAnchorMeasure``: ``fmap annTipSlotNo . headerStateTip`` (HSH:172-174).

    ``Origin`` sorts below every slot; it is ``-1`` here so measures compare as ints.
    """
    tip = state.hswt_header_state.header_state_tip
    return -1 if isinstance(tip, Origin) else tip.ann_tip_slot_no


def mk_header_state_with_time_from_summary[S](
    summary: Summary, state: HeaderState[S]
) -> HeaderStateWithTime[S]:
    """The state with the time of its tip's slot (``fromWithOrigin 0``); the summary
    must cover that slot, else ``PastHorizonException``.

    Haskell: ``mkHeaderStateWithTimeFromSummary`` (HSH:189-203).
    """
    point = header_state_point(state)
    slot = 0 if isinstance(point, Origin) else point.slot
    return HeaderStateWithTime(hswt_header_state=state, hswt_slot_time=_slot_time(summary, slot))


def mk_header_state_with_time[S](
    cfg: LedgerConfig, ext_ledger_state: ExtLedgerState[Any]
) -> HeaderStateWithTime[S]:
    """The header state of an ``ExtLedgerState`` with its tip's time, from the
    ledger's own ``hardForkSummary``.

    Haskell: ``mkHeaderStateWithTime`` (HSH:205-215); takes the ``LedgerConfig``.
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary

    summary = hard_fork_summary(cfg, ext_ledger_state.ledger_state)
    return mk_header_state_with_time_from_summary(summary, ext_ledger_state.header_state)


@dataclass(frozen=True, slots=True)
class HeaderStateHistory[S]:
    """The header states of the last ``k`` blocks of a chain, anchored at its immutable tip.

    ChainSync uses it to rewind a peer's candidate to an intersection without
    re-validating headers. Measures are the states' tip slots
    (``instance Anchorable``, HSH:172-174), non-decreasing from the anchor.

    Haskell: ``newtype HeaderStateHistory blk = HeaderStateHistory
    {unHeaderStateHistory :: AnchoredSeq (WithOrigin SlotNo) (HeaderStateWithTime blk)
    (HeaderStateWithTime blk)}`` (HSH:63-70).

    Attributes:
        anchor: The anchor of the ``AnchoredSeq``.
        states: The states after the anchor, oldest first.
    """

    anchor: HeaderStateWithTime[S]
    states: Sequence[HeaderStateWithTime[S]] = ()

    def current(self) -> HeaderStateWithTime[S]:
        """The most recent state (the anchor if empty): ``either id id . AS.head``.

        Haskell: ``current`` (HSH:82-83).
        """
        return self.states[-1] if self.states else self.anchor

    def append(self, state: HeaderStateWithTime[S]) -> HeaderStateHistory[S]:
        """``history :> h``.

        Haskell: ``append`` (HSH:86-87).
        """
        return HeaderStateHistory(self.anchor, (*self.states, state))

    def trim(self, n: int) -> HeaderStateHistory[S]:
        """Keep at most ``n`` states, dropping the oldest; the last dropped state is
        the new anchor. The anchor is not counted: ``trim(0)`` leaves only an anchor.

        ``n`` is an ``Int`` that ``trim`` converts with ``fromIntegral`` to the
        ``Word64`` of ``AS.anchorNewest``, which converts it back to ``Int`` for
        ``toDrop = len - fromIntegral n``. The round trip restores a negative
        ``n``, so ``toDrop`` exceeds the length and every state is dropped
        (``linearDrop`` stops at ``Empty``; ``splitAt`` past the end keeps
        everything in ``before``): the newest state becomes the anchor.

        Haskell: ``trim`` (HSH:95-97); ``anchorNewest``
        (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:502-525).
        """
        to_drop = min(len(self.states) - n, len(self.states))
        if to_drop <= 0:
            return self
        return HeaderStateHistory(self.states[to_drop - 1], tuple(self.states[to_drop:]))

    def rewind(
        self, point: PointOrOrigin
    ) -> tuple[HeaderStateHistory[S], HeaderStateWithTime[S] | None] | None:
        """Roll back to ``point``; ``None`` if it is not on the history.

        Also returns the oldest state that was rewound (``None`` if nothing was),
        which the ChainSync client keeps (``attemptRollback``,
        ouroboros-consensus ``MiniProtocol/ChainSync/Client.hs`` 2067-2082).
        The split is ``AS.splitAfterMeasure (pointSlot p) ((== p) .
        headerStatePoint . hswtHeaderState . either id id)``: the anchor first,
        then the states with that slot, newest first.

        Haskell: ``rewind`` (HSH:132-147), result ``Maybe (HeaderStateHistory blk,
        Maybe (HeaderStateWithTime blk))``; ``splitAfterMeasure``
        (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:581-603).
        """
        k = -1 if isinstance(point, Origin) else point.slot

        def matches(s: HeaderStateWithTime[S]) -> bool:
            return header_state_point(s.hswt_header_state) == point

        states = tuple(self.states)
        if _measure(self.anchor) == k and matches(self.anchor):
            split = 0
        else:
            # FT.split (measureMax > k): the longest prefix whose measures are all <= k ...
            i = 0
            while i < len(states) and _measure(states[i]) <= k:
                i += 1
            # ... then the newest of those back while the measure is k.
            found = False
            while i > 0 and _measure(states[i - 1]) == k:
                if matches(states[i - 1]):
                    found = True
                    break
                i -= 1
            if not found:
                return None
            split = i
        suffix = states[split:]
        return HeaderStateHistory(self.anchor, states[:split]), (suffix[0] if suffix else None)


def validate_header_history[S](
    cfg: TopLevelConfig,
    ledger_view: object,
    hdr: Any,
    slot_time: RelativeTime,
    history: HeaderStateHistory[S],
) -> HeaderStateHistory[S]:
    """Tick the current state to the header's slot, validate ``hdr`` and append the
    result with ``slot_time``; raises ``HeaderError``. Does not trim.

    Haskell: ``Ouroboros.Consensus.HeaderStateHistory.validateHeader`` (HSH:227-247).
    """
    ticked = tick_header_state(
        type(hdr).block_protocol(),
        cfg.protocol,
        ledger_view,
        hdr.get_header_fields().slot,
        history.current().hswt_header_state,
    )
    new_state: HeaderState[S] = validate_header(cfg, ledger_view, hdr, ticked)
    return history.append(HeaderStateWithTime(new_state, slot_time))


def header_state_history_from_chain[S](
    cfg: TopLevelConfig, init_state: ExtLedgerState[Any], chain: Sequence[object]
) -> HeaderStateHistory[S]:
    """Build a history by re-applying (``tickThenReapply``) a chain of blocks, oldest
    first, from the initial ``ExtLedgerState`` (test helper; Haskell's ``Chain`` is
    the mock chain, so ``chain`` is a plain block sequence). Each state gets its
    time from ``mkHeaderStateWithTime (configLedger cfg)``.

    Haskell: ``fromChain`` (HSH:257-277).
    """
    from vibe.cardano.consensus.ledger.extended import (
        ComputeLedgerEvents,
        ExtLedgerCfg,
        tick_then_reapply,
    )

    ext_cfg = ExtLedgerCfg(cfg)
    st = init_state
    with_time: list[HeaderStateWithTime[S]] = [mk_header_state_with_time(cfg.ledger, st)]
    for blk in chain:
        st = tick_then_reapply(ComputeLedgerEvents.OmitLedgerEvents, ext_cfg, blk, st)  # type: ignore[arg-type]
        with_time.append(mk_header_state_with_time(cfg.ledger, st))
    return HeaderStateHistory(with_time[0], tuple(with_time[1:]))
