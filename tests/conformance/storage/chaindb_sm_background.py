"""The ChainDB state-machine replay over vibe's own ChainDbEnv, copy and GC (m7.6.7a).

Extends :class:`storage.chaindb_sm_replay.Replay` (the follower and iterator
replay of plan modules 6.5b/6.5c, unchanged) for plan module 6.7, part a.
Not a test module; the test is ``test_chaindb_background_traces.py``.

What changes against the base replay:

* each opened ChainDB is a :class:`~vibe.cardano.storage.chain_db.types.ChainDbEnv`
  (``openDBInternal``, Impl.hs:212-290): the followers and iterators see its
  :attr:`follower_env` and :attr:`iterator_env` views, and a fork switch
  writes ``cdbChain`` through ``ChainDbEnv.cdb_chain`` (both halves of the
  ``InternalChain``);
* ``PersistBlks`` and ``PersistBlksThenGC`` run Haskell's ``persistBlks``
  (StateMachine.hs:553-559) over vibe's code instead of copying the model's
  ImmutableDB: :func:`~vibe.cardano.storage.chain_db.background.copy_to_immutable_db`,
  then, for ``PersistBlksThenGC`` and a tip after genesis,
  :func:`~vibe.cardano.storage.chain_db.background.garbage_collect_blocks`
  at the returned slot. The ImmutableDB vibe writes must be the model's
  ``imm_db`` after the step. (``intGarbageCollect`` also collects the
  LedgerDB, Impl.hs:324-330; the replay has no LedgerDB, plan module 6.4.)
* ``GetCurrentChain``, ``GetTipBlock``, ``GetTipPoint``, ``GetMaxSlotNo``,
  ``GetBlockComponent`` and ``GetGCedBlockComponent`` are answered by
  :mod:`vibe.cardano.storage.chain_db.query` and compared with the model's
  answer, as the q-s-m postcondition does (``GetGCedBlockComponent`` with
  ``Eq (MaybeGCedBlock blk)``, StateMachine.hs:582-620). ``GetIsValid``
  needs chain selection's ``cdbInvalid`` and the LedgerDB (plan modules 6.6
  and 6.7b) and is not answered.
* after every step: ``cdbChain`` is anchored at the ImmutableDB's own tip
  (``ImmutableDB.getTipAnchor``, with the tip's block number), and every
  block of the model's selected chain after the ImmutableDB is still in the
  VolatileDB (no GC removed a selected block).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from storage.chaindb_sm_replay import (
    ALL_COMPONENTS,
    Generation,
    HsBlock,
    HsHeader,
    Replay,
    _unnest,
    components_j,
    int_hash,
    point_j,
    raw_hash,
    real_point_of,
)

from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import Origin
from vibe.cardano.storage.chain_db import chain_diff
from vibe.cardano.storage.chain_db.background import (
    copy_to_immutable_db,
    garbage_collect_blocks,
)
from vibe.cardano.storage.chain_db.chain_sel_types import InternalChain, check_internal_chain
from vibe.cardano.storage.chain_db.follower_impl import notify_switch_fork
from vibe.cardano.storage.chain_db.query import (
    get_block_component,
    get_current_chain,
    get_max_slot_no,
    get_tip_block,
    get_tip_point,
)
from vibe.cardano.storage.chain_db.types import ChainDbEnv
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    get_tip_anchor,
    iterator_to_list,
    stream_all,
)
from vibe.cardano.storage.volatile_db.api import get_is_member

__all__ = ["BackgroundReplay", "Stats", "with_time"]

PERSIST = ("PersistBlks", "PersistBlksThenGC")
QUERIES = (
    "GetCurrentChain",
    "GetTipBlock",
    "GetTipPoint",
    "GetMaxSlotNo",
    "GetBlockComponent",
    "GetGCedBlockComponent",
)


def with_time(frag: AnchoredFragment[HsHeader]) -> AnchoredFragment[HeaderWithTime[HsHeader]]:
    """``icWithTime`` for the TestBlock: the slot as its relative time.

    The q-s-m's ``TopLevelConfig`` has a single era with a trivial summary,
    so a header's time is a fixed function of its slot; nothing here reads
    the time. The real HFC time (plan module 3.17) is behind the same seam.
    """
    return frag.map_anchored_fragment(lambda h: HeaderWithTime(h, h.slot))


@dataclass(slots=True)
class Stats:
    """What a run of the replay reached (summed over cases by the test)."""

    copies: int = 0
    copied_blocks: int = 0
    gcs: int = 0
    queries: dict[str, int] = field(default_factory=dict)
    #: Copied blocks whose block number another block in the VolatileDB also
    #: had (a fork at the copied height): a copy that picked blocks by
    #: number could have copied the wrong one (STOR-IV-1, CDB-04).
    competing_at_copied_height: int = 0
    #: Steps whose ``cdbChain`` was anchored at an EBB.
    ebb_anchors: int = 0


class BackgroundReplay(Replay):
    """:class:`Replay` with vibe's ``ChainDbEnv``, ``copyToImmutableDB``, ``garbageCollectBlocks`` and queries."""

    def __init__(self, head: dict[str, Any]) -> None:
        self.stats = Stats()
        self.cdb: ChainDbEnv[HsBlock, HsHeader]
        super().__init__(head)

    # -- the ChainDB ----------------------------------------------------------

    def _open(self) -> Generation:
        """``openDBInternal``: a new ``ChainDbEnv``, ``cdbChain`` from the model's chain."""
        frag = self._fragment()
        self.cdb = ChainDbEnv(
            immutable_db=self.imm,
            volatile_db=self.vol,
            ledger_db=None,
            chain=InternalChain(frag, with_time(frag)),
            unnest=_unnest,
            top_level_config=None,
            security_param=SecurityParam(self.k),
            gc_delay=0,
            gc_interval=1,
            iterator_tracer=self.iterator_events.append,
        )
        return Generation(self.cdb.follower_env, self.cdb.iterator_env)

    def _fragment(self) -> AnchoredFragment[HsHeader]:
        """The model's chain after the ImmutableDB, anchored at ``ImmutableDB.getTipAnchor``.

        The anchor is the ImmutableDB's own (slot, hash and block number of
        its tip), and must be the one the model's ImmutableDB implies.
        """
        frag = super()._fragment()
        anchor = get_tip_anchor(self.imm)
        assert anchor == frag.anchor, (anchor, frag.anchor)
        return AnchoredFragment.from_oldest_first(anchor, frag.to_oldest_first())

    def switch_to(self) -> None:
        """``switchTo`` (ChainSel.hs:903-958) writing ``cdbChain`` through the ``ChainDbEnv``."""
        cdb = self.cdb
        new = self._fragment()
        with cdb.cdb_chain.lock:
            cur = cdb.cdb_chain.read().ic_without_time
            d = chain_diff.diff(cur, new)
            if d.get_rollback > 0:
                notify_switch_fork(cdb.follower_env, cur.anchor_newest(d.get_rollback))
            applied = chain_diff.apply(cur, d)
            assert applied is not None
            assert applied.to_oldest_first() == new.to_oldest_first()
            cdb.cdb_chain.write(InternalChain(applied, with_time(applied)))

    def copy_to_immutable(self, imm_now: list[int], gc: bool) -> None:
        """The real copy ran in :meth:`step`; the base replay's model copy must agree with it."""
        assert imm_now == self.imm_chain, (imm_now, self.imm_chain)

    # -- persistBlks (StateMachine.hs:553-559) ---------------------------------

    def _imm_hashes(self) -> list[int]:
        return [
            int_hash(h) for h in iterator_to_list(stream_all(self.imm, BlockComponent.GET_HASH))
        ]

    def _persist(self, name: str, s: dict[str, Any]) -> None:
        cdb = self.cdb
        before = len(self.imm_chain)
        chain_now = cdb.cdb_chain.read().ic_without_time
        to_copy = chain_now.length() - get_current_chain(cdb).length()
        if to_copy > 0:
            member = get_is_member(self.vol)
            by_no: dict[int, int] = {}
            for blk in self.blocks.by_hash.values():
                if member(blk.header.hash):
                    by_no[blk.header.block_no] = by_no.get(blk.header.block_no, 0) + 1
            for hdr in chain_now.take_oldest(to_copy).to_oldest_first():
                if by_no.get(hdr.block_no, 0) > 1:
                    self.stats.competing_at_copied_height += 1
        slot = copy_to_immutable_db(cdb)
        self.stats.copies += 1
        if name == "PersistBlksThenGC" and not isinstance(slot, Origin):
            garbage_collect_blocks(cdb, slot)
            self.stats.gcs += 1
        want = s["imm_db"] if s["imm_db"] is not None else self.imm_chain
        got = self._imm_hashes()
        assert got == want, (name, got, want)
        self.stats.copied_blocks += len(got) - before
        self.imm_chain = list(want)

    # -- queries (StateMachine.hs:466-517) -------------------------------------

    def _query(self, name: str, cmd: dict[str, Any]) -> dict[str, Any]:
        if not self.gen.open:
            return {"error": "ClosedDBError"}
        cdb = self.cdb
        if name == "GetCurrentChain":
            cur = get_current_chain(cdb)
            ap = cur.anchor_point()
            if not isinstance(ap, Origin):
                # The anchor carries the block number of its block (Query.hs:141-151).
                assert cur.anchor.block_no == self.blocks.by_hash[ap.hash].header.block_no
            return {
                "anchor": point_j(ap),
                "hashes": [int_hash(h.hash) for h in cur.to_oldest_first()],
                "tag": "Chain",
            }
        if name == "GetTipBlock":
            blk = get_tip_block(cdb)
            return {"hash": None if blk is None else int_hash(blk.header.hash), "tag": "MbBlock"}
        if name == "GetTipPoint":
            return {"point": point_j(get_tip_point(cdb)), "tag": "Point"}
        if name == "GetMaxSlotNo":
            return {"slot": get_max_slot_no(cdb).slot, "tag": "MaxSlot"}
        c = get_block_component(cdb, ALL_COMPONENTS, real_point_of(cmd["point"]))
        tag = "MbAllComponents" if name == "GetBlockComponent" else "MbGCedAllComponents"
        return {"tag": tag, "value": None if c is None else components_j(c)}

    @staticmethod
    def answers_equal(name: str, got: dict[str, Any], want: dict[str, Any]) -> bool:
        """The q-s-m postcondition's equality of the real and the model's response."""
        if name == "GetGCedBlockComponent" and "error" not in got and "error" not in want:
            # ``Eq (MaybeGCedBlock blk)``, real True vs model False: ``eqIfJust``
            # (StateMachine.hs:603-620).
            g, w = got["value"], want["value"]
            return g is None or w is None or g == w
        return got == want

    # -- the step ---------------------------------------------------------------

    def _check_invariants(self) -> None:
        if not self.gen.open:
            return
        cdb = self.cdb
        ic = cdb.cdb_chain.read()
        assert check_internal_chain(ic) is None
        anchor = ic.ic_without_time.anchor
        assert anchor == get_tip_anchor(self.imm), (anchor, get_tip_anchor(self.imm))
        if anchor != ANCHOR_GENESIS and self.blocks.by_hash[anchor.hash].header.is_ebb:
            self.stats.ebb_anchors += 1
        member = get_is_member(self.vol)
        for h in self.chain[len(self.imm_chain) :]:
            assert member(raw_hash(h)), f"selected block {h} is not in the VolatileDB"

    async def step(self, s: dict[str, Any]) -> tuple[Any, Any] | None:
        """Run one command; for the queries return ``(vibe's answer, Haskell's)`` as followers do."""
        name = s["cmd"]["cmd"]
        failed = "error" in s["resp"]
        out: tuple[Any, Any] | None = None
        if name in PERSIST and not failed:
            assert self.gen.open
            self._persist(name, s)
        elif name in QUERIES:
            self.stats.queries[name] = self.stats.queries.get(name, 0) + 1
            out = (self._query(name, s["cmd"]), s["resp"])
        base = await super().step(s)
        self._check_invariants()
        return out if out is not None else base
