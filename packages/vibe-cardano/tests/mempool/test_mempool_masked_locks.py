"""The mempool's state ``TMVar`` and FIFO locks under a throw at every bytecode (m7.8.7c).

Haskell (ouroboros-consensus 88ae3dbc, 5.5.0.0, under
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``):

* ``Mempool/Update.hs:98-110``: a remote add runs ``withMVar remoteFifo $ \\()
  -> withMVar allFifo $ \\() -> implAddTx'``, a local one only the second;
  ``withMVar`` is a bracket (GHC base ``Control.Concurrent.MVar``: ``mask $
  \\restore -> do { a <- takeMVar m; b <- restore (io a) `onException` putMVar
  m a; putMVar m a; return b }``), so a ``killThread`` can never leave a
  FIFO held;
* ``Util/STM.hs:243-264``: ``withTMVarAnd``, the state lock of every add, a
  ``generalBracket``: the ``TMVar`` is never left empty.

Each test runs the operation under ``sys.settrace`` with opcode events and
throws ``AsyncCancelled`` at one bytecode per run, as ``_throw_to`` delivers
it (raised at once in an unmasked thread, kept for the thread to raise itself
in a masked one), for every bytecode of ``vibe.core.stm``,
``vibe.core.resource_registry`` and ``vibe.cardano.mempool.update`` the
operation runs. After each run both FIFOs must be free, with no waiter left
queued, and the state ``TMVar`` full. On the m7.8.7a/b code the throw could
land between a committed take and the ``try`` that restores it.
"""

from __future__ import annotations

import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vibe.cardano.mempool import update
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    MempoolTxAdded,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool_without_sync_thread
from vibe.cardano.testing import mock_ledger as m
from vibe.core import resource_registry as rr
from vibe.core import stm
from vibe.core.resource_registry import AsyncCancelled
from vibe.core.stm import TVar, atomically, is_empty_tmvar

REMOTE = AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
LOCAL = AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
INST = m.SimpleBlockMempool()
CFG = m.MockConfig()
FILES = {str(Path(mod.__file__).resolve()) for mod in (rr, stm, update)}  # type: ignore[arg-type]


#: The STM's own commit machinery: ``atomically`` and the ``TVar`` and
#: ``Transaction`` methods. Not injected into: their ``with lock:`` blocks
#: are only safe at the points CPython delivers an asynchronous exception
#: (calls, backward jumps, function entry), not at every bytecode, and
#: Haskell's ``atomically`` is atomic by construction. What is under test is
#: the bracket around them.
def _stm_internal(code: Any) -> bool:
    return code.co_qualname == "atomically" or code.co_qualname.startswith(
        ("TVar.", "Transaction.", "atomically.")
    )


def _deliver_like_throw_to(exc: BaseException) -> None:
    """``_throw_to`` to this thread: raised now if unmasked, kept for the thread if masked."""
    me = threading.get_ident()
    if rr._mask_depth.get(me):  # noqa: SLF001
        rr._deferred[me] = exc  # noqa: SLF001
        return
    raise exc


def _run_with_throw_at(n: int, call: Callable[[], Any]) -> tuple[bool, Any]:
    count = 0
    thrown = False

    def tracer(frame: Any, event: str, _arg: Any) -> Any:
        nonlocal count, thrown
        if _stm_internal(frame.f_code) or frame.f_code.co_filename not in FILES:
            return None
        frame.f_trace_opcodes = True
        if event == "opcode" and not thrown:
            count += 1
            if count == n:
                thrown = True
                _deliver_like_throw_to(AsyncCancelled())
        return tracer

    sys.settrace(tracer)
    try:
        out: Any = call()
    except AsyncCancelled as exc:
        out = exc
    finally:
        sys.settrace(None)
    return thrown, out


