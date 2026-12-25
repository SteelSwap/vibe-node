"""Cardano.Ledger.Shelley.API.Validation -- block application for consensus.

Contract module (M7 rework plan §2.2, S4a row). The ledger side of
``tickThenApply``/``tickThenReapply``: ``apply_tick`` (TICK, never fails),
``apply_block_either`` (BBODY, validating), ``apply_block_no_validation``
(BBODY under ``ValidateNone``, for reapplication) and ``chain_checks`` (the
CHAIN size and protocol-version checks consensus runs on headers).
Consumers: the Shelley ledger glue (m7.4.25), LedgerDB/ChainSel (m7.6), the
HFC (m7.3.13).

Haskell: ``Cardano.Ledger.Shelley.API.Validation``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Validation.hs)
and ``Cardano.Ledger.Chain``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Chain.hs).

Only Conway is in scope (``instance ApplyBlock h ConwayEra``,
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway.hs:59-62).
``NewEpochState`` is S4b's type (m7.4.0b,
``vibe.cardano.ledger.eras.shelley.ledger_state``); the block is the
serialization system's Conway block view (m7.1). Implementations: TICK in
m7.4.24 (``apply_tick``, ``apply_tick_no_events``), BBODY/LEDGERS in m7.4.22 (the
block entry points are still stubs).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals, ProtVer
    from vibe.cardano.ledger.small_steps import EventPolicy, ValidationPolicy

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
    "pparams_to_chain_checks_pparams",
]


@dataclass(frozen=True, slots=True)
class BlockTransitionError:
    """``BlockTransitionError era``: the ``NonEmpty`` BBODY predicate failures.

    Haskell: Validation.hs:231-245. ``failures`` holds Conway BBODY predicate
    failures (``ConwayBbodyPredFailure``, m7.4.22) in interpreter order.
    """

    failures: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("BlockTransitionError holds a NonEmpty list")

    def to_cbor(self) -> bytes:
        """CBOR of the ``NonEmpty`` failure list (as consensus encodes ``ShelleyLedgerError``)."""
        raise NotImplementedError("BlockTransitionError.to_cbor lands in m7.4.22")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise NotImplementedError("BlockTransitionError.from_cbor lands in m7.4.22")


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
    """``pparamsToChainChecksPParams`` (Chain.hs:40-49): from the current ``ConwayPParams``."""
    raise NotImplementedError("pparams_to_chain_checks_pparams lands in m7.4.22")


def chain_checks(
    max_major_pv: int, cc: ChainChecksPParams, header_size: int, body_size: int
) -> ChainPredicateFailure | None:
    """``chainChecks``: first failing check or ``None`` (Chain.hs:65-81).

    Checks in Haskell's order: major PV of ``cc`` ≤ ``max_major_pv``; header
    size ≤ ``ccMaxBHSize``; body size ≤ ``ccMaxBBSize``. ``header_size`` and
    ``body_size`` are the block's ``blockHeaderSizeBlockHeaderG`` and
    ``blockBodySizeBlockHeaderL`` (the header-declared body size).
    """
    raise NotImplementedError("chain_checks lands in m7.4.22")


def apply_tick(
    events_policy: EventPolicy, globals_: Globals, nes: Any, slot: int
) -> tuple[Any, tuple[Any, ...]]:
    """``applyTick``: TICK under ``ValidateNone``; returns ``(nes', events)`` (Validation.hs:55-86).

    ``ApplySTSOpts {asoAssertions = globalAssertionPolicy, asoValidation =
    ValidateNone, asoEvents = eventsPolicy}`` and ``applySTSOptsResult @(EraRule
    "TICK" era)`` with ``globals_`` as the reader; the result's state and events
    (none under ``EVENT_POLICY_DISCARD``). TICK is
    ``eras.shelley.rules.tick.TICK`` (Conway's ``EraRule "TICK"`` is Shelley's, with
    Conway's NEWEPOCH). Raises ``NotImplementedError("m7.4.15b-rupd-pulser")`` inside
    the reward-update window, where RUPD would start or step the reward pulser.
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


def apply_block(
    events_policy: EventPolicy,
    policy: ValidationPolicy,
    globals_: Globals,
    nes: Any,
    block: Any,
) -> tuple[Any, tuple[Any, ...], tuple[Any, ...]]:
    """``applyBlock``: BBODY; returns ``(nes', failures, events)`` (Validation.hs:88-141)."""
    raise NotImplementedError("apply_block lands in m7.4.22")


def apply_block_either(
    events_policy: EventPolicy,
    policy: ValidationPolicy,
    globals_: Globals,
    nes: Any,
    block: Any,
) -> tuple[Any, tuple[Any, ...]] | BlockTransitionError:
    """``applyBlockEither``: ``(nes', events)`` or :class:`BlockTransitionError` (Validation.hs:143-157)."""
    raise NotImplementedError("apply_block_either lands in m7.4.22")


def apply_block_either_no_events(
    policy: ValidationPolicy, globals_: Globals, nes: Any, block: Any
) -> Any | BlockTransitionError:
    """``applyBlockEitherNoEvents`` (Validation.hs:159-167)."""
    raise NotImplementedError("apply_block_either_no_events lands in m7.4.22")


def apply_block_no_validation(globals_: Globals, nes: Any, block: Any) -> Any:
    """``applyBlockNoValidaton`` (sic): BBODY under ``ValidateNone`` (Validation.hs:169-184)."""
    raise NotImplementedError("apply_block_no_validation lands in m7.4.22")
