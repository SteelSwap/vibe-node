"""``ExtLedgerState``: the ledger state, the header state and the Peras state, applied together.

The extended ledger state is what the LedgerDB stores, snapshots and rolls
back: the hard fork ledger state, the ``HeaderState`` (tip annotation plus the
protocol's ``ChainDepState``) and, since ouroboros-consensus 5.x, a
``PerasState``. Applying a block ticks all three, runs the **ledger rules
first and then header validation** (``applyHelper``), and wraps the failure in
:class:`ExtValidationError`.

Haskell (paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``):

* ``Ledger/Extended.hs`` — ``ExtValidationError`` (:94-99), ``ExtLedgerState``
  (:120-125), ``ExtLedgerCfg`` (:185-188), ``TickedExtLedgerState``
  (:206-211), the ``IsLedger`` tick (:216-264), ``applyHelper`` (:266-333),
  the ``ApplyBlock`` instance (:371-405), ``encodeExtLedgerState`` (:411-438),
  ``decodeExtLedgerState`` (:455-505), ``encodeDiskExtLedgerState`` (:440-453),
  ``decodeDiskExtLedgerState`` (:507-520);
* ``Ledger/Peras.hs`` — ``PerasState`` (:45-49), ``encodePerasState``
  (:76-88), ``decodePerasState`` (:90-101);
* ``Peras/Context.hs`` — ``PerasEpochContextResolver`` (:237-250) and its CBOR
  (:264-301), ``PerasEpochContextNotFoundForRound`` (:317-323);
* ``Ledger/Abstract.hs`` — ``tickThenApply`` (:244-252), ``tickThenReapply``
  (:254-262) and their ``LedgerResult`` forms (:202-242);
* ``Ledger/Basics.hs`` — ``LedgerResult`` (:94-98), ``ComputeLedgerEvents`` (:146);
* ``Config.hs`` — ``TopLevelConfig`` (:48-56).

**Three fields, codec length 2 or 3** (rework plan §2.4). 11.2.4 encodes
``[ledgerState, headerState, perasState]`` and decodes a 2-element list (a
pre-Peras snapshot) with :data:`DEFAULT_PERAS_STATE`. Peras behaviour is NEW
(plan §7.2): only the placeholder state exists, and it is always the default
(no Peras certificates exist in Conway blocks, so ``applyHelper``'s
certificate path is a no-op). The Cardano ``ExtLedgerState_*`` goldens end
with :data:`DEFAULT_PERAS_STATE_CBOR`.

``TopLevelConfig`` (``Ouroboros.Consensus.Config``), ``LedgerResult`` and
``ComputeLedgerEvents`` (``Ouroboros.Consensus.Ledger.Basics``) live here
because ``ExtLedgerCfg`` *is* a ``TopLevelConfig`` and the plan has no
separate contract path for those Haskell modules.

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.13,
in parts: 3.13a (m7.3.13a-hfc-wrong-era) the ``PerasState`` codec; 3.13b
(m7.3.13b-ext-ledger-tick-apply) the tick, apply and reapply, ``tickThenApply``
/ ``tickThenReapply`` and the generic ``ExtLedgerState`` codec; and 3.14a
(m7.3.14a-decode-ext-ledger-state) the disk codec and the snapshot ``state``
file, in :mod:`vibe.cardano.consensus.ledger.snapshot`. 3.13 makes no call-site edits;
the block path goes live only through plan module 6.9 at checkpoint C2 (§2.4,
§4.4).

**Order of a block's checks** (``applyHelper``): tick (ledger, then the ledger
view, then the header state), then the **ledger rules**, then
``validateHeader`` (envelope, then the protocol's ``updateChainDepState``),
then the Peras step (a no-op in 11.2.4). A block both the ledger and the
header reject is :class:`ExtValidationErrorLedger`. So a header claiming more
than ``maxBlockBodySize`` over a smaller body is BBODY's
``WrongBlockBodySizeBBODY`` here; Haskell names ``BlockSizeTooLarge`` for it
only because its ChainSync client validates the header first (``checkValid``,
MiniProtocol/ChainSync/Client.hs:1914-1933) and never fetches the block
(the injector's ``rs_block_size``, M7.3.8j; vibe's client checks are M7.7.13's).

**The block** (``getHeader``, plan module 3.8e). The functions take a raw
:class:`CardanoBlock`, a decoded hard fork block (``era_index`` and the era's
consensus ``block``, the block-fetch ``HardForkBlock``) or any block object
with ``get_header()`` (ChainSel's ``HardForkDbBlock``, the test blocks); see
:func:`_get_header`.

**Tables** (m7.4.25). ``tick_then_apply``/``tick_then_reapply`` follow
``tickThenApplyLedgerResult`` (Ledger/Abstract.hs:202-242): the tick runs on the
state with its tables forgotten, and the era state's tables (``ValuesMK``) with
the tick's diffs applied for the block's keys are the ticked state's tables
when the block is applied. Here they are the whole table the state carries, as
in Haskell's ``applyDiffForKeys``, so the result carries the whole table after
the block (``ValuesMK`` where Haskell returns ``DiffMK``; the LedgerDB's
``ExtLedgerApplyBlock`` hands in only the block's keys and takes the diff).
A state without tables runs the block against the ``NewEpochState``'s own UTxO.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.header_validation import (
    AnnTip,
    HeaderError,
    HeaderState,
    TickedHeaderState,
)
from vibe.cardano.serialization.cardano_block import CardanoBlock

if TYPE_CHECKING:
    # Type-only: consensus.hardfork.combinator.ledger imports this module.
    from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkLedgerView
    from vibe.cardano.consensus.hardfork.combinator.state import HardForkChainDepState

__haskell_api__ = "Ouroboros.Consensus.Ledger.Extended"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2): ``ChainDepState (BlockProtocol blk)``
# and ``LedgerView (BlockProtocol blk)`` of the hard fork block (m7.3.12, m7.3.11a).
type ChainDepState = HardForkChainDepState
type LedgerView = HardForkLedgerView

__all__ = [
    "DEFAULT_PERAS_STATE",
    "DEFAULT_PERAS_STATE_CBOR",
    "ComputeLedgerEvents",
    "ExtLedgerCfg",
    "ExtLedgerState",
    "ExtValidationError",
    "ExtValidationErrorHeader",
    "ExtValidationErrorLedger",
    "ExtValidationErrorPerasCertInBlock",
    "ExtValidationErrorPerasEpochContextResolver",
    "LedgerResult",
    "PerasEpochContextNotFoundForRound",
    "PerasEpochContextResolver",
    "PerasEnabledNotSupported",
    "PerasEpochContextResolverError",
    "PerasState",
    "TickedExtLedgerState",
    "TopLevelConfig",
    "apply_block",
    "apply_chain_tick",
    "decode_disk_ext_ledger_state",
    "decode_ext_ledger_state",
    "decode_peras_state",
    "decode_peras_state_from",
    "encode_disk_ext_ledger_state",
    "encode_ext_ledger_state",
    "encode_peras_state",
    "encode_peras_state_into",
    "reapply_block",
    "read_ext_ledger_state",
    "tick_then_apply",
    "tick_then_apply_ledger_result",
    "tick_then_reapply",
    "tick_then_reapply_ledger_result",
]


# ---------------------------------------------------------------------------
# Ouroboros.Consensus.Ledger.Basics / Ouroboros.Consensus.Config
# ---------------------------------------------------------------------------


class ComputeLedgerEvents(Enum):
    """Whether to collect ledger events while ticking and applying.

    Haskell: ``data ComputeLedgerEvents = ComputeLedgerEvents | OmitLedgerEvents``
    (Ledger/Basics.hs:146).
    """

    ComputeLedgerEvents = "ComputeLedgerEvents"
    OmitLedgerEvents = "OmitLedgerEvents"


@dataclass(frozen=True, slots=True)
class LedgerResult[A]:
    """A result together with the ledger events emitted while computing it.

    Haskell: ``LedgerResult { lrEvents :: [AuxLedgerEvent blk], lrResult :: !a }``
    (Ledger/Basics.hs:94-98).
    """

    lr_events: Sequence[Any]
    lr_result: A


@dataclass(frozen=True, slots=True)
class TopLevelConfig:
    """The node's whole static configuration for one block type.

    For Cardano: ``protocol`` is the ``HardForkConsensusConfig``, ``ledger`` the
    ``HardForkLedgerConfig``, ``block``/``codec``/``storage`` the per-era block,
    codec and storage configs, ``checkpoints`` the ``CheckpointsMap`` (block
    number → header hash).

    Haskell: ``TopLevelConfig { topLevelConfigProtocol, topLevelConfigLedger,
    topLevelConfigBlock, topLevelConfigCodec, topLevelConfigStorage,
    topLevelConfigCheckpoints }`` (Config.hs:48-56).
    """

    protocol: Any
    ledger: Any
    block: Any
    codec: Any
    storage: Any
    checkpoints: Any


@dataclass(frozen=True, slots=True)
class ExtLedgerCfg:
    """Configuration of the extended ledger: the whole :class:`TopLevelConfig`.

    Haskell: ``newtype ExtLedgerCfg blk = ExtLedgerCfg { getExtLedgerCfg ::
    TopLevelConfig blk }`` (Extended.hs:185-188).
    """

    top_level_config: TopLevelConfig


# ---------------------------------------------------------------------------
# Peras placeholder state
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PerasEpochContextResolver:
    """Two-epoch window of Peras epoch contexts (current, previous).

    ``None`` is ``NoPerasEnabled``. Peras is not enabled in any Cardano era in
    11.2.4, so both are always ``None``; a decoder meeting ``PerasEnabled``
    contexts fails loudly (Peras is NEW, plan §7.2). CBOR ``[1, current,
    previous]``, each ``NoPerasEnabled`` as the empty list.

    Haskell: ``PerasEpochContextResolver !(PerasEnabled (BoundedPerasEpochContext
    blk)) !(PerasEnabled (BoundedPerasEpochContext blk))`` (Peras/Context.hs:246-250),
    CBOR (Peras/Context.hs:264-301).
    """

    current: None = None
    previous: None = None


@dataclass(frozen=True, slots=True)
class PerasEpochContextResolverError:
    """A resolver in an error state; CBOR ``[0, reason]``.

    Haskell: ``PerasEpochContextResolverError !String`` (Peras/Context.hs:242-243).
    """

    reason: str


@dataclass(frozen=True, slots=True)
class PerasState:
    """The Peras part of the extended ledger state (a placeholder in the repair).

    ``latest_peras_cert_on_chain_round`` is ``StrictMaybe PerasRoundNo``
    (``None`` = ``SNothing``). CBOR ``[resolver, maybe round]``.

    Haskell: ``PerasState { perasEpochContextResolver,
    latestPerasCertOnChainRound }`` (Ledger/Peras.hs:45-49).
    """

    peras_epoch_context_resolver: PerasEpochContextResolver | PerasEpochContextResolverError
    latest_peras_cert_on_chain_round: int | None = None


DEFAULT_PERAS_STATE = PerasState(PerasEpochContextResolver(None, None), None)
"""``defaultPerasState``, used when decoding a 2-element ``ExtLedgerState``.

