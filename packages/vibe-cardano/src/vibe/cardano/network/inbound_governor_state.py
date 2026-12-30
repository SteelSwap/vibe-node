"""The inbound governor's duplex peers: ``Ouroboros.Network.InboundGovernor.State`` (part).

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin):

* ``IGS`` = vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/InboundGovernor/State.hs
* ``IG`` = vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/InboundGovernor.hs
* ``DIF`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/Diffusion.hs

Only the part the peer-selection governor reads is ported: the inbound
governor's ``State`` (IGS:88-111) keeps every duplex inbound connection's
remote address in ``freshDuplexPeers``, an ``OrdPSQ`` by arrival time, from
the moment it registers the connection (``inboundGovernorStep``, IG:240-382,
the insert at its ``Duplex`` branch). An entry older than
``inboundMaturePeerDelay`` (15 minutes, IG:85-86) moves to
``matureDuplexPeers`` (``maturedPeers``, IG:830-837); the public state's
``inboundDuplexPeers`` is that mature map (``mkPublicState``, IGS:72-82).
Closing the connection removes the address from both
(``unregisterConnection``, IGS:201-215). The peer-selection governor reads the
mature map as ``Map peeraddr PeerSharing`` (``mkInboundPeersMap``,
DIF:285-290), or an empty map when the node's own ``PeerSharing`` is disabled
(the ``readInboundPeers`` wiring, DIF:635-664).

vibe's inbound server is the writer: it registers a duplex connection after
its handshake and unregisters it on close. The inbound governor moves fresh
peers to the mature map when it wakes, at the latest every ``inactionTimeout``
(31.4 s); here a peer counts as mature as soon as it is 15 minutes old, when
the map is read (gap entry "the inbound duplex peers mature when read",
docs/specs/gaps/networking.md).

The value is immutable and lives in a ``TVar`` (:class:`InboundDuplexPeersVar`),
written by the serve thread's connections and read by the governor thread.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.peer_selection.state.known_peers import OrdPSQ
from vibe.core.stm import TVar, atomically

__all__ = [
    "INBOUND_MATURE_PEER_DELAY",
    "InboundDuplexPeers",
    "InboundDuplexPeersVar",
    "matured_peers",
]

INBOUND_MATURE_PEER_DELAY: float = 15 * 60.0
"""``inboundMaturePeerDelay`` (IG:85-86), seconds."""


@dataclass(frozen=True, slots=True)
class InboundDuplexPeers:
    """The ``matureDuplexPeers`` and ``freshDuplexPeers`` fields of ``State`` (IGS:88-111).

    The version data is reduced to the agreed ``PeerSharing``, the only part
    the peer-selection governor reads (``mkInboundPeersMap``).
    """

    mature_duplex_peers: Mapping[Any, PeerSharing] = field(default_factory=dict)
    fresh_duplex_peers: OrdPSQ = field(default_factory=OrdPSQ)

    def register_duplex(
        self, addr: Any, peer_sharing: PeerSharing, time: float
    ) -> InboundDuplexPeers:
        """A duplex connection registered at ``time``: ``OrdPSQ.insert`` into the fresh peers."""
        return InboundDuplexPeers(
            self.mature_duplex_peers, self.fresh_duplex_peers.insert(addr, time, peer_sharing)
        )

    def unregister_connection(self, addr: Any) -> InboundDuplexPeers:
        """``unregisterConnection`` (IGS:201-215): drop the remote address from both maps."""
        mature = {a: ps for a, ps in self.mature_duplex_peers.items() if a != addr}
        return InboundDuplexPeers(mature, self.fresh_duplex_peers.delete(addr))

    def mature(self, time: float) -> InboundDuplexPeers:
        """The matured-peers step of ``inboundGovernorStep`` (IG:240-382): move the matured fresh peers."""
        new_mature, fresh = matured_peers(time, self.fresh_duplex_peers)
        if not new_mature:
            return self
        # ``newMatureDuplexPeers <> matureDuplexPeers state``: left-biased.
        return InboundDuplexPeers({**self.mature_duplex_peers, **new_mature}, fresh)


def matured_peers(time: float, fresh_peers: OrdPSQ) -> tuple[dict[Any, PeerSharing], OrdPSQ]:
    """``maturedPeers`` (IG:830-837): the fresh peers registered at or before ``time - 15 min``."""
    due, rest = fresh_peers.at_most_view(time - INBOUND_MATURE_PEER_DELAY)
    return {addr: v for addr, _, v in due}, rest


class InboundDuplexPeersVar:
    """The node-wide inbound duplex peers in a ``TVar``: written by connections, read by the governor."""

    __slots__ = ("var",)

    def __init__(self) -> None:
        self.var = TVar(InboundDuplexPeers())

    def register_duplex(self, addr: Any, peer_sharing: PeerSharing, time: float) -> None:
        """Register a duplex inbound connection's remote address and agreed ``PeerSharing``."""
        atomically(
            lambda tx: tx.write(
                self.var, tx.read(self.var).register_duplex(addr, peer_sharing, time)
            )
        )

    def unregister_connection(self, addr: Any) -> None:
        """The connection closed: ``unregisterConnection``."""
        atomically(lambda tx: tx.write(self.var, tx.read(self.var).unregister_connection(addr)))

    def read_inbound_peers(self, time: float) -> dict[Any, PeerSharing]:
        """``mkInboundPeersMap`` of the public state at ``time``, maturing first.

        The governor's ``readInboundPeers`` (DIF:635-664, for a node with
        ``PeerSharingEnabled``).
        """

        def tx_fn(tx: Any) -> dict[Any, PeerSharing]:
            st = tx.read(self.var).mature(time)
            tx.write(self.var, st)
            return dict(st.mature_duplex_peers)

        return atomically(tx_fn)

    def next_maturation_time(self) -> float | None:
        """When the oldest fresh peer matures, or ``None`` (a stand-in wakeup for the governor)."""
        m = self.var.value.fresh_duplex_peers.find_min()
        return None if m is None else m[1] + INBOUND_MATURE_PEER_DELAY
