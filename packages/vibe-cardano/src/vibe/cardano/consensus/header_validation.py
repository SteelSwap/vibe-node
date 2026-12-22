"""Header validation: contract for ``Ouroboros.Consensus.HeaderValidation`` and ``.HeaderStateHistory``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). It holds:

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
* ``HSH`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HeaderStateHistory.hs.

Python representation: ``blk`` is generic. ``TipInfo blk`` is the header hash
for every Shelley-based block (``TipInfoIsEBB`` exists only for Byron, which is
DEFER-LOW). ``Except e a`` is "return ``a`` or raise ``e``". In Haskell the
type ``HeaderEnvelopeError`` and the ``HeaderError`` constructor wrapping it
share a name; in Python the exception hierarchy for envelope errors is
:class:`HeaderEnvelopeError` and the ``HeaderError`` constructor is
:class:`HeaderEnvelopeFailure`.

Plan §4.4: until checkpoint C2 nothing here may make vibe reject a header; the
stubs below are wired in by plan module 3.8.

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``WithOrigin``, ``Origin``, ``Point``, ``ChainHash``
(m7.7.0 ``network.block``); ``RelativeTime``, ``Summary``
(m7.3.0b ``consensus.hardfork.history``); ``TopLevelConfig``, ``LedgerConfig``
(m7.3.0b).

Filled in by plan module 3.8 (``m7.3.8-header-envelope``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from vibe.cardano.consensus.protocol.abstract import ConsensusProtocol

__haskell_api__ = "Ouroboros.Consensus.HeaderValidation"

_OWNER = "m7.3.8-header-envelope"

__all__ = [
    "AnnTip",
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
    "UnexpectedBlockNo",
    "UnexpectedPrevHash",
    "UnexpectedSlotNo",
    "ann_tip_hash",
    "ann_tip_point",
    "decode_ann_tip",
    "decode_header_state",
    "encode_ann_tip",
    "encode_header_state",
    "expected_first_block_no",
    "expected_next_block_no",
    "genesis_header_state",
    "header_state_block_no",
    "header_state_point",
    "header_state_history_from_chain",
    "mk_header_state_with_time",
    "mk_header_state_with_time_from_summary",
    "mk_header_with_time",
    "minimum_next_slot_no",
    "minimum_possible_slot_no",
    "revalidate_header",
    "tick_header_state",
    "validate_envelope",
    "validate_header",
    "validate_header_history",
    "validate_if_checkpoint",
]


# ---------------------------------------------------------------------------
# Annotated tip and header state
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AnnTip:
    """The tip of a header chain: slot, block number and the tip info (the header hash).

    Haskell: ``data AnnTip blk`` (HV:116-121).

    Attributes:
        ann_tip_slot_no: ``annTipSlotNo``.
        ann_tip_block_no: ``annTipBlockNo``.
        ann_tip_info: ``annTipInfo``: ``TipInfo blk``, the header hash for Shelley blocks.
    """

    ann_tip_slot_no: int
    ann_tip_block_no: int
    ann_tip_info: bytes


def ann_tip_hash(tip: AnnTip) -> bytes:
    """Haskell: ``annTipHash`` (HV:127-128)."""
    raise NotImplementedError(_OWNER)


def ann_tip_point(tip: AnnTip) -> Point:
    """``BlockPoint annTipSlotNo (annTipHash tip)``.

    Haskell: ``annTipPoint`` (HV:130-131).
    """
    raise NotImplementedError(_OWNER)


@dataclass(frozen=True, slots=True)
class HeaderState[ChainDepState]:
    """The header-level state: the annotated tip and the protocol's chain-dependent state.

    Haskell: ``data HeaderState blk`` (HV:185-189).

    Attributes:
        header_state_tip: ``headerStateTip``: ``WithOrigin (AnnTip blk)``.
        header_state_chain_dep: ``headerStateChainDep``: for Praos a ``PraosState``.
    """

    header_state_tip: WithOrigin[AnnTip]
    header_state_chain_dep: ChainDepState


@dataclass(frozen=True, slots=True)
class TickedHeaderState[TickedChainDepState]:
    """A header state whose chain-dependent state is ticked to a slot.

    Haskell: ``data instance Ticked (HeaderState blk) = TickedHeaderState`` (HV:226-229).

    Attributes:
        unticked_header_state_tip: ``untickedHeaderStateTip``.
        ticked_header_state_chain_dep: ``tickedHeaderStateChainDep``.
    """

    unticked_header_state_tip: WithOrigin[AnnTip]
    ticked_header_state_chain_dep: TickedChainDepState


def tick_header_state[S, T, LV, Cfg](
    protocol: ConsensusProtocol[Cfg, S, T, LV, object, object, object],
    cfg: Cfg,
    ledger_view: LV,
    slot: int,
    state: HeaderState[S],
) -> TickedHeaderState[T]:
    """Tick the chain-dependent state inside the header state.

    Haskell: ``tickHeaderState`` (HV:232-244).
    """
    raise NotImplementedError(_OWNER)


def genesis_header_state[S](chain_dep_state: S) -> HeaderState[S]:
    """``HeaderState Origin``.

    Haskell: ``genesisHeaderState`` (HV:246-247).
    """
    raise NotImplementedError(_OWNER)


def header_state_block_no(state: HeaderState[object]) -> WithOrigin[int]:
    """Haskell: ``headerStateBlockNo`` (HV:249-250)."""
    raise NotImplementedError(_OWNER)


def header_state_point(state: HeaderState[object]) -> Point:
    """Haskell: ``headerStatePoint`` (HV:252-256)."""
    raise NotImplementedError(_OWNER)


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
    """A block-specific envelope error; for Shelley blocks an ``EnvelopeError``.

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
# Envelope validation
# ---------------------------------------------------------------------------


