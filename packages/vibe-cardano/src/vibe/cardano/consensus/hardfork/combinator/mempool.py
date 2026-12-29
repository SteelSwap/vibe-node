"""The hard fork block's ``LedgerSupportsMempool``, ``TxLimits`` and ``HasTxId``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Mempool``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/Combinator/Mempool.hs at 88ae3dbc, ``Mempool.hs``
below):

* ``HardForkApplyTxErr`` (:56-61), ``hardForkApplyTxErrToEither`` (:65-69),
  ``HardForkValidatedGenTx`` (:87-91);
* ``instance LedgerSupportsMempool (HardForkBlock xs)`` (:120-305):
  ``applyTx = applyHelper`` (:127, :477-557), ``reapplyTxs`` (:132-222),
  ``txForgetValidated`` (:224-229), ``getTransactionKeySets`` (:231-240),
  ``prependMempoolDiffs`` (:249-269), ``applyMempoolDiffs`` (:278-294),
  ``mkMempoolApplyTxError`` (:296-305); ``reapplyTx`` is ``error "This method
  is unreachable"`` (:129-130) and is not ported;
* ``instance TxLimits (HardForkBlock xs)`` (:307-465): ``txWireSize``
  (:314-326), ``blockCapacityTxMeasure`` (:328-355), ``txMeasurePhase1``/
  ``txMeasurePhase2`` (:357-435); the Leios members (``txEbMeasure``,
  ``ebCapacityTxMeasure``, ``mempoolEbReservation``) are absent, as in the
  contract (``vibe.cardano.consensus.ledger.supports_mempool``);
* ``instance HasTxId (GenTx (HardForkBlock xs))`` (:567-573).

**matchTx first.** ``applyTx`` and the two tx measures match the transaction
against the ticked ledger with ``matchTx``
(:func:`~vibe.cardano.consensus.hardfork.combinator.inject_txs.match_tx`): a
transaction of another era is decoded again with the ledger era's ``GenTx``
decoder, and only if that fails is it :class:`HardForkApplyTxErrWrongEra`,
before any era code runs. ``reapplyTxs`` re-matches validated transactions
with ``rematchValidatedTxs``
(:func:`~vibe.cardano.consensus.hardfork.combinator.inject_txs.rematch_validated_txs`).

**Per-era instances.** Haskell picks each era's ``LedgerSupportsMempool`` and
``TxLimits`` instance by type (``hcizipWith proxySingle``). Here
:func:`era_ledger_supports_mempool` returns the :class:`EraLedgerSupportsMempool`
of a ``CardanoEras`` index from a table, in the style of
:func:`vibe.cardano.consensus.hardfork.combinator.ledger.era_ledger`. The
table holds m7.8.9b's instances (:func:`_real_era_mempools`, registered on
first use by m7.8.9d): Conway's ``ConwayLedgerSupportsMempool`` at index 6 and
the fail-closed ``PreConwayLedgerSupportsMempool`` of Shelley to Babbage
(indices 1-5; DEFER-LOW, they never give a verdict). Byron is DEFER-LOW
(``ByronBlockNotSupported``); Dijkstra is the upgrade track (``UnsupportedEra``,
VNODE-598). Tests install fakes with :func:`with_era_ledger_supports_mempool`;
no fake reaches a live path.

**Era tags and tables.** A vibe ``GenTx`` carries its ``CardanoEras`` index,
so ``injectNS``/``injectGenTx`` keep the value and only the HFC wrappers
(:class:`HardForkValidatedGenTx`, :class:`HardForkApplyTxErrFromEra`) are
built. The HFC ledger tables are the era's: vibe's table values carry no era
(``docs/specs/gaps/storage.md``, "Values carry no era";
:mod:`vibe.cardano.storage.ledger_db.ext_ledger`), so ``injectLedgerTables``
and ``ejectLedgerTables`` are the identity here.

On the wire (LocalTxSubmission ``MsgRejectTx``) a wrong-era rejection is
``encodeNodeToClient (HardForkApplyTxErr xs) = dispatchEncoderErr .
hardForkApplyTxErrToEither`` (Serialisation/SerialiseNodeToClient.hs:385-388):
the ``Left`` of :func:`hard_fork_apply_tx_err_to_either` through
``encodeEitherMismatch``
(:func:`~vibe.cardano.consensus.hardfork.combinator.state.encode_either_mismatch`),
which gives the ``ApplyTxErr_WrongEra*`` goldens byte for byte.

Plan modules: 3.13a (``WrongEra``), 8.9 part a (``matchTx`` and the two tx
measures), 8.9 part c (m7.8.9c-hfc-ledger-supports-mempool: the per-era table,
``reapplyTxs``, the remaining methods, ``txWireSize`` and ``HasTxId``). The
tx path goes live through plan module 8.9 part d at checkpoint C2 (§4.4).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
    era_name,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.ledger import TickedHardForkLedgerState
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkLedgerConfig,
    HardForkState,
    epoch_info_precomputed_transition_info,
)
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    Invalidated,
    ReapplyTxsResult,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.serialization.gentx import GenTx, GenTxId, encode_gentx_payload, gentx_id

__haskell_api__ = "Ouroboros.Consensus.HardFork.Combinator.Mempool"

# ``HardForkTxMeasurePhase1 (CardanoEras c) = AlonzoMeasure`` and
# ``HardForkTxMeasurePhase2 (CardanoEras c) = RefScriptSize`` (ouroboros-consensus-cardano
# Cardano/CanHardFork.hs:135-136): ``vibe.cardano.consensus.shelley.mempool``'s
# ``AlonzoMeasure``/``RefScriptSize``, which a contract module cannot import, so ``Any``.
type HardForkTxMeasurePhase1 = Any
type HardForkTxMeasurePhase2 = Any

__all__ = [
    "PREPEND_UNALIGNED",
    "EraLedgerSupportsMempool",
    "HardForkApplyTxErr",
    "HardForkApplyTxErrFromEra",
    "HardForkApplyTxErrWrongEra",
    "HardForkLedgerSupportsMempool",
    "HardForkValidatedGenTx",
    "apply_mempool_diffs",
    "apply_tx",
    "block_capacity_tx_measure",
    "era_ledger_supports_mempool",
    "get_transaction_key_sets",
    "hard_fork_apply_tx_err_to_either",
    "mk_mempool_apply_tx_error",
    "prepend_mempool_diffs",
    "reapply_txs",
    "tx_forget_validated",
    "tx_id",
    "tx_measure_phase1",
    "tx_measure_phase2",
    "tx_wire_size",
    "with_era_ledger_supports_mempool",
]

PREPEND_UNALIGNED = (
    "When prepending mempool diffs we used to un-aligned states, this should be impossible!"
)
"""``prependMempoolDiffs``'s ``error`` for two states of different eras (Combinator/Mempool.hs:249-259)."""


