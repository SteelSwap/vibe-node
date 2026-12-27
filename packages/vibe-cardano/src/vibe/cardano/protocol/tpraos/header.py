"""TPraos block headers (Shelley, Allegra, Mary, Alonzo): ``Cardano.Protocol.TPraos.BlockHeader``.

The header is memoized like the Praos one (``vibe.cardano.protocol.praos.header``):
its hash and size are over the bytes it was decoded from, while the KES
signature is checked against the *re-encoded* body
(``getSignableRepresentation``).

What differs from Praos:

* the body is one flat 15-element list: nine fields, then the four
  operational-certificate fields and the two protocol-version fields written
  inline as CBOR groups (``encCBORGroup``/``decCBORGroup``), not as nested lists;
* it carries two certified VRF outputs: ``bheaderEta`` (the nonce
  contribution) and ``bheaderL`` (the leader value), each proved over its own
  seed (:func:`mk_seed` with :data:`SEED_ETA` or :data:`SEED_L`);
* both the body and the header are ``decodeRecordNamed`` records at every
  decoder version: a definite list must have exactly 15 (2) items, checked
  after the fields are read, and an indefinite list is accepted when a break
  follows the last field. There is no ``RecD`` path and no version-12 switch,
  which is what the ledger oracle answers at decoder versions 2 to 6
  (``tests/protocol/golden/tpraos_header.oracle.jsonl``).

The consensus codecs decode each era's headers at its ``eraProtVerLow``
(Shelley 2, Allegra 3, Mary 4, Alonzo 5); the fields' own decoders
(``CertifiedVRF``, byte strings) take their version gates from it.

Haskell counterpart (11.2.4 pins, ``B`` =
vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs):
``PrevHash`` (B:126-142), ``BHBody`` (B:144-225), ``BHeaderRaw`` (B:227-248),
``BHeader`` (B:250-280), ``bhHash`` (B:282-284), ``hashHeaderToNonce`` and
``prevHashToNonce`` (B:286-298), ``issuerIDfromBHBody`` (B:300-303),
``bhbody`` (B:305-309), ``seedEta``, ``seedL`` and ``mkSeed`` (B:408-435),
``bnonce`` (B:467-469). ``OCert`` is the one of
vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/OCert.hs,
ported in :mod:`vibe.cardano.protocol.praos.header`. The leader-value check
(``checkLeaderNatValue``, B:377-406) is
:func:`vibe.cardano.consensus.protocol.leader.check_leader_nat_value`; TPraos
header validation (the nonce and leader VRF checks, the overlay schedule) is
module m7.3.18.

This is not a planned contract module (rework plan §2.2 lists only the Praos
header), but it keeps the contract import rule all the same: at import time
it imports only the standard library and contract modules, and the binary
decoder, encoder and coders where they are used. The Praos header contract
imports :func:`decode_prev_hash` and :func:`encode_prev_hash` from here
lazily, inside its codec functions.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import (
    ED25519_VKEY_TYPE,
    PRAOS_VRF_VKEY_TYPE,
    SUM6_KES_SIG_TYPE,
    Decoder,
    Version,
)
from vibe.cardano.binary.memo_bytes import MemoBytes, SafeHash
from vibe.cardano.core_types import KeyHash
from vibe.cardano.crypto.vrf import VRF_PK_SIZE, CertifiedVRF
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    Nonce,
    ProtVer,
    mk_nonce_from_number,
    mk_nonce_from_output_vrf,
)
from vibe.cardano.ledger.core.keys import VKey, hash_key
from vibe.cardano.protocol.praos.header import HASH_SIZE, KES_SIG_SIZE, OCert

__all__ = [
    "BHBODY_SIZE",
    "SEED_ETA",
    "SEED_L",
    "BHBody",
    "BHeader",
    "BHeaderRaw",
    "bh_hash",
    "bhbody",
    "bnonce",
    "decode_bheader",
    "decode_bheader_raw",
    "decode_bhbody",
    "decode_prev_hash",
    "encode_prev_hash",
    "hash_header_to_nonce",
    "header_size",
    "issuer_id_from_bhbody",
    "mk_bheader",
    "mk_seed",
    "prev_hash_to_nonce",
    "signable_representation",
]

_VKEY_SIZE = 32  # sizeVerKeyDSIGN Ed25519DSIGN

BHBODY_SIZE = 9 + OCert.list_len() + 2
"""``bhBodySize``: ``9 + listLen ocert + listLen protver`` = 15 (B:181, 225)."""


# ---------------------------------------------------------------------------
# PrevHash (B:126-142)
# ---------------------------------------------------------------------------


def decode_prev_hash(d: Decoder) -> bytes | None:
    """``DecCBOR PrevHash``: CBOR null is ``GenesisHash`` (``None``), else a ``HashHeader``.

    Haskell: B:136-142; ``HashHeader`` is a Blake2b-256 hash, ``decCBOR`` of
    which reads a byte string and checks its 32 bytes (DecCBOR.hs:555-561).
    The Praos header body uses the same type.
    """
    from vibe.cardano.binary.decoder import decode_null_maybe

    return decode_null_maybe(d, lambda d: d.decode_fixed_sized(HASH_SIZE))


def encode_prev_hash(e: Any, prev: bytes | None) -> None:
    """``EncCBOR PrevHash``: ``encodeNull`` for ``GenesisHash``, else the hash (B:132-134)."""
    if prev is None:
        e.encode_null()
    else:
        e.encode_bytes(prev)


def hash_header_to_nonce(h: bytes) -> Nonce:
    """``hashHeaderToNonce (HashHeader h) = Nonce (castHash h)`` (B:286-288)."""
    return Nonce(bytes(h))


def prev_hash_to_nonce(prev: bytes | None) -> Nonce:
    """``prevHashToNonce``: ``NeutralNonce`` for ``GenesisHash``, else the hash (B:290-298)."""
    return NEUTRAL_NONCE if prev is None else hash_header_to_nonce(prev)


# ---------------------------------------------------------------------------
# Header body (B:144-225)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BHBody:
    """The signed part of a TPraos header.

    Haskell: ``data BHBody c`` (B:144-167); codec B:179-225.

    Attributes:
        block_no: ``bheaderBlockNo`` (``Word64``).
        slot_no: ``bheaderSlotNo`` (``Word64``).
        prev_hash: ``bheaderPrev``: ``None`` for ``GenesisHash``, else the
            32-byte previous header hash.
        issuer_vk: ``bheaderVk``: the block issuer's cold verification key.
        vrf_vk: ``bheaderVrfVk``: the 32-byte VRF verification key.
        eta: ``bheaderEta``: the certified VRF output for the block nonce.
        leader: ``bheaderL``: the certified VRF output for the leader value.
        body_size: ``bsize`` (``Word32``).
        body_hash: ``bhash``: Blake2b-256 of the block body.
        ocert: ``bheaderOCert``, written as four inline fields.
        prot_ver: ``bprotver``, written as two inline fields.
    """

    block_no: int
    slot_no: int
    prev_hash: bytes | None
    issuer_vk: VKey
    vrf_vk: bytes
    eta: CertifiedVRF
    leader: CertifiedVRF
    body_size: int
    body_hash: bytes
    ocert: OCert
    prot_ver: ProtVer

    def enc_cbor(self, e: Any) -> None:
        """Haskell: ``EncCBOR (BHBody c)`` (B:179-195)."""
        e.encode_list_len(BHBODY_SIZE)
        e.encode_word64(self.block_no)  # Serialise BlockNo = encodeWord64
        e.encode_word64(self.slot_no)  # Serialise SlotNo = encodeWord64
        encode_prev_hash(e, self.prev_hash)
        e.encode_bytes(self.issuer_vk)  # encodeFixedSized
        e.encode_bytes(self.vrf_vk)  # encodeFixedSized
        self.eta.enc_cbor(e)
        self.leader.enc_cbor(e)
        e.encode_word32(self.body_size)
        e.encode_bytes(self.body_hash)
        self.ocert.enc_cbor_group(e)  # encCBORGroup oc
        e.encode_word32(self.prot_ver.major)  # encCBORGroup pv: encCBOR Version
        e.encode_word32(self.prot_ver.minor)  # <> encCBOR Word32


def decode_bhbody(d: Decoder) -> BHBody:
    """Decode a TPraos header body.

    Haskell: ``DecCBOR (BHBody c)`` (B:197-225): ``decodeRecordNamed "BHBody"
    bhBodySize`` at every decoder version, so a definite list is matched
    against 15 *after* the fields are read (a short list fails on the item
    that follows it) and an indefinite list is accepted when the break follows
    the fifteenth field. The OCert and the protocol version are
    ``decCBORGroup``: their fields inline, with no list header of their own.
    """
    from vibe.cardano.binary.decoder import decode_record_named, decode_version

    def fields(d: Decoder) -> BHBody:
        block_no = d.decode_word64()
        slot_no = d.decode_word64()
        prev_hash = decode_prev_hash(d)
        issuer_vk = VKey(d.decode_fixed_sized(_VKEY_SIZE, ED25519_VKEY_TYPE))  # DecCBOR VKey
        vrf_vk = d.decode_fixed_sized(VRF_PK_SIZE, PRAOS_VRF_VKEY_TYPE)  # decodeFixedSized
        eta = CertifiedVRF.decode(d)
        leader = CertifiedVRF.decode(d)
        body_size = d.decode_word32()
        body_hash = d.decode_fixed_sized(HASH_SIZE)
        ocert = OCert.dec_cbor_group(d)
        # decCBORGroup ProtVer = ProtVer <$> decCBOR @Version <*> decCBOR @Word32
        # (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:244-245).
        major = decode_version(d)
        minor = d.decode_word32()
        return BHBody(
            block_no,
            slot_no,
            prev_hash,
            issuer_vk,
            vrf_vk,
            eta,
            leader,
            body_size,
            body_hash,
            ocert,
            ProtVer(int(major), minor),
        )

    return decode_record_named(d, "BHBody", lambda _: BHBODY_SIZE, fields)


def signable_representation(bhb: BHBody) -> bytes:
    """The bytes the KES key signs: the body re-serialised at its ``pvMajor``.

    A canonical re-encoding, never the received bytes.

    Haskell: ``getSignableRepresentation bh = serialize' (pvMajor (bprotver bh)) bh``
    (B:174-175).
    """
    from vibe.cardano.binary.encoder import serialize

    return serialize(Version(bhb.prot_ver.major), bhb)


def issuer_id_from_bhbody(bhb: BHBody) -> KeyHash:
    """The issuer's key hash: ``hashKey . bheaderVk`` (B:300-303)."""
    return hash_key(bhb.issuer_vk)


