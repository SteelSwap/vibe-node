"""The leaky bucket behind the ChainSync client's Limit on Patience (LoP).

Haskell: ``Ouroboros.Consensus.Util.LeakyBucket``, ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/LeakyBucket.hs``
(``LB`` below). Plan module M7.7.14, part a (VNODE-792); see the
[Genesis mode page](docs/development/genesis-mode.md) and its §2.4 "LoP".

A bucket has a capacity and a leak rate. An action runs against it
(:func:`run_against_bucket`), and a second thread, the leaker, makes it leak.
The action refills it through :class:`Handlers` whenever it does something
good. If the bucket ever goes empty, the leaker runs the configuration's
``on_empty`` and throws whatever that raises into the action's thread. In
GenesisMode the ChainSync client of every peer runs against one: ``fill`` one
token per validated header with a new best block number, ``on_empty`` throws
``EmptyBucket`` (ouroboros-consensus ``.../MiniProtocol/ChainSync/Client.hs:474-497``,
``:1976-1994``). That wiring is part b (M7.7.14b); this module is only the
library, and nothing in the running node calls it yet.

Haskell types and how they are carried here:

* ``Rational`` (level, capacity, rate, tokens) is :class:`fractions.Fraction`.
* ``Time`` and ``DiffTime`` are an ``int`` of **picoseconds**, as GHC's
  ``DiffTime`` is (``MkDiffTime Pico``). So ``diffTimeToSecondsRational`` is
  exact (:func:`diff_time_to_seconds_rational`) and
  ``secondsRationalToDiffTime`` rounds down to the picosecond as GHC's
  ``fromRational`` on ``Pico`` does (:func:`seconds_rational_to_diff_time`).
* ``STM m`` actions take the running :class:`vibe.core.stm.Transaction`; the
  ``Handlers`` endpoints are ``(tx, ..., time) -> ...``.
* ``Bucket m = StrictTVar m (State m)`` is a :class:`vibe.core.stm.TVar` of
  :class:`State`; the ``leakingPeriodVersionTMVar`` is a
  :class:`vibe.core.stm.TMVar` of ``int``.
* ``withAsync`` is :func:`vibe.core.resource_registry.with_async`, and the
  leaker's ``throwTo actionThreadId e`` is the registry's ``_throw_to``
  (as ``vibe.cardano.network.keepalive_registry`` and the ChainDB API use it).

The clock. Every reading of the time (``getMonotonicTime``) and every timer
(``registerDelay``) goes through a :class:`BucketClock`. Its two methods are
the bucket's own needs in Haskell's units (``get_monotonic_time`` in
picoseconds, ``register_delay`` in microseconds). The node's one injectable
clock is M7.2.14's :class:`vibe.core.timer.Clock` (nanoseconds read, seconds
given), the ``IOLike m`` of Haskell's consensus code; :class:`TimerClock`
adapts any such clock to a :class:`BucketClock`, converting the units exactly.
The default, :data:`SYSTEM_CLOCK`, is ``TimerClock(REAL_CLOCK)``: the real
monotonic clock and timer thread of ``vibe.core.timer``. A
``TimerClock(SimClock())`` gives the bucket simulated time, the role IOSim
plays in Haskell's tests (``LB`` tests run under ``runSimOrThrow``).

No ``orElse``. ``vibe.core.stm`` has none. The leaker's one ``orElse``
(LB:385-387) is one transaction body here: neither branch writes, so trying
the timer, then the version, and retrying if neither is ready is the same
transaction (the coordinator's pick Q9 for the GSM, applied here too).
"""

# Haskell counterpart: Ouroboros.Consensus.Util.LeakyBucket. An implementation
# module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

import enum
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Protocol

