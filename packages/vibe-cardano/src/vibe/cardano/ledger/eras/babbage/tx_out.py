"""Babbage-family outputs: the minimum-UTxO function of ``Cardano.Ledger.Babbage.TxOut``.

Ports ``babbageMinUTxOValue`` from
``vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs``
(``TxOut.hs`` below) at the cardano-node 11.2.4 pins. The output type itself
(``BabbageTxOut``) is m7.1.8's, in :mod:`vibe.cardano.ledger.eras.conway.tx_out`.

Babbage and Conway have two minimum-coin functions (``EraTxOut``,
cardano-ledger-core Core.hs):

* ``getMinCoinSizedTxOut pp sized`` = :func:`babbage_min_utxo_value` of the size of
  the output's **original** bytes (TxOut.hs:231). The UTXO rule uses this one
  (``validateOutputTooSmallUTxO``, Babbage/Rules/Utxo.hs:318-338, over
  ``sizedOutputsTxBodyF``).
* ``getMinCoinTxOut pp txOut`` = the same over ``mkSized version txOut``, a
  re-serialisation at the major version of ``ppProtocolVersionL``
  (cardano-ledger-core Core.hs:405-408). The two differ when an output's wire
  encoding is not the canonical one. It needs the ``BabbageTxOut`` encoder (m7.1.8).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.coin import Coin

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__all__ = ["CONSTANT_OVERHEAD", "babbage_min_utxo_value"]

#: ``constantOverhead = 160``: 20 words of 8 bytes, the memory of the ``TxIn`` and the
#: ``Map`` entry (TxOut.hs:686-701).
CONSTANT_OVERHEAD = 160


def babbage_min_utxo_value(pp: BabbagePParams | ConwayPParams, sized_size: int) -> Coin:
    """``(160 + sizedSize) × coinsPerUTxOByte`` lovelace.

    Haskell: ``babbageMinUTxOValue pp sizedTxOut`` (TxOut.hs:678-701), the
    ``getMinCoinSizedTxOut`` of Babbage and Conway (TxOut.hs:231).

    Args:
        pp: the era's protocol parameters (``ppCoinsPerUTxOByteL``).
        sized_size: ``sizedSize`` of the ``Sized`` output: the length of its original
            bytes.
    """
    from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    match pp:
        case ConwayPParams():
            cpb = pp.cpp_coins_per_u_tx_o_byte
        case BabbagePParams():
            cpb = pp.bpp_coins_per_u_tx_o_byte
        case _:
            raise TypeError(f"not a Babbage-family PParams: {type(pp).__name__}")
    return Coin((CONSTANT_OVERHEAD + sized_size) * cpb.un_coin_per_byte.un_compact_coin)
