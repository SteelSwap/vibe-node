"""Shelley-era ledger-state types: accounts with pointers, instant stake with pointer stake.

Shelley to Babbage keep a pointer for every registered account and count stake behind
pointer addresses; Conway dropped both. The four credential/pointer maps are
``StateMap``s (``ledger.core.state.state_map``), as the Conway ones are. These types decode the pre-Conway ledger
states (the Shelley consensus golden, and the instant stake of a Babbage state that
Conway reads back).

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/State/
(``Account.hs`` :42-124, ``Stake.hs`` :57-78, ``CertState.hs`` :77-140).
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_map,
    decode_null_strict_maybe,
    decode_record_named,
)
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import Credential, Ptr
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state.cert_state import DState, Obligations, PState
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, StateMap, as_state_map
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    cred_ord,
    dec_compact_coin,
    dec_credential,
    dec_credential_key,
    dec_dstate,
    dec_key_hash,
    dec_pstate,
    dec_ptr,
    enc_compact_coin,
    enc_credential,
    enc_dstate,
    enc_pstate,
    enc_ptr,
    ptr_ord,
)

__all__ = [
    "ShelleyAccountState",
    "ShelleyAccounts",
    "ShelleyCertState",
    "ShelleyInstantStake",
]


@dataclass(frozen=True, slots=True)
class ShelleyAccountState:
    """``[ptr, balance, deposit, pool / null]`` (Account.hs:42-79)."""

    ptr: Ptr
    balance: CompactCoin
    deposit: CompactCoin
    stake_pool_delegation: KeyHash | None


@dataclass(frozen=True, slots=True)
class ShelleyAccounts:
    """``[states, ptrs]``: accounts and the pointer index (Account.hs:96-124)."""

    sa_states: StateMap[Credential, ShelleyAccountState]
    sa_ptrs: StateMap[Ptr, Credential]

    def __post_init__(self) -> None:
        object.__setattr__(self, "sa_states", as_state_map(self.sa_states, cred_ord))
        object.__setattr__(self, "sa_ptrs", as_state_map(self.sa_ptrs, ptr_ord))

    @property
    def accounts_map(self) -> StateMap[Credential, ShelleyAccountState]:
        return self.sa_states


@dataclass(frozen=True, slots=True)
class ShelleyInstantStake:
    """``[credential stake, pointer stake]`` (Stake.hs:57-78)."""

    sis_credential_stake: StateMap[Credential, CompactCoin]
    sis_ptr_stake: StateMap[Ptr, CompactCoin]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "sis_credential_stake", as_state_map(self.sis_credential_stake, cred_ord)
        )
        object.__setattr__(self, "sis_ptr_stake", as_state_map(self.sis_ptr_stake, ptr_ord))


@dataclass(frozen=True, slots=True)
class ShelleyCertState:
    """``[pstate, dstate]`` (CertState.hs:118-140)."""

    shelley_cert_p_state: PState
    shelley_cert_d_state: DState

    @property
    def dstate(self) -> DState:
        return self.shelley_cert_d_state

    @property
    def pstate(self) -> PState:
        return self.shelley_cert_p_state

    def obligation_cert_state(self) -> Obligations:
        """``shelleyObligationCertState`` (CertState.hs:77-84)."""
        accounts = self.shelley_cert_d_state.ds_accounts.accounts_map
        stake = sum(a.deposit.un_compact_coin for a in accounts.values())
        pool = sum(
            p.sps_deposit.un_compact_coin
            for p in self.shelley_cert_p_state.ps_stake_pools.values()
        )
        return Obligations(Coin(stake), Coin(pool), Coin(0), Coin(0))


def _dec_account_state(d: VersionedDecoder, ix: Interns) -> ShelleyAccountState:
    def body(d: VersionedDecoder) -> ShelleyAccountState:
        return ShelleyAccountState(
            dec_ptr(d),
            dec_compact_coin(d),
            dec_compact_coin(d),
            decode_null_strict_maybe(d, lambda d: dec_key_hash(d, ix)),
        )

    return decode_record_named(d, "ShelleyAccountState", lambda _s: 4, body)


def _enc_account_state(e: Enc, s: ShelleyAccountState) -> None:
    e.list_len(4)
    enc_ptr(e, s.ptr)
    enc_compact_coin(e, s.balance)
    enc_compact_coin(e, s.deposit)
    e.null_maybe(s.stake_pool_delegation, lambda e, k: e.bytes_(k))


def dec_shelley_accounts(d: VersionedDecoder, ix: Interns) -> ShelleyAccounts:
    """``DecShareCBOR ShelleyAccounts`` (Account.hs:112-124)."""

    def body(d: VersionedDecoder) -> ShelleyAccounts:
        if ix.store is not None:
            from vibe.cardano.ledger.state_store.load import dec_map_into_store
            from vibe.cardano.ledger.state_store.rows import PTRS, SHELLEY_ACCOUNTS, ptr_key

            return ShelleyAccounts(
                dec_map_into_store(
                    d,
                    ix.store,
                    SHELLEY_ACCOUNTS,
                    dec_credential_key,
                    lambda d, _k: _dec_account_state(d, ix),
                ),
                dec_map_into_store(
                    d,
                    ix.store,
                    PTRS,
                    lambda d: ptr_key(dec_ptr(d)),
                    lambda d, _k: dec_credential(d),
                ),
            )
        states = decode_map(
            d, lambda d: dec_credential(d, ix), lambda d: _dec_account_state(d, ix), key=cred_ord
        )
        ptrs = decode_map(d, dec_ptr, lambda d: dec_credential(d, ix), key=ptr_ord)
        return ShelleyAccounts(InMemoryStateMap(cred_ord, states), InMemoryStateMap(ptr_ord, ptrs))

    return decode_record_named(d, "ShelleyAccounts", lambda _a: 2, body)


def enc_shelley_accounts(e: Enc, a: ShelleyAccounts) -> None:
    e.list_len(2)
    e.map_(a.sa_states, enc_credential, _enc_account_state, key=cred_ord)
    e.map_(a.sa_ptrs, enc_ptr, enc_credential, key=ptr_ord)


def dec_shelley_instant_stake(d: VersionedDecoder, ix: Interns) -> ShelleyInstantStake:
    """``DecShareCBOR ShelleyInstantStake`` (Stake.hs:72-78)."""

    def body(d: VersionedDecoder) -> ShelleyInstantStake:
        if ix.store is not None:
            from vibe.cardano.ledger.state_store.load import dec_map_into_store
            from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE, PTR_STAKE, ptr_key

            return ShelleyInstantStake(
                dec_map_into_store(
                    d,
                    ix.store,
                    INSTANT_STAKE,
                    dec_credential_key,
                    lambda d, _k: dec_compact_coin(d),
                ),
                dec_map_into_store(
                    d,
                    ix.store,
                    PTR_STAKE,
                    lambda d: ptr_key(dec_ptr(d)),
                    lambda d, _k: dec_compact_coin(d),
                ),
            )
        creds = decode_map(d, lambda d: dec_credential(d, ix), dec_compact_coin, key=cred_ord)
        ptrs = decode_map(d, dec_ptr, dec_compact_coin, key=ptr_ord)
        return ShelleyInstantStake(
            InMemoryStateMap(cred_ord, creds), InMemoryStateMap(ptr_ord, ptrs)
        )

    return decode_record_named(d, "ShelleyInstantStake", lambda _s: 2, body)


def enc_shelley_instant_stake(e: Enc, s: ShelleyInstantStake) -> None:
    e.list_len(2)
    e.map_(s.sis_credential_stake, enc_credential, enc_compact_coin, key=cred_ord)
    e.map_(s.sis_ptr_stake, enc_ptr, enc_compact_coin, key=ptr_ord)


def dec_shelley_cert_state(d: VersionedDecoder, ix: Interns) -> ShelleyCertState:
    """``DecShareCBOR ShelleyCertState`` (CertState.hs:124-140)."""

    def body(d: VersionedDecoder) -> ShelleyCertState:
        p = dec_pstate(d, ix)
        return ShelleyCertState(p, dec_dstate(d, ix, dec_shelley_accounts))

    return decode_record_named(d, "ShelleyCertState", lambda _s: 2, body)


def enc_shelley_cert_state(e: Enc, c: ShelleyCertState) -> None:
    e.list_len(2)
    enc_pstate(e, c.shelley_cert_p_state)
    enc_dstate(e, c.shelley_cert_d_state, enc_shelley_accounts)
