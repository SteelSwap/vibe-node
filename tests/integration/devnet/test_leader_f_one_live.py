"""Devnet acceptance for M7.3.6: the leader check with ``activeSlotsCoeff: 1``.

With ``f = 1`` Haskell's ``checkLeaderNatValue`` skips the threshold
(``activeSlotVal f == maxBound``, cardano-protocol 0.2.0.3,
``Cardano/Protocol/TPraos/BlockHeader.hs:383-385``): every VRF value leads, so
every pool leads every slot and the selected chain has a block in every slot.
vibe-node's ``consensus.protocol.leader.check_leader_nat_value`` does the same
(golden test ``test_active_slot_coeff_one_always_leads``). This test checks it end to end: a
devnet whose Shelley genesis sets ``activeSlotsCoeff: 1``, two Haskell
producers and a vibe-node producer, where

* the Haskell node's chain has no empty slot over 50 Praos headers, and
* when ``VIBE_DEVNET_VIBE_ISSUER_VK`` (vibe-node's cold verification key, hex)
  is set, some of those headers were issued by vibe-node, so Haskell adopted
  blocks vibe-node forged on its own leader verdict.

It needs a devnet started with that genesis; the shared devnet host is in use,
so the test is skipped until the coordinator schedules a slot.
"""

from __future__ import annotations

import os

import cbor2
import pytest

from vibe.cardano.network.chainsync import (
    MsgRollForward,
    decode_server_message,
    encode_find_intersect,
    encode_request_next,
)
from vibe.core.multiplexer.segment import MuxSegment

pytestmark = [
    pytest.mark.devnet,
    pytest.mark.skip(reason="needs a devnet slot (coordinator schedules)"),
]

CHAINSYNC_PROTOCOL_ID = 2
FIRST_PRAOS_ERA = 5  # CardanoEra.BABBAGE: the N2N header era index where Praos starts
WINDOW = 50


async def _request(bearer, payload: bytes):
    await bearer.write_segment(
        MuxSegment(
            timestamp=0, protocol_id=CHAINSYNC_PROTOCOL_ID, is_initiator=True, payload=payload
        )
    )
    return decode_server_message((await bearer.read_segment()).payload)


def _praos_header_body(n2n_header: bytes) -> list | None:
    """The Praos ``HeaderBody`` list of an N2N chain-sync header, or None before Babbage."""
    era, wrapped = cbor2.loads(n2n_header)
    if era < FIRST_PRAOS_ERA:
        return None
    header_body, _sig = cbor2.loads(wrapped.value)
    return header_body


@pytest.mark.timeout(300)
async def test_every_slot_has_a_block_and_vibe_blocks_are_adopted(handshaken_bearer) -> None:
    bearer = handshaken_bearer
    await _request(bearer, encode_find_intersect([]))
    await _request(bearer, encode_request_next())  # RollBackward to Origin

    bodies: list[list] = []
    while len(bodies) < WINDOW:
        msg = await _request(bearer, encode_request_next())
        if isinstance(msg, MsgRollForward):
            body = _praos_header_body(msg.header)
            if body is not None:
                bodies.append(body)

    slots = [body[1] for body in bodies]
    assert slots == list(range(slots[0], slots[0] + WINDOW)), "an empty slot with f = 1"

    vibe_vk = os.environ.get("VIBE_DEVNET_VIBE_ISSUER_VK")
    if vibe_vk:
        assert any(body[3] == bytes.fromhex(vibe_vk) for body in bodies)
