"""FORGE-6: the forge loop checks leadership in every slot Haskell's does.

Haskell's ``forge`` (Ouroboros/Consensus/NodeKernel/Forge.hs) never reads a
peer's tip and never waits for sync; for a slot outside the ledger view's
forecast range it traces ``TraceNoLedgerView`` and skips. The forecast range
of a Shelley-based ledger state is the slots below
``maxFor = swindow + succWithOrigin(tip slot)`` (SupportsProtocol.hs:76-77).

The loop runs for real on short slots, as a sole producer with all the stake
and ``f = 0.999``, so it is elected in almost every slot it checks
(``f = 1`` itself is FORGE-9). ``swindow = ceiling(3 * 1 / 0.999) = 4``; a
truncated ``3k/f`` would give 3. The fake ChainDB's
tip trails the wall clock by a fixed number of slots, and the test counts the
blocks handed to ``add_block_inline``.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import read_cardano_protocol_params
from vibe.cardano.consensus.slot_arithmetic import SlotConfig, wall_clock_to_slot
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.forge_loop import forge_loop
from vibe.cardano.storage.chaindb import FragmentEntry

from .test_node import _make_pool_keys

SLOT = 0.05
K = 1
F = 0.999  # swindow = ceiling(3 * K / F) = 4 slots
# The forge loop reads its block config (forgeShelleyBlock's protocol version,
# Shelley/Ledger/Forge.hs) from CardanoProtocolParams, so the config needs one.
DEVNET = (
    Path(__file__).resolve().parents[4]
    / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"
)


class _TrailingTip:
    """A tip ``lag`` slots behind the wall-clock slot, re-read on every access.

    ``now`` replaces the wall-clock slot (``_LoopSlot``: the slot the loop is
    checking, so the lag holds however late the loop reads the tip).
    """

    def __init__(
        self, slot_config: SlotConfig, lag: int, now: Callable[[], int] | None = None
    ) -> None:
        self._sc = slot_config
        self._lag = lag
        self._now = now

    def _slot(self) -> int:
        now = wall_clock_to_slot(datetime.now(UTC), self._sc) if self._now is None else self._now()
        return now - self._lag

    @property
    def value(self) -> SimpleNamespace:
        return SimpleNamespace(slot=self._slot(), block_hash=b"\x11" * 32, block_number=7)


class _TrailingFragment(_TrailingTip):
    """The ChainDB fragment ending at that tip, with its parent a slot before."""

    @property
    def value(self) -> tuple[list[FragmentEntry], dict[bytes, int]]:
        slot = self._slot()
        parent = FragmentEntry(slot - 1, b"\x10" * 32, 6, b"\x0f" * 32, None)
        return [parent, FragmentEntry(slot, b"\x11" * 32, 7, b"\x10" * 32, None)], {}


class _LoopSlot:
    """The slot the forge loop last read from the wall clock.

    The loop reads ``wall_clock_to_slot`` (imported from ``slot_arithmetic`` when
    it starts) for the slot it checks, and before that for its wait; the last
    value is the slot being checked when it reads the tip.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import vibe.cardano.consensus.slot_arithmetic as sa

        real = sa.wall_clock_to_slot
        self.slot = -1

        def spy(t: datetime, sc: SlotConfig) -> int:
            self.slot = real(t, sc)
            return self.slot

        monkeypatch.setattr(sa, "wall_clock_to_slot", spy)

    def __call__(self) -> int:
        return self.slot


class _Lock:
    def read(self) -> _Lock:
        return self

    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> None:
        return None


def _sole_pool_view(pool_id: bytes) -> Any:
    """A ledger view whose ``plvPoolDistr`` holds only ``pool_id``, at sigma 1."""
    from fractions import Fraction as _F

    from vibe.cardano.consensus.protocol.praos import PraosLedgerView
    from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr

    entry = IndividualPoolStake(_F(1), CompactCoin(1), b"\x00" * 32, None)
    return PraosLedgerView(
        PoolDistr({pool_id: entry}, unsafe_non_zero(Coin(1))), 1100, 65536, ProtVer(10, 0)
    )


def _forged_with_lag(
    lag: int,
    seconds: float = 0.6,
    peer_tip_block_no: int | None = None,
    epoch_length: int = 10_000,
    now: Callable[[], int] | None = None,
) -> list[int]:
    keys = _make_pool_keys()
    start = datetime.now(UTC) - timedelta(seconds=100 * SLOT)
    config = NodeConfig(
        network_magic=42,
        pool_keys=keys,
        slot_length=SLOT,
        epoch_length=epoch_length,
        security_param=K,
        active_slot_coeff=F,
        system_start=start,
        cardano_protocol_params=read_cardano_protocol_params(
            build_node_configuration(["run", "--config", str(DEVNET)]).protocol_config
        ),
    )
    sc = SlotConfig(system_start=start, slot_length=SLOT, epoch_length=epoch_length)
    pool_id = hashlib.blake2b(keys.cold_vk, digest_size=28).digest()
    view = _sole_pool_view(pool_id)
    kernel = SimpleNamespace(
        epoch_nonce=SimpleNamespace(value=b"\x00" * 32),
        ledger_view=lambda _slot: view,
        leader_stake_unproven=lambda _slot: None,
    )
    forged: list[int] = []

    def _add_block_inline(**kw: object) -> SimpleNamespace:
        forged.append(int(kw["slot"]))  # type: ignore[call-overload]
        return SimpleNamespace(adopted=False)

    chain_db = SimpleNamespace(
        tip_tvar=_TrailingTip(sc, lag, now),
        fragment_tvar=_TrailingFragment(sc, lag, now),
        immutable_db=SimpleNamespace(get_tip=lambda: ORIGIN),
        praos_nonce_tvar=SimpleNamespace(value=b"\x00" * 32),
        praos_state_tvar=None,
        _lock=_Lock(),
        _tip=None,
        add_block_inline=_add_block_inline,
    )
    shutdown = threading.Event()
    t = threading.Thread(
        target=forge_loop,
        args=(config, sc, shutdown, threading.Event()),
        kwargs={
            "chain_db": chain_db,
            "node_kernel": kernel,
            "peer_tip_tvar": (
                None if peer_tip_block_no is None else SimpleNamespace(value=peer_tip_block_no)
            ),
        },
        daemon=True,
    )
    t.start()
    time.sleep(seconds)
    shutdown.set()
    t.join(5)
    assert not t.is_alive()
    return forged


