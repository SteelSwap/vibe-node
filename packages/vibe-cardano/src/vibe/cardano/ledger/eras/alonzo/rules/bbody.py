"""Alonzo's BBODY transition: body checks, LEDGERS, the block's execution units, issuer counts.

Conway's BBODY runs its own prelude and then this transition
(``Alonzo.bbodyTransition env state block``,
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Bbody.hs:281-286),
so this module is on Conway's path; the Alonzo era's own STS instance (with the
TPraos signal) is not ported, as only Conway is in scope (plan §2.4).

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Alonzo.Rules.Bbody``
(vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Bbody.hs,
``A`` below): ``AlonzoBbodyPredFailure`` A:65-68 with its ``EncCBOR`` A:138-143,
``AlonzoBbodyEvent`` A:72-74, ``validateExUnits`` A:155-175, ``bbodyTransition``
A:177-217, ``Embed`` A:251-261.

The transition, in Haskell's order (each check accumulates; none stops the rule):

1. ``Shelley.validateBlockBodySize`` and ``Shelley.validateBlockBodyHash``;
2. ``slotToEpochBoundary`` of the header's slot;
3. ``trans @LEDGERS`` over the block's transactions (the LEDGERS rule is the era's,
   injected; see :mod:`vibe.cardano.ledger.eras.shelley.rules.ledgers`);
4. ``validateExUnits``: the sum of the transactions' ``getTotalExUnits`` is at most
   ``ppMaxBlockExUnits``, component-wise (``pointWiseExUnits (<=)``);
5. the new state: LEDGERS' ledger state and ``incrBlocks``.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder, enc_cbor
from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits, point_wise_ex_units
from vibe.cardano.ledger.small_steps import STS, TRC, Rule

__all__ = [
    "AlonzoBbodyEvent",
    "AlonzoBbodyPredFailure",
    "BbodyEraView",
    "ShelleyInAlonzoBbodyPredFailure",
    "ShelleyInAlonzoEvent",
    "TooManyExUnits",
    "bbody_transition",
    "validate_ex_units",
]


@dataclass(frozen=True, slots=True)
class ShelleyInAlonzoBbodyPredFailure:
    """``ShelleyInAlonzoBbodyPredFailure (Shelley.ShelleyBbodyPredFailure era)``: tag 0, ``[0, failure]``."""

    TAG: ClassVar[int] = 0
    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        enc_cbor(e, self.failure)


@dataclass(frozen=True, slots=True)
class TooManyExUnits:
    """``TooManyExUnits (Mismatch RelLTEQ OrdExUnits)``: tag 1, ``[1, [supplied, expected]]``.

    Alonzo writes the mismatch as a record (``To m``: ``Mismatch``'s ``EncCBOR`` is
    ``Rec Mismatch``, a 2-element list), unlike Conway's ``ToGroup``.
    """

    TAG: ClassVar[int] = 1
    mismatch: Mismatch[OrdExUnits]

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        e.encode_list_len(2)
        self.mismatch.supplied.enc_cbor(e)
        self.mismatch.expected.enc_cbor(e)


#: ``data AlonzoBbodyPredFailure era`` (A:65-68), constructors in Haskell order.
AlonzoBbodyPredFailure = ShelleyInAlonzoBbodyPredFailure | TooManyExUnits


@dataclass(frozen=True, slots=True)
class ShelleyInAlonzoEvent:
    """``newtype AlonzoBbodyEvent era = ShelleyInAlonzoEvent (Shelley.ShelleyBbodyEvent era)`` (A:72-74)."""

    event: Any


AlonzoBbodyEvent = ShelleyInAlonzoEvent

#: ``injectFailure :: AlonzoBbodyPredFailure era -> PredicateFailure (EraRule "BBODY" era)``.
Inject = Callable[[Any], Any]


def validate_ex_units(
    r: Rule,
    txs: Sequence[Any],
    get_total_ex_units: Callable[[Any], ExUnits],
    pp_max: ExUnits,
    inject: Inject,
) -> None:
    """``pointWiseExUnits (<=) txTotal ppMax ?! injectFailure (TooManyExUnits …)``.

    ``txTotal = foldMap getTotalExUnits txs``, with ``get_total_ex_units`` the era's
    (:func:`vibe.cardano.ledger.eras.alonzo.tx.get_total_ex_units` over the witness
    set). Both memory and steps must be within the limit. The total is computed only
    when the predicate is checked (never under ``ValidateNone``), as Haskell's lazy
    ``txTotal`` is.

    Haskell: ``validateExUnits`` (A:155-175).
    """

    def failures() -> Iterator[Any]:
        tx_total = ExUnits(0, 0)
        for tx in txs:
            tx_total = tx_total + get_total_ex_units(tx)
        if not point_wise_ex_units(lambda a, b: a <= b, tx_total, pp_max):
            yield inject(TooManyExUnits(Mismatch(OrdExUnits(tx_total), OrdExUnits(pp_max))))

    r.validate(failures())  # type: ignore[arg-type]


@dataclass(frozen=True, slots=True)
class BbodyEraView:
    """What Alonzo's ``bbodyTransition`` reads through the era's classes.

    Attributes:
        ledgers: ``EraRule "LEDGERS" era`` (the embedded rule).
        inject_shelley: ``injectFailure`` of ``ShelleyBbodyPredFailure``.
        inject_alonzo: ``injectFailure`` of ``AlonzoBbodyPredFailure``.
        prot_ver: ``ppProtocolVersionL``.
        max_block_ex_units: ``ppMaxBlockExUnitsL``.
        d: ``ppDG`` (``minBound`` from Babbage).
        total_ex_units: ``getTotalExUnits`` of one transaction.
    """

    ledgers: type[STS]
    inject_shelley: Inject
    inject_alonzo: Inject
    prot_ver: Callable[[Any], Any]
    max_block_ex_units: Callable[[Any], ExUnits]
    d: Callable[[Any], Fraction]
    total_ex_units: Callable[[Any], ExUnits]


def bbody_transition(
    r: Rule, era: BbodyEraView, env: Any, state: Any, block: Any, txs: Any
) -> Any:
    """``bbodyTransition (BbodyEnv pp account) (BbodyState ls blocksMade) block`` (A:177-217).

    ``txs`` is ``blockBody ^. txSeqBlockBodyL``, the block's typed transactions
    (the caller decodes them once; Haskell reads the same lazy field each time).
    Returns the new ``ShelleyBbodyState``.
    """
    from vibe.cardano.ledger.core.slot import slot_to_epoch_boundary
    from vibe.cardano.ledger.eras.block import slot_no_block_header
    from vibe.cardano.ledger.eras.shelley.block_body import incr_blocks
    from vibe.cardano.ledger.eras.shelley.rules.bbody import (
        BbodyState,
        validate_block_body_hash,
        validate_block_body_size,
    )
    from vibe.cardano.ledger.eras.shelley.rules.ledgers import ShelleyLedgersEnv

    pp, account = env.bbody_pp, env.bbody_account
    validate_block_body_size(r, block, era.prot_ver(pp), era.inject_shelley)
    validate_block_body_hash(r, block, era.inject_shelley)
    bh_slot = slot_no_block_header(block)
    first_slot, cur_epoch = r.lift_sts(lambda g: slot_to_epoch_boundary(g, bh_slot))
    ls = r.trans(
        era.ledgers,
        TRC(ShelleyLedgersEnv(bh_slot, cur_epoch, pp, account), state.ls, tuple(txs)),
    )
    validate_ex_units(r, txs, era.total_ex_units, era.max_block_ex_units(pp), era.inject_alonzo)
    return BbodyState(ls, incr_blocks(block, first_slot, era.d(pp), state.blocks_made))
