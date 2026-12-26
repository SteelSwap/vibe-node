"""Byron signing: the sign tags and raw signature verification (``Cardano.Crypto.Signing``).

Haskell (``CR`` = vendor/cardano-ledger/eras/byron/crypto/src/Cardano/Crypto):

* ``SignTag`` and ``signTagRaw`` (CR/Signing/Tag.hs:30-53, 71-87): one
  prefix per kind of signed data, most followed by the network bytes; a
  block's tag is ``"01" <> unXPub issuerVK <> "\\x09" <> network``, where
  ``"01"`` is the two ASCII characters ``0x30 0x31`` (it "includes the
  prefix that was previously added in proxySign") and ``unXPub`` the
  64-byte extended key (key and chain code);
* ``signTag`` (CR/Signing/Tag.hs:68-69): the network bytes are
  ``serialize' byronProtVer (unProtocolMagicId pm)``, the CBOR of the
  ``Word32`` magic (``encodeWord32``: the shortest unsigned head);
* ``verifySignatureRaw`` (CR/Signing/Signature.hs:228-233): ``CC.verify``
  of cardano-crypto's ``Cardano.Crypto.Wallet`` (not vendored at the pins)
  with the ``XPub``, over the given bytes.

``CC.verify`` is not libsodium's verification: the 11.2.4 node's
``db-analyser`` (full ledger validation of the preprod Byron chain, whose
PBFT header check is this same ``verifyDSIGN``) accepts what libsodium
rejects, and rejects what a cofactored or lenient check would accept
(``tests/fixtures/haskell-db/preprod/byron-dsign-db-analyser.json``):

* ``S`` is taken mod ``L`` when its top three bits are clear: ``S + L``
  verifies, ``S + 2L`` (bit 253 set) does not;
* the public key may be any decodable encoding: a small-order point (the
  identity, points of order 2, 4 and 8), a mixed-order point, a
  non-canonical ``y`` (``y + p``), a "negative zero" sign bit; ``x`` is
  either square root (``sqrt(-1)`` times the first when that fails); a ``y``
  with no ``x`` fails;
* the check is cofactorless, ``encode(S·B - h·A) == R`` byte for byte, with
  ``h = SHA-512(R || A || M) mod L`` over the key bytes as given: a
  non-canonical or sign-flipped ``R`` fails, and so does a small-order
  ``R`` that only the cofactored equation would accept;
* only the 32-byte public key half of the ``XPub`` is used, never the chain code.

:func:`verify_signature_raw` asks the one Ed25519 backend first
(:func:`vibe.cardano.crypto.dsign.ed25519_verify`, libsodium); whatever
libsodium accepts satisfies every rule above. When it rejects, the
equation is decided again under these rules (:func:`_verify_lenient`, plain
Edwards arithmetic). cardano-crypto's source is not vendored at the pins:
the rules are the measured verdicts, not a transcription.
"""

from __future__ import annotations

import hashlib
from enum import Enum

from vibe.cardano.binary.decoding import MIN_VERSION
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.crypto.dsign import SigDSIGN, VerKeyDSIGN, ed25519_verify
from vibe.cardano.ledger.eras.byron.crypto import SIGNATURE_SIZE, VERIFICATION_KEY_SIZE

__all__ = [
    "SignTag",
    "network_bytes",
    "sign_tag",
    "sign_tag_block",
    "sign_tag_raw",
    "verify_signature_raw",
]


class SignTag(Enum):
    """``SignTag`` (CR/Signing/Tag.hs:30-53) without ``SignBlock``, which carries a key
    (:func:`sign_tag_block`). The value is the tag's prefix byte.
    """

    SIGN_FOR_TESTING_ONLY = b"\x00"
    SIGN_TX = b"\x01"
    SIGN_REDEEM_TX = b"\x02"
    SIGN_VSS_CERT = b"\x03"
    SIGN_US_PROPOSAL = b"\x04"
    SIGN_COMMITMENT = b"\x05"
    SIGN_US_VOTE = b"\x06"
    SIGN_CERTIFICATE = b"\x0a"


