"""The Shelley-based ledger state as consensus holds it, and its hard fork transition.

Haskell (ouroboros-consensus-cardano 11.2.4; paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/``):

* ``Ledger/Ledger.hs`` (cited ``LL``): ``ShelleyLedgerConfig`` (:146-155),
  ``shelleyEraParams`` (:164-181), ``mkShelleyLedgerConfig`` (:202-215),
  ``ShelleyPartialLedgerConfig`` (:219-231), ``ShelleyTip`` (:256-262),
  ``ShelleyLedgerState`` (:279-284), ``ShelleyTransition`` (:299-320),
  ``TickedShelleyLedgerState`` (:518-528) and the disk codec
  ``encodeShelleyLedgerState``/``decodeShelleyLedgerState`` (:773-868:
  ``serialisationFormatVersion2``, ``encodeShelleyTip``,
  ``encodeShelleyTransition``), ``getPParams`` (:758-759);
  the ``IsLedger`` instance's ``applyChainTickLedgerResult`` (:538-577), the
  ``ApplyBlock`` instance (:586-616), ``GetBlockKeySets`` (:618-627),
  ``ShelleyReapplyException`` (:629-637) and ``applyHelper`` (:639-721): the
  era ledger :class:`ShelleyEraLedger` (plan module 4.25);
* ``Ledger/Inspect.hs`` (``LI``): ``pparamsUpdate`` (:51-60);
* ``ShelleyHFC.hs`` (``HFC``): ``shelleyTransition`` (:193-228) and the
  ``SingleEraBlock`` instance's ``singleEraTransition`` (:230-251);
* ``Eras.hs``: ``getShelleyEraPerasRoundLength`` (:144-145, Dijkstra :232).

``ShelleyLedgerState`` wraps the ledger system's ``NewEpochState`` (m7.4.4).
As in Haskell's ``EmptyMK`` state, the UTxO is not inside it (decision A2): it
lives in a :class:`~vibe.cardano.consensus.ledger.tables.UTxOTables` handle,
``shelley_ledger_tables`` (``shelleyLedgerTables``). The disk codec writes the
``NewEpochState`` through the ledger's own codec
(``vibe.cardano.ledger.eras.shelley.ledger_state_codec``) at the era's
``eraProtVerLow``; this module only adds the consensus envelope around it.

Created by plan module 3.12 (m7.3.12-hfc-telescope). Plan module 4.19 adds the
``NewEpochState`` decode hook here, 4.25 owns the module afterwards and adds the
era ledger: tick (TICK, m7.4.24), apply and reapply (BBODY, m7.4.22, over the
Conway LEDGERS of m7.4.21), the tip and the voting-deadline count, and the
restricted-UTxO contract (the LedgerDB hands the block's keys' values in the
ticked state's tables, the ledger runs on them stowed into the ``NewEpochState``,
and the values after the block come back as the new state's tables; the
LedgerDB takes the difference, ``storage.ledger_db.ext_ledger``). Only Conway's
rules exist (:data:`CONWAY_LEDGER`); the pre-Conway eras are DEFER-LOW.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoder import decode_full, enforce_size
from vibe.cardano.binary.decoding import Decoder, DecoderErrorUnknownTag, Version
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    CardanoEra,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    TriggerHardFork,
    TriggerHardForkAtEpoch,
    TriggerHardForkAtVersion,
    TriggerHardForkNotDuringThisExecution,
)
from vibe.cardano.consensus.hardfork.history.era_params import EraParams, StandardSafeZone
from vibe.cardano.consensus.hardfork.history.summary import Bound
from vibe.cardano.ledger.core.base_types import (
    MAX_VERSION,
    MIN_VERSION,
    Globals,
    compute_stability_window,
    mk_shelley_globals,
)
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

if TYPE_CHECKING:
    from vibe.cardano.consensus.ledger.tables import UTxOTables
    from vibe.cardano.ledger.eras.shelley.genesis import ShelleyGenesis
    from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState

__all__ = [
    "CONWAY_LEDGER",
    "DIJKSTRA_PERAS_ROUND_LENGTH",
    "GovStateNotDecoded",
    "SERIALISATION_FORMAT_VERSION2",
    "ShelleyLedgerConfig",
    "ShelleyLedgerState",
    "ShelleyEraLedger",
    "ShelleyPartialLedgerConfig",
    "ShelleyReapplyException",
    "ShelleyTip",
    "ShelleyTransitionInfo",
    "TickedShelleyLedgerState",
    "ShelleyUpdatedPParams",
    "decode_shelley_ledger_state",
    "decode_shelley_ledger_state_from",
    "encode_shelley_ledger_state",
    "encode_shelley_ledger_state_into",
    "era_codec",
    "era_shelley_block",
    "get_pparams",
    "mk_shelley_ledger_config",
    "pparams_update",
    "shelley_era_params",
    "shelley_transition",
]

SERIALISATION_FORMAT_VERSION2 = 2
"""``serialisationFormatVersion2`` (LL:773-774): the only version 11.2.4 reads."""

DIJKSTRA_PERAS_ROUND_LENGTH = 90
"""``dijkstraPerasRoundLength = PerasEnabled (PerasRoundLength 90)``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Peras/Params.hs:241-242).
Every earlier era is ``NoPerasEnabled`` (Eras.hs:144-145)."""

_CODECS: dict[CardanoEra, nes_codec.EraCodec] = {
    CardanoEra.SHELLEY: nes_codec.SHELLEY,
    CardanoEra.ALLEGRA: nes_codec.ALLEGRA,
    CardanoEra.MARY: nes_codec.MARY,
    CardanoEra.ALONZO: nes_codec.ALONZO,
    CardanoEra.BABBAGE: nes_codec.BABBAGE,
    CardanoEra.CONWAY: nes_codec.CONWAY,
}

_DISK_VERSION = Version(2)
"""The consensus envelope is plain cborg (``Serialise``), version-independent; the
``NewEpochState`` inside is read at the era's ``eraProtVerLow`` (``fromCBOR`` =
``fromEraCBOR @era``)."""


def era_codec(era: CardanoEra) -> nes_codec.EraCodec:
    """The ledger's ``NewEpochState`` codec of a Shelley-based era.

    Byron has no ``ShelleyLedgerState`` (``ValueError``).
    """
    try:
        return _CODECS[era]
    except KeyError:
        raise ValueError(f"{era.name} is not a Shelley-based era") from None


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyLedgerConfig:
    """The ledger config of one Shelley-based era.

    ``shelley_ledger_translation_context`` is the era's ``TranslationContext``
    (Alonzo genesis for Alonzo, Conway genesis for Conway, ``NoGenesis``
    otherwise); era translations (plan module 3.15) read it.

    Haskell: ``ShelleyLedgerConfig { shelleyLedgerCompactGenesis,
    shelleyLedgerGlobals, shelleyLedgerTranslationContext }`` (LL:146-155). The
    compact genesis is the genesis with its initial funds and staking dropped;
    vibe keeps the genesis record itself (nothing reads those two fields here).
    """

    shelley_ledger_genesis: ShelleyGenesis
    shelley_ledger_globals: Globals
    shelley_ledger_translation_context: Any = None


def mk_shelley_ledger_config(
    genesis: ShelleyGenesis, translation_context: Any, epoch_info: object
) -> ShelleyLedgerConfig:
    """``mkShelleyLedgerConfig``: the genesis, ``mkShelleyGlobals`` and the translation context.

    Inside a partial config the ``EpochInfo`` is ``History.dummyEpochInfo``
    until ``completeLedgerConfig`` replaces it with the real one (Node.hs:1077-1092).

    Haskell: ``mkShelleyLedgerConfig`` (LL:202-215).
    """
    return ShelleyLedgerConfig(
        shelley_ledger_genesis=genesis,
        shelley_ledger_globals=mk_shelley_globals(genesis, epoch_info),
        shelley_ledger_translation_context=translation_context,
    )


def shelley_era_params(genesis: ShelleyGenesis, era: int) -> EraParams:
    """``shelleyEraParams``: the hard fork history parameters of a Shelley-based era.

    Epoch size and slot length from the genesis; safe zone and genesis window
    are both ``computeStabilityWindow k f`` = ⌈3k/f⌉, exact over the rational
    ``f`` of the genesis. ``era`` is the ``CardanoEras`` index (1..7): only
    Dijkstra (7) has Peras enabled, with ``dijkstraPerasRoundLength``.

    Haskell: ``shelleyEraParams`` (LL:164-181); ``computeStabilityWindow``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/StabilityWindow.hs:14-22).
    """
    window = compute_stability_window(genesis.sg_security_param, genesis.sg_active_slot_coeff)
    return EraParams(
        era_epoch_size=genesis.sg_epoch_length,
        # mkSlotLength . fromNominalDiffTimeMicro: the genesis slot length is µs-exact.
        era_slot_length=SlotLength(Fraction(genesis.sg_slot_length.micro, 1_000_000)),
        era_safe_zone=StandardSafeZone(window),
        era_genesis_win=window,
        era_peras_round_length=DIJKSTRA_PERAS_ROUND_LENGTH if era == DIJKSTRA_ERA_INDEX else None,
    )


# ---------------------------------------------------------------------------
# Ledger state
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyTip:
    """The tip of a Shelley-based ledger state: the last applied block.

    Haskell: ``ShelleyTip { shelleyTipSlotNo, shelleyTipBlockNo,
    shelleyTipHash }`` (LL:257-262); CBOR ``[slot, blockNo, hash]``
    (``encodeShelleyTip``, LL:791-803).
    """

    shelley_tip_slot_no: int
    shelley_tip_block_no: int
    shelley_tip_hash: bytes


@dataclass(frozen=True, slots=True)
class ShelleyTransitionInfo:
    """How many blocks of this epoch were applied after the voting deadline.

    The HFC learns of a protocol-version hard fork only once ``k`` blocks have
    followed the deadline, so the last pre-deadline block cannot be rolled back.

    Haskell: ``newtype ShelleyTransition = ShelleyTransitionInfo
    { shelleyAfterVoting :: Word32 }`` (LL:299-320); CBOR a ``Word32``
    (``encodeShelleyTransition``, LL:818-822).
    """

    shelley_after_voting: int


@dataclass(frozen=True, slots=True)
class ShelleyLedgerState:
    """``LedgerState (ShelleyBlock proto era) mk``: tip, ``NewEpochState``, transition info.

    ``shelley_ledger_tip`` is ``None`` for ``Origin``. ``shelley_ledger_tables``
    is the UTxO table handle; ``None`` is ``EmptyMK`` (what the disk codec
    decodes, as Haskell's ``decodeShelleyLedgerState`` gives
    ``emptyLedgerTables``). The ``NewEpochState`` of a table-backed state has an
    empty UTxO (A2).

    Haskell: ``data instance LedgerState (ShelleyBlock proto era) mk =
    ShelleyLedgerState { shelleyLedgerTip, shelleyLedgerState,
    shelleyLedgerTransition, shelleyLedgerTables }`` (LL:279-284).
    """

    shelley_ledger_tip: ShelleyTip | None
    shelley_ledger_state: NewEpochState
    shelley_ledger_transition: ShelleyTransitionInfo
    shelley_ledger_tables: UTxOTables | None = None

    def ledger_tip_slot(self) -> int | None:
        """``ledgerTipSlot``: the tip's slot, ``None`` for ``Origin``."""
        tip = self.shelley_ledger_tip
        return None if tip is None else tip.shelley_tip_slot_no


