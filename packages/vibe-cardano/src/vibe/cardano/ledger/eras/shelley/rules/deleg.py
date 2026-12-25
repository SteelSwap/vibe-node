"""The account-registration check the Shelley and Conway DELEG rules share.

Only the part of ``Cardano.Ledger.Shelley.Rules.Deleg`` that Conway's DELEG imports:
the ``AccountAlreadyRegistered`` failure and ``checkAccountAlreadyRegistered``. The
pre-Conway DELEG rule itself (``delegationTransition``, the MIR and genesis-delegation
certificates) is not ported: no pre-Conway ledger rule runs in vibe (DEFER-LOW, rework
plan §1).

Haskell (cardano-ledger 8af7a3a9): vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Deleg.hs
(``AccountAlreadyRegistered`` :84-88, ``checkAccountAlreadyRegistered`` :101-109).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.credential import Credential
from vibe.cardano.ledger.core.state.account import is_account_registered
from vibe.cardano.ledger.core.state_codec import enc_credential
from vibe.cardano.ledger.small_steps import Rule

__all__ = [
    "AccountAlreadyRegistered",
    "check_account_already_registered",
    "enc_account_already_registered",
]


@dataclass(frozen=True, slots=True)
class AccountAlreadyRegistered:
    """``newtype AccountAlreadyRegistered era = AccountAlreadyRegistered (Credential Staking)``.

    CBOR: the credential (``deriving newtype EncCBOR``, Deleg.hs:84-88).
    """

    credential: Credential


def enc_account_already_registered(e: Enc, f: AccountAlreadyRegistered) -> None:
    """``EncCBOR AccountAlreadyRegistered``: newtype-derived, the credential."""
    enc_credential(e, f.credential)


def check_account_already_registered(
    r: Rule, accounts: Any, cred: Credential, inject: Any = None
) -> None:
    """``checkAccountAlreadyRegistered accounts cred`` (Deleg.hs:101-109).

    ``not (isAccountRegistered cred accounts) ?!. AccountAlreadyRegistered cred``;
    ``inject`` is the rule's ``injectFailure`` (Conway DELEG wraps it in
    ``DelegAccountAlreadyRegistered``).
    """
    failure = AccountAlreadyRegistered(cred)
    r.check(
        not is_account_registered(cred, accounts), failure if inject is None else inject(failure)
    )