from vibe.core.stm import (
    BLOCKING,
    RetryTransaction,
    TMVar,
    Transaction,
    TVar,
    atomically,
    read_tmvar,
)
from vibe.core.stm import (
    put_tmvar as _put_tmvar,
)
from vibe.core.stm import (
    take_tmvar as _take_tmvar,
)
from vibe.core.timer import REAL_CLOCK, Clock, get_monotonic_time_ns, register_delay

__all__ = [
    "MICROSECONDS_PER_SECOND",
    "PICOSECONDS_PER_SECOND",
    "SYSTEM_CLOCK",
    "BucketClock",
    "TimerClock",
    "Config",
    "FillResult",
    "Handlers",
    "State",
    "atomically_with_monotonic_time",
    "diff_time_to_microseconds_as_int",
    "diff_time_to_seconds_rational",
    "dummy_config",
    "eval_against_bucket",
    "exec_against_bucket",
    "exec_against_bucket_",
    "fill_",
    "run_against_bucket",
    "seconds_rational_to_diff_time",
    "set_paused_",
    "update_config_",
]

#: ``microsecondsPerSecond = 1_000_000`` (LB:441-442).
MICROSECONDS_PER_SECOND = 1_000_000
#: ``picosecondsPerSecond = 1_000_000_000_000`` (LB:445-446).
PICOSECONDS_PER_SECOND = 1_000_000_000_000

#: The thread label ``runAgainstBucket`` gives the leaker (``labelThisThread``, LB:230).
LEAKER_LABEL = "Leaky bucket (ouroboros-consensus)"


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------


def diff_time_to_seconds_rational(d: int) -> Fraction:
    """``diffTimeToSecondsRational = (% picosecondsPerSecond) . diffTimeToPicoseconds`` (LB:423-424).

    ``d`` is a ``DiffTime`` in picoseconds; the answer is exact.
    """
    return Fraction(d, PICOSECONDS_PER_SECOND)


def seconds_rational_to_diff_time(r: Fraction) -> int:
    """``secondsRationalToDiffTime = realToFrac`` (LB:427-428), in picoseconds.

    ``realToFrac`` from ``Rational`` is ``fromRational``, and ``DiffTime``'s
    ``fromRational`` is ``Pico``'s, which is ``MkFixed (floor (r * 10^12))``
    (base ``Data.Fixed``): it rounds **down** to the picosecond.
    """
    return (r.numerator * PICOSECONDS_PER_SECOND) // r.denominator


def diff_time_to_microseconds_as_int(d: int) -> int:
    """``diffTimeToMicrosecondsAsInt`` (io-classes ``Control.Monad.Class.MonadTimer.SI``).

    ``diffTimeToPicoseconds d `div` 1_000_000``: rounds down to the
    microsecond (``div`` is floor division). io-classes is not vendored; the
    floor is also what LB's own comment relies on (LB:371-372: a positive
    level whose wait is under 1 µs gives 0).
    """
    return d // 1_000_000


class BucketClock(Protocol):
    """``MonadMonotonicTime`` and ``MonadTimer``'s ``registerDelay``, as one injectable object.

    The two methods the bucket needs, and nothing else. M7.2.14 provides the
    node's injectable clock; see the module docstring.
    """

    def get_monotonic_time(self) -> int:
        """``getMonotonicTime``: the current ``Time``, in picoseconds."""
        ...

    def register_delay(self, microseconds: int) -> TVar:
        """``registerDelay`` (``MonadTimer``, an ``Int`` of microseconds): a ``TVar Bool``.

        ``False`` now, ``True`` once the delay has passed. The leaker never
        calls it with a non-positive argument (LB:380-383).
        """
        ...