Haskell: ``PerasState { perasEpochContextResolver = PerasEpochContextResolver
NoPerasEnabled NoPerasEnabled, latestPerasCertOnChainRound = SNothing }``
(Extended.hs:501-505).
"""

DEFAULT_PERAS_STATE_CBOR = bytes.fromhex("828301808080")
"""CBOR of :data:`DEFAULT_PERAS_STATE`: ``[[1, [], []], []]``.

``encodePerasState`` writes a list of 2 (Ledger/Peras.hs:76-88); the resolver
is ``[1, curr, prev]`` (the ``ToCBOR (PerasEpochContextResolver blk)`` instance,
Peras/Context.hs:286-301); ``NoPerasEnabled`` and ``SNothing`` are ``encodeMaybe Nothing``
= the empty list (``newtype PerasEnabled``'s ``ToCBOR`` and ``NoPerasEnabled``,
Peras/Params.hs:247-258; ``encodeStrictMaybe``, Util/CBOR.hs:350-351). Every Cardano
``ExtLedgerState_*`` golden ends with these six bytes.
"""


class PerasEnabledNotSupported(NotImplementedError):
    """A ``PerasEnabled`` epoch context: Peras is NEW (plan §7.2), so vibe has no type for it.

    Haskell: the ``PerasEnabled`` pattern of ``newtype PerasEnabled`` (Peras/Params.hs:247-255).

    No era of node 11.2.4's Cardano chains enables Peras, and every
    ``ExtLedgerState_*`` golden (Dijkstra included) holds ``NoPerasEnabled``
    contexts. Not a validity verdict.
    """

    def __init__(self, what: str) -> None:
        super().__init__(f"{what}: PerasEnabled epoch contexts are NEW (Peras, plan §7.2)")


@dataclass(frozen=True, slots=True)
class PerasEpochContextNotFoundForRound:
    """No Peras epoch context for a round (the payload of a resolver failure).

    Haskell: ``PerasEpochContextNotFoundForRound !PerasRoundNo !String``
    (Peras/Context.hs:317-323).
    """

    round_no: int
    reason: str


# ---------------------------------------------------------------------------
# ExtLedgerState
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExtLedgerState[L]:
    """The ledger state proper, the header state and the Peras state.

    ``ledger_state`` is the hard fork ledger state
    (``vibe.cardano.consensus.hardfork.combinator.state.HardForkLedgerState``
    for Cardano; a parameter, as Haskell's ``LedgerState blk mk``, so the
    LedgerDB stays generic). ``header_state`` is ``HeaderState blk`` (m7.3.0a):
    ``WithOrigin AnnTip`` plus the ``HardForkChainDepState``.

    Haskell: ``data ExtLedgerState blk mk = ExtLedgerState { ledgerState,
    headerState, perasState }`` (Extended.hs:120-125). ``getTip`` is the ledger
    state's tip (Extended.hs:164-165).
    """

    ledger_state: L
    header_state: HeaderState
    peras_state: PerasState = DEFAULT_PERAS_STATE


@dataclass(frozen=True, slots=True)
class TickedExtLedgerState[TL]:
    """An extended ledger state ticked to a slot, with the ledger view it produced.

    Haskell: ``TickedExtLedgerState { tickedLedgerState, ledgerView,
    tickedHeaderState, tickedPerasState }`` (Extended.hs:206-211).
    """

    ticked_ledger_state: TL
    ledger_view: LedgerView
    ticked_header_state: TickedHeaderState
    ticked_peras_state: PerasState


# ---------------------------------------------------------------------------
# ExtValidationError: all four constructors of 11.2.4
# ---------------------------------------------------------------------------


class ExtValidationError(Exception):
    """Why a block does not apply to an extended ledger state.

    Haskell: ``data ExtValidationError blk = ExtValidationErrorLedger
    | ExtValidationErrorHeader | ExtValidationErrorPerasEpochContextResolver
    | ExtValidationErrorPerasCertInBlock`` (Extended.hs:94-99). The two Peras
    constructors exist for parity; no Conway block can raise them.
    """


class ExtValidationErrorLedger(ExtValidationError):
    """The ledger rules rejected the block (``LedgerErr LedgerState blk``, the HFC ledger error).

    Haskell: ``ExtValidationErrorLedger !(LedgerErr LedgerState blk)`` (Extended.hs:95).
    """

    def __init__(self, error: object) -> None:
        super().__init__(f"ExtValidationErrorLedger {error!r}")
        self.error = error


class ExtValidationErrorHeader(ExtValidationError):
    """Header validation rejected the block's header (``HeaderError blk``).

    Haskell: ``ExtValidationErrorHeader !(HeaderError blk)`` (Extended.hs:96).
    """

    def __init__(self, error: HeaderError) -> None:
        super().__init__(f"ExtValidationErrorHeader {error!r}")
        self.error = error


class ExtValidationErrorPerasEpochContextResolver(ExtValidationError):
    """A Peras certificate's round has no epoch context.

    Haskell: ``ExtValidationErrorPerasEpochContextResolver
    !PerasEpochContextNotFoundForRound`` (Extended.hs:97).
    """

    def __init__(self, error: PerasEpochContextNotFoundForRound) -> None:
        super().__init__(f"ExtValidationErrorPerasEpochContextResolver {error!r}")
        self.error = error


class ExtValidationErrorPerasCertInBlock(ExtValidationError):
    """A Peras certificate in the block failed to decode or verify (``PerasError blk``).

    Haskell: ``ExtValidationErrorPerasCertInBlock !(PerasError blk)`` (Extended.hs:98).
    """

    def __init__(self, error: object) -> None:
        super().__init__(f"ExtValidationErrorPerasCertInBlock {error!r}")
        self.error = error


# ---------------------------------------------------------------------------
# Tick and apply
# ---------------------------------------------------------------------------


def _get_header(blk: Any) -> Any:
    """``getHeader blk``: the block's ``HardForkHeader``.

    * A block object with ``get_header()`` answers itself (ChainSel's
      ``HardForkDbBlock``, the ChainDB test blocks).
    * A raw :class:`CardanoBlock` (the era block's bytes) is first the value
      Haskell's decoder makes of it: the era's ledger ``Block`` decoded at the
      era's ``eraProtVerLow``, then ``mkShelleyBlock`` (:func:`_decode_era_block`).
    * A decoded hard fork block (``era_index`` and the era's consensus
      ``block``) goes through the combinator's ``getHeader``
      (:func:`vibe.cardano.consensus.hardfork.combinator.block.get_header`).

    For the Shelley-based eras the header is the block's protocol header with
    the block's cached ``pHeaderHash`` (Shelley/Ledger/Block.hs:211-216), so its
    bytes and hash are those the era's header decoder gives for the header's
    own bytes (``decodeShelleyHeader``, Block.hs:347-357).

    Haskell: ``getHeader = HardForkHeader . oneEraBlockHeader . getHardForkBlock``
    (HardFork/Combinator/Block.hs:58-60), over the value ``decodeDiskHfcBlock``
    decodes (ouroboros-consensus-cardano Cardano/Node.hs:181-207,
    ``decodeShelleyBlock``, Shelley/Ledger/Block.hs:320-327).

    Raises:
        ByronBlockNotSupported: a raw Byron :class:`CardanoBlock` (DEFER-LOW: its
            decode needs the Byron codec config's epoch slots, and the Byron
            ledger is DEFER-LOW too).
        UnsupportedEra: a Dijkstra block.
        DecoderError: the era block's bytes do not decode (Haskell has no block
            value then).
    """
    get = getattr(blk, "get_header", None)
    if get is not None:
        return get()
    from vibe.cardano.consensus.hardfork.combinator.block import get_header

    if isinstance(blk, CardanoBlock):
        return get_header(_decode_era_block(blk))
    return get_header(blk)


def _decode_era_block(blk: CardanoBlock) -> Any:
    """The decoded hard fork block of a raw :class:`CardanoBlock`, for ``getHeader``.

    The era's ledger ``Block`` (``decodeRecordNamed "Block"`` over the header
    and the body) at the era's ``eraProtVerLow``, wrapped by ``mkShelleyBlock``
    (which caches ``pHeaderHash`` and raises ``AlignedValidFlagsError`` where
    Haskell's block value is bottom). The header is decoded strictly; the
    transactions stay raw slices, since ``getHeader`` reads none of them and
    the strict transaction decode is the block codec's and the era ledger's
    (``docs/specs/gaps/consensus.md``, the 3.8e entry).

    Haskell: ``decodeShelleyBlock = eraDecoder @era ((. Full) . runAnnotator <$>
    decCBOR)`` and ``mkShelleyBlock`` (Shelley/Ledger/Block.hs:172-180, 320-327).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        ByronBlockNotSupported,
        CardanoEra,
        era_name,
        era_of_index,
    )
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block
    from vibe.cardano.ledger.eras.block import decode_block, era_version

    if era_of_index(blk.era_index) == CardanoEra.BYRON:
        raise ByronBlockNotSupported("getHeader of a raw Byron CardanoBlock")
    name = era_name(blk.era_index)
    ledger_block = decode_full(
        era_version(name), "Block", lambda d: decode_block(d, name), blk.raw
    )
    return hard_fork_block(blk.era_index, ledger_block, blk)


