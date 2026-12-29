"""Bootstrapping node state from a Mithril-restored Haskell database.

vibe-node opens a ``mithril-client cardano-db download`` directory **in
place**: the node's ``--database-path`` is that directory, laid out as a
Haskell node's database (``immutable/``, ``volatile/``, ``ledger/``,
``protocolMagicId``, ``clean``; ``ChainDB/Impl/Args.hs:214-244``), and the
ImmutableDB port (:mod:`vibe.cardano.storage.immutable_db`) reads its chunk,
primary and secondary files as they are. Nothing is copied or re-encoded.

What remains here is the state the legacy node derived from such a database
at boot. Since the M7.6.9d ChainDB cutover the node's boot reads none of it:
``open_chain_db``'s LedgerDB ``initialize`` loads the newest usable ``ledger/``
snapshot and replays the ImmutableDB from it, so the header state (the Praos
nonces), stake and delegation all come from that one ``ExtLedgerState``. The
readers stay for the legacy tools, each owned by the system that deletes it:

* :func:`bootstrap_protocol_params`, :func:`bootstrap_delegation_state`:
  positional reads of the Haskell ledger snapshot in ``ledger/<slot>/state``.
  Deleted by M7.4.26 / M7.6.4.
* :func:`bootstrap_ext_ledger_state`: the snapshot's typed ``ExtLedgerState``
  (``readExtLedgerState``, 3.14a's decoder), the source of the ledger view
  (M7.3.11b) until the LedgerDB restores it (M7.6.4).
* :func:`ensure_mithril_anchor` and the ``mithril_anchor.json`` marker: the
  slot ``sync/replay.py`` starts its ``cred_stakes`` replay after.
  TODO(chaindb-ledgerdb: delete with replay.py).

The full-chain nonce fold (``bootstrap_praos_nonce``) that recomputed the
Praos nonces over every ImmutableDB header is deleted (M7.3.14b): Haskell
restores them with the ledger state (``LedgerDB.initialize``, ouroboros-consensus
Storage/LedgerDB/API.hs:532-662).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pycardano.certificate import PoolParams

from vibe.cardano.network.block import Origin
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.immutable_db.api import ImmutableDB

__all__ = [
    "MITHRIL_ANCHOR_FILENAME",
    "bootstrap_delegation_state",
    "bootstrap_ext_ledger_state",
    "bootstrap_protocol_params",
    "ensure_mithril_anchor",
    "read_mithril_anchor",
    "write_mithril_anchor",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Mithril anchor marker (VNODE-416 Step 0)
# ---------------------------------------------------------------------------
#
# Records (anchor_slot, anchor_hash, mithril_epoch): the ImmutableDB tip the
# first boot on a Mithril-restored database found. Its only reader, the
# ``cred_stakes`` replay from the anchor, was deleted at the M7.6.9d ChainDB
# cutover. Haskell has no such file: LedgerDB.openDB replays from the ledger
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
    (``snap.mark_pool_distr``) can read the real ``vrf_keyhash`` instead of
    an empty dict (VNODE-416 silent VRF VK bug).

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
        # an empty dict, which would silently surface as an empty VRF key hash
        # in the boundary hook's mark_pool_distr (VNODE-416).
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
                "(their VRF key hash would be empty); those pools are left out "
                "rather than seeded empty",
                pool_decode_failures,
            )

        # Per-credential total stakes from the MARK snapshot's _stake map.
        # Path: nes[3][2][0][0] = EpochState.esSnapshots.ssStakeMark._stake
        # (a Map StakeCredential CompactCoin — keyed by (type_tag, hash_bytes)
        # tuples). Includes only registered credentials with positive UTxO.
        # The previous source was ``nes[3][1][1][4]`` (NonMyopic
        # individual_stake) which mixed pre-aggregated reward-ranking data
        # across MARK/SET/GO and yielded ~21× too many entries with ~2×
        # inflated totals.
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


def bootstrap_ext_ledger_state(snapshot_dir: Path) -> Any:
    """Read the ``ExtLedgerState`` of the Mithril snapshot's ledger snapshot.

    The snapshot to read is the one ``defaultListSnapshots`` lists first: the
    highest ``<slot>[_<suffix>]`` number among the names that parse (a numeric
    order, not the directory names' lexicographic one). Its ``state`` file is
    decoded by ``decode_ext_ledger_state`` (``readExtLedgerState``, plan module
    3.14a), so the node holds the snapshot's own ``NewEpochState``: ``nesPd``,
    the stake snapshots and the protocol parameters the ledger view reads
    (M7.3.11b). The ``tables`` file (the UTxO) is not read here. A snapshot
    that does not decode ends the search (``None``): Haskell's ``initialize``
    goes on to the next one (``tryNewestFirst``, LedgerDB/API.hs:559-637), which
    vibe-node cannot follow while the legacy stake copy is read from its own
    snapshot (held off in ``docs/development/milestones.md``, S1/S3/S5).

    Haskell: ``defaultListSnapshots`` (ouroboros-consensus
    Storage/LedgerDB/Snapshots.hs:317-323) and ``readExtLedgerState``
    (Snapshots.hs:400-414).

    Args:
        snapshot_dir: Root of the Mithril snapshot (contains ``ledger/``).

    Returns:
        The ``CardanoExtLedgerState``, or ``None`` when there is no ledger
        snapshot or it does not decode (logged): the node then holds no
        ledger view and forges nothing.
    """
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
    from vibe.cardano.storage.ledger_db.snapshots import snapshot_from_path

    ledger_dir = snapshot_dir / "ledger"
    if not ledger_dir.is_dir():
        logger.warning("No ledger directory in the Mithril snapshot: no ledger view")
        return None
    names = sorted(p.name for p in ledger_dir.iterdir())
    parsed = [(ds, name) for name in names if (ds := snapshot_from_path(name)) is not None]
    parsed.sort(key=lambda pair: -pair[0].ds_number)
    for _ds, name in parsed:
        state_file = ledger_dir / name / "state"
        if not state_file.is_file():
            continue
        try:
            ext = decode_ext_ledger_state(state_file.read_bytes())
        except Exception as exc:
            logger.warning("Could not decode the ledger snapshot %s: %s", name, exc)
            return None
        logger.info("Ledger state read from the Mithril ledger snapshot %s", name)
        return ext
    logger.warning("No ledger snapshot with a state file in the Mithril snapshot")
    return None
