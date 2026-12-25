"""The Byron block's node-to-client version.

Haskell: ``Ouroboros.Consensus.Byron.Ledger.NetworkProtocolVersion``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/NetworkProtocolVersion.hs:19-21).
It is the Byron entry of ``CardanoNodeToClientVersion19``
(:mod:`vibe.cardano.consensus.hardfork.cardano.node_to_client_versions`). The
node-to-node Byron versions are not needed by vibe's N2C codecs and are not
mirrored here.
"""

from __future__ import annotations

import enum

__all__ = ["ByronNodeToClientVersion"]


class ByronNodeToClientVersion(enum.Enum):
    """Haskell: ``data ByronNodeToClientVersion = ByronNodeToClientVersion1``
    (NetworkProtocolVersion.hs:19-21; derives ``Eq, Ord, Enum, Bounded``).
    """

    ByronNodeToClientVersion1 = 1
