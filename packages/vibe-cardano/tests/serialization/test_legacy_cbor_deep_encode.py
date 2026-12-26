"""How deep ``legacy_cbor.dumps`` encodes, and on which thread stacks.

The cbor2 fork's encoder (6.1.5.post5, fork PR #3) is iterative: definite arrays,
maps and tags nest up to its ``max_depth`` (100,000) on any thread, so preview's
16,053-level tx metadata (which ``main``'s pure-Python cbor2pure encoded under the
deployment shim's recursion limit) and a block-sized (90,112-level) item encode
from an 8 MB stack, the Linux default for the main thread and for new threads,
without the retry.

``legacy_cbor``'s own encoders for the ``Indefinite*`` types are Python hooks that
call back into the encoder, so a chain of indefinite containers still recurses on
the C stack. Plutus Data is such a chain: ``PlutusCore.Data.encodeData``
(plutus-core ``PlutusCore/Data.hs``:149) writes ``Constr 0 ds`` as tag 121 around
``ds``, and a non-empty field list is written indefinite (plutus-core
``test/CBOR/DataStability.hs``), so ``Constr 0 [Constr 0 [... I 0]]`` is
``d8 79 9f`` per level, then ``00``, then one ``ff`` per level.

Why the node still needs that (m7.1.14a): the live paths that re-encode decoded
peer and disk data, chiefly ``serialization/transaction.py``'s ``_tx_hash`` over
every tx body ``decode_block_body_from_array`` decodes (``node/peer_manager.py``,
``sync/replay.py``) and the header re-encodes (``serialization/block.py``,
``sync/replay.py``, ``sync/mithril.py``, ``storage/chaindb.py``), decode whatever
arrived with no schema check first. A body that chains indefinite containers is
bounded only by its size, and reaches ``dumps`` before anything could refuse it.
No live path re-encodes Plutus Data any more (``compute_script_integrity_hash``
has no importer; ``_validate_metadata_hash`` is reached only from the legacy
validators), so the Plutus chains below stand for the deepest valid indefinite
shape, and the plain indefinite-array chains for the malformed ones. Those chains
are what the node's ``NODE_THREAD_STACK_SIZE`` threads and the
``DEEP_ENCODE_STACK_SIZE`` retry are for. They run in a subprocess at the
deployment shim's recursion limit (100,000; at the default of 1,000 such a chain
stops near 990 levels on any stack).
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
BLOCK_BODY_MAX = 90_112  # bytes; every nesting level takes at least one
ENCODE_MAX_DEPTH = 100_000  # the fork encoder's default max_depth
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
def no_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail if ``dumps`` falls back to the deep-stack thread."""

    def refuse(obj: Any) -> bytes:
        raise AssertionError("definite nesting should not need the deep-stack retry")

    monkeypatch.setattr(legacy_cbor, "_dumps_on_deep_stack", refuse)


NO_RETRY = pytest.mark.usefixtures("no_retry")


@NO_RETRY
def test_preview_depth_encodes_on_an_8mb_stack() -> None:
    value, want = _nested_metadata(PREVIEW_DEPTH)
    assert _on_thread(lambda: legacy_cbor.dumps(value)) == want


@NO_RETRY
def test_preview_depth_encodes_on_the_calling_thread() -> None:
    value, want = _nested_metadata(PREVIEW_DEPTH)
    assert legacy_cbor.dumps(value) == want


@NO_RETRY
def test_metadata_hash_check_on_an_8mb_stack() -> None:
    from vibe.cardano.ledger.alonzo import _validate_metadata_hash

    value, want = _nested_metadata(PREVIEW_DEPTH)
    body = SimpleNamespace(auxiliary_data_hash=hashlib.blake2b(want, digest_size=32).digest())
    witnesses = SimpleNamespace(auxiliary_data=value)
    assert _on_thread(lambda: _validate_metadata_hash(body, witnesses)) == []


@NO_RETRY
def test_block_sized_nesting_encodes_from_an_8mb_thread() -> None:
    value, want = _nested_metadata(BLOCK_BODY_MAX)
    assert _on_thread(lambda: legacy_cbor.dumps(value)) == want


