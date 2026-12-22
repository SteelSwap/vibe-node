"""Node main loop -- three-thread orchestration for the vibe Cardano node.

Three OS threads:
    Thread 1 (main): Forge loop — slot-by-slot leadership + block forging
    Thread 2 (daemon): Receive — peer connections, chain-sync/block-fetch clients
    Thread 3 (daemon): Serve — inbound connections, chain-sync/block-fetch servers

Shared state (ChainDB, NodeKernel) uses STM TVars for consistency.
The forge thread wakes on slot boundaries OR block arrival (threading.Event).

Haskell references:
    - Ouroboros.Consensus.Node (run, NodeKernel)
    - The Haskell node uses per-concern OS threads with STM coordination.
    - Our 3-thread model consolidates per-peer threads into two asyncio
      event loops. See docs/superpowers/specs/2026-03-24-threading-design.md.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import threading
from datetime import UTC, datetime
from typing import Any

from vibe.cardano.consensus.slot_arithmetic import (
    SlotConfig,
    slot_to_wall_clock,
    wall_clock_to_slot,
)
from vibe.core.rwlock import RWLock

from .config import NodeConfig
from .forge_loop import forge_loop
from .inbound_server import (
    run_n2c_server as _run_n2c_server,
)
from .inbound_server import (
    run_n2n_server as _run_n2n_server,
)
from .peer_manager import PeerManager

__all__ = ["PeerManager", "SlotClock", "run_node"]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# SlotClock (still used by receive/serve threads for slot queries)
# ---------------------------------------------------------------------------


class SlotClock:
    """Slot clock for wall-clock to slot conversion.

    The forge thread uses its own slot timing via threading.Event.
    This class is retained for the receive/serve threads' slot queries.
    """

    __slots__ = ("_config", "_stopped")

    def __init__(self, config: SlotConfig) -> None:
        self._config = config
        self._stopped = False

    @property
    def slot_config(self) -> SlotConfig:
        return self._config

    def current_slot(self) -> int:
        now = datetime.now(UTC)
        return wall_clock_to_slot(now, self._config)

    async def wait_for_slot(self, target_slot: int) -> int:
        target_time = slot_to_wall_clock(target_slot, self._config)
        now = datetime.now(UTC)
        delay = (target_time - now).total_seconds()
        if delay > 0 and not self._stopped:
            await asyncio.sleep(delay)
        return target_slot

    async def wait_for_next_slot(self) -> int:
        current = self.current_slot()
        return await self.wait_for_slot(current + 1)

    def stop(self) -> None:
        self._stopped = True


# ---------------------------------------------------------------------------
# Periodic ledger snapshots
# ---------------------------------------------------------------------------


async def _snapshot_loop(
    ledger_db: Any,
    slot_clock: Any,
    interval_slots: int,
    shutdown_event: asyncio.Event,
) -> None:
    """Periodically snapshot the ledger for crash recovery."""
    interval_secs = interval_slots * getattr(
        getattr(slot_clock, "slot_config", None), "slot_length", 1.0
    )
    last_slot = 0
    while not shutdown_event.is_set():
        try:
            await asyncio.sleep(interval_secs)
        except asyncio.CancelledError:
            return
        if shutdown_event.is_set():
            return
        current = (
            slot_clock.current_slot() if callable(getattr(slot_clock, "current_slot", None)) else 0
        )
        if current - last_slot >= interval_slots:
            try:
                await ledger_db.snapshot()
                last_slot = current
                utxo_count = getattr(ledger_db, "utxo_count", 0)
                logger.info("Ledger snapshot at slot %d (%d UTxOs)", current, utxo_count)
            except Exception as exc:
                logger.warning("Snapshot failed: %s", exc)


# ---------------------------------------------------------------------------
# Thread 2: RECEIVE — block reception from peers
# ---------------------------------------------------------------------------


def _run_receive_thread(
    config: NodeConfig,
    chain_db: Any,
    node_kernel: Any,
    block_received_event: threading.Event,
    shutdown_event: threading.Event,
    slot_clock: Any,
    ledger_db: Any,
    peer_tip_tvar: Any = None,
) -> None:
    """Thread 2: block reception (peer_manager + outbound connections).

    Creates its own asyncio event loop. Runs peer_manager which
    connects to Haskell peers, runs chain-sync clients, and
    block-fetch clients. Sets block_received_event when a new
    block is adopted.
    """
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    # Phase 2B: expose this loop on node_kernel so the forge thread
    # can ``loop.call_soon_threadsafe`` post-adoption apply onto the
    # same asyncio loop where peer-block apply already runs. This
    # preserves the single-writer invariant and chain-order journal
    # appends.
    node_kernel._receive_loop = loop

    async def _main() -> None:
        # Asyncio shutdown event for this thread's tasks
        async_shutdown = asyncio.Event()

        # Watch the threading.Event and bridge to asyncio
        async def _watch_shutdown():
            while not shutdown_event.is_set():
                await asyncio.sleep(0.1)
            async_shutdown.set()

        asyncio.create_task(_watch_shutdown(), name="shutdown-watcher")

        peer_manager = PeerManager(
            config,
            chain_db=chain_db,
            node_kernel=node_kernel,
            block_received_event=block_received_event,
        )
        if peer_tip_tvar is not None:
            peer_manager.peer_tip_block_no_tvar = peer_tip_tvar

        # Build intersection points from loaded chain fragment.
        # Haskell ref: chainSyncClient → findIntersection → mkOffsets → AF.selectPoints
        # Uses Fibonacci-spaced offsets: [0, 1, 2, 3, 5, 8, 13, 21, ... min(k, len)]
        from vibe.cardano.network.chainsync import Point

        fragment, _frag_idx = chain_db.fragment_tvar.value
        if fragment:
            k = config.security_param
            max_offset = len(fragment)

            # Fibonacci-spaced offsets from tip (offset 0 = tip)
            def _fib_offsets(k_val: int, max_off: int) -> list[int]:
                limit = min(k_val, max_off)
                offsets = [0]
                a, b = 1, 2
                while a < limit:
                    offsets.append(a)
                    a, b = b, a + b
                if limit not in offsets:
                    offsets.append(limit)
                return offsets

            offsets = _fib_offsets(k, max_offset)
            points = []
            for off in offsets:
                idx = max_offset - 1 - off
                if 0 <= idx < len(fragment):
                    entry = fragment[idx]
                    points.append(Point(slot=entry.slot, hash=entry.block_hash))

            if points:
                peer_manager.set_known_points(points)
                logger.info(
                    "Resuming chain-sync from %d known points (tip: slot %d, block #%d)",
                    len(points),
                    fragment[-1].slot,
                    fragment[-1].block_number,
                )

        for peer_addr in config.peers:
            peer_manager.add_peer(peer_addr)

        await peer_manager.start()

        # Snapshot loop runs on receive thread (needs slot_clock)
        snapshot_interval = getattr(config, "snapshot_interval_slots", 2000)
        asyncio.create_task(
            _snapshot_loop(ledger_db, slot_clock, snapshot_interval, async_shutdown),
            name="snapshot-loop",
        )

        # Wait for shutdown
        await async_shutdown.wait()
        await peer_manager.stop()

    try:
        loop.run_until_complete(_main())
    except Exception as exc:
        logger.error("Receive thread error: %s", exc, exc_info=True)
    finally:
        loop.close()
        logger.info("Receive thread stopped")


# ---------------------------------------------------------------------------
# Thread 3: SERVE — block serving to peers
# ---------------------------------------------------------------------------


def _run_serve_thread(
    config: NodeConfig,
    chain_db: Any,
    node_kernel: Any,
    mempool: Any,
    shutdown_event: threading.Event,
) -> None:
    """Thread 3: block serving (inbound N2N + N2C servers).

    Creates its own asyncio event loop. Runs the TCP listener for
    inbound peer connections and the Unix socket for local clients.
    """
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def _main() -> None:
        async_shutdown = asyncio.Event()

        async def _watch_shutdown():
            while not shutdown_event.is_set():
                await asyncio.sleep(0.1)
            async_shutdown.set()

        asyncio.create_task(_watch_shutdown(), name="shutdown-watcher")

        tasks: list[asyncio.Task[None]] = []

        # N2N TCP server
        tasks.append(
            asyncio.create_task(
                _run_n2n_server(
                    config.host,
                    config.port,
                    config.network_magic,
                    node_kernel,
                    mempool,
                    async_shutdown,
                    chain_db=chain_db,
                ),
                name="n2n-server",
            )
        )

        # N2C Unix socket server (if configured)
        if config.socket_path is not None:
            tasks.append(
                asyncio.create_task(
                    _run_n2c_server(
                        config.socket_path,
                        config.network_magic,
                        chain_db,
                        getattr(chain_db, "ledger_db", None),
                        mempool,
                        async_shutdown,
                    ),
                    name="n2c-server",
                )
            )

        # Wait for shutdown
        await async_shutdown.wait()

        for task in tasks:
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError, Exception:
                    pass

    try:
        loop.run_until_complete(_main())
    except Exception as exc:
        logger.error("Serve thread error: %s", exc, exc_info=True)
    finally:
        loop.close()
        logger.info("Serve thread stopped")


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


async def _async_init(config: NodeConfig) -> dict:
    """Async initialisation: storage, Mithril import, ledger restore.

    Returns a dict of initialised components for the threading phase.
    """
    import hashlib

    from vibe.cardano.storage.chaindb import ChainDB
    from vibe.cardano.storage.immutable import ImmutableDB
    from vibe.cardano.storage.ledger import LedgerDB
    from vibe.cardano.storage.volatile import VolatileDB

    from .kernel import NodeKernel

    logger.info(
        "Starting vibe-node (magic=%d, %s:%d, producer=%s, %d peers)",
        config.network_magic,
        config.host,
        config.port,
        config.is_block_producer,
        len(config.peers),
    )

    # --- Storage (async init for Mithril/snapshots) ---
    db_path = config.db_path
    db_path.mkdir(parents=True, exist_ok=True)

    # Create shared locks
    chaindb_lock = RWLock()
    kernel_lock = RWLock()

    immutable_db = ImmutableDB(
        base_dir=db_path / "immutable",
        epoch_size=config.epoch_length,
    )
    volatile_db = VolatileDB(db_dir=db_path / "volatile")
    ledger_db = LedgerDB(
        k=config.security_param,
        snapshot_dir=db_path / "ledger-snapshots",
    )
    chain_db = ChainDB(
        immutable_db=immutable_db,
        volatile_db=volatile_db,
        ledger_db=ledger_db,
        k=config.security_param,
        lock=chaindb_lock,
    )

    # --- Initial chain selection (recover from previous run) ---
    # Haskell ref: openDB → initialChainSelection
    restored = await chain_db.initial_chain_selection()

    # Mithril snapshot: one-time block import + always-reload stake/delegation.
    # Block import only runs when the DB is empty (first boot).
    # Stake distribution and delegation state reload on EVERY startup so
    # the forge loop has correct stake after restarts.
    _mithril_praos_state = None
    _mithril_protocol_params = None
    _mithril_stake_dist: dict[bytes, int] | None = None
    _mithril_total_stake: int = 0
    _mithril_delegations = None
    if config.mithril_snapshot_path is not None:
        # --- One-time block import (first boot only) ---
        tip = await chain_db.get_tip()
        if tip is None:
            logger.info("Importing Mithril snapshot from %s", config.mithril_snapshot_path)
            try:
                from vibe.cardano.sync import import_mithril_snapshot

                tip_slot, tip_hash = await import_mithril_snapshot(
                    snapshot_dir=config.mithril_snapshot_path,
                    immutable_db=immutable_db,
                    ledger_db=ledger_db,
                    marker_path=(
                        config.db_path / "mithril_anchor.json"
                        if config.db_path is not None
                        else None
                    ),
                    epoch_length=config.epoch_length,
                )
                chain_db.set_immutable_tip(tip_slot, tip_hash)
                logger.info(
                    "Mithril import set immutable tip: slot=%d hash=%s",
                    tip_slot,
                    tip_hash.hex()[:16],
                )
            except Exception as exc:
                logger.warning("Mithril block import failed: %s", exc)

        # --- Always bootstrap nonce, params, stake, delegation ---
        try:
            from vibe.cardano.sync.mithril import (
                bootstrap_praos_nonce,
                bootstrap_praos_nonce_from_immutabledb,
            )

            _nonce_seed = (
                config.genesis_hash
                or hashlib.blake2b(
                    config.network_magic.to_bytes(4, "big"),
                    digest_size=32,
                ).digest()
            )
            # Prefer walking OUR ImmutableDB (chunks/, primary/, secondary/
            # subdirs with .dat/.idx extensions, written by
            # import_mithril_snapshot). Fall back to the Haskell archive
            # format (*.chunk + *.primary + *.secondary co-located) only
            # when the directory layout matches that older shape.
            _legacy_chunks = list((config.mithril_snapshot_path / "immutable").glob("*.chunk"))
            if _legacy_chunks:
                _mithril_praos_state = bootstrap_praos_nonce(
                    immutable_dir=config.mithril_snapshot_path / "immutable",
                    genesis_hash=_nonce_seed,
                    epoch_length=config.epoch_length,
                    security_param=config.security_param,
                    active_slot_coeff=config.active_slot_coeff,
                )
            else:
                _mithril_praos_state = await bootstrap_praos_nonce_from_immutabledb(
                    immutable_db=immutable_db,
                    genesis_hash=_nonce_seed,
                    epoch_length=config.epoch_length,
                    security_param=config.security_param,
                    active_slot_coeff=config.active_slot_coeff,
                )

            if config.protocol_params:
                from vibe.cardano.sync.mithril import bootstrap_protocol_params

                _mithril_protocol_params = bootstrap_protocol_params(
                    snapshot_dir=config.mithril_snapshot_path,
                    genesis_params=config.protocol_params,
                )

            from vibe.cardano.sync.mithril import (
                bootstrap_delegation_state,
                bootstrap_stake_distribution,
            )

            _mithril_stake_dist, _mithril_total_stake = bootstrap_stake_distribution(
                snapshot_dir=config.mithril_snapshot_path,
            )
            _mithril_delegations = bootstrap_delegation_state(
                snapshot_dir=config.mithril_snapshot_path,
            )
        except Exception as exc:
            logger.warning("Mithril bootstrap failed: %s", exc)

    tip = await chain_db.get_tip()
    # Ledger restore
    snapshot_dir = db_path / "ledger-snapshots"
    if snapshot_dir.exists():
        snapshots = sorted(snapshot_dir.glob("*.arrow"), reverse=True)
        if snapshots:
            try:
                from vibe.cardano.storage.ledger import SnapshotHandle

                handle = SnapshotHandle(
                    snapshot_id="restore",
                    metadata={"path": str(snapshots[0])},
                )
                await ledger_db.restore(handle)
                logger.info("Ledger restored from snapshot (%d UTxOs)", ledger_db.utxo_count)
            except Exception as exc:
                logger.warning("Snapshot restore failed: %s", exc)

    if tip is not None:
        logger.info("ChainDB loaded: tip at slot %d", tip[0])
    else:
        logger.info("ChainDB loaded: empty (starting from genesis)")

    # --- Mempool ---
    from vibe.cardano.mempool.mempool import Mempool
    from vibe.cardano.mempool.types import MempoolConfig
    from vibe.cardano.mempool.validator import LedgerTxValidator

    tx_validator = LedgerTxValidator(ledger_db)
    mempool = Mempool(
        config=MempoolConfig(),
        validator=tx_validator,
        current_slot=0,
    )

    # --- NodeKernel ---
    node_kernel = NodeKernel(chain_db=chain_db, lock=kernel_lock)
    nonce_seed = (
        config.genesis_hash
        or hashlib.blake2b(config.network_magic.to_bytes(4, "big"), digest_size=32).digest()
    )
    chain_db.init_praos_state(
        nonce_seed,
        config.epoch_length,
        config.security_param,
        config.active_slot_coeff,
    )
    # B-2 Step 4: oracle retirement.
    #
    # Before B-2 we restored the per-epoch nonce from praos_state.json (a
    # Koios-anchored oracle snapshot). After Step 3 (cbor2pure race fix) and
    # Step 5 (2k checkpoint retention) the ImmutableDB bootstrap is
    # deterministic and self-sufficient, so the oracle branch is removed.
    #
    # Migration: if the legacy praos_state.json file is still present from a
    # previous deployment, log a loud WARNING and IGNORE it. The deterministic
    # bootstrap below will recompute the nonce. A fresh praos_state.cache.json
    # (v3 format) is written by ChainDB on the next checkpoint after boot.
    import os

    from vibe.cardano.consensus.praos_state import PraosState

    _legacy_oracle_path = db_path / PraosState.LEGACY_FILENAME
    _legacy_oracle_loaded = False
    if _legacy_oracle_path.exists():
        if os.environ.get("VIBE_USE_LEGACY_PRAOS_ORACLE", "").lower() == "true":
            # Env-gated escape hatch (Phase 2B-C). A previous deployment's
            # Koios-anchored v2 oracle snapshot is being re-asserted as the
            # nonce source. This OVERRIDES both the v3 cache AND the Mithril
            # bootstrap. Use only when the deterministic bootstrap is known
            # to be wrong (e.g. cbor2pure regression, ImmutableDB era-7
            # walk stop) and you have a trusted v2 praos_state.json to
            # fall back on.
            try:
                _legacy_praos = PraosState.load_legacy_v2(_legacy_oracle_path)
                chain_db._ledger_seq._anchor_state = _legacy_praos
                chain_db._ledger_seq._checkpoints.clear()
                # Publish full state alongside bytes so candidate/evolving
                # nonces are visible to downstream consumers.
                chain_db.praos_state_tvar._write(_legacy_praos)
                chain_db.praos_nonce_tvar._write(_legacy_praos.epoch_nonce)
                logger.warning(
                    "VIBE_USE_LEGACY_PRAOS_ORACLE=true — using legacy %s "
                    "as authoritative nonce source (epoch=%d, "
                    "epoch_nonce=%s, window=%s); overriding both the v3 "
                    "cache and the Mithril bootstrap",
                    _legacy_oracle_path,
                    _legacy_praos.current_epoch,
                    _legacy_praos.epoch_nonce.hex(),
                    _legacy_praos.randomness_stabilisation_window,
                )
                _mithril_praos_state = None  # skip Mithril bootstrap
                _legacy_oracle_loaded = True
            except Exception as exc:
                logger.error(
                    "VIBE_USE_LEGACY_PRAOS_ORACLE=true but legacy file at "
                    "%s failed to load (%s); falling back to deterministic "
                    "bootstrap",
                    _legacy_oracle_path,
                    exc,
                )
        else:
            logger.warning(
                "Pre-Step-4 oracle file detected at %s — safe to delete; "
                "bootstrap is now self-sufficient. Ignoring. "
                "(Set VIBE_USE_LEGACY_PRAOS_ORACLE=true to force-load it.)",
                _legacy_oracle_path,
            )

    # Try to restore the deterministic cache (praos_state.cache.json). This is
    # written by ChainDB after every block — a node that was cleanly running
    # B-2 code before a restart can short-circuit the ImmutableDB replay by
    # picking up where it left off. If the file is missing or older than the
    # current PERSIST_VERSION, fall through to the Mithril bootstrap.
    #
    # If the env-gated legacy oracle was just loaded, skip the cache entirely —
    # the oracle is authoritative for this boot.
    _cache_path = db_path / PraosState.PERSIST_FILENAME
    if _cache_path.exists() and not _legacy_oracle_loaded:
        try:
            _cached_praos = PraosState.load(_cache_path)
            if _cached_praos is None:
                # Older version — discard and re-bootstrap.
                logger.warning(
                    "Discarding stale %s (older PERSIST_VERSION); will "
                    "re-bootstrap from ImmutableDB",
                    PraosState.PERSIST_FILENAME,
                )
                try:
                    _cache_path.unlink()
                except OSError:
                    pass
            else:
                # Freshness guard: a cache whose ``current_epoch`` is more
                # than 1 epoch behind the ChainDB / ImmutableDB tip epoch
                # is treated as stale and discarded. This stops a forgotten
                # cache from silently re-anchoring across restarts after
                # the node was offline for multiple epochs.
                #
                # We derive the reference tip epoch from the ImmutableDB's
                # ``_tip_slot`` (a stable, on-disk source) rather than the
                # wall clock. ``cached_epoch + 1 < tip_epoch`` allows a
                # 1-epoch lag, which is normal during catch-up — we only
                # reject caches that are genuinely behind.
                _tip_epoch_ref: int | None = None
                try:
                    _imm_tip_slot = getattr(immutable_db, "_tip_slot", None)
                    if _imm_tip_slot is not None and config.epoch_length > 0:
                        _tip_epoch_ref = _imm_tip_slot // config.epoch_length
                except Exception:
                    _tip_epoch_ref = None

                if _tip_epoch_ref is not None and _cached_praos.current_epoch + 1 < _tip_epoch_ref:
                    logger.warning(
                        "Discarding stale %s: cache epoch=%d is more than "
                        "1 epoch behind ImmutableDB tip epoch=%d "
                        "(immutable_tip_slot=%d, epoch_length=%d); will "
                        "re-bootstrap from ImmutableDB",
                        PraosState.PERSIST_FILENAME,
                        _cached_praos.current_epoch,
                        _tip_epoch_ref,
                        _imm_tip_slot,
                        config.epoch_length,
                    )
                    try:
                        _cache_path.unlink()
                    except OSError:
                        pass
                else:
                    chain_db._ledger_seq._anchor_state = _cached_praos
                    chain_db._ledger_seq._checkpoints.clear()
                    # Publish full state alongside bytes so candidate/evolving
                    # nonces are visible to downstream consumers.
                    chain_db.praos_state_tvar._write(_cached_praos)
                    chain_db.praos_nonce_tvar._write(_cached_praos.epoch_nonce)
                    logger.info(
                        "Praos nonce restored: epoch_nonce=%s "
                        "(loaded from %s, epoch=%d, window=%s)",
                        _cached_praos.epoch_nonce.hex(),
                        PraosState.PERSIST_FILENAME,
                        _cached_praos.current_epoch,
                        _cached_praos.randomness_stabilisation_window,
                    )
                    _mithril_praos_state = None  # skip Mithril bootstrap
        except ValueError as exc:
            # Structural corruption — discard and re-bootstrap.
            logger.warning(
                "Discarding corrupt %s (%s); will re-bootstrap from ImmutableDB",
                PraosState.PERSIST_FILENAME,
                exc,
            )
            try:
                _cache_path.unlink()
            except OSError:
                pass
        except Exception as exc:
            logger.warning("Failed to restore praos state: %s", exc)

    # If Mithril nonce bootstrap ran (and no saved state), install the evolved state.
    if _mithril_praos_state is not None:
        chain_db._ledger_seq._anchor_state = _mithril_praos_state
        chain_db._ledger_seq._checkpoints.clear()
        # Publish full state alongside bytes so candidate/evolving
        # nonces are visible to downstream consumers.
        chain_db.praos_state_tvar._write(_mithril_praos_state)
        chain_db.praos_nonce_tvar._write(_mithril_praos_state.epoch_nonce)
        logger.info(
            "Praos nonce recomputed: epoch_nonce=%s "
            "(bootstrapped from Mithril, epoch=%d, window=%s)",
            _mithril_praos_state.epoch_nonce.hex(),
            _mithril_praos_state.current_epoch,
            _mithril_praos_state.randomness_stabilisation_window,
        )
        # Replay volatile chain fragment through ledger_seq to evolve nonce
        # through each block's VRF output. Without this, restarts skip the
        # per-block nonce updates from epochs between the Mithril snapshot
        # and the current tip, causing the forge loop to use the wrong nonce.
        fragment = getattr(chain_db, "_chain_fragment", None) or []
        logger.info("Nonce replay: fragment has %d entries", len(fragment))
        if fragment:
            from vibe.cardano.serialization.block import Era, decode_block_header_raw

            replayed = 0
            skipped_no_cbor = 0
            skipped_no_vrf = 0
            skipped_error = 0
            first_error = None
            for entry in fragment:
                block_cbor = chain_db.volatile_db._blocks.get(entry.block_hash)
                if block_cbor is None:
                    skipped_no_cbor += 1
                    continue
                try:
                    # Extract VRF output from block using the existing decoder
                    from vibe.cardano.serialization import legacy_cbor
                    from vibe.cardano.serialization.block import (
                        Era,
                        decode_block_header_raw,
                    )

                    outer = legacy_cbor.loads(block_cbor)
                    era_tag = outer[0]
                    block_data = outer[1].value if hasattr(outer[1], "value") else outer[1]
                    try:
                        era = Era(era_tag)
                        hdr = decode_block_header_raw(block_data, era)
                        vrf_output = getattr(hdr, "vrf_output", None) or getattr(
                            hdr, "vrf_result", None
                        )
                        if isinstance(vrf_output, (list, tuple)):
                            vrf_output = vrf_output[1] if len(vrf_output) >= 2 else None
                    except NotImplementedError, ValueError, Exception:
                        # Fallback: manual CBOR extraction
                        block_inner = (
                            legacy_cbor.loads(block_data)
                            if isinstance(block_data, bytes)
                            else block_data
                        )
                        header_data = block_inner[0]
                        if isinstance(header_data, bytes):
                            header_data = legacy_cbor.loads(header_data)
                        header_body = (
                            header_data[0]
                            if isinstance(header_data, (list, tuple))
                            else header_data
                        )
                        # VRF result is at index 5 in Conway header body:
                        # [block_no, slot, prev_hash, issuer_vkey, vrf_vkey, vrf_result, ...]
                        vrf_result = (
                            header_body[5]
                            if isinstance(header_body, (list, tuple)) and len(header_body) > 5
                            else None
                        )
                        vrf_output = None
                        if isinstance(vrf_result, (list, tuple)) and len(vrf_result) >= 2:
                            vrf_out = vrf_result[1]
                            if isinstance(vrf_out, bytes):
                                vrf_output = vrf_out
                    if vrf_output and isinstance(vrf_output, bytes):
                        chain_db._ledger_seq = chain_db._ledger_seq.extend(
                            slot=entry.slot,
                            block_hash=entry.block_hash,
                            prev_hash=entry.predecessor_hash,
                            vrf_output=vrf_output,
                        )
                        replayed += 1
                    else:
                        skipped_no_vrf += 1
                except Exception as exc:
                    skipped_error += 1
                    if first_error is None:
                        first_error = f"slot {entry.slot}: {exc}"
            logger.info(
                "Nonce replay: %d replayed, %d no_cbor, %d no_vrf, %d errors%s",
                replayed,
                skipped_no_cbor,
                skipped_no_vrf,
                skipped_error,
                f" (first error: {first_error})" if first_error else "",
            )
            if replayed:
                _replay_tip_state = chain_db._ledger_seq.tip_state()
                # Publish full state alongside bytes so candidate/evolving
                # nonces are visible to downstream consumers.
                chain_db.praos_state_tvar._write(_replay_tip_state)
                chain_db.praos_nonce_tvar._write(_replay_tip_state.epoch_nonce)
                logger.info(
                    "Nonce replayed through %d volatile blocks, epoch_nonce=%s",
                    replayed,
                    chain_db._ledger_seq.tip_state().epoch_nonce.hex()[:16],
                )
    node_kernel.init_nonce(chain_db=chain_db)
    if _mithril_delegations:
        # Seed the full delegation state so SNAP rotation works.
        deleg_map, rewards_map, pool_ids, cred_stakes, pool_params = _mithril_delegations
        for cred, pool in deleg_map.items():
            node_kernel._delegation_state.delegations[cred] = pool
        for pid, params in pool_params.items():
            # Phase 2B / VNODE-416: seed real PoolParams so build_pool_info_map
            # can read vrf_keyhash. Empty-dict seeding silently produced
            # PoolInfo.vrf_vk == b"" and broke inbound header validation for
            # every Mithril-seeded pool.
            if pid not in node_kernel._delegation_state.pools:
                node_kernel._delegation_state.pools[pid] = params
        node_kernel._cred_stakes = cred_stakes
        logger.info(
            "Delegation state from Mithril: %d delegations, %d rewards, %d pools, %d cred_stakes, %d pool_params",
            len(deleg_map),
            len(rewards_map),
            len(pool_ids),
            len(cred_stakes),
            len(pool_params),
        )

    # Phase 2B: seed mark=set=go=<Mithril snapshot> through the
    # SnapShots ring. Until rotate_snapshots fires on 2 real epoch
    # boundaries, NodeKernel.is_forge_ready returns False (interlock).
    if _mithril_stake_dist:
        # NOTE: total_stake must be the NETWORK total (compact_total_stake from
        # nesPd[1]), NOT sum(_mithril_stake_dist.values()). Summing per-pool
        # absolute stakes excludes undelegated registered credentials and gives
        # sigmas ~2.4× too high on preview, which manifests as
        # VRFLeaderValueTooBig at the leader check.
        node_kernel.bootstrap_snapshots_from_mithril(
            pool_stakes_direct=_mithril_stake_dist,
            total_stake=_mithril_total_stake,
        )
        logger.info(
            "Phase 2B snapshot ring seeded from Mithril: %d pools, total=%d",
            len(_mithril_stake_dist),
            _mithril_total_stake,
        )
    elif config.initial_pool_stakes:
        total_stake = sum(config.initial_pool_stakes.values())
        node_kernel.bootstrap_snapshots_from_mithril(
            pool_stakes_direct=dict(config.initial_pool_stakes),
            total_stake=total_stake,
        )
    _final_params = (
        _mithril_protocol_params if _mithril_protocol_params else config.protocol_params
    )
    if _final_params:
        node_kernel.init_protocol_params(_final_params)
        logger.info(
            "Protocol params: maxBlockSize=%s, protocolVersion=%s",
            _final_params.get("maxBlockBodySize"),
            _final_params.get("protocolVersion"),
        )

    # --- Slot clock ---
    slot_config = SlotConfig(
        system_start=config.system_start,
        slot_length=config.slot_length,
        epoch_length=config.epoch_length,
    )
    slot_clock = SlotClock(slot_config)
    logger.info("Current slot: %d", slot_clock.current_slot())

    return {
        "config": config,
        "chain_db": chain_db,
        "node_kernel": node_kernel,
        "mempool": mempool,
        "slot_config": slot_config,
        "slot_clock": slot_clock,
        "ledger_db": ledger_db,
    }


def _preimport_modules() -> None:
    """Force-import all modules used by worker threads.

    Python's import lock causes deadlocks when multiple threads
    try to import the same module simultaneously at startup.
    Pre-importing resolves all lazy imports on the main thread.
    """
    import vibe.cardano.crypto.kes  # noqa: F401
    import vibe.cardano.crypto.vrf  # noqa: F401
    import vibe.cardano.forge.block  # noqa: F401
    import vibe.cardano.forge.leader  # noqa: F401
    import vibe.cardano.network.blockfetch.codec  # noqa: F401
    import vibe.cardano.network.blockfetch_protocol  # noqa: F401
    import vibe.cardano.network.chainsync  # noqa: F401
    import vibe.cardano.network.chainsync_protocol  # noqa: F401
    import vibe.cardano.network.handshake_protocol  # noqa: F401
    import vibe.cardano.network.keepalive_protocol  # noqa: F401
    import vibe.cardano.serialization.block  # noqa: F401
    import vibe.core.multiplexer  # noqa: F401

    try:
        import vibe.core.protocols.runner  # noqa: F401
    except ImportError:
        pass
    import vibe.cardano.serialization.legacy_cbor  # noqa: F401
    import vibe.core.stm  # noqa: F401


def run_node(config: NodeConfig) -> None:
    """Top-level node entry point — init storage, spawn 3 threads.

    Runs async init (Mithril, ledger restore) first, then splits
    into 3 OS threads for forge, receive, and serve.

    Called from __main__.py as: run_node(config)  (NOT asyncio.run)
    """
    # Every thread the node starts (receive, serve, chain selection, the storage
    # and ledger writers, asyncio's executors) gets a stack deep enough for
    # legacy_cbor.dumps, whose cbor2 6 encoder recurses on the C stack: the 8 MB
    # Linux default fails at about 7,000 to 8,000 levels on arm64, and preview carries
    # metadata 16,053 levels deep. Set before any thread starts.
    from vibe.cardano.serialization import legacy_cbor

    legacy_cbor.configure_thread_stack_size()

    # Phase 0: Pre-import all modules to avoid import deadlocks
    _preimport_modules()

    # Phase 1: Async init (storage, Mithril, snapshots)
    components = asyncio.run(_async_init(config))

    chain_db = components["chain_db"]
    node_kernel = components["node_kernel"]
    mempool = components["mempool"]
    slot_config = components["slot_config"]
    slot_clock = components["slot_clock"]
    ledger_db = components["ledger_db"]

    # Phase 1.5 (VNODE-416 Phase 2B): foreground Tier 1 cred_stakes
    # replay. MUST complete before chain_db's selection runner or any
    # peer/forge thread starts -- those become additional writers and
    # would violate the single-writer invariant on
    # _cred_stakes / _delegation_state / _snapshots.
    #
    # On a fresh data dir with a Mithril snapshot, this replays from
    # the Mithril anchor slot to the current immutable tip and rebuilds
    # LedgerDB via bulk_load_from_replay (one pa.table, not per-block
    # concat).
    #
    # On a hot restart (replay_complete=True in the checkpoint file),
    # this is a near no-op.
    # Anchor strategy (VNODE-416 Step 0): replay walks from the Mithril
    # anchor slot (the snapshot's tip at import time) forward to the
    # current immutable DB tip. Walking 0..tip on top of Mithril-seeded
    # _cred_stakes would double-count every output landed before the
    # snapshot, so we MUST start from the recorded anchor. The marker file
    # is written by import_mithril_snapshot on a fresh boot; on subsequent
    # boots it persists and tells us where Mithril stopped sealing.
    #
    # If the marker is missing (no Mithril import on this data dir), we
    # fall back to anchor == tip — replay becomes a no-op and we trust
    # the inline path's per-block UTxO mutation to advance _cred_stakes.
    # That fallback is the documented genesis/non-Mithril path.
    replay_succeeded = False
    try:
        from vibe.cardano.sync.mithril import read_mithril_anchor
        from vibe.cardano.sync.replay import replay_cred_stakes

        immutable_db = chain_db.immutable_db
        tip_slot = getattr(immutable_db, "_tip_slot", None) or 0
        anchor_marker = (
            read_mithril_anchor(config.db_path / "mithril_anchor.json")
            if config.db_path is not None
            else None
        )
        anchor_slot = anchor_marker["anchor_slot"] if anchor_marker else tip_slot
        if config.db_path is not None and tip_slot > 0 and anchor_slot < tip_slot:
            checkpoint_path = config.db_path / "replay.checkpoint.json"
            asyncio.run(
                replay_cred_stakes(
                    immutable_db=immutable_db,
                    node_kernel=node_kernel,
                    ledger_db=ledger_db,
                    anchor_slot=anchor_slot,
                    tip_slot=tip_slot,
                    epoch_length=config.epoch_length,
                    checkpoint_path=checkpoint_path,
                )
            )
        replay_succeeded = True
    except Exception as exc:
        logger.warning(
            "Phase 2B replay failed: %s -- "
            "forge interlock will remain gated (replay_complete=False).",
            exc,
        )
    if replay_succeeded:
        node_kernel._replay_complete = True
        logger.info(
            "Phase 2B replay_complete=True; forge interlock now depends "
            "only on 2 epoch boundaries crossing since bootstrap.",
        )
    else:
        logger.error(
            "Phase 2B replay did NOT complete; forge interlock remains "
            "engaged. Forge will NOT arm until replay succeeds on a "
            "subsequent boot.",
        )

    # Phase 2: Threading
    block_received = threading.Event()
    shutdown = threading.Event()

    # Shared TVar: best known peer tip block number.
    # Written by peer_manager (Thread 2), read by forge_loop (Thread 1).
    from vibe.core.stm import TVar

    peer_tip_tvar = TVar(0)

    # Start chain selection runner (Thread 4) — must be running before
    # any thread calls add_block or add_block_async.
    chain_db.start_chain_sel_runner()

    receive_thread = threading.Thread(
        target=_run_receive_thread,
        args=(
            config,
            chain_db,
            node_kernel,
            block_received,
            shutdown,
            slot_clock,
            ledger_db,
            peer_tip_tvar,
        ),
        daemon=True,
        name="vibe-receive",
    )

    serve_thread = threading.Thread(
        target=_run_serve_thread,
        args=(config, chain_db, node_kernel, mempool, shutdown),
        daemon=True,
        name="vibe-serve",
    )

    def _handle_signal(signum, frame):
        logger.info("Received signal %s — shutting down", signum)
        shutdown.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    receive_thread.start()
    serve_thread.start()
    logger.info("Node started — 4 threads (forge, receive, serve, chainsel)")

    # Thread 1: FORGE (main thread — no asyncio loop)
    if config.is_block_producer:
        forge_loop(
            config=config,
            slot_config=slot_config,
            shutdown_event=shutdown,
            block_received_event=block_received,
            chain_db=chain_db,
            node_kernel=node_kernel,
            mempool=mempool,
            peer_tip_tvar=peer_tip_tvar,
        )
    else:
        shutdown.wait()

    # Graceful shutdown
    logger.info("Shutting down...")
    shutdown.set()
    receive_thread.join(timeout=5)
    serve_thread.join(timeout=5)
    chain_db.stop_chain_sel_runner()
    chain_db.close()
    logger.info("Node stopped")
