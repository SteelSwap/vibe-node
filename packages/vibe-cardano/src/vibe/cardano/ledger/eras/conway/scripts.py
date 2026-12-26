"""Conway's script purposes: ``ConwayPlutusPurpose`` of ``Cardano.Ledger.Conway.Scripts``.

Ports, at the cardano-node 11.2.4 pins, ``ConwayPlutusPurpose``
(``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Scripts.hs:202-209``)
and the ``AsIxItem`` functor it is used with (``vendor/cardano-ledger/eras/alonzo/impl/src/
Cardano/Ledger/Alonzo/Scripts.hs:283-305``, written ``Alonzo/Scripts.hs``).

Haskell's ``ConwayPlutusPurpose f era`` has six constructors, each holding an
``f Word32 item``. vibe writes it as the constructor's tag (:class:`ConwayPurposeTag`,
constructor order, which is also the redeemer key tag 0-5) and the ``f`` value:

* ``AsIx`` is the ``(tag, index)`` pair :mod:`vibe.cardano.ledger.eras.conway.tx_wits`
  already keys redeemers by;
* ``AsIxItem`` is :class:`ConwayPurposeAsIxItem` (tag, index and the item), what the
  scripts-needed computation returns (``AlonzoScriptsNeeded``, Alonzo/UTxO.hs:102-104).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from typing import Any

__all__ = ["AsIxItem", "ConwayPurposeAsIxItem", "ConwayPurposeTag"]


class ConwayPurposeTag(IntEnum):
    """The constructor of ``ConwayPlutusPurpose`` (Scripts.hs:202-208), in order."""

    SPENDING = 0  # ConwaySpending (f Word32 TxIn)
    MINTING = 1  # ConwayMinting (f Word32 PolicyID)
    CERTIFYING = 2  # ConwayCertifying (f Word32 (TxCert era))
    WITHDRAWING = 3  # ConwayWithdrawing (f Word32 AccountAddress)
    VOTING = 4  # ConwayVoting (f Word32 Voter)
    PROPOSING = 5  # ConwayProposing (f Word32 (ProposalProcedure era))


@dataclass(frozen=True, slots=True)
class AsIxItem:
    """``data AsIxItem ix it = AsIxItem {asIndex :: !ix, asItem :: !it}`` (Alonzo/Scripts.hs:301-305).

    ``ix`` is a ``Word32``: the item's position in its ordered collection.
    """

    as_index: int
    as_item: Any


@dataclass(frozen=True, slots=True)
class ConwayPurposeAsIxItem:
    """``ConwayPlutusPurpose AsIxItem ConwayEra``: a purpose with the index and the item."""

    tag: ConwayPurposeTag
    as_ix_item: AsIxItem

    def as_ix(self) -> tuple[int, int]:
        """``hoistPlutusPurpose toAsIx``: the redeemer key ``(tag, index)``
        (Alonzo/Scripts.hs:202, 341-342).
        """
        return (int(self.tag), self.as_ix_item.as_index)
