"""Bootstrapping node state from a Mithril-restored Haskell database.

vibe-node opens a ``mithril-client cardano-db download`` directory **in
place**: the node's ``--database-path`` is that directory, laid out as a
Haskell node's database (``immutable/``, ``volatile/``, ``ledger/``,
``protocolMagicId``, ``clean``; ``ChainDB/Impl/Args.hs:214-244``), and the
ImmutableDB port (:mod:`vibe.cardano.storage.immutable_db`) reads its chunk,
primary and secondary files as they are. Nothing is copied or re-encoded.

What remains here is the state the legacy node derives from such a database
at boot, each part owned by the system that deletes it:

* :func:`bootstrap_praos_nonce`: the Praos nonce state, recomputed by
  streaming every header of the ImmutableDB. Deleted by M7.3.14 (Haskell
  restores the nonces with the ledger state, ``LedgerDB.openDB``).
* :func:`bootstrap_protocol_params`, :func:`bootstrap_delegation_state`,
  :func:`bootstrap_stake_distribution`: positional reads of the Haskell
  ledger snapshot in ``ledger/<slot>/state``. Deleted by M7.4.26 / M7.6.4.
* :func:`ensure_mithril_anchor` and the ``mithril_anchor.json`` marker: the
  slot ``sync/replay.py`` starts its ``cred_stakes`` replay after.
  TODO(chaindb-ledgerdb: delete with replay.py).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from pathlib import Path
from typing import Any

from pycardano.certificate import PoolParams

from vibe.cardano.consensus.hardfork.cardano.eras import (
    BLOCK_TAG_BYRON_EBB,
    BLOCK_TAG_BYRON_MAIN,
    CardanoEra,
    block_tag_of_era,
)
from vibe.cardano.consensus.praos_state import NEUTRAL, PraosState, _combine
from vibe.cardano.crypto.vrf import vrf_nonce_value
from vibe.cardano.network.block import Origin
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    ImmutableDB,
    IteratorExhausted,
    stream_all,
    tuple_component,
)

__all__ = [
    "MITHRIL_ANCHOR_FILENAME",
    "bootstrap_delegation_state",
    "bootstrap_praos_nonce",
    "bootstrap_protocol_params",
    "bootstrap_stake_distribution",
    "ensure_mithril_anchor",
    "read_mithril_anchor",
    "write_mithril_anchor",
]

logger = logging.getLogger(__name__)

# Disk tags of the last TPraos era (Alonzo), of Babbage and of Conway: the
# nonce bootstrap below branches on the disk tag of each block's nested
# context (``decodeDiskHfcBlock``).
_TAG_ALONZO = block_tag_of_era(CardanoEra.ALONZO)
_TAG_BABBAGE = block_tag_of_era(CardanoEra.BABBAGE)
_TAG_CONWAY = block_tag_of_era(CardanoEra.CONWAY)


# ---------------------------------------------------------------------------
# Mithril anchor marker (VNODE-416 Step 0)
# TODO(chaindb-ledgerdb: delete with replay.py)
# ---------------------------------------------------------------------------
#
# Records (anchor_slot, anchor_hash, mithril_epoch): the ImmutableDB tip the
# first boot on a Mithril-restored database found. ``run.py`` starts
# ``replay_cred_stakes`` after it and replays to the current ImmutableDB tip,
# applying cred_stake mutations on top of the Mithril-seeded ledger state.
# Without the marker, run.py takes anchor_slot = tip_slot and replay is a
# no-op. Haskell has no such file: LedgerDB.openDB replays from the ledger
# snapshot's point to the ImmutableDB tip (LedgerDB/API.hs, initialize).

MITHRIL_ANCHOR_FILENAME = "mithril_anchor.json"
"""The marker's name in the database root."""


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


