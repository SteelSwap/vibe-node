"""The chain-sync client's slot time of a header is Haskell's ``slotToWallclock`` (m7.7.12d, NET-7).

:class:`~vibe.cardano.network.chainsync_slot_time.SlotTimeHeaderChecks`
reads the ledger state at the intersection (``getPastLedger
mostRecentIntersection``) and computes ``mkHeaderWithTime``
(ouroboros-consensus 88ae3dbc, ``HeaderValidation.hs:649-668``): the slot's
onset in that state's ``hardForkSummary``. Checked against the 3.17a frozen
Haskell data (``test_hard_fork_time_vectors.py`` describes both sets):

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
from vibe.cardano.consensus.hardfork.combinator import ledger as hfc_ledger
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
from vibe.cardano.network.chainsync_slot_time import (
    SlotTimeHeaderChecks,
    cardano_slot_time_header_checks,
)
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
    return SimpleNamespace(get_header_fields=lambda: SimpleNamespace(slot=slot))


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


async def _slot_time(checks: SlotTimeHeaderChecks, slot: int) -> Any:
    hdr = _hdr(slot)
    r = await checks.check_time(_kis(), checks.record_header_arrival(hdr), slot, _still)
    assert isinstance(r, StillIntersects)
    ledger_view, slot_time = r.value
    assert ledger_view is None
    return slot_time


def test_vector_counts() -> None:
    assert len(CASES) == 300
    assert sum(len(c.load()["slots"]) for c in CASES) == 11872
    assert len(DEVNET_ROWS) == 6


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"seed{c['seed']}", indirect=True)
async def test_slot_time_is_haskells_slot_to_wallclock(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every exported slot's time is Haskell's onset, read at the intersection's state."""
    from vibe.cardano.consensus.header_validation import mk_header_with_time

    monkeypatch.setattr(hfc_ledger, "hard_fork_summary", lambda _cfg, st: st)
    summary = sm.decode_summary(bytes.fromhex(case["summary"]), case["n_eras"])
    asked: list[Any] = []

    def past_ledger(point: Any) -> Any:
        asked.append(point)
        return SimpleNamespace(ledger_state=summary)

    checks = SlotTimeHeaderChecks(
        past_ledger, lambda ext, hdr: mk_header_with_time(None, ext.ledger_state, hdr)
    )
    past = 0
    for row in case["slots"]:
        slot, wallclock = row[0], row[3]
        if wallclock is None:
            past += 1
            with pytest.raises(PastHorizonException):
                await _slot_time(checks, slot)
            continue
        assert await _slot_time(checks, slot) == RelativeTime(Fraction(wallclock[1][0], PS)), slot
    assert asked and all(p == INTERSECTION for p in asked)
    assert past == sum(1 for r in case["slots"] if r[3] is None)


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"], indirect=True)
async def test_slot_time_from_devnet_ledger_state(row: dict[str, Any], tmp_path: Path) -> None:
    """The Cardano checks over vibe's decoded devnet state give the onsets of Haskell's summary."""
    cfg, st, haskell = devnet(row, tmp_path)
    checks = cardano_slot_time_header_checks(lambda _p: SimpleNamespace(ledger_state=st), cfg)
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
            with pytest.raises(PastHorizonException):
                await _slot_time(checks, slot)
            continue
        answered += 1
        assert await _slot_time(checks, slot) == onset, (row["name"], slot)
    assert answered and past  # both sides of the horizon were checked


async def test_no_ledger_at_the_intersection_is_an_error() -> None:
    """``getPastLedger`` giving ``Nothing`` on an unchanged chain is Haskell's ``error``
    (C:1810-1819), not a wait: the re-check gives the same ``kis`` back.
    """
    calls: list[Any] = []

    def unchanged(k: KnownIntersectionState) -> StillIntersects[Any]:
        calls.append(k)
        return StillIntersects(None, k)

    checks = SlotTimeHeaderChecks(lambda _p: None, lambda _e, _h: pytest.fail("not reached"))
    with pytest.raises(RuntimeError, match="intersection not within last k blocks"):
        await checks.check_time(_kis(), _hdr(3), 3, unchanged)
    assert len(calls) == 2  # the intersection was re-read before the error


async def test_a_switch_between_the_reads_no_longer_intersects() -> None:
    """Our chain rolled back past the intersection between the two reads: the re-check
    gives ``NoLongerIntersects``, what Haskell's single ``atomically`` (C:1800-1830)
    would have seen, not the ``error``.
    """
    gone = NoLongerIntersects()
    answers: list[Any] = [_still(_kis()), gone]
    checks = SlotTimeHeaderChecks(lambda _p: None, lambda _e, _h: pytest.fail("not reached"))
    assert await checks.check_time(_kis(), _hdr(3), 3, lambda _k: answers.pop(0)) is gone
    assert answers == []


async def test_a_switch_between_the_reads_reads_the_new_intersection() -> None:
    """The re-check moved the intersection: its ledger is read and its slot time returned."""
    moved = _kis(Point(slot=5, hash=b"\x05" * 32))
    answers: list[Any] = [_still(_kis()), _still(moved)]
    asked: list[Any] = []

    def past_ledger(p: Any) -> Any:
        asked.append(p)
        return SimpleNamespace(ledger_state=None) if p == moved.most_recent_intersection else None

    checks = SlotTimeHeaderChecks(
        past_ledger, lambda _e, h: SimpleNamespace(hwt_slot_relative_time=h)
    )
    hdr = _hdr(11)
    r = await checks.check_time(_kis(), hdr, 11, lambda _k: answers.pop(0))
    assert isinstance(r, StillIntersects)
    assert r.kis is moved and r.value == (None, hdr)
    assert asked == [INTERSECTION, moved.most_recent_intersection]