class TimerClock:
    """A :class:`BucketClock` over a ``vibe.core.timer`` :class:`~vibe.core.timer.Clock` (M7.2.14).

    ``getMonotonicTime`` in ``IO`` reads GHC's ``getMonotonicNSec``
    (nanoseconds), which the clock's ``monotonic_ns`` is; a ``Time`` in
    picoseconds is that times 1000. ``registerDelay`` takes an ``Int`` of
    microseconds; the clock's ``register_delay`` takes seconds, given here as
    the exact ``Fraction``. With :data:`~vibe.core.timer.REAL_CLOCK` both go
    to the same ``time.monotonic_ns`` and timer thread the bucket used before
    the clock existed.
    """

    __slots__ = ("clock",)

    def __init__(self, clock: Clock = REAL_CLOCK) -> None:
        self.clock = clock

    def get_monotonic_time(self) -> int:
        return get_monotonic_time_ns(self.clock) * 1_000

    def register_delay(self, microseconds: int) -> TVar:
        return register_delay(Fraction(microseconds, MICROSECONDS_PER_SECOND), self.clock)

    def __repr__(self) -> str:
        return f"TimerClock({self.clock!r})"


#: The default :class:`BucketClock`: the system's monotonic clock and timer thread.
SYSTEM_CLOCK: BucketClock = TimerClock(REAL_CLOCK)


def atomically_with_monotonic_time[B](
    f: Callable[[Transaction, int], B], clock: BucketClock = SYSTEM_CLOCK
) -> B:
    """``atomicallyWithMonotonicTime f = atomically . f =<< getMonotonicTime`` (LB:431-438).

    The time is read once, before the transaction, and the transaction runs
    with that time even if it is re-run.
    """
    now = clock.get_monotonic_time()
    return atomically(lambda tx: f(tx, now), max_retries=BLOCKING)


# ---------------------------------------------------------------------------
# Config, State, Handlers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Config:
    """Configuration of a leaky bucket.

    Haskell: ``data Config m`` (LB:60-69).

    Attributes:
        capacity: ``capacity``: initial and maximal capacity, in tokens.
        rate: ``rate``: tokens per second leaking off the bucket.
        fill_on_overflow: ``fillOnOverflow``: on overflow, fill to capacity
            (``True``) or do nothing (``False``).
        on_empty: ``onEmpty``: the action the leaker runs when the bucket is
            empty. Whatever it raises is thrown into the action's thread.
    """

    capacity: Fraction
    rate: Fraction
    fill_on_overflow: bool
    on_empty: Callable[[], None]


def _pure_unit() -> None:
    """``pure ()``."""


def dummy_config() -> Config:
    """A configuration for a bucket that does nothing.

    Capacity 0 and rate 0: the leaker never starts (``maybeStartThread``
    needs ``rate > 0``, LB:251).

    Haskell: ``dummyConfig`` (LB:74-82).
    """
    return Config(
        capacity=Fraction(0), rate=Fraction(0), fill_on_overflow=True, on_empty=_pure_unit
    )


@dataclass(frozen=True, slots=True)
class State:
    """The state of a leaky bucket: its level at a given time.

    Haskell: ``data State m`` (LB:85-91).

    Attributes:
        level: ``level``, in tokens.
        time: ``time``: the ``Time`` the level was computed at, in picoseconds.
        paused: ``paused``: a paused bucket does not leak.
        config_generation: ``configGeneration``: bumped by every ``updateConfig``.
        config: ``config``.
    """

    level: Fraction
    time: int
    paused: bool
    config_generation: int
    config: Config


class FillResult(enum.Enum):
    """Whether filling the bucket overflew. Haskell: ``data FillResult`` (LB:101)."""

    OVERFLEW = "Overflew"
    DID_NOT_OVERFLOW = "DidNotOverflow"


#: ``(Rational, Config m) -> (Rational, Config m)``: ``updateConfig``'s argument.
type ConfigUpdate = Callable[[tuple[Fraction, Config]], tuple[Fraction, Config]]


