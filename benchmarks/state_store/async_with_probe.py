"""How often an asynchronous exception leaves a ``with lock:`` lock held (PR #208 follow-up 5).

``vibe.core.resource_registry`` cancels a thread by throwing ``AsyncCancelled`` into it with
``PyThreadState_SetAsyncExc``. CPython raises it at the thread's next eval-breaker check,
which includes the return of the ``__enter__`` call of a ``with`` statement, before the
statement's handler covers the body; nothing then releases the lock. This probe runs a
thread in a tight ``with lock: pass`` loop, throws an exception into it after a random
delay (0-2 ms), and counts the trials whose lock is still held after the thread ended.

Benchmark-only (not in CI). Results record only the Python version and implementation::

    .venv/bin/python benchmarks/state_store/async_with_probe.py --trials 1000
"""

from __future__ import annotations

import argparse
import ctypes
import json
import platform
import random
import threading
import time


class _Boom(BaseException):
    pass


def _trial(kind: str, rng: random.Random) -> bool:
    lock = threading.RLock() if kind == "RLock" else threading.Lock()
    started = threading.Event()

    def body() -> None:
        started.set()
        try:
            while True:
                with lock:
                    pass
        except _Boom:
            pass

    t = threading.Thread(target=body, daemon=True)
    t.start()
    started.wait()
    time.sleep(rng.random() * 0.002)
    ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(t.ident), ctypes.py_object(_Boom))
    t.join(2)
    if lock.acquire(timeout=0.2):
        lock.release()
        return False
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    out: dict[str, object] = {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "trials": args.trials,
    }
    for kind in ("Lock", "RLock"):
        held = sum(_trial(kind, rng) for _ in range(args.trials))
        out[kind] = {"left_held": held, "share": round(held / args.trials, 4)}
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
