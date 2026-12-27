"""Babbage transactions: ``Tx TopTx BabbageEra = MkBabbageTx (AlonzoTx TopTx BabbageEra)``.

The envelope is Alonzo's (:mod:`vibe.cardano.ledger.eras.alonzo.tx`), decoded at
``eraProtVerLow @BabbageEra`` = 7. The body is ``BabbageTxBodyRaw``: Alonzo's keys plus
16 (collateral return), 17 (total collateral) and 18 (reference inputs), only 0, 1 and 2
required (``bodyFields``, eras/babbage/impl/src/Cardano/Ledger/Babbage/TxBody.hs:526-566);
outputs are ``BabbageTxOut`` (array or map form). The witness set and auxiliary data are
Alonzo's decoders at version 7 (PlutusV2 scripts allowed).
"""

from __future__ import annotations

from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.ledger.eras.alonzo.tx import ALONZO, AlonzoTx, decode_alonzo_tx
from vibe.cardano.ledger.eras.shelley.tx import EraTxRules

# Haskell: Cardano.Ledger.Babbage.Tx

__all__ = ["BABBAGE", "decode_babbage_era_tx"]

BABBAGE = EraTxRules(
    era="Babbage",
    version=Version(7),
    body_name="BabbageTxBodyRaw",
    body_keys=ALONZO.body_keys | {16, 17, 18},
    required=ALONZO.required,
    wits_name=ALONZO.wits_name,
    wits_keys=ALONZO.wits_keys,
    aux_forms=ALONZO.aux_forms,
    aux_fail=ALONZO.aux_fail,
    flag=True,
    unsupported_plutus_wits=((7, "PlutusV3"),),
    ref_scripts=True,
)


def decode_babbage_era_tx(d: Decoder) -> AlonzoTx:
    """``DecCBOR (Annotator (Tx TopTx BabbageEra))``."""
    return decode_alonzo_tx(BABBAGE, d)
