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
  ``encodeShelleyTransition``);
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
``NewEpochState`` decode hook here, 4.25 owns the module afterwards.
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
from vibe.cardano.ledger.core._encoder import Enc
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
    "DIJKSTRA_PERAS_ROUND_LENGTH",
    "GovStateNotDecoded",
    "SERIALISATION_FORMAT_VERSION2",
    "ShelleyLedgerConfig",
    "ShelleyLedgerState",
    "ShelleyPartialLedgerConfig",
    "ShelleyTip",
    "ShelleyTransitionInfo",
    "TickedShelleyLedgerState",
    "ShelleyUpdatedPParams",
    "decode_shelley_ledger_state",
    "decode_shelley_ledger_state_from",
    "encode_shelley_ledger_state",
    "encode_shelley_ledger_state_into",
    "era_codec",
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
    e = Enc(codec.version)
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


_future_cache: tuple[bytes, Any] | None = None


def _conway_future_pparams(raw: bytes) -> Any:
    """``cgsFuturePParams`` of an undecoded ``ConwayGovState`` term.

    The ``NewEpochState`` codec (S4b) keeps the gov state as one undecoded
    term until m7.4.3's typed hook lands in it; Elder chose to read it here,
    read-only, without changing that codec (2026-12-23, route (b)). The term
    is the 7-field ``decodeRecordNamedT "ConwayGovState"`` record
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:341-356);
    this reads its sixth field, the ``FuturePParams``, with the ledger's own
    decoder (``decode_future_pparams`` over ``ConwayPParams.from_cbor``) and
    skips the other six terms whole. A full ``decode_conway_gov_state`` would
    also type the proposals, committee and DRep pulser, whose credential
    decoder (m7.1.4) has not landed. The decoded term was already accepted by
    the snapshot load, so the projection gives the same pparams Haskell reads.
    The last answer is cached: every summary asks for it.
    """
    global _future_cache
    if _future_cache is not None and _future_cache[0] is raw:
        return _future_cache[1]
    from vibe.cardano.ledger.core.state.governance import decode_future_pparams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    def dec_pp(d: Decoder) -> Any:
        _, term = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
        return ConwayPParams.from_cbor(bytes(term), d.version)

    def body(d: Decoder) -> Any:
        enforce_size(d, "ConwayGovState", 7)
        for _ in range(5):  # proposals, committee, constitution, cur and prev pparams
            d.skip_term()  # type: ignore[attr-defined]
        future = decode_future_pparams(d, dec_pp)
        d.skip_term()  # type: ignore[attr-defined]  # the DRep pulsing state
        return future

    future = decode_full(nes_codec.CONWAY.version, "ConwayGovState", body, raw)
    _future_cache = (raw, future)
    return future


def _next_epoch_updated_pparams(era: CardanoEra, nes: NewEpochState) -> Any:
    """``nextEpochUpdatedPParams (nes ^. newEpochStateGovStateL)`` = ``knownFuturePParams``.

    Haskell: ``Cardano.Ledger.State.Governance.nextEpochUpdatedPParams``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:125-133).
    """
    from vibe.cardano.ledger.core.state.governance import known_future_pparams

    if era != CardanoEra.CONWAY:
        raise GovStateNotDecoded(era)
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    if isinstance(gov, nes_codec.UndecodedGovState):
        return known_future_pparams(_conway_future_pparams(gov.raw))
    return known_future_pparams(gov.cgs_future_pparams)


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