def _hard_fork_protocol() -> Any:
    from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader

    return HardForkHeader.block_protocol()


def apply_chain_tick[L](
    evs: ComputeLedgerEvents, cfg: ExtLedgerCfg, slot: int, st: ExtLedgerState[L]
) -> LedgerResult[TickedExtLedgerState[Any]]:
    """Tick the ledger, derive the ledger view, tick the header state; Peras unchanged.

    The hard fork ledger is ticked first
    (:func:`vibe.cardano.consensus.hardfork.combinator.ledger.apply_chain_tick`);
    the ledger view is ``protocolLedgerView`` of the **ticked** ledger state;
    the header state is ticked with the consensus config and that view
    (``tickHeaderState``, the HFC ``tick``). The Peras state is carried over
    unchanged: 11.2.4 has the resolver tick disabled in ``tickedPerasState`` ("HOTFIX:
    disabled for now", Extended.hs:247-258). The events are the ledger tick's.

    Haskell: ``IsLedger ExtLedgerState blk``, ``applyChainTickLedgerResult``
    (Extended.hs:216-264).
    """
    from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
    from vibe.cardano.consensus.header_validation import tick_header_state

    tlc = cfg.top_level_config
    lr = hfl.apply_chain_tick(evs, tlc.ledger, slot, st.ledger_state)  # type: ignore[arg-type]
    ticked_ledger = lr.lr_result
    view = hfl.protocol_ledger_view(tlc.ledger, ticked_ledger)
    ticked_header = tick_header_state(
        _hard_fork_protocol(), tlc.protocol, view, slot, st.header_state
    )
    return LedgerResult(
        lr.lr_events,
        TickedExtLedgerState(
            ticked_ledger_state=ticked_ledger,
            ledger_view=view,
            ticked_header_state=ticked_header,
            ticked_peras_state=st.peras_state,
        ),
    )


