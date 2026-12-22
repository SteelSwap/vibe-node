"""The UTxO map: contract for ``Cardano.Ledger.State.UTxO``.

In the ledger state the UTxO is held in its in-memory compact form (plan §2.3 #19:
m7.4.4 owns the compact/MemPack ``TxOut`` at ``ledger.core.tx_out``, converted from
m7.1.8's wire ``BabbageTxOut``). Rules see only the restricted UTxO a transaction or
block needs, as in Haskell's UTxO-HD.

Haskell: Cardano.Ledger.State.UTxO
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs).

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``TxIn`` (m7.1.0 ``ledger.core.tx_in``); ``TxOut`` (the era's output; the
in-state compact form is m7.4.4's ``ledger.core.tx_out``); ``Coin`` (m7.4.0a
``ledger.core.coin``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

__haskell_api__ = "Cardano.Ledger.State.UTxO"


@dataclass(frozen=True, slots=True)
class UTxO:
    """Unspent outputs keyed by ``TxIn``.

    Inside ``UTxOState`` the map is encoded with MemPack keys and values
    (``encodeMap encodeMemPack encodeMemPack``, Types.hs:259-261); elsewhere (queries)
    with the CBOR instances.

    Haskell: Cardano.Ledger.State.UTxO.UTxO
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs:91-93).
    """

    un_utxo: Mapping[TxIn, TxOut]


def sum_coin_utxo(utxo: UTxO) -> Coin:
    """Total ada held by ``utxo``.

    Haskell: Cardano.Ledger.State.UTxO.sumCoinUTxO
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs:192-195).
    """
    # sumAllCoin over the outputs' ada (Coin's Integer addition: no wrap-around).
    from vibe.cardano.ledger.core.coin import Coin

    return Coin(sum(out.coin() for out in utxo.un_utxo.values()))
