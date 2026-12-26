"""The LedgerDB's ``ApplyBlock`` dictionary for the Cardano ``ExtLedgerState``, and its tables.

The V2 LedgerDB is generic over the ledger: it takes ``GetTip``,
``GetBlockKeySets``, ``tickThenApply``/``tickThenReapply`` and ``LedgerErr`` as
one :class:`~vibe.cardano.storage.ledger_db.forker.ApplyBlock` object. This
module is that object for ``ExtLedgerState (HardForkBlock (CardanoEras c))``,
over the tick and apply of :mod:`vibe.cardano.consensus.ledger.extended`
(plan module 3.13b), plus the two table class instances of the hard fork
ledger the backends need: ``CanUpgradeLedgerTables`` (the in-memory backend's
``duplicateWithDiffs``) and the Cardano ``IndexedMemPack`` of ``TxOut`` (the
on-disk backend's read-era decode).

Haskell (``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``
unless stated):

* ``Ledger/Extended.hs`` — ``GetTip (ExtLedgerState blk)`` (:164-165), the
  ``ApplyBlock ExtLedgerState blk`` instance (:371-405), ``HasLedgerTables
  ExtLedgerState`` (:528-545), ``CanUpgradeLedgerTables ExtLedgerState``
  (:565-568);
* ``Ledger/Abstract.hs`` — ``ApplyBlock`` (:87-144), ``GetBlockKeySets``
  (:146-149), ``tickThenApplyLedgerResult`` (:202-221),
  ``tickThenReapplyLedgerResult`` (:223-242), ``tickThenApply`` and
  ``tickThenReapply`` (:244-262);
* ``Ledger/Tables/Utils.hs`` — ``prependDiffs`` (:129-150),
  ``applyDiffForKeys`` (:181-205), ``calculateDifference`` (:211-240);
* ``HardFork/Combinator/State.hs`` — ``getTip`` (:62-81);
* ``HardFork/Combinator/Ledger.hs`` — ``GetTip (LedgerState (HardForkBlock
  xs))`` (:136-140), ``GetBlockKeySets (HardForkBlock xs)`` (:286-296),
  ``CanUpgradeLedgerTables LedgerState (HardForkBlock xs)`` (:1254-1262) and
  ``extendTables`` (:1264-1286);
* ouroboros-consensus-cardano ``Cardano/Ledger.hs`` — ``CardanoTxOut``,
  ``ejectHardForkTxOut`` (:103-160) and ``IndexedMemPack LedgerState
  (HardForkBlock (CardanoEras c)) (CardanoTxOut c)`` (:162-185);
* ouroboros-consensus-cardano ``Shelley/Ledger/Ledger.hs`` — ``GetTip``
  (``shelleyTipToPoint``, :264-270, :507), ``getBlockKeySets =
  neededTxInsForBlock`` (:619-628), ``applyHelper``'s ``calculateDifference``
  (:661-722), ``upgradeTables _ _ = id`` (:871); ``Byron/Ledger/Ledger.hs``
  ``getBlockKeySets _ = emptyLedgerTables`` (:239-240), ``upgradeTables _ _ =
  id`` (:579).

Two deliberate differences (gap entries in ``docs/specs/gaps/storage.md``):

* **The block's table difference is taken here.** Haskell's Shelley
  ``applyHelper`` returns its state with ``DiffMK`` tables
  (``trackingToDiffs . calculateDifference stBefore . unstowLedgerTables``).
  vibe's era ledger (plan module 4.25) returns the values after the block,
  and this dictionary takes ``Diff.diff`` of the values it handed in and
  those, which is the same map.
* **Values carry no era.** A Haskell ``CardanoTxOut`` is tagged with its era
  and ``extendTables`` re-tags every value at an era change; vibe's
  ``CompactTxOut`` is the MemPack bytes alone, which every era's
  ``upgradeTxOut`` keeps (:mod:`vibe.cardano.ledger.core.translation`), so the
  upgrade is the identity on values, and the era a value is read in is the
  reading state's (:func:`indexed_unpack_tx_out`).

Built by plan module 6.3b (m7.6.3b-ledgerdb-extledger).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import replace
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.ledger import extended as ext
from vibe.cardano.consensus.ledger.extended import (
    ComputeLedgerEvents,
    ExtLedgerCfg,
    ExtLedgerState,
    ExtValidationError,
)
from vibe.cardano.ledger.core.tx_in import TxIn
from vibe.cardano.network.block import ORIGIN, Point, PointOrOrigin
from vibe.cardano.storage.ledger_db.api import Diff
from vibe.cardano.storage.ledger_db.diff import apply_diff_for_keys, diff, diff_append

__all__ = [
    "ExtLedgerApplyBlock",
    "ext_get_tip",
    "get_block_key_sets",
    "hard_fork_get_tip",
    "indexed_pack_tx_out",
    "indexed_unpack_tx_out",
    "iter_values",
    "upgrade_tables",
]


# ---------------------------------------------------------------------------
# GetTip
# ---------------------------------------------------------------------------


def _era_state_tip(st: Any) -> PointOrOrigin:
    """``getTip`` of one era's ledger state.

    A Shelley-based state: ``shelleyTipToPoint`` (``GenesisPoint`` without a
    tip). Byron: ``byronLedgerTipPoint`` (``GenesisPoint`` before the first block).
    """
    if hasattr(st, "shelley_ledger_tip"):
        tip = st.shelley_ledger_tip
        return ORIGIN if tip is None else Point(tip.shelley_tip_slot_no, tip.shelley_tip_hash)
    tip_point = getattr(st, "ledger_tip_point", None)
    if tip_point is None:
        raise TypeError(f"getTip: not an era ledger state: {type(st).__name__}")
    pt = tip_point()
    return ORIGIN if pt is None else Point(pt[0], pt[1])


def hard_fork_get_tip(ledger: Any) -> PointOrOrigin:
    """``getTip`` of the hard fork ledger state: the tip era's ``getTip``, the hash
    kept as raw bytes (``OneEraHash``).

    Haskell: ``GetTip (LedgerState (HardForkBlock xs))`` (HardFork/Combinator/Ledger.hs:136-140)
    over ``State.getTip`` (HardFork/Combinator/State.hs:62-81).
    """
    return _era_state_tip(ledger.current.current_state)


def ext_get_tip(st: ExtLedgerState[Any]) -> PointOrOrigin:
    """``getTip = castPoint . getTip . ledgerState``.

    Haskell: ``GetTip (ExtLedgerState blk)`` (Ledger/Extended.hs:164-165).
    """
    return hard_fork_get_tip(st.ledger_state)


# ---------------------------------------------------------------------------
# GetBlockKeySets
# ---------------------------------------------------------------------------


def get_block_key_sets(blk: Any) -> frozenset[TxIn]:
    """The inputs a block reads: none for Byron, ``neededTxInsForBlock`` otherwise.

    The HFC dispatches on the block's era (``hcimap``); Byron has no tables.
    A Shelley-based block's keys are its transactions' inputs (spending,
    collateral and reference) minus the outputs created earlier in the same
    block (cardano-ledger ``neededTxInsForBlock``, Block.hs:99-109). A block
    object provides ``needed_tx_ins_for_block()``. A ``HardForkBlock`` (an era
    ``ShelleyBlock`` under ``block``) whose body has no transactions reads no
    keys: ``neededTxInsForBlock`` filters the union of the inputs of an empty
    ``txSeqBlockBodyL``, which is ``Set.empty`` (cardano-ledger
    ``libs/cardano-ledger-core/src/Cardano/Ledger/Block.hs:99-109`` at
    ``8af7a3a9``). A body with transactions, and the raw
    :class:`~vibe.cardano.serialization.cardano_block.CardanoBlock`, need the
    era transaction decoders of plan module 4.25, so they raise naming it.

    Haskell: ``GetBlockKeySets (HardForkBlock xs)`` (HardFork/Combinator/Ledger.hs:286-296);
    Byron ``getBlockKeySets _ = emptyLedgerTables`` (Byron/Ledger/Ledger.hs:239-240);
    Shelley ``getBlockKeySets = ... Core.neededTxInsForBlock . shelleyBlockRaw``
    (Shelley/Ledger/Ledger.hs:620-628).
    """
    if blk.era_index == CardanoEra.BYRON:
        return frozenset()
    needed = getattr(blk, "needed_tx_ins_for_block", None)
    if needed is not None:
        return frozenset(needed())
    if _body_has_no_transactions(blk):
        return frozenset()
    raise NotImplementedError(
        "neededTxInsForBlock of a block body with transactions lands with the era ledgers in "
        "M7.4.25 (m7.4.25-shelley-ledger-glue)"
    )


def _body_has_no_transactions(blk: Any) -> bool:
    """Is ``blk`` a hard fork block whose era block's body has no transactions?

    ``blk.block`` is the era's ``ShelleyBlock`` (``shelleyBlockRaw`` the ledger
    ``Block``); the body is a ``ShelleyBlockBody`` (``sbbTxs``) or an
    ``AlonzoBlockBody`` (``abbTxs``, one body per transaction). Anything else
    (the raw ``CardanoBlock`` envelope) is not known to be empty.
    """
    raw = getattr(getattr(blk, "block", None), "shelley_block_raw", None)
    body = getattr(raw, "block_body", None)
    if body is None:
        return False
    txs = getattr(body, "sbb_txs", None)
    if txs is None:
        txs = getattr(body, "abb_tx_bodies", None)
    return txs is not None and len(txs) == 0


# ---------------------------------------------------------------------------
# HasLedgerTables, on the current era of the telescope
# ---------------------------------------------------------------------------

_TABLES = "shelley_ledger_tables"
_TICKED_TABLES = "ticked_shelley_ledger_tables"


def _with_current(hfs: Any, f: Callable[[Any], Any]) -> Any:
    cur = hfs.current
    return replace(hfs, current=replace(cur, current_state=f(cur.current_state)))


def _with_tables(st: Any, field: str, tables: Any) -> Any:
    """``withLedgerTables`` on one era state; Byron has no tables (``emptyLedgerTables``)."""
    if not hasattr(st, field):
        return st
    return replace(st, **{field: tables})


def _forget_ledger_tables(st: ExtLedgerState[Any]) -> ExtLedgerState[Any]:
    """``forgetLedgerTables``: the state with no tables (``EmptyMK``)."""
    return replace(
        st, ledger_state=_with_current(st.ledger_state, lambda s: _with_tables(s, _TABLES, None))
    )


def iter_values(tables: Any) -> Iterator[tuple[Any, Any]]:
    """The entries of a ``ValuesMK`` table: ``None`` (no tables), a mapping or a ``UTxOTables``."""
    if tables is None:
        return iter(())
    if isinstance(tables, Mapping):
        return iter(tables.items())
    from vibe.cardano.consensus.ledger.tables import iter_tables

    return iter_tables(tables)


# ---------------------------------------------------------------------------
# CanUpgradeLedgerTables
# ---------------------------------------------------------------------------


def _upgrade_tx_out_to(era0: int, era1: int) -> Callable[[Any], Any]:
    """``injectHardForkTxOut era1 . ejectHardForkTxOut era1`` of a value written in ``era0``.

    ``Tails.extendWithTails`` composes one ``translateTxOutWith`` per era step,
    which is ``upgradeTxOut`` for every Shelley-based step
    (``translateLedgerTables*Wrapper``, Cardano/CanHardFork.hs); each keeps the
    compact constructor and its MemPack bytes, so on vibe's ``CompactTxOut``
    the composition is :func:`~vibe.cardano.ledger.core.translation.upgrade_tx_out`
    once per step.
    """
    from vibe.cardano.ledger.core.translation import upgrade_tx_out

    steps = max(era1 - era0, 0)

    def up(v: Any) -> Any:
        for _ in range(steps):
            v = upgrade_tx_out(v)
        return v

    return up


def _era_index(st: Any) -> int:
    """The telescope's tip index of an ``ExtLedgerState``, a hard fork state or a ticked one."""
    st = getattr(st, "ledger_state", st)
    st = getattr(st, "per_era", st)
    return len(st.past)