class HardForkApplyTxErr(Exception):
    """``ApplyTxErr`` of the hard fork block.

    Haskell: ``data HardForkApplyTxErr xs = HardForkApplyTxErrFromEra
    !(OneEraApplyTxErr xs) | HardForkApplyTxErrWrongEra !(MismatchEraInfo xs)``
    (Mempool.hs:56-61).
    """


class HardForkApplyTxErrFromEra(HardForkApplyTxErr):
    """The era's ledger rejected the transaction; ``error`` is that era's ``ApplyTxError``.

    Haskell: ``HardForkApplyTxErrFromEra !(OneEraApplyTxErr xs)`` (Mempool.hs:57-58),
    built by ``injectApplyTxErr`` (Mempool.hs:603-608).
    """

    def __init__(self, era: CardanoEra, error: object) -> None:
        super().__init__(f"HardForkApplyTxErrFromEra {era.name}: {error!r}")
        self.era = era
        self.error = error

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, HardForkApplyTxErrFromEra):
            return NotImplemented
        return (self.era, self.error) == (other.era, other.error)

    def __hash__(self) -> int:
        return hash((HardForkApplyTxErrFromEra, self.era))


class HardForkApplyTxErrWrongEra(HardForkApplyTxErr):
    """The transaction is from a different era than the ledger.

    Haskell: ``HardForkApplyTxErrWrongEra !(MismatchEraInfo xs)`` (Mempool.hs:59-60).
    """

    def __init__(self, mismatch: MismatchEraInfo) -> None:
        super().__init__(f"HardForkApplyTxErrWrongEra {mismatch!r}")
        self.mismatch = mismatch

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, HardForkApplyTxErrWrongEra):
            return NotImplemented
        return self.mismatch == other.mismatch

    def __hash__(self) -> int:
        return hash((HardForkApplyTxErrWrongEra, self.mismatch))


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


@dataclass(frozen=True, slots=True)
class HardForkValidatedGenTx:
    """``Validated (GenTx (HardForkBlock xs)) = HardForkValidatedGenTx (OneEraValidatedGenTx xs)``.

    ``era_index`` is the ``NS`` position; ``validated`` is the era's
    ``Validated (GenTx blk)`` (for a Shelley-based era m7.8.9b's
    ``ShelleyValidatedTx``, what ``forgeShelleyBlock``'s ``extractTx`` takes).

    Haskell: Mempool.hs:87-91, built by ``injectValidatedGenTx`` (:610-616).
    """

    era_index: int
    validated: Any


# ---------------------------------------------------------------------------
# The per-era instances
# ---------------------------------------------------------------------------


