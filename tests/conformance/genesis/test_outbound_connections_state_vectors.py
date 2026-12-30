"""vibe's trusted-state rule against Haskell's own ``outboundConnectionsState`` (T1(d)).

The frozen answers come from M7.0.16 (VNODE-801), the ``genesis-traces`` oracle
image: an exporter runs ouroboros-network f4bf3dd0's ``readAssociationMode`` and
``outboundConnectionsState`` (cardano-diffusion
``Cardano/Network/PeerSelection/Governor/Types.hs:59-118, 179-203``) on
enumerated inputs, building the ``PeerSelectionState`` and its view with the
real ``peerSelectionStateToView``, and writes one JSON line per case to
``tests/conformance/vectors/genesis/outbound_connections_state.jsonl``. Until
that file is frozen, the test below skips as pending evidence; once it exists
the ``require_frozen`` call fails and the freezing PR replaces it with a direct
read.

The line format this consumer expects (the exporter may rename keys; the
freezing PR then updates the readers below). Peers are opaque strings:

* ``"useLedgerPeers"``: bool; ``"peerSharing"``: bool; ``"bootstrapPeers"``:
  ``null`` (``DontUseBootstrapPeers``) or a list of access-point strings;
* ``"consensusMode"``: ``"GenesisMode"`` or ``"PraosMode"``;
  ``"minBigLedgerPeers"``: int;
* ``"established"``, ``"active"``, ``"bigLedger"``, ``"bootstrap"``: lists of
  peers (the governor's raw sets; ``bootstrap`` is the public roots' bootstrap set);
* ``"localRoots"``: ``{peer: "IsTrustable" | "IsNotTrustable"}``;
* ``"associationMode"``: Haskell's answer, ``"LocalRootsOnly"`` or ``"Unrestricted"``;
* ``"outboundConnectionsState"``: Haskell's answer,
  ``"TrustedStateWithExternalPeers"`` or ``"UntrustedState"``.

Pass: both answers equal on every case (design page §5,
``docs/development/genesis-mode.md``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.peer_selection.governor.outbound_state import (
    outbound_connections_state,
    outbound_state_view,
    read_association_mode,
)
from vibe.cardano.node.configuration import ConsensusMode, DiffusionMode
from vibe.cardano.node.topology import (
    Always,
    DontUseBootstrapPeers,
    DontUseLedgerPeers,
    LocalRootConfig,
    PeerAdvertise,
    PeerTrustable,
    Provenance,
    RelayAccessDomain,
    UseBootstrapPeers,
    UseLedgerPeers,
)
from vibe.core.stm import atomically
from vibe.tools.conformance.divergences import require_frozen

pytestmark = [pytest.mark.conformance]

VECTORS = (
    Path(__file__).resolve().parents[1]
    / "vectors"
    / "genesis"
    / "outbound_connections_state.jsonl"
)
PENDING = "VNODE-801 (M7.0.16): the genesis-traces image's T1(d) vectors are not frozen"


def _vibe(case: dict[str, Any]) -> tuple[str, str]:
    ledger = UseLedgerPeers(Always()) if case["useLedgerPeers"] else DontUseLedgerPeers()
    sharing = PeerSharing.ENABLED if case["peerSharing"] else PeerSharing.DISABLED
    boot = (
        DontUseBootstrapPeers()
        if case["bootstrapPeers"] is None
        else UseBootstrapPeers(tuple(RelayAccessDomain(p, 3001) for p in case["bootstrapPeers"]))
    )
    mode = atomically(lambda tx: read_association_mode(tx, lambda _tx: ledger, sharing, boot))
    local_roots = {
        peer: LocalRootConfig(
            peer_advertise=PeerAdvertise.DO_NOT_ADVERTISE_PEER,
            diffusion_mode=DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE,
            local_provenance=Provenance.OUTBOUND,
            extra_local_root_flags=PeerTrustable(flag),
        )
        for peer, flag in case["localRoots"].items()
    }
    view = outbound_state_view(
        set(case["established"]),
        set(case["active"]),
        set(case["bigLedger"]),
        set(case["bootstrap"]),
    )
    state = outbound_connections_state(
        mode,
        view,
        local_roots,
        ConsensusMode(case["consensusMode"]),
        boot,
        case["minBigLedgerPeers"],
    )
    return mode.value, state.value


def test_vibe_matches_haskell_outbound_connections_state() -> None:
    lines = require_frozen(VECTORS, PENDING).read_text().splitlines()
    cases = [json.loads(line) for line in lines if line.strip()]
    assert cases, "the frozen vectors file has no cases"
    mismatches = [
        (c, _vibe(c))
        for c in cases
        if _vibe(c) != (c["associationMode"], c["outboundConnectionsState"])
    ]
    assert not mismatches, mismatches[:5]
