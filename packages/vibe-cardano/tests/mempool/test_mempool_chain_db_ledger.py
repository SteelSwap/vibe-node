"""The mempool over the M7 ChainDB: ``chainDBLedgerInterface`` and the sync watcher (m7.8.7e).

Haskell (ouroboros-consensus 88ae3dbc, 5.5.0.0, cardano-node 11.2.4), under
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``:

* ``Mempool/Impl/Common.hs`` (``Common.hs``): ``chainDBLedgerInterface``
  (:247-263), ``initMempoolEnv`` and its retry (:304-312),
  ``tickLedgerState`` (:338-357), ``revalidateTxsFor``/``revalidateTxsFor'``
  (:423-528);
* ``Mempool/Init.hs`` (``Init.hs``): ``openMempool`` (:31-50) and
  ``forkSyncStateOnTipPointChange`` (:52-82);
* ``Mempool/Update.hs`` (``Update.hs``): ``implSyncWithLedger`` (:530-692):
  the forker error and ``TraceMempoolTipMovedBetweenSTMBlocks`` (:573-579),
  the stale-candidate close (:641, :665), ``TraceMempoolRemoveTxs``
  (:674-677), the forker swap (:682);
* ``Storage/ChainDB/Impl/Query.hs`` (``Query.hs``): ``getCurrentLedger``
  (:312-314), ``openReadOnlyForkerAtPoint`` (:347-352);
* ``ouroboros-consensus-diffusion`` ``Ouroboros/Consensus/NodeKernel.hs:499-506``:
  ``initNodeKernel`` opens the mempool with ``chainDBLedgerInterface chainDB``.

**The ChainDB.** vibe's real M7 ChainDB pieces, as the ChainSel unit tests
(``tests/storage/chain_db/test_chain_sel.py``) open them: the ImmutableDB and
VolatileDB over an in-memory file system, a V2 LedgerDB (in-memory tables),
the followers and ChainSel (``add_block_async`` + ``chain_sel_sync``, one
``addBlockRunner`` round per block), ``k = 2``. The mempool reads it through
the ``ChainDB`` record's two fields it uses, ``get_current_ledger`` and
``open_read_only_forker_at_point``, which are the 6.7a queries over a
``ChainDbEnv`` sharing the same databases (the record of 6.7b wraps the same
functions).

**The block.** The storage ``TestBlock`` (``vibe.cardano.testing.chain_db_test_block``:
header, BFT check, chain order) carries a list of mock UTxO transactions, and
its ledger is the mock ledger's ``SimpleLedgerState``
(``vibe.cardano.testing.mock_ledger``), so the mempool runs with the mock
ledger's own instance (``SimpleBlockMempool``), the one the 60 Haskell
mempool traces replay against. The block's ``ApplyBlock`` is the mock
block's (``Mock/Ledger/Block.hs:422-443``: stow the block's input values,
``updateSimpleLedgerState`` = ``updateMockTip`` then ``updateMockUTxO`` at
the block's slot, State.hs:98-123; diff against the input), followed by the
TestBlock's header application (``Ledger/Extended.hs:288-333``). The
``TestBlock`` codec has no room for the transactions, so a block's list is
kept by header hash next to the ChainDB (:class:`MockUtxoExtLedger`).

The model the tests transcribe is consensus-test's mempool state machine
(``test/consensus-test/Test/Consensus/Mempool/StateMachine.hs``, ``SM``
below): ``ChangeLedger`` moves the LedgerDB tip (SM:674-683), ``SyncLedger``
revalidates the mempool's txs in order against the new tip and the
postcondition compares the survivors (SM:726-730). Supporting only: the
Haskell evidence for the mempool itself is the 60-trace replay
(``tests/conformance/test_mempool_traces.py``).
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from typing import Any

import pytest

from vibe.cardano.consensus.header_validation import genesis_header_state
from vibe.cardano.consensus.ledger.extended import (
    ExtLedgerState,
    ExtValidationError,
    ExtValidationErrorLedger,
)
from vibe.cardano.consensus.ledger.supports_mempool import ApplyTxErrException
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    MempoolSize,
    MempoolTxAdded,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import (
    SYNC_WATCHER_LABEL,
    MempoolImpl,
    open_mempool,
    open_mempool_without_sync_thread,
)
from vibe.cardano.mempool.internal_state import (
    LedgerInterface,
    MempoolLedgerDBView,
    TraceMempoolRemoveTxs,
    TraceMempoolSynced,
    TraceMempoolSyncNotNeeded,
    TraceMempoolTipMovedBetweenSTMBlocks,
    chain_db_ledger_interface,
    is_forker_error,
)
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import GENESIS_HASH, ORIGIN, BlockHash, Origin, Point
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvationOngoing,
    initial_with_fingerprint,
)
from vibe.cardano.storage.chain_db import query
from vibe.cardano.storage.chain_db.api import no_punishment
from vibe.cardano.storage.chain_db.chain_sel import ChainSelCdb, add_block_async, chain_sel_sync
from vibe.cardano.storage.chain_db.chain_sel_types import (
    ChainVar,
    InternalChain,
    Var,
    get_chain_sel_message,
    new_chain_sel_queue,
    processed_chain_sel_message,
)
from vibe.cardano.storage.chain_db.follower_impl import (
    FollowerEnv,
    get_any_known_block_component,
)
from vibe.cardano.storage.chain_db.types import ChainDbEnv
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.ledger_db import api as ldb_api
from vibe.cardano.storage.ledger_db.api import (
    LedgerDbCfg,
    PointNotOnChain,
    SpecificPoint,
    VolatileTip,
    ledger_state_read_only_forker,
)
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing import mock_ledger as m
from vibe.cardano.testing.chain_db_test_block import (
    ImmTestBlockCodec,
    TestBlock,
    TestBlockConfig,
    TestBody,
    TestExtLedger,
    TestHeader,
    TestLedger,
    VolTestBlockCodec,
    chain_sel_config,
    encode_test_header,
    first_block,
    mk_next_block,
    test_block_is_valid,
)
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.core.resource_registry import with_registry
from vibe.core.stm import atomically

REMOTE = AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
INST = m.SimpleBlockMempool()
CFG = m.MockConfig()
#: ``k`` and the chunk size of the ChainDB unit tests (Unit.hs:379-380).
K = 2
CHUNK = 100

type MkInterface = Callable[[Any, Any], LedgerInterface]


# --------------------------------------------------------------------------
# The block: the storage TestBlock carrying mock UTxO transactions
# --------------------------------------------------------------------------


class MockUtxoExtLedger:
    """``ApplyBlock (ExtLedgerState blk)`` of the TestBlock over the mock UTxO ledger.

    The ledger half is the mock block's (``Mock/Ledger/Block.hs:422-443``):
    the ticked state's tables are the block's input values
    (``getBlockKeySets``, Block.hs:441-443), stowed into ``mockUtxo``;
    ``updateMockTip`` (the previous hash must be the tip's, ``MockInvalidHash``,
    State.hs:104-112) and ``updateMockUTxO`` at the block's slot
    (State.hs:98-123) run on it; the result is unstowed and diffed against the
    input (``calculateDifference``). The header half is the TestBlock's
    (:class:`TestExtLedger`: ``InvalidBlock``, the BFT header check), after the
    ledger, as ``applyHelper`` orders them (Ledger/Extended.hs:288-333). The
    ledger state kept in the LedgerDB is the mock ``SimpleLedgerState`` with
    ``EmptyMK`` tables (``None``) and an empty ``mockUtxo``: the UTxO is in the
    LedgerDB's tables. ``payload`` maps a header hash to the block's txs.
    """

    __test__ = False

    ledger_error = ExtValidationError

    def __init__(self, cfg: TestBlockConfig, payload: Mapping[bytes, tuple[m.SimpleGenTx, ...]]):
        self._hdr = TestExtLedger(cfg)
        self._payload = payload

    def get_tip(self, state: ExtLedgerState[m.SimpleLedgerState]) -> Any:
        """``getTip = castPoint . mockTip . simpleLedgerState`` (Block.hs:401-405)."""
        return state.ledger_state.simple_ledger_state.mock_tip

    def _txs(self, blk: TestBlock) -> tuple[m.SimpleGenTx, ...]:
        return self._payload.get(blk.header.hash, ())

    def get_block_key_sets(self, blk: TestBlock) -> Collection[Any]:
        """``getBlockKeySets = KeysMK . Mock.txIns . simpleBody`` (Block.hs:441-443)."""
        return frozenset(i for tx in self._txs(blk) for i in tx.simple_gen_tx.ins)

    def _apply(
        self,
        blk: TestBlock,
        st: ExtLedgerState[m.SimpleLedgerState],
        values: Mapping[Any, Any],
        *,
        validate: bool,
    ) -> tuple[ExtLedgerState[m.SimpleLedgerState], dict[Any, Any]]:
        hdr: TestHeader = blk.header
        ms = st.ledger_state.simple_ledger_state
        tip = ms.mock_tip
        tip_hash = GENESIS_HASH if isinstance(tip, Origin) else BlockHash(tip.hash)
        try:
            if hdr.prev_hash != tip_hash:
                raise ApplyTxErrException(m.MockInvalidHash(hdr.prev_hash, tip_hash))
            updated = m.update_mock_utxo(
                CFG,
                hdr.slot,
                [tx.simple_gen_tx for tx in self._txs(blk)],
                replace(ms, mock_utxo=dict(values)),
            )
        except ApplyTxErrException as e:
            if not validate:
                raise AssertionError(f"reapplyBlockLedgerResult: unexpected error: {e.err!r}")
            raise ExtValidationErrorLedger(e.err) from None
        diffs: dict[Any, Any] = {
            k: ldb_api.Insert(d.value) if isinstance(d, m.Insert) else ldb_api.Delete()
            for k, d in m.diff(values, updated.mock_utxo).items()
        }
        ls = m.SimpleLedgerState(
            m.MockState({}, updated.mock_confirmed, Point(hdr.slot, hdr.hash)), None
        )
        # The header half: the TestBlock's own application at the same tip.
        at_tip = ExtLedgerState(TestLedger(tip, tip_hash), st.header_state, st.peras_state)
        apply = self._hdr.tick_then_apply if validate else self._hdr.tick_then_reapply
        ext, _ = apply(None, blk, at_tip, {})
        return ExtLedgerState(ls, ext.header_state, ext.peras_state), diffs

    def tick_then_apply(
        self, evs: Any, blk: TestBlock, state: Any, values: Mapping[Any, Any]
    ) -> tuple[Any, dict[Any, Any]]:
        """``tickThenApply`` (Abstract.hs:244-252); ticking changes nothing (Block.hs:410-419)."""
        return self._apply(blk, state, values, validate=True)

    def tick_then_reapply(
        self, evs: Any, blk: TestBlock, state: Any, values: Mapping[Any, Any]
    ) -> tuple[Any, dict[Any, Any]]:
        """``tickThenReapply`` (Abstract.hs:254-262)."""
        return self._apply(blk, state, values, validate=False)


def _genesis() -> tuple[ExtLedgerState[m.SimpleLedgerState], dict[Any, Any]]:
    """``testInitLedger`` (consensus-test Mempool/Util.hs:65-67), tables split off, as ``ExtLedgerState``."""
    st = m.test_init_ledger()
    return (
        ExtLedgerState(
            m.SimpleLedgerState(st.simple_ledger_state, None), genesis_header_state(None)
        ),
        dict(st.simple_ledger_tables),
    )


# --------------------------------------------------------------------------
# The ChainDB and its record
# --------------------------------------------------------------------------


class TrackedForker:
    """A LedgerDB ``ReadOnlyForker`` that counts its ``roforkerClose`` calls."""

    def __init__(self, frk: Any) -> None:
        self._frk = frk
        self.closed = 0

    def roforker_close(self) -> None:
        self.closed += 1
        self._frk.roforker_close()

    def roforker_read_tables(self, keys: Any) -> Any:
        return self._frk.roforker_read_tables(keys)

    def roforker_range_read_tables(self, prev: Any) -> Any:
        return self._frk.roforker_range_read_tables(prev)

    def roforker_get_ledger_state(self) -> Any:
        return self._frk.roforker_get_ledger_state()

    def roforker_read_statistics(self) -> Any:
        return self._frk.roforker_read_statistics()


class ChainDbRecord:
    """The two fields of the ``ChainDB`` record the mempool uses, over a ``ChainDbEnv``.

    ``getCurrentLedger`` (Query.hs:312-314) and ``openReadOnlyForkerAtPoint``
    (Query.hs:347-352) are the 6.7a query functions. Every open is recorded
    with its target.
    """

    def __init__(self, env: ChainDbEnv[Any, Any]) -> None:
        self.env = env
        self.opened: list[tuple[Any, Any]] = []

    def get_current_ledger(self) -> Any:
        return query.get_current_ledger(self.env)

    def open_read_only_forker_at_point(self, target: Any) -> Any:
        res = query.open_read_only_forker_at_point(self.env, target)
        if not is_forker_error(res):
            res = TrackedForker(res)
        self.opened.append((target, res))
        return res


def _unnest(hdr: TestHeader) -> tuple[object, bytes]:
    return "CtxtTestBlock", encode_test_header(hdr)


class MempoolChainDb:
    """An M7 ChainDB over the mock-UTxO TestBlock: real ImmutableDB, VolatileDB, LedgerDB, ChainSel."""

    def __init__(self) -> None:
        self.tb_cfg = TestBlockConfig(k=K, epoch_size=CHUNK, ebbs_allowed=False)
        self.cfg = chain_sel_config(self.tb_cfg)
        self.payload: dict[bytes, tuple[m.SimpleGenTx, ...]] = {}
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=SimHasFS(),
                chunk_info=simple_chunk_info(CHUNK),
                codec_config=ImmTestBlockCodec(),
                check_integrity=test_block_is_valid,
                spawn=lambda _fn: None,
            )
        )
        self.vol = open_volatile_db(
            VolatileDbArgs(
                check_integrity=test_block_is_valid,
                codec=VolTestBlockCodec(),
                has_fs=SimHasFS(),
                max_blocks_per_file=mk_blocks_per_file(4),
            )
        )
        self.trace: list[Any] = []
        self.ldb = self._open_ledger_db()
        frag: AnchoredFragment[Any] = AnchoredFragment.empty(ANCHOR_GENESIS)
        self.cdb = ChainSelCdb(
            cdb_immutable_db=self.imm,
            cdb_volatile_db=self.vol,
            cdb_ledger_db=self.ldb,
            cdb_chain=ChainVar(
                FollowerEnv(self.imm, self.vol, unnest=_unnest), InternalChain(frag, frag)
            ),
            cdb_tentative_state=Var(self.cfg.pipelining.initial_tentative_header_state()),
            cdb_invalid=Var(initial_with_fingerprint({})),
            cdb_top_level_config=self.cfg,
            cdb_tracer=self.trace.append,
            cdb_chain_sel_queue=new_chain_sel_queue(4),
            cdb_chain_sel_starvation=Var(ChainSelStarvationOngoing()),
        )
        self.record = ChainDbRecord(
            ChainDbEnv(
                immutable_db=self.imm,
                volatile_db=self.vol,
                ledger_db=self.ldb,
                unnest=_unnest,
                top_level_config=self.cfg,
                security_param=SecurityParam(K),
                gc_delay=0,
                gc_interval=1,
            )
        )

    def _open_ledger_db(self) -> Any:
        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=K,
            ledger_db_cfg=MockUtxoExtLedger(self.tb_cfg, self.payload),
            ledger_db_cfg_compute_ledger_events=None,
        )
        args = LedgerDbArgs(
            lgr_config=lcfg,
            lgr_genesis=_genesis,
            lgr_backend_args=InMemoryArgs(),
            lgr_tracer=lambda _ev: None,
        )
        res = args.lgr_backend_args.mk_resources(lambda _ev: None, None)

        def resolve(rp: Any) -> TestBlock:
            return get_any_known_block_component(  # type: ignore[no-any-return]
                self.imm, self.vol, BlockComponent.GET_BLOCK, rp
            )

        init = V2InitDB(args, resolve, praos_get_volatile_suffix(K), res)
        ldb, _ = init.mk_ledger_db(init.init_from_genesis())
        return ldb

    def add(self, blk: TestBlock, txs: tuple[m.SimpleGenTx, ...] = ()) -> None:
        """``addBlock`` and one ``addBlockRunner`` round (ChainSel.hs ``chainSelSync``)."""
        self.payload[blk.header.hash] = txs
        cdb = self.cdb

        async def go() -> None:
            promise = await add_block_async(cdb, no_punishment(), blk)
            msg = get_chain_sel_message(
                self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
            )
            await chain_sel_sync(cdb, msg)
            processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
            await promise.block_processed()

        asyncio.run(go())

    def tip_point(self) -> Any:
        """The LedgerDB tip's point: ``getTip`` of ``getCurrentLedger``."""
        return INST.get_tip(self.record.get_current_ledger().ledger_state)