def network_bytes(protocol_magic_id: int) -> bytes:
    """``serialize' byronProtVer (unProtocolMagicId pm)``: the CBOR of the ``Word32`` magic."""
    e = Encoder(MIN_VERSION)
    e.encode_word32(protocol_magic_id)
    return e.result()


def sign_tag_raw(network: bytes, tag: SignTag) -> bytes:
    """``signTagRaw network tag`` (CR/Signing/Tag.hs:71-87) for a tag without a key."""
    if tag is SignTag.SIGN_FOR_TESTING_ONLY:
        return tag.value
    return tag.value + network


def sign_tag(protocol_magic_id: int, tag: SignTag) -> bytes:
    """``signTag pm tag`` (CR/Signing/Tag.hs:68-69)."""
    return sign_tag_raw(network_bytes(protocol_magic_id), tag)


def sign_tag_block(protocol_magic_id: int, issuer_vk: bytes) -> bytes:
    """``signTag pm (SignBlock (VerificationKey issuerVK))`` (CR/Signing/Tag.hs:68-69, 85-86):
    ``"01" <> unXPub issuerVK <> "\\x09" <> network``.
    """
    if len(issuer_vk) != VERIFICATION_KEY_SIZE:
        raise ValueError(f"an XPub is {VERIFICATION_KEY_SIZE} bytes, got {len(issuer_vk)}")
    return b"01" + issuer_vk + b"\x09" + network_bytes(protocol_magic_id)


# ---------------------------------------------------------------------------
# CC.verify
# ---------------------------------------------------------------------------

_P = 2**255 - 19
_L = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)

_Point = tuple[int, int, int, int]  # extended coordinates (X, Y, Z, T)
_IDENTITY: _Point = (0, 1, 1, 0)


def _add(p: _Point, q: _Point) -> _Point:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * t1 * t2 * _D % _P
    d = 2 * z1 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(k: int, p: _Point) -> _Point:
    q = _IDENTITY
    while k:
        if k & 1:
            q = _add(q, p)
        p = _add(p, p)
        k >>= 1
    return q


def _decode_lenient(enc: bytes) -> _Point | None:
    """Any encoding of a curve point: ``y`` is the low 255 bits reduced mod ``p``,
    ``x`` the root of that parity (a zero ``x`` takes either sign bit).
    """
    n = int.from_bytes(enc, "little")
    sign, y = n >> 255, (n & ((1 << 255) - 1)) % _P
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = -x % _P
    return (x, y, 1, x * y % _P)


def _encode(p: _Point) -> bytes:
    x, y, z, _ = p
    zi = pow(z, _P - 2, _P)
    x, y = x * zi % _P, y * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


_BASE = _decode_lenient((4 * pow(5, _P - 2, _P) % _P).to_bytes(32, "little"))
assert _BASE is not None


def _verify_lenient(pk: bytes, msg: bytes, sig: bytes) -> bool:
    """The measured ``CC.verify`` rules (module docstring) on a 32-byte key."""
    if sig[63] & 0xE0:
        return False
    a = _decode_lenient(pk)
    if a is None:
        return False
    r = sig[:32]
    h = int.from_bytes(hashlib.sha512(r + pk + msg).digest(), "little") % _L
    s = int.from_bytes(sig[32:], "little") % _L
    x, y, z, t = _mul(h, a)
    return _encode(_add(_mul(s, _BASE), (-x % _P, y, z, -t % _P))) == r


def verify_signature_raw(vk: bytes, data: bytes, sig: bytes) -> bool:
    """``verifySignatureRaw (VerificationKey k) x (Signature sig) = CC.verify k x sig``
    (CR/Signing/Signature.hs:228-233), with the ``XPub``'s public key half:
    libsodium's verdict when it accepts, else the measured rules (module docstring).
    """
    if len(vk) != VERIFICATION_KEY_SIZE or len(sig) != SIGNATURE_SIZE:
        raise ValueError("an XPub and an XSignature are 64 bytes each")
    pk = vk[:32]
    if ed25519_verify(VerKeyDSIGN(pk), data, SigDSIGN(sig)):
        return True
    return _verify_lenient(pk, data, sig)