@dataclass(frozen=True, slots=True)
class TickedShelleyLedgerState:
    """A ``ShelleyLedgerState`` ticked to a slot: the tip stays the last applied block.

    Ticking (plan module 3.13) runs the ledger's ``TICK`` on the
    ``NewEpochState``; ``ShelleyTransitionInfo`` is reset at an epoch
    boundary.

    Haskell: ``data instance Ticked (LedgerState (ShelleyBlock proto era)) mk =
    TickedShelleyLedgerState { untickedShelleyLedgerTip,
    tickedShelleyLedgerTransition, tickedShelleyLedgerState,
    tickedShelleyLedgerTables }`` (LL:551-562).
    """

    unticked_shelley_ledger_tip: ShelleyTip | None
    ticked_shelley_ledger_transition: ShelleyTransitionInfo
    ticked_shelley_ledger_state: NewEpochState
    ticked_shelley_ledger_tables: UTxOTables | None = None


def encode_shelley_ledger_state_into(
    buf: bytearray, era: CardanoEra, st: ShelleyLedgerState
) -> None:
    """``encodeShelleyLedgerState`` (LL:829-845): ``[2, [tip, NewEpochState, transition]]``.

    The tip is ``encodeWithOrigin`` (``[]`` or ``[tip]``,
    Ouroboros/Consensus/Util/CBOR.hs:344-345 with cardano-binary ``encodeMaybe``);
    the ``NewEpochState`` is the ledger's ``toCBOR`` (at ``eraProtVerLow``),
    with the UTxO streamed from ``shelley_ledger_tables`` when the state has
    them (a stowed write); the transition is ``encodeWord32``.
    """
    from vibe.cardano.binary.encoder import Encoder

    codec = era_codec(era)
    head = Encoder(Version(codec.version))
    head.encode_list_len(2)  # encodeVersion SERIALISATION_FORMAT_VERSION2
    head.encode_word(SERIALISATION_FORMAT_VERSION2)
    head.encode_list_len(3)
    tip = st.shelley_ledger_tip
    if tip is None:
        head.encode_list_len(0)
    else:
        head.encode_list_len(1)
        head.encode_list_len(3)
        head.encode_word64(tip.shelley_tip_slot_no)
        head.encode_word64(tip.shelley_tip_block_no)
        head.encode_bytes(tip.shelley_tip_hash)
    buf += head.result()
    e = Encoder(codec.version)
    nes_codec.enc_new_epoch_state(e, st.shelley_ledger_state, codec, st.shelley_ledger_tables)
    buf += e.result()
    after = st.shelley_ledger_transition.shelley_after_voting
    if not 0 <= after < 2**32:
        raise ValueError(f"shelleyAfterVoting {after} is not a Word32")
    tail = Encoder(Version(codec.version))
    tail.encode_word32(after)
    buf += tail.result()


