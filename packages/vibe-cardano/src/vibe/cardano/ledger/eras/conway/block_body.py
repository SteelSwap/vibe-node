"""The Conway block body: ``Cardano.Ledger.Conway.BlockBody`` (plan module m7.1.12b).

Conway's body is Alonzo's: ``type BlockBody ConwayEra = AlonzoBlockBody ConwayEra``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/BlockBody.hs:33-39),
ported in :mod:`vibe.cardano.ledger.eras.alonzo.block_body`. This module holds what
is Conway's own: the decoders of each transaction part inside the body's segments
(:data:`TX_PARTS`), which :func:`vibe.cardano.ledger.eras.block.register_block_decoders`
installs for the strict block codec, and the body's typed transactions
(:func:`conway_block_txs`).

``DecCBOR (Annotator (AlonzoBlockBody era))`` decodes every element of the bodies,
witness-set and auxiliary-data segments with the era's ``DecCBOR (Annotator (TxBody
TopTx era))``, ``DecCBOR (Annotator (TxWits era))`` and ``DecCBOR (Annotator
(TxAuxData era))`` (``I`` = vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:212-255),
at the block's ``eraProtVerLow @ConwayEra`` = 9 (``eraDecoder``,
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/Era.hs:259-265).
So a malformed part makes the whole block undecodable: the oracle refuses the block
for each of the 60 tx-part mutations of ``conway_block.oracle.jsonl`` that it
refuses, and vibe does too, and for the 92 refused rows of its ``part-mutation``
group (M7.1.10c: M7.1.10b's native-script, ``WitVKey``, bootstrap and aux-data head
classes inside real transactions; the 2000- and 15,000-deep scripts, which Haskell
accepts, are the fork's strict xfails).

The part decoders are the same as the whole transaction's (m7.1.11,
:mod:`vibe.cardano.ledger.eras.conway.tx`): :func:`~vibe.cardano.ledger.eras.conway.tx_body.decode_conway_tx_body`,
:func:`~vibe.cardano.ledger.eras.conway.tx.decode_conway_tx_wits` and
:func:`~vibe.cardano.ledger.eras.conway.tx.decode_conway_tx_aux_data`. The block
stores run the strict block codec (``storage/cardano_disk.py``, VNODE-763); the
network's live path does not yet (M7.1.14 and the network modules switch to it).
"""

from __future__ import annotations

from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody
from vibe.cardano.ledger.eras.conway.tx import (
    ConwayTx,
    conway_seg_wit_tx,
    decode_conway_tx_aux_data,
    decode_conway_tx_wits,
)
from vibe.cardano.ledger.eras.conway.tx_body import decode_conway_tx_body
from vibe.cardano.ledger.eras.shelley.block_body import TxPartDecoders

__all__ = ["TX_PARTS", "conway_block_txs"]

TX_PARTS = TxPartDecoders(decode_conway_tx_body, decode_conway_tx_wits, decode_conway_tx_aux_data)
"""Conway's transaction part decoders inside a block body (body, witness set, aux data)."""


def conway_block_txs(body: AlonzoBlockBody) -> tuple[ConwayTx, ...]:
    """``abbTxs``: the typed transactions of a body decoded with :data:`TX_PARTS` (or built by ``from_txs``).

    Each is ``alonzoSegwitTx`` of its parts and its aligned IsValid flag (I:248-250,
    I:294-309; :func:`~vibe.cardano.ledger.eras.conway.tx.conway_seg_wit_tx`).

    Raises:
        ValueError: the body was decoded with raw slices.
        AlignedValidFlagsError: the IsValid indices are unsorted or repeated
            (Haskell's ``alignedValidFlags`` crashes there).
    """
    return body.typed_txs(conway_seg_wit_tx)
