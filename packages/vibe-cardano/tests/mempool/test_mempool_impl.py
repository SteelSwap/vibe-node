"""The generic mempool's concurrent and timing behaviour, from the Haskell code (m7.8.7a).

``tests/conformance/test_mempool_traces.py`` replays Haskell's answers for
sequential scripts. This file covers what a sequential script cannot reach,
each test citing the Haskell lines it derives its expectation from
(ouroboros-consensus 5.5.0.0, under
``vendor/ouroboros-consensus/ouroboros-consensus/``; ``Update.hs``,
``Common.hs``, ``Init.hs`` are ``src/ouroboros-consensus/Ouroboros/Consensus/Mempool/``):

* the timeout categories of consensus-test's ``prop_Mempool_timeout``
  (``test/consensus-test/Test/Consensus/Mempool.hs:1302-1387``), as a
  Hypothesis property over the mock ledger and a simulated clock;
* a production ``addTx`` that blocks until the size changes (Update.hs:196-205, 317-318);
* the FIFOs (Update.hs:81-110) and the local client's priority;
* the hard timeout of a slow validation (Update.hs:240-292);
* the sync: forker swap (Update.hs:682), retry when the tip moved
  (Update.hs:630-642, 661-666), when a removal raced it (Common.hs:176-182,
  Update.hs:630-631), when the forker could not be opened (Update.hs:577-579),
  the off-lock delta loop (Update.hs:644-648, 514-527), the capacity-change
  trace (Update.hs:678-680), one ``TraceMempoolSynced`` pair per sync
  (Update.hs:546);
* ``initMempoolEnv``'s retry (Common.hs:305-311) and the sync watcher (Init.hs:64-82);
* ``show :: DiffTime`` in the soft-timeout text (Update.hs:283).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.ledger.supports_mempool import (
    ByteSize32,
    TrivialTxMeasurePhase2,
    TxMeasure,
)
from vibe.cardano.mempool import update
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    ExnMempoolTimeout,
    Mempool,
    MempoolCapacityBytesOverride,
    MempoolTimeoutConfig,
    MempoolTxAdded,
    MempoolTxRejected,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool, open_mempool_without_sync_thread
from vibe.cardano.mempool.internal_state import (
    LedgerInterface,
    MempoolClock,
    MempoolLedgerDBView,
    MempoolRejectedByTimeoutSoft,
    TraceMempoolAttemptingAdd,
    TraceMempoolCapacityChanged,
    TraceMempoolRejectedTx,
    TraceMempoolSynced,
    TraceMempoolTipMovedBetweenSTMBlocks,
    show_diff_time,
)
from vibe.cardano.mempool.update import FifoMVar
from vibe.cardano.storage.ledger_db.api import PointNotOnChain
from vibe.cardano.testing import mock_ledger as m
from vibe.core.resource_registry import with_async, with_registry
from vibe.core.stm import TVar, atomically

LOCAL = AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
REMOTE = AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
INST = m.SimpleBlockMempool()
CFG = m.MockConfig()


# --------------------------------------------------------------------------
# Fixture: the mock ledger with a fan-out of independent outputs
# --------------------------------------------------------------------------


def _genesis_in(ix: int) -> tuple[bytes, int]:
    gtx = m.genesis_tx(m.mk_addr_dist(5))
    return (m.mock_tx_id(gtx), ix)


def _tx(
    ins: list[tuple[bytes, int]], outs: list[tuple[str, int]], expiry: Any = m.DO_NOT_EXPIRE
) -> m.SimpleGenTx:
    return m.mk_simple_gen_tx(m.MockTx(expiry, frozenset(ins), tuple(outs)))


#: Genesis output "a" 1000 split into 20 outputs of 50; applied to the ledger first.
FAN_OUT = _tx([_genesis_in(0)], [("a", 50)] * 20)


def _spend(ix: int, addr: str = "b") -> m.SimpleGenTx:
    """A 49-byte tx spending fan-out output ``ix`` whole."""
    return _tx([(FAN_OUT.simple_gen_tx_id, ix)], [(addr, 50)])


class Harness:
    """A mempool over the mock LedgerDB, as consensus-test's ``withTestMempoolWithTimeoutConfig``."""

    def __init__(
        self,
        *,
        override: Any = None,
        timeouts: MempoolTimeoutConfig | None = None,
        inst: Any = INST,
        clock: m.SimClock | None = None,
        ledger_interface: Callable[[TVar], LedgerInterface] = m.mock_ledger_interface,
        fan_out: bool = True,
        without_sync_thread: bool = True,
        registry: Any = None,
    ) -> None:
        st0 = m.test_init_ledger()
        if fan_out:
            st0 = m.apply_tx_to_ledger(CFG, st0, FAN_OUT)
        self.ledger_var = TVar(st0)
        self.events: list[Any] = []
        self.clock = clock if clock is not None else m.SimClock()
        mclock = MempoolClock(self.clock.get_monotonic_time, self.clock.thread_delay)
        ov = (
            NoMempoolCapacityBytesOverride()
            if override is None
            else MempoolCapacityBytesOverride(ByteSize32(override))
        )
        args = (
            inst,
            ledger_interface(self.ledger_var),
            CFG,
            ov,
            timeouts,
            self.events.append,
            mclock,
        )
        if without_sync_thread:
            self.mempool: MempoolImpl = open_mempool_without_sync_thread(*args)
        else:
            self.mempool = open_mempool(inst, registry, *args[1:])

    def set_ledger(self, f: Callable[[m.SimpleLedgerState], m.SimpleLedgerState]) -> None:
        st = self.ledger_var.value
        atomically(lambda tx: tx.write(self.ledger_var, f(st)))

    def snapshot_ids(self) -> list[bytes]:
        snap = atomically(self.mempool.get_snapshot)
        return [v.forget_validated_simple_gen_tx.simple_gen_tx_id for v, _, _ in snap.snapshot_txs]

    def snapshot_tuples(self) -> list[tuple[bytes, int, int]]:
        snap = atomically(self.mempool.get_snapshot)
        return [
            (
                v.forget_validated_simple_gen_tx.simple_gen_tx_id,
                t,
                sz.tx_measure_byte_size().un_byte_size32,
            )
            for v, t, sz in snap.snapshot_txs
        ]

    def of(self, kind: type) -> list[Any]:
        return [e for e in self.events if isinstance(e, kind)]


