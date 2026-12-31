"""The chain-sync client's slot time of a header is Haskell's ``slotToWallclock`` (m7.7.12d, NET-7).

:class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`
(M7.7.13; m7.7.12d's ``SlotTimeHeaderChecks`` before it) reads the ledger state at
the intersection (``getPastLedger mostRecentIntersection``) and, in
``checkArrivalTime`` (ouroboros-consensus 88ae3dbc, ``ChainSync/Client.hs:1765-1786``),
``judgeHeaderArrival`` of ``realHeaderInFutureCheck`` (``InFutureCheck.hs:134-176``):
the slot's onset in that state's ``hardForkSummary``, which ``handleHeaderArrival``
returns as the header's slot time. The clock here is far past every onset, so no
header is in the future (the in-future cases are in
``packages/vibe-cardano/tests/network/test_chainsync_header_checks.py``). Checked
against the 3.17a frozen Haskell data (``test_hard_fork_time_vectors.py`` describes
both sets):

* the 300 generator summaries with Haskell's ``slotToWallclock`` answers,
  with ``hardForkSummary`` stood in by "the ledger state *is* the summary";
* the six real Conway devnet ledger snapshots, end to end through vibe's
  decoded ``HardForkLedgerState`` and ``HardForkLedgerConfig``, against the
  slot onsets of Haskell's ``hardForkSummary`` of the same state.

``PastHorizonException`` must come exactly where Haskell's query was past
the horizon. There ``readLedgerState`` runs ``checkPreferTheirsOverOurs``
and waits for our selection to move (``MiniProtocol/ChainSync/Client.hs:1786-1830``,
since m7.7.12c): the last tests check the wait, the ``CandidateTooSparse``
disconnect and the ``vibe.core.stm`` ``retry`` on ``getCurrentChain``.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from consensus.hfc_history_vectors import CASES, DEVNET_ROWS, devnet

from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.hardfork.history import (
    PastHorizonException,
    run_query,
    slot_to_wallclock,
)
from vibe.cardano.consensus.hardfork.history import summary as sm
from vibe.cardano.network.block import Point
from vibe.cardano.network.chainsync_client import (
    KnownIntersectionState,
    NoLongerIntersects,
    StillIntersects,
)
from vibe.cardano.network.chainsync_header_checks import (
    ChainSyncHeaderChecks,
    cardano_chain_sync_header_checks,
)
from vibe.cardano.testing.fakes.clock import FakeClock
from vibe.tools.testing.lazy_jsonl import RowRef

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

PS = 10**12
INTERSECTION = Point(slot=7, hash=b"\x07" * 32)

# CASES and DEVNET_ROWS (hfc_history_vectors, shared with the 3.17a module) are
# RowRefs: the ``case`` and ``row`` fixtures give each parametrized test a fresh parse
# of its own line.


@pytest.fixture
def case(request: pytest.FixtureRequest) -> dict[str, Any]:
    ref: RowRef = request.param
    return ref.load()


@pytest.fixture
def row(request: pytest.FixtureRequest) -> dict[str, Any]:
    ref: RowRef = request.param
    return ref.load()


def _hdr(slot: int) -> Any:
    return SimpleNamespace(
        get_header_fields=lambda: SimpleNamespace(slot=slot, hash=slot.to_bytes(32, "big"))
    )


#: A clock far past every slot onset of the vectors: no header is in the future.
LATE = RelativeTime(Fraction(10**15))


def _no_forecast(_cfg: Any, _st: Any) -> Any:
    """A ledger view of ``()`` at every slot: these tests are about the slot time."""
    return SimpleNamespace(forecast_for=lambda _slot: None)


def _checks(
    past_ledger: Any,
    summary_of: Any,
    *,
    prefer_theirs: Any = None,
    wait_our_chain_moved: Any = None,
    ledger_config: Any = None,
) -> ChainSyncHeaderChecks:
    """The node's checks with ``hardForkSummary`` given and a clock past every onset."""
    from vibe.cardano.consensus.in_future_check import (
        DEFAULT_CLOCK_SKEW,
        real_header_in_future_check,
    )

    async def no_wait(_head: Any) -> None:
        pytest.fail("no wait expected")

    return ChainSyncHeaderChecks(
        in_future_check=real_header_in_future_check(
            DEFAULT_CLOCK_SKEW, FakeClock(LATE), hard_fork_summary=summary_of
        ),
        ledger_config=ledger_config,
        ledger_view_forecast_at=_no_forecast,
        validate_header=lambda *_a: pytest.fail("not validated here"),
        get_past_ledger=past_ledger,
        get_is_invalid_block=lambda: pytest.fail("not checked here"),
        prefer_theirs=prefer_theirs or (lambda _o, _t: pytest.fail("not past the horizon")),
        wait_our_chain_moved=wait_our_chain_moved or no_wait,
        pipelining=None,
    )


