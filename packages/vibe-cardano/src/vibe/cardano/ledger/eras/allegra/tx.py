"""Allegra transactions: ``Tx TopTx AllegraEra = MkAllegraTx (ShelleyTx TopTx AllegraEra)``.

The envelope is Shelley's (:mod:`vibe.cardano.ledger.eras.shelley.tx`); the era's own
decoders are ``AllegraTxBodyRaw ()`` and ``AllegraTxAuxData``, decoded at
``eraProtVerLow @AllegraEra`` = 3.

* The body (``bodyFields``, eras/allegra/impl/src/Cardano/Ledger/Allegra/TxBody.hs:197-225):
  keys 0-9, the ttl (3) and the validity start (8) optional, only 0, 1 and 2 required.
  Key 9 is the mint field at type ``()``: ``DecCBOR () = decodeNull``, so ``9: null`` is
  accepted (and kept in the body's bytes) and anything else refused.
* Values are coins (``Value AllegraEra = Coin``).
* The witness set is ``ShelleyTxWitsRaw`` (keys 0-2), its scripts ``Timelock``.
* The auxiliary data (eras/allegra/impl/src/Cardano/Ledger/Allegra/TxAuxData.hs:186-212):
  a metadata map, or ``[metadata, [timelock]]``; any other token fails
  ``"Failed to decode AuxiliaryDataRaw"``.

**Script validation (M7.4.7).** :func:`validate_timelock` is ``validateTimelock``
(``vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Tx.hs``:108-114),
the ``validateNativeScript`` of every era from Allegra to Conway (Tx.hs:77;
Conway/Tx.hs:91), which the UTXOW rule runs on every native script the transaction
provides (``validateFailedNativeScripts``, Shelley/Rules/Utxow.hs:377-384). The caller
passes the vkey witnesses and the validity interval.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from vibe.cardano.binary.decoding import Decoder, TokenType, Version
from vibe.cardano.ledger.eras.allegra.scripts import eval_timelock
from vibe.cardano.ledger.eras.shelley.tx import (
    SHELLEY,
    EraTxRules,
    ShelleyTx,
    decode_shelley_tx,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.keys import WitVKey
    from vibe.cardano.ledger.eras.allegra.scripts import Timelock, ValidityInterval

# Haskell: Cardano.Ledger.Allegra.Tx

__all__ = ["ALLEGRA", "ALLEGRA_AUX_FORMS", "decode_allegra_era_tx", "validate_timelock"]

ALLEGRA_AUX_FORMS = frozenset(
    {
        TokenType.MAP_LEN,
        TokenType.MAP_LEN64,
        TokenType.MAP_LEN_INDEF,
        TokenType.LIST_LEN,
        TokenType.LIST_LEN64,
        TokenType.LIST_LEN_INDEF,
    }
)

ALLEGRA = EraTxRules(
    era="Allegra",
    version=Version(3),
    body_name="AllegraTxBodyRaw",
    body_keys=frozenset(range(10)),
    required=((0, "atbrInputs"), (1, "atbrOutputs"), (2, "atbrFee")),
    wits_name=SHELLEY.wits_name,
    wits_keys=SHELLEY.wits_keys,
    unit_mint=True,
    coin_only=True,
    aux_forms=ALLEGRA_AUX_FORMS,
    aux_fail="Failed to decode AuxiliaryDataRaw",
)


def decode_allegra_era_tx(d: Decoder) -> ShelleyTx:
    """``DecCBOR (Annotator (Tx TopTx AllegraEra))``."""
    return decode_shelley_tx(ALLEGRA, d)


def validate_timelock(
    addr_wits: Iterable[WitVKey], vi: ValidityInterval, timelock: Timelock
) -> bool:
    """``evalTimelock (Set.map witVKeyHash addrTxWits) (vldtTxBodyL) timelock``.

    Only the vkey witnesses count: bootstrap witnesses (``bootAddrTxWitsL``) never
    satisfy a ``RequireSignature``. The interval is the body's validity interval, not
    the slot the transaction is applied in.

    Haskell: ``validateTimelock`` (Tx.hs:108-114).

    Args:
        addr_wits: the witness set's ``addrTxWits`` (key 0).
        vi: the transaction body's ``vldtTxBodyL`` (keys 8 and 3).
        timelock: the native script.
    """
    vhks = frozenset(w.key_hash() for w in addr_wits)
    return eval_timelock(vhks, vi, timelock)