def _apply_helper(
    f: Callable[[ComputeLedgerEvents, Any, CardanoBlock, Any], LedgerResult[Any]],
    evs: ComputeLedgerEvents,
    cfg: ExtLedgerCfg,
    blk: CardanoBlock,
    st: TickedExtLedgerState[Any],
) -> LedgerResult[ExtLedgerState[Any]]:
    """``applyHelper``: the **ledger rules first**, then ``validateHeader``, then Peras.

    A ledger failure (any ``HardForkLedgerError``) is
    :class:`ExtValidationErrorLedger` and the header is never looked at; only
    a block the ledger accepts has its header validated, a failure there
    (``HeaderError``) being :class:`ExtValidationErrorHeader`. No block of any
    11.2.4 era carries a Peras certificate (``getPerasCertInBlock _ = Right
    Nothing`` for Byron and for Shelley through Dijkstra,
    ouroboros-consensus-cardano byron/.../Byron/Node/Peras.hs:39 and
    shelley/.../Shelley/Node/Peras.hs:164-239), so the Peras step keeps the
    ticked ``PerasState``: its resolver as ticked and its latest certificate
    round unchanged.

    Haskell: ``applyHelper`` (Extended.hs:266-333) and
    ``extractAndValidatePerasCertFromBlock`` (Extended.hs:341-369).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import HardForkLedgerError
    from vibe.cardano.consensus.header_validation import validate_header

    tlc = cfg.top_level_config
    try:
        ledger_result = f(evs, tlc.ledger, blk, st.ticked_ledger_state)
    except HardForkLedgerError as e:
        raise ExtValidationErrorLedger(e) from e
    try:
        hdr = validate_header(tlc, st.ledger_view, _get_header(blk), st.ticked_header_state)
    except HeaderError as e:
        raise ExtValidationErrorHeader(e) from e
    peras = st.ticked_peras_state
    return LedgerResult(
        ledger_result.lr_events, ExtLedgerState(ledger_result.lr_result, hdr, peras)
    )


def apply_block(
    evs: ComputeLedgerEvents,
    cfg: ExtLedgerCfg,
    blk: CardanoBlock,
    st: TickedExtLedgerState[Any],
) -> LedgerResult[ExtLedgerState[Any]]:
    """Apply a block with full validation: ledger rules first, then ``validateHeader``.

    Raises :class:`ExtValidationErrorLedger` or :class:`ExtValidationErrorHeader`.

    Haskell: ``applyBlockLedgerResult = applyHelper applyBlockLedgerResult``
    (Extended.hs:266-333, 383-384).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import apply_block_ledger_result

    return _apply_helper(apply_block_ledger_result, evs, cfg, blk, st)


