"""Legacy block body decoding: transactions, witnesses, and auxiliary data.

Parses the body portion of an already-decoded Cardano block (Shelley+). A block
is a CBOR array:
    [header, transaction_bodies, transaction_witness_sets, auxiliary_data_map]

``decode_block_body_from_array`` extracts the transaction bodies (index 1),
witness sets (index 2), and auxiliary data (index 3) from the block array,
using pycardano types where possible and falling back to raw CBOR values where
pycardano can't handle era-specific structures.

This module is on its way out (M7.1.14). What is left is only what a src path
still reaches: ``decode_block_body_from_array`` (``node/peer_manager.py`` and
``sync/replay.py``) and the helpers it calls, including the ``_tx_hash``
re-encode of a decoded tx body and ``_normalize_cbor_types`` (also reached from
``serialization/block.py``). The bytes-level ``decode_block_body`` and
``decode_block_transactions`` had no src caller and were deleted in part
M7.1.14a. Haskell takes a TxId over the body's original bytes, never a
re-encoding (``Cardano.Ledger.Core.txIdTxBody``, Core.hs:671-675, through
``Cardano.Ledger.MemoBytes.Internal.getMemoSafeHash``, MemoBytes/Internal.hs);
the module goes once ``peer_manager.py`` and ``replay.py`` read blocks through
``vibe.cardano.ledger.eras.block`` (M7.7.12, M7.6.9).

Spec references:
  - shelley.cddl: transaction_body, transaction_witness_set
  - alonzo.cddl: transaction_body (adds script_data_hash, collateral, etc.)
  - babbage.cddl: transaction_body (adds reference_inputs, collateral_return)
  - conway.cddl: transaction_body (adds voting_procedures, proposal_procedures)

The block body structure per the CDDL:
  block = [header, transaction_bodies, transaction_witness_sets, auxiliary_data]

  transaction_bodies      = [* transaction_body]
  transaction_witness_sets = [* transaction_witness_set]
  auxiliary_data          = {* transaction_index => auxiliary_data}

Each transaction_body is a map keyed by integer field identifiers.
Each transaction_witness_set is a map keyed by integer witness type tags.
The auxiliary_data map is keyed by transaction index (0-based).
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass

from pycardano.metadata import AuxiliaryData
from pycardano.transaction import TransactionBody
from pycardano.witness import TransactionWitnessSet

from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
)
from vibe.cardano.serialization import legacy_cbor

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DecodedTransaction:
    """A single transaction extracted from a block body.

    Wraps pycardano types where deserialization succeeds, falls back to
    raw CBOR primitives where it doesn't (documented as gaps).

    Attributes:
        index: Transaction index within the block (0-based).
        body: Decoded TransactionBody, or raw dict if pycardano fails.
        witness_set: Decoded TransactionWitnessSet, or raw dict if pycardano fails.
        auxiliary_data: Decoded AuxiliaryData, raw primitive, or None.
        valid: Validity flag (True for Shelley-Mary, explicit in Alonzo+).
        body_raw: The raw CBOR primitive (dict) of the transaction body,
                  preserved for hash computation and debugging.
        tx_hash: Blake2b-256 hash of the CBOR-serialized transaction body.
    """

    index: int
    body: TransactionBody | dict
    witness_set: TransactionWitnessSet | dict
    auxiliary_data: AuxiliaryData | object | None
    valid: bool
    body_raw: dict
    tx_hash: bytes


@dataclass(frozen=True, slots=True)
class DecodedBlockBody:
    """All transactions decoded from a single block.

    Attributes:
        transactions: List of decoded transactions in block order.
        era: The era of the block these transactions came from.
        tx_count: Number of transactions in the block.
    """

    transactions: list[DecodedTransaction]
    era: CardanoEra
    tx_count: int


def _normalize_cbor_types(obj: object) -> object:
    """Recursively convert cbor2 internal types to standard Python types.

    cbor2pure decodes indefinite-length CBOR arrays/maps into
    IndefiniteFrozenList/IndefiniteArray types that can't be re-serialized.
    This converts them to regular list/dict so legacy_cbor.dumps() works.

    Uses duck typing (hasattr + try/iter) rather than isinstance checks
    because the cbor2pure internal types vary across versions.

    NOTE: This is a fallback — prefer using original bytes over
    re-serialization wherever possible.
    """
    if isinstance(obj, dict):
        normalized = {}
        for k, v in obj.items():
            nk = _normalize_cbor_types(k)
            # CBOR maps allow array keys; Python dicts need hashable keys
            if isinstance(nk, list):
                nk = tuple(nk)
            normalized[nk] = _normalize_cbor_types(v)
        return normalized
    if isinstance(obj, (list, tuple)):
        return [_normalize_cbor_types(item) for item in obj]
    if hasattr(obj, "tag") and hasattr(obj, "value"):
        return legacy_cbor.CBORTag(obj.tag, _normalize_cbor_types(obj.value))
    # Catch-all for any iterable cbor2 type (IndefiniteFrozenList, frozenlist, etc.)
    # that isn't list/tuple/dict/str/bytes but is iterable
    if not isinstance(obj, (str, bytes, int, float, bool, type(None))):
        try:
            return [_normalize_cbor_types(item) for item in obj]
        except TypeError:
            pass  # Not iterable
    return obj


def _cbor_dumps(obj: object) -> bytes:
    """Encode to CBOR bytes, normalizing types if needed."""
    try:
        return legacy_cbor.dumps(obj)
    except Exception:
        return legacy_cbor.dumps(_normalize_cbor_types(obj))


def _tx_hash(body: dict | bytes) -> bytes:
    """Compute transaction hash. Accepts dict (re-encodes) or bytes (direct).

    Prefer passing original CBOR bytes when available to avoid
    re-serialization issues.
    """
    if isinstance(body, bytes):
        return _tx_hash_from_bytes(body)
    return _tx_hash_from_bytes(_cbor_dumps(body))


def _tx_hash_from_bytes(body_cbor: bytes) -> bytes:
    """Compute transaction hash from original CBOR bytes.

    The transaction ID is Blake2b-256 of the CBOR-encoded body.
    We use the ORIGINAL bytes (not re-encoded) to match Haskell's
    MemoBytes/Annotator pattern — CBOR has multiple valid encodings,
    so re-serialization can change bytes and produce wrong hashes.

    Haskell ref: hashAnnotated in Cardano.Ledger.Hashes

    Args:
        body_cbor: Original CBOR bytes of the transaction body.

    Returns:
        32-byte Blake2b-256 digest.
    """
    return hashlib.blake2b(body_cbor, digest_size=32).digest()


def _try_decode_tx_body(raw: dict) -> TransactionBody | dict:
    """Attempt to decode a transaction body using pycardano.

    Falls back to the raw dict if pycardano raises during deserialization
    (e.g., for era-specific fields it doesn't recognize).

    Args:
        raw: The CBOR-decoded map of the transaction body.

    Returns:
        A TransactionBody instance, or the raw dict on failure.
    """
    try:
        return TransactionBody.from_primitive(raw)
    except Exception as exc:
        logger.debug(
            "pycardano TransactionBody.from_primitive failed, falling back to raw dict: %s",
            exc,
        )
        return raw


def _try_decode_witness_set(raw: dict) -> TransactionWitnessSet | dict:
    """Attempt to decode a transaction witness set using pycardano.

    Falls back to the raw dict if pycardano raises.

    Args:
        raw: The CBOR-decoded map of the witness set.

    Returns:
        A TransactionWitnessSet instance, or the raw dict on failure.
    """
    try:
        return TransactionWitnessSet.from_primitive(raw)
    except Exception as exc:
        logger.debug(
            "pycardano TransactionWitnessSet.from_primitive failed, falling back to raw dict: %s",
            exc,
        )
        return raw


def _try_decode_auxiliary_data(raw: object) -> AuxiliaryData | object | None:
    """Attempt to decode auxiliary data using pycardano.

    Falls back to the raw primitive if pycardano raises. Returns None
    if input is None.

    Args:
        raw: The CBOR-decoded auxiliary data (dict, CBORTag, or None).

    Returns:
        An AuxiliaryData instance, the raw primitive, or None.
    """
    if raw is None:
        return None
    try:
        return AuxiliaryData.from_primitive(raw)
    except Exception as exc:
        logger.debug(
            "pycardano AuxiliaryData.from_primitive failed, falling back to raw primitive: %s",
            exc,
        )
        return raw


def decode_block_body_from_array(
    block_array: list | object,
    era: CardanoEra,
    *,
    skip_pycardano: bool = False,
) -> DecodedBlockBody:
    """Decode block body from an already-decoded block array.

    Avoids re-parsing the block CBOR. The caller provides the pre-decoded
    block_array and era from their initial parse.

    Args:
        block_array: [header, tx_bodies, witnesses, aux_data]
        era: Block era.

    Returns:
        DecodedBlockBody with all transactions parsed.
    """
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("block body")

    def _is_seq(obj: object) -> bool:
        return isinstance(obj, (list, tuple)) or (
            hasattr(obj, "__len__")
            and hasattr(obj, "__getitem__")
            and not isinstance(obj, (str, bytes, dict))
        )

    if not _is_seq(block_array) or len(block_array) < 4:
        raise ValueError(f"Expected block array >= 4 elements, got {type(block_array).__name__}")

    raw_tx_bodies = list(block_array[1]) if _is_seq(block_array[1]) else block_array[1]
    raw_tx_witnesses = list(block_array[2]) if _is_seq(block_array[2]) else block_array[2]
    raw_auxiliary_data = block_array[3]

    if not isinstance(raw_tx_bodies, list):
        raise ValueError(f"Expected tx_bodies as array, got {type(raw_tx_bodies).__name__}")
    if not isinstance(raw_tx_witnesses, list):
        raise ValueError(f"Expected tx_witnesses as array, got {type(raw_tx_witnesses).__name__}")
    if len(raw_tx_bodies) != len(raw_tx_witnesses):
        raise ValueError(
            f"Body count ({len(raw_tx_bodies)}) != witness count ({len(raw_tx_witnesses)})"
        )

    aux_map: dict = {}
    if isinstance(raw_auxiliary_data, dict):
        aux_map = raw_auxiliary_data

    transactions: list[DecodedTransaction] = []
    for i, (body_raw, witness_raw) in enumerate(zip(raw_tx_bodies, raw_tx_witnesses)):
        if not isinstance(body_raw, dict):
            # Try normalizing
            if hasattr(body_raw, "items"):
                body_raw = dict(body_raw)
            else:
                raise ValueError(
                    f"Tx body at index {i} is {type(body_raw).__name__}, expected map"
                )

        # Hash from normalized CBOR (fallback — ideally use original bytes)
        tx_hash = _tx_hash(body_raw)

        # During bulk sync, skip pycardano parsing (it fails often and
        # the objects aren't needed for storage/chain selection).
        if skip_pycardano:
            body = body_raw
            witness_set = witness_raw if isinstance(witness_raw, dict) else {}
        else:
            body = _try_decode_tx_body(body_raw)
            witness_set = _try_decode_witness_set(
                witness_raw if isinstance(witness_raw, dict) else {}
            )

        aux_raw = aux_map.get(i)
        auxiliary_data = aux_raw if skip_pycardano else _try_decode_auxiliary_data(aux_raw)

        valid = True
        if len(block_array) > 4:
            invalid_indices = block_array[4]
            if _is_seq(invalid_indices) and i in invalid_indices:
                valid = False

        transactions.append(
            DecodedTransaction(
                index=i,
                body=body,
                witness_set=witness_set,
                auxiliary_data=auxiliary_data,
                valid=valid,
                body_raw=body_raw,
                tx_hash=tx_hash,
            )
        )

    return DecodedBlockBody(
        transactions=transactions,
        era=era,
        tx_count=len(transactions),
    )
