"""Per-block praos-state walker for divergence diagnosis.

Loads the persisted PraosState at start of current epoch (1322), walks the
FIRST 100 blocks of the epoch from vibe-node's own ImmutableDB, prints
(slot, vrf_output[:16], evolving_nonce[:16], candidate_nonce[:16],
lab_nonce[:16]) after each block, then compares the final state to
the Haskell relay's known-correct snapshot at the current tip.

Strategy:
  - The persisted cache (praos_state.cache.json) reflects vibe-node's
    CURRENT state at the live tip.
  - We can't time-travel back to "epoch 1322 start" state directly, but
    we CAN: take the persisted state at the 1321->1322 tick (epoch_nonce,
    candidate, last_epoch_block_nonce all match the Haskell relay per audit), then
    construct an effective epoch-1322-start state and replay from there.
  - Specifically: at epoch boundary 1321->1322, evolving = candidate
    (reset implicit via the freeze rule -- new epoch starts and the
    first block resets evolving to combine(prev_evolving, vrf_val).
    Actually NO -- Haskell carries evolving over, doesn't reset.

  - So: we cannot reconstruct the "evolving at tick time" without
    the Haskell relay's snapshot at that exact boundary.

Alternative diagnosis (this script):
  - Load CURRENT state from praos_state.cache.json.
  - Compare against the Haskell relay's current snapshot.
  - Walk the LAST N blocks (most recent) and see what evolving SHOULD
    have been if we'd applied them correctly.
  - Specifically: if we set state.evolving = haskell_evolving_at_block_N,
    then apply blocks N+1..tip, do we get the Haskell relay's evolving at tip?
"""

from __future__ import annotations

import asyncio
import json
import struct
import sys
import traceback
from pathlib import Path

GENESIS_PATH = Path("/genesis/shelley-genesis.json")
VIBE_DATA_DIR = Path("/data")
VIBE_IMMUTABLE_DIR = VIBE_DATA_DIR / "immutable"
EPOCH_LENGTH = 86400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05
CONWAY_WINDOW = 34560  # ceil(4k/f)

# Haskell relay ground-truth snapshot at slot 114280153 (epoch 1322, slotInEpoch 59353):
HASKELL_REF = {
    "epoch_nonce": "340009f4d59a0d793cd8b20f6dbd1b252d5f2fa8e49d0abddc34cb5f42e7bddf",
    "evolving_nonce": "bb3ff9a0bc65e00c89ef9e8b7535b22f7dc5d8fad33bcfbca4b72d88ffa940cb",
    "candidate_nonce": "60f7f4b34fb1844f0139120d15d47dce7ca9a1bb53c65b610b4c16661fc28d95",
    "lab_nonce": "cdda24efc453b48c0eafeef4af26f4bbffdee7f6bd87bbd64d184140d927ffbf",
    "last_epoch_block_nonce": "525f0b5f6725d87ed1abcf691bde3f8fa88d4515ae4e4586010edc6772b14cc1",
    "last_slot": 114280153,
}

EPOCH_1322_START_SLOT = 1322 * EPOCH_LENGTH  # 114220800
# Freeze boundary for 1322: slot + 34560 < (1322+1)*86400 = 114307200
# So freeze when slot >= 114307200 - 34560 = 114272640 (slotInEpoch 51840)
FREEZE_BOUNDARY_SLOT = 1323 * EPOCH_LENGTH - CONWAY_WINDOW  # 114272640


