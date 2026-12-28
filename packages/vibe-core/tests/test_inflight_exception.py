"""A throw that arrives while a bracket cleans up after an exception (m7.8.16c, VNODE-660).

GHC semantics (base ``Control.Exception``, not vendored):

* ``catch`` runs its handler with asynchronous exceptions masked, and
  ``generalBracket``'s handler is a ``catch``: the release runs masked, then
  ``throwIO e`` rethrows the exception ``use`` raised;
* a ``throwTo`` to a masked thread is delivered when the thread unmasks, or
  when it blocks in an interruptible operation (a ``takeMVar`` or STM
  ``retry`` that has to wait), and never if the thread finishes masked:
  ``throwTo`` then returns;
* an exception propagating out of a ``mask`` does not unmask on the way: the
  next ``catch``'s handler runs masked too, so a throw pending since the
  release is delivered only when the handler that catches ``e`` returns (or,
  if that handler throws, when the last handler of the chain does);
* ``uninterruptibleMask`` holds a ``throwTo`` across blocking operations as
  well; when it ends inside ``mask`` the throw stays pending.

``generalBracket`` is io-classes' (``Control.Monad.Class.MonadThrow``), and a
forked thread records its outcome as io-classes' ``async`` does: ``mask $
\\restore -> fork $ try (restore action) >>= putTMVar var``, so the thread
ends masked. network-mux relies on all of this: a mini-protocol that kills a
sibling while it cleans up after its own failure rethrows its own exception,
which the mux keeps for the layer above
(``vendor/ouroboros-network/network-mux/src/Network/Mux.hs:1036-1047`` and
``536-546``; ``bracketFetchClient``,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientRegistry.hs:157-207``).

Each scenario runs one thread with a body around ``general_bracket`` and a
thrower that throws ``AsyncCancelled`` at a point the body chooses, and
records what the bracket's catcher saw, the events in order, what ended the
body and where the throw was delivered. ``EXPECTED`` is GHC's result, worked
out from the rules above; ``masked_handler_order.hs`` (``fixtures/ghc/``)
runs the same scenarios in GHC, and ``test_vibe_matches_the_ghc_vector``
compares with its captured output once ``capture_masked_handler_order.sh``
has been run.

One step differs by construction (vibe-only): GHC delivers a held throw the
moment the handler returns, but a Python handler gives no such signal. vibe
delivers it at the thread's next unmasked point of
``vibe.core.resource_registry`` (a mask's end, an interruptible wait), or,
for a thread that reaches none, from the held-throw watcher within
milliseconds. The scenario bodies therefore pass such a point right after
the handler (``_unmasked_point``), and
``test_a_held_throw_reaches_a_thread_that_passes_no_unmasked_point`` checks
the watcher.
"""

from __future__ import annotations

import dis
import json
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled, MaskedLock, general_bracket, masked
from vibe.core.stm import BLOCKING, TMVar, atomically, put_tmvar, read_tmvar

pytestmark = pytest.mark.unit

GHC_VECTOR = Path(__file__).parent / "fixtures" / "ghc" / "masked_handler_order.json"
_BOUND_S = 5.0


class SyncError(Exception):
    """The GHC program's ``Sync``: ``E`` (from ``use``), ``R`` (from a release), ``F`` (a handler's)."""

    def __init__(self, tag: str) -> None:
        super().__init__(tag)
        self.tag = tag


def _name(exc: BaseException) -> str:
    if isinstance(exc, SyncError):
        return exc.tag
    if isinstance(exc, AsyncCancelled):
        return "T"
    return f"other:{exc!r}"


def _unmasked_point() -> None:
    """The thread's next unmasked point after a handler: a mask that ends at once."""
    with masked():
        pass