@NO_RETRY
def test_the_encoder_stops_at_its_max_depth() -> None:
    # The fork encoder's default max_depth: deeper than any valid item (a block body
    # is at most 90,112 bytes), refused cleanly, as a ValueError like 5.8's errors.
    value, want = _nested_metadata(ENCODE_MAX_DEPTH)
    assert _on_thread(lambda: legacy_cbor.dumps(value)) == want
    with pytest.raises(legacy_cbor.CBOREncodeValueError, match=r"nesting depth \(100000\)") as e:
        _on_thread(lambda: legacy_cbor.dumps([value]))
    assert isinstance(e.value, ValueError)


@NO_RETRY
def test_deep_encode_still_reports_encode_errors() -> None:
    value: Any = object()
    for _ in range(PREVIEW_DEPTH):
        value = [value]
    with pytest.raises(TypeError):
        _on_thread(lambda: legacy_cbor.dumps(value))


def test_an_overflow_is_retried_on_a_deep_stack_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    # Where the caller's stack runs out depends on the build's frame sizes, so the
    # retry itself is checked by forcing the first attempt to overflow.
    real = legacy_cbor._dumps
    threads: list[str] = []

    def overflow_once(obj: Any) -> bytes:
        threads.append(threading.current_thread().name)
        if len(threads) == 1:
            raise RecursionError("Stack overflow (simulated)")
        return real(obj)

    monkeypatch.setattr(legacy_cbor, "_dumps", overflow_once)
    previous = threading.stack_size()
    assert legacy_cbor.dumps([1, [2]]) == bytes.fromhex("82018102")
    assert threads == [threading.current_thread().name, "legacy-cbor-deep-encode"]
    assert threading.stack_size() == previous  # the process-wide setting is restored


# Indefinite chains, in a subprocess at the deployment shim's recursion limit.
# A transaction is at most 16,384 bytes: about 4,000 nested constructors (four
# bytes each) or 8,192 indefinite arrays (two bytes each). A block body holds at
# most 45,056 indefinite arrays.
_INDEFINITE_PROBE = r"""
import sys, threading
from vibe.cardano.serialization import legacy_cbor
sys.setrecursionlimit(100_000)  # infra/preview-deploy/shim/sitecustomize.py

def constructors(n):  # Constr 0 [Constr 0 [... I 0]], as encodeData writes it
    return b"\xd8\x79\x9f" * n + b"\x00" + b"\xff" * n

def arrays(n):
    return b"\x9f" * n + b"\x00" + b"\xff" * n

retries = []
real_retry = legacy_cbor._dumps_on_deep_stack
def counting_retry(obj):
    retries.append(1)
    return real_retry(obj)
legacy_cbor._dumps_on_deep_stack = counting_retry

def check(wire, stack, retry_allowed):
    out = []
    def run():
        try:
            out.append(legacy_cbor.dumps(legacy_cbor.loads(wire)) == wire)
        except BaseException as exc:
            out.append(repr(exc)[:200])
    before = len(retries)
    threading.stack_size(stack)
    t = threading.Thread(target=run)
    t.start()
    t.join()
    if out != [True]:
        return f"failed: {out}"
    if not retry_allowed and len(retries) != before:
        return "needed the retry"
    return "ok"

node = legacy_cbor.NODE_THREAD_STACK_SIZE
print(check(constructors(4_096), node, retry_allowed=False))
print(check(arrays(8_192), node, retry_allowed=False))
print(check(constructors(4_096), 8 * 1024 * 1024, retry_allowed=True))
print(check(arrays(45_056), 8 * 1024 * 1024, retry_allowed=True))
"""


def test_indefinite_chains_encode_on_node_threads_and_through_the_retry() -> None:
    out = subprocess.run(
        [sys.executable, "-c", _INDEFINITE_PROBE], capture_output=True, text=True, timeout=300
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.split() == ["ok"] * 4, out.stdout + out.stderr[-2000:]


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
