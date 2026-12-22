"""Conway instant stake: ``Cardano.Ledger.Conway.State.Stake``.

The stake of every staking credential that some base address in the UTxO points to,
kept up to date as outputs are created and spent. Pointer addresses carry no stake
from Conway on. The map is a ``StateMap`` (``ledger.core.state.state_map``), the
interface of decision A3's disk-backed store (VNODE-18); in memory it is a ``dict``.

Haskell: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Stake.hs
(``ConwayInstantStake`` :45-63, ``applyUTxOConwayInstantStake`` :94-117,
``resolveConwayInstantStake`` :119-125); the resolution is ``resolveActiveInstantStakeCredentials``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:225-255).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoder import VersionedDecoder, decode_map
from vibe.cardano.binary.decoding import TokenType
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, StateMap, as_state_map
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    cred_ord,
    dec_compact_coin,
    dec_credential,
    dec_credential_key,
    enc_compact_coin,
    enc_credential,
)

__all__ = ["ConwayInstantStake", "dec_conway_instant_stake", "enc_conway_instant_stake"]

_WORD64 = 2**64


@dataclass(frozen=True, slots=True)
class ConwayInstantStake:
    """``newtype ConwayInstantStake = ConwayInstantStake {cisCredentialStake :: Map ...}``.

    Invariant: no entry is zero (Stake.hs:116-118). Any ``Mapping`` given is wrapped
    in an ``InMemoryStateMap``.
    """

    cis_credential_stake: StateMap[Credential, CompactCoin]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "cis_credential_stake", as_state_map(self.cis_credential_stake, cred_ord)
        )

    @property
    def instant_stake_credentials(self) -> Mapping[Credential, CompactCoin]:
        """``instantStakeCredentialsL``."""
        return self.cis_credential_stake

    def add_instant_stake(self, utxo: UTxO) -> ConwayInstantStake:
        """``addConwayInstantStake``: ``Word64`` addition per output (Stake.hs:86-88)."""
        return self._apply(utxo, lambda old, new: (old + new) % _WORD64)

    def delete_instant_stake(self, utxo: UTxO) -> ConwayInstantStake:
        """``deleteConwayInstantStake``: ``Word64`` subtraction per output (Stake.hs:90-92).

        As in Haskell, a credential with no entry gets the output's coin (the
        ``Nothing`` branch of ``keepOrDeleteCompact`` does not apply ``f``), and the
        subtraction wraps modulo 2^64.
        """
        return self._apply(utxo, lambda old, new: (old - new) % _WORD64)

    def _apply(self, utxo: UTxO, f: Callable[[int, int], int]) -> ConwayInstantStake:
        """``applyUTxOConwayInstantStake`` (Stake.hs:94-117): one delta, applied to a copy."""
        m = self.cis_credential_stake.copy()
        m.apply_delta(self.instant_stake_delta(utxo, f))
        return ConwayInstantStake(m)

    def instant_stake_delta(
        self, utxo: UTxO, f: Callable[[int, int], int]
    ) -> dict[Credential, CompactCoin | None]:
        """The changes ``applyUTxOConwayInstantStake`` makes, as one ``StateMap`` delta.

        The fold of Stake.hs:94-117 over ``utxo``'s outputs: each output's coin is
        combined with the credential's current stake by ``f`` (``keepOrDeleteCompact``),
        a zero result deleting the entry (``None``).
        """
        current = self.cis_credential_stake
        delta: dict[Credential, CompactCoin | None] = {}
        for out in utxo.un_utxo.values():
            cred = out.staking_credential()
            if cred is None:
                continue
            new = out.coin()
            old = delta[cred] if cred in delta else current.get(cred)
            final = new if old is None else f(old.un_compact_coin, new)
            delta[cred] = None if final == 0 else CompactCoin(final)
        return delta

    def resolve_instant_stake(self, accounts: object) -> ActiveStake:
        """``resolveActiveInstantStakeCredentials`` (core Stake.hs:225-255).

        Registered credentials only. An account with instant stake contributes
        stake + balance; one without contributes its balance when non-zero. Either
        way only when it delegates to a pool.
        """
        acct_map = accounts.accounts_map  # type: ignore[attr-defined]
        stake = self.cis_credential_stake
        from vibe.cardano.ledger.state_store.ledger import active_stake

        scanned = active_stake(acct_map, stake)
        if scanned is not None:  # the VNODE-18 store: one SQL scan, already in Ord
            return ActiveStake(
                {
                    cred: StakeWithDelegation(unsafe_non_zero(CompactCoin(total)), KeyHash(pool))
                    for cred, total, pool in scanned
                }
            )
        out: dict[Credential, StakeWithDelegation] = {}
        for cred, state in acct_map.items():
            pool = state.stake_pool_delegation
            if pool is None:
                continue
            bal = state.balance.un_compact_coin
            inst = stake.get(cred)
            if inst is not None:
                total = (inst.un_compact_coin + bal) % _WORD64
                out[cred] = StakeWithDelegation(unsafe_non_zero(CompactCoin(total)), pool)
            elif bal != 0:
                out[cred] = StakeWithDelegation(unsafe_non_zero(CompactCoin(bal)), pool)
        return ActiveStake({k: out[k] for k in sorted(out, key=cred_ord)})


def dec_conway_instant_stake(d: VersionedDecoder, ix: Interns) -> ConwayInstantStake:
    """``DecShareCBOR ConwayInstantStake`` (Stake.hs:50-63).

    A map is the Conway form; a list is a ``ShelleyInstantStake`` whose credential
    part is kept (pointer stake is dropped), as when Haskell reads a Babbage state.
    """
    t = d.peek_token_type()
    if t in (TokenType.LIST_LEN, TokenType.LIST_LEN64, TokenType.LIST_LEN_INDEF):
        from vibe.cardano.ledger.eras.shelley.state import dec_shelley_instant_stake

        return ConwayInstantStake(dec_shelley_instant_stake(d, ix).sis_credential_stake)
    if ix.store is not None:
        from vibe.cardano.ledger.state_store.load import dec_map_into_store
        from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE

        return ConwayInstantStake(
            dec_map_into_store(
                d, ix.store, INSTANT_STAKE, dec_credential_key, lambda d, _k: dec_compact_coin(d)
            )
        )
    m = decode_map(d, lambda d: dec_credential(d, ix), dec_compact_coin, key=cred_ord)
    return ConwayInstantStake(InMemoryStateMap(cred_ord, m))


def enc_conway_instant_stake(e: Enc, s: ConwayInstantStake) -> None:
    """``EncCBOR ConwayInstantStake``: the newtype-derived ``Map`` encoding."""
    e.map_(s.cis_credential_stake, enc_credential, enc_compact_coin, key=cred_ord)
