"""Child process of ``test_snapshot_sigkill.py``: a snapshot write killed at one file operation.

Usage::

    python snapshot_sigkill_child.py <source snapshot dir> <ledger dir> <tip slot> <tip hash hex> <k>

It loads the source snapshot with the opaque codec, then writes it again into
``<ledger dir>`` with ``take_snapshot`` and the in-memory ``takeHandleSnapshot``
(V2/InMemory.hs:154-227). The file system counts its mutating operations
(``create_directory_if_missing``, ``h_open``, ``h_put_some``, ``h_close``); at
operation ``k`` the process SIGKILLs itself: before the operation, or, for
``h_put_some``, after writing the first half of the bytes, so a kill can land
in the middle of each file. If the write finishes first it prints ``done``.
"""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.ledger_db import snapshots as sn


class KillingFS:
    """An ``IoHasFS`` that SIGKILLs the process at its ``k``-th mutating operation."""

    def __init__(self, inner: Any, k: int) -> None:
        self._inner = inner
        self._k = k
        self._n = 0

    def _tick(self) -> bool:
        hit = self._n == self._k
        self._n += 1
        return hit

    @staticmethod
    def _die() -> None:
        os.kill(os.getpid(), signal.SIGKILL)

    def create_directory_if_missing(self, parents: bool, path: Any) -> None:
        if self._tick():
            self._die()
        self._inner.create_directory_if_missing(parents, path)

    def h_open(self, path: Any, mode: Any) -> Any:
        if self._tick():
            self._die()
        return self._inner.h_open(path, mode)

    def h_close(self, h: Any) -> None:
        if self._tick():
            self._die()
        self._inner.h_close(h)

    def h_put_some(self, h: Any, data: bytes) -> int:
        if self._tick():
            half = len(data) // 2
            if half:
                self._inner.h_put_some(h, data[:half])
            self._die()
        return self._inner.h_put_some(h, data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def main() -> None:
    src, out, slot, hash_hex, k = sys.argv[1:6]
    tip = RealPoint(int(slot), bytes.fromhex(hash_hex))
    codec = sn.opaque_codec(lambda _st: tip)
    src_dir = Path(src)
    loaded = sn.load_snapshot(
        io_has_fs(MountPoint(str(src_dir.parent))), codec, sn.snapshot_from_path(src_dir.name)
    )
    assert isinstance(loaded, sn.LoadedSnapshot), loaded
    fs = KillingFS(io_has_fs(MountPoint(out)), int(k))
    suffix = sn.snapshot_from_path(src_dir.name).ds_suffix
    sn.take_snapshot(
        fs,  # type: ignore[arg-type]
        codec,
        lambda _e: None,
        suffix,
        loaded.state,
        sn.in_memory_take_handle_snapshot(fs, codec, loaded.tables),  # type: ignore[arg-type]
    )
    os.write(1, b"done\n")


if __name__ == "__main__":
    main()
