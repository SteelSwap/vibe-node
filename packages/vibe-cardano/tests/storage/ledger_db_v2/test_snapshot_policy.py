"""The LedgerDB snapshot policy, its request queue and ``tryTakeSnapshot`` (plan module 6.4, part d).

Every expected value is transcribed from the Haskell source at 88ae3dbc
(cardano-node 11.2.4), paths under ``vendor/ouroboros-consensus/``:

* the ``SnapshotPolicySanityCheck`` properties
  (ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/LedgerDB/SnapshotPolicySanityCheck.hs),
  each turned into fixed cases at and around its boundary;
* the ``LedgerSnapshots`` property
  (ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/LedgerSnapshots.hs):
  its ``expectedSnapshots`` model and its checks (strictly increasing
  snapshots, the on-disk count, the rate limit, equality without a rate
  limit and a subset with one), on fixed chains and policies, driving
  ``tryTakeSnapshot`` and ``garbageCollect`` as ``ledgerDbTaskWatcher`` does
  (Storage/ChainDB/Impl/Background.hs:321-341) and serving each request at
  once (``cdbsDelaySnapshots = False``);
* ``defaultSnapshotPolicy``, ``snapshotPolicyMismatches``,
  ``SnapshotRequestQueue`` and ``implTryTakeSnapshot`` themselves
  (Storage/LedgerDB/Snapshots.hs:535-1056, Storage/LedgerDB/V2.hs:357-441).

No oracle is involved: the policy is pure configuration logic, and the
QuickCheck generators are replaced by the fixed cases below.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.network.block import ORIGIN, Point, PointOrOrigin
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs
from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent
from vibe.cardano.storage.ledger_db.snapshot_policy import (
    DEFAULT_SNAPSHOT_POLICY_ARGS,
    MITHRIL_SNAPSHOT_POLICY_ARGS,
    ConfiguredSnapshotPolicy,
    DefaultSnapshotInterval,
    DisableSnapshots,
    RequestedSnapshotInterval,
    SnapshotDelayRange,
    SnapshotDelayRangeInverted,
    SnapshotDelayRangeNegativeMinimum,
    SnapshotFrequencyArgs,
    SnapshotIntervalNotDivisorOfEpoch,
    SnapshotNumZero,
    SnapshotPolicyArgs,
    SnapshotPolicyMismatch,
    SnapshotRateLimitDisabled,
    SnapshotRateLimitSuspiciouslyLarge,
    SnapshotRequest,
    SnapshotRequestCompleted,
    SnapshotSelectorContext,
    default_snapshot_policy,
    display_sanity_check_issue,
    new_snapshot_request_queue,
    resolve_snapshot_interval,
    sanity_check_snapshot_policy_args,
    snapshot_policy_args_from_config,
    snapshot_policy_info,
    snapshot_policy_mismatches,
    snapshot_request_in_flight,
    try_enqueue_snapshot_request,
    try_with_snapshot_request,
    with_snapshot_request,
)
from vibe.cardano.testing.ledger_db_test_block import TestBlock, Token, Tx, test_hash_bytes
from vibe.cardano.testing.ledger_db_test_block_codec import test_block_snapshot_codec
from vibe.cardano.testing.ledger_db_v2 import OpenedLedgerDB, open_ledger_db

# ``testSecurityParam`` (SnapshotPolicySanityCheck.hs:153-156): mainnet k.
K_MAINNET = 2160


def _frequency(
    *,
    interval: int | None = None,
    offset: int = 0,
    rate_limit: float = 600,
    delay: tuple[float, float] = (300, 21600),
) -> SnapshotFrequencyArgs:
    return SnapshotFrequencyArgs(
        interval=DefaultSnapshotInterval()
        if interval is None
        else RequestedSnapshotInterval(interval),
        offset=offset,
        rate_limit=rate_limit,
        delay_snapshot_range=SnapshotDelayRange(*delay),
    )


def _with(**kw: Any) -> SnapshotPolicyArgs:
    """``withDelayRange`` / ``withRateLimit`` / ``withInterval`` (SnapshotPolicySanityCheck.hs:158-187)."""
    return SnapshotPolicyArgs(_frequency(**kw), DEFAULT_SNAPSHOT_POLICY_ARGS.num)


# ---------------------------------------------------------------------------
# The policy arguments (Snapshots.hs:637-692)
# ---------------------------------------------------------------------------


def test_the_default_policy_args_are_mithrils() -> None:
    """``defaultSnapshotPolicyArgs = mithrilSnapshotPolicyArgs`` (Snapshots.hs:657-692)."""
    assert DEFAULT_SNAPSHOT_POLICY_ARGS == MITHRIL_SNAPSHOT_POLICY_ARGS
    assert MITHRIL_SNAPSHOT_POLICY_ARGS == SnapshotPolicyArgs(
        SnapshotFrequencyArgs(DefaultSnapshotInterval(), 0, 600, SnapshotDelayRange(300, 21600)),
        2,
    )
    assert LedgerDbArgs.__dataclass_fields__["lgr_snapshot_policy_args"].default == (
        DEFAULT_SNAPSHOT_POLICY_ARGS
    )


@pytest.mark.parametrize("k", [1, 5, 432, K_MAINNET, 2**32])
def test_the_default_interval_resolves_to_40k(k: int) -> None:
    """``prop_default_interval_is_40k`` (SnapshotPolicySanityCheck.hs:116-121)."""
    assert resolve_snapshot_interval(k, DefaultSnapshotInterval()) == 40 * k
    assert resolve_snapshot_interval(k, RequestedSnapshotInterval(7)) == 7


def test_a_requested_interval_is_non_zero() -> None:
    """``RequestedSnapshotInterval (NonZero Word64)`` (Snapshots.hs:637-643)."""
    with pytest.raises(ValueError):
        RequestedSnapshotInterval(0)


def test_the_config_dict_becomes_the_policy_args() -> None:
    """The node configuration's resolved policy (``pom.DEFAULT_SNAPSHOT_POLICY``) is Mithril's."""
    from vibe.cardano.node.pom import DEFAULT_SNAPSHOT_POLICY

    assert snapshot_policy_args_from_config(DEFAULT_SNAPSHOT_POLICY) == (
        MITHRIL_SNAPSHOT_POLICY_ARGS
    )
    custom = dict(
        DEFAULT_SNAPSHOT_POLICY,
        interval=86400,
        offset=17,
        rate_limit=120.0,
        delay_range=(5.0, 90.0),
        num_of_disk_snapshots=3,
    )
    args = snapshot_policy_args_from_config(custom)
    assert args == SnapshotPolicyArgs(
        SnapshotFrequencyArgs(
            RequestedSnapshotInterval(86400), 17, 120.0, SnapshotDelayRange(5.0, 90.0)
        ),
        3,
    )
    assert isinstance(args.frequency, SnapshotFrequencyArgs)
    assert args.frequency.interval == RequestedSnapshotInterval(86400)
    assert args.frequency.offset == 17
    assert args.frequency.rate_limit == 120.0
    assert args.frequency.delay_snapshot_range == SnapshotDelayRange(5.0, 90.0)
    with pytest.raises(ValueError):
        snapshot_policy_args_from_config(dict(DEFAULT_SNAPSHOT_POLICY, extra=1))


# ---------------------------------------------------------------------------
# sanityCheckSnapshotPolicyArgs: SnapshotPolicySanityCheck.hs, as fixed cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("n", [0, 1, 2, 10, 2**32])
def test_num_zero_fires_iff_zero(n: int) -> None:
    """``prop_num_zero_iff`` (SnapshotPolicySanityCheck.hs:43-51), under ``DisableSnapshots``."""
    issues = sanity_check_snapshot_policy_args(
        K_MAINNET, SnapshotPolicyArgs(DisableSnapshots(), n)
    )
    assert (SnapshotNumZero() in issues) == (n == 0)


@pytest.mark.parametrize(
    ("mn", "mx"), [(0, 0), (5, 0), (0, 5), (10, 10), (11, 10), (300, 21600), (21600, 300), (3, -4)]
)
def test_delay_range_inverted_fires_iff_min_above_max(mn: int, mx: int) -> None:
    """``prop_delay_range_inverted_iff`` (SnapshotPolicySanityCheck.hs:53-63), ``mn >= 0``."""
    issues = sanity_check_snapshot_policy_args(K_MAINNET, _with(delay=(mn, mx)))
    fired = [i for i in issues if isinstance(i, SnapshotDelayRangeInverted)]
    assert bool(fired) == (mn > mx)
    if fired:
        assert fired == [SnapshotDelayRangeInverted(mn, mx)]


@pytest.mark.parametrize("mn", [-86400, -1, 0, 1, 300])
def test_delay_range_negative_minimum_fires_iff_negative(mn: int) -> None:
    """``prop_delay_range_negative_minimum_iff`` (SnapshotPolicySanityCheck.hs:65-73), max 0."""
    issues = sanity_check_snapshot_policy_args(K_MAINNET, _with(delay=(mn, 0)))
    fired = [i for i in issues if isinstance(i, SnapshotDelayRangeNegativeMinimum)]
    assert fired == ([SnapshotDelayRangeNegativeMinimum(mn)] if mn < 0 else [])
    # ``checkDelayRange``'s guards: a negative minimum is not also "inverted".
    if mn < 0:
        assert not any(isinstance(i, SnapshotDelayRangeInverted) for i in issues)


@pytest.mark.parametrize("rl", [-600, -1, 0, 1, 600])
def test_rate_limit_disabled_fires_iff_non_positive(rl: int) -> None:
    """``prop_rate_limit_disabled_iff`` (SnapshotPolicySanityCheck.hs:75-81)."""
    issues = sanity_check_snapshot_policy_args(K_MAINNET, _with(rate_limit=rl))
    assert (SnapshotRateLimitDisabled() in issues) == (rl <= 0)


@pytest.mark.parametrize("rl", [1, 600, 86399, 86400, 86401, 10**7])
def test_rate_limit_large_fires_iff_above_a_day(rl: int) -> None:
    """``prop_rate_limit_large_iff`` (SnapshotPolicySanityCheck.hs:83-94), ``rl > 0``."""
    issues = sanity_check_snapshot_policy_args(K_MAINNET, _with(rate_limit=rl))
    fired = [i for i in issues if isinstance(i, SnapshotRateLimitSuspiciouslyLarge)]
    assert fired == ([SnapshotRateLimitSuspiciouslyLarge(rl)] if rl > 86400 else [])


@pytest.mark.parametrize("n", [1, 2, 7, 1000, 999, 4320, 86400, 432000, 432001, 864000])
def test_mithril_divisibility_fires_iff_not_a_divisor_of_432000(n: int) -> None:
    """``prop_mithril_divisibility_iff`` (SnapshotPolicySanityCheck.hs:96-114)."""
    issues = sanity_check_snapshot_policy_args(K_MAINNET, _with(interval=n))
    fired = [i for i in issues if isinstance(i, SnapshotIntervalNotDivisorOfEpoch)]
    assert fired == ([SnapshotIntervalNotDivisorOfEpoch(n)] if 432000 % n != 0 else [])


@pytest.mark.parametrize("n", [0, 1, 5])
def test_disable_snapshots_has_no_frequency_issues(n: int) -> None:
    """``prop_disable_snapshots_no_frequency_issues`` (SnapshotPolicySanityCheck.hs:123-138)."""
    issues = sanity_check_snapshot_policy_args(
        K_MAINNET, SnapshotPolicyArgs(DisableSnapshots(), n)
    )
    assert [i for i in issues if not isinstance(i, SnapshotNumZero)] == []


def test_the_mithril_default_passes_every_check_at_mainnet_k() -> None:
    """``testSecurityParam``'s note: ``40 k = 86400`` divides 432000 (SnapshotPolicySanityCheck.hs:150-156)."""
    assert sanity_check_snapshot_policy_args(K_MAINNET, DEFAULT_SNAPSHOT_POLICY_ARGS) == []


