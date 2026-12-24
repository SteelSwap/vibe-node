"""The hard-fork clock and the header-in-future check give Haskell's answers.

Plan module 3.17, part 3.17a (Plane VNODE-650). Two sets of frozen Haskell
data, no Docker:

* ``tests/conformance/vectors/consensus/hfc-history/summary.jsonl``: 300
  summaries from Haskell's own generator with Haskell's ``wallclockToSlot``
  and ``slotToWallclock`` answers (ouroboros-consensus 5.5.0.0, cardano-node
  11.2.4; ``test_hfc_history_replay.py`` describes the exporter). Every time
  goes through ``getCurrentSlot'`` (:func:`get_current_slot_`, over a
  ``RunWithCachedSummary``) and every slot through
  ``realHeaderInFutureCheck``'s judgement: the slot, the time left in it and
  the onset must equal Haskell's, and ``CurrentSlotUnknown`` /
  ``PastHorizonException`` must come exactly where Haskell's query was past
  the horizon.
* ``tests/conformance/vectors/consensus/hfc-summary/summary.oracle.jsonl``:
  Haskell's ``hardForkSummary`` (as ``GetInterpreter`` bytes) of real Conway
  devnet ledger snapshots, some with a Dijkstra transition. Here the clock
  and the judgement run end to end from vibe's decoded ``HardForkLedgerState``
  and ``HardForkLedgerConfig``, at the era boundaries, at the horizon and at
  sub-slot instants of the devnet's 0.1 s slots (``0.3 / 0.1`` is
  ``2.9999999999999996`` in floats; the exact answer is slot 3).

For the generator's summaries there is no ledger state: the tests stand in
``hardForkSummary`` with "the ledger state *is* the summary", which is what
``HasHardForkHistory`` gives the test block types Haskell's generator uses.
"""

from __future__ import annotations

import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.blockchain_time import (
    CURRENT_SLOT_UNKNOWN,
    BackoffDelay,
    HardForkBlockchainTimeArgs,
    RelativeTime,
    TraceCurrentSlotUnknown,
    get_current_slot_,
    hard_fork_blockchain_time,
)
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfc_ledger
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.state import (
    HardForkLedgerState,
    epoch_info_ledger,
)
from vibe.cardano.consensus.hardfork.history import (
    PastHorizonException,
    RunWithCachedSummary,
    Summary,
    run_query,
    run_with_cached_summary,
    slot_to_wallclock,
    summary_to_epoch_info,
    wallclock_to_slot,
)
from vibe.cardano.consensus.hardfork.history import summary as sm
from vibe.cardano.consensus.hardfork.history.qry import decode_interpreter
from vibe.cardano.consensus.in_future_check import (
    DEFAULT_CLOCK_SKEW,
    FarFutureHeaderException,
    real_header_in_future_check,
)
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.testing.fakes.clock import FakeClock
from vibe.core.resource_registry import with_registry
from vibe.tools.oracle.hfc_summary_vectors import OUT, VECTORS, case_config

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

HISTORY = Path(__file__).resolve().parents[1] / "vectors" / "consensus" / "hfc-history"
PS = 10**12
BACKOFF = BackoffDelay(Fraction(60))
HASH = bytes(32)

CASES = [json.loads(line) for line in (HISTORY / "summary.jsonl").read_text().splitlines()]
DEVNET_ROWS = [
    r for r in (json.loads(line) for line in OUT.read_text().splitlines()) if r["accepted"]
]


def _ps(n: int) -> Fraction:
    return Fraction(n, PS)


def _summary(case: dict[str, Any]) -> Summary:
    return sm.decode_summary(bytes.fromhex(case["summary"]), case["n_eras"])


async def _backoff() -> BackoffDelay:
    return BACKOFF


def test_case_counts() -> None:
    assert len(CASES) == 300
    assert sum(len(c["times"]) for c in CASES) == 13317
    assert sum(len(c["slots"]) for c in CASES) == 11872
    assert len(DEVNET_ROWS) == 6


# ---------------------------------------------------------------------------
# Haskell's generator: getCurrentSlot' and the in-future judgement
# ---------------------------------------------------------------------------