def _summary_is_the_state(_cfg: Any, st: Any) -> Any:
    """``hardForkSummary`` stood in by "the ledger state *is* the summary"."""
    return st


def _no_trace(_ev: object) -> None:
    pass


async def _check_time(checks: ChainSyncHeaderChecks, kis: Any, slot: int, intersects: Any) -> Any:
    arrival = await checks.record_header_arrival(_hdr(slot))
    return await checks.check_time(kis, arrival, slot, intersects, _no_trace)


def _kis(point: Any = INTERSECTION) -> KnownIntersectionState:
    return KnownIntersectionState(
        most_recent_intersection=point,
        our_frag=None,  # type: ignore[arg-type]
        their_frag=None,  # type: ignore[arg-type]
        their_header_state_history=None,  # type: ignore[arg-type]
        k_best_block_no=0,
    )


def _still(kis: KnownIntersectionState) -> StillIntersects[Any]:
    return StillIntersects(None, kis)


async def _slot_time(checks: ChainSyncHeaderChecks, slot: int) -> Any:
    r = await _check_time(checks, _kis(), slot, _still)
    assert isinstance(r, StillIntersects)
    ledger_view, slot_time = r.value
    assert ledger_view is None
    return slot_time


def test_vector_counts() -> None:
    assert len(CASES) == 300
    assert sum(len(c.load()["slots"]) for c in CASES) == 11872
    assert len(DEVNET_ROWS) == 6


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"seed{c['seed']}", indirect=True)
async def test_slot_time_is_haskells_slot_to_wallclock(case: dict[str, Any]) -> None:
    """Every exported slot's time is Haskell's onset, read at the intersection's state."""
    from vibe.cardano.network.chainsync_client import CandidateTooSparse

    summary = sm.decode_summary(bytes.fromhex(case["summary"]), case["n_eras"])
    asked: list[Any] = []

    def past_ledger(point: Any) -> Any:
        asked.append(point)
        return SimpleNamespace(ledger_state=summary)

    sparse = _checks(past_ledger, _summary_is_the_state, prefer_theirs=lambda _o, _t: False)

    checks = _checks(past_ledger, _summary_is_the_state)
    past = 0
    for row in case["slots"]:
        slot, wallclock = row[0], row[3]
        if wallclock is None:
            # judgeHeaderArrival's PastHorizon is Nothing: checkPreferTheirsOverOurs (here a
            # candidate ours beats) disconnects with CandidateTooSparse (C:1781-1786, 1840-1862).
            past += 1
            with pytest.raises(CandidateTooSparse):
                await _check_time(sparse, _kis_frags(INTERSECTION), slot, _still)
            continue
        assert await _slot_time(checks, slot) == RelativeTime(Fraction(wallclock[1][0], PS)), slot
    assert asked and all(p == INTERSECTION for p in asked)
    assert past == sum(1 for r in case["slots"] if r[3] is None)


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"], indirect=True)
async def test_slot_time_from_devnet_ledger_state(row: dict[str, Any], tmp_path: Path) -> None:
    """The Cardano checks over vibe's decoded devnet state give the onsets of Haskell's summary."""
    from vibe.cardano.network.chainsync_client import CandidateTooSparse

    cfg, st, haskell = devnet(row, tmp_path)

    def past_ledger(_p: Any) -> Any:
        return SimpleNamespace(ledger_state=st)

    # The node's hardForkSummary: the hard fork block's (the default).
    checks = _checks(past_ledger, None, ledger_config=cfg)
    sparse = _checks(past_ledger, None, ledger_config=cfg, prefer_theirs=lambda _o, _t: False)
    end = haskell.eras[-1].era_end
    assert end is not None
    slots = {0, 1, 3, 29, end.bound_slot - 1, end.bound_slot, end.bound_slot + 1}
    for era in haskell.eras:
        slots |= {era.era_start.bound_slot, era.era_start.bound_slot + 1}
    answered = past = 0
    for slot in sorted(slots):
        try:
            onset = run_query(slot_to_wallclock(slot), haskell)[0]
        except PastHorizonException:
            past += 1
            with pytest.raises(CandidateTooSparse):
                await _check_time(sparse, _kis_frags(INTERSECTION), slot, _still)
            continue
        answered += 1
        assert await _slot_time(checks, slot) == onset, (row["name"], slot)
    assert answered and past  # both sides of the horizon were checked


