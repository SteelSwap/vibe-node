"""The leaky bucket (M7.7.14a): Haskell's own LeakyBucket tests, ported, and hand traces.

Haskell: ``Ouroboros.Consensus.Util.LeakyBucket`` (``LB``) and its test module
``Test.Ouroboros.Consensus.Util.LeakyBucket.Tests`` (``T``), ouroboros-consensus
88ae3dbc, ``ouroboros-consensus/test/infra-test/Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs``.

Three kinds of check, kept apart:

* **Ported Haskell tests.** ``prop_playABit`` and its siblings, ``prop_noRefill``,
  the exception tests and ``prop_random`` against Haskell's own model
  (``modelActions``, T:394-420). The expected values are the ones written in
  T; they run here under a manual clock (``leaky_bucket_sim``) where Haskell
  uses IOSim.
* **Hand traces** of LB lines no Haskell test asserts (the version
  ``TMVar`` protocol, ``fillOnOverflow = False``, the early wake-up). Each
  says which lines it follows. They are vibe's reading of the code, not
  Haskell answers.
* **Haskell answers** come from the M7.0.16 genesis-traces image, frozen in
  ``tests/conformance/vectors/genesis/leaky-bucket-{run,gen}.jsonl`` and
  replayed row by row by ``tests/conformance/consensus/test_leaky_bucket_vectors.py``.
  ``test_action_wins_when_its_wait_ends_as_the_bucket_empties`` is the unit
  test from the rows that first disagreed.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.util.leaky_bucket import (
    SYSTEM_CLOCK,
    Config,
    FillResult,
    State,
    TimerClock,
    _maybe_start_thread,
    _set_paused,
    _try_take_tmvar,
    _update_config,
    atomically_with_monotonic_time,
    diff_time_to_microseconds_as_int,
    diff_time_to_seconds_rational,
    dummy_config,
    seconds_rational_to_diff_time,
    snapshot,
    snapshot_fill,
)
from vibe.core.stm import TMVar, TVar, atomically, read_tmvar

_SIM_PATH = Path(__file__).with_name("leaky_bucket_sim.py")


def _load_sim():
    import importlib.util
    import sys

    name = "vibe_tests_leaky_bucket_sim"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _SIM_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


sim = _load_sim()
s = sim.seconds
PS = sim.PS


def _config11(clock, throws: bool) -> Config:
    """``config11Throw`` / ``config11Pure`` (T:151-163): capacity 1, rate 1."""
    return sim.mk_config(clock, 1, 1, throws)


# ---------------------------------------------------------------------------
# Ported: the "play" tests (T:228-294)
# ---------------------------------------------------------------------------


def test_play_a_bit() -> None:
    """``prop_playABit`` (T:228-238): level 1/10 at time 1.4."""
    clock = sim.ManualClock()

    def action(b) -> None:
        b.wait(s("0.5"))
        b.fill(67)
        b.wait(s("0.9"))

    kind, value = sim.run(_config11(clock, True), True, action, clock)
    assert kind == "ok", value
    assert sim.state_tuple(value[0]) == (Fraction(1, 10), s("1.4"), False)


def test_play_too_long() -> None:
    """``prop_playTooLong`` (T:242-252): ``EmptyBucket``."""
    clock = sim.ManualClock()

    def action(b) -> None:
        b.wait(s("0.5"))
        b.fill(67)
        b.wait(s("1.1"))

    kind, value = sim.run(_config11(clock, True), True, action, clock)
    assert (kind, value) == ("exc", sim.EmptyBucket())


def test_play_too_long_harmless() -> None:
    """``prop_playTooLongHarmless`` (T:256-266): ``onEmpty = pure ()``, level 0 at 1.6."""
    clock = sim.ManualClock()

    def action(b) -> None:
        b.wait(s("0.5"))
        b.fill(67)
        b.wait(s("1.1"))

    kind, value = sim.run(_config11(clock, False), False, action, clock)
    assert kind == "ok", value
    assert sim.state_tuple(value[0]) == (Fraction(0), s("1.6"), False)
    assert clock.empties.value == 1  # ``onEmpty`` ran once, at 1.5


def test_play_with_pause() -> None:
    """``prop_playWithPause`` (T:268-280): level 1/10 at 2.4."""
    clock = sim.ManualClock()

    def action(b) -> None:
        b.wait(s("0.5"))
        b.set_paused(True)
        b.wait(s("1.5"))
        b.set_paused(False)
        b.wait(s("0.4"))

    kind, value = sim.run(_config11(clock, True), True, action, clock)
    assert kind == "ok", value
    assert sim.state_tuple(value[0]) == (Fraction(1, 10), s("2.4"), False)


def test_play_with_pause_too_long() -> None:
    """``prop_playWithPauseTooLong`` (T:282-294): ``EmptyBucket``."""
    clock = sim.ManualClock()

    def action(b) -> None:
        b.wait(s("0.5"))
        b.set_paused(True)
        b.wait(s("1.5"))
        b.set_paused(False)
        b.wait(s("0.6"))

    kind, value = sim.run(_config11(clock, True), True, action, clock)
    assert (kind, value) == ("exc", sim.EmptyBucket())


# ---------------------------------------------------------------------------
# Ported: prop_noRefill (T:301-318)
# ---------------------------------------------------------------------------

_NO_REFILL_CASES = [
    (Fraction(1), Fraction(1)),
    (Fraction(10), Fraction(3)),
    (Fraction(100_000), Fraction(500)),  # the LoP's defaults (Genesis.hs:174-175)
    (Fraction(7, 3), Fraction(11, 13)),
]


@pytest.mark.parametrize("too_long", [False, True], ids=["almost", "just-too-long"])
@pytest.mark.parametrize(("c", "r"), _NO_REFILL_CASES, ids=lambda x: str(x))
def test_no_refill(c: Fraction, r: Fraction, too_long: bool) -> None:
    """``prop_noRefill`` (T:301-318): wait the bucket's lifetime minus or plus 1 µs.

    ``ps = floor (c / r * 10^12) ± 10^6``; minus gives the state with level
    ``c - ps/10^12 * r``, plus gives ``EmptyBucket``.
    """
    ps = (c / r * PS).__floor__() + (1 if too_long else -1) * 1_000_000
    clock = sim.ManualClock()
    kind, value = sim.run(sim.mk_config(clock, c, r, True), True, lambda b: b.wait(ps), clock)
    if too_long:
        assert (kind, value) == ("exc", sim.EmptyBucket())
    else:
        assert kind == "ok", value
        assert sim.state_tuple(value[0]) == (c - Fraction(ps, PS) * r, ps, False)


_EXACT_EDGE_ROWS = [
    # (leaky-bucket-run row, capacity, rate, actions, Haskell's final level and time)
    (0, Fraction(1), Fraction(1), [("wait", PS)], (Fraction(0), PS)),
    (
        11,
        Fraction(100_000),
        Fraction(500),
        [("wait", 199 * PS), ("fill", Fraction(1)), ("wait", PS + 2 * PS // 1000)],
        (Fraction(0), 200 * PS + 2 * PS // 1000),
    ),
    (
        13,
        Fraction(7, 3),
        Fraction(2, 3),
        [("wait", 3 * PS), ("fill", Fraction(1, 3)), ("wait", PS)],
        (Fraction(0), 4 * PS),
    ),
]


@pytest.mark.parametrize(
    ("row", "c", "r", "actions", "want"), _EXACT_EDGE_ROWS, ids=lambda x: str(x)
)
def test_action_wins_when_its_wait_ends_as_the_bucket_empties(row, c, r, actions, want) -> None:
    """The action's wait ends at the very instant the bucket empties: the action resumes first.

    The frozen M7.0.16 answers (``leaky-bucket-run.jsonl`` rows 0, 11, 13):
    the action's ``threadDelay`` ends at the instant the leaker's timer
    fires and the action then ends. IOSim runs the leaker's wake-up first,
    but each committed transaction yields (io-sim 1.8.0.1
    ``Control/Monad/IOSim/Internal.hs``:483-503, :732-752), so the action's
    final snapshot comes before the leaker's, and the leaker is cancelled
    before it snapshots: ``evalAgainstBucket`` returns level 0 at that time,
    ``onEmpty`` never runs and no ``EmptyBucket`` is thrown, although the
    bucket is configured to throw (``prop_noRefill`` stays 1 µs away from
    this instant for that reason, T:298-304). Before these rows the manual
    clock fired a timer due at the wait's end first and threw.
    """
    clock = sim.ManualClock()
    fired: list[int] = []
    cfg = sim.mk_config(clock, c, r, True)
    inner = cfg.on_empty

    def on_empty() -> None:
        fired.append(clock.now)
        inner()

    from dataclasses import replace

    def action(b) -> None:
        for kind, arg in actions:
            if kind == "wait":
                b.wait(arg)
            else:
                b.fill(arg)

    kind, value = sim.run(replace(cfg, on_empty=on_empty), True, action, clock)
    assert kind == "ok", f"row {row}: {value!r}"
    assert sim.state_tuple(value[0]) == (*want, False)
    assert fired == []
    assert clock.unmodelled == []


def test_a_tie_outside_the_modelled_order_is_recorded() -> None:
    """A tie the manual clock cannot order as IOSim is recorded, not silently replayed.

    The wait ends as the bucket empties, then the action pauses the bucket
    and ends. Under IOSim the leaker snapshots after the action's final
    snapshot and before its cancellation, so ``onEmpty`` would run at that
    instant (:meth:`ManualClock.thread_delay`); this clock never lets it.
    """
    clock = sim.ManualClock()
    cfg = sim.mk_config(clock, Fraction(1), Fraction(1), False)

    def action(b) -> None:
        b.wait(PS)
        b.set_paused(True)

    kind, _ = sim.run(cfg, False, action, clock)
    assert kind == "ok"
    assert len(clock.unmodelled) == 1


# ---------------------------------------------------------------------------
# Ported: exception propagation (T:332-351)
# ---------------------------------------------------------------------------


def test_propagates_exceptions() -> None:
    """``prop_propagateExceptions`` (T:332-336): the action's exception leaves ``runAgainstBucket``."""
    clock = sim.ManualClock()

    def action(_b) -> None:
        raise sim.NoPlumberException

    kind, value = sim.run(_config11(clock, True), True, action, clock)
    assert kind == "exc" and isinstance(value, sim.NoPlumberException)


