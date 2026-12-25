"""The public masked-section API of ``vibe.core.resource_registry`` and the STM locks on it (m7.8.7c).

Haskell sources (not vendored; GHC base and io-classes at the versions
cardano-node 11.2.4 builds with):

* ``mask_``, ``throwTo``: GHC base ``Control.Exception``. A ``throwTo`` to a
  masked thread is delivered when the thread unmasks, or when it blocks in an
  *interruptible* operation; a blocking STM ``retry`` (``atomically``) and a
  blocking ``takeMVar`` are interruptible, and an operation that does not
  block is not interrupted.
* ``generalBracket``: io-classes ``Control.Monad.Class.MonadThrow``:
  ``generalBracket acquire release use = mask $ \\unmasked -> do
  { resource <- acquire; b <- unmasked (use resource) `catch` \\e ->
  do { _ <- release resource (ExitCaseException e); throwIO e };
  c <- release resource (ExitCaseSuccess b); return (b, c) }``.
* ``withTMVarAnd``: ouroboros-consensus 88ae3dbc
  ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/STM.hs:236-264``,
  a ``generalBracket`` whose acquire takes the ``TMVar`` (with a guard) and
  whose release puts back the new state on success and the original one on
  an exception.

The every-bytecode tests run the bracket under ``sys.settrace`` with opcode
events and throw ``AsyncCancelled`` at one bytecode per run, for every
bytecode of the call, the way ``_throw_to`` delivers it: raised at once in
an unmasked thread, kept for the thread to raise itself in a masked one. After
each run the ``TMVar`` must be full, which ``generalBracket`` guarantees in
Haskell. The mempool's FIFOs and ``addTx`` get the same test in
``packages/vibe-cardano/tests/mempool/test_mempool_masked_locks.py``.
"""

from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.core import resource_registry as rr
from vibe.core.resource_registry import (
    AsyncCancelled,
    ExitCaseException,
    ExitCaseSuccess,
    general_bracket,
    masked,
)
from vibe.core.stm import (
    BLOCKING,
    TMVar,
    atomically,
    is_empty_tmvar,
    put_tmvar,
    read_tmvar,
    take_tmvar,
    with_tmvar_and,
)

_TRACED = {
    str(Path(rr.__file__).resolve()),
    str(Path(sys.modules["vibe.core.stm"].__file__).resolve()),  # type: ignore[arg-type]
    str(Path(__file__).resolve()),
}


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
    """What ``_throw_to`` does to this thread: raise now if unmasked, else defer.

    ``_throw_to`` to a masked thread stores the exception for the thread to
    raise itself at its next unmasked or interruptible point; to an unmasked
    thread it is raised at the thread's next bytecode.
    """
    me = threading.get_ident()
    if rr._mask_depth.get(me):  # noqa: SLF001
        rr._deferred[me] = exc  # noqa: SLF001
        return
    raise exc


def _run_with_throw_at(n: int, call: Callable[[], Any], files: set[str]) -> tuple[bool, Any]:
    """Run ``call`` and throw ``AsyncCancelled`` at its ``n``-th traced bytecode.

    Returns ``(thrown, result_or_exception)``: ``thrown`` is false once ``n``
    is past the last bytecode (the call ran to its end untouched).
    """
    count = 0
    thrown = False

    def tracer(frame: Any, event: str, _arg: Any) -> Any:
        nonlocal count, thrown
        if _stm_internal(frame.f_code) or frame.f_code.co_filename not in files:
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


def _every_bytecode(call: Callable[[], Any], check: Callable[[Any], None], files: set[str]) -> int:
    """Throw at every traced bytecode of ``call`` in turn; ``check`` the state after each run."""
    me = threading.get_ident()
    n = 0
    while True:
        n += 1
        thrown, out = _run_with_throw_at(n, call, files)
        # A deferred exception is always delivered, and the mask always ends.
        assert me not in rr._deferred, n  # noqa: SLF001
        assert me not in rr._mask_depth, n  # noqa: SLF001
        check(out)
        if not thrown:
            return n


# --------------------------------------------------------------------------
# mask_ and throwTo
# --------------------------------------------------------------------------


def _throw_after(target: int, delay: float) -> threading.Thread:
    t = threading.Thread(
        target=lambda: (time.sleep(delay), rr._throw_to(target, AsyncCancelled()))
    )  # noqa: SLF001
    t.start()
    return t


def test_masked_defers_a_throw_until_the_block_ends() -> None:
    """``mask_``: a ``throwTo`` to a masked thread is delivered when it unmasks (GHC base)."""
    done: list[str] = []

    def body() -> None:
        me = threading.get_ident()
        try:
            with masked():
                _throw_after(me, 0.0).join()
                done.append("rest of the masked block ran")
            done.append("after the block")  # pragma: no cover - the throw lands first
        except AsyncCancelled:
            done.append("delivered at the unmask")

    t = threading.Thread(target=body)
    t.start()
    t.join(10)
    assert done == ["rest of the masked block ran", "delivered at the unmask"]


def test_a_blocked_masked_stm_take_stays_interruptible() -> None:
    """Under ``mask`` a blocking ``retry`` is interruptible: the throw ends the wait, nothing is taken."""
    var = TMVar()  # empty: the take blocks
    got: list[Any] = []

    def body() -> None:
        try:
            with masked():
                atomically(lambda tx: take_tmvar(tx, var), max_retries=BLOCKING)
        except AsyncCancelled as exc:
            got.append(exc)

    t = threading.Thread(target=body)
    t.start()
    time.sleep(0.1)
    start = time.monotonic()
    rr._throw_to(t.ident, AsyncCancelled())  # type: ignore[arg-type]  # noqa: SLF001
    t.join(5)
    assert not t.is_alive()
    assert len(got) == 1
    assert time.monotonic() - start < 0.5  # woken at once, not after the 1 s re-check
    assert atomically(lambda tx: is_empty_tmvar(tx, var))