def upgrade_tables(st0: Any, st1: Any) -> Callable[[Any], Any] | None:
    """``upgradeTables st0 st1``: ``None`` (``orig``) when both are in one era, else the
    per-value map (``extendTables (tip hs1)``) to apply to every table value.

    ``st0`` is the state before the block, ``st1`` the state after it. The
    telescopes mismatch exactly when their tip eras differ (the past eras of
    one chain agree). Each era's own instance is ``upgradeTables _ _ = id``.

    Haskell: ``CanUpgradeLedgerTables ExtLedgerState blk`` (Ledger/Extended.hs:565-568),
    ``CanUpgradeLedgerTables LedgerState (HardForkBlock xs)`` (HardFork/Combinator/Ledger.hs:1254-1262),
    ``extendTables`` (:1264-1286).
    """
    e0, e1 = _era_index(st0), _era_index(st1)
    if e0 == e1:
        return None
    return _upgrade_tx_out_to(e0, e1)


# ---------------------------------------------------------------------------
# IndexedMemPack LedgerState (HardForkBlock (CardanoEras c)) (CardanoTxOut c)
# ---------------------------------------------------------------------------


class ByronTxOutUnpackError(RuntimeError):
    """``error "unpacking a byron txout"``: a table value read with a Byron state.

    Haskell: ``indexedUnpackM`` (ouroboros-consensus-cardano Cardano/Ledger.hs:170-185).
    """