@dataclass(frozen=True, slots=True)
class Handlers:
    """The API of a running bucket. Every endpoint is an STM action that takes the current time.

    The easy way to give them the time is :func:`atomically_with_monotonic_time`
    (or :func:`fill_`, :func:`set_paused_`, :func:`update_config_`).

    Haskell: ``data Handlers m`` (LB:106-131).

    Attributes:
        fill: ``fill :: Rational -> Time -> STM m FillResult``: add tokens; the
            bucket fills to capacity or not on overflow, per ``fill_on_overflow``.
        set_paused: ``setPaused :: Bool -> Time -> STM m ()``: pause or resume.
            Idempotent. A paused bucket can still be filled.
        update_config: ``updateConfig :: ((Rational, Config m) -> (Rational,
            Config m)) -> Time -> STM m ()``: change the level and the
            configuration. A bucket left empty runs ``on_empty`` at once.
    """

    fill: Callable[[Transaction, Fraction, int], FillResult]
    set_paused: Callable[[Transaction, bool, int], None]
    update_config: Callable[[Transaction, ConfigUpdate, int], None]


def fill_(handlers: Handlers, r: Fraction, clock: BucketClock = SYSTEM_CLOCK) -> FillResult:
    """``fill' h r = atomicallyWithMonotonicTime $ fill h r`` (LB:134-141)."""
    return atomically_with_monotonic_time(lambda tx, t: handlers.fill(tx, r, t), clock)


def set_paused_(handlers: Handlers, p: bool, clock: BucketClock = SYSTEM_CLOCK) -> None:
    """``setPaused' h p = atomicallyWithMonotonicTime $ setPaused h p`` (LB:144-151)."""
    atomically_with_monotonic_time(lambda tx, t: handlers.set_paused(tx, p, t), clock)


def update_config_(handlers: Handlers, f: ConfigUpdate, clock: BucketClock = SYSTEM_CLOCK) -> None:
    """``updateConfig' h f = atomicallyWithMonotonicTime $ updateConfig h f`` (LB:154-161)."""
    atomically_with_monotonic_time(lambda tx, t: handlers.update_config(tx, f, t), clock)


# ---------------------------------------------------------------------------
# Running an action against a bucket
# ---------------------------------------------------------------------------


def exec_against_bucket[A](
    config: Config, action: Callable[[Handlers], A], clock: BucketClock = SYSTEM_CLOCK
) -> A:
    """Run ``action`` against a new bucket and return its result.

    If the bucket empties, ``on_empty`` runs and what it raises is thrown into
    this thread (``EmptyBucket`` for the LoP), which ends ``action``.

    Haskell: ``execAgainstBucket config action = snd <$> runAgainstBucket config action``
    (LB:167-178).
    """
    return run_against_bucket(config, action, clock)[1]


def exec_against_bucket_[A](
    action: Callable[[Handlers], A], clock: BucketClock = SYSTEM_CLOCK
) -> A:
    """``execAgainstBucket'``: :func:`exec_against_bucket` with :func:`dummy_config` (LB:182-193).

    Only useful for an action that sets the configuration with ``update_config``.
    """
    return exec_against_bucket(dummy_config(), action, clock)


def eval_against_bucket(
    config: Config, action: Callable[[Handlers], object], clock: BucketClock = SYSTEM_CLOCK
) -> State:
    """The bucket's :class:`State` when ``action`` ends. For tests.

    Haskell: ``evalAgainstBucket config action = fst <$> runAgainstBucket config action``
    (LB:197-208).
    """
    return run_against_bucket(config, action, clock)[0]


