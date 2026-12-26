"""Keys and key witnesses: ``Cardano.Ledger.Keys``.

The hash types (``KeyHash``, ``ScriptHash``, ``DataHash``, ``VRFVerKeyHash``, ...)
and the witnesses (``WitVKey``, ``BootstrapWitness``) are the pycardano fork's,
re-exported by ``vibe.cardano.core_types`` under their Haskell names (one owner per
type). A hash there is a ``bytes`` subclass that equals, hashes and orders as its
bytes, so the ledger state holds standalone hashes as exact ``bytes`` (no
per-object garbage-collector header) and they still meet typed hashes as equal dict
keys. This module keeps what the fork lacks: the verification-key newtype, the
genesis delegation records, ``hashKey`` and the bootstrap-witness functions.

Haskell counterparts (11.2.4 pins, ``LC`` =
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger):

* ``Cardano.Ledger.Keys`` (re-exports ``Keys.Internal``, ``Keys.WitVKey``,
  ``Keys.Bootstrap``): LC/Keys.hs
* ``Cardano.Ledger.Hashes``: LC/Hashes.hs

Key roles (``KeyRole``: ``Payment``, ``Staking``, ``Witness``, ``StakePool``,
...) are phantom types in Haskell and are not modelled: a ``KeyHash`` is any role.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NewType

from vibe.cardano.core_types import BootstrapWitness, KeyHash, VRFVerKeyHash
from vibe.cardano.crypto.dsign import SigDSIGN, VerKeyDSIGN, ed25519_verify

__haskell_api__ = "Cardano.Ledger.Keys"

VKey = NewType("VKey", bytes)
"""A 32-byte Ed25519 verification key.

Haskell: ``newtype VKey (kd :: KeyRole) = VKey {unVKey :: VerKeyDSIGN DSIGN}``
(LC/Keys/Internal.hs:118). Raw key bytes: pycardano's ``VerificationKey`` is a
key-file wrapper (type, description, payload), not the ledger's value type.
"""


@dataclass(frozen=True, slots=True, order=True)
class GenDelegPair:
    """A genesis delegate's key hash and VRF key hash.

    On the wire a 2-element record ``[delegate, vrf]``. The derived ``Ord``
    (delegate, then VRF hash) matches Haskell's.

    Haskell: ``data GenDelegPair = GenDelegPair {genDelegKeyHash :: KeyHash
    GenesisDelegate, genDelegVrfHash :: VRFVerKeyHash GenDelegVRF}`` (LC/Hashes.hs:238-242),
    re-exported by ``Cardano.Ledger.Keys``; codec ``decodeRecordNamed "GenDelegPair"
    (const 2)`` (LC/Hashes.hs:248-258).

    Attributes:
        key_hash: ``genDelegKeyHash``.
        vrf_hash: ``genDelegVrfHash``.
    """

    key_hash: KeyHash
    vrf_hash: VRFVerKeyHash


@dataclass(frozen=True, slots=True)
class GenDelegs:
    """The genesis delegation map.

    Haskell: ``newtype GenDelegs = GenDelegs {unGenDelegs :: Map (KeyHash GenesisRole)
    GenDelegPair}`` (LC/Hashes.hs:274-278), re-exported by ``Cardano.Ledger.Keys``.

    Attributes:
        gen_delegs: ``unGenDelegs``: genesis key hash to its delegate pair.
    """

    gen_delegs: Mapping[KeyHash, GenDelegPair]


def hash_key(vk: VKey) -> KeyHash:
    """Blake2b-224 of the raw verification key.

    Haskell: ``hashKey (VKey vk) = KeyHash $ hashVerKeyDSIGN vk``
    (LC/Keys/Internal.hs:158-159), where ``hashVerKeyDSIGN = hashWith
    rawSerialiseVerKeyDSIGN`` with ``ADDRHASH = Blake2b_224`` (the raw 32-byte
    Ed25519 key, no CBOR framing).
    """
    return hashlib.blake2b(vk, digest_size=28).digest()


# ---------------------------------------------------------------------------
# Bootstrap witnesses (Cardano.Ledger.Keys.Bootstrap)
# ---------------------------------------------------------------------------

#: CBOR of ``[0, [0, bytes(64) ...`` up to the key: a 3-element list, the address
#: type 0, then the 2-element spending data ``[0, xpub]`` whose 64-byte string is the
#: key followed by the chain code (Bootstrap.hs:172-182).
_ADDR_ROOT_PREFIX = b"\x83\x00\x82\x00\x58\x40"


def bootstrap_wit_key_hash(w: BootstrapWitness) -> KeyHash:
    """The Byron address root a bootstrap witness commits to.

    Blake2b-224 of SHA3-256 over the fixed prefix ``83 00 82 00 58 40``, the 32-byte
    key, the chain code and the attributes, all as raw bytes.

    Haskell: ``bootstrapWitKeyHash`` (LC/Keys/Bootstrap.hs:158-194).
    """
    payload = _ADDR_ROOT_PREFIX + w.vkey.payload + w.chain_code + w.attributes
    root = hashlib.blake2b(hashlib.sha3_256(payload).digest(), digest_size=28).digest()
    return root


def verify_bootstrap_wit(tx_body_hash: bytes, w: BootstrapWitness) -> bool:
    """Check a bootstrap witness's Ed25519 signature of the tx body hash.

    Haskell: ``verifyBootstrapWit txbodyHash witness = verifySignedDSIGN (bwKey
    witness) txbodyHash (coerce $ bwSignature witness)`` (LC/Keys/Bootstrap.hs:207-216):
    the signed message is the 32 hash bytes (``getSignableRepresentation`` of a
    ``Hash``).
    """
    return ed25519_verify(VerKeyDSIGN(w.vkey.payload), bytes(tx_body_hash), SigDSIGN(w.signature))