def test_every_issue_at_once_in_haskells_order() -> None:
    """``sanityCheckSnapshotPolicyArgs``: num, delay range, rate limit, divisibility (Snapshots.hs:875-915)."""
    args = SnapshotPolicyArgs(_frequency(interval=7, rate_limit=0, delay=(9, 3)), 0)
    assert sanity_check_snapshot_policy_args(K_MAINNET, args) == [
        SnapshotNumZero(),
        SnapshotDelayRangeInverted(9, 3),
        SnapshotRateLimitDisabled(),
        SnapshotIntervalNotDivisorOfEpoch(7),
    ]


def test_the_sanity_issue_texts_are_haskells() -> None:
    """``displayException`` of ``SanityCheckIssue`` (SupportsSanityCheck.hs:72-135), ``show`` of ``DiffTime``."""
    assert display_sanity_check_issue(SnapshotDelayRangeInverted(21600, Fraction(1, 2))) == (
        "SnapshotDelayRangeInverted: The configured snapshot delay range has minimumDelay "
        "(21600s) greater than maximumDelay (0.5s). The random snapshot delay will be sampled "
        "from an inverted range. Please ensure minimumDelay <= maximumDelay in "
        "sfaDelaySnapshotRange."
    )
    assert display_sanity_check_issue(SnapshotDelayRangeNegativeMinimum(-5)) == (
        "SnapshotDelayRangeNegativeMinimum: The configured snapshot delay range has a negative "
        "minimumDelay: -5s. A negative delay has no meaningful interpretation. Please set "
        "minimumDelay to a non-negative value in sfaDelaySnapshotRange."
    )
    assert display_sanity_check_issue(SnapshotRateLimitSuspiciouslyLarge(90000)).startswith(
        "SnapshotRateLimitSuspiciouslyLarge: The configured sfaRateLimit (90000s) exceeds 24 hours."
    )
    assert display_sanity_check_issue(SnapshotIntervalNotDivisorOfEpoch(7)).startswith(
        "SnapshotIntervalNotDivisorOfEpoch: The configured sfaInterval (7 slots) does not evenly "
        "divide the Cardano mainnet epoch length (432000 slots)."
    )
    assert display_sanity_check_issue(SnapshotNumZero()).startswith(
        "SnapshotNumZero: The configured number of on-disk snapshots to keep (spaNum) is 0."
    )
    assert display_sanity_check_issue(SnapshotRateLimitDisabled()).endswith(
        "The default rate limit is 10 minutes."
    )


