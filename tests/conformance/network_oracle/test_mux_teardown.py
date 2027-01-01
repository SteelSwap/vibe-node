"""Same adversarial script, vibe-node and Haskell: which connections are torn down.

Each script of ``mux_peer.SCRIPTS`` handshakes, sends raw SDUs, and watches
the connection. What Haskell must do is read off its mux
(ouroboros-network f4bf3dd0, network-mux/src/Network/Mux/):

* an SDU for a mini-protocol the connection does not run is
  ``UnknownMiniProtocol`` (Ingress.hs:130), and peer sharing (10) is not run
  unless the handshake agreed ``PeerSharingEnabled``
  (cardano-diffusion NodeToNode.hs:325-333);
* an SDU for a direction the connection does not run is ``InitiatorOnly``
  (Ingress.hs:131-132): an initiator-only connection runs only the
  responder direction on the inbound side (framework Mux.hs:319-327);
* an SDU that takes a mini-protocol's ingress queue past its
  ``maximumIngressQueue`` is ``IngressQueueOverRun`` (Ingress.hs:146-161);
  keep-alive's budget is 1,416 bytes (cardano-diffusion NodeToNode.hs:497-500),
  so one 4,098-byte SDU of valid pings overruns it (valid, so that only the
  budget, not a decoder failure, can end the connection);
* a zero-length SDU is ``SDUDecodeError "short SDU"`` (Codec.hs:75-83);
* the handshake ran on the bearer before the mux existed, so after it an SDU
  on mini-protocol 0 is ``UnknownMiniProtocol`` too (framework
  ConnectionHandler.hs:455-458);

and each fails the whole mux (Mux.hs:637-660), after which the connection
handler closes the socket. A valid keep-alive message keeps the connection.

Three layers of evidence:

1. ``test_vibe_node_*``: vibe-node's real N2N listener against the source
   expectation (always runs).
2. ``test_recorded_haskell_*``: the outcomes ``capture_mux_teardown.py``
   recorded from a Haskell 11.2.4 node on the devnet
   (``vectors/mux_teardown.json``, frozen: a ``golden`` test, never skipped).
3. ``test_live_haskell_*``: the same scripts against a live Haskell node
   (skips unless ``VIBE_HASKELL_N2N`` and ``VIBE_HASKELL_MAGIC`` are set).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import mux_peer
import pytest

from vibe.core.multiplexer import Bearer, IngressQueueOverRun, Multiplexer

VECTORS = Path(__file__).parent / "vectors" / "mux_teardown.json"
_IDS = [s.name for s in mux_peer.SCRIPTS]


def _recorded() -> dict[str, dict]:
    doc = json.loads(VECTORS.read_text())
    return {r["script"]: r for r in doc["results"]}


@pytest.mark.parametrize("script", mux_peer.SCRIPTS, ids=_IDS)
async def test_vibe_node_matches_the_haskell_mux(vibe_n2n_target, script) -> None:
    t = vibe_n2n_target
    result = await mux_peer.run_script(t.host, t.port, t.magic, script, settle=2.0)
    assert result["handshake"] == "accepted", result
    assert result["torn_down"] is script.expect_teardown, (script.name, script.haskell_ref, result)


@pytest.mark.golden  # frozen Haskell outcomes (m7.0.15: frozen evidence never skips)
@pytest.mark.parametrize("script", mux_peer.SCRIPTS, ids=_IDS)
def test_recorded_haskell_outcome_matches_the_source(script) -> None:
    rec = _recorded()[script.name]
    assert rec.get("handshake") == "accepted", rec
    assert rec["torn_down"] is script.expect_teardown, (script.name, script.haskell_ref, rec)


@pytest.mark.oracle
@pytest.mark.parametrize("script", mux_peer.SCRIPTS, ids=_IDS)
async def test_live_haskell_matches_the_source(haskell_n2n_target, script) -> None:
    t = haskell_n2n_target
    result = await mux_peer.run_script(t.host, t.port, t.magic, script)
    assert result["handshake"] == "accepted", result
    assert result["torn_down"] is script.expect_teardown, (script.name, script.haskell_ref, result)


async def test_a_vibe_mux_with_the_haskell_keep_alive_budget_tears_down_on_the_flood() -> None:
    """The flood script against a bare vibe mux given Haskell's keep-alive budget.

    vibe-node's own listener registers the budgets of the nodeToNodeProtocols
    table (M7.7.4, ``vibe.cardano.network.node_to_node``); this target isolates
    the mux: given keep-alive's 1,416 bytes, it fails with IngressQueueOverRun
    and closes the connection, as Haskell's does. The handshake runs on the
    bearer before the mux exists, as the node's listener runs it
    (``runHandshakeServer``, framework Handshake.hs:238-277).
    """
    from vibe.cardano.network.handshake import api as hs_api
    from vibe.cardano.network.handshake import server as hs_server
    from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
    from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions

    versions = node_to_node_versions(
        42, lambda _v, agreed: agreed, peer_sharing=PeerSharing.DISABLED
    )
    failures: list[BaseException] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        bearer = Bearer(reader, writer)
        mux: Multiplexer | None = None
        try:
            run = await hs_server.run_handshake_server_on_bearer(
                bearer, lambda data: hs_server.run_n2n_handshake_server(data, versions)
            )
            assert isinstance(run.outcome, hs_api.HandshakeNegotiationResult), run.outcome
            mux = Multiplexer(bearer, is_initiator=False)
            mux.add_protocol_pair(mux_peer.KEEP_ALIVE, mux_peer.HASKELL_KEEP_ALIVE_INGRESS_LIMIT)
            await mux.run()
        except Exception as exc:  # the mux failure under test
            failures.append(exc)
        finally:
            if mux is not None:
                await mux.close()
            else:
                writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        flood = next(s for s in mux_peer.SCRIPTS if s.name == "keep-alive-ingress-flood")
        result = await mux_peer.run_script("127.0.0.1", port, 42, flood, settle=2.0)
    finally:
        server.close()
        await server.wait_closed()
    assert result["torn_down"] is True, result
    assert len(failures) == 1 and isinstance(failures[0], IngressQueueOverRun)
    assert failures[0].num == mux_peer.KEEP_ALIVE
