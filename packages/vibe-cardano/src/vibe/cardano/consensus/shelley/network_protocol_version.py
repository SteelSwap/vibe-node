"""The Shelley-based block's node-to-client version.

Haskell: ``Ouroboros.Consensus.Shelley.Ledger.NetworkProtocolVersion``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/NetworkProtocolVersion.hs:16-20).
11.2.4 has one version, ``ShelleyNodeToClientVersion15``; every Shelley-based
era of ``CardanoNodeToClientVersion19`` uses it
(:mod:`vibe.cardano.consensus.hardfork.cardano.node_to_client_versions`), and
so does the bare ``ShelleyBlock`` of the vendored ``shelley`` goldens
(``supportedNodeToClientVersions``, NetworkProtocolVersion.hs:34-37).
"""

from __future__ import annotations

import enum

__all__ = ["ShelleyNodeToClientVersion"]


class ShelleyNodeToClientVersion(enum.Enum):
    """Haskell: ``data ShelleyNodeToClientVersion = ShelleyNodeToClientVersion15``
    (NetworkProtocolVersion.hs:16-20; derives ``Eq, Ord, Enum, Bounded``):
    supports ``GetLedgerPeerSnapshot`` of all ledger peers and
    ``QueryDRepDelegations``.
    """

    ShelleyNodeToClientVersion15 = 15