def expected_first_block_no() -> int:
    """Block number of the first block: 0.

    Haskell: ``expectedFirstBlockNo`` default of ``class BasicEnvelopeValidation`` (HV:311-313).
    """
    raise NotImplementedError(_OWNER)


def expected_next_block_no(prev: int) -> int:
    """``succ prev``. (Only Byron overrides it, for EBBs; Byron is DEFER-LOW.)

    Haskell: ``expectedNextBlockNo`` default (HV:315-324).
    """
    raise NotImplementedError(_OWNER)


def minimum_possible_slot_no() -> int:
    """The minimum slot of the first block: 0.

    Haskell: ``minimumPossibleSlotNo`` default (HV:326-331).
    """
    raise NotImplementedError(_OWNER)


def minimum_next_slot_no(prev: int) -> int:
    """``succ prev``: slots strictly increase. (Only Byron overrides it, for EBBs.)

    Haskell: ``minimumNextSlotNo`` default (HV:333-342).
    """
    raise NotImplementedError(_OWNER)


def validate_envelope[H](
    cfg: TopLevelConfig,
    ledger_view: object,
    old_tip: WithOrigin[AnnTip],
    hdr: H,
) -> None:
    """Check block number, slot, previous hash and checkpoint, then the block's
    ``additionalEnvelopeChecks`` (for Shelley blocks ``envelopeChecks``); raises
    :class:`HeaderEnvelopeError`.

    Haskell: ``validateEnvelope`` (HV:368-429); ``additionalEnvelopeChecks`` of
    ``class ValidateEnvelope`` (HV:345-365).
    """
    raise NotImplementedError(_OWNER)


def validate_if_checkpoint(checkpoints: Mapping[int, bytes], block_no: int, hash_: bytes) -> None:
    """Raise ``CheckpointMismatch`` if ``block_no`` has a configured checkpoint with a
    different hash. The checkpoint map is empty unless the node configuration sets one.

    Haskell: ``validateIfCheckpoint`` (HV:431-441).
    """
    raise NotImplementedError(_OWNER)


# ---------------------------------------------------------------------------
# Header validation
# ---------------------------------------------------------------------------


def validate_header[H, S, T](
    cfg: TopLevelConfig,
    ledger_view: object,
    hdr: H,
    state: TickedHeaderState[T],
) -> HeaderState[S]:
    """Validate the envelope, then the protocol fields; return the new header state.

    Raises :class:`HeaderEnvelopeFailure` or :class:`HeaderProtocolError`.

    Haskell: ``validateHeader`` (HV:514-535).
    """
    raise NotImplementedError(_OWNER)


def revalidate_header[H, S, T](
    cfg: TopLevelConfig,
    ledger_view: object,
    hdr: H,
    state: TickedHeaderState[T],
) -> HeaderState[S]:
    """Re-apply a header known to be valid: ``reupdateChainDepState``, no checks
    (the envelope check is an assertion only).

    Haskell: ``revalidateHeader`` (HV:544-574).
    """
    raise NotImplementedError(_OWNER)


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


def mk_header_with_time[H](cfg: LedgerConfig, ledger_state: object, hdr: H) -> HeaderWithTime[H]:
    """The header with ``slotToWallclock`` of its slot, from the ledger's ``hardForkSummary``.

    Haskell: ``mkHeaderWithTime`` (HV:649-666); takes the ``LedgerConfig``, not the
    ``TopLevelConfig``.
    """
    raise NotImplementedError(_OWNER)


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------


def encode_ann_tip(tip: AnnTip) -> bytes:
    """List of 3: slot, hash, block number.

    Haskell: ``defaultEncodeAnnTip`` (HV:672-682).
    """
    raise NotImplementedError(_OWNER)


def decode_ann_tip(data: bytes) -> AnnTip:
    """Haskell: ``defaultDecodeAnnTip`` (HV:684-693)."""
    raise NotImplementedError(_OWNER)