def _pt(b: TestBlock) -> Point:
    return Point(b.header.slot, b.header.hash)


# --------------------------------------------------------------------------
# Transactions over the genesis UTxO (five outputs of 1000, "a" to "e")
# --------------------------------------------------------------------------


def _genesis_in(ix: int) -> tuple[bytes, int]:
    return (m.mock_tx_id(m.genesis_tx(m.mk_addr_dist(5))), ix)


def _tx(ins: list[tuple[bytes, int]], addr: str) -> m.SimpleGenTx:
    return m.mk_simple_gen_tx(m.MockTx(m.DO_NOT_EXPIRE, frozenset(ins), ((addr, 1000),)))


TX_A = _tx([_genesis_in(0)], "b")  # spends "a"
TX_DEP = _tx([(TX_A.simple_gen_tx_id, 0)], "c")  # spends TX_A's output
TX_C = _tx([_genesis_in(2)], "d")  # spends "c"
TX_B = _tx([_genesis_in(1)], "e")  # spends "b"
CONFLICT_A = _tx([_genesis_in(0)], "e")  # a block's tx that also spends "a"


def _missing(tx_in: tuple[bytes, int]) -> m.MockUtxoError:
    return m.MockUtxoError(m.MissingInput(tx_in))


def _size(*txs: m.SimpleGenTx) -> MempoolSize:
    from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32

    return MempoolSize(len(txs), ByteSize32(sum(m.gen_tx_size(t) for t in txs)))


