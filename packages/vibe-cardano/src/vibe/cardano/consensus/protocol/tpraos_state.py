"""The TPraos protocol state and ledger view: types and CBOR only (no TPraos validation).

Shelley, Allegra, Mary and Alonzo run the transitional Praos protocol
(``TPraos``). vibe does not validate TPraos headers (plan module 3.18,
DEFER-LOW), but it holds and translates their protocol state: a telescope
whose current era is Shelley..Alonzo carries a ``TPraosState``, and the HFC
turns it into a ``PraosState`` at the Alonzo/Babbage boundary
(``TranslateProto TPraos Praos``,
:func:`vibe.cardano.consensus.protocol.praos.translate_chain_dep_state_from_tpraos`).
A devnet whose eras all start at epoch 0 crosses that boundary at slot 0.

Haskell:

* ``TPraosState`` and its ``Serialise`` instance: ``encodeVersion 1`` around
  ``[WithOrigin lastSlot, ChainDepState]``
  (vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/TPraos.hs:263-296);
* the ledger's ``ChainDepState`` = ``[PrtclState, TicknState, labNonce]``
  (vendor/cardano-ledger/libs/cardano-protocol-tpraos/src/Cardano/Protocol/TPraos/API.hs:441-496);
  ``PrtclState`` = ``[opcert counters, evolving nonce, candidate nonce]``
  (.../TPraos/Rules/Prtcl.hs, ``data PrtclState`` and its ``EncCBOR``/``DecCBOR``);
  ``TicknState`` = ``[epoch nonce, previous hash nonce]`` (.../TPraos/Rules/Tickn.hs:31-51);
* ``TPraosLedgerView`` (API.hs:277-285), consumed by the translation of the
  ledger view across the Alonzo/Babbage boundary.

The inner records are cardano-ledger codecs read at the Shelley protocol
version (``fromEraCBOR @ShelleyEra``; ``toPlainEncoding shelleyProtVer``).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING

from vibe.cardano.binary.decoder import decode_full, decode_map, decode_rec_d
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
    Version,
)
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, Nonce
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.network.block import ORIGIN, Origin, WithOrigin

if TYPE_CHECKING:
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.base_types import UnitInterval
    from vibe.cardano.ledger.core.keys import GenDelegs
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.ledger.eras.shelley.api.validation import ChainChecksPParams


__all__ = [
    "ChainDepState",
    "PrtclState",
    "SERIALISATION_FORMAT_VERSION1",
    "TPraosLedgerView",
    "TPraosState",
    "TicknState",
    "decode_tpraos_state",
    "decode_tpraos_state_cbor",
    "encode_tpraos_state",
    "encode_tpraos_state_into",
]

SERIALISATION_FORMAT_VERSION1 = 1
"""``serialisationFormatVersion1`` (TPraos.hs:271-273): version 0 (with rollback) is gone."""

_SHELLEY_VERSION = Version(2)  # shelleyProtVer / fromEraCBOR @ShelleyEra
_KEY_HASH_SIZE = 28
_HASH_SIZE = 32


@dataclass(frozen=True, slots=True)
class PrtclState:
    """The PRTCL rule's state: opcert counters, evolving and candidate nonce.

    Haskell: ``data PrtclState = PrtclState !(Map (KeyHash BlockIssuer) Word64)
    !Nonce !Nonce`` (Rules/Prtcl.hs); CBOR ``[counters, evolving, candidate]``.
    """

    prtcl_ocert_counters: Mapping[KeyHash, int]
    prtcl_evolving_nonce: Nonce
    prtcl_candidate_nonce: Nonce


@dataclass(frozen=True, slots=True)
class TicknState:
    """The TICKN rule's state.

    Haskell: ``TicknState { ticknStateEpochNonce, ticknStatePrevHashNonce }``
    (Rules/Tickn.hs:31-35); CBOR ``[epoch nonce, previous hash nonce]``.
    """

    tickn_state_epoch_nonce: Nonce
    tickn_state_prev_hash_nonce: Nonce


@dataclass(frozen=True, slots=True)
class ChainDepState:
    """The ledger's TPraos chain-dependent state.

    Haskell: ``Cardano.Protocol.TPraos.API.ChainDepState { csProtocol, csTickn,
    csLabNonce }`` (API.hs:441-447); CBOR a list of 3.
    """

    cs_protocol: PrtclState
    cs_tickn: TicknState
    cs_lab_nonce: Nonce


@dataclass(frozen=True, slots=True)
class TPraosState:
    """``ChainDepState (TPraos c)``: the last slot and the ledger's ``ChainDepState``.

    Haskell: ``TPraosState { tpraosStateLastSlot, tpraosStateChainDepState }``
    (TPraos.hs:263-267).
    """

    tpraos_state_last_slot: WithOrigin[int]
    tpraos_state_chain_dep_state: ChainDepState


@dataclass(frozen=True, slots=True)
class TPraosLedgerView:
    """``LedgerView (TPraos c)``: what TPraos reads from the ledger.

    Haskell: ``TPraosLedgerView { tplvD, tplvExtraEntropy, tplvPoolDistr,
    tplvGenDelegs, tplvChainChecks }`` (API.hs:277-285).
    """

    tplv_d: UnitInterval
    tplv_extra_entropy: Nonce
    tplv_pool_distr: PoolDistr
    tplv_gen_delegs: GenDelegs
    tplv_chain_checks: ChainChecksPParams


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


def _enc_nonce(e: Encoder, n: Nonce) -> None:
    n.enc_cbor(e)


def encode_tpraos_state_into(e: Encoder, st: TPraosState) -> None:
    """``encode`` of ``TPraosState`` (TPraos.hs:282-288) into ``e``.

    ``encodeVersion 1 [encodeListLen 2, encodeWithOrigin toCBOR slot, toCBOR cds]``.
    ``encodeWithOrigin`` is cardano-binary's ``encodeMaybe`` (``[]`` or
    ``[slot]``, Util/CBOR.hs:344-345). The counter map is ``encCBOR`` of a
    ``Map`` at the Shelley version: ascending keys, definite up to 23 entries
    and indefinite above (``encodeMap``).
    """
    from vibe.cardano.binary.encoder import encode_map

    e.encode_list_len(2)  # encodeVersion
    e.encode_word(SERIALISATION_FORMAT_VERSION1)
    e.encode_list_len(2)
    slot = st.tpraos_state_last_slot
    if isinstance(slot, Origin):
        e.encode_list_len(0)
    else:
        e.encode_list_len(1)
        e.encode_word64(slot)
    cds = st.tpraos_state_chain_dep_state
    e.encode_list_len(3)
    p = cds.cs_protocol
    e.encode_list_len(3)
    for kh in p.prtcl_ocert_counters:
        if len(kh) != _KEY_HASH_SIZE:
            raise ValueError(f"opcert counter key of {len(kh)} bytes, expected 28")
    encode_map(
        e,
        lambda e, k: e.encode_bytes(bytes(k)),
        lambda e, v: e.encode_word64(v),
        p.prtcl_ocert_counters,
    )
    _enc_nonce(e, p.prtcl_evolving_nonce)
    _enc_nonce(e, p.prtcl_candidate_nonce)
    e.encode_list_len(2)
    _enc_nonce(e, cds.cs_tickn.tickn_state_epoch_nonce)
    _enc_nonce(e, cds.cs_tickn.tickn_state_prev_hash_nonce)
    _enc_nonce(e, cds.cs_lab_nonce)


def encode_tpraos_state(st: TPraosState) -> bytes:
    """``serialise`` of a ``TPraosState``; see :func:`encode_tpraos_state_into`."""
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(_SHELLEY_VERSION)
    encode_tpraos_state_into(e, st)
    return e.result()


# ---------------------------------------------------------------------------
# Decoding
# ---------------------------------------------------------------------------


def _dec_nonce(d: Decoder) -> Nonce:
    """``DecCBOR Nonce`` at the Shelley version (BaseTypes.hs:580-596): ``[0]`` or ``[1, hash]``."""
    from vibe.cardano.binary.decoder import decode_record_sum

    def body(d: Decoder, tag: int) -> tuple[int, Nonce]:
        if tag == 0:
            return 1, NEUTRAL_NONCE
        if tag == 1:
            return 2, Nonce(d.decode_fixed_sized(_HASH_SIZE))  # type: ignore[attr-defined]
        raise DecoderErrorUnknownTag("Nonce", tag)

    return decode_record_sum(d, "Nonce", body)


def _dec_prtcl_state(d: Decoder) -> PrtclState:
    """``DecCBOR PrtclState``: ``RecD PrtclState <! From <! From <! From``."""

    def body(d: Decoder) -> PrtclState:
        counters = decode_map(
            d,
            lambda d: KeyHash(d.decode_fixed_sized(_KEY_HASH_SIZE)),  # type: ignore[attr-defined]
            lambda d: d.decode_word64(),
        )
        return PrtclState(MappingProxyType(counters), _dec_nonce(d), _dec_nonce(d))

    return decode_rec_d(d, 3, body)


def _dec_tickn_state(d: Decoder) -> TicknState:
    """``DecCBOR TicknState``: ``RecD TicknState <! From <! From`` (Tickn.hs:40-42)."""
    return decode_rec_d(d, 2, lambda d: TicknState(_dec_nonce(d), _dec_nonce(d)))


def _dec_chain_dep_state(d: Decoder) -> ChainDepState:
    """``DecCBOR ChainDepState``: ``RecD ChainDepState <! From <! From <! From`` (API.hs:479-481)."""
    return decode_rec_d(
        d,
        3,
        lambda d: ChainDepState(_dec_prtcl_state(d), _dec_tickn_state(d), _dec_nonce(d)),
    )


def decode_tpraos_state_cbor(d: Decoder) -> TPraosState:
    """Decode one ``TPraosState`` from ``d`` (for codecs that embed it: the HFC telescope).

    ``decodeVersion [(1, …)]``: a definite list of 2, the version as ``Word8``,
    only version 1 known (Util/Versioned.hs); ``enforceSize "TPraosState" 2``;
    ``decodeWithOrigin fromCBOR`` (cardano-binary ``decodeMaybe``: a list of
    0 or 1, else ``DecoderErrorUnknownTag "Maybe"``), the slot a ``Word64``;
    then the ledger's ``ChainDepState`` at the Shelley protocol version.

    Haskell: ``decode`` of ``instance Serialise TPraosState`` (TPraos.hs:290-296).
    """
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("Versioned", 2, n)
    version = d.decode_word8()
    if version != SERIALISATION_FORMAT_VERSION1:
        d.fail(f"UnknownVersion (VersionNumber {version})")
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("TPraosState", 2, n)
    m = d.decode_list_len()
    if m == 0:
        slot: WithOrigin[int] = ORIGIN
    elif m == 1:
        slot = d.decode_word64()
    else:
        raise DecoderErrorUnknownTag("Maybe", m)
    return TPraosState(slot, _dec_chain_dep_state(d))


def decode_tpraos_state(data: bytes) -> TPraosState:
    """``decodeFull`` of a ``TPraosState`` (trailing bytes are an error)."""
    return decode_full(_SHELLEY_VERSION, "TPraosState", decode_tpraos_state_cbor, data)
