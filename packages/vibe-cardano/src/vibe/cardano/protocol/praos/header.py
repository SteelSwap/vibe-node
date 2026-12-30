"""Praos block headers (Babbage and Conway): ``Cardano.Protocol.Praos.BlockHeader``.

The header is memoized: its hash and size are over the bytes it was decoded
from. The KES signature, by contrast, is checked against the *re-encoded*
``HeaderBody`` (``getSignableRepresentation``), exactly as Haskell does: a
header whose body was written non-canonically keeps its original bytes for
the hash, while its KES message is the canonical re-encoding.

Haskell counterparts (11.2.4 pins, ``H`` =
vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs,
``O`` = vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/OCert.hs).

``OCert`` here is the single operational-certificate type of vibe (module
m7.1.5): the header field, the opcert file payload
(``vibe.cardano.crypto.text_envelope``), the hot key and forging all use it.
``kes_period`` is ``O``'s ``kesPeriod``.

Decoding follows the decoder version, which the consensus codecs set to the
era's ``eraProtVerLow`` (Babbage 7, Conway 9): below version 12 the header
and its body are ``RecD`` records, whose length is checked when the list
header is read, so an indefinite-length header or body is rejected
("Excess terms in array"); from version 12 they are ``decodeRecordNamed``
records, which accept indefinite lists (H:207-251).

This is a contract module (it imports only the standard library and other
contracts at import time); the binary decoder, encoder and coders are
imported where they are used.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoding import (
    ED25519_SIG_TYPE,
    ED25519_VKEY_TYPE,
    PRAOS_VRF_VKEY_TYPE,
    SUM6_KES_SIG_TYPE,
    Decoder,
    Version,
)
from vibe.cardano.binary.memo_bytes import MemoBytes, SafeHash
from vibe.cardano.crypto.vrf import VRF_PK_SIZE, CertifiedVRF
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.keys import VKey

__haskell_api__ = "Cardano.Protocol.Praos.BlockHeader"

__all__ = [
    "HASH_SIZE",
    "KES_SIG_SIZE",
    "KES_VK_SIZE",
    "OCERT_SIGMA_SIZE",
    "Header",
    "HeaderBody",
    "HeaderRaw",
    "OCert",
    "decode_header",
    "decode_header_body",
    "decode_header_raw",
    "header_hash",
    "header_size",
    "kes_period",
    "mk_header",
    "ocert_signable",
    "signable_representation",
]

KES_VK_SIZE = 32
"""``sizeVerKeyKES (Sum6KES Ed25519DSIGN Blake2b_256)``: 32 bytes."""

KES_SIG_SIZE = 448
"""``sizeSigKES (Sum6KES Ed25519DSIGN Blake2b_256)``: 64 + 6 * 64 bytes."""

OCERT_SIGMA_SIZE = 64
"""``sizeSigDSIGN Ed25519DSIGN``: the cold key's signature of ``OCertSignable``."""

HASH_SIZE = 32
"""``sizeHash Blake2b_256``: the previous-header hash and the body hash."""

_VKEY_SIZE = 32  # sizeVerKeyDSIGN Ed25519DSIGN
_V12 = Version(12)


# ---------------------------------------------------------------------------
# Operational certificate (O)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OCert:
    """An operational certificate.

    Haskell: ``data OCert c = OCert {ocertVkHot, ocertN, ocertKESPeriod, ocertSigma}``
    (O:84-96). It is a CBOR *group* of four fields (O:108-128); as a value of its
    own (``EncCBOR``/``DecCBOR`` via ``CBORGroup``) it is a 4-element list,
    which is how it sits in a Praos header body (the ``DecCBOR (HeaderBody crypto)``
    instance and its ``decoder``, ``mapCoder unCBORGroup From`` and ``unCBORGroup <$>
    decCBOR``, H:207-221, 223-235) and in an opcert file.

    Attributes:
        vk_hot: ``ocertVkHot``: the 32-byte KES verification key.
        n: ``ocertN``: the issue counter (``Word64``).
        kes_period: ``ocertKESPeriod``: the start KES period (``KESPeriod``, a ``Word``).
        sigma: ``ocertSigma``: the cold key's 64-byte signature of ``OCertSignable``.
    """

    vk_hot: bytes
    n: int
    kes_period: int
    sigma: bytes

    @classmethod
    def list_len(cls) -> int:
        """Haskell: ``listLen _ = 4`` (O:110-112)."""
        return 4

    def enc_cbor_group(self, e: Any) -> None:
        """Haskell: ``encodeOCertFields`` (O:114-119)."""
        e.encode_bytes(self.vk_hot)  # encodeFixedSized
        e.encode_word64(self.n)  # encCBOR @Word64
        e.encode_word(self.kes_period)  # encCBOR @KESPeriod = @Word
        e.encode_bytes(self.sigma)  # encodeFixedSized

    @classmethod
    def dec_cbor_group(cls, d: Decoder) -> OCert:
        """Haskell: ``decodeOCertFields`` (O:121-127).

        ``vk_hot`` and ``sigma`` are ``decodeFixedSized`` (32 and 64 bytes),
        ``n`` is ``decCBOR @Word64`` and the period ``KESPeriod <$> decCBOR @Word``.
        """
        vk_hot = d.decode_fixed_sized(KES_VK_SIZE)
        n = d.decode_word64()
        period = d.decode_word()
        sigma = d.decode_fixed_sized(OCERT_SIGMA_SIZE, ED25519_SIG_TYPE)
        return cls(vk_hot=vk_hot, n=n, kes_period=period, sigma=sigma)

    def enc_cbor(self, e: Any) -> None:
        """``EncCBOR`` via ``CBORGroup``: ``encodeListLen 4 <> encodeOCertFields``."""
        e.encode_list_len(4)
        self.enc_cbor_group(e)

    @classmethod
    def decode(cls, d: Decoder) -> OCert:
        """``DecCBOR`` via ``CBORGroup``: ``groupRecord`` (Group.hs:30-32).

        A definite list of length 4, or an indefinite list holding exactly the
        four fields and then a break.
        """
        from vibe.cardano.binary.group import group_record

        return group_record(d, cls)  # type: ignore[no-any-return]