def indexed_unpack_tx_out(state: Any, raw: bytes) -> Any:
    """``indexedUnpackM st``: unpack a table value as the ``TxOut`` of ``state``'s era.

    The era is the telescope's tip (``Telescope.tip idx``); each Shelley-based
    era runs its own ``unpackM`` (``CompactTxOut.from_mempack`` with the era's
    ``TxOutEra``, which rejects what that era's ``unpackM`` rejects); Byron
    raises :class:`ByronTxOutUnpackError`. Dijkstra is outside the repair
    scope (``UnsupportedEra``).

    Haskell: ``IndexedMemPack LedgerState (HardForkBlock (CardanoEras c)) (CardanoTxOut c)``
    (ouroboros-consensus-cardano Cardano/Ledger.hs:162-185).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import era_of_index
    from vibe.cardano.consensus.shelley.ledger import era_codec
    from vibe.cardano.ledger.core.tx_out import CompactTxOut

    era = era_of_index(_era_index(state))
    if era == CardanoEra.BYRON:
        raise ByronTxOutUnpackError("unpacking a byron txout")
    return CompactTxOut.from_mempack(raw, era_codec(era).tx_out_era)


def indexed_pack_tx_out(_state: Any, txout: Any) -> bytes:
    """``indexedPackM _ = eliminateCardanoTxOut (const packM)``: the value's own MemPack bytes.

    Haskell: ouroboros-consensus-cardano Cardano/Ledger.hs:166-167.
    """
    return bytes(txout.mempack())


# ---------------------------------------------------------------------------
# ApplyBlock ExtLedgerState
# ---------------------------------------------------------------------------


class ExtLedgerApplyBlock:
    """``ApplyBlock ExtLedgerState (HardForkBlock (CardanoEras c))`` with ``GetTip`` and
    ``GetBlockKeySets``, closed over the ``ExtLedgerCfg``.

    ``tick_then_apply`` and ``tick_then_reapply`` take the state without its
    tables and ``values``, the forker's read of the block's keys
    (``l blk ValuesMK``), and return the new state without tables and its
    diffs, the tick's prepended (``l blk DiffMK``):

    1. tick with the tables forgotten; the ticked state's tables are the tick's
       diffs (``None`` for none: a Shelley tick has ``emptyLedgerTables``, the
       era translations other than Shelley to Allegra have
       ``noNewTickingDiffs``);
    2. ``applyDiffForKeys values (getBlockKeySets blk) tickDiffs``, upgraded
       to the ticked era if the tick crossed one, as the ticked state's tables;
    3. apply (``applyHelper``: the ledger rules, then ``validateHeader``) or
       reapply, raising :class:`ExtValidationError`;
    4. the block's diffs are ``diff`` of the values handed in and the values
       of the result (``calculateDifference``), and ``prependDiffs`` puts the
       tick's first.

    Haskell: Ledger/Extended.hs:371-405 over Ledger/Abstract.hs:202-262.
    """

    __slots__ = ("ext_ledger_cfg",)

    def __init__(self, cfg: ExtLedgerCfg) -> None:
        self.ext_ledger_cfg = cfg

    def __repr__(self) -> str:
        return "ExtLedgerApplyBlock(...)"

    @property
    def ledger_error(self) -> type[Exception]:
        """``LedgerErr ExtLedgerState blk = ExtValidationError blk`` (Ledger/Extended.hs:371-376)."""
        return ExtValidationError

    def get_tip(self, state: ExtLedgerState[Any]) -> PointOrOrigin:
        """``getTip`` (Ledger/Extended.hs:164-165)."""
        return ext_get_tip(state)

    def get_block_key_sets(self, blk: Any) -> Collection[TxIn]:
        """``getBlockKeySets`` (HardFork/Combinator/Ledger.hs:286-296)."""
        return get_block_key_sets(blk)

    def tick_then_apply(
        self,
        evs: ComputeLedgerEvents,
        blk: Any,
        state: ExtLedgerState[Any],
        values: Mapping[TxIn, Any],
    ) -> tuple[ExtLedgerState[Any], Diff]:
        """``tickThenApply`` (Ledger/Abstract.hs:202-221, 244-252); raises ``ExtValidationError``."""
        return self._tick_then(ext.apply_block, evs, blk, state, values)

    def tick_then_reapply(
        self,
        evs: ComputeLedgerEvents,
        blk: Any,
        state: ExtLedgerState[Any],
        values: Mapping[TxIn, Any],
    ) -> tuple[ExtLedgerState[Any], Diff]:
        """``tickThenReapply`` (Ledger/Abstract.hs:223-242, 254-262)."""
        return self._tick_then(ext.reapply_block, evs, blk, state, values)

    def _tick_then(
        self,
        f: Callable[..., Any],
        evs: ComputeLedgerEvents,
        blk: Any,
        state: ExtLedgerState[Any],
        values: Mapping[TxIn, Any],
    ) -> tuple[ExtLedgerState[Any], Diff]:
        cfg = self.ext_ledger_cfg
        slot = blk.get_header().get_header_fields().slot
        ticked = ext.apply_chain_tick(evs, cfg, slot, _forget_ledger_tables(state)).lr_result
        per_era = ticked.ticked_ledger_state.per_era
        tick_diffs = _tick_diffs(per_era.current.current_state)
        vals = apply_diff_for_keys(values, frozenset(get_block_key_sets(blk)), tick_diffs)
        up = upgrade_tables(state, ticked.ticked_ledger_state)
        if up is not None:
            vals = {k: up(v) for k, v in vals.items()}
        from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables

        injected = InMemoryUTxOTables(vals)
        ticked_ledger = replace(
            ticked.ticked_ledger_state,
            per_era=_with_current(per_era, lambda s: _with_tables(s, _TICKED_TABLES, injected)),
        )
        new = f(evs, cfg, blk, replace(ticked, ticked_ledger_state=ticked_ledger)).lr_result
        block_diffs = _block_diffs(new.ledger_state.current.current_state, injected, vals)
        return _forget_ledger_tables(new), diff_append(tick_diffs, block_diffs)


def _block_diffs(era_state: Any, injected: Any, vals: Mapping[TxIn, Any]) -> dict[TxIn, Any]:
    """``calculateDifference`` of the values handed to the era ledger and its result's.

    Byron has no tables (``emptyLedgerTables``); a Shelley-based result always
    carries its tables (``applyHelper`` returns ``DiffMK`` tables), so ``None``
    there is an era-ledger bug, never "every value spent".
    """
    if not hasattr(era_state, _TABLES):
        return {}
    after = getattr(era_state, _TABLES)
    if after is None:
        raise TypeError("an era ledger's result carries no tables")
    if after is injected:
        return {}
    return diff(vals, dict(iter_values(after)))


def _tick_diffs(ticked_era_state: Any) -> dict[TxIn, Any]:
    """The ticked state's tables: the tick's ``DiffMK`` (``None``: no diffs)."""
    t = getattr(ticked_era_state, _TICKED_TABLES, None)
    if t is None:
        return {}
    if not isinstance(t, Mapping):
        raise TypeError(f"a ticked state's tables are a diff, not {type(t).__name__}")
    return dict(t)
