"""``legacy_cbor.dumps`` encodes preview's 16,053-level metadata from an 8 MB thread stack.

cbor2 6's encoder (Rust) recurses on the C stack, and CPython 3.14 raises
``RecursionError`` ("Stack overflow (used 8172 kB)") near the end of the thread's
stack: on 8 MB, the Linux default for the main thread and for new threads, about
7,000 to 10,000 levels in the arm64 builds measured (the x86_64 CI build happens to
fit 16,053). Preview carries tx metadata 16,053 levels deep, which ``main``'s
pure-Python cbor2pure encoded under the deployment shim's recursion limit, so
re-encoding it (``ledger/alonzo.py`` ``_validate_metadata_hash``, the
``serialization/transaction.py`` tx-hash fallbacks) must not fail. Two layers:

* the node starts its threads with ``NODE_THREAD_STACK_SIZE`` (``run_node`` calls
  ``configure_thread_stack_size``), so they encode it on the first attempt;
* on any other thread (an 8 MB one here) an overflow is retried on a thread with a
  ``DEEP_ENCODE_STACK_SIZE`` stack. Where a thread's stack runs out depends on the
  build, so the retry is also checked by forcing it, and a block-sized (90,112
  level) item is encoded from an 8 MB thread in a subprocess. cbor2 6 reports some
  overflows on the way as unraisable ("Exception ignored"), hence the
  ``unraisable`` fixture; see ``legacy_cbor``'s comment on the stack sizes.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.serialization import legacy_cbor

pytestmark = pytest.mark.unit

PREVIEW_DEPTH = 16_053
EIGHT_MB = 8 * 1024 * 1024


def _on_thread(fn: Callable[[], Any], stack_size: int = EIGHT_MB) -> Any:
    result: list[Any] = []
    error: list[BaseException] = []

    def run() -> None:
        try:
            result.append(fn())
        except BaseException as exc:
            error.append(exc)

    previous = threading.stack_size(stack_size)
    try:
        worker = threading.Thread(target=run)
        worker.start()
    finally:
        threading.stack_size(previous)
    worker.join()
    if error:
        raise error[0]
    return result[0]


def _nested_metadata(depth: int) -> tuple[Any, bytes]:
    """Metadata nested ``depth`` levels (alternating maps and lists) and its encoding."""
    value: Any = 0
    for level in range(depth):
        value = {1: value} if level % 2 else [value]
    head = b"".join(b"\xa1\x01" if level % 2 else b"\x81" for level in reversed(range(depth)))
    return value, head + b"\x00"


@pytest.fixture
def unraisable(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Collect the overflows cbor2 6 reports as unraisable (its repr overflows too)."""
    seen: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", lambda u: seen.append(u.exc_type))
    return seen


UNRAISABLE = pytest.mark.usefixtures("unraisable")


def test_an_overflow_is_retried_on_a_deep_stack_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    # Where the caller's stack runs out depends on the platform's frame sizes, so
    # the retry itself is checked by forcing the first attempt to overflow.
    real = legacy_cbor._dumps
    threads: list[str] = []

    def overflow_once(obj: Any, canonical: bool) -> bytes:
        threads.append(threading.current_thread().name)
        if len(threads) == 1:
            raise RecursionError("Stack overflow (simulated)")
        return real(obj, canonical)

    monkeypatch.setattr(legacy_cbor, "_dumps", overflow_once)
    previous = threading.stack_size()
    assert legacy_cbor.dumps([1, [2]]) == bytes.fromhex("82018102")
    assert threads == [threading.current_thread().name, "legacy-cbor-deep-encode"]
    assert threading.stack_size() == previous  # the process-wide setting is restored


_BLOCK_DEPTH_PROBE = r"""
import sys, threading
from vibe.cardano.serialization import legacy_cbor
sys.unraisablehook = lambda u: None  # cbor2 6 reports overflows on the way down
depth = 90_112  # a block body is at most 90,112 bytes
value = 0
for level in range(depth):
    value = {1: value} if level % 2 else [value]
want = b"".join(b"\xa1\x01" if level % 2 else b"\x81" for level in reversed(range(depth))) + b"\x00"
out = []
threading.stack_size(8 * 1024 * 1024)
t = threading.Thread(target=lambda: out.append(legacy_cbor.dumps(value)))
t.start()
t.join()
print("ok" if out == [want] else "wrong")
"""


def test_block_sized_nesting_encodes_from_an_8mb_thread() -> None:
    # The deepest item a block body can hold. In a subprocess: if cbor2 6 ever
    # aborted the interpreter on the way down, the test fails instead of the run.
    out = subprocess.run(
        [sys.executable, "-c", _BLOCK_DEPTH_PROBE], capture_output=True, text=True, timeout=120
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip() == "ok"


@UNRAISABLE
@pytest.mark.parametrize("canonical", [False, True])
def test_preview_depth_encodes_on_an_8mb_stack(canonical: bool) -> None:
    value, want = _nested_metadata(PREVIEW_DEPTH)
    assert _on_thread(lambda: legacy_cbor.dumps(value, canonical=canonical)) == want


@UNRAISABLE
def test_metadata_hash_check_on_an_8mb_stack() -> None:
    from vibe.cardano.ledger.alonzo import _validate_metadata_hash

    value, want = _nested_metadata(PREVIEW_DEPTH)
    body = SimpleNamespace(auxiliary_data_hash=hashlib.blake2b(want, digest_size=32).digest())
    witnesses = SimpleNamespace(auxiliary_data=value)
    assert _on_thread(lambda: _validate_metadata_hash(body, witnesses)) == []


@UNRAISABLE
def test_deep_encode_still_reports_encode_errors() -> None:
    value: Any = object()
    for _ in range(PREVIEW_DEPTH):
        value = [value]
    with pytest.raises(TypeError):
        _on_thread(lambda: legacy_cbor.dumps(value))


def test_node_threads_encode_it_without_the_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_retry(obj: Any, canonical: bool) -> bytes:
        raise AssertionError("the node thread's own stack should have been enough")

    monkeypatch.setattr(legacy_cbor, "_dumps_on_deep_stack", no_retry)
    value, want = _nested_metadata(PREVIEW_DEPTH)
    for canonical in (False, True):
        got = _on_thread(
            lambda: legacy_cbor.dumps(value, canonical=canonical),
            stack_size=legacy_cbor.NODE_THREAD_STACK_SIZE,
        )
        assert got == want


def test_configure_thread_stack_size_sets_the_node_stack() -> None:
    previous = threading.stack_size()
    try:
        legacy_cbor.configure_thread_stack_size()
        assert threading.stack_size() == legacy_cbor.NODE_THREAD_STACK_SIZE
    finally:
        threading.stack_size(previous)


def test_run_node_sizes_thread_stacks_before_anything_else() -> None:
    import inspect

    from vibe.cardano.node.run import run_node

    src = inspect.getsource(run_node)
    assert src.index("configure_thread_stack_size()") < src.index("_preimport_modules()")
