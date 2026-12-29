"""The UTxO map: contract for ``Cardano.Ledger.State.UTxO``.

The in-state ``TxOut`` is the compact/MemPack form (plan §2.3 #19: m7.4.4 owns it at
``ledger.core.tx_out``, converted from m7.1.8's wire ``BabbageTxOut``). As in Haskell's
UTxO-HD (LedgerDB V2), the ``NewEpochState`` held in memory carries ``EMPTY_UTXO``;
the UTxO itself is the LedgerDB table (``consensus.ledger.tables``), and rules see only
the restricted UTxO a transaction or block needs.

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
from types import MappingProxyType

__haskell_api__ = "Cardano.Ledger.State.UTxO"


@dataclass(frozen=True, slots=True)
class UTxO:
    """Unspent outputs keyed by ``TxIn``.

    Inside ``UTxOState`` the map is encoded with MemPack keys and values
    (``encodeMap encodeMemPack encodeMemPack`` in ``instance EncCBOR (UTxOState era)``,
    Shelley/LedgerState/Types.hs:248-261); elsewhere (queries) with the CBOR
    instances.

    Haskell: Cardano.Ledger.State.UTxO.UTxO
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs:91-93).
    """

    un_utxo: Mapping[TxIn, TxOut]


EMPTY_UTXO = UTxO(MappingProxyType({}))
"""``mempty``: the UTxO field of an unstowed (``EmptyMK``) ``NewEpochState``.

Haskell: ``unstowLedgerTables`` sets ``utxosUtxo`` to ``mempty``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs:443-456).
"""


def sum_coin_utxo(utxo: UTxO) -> Coin:
    """Total ada held by ``utxo``.

    Haskell: Cardano.Ledger.State.UTxO.sumCoinUTxO
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs:192-195).
    """
    # sumAllCoin over the outputs' ada (Coin's Integer addition: no wrap-around).
    from vibe.cardano.ledger.core.coin import Coin

    return Coin(sum(out.coin() for out in utxo.un_utxo.values()))


#: ``maxBound :: TxIx`` + 1: ``zip outputs [minBound ..]`` stops after the last ``Word16`` index.
_TX_IX_COUNT = 2**16


def txouts(body: object) -> UTxO:
    """The outputs a transaction body creates, keyed by ``TxIn (txIdTxBody body) ix``.

    ``body`` is the era's body (Conway: a
    :class:`~vibe.cardano.ledger.eras.conway.tx_body.ConwayTxBody`). The index is the
    output's position, a ``Word16`` (``zip … [minBound ..]`` stops at ``maxBound``); each
    output becomes its in-state compact form (``tx_out_from_wire``, m7.4.4), as Haskell's
    body already holds the era's compact ``TxOut``.

    Haskell: Cardano.Ledger.State.UTxO.txouts
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/UTxO.hs:146-158).
    """
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.tx_out import tx_out_from_wire

    tx_id = body.tx_id()  # type: ignore[attr-defined]
    outs = body.raw.outputs  # type: ignore[attr-defined]
    return UTxO(
        {
            TxIn(tx_id, ix): tx_out_from_wire(sized.value)
            for ix, sized in zip(range(_TX_IX_COUNT), outs)
        }
    )
