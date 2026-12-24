"""Registered stake accounts: contract for ``Cardano.Ledger.State.Account``.

``EraAccounts`` is a class over two era types, ``Accounts era`` and
``AccountState era``. They are Protocols here; the Conway records
(``ConwayAccounts``, ``ConwayAccountState`` with deposit, balance, pool delegation and
DRep delegation; Conway/State/Account.hs) are m7.4.4's, in
``ledger.eras.conway.state.account``.

Haskell: Cardano.Ledger.State.Account
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs).

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin``, ``CompactCoin`` (``CompactForm Coin``; m7.4.0a
``ledger.core.coin``); ``KeyHash`` (m7.1.0 ``ledger.core.keys``); ``Credential``
(m7.1.0 ``ledger.core.credential``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Protocol

__haskell_api__ = "Cardano.Ledger.State.Account"


class AccountState(Protocol):
    """One registered account (``AccountState era``).

    Haskell: Cardano.Ledger.State.Account.EraAccounts (``AccountState``,
    ``balanceAccountStateL``, ``depositAccountStateL``,
    ``stakePoolDelegationAccountStateL``)
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:68-118).
    """

    @property
    def balance(self) -> CompactCoin:
        """Reward balance (``balanceAccountStateL``)."""
        ...

    @property
    def deposit(self) -> CompactCoin:
        """Registration deposit (``depositAccountStateL``)."""
        ...

    @property
    def stake_pool_delegation(self) -> KeyHash | None:
        """Pool the account delegates to (``stakePoolDelegationAccountStateL``)."""
        ...


class Accounts(Protocol):
    """All registered accounts (``Accounts era``).

    Haskell: Cardano.Ledger.State.Account.EraAccounts (``Accounts``,
    ``accountsMapL``, ``addAccountState``, ``unregisterAccount``)
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:68-118).
    """

    @property
    def accounts_map(self) -> Mapping[Credential, AccountState]:
        """Accounts by staking credential (``accountsMapL``)."""
        ...

    def add_account_state(self, cred: Credential, state: AccountState) -> Accounts:
        """Add an account without checking whether it exists (``addAccountState``)."""
        ...

    def unregister_account(self, cred: Credential) -> tuple[AccountState | None, Accounts]:
        """Remove an account; returns its state if it was registered (``unregisterAccount``)."""
        ...

    def with_delta(self, delta: Mapping[Credential, AccountState | None]) -> Accounts:
        """Apply a batch of account changes at once (``None`` removes); vibe-only.

        Haskell updates ``accountsMapL`` with one ``Map`` operation per batch (for
        example ``Map.merge`` in ``addToBalanceAccounts``); this is that batch on a
        ``StateMap`` (``ledger.core.state.state_map``), so a store sees one write.
        """
        ...


def lookup_account_state(cred: Credential, accounts: Accounts) -> AccountState | None:
    """The account registered for ``cred``, if any.

    Haskell: Cardano.Ledger.State.Account.lookupAccountState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:151-154).
    """
    return accounts.accounts_map.get(cred)


def lookup_account_deposit(cred: Credential, accounts: Accounts) -> Coin | None:
    """The deposit of the account registered for ``cred``, if any.

    Haskell: Cardano.Ledger.State.Account.lookupAccountDeposit
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:162-165).
    """
    from vibe.cardano.ledger.core.coin import Coin

    state = accounts.accounts_map.get(cred)
    return None if state is None else Coin(state.deposit.un_compact_coin)


def is_account_registered(cred: Credential, accounts: Accounts) -> bool:
    """Whether an account is registered for ``cred``.

    Haskell: Cardano.Ledger.State.Account.isAccountRegistered
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:178-180).
    """
    return cred in accounts.accounts_map


def lookup_stake_pool_delegation(cred: Credential, accounts: Accounts) -> KeyHash | None:
    """The pool a registered account delegates to, if any.

    Haskell: Cardano.Ledger.State.Account.lookupStakePoolDelegation
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:187-196).
    """
    state = accounts.accounts_map.get(cred)
    return None if state is None else state.stake_pool_delegation


def sum_balances_accounts(accounts: Accounts) -> Coin:
    """Sum of all reward balances.

    Haskell: Cardano.Ledger.State.Account.sumBalancesAccounts
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:120-122).
    """
    from vibe.cardano.ledger.core.coin import Coin

    return Coin(sum(s.balance.un_compact_coin for s in accounts.accounts_map.values()))


def sum_deposits_accounts(accounts: Accounts) -> Coin:
    """Sum of all registration deposits.

    Haskell: Cardano.Ledger.State.Account.sumDepositsAccounts
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:124-126).
    """
    from vibe.cardano.ledger.core.coin import Coin

    return Coin(sum(s.deposit.un_compact_coin for s in accounts.accounts_map.values()))


def add_to_balance_accounts(
    add_balance_map: Mapping[Credential, CompactCoin], accounts: Accounts
) -> Accounts:
    """Top up the balances of registered accounts (every key must be registered).

    Haskell: Cardano.Ledger.State.Account.addToBalanceAccounts
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:128-149).
    """
    # Map.merge: keys missing from the accounts hit ``assert False Nothing``, which is
    # compiled out of release builds, so they are dropped; matched balances add as
    # ``Word64`` (``CompactForm Coin``'s ``<>``).
    import dataclasses

    from vibe.cardano.ledger.core.coin import CompactCoin

    current = accounts.accounts_map
    delta = {}
    for cred, extra in add_balance_map.items():
        state = current.get(cred)
        if state is None:
            continue
        total = (state.balance.un_compact_coin + extra.un_compact_coin) % 2**64
        delta[cred] = dataclasses.replace(state, balance=CompactCoin(total))
    return accounts.with_delta(delta)


def remove_stake_pool_delegations(creds: Iterable[Credential], accounts: Accounts) -> Accounts:
    """Clear the pool delegation of every registered account in ``creds``.

    ``Map.adjust (stakePoolDelegationAccountStateL .~ Nothing)`` per credential: an
    unregistered credential is left alone. The changes are one ``with_delta`` (a store
    sees one point update per account, never a rewrite of other accounts).

    Haskell: Cardano.Ledger.State.Account.removeStakePoolDelegations
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:368-379).
    """
    import dataclasses

    current = accounts.accounts_map
    delta = {}
    for cred in creds:
        state = current.get(cred)
        if state is not None:
            delta[cred] = dataclasses.replace(state, stake_pool_delegation=None)
    return accounts.with_delta(delta) if delta else accounts
