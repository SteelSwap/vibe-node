"""Allegra-family transactions: ``validateTimelock`` of ``Cardano.Ledger.Allegra.Tx``.

Ports ``validateTimelock`` from
``vendor/cardano-ledger/eras/allegra/impl/src/Cardano/Ledger/Allegra/Tx.hs`` (``Tx.hs``
below) at the cardano-node 11.2.4 pins. It is the ``validateNativeScript`` of every
era from Allegra to Conway (Tx.hs:77; Conway/Tx.hs:91), which the UTXOW rule runs on
every native script the transaction provides, needed or not
(``validateFailedNativeScripts``, Shelley/Rules/Utxow.hs:377-384).

Haskell takes the transaction and reads its validity interval and its vkey
witnesses. Until the typed transaction (m7.1.11) lands, the caller passes the two.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from vibe.cardano.ledger.eras.allegra.scripts import eval_timelock

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.keys import WitVKey
    from vibe.cardano.ledger.eras.allegra.scripts import Timelock, ValidityInterval

__all__ = ["validate_timelock"]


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