class EraLedgerSupportsMempool(Protocol):
    """One era's ``LedgerSupportsMempool`` and ``TxLimits`` instance, as the HFC dispatch uses it.

    ``cfg`` is the era's *complete* ledger config (``completeLedgerConfig''
    ei`` of its partial one: the local ``cfgs`` of ``reapplyTxs``, ``txMeasurePhase1`` and
    ``applyHelper``, Combinator/Mempool.hs:163, 371, 530). ``st`` is the era's
    ticked ledger state. Errors are raised as
    :class:`~vibe.cardano.consensus.ledger.supports_mempool.ApplyTxErrException`
    carrying the era's ``ApplyTxErr``. ``apply_diffs`` and
    ``forget_ledger_tables`` are the era's ``Ledger.Tables.Utils``
    ``applyDiffs`` and ``forgetLedgerTables``, which the HFC ``reapplyTxs``
    uses on an upgraded batch (``modeApplyCurrent`` on ``ApplyTxs`` and its ``foldApplyTxs``,
    Combinator/Mempool.hs:198-208, 216-222).

    Haskell: ``class LedgerSupportsMempool blk`` and ``class TxLimits blk``
    (Ledger/SupportsMempool.hs:110-253, 371-495); the Shelley-based instances
    are ouroboros-consensus-cardano Shelley/Ledger/Mempool.hs:207-229, 546-914
    (m7.8.9b).
    """

    def apply_tx(
        self, cfg: Any, wti: WhetherToIntervene, slot: int, tx: GenTx, st: Any
    ) -> tuple[Any, Any]: ...

    def reapply_txs(
        self, cfg: Any, slot: int, txs: Sequence[tuple[Any, Any, Any]], st: Any
    ) -> ReapplyTxsResult[Any, Any, Any, Any, Any, Any]: ...

    def tx_forget_validated(self, vtx: Any) -> GenTx: ...

    def get_transaction_key_sets(self, tx: GenTx) -> Any: ...

    def prepend_mempool_diffs(self, st1: Any, st2: Any) -> Any: ...

    def apply_mempool_diffs(self, values: Any, keys: Any, st: Any) -> Any: ...

    def mk_mempool_apply_tx_error(self, st: Any, reason: str) -> Any | None: ...

    def tx_measure_phase1(self, cfg: Any, st: Any, tx: GenTx) -> Any: ...

    def tx_measure_phase2(self, cfg: Any, st: Any, tx: GenTx) -> Any: ...

    def block_capacity_tx_measure(self, cfg: Any, st: Any) -> TxMeasure: ...

    def apply_diffs(self, st_values: Any, st_diffs: Any) -> Any: ...

    def forget_ledger_tables(self, st: Any) -> Any: ...


_ERA_MEMPOOL_OVERRIDES: ContextVar[Mapping[int, EraLedgerSupportsMempool]] = ContextVar(
    "_ERA_MEMPOOL_OVERRIDES", default={}
)
"""Era instances installed by :func:`with_era_ledger_supports_mempool` (tests only), per context."""

_REAL_ERA_MEMPOOLS: dict[int, EraLedgerSupportsMempool] = {}
"""The era instances, keyed by ``CardanoEras`` index: filled on first use by
:func:`_real_era_mempools` (m7.8.9d)."""


def _real_era_mempools() -> Mapping[int, EraLedgerSupportsMempool]:
    """The ``ShelleyBlock`` instances of m7.8.9b, registered on first use (m7.8.9d).

    Index 6 is ``ConwayLedgerSupportsMempool``; indices 1-5 are
    ``PreConwayLedgerSupportsMempool``, which fails closed on every transaction
    (DEFER-LOW, VNODE-573 "Not in scope"). Imported lazily: this is a contract
    module, the instances are an implementation module's.

    Haskell: the ``LedgerSupportsMempool``/``TxLimits`` instances of
    ``ShelleyBlock proto era`` that ``hcizipWith proxySingle`` picks by type
    (Shelley/Ledger/Mempool.hs:207-229, 546-903).
    """
    if not _REAL_ERA_MEMPOOLS:
        from vibe.cardano.consensus.shelley.mempool import (
            CONWAY_LEDGER_SUPPORTS_MEMPOOL,
            PreConwayLedgerSupportsMempool,
        )

        table: dict[int, EraLedgerSupportsMempool] = {
            int(e): PreConwayLedgerSupportsMempool(e)
            for e in CardanoEra
            if CardanoEra.SHELLEY <= e < CardanoEra.CONWAY
        }
        table[int(CardanoEra.CONWAY)] = CONWAY_LEDGER_SUPPORTS_MEMPOOL
        _REAL_ERA_MEMPOOLS.update(table)
    return _REAL_ERA_MEMPOOLS