def reapply_block(
    evs: ComputeLedgerEvents,
    cfg: ExtLedgerCfg,
    blk: CardanoBlock,
    st: TickedExtLedgerState[Any],
) -> LedgerResult[ExtLedgerState[Any]]:
    """Re-apply a block known valid: ledger reapply and ``revalidateHeader``; never a verdict.

    The ledger's ``reapplyBlockLedgerResult`` (a ``Left`` there is a bug,
    raised as ``RuntimeError``) and ``revalidateHeader`` (no checks). The
    Peras state is the ticked one.

    Haskell: ``reapplyBlockLedgerResult`` (Extended.hs:386-405).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import reapply_block_ledger_result
    from vibe.cardano.consensus.header_validation import revalidate_header

    tlc = cfg.top_level_config
    ledger_result = reapply_block_ledger_result(evs, tlc.ledger, blk, st.ticked_ledger_state)
    hdr = revalidate_header(tlc, st.ledger_view, _get_header(blk), st.ticked_header_state)
    return LedgerResult(
        ledger_result.lr_events,
        ExtLedgerState(ledger_result.lr_result, hdr, st.ticked_peras_state),
    )


def _block_slot(blk: CardanoBlock) -> int:
    """``blockSlot blk``, through the block's header."""
    return _get_header(blk).get_header_fields().slot  # type: ignore[no-any-return]


_TABLES = "shelley_ledger_tables"
_TICKED_TABLES = "ticked_shelley_ledger_tables"


def _forget_ledger_tables(st: ExtLedgerState[Any]) -> ExtLedgerState[Any]:
    """``forgetLedgerTables``: the state with its era state's tables dropped (``EmptyMK``)."""
    from dataclasses import replace

    hfs = st.ledger_state
    cur = hfs.current  # type: ignore[attr-defined]
    era_st = cur.current_state
    if getattr(era_st, _TABLES, None) is None:
        return st
    era_st = replace(era_st, **{_TABLES: None})
    return replace(st, ledger_state=replace(hfs, current=replace(cur, current_state=era_st)))


def _with_block_values(
    ticked: TickedExtLedgerState[Any], st: ExtLedgerState[Any], blk: Any
) -> TickedExtLedgerState[Any]:
    """``applyDiffForKeys l (getBlockKeySets blk) (lrResult lrTick)`` as the ticked tables.

    ``l``'s values are the era state's tables (``None``: none); the tick's diffs
    are the ticked era state's tables. Without tick diffs and without an era
    change the values are handed on as they are (``applyDiffForKeys vals keys
    mempty = vals``); otherwise the diffs are applied for the values' and the
    block's keys and the values upgraded to the ticked era
    (``CanUpgradeLedgerTables``), as ``ExtLedgerApplyBlock`` does.

    Haskell: Ledger/Abstract.hs:209-214; ``applyDiffForKeys`` (Ledger/Tables/Utils.hs:181-199).
    """
    from dataclasses import replace

    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables
    from vibe.cardano.storage.ledger_db import ext_ledger as xl
    from vibe.cardano.storage.ledger_db.diff import apply_diff_for_keys

    per_era = ticked.ticked_ledger_state.per_era  # type: ignore[attr-defined]
    era_st = per_era.current.current_state
    if not hasattr(era_st, _TICKED_TABLES):
        return ticked  # Byron: no tables
    tick_diffs = getattr(era_st, _TICKED_TABLES) or {}
    tables = getattr(st.ledger_state.current.current_state, _TABLES, None)  # type: ignore[attr-defined]
    up = xl.upgrade_tables(st, ticked.ticked_ledger_state)
    vals: Any = tables
    if tick_diffs or up is not None:
        base = dict(xl.iter_values(tables))
        keys = frozenset(xl.get_block_key_sets(blk)) if tick_diffs else frozenset()
        out = apply_diff_for_keys(base, keys, tick_diffs)
        if up is not None:
            out = {k: up(v) for k, v in out.items()}
        vals = InMemoryUTxOTables(out)
    era_st = replace(era_st, **{_TICKED_TABLES: vals})
    cur = replace(per_era.current, current_state=era_st)
    return replace(
        ticked,
        ticked_ledger_state=replace(
            ticked.ticked_ledger_state, per_era=replace(per_era, current=cur)
        ),
    )