def encode_header_state[S](
    encode_chain_dep_state: Callable[[S], bytes], state: HeaderState[S]
) -> bytes:
    """List of 2: ``WithOrigin`` annotated tip, chain-dependent state.

    Haskell: ``encodeHeaderState`` (HV:728-740).
    """
    raise NotImplementedError(_OWNER)


def decode_header_state[S](
    decode_chain_dep_state: Callable[[bytes], S], data: bytes
) -> HeaderState[S]:
    """Haskell: ``decodeHeaderState`` (HV:742-750)."""
    raise NotImplementedError(_OWNER)


# ---------------------------------------------------------------------------
# Header state history (Ouroboros.Consensus.HeaderStateHistory)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HeaderStateWithTime[S]:
    """A header state with the relative time of its tip's slot.

    Haskell: ``data HeaderStateWithTime blk`` (HSH:156-160).

    Attributes:
        hswt_header_state: ``hswtHeaderState``.
        hswt_slot_time: ``hswtSlotTime``.
    """

    hswt_header_state: HeaderState[S]
    hswt_slot_time: RelativeTime


def mk_header_state_with_time_from_summary[S](
    summary: Summary, state: HeaderState[S]
) -> HeaderStateWithTime[S]:
    """Haskell: ``mkHeaderStateWithTimeFromSummary`` (HSH:189-203)."""
    raise NotImplementedError(_OWNER)


def mk_header_state_with_time[S](
    cfg: LedgerConfig, ext_ledger_state: object
) -> HeaderStateWithTime[S]:
    """Haskell: ``mkHeaderStateWithTime`` (HSH:205-215); takes the ``LedgerConfig``."""
    raise NotImplementedError(_OWNER)


@dataclass(frozen=True, slots=True)
class HeaderStateHistory[S]:
    """The header states of the last ``k`` blocks of a chain, anchored at its immutable tip.

    ChainSync uses it to rewind a peer's candidate to an intersection without
    re-validating headers.

    Haskell: ``newtype HeaderStateHistory blk = HeaderStateHistory
    {unHeaderStateHistory :: AnchoredSeq (WithOrigin SlotNo) (HeaderStateWithTime blk)
    (HeaderStateWithTime blk)}`` (HSH:63-70).

    Attributes:
        anchor: The anchor of the ``AnchoredSeq``.
        states: The states after the anchor, oldest first.
    """

    anchor: HeaderStateWithTime[S]
    states: Sequence[HeaderStateWithTime[S]]

    def current(self) -> HeaderStateWithTime[S]:
        """The most recent state (the anchor if empty).

        Haskell: ``current`` (HSH:82-83).
        """
        raise NotImplementedError(_OWNER)

    def append(self, state: HeaderStateWithTime[S]) -> HeaderStateHistory[S]:
        """Haskell: ``append`` (HSH:86-87)."""
        raise NotImplementedError(_OWNER)

    def trim(self, n: int) -> HeaderStateHistory[S]:
        """Keep at most ``n`` states, advancing the anchor.

        Haskell: ``trim`` (HSH:95-97).
        """
        raise NotImplementedError(_OWNER)

    def rewind(
        self, point: Point
    ) -> tuple[HeaderStateHistory[S], HeaderStateWithTime[S] | None] | None:
        """Roll back to ``point``; ``None`` if it is not on the history.

        Also returns the oldest state that was rewound (``None`` if nothing was),
        which the ChainSync client keeps (``attemptRollback``,
        ouroboros-consensus ``MiniProtocol/ChainSync/Client.hs`` 2067-2082).

        Haskell: ``rewind`` (HSH:132-147), result ``Maybe (HeaderStateHistory blk,
        Maybe (HeaderStateWithTime blk))``.
        """
        raise NotImplementedError(_OWNER)


def validate_header_history[H, S](
    cfg: TopLevelConfig,
    ledger_view: object,
    hdr: H,
    slot_time: RelativeTime,
    history: HeaderStateHistory[S],
) -> HeaderStateHistory[S]:
    """Tick the current state to the header's slot, validate ``hdr`` and append the
    result with ``slot_time``; raises ``HeaderError``. Does not trim.

    Haskell: ``Ouroboros.Consensus.HeaderStateHistory.validateHeader`` (HSH:227-247).
    """
    raise NotImplementedError(_OWNER)


def header_state_history_from_chain[S](
    cfg: TopLevelConfig, init_state: object, chain: Sequence[object]
) -> HeaderStateHistory[S]:
    """Build a history by re-applying (``tickThenReapply``) a chain of blocks, oldest
    first, from the initial ``ExtLedgerState`` (test helper; Haskell's ``Chain`` is
    the mock chain, so ``chain`` is a plain block sequence).

    Haskell: ``fromChain`` (HSH:257-277).
    """
    raise NotImplementedError(_OWNER)
