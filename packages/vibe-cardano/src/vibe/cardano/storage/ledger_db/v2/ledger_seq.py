"""``LedgerSeq``: the anchored sequence of ``StateRef`` s the V2 LedgerDB keeps.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs,
pin ``release-ouroboros-consensus-5.5.0.0``), over
``Ouroboros.Network.AnchoredSeq``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs).
Line numbers below refer to those files.

A :class:`LedgerSeq` is immutable: an anchor ``StateRef`` (the immutable tip)
and a tuple of newer ``StateRef`` s, oldest first, measured by the tip slot of
each state (``Anchorable (WithOrigin SlotNo) (StateRef m l blk)``,
``LedgerSeq.hs:175-177``; ``Origin`` is measured as ``-1`` so plain integer
comparison keeps ``Origin < NotOrigin s``). It is generic over the ledger
state: it carries the ``GetTip`` operation (``get_tip``) it was built with.
Every function that only reads returns a new sequence sharing the same
``StateRef`` objects; closing handles is always an explicit, separate action.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from vibe.cardano.network.block import Origin, PointOrOrigin, point_hash, point_slot
from vibe.cardano.storage.ledger_db.api import (
    LedgerDbCfg,
    LedgerDbPrune,
    LedgerDbPruneAll,
    StateRef,
)

__all__ = [
    "GetTip",
    "LedgerSeq",
    "close_ledger_seq",
    "empty",
    "prune",
    "prune_to_imm_tip_only",
    "reapply_block",
    "reapply_then_push",
    "tip_slot_measure",
]

type GetTip[L] = Callable[[L], PointOrOrigin]
"""``getTip`` of the ``GetTip`` class, for the ledger type ``L``."""

ORIGIN_MEASURE = -1


def tip_slot_measure(point: PointOrOrigin) -> int:
    """``getTipSlot`` as an integer measure (``Origin`` → ``-1``).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.getAnchorMeasure`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:175-177).
    """
    s = point_slot(point)
    return ORIGIN_MEASURE if isinstance(s, Origin) else s


class LedgerSeq[L]:
    """An anchored sequence of ``StateRef`` s measured by tip slot.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.LedgerSeq`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:183-185).
    """

    __slots__ = ("_anchor", "_anchor_measure", "_get_tip", "_measures", "_refs")

    def __init__(
        self,
        get_tip: GetTip[L],
        anchor: StateRef[L],
        refs: Sequence[StateRef[L]] = (),
        measures: Sequence[int] | None = None,
        anchor_measure: int | None = None,
    ) -> None:
        self._get_tip = get_tip
        self._anchor = anchor
        self._refs: tuple[StateRef[L], ...] = tuple(refs)
        self._measures: tuple[int, ...] = (
            tuple(measures)
            if measures is not None
            else tuple(tip_slot_measure(get_tip(r.state)) for r in self._refs)
        )
        self._anchor_measure = (
            anchor_measure
            if anchor_measure is not None
            else tip_slot_measure(get_tip(anchor.state))
        )

    def _new(
        self,
        anchor: StateRef[L],
        refs: tuple[StateRef[L], ...],
        measures: tuple[int, ...],
        anchor_measure: int,
    ) -> LedgerSeq[L]:
        return LedgerSeq(self._get_tip, anchor, refs, measures, anchor_measure)

    def __repr__(self) -> str:
        return f"LedgerSeq(anchor={self.anchor_tip()!r}, length={len(self._refs)})"

    # --- AnchoredSeq primitives ---------------------------------------------------

    @property
    def get_tip(self) -> GetTip[L]:
        """The ``getTip`` this sequence measures with."""
        return self._get_tip

    @property
    def refs(self) -> tuple[StateRef[L], ...]:
        """The elements, oldest first (``AS.toOldestFirst``)."""
        return self._refs

    def __len__(self) -> int:
        return len(self._refs)

    def is_empty(self) -> bool:
        """``AS.null``: no elements (the anchor is not counted)."""
        return not self._refs

    def extend(self, new_state: StateRef[L]) -> LedgerSeq[L]:
        """Add a state on the right (``:>``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.extend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:316-322).
        """
        m = tip_slot_measure(self._get_tip(new_state.state))
        return self._new(
            self._anchor, (*self._refs, new_state), (*self._measures, m), self._anchor_measure
        )

    def drop_newest(self, n: int) -> LedgerSeq[L]:
        """Drop the newest ``n`` elements; the anchor stays.

        Haskell: ``Ouroboros.Network.AnchoredSeq.dropNewest`` (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:323-329).
        """
        if n == 0:
            return self
        keep = max(len(self._refs) - n, 0)
        return self._new(
            self._anchor, self._refs[:keep], self._measures[:keep], self._anchor_measure
        )

    def anchor_newest(self, n: int) -> LedgerSeq[L]:
        """Keep the newest ``n`` elements, moving the anchor forward.

        Haskell: ``Ouroboros.Network.AnchoredSeq.anchorNewest`` (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:502-518).
        """
        to_drop = len(self._refs) - n
        if to_drop <= 0:
            return self
        return self._new(
            self._refs[to_drop - 1],
            self._refs[to_drop:],
            self._measures[to_drop:],
            self._measures[to_drop - 1],
        )

    def split_at_measure(self, v: int) -> tuple[LedgerSeq[L], LedgerSeq[L]]:
        """Split into the elements with measure ``< v`` and the rest, anchored at the split.

        Haskell: ``Ouroboros.Network.AnchoredSeq.splitAtMeasure`` (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:311-319).
        """
        i = bisect_left(self._measures, v)
        before = self._new(self._anchor, self._refs[:i], self._measures[:i], self._anchor_measure)
        head, head_m = before.head_anchor(), before._head_measure()
        after = self._new(head, self._refs[i:], self._measures[i:], head_m)
        return before, after

    def split_after_measure(
        self, k: int, p: Callable[[StateRef[L]], bool]
    ) -> tuple[LedgerSeq[L], LedgerSeq[L]] | None:
        """Split after the anchor or the newest element with measure ``k`` satisfying ``p``.

        The anchor is tried first; then the elements with measure ``k``,
        newest first. ``None`` if neither matches.

        Haskell: ``Ouroboros.Network.AnchoredSeq.splitAfterMeasure`` (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:581-606).
        """
        if self._anchor_measure == k and p(self._anchor):
            return self._new(self._anchor, (), (), self._anchor_measure), self
        i = bisect_right(self._measures, k) - 1
        while i >= 0 and self._measures[i] == k:
            if p(self._refs[i]):
                left = self._new(
                    self._anchor,
                    self._refs[: i + 1],
                    self._measures[: i + 1],
                    self._anchor_measure,
                )
                right = self._new(
                    self._refs[i], self._refs[i + 1 :], self._measures[i + 1 :], self._measures[i]
                )
                return left, right
            i -= 1
        return None

    def as_rollback(self, k: int, p: Callable[[StateRef[L]], bool]) -> LedgerSeq[L] | None:
        """Roll back so the head has measure ``k`` and satisfies ``p``; ``None`` if impossible.

        Haskell: ``Ouroboros.Network.AnchoredSeq.rollback`` (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:382-394).
        """
        if self._anchor_measure == k and p(self._anchor):
            return self._new(self._anchor, (), (), self._anchor_measure)
        split = self.split_after_measure(k, p)
        return None if split is None else split[0]

    def join(self, other: LedgerSeq[L]) -> LedgerSeq[L]:
        """Append ``other``'s elements; the anchor of ``self`` stays (``AS.join (const True)``).

        Haskell: ``Ouroboros.Network.AnchoredSeq.join`` (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:649-660).
        """
        return self._new(
            self._anchor,
            self._refs + other._refs,
            self._measures + other._measures,
            self._anchor_measure,
        )

    def view_left_rest(self) -> LedgerSeq[L] | None:
        """``_ :< rest``: the sequence anchored at its first element, or ``None`` if empty.

        Haskell: ``Ouroboros.Network.AnchoredSeq.:<`` (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs:212-213).
        """
        if not self._refs:
            return None
        return self._new(self._refs[0], self._refs[1:], self._measures[1:], self._measures[0])

    def head_anchor(self) -> StateRef[L]:
        """The newest element, or the anchor when empty (``AS.headAnchor``)."""
        return self._refs[-1] if self._refs else self._anchor

    def _head_measure(self) -> int:
        return self._measures[-1] if self._measures else self._anchor_measure

    # --- Queries ---------------------------------------------------------------------

    def current(self) -> L:
        """The state at the tip.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.current`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:372-373).
        """
        return self.head_anchor().state

    def current_handle(self) -> StateRef[L]:
        """The ``StateRef`` at the tip.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.currentHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:375-376).
        """
        return self.head_anchor()

    def anchor(self) -> L:
        """The state at the anchor (the immutable tip).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.anchor`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:384-385).
        """
        return self._anchor.state

    def anchor_handle(self) -> StateRef[L]:
        """The ``StateRef`` at the anchor.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.anchorHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:387-388).
        """
        return self._anchor

    def anchor_tip(self) -> PointOrOrigin:
        """``getTip`` of the anchor state."""
        return self._get_tip(self._anchor.state)

    def snapshots(self) -> list[tuple[int, L]]:
        """Every element's state with its distance from the tip, newest first (anchor excluded).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.snapshots`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:398-403).
        """
        return [(i, r.state) for i, r in enumerate(reversed(self._refs))]

    def max_rollback(self) -> int:
        """How many blocks can be rolled back: the number of elements.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.maxRollback`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:410-414).
        """
        return len(self._refs)

    def tip(self) -> PointOrOrigin:
        """The point of the tip state.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.tip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:421-422).
        """
        return self._get_tip(self.current())

    def is_saturated(self, k: int) -> bool:
        """Whether the sequence holds ``k`` states after the anchor.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.isSaturated`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:431-433).
        """
        return self.max_rollback() >= k

    def immutable_tip_slot(self) -> int:
        """The tip slot measure of the anchor (``-1`` for ``Origin``).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.immutableTipSlot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:514-521).
        """
        return self._anchor_measure

    def rollback_n(self, n: int) -> LedgerSeq[L] | None:
        """Drop the newest ``n`` states; ``None`` if ``n`` exceeds :meth:`max_rollback`.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.rollbackN`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:352-361).
        """
        if n <= self.max_rollback():
            return self.drop_newest(n)
        return None

    def rollback_to_point(self, pt: PointOrOrigin) -> LedgerSeq[L] | None:
        """Roll back to the state whose tip is ``pt`` (anchor included); ``None`` if absent.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.rollbackToPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:469-479).
        """
        get_tip = self._get_tip
        return self.as_rollback(tip_slot_measure(pt), lambda r: get_tip(r.state) == pt)

    def rollback_to_anchor(self) -> LedgerSeq[L]:
        """The empty sequence at the same anchor.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.rollbackToAnchor`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:487-491).
        """
        return self._new(self._anchor, (), (), self._anchor_measure)

    def rollback(self, pt: PointOrOrigin) -> LedgerSeq[L] | None:
        """Roll back to ``pt``: the anchor if it is ``pt``, else :meth:`rollback_to_point`.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.rollback`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:499-512).
        """
        if pt == self.anchor_tip():
            return self.rollback_to_anchor()
        return self.rollback_to_point(pt)

    def get_past_ledger_at(self, pt: PointOrOrigin) -> L | None:
        """The state at ``pt`` if the sequence holds it.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.getPastLedgerAt`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:447-456).
        """
        rolled = self.rollback(pt)
        return None if rolled is None else rolled.current()

    def states_oldest_first(self) -> Iterator[StateRef[L]]:
        """The anchor, then every element (``AS.anchor l : AS.toOldestFirst l``)."""
        yield self._anchor
        yield from self._refs

    def tip_hash_equals(self, other: StateRef[L]) -> Callable[[StateRef[L]], bool]:
        """``(== getTipHash (state other)) . getTipHash . state``, the commit predicate."""
        get_tip = self._get_tip
        want = point_hash(get_tip(other.state))
        return lambda r: point_hash(get_tip(r.state)) == want


def empty[L](get_tip: GetTip[L], state_ref: StateRef[L]) -> LedgerSeq[L]:
    """A sequence with only an anchor (``LedgerSeq . AS.Empty``).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.empty`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:200-208).
    """
    return LedgerSeq(get_tip, state_ref)


def close_ledger_seq(seq: LedgerSeq[Any]) -> None:
    """Close the handle of the anchor and of every element.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.closeLedgerSeq`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:223-225).
    """
    for ref in seq.states_oldest_first():
        ref.tables.close()


def prune[L](how: LedgerDbPrune, seq: LedgerSeq[L]) -> tuple[Callable[[], None], LedgerSeq[L]]:
    """Drop the oldest states; return the action closing their handles and the rest.

    ``LedgerDbPruneAll`` keeps only the tip; ``LedgerDbPruneBeforeSlot s``
    drops the states with a tip slot ``< s`` (the new anchor may still be
    older than ``s``). The handle of the new anchor is never closed.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.prune`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:275-299).
    """
    if isinstance(how, LedgerDbPruneAll):
        before = seq
        after = seq._new(seq.head_anchor(), (), (), seq._head_measure())
    else:
        before, after = seq.split_at_measure(how.slot)

    def close_but_head() -> None:
        if before.is_empty():
            return
        close_ledger_seq(before.drop_newest(1))

    return close_but_head, after


def prune_to_imm_tip_only[L](seq: LedgerSeq[L]) -> tuple[Callable[[], None], LedgerSeq[L]]:
    """Prune every state but the tip.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.pruneToImmTipOnly`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:334-338).
    """
    return prune(LedgerDbPruneAll(), seq)


def reapply_block[L](cfg: LedgerDbCfg, blk: Any, seq: LedgerSeq[L]) -> StateRef[L]:
    """Reapply ``blk`` on the tip: read its keys, ``tickThenReapply``, duplicate with the diffs.

    ``cfg.ledger_db_cfg`` is the ledger's
    :class:`~vibe.cardano.storage.ledger_db.forker.ApplyBlock` operations.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.reapplyBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:247-262).
    """
    ops = cfg.ledger_db_cfg
    ref = seq.current_handle()
    vals = ref.tables.read(ref.state, ops.get_block_key_sets(blk))
    new_state, diffs = ops.tick_then_reapply(
        cfg.ledger_db_cfg_compute_ledger_events, blk, ref.state, vals
    )
    new_tables = ref.tables.duplicate_with_diffs(ref.state, new_state, diffs)
    return StateRef(new_state, new_tables)


def reapply_then_push[L](cfg: LedgerDbCfg, blk: Any, seq: LedgerSeq[L]) -> LedgerSeq[L]:
    """Reapply ``blk``, extend, and prune to the new tip, closing the old handles.

    Used by replay (``initReapplyBlock``), which keeps only one state.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.reapplyThenPush`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:235-245).
    """
    new_ref = reapply_block(cfg, blk, seq)
    close, pruned = prune_to_imm_tip_only(seq.extend(new_ref))
    close()
    return pruned
