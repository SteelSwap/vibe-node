"""The LEDGERS rule: a block's transactions, each applied to the state the previous one left.

Conway uses Shelley's LEDGERS unchanged (``type instance EraRule "LEDGERS" ConwayEra =
Shelley.LEDGERS ConwayEra``; the failure is ``ShelleyLedgersPredFailure ConwayEra``,
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Ledgers.hs).

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Shelley.Rules.Ledgers``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Ledgers.hs,
``L`` below): ``ShelleyLedgersEnv`` L:70-76, ``ShelleyLedgersPredFailure`` L:93-95 with
its ``EncCBOR`` L:166-172, ``ShelleyLedgersEvent`` L:126-128, the ``STS`` instance
L:182-201, ``ledgersTransition`` L:203-221, ``Embed LEDGER LEDGERS`` L:223-232.

The fold (:func:`ledgers_transition`) is a ``foldM`` over ``zip [minBound ..] txs``:
transaction ``ix`` is applied by the LEDGER rule to the ledger state that transaction
``ix - 1`` produced, its ``StAnnTx`` annotated against that state's UTxO (``mkStAnnTx
ei sysStart pp utxo mempty tx``). A LEDGER failure does not stop the fold: every
transaction runs, and the failures of all of them are returned (``trans``
accumulates, small-steps Extended.hs:721-731), each wrapped in :class:`LedgerFailure`.
``TxIx`` is a ``Word16``, so ``zip`` stops at transaction 65536 as Haskell's does.

The LEDGER rule and ``mkStAnnTx`` (``class ApplyTx``,
vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Mempool.hs:183-190)
are injected (:func:`make_ledgers`). Conway's are M7.4.21's,
:func:`vibe.cardano.ledger.eras.conway.rules.ledger.conway_ledgers`. The default
:class:`LEDGERS` still uses :class:`LedgerSeam`, which raises ``NotImplementedError``
naming :data:`LEDGER_OWNER` as soon as a block has a transaction: making Conway's the
default for block application is the Shelley ledger glue's (m7.4.25). A block without transactions needs neither and leaves the
state unchanged, as in Haskell.

Nothing on the live path calls this rule before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder, enc_cbor
from vibe.cardano.ledger.core.base_types import TxIx
from vibe.cardano.ledger.small_steps import STS, TRC, Rule

__all__ = [
    "LEDGERS",
    "LedgerEvent",
    "LedgerFailure",
    "LedgerSeam",
    "MkStAnnTx",
    "ShelleyLedgersEnv",
    "ShelleyLedgersPredFailure",
    "ledgers_transition",
    "make_ledgers",
    "seam_mk_st_ann_tx",
]

#: Who replaces the seam: m7.4.25 injects ``conway_ledgers()`` (M7.4.21's LEDGER and
#: ``mkStAnnTx``) where blocks are applied.
LEDGER_OWNER = "m7.4.25 (inject conway_ledgers(), M7.4.21)"

#: ``TxIx`` is a ``Word16``: ``zip [minBound ..]`` stops after 2^16 transactions.
_TX_IX_COUNT = 2**16

#: ``mempty :: StAnnTxCache era`` (``Map ScriptHash (SupportedPlutusRunnable era)``,
#: Alonzo/TxAuxData.hs:345).
EMPTY_ST_ANN_TX_CACHE: Mapping[Any, Any] = MappingProxyType({})

#: ``mkStAnnTx :: EpochInfo (Either Text) -> SystemStart -> PParams era -> UTxO era ->
#: StAnnTxCache era -> Tx TopTx era -> StAnnTx TopTx era`` (Mempool.hs:183-190).
MkStAnnTx = Callable[[Any, Any, Any, Any, Mapping[Any, Any], Any], Any]


@dataclass(frozen=True, slots=True)
class ShelleyLedgersEnv:
    """``data ShelleyLedgersEnv era = LedgersEnv`` (L:70-76).

    Attributes:
        ledgers_slot_no: ``ledgersSlotNo``, the block's slot.
        ledgers_epoch_no: ``ledgersEpochNo``, the block's epoch.
        ledgers_pp: ``ledgersPp``, the protocol parameters in force (``ConwayPParams``).
        ledgers_account: ``ledgersAccount``, the ``ChainAccountState``.
    """

    ledgers_slot_no: int
    ledgers_epoch_no: int
    ledgers_pp: Any
    ledgers_account: Any


@dataclass(frozen=True, slots=True)
class LedgerFailure:
    """``newtype ShelleyLedgersPredFailure era = LedgerFailure (PredicateFailure (EraRule "LEDGER" era))``.

    Haskell: L:93-95. CBOR is the LEDGER failure's own (``encCBOR (LedgerFailure e) =
    encCBOR e``, L:166-172): the newtype adds nothing on the wire.
    """

    failure: Any

    def enc_cbor(self, e: Encoder) -> None:
        enc_cbor(e, self.failure)


#: ``ShelleyLedgersPredFailure era``: one constructor.
ShelleyLedgersPredFailure = LedgerFailure


@dataclass(frozen=True, slots=True)
class LedgerEvent:
    """``newtype ShelleyLedgersEvent era = LedgerEvent (Event (EraRule "LEDGER" era))`` (L:126-128)."""

    event: Any


def seam_mk_st_ann_tx(
    epoch_info: Any, system_start: Any, pp: Any, utxo: Any, cache: Mapping[Any, Any], tx: Any
) -> Any:
    """The ``mkStAnnTx`` seam: raises; Conway's ``mkAlonzoStAnnTx`` is
    ``conway_mk_st_ann_tx`` (M7.4.21), injected by :data:`LEDGER_OWNER`.
    """
    raise NotImplementedError(f"{LEDGER_OWNER}: mkStAnnTx (Conway's mkAlonzoStAnnTx)")


class LedgerSeam(STS):
    """The LEDGER seam: the rule LEDGERS embeds until Conway's LEDGER (M7.4.21) is
    injected by :data:`LEDGER_OWNER`.

    It never runs for a block without transactions; for any transaction it raises
    ``NotImplementedError`` instead of returning a verdict Haskell might not give.
    """

    name = "LEDGER"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        def seam(_r: Rule) -> Any:
            raise NotImplementedError(f"{LEDGER_OWNER}: the Conway LEDGER rule")

        return (seam,)


def ledgers_transition(r: Rule, sts: type[LEDGERS]) -> Any:
    """``ledgersTransition`` (L:203-221): fold LEDGER over the transactions, in order.

    For each ``(ix, tx)`` of ``zip [minBound ..] txs``: annotate ``tx`` against the
    current state's UTxO, then ``trans @LEDGER (TRC (LedgerEnv slot (Just epochNo) ix
    pp account, curLedgerState, stAnnTx))``. The state the last transaction leaves is
    the result. ``sts`` is the era's LEDGERS (Haskell's ``era`` type argument): it
    names the embedded LEDGER rule and ``mkStAnnTx``.
    """
    from vibe.cardano.ledger.api.mempool import LedgerEnv

    ctx = r.judgment_context()
    env: ShelleyLedgersEnv = ctx.env
    ei = r.lift_sts(lambda g: g.epoch_info)
    sys_start = r.lift_sts(lambda g: g.system_start)
    state = ctx.state
    for ix, tx in zip(range(_TX_IX_COUNT), ctx.signal, strict=False):
        utxo = state.ls_utxo_state.utxos_utxo
        st_ann_tx = sts.mk_st_ann_tx(
            ei, sys_start, env.ledgers_pp, utxo, EMPTY_ST_ANN_TX_CACHE, tx
        )
        ledger_env = LedgerEnv(
            ledger_slot_no=env.ledgers_slot_no,
            ledger_epoch_no=env.ledgers_epoch_no,
            ledger_ix=TxIx(ix),
            ledger_pp=env.ledgers_pp,
            ledger_account=env.ledgers_account,
        )
        state = r.trans(sts.ledger, TRC(ledger_env, state, st_ann_tx))
    return state


class LEDGERS(STS):
    """``instance STS (LEDGERS era)`` (L:182-201).

    Environment :class:`ShelleyLedgersEnv`; state ``LedgerState``; signal ``Seq (Tx
    TopTx era)`` (a sequence of the era's transactions); ``PredicateFailure``
    :class:`LedgerFailure`; ``Event`` :class:`LedgerEvent`; ``BaseM`` ``ShelleyBase``
    (``Globals``: ``epochInfo`` and ``systemStart`` are read).

    ``ledger`` (the embedded LEDGER rule) and ``mk_st_ann_tx`` are the era's; this
    default holds the seams. ``Embed LEDGER LEDGERS`` is :meth:`wrap_failed` and
    :meth:`wrap_event` (L:223-232).
    """

    name = "LEDGERS"
    ledger: ClassVar[type[STS]] = LedgerSeam
    mk_st_ann_tx: ClassVar[MkStAnnTx] = staticmethod(seam_mk_st_ann_tx)  # type: ignore[assignment]

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [ledgersTransition]``."""
        return (lambda r: ledgers_transition(r, cls),)

    @classmethod
    def wrap_failed(cls, sub: type[STS], failure: Any) -> Any:
        """``wrapFailed = LedgerFailure``."""
        if sub is cls.ledger:
            return LedgerFailure(failure)
        return super().wrap_failed(sub, failure)

    @classmethod
    def wrap_event(cls, sub: type[STS], event: Any) -> Any:
        """``wrapEvent = LedgerEvent``."""
        if sub is cls.ledger:
            return LedgerEvent(event)
        return super().wrap_event(sub, event)


def make_ledgers(ledger: type[STS], mk_st_ann_tx: MkStAnnTx) -> type[LEDGERS]:
    """The LEDGERS rule over the era's LEDGER rule and ``mkStAnnTx`` (Conway's:
    ``conway_ledgers()``, M7.4.21).
    """
    return type(
        "LEDGERS",
        (LEDGERS,),
        {"ledger": ledger, "mk_st_ann_tx": staticmethod(mk_st_ann_tx)},
    )
