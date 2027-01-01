"""M7.3.7 devnet acceptance: vibe's declared protocol version is the Haskell header PV.

vibe reads the devnet's own ``/env/configuration.yaml`` with
``read_cardano_protocol_params`` (``mkSomeConsensusProtocolCardano``), and the
``cardano_protocol_version`` it declares must be the ``protocolVersion`` in
every header haskell-node-1 serves over node-to-node chain-sync: 11.6 on the
``conway`` and ``conway-k10`` profiles and 12.0 on ``conway-experimental``
(``ExperimentalHardForksEnabled``, a Conway ledger). The headers come from the
Haskell nodes only (pools 1 and 2; vibe-node is not running).

Haskell: ``cardanoProtocolVersion`` (cardano-node
Cardano/Node/Protocol/Cardano.hs:192-194) is what ``forgeShelleyBlock`` writes
into each header body (``hbProtVer``, field 9 of the Babbage-and-later
``HeaderBody``; cardano-protocol Cardano/Protocol/Praos/BlockHeader.hs).
"""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.node.cardano_config import build_node_configuration

pytestmark = pytest.mark.devnet

#: The header protocol version each profile's Haskell nodes write (infra/devnet).
EXPECTED = {
    "conway": (11, 6),
    "conway-experimental": (12, 0),
    "testnet-default": (12, 0),
    "conway-k10": (11, 6),
}

#: Headers to see at least (a minute of chain at the default f = 0.05).
MIN_HEADERS = 20


def test_declared_protocol_version_is_the_haskell_header_pv(devnet_dump, devnet_chain) -> None:
    nc = build_node_configuration(["run", "--config", str(devnet_dump.config)])
    pv = read_cardano_protocol_params(nc.protocol_config).cardano_protocol_version
    declared = (pv.major, pv.minor)

    seen: dict[tuple[int, int], int] = {}
    for h in devnet_chain:
        major, minor = h.body[9]
        seen[(major, minor)] = seen.get((major, minor), 0) + 1
    print(f"profile {devnet_dump.profile}: vibe declares {declared}, headers {seen}")

    assert sum(seen.values()) >= MIN_HEADERS, f"only {sum(seen.values())} headers"
    assert seen == {declared: sum(seen.values())}, (
        f"vibe declares {declared}, the Haskell headers carry {seen}"
    )
    # The profile's documented value, as init_env.py records it.
    assert declared == tuple(devnet_dump.meta["expected_header_protocol_version"])
    if devnet_dump.profile in EXPECTED:
        assert declared == EXPECTED[devnet_dump.profile]
