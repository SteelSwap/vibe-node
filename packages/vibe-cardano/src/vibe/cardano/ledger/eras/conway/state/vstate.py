"""Conway voting state: ``Cardano.Ledger.Conway.State.VState`` and ``DRepState``.

``DRepState`` is defined in Haskell's ``Cardano.Ledger.DRep``. The rework places it in
``ledger/core/drep.py`` (m7.1.0b, not merged yet); it is defined here until then and
moves there without changing shape.

Haskell: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/VState.hs
(``VState`` :56-107); ``DRepState``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:166-200).
"""

from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_map,
    decode_rec_d,
    decode_record_named,
    decode_set,
    decode_strict_maybe,
)
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_set, encode_strict_maybe
from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import cred_ord
from vibe.cardano.ledger.core.state.cert_state import CommitteeState
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, StateMap, as_state_map
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    dec_anchor,
    dec_committee_state,
    dec_compact_coin,
    dec_credential,
    dec_credential_key,
    enc_anchor,
    enc_committee_state,
    enc_compact_coin,
    enc_credential,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor

__all__ = ["DRepState", "VState", "dec_drep_state", "dec_vstate", "enc_drep_state", "enc_vstate"]


@dataclass(frozen=True, slots=True)
class DRepState:
    """A registered DRep: expiry epoch, anchor, deposit and the stake credentials delegating.

    Haskell: ``DRepState`` (DRep.hs:166-172, codec :180-200).
    """

    drep_expiry: int
    drep_anchor: Anchor | None
    drep_deposit: CompactCoin
    drep_delegs: Set[Credential]


@dataclass(frozen=True, slots=True)
class VState:
    """DReps, the committee hot-key state and the dormant-epoch counter.

    ``vs_dreps`` (each DRep with the set of credentials delegating to it) is a
    ``StateMap``, the interface of decision A3's disk-backed store (VNODE-18); any
    ``Mapping`` given is wrapped in an ``InMemoryStateMap``.

    Haskell: ``VState`` (VState.hs:56-71, codec :82-107).
    """

    vs_dreps: StateMap[Credential, DRepState]
    vs_committee_state: CommitteeState
    vs_num_dormant_epochs: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "vs_dreps", as_state_map(self.vs_dreps, cred_ord))


def dec_drep_state(
    d: VersionedDecoder, ix: Interns | None = None, owner: bytes | None = None
) -> DRepState:
    """``DecShareCBOR DRepState``: ``RecD DRepState`` of 4 fields (DRep.hs:181-190),
    definite length only (``decode_rec_d``).

    With a store in ``ix`` and the DRep's key bytes (``owner``), the delegators stream
    into the store's ``drep_delegators`` rows of that DRep.
    """

    def delegs(d: VersionedDecoder) -> Set[Credential]:
        if ix is None or ix.store is None or owner is None:
            return decode_set(d, lambda d: dec_credential(d, ix), key=cred_ord)
        from vibe.cardano.ledger.state_store.load import dec_set_into_store
        from vibe.cardano.ledger.state_store.rows import DREP_DELEGATORS

        return dec_set_into_store(d, ix.store, DREP_DELEGATORS, owner)

    def body(d: VersionedDecoder) -> DRepState:
        return DRepState(
            d.decode_word64(),
            decode_strict_maybe(d, dec_anchor),
            dec_compact_coin(d),
            delegs(d),
        )

    return decode_rec_d(d, 4, body)


def enc_drep_state(e: Encoder, s: DRepState) -> None:
    """``EncCBOR DRepState`` (DRep.hs:192-199)."""
    e.encode_list_len(4)
    e.encode_word(s.drep_expiry)
    encode_strict_maybe(e, enc_anchor, s.drep_anchor)
    enc_compact_coin(e, s.drep_deposit)
    encode_set(e, enc_credential, s.drep_delegs, key=cred_ord)


def dec_vstate(d: VersionedDecoder, ix: Interns) -> VState:
    """``DecShareCBOR VState`` (VState.hs:91-96)."""

    def body(d: VersionedDecoder) -> VState:
        if ix.store is not None:
            from vibe.cardano.ledger.state_store.load import dec_map_into_store
            from vibe.cardano.ledger.state_store.rows import DREPS

            m = dec_map_into_store(
                d, ix.store, DREPS, dec_credential_key, lambda d, k: dec_drep_state(d, ix, k)
            )
            return VState(m, dec_committee_state(d, ix), d.decode_word64())
        dreps = decode_map(
            d, lambda d: dec_credential(d, ix), lambda d: dec_drep_state(d, ix), key=cred_ord
        )
        return VState(
            InMemoryStateMap(cred_ord, dreps), dec_committee_state(d, ix), d.decode_word64()
        )

    return decode_record_named(d, "VState", lambda _s: 3, body)


def enc_vstate(e: Encoder, v: VState) -> None:
    """``EncCBOR VState`` (VState.hs:101-107)."""
    e.encode_list_len(3)
    encode_map(e, enc_credential, enc_drep_state, v.vs_dreps, key=cred_ord)
    enc_committee_state(e, v.vs_committee_state)
    e.encode_word(v.vs_num_dormant_epochs)
