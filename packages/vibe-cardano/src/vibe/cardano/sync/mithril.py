"""Bootstrapping node state from a Mithril-restored Haskell database.

vibe-node opens a ``mithril-client cardano-db download`` directory **in
place**: the node's ``--database-path`` is that directory, laid out as a
Haskell node's database (``immutable/``, ``volatile/``, ``ledger/``,
``protocolMagicId``, ``clean``; ``ChainDB/Impl/Args.hs:214-244``), and the
ImmutableDB port (:mod:`vibe.cardano.storage.immutable_db`) reads its chunk,
primary and secondary files as they are. Nothing is copied or re-encoded.

What remains here is the state the legacy tools derive from such a database,
each part owned by the system that deletes it. The node itself reads none of
it since the M7.6.9d ChainDB cutover: it opens the database through
``open_chain_db``, whose LedgerDB ``initialize`` restores the ledger and header
state from the newest snapshot that loads.

* :func:`bootstrap_praos_nonce`: the Praos nonce state, recomputed by
  streaming every header of the ImmutableDB. Deleted by M7.3.14 (Haskell
  restores the nonces with the ledger state, ``LedgerDB.openDB``).
* :func:`bootstrap_ext_ledger_state`: the snapshot's typed ``ExtLedgerState``
  (``readExtLedgerState``, 3.14a's decoder), read by the legacy tools and the
  ledger-view vectors (M7.3.14 / M7.8.18).

The positional ledger-snapshot reads (``bootstrap_protocol_params``,
``bootstrap_delegation_state``) and the ``mithril_anchor.json`` replay marker
were deleted by M7.4.26 (ledger-legacy-removal): nothing read them after the
cutover.
"""

from __future__ import annotations

import hashlib
import logging
import math
from pathlib import Path
from typing import Any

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
    "bootstrap_ext_ledger_state",
    "bootstrap_praos_nonce",
]

logger = logging.getLogger(__name__)

# Disk tags of the last TPraos era (Alonzo), of Babbage and of Conway: the
# nonce bootstrap below branches on the disk tag of each block's nested
# context (``decodeDiskHfcBlock``).
_TAG_ALONZO = block_tag_of_era(CardanoEra.ALONZO)
_TAG_BABBAGE = block_tag_of_era(CardanoEra.BABBAGE)
_TAG_CONWAY = block_tag_of_era(CardanoEra.CONWAY)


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
    goes on to the next one (``tryNewestFirst``, LedgerDB/API.hs:559-637). The
    node does not use this reader: since M7.6.9d its LedgerDB ``initialize``
    tries the snapshots newest first, as Haskell does.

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