def _tick_then(
    f: Callable[..., LedgerResult[ExtLedgerState[Any]]],
    evs: ComputeLedgerEvents,
    cfg: ExtLedgerCfg,
    blk: Any,
    st: ExtLedgerState[Any],
) -> LedgerResult[ExtLedgerState[Any]]:
    lr_tick = apply_chain_tick(evs, cfg, _block_slot(blk), _forget_ledger_tables(st))
    lr_block = f(evs, cfg, blk, _with_block_values(lr_tick.lr_result, st, blk))
    return LedgerResult((*lr_tick.lr_events, *lr_block.lr_events), lr_block.lr_result)


def tick_then_apply_ledger_result[L](
    evs: ComputeLedgerEvents, cfg: ExtLedgerCfg, blk: CardanoBlock, st: ExtLedgerState[L]
) -> LedgerResult[ExtLedgerState[L]]:
    """``tickThenApplyLedgerResult``: tick the state without its tables to ``blockSlot
    blk``, hand the block its values, apply; the tick's events first.

    Raises :class:`ExtValidationError`.

    Haskell: ``tickThenApplyLedgerResult`` (Ledger/Abstract.hs:202-221).
    """
    return _tick_then(apply_block, evs, cfg, blk, st)


def tick_then_reapply_ledger_result[L](
    evs: ComputeLedgerEvents, cfg: ExtLedgerCfg, blk: CardanoBlock, st: ExtLedgerState[L]
) -> LedgerResult[ExtLedgerState[L]]:
    """``tickThenReapplyLedgerResult``: as :func:`tick_then_apply_ledger_result` with
    :func:`reapply_block`.

    Haskell: ``tickThenReapplyLedgerResult`` (Ledger/Abstract.hs:223-242).
    """
    return _tick_then(reapply_block, evs, cfg, blk, st)


def tick_then_apply[L](
    evs: ComputeLedgerEvents, cfg: ExtLedgerCfg, blk: CardanoBlock, st: ExtLedgerState[L]
) -> ExtLedgerState[L]:
    """``tickThenApply``: tick to the block's slot, then :func:`apply_block`.

    Raises :class:`ExtValidationError`. Returns the new state with the whole
    table after the block (module docstring, "Tables"); the LedgerDB's diffs
    are ``ExtLedgerApplyBlock``'s (plan module 6.3b).

    Haskell: ``tickThenApply`` (Ledger/Abstract.hs:244-252).
    """
    return tick_then_apply_ledger_result(evs, cfg, blk, st).lr_result


def tick_then_reapply[L](
    evs: ComputeLedgerEvents, cfg: ExtLedgerCfg, blk: CardanoBlock, st: ExtLedgerState[L]
) -> ExtLedgerState[L]:
    """``tickThenReapply``: tick to the block's slot, then :func:`reapply_block`.

    Haskell: ``tickThenReapply`` (Ledger/Abstract.hs:254-262).
    """
    return tick_then_reapply_ledger_result(evs, cfg, blk, st).lr_result


# ---------------------------------------------------------------------------
# Serialisation
# ---------------------------------------------------------------------------


def _encode_resolver_into(
    buf: bytearray, r: PerasEpochContextResolver | PerasEpochContextResolverError
) -> None:
    """``toCBOR`` of ``PerasEpochContextResolver`` (Peras/Context.hs:290-301).

    ``PerasEpochContextResolverError reason`` is ``[0, bytes]`` with the reason
    packed by ``Data.ByteString.Char8.pack`` (each character truncated to its
    low 8 bits); the window is ``[1, curr, prev]``, each ``NoPerasEnabled`` the
    empty list (``encodeMaybe Nothing``, the ``ToCBOR`` derived through ``newtype
    PerasEnabled``, Peras/Params.hs:247-250).
    """
    from vibe.cardano.consensus.hardfork.history.era_params import _serialise

    if isinstance(r, PerasEpochContextResolverError):
        reason = bytes(ord(ch) & 0xFF for ch in r.reason)

        def enc_error(e) -> None:  # noqa: ANN001
            e.encode_list_len(2)
            e.encode_word(0)
            e.encode_bytes(reason)

        buf += _serialise(enc_error)
        return
    if r.current is not None or r.previous is not None:
        raise PerasEnabledNotSupported("encode PerasEpochContextResolver")

    def enc_window(e) -> None:  # noqa: ANN001
        e.encode_list_len(3)
        e.encode_word(1)
        e.encode_list_len(0)
        e.encode_list_len(0)

    buf += _serialise(enc_window)