# ---------------------------------------------------------------------------
# defaultSnapshotPolicy's selector (Snapshots.hs:792-861)
# ---------------------------------------------------------------------------


def _select(args: SnapshotPolicyArgs, slots: list[int], since: float | None = None) -> list[int]:
    policy = default_snapshot_policy(1, args)
    return policy.on_disk_snapshot_selector(SnapshotSelectorContext(since, tuple(slots)))


def test_the_selector_picks_the_last_slot_before_each_multiple() -> None:
    """``shouldTakeSnapshot``: ``candidate < offset + n * interval <= next`` (Snapshots.hs:826-845).

    Interval 40 (the default at k = 1). ``(39, 40)`` and ``(79, 80)`` straddle a
    multiple; ``(40, 41)`` does not (``40 < 40`` is false). With a rate limit
    only the last one is kept (``applyRateLimit``, Snapshots.hs:847-852).
    """
    slots = [0, 10, 39, 40, 41, 79, 80, 85]
    assert _select(_with(rate_limit=0), slots) == [39, 79]
    assert _select(_with(rate_limit=600), slots) == [79]
    assert _select(_with(rate_limit=0), [39]) == []  # no pair, no snapshot


def test_the_selector_honours_the_offset() -> None:
    """``nextSlot < sfaOffset`` selects nothing; multiples count from the offset (Snapshots.hs:836-843)."""
    args = _with(interval=10, offset=20, rate_limit=0)
    assert _select(args, [5, 15, 19, 20, 25, 31]) == [19, 25]
    assert _select(args, [1, 2, 3]) == []


