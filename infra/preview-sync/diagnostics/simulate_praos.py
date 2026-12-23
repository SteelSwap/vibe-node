"""Offline praos-state simulation against the REVERTED bootstrap.

Runs ``bootstrap_praos_nonce`` against the Mithril snapshot to materialize
the anchor PraosState at ~epoch 1254, then walks vibe-node's own immutable
DB (``/data/immutable``, which extends past the Mithril tip via live sync)
forward through every block to ~epoch 1319. Records ``epoch_nonce`` at
every epoch boundary so the trace can be diffed against Koios.

The Mithril snapshot at ``/mithril/db/immutable`` is the Haskell archive
layout (``NNNNN.chunk`` + ``NNNNN.primary`` + ``NNNNN.secondary``), so the
legacy sync ``bootstrap_praos_nonce`` is what gets exercised by run.py
in production. That is the function whose three-way era branch we just
restored, and that branch is the unit under test here.

After the bootstrap returns, the simulation continues forward through
vibe-node's own ImmutableDB (``chunks/*.dat`` + ``primary/*.idx`` +
``secondary/*.idx``) using ``reupdate_praos_state`` per block and
``tick_praos_state`` at every epoch boundary — i.e. the same code path
the live node uses, so divergence localizes to either the bootstrap or
the per-block evolution.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import struct
import sys
import traceback
from pathlib import Path

GENESIS_PATH = Path("/genesis/shelley-genesis.json")
MITHRIL_IMMUTABLE_DIR = Path("/mithril/db/immutable")
VIBE_DATA_DIR = Path("/data")
VIBE_IMMUTABLE_DIR = VIBE_DATA_DIR / "immutable"
EPOCH_LENGTH = 86400
SECURITY_PARAM = 432
ACTIVE_SLOT_COEFF = 0.05
TARGET_FINAL_EPOCH = 1320  # walk through every block — final state at 1319


def _genesis_hash() -> bytes:
    return hashlib.blake2b(GENESIS_PATH.read_bytes(), digest_size=32).digest()


async def main() -> None:
    from vibe.cardano.consensus.praos_state import (
        NEUTRAL,
        PraosState,
        reupdate_praos_state,
        tick_praos_state,
    )
    from vibe.cardano.consensus.hardfork.cardano.eras import block_tag_of_era
    from vibe.cardano.serialization.block import decode_block_header
    from vibe.cardano.storage.immutable import ImmutableDB
    from vibe.cardano.sync.mithril import bootstrap_praos_nonce

    genesis_hash = _genesis_hash()
    print(f"[sim] genesis_hash={genesis_hash.hex()[:16]}...", flush=True)

    # ----- Phase 1: bootstrap against the Mithril snapshot (REVERTED path) -----
    print(
        f"[sim] running bootstrap_praos_nonce against {MITHRIL_IMMUTABLE_DIR}",
        flush=True,
    )
    state: PraosState = bootstrap_praos_nonce(
        immutable_dir=MITHRIL_IMMUTABLE_DIR,
        genesis_hash=genesis_hash,
        epoch_length=EPOCH_LENGTH,
        security_param=SECURITY_PARAM,
        active_slot_coeff=ACTIVE_SLOT_COEFF,
    )
    anchor_epoch = state.current_epoch
    anchor_nonce_hex = state.epoch_nonce.hex()
    print(
        f"[sim] BOOTSTRAP -> epoch={anchor_epoch} "
        f"epoch_nonce={anchor_nonce_hex}",
        flush=True,
    )

    # ----- Phase 2: walk vibe-node's own immutable DB forward to epoch 1319 -----
    db = ImmutableDB(str(VIBE_IMMUTABLE_DIR), epoch_size=EPOCH_LENGTH)
    tip_slot = db._tip_slot
    tip_hash = db._tip_hash
    print(
        f"[sim] vibe immutable tip slot={tip_slot} "
        f"hash={tip_hash.hex()[:16] if tip_hash else None}",
        flush=True,
    )

    # Walk from genesis of vibe-node's immutable DB; we then ignore every
    # block at-or-before the anchor's last_slot. We need to bridge between
    # the Mithril tip and vibe-node's first stored block — which may
    # overlap. Iterating the full vibe DB and gating by epoch is the
    # simplest correctness-preserving approach.
    start_key = b"\x00" * 8 + b"\x00" * 32

    per_epoch_trace: dict[int, str] = {anchor_epoch: anchor_nonce_hex}
    blocks_walked = 0
    blocks_skipped_pre_anchor = 0
    skipped_decode = 0
    errors: list[str] = []
    last_slot = -1
    last_era = -1

    # Block iteration over the vibe immutable DB.
    block_items = db.iter_from_blocking(start_key)
    print(
        f"[sim] iter_from_blocking returned {len(block_items)} blocks",
        flush=True,
    )

    # We must not double-apply blocks already absorbed by the Mithril
    # bootstrap. The Mithril and vibe DBs typically OVERLAP. Use slot
    # comparison against the Mithril tip (anchor walks all the way through
    # the Mithril tip). bootstrap_praos_nonce doesn't expose its final
    # slot, but the anchor epoch is locked-in. Apply the rule: skip any
    # block whose slot <= mithril_tip_slot. We discover mithril_tip_slot
    # by reading the last secondary index entry's slot field.
    mithril_tip_slot = _read_mithril_tip_slot()
    print(f"[sim] mithril_tip_slot={mithril_tip_slot}", flush=True)

    for key, cbor_bytes in block_items:
        slot_hint = struct.unpack(">Q", key[:8])[0] if len(key) >= 8 else -1

        if slot_hint <= mithril_tip_slot:
            blocks_skipped_pre_anchor += 1
            continue

        if cbor_bytes:
            b0 = cbor_bytes[0]
            if b0 in (0xC0, 0xC1):
                continue
            if (
                b0 == 0x82
                and len(cbor_bytes) >= 2
                and cbor_bytes[1] in (0x00, 0x01)
            ):
                continue

        try:
            hdr = decode_block_header(cbor_bytes)
        except NotImplementedError:
            continue
        except Exception as exc:
            errors.append(
                f"decode_fail slot={slot_hint} {type(exc).__name__}: {exc}"
            )
            skipped_decode += 1
            continue

        era_tag = block_tag_of_era(hdr.era)  # hdr.era is the CardanoEras index
        slot = hdr.slot
        prev_hash = hdr.prev_hash if hdr.prev_hash else NEUTRAL
        vrf_output = getattr(hdr, "vrf_output", None) or b""
        if isinstance(vrf_output, (list, tuple)) and len(vrf_output) >= 2:
            vrf_output = (
                vrf_output[1]
                if isinstance(vrf_output[1], bytes)
                else vrf_output[0]
            )
        if not vrf_output or len(vrf_output) != 64:
            errors.append(
                f"bad_vrf slot={slot} era={era_tag} len={len(vrf_output)}"
            )
            continue

        block_epoch = slot // EPOCH_LENGTH
        while block_epoch > state.current_epoch:
            state = tick_praos_state(state, state.current_epoch + 1)
            per_epoch_trace[state.current_epoch] = state.epoch_nonce.hex()
            print(
                f"[sim] TICK -> epoch={state.current_epoch} "
                f"epoch_nonce={state.epoch_nonce.hex()}",
                flush=True,
            )
            if state.current_epoch >= TARGET_FINAL_EPOCH:
                break

        if state.current_epoch >= TARGET_FINAL_EPOCH:
            break

        block_hash = key[8:40] if len(key) >= 40 else b"\x00" * 32
        state = reupdate_praos_state(
            state=state,
            slot=slot,
            block_hash=block_hash,
            prev_hash=prev_hash,
            vrf_output=vrf_output,
        )
        blocks_walked += 1
        last_slot = slot
        last_era = era_tag

        if blocks_walked % 20000 == 0:
            print(
                f"[sim] progress blocks={blocks_walked} slot={slot} "
                f"epoch={state.current_epoch}",
                flush=True,
            )

    result = {
        "anchor_epoch": anchor_epoch,
        "anchor_epoch_nonce": anchor_nonce_hex,
        "per_epoch_trace": {str(k): v for k, v in per_epoch_trace.items()},
        "final_epoch_reached": state.current_epoch,
        "final_nonce": state.epoch_nonce.hex(),
        "final_state": {
            "epoch_nonce": state.epoch_nonce.hex(),
            "evolving_nonce": state.evolving_nonce.hex(),
            "candidate_nonce": state.candidate_nonce.hex(),
            "lab_nonce": state.lab_nonce.hex(),
            "last_epoch_block_nonce": state.last_epoch_block_nonce.hex(),
            "current_epoch": state.current_epoch,
        },
        "blocks_walked": blocks_walked,
        "blocks_skipped_pre_anchor": blocks_skipped_pre_anchor,
        "skipped_decode": skipped_decode,
        "last_slot": last_slot,
        "last_era": last_era,
        "vibe_immutable_tip_slot": tip_slot,
        "mithril_tip_slot": mithril_tip_slot,
        "errors": errors[:30],
    }
    print("===SIM_RESULT_JSON_BEGIN===", flush=True)
    print(json.dumps(result, indent=2), flush=True)
    print("===SIM_RESULT_JSON_END===", flush=True)


def _read_mithril_tip_slot() -> int:
    """Read the last block's slot from the highest-numbered Mithril secondary index.

    Haskell secondary entries are 56 bytes:
        blockOffset    Word64 BE  (8)
        headerOffset   Word16 BE  (2)
        headerSize     Word16 BE  (2)
        checksum       Word32 BE  (4)
        headerHash     32 bytes
        blockOrEBB     Word64 BE  (8)   <-- slot for blocks
    """
    secondary_files = sorted(MITHRIL_IMMUTABLE_DIR.glob("*.secondary"))
    if not secondary_files:
        return -1
    last = secondary_files[-1]
    data = last.read_bytes()
    if len(data) < 56:
        return -1
    last_entry = data[-56:]
    block_or_ebb = struct.unpack(">Q", last_entry[-8:])[0]
    return block_or_ebb


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
