"""Node-to-node version numbers, version data and their codecs.

A port of ``Cardano.Network.NodeToNode.Version`` at the cardano-node 11.2.4
pins (ouroboros-network f4bf3dd0, cardano-diffusion 1.4.1.0):
``vendor/ouroboros-network/cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs``
(``Version.hs`` below), with the types it re-uses:

* ``DiffusionMode`` (``ouroboros-network/api/lib/Ouroboros/Network/DiffusionMode.hs:24-27``);
* ``PeerSharing`` and its ``Semigroup``
  (``ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing.hs:19-33``);
  vibe's :class:`~vibe.cardano.network.handshake.codec.PeerSharing` is that type;
* ``PerasSupport`` (``ouroboros-network/api/lib/Ouroboros/Network/PerasSupport.hs:20-30``);
* ``NetworkMagic`` (``ouroboros-network/api/lib/Ouroboros/Network/Magic.hs:16-18``).

The 11.2.4 enumeration has three versions, ``NodeToNodeV_14``, ``_15`` and
``_16`` (Version.hs:85-95). V16 adds a fifth version-data field,
``perasSupport`` (Version.hs:153-189). The node offers V16 only with
in-development versions enabled (:mod:`.node_to_node_versions`), but every
node decodes it: a Haskell peer started with them, and ``cardano-cli ping``,
propose ``{14, 15, 16}`` with a 5-field V16 entry.

The codecs work on :class:`vibe.cardano.binary.term.Term` values (cborg's
``Codec.CBOR.Term.Term``), as ``CodecCBORTerm`` does; the handshake codec
(:func:`vibe.cardano.network.handshake.codec.encode_handshake_message` and
``decode_handshake_message``) carries them.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from vibe.cardano.binary.term import Term, TermKind
from vibe.cardano.binary.term_show import show_term
from vibe.cardano.network.handshake.api import Accept, Refuse
from vibe.cardano.network.handshake.codec import PeerSharing

__all__ = [
    "DiffusionMode",
    "NodeToNodeVersion",
    "NodeToNodeVersionData",
    "PeerSharing",
    "PerasSupport",
    "get_local_peras_support",
    "is_valid_ntn_version_data_for_version",
    "node_to_node_version_codec",
    "node_to_node_version_data_codec",
    "peer_sharing_combine",
]


class NodeToNodeVersion(enum.IntEnum):
    """Node-to-node protocol versions known to cardano-node 11.2.4.

    The value is the wire number (``encodeTerm NodeToNodeV_14 = TInt 14``).
    ``IntEnum`` order is Haskell's derived ``Ord`` (constructor order).

    Haskell: ``Cardano.Network.NodeToNode.Version.NodeToNodeVersion``
    (Version.hs:85-95).
    """

    NodeToNodeV_14 = 14
    """Plomin hard fork, mandatory on mainnet since 2025-01-29."""
    NodeToNodeV_15 = 15
    """SRV record support."""
    NodeToNodeV_16 = 16
    """Experimental: Peras mini-protocols (when ``PerasFlag`` is set)."""

    def haskell_show(self) -> str:
        """Derived ``Show``: the constructor name, e.g. ``NodeToNodeV_14``."""
        return self.name


class DiffusionMode(enum.IntEnum):
    """Whether a node runs only initiators, or initiators and responders.

    ``IntEnum`` order is Haskell's derived ``Ord``: ``InitiatorOnlyDiffusionMode``
    sorts first, so ``min`` picks it when either side asks for it.

    Haskell: ``Ouroboros.Network.DiffusionMode.DiffusionMode``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/
    DiffusionMode.hs:24-27).
    """

    InitiatorOnlyDiffusionMode = 0
    InitiatorAndResponderDiffusionMode = 1


class PerasSupport(enum.IntEnum):
    """Whether the node can run the Peras mini-protocols.

    ``PerasUnsupported`` sorts first (derived ``Ord``), so ``min`` agrees on
    support only when both sides have it.

    Haskell: ``Ouroboros.Network.PerasSupport.PerasSupport``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/
    PerasSupport.hs:20-30); ``perasSupportToBool``/``perasSupportFromBool``
    are ``bool(x)`` and ``PerasSupport(int(b))``.
    """

    PerasUnsupported = 0
    PerasSupported = 1


def peer_sharing_combine(a: PeerSharing, b: PeerSharing) -> PeerSharing:
    """``a <> b`` of the ``PeerSharing`` semigroup: enabled only when both are.

    Haskell: ``instance Semigroup PeerSharing``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/
    PeerSelection/PeerSharing.hs:29-33): ``PeerSharingDisabled <> _`` and
    ``_ <> PeerSharingDisabled`` are disabled, ``Enabled <> Enabled`` enabled.
    """
    if a is PeerSharing.DISABLED or b is PeerSharing.DISABLED:
        return PeerSharing.DISABLED
    return PeerSharing.ENABLED


_PEER_SHARING_SHOW = {
    PeerSharing.DISABLED: "PeerSharingDisabled",
    PeerSharing.ENABLED: "PeerSharingEnabled",
}


@dataclass(frozen=True, slots=True)
class NodeToNodeVersionData:
    """Version data carried with each proposed N2N version.

    On the wire ``[networkMagic, initiatorOnlyDiffusionMode, peerSharing,
    query]`` up to V15 and ``[..., perasSupport]`` from V16
    (``nodeToNodeCodecCBORTerm``, Version.hs:170-227).

    Haskell: ``Cardano.Network.NodeToNode.Version.NodeToNodeVersionData``
    (Version.hs:117-127).
    """

    network_magic: int
    """``NetworkMagic`` (a ``Word32`` newtype, Magic.hs:16)."""
    diffusion_mode: DiffusionMode = DiffusionMode.InitiatorAndResponderDiffusionMode
    peer_sharing: PeerSharing = PeerSharing.DISABLED
    query: bool = False
    peras_support: PerasSupport = PerasSupport.PerasUnsupported

    @property
    def initiator_only_diffusion_mode(self) -> bool:
        """The wire's second field: ``diffusionMode == InitiatorOnlyDiffusionMode``."""
        return self.diffusion_mode is DiffusionMode.InitiatorOnlyDiffusionMode

    def acceptable_version(
        self, remote: NodeToNodeVersionData
    ) -> Accept[NodeToNodeVersionData] | Refuse:
        """``acceptableVersion local remote`` with ``self`` as ``local``.

        Haskell: ``instance Acceptable NodeToNodeVersionData`` (Version.hs:129-148):

        * the magics differ: ``Refuse ("version data mismatch: " ++ show local
          ++ " /= " ++ show remote)``;
        * otherwise ``Accept`` with the local magic, ``min`` of the diffusion
          modes, ``peerSharing local <> peerSharing remote``,
          ``query local || query remote`` and ``min`` of the Peras support.
        """
        if self.network_magic != remote.network_magic:
            return Refuse(
                f"version data mismatch: {self.haskell_show()} /= {remote.haskell_show()}"
            )
        return Accept(
            NodeToNodeVersionData(
                network_magic=self.network_magic,
                diffusion_mode=min(self.diffusion_mode, remote.diffusion_mode),
                peer_sharing=peer_sharing_combine(self.peer_sharing, remote.peer_sharing),
                query=self.query or remote.query,
                peras_support=min(self.peras_support, remote.peras_support),
            )
        )

    def query_version(self) -> bool:
        """``queryVersion = query`` (``instance Queryable``, Version.hs:150-151)."""
        return self.query

    def haskell_show(self) -> str:
        """Haskell's derived ``Show`` (record syntax, fields at precedence 0).

        ``NetworkMagic`` shows ``via (Quiet NetworkMagic)``, without its field
        name (Magic.hs:16-18), so ``NetworkMagic 2``; the enumerations show
        their constructor names; a ``Bool`` is ``True``/``False``.
        """
        return (
            "NodeToNodeVersionData {"
            f"networkMagic = NetworkMagic {self.network_magic}, "
            f"diffusionMode = {self.diffusion_mode.name}, "
            f"peerSharing = {_PEER_SHARING_SHOW[self.peer_sharing]}, "
            f"query = {self.query}, "
            f"perasSupport = {self.peras_support.name}}}"
        )