def test_the_selector_skips_a_slot_jumping_several_multiples_once() -> None:
    """One candidate per pair, however many multiples the pair spans."""
    assert _select(_with(interval=10, rate_limit=0), [3, 57]) == [3]


@pytest.mark.parametrize(
    ("since", "picked"), [(None, [79]), (599.5, []), (600, [79]), (601, [79])]
)
def test_the_rate_limit_check(since: float | None, picked: list[int]) -> None:
    """``passesRateLimitCheck t = t >= sfaRateLimit``; ``Nothing`` passes (Snapshots.hs:815-820, 858-861)."""
    assert _select(_with(rate_limit=600), [39, 40, 79, 80], since) == picked


def test_disable_snapshots_selects_nothing() -> None:
    """``DisableSnapshots``: no slot, a zero delay range (Snapshots.hs:821-823, 854-856)."""
    args = SnapshotPolicyArgs(DisableSnapshots(), 2)
    policy = default_snapshot_policy(1, args)
    assert policy.on_disk_snapshot_delay_range == SnapshotDelayRange(0, 0)
    for since in (None, 0, 10**6):
        assert _select(args, [39, 40, 79, 80], since) == []
    assert default_snapshot_policy(1, DEFAULT_SNAPSHOT_POLICY_ARGS).on_disk_num_snapshots == 2