async def main() -> None:
    from vibe.cardano.consensus.praos_state import (
        NEUTRAL,
        PraosState,
        reupdate_praos_state,
    )
    from vibe.cardano.crypto.vrf import vrf_nonce_value
    from vibe.cardano.serialization.block import decode_block_header
    from vibe.cardano.storage.immutable import ImmutableDB

    # ----- Phase 1: dump current vs the Haskell relay and compute XOR diffs -----
    cache_path = VIBE_DATA_DIR / "praos_state.cache.json"
    cache = json.loads(cache_path.read_text())
    print("=== CURRENT STATE COMPARISON ===")
    for field in (
        "epoch_nonce",
        "evolving_nonce",
        "candidate_nonce",
        "lab_nonce",
        "last_epoch_block_nonce",
    ):
        vibe_hex = cache[field]
        obs_hex = HASKELL_REF[field]
        match = "OK" if vibe_hex == obs_hex else "DIFF"
        if vibe_hex != obs_hex:
            vibe_b = bytes.fromhex(vibe_hex)
            obs_b = bytes.fromhex(obs_hex)
            xor_b = bytes(a ^ b for a, b in zip(vibe_b, obs_b))
            ham = sum(bin(x).count("1") for x in xor_b)
            print(
                f"  {field:25s} {match}  vibe={vibe_hex[:16]}.. obs={obs_hex[:16]}..  hamming={ham}/256"
            )
        else:
            print(f"  {field:25s} {match}  {vibe_hex[:16]}..")
    print(f"  vibe current_epoch={cache['current_epoch']}")
    print()

    # ----- Phase 2: walk first 100 blocks of epoch 1322 -----
    db = ImmutableDB(str(VIBE_IMMUTABLE_DIR), epoch_size=EPOCH_LENGTH)
    tip_slot = db._tip_slot
    print("=== WALK FIRST 100 BLOCKS OF EPOCH 1322 ===")
    print(f"vibe tip_slot={tip_slot}")
    print(f"epoch_1322_start_slot={EPOCH_1322_START_SLOT}")
    print(f"freeze_boundary_slot={FREEZE_BOUNDARY_SLOT} (slotInEpoch=51840)")
    print()

    # Construct a "reset" state for epoch 1322 start using HASKELL_REF's snapshot
    # of post-tick fields and a NEUTRAL evolving baseline. This gives us a
    # ground-truth anchor we can walk forward and compare against the Haskell relay's
    # final values.
    #
    # However, we DON'T know the Haskell relay's epoch-1322-start evolving/candidate.
    # Best we can do: anchor on vibe's persisted state AT EPOCH START, but
    # we don't have that either. Instead: start from vibe's CURRENT state
    # walking BACKWARD is impossible (blake2b is one-way).
    #
    # Practical diagnosis: just print per-block evolution from epoch start
    # using a NEUTRAL anchor to characterize per-block evolution math; the
    # absolute values won't match the Haskell relay, but the RELATIVE divergence
    # pattern (freeze on/off, hash-chain length) is testable.

    start_key = struct.pack(">Q", EPOCH_1322_START_SLOT) + b"\x00" * 32
    block_items = db.iter_from_blocking(start_key)
    print(f"iter returned {len(block_items)} blocks in epoch 1322")

    # Use NEUTRAL anchor to characterize per-block evolution math
    anchor_state = PraosState(
        epoch_nonce=bytes.fromhex(HASKELL_REF["epoch_nonce"]),
        evolving_nonce=NEUTRAL,
        candidate_nonce=NEUTRAL,
        lab_nonce=NEUTRAL,
        last_epoch_block_nonce=bytes.fromhex(HASKELL_REF["last_epoch_block_nonce"]),
        current_epoch=1322,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
        randomness_stabilisation_window=CONWAY_WINDOW,
    )

    state = anchor_state
    n_walked = 0
    freeze_crossed = False
    first_freeze_slot = None
    last_pre_freeze_evolving = None
    final_after_walk = None

    for idx, (key, cbor_bytes) in enumerate(block_items):
        slot = struct.unpack(">Q", key[:8])[0]
        block_hash = key[8:40]

        if cbor_bytes and cbor_bytes[0] in (0xC0, 0xC1):
            continue
        try:
            hdr = decode_block_header(cbor_bytes)
        except NotImplementedError:
            continue
        except Exception as exc:
            print(f"  skip slot={slot} decode_err={type(exc).__name__}: {exc}")
            continue

        vrf_output = getattr(hdr, "vrf_output", None) or b""
        if isinstance(vrf_output, (list, tuple)) and len(vrf_output) >= 2:
            vrf_output = vrf_output[1] if isinstance(vrf_output[1], bytes) else vrf_output[0]
        if not vrf_output or len(vrf_output) != 64:
            print(f"  skip slot={slot} bad_vrf len={len(vrf_output)}")
            continue

        prev_hash = hdr.prev_hash if hdr.prev_hash else NEUTRAL
        prev_state = state
        state = reupdate_praos_state(
            state=state,
            slot=slot,
            block_hash=block_hash,
            prev_hash=prev_hash,
            vrf_output=vrf_output,
        )

        in_freeze = slot >= FREEZE_BOUNDARY_SLOT
        if in_freeze and not freeze_crossed:
            freeze_crossed = True
            first_freeze_slot = slot
            last_pre_freeze_evolving = prev_state.evolving_nonce
            cand_eq_evolving = state.candidate_nonce == prev_state.candidate_nonce
            print(
                f"  *** FREEZE BOUNDARY CROSSED at slot={slot} "
                f"slotInEpoch={slot - EPOCH_1322_START_SLOT}  "
                f"candidate_frozen={cand_eq_evolving}"
            )

        nval = vrf_nonce_value(vrf_output)
        if n_walked < 100 or in_freeze and (slot < FREEZE_BOUNDARY_SLOT + 5):
            print(
                f"  blk#{n_walked:3d} slot={slot} slotInEp={slot - EPOCH_1322_START_SLOT:5d} "
                f"vrf={vrf_output[:8].hex()} nval={nval[:8].hex()} "
                f"ev={state.evolving_nonce[:8].hex()} cand={state.candidate_nonce[:8].hex()} "
                f"lab={state.lab_nonce[:8].hex()}"
            )
        n_walked += 1
        final_after_walk = state

        if n_walked >= 100 and not freeze_crossed:
            # Continue walking but suppress prints; we still want the final state
            pass

    print()
    print("=== WALK FINAL ===")
    print(f"blocks_walked={n_walked}")
    if final_after_walk is not None:
        print(f"final.evolving = {final_after_walk.evolving_nonce.hex()}")
        print(f"final.candidate= {final_after_walk.candidate_nonce.hex()}")
        print(f"final.lab      = {final_after_walk.lab_nonce.hex()}")
        # Compare candidate to the Haskell relay's candidate (the Haskell relay's candidate is
        # frozen as of the freeze boundary; if our freeze boundary matches
        # and the per-block math is correct, our candidate SHOULD equal
        # the Haskell relay's candidate XOR a constant offset due to differing anchor).
        # In fact: candidate = combine(anchor_candidate, vrf_chain_up_to_freeze)
        # If anchor differs, candidate differs. Can't directly compare unless
        # we anchor on the Haskell relay's actual epoch-start evolving (unknown).

    # ----- Phase 3: structural check of freeze logic -----
    print()
    print("=== FREEZE LOGIC SANITY ===")
    # Confirm: for any slot in [114272640, 114307200), freeze condition triggers
    test_state = anchor_state
    for test_slot in [
        EPOCH_1322_START_SLOT,
        FREEZE_BOUNDARY_SLOT - 1,
        FREEZE_BOUNDARY_SLOT,
        FREEZE_BOUNDARY_SLOT + 1,
    ]:
        first_next = (test_state.current_epoch + 1) * EPOCH_LENGTH
        slot_in_window = (test_slot + CONWAY_WINDOW) < first_next
        print(
            f"  slot={test_slot}  slot+window={test_slot + CONWAY_WINDOW}  "
            f"first_next={first_next}  inside_window(non-frozen)={slot_in_window}"
        )

    print()
    print("===DIAG_RESULT_JSON_BEGIN===")
    print(
        json.dumps(
            {
                "blocks_walked": n_walked,
                "freeze_crossed": freeze_crossed,
                "first_freeze_slot": first_freeze_slot,
                "current_state_diff": {
                    field: {
                        "vibe": cache[field],
                        "haskell": HASKELL_REF[field],
                        "matches": cache[field] == HASKELL_REF[field],
                    }
                    for field in (
                        "epoch_nonce",
                        "evolving_nonce",
                        "candidate_nonce",
                        "lab_nonce",
                        "last_epoch_block_nonce",
                    )
                },
            },
            indent=2,
        )
    )
    print("===DIAG_RESULT_JSON_END===")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
