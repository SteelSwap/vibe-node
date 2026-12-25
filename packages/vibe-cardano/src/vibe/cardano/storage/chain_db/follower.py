"""ChainDB follower contract: ``Follower`` and ``ChainType``.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Follower`` and ``ChainType``, the "Followers" section (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:951-1026).
A follower tracks the *current* chain from an implicit position and yields
``ChainUpdate`` instructions (``AddBlock`` / ``RollBack``); the chain-sync
servers (N2N and N2C) are its users. Effect mapping as in
:mod:`vibe.cardano.storage.chain_db.api`: every field is ``m a``, so every
method is ``async``.

Contract module: imports only the standard library and other contract modules.
Implementation: :mod:`vibe.cardano.storage.chain_db.follower_impl`
(``Impl/Follower.hs``, plan module 6.5); ``ChainDB.new_follower`` reaches it
once plan module 6.7 opens the ChainDB.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from enum import Enum
from typing import Any, Protocol

from vibe.cardano.network.block import AddBlock

__haskell_api__ = "Ouroboros.Consensus.Storage.ChainDB.API"

# --- Consumed contract types (see ledger_db/api.py for the convention) -------
type Point = Any  # vibe.cardano.network.block.Point (m7.7.0)
type ChainUpdate[A] = Any  # vibe.cardano.network.block.ChainUpdate (m7.7.0)

__all__ = ["ChainType", "Follower", "traverse_follower"]


class ChainType(Enum):
    """Which chain a follower tracks.

    vibe only uses ``SelectedChain``: ``TentativeChain`` (a pipelined header at
    the tip) belongs to block diffusion pipelining, which is NEW (plan §7.2).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ChainType`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:955-961).
    """

    SelectedChain = "SelectedChain"
    TentativeChain = "TentativeChain"


class Follower[A](Protocol):
    """A pull-based, dynamic cursor on the current chain; ``A`` is the block component.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Follower`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:980-1026).
    """

    async def follower_instruction(self) -> ChainUpdate[A] | None:
        """The next chain update, or ``None`` if the follower is at the tip.

        A fork switch gives one ``RollBack`` and then ``AddBlock`` up to the
        new tip. No rollback is given while the position is in the immutable
        part of the chain.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.followerInstruction`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:981-1001).
        """
        ...

    async def follower_instruction_blocking(self) -> ChainUpdate[A]:
        """Like ``follower_instruction``, but wait until there is an update.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.followerInstructionBlocking`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1002-1003).
        """
        ...

    async def follower_forward(self, points: Sequence[Point]) -> Point | None:
        """Move to the first of ``points`` (in preference order) on the current chain.

        Returns ``None`` if no point is on the chain (the follower does not
        move; the chain-sync server answers ``IntersectNotFound``). After a
        move, the next instruction is a ``RollBack`` to the returned point.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.followerForward`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1004-1017).
        """
        ...

    async def follower_close(self) -> None:
        """Close the follower (idempotent); later calls raise ``ClosedFollowerError``.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.followerClose`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1018-1025).
        """
        ...


class _TraversedFollower[A, B]:
    """Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.traverseFollower`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1031-1043)."""

    __slots__ = ("_f", "_flr")

    def __init__(self, f: Callable[[A], Awaitable[B]], flr: Follower[A]) -> None:
        self._f = f
        self._flr = flr

    async def _traverse(self, update: Any) -> Any:
        """``traverse f`` over one ``ChainUpdate``: only ``AddBlock`` carries a component."""
        if isinstance(update, AddBlock):
            return AddBlock(await self._f(update.block))
        return update

    async def follower_instruction(self) -> ChainUpdate[B] | None:
        """``followerInstruction flr >>= traverse (traverse f)``."""
        update = await self._flr.follower_instruction()
        if update is None:
            return None
        return await self._traverse(update)

    async def follower_instruction_blocking(self) -> ChainUpdate[B]:
        """``followerInstructionBlocking flr >>= traverse f``."""
        return await self._traverse(await self._flr.follower_instruction_blocking())

    async def follower_forward(self, points: Sequence[Point]) -> Point | None:
        return await self._flr.follower_forward(points)

    async def follower_close(self) -> None:
        await self._flr.follower_close()


def traverse_follower[A, B](f: Callable[[A], Awaitable[B]], flr: Follower[A]) -> Follower[B]:
    """Run ``f`` on the component of each ``AddBlock`` the follower yields.

    ``f`` runs inside ``follower_instruction`` and
    ``follower_instruction_blocking``; ``follower_forward`` and
    ``follower_close`` are ``flr``'s.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.traverseFollower`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1031-1043).
    """
    return _TraversedFollower(f, flr)
