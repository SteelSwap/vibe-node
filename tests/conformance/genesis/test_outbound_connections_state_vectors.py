"""vibe's trusted-state rule against Haskell's own ``outboundConnectionsState`` (T1(d)).

The frozen answers are M7.0.16's (VNODE-801) ``outbound-state`` family,
``tests/conformance/vectors/genesis/outbound-state.jsonl``: the
``genesis-traces`` image runs cardano-diffusion 1.4.1.0's (ouroboros-network
f4bf3dd0) ``readAssociationMode`` and ``outboundConnectionsState``
(``cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Types.hs``,
linked) over 1200 enumerated cases
(``infra/ledger-oracle/genesis-traces/app/GenesisTraces/Outbound.hs``). The
exporter builds the governor state with ``emptyPeerSelectionState``, the
case's bootstrap flag and ``LocalRootPeers.fromGroups`` of the case's groups,
and replaces the four view fields the rule reads with the case's sets.

A line is ``{"case": <input>, "haskell": {"id", "association_mode",
"outbound_state", "trustable_local_roots", "local_roots_kept"}}``. Peers are
integers. vibe's side is the M7.7.17a library: :func:`read_association_mode`
in an STM transaction, :func:`outbound_connections_state` over an
:class:`OutboundStateView` holding the case's sets (as the exporter's view
does), and :func:`trustable_keys_set` of the local-root map.

Compared exactly, on every row: ``association_mode``, ``outbound_state`` and
``trustable_local_roots``. ``local_roots_kept`` is ``fromGroups``' structure
invariant (``ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/
LocalRootPeers.hs:159-180``), which this library does not port (the governor
state that feeds it is M7.7.17b's). The test checks that no group of the
vectors is reshaped by it (groups disjoint, ``0 < hot <= warm <= size``), so
the local-root map is the case's groups as given, and compares its keys to
Haskell's ``local_roots_kept``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.peer_selection.governor.outbound_state import (
    OutboundStateView,
    outbound_connections_state,
    read_association_mode,
    trustable_keys_set,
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

pytestmark = [pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parents[1] / "vectors" / "genesis" / "outbound-state.jsonl"


def _rows() -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in VECTORS.read_text().splitlines() if line.strip()]
    assert [r["case"]["id"] for r in rows] == list(range(len(rows)))
    assert all(r["haskell"]["id"] == r["case"]["id"] for r in rows)
    return rows


ROWS = _rows()


def _local_roots(groups: list[dict[str, Any]]) -> dict[int, LocalRootConfig]:
    """The local-root map, after checking ``fromGroups`` would keep every group as given."""
    seen: set[int] = set()
    out: dict[int, LocalRootConfig] = {}
    for g in groups:
        addrs = [p["addr"] for p in g["peers"]]
        assert len(set(addrs)) == len(addrs) and not seen & set(addrs), groups
        assert 0 < g["hot"] <= g["warm"] <= len(addrs), groups
        seen |= set(addrs)
        for p in g["peers"]:
            out[p["addr"]] = LocalRootConfig(
                peer_advertise=PeerAdvertise.DO_NOT_ADVERTISE_PEER,
                diffusion_mode=DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE,
                local_provenance=Provenance.OUTBOUND,
                extra_local_root_flags=PeerTrustable.IS_TRUSTABLE
                if p["trustable"]
                else PeerTrustable.IS_NOT_TRUSTABLE,
            )
    return out


def _vibe(case: dict[str, Any]) -> dict[str, Any]:
    ledger = UseLedgerPeers(Always()) if case["use_ledger_peers"] else DontUseLedgerPeers()
    sharing = PeerSharing.ENABLED if case["peer_sharing"] else PeerSharing.DISABLED
    n = case["bootstrap_peers"]
    boot = (
        DontUseBootstrapPeers()
        if n is None
        else UseBootstrapPeers(
            tuple(RelayAccessDomain("bootstrap.invalid.", 3000 + i) for i in range(1, n + 1))
        )
    )
    mode = atomically(lambda tx: read_association_mode(tx, lambda _tx: ledger, sharing, boot))
    local_roots = _local_roots(case["local_roots"])
    view = OutboundStateView(
        established_peers=frozenset(case["established"]),
        active_big_ledger_peers=case["active_big_ledger"],
        established_bootstrap_peers=frozenset(case["established_bootstrap"]),
        active_bootstrap_peers=frozenset(case["active_bootstrap"]),
    )
    state = outbound_connections_state(
        mode,
        view,
        local_roots,
        ConsensusMode(case["consensus_mode"]),
        boot,
        case["min_big_ledger_peers"],
    )
    return {
        "id": case["id"],
        "association_mode": mode.value,
        "outbound_state": state.value,
        "trustable_local_roots": sorted(trustable_keys_set(local_roots)),
        "local_roots_kept": sorted(local_roots),
    }


def test_vibe_matches_haskell_outbound_connections_state() -> None:
    """Every row, every answer field."""
    assert len(ROWS) == 1200
    mismatches = [
        {"case": r["case"], "vibe": v, "haskell": r["haskell"]}
        for r in ROWS
        if (v := _vibe(r["case"])) != r["haskell"]
    ]
    assert not mismatches, mismatches[:5]