def ensure_mithril_anchor(
    marker_path: Path, immutable_db: ImmutableDB[Any], epoch_length: int
) -> dict[str, Any] | None:
    """The anchor marker at ``marker_path``, written from the ImmutableDB tip
    first if it is absent. ``None`` when the ImmutableDB is empty and there
    is no marker.

    The first boot on a Mithril-restored database finds the snapshot's tip
    as the ImmutableDB tip, the slot the copy-and-convert import used to
    record (``tip_slot`` of the last imported block), so the replay anchor is
    unchanged. Later boots read the marker and never rewrite it.
    TODO(chaindb-ledgerdb: delete with replay.py).
    """
    existing = read_mithril_anchor(marker_path)
    if existing is not None or marker_path.exists():
        return existing
    tip = immutable_db.get_tip()
    if isinstance(tip, Origin):
        return None
    write_mithril_anchor(marker_path, tip.slot_no, tip.hash, tip.slot_no // epoch_length)
    logger.info(
        "Wrote Mithril anchor marker from the ImmutableDB tip: slot=%d epoch=%d path=%s",
        tip.slot_no,
        tip.slot_no // epoch_length,
        marker_path,
        extra={"event": "mithril.anchor.write", "anchor_slot": tip.slot_no},
    )
    return read_mithril_anchor(marker_path)


# ---------------------------------------------------------------------------
# Nonce bootstrap over the ImmutableDB (deleted by M7.3.14)
# ---------------------------------------------------------------------------

_NONCE_VIEW = tuple_component(
    BlockComponent.GET_SLOT,
    BlockComponent.GET_NESTED_CTXT,
    BlockComponent.GET_RAW_HEADER,
)
"""Per block: its slot, its era (the disk tag in the nested context) and its
header bytes, sliced out of the chunk file at the secondary entry's header
offset and size (``readHeader``, ``Impl/Iterator.hs:694-705``): no body is
read and nothing is decoded by the DB."""


def bootstrap_praos_nonce(
    immutable_db: ImmutableDB[Any],
    genesis_hash: bytes,
    epoch_length: int,
    security_param: int,
    active_slot_coeff: float,
    stop_at_epoch: int | None = None,
) -> PraosState:
    """Compute the PraosState at the ImmutableDB tip by replaying every header.

    Streams the whole ImmutableDB (:func:`~vibe.cardano.storage.immutable_db.api.stream_all`,
    ``streamAll``, API.hs:591-598) one block at a time, reading each block's
    slot, era and header bytes only. Byron blocks (disk tags 0 and 1, EBBs
    included) do not contribute to the Praos nonce and are skipped. For every
    other block, the previous hash and VRF output are read from the header,
    every epoch boundary up to the block's epoch is ticked one epoch at a
    time, and the block's VRF nonce is combined into the evolving nonce
    (and into the candidate nonce before the stability window).

    This is the one nonce bootstrap. It replaces both earlier variants with
    their semantics unchanged (same fold, same era rules, same window, same
    result on the preview fixture chunks): ``bootstrap_praos_nonce``, which
    walked the Haskell chunk files itself, and
    ``bootstrap_praos_nonce_from_immutabledb``, which read the old vibe
    ImmutableDB and pre-collected every block in memory. A non-Byron header
    that does not decode, or has no 64-byte VRF output, raises
    ``RuntimeError``, as the ImmutableDB variant did (VNODE-416 Step 3); the
    chunk-walking variant counted and skipped it, which drifts the nonce.

    Haskell: the nonce part of ``tickChainDepState`` and
    ``reupdateChainDepState`` (ouroboros-consensus-protocol
    ``Ouroboros/Consensus/Protocol/Praos.hs``), which Haskell does not
    recompute at boot: the nonces come back with the ledger state from the
    LedgerDB snapshot. Deleted by M7.3.14.

    Args:
        immutable_db: The open ImmutableDB.
        genesis_hash: The Shelley genesis hash, the initial nonce
            (``genesisHashToPraosNonce``, Protocol/Shelley.hs:99-100).
        epoch_length: Slots per epoch.
        security_param: Security parameter k.
        active_slot_coeff: Active slot coefficient f.
        stop_at_epoch: Return the state as soon as this epoch is ticked into.

    Returns:
        The evolved PraosState at the ImmutableDB tip.
    """
    from vibe.cardano.consensus.praos_state import genesis_praos_state, tick_praos_state

    state = genesis_praos_state(genesis_hash, epoch_length, security_param, active_slot_coeff)

    # Stability windows. TPraos + Babbage: ceil(3k/f). Conway+: ceil(4k/f).
    window_3kf = math.ceil(3 * security_param / active_slot_coeff)
    window_4kf = math.ceil(4 * security_param / active_slot_coeff)

    block_count = 0
    skipped_byron = 0
    last_era_tag = -1  # the last applied block's disk tag, for the tip window
    last_slot = -1

    it = stream_all(immutable_db, _NONCE_VIEW)
    try:
        while not isinstance(step := it.next(), IteratorExhausted):
            slot, ctxt, header_cbor = step.value
            era_tag = ctxt.disk_tag
            if era_tag in (BLOCK_TAG_BYRON_EBB, BLOCK_TAG_BYRON_MAIN):
                # Byron (EBB or regular block): no Praos nonce contribution.
                skipped_byron += 1
                continue

            # Every immutable header contributes to the nonce: a header that
            # does not decode (or has no 64-byte VRF output) stops the
            # bootstrap instead of being skipped, since a skip silently
            # diverges from Haskell (VNODE-416 Step 3).
            try:
                prev_hash, vrf_output, _n_fields = _extract_nonce_fields(header_cbor, slot)
            except Exception as exc:
                logger.error(
                    "Nonce bootstrap: FATAL header decode failure at slot=%d era=%d: %s: %s",
                    slot,
                    era_tag,
                    type(exc).__name__,
                    exc,
                )
                raise RuntimeError(
                    f"Nonce bootstrap aborted: header decode failed at slot={slot} "
                    f"era={era_tag}: {type(exc).__name__}: {exc}"
                ) from exc

            # Tick EACH intermediate epoch boundary: tick_praos_state mixes
            # once per call, as Haskell's tickChainDepState does per epoch,
            # so empty epochs are ticked too.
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
            last_slot = slot
            # Era-aware seed and window, required for equality with Haskell
            # (checked against Koios for preview epoch 1254):
            #   * TPraos (Shelley..Alonzo, tags 2..5): raw Blake2b-256 of the
            #     VRF output (cardano-protocol-tpraos mkSeed).
            #   * Praos (Babbage/Conway, tags 6..7): the double hash,
            #     Cardano.Ledger.BaseTypes.mkNonceFromOutputVRF
            #     (vendor/cardano-ledger/libs/cardano-ledger-core/src/
            #     Cardano/Ledger/BaseTypes.hs:574-578).
            #   * Window ceil(4k/f) from Conway (tag >= 7), else ceil(3k/f).
            if era_tag <= _TAG_ALONZO:
                nonce_val = hashlib.blake2b(vrf_output, digest_size=32).digest()
                window = window_3kf
            elif era_tag == _TAG_BABBAGE:
                nonce_val = vrf_nonce_value(vrf_output)
                window = window_3kf
            else:
                nonce_val = vrf_nonce_value(vrf_output)
                window = window_4kf

            new_evolving = _combine(state.evolving_nonce, nonce_val)
            first_slot_next = (state.current_epoch + 1) * epoch_length
            new_candidate = (
                new_evolving if slot + window < first_slot_next else state.candidate_nonce
            )
            state = PraosState(
                epoch_nonce=state.epoch_nonce,
                evolving_nonce=new_evolving,
                candidate_nonce=new_candidate,
                lab_nonce=NEUTRAL if prev_hash == NEUTRAL else prev_hash,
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
    finally:
        it.close()

    # The live per-block path needs the tip era's window: ceil(4k/f) from
    # Conway on, so the candidate-nonce freeze matches Haskell going forward.
    if last_era_tag >= _TAG_CONWAY:
        live_window: int | None = window_4kf
    elif last_era_tag >= 0:
        live_window = window_3kf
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

    tip = immutable_db.get_tip()
    logger.info(
        "Nonce bootstrap complete: %d blocks -> epoch %d (last block slot %d, "
        "ImmutableDB tip %s), skipped_byron=%d skipped_decode=0 last_era=%d "
        "window=%s nonce=%s",
        block_count,
        state.current_epoch,
        last_slot,
        "origin" if isinstance(tip, Origin) else f"slot {tip.slot_no}",
        skipped_byron,
        last_era_tag,
        live_window,
        state.epoch_nonce.hex(),
    )
    return state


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
# Ledger snapshot reads (deleted by M7.4.26 / M7.6.4)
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