def _ms(x: int) -> Fraction:
    return Fraction(x, 1000)


# --------------------------------------------------------------------------
# Constants and show
# --------------------------------------------------------------------------


def test_sync_constants() -> None:
    """``syncDeltaCap = 256`` and ``syncMaxIters = 8`` (Update.hs:519-527)."""
    assert update.SYNC_DELTA_CAP == 256
    assert update.SYNC_MAX_ITERS == 8


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (Fraction(3, 20), "0.15s"),
        (1, "1s"),
        (Fraction(3, 2), "1.5s"),
        (Fraction(1, 10**12), "0.000000000001s"),
        (0, "0s"),
        (Fraction(200, 1000), "0.2s"),
    ],
)
def test_show_diff_time(seconds: Any, shown: str) -> None:
    """``show :: DiffTime``: ``showFixed True`` of the picoseconds, then ``s`` (base Data.Time DiffTime)."""
    assert show_diff_time(seconds) == shown


def test_mempool_impl_has_every_record_field() -> None:
    """``mkMempool`` fills every field of ``data Mempool m blk`` (Init.hs:112-121, API.hs:65-249)."""
    fields = [n for n in Mempool.__dict__ if not n.startswith("_")]
    assert set(fields) <= set(dir(MempoolImpl))


# --------------------------------------------------------------------------
# prop_Mempool_timeout (Mempool.hs:1302-1387)
# --------------------------------------------------------------------------