def ocert_signable(vk_hot: bytes, n: int, kes_period: int) -> bytes:
    """The bytes the cold key signs: ``vk_hot || word64BE n || word64BE kes_period``.

    Raw bytes, not CBOR. Haskell: ``getSignableRepresentation (OCertSignable vk
    counter period)`` (O:138-151); ``ocertToSignable`` (O:153-156) takes the
    three fields of an ``OCert``.
    """
    return bytes(vk_hot) + n.to_bytes(8, "big") + kes_period.to_bytes(8, "big")


def kes_period(slot: int, slots_per_kes_period: int) -> int:
    """The KES period of a slot: ``slot // slots_per_kes_period``.

    ``slots_per_kes_period`` is the Shelley genesis ``slotsPerKESPeriod``; it
    has no default.

    Haskell: ``kesPeriod`` (O:129-134).

    Raises:
        ValueError: ``slots_per_kes_period`` is not positive (Haskell: ``error
            "kesPeriod: slots per KES period was set to zero"``; it is a
            ``Word64`` there), or ``slot`` is negative (a ``SlotNo`` is a ``Word64``).
    """
    if slots_per_kes_period <= 0:
        raise ValueError("kesPeriod: slots per KES period was set to zero")
    if slot < 0:
        raise ValueError(f"kesPeriod: negative slot {slot}")
    return slot // slots_per_kes_period


# ---------------------------------------------------------------------------
# Header body (H:90-122, 181-235)
# ---------------------------------------------------------------------------


def _decode_word64(d: Decoder) -> int:
    # DecCBOR BlockNo / SlotNo = fromPlainDecoder Serialise.decode = decodeWord64
    # (DecCBOR.hs:668-677).
    return d.decode_word64()


def _decode_word32(d: Decoder) -> int:
    return d.decode_word32()


def _decode_hash(d: Decoder) -> bytes:
    # DecCBOR (Hash Blake2b_256 a) = hashFromPackedBytes <$> decCBOR @PackedBytes:
    # decodeBytes, then a 32-byte length check (DecCBOR.hs:555-561).
    return d.decode_fixed_sized(HASH_SIZE)


def _decode_prev_hash(d: Decoder) -> bytes | None:
    # PrevHash is TPraos's type (TPraos/BlockHeader.hs:126-142), imported by
    # the Praos header as in Haskell.
    from vibe.cardano.protocol.tpraos.header import decode_prev_hash

    return decode_prev_hash(d)


def _decode_vkey(d: Decoder) -> VKey:
    # DecCBOR (VKey kd) = VerKeyDSIGN's decodeFixedSized (DecCBOR.hs:535-537).
    return VKey(d.decode_fixed_sized(_VKEY_SIZE, ED25519_VKEY_TYPE))


def _decode_vrf_vk(d: Decoder) -> bytes:
    return d.decode_fixed_sized(VRF_PK_SIZE, PRAOS_VRF_VKEY_TYPE)