# ---------------------------------------------------------------------------
# snapshotPolicyMismatches (Snapshots.hs:746-789)
# ---------------------------------------------------------------------------


def test_mainnet_has_no_mismatch() -> None:
    """At 1 s slots, ``40 k = 86400 s``: above 6 h and 10 min."""
    info = snapshot_policy_info(K_MAINNET, DEFAULT_SNAPSHOT_POLICY_ARGS, SlotLength(Fraction(1)))
    assert info.interval_slots == 86400
    assert snapshot_policy_mismatches(info) == []


def test_a_short_slot_testnet_has_both_mismatches() -> None:
    """``SnapshotPolicyInfo``'s example: the same policy on short slots (Snapshots.hs:693-710, 746-754)."""
    info = snapshot_policy_info(5, DEFAULT_SNAPSHOT_POLICY_ARGS, SlotLength(Fraction(1, 10)))
    assert snapshot_policy_mismatches(info) == [
        SnapshotPolicyMismatch.WriteDelayExceedsInterval,
        SnapshotPolicyMismatch.RateLimitExceedsInterval,
    ]
    # The comparisons are ``>=``: exactly the interval's length is a mismatch.
    exact = SnapshotPolicyArgs(_frequency(interval=600, rate_limit=600, delay=(0, 599)), 2)
    info = snapshot_policy_info(5, exact, SlotLength(Fraction(1)))
    assert snapshot_policy_mismatches(info) == [SnapshotPolicyMismatch.RateLimitExceedsInterval]


def test_disabled_snapshots_have_no_interval_and_no_mismatch() -> None:
    info = snapshot_policy_info(
        5, SnapshotPolicyArgs(DisableSnapshots(), 2), SlotLength(Fraction(1))
    )
    assert info.interval_slots is None
    assert snapshot_policy_mismatches(info) == []


# ---------------------------------------------------------------------------
# SnapshotRequestQueue (Snapshots.hs:916-1056)
# ---------------------------------------------------------------------------


def _req(
    slots: tuple[int, ...] = (1,), write: Callable[[], None] = lambda: None
) -> SnapshotRequest:
    return SnapshotRequest(requested_at=0.0, slots=slots, write_snapshots=write)


def test_the_queue_holds_one_request_until_it_is_served() -> None:
    """``tryEnqueueSnapshotRequest`` drops while queued or busy; the server frees it afterwards."""
    q = new_snapshot_request_queue(SnapshotDelayRange(1, 2))
    assert q.delay_range == SnapshotDelayRange(1, 2)
    assert not snapshot_request_in_flight(q)
    first, second = _req((1,)), _req((2,))
    assert try_enqueue_snapshot_request(q, first)
    assert snapshot_request_in_flight(q)
    assert not try_enqueue_snapshot_request(q, second)
    seen: list[Any] = []

    def serve(r: SnapshotRequest) -> None:
        # Busy while served: in flight, and a new request is dropped.
        seen.append((r, snapshot_request_in_flight(q), try_enqueue_snapshot_request(q, second)))

    try_with_snapshot_request(q, serve)
    assert seen == [(first, True, False)]
    assert not snapshot_request_in_flight(q)
    try_with_snapshot_request(q, lambda _r: seen.append("not called"))
    assert len(seen) == 1
    assert try_enqueue_snapshot_request(q, second)