def _one_second_slots(_cfg: Any, _st: Any) -> Any:
    """One unbounded era of 1 s slots: slot ``s`` starts at ``s`` seconds."""
    from vibe.cardano.consensus.blockchain_time import SlotLength

    return sm.never_forks_summary(100, SlotLength(Fraction(1)), 10, None)


async def test_no_ledger_at_the_intersection_is_an_error() -> None:
    """``getPastLedger`` giving ``Nothing`` again in the re-read (under the ``cdbChain``
    lock, one selection) is Haskell's ``error`` (C:1810-1819), not a wait.
    """
    calls: list[Any] = []

    def unchanged(k: KnownIntersectionState) -> StillIntersects[Any]:
        calls.append(k)
        return StillIntersects(None, k)

    checks = _checks(lambda _p: None, _one_second_slots)
    with pytest.raises(RuntimeError, match="intersection not within last k blocks"):
        await _check_time(checks, _kis(), 3, unchanged)
    assert len(calls) == 2  # the intersection was re-read before the error


async def test_a_switch_between_the_reads_no_longer_intersects() -> None:
    """Our chain rolled back past the intersection between the two reads: the re-check
    gives ``NoLongerIntersects``, what Haskell's single ``atomically`` (C:1800-1825)
    would have seen, not the ``error``.
    """
    gone = NoLongerIntersects()
    answers: list[Any] = [_still(_kis()), gone]
    checks = _checks(lambda _p: None, _one_second_slots)
    assert await _check_time(checks, _kis(), 3, lambda _k: answers.pop(0)) is gone
    assert answers == []


async def test_a_switch_between_the_reads_reads_the_new_intersection() -> None:
    """The re-check moved the intersection: its ledger is read and its slot time returned."""
    moved = _kis(Point(slot=5, hash=b"\x05" * 32))
    # checkArrivalTime's read, its re-read, then projectLedgerView's (no wait: in range).
    answers: list[Any] = [_still(_kis()), _still(moved)]
    asked: list[Any] = []

    def past_ledger(p: Any) -> Any:
        asked.append(p)
        return SimpleNamespace(ledger_state=None) if p == moved.most_recent_intersection else None

    checks = _checks(past_ledger, _one_second_slots)
    r = await _check_time(checks, _kis(), 11, lambda _k: answers.pop(0))
    assert isinstance(r, StillIntersects)
    assert r.kis is moved and r.value == (None, RelativeTime(Fraction(11)))
    assert asked == [INTERSECTION, moved.most_recent_intersection]


async def test_no_longer_intersecting_reads_no_ledger() -> None:
    """``NoLongerIntersects`` is returned before any ledger is read (C:1804-1805)."""
    checks = _checks(lambda _p: pytest.fail("no ledger read"), _one_second_slots)
    gone = NoLongerIntersects()
    assert await _check_time(checks, _kis(), 3, lambda _k: gone) is gone