def run_against_bucket[A](
    config: Config, action: Callable[[Handlers], A], clock: BucketClock = SYSTEM_CLOCK
) -> tuple[State, A]:
    """Run ``action`` against a new bucket; return the bucket's final state and the result.

    The calling thread runs ``action``. A leaker thread runs beside it for as
    long as ``action`` runs (``withAsync``) and is cancelled when it ends,
    whether it returns or raises. The leaker starts leaking once
    ``maybeStartThread`` (``rate > 0``) has put the first version into the
    ``leakingPeriodVersionTMVar``.

    Haskell: ``runAgainstBucket`` (LB:212-285), its local ``maybeStartThread``
    (LB:248-251), ``setPaused`` (LB:253-256) and ``updateConfig`` (LB:258-285).
    """
    from vibe.core.resource_registry import with_async

    leaking_period_version_tmvar = TMVar()  # ``atomically newEmptyTMVar``
    tid = threading.get_ident()  # ``myThreadId``
    bucket = _init(config, clock)

    def leaker() -> None:
        threading.current_thread().name = LEAKER_LABEL  # ``labelThisThread``
        _leak(lambda tx: read_tmvar(tx, leaking_period_version_tmvar), tid, bucket, clock)

    def handlers_fill(tx: Transaction, r: Fraction, t: int) -> FillResult:
        return snapshot_fill(tx, bucket, r, t)[1]

    def handlers_set_paused(tx: Transaction, paused: bool, t: int) -> None:
        _set_paused(tx, bucket, paused, t)

    def handlers_update_config(tx: Transaction, f: ConfigUpdate, t: int) -> None:
        _update_config(tx, leaking_period_version_tmvar, bucket, f, t)

    def inner(_thread: object) -> tuple[State, A]:
        atomically_with_monotonic_time(
            lambda tx, t: _maybe_start_thread(tx, None, leaking_period_version_tmvar, bucket, t),
            clock,
        )
        result = action(
            Handlers(
                fill=handlers_fill,
                set_paused=handlers_set_paused,
                update_config=handlers_update_config,
            )
        )
        state = atomically_with_monotonic_time(lambda tx, t: snapshot(tx, bucket, t), clock)
        return state, result

    return with_async(leaker, inner)


def _maybe_start_thread(
    tx: Transaction,
    m_leaking_period_version: int | None,
    leaking_period_version_tmvar: TMVar,
    bucket: TVar,
    time: int,
) -> None:
    """Start the leaker (put a version into its ``TMVar``) if the rate is positive.

    The new version is ``maybe 0 (+ 1) mLeakingPeriodVersion``: ``0`` when the
    ``TMVar`` was empty, which also happens after a stretch with a
    non-positive rate. The put is a ``tryPutTMVar``: a full ``TMVar`` is left
    as it is.

    Haskell: ``maybeStartThread`` (LB:248-251).
    """
    state = snapshot(tx, bucket, time)
    if state.config.rate > 0:
        version = 0 if m_leaking_period_version is None else m_leaking_period_version + 1
        _try_put_tmvar(tx, leaking_period_version_tmvar, version)


def _set_paused(tx: Transaction, bucket: TVar, paused: bool, time: int) -> None:
    """Snapshot the bucket at ``time`` (leaking up to now), then set ``paused``.

    It does not touch the version ``TMVar``, so it does not wake the leaker:
    a pausing bucket's leaker wakes at its old deadline, finds the level
    unchanged and waits again.

    Haskell: ``setPaused`` in ``runAgainstBucket`` (LB:253-256).
    """
    new_state = snapshot(tx, bucket, time)
    tx.write(bucket, replace(new_state, paused=paused))


def _update_config(
    tx: Transaction,
    leaking_period_version_tmvar: TMVar,
    bucket: TVar,
    f: ConfigUpdate,
    time: int,
) -> None:
    """Apply ``f`` to ``(level, config)`` at ``time``, clamp the level, bump the generation.

    Then empty the version ``TMVar`` and put the next version back if the new
    rate is positive, which wakes a leaker waiting on the old version. A rate
    of 0 leaves the ``TMVar`` empty, and the leaker stops at its next
    iteration; a later positive rate puts version 0 again.

    Haskell: ``updateConfig`` in ``runAgainstBucket`` (LB:258-285).
    """
    old = snapshot(tx, bucket, time)
    new_level, new_config = f((old.level, old.config))
    new_level_clamped = _clamp(Fraction(0), new_config.capacity, new_level)
    tx.write(
        bucket,
        State(
            level=new_level_clamped,
            time=time,
            paused=old.paused,
            config_generation=old.config_generation + 1,
            config=new_config,
        ),
    )
    m_leaking_period_version = _try_take_tmvar(tx, leaking_period_version_tmvar)
    _maybe_start_thread(tx, m_leaking_period_version, leaking_period_version_tmvar, bucket, time)