@contextmanager
def with_era_ledger_supports_mempool(
    instances: Mapping[int, EraLedgerSupportsMempool],
) -> Iterator[None]:
    """Use ``instances`` for their ``CardanoEras`` indices inside the ``with`` block (this context only).

    For tests: fakes reach the HFC dispatch only through here, never through
    a live path. A nested block overrides only the indices it names; a
    ``ContextVar``, so a concurrent task or thread keeps its own dispatch.
    """
    token = _ERA_MEMPOOL_OVERRIDES.set({**_ERA_MEMPOOL_OVERRIDES.get(), **instances})
    try:
        yield
    finally:
        _ERA_MEMPOOL_OVERRIDES.reset(token)


def era_ledger_supports_mempool(era_index: int) -> EraLedgerSupportsMempool:
    """The :class:`EraLedgerSupportsMempool` of ``era_index``: an installed one, else the real one.

    The real ones are m7.8.9b's (:func:`_real_era_mempools`). Byron (0) raises
    ``ByronBlockNotSupported`` (DEFER-LOW) and Dijkstra (7) ``UnsupportedEra``
    (upgrade track, VNODE-598); neither is a verdict.
    """
    found = _ERA_MEMPOOL_OVERRIDES.get().get(era_index) or _real_era_mempools().get(era_index)
    if found is not None:
        return found
    if era_index == CardanoEra.BYRON:
        raise ByronBlockNotSupported("transaction (Byron LedgerSupportsMempool)")
    if era_index == DIJKSTRA_ERA_INDEX:
        raise UnsupportedEra("Dijkstra")
    raise ValueError(f"not a CardanoEras index: {era_index}")


def _complete_ledger_config(
    cfg: HardForkLedgerConfig, era: int, st: TickedHardForkLedgerState
) -> Any:
    """``completeLedgerConfig'' ei pcfg`` of the ledger era (Mempool.hs:162-168, 529-535).

    ``ei = epochInfoPrecomputedTransitionInfo shape transition hardForkState``.
    """
    from vibe.cardano.consensus.hardfork.combinator.basics import complete_ledger_config

    ei = epoch_info_precomputed_transition_info(cfg.shape, st.transition, st.per_era)
    return complete_ledger_config(cfg.per_era[era], ei)


def _with_current(st: TickedHardForkLedgerState, era_state: Any) -> TickedHardForkLedgerState:
    """The ticked state with its current era's state replaced; ``TransitionInfo`` kept."""
    per_era = st.per_era
    return TickedHardForkLedgerState(
        st.transition,
        HardForkState(per_era.past, Current(per_era.current.current_start, era_state)),
    )


# ---------------------------------------------------------------------------
# LedgerSupportsMempool (Mempool.hs:120-305)
# ---------------------------------------------------------------------------


def apply_tx(
    cfg: HardForkLedgerConfig,
    wti: WhetherToIntervene,
    slot: int,
    tx: GenTx,
    st: TickedHardForkLedgerState,
) -> tuple[TickedHardForkLedgerState, HardForkValidatedGenTx]:
    """``applyTx`` for the hard fork block: apply ``tx`` with its era's ledger rules.

    ``matchTx``: a transaction of another era than the ticked ledger's is
    first decoded again as a transaction of the ledger's era; only if that
    fails is it :class:`HardForkApplyTxErrWrongEra`, with the tx's era first
    and the ledger's second, before any era code runs. Otherwise the ledger
    era's own ``applyTx`` runs with its config completed by
    ``epochInfoPrecomputedTransitionInfo``; its ``ApplyTxErr`` becomes
    :class:`HardForkApplyTxErrFromEra` (``injectApplyTxErr``) and its
    validated tx a :class:`HardForkValidatedGenTx` (``injectValidatedGenTx``).
    The bundled ``TransitionInfo`` is kept unchanged, as Haskell's comment
    justifies (the comment in ``applyHelper``, Combinator/Mempool.hs:490-513).

    Haskell: ``applyTx = applyHelper`` (Mempool.hs:127, 477-557).
    """
    from vibe.cardano.consensus.hardfork.combinator.inject_txs import match_tx

    matched = match_tx(tx, st.per_era)
    if isinstance(matched, MismatchEraInfo):
        raise HardForkApplyTxErrWrongEra(matched)
    era = matched.era_index
    lcfg = _complete_ledger_config(cfg, era, st)
    inst = era_ledger_supports_mempool(era)
    try:
        st_era, vtx = inst.apply_tx(lcfg, wti, slot, matched, st.per_era.current.current_state)
    except ApplyTxErrException as e:
        raise HardForkApplyTxErrFromEra(era_of_index(era), e.err) from e
    return _with_current(st, st_era), HardForkValidatedGenTx(era, vtx)