def test_propagates_exceptions_real_clock() -> None:
    """``prop_propagateExceptionsIO`` (T:339-343): the same with the real clock and threads."""
    from vibe.cardano.consensus.util.leaky_bucket import eval_against_bucket

    config = Config(Fraction(1), Fraction(1), True, lambda: None)

    def action(_h) -> None:
        raise sim.NoPlumberException

    with pytest.raises(sim.NoPlumberException):
        eval_against_bucket(config, action)


def test_catch_exception() -> None:
    """``prop_catchException`` (T:347-351): the action can catch ``EmptyBucket`` itself.

    It arrives as the bare exception (not wrapped as from a linked thread),
    because the leaker throws it with ``throwTo`` (LB:375).
    """
    clock = sim.ManualClock()

    def action(b):
        try:
            b.wait(s(1000))
        except sim.EmptyBucket as e:
            return ("Left", e)
        return ("Right", None)

    kind, value = sim.run(_config11(clock, True), True, action, clock)
    assert kind == "ok", value
    assert value[1] == ("Left", sim.EmptyBucket())


# ---------------------------------------------------------------------------
# Ported: prop_random against Haskell's model (T:357-448)
# ---------------------------------------------------------------------------


def _model_actions(config, actions):
    """``modelActions`` (T:394-420): ``("empty", None)`` or ``("state", (level, time, paused))``.

    ``config`` is ``(capacity, rate, throw_on_empty)``; actions are
    ``("wait", ps)``, ``("fill", r)``, ``("pause", bool)`` and
    ``("config", (capacity, rate, throw), ps)``.
    """
    capacity, rate, throws = config
    level, now, paused = capacity, 0, False

    def clamp(lo, hi, x):
        return min(hi, max(lo, x))

    def wait(level, now, t, capacity, rate, throws):
        new_level = level if paused else clamp(0, capacity, level - Fraction(t, PS) * rate)
        if new_level <= 0 and throws:
            return None
        return new_level, now + t

    for act in actions:
        if act[0] == "fill":
            level = clamp(0, capacity, level + act[1])
        elif act[0] == "wait":
            r = wait(level, now, act[1], capacity, rate, throws)
            if r is None:
                return ("empty", None)
            level, now = r
        elif act[0] == "pause":
            paused = act[1]
        else:
            (capacity, rate, throws), t = act[1], act[2]
            level = clamp(0, capacity, level)
            r = wait(level, now, t, capacity, rate, throws)
            if r is None:
                return ("empty", None)
            level, now = r
    return ("state", (level, now, paused))


