"""The N2N handshake byte for byte: vibe's pure server against a live Haskell 11.2.4 node.

``tests/conformance/vectors/network/n2n_handshake.json`` is a devnet capture
(module m7.7.4b, ``tests/conformance/network_oracle/capture_n2n_handshake.py``
under the devnet lock): raw ``MsgProposeVersions`` bytes sent to a Haskell
node's N2N port, one connection each, and what the node did: a reply (its
bytes), the connection ending with no reply (a decoder failure, the
5760-byte limit, or the 10 s ``timeLimitsHandshake`` for input cut short), or
no answer within the wait.

The first row is a version query: its ``MsgQueryReply`` is the node's own
table (``encodeVersions encodeData versions``, Handshake/Server.hs:36-38).
vibe's table is built with the same local fields (magic, diffusion mode,
peer sharing, and V16 if the node offers it), so that every other reply must
be byte-identical: "apart from local fields" is made exact this way.

Until the capture has run, the vectors are absent and every test here skips.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.network.handshake import api as hs
from vibe.cardano.network.handshake import codec as hc
from vibe.cardano.network.handshake import server as srv
from vibe.cardano.network.handshake.node_to_node_version import (
    NodeToNodeVersion,
    node_to_node_version_codec,
    node_to_node_version_data_codec,
)
from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PATH = Path(__file__).parent / "vectors" / "network" / "n2n_handshake.json"
DOC = json.loads(PATH.read_text()) if PATH.exists() else {}
ROWS = {r["label"]: r for r in DOC.get("rows", [])}

needs_capture = pytest.mark.skipif(
    not ROWS,
    reason="no n2n_handshake vectors yet: run "
    "tests/conformance/network_oracle/capture_n2n_handshake.py against a devnet Haskell node "
    "under the devnet lock",
)


def _haskell_local_versions():
    """Vibe's table with the Haskell node's local fields, read off its query reply."""
    reply = bytes.fromhex(ROWS["ping-query"]["reply_hex"])
    msg, _ = hc.decode_handshake_message(
        node_to_node_version_codec, hs.HandshakeState.StConfirm, reply
    )
    assert isinstance(msg, hs.MsgQueryReply)
    table = {v: node_to_node_version_data_codec.decode_data(v, t) for v, t in msg.versions.items()}
    data = table[NodeToNodeVersion.NodeToNodeV_15]
    v16 = table.get(NodeToNodeVersion.NodeToNodeV_16)
    return node_to_node_versions(
        data.network_magic,
        lambda _v, d: d,
        diffusion_mode=data.diffusion_mode,
        peer_sharing=data.peer_sharing,
        peras_flag=v16 is not None and bool(v16.peras_support),
        enable_in_development_versions=v16 is not None,
    )


@needs_capture
def test_capture_is_complete() -> None:
    assert "11.2.4" in DOC["node_version"]
    assert next(iter(ROWS)) == "ping-query"
    for r in ROWS.values():
        assert r["outcome"] in ("reply", "closed", "no_reply"), r["label"]


@needs_capture
def test_query_reply_is_the_node_table() -> None:
    """Vibe's own encoding of the derived table is the Haskell node's reply."""
    local = _haskell_local_versions()
    proposal = b"".join(bytes.fromhex(p) for p in ROWS["ping-query"]["payloads_hex"])
    assert (
        srv.run_n2n_handshake_server(proposal, local).reply.hex()
        == (ROWS["ping-query"]["reply_hex"])
    )


@needs_capture
@pytest.mark.parametrize("label", list(ROWS) or ["none"])
def test_vibe_answers_like_haskell(label: str) -> None:
    """Same bytes in, same answer out."""
    row = ROWS[label]
    local = _haskell_local_versions()
    data = b"".join(bytes.fromhex(p) for p in row["payloads_hex"])
    run = srv.run_n2n_handshake_server(data, local)
    if row["outcome"] == "reply":
        assert run.reply is not None, run.outcome
        assert run.reply.hex() == row["reply_hex"]
    elif row["outcome"] == "closed":
        assert run.reply is None
        if row["elapsed_s"] >= 9.0:
            # The 10 s time limit closed it: vibe's server is still waiting
            # for input (and its bearer runner applies the same limit).
            assert isinstance(run.outcome, srv.NeedMoreInput), run.outcome
        else:
            assert isinstance(run.outcome, (srv.DecodeFailure, srv.ExceededSizeLimit)), run.outcome
    else:
        pytest.fail(f"the Haskell node neither answered nor closed: {row}")


@needs_capture
def test_v16_proposal_decodes() -> None:
    """The V16 5-field entry the node was offered decodes per the v16 CDDL."""
    data = bytes.fromhex(ROWS["v16-only"]["payloads_hex"][0])
    msg, _ = hc.decode_handshake_message(
        node_to_node_version_codec, hs.HandshakeState.StPropose, data
    )
    v16 = NodeToNodeVersion.NodeToNodeV_16
    assert not isinstance(node_to_node_version_data_codec.decode_data(v16, msg.versions[v16]), str)