@st.composite
def _timeout_setup(
    draw: st.DrawFn,
) -> tuple[MempoolTimeoutConfig, list[tuple[m.SimpleGenTx, bool, Fraction]]]:
    """``instance Arbitrary TestSetupWithTxsAndDiffTimes`` (Mempool.hs:1314-1335).

    Haskell's ``TestSetupWithTxs`` draws a ledger and valid/invalid txs; here
    the txs spend the fan-out outputs (valid) or are unbalanced (invalid),
    and the other capacity dimensions fit them all, as that generator ensures.
    """
    soft = draw(st.integers(1, 2000))
    hard = draw(st.integers(soft + 1, 10000))
    cap = draw(st.integers(soft + 1, 10000))
    n = draw(st.integers(1, 12))
    txs = []
    for i in range(n):
        valid = draw(st.booleans())
        tx = _spend(i) if valid else _tx([(FAN_OUT.simple_gen_tx_id, i)], [("b", 49)])
        force_valid = draw(st.integers(1, 100)) <= 95 and valid
        dt = draw(st.integers(1, soft if force_valid else (3 * hard) // 2))
        txs.append((tx, valid, _ms(dt)))
    return MempoolTimeoutConfig(_ms(soft), _ms(hard), _ms(cap)), txs


@settings(
    max_examples=150, derandomize=True, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
@given(_timeout_setup())
def test_prop_mempool_timeout(
    setup: tuple[MempoolTimeoutConfig, list[tuple[m.SimpleGenTx, bool, Fraction]]],
) -> None:
    """``prop_Mempool_timeout``: each ``testTryAddTx`` lands in the expected category (Mempool.hs:1341-1387)."""
    cfg, txs = setup
    h = Harness(timeouts=cfg, override=100_000)
    acc = Fraction(0)
    for tx, valid, dt in txs:
        if acc > cfg.mempool_timeout_capacity:
            expected = "no_space"
        elif dt > cfg.mempool_timeout_hard:
            expected = "disconnect"
        elif dt > cfg.mempool_timeout_soft:
            expected = "discard"
        elif not valid:
            expected = "rejected"
        else:
            expected = "accepted"
        try:
            r = h.mempool.test_try_add_tx(dt, REMOTE, tx)
        except ExnMempoolTimeout:
            assert expected == "disconnect"
            return
        if expected == "accepted":
            assert isinstance(r, MempoolTxAdded)
            acc += dt
        elif expected == "rejected":
            assert isinstance(r, MempoolTxRejected) and not isinstance(r.err, m.MockMempoolError)
        elif expected == "discard":
            assert isinstance(r, MempoolTxRejected) and isinstance(r.err, m.MockMempoolError)
            if valid:
                return
        else:
            assert r is None
            return


def test_soft_timeout_text_and_details() -> None:
    """The soft rejection's error text and trace details carry the measured duration (Update.hs:267-297)."""
    h = Harness(timeouts=MempoolTimeoutConfig(_ms(100), _ms(200), _ms(500)))
    tx = _spend(0)
    r = h.mempool.test_try_add_tx(_ms(150), REMOTE, tx)
    assert isinstance(r, MempoolTxRejected)
    assert r.err == m.MockMempoolError(f'MempoolTxTooSlow (0.15s) "{tx.simple_gen_tx_id.hex()}"')
    (ev,) = h.of(TraceMempoolRejectedTx)
    assert ev.details == MempoolRejectedByTimeoutSoft(Fraction(3, 20))
    # Past the hard limit a local client is soft-rejected at the limit (``timeout``
    # ended the delay there); a remote peer gets the exception.
    r = h.mempool.test_try_add_tx(_ms(250), LOCAL, tx)
    assert r == MempoolTxRejected(
        tx, m.MockMempoolError(f'MempoolTxTooSlow (0.2s) "{tx.simple_gen_tx_id.hex()}"')
    )
    with pytest.raises(ExnMempoolTimeout) as exc:
        h.mempool.test_try_add_tx(_ms(250), REMOTE, tx)
    assert exc.value.duration == Fraction(1, 5)
    assert exc.value.tx == tx


class _SlowInstances(m.SimpleBlockMempool):
    """The mock ledger with an ``applyTx`` that takes ``seconds`` on the simulated clock."""

    def __init__(self, clock: m.SimClock, seconds: Fraction) -> None:
        self.clock = clock
        self.seconds = seconds

    def apply_tx(self, *args: Any) -> Any:
        self.clock.thread_delay(self.seconds)
        return super().apply_tx(*args)


def test_production_hard_timeout() -> None:
    """A production add whose validation passes the hard limit: remote disconnects, local is soft-rejected.

    Haskell interrupts the validation at the limit (``timeout``, Update.hs:244);
    vibe sees the overrun when it returns, so the duration is the full
    validation time (docs/specs/gaps/mempool.md).
    """
    clock = m.SimClock()
    h = Harness(
        timeouts=MempoolTimeoutConfig(_ms(100), _ms(200), _ms(500)),
        inst=_SlowInstances(clock, _ms(300)),
        clock=clock,
    )
    tx = _spend(0)
    with pytest.raises(ExnMempoolTimeout) as exc:
        h.mempool.add_tx(REMOTE, tx)
    assert exc.value.duration == Fraction(3, 10)
    r = h.mempool.add_tx(LOCAL, tx)
    assert r == MempoolTxRejected(
        tx, m.MockMempoolError(f'MempoolTxTooSlow (0.3s) "{tx.simple_gen_tx_id.hex()}"')
    )
    # The mempool is unchanged and not locked.
    assert h.snapshot_ids() == []


def test_production_soft_timeout_measures_real_duration() -> None:
    """``ProductionAddTx`` measures the validation itself (Update.hs:257-266, 304-305)."""
    clock = m.SimClock()
    h = Harness(
        timeouts=MempoolTimeoutConfig(_ms(100), _ms(200), _ms(500)),
        inst=_SlowInstances(clock, _ms(40)),
        clock=clock,
    )
    r = h.mempool.add_tx(REMOTE, _spend(0))
    assert isinstance(r, MempoolTxAdded)
    snap = atomically(h.mempool.get_snapshot)
    assert to_size_diff(snap) == Fraction(1, 25)


def to_size_diff(snap: Any) -> Any:
    in_block, size = snap.snapshot_partition(
        TxMeasure(ByteSize32(10_000), TrivialTxMeasurePhase2())
    )
    assert in_block
    return size.mm_diff_time.seconds


# --------------------------------------------------------------------------
# Blocking adds and the FIFOs
# --------------------------------------------------------------------------


def _wait(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


def test_production_add_blocks_until_the_size_changes() -> None:
    """``doAddTx`` retries only once the size differs from the one it saw (Update.hs:196-205, 317-318).

    Capacity 512 (override 100, rounded up to one 512-byte block,
    Capacity.hs:71-90) holds ten 49-byte txs. The eleventh does not fit
    (first ``TraceMempoolAttemptingAdd``), retries (second one) and waits in
    that retry's STM guard; a removal changes the size and the same attempt
    adds it.
    """
    h = Harness(override=100)
    for i in range(10):
        assert isinstance(h.mempool.add_tx(REMOTE, _spend(i)), MempoolTxAdded)
    eleventh = _spend(10)
    n0 = len(h.events)
    result: list[Any] = []

    def add() -> None:
        result.append(h.mempool.add_tx(REMOTE, eleventh))

    t = threading.Thread(target=add)
    t.start()
    _wait(lambda: len([e for e in h.events[n0:] if isinstance(e, TraceMempoolAttemptingAdd)]) == 2)
    time.sleep(0.2)
    assert result == []
    assert len([e for e in h.events[n0:] if isinstance(e, TraceMempoolAttemptingAdd)]) == 2
    h.mempool.remove_txs_even_if_valid([_spend(0).simple_gen_tx_id])
    t.join(10)
    assert isinstance(result[0], MempoolTxAdded)
    attempts = [e for e in h.events[n0:] if isinstance(e, TraceMempoolAttemptingAdd)]
    assert len(attempts) == 2
    assert h.snapshot_ids()[-1] == eleventh.simple_gen_tx_id


def _hold(fifo: FifoMVar) -> tuple[threading.Thread, threading.Event]:
    """Hold ``fifo`` in a thread until the returned event is set."""
    held = threading.Event()
    release = threading.Event()

    def holder() -> None:
        fifo.with_mvar(lambda: (held.set(), release.wait(10)))

    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    return t, release


def test_fifo_serves_in_arrival_order() -> None:
    """The FIFO ``MVar ()`` serves waiters in arrival order (Update.hs:82-91)."""
    fifo = FifoMVar()
    order: list[int] = []
    holder, release = _hold(fifo)
    threads = []
    for i in range(5):

        def run(i: int = i) -> None:
            fifo.with_mvar(lambda: order.append(i))

        t = threading.Thread(target=run)
        t.start()
        threads.append(t)
        _wait(lambda n=i + 1: len(fifo._state.value[1]) == n)  # noqa: SLF001
    release.set()
    for t in [holder, *threads]:
        t.join(5)
    assert order == [0, 1, 2, 3, 4]


def test_cancelled_fifo_waiter_leaves_the_queue() -> None:
    """A waiter interrupted by an asynchronous exception does not hold up the FIFO (``withMVar`` is a bracket)."""
    fifo = FifoMVar()
    holder, release = _hold(fifo)

    def waiter() -> None:
        fifo.with_mvar(lambda: None)

    with_async(waiter, lambda _t: _wait(lambda: len(fifo._state.value[1]) == 1))  # noqa: SLF001
    assert fifo._state.value == (True, ())  # noqa: SLF001
    release.set()
    holder.join(5)
    assert fifo.with_mvar(lambda: "free") == "free"


def test_local_client_overtakes_queued_remote_adds() -> None:
    """Remote adds queue in the remote FIFO and then the shared one; local adds only in the shared one (Update.hs:93-110)."""
    h = Harness(override=100)
    for i in range(10):
        h.mempool.add_tx(REMOTE, _spend(i))
    env = h.mempool.mp_env
    done: list[str] = []

    def remote(i: int) -> None:
        h.mempool.add_tx(REMOTE, _spend(i))
        done.append(f"remote{i}")

    def local() -> None:
        h.mempool.add_tx(LOCAL, _spend(13, "c"))
        done.append("local")

    r1 = threading.Thread(target=remote, args=(10,))
    r1.start()  # holds both FIFOs, blocked on space
    _wait(lambda: env.mp_env_add_txs_all_fifo._state.value[0])  # noqa: SLF001
    r2 = threading.Thread(target=remote, args=(11,))
    r2.start()  # waits on the remote FIFO
    _wait(lambda: len(env.mp_env_add_txs_remote_fifo._state.value[1]) == 1)  # noqa: SLF001
    lt = threading.Thread(target=local)
    lt.start()  # waits on the shared FIFO only
    _wait(lambda: len(env.mp_env_add_txs_all_fifo._state.value[1]) == 1)  # noqa: SLF001
    h.mempool.remove_txs_even_if_valid([_spend(0).simple_gen_tx_id, _spend(1).simple_gen_tx_id])
    for t in (r1, lt):
        t.join(10)
    h.mempool.remove_txs_even_if_valid([_spend(2).simple_gen_tx_id])
    r2.join(10)
    assert done == ["remote10", "local", "remote11"]


# --------------------------------------------------------------------------
# Sync
# --------------------------------------------------------------------------


class _HookedInterface:
    """``mock_ledger_interface`` with a hook run on a forker's ``roforkerReadTables`` (or a forker error)."""

    def __init__(self, ledger_var: TVar) -> None:
        self.ledger_var = ledger_var
        self.forkers: list[m.MockForker] = []
        self.on_read: Callable[[], None] | None = None
        self.forker_errors = 0

    def __call__(self, _ledger_var: TVar) -> LedgerInterface:
        def get_current(tx: Any) -> MempoolLedgerDBView:
            st = tx.read(self.ledger_var)
            return MempoolLedgerDBView(
                m.SimpleLedgerState(st.simple_ledger_state, None), lambda: self._forker(st)
            )

        return LedgerInterface(get_current)

    def _forker(self, st: m.SimpleLedgerState) -> Any:
        if self.forker_errors:
            self.forker_errors -= 1
            return PointNotOnChain()
        hook_owner = self

        class Hooked(m.MockForker):
            def roforker_read_tables(self, keys: frozenset[Any]) -> dict[Any, Any]:
                hook = hook_owner.on_read
                if hook is not None:
                    hook_owner.on_read = None
                    hook()
                return super().roforker_read_tables(keys)

        f = Hooked(st)
        self.forkers.append(f)
        return f


def _hooked_harness(**kw: Any) -> tuple[Harness, _HookedInterface]:
    holder: dict[str, _HookedInterface] = {}

    def make(var: TVar) -> LedgerInterface:
        holder["i"] = _HookedInterface(var)
        return holder["i"](var)

    h = Harness(ledger_interface=make, **kw)
    return h, holder["i"]


def test_sync_swaps_in_the_new_forker_and_closes_the_old() -> None:
    """``modifyMVar_ forkerMVar (\\frkOld -> roforkerClose frkOld >> pure frk)`` (Update.hs:682)."""
    h, li = _hooked_harness()
    init_forker = li.forkers[0]
    h.mempool.add_tx(REMOTE, _spend(0))
    h.set_ledger(m.bump_tip)
    h.mempool.test_sync_with_ledger()
    assert init_forker.closed == 1
    assert h.mempool.mp_env.mp_env_forker.read() is li.forkers[-1]
    assert li.forkers[-1].closed == 0
    synced = h.of(TraceMempoolSynced)
    assert [type(e.edge).__name__ for e in synced] == ["RisingEdge", "FallingEdgeWith"]


def test_sync_retries_when_the_tip_moves() -> None:
    """A tip change during the off-lock work: close the forker, sync again (Update.hs:630-642)."""
    h, li = _hooked_harness()
    h.mempool.add_tx(REMOTE, _spend(0))
    h.set_ledger(m.bump_tip)
    li.on_read = lambda: h.set_ledger(m.bump_tip)
    snap = h.mempool.test_sync_with_ledger()
    stale, final = li.forkers[1], li.forkers[2]
    assert stale.closed == 1
    assert final.closed == 0 and h.mempool.mp_env.mp_env_forker.read() is final
    assert snap.snapshot_point == h.ledger_var.value.simple_ledger_state.mock_tip
    assert snap.snapshot_slot_no == snap.snapshot_point.slot + 1
    # encloseTimedWith wraps the whole goSync loop once (Update.hs:546).
    assert len(h.of(TraceMempoolSynced)) == 2


def test_sync_retries_when_a_removal_races_it() -> None:
    """A removal during the off-lock work bumps ``isRemovalCounter``; the sync retries (Common.hs:176-182)."""
    h, li = _hooked_harness()
    for i in range(3):
        h.mempool.add_tx(REMOTE, _spend(i))
    h.set_ledger(m.bump_tip)
    li.on_read = lambda: h.mempool.remove_txs_even_if_valid([_spend(1).simple_gen_tx_id])
    h.mempool.test_sync_with_ledger()
    # Not resurrected by the stale candidate.
    assert h.snapshot_ids() == [_spend(0).simple_gen_tx_id, _spend(2).simple_gen_tx_id]
    assert li.forkers[1].closed == 1
    assert (
        atomically(lambda tx: tx.read(h.mempool.mp_env.mp_env_state_var._tvar)).is_removal_counter
        == 1
    )  # noqa: SLF001


def test_sync_traces_tip_moved_on_forker_error() -> None:
    """``Left{} -> traceWith trcr TraceMempoolTipMovedBetweenSTMBlocks >> goSync`` (Update.hs:577-579)."""
    h, li = _hooked_harness()
    h.set_ledger(m.bump_tip)
    li.forker_errors = 2
    h.mempool.test_sync_with_ledger()
    assert len(h.of(TraceMempoolTipMovedBetweenSTMBlocks)) == 2


def test_init_retries_forker_error() -> None:
    """``initMempoolEnv`` loops while the forker cannot be opened (Common.hs:305-311)."""
    holder: dict[str, _HookedInterface] = {}

    def make(var: TVar) -> LedgerInterface:
        holder["i"] = _HookedInterface(var)
        holder["i"].forker_errors = 3
        return holder["i"](var)

    Harness(ledger_interface=make)
    assert holder["i"].forker_errors == 0 and len(holder["i"].forkers) == 1


def test_sync_catches_up_with_adds_off_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Txs added during the sync are reapplied as deltas, by ticket, keeping their tickets (Update.hs:633-683).

    With the delta cap at 1, the three txs added while the seed was being
    revalidated are reapplied off the lock (``revalidateTxsFor'``); the result
    equals a from-scratch revalidation of all txs, which shares the same
    implementation (Common.hs:437-440).
    """
    monkeypatch.setattr(update, "SYNC_DELTA_CAP", 1)
    h, li = _hooked_harness()
    ref, _ = _hooked_harness()
    for x in (h, ref):
        for i in range(3):
            x.mempool.add_tx(REMOTE, _spend(i))
    late = [_spend(i) for i in range(3, 6)]
    for tx in late:
        ref.mempool.add_tx(REMOTE, tx)
    for x in (h, ref):
        x.set_ledger(m.bump_tip)
    li.on_read = lambda: [h.mempool.add_tx(REMOTE, tx) for tx in late]
    h.mempool.test_sync_with_ledger()
    ref.mempool.test_sync_with_ledger()
    assert h.snapshot_tuples() == ref.snapshot_tuples()
    assert [t for _, t, _ in h.snapshot_tuples()] == [1, 2, 3, 4, 5, 6]
    is_h = h.mempool.mp_env.mp_env_state_var._tvar.value  # noqa: SLF001
    is_r = ref.mempool.mp_env.mp_env_state_var._tvar.value  # noqa: SLF001
    assert is_h.is_tx_values == is_r.is_tx_values
    assert is_h.is_tx_keys == is_r.is_tx_keys
    assert is_h.is_last_ticket_no == 6


class _GrowingCapacity(m.SimpleBlockMempool):
    """Block capacity 512 + 100 bytes per tip slot, so a sync changes the mempool capacity."""

    def block_capacity_tx_measure(self, cfg: Any, st: Any) -> TxMeasure:
        tip = self.get_tip(st)
        extra = 0 if not hasattr(tip, "slot") else 100 * tip.slot
        return TxMeasure(ByteSize32(512 + extra), TrivialTxMeasurePhase2())


def test_sync_traces_capacity_change() -> None:
    """``TraceMempoolCapacityChanged`` when the committed capacity differs (Update.hs:678-680)."""
    h = Harness(inst=_GrowingCapacity())
    before = atomically(h.mempool.get_capacity)
    h.set_ledger(m.bump_tip)  # tip slot 0 -> 1
    h.mempool.test_sync_with_ledger()
    (ev,) = h.of(TraceMempoolCapacityChanged)
    assert ev.before == before
    assert ev.after == atomically(h.mempool.get_capacity)
    assert ev.after.tx_measure_byte_size().un_byte_size32 == 2 * (512 + 100)
    h.mempool.test_sync_with_ledger()
    assert len(h.of(TraceMempoolCapacityChanged)) == 1


def test_watcher_syncs_on_every_tip_change() -> None:
    """``forkSyncStateOnTipPointChange``: a linked watcher on the LedgerDB tip, initial ``Nothing`` (Init.hs:64-82)."""
    with with_registry() as reg:
        h = Harness(without_sync_thread=False, registry=reg)
        # wInitial = Nothing: the watcher syncs once at start.
        _wait(lambda: len(h.of(TraceMempoolSynced)) >= 2)
        tx = _spend(0)
        h.mempool.add_tx(REMOTE, tx)
        rival = _tx([(FAN_OUT.simple_gen_tx_id, 0)], [("e", 50)])
        h.set_ledger(lambda s: m.apply_tx_to_ledger(CFG, s, rival))
        _wait(lambda: h.snapshot_ids() == [])
        snap = atomically(h.mempool.get_snapshot)
        assert snap.snapshot_point == h.ledger_var.value.simple_ledger_state.mock_tip


def test_snapshot_for_does_not_change_the_mempool() -> None:
    """``getSnapshotFor`` revalidates a copy (Query.hs:29-50)."""
    h = Harness()
    h.mempool.add_tx(REMOTE, _spend(0, "b"))
    before = h.mempool.mp_env.mp_env_state_var._tvar.value  # noqa: SLF001
    st = h.ledger_var.value
    rival = _tx([(FAN_OUT.simple_gen_tx_id, 0)], [("e", 50)])
    st2 = m.apply_tx_to_ledger(CFG, st, rival)
    slot = st2.simple_ledger_state.mock_tip.slot + 1
    ticked = INST.apply_chain_tick(CFG, slot, m.SimpleLedgerState(st2.simple_ledger_state, None))
    vals = st2.simple_ledger_tables
    snap = h.mempool.get_snapshot_for(
        slot, ticked, lambda keys: {k: vals[k] for k in keys if k in vals}
    )
    assert snap.snapshot_txs == []
    assert h.mempool.mp_env.mp_env_state_var._tvar.value is before  # noqa: SLF001


def test_remove_requires_non_empty() -> None:
    """``removeTxsEvenIfValid :: NE.NonEmpty (GenTxId blk) -> m ()`` (API.hs:177-178)."""
    h = Harness()
    with pytest.raises(ValueError):
        h.mempool.remove_txs_even_if_valid([])


def test_remove_unknown_id_keeps_the_removal_counter() -> None:
    """``newGen`` bumps only when a tx left (Update.hs:481-486)."""
    h = Harness()
    h.mempool.add_tx(REMOTE, _spend(0))
    h.mempool.remove_txs_even_if_valid([b"\x00" * 32])
    assert h.mempool.mp_env.mp_env_state_var._tvar.value.is_removal_counter == 0  # noqa: SLF001
    h.mempool.remove_txs_even_if_valid([_spend(0).simple_gen_tx_id])
    assert h.mempool.mp_env.mp_env_state_var._tvar.value.is_removal_counter == 1  # noqa: SLF001


def test_exception_in_validation_puts_the_state_back() -> None:
    """``withTMVarAnd`` puts the original state back on an exception (Util/STM.hs:256-263)."""

    class Boom(m.SimpleBlockMempool):
        def apply_tx(self, *args: Any) -> Any:
            raise RuntimeError("boom")

    h = Harness(inst=Boom())
    before = h.mempool.mp_env.mp_env_state_var._tvar.value  # noqa: SLF001
    with pytest.raises(RuntimeError):
        h.mempool.add_tx(LOCAL, _spend(0))
    assert h.mempool.mp_env.mp_env_state_var._tvar.value is before  # noqa: SLF001
    # Neither FIFO stays taken.
    env = h.mempool.mp_env
    assert env.mp_env_add_txs_all_fifo._state.value == (False, ())  # noqa: SLF001
    assert env.mp_env_add_txs_remote_fifo._state.value == (False, ())  # noqa: SLF001
