"""A LedgerDB backend for tests that folds every anchor into a ``TableBackend`` and checks it.

The LedgerDB tests run on the in-memory backend
(:mod:`vibe.cardano.storage.ledger_db.v2.in_memory`, Haskell's V2InMemory),
and check the store seam by running a store *under* it (the layered handle
that reads through the seam, :mod:`vibe.cardano.storage.ledger_db.v2.sqlite_handle`,
has its own checks against the in-memory backend in the conformance kit): :class:`MirrorResources` is the in-memory backend whose
``compact_to`` also folds the anchor's version into a
:class:`~vibe.cardano.storage.ledger_db.v2.backend.TableBackend` (the
sqlite UTxO backend or the reference store), the compactor's way (§3.5):
pin the committed base, then ``try_commit`` the overlay between it and the
anchor; while the store is busy the fold is skipped and the next one
catches up. After every fold the store's newest version must be the
anchor's tables exactly, and every base pinned by an earlier fold must
still read the version it was committed as. The LedgerDB's own answers
come from the in-memory handles, so the LedgerDB tests check them against
their models as before.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart (test backend).
"""

from __future__ import annotations

import collections
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.network.block import Origin
from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import GenLabel, PinnedBase, TableBackend, TableBase
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryResources
from vibe.cardano.testing.ledger_db_test_block import Token

__all__ = ["MirrorArgs", "MirrorResources", "StoreMirror", "token_key"]


def token_key(t: Token) -> bytes:
    """A TestBlock token as a key whose byte order is ``Token``'s (Origin first, then slot, hash)."""
    p = t.point
    if isinstance(p, Origin):
        return b"\x00"
    return b"\x01" + p.slot.to_bytes(8, "big") + p.hash


@contextmanager
def _held_busy(backend: Any) -> Iterator[None]:
    """Hold ``backend.busy()`` on another thread (4.4c's SNAP) while the block runs."""
    entered, leave = threading.Event(), threading.Event()

    def hold() -> None:
        with backend.busy():
            entered.set()
            leave.wait()

    t = threading.Thread(target=hold, name="mirror-busy", daemon=True)
    t.start()
    entered.wait()
    try:
        yield
    finally:
        leave.set()
        t.join()