def test_a_slot_inside_the_forecast_range_is_forged() -> None:
    """Tip 3 slots back: maxFor = 4 + tip + 1 = slot + 2, so the slot is in range."""
    assert _forged_with_lag(3)


def test_the_last_slot_inside_the_forecast_range_is_forged() -> None:
    """Tip 4 slots back: maxFor = slot + 1, the last slot in range. A truncated
    stability window (3) would skip it.
    """
    assert _forged_with_lag(4)


def test_a_slot_past_the_forecast_bound_is_not_forged(caplog: pytest.LogCaptureFixture) -> None:
    """Tip 5 slots back: maxFor = slot, and ``for < maxFor`` fails: ``TraceNoLedgerView``
    at Error, ``Could not obtain ledger view for slot N`` (getLedgerView,
    NodeKernel/Forge.hs:327-356; forHuman and severityFor, tracing/Ouroboros/
    Consensus/Tracing/Consensus.hs:1594-1595, 1745).
    """
    with caplog.at_level("ERROR", logger="vibe.cardano.node.forge_loop"):
        assert _forged_with_lag(5) == []
    no_view = [r for r in caplog.records if getattr(r, "event", None) == "NoLedgerView"]
    assert no_view
    for r in no_view:
        assert r.levelname == "ERROR"
        assert r.getMessage() == (
            f'With label "Cardano", Could not obtain ledger view for slot {r.slot}'  # type: ignore[attr-defined]
        )


# FORGE-6 gate 1 is kept for now (an interim deviation, see the gap entry):
# no leadership check until a peer has announced a block and our tip has
# reached it. The fake tip is at block 7.


def test_gate_1_waits_while_a_peer_is_ahead() -> None:
    assert _forged_with_lag(3, peer_tip_block_no=8) == []


def test_gate_1_waits_until_a_peer_has_announced_a_block() -> None:
    assert _forged_with_lag(3, peer_tip_block_no=0) == []


def test_gate_1_opens_once_our_tip_reaches_the_peer() -> None:
    assert _forged_with_lag(3, peer_tip_block_no=7)


# FORGE-6 gates 3 and 4 are kept for now (NOT in Haskell, an interim deviation,
# see the gap entry): Haskell ticks the chain-dependent state across an epoch
# boundary (tickChainDepState, Praos.hs:447-462); this loop's nonce is the tip
# epoch's, so it checks no slot in a later epoch than its tip. They keep the
# FORGE-2 cross-epoch nonce branch out of reach until M7.8.15 (VNODE-579).


def _boundary_slots(caplog: pytest.LogCaptureFixture, event: str) -> list[int]:
    return [
        int(r.args[0])  # type: ignore[index, arg-type]
        for r in caplog.records
        if r.name == "vibe.cardano.node.forge_loop" and r.msg.startswith(f"Forge.Loop.{event}:")
    ]


def test_gate_4_waits_in_the_epoch_after_the_tip(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Epochs of 10 slots, tip 3 slots before the checked slot: a slot whose epoch is
    the tip's plus one (slot mod 10 in 0..2) is ``EpochBoundaryWait`` and not
    forged; the others forge.
    """
    with caplog.at_level("DEBUG", logger="vibe.cardano.node.forge_loop"):
        forged = _forged_with_lag(3, seconds=1.0, epoch_length=10, now=_LoopSlot(monkeypatch))
    waits = _boundary_slots(caplog, "EpochBoundaryWait")
    assert forged
    assert waits
    assert all(s % 10 in (0, 1, 2) for s in waits)
    assert all(s % 10 >= 3 for s in forged)
    assert _boundary_slots(caplog, "EpochBoundarySkip") == []


def test_gate_3_skips_two_epochs_past_the_tip(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Epochs of 2 slots, tip 3 slots before the checked slot: an even slot is two
    epochs past the tip, ``EpochBoundarySkip``; an odd one is one past,
    ``EpochBoundaryWait``. Nothing is forged.
    """
    with caplog.at_level("DEBUG", logger="vibe.cardano.node.forge_loop"):
        forged = _forged_with_lag(3, seconds=1.0, epoch_length=2, now=_LoopSlot(monkeypatch))
    skips = _boundary_slots(caplog, "EpochBoundarySkip")
    waits = _boundary_slots(caplog, "EpochBoundaryWait")
    assert forged == []
    assert skips
    assert waits
    assert all(s % 2 == 0 for s in skips)
    assert all(s % 2 == 1 for s in waits)
