"""``TMVar``, ``check`` and ``withTMVar``/``withTMVarAnd`` (vibe.core.stm additions, m7.8.7a).

Expectations from the Haskell definitions:

* ``takeTMVar``/``putTMVar``/``readTMVar``/``isEmptyTMVar`` (stm
  ``Control.Concurrent.STM.TMVar``): take empties, put fills, read leaves the
  value; taking an empty or putting into a full ``TMVar`` retries.
* ``check b = if b then return () else retry`` (stm ``Control.Monad.STM``).
* ``withTMVarAnd`` (ouroboros-consensus
  ``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/STM.hs:236-264``):
  one transaction takes the value and runs the guard; the action's new value
  is put back on ``ExitCaseSuccess``; the original on ``ExitCaseException``.
* ``withTMVar tv f = withTMVarAnd tv (const $ pure ()) (\\a -> const $ f a)`` (STM.hs:229-234).
"""

from __future__ import annotations

import threading
import time

import pytest

from vibe.core.stm import (
    BLOCKING,
    RetryTransaction,
    TMVar,
    TVar,
    atomically,
    check,
    is_empty_tmvar,
    put_tmvar,
    read_tmvar,
    take_tmvar,
    with_tmvar,
    with_tmvar_and,
)


def test_take_put_read() -> None:
    v = TMVar(1)
    assert atomically(lambda tx: read_tmvar(tx, v)) == 1
    assert atomically(lambda tx: is_empty_tmvar(tx, v)) is False
    assert atomically(lambda tx: take_tmvar(tx, v)) == 1
    assert atomically(lambda tx: is_empty_tmvar(tx, v)) is True
    atomically(lambda tx: put_tmvar(tx, v, 2))
    assert atomically(lambda tx: read_tmvar(tx, v)) == 2


def test_empty_tmvar_retries_and_full_put_retries() -> None:
    empty = TMVar()
    with pytest.raises(RetryTransaction):
        take_tmvar(_tx(), empty)
    with pytest.raises(RetryTransaction):
        read_tmvar(_tx(), empty)
    full = TMVar(0)
    with pytest.raises(RetryTransaction):
        put_tmvar(_tx(), full, 1)


def test_none_is_a_value() -> None:
    v = TMVar(None)
    assert atomically(lambda tx: is_empty_tmvar(tx, v)) is False
    assert atomically(lambda tx: take_tmvar(tx, v)) is None


def test_check() -> None:
    check(True)
    with pytest.raises(RetryTransaction):
        check(False)


def test_take_blocks_until_put() -> None:
    v = TMVar()
    got: list[int] = []
    t = threading.Thread(
        target=lambda: got.append(atomically(lambda tx: take_tmvar(tx, v), max_retries=BLOCKING))
    )
    t.start()
    time.sleep(0.05)
    assert got == []
    atomically(lambda tx: put_tmvar(tx, v, 7))
    t.join(5)
    assert got == [7]


def test_with_tmvar_puts_new_value() -> None:
    v = TMVar(1)
    assert with_tmvar(v, lambda a: ("r", a + 1)) == "r"
    assert atomically(lambda tx: read_tmvar(tx, v)) == 2


def test_with_tmvar_restores_original_on_exception() -> None:
    v = TMVar(1)
    with pytest.raises(ValueError):
        with_tmvar(v, lambda a: (_ for _ in ()).throw(ValueError()))
    assert atomically(lambda tx: read_tmvar(tx, v)) == 1


def test_with_tmvar_and_guard_runs_in_the_taking_transaction() -> None:
    v = TMVar(5)
    gate = TVar(False)

    def guard(tx: object, a: int) -> int:
        check(tx.read(gate))  # type: ignore[attr-defined]
        return a * 10

    out: list[int] = []
    t = threading.Thread(
        target=lambda: out.append(with_tmvar_and(v, guard, lambda a, g: (g, a + 1)))
    )
    t.start()
    time.sleep(0.05)
    # The guard retried, so the take was not committed: the TMVar is still full.
    assert atomically(lambda tx: read_tmvar(tx, v)) == 5
    atomically(lambda tx: tx.write(gate, True))
    t.join(5)
    assert out == [50]
    assert atomically(lambda tx: read_tmvar(tx, v)) == 6


def test_readers_block_while_a_writer_holds_it() -> None:
    v = TMVar(0)
    inside = threading.Event()
    release = threading.Event()

    def writer(a: int) -> tuple[None, int]:
        inside.set()
        release.wait(5)
        return None, a + 1

    t = threading.Thread(target=lambda: with_tmvar(v, writer))
    t.start()
    inside.wait(5)
    with pytest.raises(RetryTransaction):
        read_tmvar(_tx(), v)
    release.set()
    t.join(5)
    assert atomically(lambda tx: read_tmvar(tx, v), max_retries=BLOCKING) == 1


def _tx():  # type: ignore[no-untyped-def]
    from vibe.core.stm import Transaction

    return Transaction()