def _near_empty_edge(config, actions) -> bool:
    """Whether a wait ends within 2 µs before (or at) the model's exact emptying instant.

    The leaker runs ``onEmpty`` once ``level / rate`` rounds down to 0 µs
    (LB:369-373), so the real bucket can empty up to 1 µs before the model
    says; the skip keeps a second microsecond as a margin. Haskell's
    ``prop_noRefill`` keeps 1 µs away from that edge for the
    same reason (T:303-307); ``prop_random`` relies on the edge being rare.
    """
    capacity, rate, _throws = config
    level, paused = capacity, False
    for act in actions:
        if act[0] == "fill":
            level = min(capacity, max(Fraction(0), level + act[1]))
            continue
        if act[0] == "pause":
            paused = act[1]
            continue
        if act[0] == "config":
            (capacity, rate, _throws), t = act[1], act[2]
            level = min(capacity, max(Fraction(0), level))
        else:
            t = act[1]
        if not paused and level > 0:
            exact = level / rate * PS  # picoseconds until empty
            if exact - 2_000_000 <= t < exact + 1:
                return True
            level = min(capacity, max(Fraction(0), level - Fraction(t, PS) * rate))
    return False


_POS = st.fractions(min_value=Fraction(1, 1000), max_value=10, max_denominator=1000)
_CONFIG = st.tuples(_POS, _POS, st.booleans())
_DELAY = st.integers(min_value=0, max_value=3 * PS)
_ACTION = st.one_of(
    st.tuples(st.just("wait"), _DELAY),
    st.tuples(st.just("fill"), st.fractions(min_value=0, max_value=5, max_denominator=1000)),
    st.tuples(st.just("pause"), st.booleans()),
    st.tuples(st.just("config"), _CONFIG, _DELAY),
)


