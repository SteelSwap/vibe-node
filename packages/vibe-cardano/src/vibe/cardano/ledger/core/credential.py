"""Credentials and stake references: the contract for ``Cardano.Ledger.Credential``.

Module m7.1.4 (ledger-core-types) fills the stubs in place. The ledger state
lane (m7.4) converts from these types into its in-state forms and never
redefines them (rework plan §2.3, conflict 16).

Haskell counterpart (11.2.4 pins):
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash

__haskell_api__ = "Cardano.Ledger.Credential"


@dataclass(frozen=True, slots=True)
class ScriptHashObj:
    """A script credential. Haskell: ``ScriptHashObj !ScriptHash`` (Credential.hs:99)."""

    script_hash: ScriptHash


@dataclass(frozen=True, slots=True)
class KeyHashObj:
    """A key credential. Haskell: ``KeyHashObj !(KeyHash kr)`` (Credential.hs:100)."""

    key_hash: KeyHash


Credential = ScriptHashObj | KeyHashObj
"""A payment, staking, DRep or committee credential.

Haskell: ``data Credential (kr :: KeyRole) = ScriptHashObj !ScriptHash | KeyHashObj
!(KeyHash kr)`` (Credential.hs:98-100). The derived ``Ord`` puts every
``ScriptHashObj`` before every ``KeyHashObj``; maps and sets keyed by
credentials are encoded in that order. On the wire ``[0, keyhash]`` or
``[1, scripthash]`` (Credential.hs:322-344). The key role is not modelled.
"""

PaymentCredential = Credential
"""Haskell: ``type PaymentCredential = Credential Payment`` (Credential.hs:198)."""

StakeCredential = Credential
"""Haskell: ``type StakeCredential = Credential Staking`` (Credential.hs:202)."""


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

    Below version 12 the ``Summands`` coder is used, from 12 ``decodeRecordSum``.

    Haskell: ``DecCBOR (Credential kr)`` (Credential.hs:327-344).
    """
    raise NotImplementedError("m7.1.4 ledger-core-types")
