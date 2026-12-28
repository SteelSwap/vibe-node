"""Conway certificate state: ``Cardano.Ledger.Conway.State.CertState``.

Haskell: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/CertState.hs
(``ConwayCertState`` :56-60, ``conwayObligationCertState`` :108-113, codec :142-167),
and the ``EraCertState ConwayEra`` deposit methods (:117-136): ``certsTotalDepositsTxBody
= conwayCertsTotalDepositsTxBody`` and ``certsTotalRefundsTxBody =
shelleyCertsTotalRefundsTxBody``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import VersionedDecoder, decode_record_named
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.cert_state import DState, Obligations, PState
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    dec_dstate,
    dec_pstate,
    enc_dstate,
    enc_pstate,
)
from vibe.cardano.ledger.eras.conway.state.account import dec_conway_accounts, enc_conway_accounts
from vibe.cardano.ledger.eras.conway.state.vstate import VState, dec_vstate, enc_vstate

__all__ = [
    "ConwayCertState",
    "certs_total_deposits_tx_body",
    "certs_total_refunds_tx_body",
    "dec_conway_cert_state",
    "enc_conway_cert_state",
]


@dataclass(frozen=True, slots=True)
class ConwayCertState:
    """Voting, pool and delegation state; encoded ``[vstate, pstate, dstate]``."""

    conway_cert_v_state: VState
    conway_cert_p_state: PState
    conway_cert_d_state: DState

    @property
    def dstate(self) -> DState:
        """``certDStateL``."""
        return self.conway_cert_d_state

    @property
    def pstate(self) -> PState:
        """``certPStateL``."""
        return self.conway_cert_p_state

    @property
    def vstate(self) -> VState:
        """``certVStateL``."""
        return self.conway_cert_v_state

    def obligation_cert_state(self) -> Obligations:
        """``conwayObligationCertState``: account, pool and DRep deposits.

        ``shelleyObligationCertState`` (Shelley/State/CertState.hs:77-84) plus the DRep
        deposits (Conway/State/CertState.hs:108-113).
        """
        accounts = self.conway_cert_d_state.ds_accounts.accounts_map
        stake = sum(a.deposit.un_compact_coin for a in accounts.values())
        pool = sum(
            p.sps_deposit.un_compact_coin for p in self.conway_cert_p_state.ps_stake_pools.values()
        )
        drep = sum(
            s.drep_deposit.un_compact_coin for s in self.conway_cert_v_state.vs_dreps.values()
        )
        return Obligations(Coin(stake), Coin(pool), Coin(drep), Coin(0))


def dec_conway_cert_state(d: VersionedDecoder, ix: Interns) -> ConwayCertState:
    """``DecShareCBOR ConwayCertState`` (CertState.hs:149-167)."""

    def body(d: VersionedDecoder) -> ConwayCertState:
        v = dec_vstate(d, ix)
        p = dec_pstate(d, ix)
        return ConwayCertState(v, p, dec_dstate(d, ix, dec_conway_accounts))

    return decode_record_named(d, "ConwayCertState", lambda _s: 3, body)


def enc_conway_cert_state(e: Encoder, c: ConwayCertState) -> None:
    """``EncCBOR ConwayCertState`` (CertState.hs:142-147): vstate, pstate, dstate."""
    e.encode_list_len(3)
    enc_vstate(e, c.conway_cert_v_state)
    enc_pstate(e, c.conway_cert_p_state)
    enc_dstate(e, c.conway_cert_d_state, enc_conway_accounts)


def certs_total_deposits_tx_body(pp: Any, cert_state: ConwayCertState, body: Any) -> Coin:
    """``certsTotalDepositsTxBody`` of ``EraCertState ConwayEra``: the body's deposits.

    ``conwayCertsTotalDepositsTxBody pp ConwayCertState {conwayCertPState} =
    getTotalDepositsTxBody pp (`Map.member` psStakePools conwayCertPState)``
    (CertState.hs:117-121); ``body`` is a
    :class:`~vibe.cardano.ledger.eras.conway.tx_body.ConwayTxBody`.
    """
    from vibe.cardano.ledger.eras.conway.tx_body import conway_total_deposits_tx_body

    pools = cert_state.conway_cert_p_state.ps_stake_pools
    return conway_total_deposits_tx_body(pp, lambda kh: kh in pools, body)


def certs_total_refunds_tx_body(pp: Any, accounts: Any, body: Any) -> Coin:
    """``certsTotalRefundsTxBody`` of ``EraCertState ConwayEra``: the body's refunds.

    ``shelleyCertsTotalRefundsTxBody pp accounts = getTotalRefundsTxBody pp
    (`lookupAccountDeposit` accounts)``
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/State/CertState.hs:91-94).
    """
    from vibe.cardano.ledger.core.state.account import lookup_account_deposit
    from vibe.cardano.ledger.eras.conway.tx_body import conway_total_refunds_tx_body

    return conway_total_refunds_tx_body(
        pp, lambda cred: lookup_account_deposit(cred, accounts), body
    )