def encode_peras_state_into(buf: bytearray, st: PerasState) -> None:
    """``encodePerasState`` into ``buf``: ``[resolver, encodeStrictMaybe round]``.

    The latest certificate round is ``StrictMaybe PerasRoundNo``: ``[]`` for
    ``SNothing``, ``[word64]`` for ``SJust`` (``encodeStrictMaybe toCBOR``,
    Util/CBOR.hs:350-351; ``PerasRoundNo`` is a ``Word64`` newtype,
    Peras/Types.hs:72-80).

    Haskell: ``encodePerasState`` (Ledger/Peras.hs:76-88).
    """
    from vibe.cardano.consensus.hardfork.history.era_params import _serialise

    buf += _serialise(lambda e: e.encode_list_len(2))
    _encode_resolver_into(buf, st.peras_epoch_context_resolver)
    rnd = st.latest_peras_cert_on_chain_round
    if rnd is None:
        buf += _serialise(lambda e: e.encode_list_len(0))
        return
    if not 0 <= rnd < 1 << 64:
        raise ValueError(f"PerasRoundNo {rnd} is not a Word64")

    def enc_round(e) -> None:  # noqa: ANN001
        e.encode_list_len(1)
        e.encode_word64(rnd)

    buf += _serialise(enc_round)


def encode_peras_state(st: PerasState) -> bytes:
    """``encodePerasState``: ``[resolver, maybe latest round]`` (Ledger/Peras.hs:76-88).

    :data:`DEFAULT_PERAS_STATE` encodes to :data:`DEFAULT_PERAS_STATE_CBOR`.
    """
    buf = bytearray()
    encode_peras_state_into(buf, st)
    return bytes(buf)


def _decode_cardano_binary_maybe[A](d: Decoder, decode_a: Callable[[Decoder], A]) -> A | None:
    """cardano-binary ``decodeMaybe``: a list of 0 is ``Nothing``, of 1 ``Just``, else
    ``DecoderErrorUnknownTag "Maybe"`` (cardano-binary Cardano/Binary/FromCBOR.hs:445-453;
    consensus imports it from ``Cardano.Binary`` into ``Ouroboros.Consensus.Util.CBOR``).
    """
    from vibe.cardano.binary.decoding import DecoderErrorUnknownTag

    n = d.decode_list_len()
    if n == 0:
        return None
    if n == 1:
        return decode_a(d)
    raise DecoderErrorUnknownTag("Maybe", n)


def _decode_peras_enabled_context(d: Decoder) -> None:
    """``fromCBOR`` of ``PerasEnabled (BoundedPerasEpochContext blk)``: ``Maybe`` via the newtype.

    ``NoPerasEnabled`` (``[]``) is the only value of the eras 11.2.4 runs;
    ``PerasEnabled`` contexts raise :class:`PerasEnabledNotSupported`.
    """

    def enabled(_d: Decoder) -> None:
        raise PerasEnabledNotSupported("decode BoundedPerasEpochContext")

    _decode_cardano_binary_maybe(d, enabled)


def _decode_resolver_from(
    d: Decoder,
) -> PerasEpochContextResolver | PerasEpochContextResolverError:
    """``fromCBOR`` of ``PerasEpochContextResolver`` (Peras/Context.hs:264-288).

    ``decodeListLen``, a ``Word8`` tag, then ``(2, 0)`` an error with its reason
    (``Char8.unpack`` of a byte string: one character per byte) or ``(3, 1)``
    the two-epoch window; any other pair fails with ``PerasEpochContextResolver:
    unexpected list length and tag: (len,tag)``.
    """
    n = d.decode_list_len()
    tag = d.decode_word8()
    if (n, tag) == (2, 0):
        return PerasEpochContextResolverError(d.decode_bytes().decode("latin-1"))
    if (n, tag) == (3, 1):
        _decode_peras_enabled_context(d)
        _decode_peras_enabled_context(d)
        return PerasEpochContextResolver(None, None)
    d.fail(f"PerasEpochContextResolver: unexpected list length and tag: ({n},{tag})")


def decode_peras_state_from(d: Decoder) -> PerasState:
    """``decodePerasState`` from ``d`` (for the ``ExtLedgerState`` codec, which embeds it).

    ``decodeListLenOf 2``, the resolver, then ``decodeStrictMaybe fromCBOR`` of
    the round (cardano-binary ``decodeMaybe``: a list of 0 or 1, else
    ``DecoderErrorUnknownTag "Maybe"``; the round a ``Word64``).

    Haskell: ``decodePerasState`` (Ledger/Peras.hs:90-101).
    """
    d.decode_list_len_of(2)
    resolver = _decode_resolver_from(d)
    rnd = _decode_cardano_binary_maybe(d, lambda d_: d_.decode_word64())
    return PerasState(resolver, rnd)