def is_valid_ntn_version_data_for_version(
    version: NodeToNodeVersion, data: NodeToNodeVersionData
) -> bool:
    """``perasSupport`` must be ``PerasUnsupported`` before ``NodeToNodeV_16``.

    Haskell: ``isValidNtnVersionDataForVersion`` (Version.hs:153-157).
    """
    return (
        version >= NodeToNodeVersion.NodeToNodeV_16
        or data.peras_support is PerasSupport.PerasUnsupported
    )


def get_local_peras_support(peras_flag: bool, version: NodeToNodeVersion) -> PerasSupport:
    """The local Peras support for ``version``.

    ``peras_flag`` is ``Set.member PerasFlag featureFlags``; vibe-node has no
    feature flags, so its callers pass ``False``.

    Haskell: ``getLocalPerasSupport`` (Version.hs:160-165).
    """
    if peras_flag and version >= NodeToNodeVersion.NodeToNodeV_16:
        return PerasSupport.PerasSupported
    return PerasSupport.PerasUnsupported


class _NodeToNodeVersionCodec:
    """``CodecCBORTerm (Text, Maybe Int) NodeToNodeVersion``.

    Haskell: ``nodeToNodeVersionCodec`` (Version.hs:97-112).
    """

    def encode_term(self, value: NodeToNodeVersion) -> Term:
        """``TInt 14`` / ``TInt 15`` / ``TInt 16`` (Version.hs:100-102)."""
        return Term(TermKind.INT, int(NodeToNodeVersion(value)))

    def decode_term(self, term: object) -> NodeToNodeVersion | tuple[str, int | None]:
        """Decode a version number; a failure is ``(message, raw tag)`` (Version.hs:104-112).

        * ``TInt 14``, ``15``, ``16``: the version;
        * any other ``TInt n``: ``("decode NodeToNodeVersion: unknown tag: n", Just n)``;
        * any other term (a ``TInteger`` too, which is how cborg holds a value
          beyond ``Int``): ``("decode NodeToNodeVersion: unexpected term", Nothing)``.
        """
        if getattr(term, "kind", None) is not TermKind.INT:
            return ("decode NodeToNodeVersion: unexpected term", None)
        n: int = term.value  # type: ignore[attr-defined]
        if n in (14, 15, 16):
            return NodeToNodeVersion(n)
        return (f"decode NodeToNodeVersion: unknown tag: {n}", n)