def _init(config: Config, clock: BucketClock) -> TVar:
    """A new bucket, full at the current time.

    Haskell: ``init`` (LB:289-302).
    """
    now = clock.get_monotonic_time()
    return TVar(
        State(level=config.capacity, time=now, paused=False, config_generation=0, config=config)
    )


# ---------------------------------------------------------------------------
# The leaker
# ---------------------------------------------------------------------------


def _leak(
    leaking_period_version_stm: Callable[[Transaction], int],
    action_thread_id: int,
    bucket: TVar,
    clock: BucketClock,
) -> None:
    """The leaker: forever wait until the bucket would be empty, then run ``on_empty`` if it is.

    Each round:

    1. Block until a version is available (``leakingPeriodVersionSTM``).
    2. Snapshot the bucket at the current time, in a second transaction (LB:363-366: one
       transaction would read the time before a long block).
    3. If ``level <= 0``, or ``level / rate`` rounds down to 0 µs, run
       ``on_empty``. Anything it raises is thrown into the action's thread
       (``handle (\\e -> throwTo actionThreadId e)``). Then block until the
       configuration generation changes.
    4. Otherwise register a timer for ``level / rate`` and block until it fires
       or the version changes (the ``orElse``).

    ``level / rate`` is only computed when ``level > 0``, as Haskell's ``||``
    only forces it then.

    Haskell: ``leak`` (LB:342-387), Note [Leaky bucket design] (LB:304-338).
    """
    from vibe.core.resource_registry import AsyncCancelled, _throw_to

    while True:
        leaking_period_version = atomically(leaking_period_version_stm, max_retries=BLOCKING)
        state = atomically_with_monotonic_time(lambda tx, t: snapshot(tx, bucket, t), clock)
        level = state.level
        old_config_generation = state.config_generation
        rate = state.config.rate
        on_empty = state.config.on_empty
        if level <= 0 or _time_to_wait_microseconds(level, rate) <= 0:
            try:
                on_empty()
            except AsyncCancelled:
                # The leaker's own cancel (``withAsync`` ending). ``onEmpty`` is
                # ``throwIO`` or ``pure ()`` in every Haskell caller, so a
                # cancel never lands inside it there; forwarding it would
                # cancel the action instead of the leaker.
                raise
            except BaseException as e:  # ``handle (\(e :: SomeException) -> ...)``
                _throw_to(action_thread_id, e)
            # ``blockUntilChanged configGeneration oldConfigGeneration $ readTVar bucket``
            atomically(
                lambda tx: _block_until_generation_changed(tx, bucket, old_config_generation),
                max_retries=BLOCKING,
            )
        else:
            time_to_wait_microseconds = _time_to_wait_microseconds(level, rate)
            var_timeout = clock.register_delay(time_to_wait_microseconds)
            atomically(
                lambda tx: _wait_timeout_or_version_change(
                    tx, var_timeout, leaking_period_version_stm, leaking_period_version
                ),
                max_retries=BLOCKING,
            )


def _time_to_wait_microseconds(level: Fraction, rate: Fraction) -> int:
    """``diffTimeToMicrosecondsAsInt (secondsRationalToDiffTime (level / rate))`` (LB:369-370).

    A zero ``rate`` raises :class:`ZeroDivisionError`, as Haskell's ``Ratio``
    division raises ``RatioZeroDenominator``.
    """
    return diff_time_to_microseconds_as_int(seconds_rational_to_diff_time(level / rate))


