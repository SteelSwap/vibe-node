"""Keys, key hashes and key witnesses: the contract for ``Cardano.Ledger.Keys``.

Also holds the fixed-size hash newtypes of ``Cardano.Ledger.Hashes``
(``ScriptHash``, ``DataHash``, ...): vibe has no separate hashes contract, and
the credential, address and witness contracts need them at import time. Module
m7.1.4 (ledger-core-types) fills the stubs; m7.1.3 provides ``hash_annotated``.

Haskell counterparts (11.2.4 pins, ``LC`` =
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger):

* ``Cardano.Ledger.Keys`` (re-exports ``Keys.Internal``, ``Keys.WitVKey``,
  ``Keys.Bootstrap``): LC/Keys.hs
* ``Cardano.Ledger.Hashes``: LC/Hashes.hs

Key roles (``KeyRole``: ``Payment``, ``Staking``, ``Witness``, ``StakePool``,
...) are phantom types in Haskell and are not modelled: a ``KeyHash`` here is
any role.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import NewType

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.memo_bytes import SafeHash

__haskell_api__ = "Cardano.Ledger.Keys"

# ---------------------------------------------------------------------------
# Hashes (Cardano.Ledger.Hashes / Cardano.Ledger.Keys.Internal)
# ---------------------------------------------------------------------------

VKey = NewType("VKey", bytes)
"""A 32-byte Ed25519 verification key.

Haskell: ``newtype VKey (kd :: KeyRole) = VKey {unVKey :: VerKeyDSIGN DSIGN}``
(LC/Keys/Internal.hs:118).
"""

KeyHash = NewType("KeyHash", bytes)
"""A 28-byte Blake2b-224 hash of a verification key.

Haskell: ``newtype KeyHash (r :: KeyRole) = KeyHash (Hash ADDRHASH (VerKeyDSIGN DSIGN))``
with ``type ADDRHASH = Blake2b_224`` (LC/Keys/Internal.hs:132-136).
"""

ScriptHash = NewType("ScriptHash", bytes)
"""A 28-byte Blake2b-224 hash of a language tag and script bytes.

Haskell: ``newtype ScriptHash = ScriptHash (Hash ADDRHASH EraIndependentScript)``
(LC/Hashes.hs:175-176).
"""

DataHash = NewType("DataHash", SafeHash)
"""Hash of a Plutus datum's original bytes.

Haskell: ``type DataHash = SafeHash EraIndependentData`` (LC/Hashes.hs:150).
"""

TxAuxDataHash = NewType("TxAuxDataHash", SafeHash)
"""Hash of a transaction's auxiliary data (original bytes).

Haskell: ``newtype TxAuxDataHash = TxAuxDataHash (SafeHash EraIndependentTxAuxData)``
(LC/Hashes.hs:228-231).
"""

ScriptIntegrityHash = NewType("ScriptIntegrityHash", SafeHash)
"""Hash committing to redeemers, datums and language views.

Haskell: ``type ScriptIntegrityHash = SafeHash EraIndependentScriptIntegrity``
(vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxBody.hs:129).
"""

VRFVerKeyHash = NewType("VRFVerKeyHash", bytes)
"""A 32-byte Blake2b-256 hash of a VRF verification key.

Haskell: ``newtype VRFVerKeyHash (r :: KeyRoleVRF)`` (LC/Hashes.hs:202).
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
    import hashlib

    return KeyHash(hashlib.blake2b(vk, digest_size=28).digest())


# ---------------------------------------------------------------------------
# Witnesses (Cardano.Ledger.Keys.WitVKey / Cardano.Ledger.Keys.Bootstrap)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WitVKey:
    """A verification-key witness: a key and its signature of the TxId.

    On the wire a 2-element record ``[vkey, signature]``, both decoded with
    ``decodeFixedSized`` (32 and 64 bytes). Haskell orders witnesses by key hash
    and then by signature hash (WitVKey.hs:70-80); set membership and encoding
    order follow that ``Ord``.

    Haskell: ``data WitVKey kr = WitVKeyInternal {wvkKey, wvkSignature, wvkKeyHash}``
    and ``pattern WitVKey`` (LC/Keys/WitVKey.hs:54-61, 112-124); codec
    WitVKey.hs:100-108.

    Attributes:
        vk: The 32-byte verification key (``wvkKey``).
        signature: The 64-byte Ed25519 signature of the TxId (``wvkSignature``).
    """

    vk: VKey
    signature: bytes

    def key_hash(self) -> KeyHash:
        """Haskell: ``witVKeyHash`` (cached ``wvkKeyHash``) (LC/Keys/WitVKey.hs:126-127)."""
        raise NotImplementedError("m7.1.4 ledger-core-types")


def decode_wit_vkey(d: Decoder) -> WitVKey:
    """Haskell: ``DecCBOR (WitVKey kr)``: ``decodeRecordNamed "WitVKey" (const 2)``
    (LC/Keys/WitVKey.hs:104-108).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")


ChainCode = NewType("ChainCode", bytes)
"""The 32-byte BIP32 chain code of a Byron key.

Haskell: ``newtype ChainCode = ChainCode {unChainCode :: ByteArray}``
(LC/Keys/Bootstrap.hs:74).
"""


@dataclass(frozen=True, slots=True)
class BootstrapWitness:
    """A Byron-address witness.

    On the wire a 4-element record ``[vkey, signature, chain_code, attributes]``.
    Haskell orders bootstrap witnesses by ``bootstrapWitKeyHash``
    (Bootstrap.hs:115-116).

    Haskell: ``data BootstrapWitness = BootstrapWitness {bwKey, bwSignature,
    bwChainCode, bwAttributes}`` (LC/Keys/Bootstrap.hs:87-92); codec
    Bootstrap.hs:100-113.
    """

    key: VKey
    signature: bytes
    chain_code: ChainCode
    attributes: bytes


def decode_bootstrap_witness(d: Decoder) -> BootstrapWitness:
    """Haskell: ``DecCBOR BootstrapWitness`` (LC/Keys/Bootstrap.hs:109-113)."""
    raise NotImplementedError("m7.1.4 ledger-core-types")


def bootstrap_wit_key_hash(w: BootstrapWitness) -> KeyHash:
    """The Byron address root a bootstrap witness commits to.

    Blake2b-224 of SHA3-256 over the fixed prefix ``83 00 82 00 58 40``, the key,
    the chain code and the attributes.

    Haskell: ``bootstrapWitKeyHash`` (LC/Keys/Bootstrap.hs:158-194).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")


def verify_bootstrap_wit(tx_body_hash: SafeHash, w: BootstrapWitness) -> bool:
    """Check a bootstrap witness's Ed25519 signature of the tx body hash.

    Haskell: ``verifyBootstrapWit`` (LC/Keys/Bootstrap.hs:207-216).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")