async def _check_times(run: RunWithCachedSummary, times: list[list[Any]]) -> int:
    """Every exported time through ``getCurrentSlot'``; returns the past-horizon count."""
    unknown = 0
    for t_ps, answer in times:
        now = RelativeTime(_ps(t_ps))
        traced: list[object] = []
        slot, at, delay = await get_current_slot_(traced.append, FakeClock(now), run, _backoff)
        assert at == now
        if answer is None:
            unknown += 1
            assert slot is CURRENT_SLOT_UNKNOWN, t_ps
            assert delay == BACKOFF.seconds
            assert len(traced) == 1 and isinstance(traced[0], TraceCurrentSlotUnknown)
            assert traced[0].time == now
            assert isinstance(traced[0].past_horizon, PastHorizonException)
        else:
            _era, (want_slot, _in_slot, left_ps) = answer
            assert (slot, delay) == (want_slot, _ps(left_ps)), t_ps
            assert traced == []
    return unknown


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"seed{c['seed']}")
async def test_current_slot_is_haskells_wallclock_to_slot(case: dict[str, Any]) -> None:
    summary = _summary(case)
    run = run_with_cached_summary(lambda: summary)
    unknown = await _check_times(run, case["times"])
    assert unknown == sum(1 for _, a in case["times"] if a is None)


SHORTENED = [c for c in CASES if c["n_eras"] > 1 and len(_summary(c).eras) > 1]


