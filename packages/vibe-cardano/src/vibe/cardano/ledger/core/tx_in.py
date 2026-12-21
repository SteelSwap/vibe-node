"""Transaction ids and inputs: the contract for ``Cardano.Ledger.TxIn``.

Module m7.1.4 (ledger-core-types) fills the stubs in place.

Haskell counterpart (11.2.4 pins):
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NewType

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.memo_bytes import SafeHash

__haskell_api__ = "Cardano.Ledger.TxIn"

TxId = NewType("TxId", SafeHash)
"""A transaction id: Blake2b-256 of the transaction body's *original* bytes.

Haskell: ``newtype TxId = TxId {unTxId :: SafeHash EraIndependentTxBody}``
(TxIn.hs:65-67), computed by ``txIdTxBody = TxId . hashAnnotated``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:674-675).
Never a hash of a re-encoding.
"""


@dataclass(frozen=True, slots=True, order=True)
class TxIn:
    """A reference to a transaction output.

    The derived ``Ord`` (TxId, then index) matches Haskell's, which orders the
    input sets that tx bodies encode. On the wire ``[txid, index]``
    (TxIn.hs:124-136).

    Haskell: ``data TxIn = TxIn !TxId !TxIx`` (TxIn.hs:70-71); ``TxIx`` is a
    ``Word16`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:925).
    """

    tx_id: TxId
    index: int


def decode_tx_in(d: Decoder) -> TxIn:
    """Haskell: ``DecCBOR TxIn``: ``decodeRecordNamed "TxIn" (const 2)`` (TxIn.hs:130-136)."""
    raise NotImplementedError("m7.1.4 ledger-core-types")