def _snapshot(mp: MempoolImpl) -> Any:
    return atomically(mp.get_snapshot)


def _snapshot_ids(mp: MempoolImpl) -> list[bytes]:
    return [INST.tx_id(INST.tx_forget_validated(v)) for v, _, _ in _snapshot(mp).snapshot_txs]


def _wait(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


def _fork_from_genesis(db: MempoolChainDb, n: int, fork_no: int = 1) -> TestBlock:
    """Add ``n`` blocks from genesis on fork ``fork_no`` (slots 1..n); returns the last."""
    b = first_block(1, TestBody(fork_no))
    db.add(b)
    for slot in range(2, n + 1):
        b = mk_next_block(b, slot, TestBody(fork_no))
        db.add(b)
    return b


def _racing(iface: LedgerInterface, hooks: list[Callable[[], None]]) -> LedgerInterface:
    """``iface`` with ``hooks`` run, one per view, when the view's forker action starts.

    That is the window of Common.hs:304-306 and Update.hs:563-573: after the
    STM transaction that read the state, before the ``m`` action that opens
    the forker.
    """

    def get(tx: Any) -> MempoolLedgerDBView:
        view = iface.get_current_ledger_state(tx)

        def get_forker() -> Any:
            if hooks:
                hooks.pop(0)()
            return view.mld_view_get_forker()

        return MempoolLedgerDBView(view.mld_view_state, get_forker)

    return LedgerInterface(get)


# --------------------------------------------------------------------------
# chainDBLedgerInterface itself (Common.hs:247-263)
# --------------------------------------------------------------------------


def _check_interface(mk: MkInterface) -> None:
    """``getCurrentLedgerState``: ``ledgerState`` of ``getCurrentLedger`` and a forker at its point.

    Common.hs:252-263: the view's state is ``ledgerState st`` of the
    ``ExtLedgerState`` at the LedgerDB tip (Query.hs:312-314); the forker is
    ``openReadOnlyForkerAtPoint (SpecificPoint (castPoint (getTip st)))``
    (Query.hs:347-352) seen through ``ledgerStateReadOnlyForker``
    (Forker.hs:204-221): its state is ``ledgerState`` of the forker's, its
    tables the LedgerDB's. Once the point has left the LedgerDB, the same
    view's action returns the ``GetForkerError`` itself (``Left``,
    Common.hs:239-244).
    """
    db = MempoolChainDb()
    b1 = first_block(1, TestBody(0))
    db.add(b1)
    b2 = mk_next_block(b1, 2, TestBody(0))
    db.add(b2, (CONFLICT_A,))
    iface = mk(INST, db.record)
    view: MempoolLedgerDBView = atomically(iface.get_current_ledger_state)
    ext = db.record.get_current_ledger()
    assert view.mld_view_state is ext.ledger_state
    assert INST.get_tip(view.mld_view_state) == _pt(b2)
    assert db.record.opened == []  # the STM read opens nothing
    frk = view.mld_view_get_forker()
    assert db.record.opened == [(SpecificPoint(_pt(b2)), db.record.opened[0][1])]
    assert not is_forker_error(frk)
    assert frk.roforker_get_ledger_state() == ext.ledger_state
    # The LedgerDB's tables at b2: "a" was spent by CONFLICT_A, "b" is unspent.
    g0, g1 = _genesis_in(0), _genesis_in(1)
    assert dict(frk.roforker_read_tables(frozenset({g0, g1}))) == {g1: ("b", 1000)}
    frk.roforker_close()
    assert db.record.opened[0][1].closed == 1
    # Move the tip off b2's chain: the old view now answers the error, unchanged.
    c3 = _fork_from_genesis(db, 3)
    assert db.tip_point() == _pt(c3)
    err = view.mld_view_get_forker()
    assert isinstance(err, PointNotOnChain) and is_forker_error(err)
    fresh = atomically(iface.get_current_ledger_state)
    assert INST.get_tip(fresh.mld_view_state) == _pt(c3)
    frk2 = fresh.mld_view_get_forker()
    assert db.record.opened[-1][0] == SpecificPoint(_pt(c3))
    assert dict(frk2.roforker_read_tables(frozenset({g0}))) == {g0: ("a", 1000)}
    frk2.roforker_close()


def test_chain_db_ledger_interface_reads_the_ledgerdb_tip() -> None:
    """Common.hs:247-263 (``chainDBLedgerInterface``); Query.hs:312-314, 347-352; Forker.hs:204-221."""
    _check_interface(chain_db_ledger_interface)


# --------------------------------------------------------------------------
# The sync watcher over the M7 ChainDB (acceptance a, b, c)
# --------------------------------------------------------------------------


def test_watcher_follows_the_chain_db_tip_and_drops_what_a_block_invalidates() -> None:
    """``openMempool`` over ``chainDBLedgerInterface`` as ``initNodeKernel`` opens it (NodeKernel.hs:499-506).

    After each block chain selection adopts, the linked watcher
    (``forkSyncStateOnTipPointChange``, Init.hs:52-82) syncs:

    (a) the snapshot's slot is the tip's slot plus one (``tickLedgerState``,
        Common.hs:338-357) and its hash the tip hash of ``getCurrentLedger``;
    (b) the sync opens a forker at that tip's point and swaps it in, closing
        the old one (Update.hs:682); ``initMempoolEnv`` opened the first one
        at the tip it read (Common.hs:304-316);
    (c) the txs the new block makes invalid are dropped with one
        ``TraceMempoolRemoveTxs``, newest first (``reapplyTxs``,
        SupportsMempool.hs:184-201; Update.hs:674-677), and the valid ones
        are kept in ticket order, as the state machine's ``SyncLedger``
        postcondition (SM:726-730) has it: a tx a block spends the input of
        (conflict), a tx spending that tx's output (dependant), a tx the
        block includes; an empty block drops nothing.
    """
    db = MempoolChainDb()
    events: list[Any] = []
    with with_registry() as reg:
        mp = open_mempool(
            INST,
            reg,
            chain_db_ledger_interface(INST, db.record),
            CFG,
            NoMempoolCapacityBytesOverride(),
            None,
            events.append,
        )
        assert SYNC_WATCHER_LABEL in {t.name for t in threading.enumerate()}
        # The watcher's first sync (wInitial = Nothing): nothing changed since init.
        _wait(lambda: sum(isinstance(e, TraceMempoolSynced) for e in events) >= 2)
        assert TraceMempoolSyncNotNeeded(ORIGIN) in events
        snap = _snapshot(mp)
        assert snap.snapshot_slot_no == 0 and snap.snapshot_point == ORIGIN
        assert [t for t, _ in db.record.opened] == [SpecificPoint(ORIGIN)]
        for tx in (TX_A, TX_DEP, TX_C):
            assert isinstance(mp.add_tx(REMOTE, tx), MempoolTxAdded)

        def adopt(blk: TestBlock, txs: tuple[m.SimpleGenTx, ...] = ()) -> None:
            n_open = len(db.record.opened)
            db.add(blk, txs)
            assert db.tip_point() == _pt(blk)
            _wait(lambda: _snapshot(mp).snapshot_point == _pt(blk))
            snap = _snapshot(mp)
            assert snap.snapshot_slot_no == blk.header.slot + 1  # (a)
            assert snap.snapshot_state_hash == BlockHash(blk.header.hash)  # (a)
            new = db.record.opened[n_open:]  # (b)
            assert [t for t, _ in new] == [SpecificPoint(_pt(blk))]
            assert [f.closed for _, f in db.record.opened] == [1] * n_open + [0]

        b1 = first_block(1, TestBody(0))
        adopt(b1, (CONFLICT_A,))
        removed = [e for e in events if isinstance(e, TraceMempoolRemoveTxs)]
        assert removed == [
            TraceMempoolRemoveTxs(
                (
                    (TX_DEP, _missing((TX_A.simple_gen_tx_id, 0))),
                    (TX_A, _missing(_genesis_in(0))),
                ),
                _size(TX_C),
            )
        ]  # (c)
        assert _snapshot_ids(mp) == [TX_C.simple_gen_tx_id]

        b2 = mk_next_block(b1, 3, TestBody(0))
        adopt(b2, (TX_C,))  # the block includes TX_C: its input is spent
        removed = [e for e in events if isinstance(e, TraceMempoolRemoveTxs)]
        assert removed[1:] == [TraceMempoolRemoveTxs(((TX_C, _missing(_genesis_in(2))),), _size())]
        assert _snapshot_ids(mp) == []

        assert isinstance(mp.add_tx(REMOTE, TX_B), MempoolTxAdded)
        b3 = mk_next_block(b2, 4, TestBody(0))
        adopt(b3)  # an empty block: TX_B stays
        assert sum(isinstance(e, TraceMempoolRemoveTxs) for e in events) == 2
        assert _snapshot_ids(mp) == [TX_B.simple_gen_tx_id]


# --------------------------------------------------------------------------
# The tip moves between the STM read and the forker open (acceptance d)
# --------------------------------------------------------------------------


def _check_tip_moved(mk: MkInterface) -> None:
    """``implSyncWithLedger``: the forker error retries the sync (Update.hs:563-579).

    Checked against the Haskell code only (as m7.8.7a's sync tests): the
    ``getForker`` action of the view read in ``checkTodo`` returns ``Left``
    because chain selection switched to another fork in between, so the sync
    traces ``TraceMempoolTipMovedBetweenSTMBlocks`` and starts again
    (``goSync``), now at the new tip: one sync, one ``TraceMempoolSynced``
    pair around it (Update.hs:546), the old forker swapped out only once the
    new one commits (Update.hs:682).
    """
    db = MempoolChainDb()
    b1 = first_block(1, TestBody(0))
    db.add(b1)
    events: list[Any] = []
    hooks: list[Callable[[], None]] = []
    mp = open_mempool_without_sync_thread(
        INST,
        _racing(mk(INST, db.record), hooks),
        CFG,
        NoMempoolCapacityBytesOverride(),
        None,
        events.append,
    )
    assert _snapshot(mp).snapshot_slot_no == 2
    assert isinstance(mp.add_tx(REMOTE, TX_C), MempoolTxAdded)
    b2 = mk_next_block(b1, 2, TestBody(0))
    db.add(b2)
    fork_tip: list[TestBlock] = []
    hooks.append(lambda: fork_tip.append(_fork_from_genesis(db, 3)))
    events.clear()
    mp.test_sync_with_ledger()
    (c3,) = fork_tip
    assert [type(e) for e in events] == [
        TraceMempoolSynced,
        TraceMempoolTipMovedBetweenSTMBlocks,
        TraceMempoolSynced,
    ]
    targets = [t for t, _ in db.record.opened]
    assert targets == [SpecificPoint(_pt(b1)), SpecificPoint(_pt(b2)), SpecificPoint(_pt(c3))]
    init_frk, err, new_frk = (f for _, f in db.record.opened)
    assert is_forker_error(err)
    assert init_frk.closed == 1 and new_frk.closed == 0
    snap = _snapshot(mp)
    assert snap.snapshot_point == _pt(c3) and snap.snapshot_slot_no == 4
    assert _snapshot_ids(mp) == [TX_C.simple_gen_tx_id]


def test_tip_moved_between_the_stm_read_and_the_forker_open_retries() -> None:
    """Update.hs:563-579 (``TraceMempoolTipMovedBetweenSTMBlocks``); Common.hs:239-244. Haskell code only."""
    _check_tip_moved(chain_db_ledger_interface)


def test_init_retries_when_the_forker_cannot_be_opened() -> None:
    """``initMempoolEnv``: a ``Left`` from the forker action loops to a fresh read (Common.hs:304-312).

    No trace: Haskell's ``initMempoolEnv`` traces nothing on the retry. The
    mempool starts empty at the tip it finally opened the forker at.
    """
    db = MempoolChainDb()
    b1 = first_block(1, TestBody(0))
    db.add(b1)
    db.add(mk_next_block(b1, 2, TestBody(0)))
    fork_tip: list[TestBlock] = []
    hooks = [lambda: fork_tip.append(_fork_from_genesis(db, 3))]
    events: list[Any] = []
    mp = open_mempool_without_sync_thread(
        INST,
        _racing(chain_db_ledger_interface(INST, db.record), hooks),
        CFG,
        NoMempoolCapacityBytesOverride(),
        None,
        events.append,
    )
    (c3,) = fork_tip
    assert events == []
    assert [t for t, _ in db.record.opened] == [
        SpecificPoint(Point(2, mk_next_block(b1, 2, TestBody(0)).header.hash)),
        SpecificPoint(_pt(c3)),
    ]
    assert is_forker_error(db.record.opened[0][1])
    snap = _snapshot(mp)
    assert snap.snapshot_point == _pt(c3) and snap.snapshot_slot_no == 4


# --------------------------------------------------------------------------
# Mutants: each part of chainDBLedgerInterface is load-bearing
# --------------------------------------------------------------------------


def _mutant_volatile_tip(inst: Any, chain_db: Any) -> LedgerInterface:
    """The forker opened at ``VolatileTip``, not at the state read."""

    def get(_tx: Any) -> MempoolLedgerDBView:
        ls = chain_db.get_current_ledger().ledger_state

        def frk() -> Any:
            res = chain_db.open_read_only_forker_at_point(VolatileTip())
            return res if is_forker_error(res) else ledger_state_read_only_forker(res)

        return MempoolLedgerDBView(ls, frk)

    return LedgerInterface(get)


def _mutant_late_point(inst: Any, chain_db: Any) -> LedgerInterface:
    """The forker's point read when the forker opens, not with the state."""

    def get(_tx: Any) -> MempoolLedgerDBView:
        ls = chain_db.get_current_ledger().ledger_state

        def frk() -> Any:
            pt = inst.get_tip(chain_db.get_current_ledger().ledger_state)
            res = chain_db.open_read_only_forker_at_point(SpecificPoint(pt))
            return res if is_forker_error(res) else ledger_state_read_only_forker(res)

        return MempoolLedgerDBView(ls, frk)

    return LedgerInterface(get)


def _mutant_error_wrapped(inst: Any, chain_db: Any) -> LedgerInterface:
    """A ``GetForkerError`` wrapped as if it were a forker (``fmap`` over the ``Left``)."""

    def get(_tx: Any) -> MempoolLedgerDBView:
        ls = chain_db.get_current_ledger().ledger_state
        target = SpecificPoint(inst.get_tip(ls))
        return MempoolLedgerDBView(
            ls,
            lambda: ledger_state_read_only_forker(chain_db.open_read_only_forker_at_point(target)),
        )

    return LedgerInterface(get)


def _mutant_ext_state(inst: Any, chain_db: Any) -> LedgerInterface:
    """The ``ExtLedgerState`` handed over instead of its ``ledgerState``."""

    def get(_tx: Any) -> MempoolLedgerDBView:
        st = chain_db.get_current_ledger()
        target = SpecificPoint(inst.get_tip(st.ledger_state))

        def frk() -> Any:
            res = chain_db.open_read_only_forker_at_point(target)
            return res if is_forker_error(res) else ledger_state_read_only_forker(res)

        return MempoolLedgerDBView(st, frk)

    return LedgerInterface(get)


def _mutant_ext_forker(inst: Any, chain_db: Any) -> LedgerInterface:
    """The forker not seen through ``ledgerStateReadOnlyForker``."""

    def get(_tx: Any) -> MempoolLedgerDBView:
        ls = chain_db.get_current_ledger().ledger_state
        target = SpecificPoint(inst.get_tip(ls))
        return MempoolLedgerDBView(ls, lambda: chain_db.open_read_only_forker_at_point(target))

    return LedgerInterface(get)


@pytest.mark.parametrize(
    ("mutant", "check"),
    [
        (_mutant_volatile_tip, _check_tip_moved),
        (_mutant_volatile_tip, _check_interface),
        (_mutant_late_point, _check_tip_moved),
        (_mutant_error_wrapped, _check_tip_moved),
        (_mutant_ext_state, _check_interface),
        (_mutant_ext_forker, _check_interface),
    ],
    ids=[
        "volatile-tip/tip-moved",
        "volatile-tip/interface",
        "late-point/tip-moved",
        "error-wrapped/tip-moved",
        "ext-state/interface",
        "ext-forker/interface",
    ],
)
def test_mutant_is_caught(mutant: MkInterface, check: Callable[[MkInterface], None]) -> None:
    """A planted fault in ``chainDBLedgerInterface`` fails a check above."""
    with pytest.raises((AssertionError, AttributeError)):
        check(mutant)
