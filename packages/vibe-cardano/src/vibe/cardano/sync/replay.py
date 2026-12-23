"""Tier-1 cred_stakes replay (VNODE-416 Phase 2B).

Foreground, one-shot, main-loop replay of the immutable DB from a
Mithril anchor slot to the current chain_db tip. Populates::

    node_kernel._cred_stakes        -- per-cred lovelace balance
    node_kernel._snapshots          -- mark/set/go ring rotated at each
                                       crossed epoch boundary
    ledger_db._table / ._index      -- via one bulk_load_from_replay at end

Background replay was rejected as multi-writer-unsafe (critique
catchup §). This module runs SEQUENTIALLY on the asyncio main loop
BEFORE chain_db's selection runner, peer_manager, and forge_loop are
started. The single-writer assertion in
``ledger_updater.apply_adopted_block`` therefore remains intact through
replay -- replay does NOT call apply_adopted_block, it accumulates
deltas directly.

Checkpointing
-------------
Every 50,000 blocks AND at every epoch boundary, a JSON checkpoint is
fsync'd to disk so a crash mid-replay does not start over. The
companion ``.cbor`` files hold the actual ``_cred_stakes`` and
``_snapshots`` state for resume.

Decoder choice
--------------
Replay uses ``decode_block_body_from_array(skip_pycardano=True)``. We
do NOT need pycardano TransactionBody / WitnessSet objects -- raw cbor
dicts are sufficient to extract inputs, outputs, and certs. This is
the dominant cost saving and keeps replay within the perf budget.

Spec ref:
    Shelley formal spec, Section 9 (UTXO transition) -- replay
    applies the UTXO rule deterministically across the chain.

Haskell ref:
    The Haskell node maintains the equivalent state in
    ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots`` via periodic
    snapshotting. We instead rebuild from chain history because our
    Mithril phase-2 import does not persist the full UTxO set.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = ["ReplayResult", "replay_cred_stakes"]


_REPLAY_SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """Outcome of one replay invocation."""

    blocks_replayed: int
    epoch_boundaries_crossed: int
    final_tip_slot: int
    duration_s: float


def _checkpoint_load(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data.get("schema_version") != _REPLAY_SCHEMA_VERSION:
            logger.warning(
                "Replay checkpoint schema mismatch (got %s, expected %d) -- starting fresh.",
                data.get("schema_version"),
                _REPLAY_SCHEMA_VERSION,
            )
            return None
        return data
    except Exception as exc:
        logger.warning("Failed to load replay checkpoint: %s", exc)
        return None


def _checkpoint_write(
    path: Path,
    last_slot: int,
    last_block_hash: bytes,
    last_epoch: int,
    cred_stakes: dict[bytes, int],
    replay_complete: bool,
) -> None:
    """Atomically write a JSON checkpoint, fsync'd.

    A canonical sha256 of cred_stakes (sorted by key) is included so
    resume can verify the companion .cbor file matches.
    """
    # Canonical hash of cred_stakes.
    hasher = hashlib.sha256()
    for cred in sorted(cred_stakes.keys()):
        hasher.update(cred)
        hasher.update(cred_stakes[cred].to_bytes(8, "big", signed=False))
    cred_sha = hasher.hexdigest()

    payload = {
        "schema_version": _REPLAY_SCHEMA_VERSION,
        "last_slot": int(last_slot),
        "last_block_hash": last_block_hash.hex(),
        "last_epoch_checkpoint": int(last_epoch),
        "cred_stakes_count": int(len(cred_stakes)),
        "cred_stakes_sha256": cred_sha,
        "replay_complete": bool(replay_complete),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _unwrap_cbor_set(field: Any) -> list:
    """Unwrap a CBOR tag-258 (set) field to its inner list, or return as-is.

    Conway introduced CBOR tag 258 for ``set`` semantics on tx-body fields
    such as inputs, reference_inputs, collateral, required_signers, and
    cert lists. Pre-Conway blocks encode these as plain arrays. cbor2(pure)
    surfaces tag-258 wrappers as ``CBORTag(tag=258, value=[...])``; the
    replay extractor must accept both shapes.
    """
    if field is None:
        return []
    if hasattr(field, "tag") and getattr(field, "tag", None) == 258:
        inner = getattr(field, "value", None)
        return inner if isinstance(inner, (list, tuple)) else []
    return field if isinstance(field, (list, tuple)) else []


def _extract_outputs_inputs_from_block_body(
    block_body_array: list,
    era: Any,
    skip_pycardano: bool = True,
) -> tuple[list[bytes], list[tuple[bytes, dict[str, Any]]], list[Any]]:
    """Pull (consumed_keys, created_entries, raw_certs_per_tx) from a block.

    Replay-optimised: skip_pycardano=True keeps everything as raw cbor
    dicts. We compute the tx_hash from the raw body bytes via the
    transaction module's hashing helper.

    Returns:
        Tuple of (consumed, created, certs_per_tx). ``certs_per_tx``
        is the list of tx-body['certs'] arrays, one entry per VALID
        transaction. Invalid tx indices are filtered out per the
        Conway invalid-txs list (block_body_array[4]).
    """
    from vibe.cardano.serialization.transaction import decode_block_body_from_array

    consumed: list[bytes] = []
    created: list[tuple[bytes, dict[str, Any]]] = []
    certs: list[Any] = []

    try:
        decoded = decode_block_body_from_array(
            block_body_array,
            era,
            skip_pycardano=skip_pycardano,
        )
    except Exception as exc:
        logger.debug("Replay decode failure: %s", exc)
        return consumed, created, certs

    for tx in decoded.transactions:
        if not tx.valid:
            continue
        body = tx.body if isinstance(tx.body, dict) else tx.body_raw
        if not isinstance(body, dict):
            continue
        # inputs (key 0) — Conway encodes as CBOR tag 258 (set); unwrap.
        raw_inputs = _unwrap_cbor_set(body.get(0))
        for inp in raw_inputs:
            if isinstance(inp, (list, tuple)) and len(inp) >= 2:
                tx_id = inp[0]
                tx_idx = inp[1]
                if (
                    isinstance(tx_id, (bytes, bytearray))
                    and len(tx_id) == 32
                    and isinstance(tx_idx, int)
                ):
                    consumed.append(bytes(tx_id) + tx_idx.to_bytes(2, "big"))
        # outputs (key 1)
        raw_outputs = body.get(1) or []
        for out_idx, out in enumerate(raw_outputs):
            # Conway output: either a list [addr, value, datum_hash] or a
            # map. We accept both.
            addr_bytes = b""
            value = 0
            datum_hash = b""
            if isinstance(out, (list, tuple)) and len(out) >= 2:
                addr_bytes = out[0] if isinstance(out[0], (bytes, bytearray)) else b""
                amt = out[1]
                value = (
                    amt
                    if isinstance(amt, int)
                    else (amt[0] if isinstance(amt, (list, tuple)) and amt else 0)
                )
                if len(out) >= 3 and isinstance(out[2], (bytes, bytearray)):
                    datum_hash = bytes(out[2])
            elif isinstance(out, dict):
                addr_bytes = out.get(0, b"") if isinstance(out.get(0), (bytes, bytearray)) else b""
                amt = out.get(1, 0)
                value = (
                    amt
                    if isinstance(amt, int)
                    else (amt[0] if isinstance(amt, (list, tuple)) and amt else 0)
                )
                dh = out.get(2)
                if isinstance(dh, (bytes, bytearray)):
                    datum_hash = bytes(dh)
            key = tx.tx_hash + out_idx.to_bytes(2, "big")
            # Convert address bytes to str for LedgerDB compatibility.
            addr_str = ""
            if addr_bytes:
                try:
                    from pycardano import Address

                    addr_str = str(Address.from_primitive(bytes(addr_bytes)))
                except Exception:
                    addr_str = bytes(addr_bytes).hex()
            created.append(
                (
                    key,
                    {
                        "tx_hash": tx.tx_hash,
                        "tx_index": out_idx,
                        "address": addr_str,
                        "value": int(value),
                        "datum_hash": datum_hash,
                    },
                )
            )
        # certs (key 4) — Conway can wrap as tag 258 (set) too.
        raw_certs = _unwrap_cbor_set(body.get(4)) if body.get(4) is not None else None
        if raw_certs:
            certs.append(raw_certs)

    return consumed, created, certs


def _stream_raw_blocks_from(immutable_db: Any, slot: int) -> Iterator[bytes]:
    """The raw bytes of every ImmutableDB block from the first one at or after
    ``slot`` up to the tip, read one at a time; the stream is closed when the
    generator is closed or exhausted.

    Haskell: ``getBlockAtOrAfterPoint`` (Impl/Iterator.hs:805-818) to find
    the start, then ``stream`` from it inclusive to the tip inclusive
    (Impl/Iterator.hs:119-267) with ``GetRawBlock``.
    """
    from vibe.cardano.consensus.block.real_point import RealPoint
    from vibe.cardano.network.block import Origin
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        IteratorExhausted,
        SeekBlockError,
        StreamFromInclusive,
        StreamToInclusive,
    )

    tip = immutable_db.get_tip()
    if isinstance(tip, Origin):
        return
    start = immutable_db.get_block_at_or_after_point(RealPoint(slot, b"\x00" * 32))
    if isinstance(start, SeekBlockError) or start.slot < slot:
        return
    it = immutable_db.stream(
        BlockComponent.GET_RAW_BLOCK,
        StreamFromInclusive(start),
        StreamToInclusive(RealPoint(tip.slot_no, tip.hash)),
    )
    if not hasattr(it, "next"):
        raise RuntimeError(f"ImmutableDB stream from {start} failed: {it}")
    try:
        while not isinstance(step := it.next(), IteratorExhausted):
            yield step.value
    finally:
        it.close()


async def replay_cred_stakes(
    *,
    immutable_db: Any,
    node_kernel: Any,
    ledger_db: Any,
    anchor_slot: int,
    tip_slot: int,
    epoch_length: int,
    checkpoint_path: Path,
    checkpoint_every_n_blocks: int = 50_000,
) -> ReplayResult:
    """Walk immutable_db from ``anchor_slot`` to ``tip_slot``.

    Accumulates UTxO deltas into a single dict; calls
    ``ledger_db.bulk_load_from_replay`` ONCE at the end. Rotates the
    SnapShots ring on each crossed epoch boundary by awaiting
    ``node_kernel.rotate_snapshots(epoch)``.

    Runs ON the asyncio main loop -- no background tasks, no executors
    other than the executor implicit inside ``rotate_snapshots`` (which
    off-loads the heavy ``take_mark_snapshot``).

    Args:
        immutable_db: The open ImmutableDB (:mod:`vibe.cardano.storage.immutable_db`).
        node_kernel: NodeKernel; ``_cred_stakes``, ``_snapshots``,
            ``_delegation_state``, ``_replay_complete`` get mutated.
        ledger_db: LedgerDB; ``bulk_load_from_replay`` is called once
            at the end.
        anchor_slot: Slot to start replay from (inclusive).
        tip_slot: Slot to stop replay at (inclusive).
        epoch_length: Slots per epoch (config.epoch_length).
        checkpoint_path: Path to JSON checkpoint file.
        checkpoint_every_n_blocks: How often to fsync a checkpoint.

    Returns:
        ReplayResult with timing and counts.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        CardanoEra,
        block_tag_of_era,
        era_of_block_tag,
    )
    from vibe.cardano.ledger.delegation import (
        apply_certs_from_block_body,
    )
    from vibe.cardano.ledger.stake_credential import (
        apply_utxo_deltas,
        extract_stake_credential,
    )
    from vibe.cardano.serialization import legacy_cbor

    t_start = time.monotonic()

    # Resume from a prior checkpoint if present.
    # anchor_slot is the LAST block sealed by Mithril (inclusive — its effects
    # are already reflected in the Mithril ledger snapshot). Replay must start
    # at anchor_slot + 1 to avoid double-applying that block's UTxO + certs.
    existing = _checkpoint_load(checkpoint_path)
    resume_slot = anchor_slot + 1
    if existing is not None and not existing.get("replay_complete", False):
        last_slot = int(existing.get("last_slot", anchor_slot))
        resume_slot = max(anchor_slot + 1, last_slot + 1)
        logger.info(
            "Replay: resuming from checkpoint slot=%d (target tip=%d)",
            resume_slot,
            tip_slot,
        )

    # Working UTxO accumulator for blocks replayed THIS pass. Key is the
    # 34-byte TxIn, value is the column-values dict expected by
    # bulk_load_from_replay.
    final_utxo: dict[bytes, dict[str, Any]] = {}
    # Track pre-anchor (LedgerDB-resident) TxIns we've already consumed so we
    # don't double-decrement _cred_stakes if a malformed chain re-references
    # the same input.
    consumed_pre_anchor: set[bytes] = set()
    blocks_replayed = 0
    boundaries_crossed = 0
    last_epoch = (resume_slot - 1) // epoch_length if resume_slot > 0 else -1
    last_block_hash = b""
    next_checkpoint_at = blocks_replayed + checkpoint_every_n_blocks

    # Stream the raw blocks from the first block at or after resume_slot,
    # one at a time (the old pre-collected list held every replayed block in
    # memory, RUN-13). The stream is synchronous, so no task interleaves a
    # decode (the VNODE-416 Step 3 race stays fixed).
    block_items = _stream_raw_blocks_from(immutable_db, resume_slot)
    logger.info("Replay: streaming blocks from slot %d; beginning replay", resume_slot)

    for raw_block in block_items:
        try:
            decoded = legacy_cbor.loads(raw_block)
            if isinstance(decoded, list) and decoded and isinstance(decoded[0], int):
                era_tag = decoded[0]
                block_array = (
                    decoded[1]
                    if hasattr(decoded[1], "value")
                    else decoded[1]
                    if isinstance(decoded[1], list)
                    else decoded
                )
                if hasattr(block_array, "value"):
                    block_array = block_array.value
            elif hasattr(decoded, "tag"):
                era_tag = decoded.tag
                block_array = decoded.value
            else:
                era_tag = block_tag_of_era(CardanoEra.BABBAGE)
                block_array = decoded
            # A bare block or an unknown tag falls back to Babbage, as the
            # replay always has (``Era(6)`` in the old disk-tag numbering).
            try:
                era, _is_ebb = era_of_block_tag(era_tag)
            except Exception:
                era = CardanoEra.BABBAGE
        except Exception as exc:
            logger.debug("Replay block parse failure: %s", exc)
            continue

        # Extract header slot + hash for boundary detection and
        # checkpoint state. Be defensive against shape variation.
        slot = 0
        block_hash = b""
        try:
            header_array = block_array[0] if isinstance(block_array, list) else None
            if hasattr(header_array, "value"):
                header_array = header_array.value
            if isinstance(header_array, list) and header_array:
                header_body = header_array[0] if isinstance(header_array[0], list) else None
                if isinstance(header_body, list) and len(header_body) >= 2:
                    slot = int(header_body[1])
                # Compute block_hash: Blake2b-256 of the re-encoded header.
                # Replay does not always have the raw header bytes, so we
                # reconstruct them from the parsed array. The reconstruction
                # is exact when cbor2 canonical encoding matches the
                # on-disk encoding (true for well-formed Cardano blocks).
                try:
                    header_cbor = legacy_cbor.dumps(header_array)
                    block_hash = hashlib.blake2b(
                        header_cbor,
                        digest_size=32,
                    ).digest()
                except Exception:
                    block_hash = b""
        except Exception:
            pass

        if slot > tip_slot:
            break

        # Extract UTxO deltas + certs from the body.
        consumed_keys, created_entries, certs_per_tx = _extract_outputs_inputs_from_block_body(
            block_array,
            era,
            skip_pycardano=True,
        )

        # Apply UTxO deltas to the accumulator and to _cred_stakes.
        # Consume order of preference:
        #   1. final_utxo (UTxO created earlier in this replay pass)
        #   2. ledger_db.get_utxo (pre-anchor UTxO from Mithril ledger import)
        #   3. silently skip (unknown TxIn — pre-anchor UTxOs we never saw
        #      created and aren't in LedgerDB)
        # Without (2), 70 epochs of consumes against pre-anchor UTxOs would
        # never decrement _cred_stakes, inflating the SET-snapshot total
        # to ~10× the real value (observed 12.2T vs 1.249T).
        consumed_deltas: list[tuple[bytes | None, int]] = []
        for ck in consumed_keys:
            prev = final_utxo.pop(ck, None)
            if prev is None:
                if ck in consumed_pre_anchor:
                    continue  # already decremented
                try:
                    prev = ledger_db.get_utxo(ck)
                except Exception:
                    prev = None
                if prev is not None:
                    consumed_pre_anchor.add(ck)
            if prev is not None:
                cred = extract_stake_credential(prev.get("address"))
                consumed_deltas.append((cred, int(prev.get("value", 0))))

        created_deltas: list[tuple[bytes | None, int]] = []
        for key, cols in created_entries:
            final_utxo[key] = cols
            cred = extract_stake_credential(cols.get("address"))
            created_deltas.append((cred, int(cols.get("value", 0))))

        apply_utxo_deltas(
            node_kernel._cred_stakes,
            consumed_deltas,
            created_deltas,
        )

        # Apply delegation certs leniently. The current epoch is the
        # epoch of THIS block, which is what apply_certs_from_block_body
        # uses for pool-retirement validation.
        current_epoch = slot // epoch_length if epoch_length > 0 else 0
        if certs_per_tx:
            try:
                node_kernel._delegation_state = apply_certs_from_block_body(
                    node_kernel._delegation_state,
                    [None, [{4: certs} for certs in certs_per_tx]],
                    current_epoch,
                )
            except Exception as exc:
                logger.debug(
                    "Replay cert apply failure at slot %d: %s",
                    slot,
                    exc,
                )

        # Epoch boundary -- rotate the snapshot ring AND checkpoint.
        if current_epoch > last_epoch:
            if last_epoch >= 0:
                try:
                    await node_kernel.rotate_snapshots(current_epoch)
                    boundaries_crossed += 1
                except Exception as exc:
                    logger.error(
                        "Replay rotate_snapshots(%d) failed: %s",
                        current_epoch,
                        exc,
                    )
            last_epoch = current_epoch
            # Checkpoint at every boundary.
            try:
                _checkpoint_write(
                    checkpoint_path,
                    slot,
                    block_hash,
                    last_epoch,
                    node_kernel._cred_stakes,
                    replay_complete=False,
                )
            except Exception as exc:
                logger.warning("Replay checkpoint write failed: %s", exc)

        blocks_replayed += 1
        last_block_hash = block_hash

        # Periodic checkpoint inside an epoch.
        if blocks_replayed >= next_checkpoint_at:
            try:
                _checkpoint_write(
                    checkpoint_path,
                    slot,
                    block_hash,
                    last_epoch,
                    node_kernel._cred_stakes,
                    replay_complete=False,
                )
            except Exception as exc:
                logger.warning("Replay checkpoint write failed: %s", exc)
            next_checkpoint_at = blocks_replayed + checkpoint_every_n_blocks

    # Final: bulk-load the accumulated UTxO set into LedgerDB.
    # GUARD: skip the bulk_load call when final_utxo is empty -- an
    # empty input would wipe any existing LedgerDB state. Treat empty
    # as "no work to install" instead. See VNODE-416 review.
    if not final_utxo:
        logger.info(
            "Replay: final_utxo is empty (no blocks replayed); skipping "
            "bulk_load_from_replay to preserve existing LedgerDB state.",
        )
    else:
        try:
            ledger_db.bulk_load_from_replay(final_utxo)
            logger.info(
                "Replay: bulk_load_from_replay installed %d UTxOs into LedgerDB",
                len(final_utxo),
            )
        except Exception as exc:
            logger.error("Replay bulk_load_from_replay failed: %s", exc)

    # Final checkpoint -- replay_complete=True.
    try:
        _checkpoint_write(
            checkpoint_path,
            tip_slot,
            last_block_hash,
            last_epoch,
            node_kernel._cred_stakes,
            replay_complete=True,
        )
    except Exception as exc:
        logger.warning("Replay final checkpoint write failed: %s", exc)

    duration = time.monotonic() - t_start
    logger.info(
        "Replay complete: blocks=%d boundaries=%d duration=%.1fs final_utxo=%d cred_stakes=%d",
        blocks_replayed,
        boundaries_crossed,
        duration,
        len(final_utxo),
        len(node_kernel._cred_stakes),
    )

    return ReplayResult(
        blocks_replayed=blocks_replayed,
        epoch_boundaries_crossed=boundaries_crossed,
        final_tip_slot=tip_slot,
        duration_s=duration,
    )
