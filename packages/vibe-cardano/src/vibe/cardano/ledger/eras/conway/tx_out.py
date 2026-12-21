"""Conway transaction outputs: the wire contract for ``TxOut ConwayEra``.

Conway reuses Babbage's output type: ``TxOut ConwayEra = BabbageTxOut ConwayEra``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxOut.hs).
This module is the contract for its *wire* form, as decoded by
``decodeBabbageTxOut`` (legacy array form and post-Alonzo map form). The
compact in-state form is the ledger state lane's (m7.4.4,
``vibe.cardano.ledger.core.tx_out``), converting from this type (rework plan
§2.3, conflict 19). Module m7.1.8 (value-txout) fills the stubs.

Haskell counterpart (11.2.4 pins, ``B`` =
vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs).

Placeholders until the owning modules land a contract (each switches in the
PR that lands the type):

* ``value``: ``MaryValue`` (``Cardano.Ledger.Mary.Value``, m7.1.8).
* ``datum``: ``Datum`` (``Cardano.Ledger.Plutus.Data``, m7.1.6).
* ``script_ref``: ``Script ConwayEra`` (``AlonzoScript``, m7.1.6).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.address import Addr

__haskell_api__ = "Cardano.Ledger.Babbage.TxOut"


@dataclass(frozen=True, slots=True)
class BabbageTxOut:
    """A transaction output as it appears on the wire.

    Haskell: ``pattern BabbageTxOut :: Addr -> Value era -> Datum era -> StrictMaybe
    (Script era) -> BabbageTxOut era`` (B:420-430) over ``data BabbageTxOut era``
    (B:134-160).

    Attributes:
        address: The output address.
        value: Coin plus multi-assets (``MaryValue``; placeholder ``object``).
        datum: ``NoDatum``, ``DatumHash`` or inline ``Datum`` (placeholder ``object``).
        script_ref: The reference script, or ``None`` (placeholder ``object``).
    """

    address: Addr
    value: object
    datum: object
    script_ref: object | None


ConwayTxOut = BabbageTxOut
"""Haskell: ``type TxOut ConwayEra = BabbageTxOut ConwayEra``."""


@dataclass(frozen=True, slots=True)
class SizedTxOut:
    """An output together with its encoded size, as tx bodies carry them.

    Haskell: ``data Sized a = Sized {sizedValue :: !a, sizedSize :: Int64}``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Sized.hs:31-36);
    ``ctbrOutputs :: StrictSeq (Sized (TxOut era))``.

    Attributes:
        value: The output.
        size: Number of bytes the output was decoded from (its original size).
    """

    value: BabbageTxOut
    size: int


def decode_babbage_tx_out(d: Decoder) -> BabbageTxOut:
    """Decode either output form; the address decoder is ``fromCborBothAddr``.

    Haskell: ``DecCBOR (BabbageTxOut era)`` = ``decodeBabbageTxOut fromCborBothAddr``
    (B:521-523, 555-592; legacy form ``decodeTxOut`` B:618-676).
    """
    raise NotImplementedError("m7.1.8 value-txout")
