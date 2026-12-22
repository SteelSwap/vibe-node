"""Node-to-client version number and version data (contract).

Mirrors ``Cardano.Network.NodeToClient.Version`` at the cardano-node 11.2.4
pins (cardano-diffusion 1.4.1.0):
``vendor/ouroboros-network/cardano-diffusion/api/lib/Cardano/Network/NodeToClient/Version.hs``.

In 11.2.4 the enumeration has **one** constructor, ``NodeToClientV_23``
(Version.hs:70-74); V9–V22 are listed there only as history (Version.hs:31-68)
and the node neither offers nor accepts them. The consensus layer maps it to
``CardanoNodeToClientVersion19`` (``supportedNodeToClientVersions``,
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/
Ouroboros/Consensus/Cardano/Node.hs:302-349); that block-version table is
m7.8.1's. V24 is cardano-node 11.3 (upgrade track) and is one added member
later.

On the wire a version number has bit 15 set (``23 | 0x8000 = 32791``, CDDL
``versionNumber`` in
vendor/ouroboros-network/cardano-diffusion/protocols/cddl/specs/handshake-node-to-client.cddl:21-23).
The codecs below are stubs that m7.8.1 fills in.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from vibe.cardano.network.handshake.api import Accept, CBORTerm, Refuse

__haskell_api__ = "Cardano.Network.NodeToClient.Version"


class NodeToClientVersion(enum.IntEnum):
    """Node-to-client protocol versions known to cardano-node 11.2.4.

    The value is the version number without the N2C bit (bit 15).

    Haskell: ``Cardano.Network.NodeToClient.Version.NodeToClientVersion``
    (vendor/ouroboros-network/cardano-diffusion/api/lib/Cardano/Network/
    NodeToClient/Version.hs:70-75).
    """

    NodeToClientV_23 = 23
    """Added ``QueryDRepsDelegations``; ``LedgerPeerSnapshot`` carries the
    block hash and ``NetworkMagic``."""


NODE_TO_CLIENT_VERSION_BIT: int = 15
"""Bit set in every encoded N2C version number, so N2N and N2C never agree.

Haskell: ``nodeToClientVersionBit`` inside ``nodeToClientVersionCodec``
(.../Cardano/Network/NodeToClient/Version.hs:77-111).
"""


@dataclass(frozen=True, slots=True)
class NodeToClientVersionData:
    """Version data carried with each proposed N2C version: ``[networkMagic, query]``.

    ``network_magic`` is Haskell's ``NetworkMagic`` (a ``Word32`` newtype,
    vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Magic.hs:16).

    Haskell: ``Cardano.Network.NodeToClient.Version.NodeToClientVersionData``
    (.../Cardano/Network/NodeToClient/Version.hs:116-121).
    """

    network_magic: int
    query: bool

    def acceptable_version(
        self, remote: NodeToClientVersionData
    ) -> Accept[NodeToClientVersionData] | Refuse:
        """Accept when the magics match, with ``query = local.query or remote.query``;
        otherwise refuse with Haskell's exact ``"version data mismatch: …"`` text.

        Haskell: ``instance Acceptable NodeToClientVersionData``
        (.../Cardano/Network/NodeToClient/Version.hs:123-132).
        """
        raise NotImplementedError("m7.8.1 implements NodeToClientVersionData.acceptable_version")

    def query_version(self) -> bool:
        """Whether the client asked for a version query.

        Haskell: ``instance Queryable NodeToClientVersionData``, ``queryVersion = query``
        (.../Cardano/Network/NodeToClient/Version.hs:134-135).
        """
        return self.query


class _NodeToClientVersionCodec:
    """``CodecCBORTerm (Text, Maybe Int) NodeToClientVersion``.

    Haskell: ``nodeToClientVersionCodec``
    (.../Cardano/Network/NodeToClient/Version.hs:84-111).
    """

    def encode_term(self, value: NodeToClientVersion) -> CBORTerm:
        """Encode ``value`` with bit 15 set (``NodeToClientV_23`` → 32791)."""
        raise NotImplementedError("m7.8.1 implements node_to_client_version_codec")

    def decode_term(self, term: CBORTerm) -> NodeToClientVersion | tuple[str, int | None]:
        """Decode a version number; unknown tags give ``(message, raw tag)``."""
        raise NotImplementedError("m7.8.1 implements node_to_client_version_codec")


class _NodeToClientVersionDataCodec:
    """``VersionDataCodec NodeToClientVersion NodeToClientVersionData``.

    Haskell: ``nodeToClientCodecCBORTerm`` / ``nodeToClientVersionDataCodec``
    (.../Cardano/Network/NodeToClient/Version.hs:137-156).
    """

    def encode_data(
        self, version_number: NodeToClientVersion, data: NodeToClientVersionData
    ) -> CBORTerm:
        """Encode ``[networkMagic, query]``."""
        raise NotImplementedError("m7.8.1 implements node_to_client_version_data_codec")

    def decode_data(
        self, version_number: NodeToClientVersion, term: CBORTerm
    ) -> NodeToClientVersionData | str:
        """Decode ``[networkMagic, query]``; a ``str`` is Haskell's ``Left Text``."""
        raise NotImplementedError("m7.8.1 implements node_to_client_version_data_codec")


node_to_client_version_codec = _NodeToClientVersionCodec()
"""Haskell ``nodeToClientVersionCodec`` (Version.hs:84-111)."""

node_to_client_version_data_codec = _NodeToClientVersionDataCodec()
"""Haskell ``nodeToClientVersionDataCodec`` (Version.hs:155-156)."""


__all__ = [
    "NODE_TO_CLIENT_VERSION_BIT",
    "NodeToClientVersion",
    "NodeToClientVersionData",
    "node_to_client_version_codec",
    "node_to_client_version_data_codec",
]