def encode_shelley_ledger_state(era: CardanoEra, st: ShelleyLedgerState) -> bytes:
    """``encodeShelleyLedgerState`` as bytes; see :func:`encode_shelley_ledger_state_into`."""
    buf = bytearray()
    encode_shelley_ledger_state_into(buf, era, st)
    return bytes(buf)


def _decode_shelley_tip(d: Decoder) -> ShelleyTip:
    """``decodeShelleyTip`` (LL:805-816): ``enforceSize "ShelleyTip" 3``, two ``Word64``, a hash."""
    enforce_size(d, "ShelleyTip", 3)
    slot = d.decode_word64()
    block_no = d.decode_word64()
    # FromCBOR (Hash Blake2b_256 a): a definite byte string of exactly 32 bytes.
    return ShelleyTip(slot, block_no, d.decode_fixed_sized(32))  # type: ignore[attr-defined]


def _decode_with_origin_tip(d: Decoder) -> ShelleyTip | None:
    """``decodeWithOrigin decodeShelleyTip`` = cardano-binary ``decodeMaybe`` (FromCBOR.hs:445-453)."""
    n = d.decode_list_len()
    if n == 0:
        return None
    if n == 1:
        return _decode_shelley_tip(d)
    raise DecoderErrorUnknownTag("Maybe", n)


