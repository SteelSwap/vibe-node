"""Transaction ids and inputs: ``Cardano.Ledger.TxIn``.

``TxIn`` and ``TxId`` are the pycardano fork's (``vibe.cardano.core_types``, one
owner per type): ``TxIn`` is the fork's ``TransactionInput``, immutable and slotted,
with Haskell's derived ``Eq``/``Ord`` (by transaction id bytes, then index), and it
keeps the id as exact ``bytes``. This module keeps what the fork lacks: a
constructor and a view over those exact bytes, and the node ``Decoder``/``Encoder``
codec.

A ``TxId`` is the Blake2b-256 of a transaction body's *original* bytes (``txIdTxBody
= TxId . hashAnnotated``, vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/
Ledger/Core.hs:674-675), never of a re-encoding.

Haskell counterpart (11.2.4 pins):
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.core_types import TxIn

if TYPE_CHECKING:
    from vibe.cardano.binary.encoder import Encoder

__haskell_api__ = "Cardano.Ledger.TxIn"

_HASH32 = 32


def tx_in_id_bytes(txin: TxIn) -> bytes:
    """The input's transaction id as exact ``bytes`` (no typed hash is built).

    ``TxIn.transaction_id`` returns a new ``TxId`` on every read; state codecs and
    packers read the bytes instead.
    """
    return txin._txid


def decode_tx_in(d: Decoder) -> TxIn:
    """Haskell: ``DecCBOR TxIn``: ``decodeRecordNamed "TxIn" (const 2)`` over a 32-byte
    ``TxId`` (``decodeHash``) and a ``Word16`` ``TxIx`` (TxIn.hs:130-136).
    """
    from vibe.cardano.binary.decoder import decode_record_named  # an implementation module

    def body(d: Decoder) -> TxIn:
        tx_id = d.decode_fixed_sized(_HASH32)
        return TxIn(tx_id, d.decode_word16())  # type: ignore[arg-type]

    return decode_record_named(d, "TxIn", lambda _: 2, body)


def encode_tx_in(e: Encoder, txin: TxIn) -> None:
    """Haskell: ``EncCBOR TxIn``: ``encodeListLen 2 <> encCBOR txId <> encCBOR index``, the
    32 id bytes and the ``Word16`` ``TxIx`` (TxIn.hs:124-128).
    """
    e.encode_list_len(2)
    e.encode_bytes(tx_in_id_bytes(txin))
    e.encode_word16(txin.index)