@settings(max_examples=60, deadline=None, derandomize=True)
@given(config=_CONFIG, actions=st.lists(_ACTION, min_size=1, max_size=12))
def test_random_against_haskell_model(config, actions) -> None:
    """``prop_random`` (T:424-448): the threaded bucket agrees with ``modelActions``.

    Rates are positive, as ``Rate``'s ``Arbitrary`` makes them (T:88-89), so
    every configuration change wakes the leaker (``set_config``). Cases that
    end a wait within 2 µs before the exact emptying instant are skipped
    (see :func:`_near_empty_edge`).
    """
    assume(not _near_empty_edge(config, actions))
    capacity, rate, throws = config
    clock = sim.ManualClock()

    def action(b) -> None:
        for act in actions:
            if act[0] == "wait":
                b.wait(act[1])
            elif act[0] == "fill":
                b.fill(act[1])
            elif act[0] == "pause":
                b.set_paused(act[1])
            else:
                c2, r2, t2 = act[1]
                b.set_config(sim.mk_config(clock, c2, r2, t2), t2)
                b.wait(act[2])

    kind, value = sim.run(sim.mk_config(clock, capacity, rate, throws), throws, action, clock)
    model = _model_actions(config, actions)
    if model[0] == "empty":
        assert (kind, value) == ("exc", sim.EmptyBucket())
    else:
        assert kind == "ok", value
        assert sim.state_tuple(value[0]) == model[1]