def tx_forget_validated(vtx: HardForkValidatedGenTx) -> GenTx:
    """``txForgetValidated``: the era's ``txForgetValidated`` of the validated tx, as a ``GenTx``.

    Shelley-based: ``txForgetValidated (ShelleyValidatedTx txid vtx) =
    ShelleyTx txid (SL.extractValidatedTx vtx)`` (Shelley/Ledger/Mempool.hs:217).
    A result of another era than ``vtx``'s is an instance bug (``RuntimeError``).

    Haskell: the HFC ``txForgetValidated``, Combinator/Mempool.hs:224-229.
    """
    tx = era_ledger_supports_mempool(vtx.era_index).tx_forget_validated(vtx.validated)
    if tx.era_index != vtx.era_index:
        raise RuntimeError(
            f"txForgetValidated of the {era_name(vtx.era_index)} instance returned a "
            f"{era_name(tx.era_index)} transaction"
        )
    return tx


def reapply_txs(
    cfg: HardForkLedgerConfig,
    slot: int,
    vtxs: Sequence[tuple[HardForkValidatedGenTx, Any, Any]],
    st: TickedHardForkLedgerState,
) -> ReapplyTxsResult[Any, Any, Any, Any, Any, Any]:
    """``reapplyTxs`` of the hard fork block: re-match, then reapply or apply in the ledger's era.

    ``vtxs`` are ``(validated tx, InputTxDiffs, extra)`` (``(tx, tk, df)`` in
    Haskell's names). ``rematchValidatedTxs`` (:func:`rematch_validated_txs`)
    splits them; each untranslatable one is ``Invalidated (txForgetValidated
    x) (HardForkApplyTxErrWrongEra y)``, put first (``reapplyTxs``,
    Combinator/Mempool.hs:144-154). Then, in
    the ledger's era (``modeApplyCurrent``):

    * ``ReapplyTxs`` (all already in the era, Mempool.hs:182-197): the era's
      ``reapplyTxs`` at ``Discard``, each element
      ``(unwrapValidatedGenTx tx, (), (df, tk))``; its invalidated txs get
      ``injectApplyTxErr``, its validated ``(x, (), (z2, z1))`` come back as
      ``(HardForkValidatedGenTx x, z1, z2)``, so ``tk`` and ``df`` are the
      input's; the state is the era's ``resultingState``;
    * ``ApplyTxs`` (all upgraded from another era, Mempool.hs:198-222):
      ``foldApplyTxs``, the era's ``applyTx cfg DoNotIntervene slot`` over the
      batch from the input state, each accepted tx's diffs applied to the
      running state (``applyDiffs accSt accSt'``), a rejected one leaving it
      unchanged; the result state is ``forgetLedgerTables`` of the last.

    ``TransitionInfo`` is kept. Order: rejected first, then the era's
    invalidated, each in input order; validated in input order.

    Haskell: Mempool.hs:132-222.
    """
    from vibe.cardano.consensus.hardfork.combinator.inject_txs import (
        ApplyTxs,
        rematch_validated_txs,
    )

    per_era = st.per_era
    era = len(per_era.past)
    rematched = rematch_validated_txs(per_era, vtxs, tx_forget_validated)
    mismatched = [
        Invalidated(tx_forget_validated(x), HardForkApplyTxErrWrongEra(y))
        for x, y in rematched.rejected
    ]
    to_apply = rematched.txs_to_apply()
    lcfg = _complete_ledger_config(cfg, era, st)
    inst = era_ledger_supports_mempool(era)
    cur = per_era.current.current_state
    era_enum = era_of_index(era)
    if isinstance(to_apply, ApplyTxs):
        invalid, valid, final = [], [], cur
        for a, d, e in to_apply.txs:
            try:
                st_diffs, validated = inst.apply_tx(
                    lcfg, WhetherToIntervene.DO_NOT_INTERVENE, slot, a, final
                )
            except ApplyTxErrException as ex:
                invalid.append(Invalidated(a, HardForkApplyTxErrFromEra(era_enum, ex.err)))
                continue
            valid.append((HardForkValidatedGenTx(era, validated), d, e))
            final = inst.apply_diffs(final, st_diffs)
        resulting = inst.forget_ledger_tables(final)
    else:
        r = inst.reapply_txs(
            lcfg, slot, [(v.validated, (), (df, tk)) for v, tk, df in to_apply.txs], cur
        )
        invalid = [
            Invalidated(x.get_invalidated, HardForkApplyTxErrFromEra(era_enum, x.get_reason))
            for x in r.invalidated_txs
        ]
        valid = [(HardForkValidatedGenTx(era, x), z1, z2) for x, _, (z2, z1) in r.validated_txs]
        resulting = r.resulting_state
    return ReapplyTxsResult(
        tuple(mismatched + invalid), tuple(valid), _with_current(st, resulting)
    )


