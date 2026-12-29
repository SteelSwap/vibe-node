"""Conway accounts: ``Cardano.Ledger.Conway.State.Account``.

``ConwayAccounts`` maps each registered staking credential to its balance, deposit,
pool delegation and DRep delegation (the account side of every delegation). The map
is a ``StateMap`` (``ledger.core.state.state_map``): a ``dict`` in memory, or the
SQLite account store of decision A3 (VNODE-18, ``ledger.state_store``).

Haskell: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Account.hs
(``ConwayAccountState`` :92-146, ``ConwayAccounts`` :158-172).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoder import VersionedDecoder, decode_null_maybe, decode_record_named
from vibe.cardano.binary.encoder import Encoder, encode_map, encode_null_maybe
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import cred_ord
from vibe.cardano.ledger.core.state.state_map import InMemoryStateMap, StateMap, as_state_map
from vibe.cardano.ledger.core.state_codec import (
    Interns,
    dec_compact_coin,
    dec_credential,
    dec_credential_key,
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

    Any ``Mapping`` given is wrapped in an ``InMemoryStateMap``. The pure updates
    below return a new record and leave this one alone; in memory that copies the
    map, so a block's or an epoch boundary's changes go through one ``apply_delta``.
    """

    ca_states: StateMap[Credential, ConwayAccountState]

    def __post_init__(self) -> None:
        object.__setattr__(self, "ca_states", as_state_map(self.ca_states, cred_ord))

    @property
    def accounts_map(self) -> Mapping[Credential, ConwayAccountState]:
        """``accountsMapL``."""
        return self.ca_states

    def add_account_state(self, cred: Credential, state: ConwayAccountState) -> ConwayAccounts:  # type: ignore[override]
        """``addAccountState``: insert (or replace) without a registration check."""
        return self.with_delta({cred: state})

    def unregister_account(
        self, cred: Credential
    ) -> tuple[ConwayAccountState | None, ConwayAccounts]:
        """``unregisterAccount``: remove the account, returning its state if it existed."""
        state = self.ca_states.get(cred)
        if state is None:
            return None, self
        return state, self.with_delta({cred: None})

    def with_delta(self, delta: Mapping[Credential, ConwayAccountState | None]) -> ConwayAccounts:
        """A new record with ``delta`` applied (``None`` unregisters); this one is unchanged.

        One ``copy`` of the map, then the delta: the copy is the store's next version,
        and stays whatever ``StateMap`` the store returns (it is not pulled into memory).
        """
        m = self.ca_states.copy()
        m.apply_delta(delta)
        return ConwayAccounts(m)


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


def _enc_account_state(e: Encoder, s: ConwayAccountState) -> None:
    e.encode_list_len(4)
    enc_compact_coin(e, s.balance)
    enc_compact_coin(e, s.deposit)
    encode_null_maybe(e, lambda e, k: e.encode_bytes(k), s.stake_pool_delegation)
    encode_null_maybe(e, enc_drep, s.drep_delegation)


def dec_conway_accounts(d: VersionedDecoder, ix: Interns) -> ConwayAccounts:
    """``DecShareCBOR ConwayAccounts``: ``decodeMap`` of credential to state (Account.hs:164-172)."""
    from vibe.cardano.binary.decoder import decode_map

    if ix.store is not None:
        from vibe.cardano.ledger.state_store.load import dec_map_into_store
        from vibe.cardano.ledger.state_store.rows import ACCOUNTS

        return ConwayAccounts(
            dec_map_into_store(
                d, ix.store, ACCOUNTS, dec_credential_key, lambda d, _k: _dec_account_state(d, ix)
            )
        )
    m = decode_map(
        d, lambda d: dec_credential(d, ix), lambda d: _dec_account_state(d, ix), key=cred_ord
    )
    return ConwayAccounts(InMemoryStateMap(cred_ord, m))


def enc_conway_accounts(e: Encoder, a: ConwayAccounts) -> None:
    """``EncCBOR ConwayAccounts``: newtype-derived ``Map`` encoding."""
    encode_map(e, enc_credential, _enc_account_state, a.ca_states, key=cred_ord)