def test_a_failing_server_frees_the_queue() -> None:
    """``restore (serve req) `finally` releaseSnapshotRequest q`` (Snapshots.hs:1035-1042)."""
    q = new_snapshot_request_queue(SnapshotDelayRange(0, 0))
    assert try_enqueue_snapshot_request(q, _req())

    def boom(_r: SnapshotRequest) -> None:
        raise RuntimeError("write failed")

    with pytest.raises(RuntimeError, match="write failed"):
        with_snapshot_request(q, boom)
    assert not snapshot_request_in_flight(q)


def test_with_snapshot_request_waits_for_a_request() -> None:
    """``withSnapshotRequest`` blocks on ``takeTMVar`` until a request arrives (Snapshots.hs:1024-1042)."""
    q = new_snapshot_request_queue(SnapshotDelayRange(0, 0))
    got: list[Any] = []
    t = threading.Thread(target=lambda: got.append(with_snapshot_request(q, lambda r: r.slots)))
    t.start()
    time.sleep(0.05)
    assert got == [] and t.is_alive()
    assert try_enqueue_snapshot_request(q, _req((7, 9)))
    t.join(5)
    assert got == [(7, 9)]
    assert not snapshot_request_in_flight(q)


def test_a_request_names_at_least_one_slot() -> None:
    """``snapshotRequestSlots :: NonEmpty SlotNo`` (Snapshots.hs:926)."""
    with pytest.raises(ValueError):
        _req(())


# ---------------------------------------------------------------------------
# implTryTakeSnapshot on the V2 LedgerDB (V2.hs:357-441), driven like
# Test.Ouroboros.Storage.ChainDB.LedgerSnapshots
# ---------------------------------------------------------------------------


def _chain(slots: list[int]) -> list[TestBlock]:
    """TestBlocks at the given (increasing) slots, each consuming its parent's token."""
    out: list[TestBlock] = []
    parent: PointOrOrigin = ORIGIN
    path: tuple[int, ...] = ()
    for s in slots:
        path = (0, *path)
        pt = Point(s, test_hash_bytes(path))
        out.append(TestBlock(path, s, True, Tx(Token(parent), Token(pt))))
        parent = pt
    return out


def _expected_snapshots(imm_slots: list[int], interval: int, offset: int) -> list[int]:
    """``expectedSnapshots``: the last slot of each group but the last (LedgerSnapshots.hs:569-591)."""

    def group(s: int) -> int | None:
        return None if s < offset else (s - offset) // interval

    groups: list[list[int]] = []
    for s in imm_slots:
        if groups and group(groups[-1][-1]) == group(s):
            groups[-1].append(s)
        else:
            groups.append([s])
    return [g[-1] for g in groups[:-1]]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Run:
    """A LedgerDB that takes the blocks one by one, with the ChainDB's watcher steps after each."""

    def __init__(self, tmp_path: Path, k: int, args: SnapshotPolicyArgs) -> None:
        root = tmp_path / "ledger"
        root.mkdir()
        self.k = k
        self.root = root
        self.clock = _Clock()
        self.o: OpenedLedgerDB = open_ledger_db(
            k,
            has_fs=io_has_fs(MountPoint(str(root))),
            codec=test_block_snapshot_codec(),
            snapshot_policy_args=args,
            clock=self.clock,
        )
        self.took: list[tuple[float, int]] = []

    def add(self, blocks: list[TestBlock], step: float = 1.0) -> None:
        q = self.o.ldb.snapshot_request_queue
        for i, b in enumerate(blocks):
            self.clock.now += step
            assert self.o.validate(0, [b]).__class__.__name__ == "ValidateSuccessful"
            if i < self.k:
                continue  # the immutable tip only moves once k blocks are on top
            imm_slot = blocks[i - self.k].slot
            # ``ledgerDbTaskWatcher``'s notify: tryTakeSnapshot, then garbageCollect.
            self.o.ldb.try_take_snapshot()
            n_before = len(self.o.snapshot_events())
            try_with_snapshot_request(q, lambda r: r.write_snapshots())
            for ev in self.o.snapshot_events()[n_before:]:
                if isinstance(ev, sn.TookSnapshot) and isinstance(ev.edge, sn.FallingEdgeWith):
                    self.took.append((self.clock.now, ev.point.slot))
            self.o.ldb.garbage_collect(imm_slot)

    def on_disk(self) -> list[int]:
        return sorted(ds.ds_number for ds in sn.default_list_snapshots(self.o.ldb.env.has_fs))

    def close(self) -> None:
        self.o.ldb.close_db()


