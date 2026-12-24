"""Devnet acceptance for M7.3.6: the leader check with ``activeSlotsCoeff: 1``.

With ``f = 1`` Haskell's ``checkLeaderNatValue`` skips the threshold
(``activeSlotVal f == maxBound``, cardano-protocol 0.2.0.3,
``Cardano/Protocol/TPraos/BlockHeader.hs:383-385``): every VRF value leads, so
every pool leads every slot and the selected chain has a block in every slot.
vibe-node's ``consensus.protocol.leader.check_leader_nat_value`` does the same
(golden test ``test_active_slot_coeff_one_always_leads``). This test checks the
Haskell side end to end on a devnet whose Shelley genesis sets
``activeSlotsCoeff: 1`` (``infra/devnet/scripts/run_f_one.sh``: two Haskell
producers, pools 1 and 2, and vibe-node as pool 3):

* haskell-node-1's whole chain, from its first Praos header to its tip, has a
  block in every slot, over at least ``WINDOW`` headers (enforced);
* when ``VIBE_DEVNET_VIBE_ISSUER_VK`` (pool 3's cold verification key, hex) is
  set, the number of those headers issued by vibe-node is printed (reported,
  not enforced). Whether Haskell adopts vibe-node's blocks also depends on the
  live node's interim nonce and stake sources (plan modules 3.3 wiring and
  3.11), which are outside 3.6.

That vibe-node forges on its own ``f = 1`` leader verdict without crashing
(brief item 3) is checked by ``run_f_one.sh`` from vibe-node's own log and
container state, not here. Without a devnet the ``devnet_chain`` fixture skips
this test (a failure under ``--require-oracles``).
"""

from __future__ import annotations

import os
from typing import Any

FIRST_PRAOS_ERA = 5  # CardanoEra.BABBAGE: the N2N header era index where Praos starts
WINDOW = 50


def test_every_slot_has_a_block_and_vibe_blocks_are_reported(
    devnet_dump: Any, devnet_chain: list[Any]
) -> None:
    f = devnet_dump.meta["active_slots_coeff"]
    assert f == 1, f"activeSlotsCoeff is {f}, not 1: run through infra/devnet/scripts/run_f_one.sh"
    headers = [h for h in devnet_chain if h.era >= FIRST_PRAOS_ERA]
    assert len(headers) >= WINDOW, f"only {len(headers)} Praos headers on haskell-node-1"

    slots = [h.slot for h in headers]
    empty = sorted(set(range(slots[0], slots[-1] + 1)) - set(slots))
    assert slots == list(range(slots[0], slots[0] + len(slots))), (
        f"f = 1 but slots {empty[:20]} of {slots[0]}..{slots[-1]} have no block"
    )

    vibe_vk = os.environ.get("VIBE_DEVNET_VIBE_ISSUER_VK")
    if vibe_vk:
        vk = bytes.fromhex(vibe_vk)
        by_vibe = [h.slot for h in headers if h.body[3] == vk]
        print(
            f"f=1 chain: {len(headers)} headers, slots {slots[0]}..{slots[-1]}; "
            f"vibe-node (pool 3) issued {len(by_vibe)}"
            + (f", first at slot {by_vibe[0]}" if by_vibe else "")
        )
