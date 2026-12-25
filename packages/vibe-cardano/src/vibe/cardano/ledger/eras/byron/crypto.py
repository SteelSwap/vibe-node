"""The Byron crypto wrappers' decoders: ``Cardano.Crypto`` (cardano-crypto-wrapper).

Only decoding: the structure and the length checks the Haskell decoders
make. No key is parsed as a curve point and no signature is checked (block
and witness verification are not part of decoding).

Haskell (``CR`` = vendor/cardano-ledger/eras/byron/crypto/src/Cardano/Crypto):

* ``AbstractHash`` (``Hash``, ``AddressHash``): ``decCBOR @ShortByteString``
  (``decodeByteArray``), then ``DecoderErrorCustom "AbstractHash" "Bytes not
  expected length"`` unless it has the digest size (CR/Hashing.hs:153-166);
* ``VerificationKey``: ``decodeBytesCanonical`` then ``CC.xpub``, 64 bytes
  (CR/Signing/VerificationKey.hs:88-97);
* ``Signature a``: ``decCBOR @ByteString`` then ``CC.xsignature``, 64 bytes
  (CR/Signing/Signature.hs:129-143);
* ``RedeemVerificationKey``/``RedeemSignature``: the Ed25519 orphans,
  ``decCBOR @ByteString`` then crypton's ``publicKey`` (32 bytes) /
  ``signature`` (64 bytes) through ``fromCryptoFailable``
  (CR/Orphans.hs:36-39, 89-114; CR/Signing/Redeem/VerificationKey.hs:66-69,
  CR/Signing/Redeem/Signature.hs:39-42);
* ``ProtocolMagicId``: a ``Word32`` (CR/ProtocolMagic.hs:57-62).

``CC.xpub``/``CC.xsignature`` are cardano-crypto's (``Cardano.Crypto.Wallet``,
not vendored): the length is the check; the failure text below is not
confirmed against source or oracle (``docs/specs/gaps/serialization.md``).
"""

from __future__ import annotations

from vibe.cardano.binary.decoding import Decoder, DecoderErrorCustom
from vibe.cardano.ledger.eras.byron.binary import decode_bytes_canonical

__all__ = [
    "ADDRESS_HASH_SIZE",
    "HASH_SIZE",
    "REDEEM_SIGNATURE_SIZE",
    "REDEEM_VERIFICATION_KEY_SIZE",
    "SIGNATURE_SIZE",
    "VERIFICATION_KEY_SIZE",
    "decode_abstract_hash",
    "decode_hash",
    "decode_protocol_magic_id",
    "decode_redeem_signature",
    "decode_redeem_verification_key",
    "decode_signature",
    "decode_verification_key",
]

HASH_SIZE = 32
"""``Hash = AbstractHash Blake2b_256``: 32-byte digests."""
ADDRESS_HASH_SIZE = 28
"""``AddressHash = AbstractHash Blake2b_224`` (Chain/Common/AddressHash.hs:14)."""
VERIFICATION_KEY_SIZE = 64
"""An extended public key (``XPub``): 32-byte key and 32-byte chain code."""
SIGNATURE_SIZE = 64
"""An ``XSignature``."""
REDEEM_VERIFICATION_KEY_SIZE = 32
"""crypton's ``Ed25519.publicKeySize``."""
REDEEM_SIGNATURE_SIZE = 64
"""crypton's ``Ed25519.signatureSize``."""


def decode_abstract_hash(d: Decoder, size: int) -> bytes:
    """An ``AbstractHash algo a`` of a ``size``-byte digest (CR/Hashing.hs:153-166)."""
    bs = d.decode_byte_array()  # type: ignore[attr-defined]
    if len(bs) != size:
        raise DecoderErrorCustom("AbstractHash", "Bytes not expected length")
    return bytes(bs)


def decode_hash(d: Decoder) -> bytes:
    """``Hash a = AbstractHash Blake2b_256 a``: 32 bytes."""
    return decode_abstract_hash(d, HASH_SIZE)


def decode_protocol_magic_id(d: Decoder) -> int:
    """``newtype ProtocolMagicId = ProtocolMagicId Word32`` (CR/ProtocolMagic.hs:57-62)."""
    return d.decode_word32()


def decode_verification_key(d: Decoder) -> bytes:
    """``decCBORXPub = toCborError . CC.xpub =<< decodeBytesCanonical`` (VerificationKey.hs:96-97).

    cardano-crypto's ``xpub`` (not vendored) fails with ``xprv`` in its text;
    the text is the 11.2.4 node's (db-analyser on a preprod Byron block with
    a 65-byte and a 16-byte key, ``tests/fixtures/haskell-db/preprod``).
    """
    bs = decode_bytes_canonical(d)
    if len(bs) != VERIFICATION_KEY_SIZE:
        d.fail(f"error: xprv needs to be 64 bytes: got {len(bs)} bytes")
    return bs


def decode_signature(d: Decoder) -> bytes:
    """``decCBORXSignature = toCborError . CC.xsignature =<< decCBOR`` (Signature.hs:129-130).

    cardano-crypto's ``xsignature`` text, as the 11.2.4 node gives it
    (db-analyser on a preprod Byron block with a 65-byte signature,
    ``tests/fixtures/haskell-db/preprod``).
    """
    bs = d.decode_bytes()
    if len(bs) != SIGNATURE_SIZE:
        d.fail(f"error: xsignature needs to be 64 bytes: got {len(bs)} bytes")
    return bytes(bs)


def decode_redeem_verification_key(d: Decoder) -> bytes:
    """``DecCBOR Ed25519.PublicKey`` (Orphans.hs:89-92)."""
    bs = d.decode_bytes()
    if len(bs) != REDEEM_VERIFICATION_KEY_SIZE:
        d.fail(
            "Cardano.Crypto.Orphan.decCBOR Ed25519.PublicKey failed because "
            "CryptoError_PublicKeySizeInvalid"
        )
    return bytes(bs)


def decode_redeem_signature(d: Decoder) -> bytes:
    """``DecCBOR Ed25519.Signature`` (Orphans.hs:111-114)."""
    bs = d.decode_bytes()
    if len(bs) != REDEEM_SIGNATURE_SIZE:
        d.fail(
            "Cardano.Crypto.Orphan.decCBOR Ed25519.Signature failed because "
            "CryptoError_SignatureSizeInvalid"
        )
    return bytes(bs)
