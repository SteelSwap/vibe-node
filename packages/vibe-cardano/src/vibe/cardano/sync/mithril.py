"""Mithril snapshot import — bootstrap from a Mithril-certified snapshot.

Reads the Haskell cardano-node's ImmutableDB on-disk format (chunk files +
primary/secondary indexes) and populates our own ImmutableDB and LedgerDB.

The Mithril snapshot contains:
  - ``immutable/`` — Haskell ImmutableDB chunk/index files
  - ``volatile/`` — VolatileDB (ignored during import)
  - ``ledger/`` — Serialized ledger state snapshots

Haskell ImmutableDB on-disk format (ouroboros-consensus):
  - Chunk files: ``NNNNN.chunk`` — concatenated raw CBOR blocks
  - Primary index: ``NNNNN.primary`` — 1-byte version + array of uint32 BE
    offsets into the *secondary* index file (NOT the chunk file).
    Consecutive equal offsets indicate empty (no-block) slots.
  - Secondary index: ``NNNNN.secondary`` — 56-byte entries, one per block:
    blockOffset (Word64 BE, 8 bytes) — actual byte offset into chunk file
    headerOffset (Word16 BE, 2 bytes)
    headerSize (Word16 BE, 2 bytes)
    checksum (Word32 BE, 4 bytes) — CRC
    headerHash (32 bytes) — Blake2b-256 of the block header
    blockOrEBB (Word64 BE, 8 bytes) — SlotNo or EpochNo

We parse chunk files by: (1) reading the primary index to find which
secondary entries correspond to filled slots, (2) reading the secondary
index to get the actual chunk file byte offsets, (3) extracting block
CBOR from those byte ranges in the chunk file.

Spec references:
  Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Primary
  Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Secondary
  Ouroboros.Consensus.Storage.ImmutableDB.Impl.Types (ChunkNo)
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pyarrow as pa
from pycardano.certificate import PoolParams

from vibe.cardano.consensus.hardfork.cardano.eras import (
    BLOCK_TAG_BYRON_EBB,
    BLOCK_TAG_BYRON_MAIN,
    CardanoEra,
    block_tag_of_era,
    era_of_block_tag,
)
from vibe.cardano.consensus.praos_state import NEUTRAL, PraosState, _combine
from vibe.cardano.crypto.vrf import vrf_nonce_value
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.ledger import UTXO_SCHEMA, LedgerDB

__all__ = [
    "bootstrap_praos_nonce",
    "bootstrap_protocol_params",
    "bootstrap_stake_distribution",
    "import_mithril_snapshot",
    "parse_immutable_chunks",
    "read_mithril_anchor",
    "write_mithril_anchor",
]

logger = logging.getLogger(__name__)

# Disk tags of the last TPraos era (Alonzo), of Babbage and of Conway: the
# nonce bootstrap below branches on the disk tag it reads from the chunk.
_TAG_ALONZO = block_tag_of_era(CardanoEra.ALONZO)
_TAG_BABBAGE = block_tag_of_era(CardanoEra.BABBAGE)
_TAG_CONWAY = block_tag_of_era(CardanoEra.CONWAY)


# ---------------------------------------------------------------------------
# Mithril anchor marker (VNODE-416 Step 0)
# ---------------------------------------------------------------------------
#
# Records (anchor_slot, anchor_hash, mithril_epoch) at the time a Mithril
# snapshot is imported. Used by ``run.py`` to determine the starting slot
# for ``replay_cred_stakes`` — replay walks the immutable DB from the
# anchor forward to the current tip, applying cred_stake mutations on top
# of the Mithril-seeded ledger state. Without the marker, run.py defaults
# anchor_slot = tip_slot and replay is a no-op (the documented bug).


def write_mithril_anchor(
    marker_path: Path,
    anchor_slot: int,
    anchor_hash: bytes,
    mithril_epoch: int,
) -> None:
    """Write the Mithril anchor marker file atomically."""
    payload = {
        "anchor_slot": anchor_slot,
        "anchor_hash": anchor_hash.hex(),
        "mithril_epoch": mithril_epoch,
    }
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = marker_path.with_suffix(marker_path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload))
    tmp.replace(marker_path)


def read_mithril_anchor(marker_path: Path) -> dict[str, Any] | None:
    """Read the Mithril anchor marker; return ``None`` if missing or corrupt.

    Returns a dict with keys ``anchor_slot`` (int), ``anchor_hash`` (bytes),
    ``mithril_epoch`` (int).
    """
    if not marker_path.exists():
        return None
    try:
        data = json.loads(marker_path.read_text())
        return {
            "anchor_slot": int(data["anchor_slot"]),
            "anchor_hash": bytes.fromhex(data["anchor_hash"]),
            "mithril_epoch": int(data["mithril_epoch"]),
        }
    except (json.JSONDecodeError, KeyError, ValueError) as exc:
        logger.warning("Mithril anchor marker at %s is corrupt: %s", marker_path, exc)
        return None


# ---------------------------------------------------------------------------
# Haskell ImmutableDB index parsing
# ---------------------------------------------------------------------------
#
# The primary index maps relative slots to offsets in the *secondary* index
# (NOT the chunk file).  The secondary index entries contain the actual
# byte offset into the chunk file (``blockOffset``, Word64 BE).
#
# Primary index on-disk format (Primary.hs):
#   - 1 byte:  version number (``currentVersionNumber = 1``)
#   - N × 4 bytes: ``SecondaryOffset`` (Word32 BE) — offsets into the
#     secondary index file.  N = num_relative_slots + 1.
#     Non-decreasing; equal consecutive values ⇒ empty slot.
#
# Secondary index entry format (Secondary.hs, ``entrySize = 56`` for
# Cardano's 32-byte HeaderHash):
#   blockOffset  : Word64 BE  (8 bytes) — byte offset into chunk file
#   headerOffset : Word16 BE  (2 bytes)
#   headerSize   : Word16 BE  (2 bytes)
#   checksum     : Word32 BE  (4 bytes) — CRC
#   headerHash   : 32 bytes   — Blake2b-256 hash of the block header
#   blockOrEBB   : Word64 BE  (8 bytes) — SlotNo or EpochNo
#   Total: 56 bytes
#
# Haskell references:
#   Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Primary
#   Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Secondary

_PRIMARY_VERSION_SIZE = 1  # Word8
_SECONDARY_OFFSET_SIZE = 4  # Word32
_SECONDARY_OFFSET_FMT = ">I"  # big-endian uint32

_SECONDARY_ENTRY_SIZE = 56  # 8+2+2+4+32+8
_BLOCK_OFFSET_FMT = ">Q"  # big-endian uint64 (first 8 bytes of entry)


def _read_haskell_primary_index(primary_path: Path) -> list[int]:
    """Read secondary-index offsets from a Haskell primary index file.

    Returns:
        List of ``SecondaryOffset`` values (byte offsets into the
        ``.secondary`` file).  Consecutive equal values ⇒ empty slot.
    """
    data = primary_path.read_bytes()
    if len(data) < _PRIMARY_VERSION_SIZE + _SECONDARY_OFFSET_SIZE:
        return []

    # 1-byte version, then uint32 BE offsets.
    payload = data[_PRIMARY_VERSION_SIZE:]
    count = len(payload) // _SECONDARY_OFFSET_SIZE
    if count == 0:
        return []

    offsets: list[int] = []
    for i in range(count):
        pos = i * _SECONDARY_OFFSET_SIZE
        (val,) = struct.unpack_from(_SECONDARY_OFFSET_FMT, payload, pos)
        offsets.append(val)
    return offsets


def _read_blocks_from_secondary(
    secondary_path: Path,
    primary_offsets: list[int],
    chunk_size: int,
) -> Iterator[tuple[int, int, bytes, int]]:
    """Yield ``(start, end, header_hash, slot)`` for each block in a chunk.

    Reads all metadata directly from the secondary index — no CBOR
    decoding needed.  The secondary entry layout (56 bytes):
      blockOffset  : Word64 BE (8)  — byte offset in chunk file
      headerOffset : Word16 BE (2)
      headerSize   : Word16 BE (2)
      checksum     : Word32 BE (4)  — CRC
      headerHash   : 32 bytes       — Blake2b-256
      blockOrEBB   : Word64 BE (8)  — SlotNo or EpochNo
    """
    sec_data = secondary_path.read_bytes()

    # Collect secondary offsets for filled slots.
    filled: list[int] = []
    for i in range(len(primary_offsets) - 1):
        if primary_offsets[i + 1] > primary_offsets[i]:
            filled.append(primary_offsets[i])

    if not filled:
        return

    for idx, sec_off in enumerate(filled):
        if sec_off + _SECONDARY_ENTRY_SIZE > len(sec_data):
            continue

        # Parse the full 56-byte entry.
        (block_offset,) = struct.unpack_from(">Q", sec_data, sec_off)
        # headerOffset (2) + headerSize (2) + checksum (4) = 8 bytes at +8
        header_hash = sec_data[sec_off + 16 : sec_off + 48]  # 32 bytes
        (slot_or_epoch,) = struct.unpack_from(">Q", sec_data, sec_off + 48)

        # Determine block end offset.
        if idx + 1 < len(filled):
            next_sec_off = filled[idx + 1]
            if next_sec_off + 8 <= len(sec_data):
                (next_block_offset,) = struct.unpack_from(
                    ">Q",
                    sec_data,
                    next_sec_off,
                )
            else:
                next_block_offset = chunk_size
        else:
            next_block_offset = chunk_size

        if next_block_offset > block_offset and next_block_offset <= chunk_size:
            yield block_offset, next_block_offset, header_hash, slot_or_epoch


# ---------------------------------------------------------------------------
# Block header extraction (lightweight — just slot + hash)
# ---------------------------------------------------------------------------


def _strip_cbor_tag(data: bytes) -> tuple[int, bytes]:
    """Strip a CBOR tag prefix, return (tag_number, payload_bytes).

    CBOR major type 6 encoding:
      0xC0..0xD7: tag 0..23 in 1 byte
      0xD8 XX:    tag 24..255 in 2 bytes
    """
    if not data:
        raise ValueError("Empty CBOR bytes")

    initial = data[0]
    major_type = initial >> 5
    additional = initial & 0x1F

    if major_type != 6:
        # No tag — return tag -1 to signal untagged data.
        return -1, data

    if additional <= 23:
        return additional, data[1:]
    elif additional == 24:
        if len(data) < 2:
            raise ValueError("Truncated CBOR tag")
        return data[1], data[2:]
    else:
        raise ValueError(f"Unexpected additional info {additional} for tag")


def _extract_slot_and_hash(cbor_bytes: bytes) -> tuple[int, bytes]:
    """Extract (slot, block_hash) from a raw CBOR block.

    ImmutableDB on-disk format stores blocks as ``[era_tag, block_body]``
    where era_tag is the disk block tag (``decodeDiskHfcBlock``), read with
    ``era_of_block_tag``:
      - 0: Byron EBB, 1: Byron main block
      - 2: Shelley, 3: Allegra, 4: Mary, 5: Alonzo, 6: Babbage, 7: Conway

    The wire format uses CBOR tag 24 (embedded CBOR) wrapping, but the
    ImmutableDB stores the unwrapped form.

    For Shelley+ blocks: block_body = [header, tx_bodies, tx_witnesses, aux]
    header = [header_body, sig], header_body[1] = slot.

    For Byron blocks (era 0/1): different header structure.

    Returns:
        (slot_number, 32-byte block hash)
    """
    decoded = legacy_cbor.loads(cbor_bytes)

    # Handle CBOR tag 24 wrapping (wire format) — shouldn't appear in
    # ImmutableDB but handle defensively.
    if hasattr(decoded, "tag") and decoded.tag == 24:
        inner = decoded.value
        if isinstance(inner, bytes):
            decoded = legacy_cbor.loads(inner)
        else:
            decoded = inner

    # ImmutableDB format: [era_tag, block_body]
    if isinstance(decoded, list) and len(decoded) == 2 and isinstance(decoded[0], int):
        era_tag = decoded[0]
        block_body = decoded[1]
    elif hasattr(decoded, "tag"):
        # CBOR semantic tag wrapping (legacy)
        era_tag = decoded.tag
        block_body = decoded.value
    else:
        raise ValueError(f"Expected [era_tag, block_body], got {type(decoded).__name__}")

    if era_tag in (BLOCK_TAG_BYRON_EBB, BLOCK_TAG_BYRON_MAIN):
        # Byron EBB (tag 0) or main block (tag 1).
        _era, is_ebb = era_of_block_tag(era_tag)
        try:
            if not is_ebb:
                header = block_body[0]
                consensus_data = header[3]
                slot_id = consensus_data[0]
                epoch = slot_id[0]
                slot_in_epoch = slot_id[1]
                slot = epoch * 21600 + slot_in_epoch
            else:
                # EBB consensus data is [epoch, difficulty]; its slot is
                # epoch * epochSlots (boundaryBlockSlot, Byron Block.hs:533-539).
                header = block_body[0]
                epoch = header[3][0]
                slot = epoch * 21600
        except (IndexError, TypeError, KeyError) as exc:
            raise ValueError(f"Failed to parse Byron block header: {exc}") from exc

        header_cbor = legacy_cbor.dumps(block_body[0])
        block_hash = hashlib.blake2b(header_cbor, digest_size=32).digest()
        return slot, block_hash

    # Shelley+ block_body: [header, tx_bodies, tx_witnesses, auxiliary]
    if not isinstance(block_body, list) or len(block_body) < 4:
        raise ValueError(
            f"Expected Shelley+ block array of >= 4 elements, got "
            f"{type(block_body).__name__} (len={len(block_body) if isinstance(block_body, list) else '?'})"
        )

    header = block_body[0]
    if not isinstance(header, list) or len(header) < 2:
        raise ValueError("Expected header as 2-element array")

    header_body = header[0]
    if not isinstance(header_body, list) or len(header_body) < 2:
        raise ValueError("Expected header_body as array with slot at index 1")

    slot = header_body[1]

    header_cbor = legacy_cbor.dumps(header)
    block_hash = hashlib.blake2b(header_cbor, digest_size=32).digest()

    return slot, block_hash


# ---------------------------------------------------------------------------
# Chunk file iteration
# ---------------------------------------------------------------------------


def parse_immutable_chunks(
    chunk_dir: Path,
) -> Iterator[tuple[int, bytes, bytes]]:
    """Parse Haskell ImmutableDB chunk files, yielding blocks.

    Scans the chunk directory for ``NNNNN.chunk`` files with matching
    ``NNNNN.primary`` index files. Uses the primary index to locate block
    boundaries within each chunk, then decodes each block's header to
    extract the slot number and block hash.

    Yields:
        ``(slot, block_hash, cbor_bytes)`` tuples in chunk order.

    Args:
        chunk_dir: Directory containing ``.chunk`` and ``.primary`` files.
            This is typically ``<snapshot>/immutable/`` from a Mithril snapshot.

    Raises:
        FileNotFoundError: If chunk_dir does not exist.
    """
    if not chunk_dir.is_dir():
        raise FileNotFoundError(f"Chunk directory not found: {chunk_dir}")

    # Find all chunk files, sorted by chunk number.
    chunk_files = sorted(chunk_dir.glob("*.chunk"))
    if not chunk_files:
        logger.warning("No .chunk files found in %s", chunk_dir)
        return

    for chunk_path in chunk_files:
        chunk_stem = chunk_path.stem  # e.g., "00000"
        primary_path = chunk_path.with_suffix(".primary")
        secondary_path = chunk_path.with_suffix(".secondary")

        if not primary_path.exists():
            logger.warning("No primary index for chunk %s, skipping", chunk_stem)
            continue
        if not secondary_path.exists():
            logger.warning("No secondary index for chunk %s, skipping", chunk_stem)
            continue

        # Read the primary index (offsets into the secondary index).
        primary_offsets = _read_haskell_primary_index(primary_path)
        if len(primary_offsets) < 2:
            logger.debug("Chunk %s: primary index too short, skipping", chunk_stem)
            continue

        # Read the chunk data.
        chunk_data = chunk_path.read_bytes()
        if not chunk_data:
            continue

        # Resolve primary → secondary → chunk byte ranges.
        # Metadata (hash, slot) comes from the secondary index directly —
        # no CBOR decoding needed.
        block_count = 0
        for start, end, header_hash, slot in _read_blocks_from_secondary(
            secondary_path,
            primary_offsets,
            len(chunk_data),
        ):
            cbor_bytes = chunk_data[start:end]
            block_count += 1
            yield slot, header_hash, cbor_bytes

        logger.debug("Chunk %s: parsed %d blocks", chunk_stem, block_count)


# ---------------------------------------------------------------------------
# Ledger state import
# ---------------------------------------------------------------------------


def _decode_ledger_snapshot(
    ledger_dir: Path,
) -> pa.Table | None:
    """Attempt to decode a ledger state snapshot into a UTxO Arrow table.

    Mithril ledger snapshots contain a CBOR-encoded ledger state. The UTxO
    set is extracted and converted to our Arrow schema.

    This is a best-effort decoder — the Haskell ledger state serialization
    is complex and version-dependent. If we cannot decode it, we return None
    and the caller should fall back to replaying blocks.

    Args:
        ledger_dir: Directory containing ledger snapshot files.

    Returns:
        Arrow table with UTXO_SCHEMA, or None if decoding fails.
    """
    # Look for the ledger state file. The Haskell node names these
    # with the slot number, e.g., ``<slot>`` or ``<slot>_<hash>``.
    snapshot_files = sorted(ledger_dir.glob("*"))
    if not snapshot_files:
        logger.info(
            "No ledger snapshot files found in %s",
            ledger_dir,
            extra={"event": "mithril.ledger.empty", "path": str(ledger_dir)},
        )
        return None

    # Take the most recent (largest filename = highest slot).
    snapshot_file = snapshot_files[-1]
    logger.info(
        "Decoding ledger snapshot from %s",
        snapshot_file,
        extra={"event": "mithril.ledger.decode", "path": str(snapshot_file)},
    )

    try:
        raw = snapshot_file.read_bytes()
        # The Haskell ledger state is deeply nested CBOR. The UTxO set
        # is buried several layers deep. We attempt a shallow decode to
        # extract what we can.
        state = legacy_cbor.loads(raw)
        return _utxo_table_from_ledger_state(state)
    except Exception as exc:
        logger.warning(
            "Could not decode ledger snapshot %s: %s — "
            "will fall back to block replay for UTxO set",
            snapshot_file,
            exc,
        )
        return None


def _utxo_table_from_ledger_state(state: Any) -> pa.Table | None:
    """Extract UTxO entries from a decoded Haskell ledger state.

    The Haskell NewEpochState serialization (simplified):
      [nesEL, nesBprev, nesBcur, nesEs, nesRu, nesPd, stashAvvm]
    where nesEs (EpochState) contains the UTxOState deep inside.

    This is inherently fragile — the exact nesting depends on the era
    and serialization version. We try common patterns and bail if none match.

    Returns:
        Arrow table, or None if extraction fails.
    """
    keys: list[bytes] = []
    tx_hashes: list[bytes] = []
    tx_indices: list[int] = []
    addresses: list[str] = []
    values: list[int] = []
    datum_hashes: list[bytes] = []

    utxo_map = _find_utxo_map(state)
    if utxo_map is None:
        return None

    for txin, txout in utxo_map.items():
        try:
            if isinstance(txin, (list, tuple)) and len(txin) >= 2:
                tx_hash = txin[0] if isinstance(txin[0], bytes) else b""
                tx_idx = int(txin[1])
            elif isinstance(txin, bytes) and len(txin) >= 34:
                tx_hash = txin[:32]
                tx_idx = int.from_bytes(txin[32:34], "big")
            else:
                continue

            # Build the 34-byte key
            key = tx_hash[:32].ljust(32, b"\x00") + tx_idx.to_bytes(2, "big")

            # Extract address and value from TxOut
            addr = ""
            val = 0
            dhash = b""

            if isinstance(txout, (list, tuple)):
                if len(txout) >= 2:
                    addr_raw = txout[0]
                    addr = addr_raw.hex() if isinstance(addr_raw, bytes) else str(addr_raw)
                    val_raw = txout[1]
                    if isinstance(val_raw, int):
                        val = val_raw
                    elif isinstance(val_raw, (list, tuple)) and len(val_raw) >= 1:
                        val = int(val_raw[0]) if isinstance(val_raw[0], int) else 0
                if len(txout) >= 3 and isinstance(txout[2], bytes):
                    dhash = txout[2]
            elif isinstance(txout, dict):
                addr = str(txout.get(0, ""))
                val_entry = txout.get(1, 0)
                val = val_entry if isinstance(val_entry, int) else 0
                dhash = txout.get(2, b"")
                if not isinstance(dhash, bytes):
                    dhash = b""

            keys.append(key)
            tx_hashes.append(tx_hash[:32].ljust(32, b"\x00"))
            tx_indices.append(tx_idx)
            addresses.append(addr)
            values.append(val)
            datum_hashes.append(dhash)

        except ValueError, TypeError, IndexError:
            continue

    if not keys:
        return None

    return pa.table(
        {
            "key": keys,
            "tx_hash": tx_hashes,
            "tx_index": pa.array(tx_indices, type=pa.uint16()),
            "address": addresses,
            "value": pa.array(values, type=pa.uint64()),
            "datum_hash": datum_hashes,
        },
        schema=UTXO_SCHEMA,
    )


def _find_utxo_map(obj: Any, depth: int = 0, max_depth: int = 10) -> dict | None:
    """Recursively search a decoded CBOR structure for a UTxO-like map.

    A UTxO map is a dict where keys are either:
      - (bytes, int) tuples (TxIn)
      - bytes of length >= 34 (serialized TxIn)

    Returns the first matching dict found, or None.
    """
    if depth > max_depth:
        return None

    if isinstance(obj, dict) and len(obj) > 0:
        # Check if this looks like a UTxO map.
        sample_key = next(iter(obj))
        if isinstance(sample_key, (list, tuple)) and len(sample_key) >= 2:
            if isinstance(sample_key[0], bytes):
                return obj
        if isinstance(sample_key, bytes) and len(sample_key) >= 34:
            return obj

        # Recurse into values.
        for v in obj.values():
            result = _find_utxo_map(v, depth + 1, max_depth)
            if result is not None:
                return result

    if isinstance(obj, (list, tuple)):
        for item in obj:
            result = _find_utxo_map(item, depth + 1, max_depth)
            if result is not None:
                return result

    return None


# ---------------------------------------------------------------------------
# Nonce bootstrap from Mithril snapshot
# ---------------------------------------------------------------------------


def bootstrap_praos_nonce(
    immutable_dir: Path,
    genesis_hash: bytes,
    epoch_length: int,
    security_param: int,
    active_slot_coeff: float,
    stop_at_epoch: int | None = None,
) -> PraosState:
    """Compute the current PraosState by replaying all block headers.

    Scans the Haskell ImmutableDB chunk files to extract VRF output,
    slot, and prev_hash from each block header, then evolves the nonce
    through all epoch boundaries.

    Uses ``headerOffset`` and ``headerSize`` from the Haskell secondary
    index to read just the header CBOR — skips block bodies entirely.

    Args:
        immutable_dir: Path to the ``immutable/`` directory in the snapshot.
        genesis_hash: Genesis hash for initial nonce seeding.
        epoch_length: Slots per epoch.
        security_param: Security parameter k.
        active_slot_coeff: Active slot coefficient f.

    Returns:
        The evolved PraosState at the snapshot tip.
    """
    from vibe.cardano.consensus.praos_state import (
        PraosState,
        genesis_praos_state,
        tick_praos_state,
    )

    state = genesis_praos_state(
        genesis_hash,
        epoch_length,
        security_param,
        active_slot_coeff,
    )

    # Pre-compute stability windows.
    # TPraos + Babbage: ceil(3k/f).  Conway+: ceil(4k/f).
    _window_3kf = math.ceil(3 * security_param / active_slot_coeff)
    _window_4kf = math.ceil(4 * security_param / active_slot_coeff)

    chunk_files = sorted(immutable_dir.glob("*.chunk"))
    block_count = 0
    skipped_decode = 0  # CBOR shape mismatches — must stay 0 in healthy snapshots
    skipped_index = 0  # primary/secondary index issues
    last_era_tag = -1  # final block's era tag, used to set window on tip state
    last_slot = -1  # final block's slot, surfaced in the completion log
    last_chunk_name: str | None = None  # final chunk file walked

    for chunk_path in chunk_files:
        primary_path = chunk_path.with_suffix(".primary")
        secondary_path = chunk_path.with_suffix(".secondary")

        if not primary_path.exists() or not secondary_path.exists():
            continue

        primary_offsets = _read_haskell_primary_index(primary_path)
        if len(primary_offsets) < 2:
            continue

        chunk_data = chunk_path.read_bytes()
        sec_data = secondary_path.read_bytes()
        if not chunk_data:
            continue

        # Collect filled slots from primary index.
        filled: list[int] = []
        for i in range(len(primary_offsets) - 1):
            if primary_offsets[i + 1] > primary_offsets[i]:
                filled.append(primary_offsets[i])

        for sec_off in filled:
            if sec_off + _SECONDARY_ENTRY_SIZE > len(sec_data):
                continue

            # Parse secondary entry for block location and slot.
            (block_offset,) = struct.unpack_from(">Q", sec_data, sec_off)
            (header_offset,) = struct.unpack_from(">H", sec_data, sec_off + 8)
            (header_size,) = struct.unpack_from(">H", sec_data, sec_off + 10)
            header_hash = sec_data[sec_off + 16 : sec_off + 48]
            (slot,) = struct.unpack_from(">Q", sec_data, sec_off + 48)

            # Read just the header CBOR from the chunk.
            hdr_start = block_offset + header_offset
            hdr_end = hdr_start + header_size
            if hdr_end > len(chunk_data):
                continue

            header_cbor = chunk_data[hdr_start:hdr_end]

            # Decode header to extract prev_hash and VRF output.
            # Failures are tracked but do NOT silently skip: silent skips
            # cause cumulative divergence from Haskell, which validates
            # EVERY immutable header.
            try:
                prev_hash, vrf_output, hdr_field_count = _extract_nonce_fields(
                    header_cbor,
                    slot,
                )
            except _NonceFieldExtractError as exc:
                skipped_decode += 1
                if skipped_decode <= 5:
                    logger.warning(
                        "Nonce bootstrap: header decode failed (%s); skipping. "
                        "Repeated occurrences will silently corrupt the nonce.",
                        exc,
                    )
                continue
            except Exception as exc:
                skipped_decode += 1
                if skipped_decode <= 5:
                    logger.warning(
                        "Nonce bootstrap: header decode raised %s; skipping",
                        exc.__class__.__name__,
                    )
                continue

            # Epoch boundary tick — must walk EACH intermediate epoch
            # one step at a time. ``tick_praos_state`` only applies the
            # boundary mixing once per call; jumping multiple epochs in a
            # single call would skip intermediate ``candidate ⭒ lastEpochBlockNonce``
            # mixings. Haskell's ``tickChainDepState`` is called per slot
            # by the consensus layer, so empty epochs still get ticked.
            block_epoch = slot // epoch_length
            while block_epoch > state.current_epoch:
                state = tick_praos_state(state, state.current_epoch + 1)
                if stop_at_epoch is not None and state.current_epoch >= stop_at_epoch:
                    logger.info(
                        "Nonce bootstrap stopped at epoch %d: nonce=%s",
                        state.current_epoch,
                        state.epoch_nonce.hex()[:16],
                    )
                    return state

            # Era detection: read the era tag from the block start in the
            # chunk. The ImmutableDB block format is [era_tag, block_body].
            # era_tag is the disk tag: 5=Alonzo, 6=Babbage, 7=Conway.
            era_tag = _read_era_tag(chunk_data, block_offset)
            last_era_tag = era_tag
            last_slot = slot
            last_chunk_name = chunk_path.name

            # Era-aware seed extraction. This three-way branch is REQUIRED
            # for byte-equivalence with the Haskell oracle, and it was proven
            # empirically: a uniform ``vrf_nonce_value(vrf_output)`` produced
            # epoch 1254 nonce ``2f59829e...``; the era-aware branch below
            # produces ``25f66abf1c1a8a137d399e0fe3d8a9a15c04aad21b568a8aeb60d9042714bc51``
            # which matches Koios for preview epoch 1254.
            #
            # Source-of-record:
            #   * TPraos (Shelley/Allegra/Mary/Alonzo, era_tag in 2..5):
            #     ``Cardano.Protocol.TPraos.*`` in
            #     vendor/cardano-ledger/libs/cardano-protocol-tpraos/ —
            #     mkSeed feeds the RAW Blake2b of the VRF output into the
            #     evolving-nonce combine.
            #   * Praos (Babbage/Conway, era_tag in 6..7):
            #     ``Cardano.Ledger.BaseTypes.mkNonceFromOutputVRF``
            #     (vendor/cardano-ledger/libs/cardano-ledger-core/src/
            #      Cardano/Ledger/BaseTypes.hs:574-578) which applies the
            #     double-hash via ``vrf_nonce_value`` before combining.
            #
            # The randomness-stabilisation window is independently era-aware:
            #   ceil(4k/f) for Conway (era_tag >= 7)
            #   ceil(3k/f) for everything else (TPraos + Babbage)
            if era_tag <= _TAG_ALONZO:
                # TPraos (Shelley/Allegra/Mary/Alonzo): raw Blake2b of VRF output.
                # This matches Cardano.Protocol.TPraos.* in vendor/cardano-ledger.
                nonce_val = hashlib.blake2b(vrf_output, digest_size=32).digest()
                window = _window_3kf
            elif era_tag == _TAG_BABBAGE:
                # Babbage: Praos hash, 3k/f window (backward-compat override).
                nonce_val = vrf_nonce_value(vrf_output)
                window = _window_3kf
            else:
                # Conway+: Praos hash, 4k/f window.
                nonce_val = vrf_nonce_value(vrf_output)
                window = _window_4kf

            new_evolving = _combine(state.evolving_nonce, nonce_val)
            first_slot_next = (state.current_epoch + 1) * epoch_length
            if slot + window < first_slot_next:
                new_candidate = new_evolving
            else:
                new_candidate = state.candidate_nonce
            new_lab = NEUTRAL if prev_hash == NEUTRAL else prev_hash

            state = PraosState(
                epoch_nonce=state.epoch_nonce,
                evolving_nonce=new_evolving,
                candidate_nonce=new_candidate,
                lab_nonce=new_lab,
                last_epoch_block_nonce=state.last_epoch_block_nonce,
                current_epoch=state.current_epoch,
                epoch_length=state.epoch_length,
                security_param=state.security_param,
                active_slot_coeff=state.active_slot_coeff,
                randomness_stabilisation_window=state.randomness_stabilisation_window,
            )
            block_count += 1

            if block_count % 100_000 == 0:
                logger.info(
                    "Nonce bootstrap: %d blocks, epoch %d, slot %d",
                    block_count,
                    state.current_epoch,
                    slot,
                )

    # Era-aware stability window for the LIVE per-block path.
    # The live ``reupdate_praos_state`` defaults to ceil(3k/f); for Conway+
    # snapshots we must hand it the correct ceil(4k/f) explicitly so
    # candidate-nonce freeze boundaries match Haskell going forward.
    if last_era_tag >= _TAG_CONWAY:
        live_window = _window_4kf
    elif last_era_tag >= 0:
        live_window = _window_3kf
    else:
        live_window = None

    if live_window is not None and state.randomness_stabilisation_window != live_window:
        state = PraosState(
            epoch_nonce=state.epoch_nonce,
            evolving_nonce=state.evolving_nonce,
            candidate_nonce=state.candidate_nonce,
            lab_nonce=state.lab_nonce,
            last_epoch_block_nonce=state.last_epoch_block_nonce,
            current_epoch=state.current_epoch,
            epoch_length=state.epoch_length,
            security_param=state.security_param,
            active_slot_coeff=state.active_slot_coeff,
            randomness_stabilisation_window=live_window,
        )

    # Surface the snapshot tip (last walked slot + last chunk file) so
    # DB-short conditions are obvious in the log. The legacy path scans
    # chunk files directly so the chunk file name doubles as the
    # immutable_db tip indicator (mirrors the async sibling's
    # ``immutable_db._tip_slot`` surfacing at mithril.py:1074-1083).
    logger.info(
        "Nonce bootstrap complete: %d blocks, epoch %d, "
        "(immutable_db tip=slot %s, chunk=%s), "
        "skipped_decode=%d skipped_index=%d last_era=%d window=%s nonce=%s",
        block_count,
        state.current_epoch,
        last_slot,
        last_chunk_name,
        skipped_decode,
        skipped_index,
        last_era_tag,
        live_window,
        state.epoch_nonce.hex(),
    )
    if skipped_decode > 0:
        logger.warning(
            "Nonce bootstrap: %d headers were silently skipped — "
            "the epoch_nonce is NOT byte-equivalent to the Haskell node. "
            "Investigate the warnings above and audit _extract_nonce_fields.",
            skipped_decode,
        )
    return state


async def bootstrap_praos_nonce_from_immutabledb(
    immutable_db: Any,
    genesis_hash: bytes,
    epoch_length: int,
    security_param: int,
    active_slot_coeff: float,
    stop_at_epoch: int | None = None,
) -> PraosState:
    """Compute current PraosState by replaying vibe-node's ImmutableDB.

    Same per-block + per-epoch algorithm as ``bootstrap_praos_nonce``,
    but iterates blocks via ``ImmutableDB.iter_from()`` instead of
    globbing Haskell archive-format files. Use this when the data lives
    in our own ImmutableDB layout (``chunks/``, ``primary/``,
    ``secondary/`` subdirectories with ``.dat`` / ``.idx`` extensions),
    as written by ``import_mithril_snapshot`` after archive extraction.

    Async because ``ImmutableDB.iter_from()`` is an async generator.
    Must be awaited from within an already-running asyncio loop (e.g.,
    inside ``_legacy_async_init`` in run.py). The Haskell-archive-format
    ``bootstrap_praos_nonce`` is sync and remains a sync function.
    """
    from vibe.cardano.consensus.praos_state import (
        PraosState,
        genesis_praos_state,
        tick_praos_state,
    )
    from vibe.cardano.serialization.block import (
        decode_block_header,
    )

    state = genesis_praos_state(
        genesis_hash,
        epoch_length,
        security_param,
        active_slot_coeff,
    )

    _window_3kf = math.ceil(3 * security_param / active_slot_coeff)
    _window_4kf = math.ceil(4 * security_param / active_slot_coeff)

    block_count = 0
    skipped_decode = 0
    last_era_tag = -1
    # Slot 0, any hash. iter_from interprets this as "from the
    # beginning of immutable history".
    start_key = b"\x00" * 8 + b"\x00" * 32

    # VNODE-416 Step 3: pre-collect blocks synchronously to avoid the
    # cbor2pure/asyncio race that silently skipped ~4,985 of 4.3M blocks
    # under the async iter_from path. See immutable.py::iter_from_blocking
    # for the full root-cause writeup.
    block_items = immutable_db.iter_from_blocking(start_key)
    logger.info(
        "Nonce bootstrap (ImmutableDB): pre-collected %d blocks; beginning sequential decode",
        len(block_items),
    )

    for _key, cbor_bytes in block_items:
        # Cheap byte-level Byron detect: preview's first ~8640 blocks
        # are Byron (slots 0,20,40,... — 20 slots/block under
        # Ouroboros Classic BFT). Byron blocks don't contribute to the
        # Praos nonce (Praos starts at Shelley = era 2). Two on-wire
        # forms encountered:
        #   (a) Bare CBOR tag 0 / 1 — outer byte 0xc0 / 0xc1.
        #   (b) HFC list wrap [era_int, body] — outer bytes 0x82 0x00
        #       or 0x82 0x01. cbor2 by default converts tag-0 and tag-1
        #       to datetime/int (semantic tag handling), so the list
        #       wrapping fails our int-check below; skip at the byte
        #       level before decoding.
        if cbor_bytes:
            b0 = cbor_bytes[0]
            if b0 in (0xC0, 0xC1):
                continue
            if b0 == 0x82 and len(cbor_bytes) >= 2 and cbor_bytes[1] in (0x00, 0x01):
                continue
        # Always use the bombproof decode_block_header from block.py.
        # The custom envelope-unwrap path I tried first kept misreading
        # otherwise-valid blocks (cbor2pure quirk under the live event
        # loop); decode_block_header has been battle-tested in
        # peer_manager and handles every era cleanly.
        try:
            hdr = decode_block_header(cbor_bytes)
        except NotImplementedError:
            # Byron block — block.py raises this for Byron. Skip
            # cleanly: Byron doesn't contribute to Praos nonce.
            continue
        except Exception as exc:
            # VNODE-416 Step 3: with iter_from_blocking there is no
            # task interleaving, so a decode failure here means the
            # block itself is corrupt or its era is unsupported.
            # Crash loudly with full context — silent skips caused
            # cumulative nonce drift in production.
            slot_hint = struct.unpack(">Q", _key[:8])[0] if len(_key) >= 8 else -1
            hash_hint = _key[8:40].hex() if len(_key) >= 40 else "<short-key>"
            logger.error(
                "Nonce bootstrap (ImmutableDB): FATAL header decode "
                "failure at slot=%d hash=%s key=%s: %s: %s — block is "
                "corrupt or era unsupported. Restore from a known-good "
                "Mithril snapshot or inspect the immutable DB.",
                slot_hint,
                hash_hint,
                _key.hex()[:24],
                type(exc).__name__,
                exc,
            )
            raise RuntimeError(
                f"Nonce bootstrap aborted: header decode failed at "
                f"slot={slot_hint} hash={hash_hint}: "
                f"{type(exc).__name__}: {exc}"
            ) from exc

        # hdr.era is the CardanoEras index; the branches below use disk tags.
        era_tag = block_tag_of_era(hdr.era)
        slot = hdr.slot
        prev_hash = hdr.prev_hash if hdr.prev_hash else NEUTRAL
        vrf_output = getattr(hdr, "vrf_output", None) or b""
        if isinstance(vrf_output, (list, tuple)) and len(vrf_output) >= 2:
            vrf_output = vrf_output[1] if isinstance(vrf_output[1], bytes) else vrf_output[0]

        if not vrf_output or len(vrf_output) != 64:
            # VNODE-416 Step 3: malformed VRF output on a non-Byron
            # header is fatal — the block contributes to the nonce
            # and we cannot silently skip without diverging from
            # Haskell. With iter_from_blocking decode is deterministic,
            # so this is real corruption, not a race.
            logger.error(
                "Nonce bootstrap (ImmutableDB): FATAL slot %d era %d "
                "had VRF output length %d (expected 64) — block is "
                "corrupt. key=%s",
                slot,
                era_tag,
                len(vrf_output),
                _key.hex()[:24],
            )
            raise RuntimeError(
                f"Nonce bootstrap aborted: VRF output length "
                f"{len(vrf_output)} at slot={slot} era={era_tag} "
                f"(expected 64)"
            )

        # Walk every intermediate epoch boundary.
        block_epoch = slot // epoch_length
        while block_epoch > state.current_epoch:
            state = tick_praos_state(state, state.current_epoch + 1)
            if stop_at_epoch is not None and state.current_epoch >= stop_at_epoch:
                logger.info(
                    "Nonce bootstrap stopped at epoch %d: nonce=%s",
                    state.current_epoch,
                    state.epoch_nonce.hex()[:16],
                )
                return state

        last_era_tag = era_tag
        # Era-aware seed extraction. This three-way branch is REQUIRED
        # for byte-equivalence with the Haskell oracle, and it was proven
        # empirically: a uniform ``vrf_nonce_value(vrf_output)`` produced
        # epoch 1254 nonce ``2f59829e...``; the era-aware branch below
        # produces ``25f66abf1c1a8a137d399e0fe3d8a9a15c04aad21b568a8aeb60d9042714bc51``
        # which matches Koios for preview epoch 1254.
        #
        # Source-of-record:
        #   * TPraos (Shelley/Allegra/Mary/Alonzo, era_tag in 2..5):
        #     ``Cardano.Protocol.TPraos.*`` in
        #     vendor/cardano-ledger/libs/cardano-protocol-tpraos/ — mkSeed
        #     feeds the RAW Blake2b of the VRF output into the
        #     evolving-nonce combine.
        #   * Praos (Babbage/Conway, era_tag in 6..7):
        #     ``Cardano.Ledger.BaseTypes.mkNonceFromOutputVRF``
        #     (vendor/cardano-ledger/libs/cardano-ledger-core/src/
        #      Cardano/Ledger/BaseTypes.hs:574-578) which applies the
        #     double-hash via ``vrf_nonce_value`` before combining.
        #
        # The randomness-stabilisation window is independently era-aware:
        #   ceil(4k/f) for Conway (era_tag >= 7)
        #   ceil(3k/f) for everything else (TPraos + Babbage)
        if era_tag <= _TAG_ALONZO:
            # TPraos (Shelley/Allegra/Mary/Alonzo): raw Blake2b of VRF output.
            # This matches Cardano.Protocol.TPraos.* in vendor/cardano-ledger.
            nonce_val = hashlib.blake2b(vrf_output, digest_size=32).digest()
            window = _window_3kf
        elif era_tag == _TAG_BABBAGE:
            # Babbage: Praos hash, 3k/f window (backward-compat override).
            nonce_val = vrf_nonce_value(vrf_output)
            window = _window_3kf
        else:
            # Conway+: Praos hash, 4k/f window.
            nonce_val = vrf_nonce_value(vrf_output)
            window = _window_4kf

        new_evolving = _combine(state.evolving_nonce, nonce_val)
        first_slot_next = (state.current_epoch + 1) * epoch_length
        if slot + window < first_slot_next:
            new_candidate = new_evolving
        else:
            new_candidate = state.candidate_nonce
        new_lab = NEUTRAL if prev_hash == NEUTRAL else prev_hash

        state = PraosState(
            epoch_nonce=state.epoch_nonce,
            evolving_nonce=new_evolving,
            candidate_nonce=new_candidate,
            lab_nonce=new_lab,
            last_epoch_block_nonce=state.last_epoch_block_nonce,
            current_epoch=state.current_epoch,
            epoch_length=state.epoch_length,
            security_param=state.security_param,
            active_slot_coeff=state.active_slot_coeff,
            randomness_stabilisation_window=state.randomness_stabilisation_window,
        )
        block_count += 1

        if block_count % 100_000 == 0:
            logger.info(
                "Nonce bootstrap (ImmutableDB): %d blocks, epoch %d, slot %d",
                block_count,
                state.current_epoch,
                slot,
            )

    if last_era_tag >= _TAG_CONWAY:
        live_window = _window_4kf
    elif last_era_tag >= 0:
        live_window = _window_3kf
    else:
        live_window = None

    if live_window is not None and state.randomness_stabilisation_window != live_window:
        state = PraosState(
            epoch_nonce=state.epoch_nonce,
            evolving_nonce=state.evolving_nonce,
            candidate_nonce=state.candidate_nonce,
            lab_nonce=state.lab_nonce,
            last_epoch_block_nonce=state.last_epoch_block_nonce,
            current_epoch=state.current_epoch,
            epoch_length=state.epoch_length,
            security_param=state.security_param,
            active_slot_coeff=state.active_slot_coeff,
            randomness_stabilisation_window=live_window,
        )

    # Surface the ImmutableDB tip alongside the walked tip so DB-short
    # conditions are obvious in the log (e.g. snapshot lags live tip by
    # thousands of slots; the post-snapshot range must be caught up via
    # the live chain-sync path).
    _immutable_tip_slot = getattr(immutable_db, "_tip_slot", None)
    logger.info(
        "Nonce bootstrap (ImmutableDB) complete: %d blocks -> epoch %d "
        "(immutable_db tip=slot %s), skipped_decode=%d last_era=%d "
        "window=%s nonce=%s",
        block_count,
        state.current_epoch,
        _immutable_tip_slot,
        skipped_decode,
        last_era_tag,
        live_window,
        state.epoch_nonce.hex(),
    )
    # VNODE-416 Step 3: iter_from_blocking eliminates the asyncio
    # interleaving race, so any non-zero skip count means we hit an
    # unhandled code path. Fail loudly rather than ship a nonce that
    # silently drifts from Haskell.
    if skipped_decode > 0:
        logger.error(
            "Nonce bootstrap (ImmutableDB): FATAL — %d headers were "
            "skipped despite iter_from_blocking. The bootstrap path "
            "has an unhandled error case; the epoch_nonce is NOT "
            "byte-equivalent to the Haskell node.",
            skipped_decode,
        )
        raise RuntimeError(
            f"Skipped {skipped_decode} blocks during nonce bootstrap; "
            "bootstrap cannot proceed with incomplete nonce history."
        )
    return state


def _read_era_tag(chunk_data: bytes, block_offset: int) -> int:
    """Read the era tag from the start of a block in a chunk.

    ImmutableDB blocks are stored as ``[era_tag, block_body]``.
    The CBOR encoding starts with 0x82 (2-element array) followed by
    the era tag as a small unsigned integer (0x00–0x17 for tags 0–23).

    Returns the era tag (5=Alonzo, 6=Babbage, 7=Conway), or -1 on error.
    """
    if block_offset + 2 > len(chunk_data):
        return -1
    # 0x82 = CBOR array of 2 elements
    if chunk_data[block_offset] != 0x82:
        return -1
    return chunk_data[block_offset + 1]


class _NonceFieldExtractError(ValueError):
    """Raised when a block header's nonce-relevant fields cannot be extracted.

    Per Haskell semantics every immutable header MUST contribute to the
    nonce evolution. Silently dropping a header would cause cumulative
    divergence from the Haskell node, so we raise and let the caller
    decide policy (abort vs. count + log).
    """


def _extract_nonce_fields(
    header_cbor: bytes,
    slot: int,
) -> tuple[bytes, bytes, int]:
    """Extract prev_hash, VRF output, and header field count from a CBOR header.

    The header is ``[header_body, signature]`` where header_body is an
    array with prev_hash at index 2 and VRF cert at index 5.

    For Shelley-Alonzo (TPraos): 15-field header_body, two VRF certs
    For Babbage+ (Praos):        10-field header_body, one VRF cert

    Returns:
        ``(prev_hash, vrf_output, header_body_field_count)`` where
        ``prev_hash`` is the 32-byte parent hash (32 zero bytes if the
        header carries no prev_hash, i.e. the genesis successor) and
        ``vrf_output`` is the raw 64-byte VRF output.

    Raises:
        _NonceFieldExtractError: if the CBOR shape does not match a
            recognised Shelley-era or Praos-era header layout, or if
            the VRF output is not exactly 64 bytes.
    """
    header = legacy_cbor.loads(header_cbor)

    if not isinstance(header, list) or len(header) < 2:
        raise _NonceFieldExtractError(f"slot {slot}: header is not a 2+-element list")

    header_body = header[0]
    if not isinstance(header_body, list) or len(header_body) < 6:
        raise _NonceFieldExtractError(f"slot {slot}: header_body is not a 6+-element list")

    # prev_hash is at index 2.  ``None`` here means "no parent" (the
    # genesis successor); we encode that as NEUTRAL (32 zero bytes).
    prev_hash = header_body[2]
    if prev_hash is None:
        prev_hash = b"\x00" * 32
    elif not isinstance(prev_hash, bytes) or len(prev_hash) != 32:
        raise _NonceFieldExtractError(f"slot {slot}: prev_hash is not a 32-byte string")

    # VRF cert at index 5: [vrf_output, vrf_proof]
    vrf_cert = header_body[5]
    if not isinstance(vrf_cert, (list, tuple)) or len(vrf_cert) < 1:
        raise _NonceFieldExtractError(f"slot {slot}: VRF cert at index 5 is not a list/tuple")
    vrf_output = vrf_cert[0]
    if not isinstance(vrf_output, bytes) or len(vrf_output) != 64:
        raise _NonceFieldExtractError(
            f"slot {slot}: VRF output is not a 64-byte string "
            f"(got {type(vrf_output).__name__} len="
            f"{len(vrf_output) if isinstance(vrf_output, bytes) else 'n/a'})"
        )

    return prev_hash, vrf_output, len(header_body)


# ---------------------------------------------------------------------------
# Main import function
# ---------------------------------------------------------------------------


def bootstrap_protocol_params(
    snapshot_dir: Path,
    genesis_params: dict[str, Any],
) -> dict[str, Any]:
    """Extract current protocol parameters from the Mithril ledger state.

    The Mithril snapshot includes a serialized ledger state at
    ``<snapshot>/ledger/<slot>/state``. This contains the authoritative
    protocol parameters as applied by the Haskell node, including all
    on-chain governance updates and hard-fork defaults.

    The Conway PParams are stored as a 31-element CBOR array at a known
    path in the ``NewEpochState`` structure:
        root[1][0][6][1][1][1][3][1][1][3][3]
    (cgsCurPParams inside ConwayGovState inside EpochState)

    Falls back to scanning on-chain update proposals from blocks if the
    ledger state cannot be decoded.

    Haskell refs:
        Cardano.Ledger.Conway.PParams (ConwayPParams serialization)
        Cardano.Ledger.Conway.Governance (ConwayGovState.cgsCurPParams)

    Args:
        snapshot_dir: Root of the Mithril snapshot (contains ledger/).
        genesis_params: Fallback protocol parameters from genesis files.

    Returns:
        Protocol parameters dict with current values.
    """
    # Conway PParams array index → our param name mapping.
    # The Haskell ConwayPParams is serialized as a 31-element CBOR array.
    _PPARAM_INDEX_MAP: dict[int, str] = {
        0: "minFeeA",
        1: "minFeeB",
        2: "maxBlockBodySize",
        3: "maxTxSize",
        4: "maxBlockHeaderSize",
        5: "keyDeposit",
        6: "poolDeposit",
        7: "eMax",
        8: "nOpt",
        # 9: a0 (Fraction), 10: rho (Fraction), 11: tau (Fraction)
        12: "protocolVersion",  # [major, minor]
        13: "minPoolCost",
        14: "coinsPerUTxOByte",
        # 15: costModels (dict)
        # 16: executionPrices ([priceMem, priceSteps] as Fractions)
        17: "maxTxExUnits",  # [mem, steps]
        18: "maxBlockExUnits",  # [mem, steps]
        19: "maxValueSize",
        20: "collateralPercentage",
        21: "maxCollateralInputs",
    }

    params = dict(genesis_params)
    ledger_dir = snapshot_dir / "ledger"

    if not ledger_dir.is_dir():
        logger.warning("No ledger directory in snapshot — using genesis params")
        return params

    # Find the latest ledger state file (highest slot number).
    state_dirs = sorted(ledger_dir.iterdir())
    if not state_dirs:
        logger.warning("Empty ledger directory — using genesis params")
        return params

    state_file = state_dirs[-1] / "state"
    if not state_file.exists():
        logger.warning("No state file in %s — using genesis params", state_dirs[-1])
        return params

    try:
        raw = state_file.read_bytes()
        decoded = legacy_cbor.loads(raw)

        # Navigate to cgsCurPParams in the Conway NewEpochState.
        # Path: root[1][0][6][1][1][1][3][1][1][3][3]
        # This is: [version, [header, [enc_ver, [nes...]]]]
        #   → nes[3] = EpochState → es[3] = LedgerState → ls[3] = GovState
        #   → gov[3] = cgsCurPParams
        pparams_arr = decoded[1][0][6][1][1][1][3][1][1][3][3]

        if not isinstance(pparams_arr, (list, tuple)) or len(pparams_arr) < 22:
            raise ValueError(
                f"Expected 31-element PParams array, got {type(pparams_arr).__name__}"
                f"({len(pparams_arr) if hasattr(pparams_arr, '__len__') else '?'})"
            )

        # Extract known parameters.
        for idx, param_name in _PPARAM_INDEX_MAP.items():
            if idx >= len(pparams_arr):
                continue
            val = pparams_arr[idx]

            if param_name == "protocolVersion" and isinstance(val, (list, tuple)):
                params[param_name] = {"major": val[0], "minor": val[1]}
            elif param_name in ("maxBlockExUnits", "maxTxExUnits") and isinstance(
                val, (list, tuple)
            ):
                params[param_name] = {"exUnitsMem": val[0], "exUnitsSteps": val[1]}
            elif isinstance(val, int):
                params[param_name] = val

        logger.info(
            "Protocol params from ledger state: maxBlockSize=%s, maxBlockExUnits=%s, version=%s",
            params.get("maxBlockBodySize"),
            params.get("maxBlockExUnits"),
            params.get("protocolVersion"),
        )

    except Exception as exc:
        logger.warning(
            "Could not decode ledger state for protocol params: %s — using genesis params",
            exc,
        )

    return params


def bootstrap_delegation_state(
    snapshot_dir: Path,
) -> tuple[
    dict[bytes, bytes],
    dict[bytes, int],
    set[bytes],
    dict[bytes, int],
    dict[bytes, PoolParams],
]:
    """Extract delegation state from the Mithril ledger state.

    Reads the mark snapshot from the ``NewEpochState``:
      ls[0] = [rewards_map, delegations_map, pools_map]

    The Shelley CBOR encoding of ``PoolParams`` is a 9-element array
    ``(operator, vrf_keyhash, pledge, cost, margin, reward_account,
    pool_owners, relays, pool_metadata)``. ``pools_map`` carries a real
    PoolParams per pool; we reconstruct it with
    ``pycardano.certificate.PoolParams.from_primitive`` so downstream code
    (``snap.build_pool_info_map``) can read the real ``vrf_keyhash`` and
    ``operator`` instead of an empty dict (VNODE-416 silent VRF VK bug).

    Returns:
        Tuple of (delegations, rewards, pool_ids, cred_stakes, pool_params):
          - delegations: stake_credential_hash → pool_key_hash
          - rewards: stake_credential_hash → lovelace balance
          - pool_ids: set of registered pool key hashes that decoded cleanly
          - cred_stakes: stake_credential_hash → total lovelace (rewards + UTxO)
          - pool_params: pool_key_hash → PoolParams (only pools that decoded;
            silently empty-dict population is no longer possible)
        All empty if the ledger state cannot be decoded.
    """
    empty: tuple[
        dict[bytes, bytes],
        dict[bytes, int],
        set[bytes],
        dict[bytes, int],
        dict[bytes, PoolParams],
    ] = ({}, {}, set(), {}, {})
    ledger_dir = snapshot_dir / "ledger"
    if not ledger_dir.is_dir():
        return empty

    state_dirs = sorted(ledger_dir.iterdir())
    if not state_dirs:
        return empty

    state_file = state_dirs[-1] / "state"
    if not state_file.exists():
        return empty

    try:
        raw = state_file.read_bytes()
        decoded = legacy_cbor.loads(raw)

        nes = decoded[1][0][6][1][1][1]
        es = nes[3]
        ls = es[2]

        # ls[0] = mark snapshot = [rewards, delegations, pools]
        snap = ls[0]
        rewards_raw = snap[0]
        delegs_raw = snap[1]
        pools_raw = snap[2]

        def _extract_cred_hash(cred: Any) -> bytes | None:
            """Extract 28-byte credential hash from raw key."""
            if isinstance(cred, bytes) and len(cred) == 28:
                return cred
            if isinstance(cred, (list, tuple)) and len(cred) >= 2:
                h = cred[1] if isinstance(cred[1], bytes) else cred[0]
                if isinstance(h, bytes):
                    return h
            return None

        # Delegations: credential → pool_hash
        delegations: dict[bytes, bytes] = {}
        if isinstance(delegs_raw, dict):
            for cred, pool in delegs_raw.items():
                if isinstance(pool, bytes) and len(pool) == 28:
                    ch = _extract_cred_hash(cred)
                    if ch is not None:
                        delegations[ch] = pool

        # Rewards: credential → lovelace
        rewards: dict[bytes, int] = {}
        if isinstance(rewards_raw, dict):
            for cred, amount in rewards_raw.items():
                if isinstance(amount, int):
                    ch = _extract_cred_hash(cred)
                    if ch is not None:
                        rewards[ch] = amount

        # Pool IDs + full PoolParams from the on-chain registration record.
        # Each pools_raw value is the CBOR-decoded 9-element PoolParams array;
        # pycardano.PoolParams.from_primitive reconstructs the typed dataclass.
        # A pool that fails to decode is SKIPPED entirely — not populated as
        # an empty dict, which would silently surface as PoolInfo.vrf_vk == b""
        # in build_pool_info_map and corrupt header validation (VNODE-416).
        pool_ids: set[bytes] = set()
        pool_params: dict[bytes, PoolParams] = {}
        pool_decode_failures = 0
        if isinstance(pools_raw, dict):
            for pool_hash, pool_raw in pools_raw.items():
                if not (isinstance(pool_hash, bytes) and len(pool_hash) == 28):
                    continue
                try:
                    params = PoolParams.from_primitive(pool_raw)
                except Exception:
                    pool_decode_failures += 1
                    continue
                pool_ids.add(pool_hash)
                pool_params[pool_hash] = params
        if pool_decode_failures:
            logger.warning(
                "Skipped %d pools whose PoolParams CBOR could not be decoded "
                "(downstream PoolInfo.vrf_vk would be empty); inbound header "
                "validation for those pools will fail loud rather than silent",
                pool_decode_failures,
            )

        # Per-credential total stakes from the MARK snapshot's _stake map.
        # Path: nes[3][2][0][0] = EpochState.esSnapshots.ssStakeMark._stake
        # (a Map StakeCredential CompactCoin — keyed by (type_tag, hash_bytes)
        # tuples). Includes only registered credentials with positive UTxO.
        # The previous source was ``nes[3][1][1][4]`` (NonMyopic
        # individual_stake) which mixed pre-aggregated reward-ranking data
        # across MARK/SET/GO and yielded ~21× too many entries with ~2×
        # inflated totals — the original ``stake_oracle`` workaround paper.
        # MARK matches Haskell's ``ssStakeMark.ssStake`` semantics: the
        # snapshot used as the basis for the next epoch's leader-check
        # rotation chain.
        cred_stakes: dict[bytes, int] = {}
        try:
            mark_stake_map = nes[3][2][0][0]
            if isinstance(mark_stake_map, dict):
                for cred, amount in mark_stake_map.items():
                    if isinstance(amount, int):
                        ch = _extract_cred_hash(cred)
                        if ch is not None:
                            cred_stakes[ch] = amount
        except IndexError, TypeError:
            pass

        logger.info(
            "Delegation state from ledger state: %d delegations, %d rewards, %d pools, %d cred_stakes, %d pool_params",
            len(delegations),
            len(rewards),
            len(pool_ids),
            len(cred_stakes),
            len(pool_params),
        )
        return delegations, rewards, pool_ids, cred_stakes, pool_params

    except Exception as exc:
        logger.warning("Could not decode delegation state: %s", exc)
        return empty


def bootstrap_stake_distribution(
    snapshot_dir: Path,
) -> tuple[dict[bytes, int], int]:
    """Extract the pool stake distribution from the Mithril ledger state.

    Reads ``nesPd`` (pool distribution) from the ``NewEpochState`` in the
    Mithril ledger snapshot. This is the authoritative stake distribution
    used by the Haskell node for VRF leader election.

    The ``nesPd`` field is ``[pool_dist_map, compact_total_stake]`` where:

    - ``pool_dist_map``: pool_key_hash → ``[relative_stake_fraction,
      absolute_stake_lovelace, vrf_hash]``
    - ``compact_total_stake``: total **registered** stake (matches Haskell's
      ``Stake`` snapshot total — includes credentials whose owners delegated
      to no pool). This is the correct divisor for sigma; summing the
      per-pool absolute stakes is wrong because it excludes undelegated
      registered credentials and gives sigmas ~2.4× too high on preview.

    Args:
        snapshot_dir: Root of the Mithril snapshot (contains ledger/).

    Returns:
        Tuple of (pool_stakes, total_stake) where pool_stakes maps
        pool_key_hash (28 bytes) → stake in lovelace, and total_stake is
        the network-wide registered total (``compact_total_stake``).
        Returns ({}, 0) if the ledger state cannot be decoded.
    """
    ledger_dir = snapshot_dir / "ledger"
    if not ledger_dir.is_dir():
        logger.warning("No ledger directory in snapshot — no stake distribution")
        return {}, 0

    state_dirs = sorted(ledger_dir.iterdir())
    if not state_dirs:
        return {}, 0

    state_file = state_dirs[-1] / "state"
    if not state_file.exists():
        return {}, 0

    try:
        raw = state_file.read_bytes()
        decoded = legacy_cbor.loads(raw)

        # NewEpochState at decoded[1][0][6][1][1][1]
        nes = decoded[1][0][6][1][1][1]

        # nesPd (pool distribution) = nes[5]
        # Format: [pool_dist_map, compact_total_stake]
        nespd = nes[5]
        if isinstance(nespd, (list, tuple)) and len(nespd) >= 2:
            pool_dist_map = nespd[0]
            compact_total_stake = nespd[1] if isinstance(nespd[1], int) else 0
        else:
            pool_dist_map = nespd
            compact_total_stake = 0

        if not isinstance(pool_dist_map, dict):
            logger.warning("Unexpected nesPd format: %s", type(pool_dist_map).__name__)
            return {}, 0

        # Extract pool_hash → lovelace
        result: dict[bytes, int] = {}
        pool_total = 0
        for pool_hash, entry in pool_dist_map.items():
            if not isinstance(pool_hash, bytes) or len(pool_hash) != 28:
                continue
            # entry = [relative_stake_fraction, absolute_stake_lovelace, vrf_hash]
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                lovelace = entry[1]
                if isinstance(lovelace, int):
                    result[pool_hash] = lovelace
                    pool_total += lovelace

        logger.info(
            "Stake distribution from ledger state: %d pools, pool-delegated=%d ADA, "
            "compact_total_stake=%d ADA (ratio=%.3f)",
            len(result),
            pool_total // 1_000_000,
            compact_total_stake // 1_000_000,
            (pool_total / compact_total_stake) if compact_total_stake > 0 else 0.0,
        )
        return result, compact_total_stake

    except Exception as exc:
        logger.warning("Could not decode stake distribution from ledger state: %s", exc)
        return {}, 0


async def _flush_chunk_batch(
    immutable_db: ImmutableDB,
    blocks: list[tuple[int, bytes, bytes]],
) -> None:
    """Write a batch of blocks belonging to the same chunk in one pass.

    Opens each file (chunk, primary, secondary) once per chunk instead of
    once per block, reducing file I/O by ~200× for a typical chunk.
    """
    if not blocks:
        return

    first_slot = blocks[0][0]
    chunk_number = first_slot // immutable_db._epoch_size

    # Handle chunk rollover
    if chunk_number > immutable_db._current_chunk:
        immutable_db._current_chunk = chunk_number
        immutable_db._current_chunk_offset = 0

    # Build all data in memory first.
    chunk_bytes = bytearray()
    secondary_entries = []
    primary_updates: list[tuple[int, int]] = []  # (relative_slot, offset)

    offset = immutable_db._current_chunk_offset
    for slot, block_hash, cbor_bytes in blocks:
        relative_slot = immutable_db._slot_to_relative(slot)
        block_size = len(cbor_bytes)

        chunk_bytes.extend(cbor_bytes)
        padded_hash = block_hash[:32].ljust(32, b"\x00")

        primary_updates.append((relative_slot, offset))
        primary_updates.append((relative_slot + 1, offset + block_size))

        from vibe.cardano.storage.immutable import _SEC_ENTRY_FMT, _SecondaryEntry

        entry = _SecondaryEntry(
            block_hash=padded_hash,
            chunk_number=chunk_number,
            offset=offset,
            size=block_size,
            slot=slot,
        )
        secondary_entries.append(entry)
        immutable_db._hash_index[padded_hash] = entry

        offset += block_size

    immutable_db._current_chunk_offset = offset

    # Write chunk file — one open, one write.
    chunk_path = immutable_db._chunk_path(chunk_number)
    with open(chunk_path, "ab") as f:
        f.write(chunk_bytes)

    # Write secondary index — one open, one write.
    sec_path = immutable_db._secondary_path(chunk_number)
    sec_buf = bytearray()
    for entry in secondary_entries:
        sec_buf.extend(
            struct.pack(
                _SEC_ENTRY_FMT,
                entry.block_hash,
                entry.chunk_number,
                entry.offset,
                entry.size,
                entry.slot,
            )
        )
    with open(sec_path, "ab") as f:
        f.write(sec_buf)

    # Write primary index — read once, extend, write once.
    pri_path = immutable_db._primary_path(chunk_number)
    from vibe.cardano.storage.immutable import _PRI_ENTRY_FMT, _PRI_ENTRY_SIZE

    if pri_path.exists():
        pri_data = bytearray(pri_path.read_bytes())
        current_count = len(pri_data) // _PRI_ENTRY_SIZE
    else:
        pri_data = bytearray()
        current_count = 0

    # Determine max relative slot needed.
    max_rel = max(rs for rs, _ in primary_updates)
    needed = max_rel + 1
    if needed > current_count:
        # Fill gaps with last known offset.
        if current_count > 0:
            last_off = struct.unpack_from(
                _PRI_ENTRY_FMT, pri_data, (current_count - 1) * _PRI_ENTRY_SIZE
            )[0]
        else:
            last_off = 0
        for _ in range(current_count, needed):
            pri_data.extend(struct.pack(_PRI_ENTRY_FMT, last_off))

    # Apply all updates.
    for rel_slot, off in primary_updates:
        struct.pack_into(_PRI_ENTRY_FMT, pri_data, rel_slot * _PRI_ENTRY_SIZE, off)

    pri_path.write_bytes(pri_data)

    # Update tip to last block.
    last_slot, last_hash, _ = blocks[-1]
    immutable_db._tip_slot = last_slot
    immutable_db._tip_hash = last_hash[:32].ljust(32, b"\x00")


async def import_mithril_snapshot(
    snapshot_dir: Path,
    immutable_db: ImmutableDB,
    ledger_db: LedgerDB,
    marker_path: Path | None = None,
    epoch_length: int | None = None,
) -> tuple[int, bytes]:
    """Import a Mithril snapshot into our storage layer.

    This is the primary entry point for bootstrapping from a Mithril
    snapshot. It:

    1. Parses all chunk files from the snapshot's immutable/ directory
    2. Writes each block to our ImmutableDB
    3. Attempts to decode the ledger state snapshot for the UTxO set
    4. If ledger decode fails, the UTxO set must be built by replaying
       blocks (not handled here — that's the chain-sync module's job)

    The Docker Compose Mithril service downloads snapshots to /data/,
    which contains the standard Haskell node directory layout:
      /data/immutable/  — chunk files
      /data/ledger/     — ledger state
      /data/volatile/   — volatile DB (ignored)

    Args:
        snapshot_dir: Root of the snapshot (contains immutable/, ledger/, etc.)
        immutable_db: Our ImmutableDB to populate.
        ledger_db: Our LedgerDB to populate with the UTxO set.
        marker_path: If provided, write the Mithril anchor marker JSON to
            this path on successful import. Consumed by ``run.py`` to
            decide where ``replay_cred_stakes`` should start (VNODE-416
            Step 0). ``epoch_length`` must also be given.
        epoch_length: Slot count per epoch. Required only when
            ``marker_path`` is given; used to compute ``mithril_epoch``.

    Returns:
        ``(tip_slot, tip_hash)`` — the slot and hash of the last imported block.

    Raises:
        FileNotFoundError: If snapshot_dir or required subdirectories don't exist.
        ValueError: If no blocks could be imported, or if ``marker_path``
            is given without ``epoch_length``.
    """
    if marker_path is not None and epoch_length is None:
        raise ValueError("epoch_length is required when marker_path is given")
    if not snapshot_dir.is_dir():
        raise FileNotFoundError(f"Snapshot directory not found: {snapshot_dir}")

    immutable_dir = snapshot_dir / "immutable"
    ledger_dir = snapshot_dir / "ledger"

    if not immutable_dir.is_dir():
        raise FileNotFoundError(f"Immutable directory not found: {immutable_dir}")

    # Phase 1: Import blocks from chunk files into our ImmutableDB.
    tip_slot: int | None = None
    tip_hash: bytes | None = None
    block_count = 0
    skipped = 0

    logger.info(
        "Importing blocks from %s",
        immutable_dir,
        extra={"event": "mithril.blocks.start", "path": str(immutable_dir)},
    )

    # Idempotent import: skip blocks already in our DB. Read the DB tip ONCE
    # up front (a per-block get_tip_slot() call was a hot-path cost); the
    # loop-local ``tip_slot`` only tracks what THIS call imported, so it must
    # not be used for the skip check (doing so made re-imports duplicate the
    # whole snapshot, breaking crash-recovery restarts).
    db_tip_slot = immutable_db.get_tip_slot()

    for slot, block_hash, cbor_bytes in parse_immutable_chunks(immutable_dir):
        if db_tip_slot is not None and slot <= db_tip_slot:
            skipped += 1
            continue

        # Buffer blocks per-chunk to reduce file I/O.
        chunk_number = slot // immutable_db._epoch_size
        if not hasattr(import_mithril_snapshot, "_buf"):
            import_mithril_snapshot._buf = []  # type: ignore[attr-defined]
            import_mithril_snapshot._buf_chunk = chunk_number  # type: ignore[attr-defined]

        buf = import_mithril_snapshot._buf  # type: ignore[attr-defined]
        buf_chunk = import_mithril_snapshot._buf_chunk  # type: ignore[attr-defined]

        if chunk_number != buf_chunk and buf:
            # Flush the previous chunk's blocks in one batch.
            await _flush_chunk_batch(immutable_db, buf)
            buf.clear()
            import_mithril_snapshot._buf_chunk = chunk_number  # type: ignore[attr-defined]

        buf.append((slot, block_hash, cbor_bytes))
        tip_slot = slot
        tip_hash = block_hash
        block_count += 1

        if block_count % 10_000 == 0:
            logger.info(
                "Imported %d blocks (tip slot %d)",
                block_count,
                slot,
                extra={
                    "event": "mithril.blocks.progress",
                    "block_count": block_count,
                    "slot": slot,
                },
            )

    # Flush remaining blocks.
    if hasattr(import_mithril_snapshot, "_buf") and import_mithril_snapshot._buf:  # type: ignore[attr-defined]
        await _flush_chunk_batch(immutable_db, import_mithril_snapshot._buf)  # type: ignore[attr-defined]
        del import_mithril_snapshot._buf  # type: ignore[attr-defined]
        del import_mithril_snapshot._buf_chunk  # type: ignore[attr-defined]

    if tip_slot is None or tip_hash is None:
        raise ValueError(
            f"No blocks imported from {immutable_dir} (skipped {skipped} already-imported blocks)"
        )

    logger.info(
        "Import complete: %d blocks (skipped %d), tip at slot %d",
        block_count,
        skipped,
        tip_slot,
        extra={
            "event": "mithril.blocks.done",
            "block_count": block_count,
            "skipped": skipped,
            "tip_slot": tip_slot,
            "tip_hash": tip_hash.hex()[:16],
        },
    )

    # Phase 2: Try to import the ledger state.
    if ledger_dir.is_dir():
        utxo_table = _decode_ledger_snapshot(ledger_dir)
        if utxo_table is not None and len(utxo_table) > 0:
            # Populate the LedgerDB with the decoded UTxO set.
            entries: list[tuple[bytes, dict[str, Any]]] = []
            for i in range(len(utxo_table)):
                row = {col: utxo_table.column(col)[i].as_py() for col in UTXO_SCHEMA.names}
                key = row["key"]
                entries.append((key, row))

            ledger_db._bulk_insert(entries)
            logger.info(
                "Loaded %d UTxOs from ledger snapshot",
                len(entries),
                extra={"event": "mithril.utxo.loaded", "utxo_count": len(entries)},
            )
        else:
            logger.info(
                "Could not decode ledger snapshot — UTxO set must be built by replaying blocks",
                extra={"event": "mithril.utxo.decode_failed"},
            )
    else:
        logger.info(
            "No ledger directory in snapshot — skipping UTxO import",
            extra={"event": "mithril.utxo.skip"},
        )

    if marker_path is not None:
        assert epoch_length is not None  # guarded at function entry
        mithril_epoch = tip_slot // epoch_length
        write_mithril_anchor(marker_path, tip_slot, tip_hash, mithril_epoch)
        logger.info(
            "Wrote Mithril anchor marker: slot=%d epoch=%d path=%s",
            tip_slot,
            mithril_epoch,
            marker_path,
            extra={
                "event": "mithril.anchor.write",
                "anchor_slot": tip_slot,
                "mithril_epoch": mithril_epoch,
            },
        )

    return tip_slot, tip_hash
