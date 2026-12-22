"""``legacy_cbor.dumps`` encodes preview's 16,053-level metadata from an 8 MB thread stack.

cbor2 6's encoder (Rust) recurses on the C stack, and CPython 3.14 raises
``RecursionError`` ("Stack overflow (used 8172 kB)") near the end of the thread's
stack: about 8,000 to 10,000 levels on 8 MB, the Linux default for the main thread
and for new threads. Preview carries tx metadata 16,053 levels deep, which ``main``'s
pure-Python cbor2pure encoded under the deployment shim's recursion limit, so
re-encoding it (``ledger/alonzo.py`` ``_validate_metadata_hash``, the
``serialization/transaction.py`` tx-hash fallbacks) must not fail. Two layers:

* the node starts its threads with ``NODE_THREAD_STACK_SIZE`` (``run_node`` calls
  ``configure_thread_stack_size``), so they encode it on the first attempt;
* any other thread (an 8 MB one here) overflows, and ``dumps`` retries on a thread
  with a ``DEEP_ENCODE_STACK_SIZE`` stack. cbor2 6 reports some of the overflows on
  the way as unraisable ("Exception ignored"), hence the ``unraisable`` fixture on
  those tests; see ``legacy_cbor``'s comment on the stack sizes.
"""

from __future__ import annotations

import hashlib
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


@UNRAISABLE
def test_cbor2_alone_overflows_an_8mb_stack() -> None:
    # The baseline this module works around: the plain encoder fails well before 16,053.
    import cbor2

    value, _ = _nested_metadata(PREVIEW_DEPTH)
    with pytest.raises(RecursionError):
        _on_thread(lambda: cbor2.dumps(value))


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