def get_transaction_key_sets(tx: GenTx) -> Any:
    """``getTransactionKeySets``: the keys of ``tx``'s own era, injected.

    Haskell: Combinator/Mempool.hs:231-240.

    ``injectLedgerTables idx`` is the identity on vibe's tables (module
    docstring). Shelley-based: ``allInputsTxBodyF`` of the body
    (Shelley/Ledger/Mempool.hs:219-223).
    """
    return era_ledger_supports_mempool(tx.era_index).get_transaction_key_sets(tx)


def prepend_mempool_diffs(
    st1: TickedHardForkLedgerState, st2: TickedHardForkLedgerState
) -> TickedHardForkLedgerState:
    """``prependMempoolDiffs``: the era's ``prependMempoolDiffs`` of the two current states.

    ``Tele.alignExtend`` of ``st1`` with ``st2``: the two must be in the same
    era. ``st1`` behind ``st2`` would be extended with ``error
    PREPEND_UNALIGNED`` (``prependMempoolDiffs``, Combinator/Mempool.hs:249-259); ``st1`` ahead of ``st2``
    violates ``alignExtend``'s precondition (sop-extras ``Data.SOP.Telescope``,
    also an ``error``). Both are ``RuntimeError`` here. The result keeps
    ``st2``'s ``TransitionInfo``, past eras and ``currentStart`` (``prependMempoolDiffs``,
    Combinator/Mempool.hs:249-266).

    Haskell: Mempool.hs:249-269.
    """
    p1, p2 = st1.per_era, st2.per_era
    if len(p1.past) < len(p2.past):
        raise RuntimeError(PREPEND_UNALIGNED)
    if len(p1.past) > len(p2.past):
        raise RuntimeError("alignExtend: the first telescope is ahead of the second")
    inst = era_ledger_supports_mempool(len(p2.past))
    merged = inst.prepend_mempool_diffs(p1.current.current_state, p2.current.current_state)
    return _with_current(st2, merged)


def apply_mempool_diffs(
    values: Any, keys: Any, st: TickedHardForkLedgerState
) -> TickedHardForkLedgerState:
    """``applyMempoolDiffs``: the current era's ``applyMempoolDiffs`` on the ejected tables.

    ``ejectLedgerTables idx`` is the identity on vibe's tables (module
    docstring). ``TransitionInfo`` and ``currentStart`` are kept.

    Haskell: Mempool.hs:278-294.
    """
    inst = era_ledger_supports_mempool(len(st.per_era.past))
    return _with_current(
        st, inst.apply_mempool_diffs(values, keys, st.per_era.current.current_state)
    )


def mk_mempool_apply_tx_error(
    st: TickedHardForkLedgerState, reason: str
) -> HardForkApplyTxErrFromEra | None:
    """``mkMempoolApplyTxError``: the current era's error for ``reason``, injected, or ``None``.

    Haskell: ``K $ injectApplyTxErr idx <$> mkMempoolApplyTxError tlst txt``
    (Mempool.hs:296-305).
    """
    era = len(st.per_era.past)
    err = era_ledger_supports_mempool(era).mk_mempool_apply_tx_error(
        st.per_era.current.current_state, reason
    )
    return None if err is None else HardForkApplyTxErrFromEra(era_of_index(era), err)


# ---------------------------------------------------------------------------
# TxLimits (Mempool.hs:307-435)
# ---------------------------------------------------------------------------


def _era_tx_wire_size(tx: GenTx) -> int:
    """The era's ``txWireSize``: ``wrapCBORinCBOROverhead (tx ^. wireSizeTxF)``.

    The same definition in every Shelley-based era and Dijkstra
    (Shelley/Ledger/Mempool.hs:549, 564, 579, 718, 875, 893, 914);
    ``wireSizeTxF`` is the length of ``serialize eraProtVerLow (encCBOR tx)``
    (cardano-ledger-core Core.hs:677-688) and ``wrapCBORinCBOROverhead`` adds
    tag 24 and the byte-string header (Shelley/Ledger/Mempool.hs:531-543), which
    is the length of :func:`~vibe.cardano.serialization.gentx.encode_gentx_payload`.
    Byron (``Byron/Ledger/Mempool.hs:150-157``): the ``MempoolPayload``'s
    recovered bytes plus 2, which is the length of the stored ``[tag, payload]``
    encoding that :func:`~vibe.cardano.serialization.gentx.encode_gentx_payload`
    returns for Byron (m7.8.7d; the one definition since m7.8.9d).
    """
    return len(encode_gentx_payload(tx))


def tx_wire_size(tx: GenTx) -> int:
    """``txWireSize`` of the hard fork block: the era's plus the HFC overhead.

    ``overhead | nsToIndex tx' <= 23 = 2 | otherwise = 3``: the ``NS``
    envelope (a 2-element list and the index), an upper bound when the HFC
    is disabled (Mempool.hs:314-326).
    """
    overhead = 2 if tx.era_index <= 23 else 3
    return _era_tx_wire_size(tx) + overhead