def test_a_masked_stm_take_that_does_not_block_is_not_interrupted() -> None:
    """An interruptible operation that does not block is not interrupted (GHC base ``mask``)."""
    var = TMVar("state")
    me = threading.get_ident()
    with pytest.raises(AsyncCancelled):
        with masked():
            rr._deferred[me] = AsyncCancelled()  # noqa: SLF001  # thrown while masked
            value = atomically(lambda tx: take_tmvar(tx, var), max_retries=BLOCKING)
            assert value == "state"
            atomically(lambda tx: put_tmvar(tx, var, value))
    assert atomically(lambda tx: read_tmvar(tx, var)) == "state"


def test_unmasked_stm_retry_is_unchanged() -> None:
    """Without a mask the throw lands as before (``PyThreadState_SetAsyncExc``)."""
    var = TMVar()
    got: list[Any] = []

    def body() -> None:
        try:
            atomically(lambda tx: take_tmvar(tx, var), max_retries=BLOCKING)
        except AsyncCancelled as exc:
            got.append(exc)

    t = threading.Thread(target=body)
    t.start()
    time.sleep(0.1)
    rr._throw_to(t.ident, AsyncCancelled())  # type: ignore[arg-type]  # noqa: SLF001
    t.join(5)
    assert len(got) == 1


# --------------------------------------------------------------------------
# generalBracket
# --------------------------------------------------------------------------


def test_general_bracket_success_releases_with_the_result() -> None:
    """``ExitCaseSuccess b``: the release sees the use's result; ``(b, c)`` is returned."""
    log: list[Any] = []
    out = general_bracket(
        lambda: log.append("acquire") or "r",
        lambda r, ec: log.append(("release", r, ec)) or "c",
        lambda r: log.append(("use", r)) or "b",
    )
    assert out == ("b", "c")
    assert log == ["acquire", ("use", "r"), ("release", "r", ExitCaseSuccess("b"))]


def test_general_bracket_exception_releases_and_rethrows() -> None:
    """``ExitCaseException e``: release, then ``throwIO e``."""
    log: list[Any] = []
    boom = ValueError("boom")

    def use(_r: str) -> str:
        raise boom

    with pytest.raises(ValueError) as info:
        general_bracket(lambda: "r", lambda r, ec: log.append((r, ec)), use)
    assert info.value is boom
    assert log == [("r", ExitCaseException(boom))]


def test_general_bracket_acquire_failure_runs_no_release() -> None:
    """An exception in ``acquire`` propagates; nothing was acquired, so nothing is released."""
    log: list[Any] = []

    def acquire() -> str:
        raise KeyError("acq")

    with pytest.raises(KeyError):
        general_bracket(acquire, lambda r, ec: log.append(r), lambda r: r)
    assert log == []
    assert threading.get_ident() not in rr._mask_depth  # noqa: SLF001


def test_general_bracket_masks_acquire_and_release_not_use() -> None:
    """``mask $ \\unmasked -> ...``: acquire and release masked, ``use`` in the caller's state."""
    me = threading.get_ident()
    seen: dict[str, bool] = {}
    general_bracket(
        lambda: seen.__setitem__("acquire", bool(rr._mask_depth.get(me))),  # noqa: SLF001
        lambda _r, _ec: seen.__setitem__("release", bool(rr._mask_depth.get(me))),  # noqa: SLF001
        lambda _r: seen.__setitem__("use", bool(rr._mask_depth.get(me))),  # noqa: SLF001
    )
    assert seen == {"acquire": True, "use": False, "release": True}
    with masked():  # a masked caller stays masked in ``use``
        general_bracket(
            lambda: None,
            lambda _r, _ec: None,
            lambda _r: seen.__setitem__("use", bool(rr._mask_depth.get(me))),  # noqa: SLF001
        )
    assert seen["use"] is True


def test_a_throw_during_acquire_lands_as_use_starts_and_is_released() -> None:
    """A throw during the masked acquire is delivered by ``unmasked``, inside the ``catch``: released."""
    me = threading.get_ident()
    log: list[str] = []

    def acquire() -> None:
        rr._deferred[me] = AsyncCancelled()  # noqa: SLF001
        log.append("acquire")

    with pytest.raises(AsyncCancelled):
        general_bracket(
            acquire, lambda _r, _ec: log.append("release"), lambda _r: log.append("use")
        )
    # Delivered when ``unmasked`` restores the caller's state, before ``use``:
    # the use is interrupted at once, so the release sees an exception.
    assert log == ["acquire", "release"]


# --------------------------------------------------------------------------
# withTMVarAnd at every bytecode
# --------------------------------------------------------------------------


def test_with_tmvar_and_never_leaves_the_tmvar_empty() -> None:
    """``withTMVarAnd`` is a ``generalBracket`` (Util/STM.hs:243-264): a throw at any bytecode puts a value back.

    On the old ``with_tmvar_and`` (no mask) a throw between the committed take
    and the ``try`` left the ``TMVar`` empty.
    """
    var = TMVar(0)

    def call() -> Any:
        return with_tmvar_and(var, lambda _tx, a: a, lambda a, _g: ("r", a + 1))

    def check(out: Any) -> None:
        value = atomically(lambda tx: None if is_empty_tmvar(tx, var) else read_tmvar(tx, var))
        assert value is not None, "the TMVar was left empty"
        if out == "r":
            assert value >= 1

    runs = _every_bytecode(call, check, _TRACED)
    assert runs > 50  # every bytecode of take, use and put was hit
