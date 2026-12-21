"""Registered stake accounts: contract for ``Cardano.Ledger.State.Account``.

``EraAccounts`` is a class over two era types, ``Accounts era`` and
``AccountState era``. They are Protocols here; the Conway records
(``ConwayAccounts``, ``ConwayAccountState`` with deposit, balance, pool delegation and
DRep delegation; Conway/State/Account.hs) are m7.4.4's, in
``ledger.eras.conway.state.account``.

Haskell: Cardano.Ledger.State.Account
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs).

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin``, ``CompactForm`` (``CompactForm Coin``; m7.4.0a
``ledger.core.coin``); ``KeyHash`` (m7.1.0 ``ledger.core.keys``); ``Credential``
(m7.1.0 ``ledger.core.credential``).
"""

# ruff: noqa: F821

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

__haskell_api__ = "Cardano.Ledger.State.Account"

_OWNER = "m7.4.4-ledger-state"


class AccountState(Protocol):
    """One registered account (``AccountState era``).

    Haskell: Cardano.Ledger.State.Account.EraAccounts (``AccountState``,
    ``balanceAccountStateL``, ``depositAccountStateL``,
    ``stakePoolDelegationAccountStateL``)
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:68-118).
    """

    @property
    def balance(self) -> CompactForm:
        """Reward balance (``balanceAccountStateL``)."""
        ...

    @property
    def deposit(self) -> CompactForm:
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


def lookup_account_state(cred: Credential, accounts: Accounts) -> AccountState | None:
    """The account registered for ``cred``, if any.

    Haskell: Cardano.Ledger.State.Account.lookupAccountState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:151-154).
    """
    raise NotImplementedError(_OWNER)


def lookup_account_deposit(cred: Credential, accounts: Accounts) -> Coin | None:
    """The deposit of the account registered for ``cred``, if any.

    Haskell: Cardano.Ledger.State.Account.lookupAccountDeposit
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:162-165).
    """
    raise NotImplementedError(_OWNER)


def is_account_registered(cred: Credential, accounts: Accounts) -> bool:
    """Whether an account is registered for ``cred``.

    Haskell: Cardano.Ledger.State.Account.isAccountRegistered
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:178-180).
    """
    raise NotImplementedError(_OWNER)


def lookup_stake_pool_delegation(cred: Credential, accounts: Accounts) -> KeyHash | None:
    """The pool a registered account delegates to, if any.

    Haskell: Cardano.Ledger.State.Account.lookupStakePoolDelegation
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:187-196).
    """
    raise NotImplementedError(_OWNER)


def sum_balances_accounts(accounts: Accounts) -> Coin:
    """Sum of all reward balances.

    Haskell: Cardano.Ledger.State.Account.sumBalancesAccounts
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:120-122).
    """
    raise NotImplementedError(_OWNER)


def sum_deposits_accounts(accounts: Accounts) -> Coin:
    """Sum of all registration deposits.

    Haskell: Cardano.Ledger.State.Account.sumDepositsAccounts
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:124-126).
    """
    raise NotImplementedError(_OWNER)


def add_to_balance_accounts(
    add_balance_map: Mapping[Credential, CompactForm], accounts: Accounts
) -> Accounts:
    """Top up the balances of registered accounts (every key must be registered).

    Haskell: Cardano.Ledger.State.Account.addToBalanceAccounts
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:128-149).
    """
    raise NotImplementedError(_OWNER)
