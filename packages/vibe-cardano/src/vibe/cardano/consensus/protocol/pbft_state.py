"""The PBFT protocol state (Byron's ``ChainDepState``): the signature window and its codec.

vibe does not run PBFT (the Byron ledger and PBFT are DEFER-LOW, plan module
4.27). The state is typed here for one reason: the HFC translates it into the
first Shelley ``TPraosState`` (``translateChainDepStateByronToShelley``,
which reads only ``lastSignedSlot``), and the telescope of a Byron-era
protocol state must decode and re-encode as Haskell's does.

Haskell: ``Ouroboros.Consensus.Protocol.PBFT.State``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/PBFT/State.hs):
``PBftState { inWindow, counts }``, ``PBftSigner``, ``lastSignedSlot``,
``invert``/``uninvert`` and ``encodePBftState``/``decodePBftState``
(``encodeVersion 1`` around ``encode (invert st)``: a ``Map`` from the genesis
key hash to the list of slots it signed, with the ``serialise`` package's
``Map`` and list instances). CDDL:
vendor/ouroboros-consensus/ouroboros-consensus-cardano/cddl/disk/ledger/pbft.cddl.

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Decoder, DecoderErrorSizeMismatch, Version
from vibe.cardano.network.block import ORIGIN, WithOrigin

__all__ = [
    "PBftSigner",
    "PBftState",
    "SERIALIZATION_FORMAT_VERSION1",
    "decode_pbft_state",
    "decode_pbft_state_cbor",
    "empty_pbft_state",
    "encode_pbft_state",
    "last_signed_slot",
]

SERIALIZATION_FORMAT_VERSION1 = 1
"""``serializationFormatVersion1`` of ``PBftState``."""

_KEY_HASH_SIZE = 28  # Byron KeyHash = AbstractHash Blake2b_224 VerificationKey


@dataclass(frozen=True, slots=True, order=True)
class PBftSigner:
    """One signature in the window: the slot and the genesis key that signed it.

    Haskell: ``PBftSigner { pbftSignerSlotNo, pbftSignerGenesisKey }``.
    """

    pbft_signer_slot_no: int
    pbft_signer_genesis_key: bytes


@dataclass(frozen=True, slots=True)
class PBftState:
    """The signatures in the window, oldest first (``inWindow``).

    The ``counts`` map of Haskell's record is a cache of ``in_window`` and is
    not kept.

    Haskell: ``data PBftState c = PBftState { inWindow, counts }``.
    """

    in_window: tuple[PBftSigner, ...]


def empty_pbft_state() -> PBftState:
    """``empty``: no signatures (the state at genesis)."""
    return PBftState(())


def last_signed_slot(st: PBftState) -> WithOrigin[int]:
    """``lastSignedSlot``: the slot of the newest signature, ``Origin`` if there is none."""
    if not st.in_window:
        return ORIGIN
    return st.in_window[-1].pbft_signer_slot_no


def _invert(st: PBftState) -> dict[bytes, list[int]]:
    """``invert``: each key's slots, newest first (``Map.insertWith (<>) key [slot]``)."""
    out: dict[bytes, list[int]] = {}
    for s in st.in_window:
        out.setdefault(s.pbft_signer_genesis_key, []).insert(0, s.pbft_signer_slot_no)
    return out


def _uninvert(m: list[tuple[bytes, list[int]]]) -> PBftState:
    """``uninvert``: ``fromList . sortOn pbftSignerSlotNo . concatMap …  . Map.toList`` (stable)."""
    signers = [PBftSigner(slot, key) for key, slots in m for slot in slots]
    signers.sort(key=lambda s: s.pbft_signer_slot_no)
    return PBftState(tuple(signers))


def encode_pbft_state(st: PBftState) -> bytes:
    """``encodePBftState``: ``encodeVersion 1 (encode (invert st))``.

    ``serialise``'s ``Map`` is ``encodeMapSkel``: a definite map in ascending
    key order; each value is a list, which ``serialise`` writes with an
    indefinite length; a key hash is a 28-byte string and a slot a ``Word64``.
    """
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(Version(2))
    e.encode_list_len(2)
    e.encode_word(SERIALIZATION_FORMAT_VERSION1)
    inv = _invert(st)
    e.encode_map_len(len(inv))
    for key in sorted(inv):
        e.encode_bytes(key)
        e.encode_list_len_indef()
        for slot in inv[key]:
            e.encode_word64(slot)
        e.encode_break()
    return e.result()


def decode_pbft_state_cbor(d: Decoder) -> PBftState:
    """``decodePBftState``: ``decodeVersion [(1, uninvert <$> decode)]``.

    ``serialise``'s ``Map`` decoder (``decodeMapSkel``) reads a definite map
    and builds it with ``Map.fromList`` (a repeated key: the last entry wins);
    each list is definite or indefinite (``defaultDecodeList``).
    """
    n = d.decode_list_len()
    if n != 2:
        raise DecoderErrorSizeMismatch("Versioned", 2, n)
    version = d.decode_word8()
    if version != SERIALIZATION_FORMAT_VERSION1:
        d.fail(f"UnknownVersion (VersionNumber {version})")
    entries: dict[bytes, list[int]] = {}
    for _ in range(d.decode_map_len()):
        key = d.decode_bytes()
        if len(key) != _KEY_HASH_SIZE:
            d.fail(f"AbstractHash: expected 28 bytes, got {len(key)}")
        m = d.decode_list_len_or_indef()  # type: ignore[attr-defined]
        slots: list[int] = []
        if m is None:
            while not d.decode_break_or():  # type: ignore[attr-defined]
                slots.append(d.decode_word64())
        else:
            slots = [d.decode_word64() for _ in range(m)]
        entries[key] = slots
    return _uninvert(sorted(entries.items()))


def decode_pbft_state(data: bytes) -> PBftState:
    """``decodeFull`` of a ``PBftState``."""
    return decode_full(Version(2), "PBftState", decode_pbft_state_cbor, data)
