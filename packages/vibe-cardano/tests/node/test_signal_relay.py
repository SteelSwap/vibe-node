"""``SIGTERM``/``SIGINT`` reach the main thread as a ``throwTo`` from a relay thread (M7.7.12f core-B).

Haskell: cardano-node's ``installSigTermHandler`` runs ``throwSigTerm``,
which does ``throwTo`` to the main thread (``CatchOnce``;
vendor/cardano-node/cardano-node/src/Cardano/Node/Handlers/TopLevel.hs:101-121),
and GHC runs a signal handler as a thread of its own (``SIGINT``: GHC's
``install_interrupt_handler`` throws ``UserInterrupt`` to the main thread).
``throwTo`` to a masked thread waits until it unmasks (GHC base ``mask``), so
a signal can never cut a ``withMVar``, a ``bracket`` or an STM commit in half.

CPython runs a Python signal handler in the main thread at any eval-breaker
point, and an exception it raises bypassed every mask of
``vibe.core.resource_registry``: the survey (row 2) measured the STM commit
lock left held after 44 and 50 of 300 ``SIGTERM`` s, a ``MaskedLock`` after 37
and 42, its masked section after 57 and 58, and the main thread left masked
for good 32 to 45 times. Pattern P3: a seeded loop in a subprocess delivers a
``SIGTERM`` 0 to 2 ms into a tight loop of each primitive and checks the lock
and the mask depth afterwards. Before the fix this leaked; with the relay the
handler never raises, so the test cannot fail by chance.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

pytestmark = pytest.mark.unit

_SEED = 20261230
_TRIALS = 60


def _run(script: str, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )


_P3 = """
import json, os, random, signal, sys, threading, time
sys.setswitchinterval(0.0005)
import vibe.core.resource_registry as rr
from vibe.core import stm
from vibe.core.stm import TVar, atomically
from vibe.cardano.node import run as node_run

rng = random.Random({seed})
main = threading.get_ident()
tv = TVar(0)
ml = rr.MaskedLock()

def inc(tx):
    tx.write(tv, tx.read(tv) + 1)

def p_atomically():
    atomically(inc)

def p_with():
    with ml:
        pass

def p_masked():
    with ml.masked():
        pass

def stuck(*locks):
    # Held for good, not just for a moment by the relay's own throw: a lock
    # that cannot be taken within the bound (P1 step 6). Taken, it is given back.
    for lock in locks:
        if not lock.acquire(timeout=0.2):
            lock.release()  # leaked by this (main) thread: free it for the next trial
            return True
        lock.release()
    return False

def stm_held():
    return stuck(stm._commit_lock, tv._lock)

def ml_held():
    return stuck(ml._lock)

def kill_after(go, delay):
    go.wait()  # set inside the trial's try: the signal cannot land before the loop
    time.sleep(delay)
    os.kill(os.getpid(), signal.SIGTERM)

with rr.with_registry():
    pass  # the node's first registry installs the main thread's wake-up
out = {{}}
for name, fn, held in (("atomically", p_atomically, stm_held),
                       ("MaskedLock_with", p_with, ml_held),
                       ("MaskedLock_masked", p_masked, ml_held)):
    lock_leaks = depth_leaks = 0
    for _ in range({trials}):
        node_run._SHUTDOWN_MASK.masked = False
        node_run.install_sig_term_handler()
        go = threading.Event()
        threading.Thread(target=kill_after, args=(go, rng.uniform(0.0, 0.002)), daemon=True).start()
        try:
            go.set()
            while True:
                fn()
        except SystemExit as exc:
            assert exc.code == 0, exc
        if held():
            lock_leaks += 1
        if rr._mask_depth.pop(main, None):
            depth_leaks += 1
    out[name] = [lock_leaks, depth_leaks]
print(json.dumps(out), flush=True)
os._exit(0)
"""


def test_sigterm_never_leaves_a_lock_held_or_the_main_thread_masked() -> None:
    """P3 (seeded): ``SIGTERM`` into tight ``atomically``/``MaskedLock`` loops on the main thread.

    Haskell: ``throwSigTerm`` is a ``throwTo`` (TopLevel.hs:101-105), which
    waits while the main thread is masked (``withMVar``, ``bracket``, STM).
    Before the fix the survey leaked 37 to 58 of 300 per primitive; this
    run's leaks are not asserted against a rate, only against zero.
    """
    proc = _run(_P3.format(seed=_SEED, trials=_TRIALS))
    assert proc.returncode == 0, proc.stderr[-4000:]
    lines = proc.stdout.strip().splitlines()
    # A SIGTERM raised outside the loop's handler ends the child early (exit 0, no report).
    assert lines, f"the child ended before its report: {proc.stderr[-4000:]!r}"
    leaks = json.loads(lines[-1])
    assert leaks == {name: [0, 0] for name in leaks}, leaks


_MASKED = """
import os, signal, sys, threading, time
import vibe.core.resource_registry as rr
from vibe.cardano.node import run as node_run

with rr.with_registry():
    pass
node_run.install_sig_term_handler()
inside = "none"
try:
    with rr.masked():
        os.kill(os.getpid(), signal.SIGTERM)
        deadline = time.monotonic() + 0.3
        while time.monotonic() < deadline:
            time.sleep(0.01)
        inside = "survived"
except SystemExit as exc:
    print(inside, exc.code, signal.getsignal(signal.SIGTERM) is signal.SIG_DFL, flush=True)
    os._exit(0)
print(inside, "no-exit", flush=True)
os._exit(0)
"""


def test_sigterm_waits_for_the_main_threads_mask_then_ends_it() -> None:
    """A ``SIGTERM`` while the main thread is masked arrives when the mask ends (``throwTo``/``mask``).

    Haskell: TopLevel.hs:101-121 throws ``ExitSuccess`` with ``throwTo``;
    a masked main thread gets it as it unmasks. The handler is ``CatchOnce``:
    after the first ``SIGTERM`` the default action is back.
    """
    proc = _run(_MASKED)
    assert proc.returncode == 0, proc.stderr[-4000:]
    assert proc.stdout.split() == ["survived", "0", "True"], (proc.stdout, proc.stderr[-2000:])


_SIGINT = """
import os, signal, sys, threading, time
import vibe.core.resource_registry as rr
from vibe.cardano.node import run as node_run

with rr.with_registry():
    pass
node_run._install_sig_int_handler()
try:
    with rr.masked():
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(0.2)
        print("masked-section-finished", flush=True)
except KeyboardInterrupt:
    print("KeyboardInterrupt", flush=True)
# The node is ending now: a second SIGINT is dropped and the default action restored.
os.kill(os.getpid(), signal.SIGINT)
time.sleep(0.2)
print("second", signal.getsignal(signal.SIGINT) is signal.SIG_DFL, flush=True)
os._exit(0)
"""


def test_sigint_is_a_throw_to_main_and_a_second_one_restores_the_default() -> None:
    """``SIGINT`` is ``UserInterrupt`` thrown to main (GHC ``install_interrupt_handler``), masked-safe.

    The second-signal behaviour of ``_ShutdownMask`` is kept: once the node
    is ending, a ``SIGINT`` is logged and dropped, and the default action
    is restored so that a third one kills the process.
    """
    proc = _run(_SIGINT)
    assert proc.returncode == 0, proc.stderr[-4000:]
    assert proc.stdout.split() == [
        "masked-section-finished",
        "KeyboardInterrupt",
        "second",
        "True",
    ], (proc.stdout, proc.stderr[-2000:])
