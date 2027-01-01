"""M7.3.19c: the Genesis State Machine wired into the node kernel, Praos mode.

Haskell: ``Ouroboros.Consensus.NodeKernel`` (NK) and ``Ouroboros.Consensus.Node``
(NODE) at ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/``.
The GSM library itself is tested in ``test_gsm_state_machine.py`` and against
the frozen Haskell runs in ``tests/conformance/genesis/test_gsm_vectors.py``;
these tests check the wiring: the arguments ``runWith`` builds (NODE:565-574,
:982-989), the kernel's initial state (NK:488-496), and the rest of the
kernel's ``GsmView`` and thread (NK:275-334) in the later sections.

The database is the frozen 11.2.4 devnet chain (ImmutableDB to slot 1812),
opened by the node's own ``_open_node`` (``forge_harness.with_devnet_chain_db``).
The wall clock is a :class:`~vibe.core.sim_clock.SimClock`'s, set relative to
the onset of the tip slot, so the age limit is exact.
"""

from __future__ import annotations

import random
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.block import point_slot
from vibe.cardano.node import run as node_run
from vibe.cardano.node.gsm import (
    DEFAULT_MAX_CAUGHT_UP_AGE,
    MARKER_FILE,
    After,
    GsmState,
    has_been_caught_up,
    new_has_been_caught_up,
)
from vibe.cardano.node.kernel_gsm import (
    cardano_ledger_tip_slot,
    init_gsm_state,
    node_gsm_kernel_args,
)
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db.ext_ledger import ext_get_tip
from vibe.core import stm
from vibe.core.sim_clock import SimClock

from .forge_harness import DEVNET_TIP_SLOT, with_devnet_chain_db

_NS = 10**9


def _start_ns(start: Any) -> int:
    """The system start as wall-clock nanoseconds since the Unix epoch, exactly."""
    from datetime import UTC, datetime

    delta = start.utc - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * _NS + delta.microseconds * 1000


class _Node:
    """The GSM arguments over the devnet ChainDB, at a chosen wall-clock time."""

    def __init__(self, cfg: Any, chain_db: Any) -> None:
        self.cfg, self.chain_db = cfg, chain_db
        self.top = cfg.protocol_info.pinfo_config
        self.start = node_run._system_start(cfg, self.top)
        self.gsm_fs = io_has_fs(MountPoint(str(Path(cfg.db_path) / "gsm")))
        # The tip slot's onset: at the system start, the duration is onset + 20 min.
        probe = self.args(_start_ns(self.start))
        tip = cardano_ledger_tip_slot(chain_db.get_current_ledger().ledger_state)
        d = probe.gsm_duration_until_too_old.get_duration_until_too_old(tip)  # type: ignore[union-attr]
        assert isinstance(d, After)
        self.onset = d.seconds - DEFAULT_MAX_CAUGHT_UP_AGE

    def args(self, wall_ns: int, hbc: Any = None) -> Any:
        return node_gsm_kernel_args(
            self.chain_db,
            self.gsm_fs,
            self.top.ledger,
            self.start,
            anti_thundering_herd=random.Random(0),
            has_been_caught_up=new_has_been_caught_up() if hbc is None else hbc,
            clock=SimClock(start_wall_ns=wall_ns),
        )

    def at_age(self, age: Fraction) -> int:
        """Wall-clock nanoseconds when the tip slot's onset is ``age`` seconds old."""
        return _start_ns(self.start) + int((self.onset + age) * _NS)

    def init(self, age: Fraction) -> tuple[GsmState, Any]:
        hbc = new_has_been_caught_up()
        var = init_gsm_state(
            self.args(self.at_age(age), hbc),
            lambda: self.chain_db.get_current_ledger().ledger_state,
            cardano_ledger_tip_slot,
        )
        return stm.atomically(lambda tx: tx.read(var)), hbc

    def marker(self) -> bool:
        return bool(self.gsm_fs.does_file_exist(MARKER_FILE))

    def touch(self) -> None:
        self.args(self.at_age(Fraction(0))).gsm_marker_file_view.touch_marker_file()


# ---------------------------------------------------------------------------
# 1. The arguments and the initial state (NODE:565-574, :982-989; NK:488-496)
# ---------------------------------------------------------------------------