def bnonce(bhb: BHBody) -> Nonce:
    """The block's nonce contribution: ``mkNonceFromOutputVRF . certifiedOutput . bheaderEta``.

    Haskell: ``bnonce`` (B:467-469). Not Praos's ``"N"``-prefixed double hash.
    """
    return mk_nonce_from_output_vrf(bhb.eta.output)


# ---------------------------------------------------------------------------
# VRF seeds (B:408-435)
# ---------------------------------------------------------------------------

SEED_ETA: Nonce = mk_nonce_from_number(0)
"""``seedEta = mkNonceFromNumber 0``: the universal constant of the nonce VRF (B:408-409)."""

SEED_L: Nonce = mk_nonce_from_number(1)
"""``seedL = mkNonceFromNumber 1``: the universal constant of the leader VRF (B:411-412)."""


def mk_seed(uc_nonce: Nonce, slot: int, epoch_nonce: Nonce) -> bytes:
    """The 32-byte VRF input (``Seed``) of a slot.

    Blake2b-256 of ``word64BE slot`` followed by the epoch nonce's 32 bytes
    (nothing for ``NeutralNonce``), XORed with the universal constant
    ``uc_nonce`` (unchanged for ``NeutralNonce``). The ``Seed``'s
    ``SignableRepresentation`` is these bytes.

    Haskell: ``mkSeed`` (B:414-435).
    """
    if not 0 <= slot < 2**64:
        raise ValueError(f"{slot} is not a SlotNo")
    eta = epoch_nonce.hash if epoch_nonce.hash is not None else b""
    seed = hashlib.blake2b(slot.to_bytes(8, "big") + eta, digest_size=32).digest()
    if uc_nonce.hash is None:
        return seed
    return bytes(a ^ b for a, b in zip(seed, uc_nonce.hash, strict=True))


