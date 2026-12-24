"""Hard fork dispatch of the ledger: tick across eras, apply a block in its own era, ``WrongEra``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Ledger``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Ledger.hs): ``HardForkLedgerError``
(:125-130), ``TickedHardForkLedgerState`` (:156-161), the ``IsLedger``
instance whose ``applyChainTickLedgerResult`` extends the telescope and ticks
the current era (:165-209, ``tickOne`` :216-238), the ``ApplyBlock``
instance that matches the block's era against the ledger's and raises
``HardForkLedgerErrorWrongEra`` on a mismatch (:244-284, ``apply`` :298-314),
``hardForkSummary`` (:326-331), ``HardForkEnvelopeErr`` (:385-390) and the
``ValidateEnvelope`` instance's ``additionalEnvelopeChecks`` (:392-440).

Errors carry the era they came from. ``MismatchEraInfo`` (the two eras of a
``WrongEra``) is the N2C contract's type, because it is also a query result
(rework plan §2.2, S8a row).

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.13
in parts: the block-era match and ``WrongEra`` of ``apply``/``reapply`` by
3.13a (m7.3.13a-hfc-wrong-era), the tick by 3.13b; ``hard_fork_summary`` by 3.12;
``additional_envelope_checks`` by 3.8a (m7.3.8a-header-validation), whose
per-era step (``distribTopLevelConfig`` and the Shelley ``envelopeChecks``) is
plan module 3.8b. Per-era ledger rules come from the ledger
systems; an era without ported rules is the reapply-only placeholder, which
never reaches a live path on ``main`` (plan §2.4).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkLedgerConfig,
    HardForkLedgerState,
    HardForkState,
    TransitionInfo,
    epoch_info_precomputed_transition_info,
    match_era,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import EpochInfo
from vibe.cardano.consensus.hardfork.history.summary import Summary
from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents, LedgerResult
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.ledger.small_steps import VALIDATE_ALL, ValidateNone, ValidationPolicy
from vibe.cardano.serialization.cardano_block import CardanoBlock

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Ledger"

# --- Consumed types -----------------------------------------------------------
# ``TickedShelleyLedgerState`` is defined in the implementation module
# vibe.cardano.consensus.shelley.ledger (m7.3.12); a contract may not import it
# at import time, so it is named here as ``Any``.
type TickedShelleyLedgerState = Any

__all__ = [
    "HardForkEnvelopeErr",
    "HardForkEnvelopeErrFromEra",
    "HardForkEnvelopeErrWrongEra",
    "HardForkLedgerError",
    "HardForkLedgerErrorFromEra",
    "HardForkLedgerErrorWrongEra",
    "TickedHardForkLedgerState",
    "additional_envelope_checks",
    "apply_block_ledger_result",
    "apply_block_ledger_result_with_validation",
    "apply_chain_tick",
    "hard_fork_summary",
    "reapply_block_ledger_result",
]


class HardForkLedgerError(Exception):
    """``LedgerErr`` of the hard fork block: an era's own error, or a wrong-era block.

    Haskell: ``data HardForkLedgerError xs = HardForkLedgerErrorFromEra
    (OneEraLedgerError xs) | HardForkLedgerErrorWrongEra (MismatchEraInfo xs)``
    (Ledger.hs:125-130).
    """


class HardForkLedgerErrorFromEra(HardForkLedgerError):
    """The ledger rules of ``era`` rejected the block; ``error`` is that era's predicate failure.

    Haskell: ``HardForkLedgerErrorFromEra (OneEraLedgerError xs)`` (Ledger.hs:126-127).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkLedgerErrorFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error


class HardForkLedgerErrorWrongEra(HardForkLedgerError):
    """The block is from a different era than the (ticked) ledger state.

    Haskell: ``HardForkLedgerErrorWrongEra (MismatchEraInfo xs)`` (Ledger.hs:128-129),
    raised by ``applyBlockLedgerResultWithValidation`` (Ledger.hs:256-265).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkLedgerErrorWrongEra {mismatch!r}")
        self.mismatch = mismatch


class HardForkEnvelopeErr(Exception):
    """``OtherHeaderEnvelopeError`` of the hard fork block.

    Haskell: ``data HardForkEnvelopeErr xs = HardForkEnvelopeErrFromEra
    (OneEraEnvelopeErr xs) | HardForkEnvelopeErrWrongEra (MismatchEraInfo xs)``
    (Ledger.hs:385-390).
    """


class HardForkEnvelopeErrFromEra(HardForkEnvelopeErr):
    """An era's own envelope check failed (Shelley: ``ObsoleteNode``, size checks).

    Haskell: ``HardForkEnvelopeErrFromEra (OneEraEnvelopeErr xs)`` (Ledger.hs:386-387).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkEnvelopeErrFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error


