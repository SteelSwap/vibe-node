"""A small Imp-style harness for the certificate transcriptions (M7.4.10, M7.4.11).

Haskell's Imp tests submit whole transactions and compare the ``ApplyTxError``'s
failures. CERTS, CERT, DELEG, POOL and GOVCERT are vibe's; LEDGER and MEMPOOL are
M7.4.21's, so ``Imp.submit`` and ``Imp.submit_tx`` run the transaction through the
test-only stand-ins of ``vibe.tools.oracle.certs_standin`` (MEMPOOL and LEDGER around
vibe's CERTS and GOV) and the failures come in Haskell's ``ApplyTxError`` order. A
certificate failure is given as its ``DelegFailure`` / ``PoolFailure`` /
``GovCertFailure`` (the ``ConwayCertsFailure (CertFailure ...)`` around it is the same for
all); a LEDGER failure (a withdrawal check, a GOV failure) as itself. A transaction with
any failure leaves the state unchanged, as a rejected transaction does. ``pass_epoch`` is
SNAP and POOLREAP (``_boundary.boundary``); no reward update runs, so a balance a reward
would pay is set directly.

The protocol parameters are the Imp test genesis's where these rules read them
(eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/ImpTest.hs:901-911: key deposit
2 ADA, pool deposit 500 ADA, eMax 18, minPoolCost 340 ADA; DRep deposit 1 ADA); the
network is Testnet.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.core_types import Credential, KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import EpochInterval, ProtVer, UnitInterval
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj
from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import with_cert_state
from vibe.tools.oracle.certs_standin import (
    ConwayCertsFailure,
    DelegFailure,
    GovCertFailure,
    LedgerSignal,
    PoolFailure,
    apply_certs,
    apply_ledger,
)

from ..shelley._boundary import base_nes, boundary

__all__ = ["DelegFailure", "GovCertFailure", "Imp", "PoolFailure"]

KEY_DEPOSIT = 2_000_000
POOL_DEPOSIT = 500_000_000
MIN_POOL_COST = 340_000_000
E_MAX = 18
DREP_DEPOSIT = 1_000_000


def kh(n: int) -> KeyHash:
    return KeyHash(bytes([n]) * 28)


def vrf(n: int) -> VRFVerKeyHash:
    return VRFVerKeyHash(bytes([n]) * 32)


def cred(n: int) -> Credential:
    return key_hash_obj(kh(n))


@dataclass
class Imp:
    """An Imp-like test state: a Conway ``NewEpochState`` at protocol version ``pv``."""

    pv: int
    nes: Any = None
    events: list[Any] = field(default_factory=list)
    committee: Any = None
    proposals: Any = None
    _fresh: int = 100

    def __post_init__(self) -> None:
        if self.nes is None:
            nes = base_nes()
            es = nes.nes_es
            us = es.es_l_state.ls_utxo_state
            gov = us.utxos_gov_state
            pp = dataclasses.replace(
                gov.cgs_cur_pparams,
                cpp_protocol_version=ProtVer(self.pv, 0),
                cpp_key_deposit=CompactCoin(KEY_DEPOSIT),
                cpp_pool_deposit=CompactCoin(POOL_DEPOSIT),
                cpp_min_pool_cost=CompactCoin(MIN_POOL_COST),
                cpp_e_max=EpochInterval(E_MAX),
                cpp_d_rep_deposit=CompactCoin(DREP_DEPOSIT),
            )
            us2 = dataclasses.replace(
                us, utxos_gov_state=dataclasses.replace(gov, cgs_cur_pparams=pp)
            )
            ls2 = dataclasses.replace(es.es_l_state, ls_utxo_state=us2)
            self.nes = dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls2))

    # -- state access ---------------------------------------------------------------

    @property
    def pparams(self) -> Any:
        return self.nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams

    @property
    def cert_state(self) -> Any:
        return self.nes.nes_es.es_l_state.ls_cert_state

    @property
    def pstate(self) -> Any:
        return self.cert_state.pstate

    @property
    def accounts(self) -> Any:
        return self.cert_state.dstate.ds_accounts.accounts_map

    @property
    def dreps(self) -> Any:
        return self.cert_state.vstate.vs_dreps

    @property
    def epoch(self) -> int:
        return self.nes.nes_el

    def set_cert_state(self, cs: Any) -> None:
        es = self.nes.nes_es
        ls = dataclasses.replace(es.es_l_state, ls_cert_state=cs)
        self.nes = dataclasses.replace(self.nes, nes_es=dataclasses.replace(es, es_l_state=ls))

    def fresh_key_hash(self) -> KeyHash:
        self._fresh += 1
        return KeyHash(self._fresh.to_bytes(2, "big") * 14)

    def fresh_vrf(self) -> VRFVerKeyHash:
        self._fresh += 1
        return VRFVerKeyHash(self._fresh.to_bytes(2, "big") * 16)

    def fresh_cred(self) -> Credential:
        return key_hash_obj(self.fresh_key_hash())

    # -- transactions ---------------------------------------------------------------

    def run(self, certs: Sequence[Any]) -> tuple[Any, tuple[Any, ...]]:
        """The certificate fold over the current state: ``(state, failures)``."""
        cs, failures, self.events = apply_certs(
            self.pparams,
            self.epoch,
            self.cert_state,
            certs,
            committee=self.committee,
            proposals=self.proposals,
        )
        return cs, tuple(_inner(f) for f in failures)

    def run_tx(self, **body: Any) -> tuple[Any, Any, tuple[Any, ...]]:
        """A whole transaction (``LedgerSignal`` fields) over the current state:
        ``(cert state, proposals, failures)``.
        """
        cs, props, failures, self.events = apply_ledger(
            self.pparams,
            self.epoch,
            self.cert_state,
            LedgerSignal(**body),
            committee=self.committee,
            proposals=self.proposals,
        )
        return cs, props, tuple(_inner(f) for f in failures)

    def submit_tx(self, **body: Any) -> None:
        """``submitTx_`` of a whole transaction."""
        cs, props, failures = self.run_tx(**body)
        assert failures == (), failures
        self.set_cert_state(cs)
        self.proposals = props

    def submit_failing_tx(self, expected: Sequence[Any], **body: Any) -> None:
        """``submitFailingTx`` of a whole transaction: exactly these failures."""
        _, _, failures = self.run_tx(**body)
        assert list(failures) == list(expected), failures

    def submit(self, *certs: Any) -> None:
        """``submitTx_``: the certificates must all pass; the state moves on."""
        cs, failures = self.run(certs)
        assert failures == (), failures
        self.set_cert_state(cs)

    def submit_failing(self, certs: Sequence[Any], expected: Sequence[Any]) -> None:
        """``submitFailingTx``: exactly these failures; the state is unchanged."""
        _, failures = self.run(certs)
        assert list(failures) == list(expected), failures

    def pass_epoch(self, n: int = 1) -> None:
        for _ in range(n):
            self.nes, _ = boundary(self.nes)

    # -- set-up helpers -----------------------------------------------------------------

    def account_address(self, c: Credential, network: int = 0) -> AccountAddress:
        return AccountAddress(network, AccountId(c))

    def register_stake_credential(self, c: Credential) -> AccountAddress:
        """``registerStakeCredential``: a ``RegDepositTxCert`` with the current key deposit."""
        from vibe.cardano.ledger.eras.conway.tx_cert import ConwayRegCert

        self.submit(ConwayRegCert(c, self.pparams.cpp_key_deposit.un_compact_coin))
        return self.account_address(c)

    def register_account_address(self) -> AccountAddress:
        """``registerAccountAddress``: a fresh registered account."""
        return self.register_stake_credential(self.fresh_cred())

    def pool_params(
        self,
        pool: KeyHash,
        vrf_hash: VRFVerKeyHash | None = None,
        account: AccountAddress | None = None,
        *,
        cost: int = MIN_POOL_COST,
        owners: Sequence[KeyHash] = (),
        metadata: Any = None,
    ) -> StakePoolParams:
        """``freshPoolParams`` (ImpTest.hs:2276-2299) with the cost at its minimum."""
        margin = UnitInterval.bound_rational(0)
        assert margin is not None
        return StakePoolParams(
            spp_id=pool,
            spp_vrf=self.fresh_vrf() if vrf_hash is None else vrf_hash,
            spp_bls_key=None,
            spp_pledge=Coin(0),
            spp_cost=Coin(cost),
            spp_margin=margin,
            spp_account_address=self.register_account_address() if account is None else account,
            spp_owners=frozenset(owners),
            spp_relays=(),
            spp_metadata=metadata,
        )

    def register_pool_params(self, pps: StakePoolParams) -> None:
        from vibe.cardano.ledger.eras.conway.tx_cert import RegPool

        self.submit(RegPool(pps))

    def register_new_pool(self) -> tuple[KeyHash, VRFVerKeyHash]:
        """``registerNewPool`` (Shelley Imp/PoolSpec.hs:558-562)."""
        pool, v = self.fresh_key_hash(), self.fresh_vrf()
        self.register_pool_params(self.pool_params(pool, v))
        assert self.pstate.ps_stake_pools[pool].sps_vrf == v
        return pool, v

    def register_pool(self, pool: KeyHash) -> None:
        """``registerPool`` (ImpTest.hs:2301-2305)."""
        self.register_pool_params(self.pool_params(pool))

    def register_drep(self, c: Credential | None = None) -> Credential:
        """``registerDRep``: a ``RegDRepTxCert`` with the current DRep deposit (GOVCERT)."""
        from vibe.cardano.ledger.eras.conway.tx_cert import ConwayRegDRep

        c = self.fresh_cred() if c is None else c
        self.submit(ConwayRegDRep(c, self.pparams.cpp_d_rep_deposit.un_compact_coin, None))
        return c

    def unregister_drep(self, c: Credential) -> None:
        """``unRegisterDRep``: an ``UnRegDRepTxCert`` refunding the paid deposit (GOVCERT)."""
        from vibe.cardano.ledger.eras.conway.tx_cert import ConwayUnRegDRep

        self.submit(ConwayUnRegDRep(c, self.dreps[c].drep_deposit.un_compact_coin))

    def set_balance(self, c: Credential, balance: int) -> None:
        """The balance a reward update would have paid (no RUPD runs here)."""
        cs = self.cert_state
        accounts = cs.dstate.ds_accounts
        st = accounts.accounts_map[c]
        accounts2 = accounts.with_delta({c: dataclasses.replace(st, balance=CompactCoin(balance))})
        self.set_cert_state(
            with_cert_state(cs, dstate=dataclasses.replace(cs.dstate, ds_accounts=accounts2))
        )

    # -- expectations ---------------------------------------------------------------------

    def delegated_pool(self, c: Credential) -> KeyHash | None:
        st = self.accounts.get(c)
        return None if st is None else st.stake_pool_delegation

    def delegated_vote(self, c: Credential) -> Any:
        st = self.accounts.get(c)
        return None if st is None else st.drep_delegation

    def pool_delegs(self, pool: KeyHash) -> frozenset[Credential] | None:
        sps = self.pstate.ps_stake_pools.get(pool)
        return None if sps is None else frozenset(sps.sps_delegators)

    def drep_delegs(self, drep: Credential) -> frozenset[Credential] | None:
        st = self.dreps.get(drep)
        return None if st is None else frozenset(st.drep_delegs)

    def vrfs(self) -> frozenset[VRFVerKeyHash]:
        return frozenset(self.pstate.ps_vrf_key_hashes)

    def expect_vrfs(self, *vrfs: VRFVerKeyHash) -> None:
        """``expectVRFs`` (PoolSpec.hs:586-588): checked from PV 11 only."""
        if self.pv >= 11:
            assert self.vrfs() == frozenset(vrfs)


def _inner(f: Any) -> Any:
    """A certificate failure without its ``ConwayCertsFailure (CertFailure ...)``."""
    return f.failure.failure if isinstance(f, ConwayCertsFailure) else f
