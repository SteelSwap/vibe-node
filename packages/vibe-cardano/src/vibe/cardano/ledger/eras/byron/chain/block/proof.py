"""``Cardano.Chain.Block.Proof``: the header's proof of the body.

Haskell (vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain):
``Proof`` and its decoder (Block/Proof.hs:41-46, 82-85): ``enforceSize
"Proof" 4``, the ``TxProof``, the ``SscProof`` (checked and dropped,
Ssc.hs:164-188), the delegation payload hash and the update proof
(``Update.Proof = Hash Payload``, Update/Proof.hs:12); ``TxProof``
(UTxO/TxProof.hs:45-50, 82-85): ``[Word32, MerkleRoot Tx, Hash [TxWitness]]``.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import enforce_size
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.eras.byron.chain.common import decode_merkle_root
from vibe.cardano.ledger.eras.byron.chain.ssc import drop_ssc_proof
from vibe.cardano.ledger.eras.byron.crypto import decode_hash

__all__ = ["Proof", "TxProof", "decode_proof", "decode_tx_proof"]


@dataclass(frozen=True, slots=True)
class TxProof:
    """``TxProof { txpNumber, txpRoot, txpWitnessesHash }`` (UTxO/TxProof.hs:45-50)."""

    number: int
    root: bytes
    witnesses_hash: bytes


@dataclass(frozen=True, slots=True)
class Proof:
    """``Proof { proofUTxO, proofSsc, proofDelegation, proofUpdate }`` (Block/Proof.hs:41-46);
    the ``SscProof`` is a unit and is not kept.
    """

    utxo: TxProof
    delegation: bytes
    update: bytes


def decode_tx_proof(d: Decoder) -> TxProof:
    """``DecCBOR TxProof`` (UTxO/TxProof.hs:82-85)."""
    enforce_size(d, "TxProof", 3)
    return TxProof(d.decode_word32(), decode_merkle_root(d), decode_hash(d))


def decode_proof(d: Decoder) -> Proof:
    """``DecCBOR Proof`` (Block/Proof.hs:82-85)."""
    enforce_size(d, "Proof", 4)
    utxo = decode_tx_proof(d)
    drop_ssc_proof(d)
    return Proof(utxo, decode_hash(d), decode_hash(d))
