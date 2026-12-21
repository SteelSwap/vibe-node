"""ChainDB follower contract: ``Follower`` and ``ChainType``.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Follower`` and ``ChainType``, the "Followers" section (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:951-1026).
A follower tracks the *current* chain from an implicit position and yields
``ChainUpdate`` instructions (``AddBlock`` / ``RollBack``); the chain-sync
servers (N2N and N2C) are its users. Effect mapping as in
:mod:`vibe.cardano.storage.chain_db.api`: every field is ``m a``, so every
method is ``async``.

Contract module: imports only the standard library and other contract modules.
Implementation: plan module 6.5 (``Impl/Follower.hs``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from enum import Enum
from typing import Any, Protocol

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


def traverse_follower[A, B](f: Callable[[A], Awaitable[B]], flr: Follower[A]) -> Follower[B]:
    """Run ``f`` on the component of each ``AddBlock`` the follower yields.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.traverseFollower`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1031-1043).
    """
    raise NotImplementedError("needs the m7.7.0 ChainUpdate contract (plan module 6.5)")