def decode_shelley_ledger_state_from(
    d: Decoder, era: CardanoEra, store: Any = None
) -> ShelleyLedgerState:
    """``decodeShelleyLedgerState`` (LL:847-868) from an open decoder.

    ``decodeVersion [(2, …)]``: ``enforceSize "Versioned" 2``, the version as a
    ``Word8``, ``UnknownVersion`` for anything but 2; then ``enforceSize
    "ShelleyLedgerState" 3``, the ``WithOrigin`` tip, the ``NewEpochState`` at
    the era's ``eraProtVerLow`` (into ``store`` when given, decision A3) and the
    ``Word32`` transition. The tables are empty (``None``).
    """
    enforce_size(d, "Versioned", 2)
    version = d.decode_word8()
    if version != SERIALISATION_FORMAT_VERSION2:
        # show (UnknownVersion vn): VersionNumber's Show is newtype-derived (Versioned.hs:32-56).
        d.fail(f"UnknownVersion {version}")
    enforce_size(d, "ShelleyLedgerState", 3)
    tip = _decode_with_origin_tip(d)
    codec = era_codec(era)
    nes = d.enforce_decoder_version(  # type: ignore[attr-defined]
        Version(codec.version), lambda d: nes_codec.dec_new_epoch_state(d, codec, store)
    )
    after = d.decode_word32()
    return ShelleyLedgerState(tip, nes, ShelleyTransitionInfo(after))


def decode_shelley_ledger_state(
    era: CardanoEra, data: bytes, store: Any = None
) -> ShelleyLedgerState:
    """``decodeShelleyLedgerState`` over all of ``data`` (trailing bytes are an error)."""
    return decode_full(
        _DISK_VERSION,
        "ShelleyLedgerState",
        lambda d: decode_shelley_ledger_state_from(d, era, store),
        data,
    )