async def test_the_updated_intersection_is_the_one_read() -> None:
    """The ledger read is the one of the *updated* state ``intersectsWithCurrentChain`` returns."""
    moved = _kis(Point(slot=9, hash=b"\x09" * 32))
    asked: list[Any] = []

    def past_ledger(p: Any) -> Any:
        asked.append(p)
        return SimpleNamespace(ledger_state=None)

    checks = _checks(past_ledger, _one_second_slots)
    r = await _check_time(checks, _kis(), 11, lambda _k: StillIntersects(None, moved))
    assert isinstance(r, StillIntersects)
    assert r.kis is moved and r.value == (None, RelativeTime(Fraction(11)))
    assert asked == [moved.most_recent_intersection]


# ---------------------------------------------------------------------------
# Past the horizon: checkPreferTheirsOverOurs, then retry (m7.7.12c, M7.7.13)
# ---------------------------------------------------------------------------

_OUR_HEAD = Point(slot=7, hash=b"\x07" * 32)


def _frag_at(head: Any) -> Any:
    from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS

    return SimpleNamespace(head_point=lambda: head, head_anchor=lambda: ANCHOR_GENESIS)


def _kis_frags(point: Any, our_head: Any = _OUR_HEAD) -> KnownIntersectionState:
    return KnownIntersectionState(
        most_recent_intersection=point,
        our_frag=_frag_at(our_head),  # type: ignore[arg-type]
        their_frag=_frag_at(None),  # type: ignore[arg-type]
        their_header_state_history=None,  # type: ignore[arg-type]
        k_best_block_no=0,
    )


def _summary_up_to_the_ledger(_cfg: Any, st: Any) -> Any:
    """A "ledger" that is the last slot it can place: 1 s slots up to it, then the horizon."""
    from vibe.cardano.consensus.blockchain_time import SlotLength
    from vibe.cardano.consensus.hardfork.history.summary import (
        Bound,
        EraParams,
        EraSummary,
        Summary,
    )

    params = EraParams(
        era_epoch_size=1,
        era_slot_length=SlotLength(Fraction(1)),
        era_safe_zone=sm.UNSAFE_INDEFINITE_SAFE_ZONE,
        era_genesis_win=10,
        era_peras_round_length=None,
    )
    end = Bound(RelativeTime(Fraction(st + 1)), st + 1, st + 1, 0)
    return Summary((EraSummary(sm.INIT_BOUND, end, params),))


async def test_past_the_horizon_waits_for_our_chain_then_reads_the_new_intersection() -> None:
    """``Nothing -> checkPreferTheirsOverOurs kis' >> retry`` (C:1820-1823): the client waits for
    our selection to move, re-runs ``intersectsWithCurrentChain``, and reads the new
    intersection's ledger, which can place the slot.
    """
    first = _kis_frags(INTERSECTION)
    moved = _kis_frags(Point(slot=40, hash=b"\x28" * 32), Point(slot=41, hash=b"\x29" * 32))
    # checkArrivalTime's first read, its read after the wait, then projectLedgerView
    # reads nothing more (the forecast is unbounded).
    answers = [_still(first), _still(moved)]
    horizons = {INTERSECTION: 20, moved.most_recent_intersection: 60}
    waited: list[Any] = []
    preferred: list[Any] = []

    async def wait(head: Any) -> None:
        waited.append(head)

    checks = _checks(
        lambda p: SimpleNamespace(ledger_state=horizons[p]),
        _summary_up_to_the_ledger,
        prefer_theirs=lambda ours, theirs: preferred.append((ours, theirs)) or True,
        wait_our_chain_moved=wait,
    )
    r = await _check_time(checks, first, 50, lambda _k: answers.pop(0))
    assert isinstance(r, StillIntersects)
    assert r.kis is moved and r.value == (None, RelativeTime(Fraction(50)))
    assert waited == [_OUR_HEAD]
    assert preferred == [(first.our_frag, first.their_frag)]


