"""How the node builds its ``BlockchainTime`` (M7.3.17b): ``runWith``'s ``hardForkBlockchainTime``.

Haskell (ouroboros-consensus-diffusion Ouroboros/Consensus/Node.hs:503-510,
547-563 at 88ae3dbc)::

    systemStart = getSystemStart (configBlock cfg)
    systemTime  = defaultSystemTime systemStart (blockchainTimeTracer rnTraceConsensus)
    ...
    btime <- hardForkBlockchainTime $ ... HardForkBlockchainTimeArgs
      { hfbtBackoffDelay   = pure $ BackoffDelay 60
      , hfbtGetLedgerState = ledgerState <$> ChainDB.getCurrentLedger chainDB
      , hfbtLedgerConfig   = configLedger cfg
      , hfbtRegistry       = registry
      , hfbtSystemTime     = systemTime
      , hfbtTracer         = contramap (fmap (fromRelativeTime systemStart))
                                       (blockchainTimeTracer rnTraceConsensus)
      , hfbtMaxClockRewind = secondsToNominalDiffTime 20 }

``hard_fork_blockchain_time`` itself is checked in
``tests/consensus/test_hard_fork_blockchain_time.py`` and against Haskell's
answers in ``tests/conformance/consensus/test_hard_fork_time_vectors.py``;
here it is replaced by a fake that records its arguments, so these tests check
only what ``run._start_blockchain_time`` hands it, that an exception before the
hand-over reaches the main thread, that a signal is handled while the main
thread waits for the system start, and the tracer's UTC times and texts
(``forHuman``, ouroboros-consensus tracing/Ouroboros/Consensus/Tracing/
Consensus.hs:2020-2044).
"""

from __future__ import annotations

import _thread
import asyncio
import logging
import signal
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from fractions import Fraction
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus import blockchain_time as bt
from vibe.cardano.consensus.blockchain_time import (
    BackoffDelay,
    RelativeTime,
    SystemStart,
    TraceCurrentSlotUnknown,
    TraceStartTimeInTheFuture,
    TraceSystemClockMovedBack,
    from_relative_time,
)
from vibe.cardano.node import run as node_run
from vibe.cardano.node.config import NodeConfig
from vibe.core.resource_registry import with_registry

from .forge_harness import devnet_params

pytestmark = pytest.mark.unit

LEDGER_CONFIG = object()
CURRENT = object()
IMMUTABLE = object()


def _config(*, block: Any = None, params: Any = "devnet") -> NodeConfig:
    return NodeConfig(
        network_magic=42,
        # Not the system start: Haskell reads it from the block config (genesis).
        system_start=datetime(2000, 1, 1, tzinfo=UTC),
        cardano_protocol_params=devnet_params() if params == "devnet" else params,
        protocol_info=SimpleNamespace(
            pinfo_config=SimpleNamespace(block=block, ledger=LEDGER_CONFIG)
        ),
    )


def _devnet_start() -> SystemStart:
    return SystemStart(devnet_params().byron_protocol_params.byron_genesis.system_start)


class _ChainDb:
    """``getCurrentLedger`` and ``getImmutableLedger`` give different ledger states."""

    def get_current_ledger(self) -> Any:
        return SimpleNamespace(ledger_state=CURRENT)

    def get_immutable_ledger(self) -> Any:
        return SimpleNamespace(ledger_state=IMMUTABLE)


@pytest.fixture
def threads() -> Iterator[node_run.NodeThreads]:
    with with_registry() as reg:
        nt = node_run.NodeThreads(reg)
        try:
            yield nt
        finally:
            nt.shutdown.set()


# ---------------------------------------------------------------------------
# getSystemStart (configBlock cfg)
# ---------------------------------------------------------------------------


def test_system_start_is_the_byron_genesis_start_not_node_config_system_start() -> None:
    config = _config()
    start = node_run._system_start(config, config.protocol_info.pinfo_config)
    assert start == _devnet_start()
    assert start.utc != config.system_start