def block_capacity_tx_measure(
    cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState
) -> TxMeasure:
    """``blockCapacityTxMeasure``: the current era's capacity, injected into the Cardano measure.

    ``TxMeasure (hardForkInjTxMeasurePhase1 . injectNS idx $ p1)
    (hardForkInjTxMeasurePhase2 . injectNS idx $ p2)`` of the era's
    ``blockCapacityTxMeasure (completeLedgerConfig' ei pcfg) st``
    (Mempool.hs:328-355).
    """
    from vibe.cardano.consensus.hardfork.cardano.can_hard_fork import (
        hard_fork_inj_tx_measure_phase1,
        hard_fork_inj_tx_measure_phase2,
    )

    era = len(st.per_era.past)
    m = era_ledger_supports_mempool(era).block_capacity_tx_measure(
        _complete_ledger_config(cfg, era, st), st.per_era.current.current_state
    )
    return TxMeasure(
        hard_fork_inj_tx_measure_phase1(era, m.tm_phase1),
        hard_fork_inj_tx_measure_phase2(era, m.tm_phase2),
    )


def _tx_measure(
    phase: int, cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
) -> Any:
    """The shared body of the HFC ``txMeasurePhase1``/``txMeasurePhase2`` (Mempool.hs:357-435)."""
    from vibe.cardano.consensus.hardfork.cardano.can_hard_fork import (
        hard_fork_inj_tx_measure_phase1,
        hard_fork_inj_tx_measure_phase2,
    )
    from vibe.cardano.consensus.hardfork.combinator.inject_txs import match_tx

    matched = match_tx(tx, st.per_era)
    if isinstance(matched, MismatchEraInfo):
        raise HardForkApplyTxErrWrongEra(matched)
    era = matched.era_index
    lcfg = _complete_ledger_config(cfg, era, st)
    inst = era_ledger_supports_mempool(era)
    measure = inst.tx_measure_phase1 if phase == 1 else inst.tx_measure_phase2
    try:
        m = measure(lcfg, st.per_era.current.current_state, matched)
    except ApplyTxErrException as e:
        raise HardForkApplyTxErrFromEra(era_of_index(era), e.err) from e
    inject = hard_fork_inj_tx_measure_phase1 if phase == 1 else hard_fork_inj_tx_measure_phase2
    return inject(era, m)


def tx_measure_phase1(
    cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
) -> HardForkTxMeasurePhase1:
    """``txMeasurePhase1`` of the hard fork block: ``tx`` measured by its matched era.

    ``matchTx`` first: a tx that does not match the ticked ledger's era (and
    does not decode again as one of it) is :class:`HardForkApplyTxErrWrongEra`,
    raised before any era code ("safe b/c the tx will be found invalid",
    ``txMeasurePhase1``, Combinator/Mempool.hs:357-362). Otherwise the matched era's ``txMeasurePhase1`` runs
    with its config completed by ``epochInfoPrecomputedTransitionInfo``; its
    ``ApplyTxErr`` becomes :class:`HardForkApplyTxErrFromEra`, its measure is
    ``hardForkInjTxMeasurePhase1 . injectNS idx`` (an ``AlonzoMeasure``).
    ``st`` has no table values (``EmptyMK``).

    Like :func:`apply_tx`, this raises the ``HardForkApplyTxErr`` itself; the
    Cardano mempool instance of plan module 8.9 part d wraps it in
    ``ApplyTxErrException`` for the generic mempool.

    Haskell: ``txMeasurePhase1`` of ``instance TxLimits (HardForkBlock xs)``
    (Mempool.hs:357-395).
    """
    return _tx_measure(1, cfg, st, tx)


def tx_measure_phase2(
    cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
) -> HardForkTxMeasurePhase2:
    """``txMeasurePhase2`` of the hard fork block (``st`` has ``ValuesMK``).

    The same shape as :func:`tx_measure_phase1`: ``matchTx``, ``WrongEra``
    before any era code (``txMeasurePhase2``, Combinator/Mempool.hs:397-402), the matched era's
    ``txMeasurePhase2``, ``HardForkApplyTxErrFromEra`` for its error, and
    ``hardForkInjTxMeasurePhase2 . injectNS idx`` (a ``RefScriptSize``).

    Haskell: ``txMeasurePhase2`` of ``instance TxLimits (HardForkBlock xs)``
    (Mempool.hs:397-435).
    """
    return _tx_measure(2, cfg, st, tx)


# ---------------------------------------------------------------------------
# HasTxId (Mempool.hs:559-573)
# ---------------------------------------------------------------------------