def _decode_prot_ver(d: Decoder) -> ProtVer:
    # DecCBOR ProtVer via CBORGroup: groupRecord of
    # decCBORGroup = ProtVer <$> decCBOR @Version <*> decCBOR @Word32
    # (BaseTypes.hs:212-245; decodeVersion = decodeWord32 >>= mkVersion32).
    from vibe.cardano.binary.decoder import decode_record_named, decode_version

    def fields(d: Decoder) -> ProtVer:
        major = decode_version(d)
        minor = d.decode_word32()
        return ProtVer(int(major), minor)

    return decode_record_named(d, "CBORGroup", lambda _: 2, fields)


def _encode_prot_ver(e: Any, pv: ProtVer) -> None:
    # EncCBOR ProtVer via CBORGroup: [encodeVersion major, encCBOR @Word32 minor].
    e.encode_list_len(2)
    e.encode_word32(pv.major)
    e.encode_word32(pv.minor)


@dataclass(frozen=True, slots=True)
class HeaderBody:
    """The signed part of a Praos header.

    Haskell: ``data HeaderBody crypto`` (H:90-112); codec H:181-235 (a 10-element
    record: from version 12 ``decodeRecordNamed``, below it the ``RecD`` coder).

    Attributes:
        block_no: ``hbBlockNo`` (``Word64``).
        slot_no: ``hbSlotNo`` (``Word64``).
        prev_hash: ``hbPrev``: ``None`` for ``GenesisHash`` (CBOR null), else the
            32-byte previous header hash (``PrevHash``,
            vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:127-142).
        issuer_vk: ``hbVk``: the cold verification key.
        vrf_vk: ``hbVrfVk``: the 32-byte VRF verification key (``decodeFixedSized``).
        vrf_res: ``hbVrfRes``: the certified VRF output and proof.
        body_size: ``hbBodySize`` (``Word32``).
        body_hash: ``hbBodyHash``: Blake2b-256 of the block body.
        ocert: ``hbOCert``.
        prot_ver: ``hbProtVer``.
    """

    block_no: int
    slot_no: int
    prev_hash: bytes | None
    issuer_vk: VKey
    vrf_vk: bytes
    vrf_res: CertifiedVRF
    body_size: int
    body_hash: bytes
    ocert: OCert
    prot_ver: ProtVer

    def enc_cbor(self, e: Any) -> None:
        """Haskell: ``EncCBOR (HeaderBody crypto)`` (H:181-205)."""
        e.encode_list_len(10)
        e.encode_word64(self.block_no)  # Serialise BlockNo = encodeWord64
        e.encode_word64(self.slot_no)  # Serialise SlotNo = encodeWord64
        from vibe.cardano.protocol.tpraos.header import encode_prev_hash

        encode_prev_hash(e, self.prev_hash)
        e.encode_bytes(self.issuer_vk)  # encodeFixedSized
        e.encode_bytes(self.vrf_vk)  # encodeFixedSized
        self.vrf_res.enc_cbor(e)
        e.encode_word32(self.body_size)
        e.encode_bytes(self.body_hash)
        self.ocert.enc_cbor(e)  # CBORGroup
        _encode_prot_ver(e, self.prot_ver)


def decode_header_body(d: Decoder) -> HeaderBody:
    """Decode a header body at the decoder's version.

    Haskell: ``DecCBOR (HeaderBody crypto)`` (H:207-235): from version 12
    ``decodeRecordNamed "HeaderBody" (const 10)`` (definite or indefinite),
    below it ``decode (RecD HeaderBody <! From ... <! mapCoder unCBORGroup From
    <! From)``, whose length (10) is matched as soon as the list header is
    read: a definite list of another length is a size mismatch and an
    indefinite list fails with "Excess terms in array" before any field.
    """
    from vibe.cardano.binary.coders import D, From, RecD, decode
    from vibe.cardano.binary.decoder import decode_record_named

    if d.version >= _V12:

        def fields(d: Decoder) -> HeaderBody:
            return HeaderBody(
                _decode_word64(d),
                _decode_word64(d),
                _decode_prev_hash(d),
                _decode_vkey(d),
                _decode_vrf_vk(d),
                CertifiedVRF.decode(d),
                _decode_word32(d),
                _decode_hash(d),
                OCert.decode(d),
                _decode_prot_ver(d),
            )

        return decode_record_named(d, "HeaderBody", lambda _: 10, fields)
    coder = (
        RecD(HeaderBody)
        << From(_decode_word64)
        << From(_decode_word64)
        << From(_decode_prev_hash)
        << From(_decode_vkey)
        << D(_decode_vrf_vk)
        << From(CertifiedVRF.decode)
        << From(_decode_word32)
        << From(_decode_hash)
        << From(OCert.decode)  # mapCoder unCBORGroup From: the CBORGroup list
        << From(_decode_prot_ver)
    )
    return decode(d, coder)  # type: ignore[no-any-return]