def test_system_start_of_a_block_config_is_its_get_system_start() -> None:
    """``getSameConfigValue getSystemStart`` of the hard fork tuple (HardFork/Combinator/Node.hs:36)."""
    want = SystemStart(datetime(2022, 6, 1, tzinfo=UTC))
    block = SimpleNamespace(get_system_start=lambda: want)
    config = _config(block=block, params=None)
    assert node_run._system_start(config, config.protocol_info.pinfo_config) is want


def test_system_start_without_block_config_or_params_is_refused() -> None:
    config = _config(params=None)
    with pytest.raises(ValueError, match="cardano_protocol_params"):
        node_run._system_start(config, config.protocol_info.pinfo_config)


# ---------------------------------------------------------------------------
# HardForkBlockchainTimeArgs
# ---------------------------------------------------------------------------


def test_hard_fork_blockchain_time_gets_runwiths_arguments(
    monkeypatch: pytest.MonkeyPatch, threads: node_run.NodeThreads
) -> None:
    seen: dict[str, Any] = {}
    btime = object()

    async def fake(args: Any) -> Any:
        seen["args"] = args
        seen["backoff"] = await args.backoff_delay()
        seen["thread"] = threading.current_thread().name
        return btime

    monkeypatch.setattr(bt, "hard_fork_blockchain_time", fake)
    got = node_run._start_blockchain_time(_config(), _ChainDb(), threads)
    assert got is btime
    args = seen["args"]
    assert seen["backoff"] == BackoffDelay(Fraction(60))
    assert args.max_clock_rewind == Fraction(20)
    assert args.get_ledger_state() is CURRENT  # getCurrentLedger, not the immutable tip's
    assert args.ledger_config is LEDGER_CONFIG
    assert args.registry is threads.registry
    assert args.system_time.start == _devnet_start()
    assert seen["thread"] != threading.main_thread().name


def test_an_exception_before_the_hand_over_is_raised_in_the_main_thread(
    monkeypatch: pytest.MonkeyPatch, threads: node_run.NodeThreads
) -> None:
    class Boom(Exception):
        pass

    async def fake(_args: Any) -> Any:
        raise Boom("before the hand-over")

    monkeypatch.setattr(bt, "hard_fork_blockchain_time", fake)
    with pytest.raises(Boom):
        node_run._start_blockchain_time(_config(), _ChainDb(), threads)


@pytest.mark.timeout(30)
def test_sigterm_while_waiting_for_the_system_start_ends_the_wait(
    monkeypatch: pytest.MonkeyPatch, threads: node_run.NodeThreads
) -> None:
    """The main thread waits in bounded slices, so ``SIGTERM``'s ``SystemExit(0)`` is raised.

    The fake hands no ``BlockchainTime`` back until shutdown (a system start far
    in the future); ``SIGTERM`` arrives 0.3 s in, as ``test_node_boot`` sends it
    (``interrupt_main`` only sets the flag, so an unbounded wait would hang).
    """

    async def fake(_args: Any) -> Any:
        while not threads.shutdown.is_set():
            await asyncio.sleep(0.05)
        return object()

    monkeypatch.setattr(bt, "hard_fork_blockchain_time", fake)
    monkeypatch.setattr(node_run._SHUTDOWN_MASK, "masked", False)
    previous = signal.getsignal(signal.SIGTERM)
    node_run.install_sig_term_handler()
    timer = threading.Timer(0.3, _thread.interrupt_main, (signal.SIGTERM,))
    t0 = time.monotonic()
    try:
        timer.start()
        with pytest.raises(SystemExit) as info:
            node_run._start_blockchain_time(_config(), _ChainDb(), threads)
    finally:
        timer.cancel()
        signal.signal(signal.SIGTERM, previous)
    assert info.value.code == 0
    assert time.monotonic() - t0 < 0.3 + node_run._MAIN_WAIT_SLICE_S + 1.0


# ---------------------------------------------------------------------------
# hfbtTracer: fmap (fromRelativeTime systemStart), then blockchainTimeTracer
# ---------------------------------------------------------------------------

