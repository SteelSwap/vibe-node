"""``HasBeenCaughtUp``, ``delaySnapshotsOnceCaughtUp`` and the boot's ``splitGen`` order.

Haskell: ``Ouroboros.Consensus.Node.GSM`` (GSM.hs:576-605, ouroboros-consensus
88ae3dbc), ``delaySnapshotsOnceCaughtUp`` (Node.hs:896-907) and the generator
split of ``runWith`` (Consensus/Node.hs:481; its ``where``, lines 661-664). The
ChainDB side (a snapshot runner blocked in the ``retry`` is stopped by
``closeDB``) is in ``test_chain_db_open.py``.
"""

from __future__ import annotations

import random
import threading
import time

import pytest

from vibe.cardano.node import chain_db_open as cdo
from vibe.cardano.node.gsm import (
    GsmState,
    await_has_been_caught_up,
    has_been_caught_up,
    new_has_been_caught_up,
    record_gsm_state,
)
from vibe.cardano.storage.chain_db.args import complete_chain_db_args, default_args
from vibe.core import stm


def _record(hbc: object, state: GsmState) -> None:
    stm.atomically(lambda tx: record_gsm_state(tx, hbc, state))  # type: ignore[arg-type]


def _known(hbc: object) -> bool | None:
    return stm.atomically(lambda tx: has_been_caught_up(tx, hbc))  # type: ignore[arg-type]


def delay_of(hbc: object) -> object:
    """``cdbsDelaySnapshots`` as ``delaySnapshotsOnceCaughtUp hbc`` sets it on complete arguments."""
    args = complete_chain_db_args(
        registry=None,
        top_level_config=None,
        init_ledger=lambda: (None, {}),
        chunk_info=None,
        check_integrity=lambda _blk: True,
        mk_imm_fs=lambda _rel: None,
        mk_vol_fs=lambda _rel: None,
        snapshot_delay_rng=None,
        flavor_args=None,
        def_args=default_args(),
        imm_codec=None,
        vol_codec=None,
        lgr_config=None,  # type: ignore[arg-type]
    )
    assert args.specific.delay_snapshots() is True  # ``cdbsDelaySnapshots = pure True``
    return cdo.delay_snapshots_once_caught_up(hbc)(args).specific.delay_snapshots  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# recordGsmState (GSM.hs:593-597)
# ---------------------------------------------------------------------------


def test_nothing_is_known_until_a_state_is_recorded() -> None:
    hbc = new_has_been_caught_up()
    assert _known(hbc) is None
    _record(hbc, GsmState.PRE_SYNCING)
    assert _known(hbc) is False
    _record(hbc, GsmState.SYNCING)
    assert _known(hbc) is False


def test_once_caught_up_it_stays_caught_up() -> None:
    hbc = new_has_been_caught_up()
    _record(hbc, GsmState.CAUGHT_UP)
    assert _known(hbc) is True
    for state in (GsmState.PRE_SYNCING, GsmState.SYNCING):
        _record(hbc, state)
        assert _known(hbc) is True


def test_await_retries_until_known() -> None:
    hbc = new_has_been_caught_up()
    # One attempt: it retries (waits for a TVar change, at most 1 s) and gives up.
    with pytest.raises(RuntimeError, match="after 1 retries"):
        stm.atomically(lambda tx: await_has_been_caught_up(tx, hbc), max_retries=1)
    _record(hbc, GsmState.PRE_SYNCING)
    assert stm.atomically(lambda tx: await_has_been_caught_up(tx, hbc), max_retries=1) is False


# ---------------------------------------------------------------------------
# delaySnapshotsOnceCaughtUp (Node.hs:896-907)
# ---------------------------------------------------------------------------


def test_the_delay_answers_at_once_after_the_boots_record() -> None:
    """The boot (``initInternalState``, NodeKernel.hs:473-495) records ``PreSyncing``.

    No delay, and no block.
    """
    hbc = new_has_been_caught_up()
    delay = delay_of(hbc)
    _record(hbc, GsmState.PRE_SYNCING)
    started = time.monotonic()
    assert delay() is False  # type: ignore[operator]
    assert time.monotonic() - started < 0.5
    _record(hbc, GsmState.CAUGHT_UP)
    assert delay() is True  # type: ignore[operator]


def test_the_delay_blocks_until_the_first_record() -> None:
    """Before the kernel records a state, ``awaitHasBeenCaughtUp`` retries; the record wakes it."""
    hbc = new_has_been_caught_up()
    delay = delay_of(hbc)
    got: list[bool] = []
    t = threading.Thread(target=lambda: got.append(delay()), daemon=True)  # type: ignore[operator]
    t.start()
    time.sleep(0.2)
    assert t.is_alive() and got == []
    _record(hbc, GsmState.PRE_SYNCING)
    t.join(5)
    assert got == [False]


# ---------------------------------------------------------------------------
# splitGen (Node.hs:661-664)
# ---------------------------------------------------------------------------


def _streams(seed: int) -> list[list[int]]:
    root = random.Random(seed)
    herd, r1 = cdo.split_gen(root)
    peers, r2 = cdo.split_gen(r1)
    keep_alive, r3 = cdo.split_gen(r2)
    ntn, snapshot_delay = cdo.split_gen(r3)
    return [
        [g.getrandbits(64) for _ in range(8)]
        for g in (herd, peers, keep_alive, ntn, snapshot_delay)
    ]


def test_split_gen_is_deterministic() -> None:
    assert _streams(7) == _streams(7)
    assert _streams(7) != _streams(8)


def test_split_gen_gives_independent_streams() -> None:
    """The five generators of ``runWith``'s order draw five different streams."""
    streams = _streams(7)
    flat = [tuple(s) for s in streams]
    assert len(set(flat)) == 5
    # No stream is another one shifted: no shared draws at all.
    draws = [x for s in streams for x in s]
    assert len(set(draws)) == len(draws)


def test_split_gen_left_is_new_and_right_is_the_parent() -> None:
    rng = random.Random(3)
    left, right = cdo.split_gen(rng)
    assert right is rng and left is not rng
    again = random.Random(3)
    assert left.getrandbits(64) == random.Random(again.getrandbits(64)).getrandbits(64)