def tx_id(tx: GenTx) -> GenTxId:
    """``txId`` of the hard fork ``GenTx``: the era's ``txId``, injected.

    ``HardForkGenTxId . OneEraGenTxId . hcmap (WrapGenTxId . txId)``
    (Combinator/Mempool.hs:567-573) over the Shelley-based ``txId (ShelleyTx i _) =
    ShelleyTxId i`` (Shelley/Ledger/Mempool.hs:256), which is
    :func:`~vibe.cardano.serialization.gentx.gentx_id`, which also gives
    Byron's (the payload's constructor kept by Byron's ``txId``,
    Byron/Ledger/Mempool.hs:212-216; m7.8.7d). The node's ``HasTxId`` and ``txWireSize`` are these two
    (:mod:`vibe.cardano.mempool.node_ledger`, m7.8.9d).
    """
    return gentx_id(tx)


# ---------------------------------------------------------------------------
# The instance, as one object
# ---------------------------------------------------------------------------


class HardForkLedgerSupportsMempool:
    """``LedgerSupportsMempool``, ``TxLimits`` and ``HasTxId`` of the hard fork block, as one object.

    Haskell: the ``LedgerSupportsMempool (HardForkBlock xs)``, ``TxLimits (HardForkBlock xs)``
    and ``HasTxId (GenTx (HardForkBlock xs))`` instances (Combinator/Mempool.hs:120-127, 307,
    567-573).

    The methods of the contract Protocols
    (:class:`~vibe.cardano.consensus.ledger.supports_mempool.LedgerSupportsMempool`,
    :class:`~vibe.cardano.consensus.ledger.supports_mempool.TxLimits`,
    :class:`~vibe.cardano.consensus.ledger.supports_mempool.HasTxId`) over the
    module functions. ``apply_tx`` and the two measures raise the
    ``HardForkApplyTxErr`` itself; the mempool adapter of m7.8.9d wraps it.
    """

    def tx_invariant(self, tx: GenTx) -> bool:
        """``txInvariant``: the class default, ``const True`` (Ledger/SupportsMempool.hs:121-123)."""
        return True

    def apply_tx(
        self,
        cfg: HardForkLedgerConfig,
        wti: WhetherToIntervene,
        slot: int,
        tx: GenTx,
        st: TickedHardForkLedgerState,
    ) -> tuple[TickedHardForkLedgerState, HardForkValidatedGenTx]:
        """:func:`apply_tx`."""
        return apply_tx(cfg, wti, slot, tx, st)

    def reapply_txs(
        self,
        cfg: HardForkLedgerConfig,
        slot: int,
        txs: Sequence[tuple[HardForkValidatedGenTx, Any, Any]],
        st: TickedHardForkLedgerState,
    ) -> ReapplyTxsResult[Any, Any, Any, Any, Any, Any]:
        """:func:`reapply_txs`."""
        return reapply_txs(cfg, slot, txs, st)

    def tx_forget_validated(self, vtx: HardForkValidatedGenTx) -> GenTx:
        """:func:`tx_forget_validated`."""
        return tx_forget_validated(vtx)

    def get_transaction_key_sets(self, tx: GenTx) -> Any:
        """:func:`get_transaction_key_sets`."""
        return get_transaction_key_sets(tx)

    def prepend_mempool_diffs(
        self, st1: TickedHardForkLedgerState, st2: TickedHardForkLedgerState
    ) -> TickedHardForkLedgerState:
        """:func:`prepend_mempool_diffs`."""
        return prepend_mempool_diffs(st1, st2)

    def apply_mempool_diffs(
        self, values: Any, keys: Any, st: TickedHardForkLedgerState
    ) -> TickedHardForkLedgerState:
        """:func:`apply_mempool_diffs`."""
        return apply_mempool_diffs(values, keys, st)

    def mk_mempool_apply_tx_error(
        self, st: TickedHardForkLedgerState, reason: str
    ) -> HardForkApplyTxErrFromEra | None:
        """:func:`mk_mempool_apply_tx_error`."""
        return mk_mempool_apply_tx_error(st, reason)

    def tx_wire_size(self, tx: GenTx) -> int:
        """:func:`tx_wire_size`."""
        return tx_wire_size(tx)

    def tx_measure_phase1(
        self, cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
    ) -> HardForkTxMeasurePhase1:
        """:func:`tx_measure_phase1`."""
        return tx_measure_phase1(cfg, st, tx)

    def tx_measure_phase2(
        self, cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState, tx: GenTx
    ) -> HardForkTxMeasurePhase2:
        """:func:`tx_measure_phase2`."""
        return tx_measure_phase2(cfg, st, tx)

    def block_capacity_tx_measure(
        self, cfg: HardForkLedgerConfig, st: TickedHardForkLedgerState
    ) -> TxMeasure:
        """:func:`block_capacity_tx_measure`."""
        return block_capacity_tx_measure(cfg, st)

    def tx_id(self, tx: GenTx) -> GenTxId:
        """:func:`tx_id`."""
        return tx_id(tx)