def decode_peras_state(data: bytes) -> PerasState:
    """``decodePerasState`` over all of ``data`` (Ledger/Peras.hs:90-101).

    A resolver holding ``PerasEnabled`` contexts raises
    :class:`PerasEnabledNotSupported` (Peras is NEW); trailing bytes are
    ``DecoderErrorLeftover``.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version

    return decode_full(Version(2), "PerasState", decode_peras_state_from, data)


def encode_ext_ledger_state[L](
    encode_ledger_state: Callable[[L], bytes],
    encode_chain_dep_state: Callable[[ChainDepState], bytes],
    encode_ann_tip: Callable[[AnnTip], bytes],
    encode_peras_state: Callable[[PerasState], bytes],
    st: ExtLedgerState[L],
) -> bytes:
    """``encodeExtLedgerState``: always a list of 3 (Extended.hs:411-438).

    ``[ledgerState, headerState, perasState]`` where ``headerState`` is
    ``encodeHeaderState`` = ``[WithOrigin annTip, chainDepState]``
    (HeaderValidation.hs:728-740). A state decoded from a 2-element list is
    written back with its (default) ``PerasState``, as Haskell does.
    """
    from vibe.cardano.consensus.header_validation import encode_header_state

    return b"".join(
        (
            b"\x83",  # encodeListLen 3
            encode_ledger_state(st.ledger_state),
            encode_header_state(
                encode_chain_dep_state, st.header_state, encode_ann_tip=encode_ann_tip
            ),
            encode_peras_state(st.peras_state),
        )
    )


def read_ext_ledger_state[L](
    d: Decoder,
    read_ledger_state: Callable[[Decoder], L],
    read_chain_dep_state: Callable[[Decoder], ChainDepState],
    read_ann_tip: Callable[[Decoder], AnnTip],
    read_peras_state: Callable[[Decoder], PerasState] = decode_peras_state_from,
) -> ExtLedgerState[L]:
    """``decodeExtLedgerState`` from an open decoder, streaming each part.

    ``decodeListLen`` (definite or not is cborg's ``decodeListLen``: a definite
    list header only), then the ledger state and the header state
    (``decodeHeaderState``, HeaderValidation.hs:742-750) are read **before**
    the length is checked, as Haskell orders it: a length of 2 gives
    :data:`DEFAULT_PERAS_STATE`, 3 reads the ``PerasState``, anything else
    fails with ``DecoderErrorCustom "ExtLedgerState" "unexpected list length:
    n"`` (``cborError``).

    Haskell: ``decodeExtLedgerState`` (Extended.hs:455-505).
    """
    from vibe.cardano.binary.decoding import DecoderErrorCustom
    from vibe.cardano.consensus.header_validation import read_header_state

    n = d.decode_list_len()
    ledger_state = read_ledger_state(d)
    header_state = read_header_state(d, read_chain_dep_state, read_ann_tip)
    if n == 2:
        peras_state = DEFAULT_PERAS_STATE
    elif n == 3:
        peras_state = read_peras_state(d)
    else:
        raise DecoderErrorCustom("ExtLedgerState", f"unexpected list length: {n}")
    return ExtLedgerState(ledger_state, header_state, peras_state)


def _whole_term[A](dec: Callable[[bytes], A]) -> Callable[[Decoder], A]:
    """A reader that hands ``dec`` the exact bytes of the next CBOR term."""

    def read(d: Decoder) -> A:
        _, raw = d.with_slice(lambda d_: d_.skip_term())  # type: ignore[attr-defined]
        return dec(bytes(raw))

    return read


def decode_ext_ledger_state[L](
    decode_ledger_state: Callable[[bytes], L],
    decode_chain_dep_state: Callable[[bytes], ChainDepState],
    decode_ann_tip: Callable[[bytes], AnnTip],
    decode_peras_state: Callable[[bytes], PerasState],
    data: bytes,
) -> ExtLedgerState[L]:
    """``decodeExtLedgerState``: a list of 2 (``DEFAULT_PERAS_STATE``) or 3; else an error.

    :func:`read_ext_ledger_state` over all of ``data``, each callback given
    the bytes of its own term. Any other length fails with
    ``DecoderErrorCustom "ExtLedgerState" "unexpected list length: n"``, as
    Haskell's ``decodeExtLedgerState`` (Extended.hs:455-505), after the ledger and header state are
    read; as with every ``decode_full`` failure it surfaces as
    ``DecoderErrorDeserialiseFailure "ExtLedgerState"``, and trailing bytes as
    ``DecoderErrorLeftover``.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.binary.decoding import Version

    return decode_full(
        Version(2),
        "ExtLedgerState",
        lambda d: read_ext_ledger_state(
            d,
            _whole_term(decode_ledger_state),
            _whole_term(decode_chain_dep_state),
            _whole_term(decode_ann_tip),
            _whole_term(decode_peras_state),
        ),
        data,
    )


def encode_disk_ext_ledger_state(codec_cfg: Any, st: ExtLedgerState[Any]) -> bytes:
    """``encodeDiskExtLedgerState``: :func:`encode_ext_ledger_state` with the disk codecs.

    For Cardano the ledger part is the HFC telescope of per-era
    ``ShelleyLedgerState`` (the ledger's ``NewEpochState``), the header state
    ``[NS AnnTip, ChainDepState telescope]``. ``codec_cfg`` (Haskell's
    ``CodecConfig``) is read by none of the Cardano disk encoders vibe ports,
    so it is accepted and ignored. Implemented in
    :func:`vibe.cardano.consensus.ledger.snapshot.encode_disk_ext_ledger_state`
    (plan module 3.14a).

    Haskell: ``encodeDiskExtLedgerState`` (Extended.hs:440-453).
    """
    from vibe.cardano.consensus.ledger.snapshot import encode_disk_ext_ledger_state as enc

    return enc(st)


def decode_disk_ext_ledger_state(codec_cfg: Any, data: bytes) -> ExtLedgerState[Any]:
    """``decodeDiskExtLedgerState``: the inverse of :func:`encode_disk_ext_ledger_state`.

    This is what restores the ``HeaderState`` (nonces, OCert counters, last
    slot) and the ledger protocol version from a Haskell/Mithril snapshot
    (CPH-10, LIVE-8). ``codec_cfg`` is accepted and ignored (see
    :func:`encode_disk_ext_ledger_state`). Implemented in
    :func:`vibe.cardano.consensus.ledger.snapshot.decode_disk_ext_ledger_state`
    (plan module 3.14a), which also reads a whole snapshot ``state`` file.

    Haskell: ``decodeDiskExtLedgerState`` (Extended.hs:507-520).
    """
    from vibe.cardano.consensus.ledger.snapshot import decode_disk_ext_ledger_state as dec

    return dec(data)