_SLOTS = [1, 3, 4, 9, 10, 11, 17, 20, 21, 22, 29, 33, 40, 41, 47, 50, 58, 61, 62, 70]


@pytest.mark.parametrize(
    ("interval", "offset", "num"),
    [(10, 0, 2), (10, 5, 10), (3, 1, 3), (1, 0, 1), (7, 20, 4)],
)
def test_without_a_rate_limit_the_snapshots_are_the_models(
    tmp_path: Path, interval: int, offset: int, num: int
) -> None:
    """``checkTestOutcome`` with ``tspaRateLimit <= 0``: actual == expected (LedgerSnapshots.hs:503-528).

    Also: strictly increasing, and ``min (length actual) num`` snapshots on disk.
    """
    k = 3
    run = _Run(
        tmp_path,
        k,
        SnapshotPolicyArgs(_frequency(interval=interval, offset=offset, rate_limit=0), num),
    )
    try:
        run.add(_chain(_SLOTS))
        actual = [s for _t, s in run.took]
        imm = _SLOTS[:-k]
        assert actual == _expected_snapshots(imm, interval, offset)
        assert actual == sorted(set(actual))
        assert len(run.on_disk()) == min(len(actual), num)
        assert run.on_disk() == actual[-num:] if actual else run.on_disk() == []
    finally:
        run.close()


@pytest.mark.parametrize(("rate_limit", "step"), [(5, 1.0), (2, 1.0), (10, 3.0)])
def test_with_a_rate_limit_the_snapshots_are_a_subset_spaced_by_it(
    tmp_path: Path, rate_limit: float, step: float
) -> None:
    """``checkTestOutcome`` with a rate limit: a subset, each pair at least the limit apart."""
    k, interval, offset, num = 2, 5, 0, 3
    run = _Run(
        tmp_path,
        k,
        SnapshotPolicyArgs(
            _frequency(interval=interval, offset=offset, rate_limit=rate_limit), num
        ),
    )
    try:
        run.add(_chain(_SLOTS), step=step)
        actual = [s for _t, s in run.took]
        expect = set(_expected_snapshots(_SLOTS[:-k], interval, offset))
        assert actual and set(actual) <= expect
        assert actual == sorted(set(actual))
        times = [t for t, _s in run.took]
        assert all(b - a >= rate_limit for a, b in zip(times, times[1:], strict=False))
        assert len(run.on_disk()) == min(len(actual), num)
    finally:
        run.close()


