"""``Cardano.Chain.Block.Body``: the payloads of a Byron main block.

Haskell (vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Block/Body.hs):
``ABody`` (:44-54) and its decoder (:83-90): ``enforceSize "Body" 4``, then
the transaction payload (:func:`~vibe.cardano.ledger.eras.byron.chain.utxo.decode_tx_payload`),
the SSC payload (checked and dropped, ``dropSscPayload``), the delegation
payload and the update payload.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import enforce_size
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.eras.byron.chain import delegation, update
from vibe.cardano.ledger.eras.byron.chain.ssc import drop_ssc_payload
from vibe.cardano.ledger.eras.byron.chain.utxo import ATxAux, decode_tx_payload

__all__ = ["ABody", "decode_body"]


@dataclass(frozen=True, slots=True)
class ABody:
    """``ABody { bodyTxPayload, bodySscPayload, bodyDlgPayload, bodyUpdatePayload }``
    (Body.hs:44-54); the ``SscPayload`` is a unit and is not kept.
    """

    tx_payload: tuple[ATxAux, ...]
    dlg_payload: delegation.APayload
    update_payload: update.APayload


def decode_body(d: Decoder) -> ABody:
    """``DecCBOR (ABody ByteSpan)`` (Body.hs:83-90)."""
    enforce_size(d, "Body", 4)
    txs = decode_tx_payload(d)
    drop_ssc_payload(d)
    dlg = delegation.decode_dlg_payload(d)
    return ABody(txs, dlg, update.decode_update_payload(d))