# ---------------------------------------------------------------------------
# Hard fork transition (Inspect.hs, ShelleyHFC.hs)
# ---------------------------------------------------------------------------


class GovStateNotDecoded(NotImplementedError):
    """The era's ``GovState`` has no typed decoder yet, so its pparams update cannot be read.

    Only Conway's (``ConwayGovState``, m7.4.3) is decoded. The pre-Conway
    ``ShelleyGovState`` is the ledger system's to port; a node whose ledger is
    in Shelley..Babbage with a protocol-version trigger stops here instead of
    guessing the next era's start. Not a validity verdict.
    """

    def __init__(self, era: CardanoEra) -> None:
        super().__init__(f"{era.name} GovState has no typed decoder (ShelleyGovState, ledger 4.x)")
        self.era = era


@dataclass(frozen=True, slots=True)
class ShelleyUpdatedPParams:
    """The protocol parameters that will be adopted, and the epoch they take effect.

    ``pparams`` is ``None`` for ``SNothing``.

    Haskell: ``ShelleyUpdatedPParams { shelleyUpdatedPParams ::
    StrictMaybe (PParams era), shelleyUpdatedPParamsEpoch :: EpochNo }`` (LI:28-31).
    """

    pparams: Any
    epoch: int


def get_pparams(nes: NewEpochState) -> Any:
    """The protocol parameters in force in a ``NewEpochState``.

    Haskell: ``getPParams = view $ SL.newEpochStateGovStateL .
    SL.curPParamsGovStateL`` (LL:758-759).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    return cur_pparams_epoch_state(nes.nes_es)


def _next_epoch_updated_pparams(era: CardanoEra, nes: NewEpochState) -> Any:
    """``nextEpochUpdatedPParams (nes ^. newEpochStateGovStateL)`` = ``knownFuturePParams``.

    Only Conway's gov state is read (``future_pparams_epoch_state``: the typed
    ``ConwayGovState`` the codec decodes at load, M7.4.3b, answers directly; a
    store-held or explicitly built one is projected read-only from its bytes, Elder's
    route (b) of 2026-12-23); before Conway there is no ``ShelleyGovState`` decoder.

    Haskell: ``Cardano.Ledger.State.Governance.nextEpochUpdatedPParams``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:125-133).
    """
    from vibe.cardano.ledger.core.state.governance import known_future_pparams
    from vibe.cardano.ledger.eras.shelley.ledger_state import future_pparams_epoch_state

    if era != CardanoEra.CONWAY:
        raise GovStateNotDecoded(era)
    return known_future_pparams(future_pparams_epoch_state(nes.nes_es))


def pparams_update(era: CardanoEra, st: ShelleyLedgerState) -> ShelleyUpdatedPParams:
    """``pparamsUpdate``: next epoch's definite pparams update and ``succ nesEL``.

    Haskell: ``pparamsUpdate`` (LI:51-60).
    """
    nes = st.shelley_ledger_state
    return ShelleyUpdatedPParams(_next_epoch_updated_pparams(era, nes), nes.nes_el + 1)


def shelley_transition(
    pcfg: ShelleyPartialLedgerConfig,
    transition_major_version_raw: int,
    era: CardanoEra,
    st: ShelleyLedgerState,
) -> int | None:
    """``shelleyTransition``: the epoch of the next era, once the ledger knows it for sure.

    Known when next epoch's definite pparams update has the next era's initial
    major version and at least ``k`` blocks followed the voting deadline in this
    epoch. All conditions are pure ``Maybe`` guards in Haskell; the block count
    is tested first here only because it needs no decoding, which cannot change
    the answer.

    Haskell: ``shelleyTransition`` (HFC:193-228).
    """
    k = pcfg.shelley_ledger_config.shelley_ledger_genesis.sg_security_param
    if not st.shelley_ledger_transition.shelley_after_voting >= k:
        return None
    # SL.mkVersion transitionMajorVersionRaw: Nothing outside [minVersion, maxVersion].
    if not MIN_VERSION <= transition_major_version_raw <= MAX_VERSION:
        return None
    update = pparams_update(era, st)
    if update.pparams is None:
        return None
    if update.pparams.cpp_protocol_version.major != transition_major_version_raw:
        return None
    return update.epoch


@dataclass(frozen=True, slots=True)
class ShelleyPartialLedgerConfig:
    """A Shelley-based era's ledger config inside the HFC, with the trigger out of the era.

    ``era`` is the ``CardanoEras`` index (1..7, Dijkstra included: Haskell's
    config has all eight eras).

    The cached ``ShelleyLedgerConfig`` has a dummy ``EpochInfo`` until
    ``completeLedgerConfig`` swaps in the HFC's.

    Haskell: ``ShelleyPartialLedgerConfig { shelleyLedgerConfig,
    shelleyTriggerHardFork }`` (LL:219-231).
    """

    era: int
    shelley_ledger_config: ShelleyLedgerConfig
    shelley_trigger_hard_fork: TriggerHardFork

    def single_era_transition(
        self, era_params: EraParams, era_start: Bound, st: ShelleyLedgerState
    ) -> int | None:
        """``singleEraTransition``: the epoch the next era starts, if known.

        ``NotDuringThisExecution`` → none; ``AtEpoch e`` → ``e``; ``AtVersion v``
        → :func:`shelley_transition`.

        Haskell: ``SingleEraBlock (ShelleyBlock proto era)``, ``singleEraTransition``
        (HFC:230-253).
        """
        trigger = self.shelley_trigger_hard_fork
        if isinstance(trigger, TriggerHardForkNotDuringThisExecution):
            return None
        if isinstance(trigger, TriggerHardForkAtEpoch):
            return trigger.epoch
        if isinstance(trigger, TriggerHardForkAtVersion):
            # Dijkstra (index 7) is UnsupportedEra here (D1); its trigger is
            # NotDuringThisExecution anyway (partialLedgerConfigForLastKnownEra).
            return shelley_transition(self, trigger.major, era_of_index(self.era), st)
        raise TypeError(f"not a TriggerHardFork: {trigger!r}")


# ---------------------------------------------------------------------------
# The era ledger: IsLedger / ApplyBlock / GetBlockKeySets of ShelleyBlock
# ---------------------------------------------------------------------------

_WORD64_MAX = (1 << 64) - 1


class ShelleyReapplyException(Exception):
    """A block that was valid failed on reapplication: a bug, never a verdict.

    Haskell: ``data ShelleyReapplyException = ShelleyReapplyException
    (SL.BlockTransitionError era)`` with ``show`` = ``"(ShelleyReapplyException " <>
    show err <> ")"`` (LL:629-637), thrown by ``reapplyBlockLedgerResult`` (LL:615-616).
    """

    def __init__(self, error: object) -> None:
        super().__init__(f"(ShelleyReapplyException {error!r})")
        self.error = error


def era_shelley_block(era: CardanoEra, blk: Any) -> Any:
    """The era's ``ShelleyBlock`` of ``blk``: ``blk`` itself, the ``.block`` of a
    ``HardForkBlock``, or a raw :class:`~vibe.cardano.serialization.cardano_block.CardanoBlock`
    decoded at the era's ``eraProtVerLow`` (``decodeShelleyBlock``, then
    ``mkShelleyBlock``; ouroboros-consensus-cardano Shelley/Ledger/Block.hs:172-180,
    :320-327).

    Raises ``TypeError`` for anything else (a header-only test block has no body).
    """
    from vibe.cardano.consensus.shelley.block import ShelleyBlock, mk_shelley_block
    from vibe.cardano.serialization.cardano_block import CardanoBlock

    if isinstance(blk, ShelleyBlock):
        return blk
    inner = getattr(blk, "block", None)
    if isinstance(inner, ShelleyBlock):
        return inner
    if isinstance(blk, CardanoBlock):
        from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW
        from vibe.cardano.ledger.eras.block import decode_block

        name = era.name.title()
        raw = decode_full(
            ERA_PROT_VER_LOW[name], "Block", lambda d: decode_block(d, name), blk.raw
        )
        return mk_shelley_block(raw)
    raise TypeError(f"not a {era.name} block with a body: {type(blk).__name__}")


def _typed_nes(era: CardanoEra, nes: NewEpochState) -> NewEpochState:
    """``nes`` with its ``GovState`` typed (the snapshot loader leaves it undecoded;
    TICK and LEDGER read the typed ``ConwayGovState`` Haskell always has).
    """
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state_nes

    return with_typed_gov_state_nes(era, nes)


@dataclass(frozen=True, slots=True)
class ShelleyEraLedger:
    """``IsLedger``, ``ApplyBlock`` and ``GetBlockKeySets`` of ``ShelleyBlock proto era``:
    the era ledger the hard fork combinator dispatches to (``EraLedger``).

    ``cfg`` is the era's complete :class:`ShelleyLedgerConfig` (its ``Globals``
    carry the HFC's ``EpochInfo``). ``Except`` is a return value, as in the HFC's
    contract: :meth:`apply_block_ledger_result_with_validation` returns a
    ``LedgerResult`` or the era's ``LedgerErr``, ``SL.BlockTransitionError``
    (LL:539).

    Events: always ``()``. Haskell computes the TICK and BBODY events under
    ``ComputeLedgerEvents`` (``applyTick EPReturn``, ``applyBlockEither EPReturn``);
    no vibe consumer reads ledger events yet, so both steps run the no-events
    path (gap entry "the consensus ledger glue computes no ledger events",
    docs/specs/gaps/ledger.md). Under ``OmitLedgerEvents``
    the two agree exactly.

    Only Conway has rules (:data:`CONWAY_LEDGER`); the gov state is typed on entry.
    """

    era: CardanoEra

    def apply_chain_tick_ledger_result(
        self, evs: Any, cfg: ShelleyLedgerConfig, slot: int, st: ShelleyLedgerState
    ) -> Any:
        """``applyChainTickLedgerResult`` (LL:541-577): TICK, the tip kept, the transition
        reset on a new epoch, no tables.

        ``SL.applyTickNoEvents globals nes slot`` (cardano-ledger
        eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Validation.hs:186-193, the
        TICK of m7.4.24); ``shelleyAfterVoting`` becomes 0 when ``slot`` is in a later
        epoch than the tip (``isNewEpoch`` of the ``Origin``-or-tip slot); the ticked
        tables are ``emptyLedgerTables`` (``None``): the UTxO only changes by block
        application and era translation. The state's own tables are not read (the
        caller ticks the state with its tables forgotten, Ledger/Abstract.hs:209).
        """
        from vibe.cardano.consensus.ledger.extended import LedgerResult
        from vibe.cardano.consensus.protocol.praos import is_new_epoch
        from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick_no_events
        from vibe.cardano.network.block import ORIGIN

        globals_ = cfg.shelley_ledger_globals
        nes = apply_tick_no_events(globals_, _typed_nes(self.era, st.shelley_ledger_state), slot)
        tip = st.shelley_ledger_tip
        reference = ORIGIN if tip is None else tip.shelley_tip_slot_no
        transition = (
            ShelleyTransitionInfo(0)
            if is_new_epoch(globals_.epoch_info, reference, slot)  # type: ignore[arg-type]
            else st.shelley_ledger_transition
        )
        return LedgerResult(
            (),
            TickedShelleyLedgerState(
                unticked_shelley_ledger_tip=tip,
                ticked_shelley_ledger_transition=transition,
                ticked_shelley_ledger_state=nes,
                ticked_shelley_ledger_tables=None,
            ),
        )

    def apply_block_ledger_result_with_validation(
        self,
        policy: Any,
        evs: Any,
        cfg: ShelleyLedgerConfig,
        blk: Any,
        st: TickedShelleyLedgerState,
    ) -> Any:
        """``applyBlockLedgerResultWithValidation doValidate`` (LL:600-611): ``applyHelper``
        over ``SL.applyBlockEitherNoEvents doValidate``.

        Returns the new :class:`ShelleyLedgerState` in a ``LedgerResult``, or the
        ``BlockTransitionError`` BBODY gave (the ``Left``).
        """
        from vibe.cardano.ledger.eras.shelley.api.validation import apply_block_either_no_events

        def f(globals_: Any, nes: Any, raw: Any) -> Any:
            return apply_block_either_no_events(policy, globals_, nes, raw)

        return self._apply_helper(f, cfg, blk, st)

    def apply_block_ledger_result(
        self, evs: Any, cfg: ShelleyLedgerConfig, blk: Any, st: TickedShelleyLedgerState
    ) -> Any:
        """``applyBlockLedgerResult = defaultApplyBlockLedgerResult``: ``ValidateAll``
        (LL:613; Ledger/Abstract.hs:151-159).
        """
        from vibe.cardano.ledger.small_steps import VALIDATE_ALL

        return self.apply_block_ledger_result_with_validation(VALIDATE_ALL, evs, cfg, blk, st)

    def reapply_block_ledger_result(
        self, evs: Any, cfg: ShelleyLedgerConfig, blk: Any, st: TickedShelleyLedgerState
    ) -> Any:
        """``reapplyBlockLedgerResult``: ``ValidateNone``, a ``Left`` thrown as
        :class:`ShelleyReapplyException` (LL:615-616; ``defaultReapplyBlockLedgerResult``,
        Ledger/Abstract.hs:161-171).

        No predicate runs (``ValidateNone``), so the ``Left`` cannot happen for a
        block applied before to the same state. The HFC's reapply does not come
        here: it calls :meth:`apply_block_ledger_result_with_validation` with
        ``ValidateNone`` and raises its own ``error`` (HardFork/Combinator/Ledger.hs:278-284).
        """
        from vibe.cardano.consensus.ledger.extended import LedgerResult
        from vibe.cardano.ledger.small_steps import ValidateNone

        res = self.apply_block_ledger_result_with_validation(ValidateNone(), evs, cfg, blk, st)
        if not isinstance(res, LedgerResult):
            raise ShelleyReapplyException(res)
        return res

    def get_block_key_sets(self, blk: Any) -> frozenset[Any]:
        """``getBlockKeySets = neededTxInsForBlock . shelleyBlockRaw`` (LL:618-627)."""
        from vibe.cardano.ledger.eras.block import needed_tx_ins_for_block

        sb = era_shelley_block(self.era, blk)
        return needed_tx_ins_for_block(sb.shelley_block_raw, self.era.name.title())

    def _apply_helper(
        self, f: Any, cfg: ShelleyLedgerConfig, blk: Any, st: TickedShelleyLedgerState
    ) -> Any:
        """``applyHelper`` (LL:639-721).

        1. ``stowLedgerTables``: the ticked state's values (the block's keys, as the
           LedgerDB read them) become the ``NewEpochState``'s UTxO; ``None`` (no
           tables) leaves the state's own UTxO, which is empty for a table-backed
           state;
        2. ``f globals nes (shelleyBlockRaw blk)``: BBODY under the policy; a
           ``BlockTransitionError`` is returned as is;
        3. ``unstowLedgerTables``: the UTxO after the block is the new state's
           tables (``ValuesMK``; Haskell's ``trackingToDiffs . calculateDifference
           stBefore`` is the LedgerDB's here, ``ExtLedgerApplyBlock``);
        4. the tip is the block's slot, number and hash; ``shelleyAfterVoting`` is
           incremented when the block's slot is at or after the voting deadline
           ``subSlots (2 * stabilityWindow) startOfNextEpoch`` (a ``Word64``
           subtraction, its ``assert`` off in release builds, so it wraps,
           HardFork/History/Util.hs:25-26).
        """
        from vibe.cardano.consensus.ledger.extended import LedgerResult
        from vibe.cardano.consensus.ledger.tables import stow_ledger_tables, unstow_ledger_tables
        from vibe.cardano.consensus.shelley.block import get_header
        from vibe.cardano.ledger.eras.shelley.api.validation import BlockTransitionError

        sb = era_shelley_block(self.era, blk)
        globals_ = cfg.shelley_ledger_globals
        nes = _typed_nes(self.era, st.ticked_shelley_ledger_state)
        tables = st.ticked_shelley_ledger_tables
        if tables is not None:
            nes = stow_ledger_tables(nes, tables)
        res = f(globals_, nes, sb.shelley_block_raw)
        if isinstance(res, BlockTransitionError):
            return res
        new_nes, new_tables = unstow_ledger_tables(res)
        fields = get_header(sb).get_header_fields()
        ei = globals_.epoch_info
        start_of_next_epoch = ei.epoch_info_first(ei.epoch_info_epoch(fields.slot) + 1)  # type: ignore[attr-defined]
        voting_deadline = (start_of_next_epoch - 2 * globals_.stability_window) & _WORD64_MAX
        after = st.ticked_shelley_ledger_transition.shelley_after_voting
        if fields.slot >= voting_deadline:
            after += 1
        return LedgerResult(
            (),
            ShelleyLedgerState(
                shelley_ledger_tip=ShelleyTip(fields.slot, fields.block_no, bytes(fields.hash)),
                shelley_ledger_state=new_nes,
                shelley_ledger_transition=ShelleyTransitionInfo(after),
                shelley_ledger_tables=new_tables,
            ),
        )


CONWAY_LEDGER = ShelleyEraLedger(CardanoEra.CONWAY)
"""Conway's era ledger, registered in the HFC's ``_REAL_ERA_LEDGERS``."""