# ---------------------------------------------------------------------------
# Hand traces: the leaker and the version TMVar (LB:224-285, :342-387)
# ---------------------------------------------------------------------------


def test_dummy_config_never_starts_the_leaker() -> None:
    """``dummyConfig`` (LB:74-82): rate 0, so ``maybeStartThread`` puts no version (LB:251).

    No timer is ever registered and ``onEmpty`` never runs, however long the
    action waits; the level stays at the capacity, 0. Hand trace of LB:248-251.
    """
    clock = sim.ManualClock()

    def action(b):
        b.wait(s(10_000))
        return b.handlers

    kind, value = sim.run(dummy_config(), False, action, clock, started=False)
    assert kind == "ok", value
    assert sim.state_tuple(value[0]) == (Fraction(0), s(10_000), False)
    assert clock.registered == []


def test_update_config_wakes_the_leaker_early() -> None:
    """A faster rate puts version 1, which ends the leaker's wait at once (LB:284-285, :385-387).

    Capacity 10, rate 1: the leaker waits 10 s. At 1 s the rate becomes 2 with
    the level kept (9), so the leaker re-arms for 4.5 s and the bucket empties
    at 5.5 s, not 10 s. Hand trace.
    """
    clock = sim.ManualClock()

    def action(b) -> None:
        b.wait(s(1))
        b.set_config(sim.mk_config(clock, 10, 2, True), True)
        assert clock.registered == [10_000_000, 4_500_000]
        b.wait(s("4.4"))  # 5.4 s: still alive
        b.wait(s("0.2"))  # 5.6 s: emptied at 5.5 s

    kind, value = sim.run(sim.mk_config(clock, 10, 1, True), True, action, clock)
    assert (kind, value) == ("exc", sim.EmptyBucket())
    assert clock.now == s("5.5")


def test_version_reset_after_a_zero_rate_does_not_wake_the_leaker() -> None:
    """A rate of 0, then a positive one, puts version 0 again: equal to the old one (LB:248-251, :284-285).

    Capacity 10, rate 1 (version 0, the leaker waits 10 s). At 1 s the rate
    becomes 0: ``tryTakeTMVar`` empties the ``TMVar`` and nothing is put
    back. At 2 s the rate becomes 2: the ``TMVar`` was empty, so the version
    is ``maybe 0 (+1) Nothing = 0``, the one the leaker waits on, and
    ``blockUntilChanged`` does not fire. The leaker wakes at 10 s, finds the
    level at 9 - 2 * 8 < 0, clamped to 0, and runs ``onEmpty`` then, 3.5 s
    after a woken leaker would have (6.5 s). Hand trace of Haskell's code,
    quirk included.
    """
    clock = sim.ManualClock()

    def action(b) -> None:
        b.wait(s(1))
        b.set_config(sim.mk_config(clock, 10, 0, True), True, react=False)
        b.wait(s(1))
        b.set_config(sim.mk_config(clock, 10, 2, True), True, react=False)
        b.wait(s(5))  # 7 s: a woken leaker would have emptied the bucket at 6.5 s
        assert clock.registered == [10_000_000]
        b.wait(s(4))  # 11 s: the 10 s timer fires, the bucket is empty

    kind, value = sim.run(sim.mk_config(clock, 10, 1, True), True, action, clock)
    assert (kind, value) == ("exc", sim.EmptyBucket())
    assert clock.now == s(10)