def test_try_take_snapshot_enqueues_and_writes_nothing(tmp_path: Path) -> None:
    """``implTryTakeSnapshot`` only enqueues; the server's ``writeSnapshots`` writes, trims, traces."""
    k = 2
    run = _Run(tmp_path, k, SnapshotPolicyArgs(_frequency(interval=10, rate_limit=0), 2))
    ldb = run.o.ldb
    try:
        blocks = _chain([1, 9, 11, 12, 13])
        for b in blocks:
            assert run.o.validate(0, [b]).__class__.__name__ == "ValidateSuccessful"
        # Immutable states: Origin (dropped), 1, 9, 11; the pair (9, 11) straddles 10.
        handles_before = run.o.handle_balance()
        ldb.try_take_snapshot()
        q = ldb.snapshot_request_queue
        assert snapshot_request_in_flight(q)
        assert run.on_disk() == []
        assert run.o.handle_balance() == handles_before + 1  # one duplicated handle
        # A second call while one is in flight does not even look (V2.hs:376-378).
        ldb.try_take_snapshot()
        assert run.o.handle_balance() == handles_before + 1
        served: list[tuple[int, ...]] = []

        def serve(r: SnapshotRequest) -> None:
            served.append(r.slots)
            assert r.requested_at == run.clock.now
            r.write_snapshots()

        try_with_snapshot_request(q, serve)
        assert served == [(9,)]
        assert run.on_disk() == [9]
        assert run.o.handle_balance() == handles_before
        assert ldb.env.last_successful_snapshot_requested_at == run.clock.now
        assert run.o.snapshot_events()[-1] == SnapshotRequestCompleted()
    finally:
        run.close()


def test_a_dropped_request_closes_its_handles(tmp_path: Path) -> None:
    """``Monad.unless enqueued $ closeHandles nonEmptyHandles`` (V2.hs:417-420)."""
    k = 2
    run = _Run(tmp_path, k, SnapshotPolicyArgs(_frequency(interval=10, rate_limit=0), 2))
    ldb = run.o.ldb
    try:
        for b in _chain([1, 9, 11, 12, 13]):
            run.o.validate(0, [b])
        balance = run.o.handle_balance()
        q = ldb.snapshot_request_queue
        real = snapshot_request_in_flight

        def racing(queue: Any) -> bool:
            answer = real(queue)
            # Another producer fills the queue after the check (the race the comment names).
            try_enqueue_snapshot_request(queue, _req((99,)))
            return answer

        import vibe.cardano.storage.ledger_db.v2.impl as impl

        orig = impl.snapshot_request_in_flight
        impl.snapshot_request_in_flight = racing  # type: ignore[assignment]
        try:
            ldb.try_take_snapshot()
        finally:
            impl.snapshot_request_in_flight = orig  # type: ignore[assignment]
        assert run.o.handle_balance() == balance
        got: list[Any] = []
        try_with_snapshot_request(q, lambda r: got.append(r.slots))
        assert got == [(99,)]
    finally:
        run.close()


def test_mk_ledger_db_traces_the_configured_policy(tmp_path: Path) -> None:
    """``ConfiguredSnapshotPolicy (snapshotPolicyInfo k args (slotLengthAtTip lseq))`` (V2.hs:115-120).

    The TestBlock ledger has no hard-fork history here, so the slot length is ``None``.
    """
    args = SnapshotPolicyArgs(_frequency(interval=10, rate_limit=0), 2)
    run = _Run(tmp_path, 3, args)
    try:
        evs = [e.event for e in run.o.events if isinstance(e, LedgerDBSnapshotEvent)]
        assert evs[0] == ConfiguredSnapshotPolicy(snapshot_policy_info(3, args, None))
        assert run.o.ldb.snapshot_request_queue.delay_range == SnapshotDelayRange(300, 21600)
    finally:
        run.close()


# ---------------------------------------------------------------------------
# The Origin nit: ``cardano_snapshot_get_tip``
# ---------------------------------------------------------------------------


def test_cardano_snapshot_get_tip_matches_origin_by_type(monkeypatch: pytest.MonkeyPatch) -> None:
    """``pointToWithOriginRealPoint``: ``Origin`` is ``None``; a non-point raises, not ``None``."""
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.consensus.ledger import snapshot as cs
    from vibe.cardano.storage.ledger_db import ext_ledger

    tips: list[Any] = [ORIGIN, Point(5, b"\x01" * 32), object()]
    monkeypatch.setattr(ext_ledger, "ext_get_tip", lambda _st: tips.pop(0))
    assert cs.cardano_snapshot_get_tip(None) is None  # type: ignore[arg-type]
    assert cs.cardano_snapshot_get_tip(None) == RealPoint(5, b"\x01" * 32)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        cs.cardano_snapshot_get_tip(None)  # type: ignore[arg-type]