# ---------------------------------------------------------------------------
# Header (B:227-280)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BHeaderRaw:
    """Haskell: ``data BHeaderRaw c = BHeaderRaw {bhrBody, bhrSignature}`` (B:227-231).

    Codec B:235-245: ``[body, sig]``, ``sig`` with ``decodeFixedSized``
    (448 bytes for Sum6KES).
    """

    body: BHBody
    sig: bytes

    def enc_cbor(self, e: Any) -> None:
        """``encodeListLen 2 <> encCBOR bhrBody <> encodeFixedSized bhrSignature`` (B:235-240)."""
        e.encode_list_len(2)
        self.body.enc_cbor(e)
        e.encode_bytes(self.sig)


def decode_bheader_raw(d: Decoder) -> BHeaderRaw:
    """``decodeRecordNamed "BHeaderRaw" (const 2) (BHeaderRaw <$> decCBOR <*> decodeFixedSized)``.

    Haskell: B:242-245, at every decoder version.
    """
    from vibe.cardano.binary.decoder import decode_record_named

    def fields(d: Decoder) -> BHeaderRaw:
        body = decode_bhbody(d)
        # DecCBOR (SignedKES k a) = decodeFixedSized (DecCBOR.hs:567-573).
        return BHeaderRaw(body, d.decode_fixed_sized(KES_SIG_SIZE, SUM6_KES_SIG_TYPE))

    return decode_record_named(d, "BHeaderRaw", lambda _: 2, fields)