async def test_no_longer_intersecting_reads_no_ledger() -> None:
    """``NoLongerIntersects`` is returned before any ledger is read (C:1804-1805)."""
    checks = SlotTimeHeaderChecks(
        lambda _p: pytest.fail("no ledger read"), lambda _e, _h: pytest.fail("not reached")
    )
    gone = NoLongerIntersects()
    assert await checks.check_time(_kis(), _hdr(3), 3, lambda _k: gone) is gone


async def test_the_updated_intersection_is_the_one_read() -> None:
    """The ledger read is the one of the *updated* state ``intersectsWithCurrentChain`` returns."""
    moved = _kis(Point(slot=9, hash=b"\x09" * 32))
    asked: list[Any] = []

    def past_ledger(p: Any) -> Any:
        asked.append(p)
        return SimpleNamespace(ledger_state=None)

    checks = SlotTimeHeaderChecks(
        past_ledger, lambda _e, h: SimpleNamespace(hwt_slot_relative_time=h)
    )
    hdr = _hdr(11)
    r = await checks.check_time(_kis(), hdr, 11, lambda _k: StillIntersects(None, moved))
    assert isinstance(r, StillIntersects)
    assert r.kis is moved and r.value == (None, hdr)
    assert asked == [moved.most_recent_intersection]


# ---------------------------------------------------------------------------
# Past the horizon: checkPreferTheirsOverOurs, then retry (m7.7.12c)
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


def _placing_up_to_the_ledger(ext: Any, hdr: Any) -> Any:
    """``mkHeaderWithTime`` over a "ledger" that is the last slot it can place."""
    slot = hdr.get_header_fields().slot
    if slot > ext.ledger_state:
        raise PastHorizonException("slotToWallclock", ())
    return SimpleNamespace(hwt_slot_relative_time=slot)


async def test_past_the_horizon_waits_for_our_chain_then_reads_the_new_intersection() -> None:
    """``Nothing -> checkPreferTheirsOverOurs kis' >> retry`` (C:1823-1826): the client waits for
    our selection to move, re-runs ``intersectsWithCurrentChain``, and reads the new
    intersection's ledger, which can place the slot.
    """
    first = _kis_frags(INTERSECTION)
    moved = _kis_frags(Point(slot=40, hash=b"\x28" * 32), Point(slot=41, hash=b"\x29" * 32))
    answers = [_still(first), _still(moved)]
    horizons = {INTERSECTION: 20, moved.most_recent_intersection: 60}
    waited: list[Any] = []
    preferred: list[Any] = []

    checks = SlotTimeHeaderChecks(
        lambda p: SimpleNamespace(ledger_state=horizons[p]),
        _placing_up_to_the_ledger,
        prefer_theirs=lambda ours, theirs: preferred.append((ours, theirs)) or True,
        wait_our_chain_moved=waited.append,
    )
    r = await checks.check_time(first, _hdr(50), 50, lambda _k: answers.pop(0))
    assert isinstance(r, StillIntersects)
    assert r.kis is moved and r.value == (None, 50)
    assert waited == [_OUR_HEAD]
    assert preferred == [(first.our_frag, first.their_frag)]


async def test_past_the_horizon_with_a_candidate_ours_beats_is_candidate_too_sparse() -> None:
    """``checkPreferTheirsOverOurs`` (C:1840-1862): if their fragment is not preferable to ours,
    the client disconnects with ``CandidateTooSparse`` instead of waiting.
    """
    from vibe.cardano.network.chainsync_client import CandidateTooSparse

    kis = _kis_frags(INTERSECTION)
    checks = SlotTimeHeaderChecks(
        lambda _p: SimpleNamespace(ledger_state=20),
        _placing_up_to_the_ledger,
        prefer_theirs=lambda _o, _t: False,
        wait_our_chain_moved=lambda _h: pytest.fail("no wait for a candidate ours beats"),
    )
    with pytest.raises(CandidateTooSparse) as info:
        await checks.check_time(kis, _hdr(50), 50, _still)
    assert info.value.intersection == INTERSECTION


async def test_the_wait_is_a_retry_on_get_current_chain() -> None:
    """The node's wait is a ``vibe.core.stm`` ``retry`` on ``getCurrentChain`` read in the
    transaction: it blocks while the chain's head is the one the client saw and returns when
    another thread commits a new chain.
    """
    import threading
    import time

    from vibe.core.stm import TVar, atomically

    chain = TVar(SimpleNamespace(head_point=lambda: _OUR_HEAD))
    checks = cardano_slot_time_header_checks(
        lambda _p: None,
        None,
        prefer_theirs=lambda _o, _t: True,
        get_current_chain=lambda tx: tx.read(chain),
    )
    wait = checks._wait_our_chain_moved
    assert wait is not None
    done = threading.Event()
    t = threading.Thread(target=lambda: (wait(_OUR_HEAD), done.set()))
    t.start()
    time.sleep(0.3)
    assert not done.is_set(), "returned while our chain's head was unchanged"
    new_head = Point(slot=8, hash=b"\x08" * 32)
    atomically(lambda tx: tx.write(chain, SimpleNamespace(head_point=lambda: new_head)))
    t.join(timeout=5)
    assert done.is_set()
