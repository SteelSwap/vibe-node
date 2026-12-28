"""LedgerDB snapshot policy and the snapshot request queue, as Haskell defines them.

Plan module 6.4, part d (m7.6.4d, VNODE-730). This is the "Policy" and the
"Requesting snapshots" sections of ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots``
and the snapshot constructors of ``SanityCheckIssue``. The file container,
names and trimming are :mod:`vibe.cardano.storage.ledger_db.snapshots` (6.4a);
``implTryTakeSnapshot``, which uses everything here, is in
:mod:`vibe.cardano.storage.ledger_db.v2.impl`. The thread serving the queue
(``Background.snapshotRunner``, which draws the randomised delay and traces
``SnapshotRequestDelayed``) is the ChainDB's, ``chain_db.background.snapshot_runner`` (m7.6.7c).

Haskell, paths under ``vendor/ouroboros-consensus/`` at 88ae3dbc (cardano-node
11.2.4; ``OC`` is ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus``):

* OC/Storage/LedgerDB/Snapshots.hs:519-521 ``NumOfDiskSnapshots``, :535-563
  ``SnapshotPolicy``, :568-576 ``SnapshotDelayRange``, :578-587
  ``SnapshotSelectorContext``, :615-643 ``SnapshotFrequencyArgs``,
  ``SnapshotFrequency``, ``SnapshotInterval``, :645-648
  ``resolveSnapshotInterval``, :650-692 ``SnapshotPolicyArgs``,
  ``defaultSnapshotPolicyArgs`` and ``mithrilSnapshotPolicyArgs``, :711-789
  ``SnapshotPolicyInfo``, ``snapshotPolicyInfo``, ``SnapshotPolicyMismatch``,
  ``snapshotPolicyIntervalTime`` and ``snapshotPolicyMismatches``, :792-861
  ``defaultSnapshotPolicy``, :866-915 ``mithrilEpochSize`` and
  ``sanityCheckSnapshotPolicyArgs``, :923-1056 ``SnapshotRequest``,
  ``SnapshotRequestQueue`` and its operations, :1062-1076 the
  ``TraceSnapshotEvent`` constructors ``ConfiguredSnapshotPolicy``,
  ``SnapshotRequestDelayed`` and ``SnapshotRequestCompleted``;
* OC/Block/SupportsSanityCheck.hs:32-135 ``SanityCheckIssue`` and its
  ``displayException`` texts.

Python shape. ``DiffTime`` and ``Time`` are seconds (``float``, or an ``int``
or ``Fraction``: only comparisons and subtraction are used); ``Time`` is
``time.monotonic`` (``getMonotonicTime``). ``SlotNo`` and ``Word64`` are
``int``. The queue's ``StrictTMVar`` and ``StrictTVar`` are
:mod:`vibe.core.stm`'s; the server's wait is a blocking ``retry``, which a
``ResourceRegistry`` cancel interrupts as GHC's ``throwTo`` does.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.core import stm
from vibe.core.resource_registry import general_bracket

if TYPE_CHECKING:
    from vibe.cardano.consensus.blockchain_time import SlotLength

__haskell_module__ = "Ouroboros.Consensus.Storage.LedgerDB.Snapshots"

__all__ = [
    "DEFAULT_SNAPSHOT_POLICY_ARGS",
    "MITHRIL_EPOCH_SIZE",
    "MITHRIL_SNAPSHOT_POLICY_ARGS",
    "ConfiguredSnapshotPolicy",
    "DefaultSnapshotInterval",
    "DisableSnapshots",
    "RequestedSnapshotInterval",
    "SanityCheckIssue",
    "SnapshotDelayRange",
    "SnapshotDelayRangeInverted",
    "SnapshotDelayRangeNegativeMinimum",
    "SnapshotFrequency",
    "SnapshotFrequencyArgs",
    "SnapshotInterval",
    "SnapshotIntervalNotDivisorOfEpoch",
    "SnapshotNumZero",
    "SnapshotPolicy",
    "SnapshotPolicyArgs",
    "SnapshotPolicyInfo",
    "SnapshotPolicyMismatch",
    "SnapshotRateLimitDisabled",
    "SnapshotRateLimitSuspiciouslyLarge",
    "SnapshotRequest",
    "SnapshotRequestCompleted",
    "SnapshotRequestDelayed",
    "SnapshotRequestQueue",
    "SnapshotSelectorContext",
    "default_snapshot_policy",
    "display_sanity_check_issue",
    "new_snapshot_request_queue",
    "resolve_snapshot_interval",
    "sanity_check_snapshot_policy_args",
    "snapshot_policy_args_from_config",
    "snapshot_policy_info",
    "snapshot_policy_interval_time",
    "snapshot_policy_mismatches",
    "snapshot_request_in_flight",
    "try_enqueue_snapshot_request",
    "try_with_snapshot_request",
    "with_snapshot_request",
]

type DiffTime = float | int | Fraction
"""``Data.Time.Clock.DiffTime`` as seconds."""


# ---------------------------------------------------------------------------
# Policy (Snapshots.hs:515-861)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SnapshotDelayRange:
    """The range of the randomised delay between requesting and taking a snapshot.

    Haskell: ``SnapshotDelayRange`` (Snapshots.hs:568-576).
    """

    minimum_delay: DiffTime
    maximum_delay: DiffTime


@dataclass(frozen=True, slots=True)
class SnapshotSelectorContext:
    """What the selector sees: the time since the last snapshot and the immutable slots.

    ``time_since_last`` is ``None`` until this process completed a snapshot
    request (snapshots may still exist on disk). ``snapshot_slots`` is
    increasing.

    Haskell: ``SnapshotSelectorContext`` (Snapshots.hs:578-587).
    """

    time_since_last: DiffTime | None
    snapshot_slots: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class DefaultSnapshotInterval:
    """``40 k`` slots, resolved once ``k`` is known.

    Haskell: ``SnapshotInterval`` constructor ``DefaultSnapshotInterval`` (Snapshots.hs:637-643).
    """


@dataclass(frozen=True, slots=True)
class RequestedSnapshotInterval:
    """An explicit number of slots, a ``NonZero Word64``.

    Haskell: ``SnapshotInterval`` constructor ``RequestedSnapshotInterval`` (Snapshots.hs:637-643).
    """

    slots: int

    def __post_init__(self) -> None:
        if not 0 < self.slots < 2**64:
            raise ValueError("RequestedSnapshotInterval: the interval is a NonZero Word64")


type SnapshotInterval = DefaultSnapshotInterval | RequestedSnapshotInterval
"""Haskell: ``SnapshotInterval`` (Snapshots.hs:637-643)."""


def resolve_snapshot_interval(k: int, interval: SnapshotInterval) -> int:
    """The interval in slots: ``40 k`` for the default, else the requested number.

    Haskell: ``resolveSnapshotInterval`` (Snapshots.hs:645-648).
    """
    if isinstance(interval, DefaultSnapshotInterval):
        return 40 * k
    return interval.slots


@dataclass(frozen=True, slots=True)
class SnapshotFrequencyArgs:
    """When to snapshot: every ``interval`` slots from ``offset``, rate limited.

    A non-positive ``rate_limit`` disables the rate limit.

    Haskell: ``SnapshotFrequencyArgs`` (Snapshots.hs:615-626).
    """

    interval: SnapshotInterval
    offset: int
    rate_limit: DiffTime
    delay_snapshot_range: SnapshotDelayRange


@dataclass(frozen=True, slots=True)
class DisableSnapshots:
    """Haskell: ``SnapshotFrequency`` constructor ``DisableSnapshots`` (Snapshots.hs:628-631)."""


type SnapshotFrequency = SnapshotFrequencyArgs | DisableSnapshots
"""``SnapshotFrequency SnapshotFrequencyArgs | DisableSnapshots``; the wrapper
constructor is the :class:`SnapshotFrequencyArgs` itself (Snapshots.hs:628-631)."""


@dataclass(frozen=True, slots=True)
class SnapshotPolicyArgs:
    """The configured policy: its frequency and how many snapshots to keep.

    ``num`` is ``NumOfDiskSnapshots`` (a ``Word``, Snapshots.hs:519-521).

    Haskell: ``SnapshotPolicyArgs`` (Snapshots.hs:650-655).
    """

    frequency: SnapshotFrequency
    num: int

    def __post_init__(self) -> None:
        if not 0 <= self.num < 2**64:
            raise ValueError("NumOfDiskSnapshots is a Word")


MITHRIL_SNAPSHOT_POLICY_ARGS = SnapshotPolicyArgs(
    frequency=SnapshotFrequencyArgs(
        interval=DefaultSnapshotInterval(),
        offset=0,
        rate_limit=10 * 60,
        delay_snapshot_range=SnapshotDelayRange(5 * 60, 6 * 60 * 60),
    ),
    num=2,
)
"""Interval ``40 k`` from offset 0, rate limit 10 minutes, delay 5 minutes to
6 hours, keep 2. Haskell: ``mithrilSnapshotPolicyArgs`` (Snapshots.hs:661-692)."""

DEFAULT_SNAPSHOT_POLICY_ARGS = MITHRIL_SNAPSHOT_POLICY_ARGS
"""Haskell: ``defaultSnapshotPolicyArgs = mithrilSnapshotPolicyArgs`` (Snapshots.hs:657-659)."""


@dataclass(frozen=True, slots=True)
class SnapshotPolicy:
    """The policy the LedgerDB runs: how many to keep, which slots, the delay range.

    ``on_disk_snapshot_selector`` returns an increasing sublist of the
    context's ``snapshot_slots``.

    Haskell: ``SnapshotPolicy`` (Snapshots.hs:535-563).
    """

    on_disk_num_snapshots: int
    on_disk_snapshot_selector: Callable[[SnapshotSelectorContext], list[int]]
    on_disk_snapshot_delay_range: SnapshotDelayRange


def default_snapshot_policy(k: int, args: SnapshotPolicyArgs) -> SnapshotPolicy:
    """The policy cardano-node runs, from the security parameter and the arguments.

    For each consecutive pair ``(candidate, next)`` of immutable slots, the
    candidate is selected when some ``offset + n * interval`` (``n >= 0``)
    lies in ``(candidate, next]``. Nothing is selected while the time since
    the last completed request is under the rate limit (or at all under
    ``DisableSnapshots``), and with a positive rate limit only the last of the
    selected slots is kept.

    Haskell: ``defaultSnapshotPolicy`` (Snapshots.hs:792-861).
    """
    frequency = args.frequency

    def passes_rate_limit_check(t: DiffTime) -> bool:
        if isinstance(frequency, DisableSnapshots):
            return False
        return t >= frequency.rate_limit

    def selector(ctx: SnapshotSelectorContext) -> list[int]:
        if ctx.time_since_last is not None and not passes_rate_limit_check(ctx.time_since_last):
            return []
        if isinstance(frequency, DisableSnapshots):
            return []
        interval = resolve_snapshot_interval(k, frequency.interval)
        offset = frequency.offset
        slots = ctx.snapshot_slots

        def should_take_snapshot(candidate: int, nxt: int) -> int | None:
            # Is there an ``n >= 0`` with ``candidate < offset + n * interval <= nxt``?
            if nxt < offset:
                return None
            n = (nxt - offset) // interval
            if candidate < offset + n * interval:
                return candidate
            return None

        chosen = [
            s
            for s in (should_take_snapshot(c, nx) for c, nx in zip(slots, slots[1:], strict=False))
            if s is not None
        ]
        # ``applyRateLimit``: with a rate limit, at most the last one.
        if frequency.rate_limit > 0:
            return chosen[-1:]
        return chosen

    delay_range = (
        SnapshotDelayRange(0, 0)
        if isinstance(frequency, DisableSnapshots)
        else frequency.delay_snapshot_range
    )
    return SnapshotPolicy(
        on_disk_num_snapshots=args.num,
        on_disk_snapshot_selector=selector,
        on_disk_snapshot_delay_range=delay_range,
    )


# --- The policy as configured, for the trace (Snapshots.hs:693-789) -----------


@dataclass(frozen=True, slots=True)
class SnapshotPolicyInfo:
    """The policy the LedgerDB was opened with, for ``ConfiguredSnapshotPolicy``.

    ``interval_slots`` is the resolved interval, ``None`` when snapshots are
    disabled. ``slot_length_at_tip`` is the slot length of the era at the
    opened tip, from the ledger's hard-fork summary; it is ``None`` only for a
    test ledger that has no hard-fork history (vibe-only: Haskell's test
    blocks have one, a never-forking summary).

    Haskell: ``SnapshotPolicyInfo`` (Snapshots.hs:711-725).
    """

    security_param: int
    args: SnapshotPolicyArgs
    interval_slots: int | None
    slot_length_at_tip: SlotLength | None


def snapshot_policy_info(
    k: int, args: SnapshotPolicyArgs, slot_length_at_tip: SlotLength | None
) -> SnapshotPolicyInfo:
    """Haskell: ``snapshotPolicyInfo`` (Snapshots.hs:727-745)."""
    freq = args.frequency
    interval = (
        None if isinstance(freq, DisableSnapshots) else resolve_snapshot_interval(k, freq.interval)
    )
    return SnapshotPolicyInfo(k, args, interval, slot_length_at_tip)


class SnapshotPolicyMismatch(enum.Enum):
    """A seconds-valued setting that is at least the interval's wall-clock length.

    Haskell: ``SnapshotPolicyMismatch`` (Snapshots.hs:746-762).
    """

    WriteDelayExceedsInterval = "WriteDelayExceedsInterval"
    RateLimitExceedsInterval = "RateLimitExceedsInterval"


def snapshot_policy_interval_time(info: SnapshotPolicyInfo) -> Fraction | None:
    """The interval in seconds at the slot length at the tip; ``None`` when disabled.

    Haskell: ``snapshotPolicyIntervalTime`` (Snapshots.hs:764-772).
    """
    if info.interval_slots is None or info.slot_length_at_tip is None:
        return None
    return info.interval_slots * info.slot_length_at_tip.seconds


def snapshot_policy_mismatches(info: SnapshotPolicyInfo) -> list[SnapshotPolicyMismatch]:
    """The write delay and the rate limit, each against the interval's length.

    Haskell: ``snapshotPolicyMismatches`` (Snapshots.hs:774-789).
    """
    freq = info.args.frequency
    interval_time = snapshot_policy_interval_time(info)
    if isinstance(freq, DisableSnapshots) or interval_time is None:
        return []
    out: list[SnapshotPolicyMismatch] = []
    if freq.delay_snapshot_range.maximum_delay >= interval_time:
        out.append(SnapshotPolicyMismatch.WriteDelayExceedsInterval)
    if freq.rate_limit >= interval_time:
        out.append(SnapshotPolicyMismatch.RateLimitExceedsInterval)
    return out


# --- Sanity checks (Snapshots.hs:862-915, Block/SupportsSanityCheck.hs:32-135) -


MITHRIL_EPOCH_SIZE = 432_000
"""The Cardano mainnet epoch length in slots. Haskell: ``mithrilEpochSize`` (Snapshots.hs:862-867)."""


@dataclass(frozen=True, slots=True)
class SnapshotDelayRangeInverted:
    """Haskell: ``SanityCheckIssue`` constructor ``SnapshotDelayRangeInverted`` (SupportsSanityCheck.hs:39-43)."""

    minimum_delay: DiffTime
    maximum_delay: DiffTime


@dataclass(frozen=True, slots=True)
class SnapshotDelayRangeNegativeMinimum:
    """Haskell: ``SanityCheckIssue`` constructor ``SnapshotDelayRangeNegativeMinimum`` (SupportsSanityCheck.hs:44-48)."""

    minimum_delay: DiffTime


@dataclass(frozen=True, slots=True)
class SnapshotRateLimitDisabled:
    """Haskell: ``SanityCheckIssue`` constructor ``SnapshotRateLimitDisabled`` (SupportsSanityCheck.hs:49-52)."""


@dataclass(frozen=True, slots=True)
class SnapshotRateLimitSuspiciouslyLarge:
    """Haskell: ``SanityCheckIssue`` constructor ``SnapshotRateLimitSuspiciouslyLarge`` (SupportsSanityCheck.hs:53-58)."""

    rate_limit: DiffTime


@dataclass(frozen=True, slots=True)
class SnapshotNumZero:
    """Haskell: ``SanityCheckIssue`` constructor ``SnapshotNumZero`` (SupportsSanityCheck.hs:59-63)."""


@dataclass(frozen=True, slots=True)
class SnapshotIntervalNotDivisorOfEpoch:
    """Haskell: ``SanityCheckIssue`` constructor ``SnapshotIntervalNotDivisorOfEpoch`` (SupportsSanityCheck.hs:64-69)."""

    interval: int


type SanityCheckIssue = (
    SnapshotDelayRangeInverted
    | SnapshotDelayRangeNegativeMinimum
    | SnapshotRateLimitDisabled
    | SnapshotRateLimitSuspiciouslyLarge
    | SnapshotNumZero
    | SnapshotIntervalNotDivisorOfEpoch
)
"""The snapshot constructors of ``SanityCheckIssue`` (SupportsSanityCheck.hs:32-70).
``InconsistentSecurityParam`` belongs to ``checkSecurityParamConsistency``
(the HFC's sanity check), which is not ported here."""


def sanity_check_snapshot_policy_args(k: int, args: SnapshotPolicyArgs) -> list[SanityCheckIssue]:
    """Suspicious settings in ``args``, in Haskell's order; empty when there are none.

    The frequency checks are skipped under ``DisableSnapshots``.

    Haskell: ``sanityCheckSnapshotPolicyArgs`` (Snapshots.hs:868-915).
    """
    issues: list[SanityCheckIssue | None] = [SnapshotNumZero() if args.num == 0 else None]
    freq = args.frequency
    if isinstance(freq, SnapshotFrequencyArgs):
        mn, mx = freq.delay_snapshot_range.minimum_delay, freq.delay_snapshot_range.maximum_delay
        if mn < 0:
            issues.append(SnapshotDelayRangeNegativeMinimum(mn))
        elif mn > mx:
            issues.append(SnapshotDelayRangeInverted(mn, mx))
        rl = freq.rate_limit
        issues.append(SnapshotRateLimitDisabled() if rl <= 0 else None)
        issues.append(SnapshotRateLimitSuspiciouslyLarge(rl) if rl > 86_400 else None)
        interval = resolve_snapshot_interval(k, freq.interval)
        issues.append(
            SnapshotIntervalNotDivisorOfEpoch(interval)
            if MITHRIL_EPOCH_SIZE % interval != 0
            else None
        )
    return [i for i in issues if i is not None]


def _show_diff_time(t: DiffTime) -> str:
    """``show :: DiffTime -> String``: ``showFixed True`` of the picoseconds, then ``s``."""
    pico = round(Fraction(t) * 10**12)
    sign = "-" if pico < 0 else ""
    whole, frac = divmod(abs(pico), 10**12)
    digits = f"{frac:012d}".rstrip("0")
    return f"{sign}{whole}{'.' + digits if digits else ''}s"


def display_sanity_check_issue(issue: SanityCheckIssue) -> str:
    """The issue's text for the operator.

    Haskell: ``displayException`` of ``SanityCheckIssue`` (SupportsSanityCheck.hs:72-135).
    """
    match issue:
        case SnapshotDelayRangeInverted(mn, mx):
            return (
                "SnapshotDelayRangeInverted: The configured snapshot delay range has "
                f"minimumDelay ({_show_diff_time(mn)}) greater than maximumDelay "
                f"({_show_diff_time(mx)}). The random snapshot delay will be sampled from an "
                "inverted range. Please ensure minimumDelay <= maximumDelay in "
                "sfaDelaySnapshotRange."
            )
        case SnapshotDelayRangeNegativeMinimum(mn):
            return (
                "SnapshotDelayRangeNegativeMinimum: The configured snapshot delay range has a "
                f"negative minimumDelay: {_show_diff_time(mn)}. A negative delay has no "
                "meaningful interpretation. Please set minimumDelay to a non-negative value in "
                "sfaDelaySnapshotRange."
            )
        case SnapshotRateLimitDisabled():
            return (
                "SnapshotRateLimitDisabled: The configured sfaRateLimit is non-positive, which "
                "disables snapshot rate limiting entirely. Without a rate limit, snapshots may "
                "be taken very frequently during bulk sync, causing excessive disk I/O. The "
                "default rate limit is 10 minutes."
            )
        case SnapshotRateLimitSuspiciouslyLarge(rl):
            return (
                f"SnapshotRateLimitSuspiciouslyLarge: The configured sfaRateLimit "
                f"({_show_diff_time(rl)}) exceeds 24 hours. At steady state, the node may go "
                "more than a day between snapshots, significantly increasing replay time after "
                "an unclean restart. The default rate limit is 10 minutes."
            )
        case SnapshotNumZero():
            return (
                "SnapshotNumZero: The configured number of on-disk snapshots to keep (spaNum) "
                "is 0. Snapshots will be written to disk and immediately deleted, leaving "
                "nothing for crash recovery. The node will have to replay the chain from "
                "genesis on every unclean restart. Consider setting spaNum to at least 2 (the "
                "default)."
            )
        case SnapshotIntervalNotDivisorOfEpoch(interval):
            return (
                f"SnapshotIntervalNotDivisorOfEpoch: The configured sfaInterval ({interval} "
                "slots) does not evenly divide the Cardano mainnet epoch length (432000 slots). "
                "Snapshots will not consistently land on epoch boundaries, which breaks Mithril "
                "compatibility. Consider using an interval that divides 432000 evenly, such as "
                "4320 (the default, = 2k for k=2160)."
            )
    raise TypeError(f"not a snapshot SanityCheckIssue: {issue!r}")


def snapshot_policy_args_from_config(policy: Mapping[str, Any]) -> SnapshotPolicyArgs:
    """The ``SnapshotPolicyArgs`` of the node configuration's resolved snapshot policy.

    The configuration parsers (:mod:`vibe.cardano.node.pom`,
    :mod:`vibe.cardano.node.cardano_config`) resolve the policy to a dict
    ``{interval, offset, rate_limit, delay_range, num_of_disk_snapshots}``
    (``interval`` is ``"DefaultSnapshotInterval"`` or a slot count), the
    stand-in for the ``SnapshotPolicyArgs`` value Haskell's ``POM`` builds.
    A node configuration cannot disable snapshots, so the result always has a
    :class:`SnapshotFrequencyArgs`. Anything else in the dict raises.

    Haskell: ``parseLedgerDbConfig`` (vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/POM.hs:491-581),
    which builds ``SnapshotPolicyArgs (SnapshotFrequency SnapshotFrequencyArgs{..}) num``.
    """
    keys = {"interval", "offset", "rate_limit", "delay_range", "num_of_disk_snapshots"}
    if set(policy) != keys:
        raise ValueError(f"snapshot policy keys {sorted(policy)!r}, expected {sorted(keys)!r}")
    raw = policy["interval"]
    interval: SnapshotInterval
    if raw == "DefaultSnapshotInterval":
        interval = DefaultSnapshotInterval()
    elif isinstance(raw, int) and not isinstance(raw, bool):
        interval = RequestedSnapshotInterval(raw)
    else:
        raise ValueError(f"snapshot interval {raw!r}")
    lo, hi = policy["delay_range"]
    return SnapshotPolicyArgs(
        frequency=SnapshotFrequencyArgs(
            interval=interval,
            offset=policy["offset"],
            rate_limit=policy["rate_limit"],
            delay_snapshot_range=SnapshotDelayRange(lo, hi),
        ),
        num=policy["num_of_disk_snapshots"],
    )


# ---------------------------------------------------------------------------
# Requesting snapshots (Snapshots.hs:916-1056)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SnapshotRequest:
    """A pending request: the states are chosen and their handles duplicated, nothing written.

    ``write_snapshots`` writes the snapshots and closes the handles the
    request holds.

    Haskell: ``SnapshotRequest`` (Snapshots.hs:916-936).
    """

    requested_at: float
    slots: tuple[int, ...]
    write_snapshots: Callable[[], None]

    def __post_init__(self) -> None:
        if not self.slots:
            raise ValueError("SnapshotRequest: snapshotRequestSlots is a NonEmpty")


class SnapshotRequestQueue:
    """A queue of at most one :class:`SnapshotRequest`, occupied until it is served.

    The producer never blocks (:func:`try_enqueue_snapshot_request` drops a
    request when the queue is occupied); the server waits on it
    (:func:`with_snapshot_request`). The request waits in ``_pending`` until a
    server takes it; from then on only ``_busy`` says the queue is occupied.
    INVARIANT: while ``_busy`` is true, ``_pending`` is empty.

    Haskell: ``SnapshotRequestQueue`` (Snapshots.hs:938-980).
    """

    __slots__ = ("_busy", "_pending", "delay_range")

    def __init__(self, delay_range: SnapshotDelayRange) -> None:
        self.delay_range = delay_range  # ``snapshotQueueDelayRange``
        self._pending = stm.TMVar()  # ``snapshotQueuePending``
        self._busy = stm.TVar(False)  # ``snapshotQueueBusy``


def new_snapshot_request_queue(delay_range: SnapshotDelayRange) -> SnapshotRequestQueue:
    """Haskell: ``newSnapshotRequestQueue`` (Snapshots.hs:982-991)."""
    return SnapshotRequestQueue(delay_range)


def snapshot_request_in_flight(q: SnapshotRequestQueue) -> bool:
    """Whether a request is queued or being served; a hint, it may change at once.

    Haskell: ``snapshotRequestInFlight`` (Snapshots.hs:993-1003).
    """

    def tx(t: stm.Transaction) -> bool:
        return bool(t.read(q._busy)) or not stm.is_empty_tmvar(t, q._pending)

    return stm.atomically(tx)


def try_enqueue_snapshot_request(q: SnapshotRequestQueue, req: SnapshotRequest) -> bool:
    """Enqueue unless a request is queued or being served; never blocks.

    ``False`` means dropped: the caller releases what the request holds.

    Haskell: ``tryEnqueueSnapshotRequest`` (Snapshots.hs:1005-1012), ``tryPutTMVar``.
    """

    def tx(t: stm.Transaction) -> bool:
        if t.read(q._busy) or not stm.is_empty_tmvar(t, q._pending):
            return False
        stm.put_tmvar(t, q._pending, req)
        return True

    return stm.atomically(tx)


def _acquire_snapshot_request(t: stm.Transaction, q: SnapshotRequestQueue) -> SnapshotRequest:
    """Take the pending request, marking the queue busy; ``retry`` when there is none.

    Haskell: ``acquireSnapshotRequest`` (Snapshots.hs:1014-1019).
    """
    req: SnapshotRequest = stm.take_tmvar(t, q._pending)
    t.write(q._busy, True)
    return req


def _release_snapshot_request(q: SnapshotRequestQueue) -> None:
    """Haskell: ``releaseSnapshotRequest`` (Snapshots.hs:1021-1022)."""
    stm.atomically(lambda t: t.write(q._busy, False))


def with_snapshot_request[A](q: SnapshotRequestQueue, serve: Callable[[SnapshotRequest], A]) -> A:
    """Wait for a request, then serve it; the queue is freed once ``serve`` returns or raises.

    The take runs masked and its wait is interruptible; ``serve`` runs in the
    caller's masking state. The request is handed over in a one-element box
    that ``serve``'s call empties, so nothing here keeps it reachable while
    ``serve`` runs (the reason Haskell avoids ``bracket``).

    Haskell: ``withSnapshotRequest`` (Snapshots.hs:1024-1042).
    """

    def acquire() -> list[SnapshotRequest]:
        return [stm.atomically(lambda t: _acquire_snapshot_request(t, q), stm.BLOCKING)]

    def release(_box: list[SnapshotRequest], _exit: Any) -> None:
        _release_snapshot_request(q)

    return general_bracket(acquire, release, lambda box: serve(box.pop()))[0]


def try_with_snapshot_request(
    q: SnapshotRequestQueue, serve: Callable[[SnapshotRequest], None]
) -> None:
    """Like :func:`with_snapshot_request`, but return at once when no request is queued.

    Haskell: ``tryWithSnapshotRequest`` (Snapshots.hs:1044-1056), ``orElse pure Nothing``.
    """

    def take(t: stm.Transaction) -> list[SnapshotRequest]:
        if stm.is_empty_tmvar(t, q._pending):
            return []
        return [_acquire_snapshot_request(t, q)]

    def acquire() -> tuple[list[SnapshotRequest], bool]:
        box = stm.atomically(take)
        return box, bool(box)

    def release(acquired: tuple[list[SnapshotRequest], bool], _exit: Any) -> None:
        if acquired[1]:
            _release_snapshot_request(q)

    def use(acquired: tuple[list[SnapshotRequest], bool]) -> None:
        box = acquired[0]
        if box:
            serve(box.pop())

    general_bracket(acquire, release, use)


# ---------------------------------------------------------------------------
# Trace events (Snapshots.hs:1062-1076)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConfiguredSnapshotPolicy:
    """The snapshot policy the LedgerDB was opened with.

    Haskell: ``TraceSnapshotEvent`` constructor ``ConfiguredSnapshotPolicy SnapshotPolicyInfo`` (Snapshots.hs:1063-1064).
    """

    info: SnapshotPolicyInfo


@dataclass(frozen=True, slots=True)
class SnapshotRequestDelayed:
    """A request taken at ``time`` will be served after ``delay``, for ``slots``.

    Emitted by the ChainDB's snapshot runner (``chain_db.background.snapshot_runner``, m7.6.7c).

    Haskell: ``TraceSnapshotEvent`` constructor ``SnapshotRequestDelayed Time DiffTime (NonEmpty SlotNo)`` (Snapshots.hs:1067-1069).
    """

    time: float
    delay: DiffTime
    slots: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class SnapshotRequestCompleted:
    """A snapshot request was completed.

    Haskell: ``TraceSnapshotEvent`` constructor ``SnapshotRequestCompleted`` (Snapshots.hs:1070-1071).
    """
