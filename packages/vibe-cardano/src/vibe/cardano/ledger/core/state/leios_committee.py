"""Leios voting committee: contract for ``Cardano.Ledger.State.LeiosCommittee``.

ledger-core 1.23 stores a Leios committee (CIP-0164) on every ``SetSnapShot``, so the
type is part of the Conway ledger-state encoding even though Leios behaviour is not in
scope (plan §7.2). Every pre-Dijkstra snapshot carries the empty committee.

The committee type itself comes from cardano-base's ``Cardano.Crypto.Leios``
(``cardano-crypto-leios`` 0.3.0.0, which ledger-core 1.23 requires at
``cardano-ledger-core.cabal:124`` and which the 11.2.4 release notes pin to
cardano-base commit 242f1ebde40b137ac024d8b68265e2935e0eba14, tag
``cardano-crypto-leios-0.3.0.0``). Its CBOR instances are in
``cardano-ledger-binary``. vendor/cardano-base is at ``cardano-crypto-leios`` 0.2,
which has no ``LeiosSeat``, so the two records below cite the second checkout
vendor/cardano-base-leios (the 0.3.0.0 tag, vendor/pins.toml) and the vendored codec.

Haskell: Cardano.Ledger.State.LeiosCommittee
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs).

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``KeyHash`` (m7.1.0 ``ledger.core.keys``); ``CompactCoin`` (``CompactForm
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
    """One committee seat: its voting weight and, if it has one, the seat's BLS key.

    A seated committee keeps only the verification key: ``mkLeiosCommittee`` checks
    the proof of possession when seating and drops it (a key whose proof fails is
    seated keyless). Encoded as ``[weight, [] / [vkey]]`` (``StrictMaybe``).

    Haskell: Cardano.Crypto.Leios.LeiosSeat
    (vendor/cardano-base-leios/cardano-crypto-leios/src/Cardano/Crypto/Leios.hs:133-138, ``mkLeiosCommittee``
    :156-170); codec
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/EncCBOR.hs:487-491,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:739-740).
    """

    seat_weight: Fraction
    seat_vkey: bytes | None


@dataclass(frozen=True, slots=True)
class LeiosCommittee:
    """The seated Leios committee of one epoch, in seat order; encoded as a list of seats.

    Haskell: Cardano.Crypto.Leios.LeiosCommittee (``UnsafeLeiosCommittee``,
    ``leiosCommitteeSeats``;
    vendor/cardano-base-leios/cardano-crypto-leios/src/Cardano/Crypto/Leios.hs:142), re-exported by
    Cardano.Ledger.State.LeiosCommittee
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/LeiosCommittee.hs:10-42);
    codec
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/EncCBOR.hs:493-496,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:742-745).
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
    lc_stake: CompactCoin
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
    # ``selectLeiosCommittee _ _ 0 _ = emptyLeiosCommittee`` (LeiosCommittee.hs:67): every
    # pre-Dijkstra snapshot has size 0, so the candidates are never inspected.
    if committee_size == 0:
        return EMPTY_LEIOS_COMMITTEE
    # A non-zero size is Dijkstra's (CIP-0164): ranking by stake, the key-age rule and
    # ``mkLeiosCommittee``'s proof-of-possession check (a BLS12-381 verification) are not
    # ported yet; refusing is safer than seating a committee Haskell would not.
    raise NotImplementedError(
        "selectLeiosCommittee with a non-zero committee size (Dijkstra, CIP-0164)"
    )