@pytest.mark.golden
def test_the_node_gsm_arguments_follow_run_with(tmp_path: Path) -> None:
    """``runWith``'s ``GsmNodeKernelArgs`` (NODE:565-574, :982-989).

    ``gsmMinCaughtUpDuration = maxCaughtUpAge`` and ``llrnMaxCaughtUpAge`` are
    both 20 min (NODE:987, :1142); the age limit reads the ChainDB's current
    ledger, whose tip is the devnet tip 1812 (``getTipSlot``, Basics.hs:69-70),
    and counts 20 min from that slot's onset; the marker is ``CaughtUpMarker``
    on the ``gsm`` file system (GSM:555-556, NODE:572-574).
    """

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        lst = chain_db.get_current_ledger().ledger_state
        assert cardano_ledger_tip_slot(lst) == DEVNET_TIP_SLOT
        assert point_slot(ext_get_tip(chain_db.get_current_ledger())) == DEVNET_TIP_SLOT
        args = node.args(node.at_age(Fraction(200)))
        assert args.gsm_min_caught_up_duration == Fraction(1200)
        d = args.gsm_duration_until_too_old.get_duration_until_too_old(DEVNET_TIP_SLOT)
        assert d == After(Fraction(1000))
        assert not node.marker()
        args.gsm_marker_file_view.touch_marker_file()
        assert (Path(cfg.db_path) / "gsm" / "CaughtUpMarker").is_file()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_the_initial_state_without_a_marker_is_pre_syncing(tmp_path: Path) -> None:
    """No ``CaughtUpMarker``: ``PreSyncing``, recorded as not caught up (GSM:195-197, NK:495)."""

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        state, hbc = node.init(Fraction(60))
        assert state is GsmState.PRE_SYNCING
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is False
        assert not node.marker()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_the_initial_state_with_a_young_marker_is_caught_up(tmp_path: Path) -> None:
    """A marker, the tip younger than 20 min: ``CaughtUp``, recorded; the marker stays (GSM:198-204)."""

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        node.touch()
        state, hbc = node.init(Fraction(1199))
        assert state is GsmState.CAUGHT_UP
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is True
        assert node.marker()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_a_stale_marker_is_removed_and_the_state_is_pre_syncing(tmp_path: Path) -> None:
    """A marker, the tip 20 min old: ``Already``, so the marker is removed, then ``PreSyncing``.

    ``toDur`` gives ``Already`` when the limit is not after now (GSM:486-491),
    so exactly 20 min is too old; ``initializationGsmState`` then removes the
    marker (GSM:204-207) and the kernel records ``PreSyncing`` (NK:495).
    """

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        node.touch()
        state, hbc = node.init(DEFAULT_MAX_CAUGHT_UP_AGE)
        assert state is GsmState.PRE_SYNCING
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is False
        assert not node.marker()

    with_devnet_chain_db(tmp_path, body)


@pytest.mark.golden
def test_the_cardano_kernel_holds_the_initial_gsm_state(tmp_path: Path) -> None:
    """``init_cardano_block_fetch_kernel`` creates ``varGsmState`` first (NK:488-496) and
    ``getGsmState`` reads it (NK:401); without GSM arguments (test kernels) it is ``PreSyncing``.
    """
    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.node.kernel_fetch import init_cardano_block_fetch_kernel

    def body(cfg: Any, chain_db: Any) -> None:
        node = _Node(cfg, chain_db)
        node.touch()
        hbc = new_has_been_caught_up()
        tlc = cfg.protocol_info.pinfo_config

        def kernel(gsm_args: Any) -> Any:
            return init_cardano_block_fetch_kernel(
                chain_db,
                tlc,
                system_start=SystemStart(cfg.system_start),
                system_time=None,
                get_current_slot=lambda _tx: None,
                gsm_args=gsm_args,
            )

        k = kernel(node.args(node.at_age(Fraction(10)), hbc))
        assert stm.atomically(k.get_gsm_state) is GsmState.CAUGHT_UP
        assert stm.atomically(lambda tx: has_been_caught_up(tx, hbc)) is True
        assert stm.atomically(kernel(None).get_gsm_state) is GsmState.PRE_SYNCING

    with_devnet_chain_db(tmp_path, body)
