"""Leios voting committee: contract for ``Cardano.Ledger.State.LeiosCommittee``.

ledger-core 1.23 stores a Leios committee (CIP-0164) on every ``SetSnapShot``, so the
type is part of the Conway ledger-state encoding even though Leios behaviour is not in
scope (plan §7.2). Every pre-Dijkstra snapshot carries the empty committee.

The committee type itself comes from cardano-base's ``Cardano.Crypto.Leios``
(``cardano-crypto-leios`` 0.3, which ledger-core 1.23 requires at
``cardano-ledger-core.cabal:124``) and its CBOR instance from
``cardano-ledger-binary``. The vendored cardano-base checkout carries
``cardano-crypto-leios`` 0.2, which has no ``LeiosSeat``, so the record shape below
follows its use in ``LeiosCommittee.hs`` (``UnsafeLeiosCommittee``,
``leiosCommitteeSeats``, ``LeiosSeat weight vkey``).

Haskell: Cardano.Ledger.State.LeiosCommittee
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs).

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``KeyHash`` (m7.1.0 ``ledger.core.keys``); ``CompactForm`` (``CompactForm
Coin``; m7.4.0a ``ledger.core.coin``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.ledger.core.state.stake_pool import BlsKeyState

__haskell_api__ = "Cardano.Ledger.State.LeiosCommittee"


@dataclass(frozen=True, slots=True)
class LeiosSeat:
    """One committee seat: its voting weight and, if honoured, the BLS key and its proof.

    Haskell: Cardano.Crypto.Leios.LeiosSeat, as used by
    Cardano.Ledger.State.LeiosCommittee.selectLeiosCommittee
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs:58-94).
    """

    seat_weight: Fraction
    seat_vkey: tuple[bytes, bytes] | None


@dataclass(frozen=True, slots=True)
class LeiosCommittee:
    """The seated Leios committee of one epoch, in seat order.

    Haskell: Cardano.Crypto.Leios.LeiosCommittee (``UnsafeLeiosCommittee``,
    ``leiosCommitteeSeats``), re-exported by Cardano.Ledger.State.LeiosCommittee
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs:10-42).
    """

    leios_committee_seats: Sequence[LeiosSeat]


EMPTY_LEIOS_COMMITTEE = LeiosCommittee(())
"""The committee with no seats: the value for every pre-Leios snapshot.

Haskell: Cardano.Ledger.State.LeiosCommittee.emptyLeiosCommittee
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs:39-42).
"""


@dataclass(frozen=True, slots=True)
class LeiosCandidate:
    """A pool's standing for committee selection, projected from a stake snapshot.

    Haskell: Cardano.Ledger.State.LeiosCommittee.LeiosCandidate
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs:46-56).
    """

    lc_pool_id: KeyHash
    lc_stake: CompactForm
    lc_weight: Fraction
    lc_key: BlsKeyState | None


def select_leios_committee(
    epoch_no: int,
    max_key_age: int,
    committee_size: int,
    candidates: Sequence[LeiosCandidate],
) -> LeiosCommittee:
    """Seat the ``committee_size`` pools with the most stake (empty for size 0).

    Haskell: Cardano.Ledger.State.LeiosCommittee.selectLeiosCommittee
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs:58-94).
    """
    raise NotImplementedError("m7.4.13-snap-poolreap")
