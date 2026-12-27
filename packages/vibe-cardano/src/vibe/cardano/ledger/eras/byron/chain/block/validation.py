"""Does a Byron body match its header's proof? ``abobMatchesBody`` and ``validateHeaderMatchesBody``.

The checks Byron's ``blockMatchesHeader`` runs, over the annotations the
decoders keep (nothing is re-encoded).

Haskell (``CL`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain):

* ``recoverHashedBytes`` (CL/UTxO/TxPayload.hs:82-92): ``0x9f`` (the value of
  ``encodeListLenIndef``) ``<>`` every transaction's witness annotation
  ``<> 0xff`` (``encodeBreak``), "hard coded here because the hashed bytes
  included them as an implementation artifact";
* ``recoverTxProof`` (CL/UTxO/TxProof.hs:99-104): ``TxProof`` of the number
  of transactions (``fromIntegral`` into ``Word32``), ``mtRoot
  (mkMerkleTreeDecoded txAnnotations)`` and ``hashDecoded`` of the hashed
  bytes;
* ``ProofValidationError`` (CL/Block/Proof.hs:106-115);
* ``validateHeaderMatchesBody`` (CL/Block/Validation.hs:307-327): in order,
  ``proofDelegation == hashDecoded dlgPayload``, ``proofUTxO ==
  recoverTxProof txPayload``, ``proofUpdate == hashDecoded updatePayload``.
  The SSC payload is not compared (``SscProof`` is a unit);
* ``abobMatchesBody`` (CL/Byron/API/Common.hs:145-160): a main header with a
  main block is ``validateHeaderMatchesBody``; an EBB header with an EBB is
  ``True`` (the EBB header stores no body hash); a mixed pair is ``False``.

``hashDecoded`` of the delegation and update payloads is Blake2b-256 of
their annotations (``recoverBytes``: CL/Delegation/Payload.hs:48-50,
CL/Update/Payload.hs:60-62; ``hashDecoded``,
vendor/cardano-ledger/eras/byron/crypto/src/Cardano/Crypto/Hashing.hs:268-269).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from enum import Enum

from vibe.cardano.ledger.eras.byron.chain.block.block import (
    ABlock,
    ABlockOrBoundary,
    ABlockOrBoundaryHdr,
    ABoundaryBlock,
)
from vibe.cardano.ledger.eras.byron.chain.block.body import ABody
from vibe.cardano.ledger.eras.byron.chain.block.header import AHeader
from vibe.cardano.ledger.eras.byron.chain.block.proof import TxProof
from vibe.cardano.ledger.eras.byron.chain.merkle import merkle_root_decoded
from vibe.cardano.ledger.eras.byron.chain.utxo import ATxAux

__all__ = [
    "ProofValidationError",
    "abob_matches_body",
    "recover_hashed_bytes",
    "recover_tx_proof",
    "validate_header_matches_body",
]

_WORD32 = 1 << 32


def _hash_decoded(annotation: bytes) -> bytes:
    """``hashDecoded``: Blake2b-256 of the value's annotation (Hashing.hs:268-269)."""
    return hashlib.blake2b(annotation, digest_size=32).digest()


def recover_hashed_bytes(tx_payload: Sequence[ATxAux]) -> bytes:
    """``annotation (recoverHashedBytes payload)`` (CL/UTxO/TxPayload.hs:82-92)."""
    return b"\x9f" + b"".join(aux.witness_bytes for aux in tx_payload) + b"\xff"


def recover_tx_proof(tx_payload: Sequence[ATxAux]) -> TxProof:
    """``recoverTxProof`` (CL/UTxO/TxProof.hs:99-104)."""
    return TxProof(
        len(tx_payload) % _WORD32,
        merkle_root_decoded([aux.tx_bytes for aux in tx_payload]),
        _hash_decoded(recover_hashed_bytes(tx_payload)),
    )


class ProofValidationError(Enum):
    """``ProofValidationError`` (CL/Block/Proof.hs:106-115)."""

    DELEGATION_PROOF_VALIDATION_ERROR = "DelegationProofValidationError"
    UTXO_PROOF_VALIDATION_ERROR = "UTxOProofValidationError"
    UPDATE_PROOF_VALIDATION_ERROR = "UpdateProofValidationError"


def validate_header_matches_body(hdr: AHeader, body: ABody) -> ProofValidationError | None:
    """``validateHeaderMatchesBody hdr body`` (CL/Block/Validation.hs:307-327):
    ``None`` for ``Right ()``, else the first failing proof.
    """
    proof = hdr.proof
    if proof.delegation != _hash_decoded(body.dlg_payload.annotation):
        return ProofValidationError.DELEGATION_PROOF_VALIDATION_ERROR
    if proof.utxo != recover_tx_proof(body.tx_payload):
        return ProofValidationError.UTXO_PROOF_VALIDATION_ERROR
    if proof.update != _hash_decoded(body.update_payload.annotation):
        return ProofValidationError.UPDATE_PROOF_VALIDATION_ERROR
    return None


def abob_matches_body(hdr: ABlockOrBoundaryHdr, blk: ABlockOrBoundary) -> bool:
    """``abobMatchesBody hdr blk`` (CL/Byron/API/Common.hs:145-160)."""
    if isinstance(hdr, AHeader):
        if isinstance(blk, ABlock):
            return validate_header_matches_body(hdr, blk.body) is None
        return False
    return isinstance(blk, ABoundaryBlock)
