"""Praos block headers (Babbage and Conway): the contract for ``Cardano.Protocol.Praos.BlockHeader``.

The header is memoized: its hash and size are over the bytes it was decoded
from. The KES signature, by contrast, is checked against the *re-encoded*
``HeaderBody`` (``getSignableRepresentation``), exactly as Haskell does.
Module m7.1.5 (shelley-headers) fills the stubs.

Haskell counterparts (11.2.4 pins, ``H`` =
vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs,
``O`` = vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/OCert.hs).

``OCert`` here is the wire contract. The legacy
``vibe.cardano.crypto.ocert.OperationalCert`` stays in use until module m7.1.5
moves its users onto this type and deletes it.

Placeholder: ``ProtVer`` (``Cardano.Ledger.BaseTypes``, m7.4.1) is
``(major, minor)`` until its contract merges.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.memo_bytes import MemoBytes
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.ledger.core.keys import VKey

__haskell_api__ = "Cardano.Protocol.Praos.BlockHeader"


@dataclass(frozen=True, slots=True)
class OCert:
    """An operational certificate.

    Haskell: ``data OCert c = OCert {ocertVkHot, ocertN, ocertKESPeriod, ocertSigma}``
    (O:84-96), encoded as a 4-field group (O:108-128): ``vk_hot`` and ``sigma``
    with ``decodeFixedSized``. In a Praos header body it is a nested 4-element
    list (``CBORGroup``, H:220, 234).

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


def ocert_signable(vk_hot: bytes, n: int, kes_period: int) -> bytes:
    """The bytes the cold key signs: ``vk_hot || word64BE n || word64BE kes_period``.

    Haskell: ``getSignableRepresentation (OCertSignable vk counter period)`` (O:138-151).
    """
    raise NotImplementedError("m7.1.5 shelley-headers")


@dataclass(frozen=True, slots=True)
class HeaderBody:
    """The signed part of a Praos header.

    Haskell: ``data HeaderBody crypto`` (H:90-112); codec H:181-235 (a 10-element
    record: from version 12 ``decodeRecordNamed``, below it the ``RecD`` coder).

    Attributes:
        block_no: ``hbBlockNo``.
        slot_no: ``hbSlotNo``.
        prev_hash: ``hbPrev``: ``None`` for ``GenesisHash`` (CBOR null), else the
            32-byte previous header hash (``PrevHash``,
            vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/BlockHeader.hs:127-142).
        issuer_vk: ``hbVk``: the cold verification key.
        vrf_vk: ``hbVrfVk``: the 32-byte VRF verification key (``decodeFixedSized``).
        vrf_res: ``hbVrfRes``: the certified VRF output and proof.
        body_size: ``hbBodySize`` (``Word32``).
        body_hash: ``hbBodyHash``: Blake2b-256 of the block body.
        ocert: ``hbOCert``.
        prot_ver: ``hbProtVer``: ``(major, minor)`` (placeholder for ``ProtVer``).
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
    prot_ver: tuple[int, int]


def signable_representation(hb: HeaderBody) -> bytes:
    """The bytes the KES key signs: the header body re-serialised at ``pvMajor``.

    Haskell: ``getSignableRepresentation hb = serialize' (pvMajor (hbProtVer hb)) hb``
    (H:118-122).
    """
    raise NotImplementedError("m7.1.5 shelley-headers")


@dataclass(frozen=True, slots=True)
class HeaderRaw:
    """Haskell: ``data HeaderRaw crypto = HeaderRaw {headerRawBody, headerRawSig}``
    (H:128-137); codec H:237-251 (``[body, sig]``, ``sig`` with
    ``decodeFixedSized``: 448 bytes for Sum6KES).
    """

    body: HeaderBody
    sig: bytes


@dataclass(frozen=True, slots=True)
class Header:
    """A memoized Praos header.

    Haskell: ``newtype Header crypto = HeaderConstr (MemoBytes (HeaderRaw crypto))``
    (H:143-154); ``pattern Header`` builds it with
    ``mkMemoized (pvMajor (hbProtVer body))`` (H:156-165).
    """

    memo: MemoBytes[HeaderRaw]


def mk_header(body: HeaderBody, sig: bytes) -> Header:
    """Build a header, serialising at the body's protocol major version.

    Haskell: the ``Header`` pattern's builder (H:162-163).
    """
    raise NotImplementedError("m7.1.5 shelley-headers")


def header_size(h: Header) -> int:
    """Haskell: ``headerSize = originalBytesSize`` (H:167-169)."""
    raise NotImplementedError("m7.1.5 shelley-headers")


def header_hash(h: Header) -> bytes:
    """Blake2b-256 of the header's original bytes.

    Haskell: ``headerHash = extractHash . hashAnnotated`` (H:171-175).
    """
    raise NotImplementedError("m7.1.5 shelley-headers")


def decode_header(d: Decoder) -> Header:
    """Decode a header, memoizing its bytes.

    Haskell: the ``Mem`` deriving of ``DecCBOR (Annotator (Header crypto))``
    (H:255-258) over ``DecCBOR (HeaderRaw crypto)`` (H:241-251).
    """
    raise NotImplementedError("m7.1.5 shelley-headers")
