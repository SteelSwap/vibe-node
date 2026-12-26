"""Mary transactions: ``Tx TopTx MaryEra = MkMaryTx (ShelleyTx TopTx MaryEra)``.

Mary's body is Allegra's with the mint at its real type: ``MaryTxBodyRaw =
AllegraTxBodyRaw MultiAsset`` (eras/mary/impl/src/Cardano/Ledger/Mary/TxBody.hs:93),
keys 0-9 (``bodyFields``, eras/allegra/impl/src/Cardano/Ledger/Allegra/TxBody.hs:197-225),
key 9 the ``MultiAsset`` mint; values are ``MaryValue`` (eras/mary/impl/src/Cardano/Ledger/Mary/Value.hs).
The witness set and auxiliary data are Allegra's. Decoded at ``eraProtVerLow @MaryEra`` = 4.
"""

from __future__ import annotations

from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.ledger.eras.allegra.tx import ALLEGRA
from vibe.cardano.ledger.eras.shelley.tx import EraTxRules, ShelleyTx, decode_shelley_tx

# Haskell: Cardano.Ledger.Mary.Tx

__all__ = ["MARY", "decode_mary_era_tx"]

MARY = EraTxRules(
    era="Mary",
    version=Version(4),
    body_name=ALLEGRA.body_name,
    body_keys=ALLEGRA.body_keys,
    required=ALLEGRA.required,
    wits_name=ALLEGRA.wits_name,
    wits_keys=ALLEGRA.wits_keys,
    aux_forms=ALLEGRA.aux_forms,
    aux_fail=ALLEGRA.aux_fail,
)


def decode_mary_era_tx(d: Decoder) -> ShelleyTx:
    """``DecCBOR (Annotator (Tx TopTx MaryEra))``."""
    return decode_shelley_tx(MARY, d)
