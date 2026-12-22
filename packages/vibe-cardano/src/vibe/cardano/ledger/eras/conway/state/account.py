"""Conway accounts: ``Cardano.Ledger.Conway.State.Account``.

``ConwayAccounts`` maps each registered staking credential to its balance, deposit,
pool delegation and DRep delegation. The map is an ``immutables.Map`` (a HAMT), so
LedgerDB's k = 2160 retained states share structure (docs/development/subsystems/ledger.md,
"Persistent maps").

Haskell: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Account.hs
(``ConwayAccountState`` :92-146, ``ConwayAccounts`` :158-172).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import immutables

from vibe.cardano.binary.decoder import VersionedDecoder, decode_null_maybe, decode_record_named
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    cred_ord,
    dec_compact_coin,
    dec_credential,
    dec_drep,
    dec_key_hash,
    enc_compact_coin,
    enc_credential,
    enc_drep,
)
from vibe.cardano.ledger.eras.conway.tx_cert import DRep

__all__ = ["ConwayAccountState", "ConwayAccounts", "dec_conway_accounts", "enc_conway_accounts"]


@dataclass(frozen=True, slots=True)
class ConwayAccountState:
    """One registered account; encoded ``[balance, deposit, pool / null, drep / null]``.

    The field names are the ``EraAccounts`` lens names the ``AccountState`` protocol uses.

    Haskell: ``ConwayAccountState`` (Account.hs:92-118, codec :127-146).
    """

    balance: CompactCoin
    deposit: CompactCoin
    stake_pool_delegation: KeyHash | None
    drep_delegation: DRep | None


@dataclass(frozen=True, slots=True)
class ConwayAccounts:
    """``newtype ConwayAccounts = ConwayAccounts {caStates :: Map Credential ConwayAccountState}``.

    Haskell: Account.hs:158-172; ``EraAccounts ConwayEra`` (:174-195).
    """

    ca_states: Mapping[Credential, ConwayAccountState]

    @property
    def accounts_map(self) -> Mapping[Credential, ConwayAccountState]:
        """``accountsMapL``."""
        return self.ca_states

    def add_account_state(self, cred: Credential, state: ConwayAccountState) -> ConwayAccounts:  # type: ignore[override]
        """``addAccountState``: insert (or replace) without a registration check."""
        return ConwayAccounts(_as_hamt(self.ca_states).set(cred, state))

    def unregister_account(
        self, cred: Credential
    ) -> tuple[ConwayAccountState | None, ConwayAccounts]:
        """``unregisterAccount``: remove the account, returning its state if it existed."""
        m = _as_hamt(self.ca_states)
        state = m.get(cred)
        if state is None:
            return None, self
        return state, ConwayAccounts(m.delete(cred))


def _as_hamt(m: Mapping[Credential, ConwayAccountState]) -> immutables.Map:
    return m if isinstance(m, immutables.Map) else immutables.Map(m)


def _dec_account_state(d: VersionedDecoder, ix: Interns) -> ConwayAccountState:
    """``DecShareCBOR ConwayAccountState`` (Account.hs:135-144)."""

    def body(d: VersionedDecoder) -> ConwayAccountState:
        return ConwayAccountState(
            dec_compact_coin(d),
            dec_compact_coin(d),
            decode_null_maybe(d, lambda d: dec_key_hash(d, ix)),
            decode_null_maybe(d, dec_drep),
        )

    return decode_record_named(d, "ConwayAccountState", lambda _s: 4, body)


def _enc_account_state(e: Enc, s: ConwayAccountState) -> None:
    e.list_len(4)
    enc_compact_coin(e, s.balance)
    enc_compact_coin(e, s.deposit)
    e.null_maybe(s.stake_pool_delegation, lambda e, k: e.bytes_(k))
    e.null_maybe(s.drep_delegation, enc_drep)


def dec_conway_accounts(d: VersionedDecoder, ix: Interns) -> ConwayAccounts:
    """``DecShareCBOR ConwayAccounts``: ``decodeMap`` of credential to state (Account.hs:164-172)."""
    from vibe.cardano.binary.decoder import decode_map

    m = decode_map(
        d, lambda d: dec_credential(d, ix), lambda d: _dec_account_state(d, ix), key=cred_ord
    )
    return ConwayAccounts(immutables.Map(m))


def enc_conway_accounts(e: Enc, a: ConwayAccounts) -> None:
    """``EncCBOR ConwayAccounts``: newtype-derived ``Map`` encoding."""
    e.map_(a.ca_states, enc_credential, _enc_account_state, key=cred_ord)
