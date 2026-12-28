"""Shelley-era ledger-state types: accounts with pointers, instant stake with pointer stake.

Shelley to Babbage keep a pointer for every registered account and count stake behind
pointer addresses; Conway dropped both. The four credential/pointer maps are
``StateMap``s (``ledger.core.state.state_map``), as the Conway ones are. These types decode the pre-Conway ledger
states (the Shelley consensus golden, and the instant stake of a Babbage state that
Conway reads back), and SNAP resolves their instant stake, pointer stake included
(``ShelleyInstantStake.resolve_instant_stake``).

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/State/
(``Account.hs`` :42-124, ``Stake.hs`` :57-78, 104-106, 147-172, ``CertState.hs`` :77-140).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_map,
    decode_null_strict_maybe,
    decode_record_named,
)
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_null_maybe
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import Ptr, cred_ord
from vibe.cardano.ledger.core.state.cert_state import DState, Obligations, PState
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, StateMap, as_state_map
from vibe.cardano.ledger.core.state_codec import (
    Interns,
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

_WORD64 = 1 << 64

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

    @property
    def instant_stake_credentials(self) -> StateMap[Credential, CompactCoin]:
        """``shelleyInstantStakeCredentialsL`` (Shelley/State/Stake.hs:104-106)."""
        return self.sis_credential_stake

    def add_instant_stake(self, utxo: Any) -> ShelleyInstantStake:
        """``addShelleyInstantStake``: ``Word64`` addition per output (Shelley/State/Stake.hs:108-110)."""
        return self._apply(utxo, lambda old, new: (old + new) % _WORD64)

    def delete_instant_stake(self, utxo: Any) -> ShelleyInstantStake:
        """``deleteShelleyInstantStake``: ``Word64`` subtraction per output (Stake.hs:112-114)."""
        return self._apply(utxo, lambda old, new: (old - new) % _WORD64)

    def _apply(self, utxo: Any, f: Any) -> ShelleyInstantStake:
        """``applyUTxOShelleyInstantStake`` (Shelley/State/Stake.hs:116-146).

        A pointer address adds its coin under its ``Ptr``, a base address under its
        staking credential; enterprise and bootstrap addresses add nothing. A zero
        result deletes the entry (``keepOrDeleteCompact``; a new entry of zero is
        not added).
        """
        from vibe.cardano.ledger.core.address import ShelleyAddr, decode_addr
        from vibe.cardano.ledger.core.credential import StakeRefBase, StakeRefPtr

        creds = dict(self.sis_credential_stake.items())
        ptrs = dict(self.sis_ptr_stake.items())
        for out in utxo.un_utxo.values():
            new = out.coin()
            target: dict[Any, CompactCoin] | None = None
            key: Any = None
            cred = out.staking_credential()
            if cred is not None:
                target, key = creds, cred
            else:
                raw = out.compact_addr()
                if raw and raw[0] >> 4 in (4, 5):  # a pointer address (header types 4, 5)
                    addr = decode_addr(raw)
                    if isinstance(addr, ShelleyAddr) and isinstance(addr.stake, StakeRefPtr):
                        target, key = ptrs, addr.stake.ptr
                    elif isinstance(addr, ShelleyAddr) and isinstance(addr.stake, StakeRefBase):
                        target, key = creds, addr.stake.credential
            if target is None:
                continue
            old = target.get(key)
            final = new if old is None else f(old.un_compact_coin, new)
            if final == 0:
                target.pop(key, None)
            else:
                target[key] = CompactCoin(final)
        return ShelleyInstantStake(creds, ptrs)

    def resolve_instant_stake(self, accounts: ShelleyAccounts) -> ActiveStake:
        """``resolveShelleyInstantStake`` (Shelley/State/Stake.hs:147-172).

        ``resolveActiveInstantStakeCredentials`` (core Stake.hs:220-246) first: a
        registered credential delegated to a pool contributes its instant stake plus its
        balance, or its balance alone when non-zero (whether the pool is registered does
        not matter). Then each pointer's stake goes to the credential its pointer names
        (``saPtrs``), when that credential is registered and delegated to a pool, even
        if it had no stake so far. Sums are ``Word64`` (``CompactForm Coin``).
        """
        states = accounts.sa_states
        stake = self.sis_credential_stake
        out: dict[Credential, tuple[int, KeyHash]] = {}
        for cred, state in states.items():
            pool = state.stake_pool_delegation
            if pool is None:
                continue
            bal = state.balance.un_compact_coin
            inst = stake.get(cred)
            if inst is not None:
                out[cred] = ((inst.un_compact_coin + bal) % _WORD64, pool)
            elif bal != 0:
                out[cred] = (bal, pool)
        for ptr, coin in self.sis_ptr_stake.items():  # addPtrStake (Stake.hs:162-172)
            cred = accounts.sa_ptrs.get(ptr)
            if cred is None:
                continue
            state = states.get(cred)
            if state is None or state.stake_pool_delegation is None:
                continue
            old = out.get(cred)
            c = coin.un_compact_coin
            out[cred] = (c if old is None else (old[0] + c) % _WORD64, state.stake_pool_delegation)
        return ActiveStake(
            {
                k: StakeWithDelegation(unsafe_non_zero(CompactCoin(out[k][0])), out[k][1])
                for k in sorted(out, key=cred_ord)
            }
        )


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


def _enc_account_state(e: Encoder, s: ShelleyAccountState) -> None:
    e.encode_list_len(4)
    enc_ptr(e, s.ptr)
    enc_compact_coin(e, s.balance)
    enc_compact_coin(e, s.deposit)
    encode_null_maybe(e, lambda e, k: e.encode_bytes(k), s.stake_pool_delegation)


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


def enc_shelley_accounts(e: Encoder, a: ShelleyAccounts) -> None:
    e.encode_list_len(2)
    encode_map(e, enc_credential, _enc_account_state, a.sa_states, key=cred_ord)
    encode_map(e, enc_ptr, enc_credential, a.sa_ptrs, key=ptr_ord)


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


def enc_shelley_instant_stake(e: Encoder, s: ShelleyInstantStake) -> None:
    e.encode_list_len(2)
    encode_map(e, enc_credential, enc_compact_coin, s.sis_credential_stake, key=cred_ord)
    encode_map(e, enc_ptr, enc_compact_coin, s.sis_ptr_stake, key=ptr_ord)


def dec_shelley_cert_state(d: VersionedDecoder, ix: Interns) -> ShelleyCertState:
    """``DecShareCBOR ShelleyCertState`` (CertState.hs:124-140)."""

    def body(d: VersionedDecoder) -> ShelleyCertState:
        p = dec_pstate(d, ix)
        return ShelleyCertState(p, dec_dstate(d, ix, dec_shelley_accounts))

    return decode_record_named(d, "ShelleyCertState", lambda _s: 2, body)


def enc_shelley_cert_state(e: Encoder, c: ShelleyCertState) -> None:
    e.encode_list_len(2)
    enc_pstate(e, c.shelley_cert_p_state)
    enc_dstate(e, c.shelley_cert_d_state, enc_shelley_accounts)