# ---------------------------------------------------------------------------
# Hand traces: the STM endpoints (LB:248-285, :391-419)
# ---------------------------------------------------------------------------


def _bucket(level, capacity, rate, *, time=0, paused=False, fill_on_overflow=True) -> TVar:
    config = Config(Fraction(capacity), Fraction(rate), fill_on_overflow, lambda: None)
    return TVar(State(Fraction(level), time, paused, 0, config))


def test_snapshot_fill_leaks_then_fills() -> None:
    """``snapshotFill`` (LB:402-419): leak ``elapsed * rate``, clamp, add, clamp."""
    b = _bucket(5, 10, 2)
    st_, res = atomically(lambda tx: snapshot_fill(tx, b, Fraction(3), s(1)))
    assert (st_.level, st_.time, res) == (Fraction(6), s(1), FillResult.DID_NOT_OVERFLOW)
    assert b.value == st_


def test_snapshot_fill_overflow() -> None:
    """Overflow: filled to capacity with ``fillOnOverflow``, left at the leaked level without (LB:415-416)."""
    b = _bucket(9, 10, 1)
    st_, res = atomically(lambda tx: snapshot_fill(tx, b, Fraction(5), s(1)))
    assert (st_.level, res) == (Fraction(10), FillResult.OVERFLEW)
    b = _bucket(9, 10, 1, fill_on_overflow=False)
    st_, res = atomically(lambda tx: snapshot_fill(tx, b, Fraction(5), s(1)))
    assert (st_.level, res) == (Fraction(8), FillResult.OVERFLEW)


def test_snapshot_fill_to_exactly_capacity_does_not_overflow() -> None:
    """``overflew = levelLeaked + toAdd > capacity`` is strict (LB:415)."""
    b = _bucket(9, 10, 1, fill_on_overflow=False)
    st_, res = atomically(lambda tx: snapshot_fill(tx, b, Fraction(2), s(1)))
    assert (st_.level, res) == (Fraction(10), FillResult.DID_NOT_OVERFLOW)


def test_snapshot_leaks_to_zero_not_below() -> None:
    """``clamp (0, capacity)`` (LB:413): a long wait leaves 0."""
    b = _bucket(1, 10, 1)
    assert atomically(lambda tx: snapshot(tx, b, s(100))).level == 0


def test_paused_bucket_does_not_leak_but_fills() -> None:
    """``setPaused`` snapshots first (LB:253-256); a paused bucket leaks nothing (LB:412)."""
    b = _bucket(10, 10, 1)
    atomically(lambda tx: _set_paused(tx, b, True, s(2)))
    assert (b.value.level, b.value.paused) == (Fraction(8), True)
    st_, _ = atomically(lambda tx: snapshot_fill(tx, b, Fraction(1), s(50)))
    assert st_.level == 9
    atomically(lambda tx: _set_paused(tx, b, True, s(60)))  # idempotent
    assert b.value.level == 9
    atomically(lambda tx: _set_paused(tx, b, False, s(61)))
    assert atomically(lambda tx: snapshot(tx, b, s(62))).level == 8


def test_update_config_clamps_bumps_generation_and_bumps_version() -> None:
    """``updateConfig`` (LB:264-285): clamp to the new capacity, generation + 1, version + 1."""
    b = _bucket(8, 10, 1)
    tmv = TMVar()
    atomically(lambda tx: _maybe_start_thread(tx, None, tmv, b, 0))
    assert atomically(lambda tx: read_tmvar(tx, tmv)) == 0
    new = Config(Fraction(5), Fraction(3), True, lambda: None)
    atomically(lambda tx: _update_config(tx, tmv, b, lambda lc: (lc[0], new), s(1)))
    st_ = b.value
    assert (st_.level, st_.time, st_.config_generation, st_.config) == (
        Fraction(5),
        s(1),
        1,
        new,
    )
    assert atomically(lambda tx: read_tmvar(tx, tmv)) == 1


