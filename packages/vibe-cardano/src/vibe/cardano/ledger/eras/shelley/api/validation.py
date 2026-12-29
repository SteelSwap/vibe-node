"""Cardano.Ledger.Shelley.API.Validation -- block application for consensus.

Contract module (M7 rework plan §2.2, S4a row). The ledger side of
``tickThenApply``/``tickThenReapply``: ``apply_tick`` (TICK, never fails),
``apply_block`` / ``apply_block_either`` (BBODY under a validation policy),
``apply_block_no_validation`` (BBODY under ``ValidateNone``, for reapplication;
Haskell's ``applyBlockNoValidaton``) and ``chain_checks`` (the CHAIN size and
protocol-version checks consensus runs on headers).
Consumer: the Shelley ledger glue (``vibe.cardano.consensus.shelley.ledger``'s
``ShelleyEraLedger``, m7.4.25), which the HFC (m7.3.13) dispatches to and through it
LedgerDB/ChainSel (m7.6).

Haskell: ``Cardano.Ledger.Shelley.API.Validation``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Validation.hs,
``V`` below) and ``Cardano.Ledger.Chain``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Chain.hs).

Only Conway is in scope (``instance ApplyBlock h ConwayEra``,
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway.hs:59-62:
``wrapBlockSignal = PraosBbodySignal``). ``NewEpochState`` is S4b's type (m7.4.0b,
``vibe.cardano.ledger.eras.shelley.ledger_state``); the block is the ledger
``Block`` of a Conway block (``vibe.cardano.ledger.eras.block``, a Praos header and
an ``AlonzoBlockBody``). BBODY is m7.4.22's
(``vibe.cardano.ledger.eras.conway.rules.bbody``) over M7.4.21's Conway LEDGERS
(``conway_ledgers()``, its default since m7.4.25). TICK is m7.4.24's (``apply_tick``, ``apply_tick_no_events``;
Haskell's ``applyTick`` and ``applyTickNoEvents`` run TICK under the caller's
event policy, Validation.hs:55-86 and :186-193).

``BlockTransitionError`` has no CBOR codec in 11.2.4 (``ShelleyLedgerError`` is
not serialised; ``ExtValidationError`` has ``Show`` only), so none is offered here.
Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals, ProtVer
    from vibe.cardano.ledger.small_steps import STS, EventPolicy, ValidationPolicy

__haskell_api__ = "Cardano.Ledger.Shelley.API.Validation"

__all__ = [
    "BlockSizeTooLargeCHAIN",
    "BlockTransitionError",
    "ChainChecksPParams",
    "ChainPredicateFailure",
    "HeaderSizeTooLargeCHAIN",
    "ObsoleteNodeCHAIN",
    "apply_block",
    "apply_block_either",
    "apply_block_either_no_events",
    "apply_block_no_validation",
    "apply_tick",
    "apply_tick_no_events",
    "chain_checks",
    "mk_bbody_env",
    "pparams_to_chain_checks_pparams",
    "update_new_epoch_state",
]


@dataclass(frozen=True, slots=True)
class BlockTransitionError:
    """``newtype BlockTransitionError era = BlockTransitionErrorInternal (NonEmpty …)``.

    The ``NonEmpty`` BBODY predicate failures. Haskell: V:231-245. ``failures`` holds
    Conway BBODY predicate failures (``ConwayBbodyPredFailure``) in the order the STS
    interpreter returns them (newest first). Equality is the derived ``Eq``. There is
    no CBOR codec (none in Haskell).
    """

    failures: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("BlockTransitionError holds a NonEmpty list")


@dataclass(frozen=True, slots=True)
class ChainChecksPParams:
    """``ChainChecksPParams {ccMaxBHSize :: Word16, ccMaxBBSize :: Word32, ccProtocolVersion}`` (Chain.hs:32-38)."""

    cc_max_b_h_size: int
    cc_max_b_b_size: int
    cc_protocol_version: ProtVer


@dataclass(frozen=True, slots=True)
class HeaderSizeTooLargeCHAIN:
    """``HeaderSizeTooLargeCHAIN Int Word16``: header size, max header size (Chain.hs:52-54)."""

    header_size: int
    max_header_size: int


@dataclass(frozen=True, slots=True)
class BlockSizeTooLargeCHAIN:
    """``BlockSizeTooLargeCHAIN Word32 Word32``: body size, max body size (Chain.hs:55-57)."""

    block_size: int
    max_block_size: int


@dataclass(frozen=True, slots=True)
class ObsoleteNodeCHAIN:
    """``ObsoleteNodeCHAIN Version Version``: header major PV, max major PV (Chain.hs:58-60)."""

    used: int
    max_version: int


#: ``data ChainPredicateFailure`` (Chain.hs:51-61).
ChainPredicateFailure = HeaderSizeTooLargeCHAIN | BlockSizeTooLargeCHAIN | ObsoleteNodeCHAIN


def pparams_to_chain_checks_pparams(pp: Any) -> ChainChecksPParams:
    """``pparamsToChainChecksPParams`` (Chain.hs:40-49): from the current ``ConwayPParams``.

    ``ppMaxBHSizeL``, ``ppMaxBBSizeL`` and ``ppProtocolVersionL``.
    """
    return ChainChecksPParams(
        cc_max_b_h_size=pp.cpp_max_b_h_size,
        cc_max_b_b_size=pp.cpp_max_b_b_size,
        cc_protocol_version=pp.cpp_protocol_version,
    )


def chain_checks(
    max_major_pv: int, cc: ChainChecksPParams, header_size: int, body_size: int
) -> ChainPredicateFailure | None:
    """``chainChecks``: first failing check or ``None`` (Chain.hs:65-81).

    Checks in Haskell's order: major PV of ``cc`` ≤ ``max_major_pv``; header
    size ≤ ``ccMaxBHSize``; body size ≤ ``ccMaxBBSize``. ``header_size`` and
    ``body_size`` are the block's ``blockHeaderSizeBlockHeaderG`` and
    ``blockBodySizeBlockHeaderL`` (the header-declared body size). Haskell's
    ``throwError`` is the returned failure (the first one stops the checks).
    """
    m = cc.cc_protocol_version.major
    if not m <= max_major_pv:
        return ObsoleteNodeCHAIN(m, max_major_pv)
    if not header_size <= cc.cc_max_b_h_size:
        return HeaderSizeTooLargeCHAIN(header_size, cc.cc_max_b_h_size)
    if not body_size <= cc.cc_max_b_b_size:
        return BlockSizeTooLargeCHAIN(body_size, cc.cc_max_b_b_size)
    return None


def apply_tick(
    events_policy: EventPolicy, globals_: Globals, nes: Any, slot: int
) -> tuple[Any, tuple[Any, ...]]:
    """``applyTick``: TICK under ``ValidateNone``; returns ``(nes', events)`` (Validation.hs:55-86).

    ``ApplySTSOpts {asoAssertions = globalAssertionPolicy, asoValidation =
    ValidateNone, asoEvents = eventsPolicy}`` and ``applySTSOptsResult @(EraRule
    "TICK" era)`` with ``globals_`` as the reader; the result's state and events
    (none under ``EVENT_POLICY_DISCARD``). TICK is
    ``eras.shelley.rules.tick.TICK`` (Conway's ``EraRule "TICK"`` is Shelley's, with
    Conway's NEWEPOCH); inside the reward-update window its RUPD starts, pulses or
    completes the reward pulser (``eras.shelley.rules.rupd``, M7.4.15b).
    """
    from vibe.cardano.ledger.eras.shelley.rules.tick import TICK
    from vibe.cardano.ledger.small_steps import (
        GLOBAL_ASSERTION_POLICY,
        TRC,
        VALIDATE_NONE,
        ApplySTSOpts,
        apply_sts_opts_result,
    )

    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, VALIDATE_NONE, events_policy)
    res = apply_sts_opts_result(TICK, opts, TRC((), nes, slot), globals_)
    return res.state, res.events


def apply_tick_no_events(globals_: Globals, nes: Any, slot: int) -> Any:
    """``applyTickNoEvents``: ``fst $ applyTick EPDiscard globals nes slot`` (Validation.hs:186-193)."""
    from vibe.cardano.ledger.small_steps import EventPolicy

    return apply_tick(EventPolicy.EVENT_POLICY_DISCARD, globals_, nes, slot)[0]


def mk_bbody_env(nes: Any) -> Any:
    """``mkBbodyEnv`` (V:210-221): ``BbodyEnv (curPParams) (esChainAccountState)``."""
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.cardano.ledger.eras.shelley.rules.bbody import BbodyEnv

    es = nes.nes_es
    return BbodyEnv(cur_pparams_epoch_state(es), es.es_chain_account_state)


def update_new_epoch_state(nes: Any, bbody_state: Any) -> Any:
    """``updateNewEpochState ss (BbodyState ls bcur) = updateNES ss bcur ls`` (V:223-229).

    ``updateNES`` (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/NewEpochState.hs:96-124)
    replaces ``nesBcur`` and the epoch state's ``LedgerState``, keeping the old
    epoch state's current and previous protocol parameters (they live in the gov
    state, which LEDGERS may have replaced). When LEDGERS returned the same gov
    state (a block without transactions), nothing else changes.
    """
    import dataclasses

    ls, bcur = bbody_state.ls, bbody_state.blocks_made
    old_es = nes.nes_es
    old_gov = old_es.es_l_state.ls_utxo_state.utxos_gov_state
    new_gov = ls.ls_utxo_state.utxos_gov_state
    if new_gov is not old_gov:
        if not (hasattr(old_gov, "cgs_cur_pparams") and hasattr(new_gov, "cgs_cur_pparams")):
            raise NotImplementedError(
                "updateNES over an undecoded gov state: needs the typed ConwayGovState (m7.4.3)"
            )
        new_gov = dataclasses.replace(
            new_gov,
            cgs_cur_pparams=old_gov.cgs_cur_pparams,
            cgs_prev_pparams=old_gov.cgs_prev_pparams,
        )
        ls = dataclasses.replace(
            ls, ls_utxo_state=dataclasses.replace(ls.ls_utxo_state, utxos_gov_state=new_gov)
        )
    return dataclasses.replace(
        nes, nes_bcur=bcur, nes_es=dataclasses.replace(old_es, es_l_state=ls)
    )


def _conway_bbody() -> type[STS]:
    from vibe.cardano.ledger.eras.conway.rules.bbody import BBODY

    return BBODY


def apply_block(
    events_policy: EventPolicy,
    policy: ValidationPolicy,
    globals_: Globals,
    nes: Any,
    block: Any,
    *,
    bbody: type[STS] | None = None,
) -> tuple[Any, tuple[Any, ...], tuple[Any, ...]]:
    """``applyBlock``: BBODY; returns ``(nes', failures, events)`` (V:88-139).

    ``applySTSOptsResult @(EraRule "BBODY" era)`` with ``globalAssertionPolicy`` and
    the given validation and event policies, over ``TRC (mkBbodyEnv nes, BbodyState
    (esLState (nesEs nes)) (nesBcur nes), wrapBlockSignal block)``; the result state
    goes back into ``nes`` with :func:`update_new_epoch_state`. The state is
    returned even when there are failures (callers must check them).

    ``bbody`` is the era's BBODY rule (default: Conway's,
    :class:`vibe.cardano.ledger.eras.conway.rules.bbody.BBODY`, over
    ``conway_ledgers()``); tests pass one built with ``make_conway_bbody`` to stub
    LEDGERS. LEDGER needs the typed ``ConwayGovState`` in ``nes`` (the glue decodes it).
    """
    from vibe.cardano.ledger.eras.block import PraosBbodySignal
    from vibe.cardano.ledger.eras.shelley.rules.bbody import BbodyState
    from vibe.cardano.ledger.small_steps import (
        GLOBAL_ASSERTION_POLICY,
        TRC,
        ApplySTSOpts,
        apply_sts_opts_result,
    )

    sts = bbody if bbody is not None else _conway_bbody()
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, policy, events_policy)
    state = BbodyState(nes.nes_es.es_l_state, nes.nes_bcur)
    ctx = TRC(mk_bbody_env(nes), state, PraosBbodySignal(block))
    res = apply_sts_opts_result(sts, opts, ctx, globals_)
    return update_new_epoch_state(nes, res.state), res.failures, res.events


def apply_block_either(
    events_policy: EventPolicy,
    policy: ValidationPolicy,
    globals_: Globals,
    nes: Any,
    block: Any,
    *,
    bbody: type[STS] | None = None,
) -> tuple[Any, tuple[Any, ...]] | BlockTransitionError:
    """``applyBlockEither``: ``(nes', events)`` or :class:`BlockTransitionError` (V:141-157)."""
    new, failures, events = apply_block(events_policy, policy, globals_, nes, block, bbody=bbody)
    if failures:
        return BlockTransitionError(tuple(failures))
    return new, events


def apply_block_either_no_events(
    policy: ValidationPolicy,
    globals_: Globals,
    nes: Any,
    block: Any,
    *,
    bbody: type[STS] | None = None,
) -> Any | BlockTransitionError:
    """``applyBlockEitherNoEvents``: ``applyBlockEither EPDiscard`` without the events (V:159-167)."""
    from vibe.cardano.ledger.small_steps import EventPolicy

    got = apply_block_either(
        EventPolicy.EVENT_POLICY_DISCARD, policy, globals_, nes, block, bbody=bbody
    )
    if isinstance(got, BlockTransitionError):
        return got
    return got[0]


def apply_block_no_validation(
    globals_: Globals, nes: Any, block: Any, *, bbody: type[STS] | None = None
) -> Any:
    """``applyBlockNoValidaton`` (sic): BBODY under ``ValidateNone``, events discarded (V:169-183).

    Re-applies a block already applied to the same state: no predicate runs, so
    any failure is impossible and ignored. Sub-rules (LEDGERS) still run.
    """
    from vibe.cardano.ledger.small_steps import VALIDATE_NONE, EventPolicy

    new, _failures, _events = apply_block(
        EventPolicy.EVENT_POLICY_DISCARD, VALIDATE_NONE, globals_, nes, block, bbody=bbody
    )
    return new
