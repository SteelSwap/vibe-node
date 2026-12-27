"""Chain-sync client traffic captured on the devnet, against the Haskell client's rules.

``tests/conformance/vectors/network/chainsync_client_<client>.jsonl`` is written by
``tests/conformance/network_oracle/capture_chainsync_client.py`` from a pcap of
one node-to-node connection to a Haskell 11.2.4 node: ``haskell`` when the
client is another Haskell node (this pins the rules on Haskell's own bytes),
``vibe`` when it is vibe-node. Until a devnet run freezes those files, every
test here skips.

Checks (ouroboros-consensus 88ae3dbc, ``MiniProtocol/ChainSync/Client.hs``, C
below; ouroboros-network f4bf3dd0 ``Protocol/ChainSync/Codec.hs``):

* every ``MsgFindIntersect`` re-encodes byte for byte through vibe's encoder:
  ``encodeList`` writes the points definite when empty, indefinite otherwise
  (Codec.hs:124-125, 204-207);
* its points are newest first and at most ``mkOffsets k k`` of them (C:2045-2049,
  sent by ``findIntersection``, C:1050-1081);
* the client asks for no header before the intersection reply, and after
  ``MsgIntersectNotFound`` it sends ``MsgDone`` (``terminate`` of
  ``ForkTooDeep``, C:1079-1081, 937-942);
* at most 300 requests are in flight, and once 300 are, the next request
  goes out with at most 200 in flight (``pipelineDecisionLowHighMark 200 300``,
  ouroboros-network protocols ``PipelineDecision.hs:171-227``, with the marks of
  cardano-diffusion ``NodeToNode.hs:218-221``).

The order across directions is the capture's, taken on the client's host, so
the in-flight counts are never above the client's own (see the capture
script): the bounds are sound.
"""

from __future__ import annotations

import json
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.network.block import ORIGIN
from vibe.cardano.network.chainsync import (
    MsgFindIntersect,
    decode_client_message,
    encode_find_intersect,
)
from vibe.cardano.network.chainsync_client import mk_offsets
from vibe.cardano.network.pipeline_decision import (
    CHAIN_SYNC_PIPELINING_HIGH_MARK,
    CHAIN_SYNC_PIPELINING_LOW_MARK,
)
from vibe.tools.conformance.divergences import require_frozen

pytestmark = [pytest.mark.conformance]

VECTORS = Path(__file__).parent / "vectors" / "network"
CLIENTS = ("haskell", "vibe")


def _load(client: str) -> tuple[dict, list[dict]]:
    path = VECTORS / f"chainsync_client_{client}.jsonl"
    if client == "vibe":  # Haskell's capture is frozen, so it never skips; vibe's is pending
        path = require_frozen(path, "a devnet run captures it (the module docstring)")
    rows = [json.loads(x) for x in path.read_text().splitlines() if x]
    meta = rows[0]
    assert meta["kind"] == "meta" and meta["client"] == client
    msgs = [r for r in rows[1:] if r["kind"] == "chain-sync"]
    assert msgs, f"no chain-sync messages in {path.name}"
    return meta, msgs


def _tag(row: dict) -> int:
    return cbor2.loads(bytes.fromhex(row["hex"]))[0]


@pytest.mark.parametrize("client", CLIENTS)
def test_find_intersect_bytes_are_encode_list(client: str) -> None:
    meta, msgs = _load(client)
    finds = [r for r in msgs if r["dir"] == "client" and _tag(r) == 4]
    assert finds, "no MsgFindIntersect captured"
    for r in finds:
        raw = bytes.fromhex(r["hex"])
        msg = decode_client_message(raw)
        assert isinstance(msg, MsgFindIntersect)
        assert encode_find_intersect(list(msg.points)) == raw
        pts = list(msg.points)
        assert len(pts) <= len(mk_offsets(meta["k"], meta["k"]))
        slots = [-1 if p == ORIGIN else p.slot for p in pts]
        if len(pts) == 2 and pts[0] == pts[1]:
            continue  # mkOffsets k 0 = [0, 0]: an empty fragment's anchor, twice
        assert all(a > b for a, b in zip(slots, slots[1:], strict=False)), slots


@pytest.mark.parametrize("client", CLIENTS)
def test_no_request_before_the_intersection_and_done_after_not_found(client: str) -> None:
    _meta, msgs = _load(client)
    intersected = False
    expect_done = False
    for r in msgs:
        tag = _tag(r)
        if r["dir"] == "server":
            if tag == 5:
                intersected = True
            elif tag == 6:
                expect_done = True
            continue
        if expect_done:
            assert tag == 7, "MsgIntersectNotFound must be followed by MsgDone"
            expect_done = False
        if tag == 0:
            assert intersected, "MsgRequestNext before any MsgIntersectFound"
        elif tag == 4:
            intersected = False


@pytest.mark.parametrize("client", CLIENTS)
def test_requests_in_flight_follow_the_low_high_marks(client: str) -> None:
    _meta, msgs = _load(client)
    in_flight = 0
    peak = 0
    after_high = False
    for r in msgs:
        tag = _tag(r)
        if r["dir"] == "client" and tag == 0:
            if after_high:
                assert in_flight <= CHAIN_SYNC_PIPELINING_LOW_MARK, in_flight
                after_high = False
            in_flight += 1
            peak = max(peak, in_flight)
            assert in_flight <= CHAIN_SYNC_PIPELINING_HIGH_MARK
            if in_flight == CHAIN_SYNC_PIPELINING_HIGH_MARK:
                after_high = True
        elif r["dir"] == "server" and tag in (2, 3):  # MsgRollForward, MsgRollBackward
            in_flight -= 1
            assert in_flight >= 0
    assert peak >= 1