class StoreMirror:
    """vibe-only: folds LedgerDB anchors into a ``TableBackend`` and checks every committed and pinned version.

    ``open_backend`` makes a backend on a new, empty store (called once per
    LedgerDB open: an open without a snapshot replays from genesis, so the
    store is rebuilt, as handle-style note §11 does on a label mismatch).
    ``busy_every``: every that-many-th fold runs while the store is held
    busy, so ``try_commit`` skips it. ``keep_pins``: how many superseded
    bases stay pinned and re-read after each fold.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Backend`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:36-86), no counterpart (test backend).
    """

    def __init__(
        self,
        open_backend: Callable[[], TableBackend],
        *,
        encode_key: Callable[[Any], bytes] = token_key,
        encode_value: Callable[[Any], bytes] = lambda _v: b"",
        table: str = "utxo",
        busy_every: int = 0,
        keep_pins: int = 3,
    ) -> None:
        self._open_backend = open_backend
        self._ek = encode_key
        self._ev = encode_value
        self.table = table
        self.busy_every = busy_every
        self.keep_pins = keep_pins
        self.backend: TableBackend | None = None
        self.base: TableBase | None = None
        self.model: dict[bytes, bytes] = {}
        self._point: Any = None
        self._pins: collections.deque[tuple[PinnedBase, dict[bytes, bytes]]] = collections.deque()
        self.folds = 0
        self.commits = 0
        self.skipped = 0
        self.checks = 0

    def _encode(self, values: Mapping[Any, Any]) -> dict[bytes, bytes]:
        return {self._ek(k): self._ev(v) for k, v in values.items()}

    def _label(self, point: Any, gen: int) -> GenLabel:
        if isinstance(point, Origin):
            return GenLabel(-1, b"", gen)
        return GenLabel(point.slot, point.hash, gen)

    def genesis(self, state: Any, values: Mapping[Any, Any]) -> None:
        """A new store holding the genesis tables (``createAndPopulateStateRefFromGenesis``)."""
        self.release()
        self.backend = self._open_backend()
        self.model = self._encode(values)
        self._point = getattr(state, "last_applied_point", None)
        label = self._label(self._point, 0)
        entries = [(self.table, k, v) for k, v in sorted(self.model.items())]
        self.base = self.backend.create_and_populate_from_genesis(None, entries, label)
        self.check()

    def fold(self, anchor: StateRef[Any]) -> None:
        """The compactor's generation change (§3.5): pin the base, ``try_commit`` the anchor, check."""
        if self.backend is None or self.base is None or anchor.tables is None:
            return
        point = getattr(anchor.state, "last_applied_point", None)
        if point == self._point:
            return  # the anchor has not moved: nothing to fold
        self.folds += 1
        tables = self._encode(dict(anchor.tables.read_all(anchor.state)))
        ch: dict[bytes, bytes | None] = {k: None for k in self.model if k not in tables}
        ch.update({k: v for k, v in tables.items() if self.model.get(k) != v})
        overlay = [(self.table, k, v) for k, v in sorted(ch.items())]
        label = self._label(point, self.base.gen_label.gen_no + 1)
        pin = self.backend.pin(self.base)  # §3.5 step 2.1: the base the commit supersedes
        busy = bool(self.busy_every) and self.folds % self.busy_every == 0
        with _held_busy(self.backend) if busy else nullcontext():
            new = self.backend.try_commit(self.base, anchor, overlay, label)
        if new is None:
            assert busy, "try_commit skipped a fold on an idle store"
            pin.close()
            self.skipped += 1
            return
        assert not busy, "try_commit folded while the store was busy"
        self.commits += 1
        self._pins.append((pin, self.model))
        while len(self._pins) > self.keep_pins:
            self._pins.popleft()[0].close()
        self.base, self.model, self._point = new, tables, point
        self.check()

    def check(self) -> None:
        """The newest version is the folded anchor's tables; each kept pin reads its own version."""
        assert self.base is not None
        self.checks += 1
        for base, want in ((self.base, self.model), *self._pins):
            got = {k: v for batch in base.iter_all(self.table) for k, v in batch}
            assert got == want, f"the store at {base.gen_label} is not the version it committed"
            probe = sorted(want)[:5] + [b"\xff" * 4]
            assert base.get_many(self.table, probe) == {k: want[k] for k in probe if k in want}
            assert base.rows.get(self.table, 0) == len(want)

    def release(self) -> None:
        """Close every pin and the backend (a LedgerDB close)."""
        while self._pins:
            self._pins.popleft()[0].close()
        close = getattr(self.backend, "close", None)
        if close is not None:
            close()
        self.backend, self.base = None, None


class MirrorResources(InMemoryResources):
    """vibe-only: the in-memory backend whose genesis and ``compact_to`` also drive a :class:`StoreMirror`.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Resources`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:41-43), the InMemory instance with a store under it.
    """

    def __init__(
        self,
        tracer: Callable[[Any], None],
        decode: Callable[[Any, Any], Any] | None,
        mirror: StoreMirror,
    ) -> None:
        super().__init__(tracer, decode)
        self.mirror = mirror

    def create_and_populate_state_ref_from_genesis[L](
        self, state: L, values: Mapping[Any, Any]
    ) -> StateRef[L]:
        ref = super().create_and_populate_state_ref_from_genesis(state, values)
        self.mirror.genesis(state, values)
        return ref

    def compact_to(self, anchor: StateRef[Any]) -> None:
        super().compact_to(anchor)
        self.mirror.fold(anchor)

    def release_resources(self) -> None:
        super().release_resources()
        self.mirror.release()


@dataclass(frozen=True, slots=True)
class MirrorArgs:
    """vibe-only: backend arguments that make :class:`MirrorResources` over ``mirror``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Backend.Args`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Backend.hs:38-39), the InMemory instance with a store under it.
    """

    mirror: StoreMirror
    decode: Callable[[Any, Any], Any] | None = None

    def mk_resources(
        self, tracer: Callable[[Any], None], ledger_dir: Path | None
    ) -> MirrorResources:
        return MirrorResources(tracer, self.decode, self.mirror)
