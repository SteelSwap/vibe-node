"""Conway transactions: the contract for ``Tx TopTx ConwayEra``.

Conway's transaction is ``newtype Tx l ConwayEra = MkConwayTx (AlonzoTx l
ConwayEra)`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Tx.hs:65).
``AlonzoTx`` itself is not memoized; its body, witnesses and auxiliary data
are, so the TxId and the size are functions of the original bytes. Module
m7.1.11 (conway-tx) fills the stubs.

Haskell counterpart (11.2.4 pins, ``T`` =
vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs).

Placeholder: ``TxAuxData ConwayEra`` (``AlonzoTxAuxData``, memoized) is
``object`` until module m7.1.11 lands its type.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.tx_in import TxId
from vibe.cardano.ledger.eras.conway.tx_body import ConwayTxBody
from vibe.cardano.ledger.eras.conway.tx_wits import AlonzoTxWits

__haskell_api__ = "Cardano.Ledger.Alonzo.Tx"


@dataclass(frozen=True, slots=True)
class ConwayTx:
    """A Conway transaction.

    Haskell: ``data AlonzoTx l era = AlonzoTx {atBody, atWits, atIsPhase2Valid,
    atAuxData}`` (T:207-213) under ``MkConwayTx``.

    Attributes:
        body: ``atBody``.
        wits: ``atWits``.
        is_valid: ``atIsPhase2Valid`` (``IsValid True`` when the flag is absent).
        aux_data: ``atAuxData`` (memoized ``AlonzoTxAuxData``; placeholder).
    """

    body: ConwayTxBody
    wits: AlonzoTxWits
    is_valid: bool
    aux_data: object | None

    def tx_id(self) -> TxId:
        """Haskell: ``txIdTx tx = txIdTxBody (tx ^. bodyTxL)``
        (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:671-672).
        """
        raise NotImplementedError("m7.1.11 conway-tx")

    def size(self) -> int:
        """The fee-relevant size: the length of ``[body, wits, aux_data]``.

        The is-valid flag is *not* counted, and the memoized parts contribute their
        original bytes. Serialised at ``eraProtVerLow @ConwayEra`` (9).

        Haskell: ``sizeAlonzoTxF`` with ``toCBORForSizeComputation`` (T:377-385,
        485-496); Conway ``sizeTxF = conwayTxL . sizeAlonzoTxF`` (Conway/Tx.hs:88).
        """
        raise NotImplementedError("m7.1.11 conway-tx")


def decode_conway_tx(d: Decoder) -> ConwayTx:
    """Decode ``[body, wits, is_valid?, aux_data / null]``.

    The is-valid flag is optional: when the third item is not a bool it defaults
    to valid and the record length is 3, otherwise 4 (``decodeRecordNamed``
    checks it).

    Haskell: ``DecCBOR (Annotator (AlonzoTx l era))`` (T:577-604) behind
    ``DecCBOR (Annotator (Tx l ConwayEra))`` (Conway/Tx.hs:152-153).
    """
    raise NotImplementedError("m7.1.11 conway-tx")
