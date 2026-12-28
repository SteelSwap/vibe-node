"""Store directories on a RAM filesystem, for the store's liveness tests (test helper).

M7.8.16d (VNODE-761). Vibe-only: a test-harness choice with no Haskell counterpart.

The ledger state store opens its sqlite files with ``synchronous=FULL`` and autocommits
each schema statement, so opening a store pays one ``fsync`` per statement (13 for a new
store) and every flush, checkpoint and close pays more. On a disk shared with a loaded
test suite an ``fsync`` took 0.44 s at the median, 0.77 s at p90 and 1.36 s at most (ext4,
the devnet host, 2026-12-27). A test that bounds how long a cancellation, a linked failure
or a lock hand-off takes then measures the disk instead: every stuck frame of the masked-lock
stress runs that timed out was such a sync (a store's open, a flush's ``COMMIT``, a
``close``), none was a held lock.

The split:

* **On a RAM filesystem** (this helper): the tests of liveness, cancellation and lock
  ordering, whose bounds are about threads and locks. A RAM ``fsync`` returns at once, so
  their clocks measure what they test. ``test_state_store_masked_locks``'s stress runs and
  its throw-at-every-point sweep of the maintenance loop, every
  ``test_state_store_cancellation`` and ``test_state_store_driver_review`` test that checks
  a lock is free with a bounded wait (``_bounded``, ``_assert_consistent``,
  ``_assert_free``), and the LedgerDB V2 state machine over the sqlite store.
  ``_bounded`` gives "the next tip flush" 5 s, and a flush ends in a ``COMMIT`` that syncs:
  on the loaded disk the masked-lock sweep failed there 3 times in 8 (the flush returned
  after 5.55, 7.25 and 7.63 s, its thread in the ``COMMIT``, no lock held) and never in 8
  runs on ``/dev/shm``.
* **On the real disk** (``tmp_path``): every test of durability, sync ordering or power
  loss. Their subject is what reaches the disk and in what order, so a RAM filesystem
  would test nothing.

``/dev/shm`` is the RAM filesystem: a tmpfs on Linux, including the CI runners and the
devnet host. Where it is missing (macOS) the helpers fall back to the normal temporary
directory, and the tests run on the real disk as before.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

RAM_ROOT = Path("/dev/shm")


def ram_root() -> Path | None:
    """``/dev/shm`` when it is a directory this process can create files in, else ``None``."""
    if RAM_ROOT.is_dir() and os.access(RAM_ROOT, os.W_OK | os.X_OK):
        return RAM_ROOT
    return None


def make_ram_dir(prefix: str) -> Path:
    """A new empty directory under ``/dev/shm``, or under the temporary directory without it.

    The caller removes it (``shutil.rmtree``): a tmpfs holds its files in memory until then.
    """
    return Path(tempfile.mkdtemp(prefix=prefix, dir=ram_root()))