def _bounded_wait(cond: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + _BOUND_S
    while not cond():
        assert time.monotonic() < deadline, what
        time.sleep(0.001)


class _Env:
    """One scenario's thrower and log; the body runs in a ``_OSThread`` (``async``)."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.target: int | None = None
        self._go = threading.Event()
        self._thrown = threading.Event()
        self.proceed = TMVar()
        self.thrower = threading.Thread(target=self._throw, name="thrower", daemon=True)

    def _throw(self) -> None:
        assert self._go.wait(_BOUND_S)
        assert self.target is not None
        rr._throw_to(self.target, AsyncCancelled())  # noqa: SLF001
        self._thrown.set()

    def log(self, event: str) -> None:
        self.events.append(event)

    def throw_pending(self) -> None:
        """In a masked release: have the throw made, and wait until it is pending (deferred)."""
        self._go.set()
        assert self._thrown.wait(_BOUND_S)  # a C wait: the masked thread is not interrupted

    def throw_while_blocked(self) -> None:
        """``uninterruptibleMask_``: wait while the throw arrives; it is held, then handed back.

        The shape of ``vibe.cardano.network.keepalive_registry._Uninterruptible``
        (``atomically`` keeps the first throw and waits again; ``hand_back``
        gives it to the enclosing mask), written out so that vibe-core's tests
        do not import vibe-cardano.
        """
        held: BaseException | None = None
        self._go.set()
        while True:
            try:
                atomically(lambda tx: read_tmvar(tx, self.proceed), max_retries=BLOCKING)
                break
            except SystemExit as exc:  # the throw, raised by the interruptible retry
                if held is None:
                    held = exc
        self.log("uninterruptible_wait_end")
        assert held is not None, "the wait never took the throw"
        rr._hand_back_to_mask(held)  # noqa: SLF001

    def release_proceed_once_held(self) -> None:
        """The releaser: once the throw has been taken by the uninterruptible wait, let it end."""
        assert self._thrown.wait(_BOUND_S)
        target = self.target
        _bounded_wait(lambda: target not in rr._deferred, "the wait never took the throw")  # noqa: SLF001
        atomically(lambda tx: put_tmvar(tx, self.proceed, ()))

    def throw_while_interruptible(self) -> None:
        """A blocking STM ``retry`` under the release's mask: interruptible, the throw lands."""
        self._go.set()
        atomically(lambda tx: read_tmvar(tx, self.proceed), max_retries=BLOCKING)


def _catcher(
    env: _Env, tag: str, action: Callable[[], Any], in_handler: Callable[[], None] | None = None
) -> None:
    try:
        action()
    except BaseException as exc:  # the scenarios' catcher of the bracket
        env.log(f"{tag}_saw:{_name(exc)}")
        if in_handler is not None:
            in_handler()
            env.log(f"{tag}_body_done")
        env.log(f"{tag}_end")


def _bracket_e(env: _Env, tag: str, in_release: Callable[[], None]) -> None:
    def release(_r: Any, _ec: Any) -> None:
        env.log(f"{tag}release_start")
        in_release()
        env.log(f"{tag}release_end")

    def use(_r: Any) -> None:
        raise SyncError("E")

    general_bracket(lambda: None, release, use)


def _s1(env: _Env) -> None:
    _catcher(env, "handler", lambda: _bracket_e(env, "", env.throw_pending))
    _unmasked_point()
    env.log("after_handler")


def _s2(env: _Env) -> None:
    _bracket_e(env, "", env.throw_pending)


def _s3(env: _Env) -> None:
    def in_release() -> None:
        env.throw_pending()
        raise SyncError("R")

    _catcher(env, "handler", lambda: _bracket_e(env, "", in_release))
    _unmasked_point()
    env.log("after_handler")


def _s4(env: _Env) -> None:
    def release(_r: Any, _ec: Any) -> None:
        env.log("release_start")
        env.throw_pending()
        env.log("release_end")

    _catcher(
        env,
        "handler",
        lambda: general_bracket(lambda: None, release, lambda _r: env.log("use_returned")),
    )
    _unmasked_point()
    env.log("after_handler")


def _s5(env: _Env) -> None:
    releaser = threading.Thread(target=env.release_proceed_once_held, daemon=True)
    releaser.start()
    _catcher(env, "handler", lambda: _bracket_e(env, "", env.throw_while_blocked))
    _unmasked_point()
    env.log("after_handler")


def _s6(env: _Env) -> None:
    _catcher(env, "handler", lambda: _bracket_e(env, "", env.throw_while_interruptible))
    _unmasked_point()
    env.log("after_handler")


def _s7(env: _Env) -> None:
    def outer_release(_r: Any, _ec: Any) -> None:
        env.log("outer_release_start")
        env.log("outer_release_end")

    _catcher(
        env,
        "handler",
        lambda: general_bracket(
            lambda: None, outer_release, lambda _r: _bracket_e(env, "inner_", env.throw_pending)
        ),
    )
    _unmasked_point()
    env.log("after_handler")


def _s8(env: _Env) -> None:
    def inner() -> None:
        try:
            _bracket_e(env, "", env.throw_pending)
        except BaseException as exc:
            env.log(f"handler_saw:{_name(exc)}")
            raise SyncError("F") from None

    _catcher(env, "handler2", inner)
    _unmasked_point()
    env.log("after_handler")


def _with_handler_body(in_handler: Callable[[], None]) -> Callable[[_Env], None]:
    """s1, with ``in_handler`` run inside the catcher's handler (GHC: still masked there).

    The hold must last through the whole handler, whatever it does that is
    not an interruptible wait: a mask that ends inside it (``mask_``), a
    free lock (a ``takeMVar`` on a full ``MVar`` does not block, so it is not
    interruptible), or plain work for longer than the held-throw watcher's
    poll (wave 8.16c review F4).
    """

    def scenario(env: _Env) -> None:
        _catcher(env, "handler", lambda: _bracket_e(env, "", env.throw_pending), in_handler)
        _unmasked_point()
        env.log("after_handler")

    return scenario


def _mask_inside() -> None:
    with masked():
        pass


_FREE_LOCK = MaskedLock()


def _free_lock_inside() -> None:
    with _FREE_LOCK:
        pass


_SPIN_S = 0.1  # five times the held-throw watcher's longest poll


def _spin_inside() -> None:
    start = time.monotonic()
    while time.monotonic() - start < _SPIN_S:
        pass


SCENARIOS: dict[str, Callable[[_Env], None]] = {
    "s1_throw_during_release_after_e": _s1,
    "s2_thread_ends_masked": _s2,
    "s3_release_raises_r": _s3,
    "s4_release_after_success": _s4,
    "s5_uninterruptible_wait_in_release": _s5,
    "s6_interruptible_wait_in_release": _s6,
    "s7_nested_brackets": _s7,
    "s8_handler_raises_f": _s8,
    "s9_handler_masks_inside": _with_handler_body(_mask_inside),
    "s10_handler_takes_a_free_lock": _with_handler_body(_free_lock_inside),
    "s11_handler_runs_long": _with_handler_body(_spin_inside),
}


def _delivered(events: list[str], outcome: str) -> str:
    """Where the throw was delivered (the same rule as ``masked_handler_order.hs``)."""
    saw_t = any(e.endswith(":T") for e in events)
    if not saw_t and outcome != "T":
        return "never"
    if saw_t and not any(e.endswith("release_end") for e in events):
        return "in_release"
    if saw_t:
        return "at_bracket_exit"
    return "after_handler"


def _caught(events: list[str]) -> str | None:
    for e in events:
        if e.startswith("handler_saw:"):
            return e.removeprefix("handler_saw:")
    return None


def run_scenario(sid: str) -> dict[str, Any]:
    """Run scenario ``sid`` in a fresh linked-thread runner; return the GHC program's record."""
    env = _Env()
    thread = rr._OSThread(sid, lambda: SCENARIOS[sid](env))  # noqa: SLF001
    thread.start()
    _bounded_wait(lambda: thread._thread.ident is not None, "the thread did not start")  # noqa: SLF001
    env.target = thread._thread.ident  # noqa: SLF001
    env.thrower.start()
    assert thread._done.wait(_BOUND_S), f"{sid}: the thread did not finish"  # noqa: SLF001
    env.thrower.join(_BOUND_S)
    assert not env.thrower.is_alive(), f"{sid}: the throw never returned"
    target = env.target
    # Nothing is left pending for the ended thread (GHC: a throwTo to a
    # finished thread returns, and nothing is delivered later).
    _bounded_wait(lambda: not thread._thread.is_alive(), "the thread did not end")  # noqa: SLF001
    assert target not in rr._deferred, sid  # noqa: SLF001
    assert target not in rr._held, sid  # noqa: SLF001
    assert target not in rr._in_flight, sid  # noqa: SLF001
    exc = thread._exception  # noqa: SLF001
    outcome = "returned" if exc is None else _name(exc)
    events = list(env.events)
    return {
        "id": sid,
        "caught": _caught(events),
        "events": events,
        "outcome": outcome,
        "delivered": _delivered(events, outcome),
        "throw_returned": True,
    }


#: GHC's results, from the semantics in the module docstring.
EXPECTED: dict[str, dict[str, Any]] = {
    # The throw lands in the release while E propagates: the catcher sees E;
    # the throw is delivered when the (masked) handler returns.
    "s1_throw_during_release_after_e": {
        "caught": "E",
        "events": ["release_start", "release_end", "handler_saw:E", "handler_end"],
        "outcome": "T",
        "delivered": "after_handler",
    },
    # The thread's own outcome recording is the catcher (async's try, masked):
    # the outcome is E, the thread ends masked, the throw is never delivered.
    "s2_thread_ends_masked": {
        "caught": None,
        "events": ["release_start", "release_end"],
        "outcome": "E",
        "delivered": "never",
    },
    # The release itself raises R: R replaces E; the throw waits for R's handler.
    "s3_release_raises_r": {
        "caught": "R",
        "events": ["release_start", "handler_saw:R", "handler_end"],
        "outcome": "T",
        "delivered": "after_handler",
    },
    # No exception propagates: the throw is delivered as generalBracket's mask ends.
    "s4_release_after_success": {
        "caught": "T",
        "events": [
            "use_returned",
            "release_start",
            "release_end",
            "handler_saw:T",
            "handler_end",
            "after_handler",
        ],
        "outcome": "returned",
        "delivered": "at_bracket_exit",
    },
    # uninterruptibleMask holds the throw across the wait; back under the
    # release's mask it stays pending; the catcher sees E.
    "s5_uninterruptible_wait_in_release": {
        "caught": "E",
        "events": [
            "release_start",
            "uninterruptible_wait_end",
            "release_end",
            "handler_saw:E",
            "handler_end",
        ],
        "outcome": "T",
        "delivered": "after_handler",
    },
    # A blocking wait under plain mask is interruptible: the throw ends the
    # release, and the exception the release raises (the throw) replaces E.
    "s6_interruptible_wait_in_release": {
        "caught": "T",
        "events": ["release_start", "handler_saw:T", "handler_end", "after_handler"],
        "outcome": "returned",
        "delivered": "in_release",
    },
    # E passes through an outer bracket's (masked) release with the throw pending.
    "s7_nested_brackets": {
        "caught": "E",
        "events": [
            "inner_release_start",
            "inner_release_end",
            "outer_release_start",
            "outer_release_end",
            "handler_saw:E",
            "handler_end",
        ],
        "outcome": "T",
        "delivered": "after_handler",
    },
    # A handler that throws F keeps the throw pending until F's handler returns.
    "s8_handler_raises_f": {
        "caught": "E",
        "events": [
            "release_start",
            "release_end",
            "handler_saw:E",
            "handler2_saw:F",
            "handler2_end",
        ],
        "outcome": "T",
        "delivered": "after_handler",
    },
}
# s1 with work inside the catcher's (masked) handler: the handler finishes,
# and the throw is delivered only after it.
for _sid in ("s9_handler_masks_inside", "s10_handler_takes_a_free_lock", "s11_handler_runs_long"):
    EXPECTED[_sid] = {
        "caught": "E",
        "events": [
            "release_start",
            "release_end",
            "handler_saw:E",
            "handler_body_done",
            "handler_end",
        ],
        "outcome": "T",
        "delivered": "after_handler",
    }


@pytest.mark.parametrize("sid", list(SCENARIOS))
def test_vibe_matches_ghc_semantics(sid: str) -> None:
    """Each scenario gives GHC's result (``EXPECTED``)."""
    got = run_scenario(sid)
    want = {"id": sid, **EXPECTED[sid], "throw_returned": True}
    assert got == want


def test_vibe_matches_the_ghc_vector() -> None:
    """The captured GHC output agrees with vibe on every scenario, and with ``EXPECTED``."""
    if not GHC_VECTOR.exists():
        pytest.skip("GHC vector not captured yet")
    vector = json.loads(GHC_VECTOR.read_text())
    by_id = {record["id"]: record for record in vector}
    assert set(by_id) == set(SCENARIOS)
    for sid in SCENARIOS:
        assert by_id[sid] == {"id": sid, **EXPECTED[sid], "throw_returned": True}, sid
        assert run_scenario(sid) == by_id[sid], sid


def test_the_scenarios_are_the_ghc_programs() -> None:
    """``masked_handler_order.hs`` runs the same scenario ids (kept in step by hand)."""
    source = (Path(__file__).parent / "fixtures" / "ghc" / "masked_handler_order.hs").read_text()
    for sid in SCENARIOS:
        assert f'"{sid}"' in source, sid


# ---------------------------------------------------------------------------
# Delivery without an unmasked point; stress
# ---------------------------------------------------------------------------


def test_a_held_throw_reaches_a_thread_that_passes_no_unmasked_point() -> None:
    """The held-throw watcher delivers the throw once the handler is over (vibe-only).

    GHC delivers it as the handler returns; here the thread spins in plain
    Python after the handler, and the throw must still end it, soon.
    """
    env = _Env()
    spun: list[float] = []

    def body() -> None:
        _catcher(env, "handler", lambda: _bracket_e(env, "", env.throw_pending))
        start = time.monotonic()
        while time.monotonic() - start < _BOUND_S:
            spun.append(time.monotonic() - start)  # a plain bytecode loop, no unmasked point
        env.log("spun_out")  # pragma: no cover -- the throw ends the loop

    thread = rr._OSThread("spin", body)  # noqa: SLF001
    thread.start()
    _bounded_wait(lambda: thread._thread.ident is not None, "the thread did not start")  # noqa: SLF001
    env.target = thread._thread.ident  # noqa: SLF001
    env.thrower.start()
    assert thread._done.wait(2 * _BOUND_S)  # noqa: SLF001
    assert env.events == ["release_start", "release_end", "handler_saw:E", "handler_end"]
    assert isinstance(thread._exception, AsyncCancelled)  # noqa: SLF001
    assert spun, "the throw landed before the loop"
    assert spun[-1] < 1.0, f"delivered only after {spun[-1]:.3f} s"


def test_a_throw_arriving_while_a_handler_holds_one_is_held_too() -> None:
    """While a handler holds a throw, the thread counts as masked: a second throw waits as well."""
    env = _Env()
    second: list[str] = []

    def body() -> None:
        try:
            _bracket_e(env, "", env.throw_pending)
        except SyncError:
            me = threading.get_ident()
            assert me in rr._held  # noqa: SLF001
            helper = threading.Thread(target=lambda: rr._throw_to(me, AsyncCancelled()))  # noqa: SLF001
            helper.start()
            helper.join(_BOUND_S)
            second.append("handler survived the second throw")
        _unmasked_point()
        env.log("after_handler")  # pragma: no cover -- the throw lands at the unmasked point

    thread = rr._OSThread("held-twice", body)  # noqa: SLF001
    thread.start()
    _bounded_wait(lambda: thread._thread.ident is not None, "the thread did not start")  # noqa: SLF001
    env.target = thread._thread.ident  # noqa: SLF001
    env.thrower.start()
    assert thread._done.wait(_BOUND_S)  # noqa: SLF001
    assert second == ["handler survived the second throw"]
    assert isinstance(thread._exception, AsyncCancelled)  # noqa: SLF001


def test_the_scenarios_are_stable_under_repetition() -> None:
    """The fixed interleavings give the same result every time (no timing dependence)."""
    for _ in range(20):
        for sid in SCENARIOS:
            assert run_scenario(sid) == {"id": sid, **EXPECTED[sid], "throw_returned": True}


# ---------------------------------------------------------------------------
# A second throw at any delivery point of the handler
# ---------------------------------------------------------------------------

#: The opcodes at which CPython 3.14 checks for a pending asynchronous
#: exception (``HAS_EVAL_BREAK_FLAG`` in ``Include/internal/pycore_opcode_metadata.h``:
#: the calls, ``JUMP_BACKWARD`` and ``RESUME``; their specialised forms do
#: not appear in ``co_code``). Throwing at the opcode event of a call is
#: earlier than CPython, which checks after the call returns. That is the
#: stricter placement before a call that masks the thread, but not after a
#: call that unmasks it: the check that follows such a call is not modelled
#: (wave 8.16c review F5; the window it leaves is the kernel masking entry's
#: residual 1 in ``docs/specs/gaps/block_production.md``).
_DELIVERY_OPCODES = frozenset({"CALL", "CALL_KW", "CALL_FUNCTION_EX", "JUMP_BACKWARD", "RESUME"})


def _deliver_like_throw_to(exc: BaseException) -> None:
    """What ``_throw_to`` does to this thread: defer if masked or held, else raise now."""
    me = threading.get_ident()
    if me in rr._mask_depth or me in rr._held:  # noqa: SLF001
        rr._deferred[me] = exc  # noqa: SLF001
        return
    raise exc


def test_a_second_throw_at_any_delivery_point_cannot_skip_the_release() -> None:
    """``use`` ends with a throw; a second throw lands at every later delivery point in turn.

    GHC runs ``generalBracket``'s handler masked, so the release always runs
    and the second throw is delivered after it. The handler here masks
    itself with a plain store before any delivery point (m7.8.16c), so the
    release runs for every placement. Before, the handler's ``_mask_push``
    call was such a point, and a second throw there skipped the release
    (``docs/specs/gaps/mempool.md``, "survive one throw, not two").
    """
    files = {str(Path(rr.__file__).resolve())}
    me = threading.get_ident()
    n = 0
    while True:
        n += 1
        released: list[Any] = []
        state = {"first": False, "count": 0, "thrown": False}

        def use(_r: Any) -> None:
            state["first"] = True
            raise AsyncCancelled  # the first throw, landing in ``use``

        def tracer(frame: Any, event: str, _arg: Any) -> Any:
            if frame.f_code.co_filename not in files:
                return None
            frame.f_trace_opcodes = True
            if event == "opcode" and state["first"] and not state["thrown"]:
                if dis.opname[frame.f_code.co_code[frame.f_lasti]] in _DELIVERY_OPCODES:
                    state["count"] += 1
                    if state["count"] == n:
                        state["thrown"] = True
                        _deliver_like_throw_to(AsyncCancelled())
            return tracer

        try:
            sys.settrace(tracer)
            try:
                general_bracket(lambda: None, lambda _r, ec: released.append(ec), use)
            finally:
                sys.settrace(None)
        except AsyncCancelled:
            rr._clear_async_exc(me)  # noqa: SLF001  # drop the second throw, held or deferred
        assert released, f"the release was skipped by a second throw at delivery point {n}"
        assert me not in rr._mask_depth, n  # noqa: SLF001
        if not state["thrown"]:
            break
    assert n > 5  # the handler's and the pops' delivery points were all hit


# ---------------------------------------------------------------------------
# The watcher's snapshot; a hold that outlives its thread (wave 8.16c review)
# ---------------------------------------------------------------------------


def test_the_watcher_judges_a_new_hold_by_a_snapshot_taken_after_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hold made just after the watcher's snapshot is not thrown into its handler (F1).

    The watcher must list the holds before it reads the handled exceptions:
    a hold made in between would otherwise be judged by a snapshot from
    before its thread raised, and the throw would land in the handler of
    ``e`` (a ``finally`` between the bracket and its catcher here). The
    pause after the snapshot stands for a GIL hand-off at that call.
    """
    real = sys._current_exceptions
    armed, snap_taken, go_on = threading.Event(), threading.Event(), threading.Event()

    def slow_snapshot() -> dict[int, BaseException | None]:
        snap = real()
        if threading.current_thread().name == "vibe-held-throws" and armed.is_set():
            armed.clear()
            snap_taken.set()
            go_on.wait(_BOUND_S)
        return snap

    monkeypatch.setattr(sys, "_current_exceptions", slow_snapshot)
    # K keeps the watcher polling: it holds a throw in a long handler.
    k_env, k_stop = _Env(), threading.Event()

    def k_body() -> None:
        try:
            _bracket_e(k_env, "", k_env.throw_pending)
        except SyncError:
            k_stop.wait(_BOUND_S)

    k = rr._OSThread("keeps-the-watcher", k_body)  # noqa: SLF001
    k.start()
    _bounded_wait(lambda: k._thread.ident is not None, "k did not start")  # noqa: SLF001
    k_env.target = k._thread.ident  # noqa: SLF001
    k_env.thrower.start()
    _bounded_wait(lambda: k_env.target in rr._held, "k holds no throw")  # noqa: SLF001

    env, caught = _Env(), []

    def use_then_raise() -> None:
        def release(_r: Any, _ec: Any) -> None:
            env.throw_pending()

        def use(_r: Any) -> None:
            armed.set()
            assert snap_taken.wait(_BOUND_S)  # the watcher's snapshot: nothing handled here yet
            raise SyncError("E")

        general_bracket(lambda: None, release, use)

    def c_body() -> None:
        try:
            try:
                use_then_raise()
            finally:
                go_on.set()  # the watcher goes on while ``e`` is handled here
                time.sleep(0.05)
        except BaseException as exc:
            caught.append(_name(exc))
        _unmasked_point()

    c = rr._OSThread("snapshot", c_body)  # noqa: SLF001
    c.start()
    _bounded_wait(lambda: c._thread.ident is not None, "c did not start")  # noqa: SLF001
    env.target = c._thread.ident  # noqa: SLF001
    env.thrower.start()
    try:
        assert c._done.wait(_BOUND_S)  # noqa: SLF001
    finally:
        go_on.set()
        k_stop.set()
        assert k._done.wait(_BOUND_S)  # noqa: SLF001
    assert caught == ["E"]
    assert isinstance(c._exception, AsyncCancelled)  # noqa: SLF001


def test_a_plain_thread_that_ends_holding_a_throw_leaves_no_hold() -> None:
    """A hold is dropped as its thread ends, so a new thread with the same ident gets its throws (F2).

    GHC never reuses a ``ThreadId``; CPython reuses an ident as soon as the
    OS thread is gone. A plain ``threading.Thread`` that returns from the
    handler of ``e`` reaches no unmasked point, so its hold would outlive it.
    """
    for _ in range(20):
        in_release, thrown = threading.Event(), threading.Event()
        idents: list[int] = []

        def release(_r: Any, _ec: Any) -> None:
            in_release.set()
            assert thrown.wait(_BOUND_S)

        def use(_r: Any) -> None:
            raise SyncError("E")

        def ends_holding() -> None:
            idents.append(threading.get_ident())
            try:
                general_bracket(lambda: None, release, use)
            except SyncError:
                return  # ends while the hold for E is recorded

        a = threading.Thread(target=ends_holding)
        a.start()
        assert in_release.wait(_BOUND_S)
        rr._throw_to(idents[0], AsyncCancelled())  # noqa: SLF001
        thrown.set()
        a.join(_BOUND_S)
        assert not a.is_alive()
        assert idents[0] not in rr._held  # noqa: SLF001
        assert idents[0] not in rr._deferred  # noqa: SLF001

        got: list[str] = []
        started = threading.Event()

        def spins() -> None:
            started.set()
            try:
                deadline = time.monotonic() + _BOUND_S
                while time.monotonic() < deadline:
                    pass
                got.append("never")  # pragma: no cover -- the throw ends the loop
            except AsyncCancelled:
                got.append("T")

        b = threading.Thread(target=spins)
        b.start()
        assert started.wait(_BOUND_S)
        assert b.ident is not None
        rr._throw_to(b.ident, AsyncCancelled())  # noqa: SLF001  # unmasked: lands at once
        b.join(2 * _BOUND_S)
        assert got == ["T"]
