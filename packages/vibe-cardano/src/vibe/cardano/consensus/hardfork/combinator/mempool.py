"""Hard fork dispatch of the mempool: apply a transaction in its own era, ``WrongEra``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Mempool``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Mempool.hs): ``HardForkApplyTxErr``
(:56-61), ``hardForkApplyTxErrToEither`` (:65-69), the ``LedgerSupportsMempool
(HardForkBlock xs)`` instance (:120-305; ``applyTx = applyHelper`` :127,
``reapplyTxs`` from :132) and ``applyHelper`` (:477-557), which matches the
transaction's era against the ticked ledger's and raises
``HardForkApplyTxErrWrongEra`` on a mismatch.

On the wire (LocalTxSubmission ``MsgRejectTx``) a wrong-era rejection is the
``ApplyTxErr_WrongEra*`` goldens; plan module 3.13 reproduces them, plan
module 8.10 sends them.

The mempool-facing ``LedgerSupportsMempool`` Protocol itself is the S8b
contract (``vibe.cardano.consensus.ledger.supports_mempool``); this module is
the hard fork instance's era dispatch.

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.13
(m7.3.13-hfc-apply-ext-ledger). The tx path goes live only through plan
module 8.9 at checkpoint C2 (§4.4).
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
from vibe.cardano.consensus.hardfork.combinator.state import HardForkLedgerConfig

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Mempool"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type MismatchEraInfo = Any  # vibe.cardano.consensus.ledger.query.MismatchEraInfo (m7.8.0a)
type GenTx = Any  # vibe.cardano.serialization.gentx.GenTx (m7.1.0)
type ValidatedGenTx = Any  # Validated (GenTx blk) (m7.8.0b supports_mempool)
type WhetherToIntervene = Any  # vibe.cardano.consensus.ledger.supports_mempool (m7.8.0b)

__all__ = [
    "HardForkApplyTxErr",
    "HardForkApplyTxErrFromEra",
    "HardForkApplyTxErrWrongEra",
    "apply_tx",
    "hard_fork_apply_tx_err_to_either",
]


class HardForkApplyTxErr(Exception):
    """``ApplyTxErr`` of the hard fork block.

    Haskell: ``data HardForkApplyTxErr xs = HardForkApplyTxErrFromEra
    !(OneEraApplyTxErr xs) | HardForkApplyTxErrWrongEra !(MismatchEraInfo xs)``
    (Mempool.hs:56-61).
    """


class HardForkApplyTxErrFromEra(HardForkApplyTxErr):
    """The era's ledger rejected the transaction; ``error`` is that era's ``ApplyTxError``.

    Haskell: ``HardForkApplyTxErrFromEra !(OneEraApplyTxErr xs)`` (Mempool.hs:57-58).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkApplyTxErrFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error


class HardForkApplyTxErrWrongEra(HardForkApplyTxErr):
    """The transaction is from a different era than the ledger.

    Haskell: ``HardForkApplyTxErrWrongEra !(MismatchEraInfo xs)`` (Mempool.hs:59-60).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkApplyTxErrWrongEra {mismatch!r}")
        self.mismatch = mismatch


def hard_fork_apply_tx_err_to_either(
    err: HardForkApplyTxErr,
) -> tuple[MismatchEraInfo | None, tuple[CardanoEra, object] | None]:
    """``hardForkApplyTxErrToEither``: ``(mismatch, None)`` or ``(None, (era, error))``.

    Haskell: ``hardForkApplyTxErrToEither`` (Mempool.hs:65-69).
    """
    if isinstance(err, HardForkApplyTxErrWrongEra):
        return err.mismatch, None
    if isinstance(err, HardForkApplyTxErrFromEra):
        return None, (err.era, err.error)
    raise TypeError(f"not a HardForkApplyTxErr constructor: {err!r}")


def apply_tx(
    cfg: HardForkLedgerConfig,
    wti: WhetherToIntervene,
    slot: int,
    tx: GenTx,
    st: TickedHardForkLedgerState,
) -> tuple[TickedHardForkLedgerState, ValidatedGenTx]:
    """``applyTx`` for the hard fork block: apply ``tx`` with its era's ledger rules.

    Raises :class:`HardForkApplyTxErrWrongEra` when the transaction's era
    differs from the ticked ledger's current era, and
    :class:`HardForkApplyTxErrFromEra` when the era's rules reject it.

    Haskell: ``applyTx = applyHelper`` (Mempool.hs:127, 477-557).
    """
    raise NotImplementedError("apply_tx lands in m7.3.13-hfc-apply-ext-ledger")