def test_update_config_to_zero_rate_empties_the_version() -> None:
    """A non-positive rate leaves the ``TMVar`` empty (LB:251, :284-285); a positive one restarts at 0."""
    b = _bucket(8, 10, 1)
    tmv = TMVar(4)
    zero = Config(Fraction(10), Fraction(0), True, lambda: None)
    atomically(lambda tx: _update_config(tx, tmv, b, lambda lc: (lc[0], zero), 0))
    assert atomically(lambda tx: _try_take_tmvar(tx, tmv)) is None
    one = Config(Fraction(10), Fraction(1), True, lambda: None)
    atomically(lambda tx: _update_config(tx, tmv, b, lambda lc: (lc[0], one), 0))
    assert atomically(lambda tx: read_tmvar(tx, tmv)) == 0
    assert b.value.config_generation == 2


def test_update_config_level_function_sees_the_leaked_level() -> None:
    """``f`` gets the level snapshotted at ``time`` (LB:265-272), as the LoP's refill-to-capacity uses."""
    b = _bucket(10, 10, 1)
    tmv = TMVar()
    seen = []

    def f(lc):
        seen.append(lc[0])
        return (Fraction(100), lc[1])  # above capacity: clamped

    atomically(lambda tx: _update_config(tx, tmv, b, f, s(3)))
    assert seen[-1] == 7
    assert b.value.level == 10


# ---------------------------------------------------------------------------
# Hand traces: time conversions
# ---------------------------------------------------------------------------


def test_time_conversions() -> None:
    """``diffTimeToSecondsRational`` is exact (LB:423-424); the other two round down.

    ``secondsRationalToDiffTime = realToFrac`` floors to the picosecond (base
    ``Data.Fixed``'s ``fromRational``); ``diffTimeToMicrosecondsAsInt``
    floors to the microsecond (io-classes, ``div``).
    """
    assert diff_time_to_seconds_rational(1_500_000_000_000) == Fraction(3, 2)
    assert seconds_rational_to_diff_time(Fraction(1, 3)) == 333_333_333_333
    assert seconds_rational_to_diff_time(Fraction(2, 3)) == 666_666_666_666
    assert diff_time_to_microseconds_as_int(999_999) == 0
    assert diff_time_to_microseconds_as_int(1_999_999) == 1


# ---------------------------------------------------------------------------
# The clock seam: TimerClock over M7.2.14's vibe.core.timer.Clock
# ---------------------------------------------------------------------------


def test_system_clock_is_the_timer_modules_real_clock() -> None:
    """The default stays the real clock: ``TimerClock(REAL_CLOCK)`` (``IOLike IO``, IOLike.hs:121)."""
    from vibe.core.timer import REAL_CLOCK

    assert isinstance(SYSTEM_CLOCK, TimerClock)
    assert SYSTEM_CLOCK.clock is REAL_CLOCK


def test_timer_clock_converts_units_exactly_under_a_sim_clock() -> None:
    """``getMonotonicTime`` in picoseconds and ``registerDelay`` in microseconds (LB:380-387, :431-438).

    Over a SimClock (io-sim's role) the reading is the simulated nanoseconds
    times 1000, and a delay of ``us`` microseconds fires exactly ``us``
    microseconds later, not one nanosecond earlier.
    """
    from vibe.core.sim_clock import SimClock

    with SimClock() as sim:
        clock = TimerClock(sim)
        sim.advance(Fraction(3, 1_000_000_000))
        assert clock.get_monotonic_time() == 3_000
        assert atomically_with_monotonic_time(lambda _tx, t: t, clock) == 3_000
        var = clock.register_delay(1_500_001)
        sim.advance(Fraction(1_500_001, 1_000_000) - Fraction(1, 1_000_000_000))
        assert atomically(lambda tx: tx.read(var)) is False
        sim.advance(Fraction(1, 1_000_000_000))
        assert atomically(lambda tx: tx.read(var)) is True
        assert clock.get_monotonic_time() == 3_000 + 1_500_001 * 1_000_000