def signable_representation(hb: HeaderBody) -> bytes:
    """The bytes the KES key signs: the header body re-serialised at ``pvMajor``.

    This is a canonical re-encoding, never the received bytes: Haskell's KES
    check (``doValidateKESSignature``) verifies the signature over it.

    Haskell: ``getSignableRepresentation hb = serialize' (pvMajor (hbProtVer hb)) hb``
    (H:118-122).
    """
    from vibe.cardano.binary.encoder import serialize

    return serialize(Version(hb.prot_ver.major), hb)


# ---------------------------------------------------------------------------
# Header (H:128-175, 237-258)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HeaderRaw:
    """Haskell: ``data HeaderRaw crypto = HeaderRaw {headerRawBody, headerRawSig}``
    (H:128-137); codec H:237-251 (``[body, sig]``, ``sig`` with
    ``decodeFixedSized``: 448 bytes for Sum6KES).
    """

    body: HeaderBody
    sig: bytes

    def enc_cbor(self, e: Any) -> None:
        """``encodeListLen 2 <> encCBOR body <> encodeFixedSized sig`` (H:237-239)."""
        e.encode_list_len(2)
        self.body.enc_cbor(e)
        e.encode_bytes(self.sig)


def _decode_kes_sig(d: Decoder) -> bytes:
    # DecCBOR (SignedKES k a) = decodeFixedSized (DecCBOR.hs:567-573).
    return d.decode_fixed_sized(KES_SIG_SIZE, SUM6_KES_SIG_TYPE)


def decode_header_raw(d: Decoder) -> HeaderRaw:
    """Haskell: ``DecCBOR (HeaderRaw crypto)`` (H:241-248).

    From version 12 ``decodeRecordNamed "HeaderRaw" (const 2)``, below it
    ``decode (RecD HeaderRaw <! From <! D decodeFixedSized)``.
    """
    from vibe.cardano.binary.coders import D, From, RecD, decode
    from vibe.cardano.binary.decoder import decode_record_named

    if d.version >= _V12:
        return decode_record_named(
            d,
            "HeaderRaw",
            lambda _: 2,
            lambda d: HeaderRaw(decode_header_body(d), _decode_kes_sig(d)),
        )
    coder = RecD(HeaderRaw) << From(decode_header_body) << D(_decode_kes_sig)
    return decode(d, coder)  # type: ignore[no-any-return]


@dataclass(frozen=True, slots=True)
class Header:
    """A memoized Praos header.

    Haskell: ``newtype Header crypto = HeaderConstr (MemoBytes (HeaderRaw crypto))``
    (H:143-154); ``pattern Header`` builds it with
    ``mkMemoized (pvMajor (hbProtVer body))`` (H:156-165). Equality compares
    the memoized bytes and the value (``MemoBytes``'s ``Eq``).
    """

    memo: MemoBytes[HeaderRaw]

    @property
    def body(self) -> HeaderBody:
        """``headerBody`` of the ``Header`` pattern (H:161)."""
        return self.memo.raw_type.body

    @property
    def sig(self) -> bytes:
        """``headerSig`` of the ``Header`` pattern (H:161): the 448-byte KES signature."""
        return self.memo.raw_type.sig

    def enc_cbor(self, e: Any) -> None:
        """``EncCBOR (Header c)`` via ``Plain.ToCBOR`` of the ``MemoBytes``: the original bytes."""
        self.memo.enc_cbor(e)


def mk_header(body: HeaderBody, sig: bytes) -> Header:
    """Build a header, serialising at the body's protocol major version.

    Used when vibe builds a header itself (forging, tests), never for received bytes.

    Haskell: the ``Header`` pattern and its builder (H:156-163).
    """
    from vibe.cardano.binary.memo_bytes import mk_memoized

    return Header(mk_memoized(Version(body.prot_ver.major), HeaderRaw(body, sig)))


def header_size(h: Header) -> int:
    """The length of the header's original bytes. Haskell: ``headerSize = originalBytesSize`` (H:167-169)."""
    return h.memo.original_bytes_size()


def header_hash(h: Header) -> SafeHash:
    """Blake2b-256 of the header's original bytes.

    Haskell: ``headerHash = extractHash . hashAnnotated`` (H:171-175), with
    ``hashAnnotated = getMemoSafeHash``.
    """
    return h.memo.safe_hash()


def decode_header(d: Decoder) -> Header:
    """Decode a header, memoizing the exact bytes it was decoded from.

    Haskell: the ``Mem`` deriving of ``DecCBOR (Annotator (Header crypto))``
    (H:253-258) over ``DecCBOR (HeaderRaw crypto)`` (H:241-251).
    """
    from vibe.cardano.binary.memo_bytes import decode_memoized

    return Header(decode_memoized(d, decode_header_raw))
