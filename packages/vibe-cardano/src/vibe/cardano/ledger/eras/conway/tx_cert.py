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

Placeholders: ``Coin`` and ``EpochNo`` are ``int`` (the DELEG/POOL rules build and
read them as ``int``). ``StakePoolParams`` is the ledger state contract's
(``ledger/core/state/stake_pool.py``, ``Cardano.Ledger.State.StakePool``).

The deposit and refund folds of a certificate sequence (``getTotalDepositsTxCerts``,
``getTotalRefundsTxCerts``: ``conwayTotalDepositsTxCerts`` and
``conwayTotalRefundsTxCerts`` over Shelley's, T:863-904) are here too (m7.4.9a); the UTXO
rule's deposit pot (``updateUTxOStateDeposits``) and value conservation read them through
``ConwayTxBody``'s ``getTotalDepositsTxBody``/``getTotalRefundsTxBody``.

``decode_conway_tx_cert`` (m7.1.9) decodes on the caller's ``Decoder`` at the
caller's version, so the transaction-body decoder (m7.1.11) can run it on the
memoised body's key-4 slice and get Haskell's failure offsets. Its leaf decoders are
imported when it runs (contracts import only contracts at import time):
``decode_credential`` (m7.1.4), the governance ``_wire`` leaves (``dec_drep``,
``dec_anchor``, ``dec_key_hash``) and ``state_codec.dec_stake_pool_params_flat``.

The encoder, ``EncCBOR (ConwayTxCert era)`` (T:783-787), is m7.1.9's
``encode_conway_tx_cert`` in ``governance/_wire.py`` with the other wire-type encoders
(no contract declares it, and the writer's ``Encoder`` is not a contract type).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.core_types import Credential, KeyHash, ScriptHash
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams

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

    The pool parameters are flattened into the certificate's array
    (``[3, operator, vrf, pledge, cost, margin, account, owners, relays, metadata]``).
    """

    params: StakePoolParams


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
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:539-567),
    ``decodeStakePoolParamsFlat``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:731-760).

    The fields are read as Haskell reads them: ``decCBOR @(Credential _)``
    (``decode_credential``), ``decCBOR @Coin`` and ``decCBOR @EpochNo``
    (``decodeWord64``), ``decCBOR @(KeyHash StakePool)`` (28 bytes), ``decCBOR @DRep``,
    and ``decodeNullStrictMaybe decCBOR`` for the anchors. The pool metadata hash is
    any byte string: its size is POOL's check, not the decoder's.
    """
    # Implementation modules, imported when the decoder runs (contract import rule).
    from vibe.cardano.binary.coders import invalid_key
    from vibe.cardano.binary.decoder import decode_null_strict_maybe, decode_record_sum
    from vibe.cardano.ledger.core.credential import decode_credential
    from vibe.cardano.ledger.core.state_codec import dec_stake_pool_params_flat
    from vibe.cardano.ledger.eras.conway.governance._wire import (
        dec_anchor,
        dec_drep,
        dec_key_hash,
    )

    # ``invalidKey`` inside ``decodeRecordSum``'s body names its result type.
    type_rep = "(Int,(ConwayTxCert ConwayEra))"

    def coin(d: Decoder) -> int:
        return d.decode_word64()  # Coin.hs:107-112

    def anchor(d: Decoder) -> Anchor | None:
        return decode_null_strict_maybe(d, dec_anchor)

    def shelley_deleg(d: Decoder, tag: int) -> tuple[int, ConwayTxCert]:
        # shelleyTxCertDelegDecoder (Shelley/TxCert.hs:543-555); Conway's
        # RegTxCert/UnRegTxCert/DelegStakeTxCert patterns (T:441-455).
        cred = decode_credential(d)
        if tag == 0:
            return 2, ConwayRegCert(cred, None)
        if tag == 1:
            return 2, ConwayUnRegCert(cred, None)
        return 3, ConwayDelegCert(cred, DelegStake(dec_key_hash(d)))

    def pool(d: Decoder, tag: int) -> tuple[int, ConwayTxCert]:
        # poolTxCertDecoder (Shelley/TxCert.hs:557-567).
        if tag == 3:
            n, params = dec_stake_pool_params_flat(d)
            return 1 + n, RegPool(params)
        pool_id = dec_key_hash(d)
        return 3, RetirePool(pool_id, d.decode_word64())

    def conway(d: Decoder, tag: int) -> tuple[int, ConwayTxCert]:
        # conwayTxCertDelegDecoder (T:729-778).
        if tag in (7, 8):
            cred = decode_credential(d)
            deposit = coin(d)
            if tag == 7:
                return 3, ConwayRegCert(cred, deposit)
            return 3, ConwayUnRegCert(cred, deposit)
        if tag == 9:
            cred = decode_credential(d)
            return 3, ConwayDelegCert(cred, DelegVote(dec_drep(d)))
        if tag == 10:
            cred = decode_credential(d)
            pool_id = dec_key_hash(d)
            return 4, ConwayDelegCert(cred, DelegStakeVote(pool_id, dec_drep(d)))
        if tag in (11, 12, 13):
            cred = decode_credential(d)
            delegatee: Delegatee
            if tag == 11:
                delegatee = DelegStake(dec_key_hash(d))
            elif tag == 12:
                delegatee = DelegVote(dec_drep(d))
            else:
                pool_id = dec_key_hash(d)
                delegatee = DelegStakeVote(pool_id, dec_drep(d))
            return (5 if tag == 13 else 4), ConwayRegDelegCert(cred, delegatee, coin(d))
        if tag == 14:
            cold = decode_credential(d)
            return 3, ConwayAuthCommitteeHotKey(cold, decode_credential(d))
        if tag == 15:
            cold = decode_credential(d)
            return 3, ConwayResignCommitteeColdKey(cold, anchor(d))
        if tag == 16:
            cred = decode_credential(d)
            deposit = coin(d)
            return 4, ConwayRegDRep(cred, deposit, anchor(d))
        if tag == 17:
            cred = decode_credential(d)
            return 3, ConwayUnRegDRep(cred, coin(d))
        if tag == 18:
            cred = decode_credential(d)
            return 3, ConwayUpdateDRep(cred, anchor(d))
        invalid_key(tag, type_rep)

    def by_tag(d: Decoder, tag: int) -> tuple[int, ConwayTxCert]:
        if tag < 3:
            return shelley_deleg(d, tag)
        if tag < 5:
            return pool(d, tag)
        if tag == 5:
            d.fail("Genesis delegation certificates are no longer supported")
        if tag == 6:
            d.fail("MIR certificates are no longer supported")
        return conway(d, tag)

    return decode_record_sum(d, "ConwayTxCert", by_tag)


# ---------------------------------------------------------------------------
# Deposits and refunds of a certificate sequence (EraTxCert, T:138-150, 863-904)
# ---------------------------------------------------------------------------


def lookup_reg_stake_tx_cert(cert: ConwayTxCert) -> Credential | None:
    """``lookupRegStakeTxCert`` of ``EraTxCert ConwayEra`` (T:138-142).

    The registered credential of ``RegTxCert`` / ``RegDepositTxCert`` (``ConwayRegCert``,
    with or without a deposit) and ``RegDepositDelegTxCert`` (``ConwayRegDelegCert``).
    """
    if isinstance(cert, (ConwayRegCert, ConwayRegDelegCert)):
        return cert.credential
    return None


def lookup_unreg_stake_tx_cert(cert: ConwayTxCert) -> Credential | None:
    """``lookupUnRegStakeTxCert`` of ``EraTxCert ConwayEra`` (T:143-146): ``ConwayUnRegCert``."""
    return cert.credential if isinstance(cert, ConwayUnRegCert) else None


def shelley_total_deposits_tx_certs(
    pp: Any, is_reg_pool_registered: Callable[[KeyHash], bool], certs: Iterable[ConwayTxCert]
) -> Coin:
    """The key and pool deposits a certificate sequence takes.

    ``numKeys <×> ppKeyDeposit <+> numNewRegPoolCerts <×> ppPoolDeposit``: the key deposit
    *parameter* for every registration (``isRegStakeTxCert``), and the pool deposit for
    each pool that is neither registered nor registered earlier in ``certs``.

    Haskell: ``shelleyTotalDepositsTxCerts``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:670-690).
    """
    from vibe.cardano.ledger.core.coin import Coin

    num_keys = 0
    new_pools: set[KeyHash] = set()
    for c in certs:
        if lookup_reg_stake_tx_cert(c) is not None:
            num_keys += 1
        elif isinstance(c, RegPool):
            pid = c.params.spp_id
            if not (is_reg_pool_registered(pid) or pid in new_pools):
                new_pools.add(pid)
    return Coin(
        num_keys * pp.cpp_key_deposit.un_compact_coin
        + len(new_pools) * pp.cpp_pool_deposit.un_compact_coin
    )


def shelley_total_refunds_tx_certs(
    pp: Any, lookup_deposit: Callable[[Credential], Coin | None], certs: Iterable[ConwayTxCert]
) -> Coin:
    """The key-deposit refunds of a certificate sequence.

    A left fold keeping the credentials registered so far in ``certs``: an
    unregistration of one of them refunds the key deposit *parameter* (and forgets it);
    otherwise it refunds the deposit ``lookup_deposit`` finds for the credential.

    Haskell: ``shelleyTotalRefundsTxCerts``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:692-720).
    """
    from vibe.cardano.ledger.core.coin import Coin

    key_deposit = pp.cpp_key_deposit.un_compact_coin
    reg_creds: set[Credential] = set()
    total = 0
    for c in certs:
        k = lookup_reg_stake_tx_cert(c)
        if k is not None:
            reg_creds.add(k)
            continue
        cred = lookup_unreg_stake_tx_cert(c)
        if cred is None:
            continue
        if cred in reg_creds:
            reg_creds.discard(cred)
            total += key_deposit
            continue
        deposit = lookup_deposit(cred)
        if deposit is not None:
            total += deposit.un_coin
    return Coin(total)


def conway_d_rep_deposits_tx_certs(pp: Any, certs: Iterable[ConwayTxCert]) -> Coin:
    """``nDReps <×> ppDRepDeposit``: the DRep deposit parameter per ``RegDRepTxCert``.

    Haskell: ``conwayDRepDepositsTxCerts`` (T:874-883).
    """
    from vibe.cardano.ledger.core.coin import Coin

    n = sum(1 for c in certs if isinstance(c, ConwayRegDRep))
    return Coin(n * pp.cpp_d_rep_deposit.un_compact_coin)


def conway_d_rep_refunds_tx_certs(certs: Iterable[ConwayTxCert]) -> Coin:
    """The refund each ``UnRegDRepTxCert`` names (its own field).

    Haskell: ``conwayDRepRefundsTxCerts`` (T:898-904).
    """
    from vibe.cardano.ledger.core.coin import Coin

    return Coin(sum(c.deposit for c in certs if isinstance(c, ConwayUnRegDRep)))


def conway_total_deposits_tx_certs(
    pp: Any, is_reg_pool_registered: Callable[[KeyHash], bool], certs: Iterable[ConwayTxCert]
) -> Coin:
    """``getTotalDepositsTxCerts`` of ``EraTxCert ConwayEra``: Shelley's plus the DRep deposits.

    Haskell: ``conwayTotalDepositsTxCerts`` (T:863-872).
    """
    cs = tuple(certs)
    return shelley_total_deposits_tx_certs(
        pp, is_reg_pool_registered, cs
    ) + conway_d_rep_deposits_tx_certs(pp, cs)


def conway_total_refunds_tx_certs(
    pp: Any, lookup_deposit: Callable[[Credential], Coin | None], certs: Iterable[ConwayTxCert]
) -> Coin:
    """``getTotalRefundsTxCerts`` of ``EraTxCert ConwayEra``: Shelley's plus the DRep refunds.

    Haskell: ``conwayTotalRefundsTxCerts`` (T:885-896).
    """
    cs = tuple(certs)
    return shelley_total_refunds_tx_certs(pp, lookup_deposit, cs) + conway_d_rep_refunds_tx_certs(
        cs
    )