async def test_past_the_horizon_with_a_candidate_ours_beats_is_candidate_too_sparse() -> None:
    """``checkPreferTheirsOverOurs`` (C:1840-1862): if their fragment is not preferable to ours,
    the client disconnects with ``CandidateTooSparse`` instead of waiting.
    """
    from vibe.cardano.network.chainsync_client import CandidateTooSparse

    kis = _kis_frags(INTERSECTION)
    checks = _checks(
        lambda _p: SimpleNamespace(ledger_state=20),
        _summary_up_to_the_ledger,
        prefer_theirs=lambda _o, _t: False,
    )
    with pytest.raises(CandidateTooSparse) as info:
        await _check_time(checks, kis, 50, _still)
    assert info.value.intersection == INTERSECTION


async def test_the_wait_is_a_retry_on_get_current_chain() -> None:
    """The node's wait is a ``vibe.core.stm`` ``retry`` on ``getCurrentChain`` read in the
    transaction: it blocks while the chain's head is the one the client saw and returns when
    another thread commits a new chain.
    """
    import asyncio

    from vibe.core.stm import TVar, atomically

    chain = TVar(SimpleNamespace(head_point=lambda: _OUR_HEAD))
    checks = cardano_chain_sync_header_checks(
        SimpleNamespace(ledger=None),
        FakeClock(LATE),
        get_past_ledger=lambda _p: None,
        get_is_invalid_block=lambda: None,
        get_current_chain=lambda tx: tx.read(chain),
        prefer_theirs=lambda _o, _t: True,
    )
    task = asyncio.create_task(checks._wait_our_chain_moved(_OUR_HEAD))
    await asyncio.sleep(0.3)
    assert not task.done(), "returned while our chain's head was unchanged"
    new_head = Point(slot=8, hash=b"\x08" * 32)
    atomically(lambda tx: tx.write(chain, SimpleNamespace(head_point=lambda: new_head)))
    await asyncio.wait_for(task, 5)


async def test_the_wait_reads_get_tip_point_when_given() -> None:
    """With ``get_tip_point`` (the node passes the ChainDB's ``getTipPoint``) the wait reads
    only the tip point in the transaction, never ``getCurrentChain``'s ``k``-header fragment,
    and still returns when another thread commits a new head.
    """
    import asyncio

    from vibe.core.stm import TVar, atomically

    tip = TVar(_OUR_HEAD)
    checks = cardano_chain_sync_header_checks(
        SimpleNamespace(ledger=None),
        FakeClock(LATE),
        get_past_ledger=lambda _p: None,
        get_is_invalid_block=lambda: None,
        get_current_chain=lambda _tx: pytest.fail("the wait built the current chain"),
        get_tip_point=lambda tx: tx.read(tip),
        prefer_theirs=lambda _o, _t: True,
    )
    task = asyncio.create_task(checks._wait_our_chain_moved(_OUR_HEAD))
    await asyncio.sleep(0.3)
    assert not task.done(), "returned while our chain's tip was unchanged"
    atomically(lambda tx: tx.write(tip, Point(slot=8, hash=b"\x08" * 32)))
    await asyncio.wait_for(task, 5)


async def test_a_cancelled_wait_ends_its_helper_transaction() -> None:
    """The wait can be cancelled (``throwTo`` into a blocked ``retry``): its helper transaction
    ends too, so nothing outlives the cancelled client. A later commit to the chain no longer
    re-runs it.
    """
    import asyncio

    from vibe.core.stm import TVar, atomically

    chain = TVar(SimpleNamespace(head_point=lambda: _OUR_HEAD))
    reads: list[int] = []

    def current(tx: Any) -> Any:
        reads.append(1)
        return tx.read(chain)

    checks = cardano_chain_sync_header_checks(
        SimpleNamespace(ledger=None),
        FakeClock(LATE),
        get_past_ledger=lambda _p: None,
        get_is_invalid_block=lambda: None,
        get_current_chain=current,
        prefer_theirs=lambda _o, _t: True,
    )
    task = asyncio.create_task(checks._wait_our_chain_moved(_OUR_HEAD))
    await asyncio.sleep(0.2)
    assert reads, "the transaction ran"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)
    seen = len(reads)
    atomically(lambda tx: tx.write(chain, SimpleNamespace(head_point=lambda: _OUR_HEAD)))
    await asyncio.sleep(0.3)
    assert len(reads) == seen, "the cancelled wait's transaction is still retrying"