@pytest.mark.parametrize("case", SHORTENED[:40], ids=lambda c: f"seed{c['seed']}")
async def test_cached_summary_refreshes_on_past_horizon(case: dict[str, Any]) -> None:
    """A stale one-era cache answers like Haskell after ``cachedRunQuery`` refreshes it."""
    full = _summary(case)
    stale = Summary(full.eras[:1])
    calls: list[int] = []

    def latest() -> Summary:
        calls.append(1)
        return full

    run = RunWithCachedSummary(latest, stale)
    await _check_times(run, case["times"])
    beyond_first = [
        t for t, a in case["times"] if a is None or a[0] > 0
    ]  # answered by a later era or past the horizon: the stale cache cannot answer
    assert (len(calls) > 0) == (len(beyond_first) > 0)


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"seed{c['seed']}")
async def test_in_future_judgement_uses_haskells_slot_onset(
    case: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``judgeHeaderArrival`` gives Haskell's ``slotToWallclock`` onset (or ``PastHorizon``).

    ``handleHeaderArrival`` then accepts a header exactly ``clockSkew`` early
    and rejects one 1 ps earlier.
    """
    monkeypatch.setattr(hfc_ledger, "hard_fork_summary", lambda _cfg, st: st)
    summary = _summary(case)
    skew = DEFAULT_CLOCK_SKEW.seconds
    for row in case["slots"]:
        slot, wallclock = row[0], row[3]
        clock = FakeClock()
        check = real_header_in_future_check(DEFAULT_CLOCK_SKEW, clock)
        p = RealPoint(slot, HASH)
        if wallclock is None:
            with pytest.raises(PastHorizonException):
                check.judge_header_arrival(None, summary, (p, RelativeTime(Fraction(0))))
            continue
        onset = RelativeTime(_ps(wallclock[1][0]))
        await clock.set(onset)  # no Chronos delay: the clock is at the onset
        edge = RelativeTime(onset.seconds - skew)
        assert check.judge_header_arrival(None, summary, (p, edge)) == (p, edge, onset)
        assert await check.handle_header_arrival((p, edge, onset)) == onset
        early = RelativeTime(onset.seconds - skew - _ps(1))
        with pytest.raises(FarFutureHeaderException) as e:
            await check.handle_header_arrival(
                check.judge_header_arrival(None, summary, (p, early))
            )
        assert e.value.age_upon_arrival == -skew - _ps(1)
        assert e.value.arrived_point == p
        assert e.value.arrival_time == early
        assert e.value.tolerable_clock_skew == skew


# ---------------------------------------------------------------------------
# Real devnet ledger states: hardForkSummary end to end
# ---------------------------------------------------------------------------


def _decode_state(data: bytes) -> HardForkLedgerState:
    """The ledger part of a V2 snapshot ``state`` file (Snapshots.hs:401-414, 467)."""
    d = VersionedDecoder(data, 2)
    enforce_size(d, "snapshot", 2)
    d.decode_word8()
    d.decode_list_len()
    return sd.decode_disk_ledger_state_from(d)


def _devnet(row: dict[str, Any], tmp_path: Path) -> tuple[Any, HardForkLedgerState, Summary]:
    config = case_config(row, tmp_path)
    npc = build_node_configuration(["run", "--config", str(config)]).protocol_config
    cfg = cardano_ledger_config(read_cardano_protocol_params(npc))
    st = _decode_state((VECTORS / row["snapshot"] / "state").read_bytes())
    haskell = decode_interpreter(bytes.fromhex(row["interpreter_cbor"]), 8).summary
    return cfg, st, haskell


def _instants(haskell: Summary) -> list[Fraction]:
    """Every era start and end ±1 ps, sub-slot points of the first 0.1 s slots, the horizon."""
    out = {Fraction(3, 10), Fraction(7, 10), Fraction(1, 10) * 29, Fraction(0), Fraction(1, PS)}
    for era in haskell.eras:
        for b in (era.era_start, era.era_end):
            if b is None:
                continue
            t = b.bound_time.seconds
            out |= {t, t + Fraction(1, PS), t + Fraction(1, 20)}
            if t > 0:
                out.add(t - Fraction(1, PS))
    end = haskell.eras[-1].era_end
    assert end is not None
    out |= {end.bound_time.seconds + 1, end.bound_time.seconds * 2}
    return sorted(out)


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"])
async def test_blockchain_time_from_devnet_ledger_state(
    row: dict[str, Any], tmp_path: Path
) -> None:
    """``hardForkBlockchainTime`` over vibe's decoded state agrees with Haskell's summary."""
    cfg, st, haskell = _devnet(row, tmp_path)
    haskell_epochs = summary_to_epoch_info(haskell)
    unknown = 0
    for t in _instants(haskell):
        now = RelativeTime(t)
        try:
            want: object = run_query(wallclock_to_slot(now), haskell)[0]
        except PastHorizonException:
            want = CURRENT_SLOT_UNKNOWN
        traced: list[object] = []
        with with_registry() as registry:
            btime = await hard_fork_blockchain_time(
                HardForkBlockchainTimeArgs(
                    backoff_delay=_backoff,
                    get_ledger_state=lambda: st,
                    ledger_config=cfg,
                    registry=registry,
                    system_time=FakeClock(now),
                    tracer=traced.append,
                    max_clock_rewind=Fraction(20),
                )
            )
            slot = btime.get_current_slot()
        assert slot == want, (row["name"], t)
        if t == Fraction(3, 10):
            assert slot == 3  # int(0.3 / 0.1) == 2 in floats
        if slot is CURRENT_SLOT_UNKNOWN:
            unknown += 1
            continue
        ours = epoch_info_ledger(cfg, st)
        epoch = haskell_epochs.epoch_info_epoch(slot)
        assert ours.epoch_info_epoch(slot) == epoch
        assert ours.epoch_info_first(epoch) == haskell_epochs.epoch_info_first(epoch)
    assert unknown >= 2  # at least the two instants after the horizon


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"])
def test_in_future_onset_from_devnet_ledger_state(row: dict[str, Any], tmp_path: Path) -> None:
    """``judgeHeaderArrival`` over vibe's decoded state gives the onset of Haskell's summary."""
    cfg, st, haskell = _devnet(row, tmp_path)
    check = real_header_in_future_check(DEFAULT_CLOCK_SKEW, FakeClock())
    end = haskell.eras[-1].era_end
    assert end is not None
    slots = {0, 1, 3, 29, end.bound_slot - 1, end.bound_slot, end.bound_slot + 1}
    for era in haskell.eras:
        slots |= {era.era_start.bound_slot, era.era_start.bound_slot + 1}
    arrival = RelativeTime(Fraction(0))
    for slot in sorted(slots):
        p = RealPoint(slot, HASH)
        try:
            onset = run_query(slot_to_wallclock(slot), haskell)[0]
        except PastHorizonException:
            with pytest.raises(PastHorizonException):
                check.judge_header_arrival(cfg, st, (p, arrival))
            continue
        assert check.judge_header_arrival(cfg, st, (p, arrival)) == (p, arrival, onset)
