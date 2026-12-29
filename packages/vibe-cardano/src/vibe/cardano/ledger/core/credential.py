"""Credentials and stake references: ``Cardano.Ledger.Credential``.

``Credential`` itself is the pycardano fork's (``vibe.cardano.core_types``, one owner
per type). This module keeps what the fork lacks: the Haskell constructors
``KeyHashObj``/``ScriptHashObj`` as functions, the views Haskell code reaches by
pattern matching on them, the node-``Decoder`` codec, and the pointer and
stake-reference types of Shelley addresses.

The fork's credential keeps its CBOR tag and its hash as exact ``bytes`` (fork PR
#15). The views here read those two slots without building a typed hash object,
which keeps a credential at the cost of a tag and the bytes;
``packages/vibe-cardano/tests/ledger/core/test_core_types_swap.py`` pins the slots so
a fork change cannot break them silently.

Haskell counterpart (11.2.4 pins):
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.core_types import Credential, KeyHash, ScriptHash

__haskell_api__ = "Cardano.Ledger.Credential"

#: The CBOR tags of ``EncCBOR (Credential kr)`` (Credential.hs:322-325).
KEY_HASH_TAG = 0
SCRIPT_HASH_TAG = 1
_HASH28 = 28

_from_raw = Credential._from_raw


def _exact28(h: bytes, cls: type) -> bytes:
    """``h`` as exact 28-byte ``bytes``; anything else goes through ``cls``'s checks."""
    if type(h) is bytes and len(h) == _HASH28:
        return h
    return bytes(cls(h))


def key_hash_obj(h: bytes) -> Credential:
    """Haskell ``KeyHashObj !(KeyHash kr)`` (Credential.hs:100).

    ``h`` is the 28-byte key hash, as exact ``bytes`` or as a ``KeyHash``; any other
    size fails with the fork's ``InvalidByteSizeException``.
    """
    return _from_raw(KEY_HASH_TAG, _exact28(h, KeyHash))


def script_hash_obj(h: bytes) -> Credential:
    """Haskell ``ScriptHashObj !ScriptHash`` (Credential.hs:99)."""
    return _from_raw(SCRIPT_HASH_TAG, _exact28(h, ScriptHash))


def is_key_hash_obj(c: Credential) -> bool:
    """Whether ``c`` is a ``KeyHashObj`` (a ``case`` on the constructor, Credential.hs:98-100)."""
    return c._CODE == KEY_HASH_TAG


def is_script_hash_obj(c: Credential) -> bool:
    """Whether ``c`` is a ``ScriptHashObj`` (a ``case`` on the constructor, Credential.hs:98-99)."""
    return c._CODE == SCRIPT_HASH_TAG


def credential_hash(c: Credential) -> bytes:
    """The 28 hash bytes of either constructor, as exact ``bytes``.

    What Haskell code reaches by matching both constructors and taking the hash (for
    example ``credToText``, Credential.hs:192-196, or an address's payload).
    """
    return c._raw


def cred_key_hash(c: Credential) -> KeyHash | None:
    """Haskell ``credKeyHash :: Credential r -> Maybe (KeyHash r)`` (Credential.hs:204-208).

    The hash comes back as exact ``bytes``, which equal, hash and order as the
    ``KeyHash`` (vibe holds standalone hashes in state as exact bytes).
    """
    return c._raw if c._CODE == KEY_HASH_TAG else None  # type: ignore[return-value]


def cred_script_hash(c: Credential) -> ScriptHash | None:
    """Haskell ``credScriptHash :: Credential kr -> Maybe ScriptHash`` (Credential.hs:214-217)."""
    return c._raw if c._CODE == SCRIPT_HASH_TAG else None  # type: ignore[return-value]


def cred_ord(c: Credential) -> tuple[int, bytes]:
    """Haskell's derived ``Ord (Credential kr)`` as a sort key.

    Every ``ScriptHashObj`` before every ``KeyHashObj``, then the hash bytes
    (Credential.hs:98-101). The ``MemPack`` tag (Credential.hs:105-117) is the same
    rank. ``Credential``'s own ``<`` gives the same order.
    """
    return (1 - c._CODE, c._raw)


@dataclass(frozen=True, slots=True)
class Ptr:
    """A (deprecated) pointer to a stake registration certificate.

    Haskell: ``data Ptr = Ptr !SlotNo32 !TxIx !CertIx`` (Credential.hs:258-260), encoded
    as a CBOR group (Credential.hs:353-364); from version 9 the fields decode
    strictly, below 9 they are normalised (``mkPtrNormalized``).
    """

    slot_no: int
    tx_ix: int
    cert_ix: int


@dataclass(frozen=True, slots=True)
class StakeRefBase:
    """Haskell: ``StakeRefBase !(Credential Staking)`` (Credential.hs:220)."""

    credential: Credential


@dataclass(frozen=True, slots=True)
class StakeRefPtr:
    """Haskell: ``StakeRefPtr !Ptr`` (Credential.hs:221)."""

    ptr: Ptr


@dataclass(frozen=True, slots=True)
class StakeRefNull:
    """Haskell: ``StakeRefNull`` (Credential.hs:222)."""


StakeReference = StakeRefBase | StakeRefPtr | StakeRefNull
"""The delegation part of a Shelley address.

Haskell: ``data StakeReference`` (Credential.hs:219-223).
"""


def decode_credential(d: Decoder) -> Credential:
    """Decode ``[0, keyhash]`` / ``[1, scripthash]``; any other tag fails.

    Haskell: ``DecCBOR (Credential kr)`` (Credential.hs:327-344): from version 12
    ``decodeRecordSum "Credential"``, below 12 the ``Summands`` coder, which is
    ``decodeRecordSum`` too (``decodeClosed (Summands nm f)``,
    cardano-ledger-binary Decoding/Coders.hs:514); an unknown tag is ``invalidKey``
    in both.
    """
    from vibe.cardano.binary.decoder import decode_record_sum  # an implementation module

    def body(d: Decoder, tag: int) -> tuple[int, Credential]:
        if tag == KEY_HASH_TAG:
            return 2, _from_raw(KEY_HASH_TAG, d.decode_fixed_sized(_HASH28))
        if tag == SCRIPT_HASH_TAG:
            return 2, _from_raw(SCRIPT_HASH_TAG, d.decode_fixed_sized(_HASH28))
        d.fail(f"Unexpected tag {tag} for Credential")

    return decode_record_sum(d, "Credential", body)
