"""The ``HardForkState`` telescope: past eras' bounds plus the current era's state.

Haskell (paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``):

* ``HardFork/Combinator/State/Types.hs`` — ``HardForkState`` (:84-87),
  ``Current`` (:90-94), ``Past`` (:97-101), ``Translate`` (:124-126),
  ``TransitionInfo`` (:223-244);
* ``HardFork/Combinator/State.hs`` — ``getTip`` (:62-68),
  ``mostRecentTransitionInfo`` (:119-144), ``reconstructSummaryLedger``
  (:146-155), ``epochInfoLedger`` (:161-168),
  ``epochInfoPrecomputedTransitionInfo`` (:174-181), ``extendToSlot`` (:187-337);
* ``HardFork/Combinator/State/Infra.hs`` — ``Situated`` and ``situate``
  (:109-127, plan module 8.12b), ``reconstructSummary`` (:194-302);
* ``HardFork/Combinator/State/Instances.hs`` — ``encodeCurrent``/``decodeCurrent``
  and ``encodePast``/``decodePast`` (:126-154);
* ``HardFork/Combinator/Serialisation/Common.hs`` — ``encodeTelescope``
  (:375-395), ``decodeTelescope`` (:397-411) and the N2C ``WrongEra``
  envelope ``encodeEitherMismatch``/``decodeEitherMismatch`` (:534-584,
  plan module 3.13a);
* ``HardFork/Combinator/AcrossEras.hs`` — ``MismatchEraInfo`` (``WrongEra``),
  built from ``Data.SOP.Match.matchNS``.

The same telescope holds the ledger state (``HardForkLedgerState``: per-era
``ShelleyLedgerState`` wrapping the ledger's ``NewEpochState``) and the
protocol state (``HardForkChainDepState``: ``PBftState``, ``TPraosState`` or
``PraosState`` by era). The current era is
``CardanoEra(len(past))``. On disk the telescope is a CBOR list of
``len(past) + 1`` entries: each past era as ``[start, end]`` bounds and the
current era as ``[start, state]`` (the ``ExtLedgerState_*`` goldens:
Byron 1 entry … Conway 7).

A per-era partial ledger config (``HardForkLedgerConfig.per_era``) is any
object with ``single_era_transition(era_params, era_start, state) -> epoch |
None`` (Haskell's ``SingleEraBlock.singleEraTransition``): Byron's
``ByronPartialLedgerConfig`` (``vibe.cardano.consensus.byron.ledger``) and the
Shelley-based ``ShelleyPartialLedgerConfig``
(``vibe.cardano.consensus.shelley.ledger``). A per-era state answers
``ledger_tip_slot()`` (``ledgerTipSlot``).

Contract module (rework plan §2.2, S3b row). Implemented by plan module 3.12
(m7.3.12-hfc-telescope); the era translations behind :func:`extend_to_slot`
are plan module 3.15's (``vibe.cardano.consensus.hardfork.cardano.can_hard_fork``,
imported when a boundary is first crossed); crossing into Dijkstra raises
``UnsupportedEra``, decision D1.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    CardanoEra,
    UnsupportedEra,
    era_name,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.hardfork.history.era_params import EraParams, StandardSafeZone
from vibe.cardano.consensus.hardfork.history.summary import (
    Bound,
    EraEnd,
    EraSummary,
    Shape,
    Summary,
)
from vibe.cardano.consensus.ledger.query import MismatchEraInfo, SingleEraInfo

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.State"

# --- Consumed types -----------------------------------------------------------
# ``ShelleyLedgerState`` is defined once, in the implementation module
# vibe.cardano.consensus.shelley.ledger (m7.3.12). A contract may not import an
# implementation module at import time, so it is named here as ``Any``; a
# current Byron era holds an undecoded term instead (Byron ledger: DEFER-LOW).
type ShelleyLedgerState = Any

__all__ = [
    "Current",
    "HardForkLedgerConfig",
    "HardForkChainDepState",
    "HardForkLedgerState",
    "HardForkState",
    "Past",
    "Situated",
    "SituatedCurrent",
    "SituatedFuture",
    "SituatedNext",
    "SituatedPast",
    "TRANSITION_IMPOSSIBLE",
    "TransitionImpossible",
    "TransitionInfo",
    "TransitionKnown",
    "TransitionUnknown",
    "Translate",
    "decode_telescope",
    "decode_telescope_from",
    "encode_telescope",
    "encode_telescope_into",
    "decode_either_mismatch",
    "decode_either_mismatch_from",
    "encode_either_mismatch",
    "encode_either_mismatch_into",
    "epoch_info_ledger",
    "epoch_info_precomputed_transition_info",
    "extend_to_slot",
    "ledger_translations",
    "match_era",
    "most_recent_transition_info",
    "reconstruct_summary",
    "reconstruct_summary_ledger",
    "situate",
]


@dataclass(frozen=True, slots=True)
class HardForkLedgerConfig:
    """Ledger configuration of the hard fork block: the era shape and each era's config.

    ``per_era`` holds one partial ledger config per era of ``shape`` (Byron's,
    then the Shelley-based eras' ``ShelleyPartialLedgerConfig``), in
    ``CardanoEra`` order.

    Haskell: ``HardForkLedgerConfig { hardForkLedgerConfigShape,
    hardForkLedgerConfigPerEra }`` (HardFork/Combinator/Basics.hs:202-206) and
    ``PerEraLedgerConfig`` (HardFork/Combinator/AcrossEras.hs:168).
    """

    shape: Shape
    per_era: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class Past:
    """A finished era: where it started and where it ended.

    Haskell: ``Past { pastStart, pastEnd }`` (State/Types.hs:97-101).
    """

    past_start: Bound
    past_end: Bound


@dataclass(frozen=True, slots=True)
class Current[T]:
    """The current era: where it started and its state.

    Haskell: ``Current { currentStart, currentState }`` (State/Types.hs:90-94).
    """

    current_start: Bound
    current_state: T


@dataclass(frozen=True, slots=True)
class HardForkState[T]:
    """Telescope of :class:`Past` eras and the :class:`Current` one.

    ``past[i]`` is era ``i``; the current era is ``CardanoEra(len(past))``.

    Haskell: ``newtype HardForkState f xs = HardForkState (Telescope (K Past) (Current f) xs)``
    (State/Types.hs:84-87).
    """

    past: tuple[Past, ...]
    current: Current[T]

    @property
    def era(self) -> CardanoEra:
        """The current era; raises ``UnsupportedEra`` for a Dijkstra telescope."""
        return era_of_index(len(self.past))


type HardForkLedgerState = HardForkState[ShelleyLedgerState]
"""``LedgerState (HardForkBlock (CardanoEras c))``: the telescope of per-era ledger states.

Haskell: ``newtype instance LedgerState (HardForkBlock xs) mk = HardForkLedgerState
{ hardForkLedgerStatePerEra :: HardForkState (Flip LedgerState mk) xs }``
(HardFork/Combinator/Basics.hs:138-140). Past Byron is reached only through era
translation (plan module 3.15); live Byron ledgers are DEFER-LOW.
"""

type HardForkChainDepState = HardForkState[Any]
"""``ChainDepState (HardForkProtocol xs)``: the telescope of per-era protocol states.

The current state is a ``PBftState`` in Byron, a ``TPraosState`` in
Shelley..Alonzo (``consensus.protocol.pbft_state`` and ``.tpraos_state``,
implementation modules this contract does not import) and a
:class:`PraosState` in Babbage and Conway. Past eras hold only their bounds.
"""


@dataclass(frozen=True, slots=True)
class TransitionUnknown:
    """No transition known yet; ``ledger_tip`` is the tip slot (``None`` = Origin).

    Haskell: ``TransitionUnknown !(WithOrigin SlotNo)`` (State/Types.hs:223-244).
    """

    ledger_tip: int | None


@dataclass(frozen=True, slots=True)
class TransitionKnown:
    """The transition to the next era happens at the start of ``epoch``.

    Haskell: ``TransitionKnown !EpochNo`` (State/Types.hs:223-244).
    """

    epoch: int


@dataclass(frozen=True, slots=True)
class TransitionImpossible:
    """No transition can happen (final era, or an era not yet begun while forecasting).

    Haskell: ``TransitionImpossible`` (State/Types.hs:223-244).
    """


TRANSITION_IMPOSSIBLE = TransitionImpossible()

type TransitionInfo = TransitionUnknown | TransitionKnown | TransitionImpossible
"""Haskell ``TransitionInfo`` (State/Types.hs:223-244)."""


@dataclass(frozen=True, slots=True)
class Translate[X, Y]:
    """Translate a per-era value across an era boundary, given the new era's first epoch.

    Haskell: ``newtype Translate f x y = Translate { translateWith :: EpochNo -> f x -> f y }``
    (State/Types.hs:124-126). Filled per boundary by plan module 3.15.
    """

    translate_with: Callable[[int, X], Y]


def ledger_translations(cfg: HardForkLedgerConfig) -> tuple[Translate[Any, Any], ...]:
    """The ledger-state translation of each era boundary ``i -> i + 1`` (``InPairs``).

    ``translateLedgerState hardForkEraTranslation`` with the configs of both
    eras (``InPairs.requiringBoth cfgs``): Cardano's table,
    :func:`vibe.cardano.consensus.hardfork.cardano.can_hard_fork.cardano_ledger_translations`
    (plan module 3.15; an implementation module, so imported here on use).

    Haskell: ``translateLS`` in ``extendToSlot`` (State.hs:331-334).
    """
    from vibe.cardano.consensus.hardfork.cardano.can_hard_fork import (
        cardano_ledger_translations,
    )

    return cardano_ledger_translations(cfg)


def _ledger_tip_slot(st: Any) -> int | None:
    """``ledgerTipSlot``; an undecoded (Byron) state has none to give."""
    tip = getattr(st, "ledger_tip_slot", None)
    if tip is None:
        raise NotImplementedError(
            f"ledgerTipSlot of an undecoded ledger state ({type(st).__name__}); "
            "the Byron ledger is DEFER-LOW (m7.4.27)"
        )
    return tip()


def _single_era_transition(cfg: HardForkLedgerConfig, era: int, cur: Current[Any]) -> int | None:
    """``singleEraTransition'`` of era ``era`` (Abstract/SingleEraBlock.hs:130-137)."""
    return cfg.per_era[era].single_era_transition(
        cfg.shape.eras[era], cur.current_start, cur.current_state
    )


def most_recent_transition_info(
    cfg: HardForkLedgerConfig, st: HardForkLedgerState
) -> TransitionInfo:
    """``mostRecentTransitionInfo``: what the current era knows about its end.

    Calls the era's ``singleEraTransition`` (Shelley eras: ``shelleyTransition``,
    the next era's major version adopted at least ``k`` blocks deep):
    ``TransitionKnown`` of its answer, else ``TransitionUnknown`` of the tip slot.

    Haskell: ``mostRecentTransitionInfo`` (State.hs:119-144).
    """
    era = len(st.past)
    epoch = _single_era_transition(cfg, era, st.current)
    if epoch is None:
        return TransitionUnknown(_ledger_tip_slot(st.current.current_state))
    return TransitionKnown(epoch)


def _apply_safe_zone(params: EraParams, start: Bound, slot: int) -> EraEnd:
    """``applySafeZone`` (State/Infra.hs:287-297): ``EraUnbounded`` or the epoch
    boundary at or after ``slot + safeFromTip``.
    """
    from vibe.cardano.consensus.hardfork.history.summary import (
        mk_upper_bound,
        slot_to_epoch_bound,
    )

    zone = params.era_safe_zone
    if not isinstance(zone, StandardSafeZone):
        return None
    return mk_upper_bound(
        params, start, slot_to_epoch_bound(params, start, slot + zone.safe_from_tip)
    )


def reconstruct_summary[T](
    shape: Shape, transition: TransitionInfo, st: HardForkState[T]
) -> Summary:
    """``reconstructSummary``: the ``Summary`` a telescope implies, given the tip's transition.

    Past eras keep their recorded bounds. The current era ends at a known
    transition (and the next era, if the shape has one, gets a safe zone from
    its start), or a safe zone after the tip (``TransitionUnknown``: from
    ``next tip``, 0 at Origin), or a safe zone from its own start
    (``TransitionImpossible``). A known transition in the shape's last era
    ends that era with no successor summary.

    Haskell: ``reconstructSummary`` (State/Infra.hs:194-302).
    """
    from vibe.cardano.consensus.hardfork.history.summary import mk_upper_bound

    if len(st.past) >= len(shape.eras):
        raise ValueError("reconstructSummary: the telescope is longer than the shape")
    eras = [EraSummary(p.past_start, p.past_end, shape.eras[i]) for i, p in enumerate(st.past)]
    i = len(st.past)
    params = shape.eras[i]
    start = st.current.current_start
    if isinstance(transition, TransitionKnown):
        end = mk_upper_bound(params, start, transition.epoch)
        eras.append(EraSummary(start, end, params))
        if i + 1 < len(shape.eras):
            nxt = shape.eras[i + 1]
            eras.append(EraSummary(end, _apply_safe_zone(nxt, end, end.bound_slot), nxt))
    elif isinstance(transition, TransitionUnknown):
        tip = transition.ledger_tip
        next_slot = 0 if tip is None else tip + 1
        eras.append(EraSummary(start, _apply_safe_zone(params, start, next_slot), params))
    else:
        eras.append(EraSummary(start, _apply_safe_zone(params, start, start.bound_slot), params))
    return Summary(tuple(eras))


def reconstruct_summary_ledger(cfg: HardForkLedgerConfig, st: HardForkLedgerState) -> Summary:
    """``reconstructSummaryLedger``: the ``Summary`` a ledger state implies.

    Past eras from their bounds; the current era ends at a known transition,
    or a safe zone after the tip. This is ``hardForkSummary`` for Cardano.

    Haskell: ``reconstructSummaryLedger`` (State.hs:146-155).
    """
    return reconstruct_summary(cfg.shape, most_recent_transition_info(cfg, st), st)


def epoch_info_ledger(cfg: HardForkLedgerConfig, st: HardForkLedgerState) -> EpochInfo:
    """``epochInfoLedger = summaryToEpochInfo . reconstructSummaryLedger`` (State.hs:161-168).

    A snapshot only, with a limited range: do not store it.
    """
    from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info

    return summary_to_epoch_info(reconstruct_summary_ledger(cfg, st))


def epoch_info_precomputed_transition_info[T](
    shape: Shape, transition: TransitionInfo, st: HardForkState[T]
) -> EpochInfo:
    """``epochInfoPrecomputedTransitionInfo``: the ``EpochInfo`` of a telescope whose
    transition is already known (a ``HardForkLedgerView``'s, or a ticked state's).

    ``summaryToEpochInfo`` of :func:`reconstruct_summary` with that
    ``TransitionInfo`` (the HFC's envelope, apply, update and mempool paths
    complete each era's partial config with it). A snapshot with a limited
    range, like :func:`epoch_info_ledger`.

    Haskell: ``epochInfoPrecomputedTransitionInfo`` (State.hs:174-181).
    """
    from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info

    return summary_to_epoch_info(reconstruct_summary(shape, transition, st))


def extend_to_slot(
    cfg: HardForkLedgerConfig,
    slot: int,
    st: HardForkLedgerState,
    translations: Sequence[Translate[Any, Any]] | None = None,
) -> HardForkLedgerState:
    """``extendToSlot``: cross every era boundary that lies at or before ``slot``.

    While the current era knows its end (``singleEraTransition``) and ``slot``
    is at or past that end's slot, the current era becomes a :class:`Past`
    ``[start, end]`` and its state is translated into the next era, which
    starts at ``end`` (``translateLedgerStateWith`` at the end's epoch). The
    shape's last era is never left. ``translations`` defaults to
    :func:`ledger_translations` (Cardano's ``CanHardFork`` table); crossing into
    Dijkstra raises ``UnsupportedEra`` (D1). With no boundary to cross the
    state is returned unchanged. Ledger-table diffs of the translation are the
    LedgerDB's concern (plan module 6.3).

    Haskell: ``extendToSlot`` (State.hs:187-337; ``whenExtend`` :258-281,
    ``howExtend`` :283-325, ``Telescope.extend``).
    """
    from vibe.cardano.consensus.hardfork.history.summary import mk_upper_bound

    past = list(st.past)
    cur: Current[Any] = st.current
    table: Sequence[Translate[Any, Any]] | None = translations
    while len(past) + 1 < len(cfg.shape.eras):
        era = len(past)
        epoch = _single_era_transition(cfg, era, cur)
        if epoch is None:
            break
        end = mk_upper_bound(cfg.shape.eras[era], cur.current_start, epoch)
        if not slot >= end.bound_slot:
            break
        if era + 1 == DIJKSTRA_ERA_INDEX:
            raise UnsupportedEra(era_name(DIJKSTRA_ERA_INDEX))
        if table is None:
            table = ledger_translations(cfg)
        translated = table[era].translate_with(end.bound_epoch, cur.current_state)
        past.append(Past(cur.current_start, end))
        cur = Current(end, translated)
    if len(past) == len(st.past):
        return st
    return HardForkState(tuple(past), cur)


# ---------------------------------------------------------------------------
# Situated (State/Infra.hs:109-127)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SituatedCurrent[T]:
    """The era asked about is the current one. Haskell: ``SituatedCurrent`` (State/Infra.hs:110).

    ``position`` is the era of the ``x`` this constructor sits at, the number
    of ``SituatedShift`` around it; here the asked era itself.
    """

    current: Current[T]
    position: int


@dataclass(frozen=True, slots=True)
class SituatedNext[T]:
    """The era asked about is the one after the current era (``position``).

    Haskell: ``SituatedNext`` (State/Infra.hs:111); the asked era is ``position + 1``.
    """

    current: Current[T]
    position: int


@dataclass(frozen=True, slots=True)
class SituatedFuture[T]:
    """The era asked about is at least two eras after the current one (``position``).

    Haskell: ``SituatedFuture`` (State/Infra.hs:112); ``era`` is the asked era.
    """

    current: Current[T]
    position: int
    era: int


@dataclass(frozen=True, slots=True)
class SituatedPast:
    """The era asked about (``position``) is a past era. Haskell: ``SituatedPast`` (State/Infra.hs:113)."""

    past: Past
    position: int


type Situated[T] = SituatedCurrent[T] | SituatedNext[T] | SituatedFuture[T] | SituatedPast
"""``Situated h f xs``: an era index set against a telescope (State/Infra.hs:109-114).

``h`` is ``K ()`` (an ``EraIndex``), so the asked era is an ``int``. Haskell's
``SituatedShift`` wrappers are flattened into each constructor's
``position``: the era of the ``Past`` or ``Current`` it holds.
"""


def situate[T](era: int, st: HardForkState[T]) -> Situated[T]:
    """``situate``: where era ``era`` lies relative to the telescope's current era.

    With the current era at ``p = len(st.past)``: ``era < p`` is
    ``SituatedPast`` (that era's bounds), ``era == p`` ``SituatedCurrent``,
    ``era == p + 1`` ``SituatedNext`` and anything later ``SituatedFuture``,
    the last three holding the current era. ``era`` is an ``EraIndex``, so a
    position of the era list; its range is checked where it is decoded.

    Haskell: ``situate`` (State/Infra.hs:116-127).
    """
    if era < 0:
        raise ValueError(f"situate: negative era index {era}")
    p = len(st.past)
    if era < p:
        return SituatedPast(st.past[era], era)
    if era == p:
        return SituatedCurrent(st.current, p)
    if era == p + 1:
        return SituatedNext(st.current, p)
    return SituatedFuture(st.current, p, era)


def match_era(other_era: int, st: HardForkState[Any]) -> MismatchEraInfo | None:
    """``WrongEra``: ``None`` if ``other_era`` is the telescope's current era, else the mismatch.

    ``other_era`` is the ``CardanoEras`` index of the block, header, transaction
    or query; the ledger side is the telescope's tip. Both sides carry the
    era's ``singleEraName``.

    Haskell: ``matchNS``/``matchTelescope`` (sop-extras ``Data.SOP.Match``),
    turned into ``MismatchEraInfo`` (AcrossEras.hs:469-475) by the HFC's
    ``applyBlockLedgerResultWithValidation`` (HardFork/Combinator/Ledger.hs:251-267),
    ``update`` (HardFork/Combinator/Protocol.hs:319-340) and ``applyTx = applyHelper``
    (HardFork/Combinator/Mempool.hs:490-497).
    """
    ledger_era = len(st.past)
    if other_era == ledger_era:
        return None
    return MismatchEraInfo(
        other_era_index=other_era,
        other_era=SingleEraInfo(era_name(other_era)),
        ledger_era_index=ledger_era,
        ledger_era=SingleEraInfo(era_name(ledger_era)),
    )


# ---------------------------------------------------------------------------
# Serialisation (Serialisation/Common.hs:375-411, State/Instances.hs:126-154)
# ---------------------------------------------------------------------------

_MAX_TELESCOPE = DIJKSTRA_ERA_INDEX + 1
"""``CardanoEras`` has 8 eras; a ninth entry makes Haskell's ``decodeTelescope`` call
``error "decodeTelescope: invalid telescope length"``."""


def encode_telescope_into[T](
    buf: bytearray,
    encode_current: Callable[[bytearray, CardanoEra, T], None],
    st: HardForkState[T],
) -> None:
    """``encodeTelescope`` into ``buf``; ``encode_current`` appends the current state.

    Haskell: ``encodeTelescope`` (HardFork/Combinator/Serialisation/Common.hs:375-395).
    """
    from vibe.cardano.consensus.hardfork.history.era_params import _serialise
    from vibe.cardano.consensus.hardfork.history.summary import encode_bound_into

    def list_len(n: int) -> bytes:
        return _serialise(lambda e: e.encode_list_len(n))

    era = st.era  # UnsupportedEra for a Dijkstra telescope
    buf += list_len(len(st.past) + 1)
    for p in st.past:
        # encodePast: [pastStart, pastEnd] (State/Instances.hs:141-147)
        buf += list_len(2)
        encode_bound_into(buf, p.past_start)
        encode_bound_into(buf, p.past_end)
    # encodeCurrent: [currentStart, state] (State/Instances.hs:126-132)
    buf += list_len(2)
    encode_bound_into(buf, st.current.current_start)
    encode_current(buf, era, st.current.current_state)


def encode_telescope[T](
    encode_current: Callable[[CardanoEra, T], bytes], st: HardForkState[T]
) -> bytes:
    """``encodeTelescope``: ``[past_0, …, past_{n-1}, current]`` with ``Past`` as ``[start, end]``.

    ``encode_current`` encodes the current era's state (the part after the
    start bound) for the given era. Bounds are written in the 4-field form.

    Haskell: ``encodeTelescope`` (HardFork/Combinator/Serialisation/Common.hs:375-395).
    """
    buf = bytearray()

    def enc(b: bytearray, era: CardanoEra, x: T) -> None:
        b += encode_current(era, x)

    encode_telescope_into(buf, enc, st)
    return bytes(buf)


def decode_telescope_from[T](
    d: Decoder, decode_current: Callable[[Decoder, CardanoEra], T]
) -> HardForkState[T]:
    """``decodeTelescope`` from an open decoder.

    A definite list of ``n >= 1`` entries: ``n - 1`` past eras
    (``enforceSize "decodePast" 2``, two ``Bound``s, each 3 or 4 fields) and
    the current era (``enforceSize "decodeCurrent" 2``, a ``Bound`` and the
    state, read by ``decode_current`` for era ``n - 1``). ``n < 1`` fails as
    Haskell does; ``n = 8`` is a Dijkstra telescope and raises
    ``UnsupportedEra`` once the pasts are read (D1); ``n > 8`` is Haskell's
    ``error`` (raised here as a decoder failure).

    Haskell: ``decodeTelescope`` (Serialisation/Common.hs:397-411).
    """
    from vibe.cardano.binary.decoder import enforce_size
    from vibe.cardano.consensus.hardfork.history.summary import decode_bound_from

    n = d.decode_list_len()
    if n < 1:
        d.fail(f"decodeTelescope: invalid telescope length {n}")
    past: list[Past] = []
    for _ in range(min(n, _MAX_TELESCOPE) - 1):
        enforce_size(d, "decodePast", 2)
        start = decode_bound_from(d)
        past.append(Past(start, decode_bound_from(d)))
    if n > _MAX_TELESCOPE:
        d.fail("decodeTelescope: invalid telescope length")
    era = era_of_index(n - 1)  # UnsupportedEra for Dijkstra
    enforce_size(d, "decodeCurrent", 2)
    start = decode_bound_from(d)
    return HardForkState(tuple(past), Current(start, decode_current(d, era)))


def decode_telescope[T](
    decode_current: Callable[[CardanoEra, bytes], T], data: bytes
) -> HardForkState[T]:
    """``decodeTelescope``: the inverse of :func:`encode_telescope`, over all of ``data``.

    ``decode_current`` gets the era and the bytes of the current state's term.
    A list of 8 entries (a Dijkstra current era) raises ``UnsupportedEra``.

    Haskell: ``decodeTelescope`` (HardFork/Combinator/Serialisation/Common.hs:397-411).
    """
    from vibe.cardano.binary.decoder import decode_full

    def current(d: Decoder, era: CardanoEra) -> T:
        _, raw = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
        return decode_current(era, bytes(raw))

    return decode_full(2, "HardForkState", lambda d: decode_telescope_from(d, current), data)


# ---------------------------------------------------------------------------
# MismatchEraInfo on the node-to-client wire (Serialisation/Common.hs:534-584)
# ---------------------------------------------------------------------------


def encode_either_mismatch_into[A](
    buf: bytearray,
    encode_a: Callable[[bytearray, A], None],
    ma: MismatchEraInfo | A,
) -> None:
    """``encodeEitherMismatch`` for an HFC-enabled N2C version, into ``buf``.

    ``Right a`` is ``[a]``; ``Left (MismatchEraInfo err)`` is ``[NS era1,
    NS era2]`` where ``(era1, era2) = Match.mismatchToNS err``: the other side
    (block, header, tx or query) first, then the ledger's, each its
    ``singleEraName`` as CBOR text in an ``NS`` ``[index, name]``. A
    :class:`MismatchEraInfo` value is the ``Left``.

    Every Cardano N2C version vibe speaks is ``HardForkNodeToClientEnabled``
    (11.2.4 has only ``CardanoNodeToClientVersion19``,
    ouroboros-consensus-cardano Cardano/Node.hs:303-317), so the
    ``HardForkNodeToClientDisabled`` branches are not ported.

    Haskell: ``encodeEitherMismatch`` (Serialisation/Common.hs:534-560).
    """
    from vibe.cardano.consensus.hardfork.history.era_params import _serialise
    from vibe.cardano.serialization.ns import encode_ns

    def text(name: str) -> bytes:
        return _serialise(lambda e: e.encode_string(name))

    if isinstance(ma, MismatchEraInfo):
        buf += _serialise(lambda e: e.encode_list_len(2))
        buf += encode_ns(ma.other_era_index, text(ma.other_era.single_era_name))
        buf += encode_ns(ma.ledger_era_index, text(ma.ledger_era.single_era_name))
        return
    buf += _serialise(lambda e: e.encode_list_len(1))
    encode_a(buf, ma)


def encode_either_mismatch[A](encode_a: Callable[[A], bytes], ma: MismatchEraInfo | A) -> bytes:
    """``encodeEitherMismatch`` (HFC-enabled): ``[a]`` or ``[NS other, NS ledger]``.

    Haskell: ``encodeEitherMismatch`` (Serialisation/Common.hs:534-560).
    """
    buf = bytearray()

    def enc(b: bytearray, a: A) -> None:
        b += encode_a(a)

    encode_either_mismatch_into(buf, enc, ma)
    return bytes(buf)


def decode_either_mismatch_from[A](
    d: Decoder, decode_a: Callable[[Decoder], A]
) -> MismatchEraInfo | A:
    """``decodeEitherMismatch`` for an HFC-enabled N2C version, from ``d``.

    ``decodeListLen``: 1 is ``Right`` (``decode_a``); 2 is two ``NS`` era names
    (``decodeNS``, each name ``Serialise.decode`` text, kept as sent), which
    ``Match.matchNS`` turns into the mismatch; the same index twice fails with
    ``dispatchDecoderErr: unexpected match``; any other length with
    ``dispatchDecoderErr: invalid tag <n>``.

    Haskell: ``decodeEitherMismatch`` (Serialisation/Common.hs:562-584).
    """
    from vibe.cardano.serialization.ns import decode_ns

    tag = d.decode_list_len()
    if tag == 1:
        return decode_a(d)
    if tag != 2:
        d.fail(f"dispatchDecoderErr: invalid tag {tag}")
    i1, name1 = decode_ns(d, lambda _i, d_: d_.decode_string())
    i2, name2 = decode_ns(d, lambda _i, d_: d_.decode_string())
    if i1 == i2:
        d.fail("dispatchDecoderErr: unexpected match")
    return MismatchEraInfo(
        other_era_index=i1,
        other_era=SingleEraInfo(name1),
        ledger_era_index=i2,
        ledger_era=SingleEraInfo(name2),
    )


def decode_either_mismatch[A](
    decode_a: Callable[[Decoder], A], data: bytes
) -> MismatchEraInfo | A:
    """``decodeEitherMismatch`` (HFC-enabled) over all of ``data``.

    Haskell: ``decodeEitherMismatch`` (Serialisation/Common.hs:562-584).
    """
    from vibe.cardano.binary.decoder import decode_full

    return decode_full(
        2, "EitherMismatch", lambda d: decode_either_mismatch_from(d, decode_a), data
    )
