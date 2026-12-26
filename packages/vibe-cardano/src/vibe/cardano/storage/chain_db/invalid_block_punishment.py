"""``mkForDiffusionPipelining``: the stateful punishment of a peer that pipelined an invalid block.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.mkForDiffusionPipelining``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:64-86),
ouroboros-consensus 5.5.0.0 (88ae3dbc). Plan module 6.9 (m7.6.9c).

The rest of that Haskell module (``Invalidity``, ``InvalidBlockPunishment``,
``noPunishment``, ``mkPunishThisThread``, ``branch``) is the ChainDB
contract's, :mod:`vibe.cardano.storage.chain_db.api`; this module adds the one
function the contract leaves out, generic over a block's
:class:`~vibe.cardano.consensus.block.supports_diffusion_pipelining.BlockSupportsDiffusionPipelining`
instance. For the Cardano block that instance is
:data:`vibe.cardano.consensus.hardfork.cardano.chain_sel.CARDANO_DIFFUSION_PIPELINING`
(m7.6.6b).

What it is for: block fetch's ``mkAddFetchedBlock``
(MiniProtocol/BlockFetch/ClientInterface.hs:212-262) allocates one such
function per node (``pipeliningPunishment <- atomically
mkForDiffusionPipelining``) and wraps the sender's punishment with it when a
block is added under ``DiffusionPipeliningOn``: a peer that sent a block whose
header the node had already adopted as its tentative header (pipelined) and
that turns out invalid is not disconnected as long as the headers it pipelined
satisfy the pipelining criterion (one invalid tentative header per block
number and hot key; ``updateTentativeHeaderState``). The criterion's state
lives in one ``TVar`` shared by every peer.

Python shapes: the ``TVar`` is a :class:`vibe.core.stm.TVar`, read and written
in one :func:`vibe.core.stm.atomically` block per enactment, as Haskell's
``join $ atomically $ ...``: the transaction decides, and the chosen
punishment runs after it commits. Haskell allocates the ``TVar`` in ``STM``
(``newTVar``); a ``vibe.core.stm`` ``TVar`` needs no transaction, so the
allocation is a plain call. Library only: the live block fetch path wires it
at the M7.6.9d cutover.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    BlockSupportsDiffusionPipelining,
    update_tentative_header_state,
)
from vibe.cardano.storage.chain_db.api import InvalidBlockPunishment, Invalidity
from vibe.core import stm

__all__ = ["ForDiffusionPipelining", "PipeliningPunishment", "mk_for_diffusion_pipelining"]


class PipeliningPunishment:
    """The ``InvalidBlockPunishment`` that ``mkForDiffusionPipelining``'s function returns.

    :meth:`enact` runs the criterion's transaction, then the wrapped
    punishment only if the header did not satisfy the criterion.

    Haskell: ``InvalidBlockPunishment $ \\invalidity -> join $ atomically $ ...``
    (InvalidBlockPunishment.hs:77-85).
    """

    __slots__ = ("_cfg", "_new", "_pipelining", "_punish", "_var")

    def __init__(
        self,
        pipelining: BlockSupportsDiffusionPipelining[Any, Any, Any],
        var: stm.TVar,
        cfg: Any,
        new: Any,
        punish: InvalidBlockPunishment,
    ) -> None:
        self._pipelining = pipelining
        self._var = var
        self._cfg = cfg
        self._new = new
        self._punish = punish

    def decide(self) -> InvalidBlockPunishment | None:
        """The ``atomically`` block: ``None`` when the criterion holds (the state advances).

        ``updateTentativeHeaderState cfg new <$> readTVar var``; ``Just st'``
        writes ``st'`` and punishes nobody, ``Nothing`` leaves the state and
        returns the wrapped punishment (InvalidBlockPunishment.hs:78-85).
        """

        def step(tx: stm.Transaction) -> InvalidBlockPunishment | None:
            st2 = update_tentative_header_state(
                self._pipelining, self._cfg, self._new, tx.read(self._var)
            )
            if st2 is not None:
                tx.write(self._var, st2)
                return None
            return self._punish

        return stm.atomically(step)

    async def enact(self, invalidity: Invalidity) -> None:
        """``join``: run what the transaction chose (nothing, or ``enact punish invalidity``)."""
        punish = self.decide()
        if punish is not None:
            await punish.enact(invalidity)


ForDiffusionPipelining = Callable[[Any, Any, InvalidBlockPunishment], InvalidBlockPunishment]
"""``BlockConfig blk -> Header blk -> InvalidBlockPunishment m -> InvalidBlockPunishment m``."""


def mk_for_diffusion_pipelining(
    pipelining: BlockSupportsDiffusionPipelining[Any, Any, Any],
) -> ForDiffusionPipelining:
    """Allocate the criterion's state; return the function that wraps a punishment with it.

    ``pipelining`` is the block's ``BlockSupportsDiffusionPipelining``
    instance (Haskell picks it by the type ``blk``). The state starts at
    ``initialTentativeHeaderState`` and is shared by every punishment the
    returned function builds.

    Haskell: ``mkForDiffusionPipelining`` (InvalidBlockPunishment.hs:64-86).
    """
    var = stm.TVar(pipelining.initial_tentative_header_state())

    def for_diffusion_pipelining(
        cfg: Any, new: Any, punish: InvalidBlockPunishment
    ) -> InvalidBlockPunishment:
        return PipeliningPunishment(pipelining, var, cfg, new, punish)

    return for_diffusion_pipelining
