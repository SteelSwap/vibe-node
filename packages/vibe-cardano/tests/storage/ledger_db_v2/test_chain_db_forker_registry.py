"""``allocInRegistryReadOnlyForkerAtPoint`` through the ChainDB fake over a V2 LedgerDB.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Query.getReadOnlyForkerAtPoint``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Query.hs:337-345):
the forker is allocated in the caller's registry, and on ``Left err`` the key
is released at once (``void (release rk)``), so an error never leaves a
registry entry behind (handle-style note §1.1). A forker that opened is
closed when the registry closes.
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.storage.ledger_db.api import (
    PointNotOnChain,
    PointTooOld,
    SpecificPoint,
    ValidateSuccessful,
    VolatileTip,
)
from vibe.cardano.testing.fakes.chain_db import FakeChainDB
from vibe.cardano.testing.ledger_db_test_block import gen_blocks
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db
from vibe.core.resource_registry import ResourceKey, with_registry


class SpyRegistry:
    """A real registry that records the keys released early."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.allocated: list[ResourceKey] = []
        self.released: list[ResourceKey] = []

    def allocate(self, alloc, free):
        key, value = self.inner.allocate(alloc, free)
        self.allocated.append(key)
        return key, value

    def release(self, key: ResourceKey) -> None:
        self.released.append(key)
        self.inner.release(key)


def _chain_db():
    chain = gen_blocks(8, ORIGIN)
    db = open_ledger_db(3)
    assert isinstance(db.validate(0, chain), ValidateSuccessful)
    return FakeChainDB([], codec=None, ledger_db=db.ldb), db, chain


def test_errors_release_the_registry_key_at_once():
    """``PointNotOnChain`` and ``PointTooOld`` are returned and their keys released."""
    cdb, db, chain = _chain_db()
    before = db.handle_balance()
    with with_registry() as reg:
        spy = SpyRegistry(reg)
        unknown = SpecificPoint(Point(chain[6].slot, b"\x07" * 8))
        too_old = SpecificPoint(chain[1].point())
        assert cdb.alloc_in_registry_read_only_forker_at_point(unknown, spy) == PointNotOnChain()
        assert cdb.alloc_in_registry_read_only_forker_at_point(too_old, spy) == PointTooOld(None)
        assert spy.released == spy.allocated and len(spy.allocated) == 2
    assert db.handle_balance() == before


def test_opened_forker_is_owned_by_the_registry():
    """A forker that opened keeps its key and is closed when the registry closes."""
    cdb, db, chain = _chain_db()
    before = db.handle_balance()
    with with_registry() as reg:
        spy = SpyRegistry(reg)
        key, frk = cdb.alloc_in_registry_read_only_forker_at_point(VolatileTip(), spy)
        assert spy.allocated == [key] and spy.released == []
        assert frk.roforker_get_ledger_state().last_applied_point == chain[-1].point()
        assert db.handle_balance() == before + 1
    assert db.handle_balance() == before
