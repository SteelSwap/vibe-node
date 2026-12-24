"""Block forging loop -- VRF leader election and block production.

Runs as an OS thread (not async). Uses threading.Event for slot timing
and block arrival notification. Acquires RWLock on ChainDB and
NodeKernel for thread-safe access to shared state.

Haskell references:
    - Ouroboros.Consensus.Node (forgeBlock)
    - Ouroboros.Consensus.Shelley.Node.Forging (forgeShelleyBlock)
    - The Haskell forge thread blocks on blockProcessed TMVar.

Spec references:
    - Ouroboros Praos paper, Section 4 -- protocol execution
"""

from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
from datetime import UTC, datetime
from fractions import Fraction
from typing import Any

from .config import NodeConfig

__all__ = ["forge_loop"]

logger = logging.getLogger(__name__)


def forge_loop(
    config: NodeConfig,
    slot_config: Any,
    shutdown_event: threading.Event,
    block_received_event: threading.Event,
    chain_db: Any = None,
    node_kernel: Any = None,
    mempool: Any = None,
    peer_tip_tvar: Any = None,
) -> None:
    """Slot-by-slot leader check and block forging loop.

    Runs as a regular OS thread function (NOT async). Wakes on either
    the next slot boundary or when a new block arrives from a peer.

    Haskell ref:
        ``Ouroboros.Consensus.Node.forgeBlock``
        The Haskell forge thread uses STM to block on blockProcessed.
        We use threading.Event.wait(timeout) for the same effect.
    """
    if config.pool_keys is None:
        return

    import hashlib

    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.protocol.leader import check_leader_value, mk_input_vrf
    from vibe.cardano.consensus.protocol.praos import PraosIsLeader
    from vibe.cardano.consensus.slot_arithmetic import (
        slot_to_wall_clock,
        wall_clock_to_slot,
    )
    from vibe.cardano.crypto.kes import kes_derive_vk, kes_update
    from vibe.cardano.crypto.ocert import slot_to_kes_period
    from vibe.cardano.crypto.vrf import (
        CertifiedVRF,
        vrf_leader_value,
        vrf_proof_to_hash,
        vrf_prove,
    )
    from vibe.cardano.forge.block import forge_block
    from vibe.cardano.ledger.core.base_types import (
        NEUTRAL_NONCE,
        Nonce,
        PositiveUnitInterval,
        mk_active_slot_coeff,
    )
    from vibe.cardano.serialization import legacy_cbor

    pool_keys = config.pool_keys

    # The credentials were read and checked at startup by
    # read_leader_credentials (Protocol/Shelley.hs:157-269); nothing is
    # generated or signed here.
    kes_sk = pool_keys.kes_sk
    kes_vk = kes_derive_vk(kes_sk)
    ocert = pool_keys.ocert

    # The epoch nonce comes only from the kernel's chain-dependent state; there
    # is no stand-in value to forge with.
    if node_kernel is None:
        raise ValueError("forge_loop needs the node kernel: it holds the epoch nonce")
    epoch_nonce = node_kernel.epoch_nonce.value

    pool_id = hashlib.blake2b(pool_keys.cold_vk, digest_size=28).digest()
    if node_kernel.stake_distribution:
        pool_stake = node_kernel.stake_distribution.get(pool_id, 0)
        total_stake = sum(node_kernel.stake_distribution.values())
        relative_stake = (
            Fraction(pool_stake) / Fraction(total_stake) if total_stake > 0 else Fraction(0)
        )
    else:
        # No stake distribution available yet. On devnets with genesis
        # delegates, this is seeded at init. On public testnets, the
        # delegation tracking populates it at epoch boundaries.
        # Default to 0 — don't forge until we know our real stake.
        # The forge loop is never elected (sigma 0) until
        # stake_tvar is populated.
        relative_stake = Fraction(0)

    # praosLeaderF: the genesis activeSlotsCoeff as a PositiveUnitInterval
    # (mkActiveSlotCoeff, BaseTypes.hs:742-756). Interim: the config holds a
    # float, read back through its shortest decimal form (0.05 -> 1/20); plan
    # module 3.7 reads the genesis value exactly.
    f_bounded = PositiveUnitInterval.bound_rational(Fraction(str(config.active_slot_coeff)))
    if f_bounded is None:
        raise ValueError(f"activeSlotsCoeff {config.active_slot_coeff} is not in (0, 1]")
    leader_f = mk_active_slot_coeff(f_bounded)

    # KES evolution
    slots_per_kes = config.slots_per_kes_period
    current_slot = wall_clock_to_slot(datetime.now(UTC), slot_config)
    current_kes_period = (
        slot_to_kes_period(
            current_slot,
            slots_per_kes_period=slots_per_kes,
        )
        - ocert.kes_period_start
    )

    if current_kes_period < 0:
        current_kes_period = 0
    if current_kes_period > 0:
        for p in range(current_kes_period):
            evolved = kes_update(kes_sk, p)
            if evolved is None:
                logger.error("KES key expired at period %d", p)
                return
            kes_sk = evolved

    _current_kes_period = current_kes_period

    # Read initial tip
    prev_block_number = 0
    prev_header_hash: bytes | None = None
    if chain_db is not None:
        with chain_db._lock.read():
            if chain_db._tip is not None:
                prev_header_hash = chain_db._tip.block_hash
                prev_block_number = chain_db._tip.block_number

    blocks_forged = 0
    last_checked_slot = -1  # Track last slot we checked to avoid duplicates

    logger.info(
        "Forge loop started (stake=%.2f%%, kes_period=%d)",
        float(relative_stake) * 100,
        _current_kes_period,
        extra={
            "event": "forge.started",
            "vrf_vk": pool_keys.vrf_vk.hex()[:16],
            "kes_vk": kes_vk.hex()[:16],
            "relative_stake_pct": float(relative_stake) * 100,
            "kes_period": _current_kes_period,
        },
    )

    # ---------------------------------------------------------------
    # Wait for initial peer sync before forging
    # ---------------------------------------------------------------
    # NOT in Haskell (FORGE-6 gate 1, kept as a recorded interim
    # deviation): forkBlockForging (NodeKernel.hs:539-564) runs forge on
    # knownSlotWatcher for every slot, which waits only for the wall clock.
    # Haskell does not fork at startup because its connection manager
    # reuses a peer's inbound duplex connection for the outbound peer, so
    # it syncs as soon as any peer connects. vibe-node syncs only over its
    # own outbound connections; without this gate it forged alone for more
    # than k slots on the 2026-12-24 f = 1 devnet run and could never
    # rejoin Haskell's chain. Remove it once duplex reuse lands (NET-15,
    # card pending). Gap entry: docs/specs/gaps/block_production.md ("the
    # forge loop skips slots that Haskell's forge loop checks").
    if peer_tip_tvar is not None and chain_db is not None:
        logger.info("Forge loop waiting for initial peer sync...")
        while not shutdown_event.is_set():
            peer_bn = peer_tip_tvar.value
            our_tip = chain_db.tip_tvar.value
            our_bn = our_tip.block_number if our_tip is not None else 0
            if peer_bn > 0 and our_bn >= peer_bn:
                logger.info(
                    "Forge loop: synced with peers (our_bn=%d peer_bn=%d), starting",
                    our_bn,
                    peer_bn,
                )
                break
            # Check every 200ms; block-fetch brings us up to speed
            block_received_event.wait(timeout=0.2)
            block_received_event.clear()

    # TraceNoLedgerView bound: Shelley's ledgerViewForecastAt forecasts only
    # slots below maxFor = swindow + succWithOrigin(tip slot)
    # (ouroboros-consensus-cardano src/shelley/Ouroboros/Consensus/Shelley/
    # Ledger/SupportsProtocol.hs:76-77 at 88ae3dbc), with swindow =
    # ceiling(3k / f) (computeStabilityWindow,
    # cardano-ledger Shelley/StabilityWindow.hs:18-21).
    stability_window = math.ceil(
        3 * config.security_param / Fraction(str(config.active_slot_coeff))
    )

    # ---------------------------------------------------------------
    # Main forge loop — runs until shutdown
    # ---------------------------------------------------------------

    while not shutdown_event.is_set():
        # Wait for next slot OR new block arrival (whichever first).
        # This is the key difference from the async version: we wake
        # immediately when a block arrives, eliminating one-slot lag.
        next_slot = wall_clock_to_slot(datetime.now(UTC), slot_config) + 1
        next_slot_time = slot_to_wall_clock(next_slot, slot_config)
        timeout = max(0.0, (next_slot_time - datetime.now(UTC)).total_seconds())

        block_received_event.wait(timeout=timeout)
        block_received_event.clear()

        if shutdown_event.is_set():
            return

        slot = wall_clock_to_slot(datetime.now(UTC), slot_config)

        # Skip if we already checked this slot — prevents forging
        # duplicate blocks when block_received_event wakes us mid-slot.
        # Haskell's forge loop only checks each slot once.
        if slot <= last_checked_slot:
            continue
        last_checked_slot = slot

        # Evolve KES key if period has advanced
        new_kes_period = (
            slot_to_kes_period(
                slot,
                slots_per_kes_period=slots_per_kes,
            )
            - ocert.kes_period_start
        )
        if new_kes_period > _current_kes_period:
            for p in range(_current_kes_period, new_kes_period):
                evolved = kes_update(kes_sk, p)
                if evolved is None:
                    logger.error("KES key expired at period %d", p)
                    return
                kes_sk = evolved
            _current_kes_period = new_kes_period

        # --- Read shared state via TVar.value (no STM overhead) ---
        # These are read-only, non-transactional reads. The chain
        # selection thread serializes all writes, so the values are
        # always internally consistent. Direct .value reads avoid
        # the 7 lock acquisitions of a full STM transaction.
        tip_snap = chain_db.tip_tvar.value if chain_db is not None else None
        max_for = stability_window + (tip_snap.slot + 1 if tip_snap is not None else 0)
        if slot >= max_for:
            continue  # TraceNoLedgerView: outside the forecast range
        if tip_snap is not None:
            # NOT in Haskell (FORGE-6 gates 3 and 4, kept on purpose): Haskell
            # ticks the chain-dependent state and forecasts the ledger view
            # across the boundary. This loop has neither, as its stake snapshot
            # and nonce are the tip epoch's, so forging past the boundary
            # could make an invalid block. M7.8.15's forge port (VNODE-579) deletes this.
            # Epoch boundary guard: if the forge slot is in a newer epoch
            # than the tip AND the nonce hasn't been updated yet, the
            # epoch boundary block is still queued. Skip this slot.
            # But if tip_epoch matches forge_epoch (nonce was updated
            # by a block in this epoch), proceed — don't lose the slot.
            tip_epoch = tip_snap.slot // config.epoch_length
            forge_epoch = slot // config.epoch_length
            if forge_epoch > tip_epoch + 1:
                # More than 1 epoch behind — definitely stale
                logger.debug(
                    "Forge.Loop.EpochBoundarySkip: slot=%d forge_epoch=%d tip_epoch=%d",
                    slot,
                    forge_epoch,
                    tip_epoch,
                )
                continue
            if forge_epoch == tip_epoch + 1:
                # Exactly 1 epoch ahead — the boundary block may not
                # have been processed yet. Only skip if no block from
                # the new epoch exists on our chain (tip is still in
                # the old epoch).
                logger.debug(
                    "Forge.Loop.EpochBoundaryWait: slot=%d forge_epoch=%d tip_epoch=%d",
                    slot,
                    forge_epoch,
                    tip_epoch,
                )
                continue

            prev_header_hash = tip_snap.block_hash
            prev_block_number = tip_snap.block_number

        # Prefer the full PraosState TVar so the forge loop can pick the
        # correct nonce across an epoch boundary: when the forge slot is
        # in a later epoch than the published state, the next epoch's
        # leader-election nonce is candidate_nonce (per Haskell
        # tickChainDepState). Falling back to the bytes TVar preserves
        # behavior for callers that don't wire praos_state_tvar.
        epoch_nonce = chain_db.praos_nonce_tvar.value if chain_db is not None else epoch_nonce
        if chain_db is not None:
            praos_state_snap = getattr(chain_db, "praos_state_tvar", None)
            if praos_state_snap is not None:
                ps = praos_state_snap.value
                if ps is not None:
                    forge_epoch_for_nonce = slot // ps.epoch_length
                    if forge_epoch_for_nonce > ps.current_epoch:
                        # Forge slot is in a later epoch than the
                        # published state. Use candidate_nonce as the
                        # next epoch's leader-election nonce. This is the
                        # exact behavior of tickChainDepState when no
                        # boundary block has been observed yet.
                        epoch_nonce = ps.candidate_nonce
                    else:
                        epoch_nonce = ps.epoch_nonce
        stake_snap = node_kernel.stake_tvar.value
        if stake_snap:
            entry = stake_snap.get(pool_id)
            if entry is None:
                pass  # Pool not in snapshot; retain prior relative_stake.
            elif hasattr(entry, "relative_stake"):
                # Post-B-1 contract: stake_tvar carries dict[bytes, PoolInfo]
                # (published by NodeKernel.rotate_snapshots via
                # build_pool_info_map). relative_stake is precomputed.
                relative_stake = Fraction(entry.relative_stake)
            else:
                # Legacy dict[bytes, int] (bootstrap_snapshots_from_mithril
                # shim publishes raw lovelace before the first rotate_snapshots
                # fires). Sum int values to compute relative stake.
                total_stake = sum(v for v in stake_snap.values() if isinstance(v, (int, float)))
                relative_stake = (
                    Fraction(entry) / Fraction(total_stake) if total_stake > 0 else relative_stake
                )

        # --- VRF leader check (pure computation, no shared state) ---
        logger.debug(
            "Forge.Loop.VRFCheck: slot=%d nonce=%s nonce_len=%d",
            slot,
            epoch_nonce.hex(),
            len(epoch_nonce),
        )
        # checkIsLeader (Praos.hs:408-430): rho = evalCertified () (mkInputVRF
        # slot eta0) vrfSK, leader iff checkLeaderNatValue (vrfLeaderValue rho)
        # sigma f. vrfLeaderValue's 32-byte hash read with checkLeaderValue's
        # 2^(8 * 32) bound is the same BoundedNatural. Interim: sigma and eta0
        # come from the stake and nonce TVars above; plan module 3.11 swaps
        # this for leader.check_is_leader on a TickedPraosState whose ledger
        # view comes from ledgerViewForecastAt.
        # The nonce TVars hold raw bytes; empty bytes are NeutralNonce (nothing
        # appended to the slot, as the bytes-concatenating code did before).
        eta0 = Nonce(epoch_nonce) if epoch_nonce else NEUTRAL_NONCE
        vrf_proof = vrf_prove(pool_keys.vrf_sk, mk_input_vrf(slot, eta0))
        rho = CertifiedVRF(output=vrf_proof_to_hash(vrf_proof), proof=vrf_proof)
        if not check_leader_value(vrf_leader_value(rho.output), relative_stake, leader_f):
            continue
        is_leader = PraosIsLeader(praos_is_leader_vrf_res=rho)
        logger.info(
            "Elected leader for slot %d (stake=%.4f%%)",
            slot,
            float(relative_stake) * 100,
            extra={"event": "forge.elected", "slot": slot},
        )

        # No peer-tip check: Haskell's forge never reads a peer's tip; a block
        # forged on a shorter chain simply loses chain selection. FORGE-6
        # gate 5 (skip when an unvalidated peer tip was ahead) is deleted.

        # --- Forge block (pure computation, no shared state) ---
        t_forge_start = time.monotonic()
        try:
            forged = forge_block(
                slot=slot,
                is_leader=is_leader,
                prev_block_number=prev_block_number,
                prev_header_hash=prev_header_hash,
                mempool_txs=[],
                kes_sk=kes_sk,
                kes_period=_current_kes_period,
                ocert=ocert,
                pool_vk=pool_keys.cold_vk,
                vrf_vk=pool_keys.vrf_vk,
            )

            t_forge_done = time.monotonic()

            blocks_forged += 1
            forged_predecessor = prev_header_hash or b"\x00" * 32

            # --- Store forged block ---
            if chain_db is not None:
                result = chain_db.add_block_inline(
                    slot=forged.block.slot,
                    block_hash=forged.block.block_hash,
                    predecessor_hash=forged_predecessor,
                    block_number=forged.block.block_number,
                    cbor_bytes=forged.cbor,
                    header_cbor=[
                        int(CardanoEra.CONWAY),
                        legacy_cbor.CBORTag(24, forged.block.header_cbor),
                    ],
                    vrf_output=rho.output,
                )

                t_store_done = time.monotonic()
                logger.info(
                    "Forge.Loop.Timing: slot=%d forge=%.1fms store=%.1fms total=%.1fms",
                    forged.block.slot,
                    (t_forge_done - t_forge_start) * 1000,
                    (t_store_done - t_forge_done) * 1000,
                    (t_store_done - t_forge_start) * 1000,
                )

                if not result.adopted:
                    logger.info(
                        "Forged block #%d at slot %d orphaned (tip changed)",
                        forged.block.block_number,
                        forged.block.slot,
                    )
                    continue

                # VNODE-416 Phase 2B: marshal post-adoption ledger /
                # opcert / journal bookkeeping onto the receive-thread
                # asyncio loop where ``apply_adopted_block`` runs for
                # peer blocks.  The forge thread blocks on a
                # threading.Event until the deferred apply finishes so
                # the next slot's leader check sees the post-apply
                # snapshot.  Without this, _cred_stakes / _opcert_counters
                # / _stake_journal would silently miss our own blocks.
                receive_loop = getattr(node_kernel, "_receive_loop", None)
                if receive_loop is not None:
                    apply_done = threading.Event()
                    apply_error: list[BaseException] = []

                    def _schedule_apply(
                        loop=receive_loop,
                        forged_hash=forged.block.block_hash,
                        forged_slot=forged.block.slot,
                        forged_cbor=forged.cbor,
                        epoch_length=config.epoch_length,
                    ) -> None:
                        from vibe.cardano.serialization import legacy_cbor

                        async def _deferred_apply() -> None:
                            from .ledger_updater import (
                                SharedEpochCursor,
                                apply_adopted_block,
                            )

                            # Decode our own block body once.  Re-decoding
                            # here mirrors the peer path and keeps the
                            # apply helper signature-stable.
                            try:
                                decoded_self = legacy_cbor.loads(forged_cbor)
                                if (
                                    isinstance(decoded_self, list)
                                    and len(decoded_self) >= 2
                                    and isinstance(decoded_self[0], int)
                                ):
                                    body_arr = decoded_self[1]
                                elif hasattr(decoded_self, "tag"):
                                    body_arr = decoded_self.value
                                else:
                                    body_arr = None
                            except Exception:
                                body_arr = None

                            # The forge thread does not maintain a
                            # SharedEpochCursor of its own; reuse the
                            # receive thread's cursor so a forged block
                            # crossing an epoch boundary does not
                            # double-fire the rotation.  Fall back to a
                            # fresh cursor if unavailable.
                            cursor = getattr(
                                node_kernel,
                                "_forge_epoch_cursor",
                                None,
                            )
                            if cursor is None:
                                cursor = SharedEpochCursor()
                                node_kernel._forge_epoch_cursor = cursor

                            await apply_adopted_block(
                                node_kernel=node_kernel,
                                ledger_db=(chain_db.ledger_db if chain_db is not None else None),
                                block_body=body_arr,
                                slot=forged_slot,
                                epoch_cursor=cursor,
                                epoch_length=epoch_length,
                                body=None,
                                track_certs=True,
                                near_tip=True,
                                rollback_depth=0,
                                path_label="forge_self",
                                require_block_on_chain_hash=forged_hash,
                            )

                        async def _runner() -> None:
                            try:
                                await _deferred_apply()
                            except BaseException as exc:  # noqa: BLE001
                                apply_error.append(exc)
                            finally:
                                apply_done.set()

                        asyncio.ensure_future(_runner(), loop=loop)

                    receive_loop.call_soon_threadsafe(_schedule_apply)
                    # Block the forge thread until the deferred apply
                    # finishes.  Bound the wait so a stuck receive loop
                    # cannot wedge forging entirely.
                    if not apply_done.wait(timeout=5.0):
                        logger.warning(
                            "Self-forged apply at slot %d did not complete "
                            "within 5s; continuing without barrier",
                            forged.block.slot,
                        )
                    elif apply_error:
                        logger.error(
                            "Self-forged apply at slot %d raised: %s",
                            forged.block.slot,
                            apply_error[0],
                        )

            prev_block_number = forged.block.block_number
            prev_header_hash = forged.block.block_hash

            tx_count = (
                len(forged.block.transactions) if hasattr(forged.block, "transactions") else 0
            )
            logger.info(
                "Forged block #%d at slot %d (%d txs, %d bytes)",
                forged.block.block_number,
                forged.block.slot,
                tx_count,
                len(forged.cbor),
                extra={
                    "event": "forge.block",
                    "block_number": forged.block.block_number,
                    "slot": forged.block.slot,
                    "tx_count": tx_count,
                    "size_bytes": len(forged.cbor),
                    "hash": forged.block.block_hash.hex()[:16],
                    "blocks_forged": blocks_forged,
                },
            )
            # Haskell-matching forge event for log correlation
            logger.info(
                "Forge.Loop.ForgedBlock: slot=%d hash=%s block_no=%d vrf_out=%s nonce=%s",
                forged.block.slot,
                forged.block.block_hash.hex(),
                forged.block.block_number,
                rho.output.hex(),
                epoch_nonce.hex(),
            )
        except Exception as exc:
            logger.error("Failed to forge block at slot %d: %s", slot, exc)
