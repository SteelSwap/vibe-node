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
The codecs work on :class:`vibe.cardano.binary.term.Term` values (cborg's
``Codec.CBOR.Term.Term``), imported lazily: this is a contract module.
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

        ``self`` is ``local``. The refusal text shows both values with Haskell's
        derived ``Show`` (:meth:`haskell_show`), ``local`` first.

        Haskell: ``instance Acceptable NodeToClientVersionData``
        (.../Cardano/Network/NodeToClient/Version.hs:123-132).
        """
        if self.network_magic == remote.network_magic:
            return Accept(
                NodeToClientVersionData(
                    network_magic=self.network_magic, query=self.query or remote.query
                )
            )
        return Refuse(f"version data mismatch: {self.haskell_show()} /= {remote.haskell_show()}")

    def haskell_show(self) -> str:
        """Haskell's ``show`` of the value.

        ``NodeToClientVersionData`` derives ``Show`` with record syntax
        (Version.hs:116-121); a field is shown at precedence 0. ``NetworkMagic``
        shows ``via (Quiet NetworkMagic)``, which drops the record field name
        (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Magic.hs:16-18),
        so ``NetworkMagic 2``. A ``Bool`` is ``True``/``False``.
        """
        return (
            f"NodeToClientVersionData {{networkMagic = NetworkMagic {self.network_magic}, "
            f"query = {self.query}}}"
        )

    def query_version(self) -> bool:
        """Whether the client asked for a version query.

        Haskell: ``instance Queryable NodeToClientVersionData``, ``queryVersion = query``
        (.../Cardano/Network/NodeToClient/Version.hs:134-135).
        """
        return self.query


class _NodeToClientVersionCodec:
    """``CodecCBORTerm (Text, Maybe Int) NodeToClientVersion``.

    Terms are :class:`vibe.cardano.binary.term.Term` values (cborg's
    ``CBOR.Term``); this contract module imports that implementation lazily.

    Haskell: ``nodeToClientVersionCodec``
    (.../Cardano/Network/NodeToClient/Version.hs:84-111).
    """

    def encode_term(self, value: NodeToClientVersion) -> CBORTerm:
        """``TInt (n `setBit` 15)``: ``NodeToClientV_23`` → ``TInt 32791`` (Version.hs:87-91)."""
        from vibe.cardano.binary.term import Term, TermKind

        return Term(TermKind.INT, int(NodeToClientVersion(value)) | _BIT)

    def decode_term(self, term: CBORTerm) -> NodeToClientVersion | tuple[str, int | None]:
        """Decode a version number; a failure is ``(message, raw tag)`` (Version.hs:93-107).

        * ``TInt x`` with bit 15 set: ``x`` with the bit cleared, ``23`` is
          ``NodeToClientV_23`` and any other ``n`` is
          ``("decode NodeToClientVersion: unknown tag: n", n)``;
        * ``TInt x`` with bit 15 clear: the same message for ``x`` itself;
        * any other term (a ``TInteger`` too, which is how cborg holds a value
          beyond ``Int``): ``("decode NodeToClientVersion: unexpected term", None)``.

        ``testBit``/``clearBit`` act on the 64-bit two's complement ``Int``, so a
        negative ``x`` such as ``-1`` has bit 15 set and decodes to ``-32769``;
        Python's ``int`` bit operations agree on every value in ``Int`` range.
        """
        from vibe.cardano.binary.term import TermKind

        if getattr(term, "kind", None) is not TermKind.INT:
            return ("decode NodeToClientVersion: unexpected term", None)
        x: int = term.value  # type: ignore[attr-defined]
        if not x & _BIT:
            return _unknown_tag(x)
        n = x & ~_BIT
        if n == 23:
            return NodeToClientVersion.NodeToClientV_23
        return _unknown_tag(n)


def _unknown_tag(x: int) -> tuple[str, int]:
    """``unknownTag x`` (Version.hs:107); ``show`` of a negative ``Int`` is ``-n``."""
    return (f"decode NodeToClientVersion: unknown tag: {x}", x)


_BIT = 1 << NODE_TO_CLIENT_VERSION_BIT


class _NodeToClientVersionDataCodec:
    """``VersionDataCodec NodeToClientVersion NodeToClientVersionData``.

    The same ``CodecCBORTerm`` for every version (``nodeToClientCodecCBORTerm _v``).

    Haskell: ``nodeToClientCodecCBORTerm`` / ``nodeToClientVersionDataCodec``
    (.../Cardano/Network/NodeToClient/Version.hs:137-156).
    """

    def encode_data(
        self, version_number: NodeToClientVersion, data: NodeToClientVersionData
    ) -> CBORTerm:
        """``TList [TInt magic, TBool query]`` (Version.hs:140-142)."""
        from vibe.cardano.binary.term import Term, TermKind

        return Term(
            TermKind.LIST,
            (Term(TermKind.INT, data.network_magic), Term(TermKind.BOOL, data.query)),
        )

    def decode_data(
        self, version_number: NodeToClientVersion, term: CBORTerm
    ) -> NodeToClientVersionData | str:
        """Decode ``[networkMagic, query]``; a ``str`` is Haskell's ``Left Text``.

        Version.hs:144-152:

        * exactly a definite ``TList [TInt x, TBool q]``: ``x`` in
          ``0..0xffffffff`` gives the data, otherwise
          ``"networkMagic out of bound: <x>"``;
        * anything else, an indefinite list (``TListI``) or a magic beyond
          ``Int`` (``TInteger``) included: ``"unknown encoding: " ++ show t``
          (:func:`vibe.cardano.binary.term_show.show_term`).
        """
        from vibe.cardano.binary.term import TermKind
        from vibe.cardano.binary.term_show import show_term

        kind = getattr(term, "kind", None)
        if kind is TermKind.LIST:
            items = term.value  # type: ignore[attr-defined]
            if (
                len(items) == 2
                and items[0].kind is TermKind.INT
                and items[1].kind is TermKind.BOOL
            ):
                x: int = items[0].value
                if 0 <= x <= 0xFFFFFFFF:
                    return NodeToClientVersionData(network_magic=x, query=items[1].value)
                return f"networkMagic out of bound: {x}"
        return "unknown encoding: " + show_term(term)  # type: ignore[arg-type]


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