START = SystemStart(datetime(2022, 6, 1, 0, 0, 0, tzinfo=UTC))


def _messages(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == node_run.logger.name]


def test_current_slot_unknown_is_logged_with_its_utc_time(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ev = TraceCurrentSlotUnknown(RelativeTime(Fraction(3_661_500_000, 1_000_000)), Exception())
    with caplog.at_level(logging.WARNING, logger=node_run.logger.name):
        node_run._hard_fork_blockchain_time_tracer(START)(ev)
    assert _messages(caplog) == [
        "BlockchainTime.CurrentSlotUnknown: Too far from the chain tip to determine the "
        "current slot number for the time 2022-06-01 01:01:01.5 UTC"
    ]


def test_clock_moved_back_is_logged_with_its_utc_times(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ev = TraceSystemClockMovedBack(RelativeTime(Fraction(10)), RelativeTime(Fraction(5)))
    with caplog.at_level(logging.WARNING, logger=node_run.logger.name):
        node_run._hard_fork_blockchain_time_tracer(START)(ev)
    assert _messages(caplog) == [
        "BlockchainTime.SystemClockMovedBack: The system wall clock time moved backwards, "
        "but within our tolerance threshold. Previous 'current' time: 2022-06-01 00:00:10 UTC. "
        "New 'current' time: 2022-06-01 00:00:05 UTC"
    ]


def test_start_time_in_the_future_is_logged_as_haskell_shows_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=node_run.logger.name):
        node_run._blockchain_time_tracer(TraceStartTimeInTheFuture(START, Fraction(3, 2)))
    assert _messages(caplog) == [
        "BlockchainTime.StartTimeInTheFuture: Waiting 1.5s until genesis start time at "
        "2022-06-01 00:00:00 UTC"
    ]


def test_fmap_maps_every_time_and_keeps_the_rest() -> None:
    """``fmap`` of the derived ``Functor`` (BlockchainTime/WallClock/Util.hs:59)."""
    ex = Exception("past horizon")
    t = RelativeTime(Fraction(7))
    to_utc = lambda r: from_relative_time(START, r)  # noqa: E731
    assert bt.map_trace_blockchain_time_event(
        to_utc, TraceCurrentSlotUnknown(t, ex)
    ) == TraceCurrentSlotUnknown(datetime(2022, 6, 1, 0, 0, 7, tzinfo=UTC), ex)
    assert bt.map_trace_blockchain_time_event(
        to_utc, TraceSystemClockMovedBack(t, RelativeTime(Fraction(1)))
    ) == TraceSystemClockMovedBack(
        datetime(2022, 6, 1, 0, 0, 7, tzinfo=UTC), datetime(2022, 6, 1, 0, 0, 1, tzinfo=UTC)
    )
    start_ev = TraceStartTimeInTheFuture(START, Fraction(1))
    assert bt.map_trace_blockchain_time_event(to_utc, start_ev) is start_ev


def test_the_node_passes_the_utc_tracer_to_hard_fork_blockchain_time(
    monkeypatch: pytest.MonkeyPatch,
    threads: node_run.NodeThreads,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The ``hfbtTracer`` the node hands over logs UTC, from the genesis system start."""
    seen: dict[str, Any] = {}

    async def fake(args: Any) -> Any:
        seen["args"] = args
        return object()

    monkeypatch.setattr(bt, "hard_fork_blockchain_time", fake)
    node_run._start_blockchain_time(_config(), _ChainDb(), threads)
    with caplog.at_level(logging.WARNING, logger=node_run.logger.name):
        seen["args"].tracer(TraceCurrentSlotUnknown(RelativeTime(Fraction(0)), Exception()))
    start = _devnet_start().utc
    assert _messages(caplog) == [
        "BlockchainTime.CurrentSlotUnknown: Too far from the chain tip to determine the "
        f"current slot number for the time {start:%Y-%m-%d %H:%M:%S} UTC"
    ]
