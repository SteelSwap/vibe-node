"""Disk codecs of the Cardano hard fork block: the ``HardForkState`` telescopes and the ``AnnTip``.

Haskell: the ``EncodeDisk``/``DecodeDisk`` instances of ``HardForkBlock xs``
for ``LedgerState`` and ``HardForkChainDepState``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Serialisation/SerialiseDisk.hs:111-160):
``encodeTelescope``/``decodeTelescope`` with each era's own ``encodeDisk``.
For ``CardanoEras`` the per-era instances are:

* Byron: ``encodeByronLedgerState`` and ``encodePBftState``
  (ouroboros-consensus-cardano src/byron/Ouroboros/Consensus/Byron/Node/Serialisation.hs).
  The Byron ledger is DEFER-LOW in vibe (m7.4.27), so a current Byron ledger
  state is kept as one undecoded term and written back unchanged; the PBFT
  state is typed (:class:`~vibe.cardano.consensus.protocol.pbft_state.PBftState`,
  m7.3.15), because the HFC translates it into Shelley's;
* Shelley-based: ``encodeShelleyLedgerState`` (Shelley/Ledger/Ledger.hs:836-868,
  :class:`~vibe.cardano.consensus.shelley.ledger.ShelleyLedgerState`) and
  ``encode`` of the protocol state (Shelley/Node/Serialisation.hs:100-114):
  ``PraosState`` for Babbage and Conway (m7.3.3's codec), ``TPraosState``
  for Shelley..Alonzo (:mod:`vibe.cardano.consensus.protocol.tpraos_state`,
  m7.3.15; TPraos validation stays DEFER-LOW, m7.3.18).

Past eras carry only their bounds, so only a *current* Byron ledger state is
held undecoded. These are what the LedgerDB snapshot ``state`` file and the
``ExtLedgerState`` disk codec (plan module 3.14) put around the per-era states.

The ``AnnTip`` of the hard fork block is an ``NS`` of the era's own ``AnnTip``
(SerialiseDisk.hs:100-120: ``encodeNS`` after ``distribAnnTip``,
``undistribAnnTip`` after ``decodeNS``); each Shelley-based era writes
``encodeShelleyAnnTip`` = ``defaultEncodeAnnTip toCBOR``. Byron's 4-field
``TipInfoIsEBB`` codec is DEFER-LOW (m7.4.27).

Created by plan module 3.12 (m7.3.12-hfc-telescope); the ``AnnTip`` codec by
3.8a (m7.3.8a-header-validation).
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.block import (
    OneEraTipInfo,
    distrib_ann_tip,
    undistrib_ann_tip,
)
from vibe.cardano.consensus.hardfork.combinator.state import (
    HardForkChainDepState,
    HardForkLedgerState,
    decode_telescope_from,
    encode_telescope_into,
)
from vibe.cardano.consensus.header_validation import AnnTip, encode_ann_tip, read_ann_tip
from vibe.cardano.consensus.protocol.pbft_state import (
    PBftState,
    decode_pbft_state_cbor,
    encode_pbft_state,
)
from vibe.cardano.consensus.protocol.praos import (
    PraosState,
    decode_praos_state_cbor,
    encode_praos_state,
)
from vibe.cardano.consensus.protocol.tpraos_state import (
    TPraosState,
    decode_tpraos_state_cbor,
    encode_tpraos_state,
)
from vibe.cardano.consensus.shelley.ledger import (
    ShelleyLedgerState,
    decode_shelley_ledger_state_from,
    encode_shelley_ledger_state_into,
)
from vibe.cardano.ledger.core.state_codec import UndecodedTerm
from vibe.cardano.serialization.ns import decode_ns, encode_ns

__all__ = [
    "BYRON_OWNER",
    "decode_disk_ann_tip",
    "decode_disk_ann_tip_from",
    "decode_disk_chain_dep_state",
    "decode_disk_chain_dep_state_from",
    "decode_disk_ledger_state",
    "decode_disk_ledger_state_from",
    "encode_disk_ann_tip",
    "encode_disk_chain_dep_state",
    "encode_disk_chain_dep_state_into",
    "encode_disk_ledger_state",
    "encode_disk_ledger_state_into",
]

BYRON_OWNER = "m7.4.27-byron-ledger-pbft"
"""Owner of the Byron ledger state codec (DEFER-LOW)."""

_PRAOS_ERAS = frozenset({CardanoEra.BABBAGE, CardanoEra.CONWAY})
_DISK_VERSION = Version(2)


def _undecoded(d: Decoder, owner: str) -> UndecodedTerm:
    _, raw = d.with_slice(lambda d: d.skip_term())  # type: ignore[attr-defined]
    return UndecodedTerm(owner, bytes(raw))


# ---------------------------------------------------------------------------
# Ledger state
# ---------------------------------------------------------------------------


def _enc_ledger(buf: bytearray, era: CardanoEra, st: Any) -> None:
    if era == CardanoEra.BYRON:
        if not isinstance(st, UndecodedTerm):
            raise TypeError(f"a Byron ledger state is an UndecodedTerm, got {type(st).__name__}")
        buf += st.raw
        return
    if not isinstance(st, ShelleyLedgerState):
        raise TypeError(
            f"a {era.name} ledger state is a ShelleyLedgerState, got {type(st).__name__}"
        )
    encode_shelley_ledger_state_into(buf, era, st)


def encode_disk_ledger_state_into(buf: bytearray, st: HardForkLedgerState) -> None:
    """``encodeDisk`` of the Cardano ``LedgerState`` telescope into ``buf``."""
    encode_telescope_into(buf, _enc_ledger, st)


def encode_disk_ledger_state(st: HardForkLedgerState) -> bytes:
    """``encodeDisk`` of the Cardano ``LedgerState`` (SerialiseDisk.hs:139-147)."""
    buf = bytearray()
    encode_disk_ledger_state_into(buf, st)
    return bytes(buf)


def decode_disk_ledger_state_from(d: Decoder, store: Any = None) -> HardForkLedgerState:
    """``decodeDisk`` of the Cardano ``LedgerState`` from an open decoder.

    ``store``: stream the current era's large ``NewEpochState`` maps into this
    ``StateStore`` (decision A3; ``ledger_state_codec.dec_new_epoch_state``).
    """

    def current(d: Decoder, era: CardanoEra) -> Any:
        if era == CardanoEra.BYRON:
            return _undecoded(d, BYRON_OWNER)
        return decode_shelley_ledger_state_from(d, era, store)

    return decode_telescope_from(d, current)


def decode_disk_ledger_state(data: bytes, store: Any = None) -> HardForkLedgerState:
    """``decodeDisk`` of the Cardano ``LedgerState`` over all of ``data`` (SerialiseDisk.hs:149-160)."""
    return decode_full(
        _DISK_VERSION,
        "HardForkLedgerState",
        lambda d: decode_disk_ledger_state_from(d, store),
        data,
    )


# ---------------------------------------------------------------------------
# ChainDepState
# ---------------------------------------------------------------------------


def _enc_chain_dep(buf: bytearray, era: CardanoEra, st: Any) -> None:
    if era in _PRAOS_ERAS:
        if not isinstance(st, PraosState):
            raise TypeError(f"a {era.name} ChainDepState is a PraosState, got {type(st).__name__}")
        buf += encode_praos_state(st)
        return
    if era == CardanoEra.BYRON:
        if not isinstance(st, PBftState):
            raise TypeError(f"a Byron ChainDepState is a PBftState, got {type(st).__name__}")
        buf += encode_pbft_state(st)
        return
    if not isinstance(st, TPraosState):
        raise TypeError(f"a {era.name} ChainDepState is a TPraosState, got {type(st).__name__}")
    buf += encode_tpraos_state(st)


def encode_disk_chain_dep_state_into(buf: bytearray, st: HardForkChainDepState) -> None:
    """``encodeDisk`` of ``HardForkChainDepState`` into ``buf``."""
    encode_telescope_into(buf, _enc_chain_dep, st)


def encode_disk_chain_dep_state(st: HardForkChainDepState) -> bytes:
    """``encodeDisk`` of ``HardForkChainDepState`` (SerialiseDisk.hs:111-123)."""
    buf = bytearray()
    encode_disk_chain_dep_state_into(buf, st)
    return bytes(buf)


def decode_disk_chain_dep_state_from(d: Decoder) -> HardForkChainDepState:
    """``decodeDisk`` of ``HardForkChainDepState`` from an open decoder.

    Babbage and Conway: ``decode`` of ``PraosState`` (``decodeVersion [(0, …)]``,
    m7.3.3); Shelley..Alonzo: ``TPraosState`` (``decodeVersion [(1, …)]``);
    Byron: ``decodePBftState`` (``decodeVersion [(1, …)]``).
    """

    def current(d: Decoder, era: CardanoEra) -> Any:
        if era in _PRAOS_ERAS:
            return decode_praos_state_cbor(d)
        if era == CardanoEra.BYRON:
            return decode_pbft_state_cbor(d)
        return decode_tpraos_state_cbor(d)

    return decode_telescope_from(d, current)


def decode_disk_chain_dep_state(data: bytes) -> HardForkChainDepState:
    """``decodeDisk`` of ``HardForkChainDepState`` over all of ``data`` (SerialiseDisk.hs:125-131)."""
    return decode_full(
        _DISK_VERSION, "HardForkChainDepState", decode_disk_chain_dep_state_from, data
    )


# ---------------------------------------------------------------------------
# AnnTip
# ---------------------------------------------------------------------------


def _shelley_based(era_index: int) -> CardanoEra:
    """The era at ``era_index`` if it has the default ``AnnTip`` codec (Shelley..Conway)."""
    era = era_of_index(era_index)
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("AnnTip (TipInfoIsEBB)")
    return era


def encode_disk_ann_tip(tip: AnnTip[OneEraTipInfo]) -> bytes:
    """``encodeDisk`` of ``AnnTip (HardForkBlock xs)``: ``encodeNS`` of the era's
    ``encodeShelleyAnnTip`` after ``distribAnnTip`` (SerialiseDisk.hs:100-109).
    """
    era_index, era_tip = distrib_ann_tip(tip)
    _shelley_based(era_index)
    return encode_ns(era_index, encode_ann_tip(era_tip))


def decode_disk_ann_tip_from(d: Decoder) -> AnnTip[OneEraTipInfo]:
    """``decodeDisk`` of ``AnnTip (HardForkBlock xs)`` from an open decoder:
    ``undistribAnnTip`` of ``decodeNS`` (SerialiseDisk.hs:111-120).
    """

    def era_tip(era_index: int, d: Decoder) -> AnnTip[bytes]:
        _shelley_based(era_index)
        return read_ann_tip(d)

    era_index, tip = decode_ns(d, era_tip)
    return undistrib_ann_tip(era_index, tip)


def decode_disk_ann_tip(data: bytes) -> AnnTip[OneEraTipInfo]:
    """:func:`decode_disk_ann_tip_from` over all of ``data`` (SerialiseDisk.hs:111-120)."""
    return decode_full(_DISK_VERSION, "AnnTip", decode_disk_ann_tip_from, data)
