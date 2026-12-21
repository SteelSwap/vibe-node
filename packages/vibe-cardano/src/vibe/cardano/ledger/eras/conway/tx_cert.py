"""Conway certificates: the contract for ``Cardano.Ledger.Conway.TxCert``.

Module m7.1.9 (certs-governance) fills the decoder stub; the ledger lanes
(m7.4.10, m7.4.11) own the rules that consume these values.

Haskell counterparts (11.2.4 pins, ``T`` =
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs):

* ``ConwayTxCert``, ``ConwayDelegCert``, ``ConwayGovCert``, ``Delegatee``: T
* ``PoolCert``: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/TxCert.hs:131-136
* ``DRep``: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:67-72
  (defined here because certificates are its first wire use; the ledger state
  lane imports it from here)

Placeholders: ``Coin`` and ``EpochNo`` are ``int``; ``StakePoolParams``
(``Cardano.Ledger.State.StakePool``, the ledger state lane's contract m7.4.0b)
is ``object`` until that contract merges.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash, ScriptHash
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor

__haskell_api__ = "Cardano.Ledger.Conway.TxCert"

# ---------------------------------------------------------------------------
# DRep and Delegatee
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DRepKeyHash:
    """Haskell: ``DRepKeyHash !(KeyHash DRepRole)`` (DRep.hs:68)."""

    key_hash: KeyHash


@dataclass(frozen=True, slots=True)
class DRepScriptHash:
    """Haskell: ``DRepScriptHash !ScriptHash`` (DRep.hs:69)."""

    script_hash: ScriptHash


@dataclass(frozen=True, slots=True)
class DRepAlwaysAbstain:
    """Haskell: ``DRepAlwaysAbstain`` (DRep.hs:70)."""


@dataclass(frozen=True, slots=True)
class DRepAlwaysNoConfidence:
    """Haskell: ``DRepAlwaysNoConfidence`` (DRep.hs:71)."""


DRep = DRepKeyHash | DRepScriptHash | DRepAlwaysAbstain | DRepAlwaysNoConfidence
"""Haskell: ``data DRep`` (DRep.hs:67-72); codec tags 0-3 (DRep.hs:90-110)."""


@dataclass(frozen=True, slots=True)
class DelegStake:
    """Haskell: ``DelegStake !(KeyHash StakePool)`` (T:383)."""

    pool_id: KeyHash


@dataclass(frozen=True, slots=True)
class DelegVote:
    """Haskell: ``DelegVote !DRep`` (T:384)."""

    drep: DRep


@dataclass(frozen=True, slots=True)
class DelegStakeVote:
    """Haskell: ``DelegStakeVote !(KeyHash StakePool) !DRep`` (T:385)."""

    pool_id: KeyHash
    drep: DRep


Delegatee = DelegStake | DelegVote | DelegStakeVote
"""Haskell: ``data Delegatee`` (T:382-386)."""

# ---------------------------------------------------------------------------
# Delegation certificates (ConwayDelegCert)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConwayRegCert:
    """Haskell: ``ConwayRegCert !(Credential Staking) !(StrictMaybe Coin)`` (T:479).

    Tag 0 (no deposit, Shelley form) or tag 7 (with deposit).
    """

    credential: Credential
    deposit: int | None


@dataclass(frozen=True, slots=True)
class ConwayUnRegCert:
    """Haskell: ``ConwayUnRegCert !(Credential Staking) !(StrictMaybe Coin)`` (T:482).

    Tag 1 (no deposit) or tag 8 (with deposit).
    """

    credential: Credential
    deposit: int | None


@dataclass(frozen=True, slots=True)
class ConwayDelegCert:
    """Haskell: ``ConwayDelegCert !(Credential Staking) !Delegatee`` (T:484). Tags 2, 9, 10."""

    credential: Credential
    delegatee: Delegatee


@dataclass(frozen=True, slots=True)
class ConwayRegDelegCert:
    """Haskell: ``ConwayRegDelegCert !(Credential Staking) !Delegatee !Coin`` (T:488).

    Tags 11, 12, 13.
    """

    credential: Credential
    delegatee: Delegatee
    deposit: int


ConwayDelegCertT = ConwayRegCert | ConwayUnRegCert | ConwayDelegCert | ConwayRegDelegCert
"""Haskell: ``data ConwayDelegCert`` (T:476-489). (Suffixed ``T`` because
``ConwayDelegCert`` is also the name of one of its constructors.)"""

# ---------------------------------------------------------------------------
# Pool certificates (PoolCert)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RegPool:
    """Haskell: ``RegPool !(StakePoolParams era)`` (Core/TxCert.hs:133). Tag 3.

    ``params`` is ``StakePoolParams`` (placeholder ``object``, see module docstring).
    """

    params: object


@dataclass(frozen=True, slots=True)
class RetirePool:
    """Haskell: ``RetirePool !(KeyHash StakePool) !EpochNo`` (Core/TxCert.hs:135). Tag 4."""

    pool_id: KeyHash
    epoch: int


PoolCert = RegPool | RetirePool
"""Haskell: ``data PoolCert era`` (Core/TxCert.hs:131-136)."""

# ---------------------------------------------------------------------------
# Governance certificates (ConwayGovCert)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConwayRegDRep:
    """Haskell: ``ConwayRegDRep !(Credential DRepRole) !Coin !(StrictMaybe Anchor)`` (T:586).

    Tag 16.
    """

    credential: Credential
    deposit: int
    anchor: Anchor | None


@dataclass(frozen=True, slots=True)
class ConwayUnRegDRep:
    """Haskell: ``ConwayUnRegDRep !(Credential DRepRole) !Coin`` (T:587). Tag 17."""

    credential: Credential
    deposit: int


@dataclass(frozen=True, slots=True)
class ConwayUpdateDRep:
    """Haskell: ``ConwayUpdateDRep !(Credential DRepRole) !(StrictMaybe Anchor)`` (T:588).

    Tag 18.
    """

    credential: Credential
    anchor: Anchor | None


@dataclass(frozen=True, slots=True)
class ConwayAuthCommitteeHotKey:
    """Haskell: ``ConwayAuthCommitteeHotKey !(Credential ColdCommitteeRole) !(Credential
    HotCommitteeRole)`` (T:589). Tag 14.
    """

    cold_credential: Credential
    hot_credential: Credential


@dataclass(frozen=True, slots=True)
class ConwayResignCommitteeColdKey:
    """Haskell: ``ConwayResignCommitteeColdKey !(Credential ColdCommitteeRole)
    !(StrictMaybe Anchor)`` (T:590). Tag 15.
    """

    cold_credential: Credential
    anchor: Anchor | None


ConwayGovCert = (
    ConwayRegDRep
    | ConwayUnRegDRep
    | ConwayUpdateDRep
    | ConwayAuthCommitteeHotKey
    | ConwayResignCommitteeColdKey
)
"""Haskell: ``data ConwayGovCert`` (T:585-591)."""

ConwayTxCert = ConwayDelegCertT | PoolCert | ConwayGovCert
"""A Conway certificate.

Haskell: ``data ConwayTxCert era = ConwayTxCertDeleg !ConwayDelegCert |
ConwayTxCertPool !(PoolCert era) | ConwayTxCertGov !ConwayGovCert`` (T:676-680).
The three wrapper constructors are flattened: each leaf type belongs to exactly
one of them.
"""


def decode_conway_tx_cert(d: Decoder) -> ConwayTxCert:
    """Decode one certificate.

    Tags 0-2 Shelley delegation, 3-4 pool, 5 and 6 (genesis delegation, MIR)
    fail, 7-18 Conway; every record length is checked by ``decodeRecordSum``.

    Haskell: ``DecCBOR (ConwayTxCert era)`` (T:713-727), ``conwayTxCertDelegDecoder``
    (T:729-778), ``shelleyTxCertDelegDecoder`` / ``poolTxCertDecoder``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:539-567).
    """
    raise NotImplementedError("m7.1.9 certs-governance")
