"""Orderly shutdown of the run shell's threads and storage.

Covers, in-process (the process-level signal and marker behaviour is in
``test_run_shell.py``):

    - a linked thread's failure ends the shell's wait with
      ``ExceptionInLinkedThread``, after the other threads saw the shutdown
      event and stopped, and after the registry freed the ChainDB's
      ``closeDB`` (allocated before the threads, so freed after them);
    - a thread that ignores the shutdown event is cancelled by the registry;
    - ``ensure_validate_all`` sets Haskell's two policies;
    - ``chain_db.close()`` leaves the legacy storage reopenable.

Haskell reference:
    ``Ouroboros.Consensus.Node.runWith`` (Node.hs:467-547): ``withRegistry``
    around the node; ``ChainDB.Impl.Args.ensureValidateAll`` (Args.hs:162-175).
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import pytest

from vibe.cardano.node.run import NodeThreads, _run_threads_until_exception
from vibe.cardano.storage.chain_db.args import default_args, ensure_validate_all
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry


def _run_on_registry(log: list[str], start: object) -> None:
    """``_run_threads_until_exception`` on a registry holding a stand-in ``closeDB``."""
    first_box: list[BaseException] = []
    with with_registry() as registry:
        # ``openDBInternal`` allocates closeDB in the registry before the node threads.
        registry.allocate(lambda _rid: None, lambda _db: log.append("closeDB"))
        _run_threads_until_exception(registry, start, first_box)  # type: ignore[arg-type]


def test_linked_failure_stops_threads_then_closes_chain_db() -> None:
    log: list[str] = []

    def start(threads: NodeThreads) -> None:
        def idle() -> None:
            threads.shutdown.wait()
            log.append("idle stopped")

        def crash() -> None:
            time.sleep(0.05)
            raise ValueError("boom")

        threads.fork_linked_thread("idle", idle)
        threads.fork_linked_thread("crash", crash)

    started = time.monotonic()
    with pytest.raises(ExceptionInLinkedThread) as info:
        _run_on_registry(log, start)
    assert time.monotonic() - started < 2.0
    assert info.value.label == "crash"
    assert isinstance(info.value.exception, ValueError)
    assert log == ["idle stopped", "closeDB"]


def test_thread_ignoring_shutdown_is_cancelled() -> None:
    log: list[str] = []
    release = threading.Event()

    def start(threads: NodeThreads) -> None:
        def stubborn() -> None:
            while not release.is_set():
                time.sleep(0.01)

        def crash() -> None:
            raise ValueError("boom")

        threads.fork_linked_thread("stubborn", stubborn)
        threads.fork_linked_thread("crash", crash)

    started = time.monotonic()
    try:
        with pytest.raises(ExceptionInLinkedThread):
            _run_on_registry(log, start)
    finally:
        release.set()
    # 1 s orderly grace, then the registry's cancel (at most 1 s more).
    assert time.monotonic() - started < 3.0
    assert log == ["closeDB"]


def test_ensure_validate_all() -> None:
    default = default_args()
    # The stores' defaults: ImmutableDB/Impl.hs:178, VolatileDB/Impl.hs:188.
    assert "validation_policy" not in default.imm_overrides
    assert "validation_policy" not in default.vol_overrides
    imm_default = ImmutableDbArgs.__dataclass_fields__["validation_policy"].default
    vol_default = VolatileDbArgs.__dataclass_fields__["validation_policy"].default
    assert imm_default is ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    assert vol_default is BlockValidationPolicy.NO_VALIDATION
    full = ensure_validate_all(default)
    assert full.imm_overrides["validation_policy"] is ValidationPolicy.VALIDATE_ALL_CHUNKS
    assert full.vol_overrides["validation_policy"] is BlockValidationPolicy.VALIDATE_ALL
    assert ensure_validate_all(full) == full
    assert [p.value for p in ValidationPolicy] == _constructors(
        "ImmutableDB/Impl/Types.hs", "ValidationPolicy"
    )
    assert [p.value for p in BlockValidationPolicy] == _constructors(
        "VolatileDB/Impl/Types.hs", "BlockValidationPolicy"
    )


_STORAGE = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus"
    / "Ouroboros/Consensus/Storage"
)


def _constructors(path: str, data: str) -> list[str]:
    """The constructors of a plain enumeration ``data`` in a vendored module."""
    src = (_STORAGE / path).read_text()
    m = re.search(rf"^data {data}\n(.*?)^  deriving", src, re.M | re.S)
    assert m, data
    body = re.sub(r"--.*", "", m.group(1))
    return re.findall(r"^\s*[=|]\s*(\w+)", body, re.M)