class HardForkEnvelopeErrWrongEra(HardForkEnvelopeErr):
    """A header from a different era than the ledger view.

    Haskell: ``HardForkEnvelopeErrWrongEra (MismatchEraInfo xs)`` (Ledger.hs:388-389).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkEnvelopeErrWrongEra {mismatch!r}")
        self.mismatch = mismatch


@dataclass(frozen=True, slots=True)
class TickedHardForkLedgerState:
    """A ledger state ticked to a slot, with what it knows about the next transition.

    ``transition`` is derived from the *extended* unticked state
    (``mostRecentTransitionInfo``), as Haskell does (Ledger.hs:177-205).

    Haskell: ``TickedHardForkLedgerState { tickedHardForkLedgerStateTransition,
    tickedHardForkLedgerStatePerEra }`` (Ledger.hs:156-161).
    """

    transition: TransitionInfo
    per_era: HardForkState[TickedShelleyLedgerState]


def hard_fork_summary(cfg: HardForkLedgerConfig, st: HardForkLedgerState) -> Summary:
    """``hardForkSummary`` for the hard fork block: ``reconstructSummaryLedger``.

    Haskell: ``HasHardForkHistory (HardForkBlock xs)`` (Ledger.hs:326-331).
    Implemented by plan module 3.12 (m7.3.12-hfc-telescope).
    """
    from vibe.cardano.consensus.hardfork.combinator.state import reconstruct_summary_ledger

    return reconstruct_summary_ledger(cfg, st)


def apply_chain_tick(
    evs: ComputeLedgerEvents, cfg: HardForkLedgerConfig, slot: int, st: HardForkLedgerState
) -> TickedHardForkLedgerState:
    """``applyChainTickLedgerResult``: ``extendToSlot``, then tick the current era.

    Haskell: ``IsLedger LedgerState (HardForkBlock xs)``
    ``applyChainTickLedgerResult`` (Ledger.hs:168-209) and ``tickOne``
    (Ledger.hs:216-238).
    """
    raise NotImplementedError("apply_chain_tick lands in m7.3.13-hfc-apply-ext-ledger")


def _era_apply_block_ledger_result_with_validation(
    policy: ValidationPolicy,
    evs: ComputeLedgerEvents,
    era: CardanoEra,
    partial_cfg: Any,
    ei: EpochInfo,
    blk: CardanoBlock,
    st: Any,
) -> LedgerResult[Any] | object:
    """The matched era's ``applyBlockLedgerResultWithValidation doValidate opts cfg block st``.

    ``cfg`` is ``completeLedgerConfig'' ei`` of the era's partial config
    (``distribLedgerConfig``). ``Except`` is a return value here, as in the
    ledger's ``apply_block_either``: a :class:`LedgerResult` is the ``Right``
    (the era's new ledger state), anything else is the era's ``LedgerErr``.
    Shelley-based eras: ``ApplyBlock LedgerState (ShelleyBlock proto era)``
    (ouroboros-consensus-cardano Shelley/Ledger/Ledger.hs:586-628), plan module
    4.25. Byron: DEFER-LOW.
    """
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("block (Byron applyBlockLedgerResult)")
    raise NotImplementedError(
        "ApplyBlock of the Shelley-based era lands in m7.4.25-shelley-ledger-glue"
    )


def apply_block_ledger_result_with_validation(
    policy: ValidationPolicy,
    evs: ComputeLedgerEvents,
    cfg: HardForkLedgerConfig,
    blk: CardanoBlock,
    st: TickedHardForkLedgerState,
) -> LedgerResult[HardForkLedgerState]:
    """``applyBlockLedgerResultWithValidation``: ``match`` the block's era, then ``apply``.

    A block from another era than the ticked state's current one raises
    :class:`HardForkLedgerErrorWrongEra` (the block's era first, the
    ledger's second), before any era code runs; ``applyChainTick`` has
    already crossed into the next era if the block's slot is in it. In the
    matched era the era's own rules run with its config completed by
    ``epochInfoPrecomputedTransitionInfo``, and their ``LedgerErr`` becomes
    :class:`HardForkLedgerErrorFromEra` (``injectLedgerError``). The result is
    the telescope with the era's new state as its current one.

    Haskell: ``applyBlockLedgerResultWithValidation`` (Ledger.hs:251-274) and
    ``apply`` (Ledger.hs:298-314).
    """
    per_era = st.per_era
    mismatch = match_era(blk.era_index, per_era)
    if mismatch is not None:
        raise HardForkLedgerErrorWrongEra(mismatch)
    era = era_of_index(blk.era_index)
    ei = epoch_info_precomputed_transition_info(cfg.shape, st.transition, per_era)
    res = _era_apply_block_ledger_result_with_validation(
        policy, evs, era, cfg.per_era[era], ei, blk, per_era.current.current_state
    )
    if not isinstance(res, LedgerResult):
        raise HardForkLedgerErrorFromEra(era, res)
    return LedgerResult(
        res.lr_events,
        HardForkState(per_era.past, Current(per_era.current.current_start, res.lr_result)),
    )


def apply_block_ledger_result(
    evs: ComputeLedgerEvents,
    cfg: HardForkLedgerConfig,
    blk: CardanoBlock,
    st: TickedHardForkLedgerState,
) -> LedgerResult[HardForkLedgerState]:
    """``applyBlockLedgerResult``: apply ``blk`` with its era's ledger rules, ``ValidateAll``.

    Raises :class:`HardForkLedgerErrorWrongEra` when the block's era differs
    from the ticked state's current era, and :class:`HardForkLedgerErrorFromEra`
    when the era's rules reject it.

    Haskell: ``applyBlockLedgerResult = defaultApplyBlockLedgerResult``
    (Ledger.hs:276; Ledger/Abstract.hs:151-159).
    """
    return apply_block_ledger_result_with_validation(VALIDATE_ALL, evs, cfg, blk, st)


def reapply_block_ledger_result(
    evs: ComputeLedgerEvents,
    cfg: HardForkLedgerConfig,
    blk: CardanoBlock,
    st: TickedHardForkLedgerState,
) -> LedgerResult[HardForkLedgerState]:
    """``reapplyBlockLedgerResult``: re-apply a block already known valid; never a verdict.

    :func:`apply_block_ledger_result_with_validation` under ``ValidateNone``.
    Any ``Left`` (a wrong-era block or an era error) is a bug: Haskell calls
    ``error "reapplyBlockLedgerResult: can't be from other era"``, raised here
    as ``RuntimeError``.

    Haskell: ``reapplyBlockLedgerResult = defaultReapplyBlockLedgerResult (const
    (error ...))`` (Ledger.hs:278-284; Ledger/Abstract.hs:161-171).
    """
    try:
        return apply_block_ledger_result_with_validation(ValidateNone(), evs, cfg, blk, st)
    except HardForkLedgerError as e:
        raise RuntimeError("reapplyBlockLedgerResult: can't be from other era") from e


def _era_envelope_checks(tlc: Any, ledger_view: Any, era: CardanoEra, hdr: Any, view: Any) -> None:
    """``additionalEnvelopeChecks cfg (unwrapLedgerView view) hdr`` in the header's era.

    ``cfg`` is the era's item of ``distribTopLevelConfig ei tlc``, with ``ei``
    the ``EpochInfo`` the ledger view implies
    (``epochInfoPrecomputedTransitionInfo`` of the ledger config's shape, the
    view's transition and its telescope). For a Shelley-based era this is
    the Praos ``envelopeChecks`` (plan module 3.8b).

    Haskell: the ``ei``, ``cfgs`` and ``aux`` bindings of ``additionalEnvelopeChecks``
    (Ledger.hs:405-428).
    """
    from vibe.cardano.consensus.hardfork.combinator.basics import distrib_top_level_config
    from vibe.cardano.consensus.hardfork.combinator.state import (
        epoch_info_precomputed_transition_info,
    )

    ei = epoch_info_precomputed_transition_info(
        tlc.ledger.shape, ledger_view.transition, ledger_view.per_era
    )
    cfg = distrib_top_level_config(ei, tlc)[era]
    hdr.additional_envelope_checks(cfg, view)


def additional_envelope_checks(tlc: Any, ledger_view: Any, hdr: Any) -> None:
    """The hard fork block's ``additionalEnvelopeChecks``: the header's era must be the
    ledger view's current era, then that era's own checks.

    ``ledger_view`` is a ``HardForkLedgerView``; ``hdr`` a ``HardForkHeader``
    (:mod:`vibe.cardano.consensus.hardfork.combinator.block`). An era mismatch
    raises :class:`HardForkEnvelopeErrWrongEra` with the header's era first and
    the ledger view's second (``Match.bihcmap singleEraInfo ledgerViewInfo``);
    an era's own failure is wrapped in :class:`HardForkEnvelopeErrFromEra`.

    Haskell: ``additionalEnvelopeChecks`` of ``ValidateEnvelope (HardForkBlock xs)``
    (Ledger.hs:392-440).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import era_of_index
    from vibe.cardano.consensus.hardfork.combinator.state import match_era

    per_era = ledger_view.per_era
    mismatch = match_era(hdr.era_index, per_era)
    if mismatch is not None:
        raise HardForkEnvelopeErrWrongEra(mismatch)
    era = era_of_index(hdr.era_index)
    era_header = hdr.header
    try:
        _era_envelope_checks(tlc, ledger_view, era, era_header, per_era.current.current_state)
    except type(era_header).other_header_envelope_error() as e:
        raise HardForkEnvelopeErrFromEra(era, e) from e