def _show_terms(terms: tuple[Term, ...]) -> str:
    """``show`` of a ``[Term]``: ``showList``, elements at precedence 0."""
    return "[" + ",".join(show_term(t) for t in terms) + "]"


class _NodeToNodeVersionDataCodec:
    """``VersionDataCodec NodeToNodeVersion NodeToNodeVersionData``.

    ``mkVersionedCodecCBORTerm nodeToNodeCodecCBORTerm``: the term codec
    depends on the version (Version.hs:167-230).
    """

    def encode_data(self, version_number: NodeToNodeVersion, data: NodeToNodeVersionData) -> Term:
        """``encodeTerm`` of ``nodeToNodeCodecCBORTerm version`` (Version.hs:173-189).

        ``TList [TInt magic, TBool initiatorOnly, TInt peerSharing, TBool query]``,
        plus ``TBool perasSupport`` from V16. Data that are invalid for the
        version (``PerasSupported`` before V16) are Haskell's ``error``: here a
        ``ValueError``.
        """
        version = NodeToNodeVersion(version_number)
        if not is_valid_ntn_version_data_for_version(version, data):
            raise ValueError(
                "perasSupport should be PerasUnsupported for versions strictly before "
                "NodeToNodeV_16"
            )
        items = [
            Term(TermKind.INT, data.network_magic),
            Term(TermKind.BOOL, data.initiator_only_diffusion_mode),
            Term(TermKind.INT, int(data.peer_sharing)),
            Term(TermKind.BOOL, data.query),
        ]
        if version >= NodeToNodeVersion.NodeToNodeV_16:
            items.append(Term(TermKind.BOOL, bool(data.peras_support)))
        return Term(TermKind.LIST, tuple(items))

    def decode_data(
        self, version_number: NodeToNodeVersion, term: object
    ) -> NodeToNodeVersionData | str:
        """``decodeTerm`` of ``nodeToNodeCodecCBORTerm version`` (Version.hs:191-227).

        A ``str`` is Haskell's ``Left Text``. A definite ``TList`` that starts
        ``TInt magic, TBool mode, TInt peerSharing, TBool query`` is decoded
        field by field, the first failure winning (``Either``'s applicative):

        * ``magic`` outside ``0..0xffffffff``: ``"networkMagic out of bound: <x>"``;
        * ``peerSharing`` not 0 or 1: ``"peerSharing is out of bound: <x>"``;
        * the rest of the list: ``[]`` before V16 is ``PerasUnsupported``,
          ``[TBool b]`` from V16 is ``perasSupportFromBool b``, and anything
          else ``"invalid encoding for perasSupport given the version
          <version>: <show rest>"``.

        Any other term (an indefinite ``TListI``, a short list, a field of
        another kind, a ``TInteger`` beyond ``Int``) is
        ``"unexpected encoding when decoding NodeToNodeVersionData: " ++ show t``.
        """
        version = NodeToNodeVersion(version_number)
        if getattr(term, "kind", None) is TermKind.LIST:
            items: tuple[Term, ...] = term.value  # type: ignore[attr-defined]
            if (
                len(items) >= 4
                and items[0].kind is TermKind.INT
                and items[1].kind is TermKind.BOOL
                and items[2].kind is TermKind.INT
                and items[3].kind is TermKind.BOOL
            ):
                magic: int = items[0].value  # type: ignore[assignment]
                if not 0 <= magic <= 0xFFFFFFFF:
                    return f"networkMagic out of bound: {magic}"
                ps: int = items[2].value  # type: ignore[assignment]
                if ps not in (0, 1):
                    return f"peerSharing is out of bound: {ps}"
                rest = items[4:]
                v16 = version >= NodeToNodeVersion.NodeToNodeV_16
                if not rest and not v16:
                    peras = PerasSupport.PerasUnsupported
                elif len(rest) == 1 and rest[0].kind is TermKind.BOOL and v16:
                    peras = PerasSupport(int(bool(rest[0].value)))
                else:
                    return (
                        "invalid encoding for perasSupport given the version "
                        f"{version.haskell_show()}: {_show_terms(rest)}"
                    )
                return NodeToNodeVersionData(
                    network_magic=magic,
                    diffusion_mode=(
                        DiffusionMode.InitiatorOnlyDiffusionMode
                        if items[1].value
                        else DiffusionMode.InitiatorAndResponderDiffusionMode
                    ),
                    peer_sharing=PeerSharing(ps),
                    query=bool(items[3].value),
                    peras_support=peras,
                )
        return "unexpected encoding when decoding NodeToNodeVersionData: " + show_term(
            term  # type: ignore[arg-type]
        )


node_to_node_version_codec = _NodeToNodeVersionCodec()
"""Haskell ``nodeToNodeVersionCodec`` (Version.hs:97-112)."""

node_to_node_version_data_codec = _NodeToNodeVersionDataCodec()
"""Haskell ``nodeToNodeVersionDataCodec`` (Version.hs:229-230)."""