def _every_bytecode(call: Callable[[], Any], check: Callable[[Any], None]) -> int:
    me = threading.get_ident()
    n = 0
    while True:
        n += 1
        thrown, out = _run_with_throw_at(n, call)
        assert me not in rr._deferred, n  # noqa: SLF001
        assert me not in rr._mask_depth, n  # noqa: SLF001
        check(out)
        if not thrown:
            return n


def _fifo_free(fifo: update.FifoMVar) -> bool:
    return fifo._state.value == (False, ())  # noqa: SLF001


def test_fifo_mvar_is_released_whatever_bytecode_a_throw_hits() -> None:
    """``withMVar`` (Update.hs:98-110): a throw anywhere leaves the FIFO free and its queue empty."""
    fifo = update.FifoMVar()
    ran: list[int] = []

    def check(out: Any) -> None:
        assert _fifo_free(fifo)
        assert out == "done" or isinstance(out, AsyncCancelled)

    runs = _every_bytecode(lambda: fifo.with_mvar(lambda: ran.append(1) or "done"), check)
    assert runs > 50
    assert ran  # the body ran in the runs the throw missed or hit late


def _genesis_in(ix: int) -> tuple[bytes, int]:
    return (m.mock_tx_id(m.genesis_tx(m.mk_addr_dist(5))), ix)


FAN_OUT = m.mk_simple_gen_tx(
    m.MockTx(m.DO_NOT_EXPIRE, frozenset([_genesis_in(0)]), (("a", 50),) * 20)
)


def _mempool() -> MempoolImpl:
    st0 = m.apply_tx_to_ledger(CFG, m.test_init_ledger(), FAN_OUT)
    return open_mempool_without_sync_thread(
        INST,
        m.mock_ledger_interface(TVar(st0)),
        CFG,
        NoMempoolCapacityBytesOverride(),
        None,
        lambda _ev: None,
    )


def _spend(ix: int) -> m.SimpleGenTx:
    return m.mk_simple_gen_tx(
        m.MockTx(m.DO_NOT_EXPIRE, frozenset([(FAN_OUT.simple_gen_tx_id, ix)]), (("b", 50),))
    )


def _check_released(holder: list[MempoolImpl], outcomes: list[Any]) -> Callable[[Any], None]:
    """Both FIFOs free, the state ``TMVar`` full; then a fresh mempool for the next run."""

    def check(out: Any) -> None:
        env = holder[0].mp_env
        assert _fifo_free(env.mp_env_add_txs_remote_fifo)
        assert _fifo_free(env.mp_env_add_txs_all_fifo)
        assert not atomically(lambda tx: is_empty_tmvar(tx, env.mp_env_state_var))
        assert isinstance(out, (MempoolTxAdded, AsyncCancelled)), out
        outcomes.append(out)
        holder[0] = _mempool()

    return check


def test_remote_add_releases_both_fifos_and_the_state_whatever_bytecode_a_throw_hits() -> None:
    """A remote ``addTx``: ``withMVar remoteFifo``, ``withMVar allFifo``, ``withTMVarAnd`` (Update.hs:98-104, 196-205).

    Each run adds the same valid tx to a fresh mempool; the run the throw
    misses adds it.
    """
    holder = [_mempool()]
    outcomes: list[Any] = []
    runs = _every_bytecode(
        lambda: holder[0].add_tx(REMOTE, _spend(0)), _check_released(holder, outcomes)
    )
    assert runs > 200
    assert isinstance(outcomes[-1], MempoolTxAdded)


def test_local_add_releases_the_shared_fifo_and_the_state_whatever_bytecode_a_throw_hits() -> None:
    """A local ``addTx`` holds only the shared FIFO (Update.hs:105-110)."""
    holder = [_mempool()]
    outcomes: list[Any] = []
    runs = _every_bytecode(
        lambda: holder[0].add_tx(LOCAL, _spend(0)), _check_released(holder, outcomes)
    )
    assert runs > 100
    assert isinstance(outcomes[-1], MempoolTxAdded)
