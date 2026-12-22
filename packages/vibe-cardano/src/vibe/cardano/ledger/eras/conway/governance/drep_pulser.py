"""The DRep pulser's state, in the completed form it is serialised in.

``DRepPulsingState`` is either a running pulser (``DRPulsing``) or its result
(``DRComplete``). Haskell never serialises a running pulser: ``EncCBOR`` finishes it
first and writes ``DRComplete``, and ``DecCBOR`` only reads ``DRComplete``. This module
holds the two records that form (``PulsingSnapshot``, ``DRComplete``) and their CBOR;
the pulser itself (``DRPulsing``, ``pulseDRepPulsingState``, ``finishDRepPulser``) is
m7.4.16's and extends ``DRepPulsingState`` here.

Haskell: Cardano.Ledger.Conway.Governance.DRepPulser
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/DRepPulser.hs).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary import decoder as bd
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.eras.conway.governance import _wire as w
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    decode_gov_action_state,
    encode_gov_action_state,
)
from vibe.cardano.ledger.eras.conway.tx_cert import DRep

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState

__all__ = [
    "DRComplete",
    "DRepPulsingState",
    "PulsingSnapshot",
    "decode_drep_pulsing_state",
    "encode_drep_pulsing_state",
]


@dataclass(frozen=True, slots=True)
class PulsingSnapshot:
    """The previous epoch's data the pulser works from, kept for queries after it completes.

    Encoded as a 4-element list in field order.

    Haskell: Cardano.Ledger.Conway.Governance.DRepPulser.PulsingSnapshot
    (DRepPulser.hs:98-104, codec :147-172; ``def = PulsingSnapshot mempty def def def``
    :144-145).
    """

    ps_proposals: Sequence[GovActionState] = ()
    ps_drep_distr: Mapping[DRep, CompactCoin] = field(default_factory=lambda: MappingProxyType({}))
    ps_drep_state: Mapping[Credential, Any] = field(default_factory=lambda: MappingProxyType({}))
    ps_pool_distr: Mapping[KeyHash, CompactCoin] = field(
        default_factory=lambda: MappingProxyType({})
    )


@dataclass(frozen=True, slots=True)
class DRComplete:
    """A finished pulser: its snapshot and the ratification result.

    Haskell: ``DRComplete !(PulsingSnapshot era) !(RatifyState era)``
    (DRepPulser.hs:436-440).
    """

    snapshot: PulsingSnapshot
    ratify_state: RatifyState


DRepPulsingState = DRComplete
"""``DRepPulsingState era`` (DRepPulser.hs:436-440). Only the completed form exists
until m7.4.16 adds ``DRPulsing``; its encoder must then finish the pulser and write
``DRComplete``, as Haskell's does (DRepPulser.hs:468-472)."""


def encode_pulsing_snapshot(ps: PulsingSnapshot) -> bytes:
    """``EncCBOR (PulsingSnapshot era)``: ``Rec`` of the 4 fields (DRepPulser.hs:147-154)."""
    return (
        b"\x84"
        + w.enc_seq(ps.ps_proposals, encode_gov_action_state)
        + w.enc_map(ps.ps_drep_distr, w.enc_drep, w.enc_compact_coin, w.drep_key)
        + w.enc_map(ps.ps_drep_state, w.enc_credential, w.enc_drep_state, w.credential_key)
        + w.enc_map(ps.ps_pool_distr, w.enc_hash, w.enc_compact_coin)
    )


def decode_pulsing_snapshot(d: Decoder) -> PulsingSnapshot:
    """``DecShareCBOR (PulsingSnapshot era)`` (``decCBOR = decNoShareCBOR``).

    ``RecD PulsingSnapshot`` (a 4-element record) of ``decodeStrictSeq`` and three
    ``decodeMap``s (DRepPulser.hs:156-172).
    """

    def body(d: Decoder) -> PulsingSnapshot:
        proposals = tuple(bd.decode_seq(d, decode_gov_action_state))
        drep_distr = bd.decode_map(d, w.dec_drep, w.dec_compact_coin, w.drep_key)
        drep_state = bd.decode_map(d, w.dec_credential, w.dec_drep_state, w.credential_key)
        pool_distr = bd.decode_map(d, w.dec_key_hash, w.dec_compact_coin)
        return PulsingSnapshot(proposals, drep_distr, drep_state, pool_distr)

    return bd.decode_record_named(d, "RecD", lambda _: 4, body)


def encode_drep_pulsing_state(state: DRepPulsingState) -> bytes:
    """``EncCBOR (DRepPulsingState era)``: ``Rec DRComplete !> To snap !> To ratifyState``.

    Haskell: DRepPulser.hs:468-472.
    """
    from vibe.cardano.ledger.eras.conway.governance.enact import encode_ratify_state

    return (
        b"\x82" + encode_pulsing_snapshot(state.snapshot) + encode_ratify_state(state.ratify_state)
    )


def decode_drep_pulsing_state(d: Decoder) -> DRepPulsingState:
    """``DecCBOR (DRepPulsingState era)``: ``RecD DRComplete <! From <! From``.

    Haskell: DRepPulser.hs:474-489 (the share and no-share decoders read the same
    bytes).
    """
    from vibe.cardano.ledger.eras.conway.governance.enact import decode_ratify_state

    def body(d: Decoder) -> DRComplete:
        snap = decode_pulsing_snapshot(d)
        return DRComplete(snap, decode_ratify_state(d))

    return bd.decode_record_named(d, "RecD", lambda _: 2, body)