@dataclass(frozen=True, slots=True)
class BHeader:
    """A memoized TPraos header.

    Haskell: ``newtype BHeader c = BHeaderConstr (MemoBytes (BHeaderRaw c))``
    (B:250-252); ``pattern BHeader`` builds it with
    ``mkMemoized (pvMajor (bprotver body))`` (B:269-278). Equality compares
    the memoized bytes and the value (``MemoBytes``'s ``Eq``).
    """

    memo: MemoBytes[BHeaderRaw]

    @property
    def body(self) -> BHBody:
        """The header body (``bhbody``, B:305-309)."""
        return self.memo.raw_type.body

    @property
    def sig(self) -> bytes:
        """The 448-byte KES signature of the body."""
        return self.memo.raw_type.sig

    def enc_cbor(self, e: Any) -> None:
        """``EncCBOR (BHeader c)`` via ``Plain.ToCBOR`` of the ``MemoBytes``: the original bytes."""
        self.memo.enc_cbor(e)


def mk_bheader(body: BHBody, sig: bytes) -> BHeader:
    """Build a header, serialising at the body's protocol major version.

    Used when vibe builds a header itself (tests), never for received bytes.

    Haskell: the ``BHeader`` pattern's builder (B:276-278).
    """
    from vibe.cardano.binary.memo_bytes import mk_memoized

    return BHeader(mk_memoized(Version(body.prot_ver.major), BHeaderRaw(body, sig)))


def bhbody(h: BHeader) -> BHBody:
    """Haskell: ``bhbody (BHeader b _) = b`` (B:305-309)."""
    return h.body


def header_size(h: BHeader) -> int:
    """The length of the header's original bytes (``originalBytesSize``, as in ``makeHeaderView``, B:474-483)."""
    return h.memo.original_bytes_size()


def bh_hash(h: BHeader) -> SafeHash:
    """Blake2b-256 of the header's original bytes.

    Haskell: ``bhHash = HashHeader . extractHash . hashAnnotated`` (B:282-284),
    with ``hashAnnotated = getMemoSafeHash`` (B:256-257).
    """
    return h.memo.safe_hash()


def decode_bheader(d: Decoder) -> BHeader:
    """Decode a header, memoizing the exact bytes it was decoded from.

    Haskell: the ``Mem`` deriving of ``DecCBOR (Annotator (BHeader c))``
    (B:264-267) over ``DecCBOR (BHeaderRaw c)`` (B:242-245).
    """
    from vibe.cardano.binary.memo_bytes import decode_memoized

    return BHeader(decode_memoized(d, decode_bheader_raw))