def _block_until_generation_changed(tx: Transaction, bucket: TVar, old_generation: int) -> None:
    """``blockUntilChanged configGeneration oldConfigGeneration (readTVar bucket)``.

    Haskell: ``blockUntilChanged`` (ouroboros-consensus
    ``.../Ouroboros/Consensus/Util/STM.hs:47-56``), as used at LB:378.
    """
    if tx.read(bucket).config_generation == old_generation:
        raise RetryTransaction


def _wait_timeout_or_version_change(
    tx: Transaction,
    var_timeout: TVar,
    leaking_period_version_stm: Callable[[Transaction], int],
    leaking_period_version: int,
) -> None:
    """``(check =<< readTVar varTimeout) `orElse` (void $ blockUntilChanged id v versionSTM)``.

    One body for the ``orElse``: neither branch writes, so this is the same
    transaction. An empty version ``TMVar`` makes the second branch retry,
    so only the timer can end the wait then (LB:385-387).
    """
    if tx.read(var_timeout):
        return
    if leaking_period_version_stm(tx) == leaking_period_version:  # may retry (empty TMVar)
        raise RetryTransaction


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------


def snapshot(tx: Transaction, bucket: TVar, new_time: int) -> State:
    """The bucket's state at ``new_time``, written back.

    Haskell: ``snapshot bucket newTime = fst <$> snapshotFill bucket 0 newTime`` (LB:391-396).
    """
    return snapshot_fill(tx, bucket, Fraction(0), new_time)[0]


def snapshot_fill(
    tx: Transaction, bucket: TVar, to_add: Fraction, new_time: int
) -> tuple[State, FillResult]:
    """Leak the bucket up to ``new_time``, add ``to_add``, write the new state back.

    ``leaked = elapsed * rate`` unless paused; the leaked level and the filled
    level are each clamped to ``[0, capacity]``; the fill overflows when the
    leaked level plus ``to_add`` is above capacity, and then the level is the
    filled (capped) one if ``fill_on_overflow``, else the leaked one.
    ``to_add`` may be negative; Haskell leaves that case open (LB:401) and so
    does this port.

    Haskell: ``snapshotFill`` (LB:402-419).
    """
    s: State = tx.read(bucket)
    config = s.config
    rate, capacity, fill_on_overflow = config.rate, config.capacity, config.fill_on_overflow
    elapsed = new_time - s.time  # ``diffTime newTime time``
    leaked = Fraction(0) if s.paused else diff_time_to_seconds_rational(elapsed) * rate
    level_leaked = _clamp(Fraction(0), capacity, s.level - leaked)
    level_filled = _clamp(Fraction(0), capacity, level_leaked + to_add)
    overflew = level_leaked + to_add > capacity
    new_level = level_filled if (not overflew or fill_on_overflow) else level_leaked
    new_state = State(
        level=new_level,
        time=new_time,
        paused=s.paused,
        config_generation=s.config_generation,
        config=config,
    )
    tx.write(bucket, new_state)
    return new_state, FillResult.OVERFLEW if overflew else FillResult.DID_NOT_OVERFLOW


def _clamp(lo: Fraction, hi: Fraction, x: Fraction) -> Fraction:
    """``Data.Ord.clamp (lo, hi) x = min hi (max lo x)`` (base).

    With ``hi < lo`` (a negative capacity) the answer is ``hi``, as base's is.
    """
    return min(hi, max(lo, x))


def _try_take_tmvar(tx: Transaction, tmvar: TMVar) -> int | None:
    """``tryTakeTMVar``: the value (emptying the ``TMVar``), or ``None`` if empty."""
    try:
        return _take_tmvar(tx, tmvar)
    except RetryTransaction:
        return None


def _try_put_tmvar(tx: Transaction, tmvar: TMVar, value: int) -> bool:
    """``tryPutTMVar``: fill an empty ``TMVar``; ``False`` (and no change) if it is full."""
    try:
        _put_tmvar(tx, tmvar, value)
    except RetryTransaction:
        return False
    return True
