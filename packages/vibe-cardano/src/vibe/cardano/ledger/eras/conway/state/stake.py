"""Conway instant stake: ``Cardano.Ledger.Conway.State.Stake``.

The stake of every staking credential that some base address in the UTxO points to,
kept up to date as outputs are created and spent. Pointer addresses carry no stake
from Conway on.

Haskell: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Stake.hs
(``ConwayInstantStake`` :45-63, ``applyUTxOConwayInstantStake`` :94-117,
``resolveConwayInstantStake`` :119-125); the resolution is ``resolveActiveInstantStakeCredentials``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Stake.hs:225-255).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

import immutables

from vibe.cardano.binary.decoder import VersionedDecoder, decode_map
from vibe.cardano.binary.decoding import TokenType
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    cred_ord,
    dec_compact_coin,
    dec_credential,
    enc_compact_coin,
    enc_credential,
)

__all__ = ["ConwayInstantStake", "dec_conway_instant_stake", "enc_conway_instant_stake"]

_WORD64 = 2**64


@dataclass(frozen=True, slots=True)
class ConwayInstantStake:
    """``newtype ConwayInstantStake = ConwayInstantStake {cisCredentialStake :: Map ...}``.

    Invariant: no entry is zero (Stake.hs:116-118).
    """

    cis_credential_stake: Mapping[Credential, CompactCoin]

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
        """``applyUTxOConwayInstantStake`` (Stake.hs:94-117)."""
        m = self.cis_credential_stake
        hamt = m if isinstance(m, immutables.Map) else immutables.Map(m)
        with hamt.mutate() as mm:
            for out in utxo.un_utxo.values():
                cred = out.staking_credential()
                if cred is None:
                    continue
                new = out.coin()
                old = mm.get(cred)
                final = new if old is None else f(old.un_compact_coin, new)
                if final == 0:
                    if old is not None:
                        del mm[cred]
                else:
                    mm[cred] = CompactCoin(final)
            hamt = mm.finish()
        return ConwayInstantStake(hamt)

    def resolve_instant_stake(self, accounts: object) -> ActiveStake:
        """``resolveActiveInstantStakeCredentials`` (core Stake.hs:225-255).

        Registered credentials only. An account with instant stake contributes
        stake + balance; one without contributes its balance when non-zero. Either
        way only when it delegates to a pool.
        """
        acct_map = accounts.accounts_map  # type: ignore[attr-defined]
        out: dict[Credential, StakeWithDelegation] = {}
        stake = self.cis_credential_stake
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
    m = decode_map(d, lambda d: dec_credential(d, ix), dec_compact_coin, key=cred_ord)
    return ConwayInstantStake(immutables.Map(m))


def enc_conway_instant_stake(e: Enc, s: ConwayInstantStake) -> None:
    """``EncCBOR ConwayInstantStake``: the newtype-derived ``Map`` encoding."""
    e.map_(s.cis_credential_stake, enc_credential, enc_compact_coin, key=cred_ord)
