"""Treasury and reserves: contract for ``Cardano.Ledger.State.ChainAccount``.

Haskell: Cardano.Ledger.State.ChainAccount
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/ChainAccount.hs).

Forward references (contracts not on ``main`` yet; named in annotations only, never
imported): ``Coin`` (m7.4.0a, ``vibe.cardano.ledger.core.coin``).
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass

__haskell_api__ = "Cardano.Ledger.State.ChainAccount"


@dataclass(frozen=True, slots=True)
class ChainAccountState:
    """The treasury and reserves pots, encoded as ``[treasury, reserves]``.

    Haskell: Cardano.Ledger.State.ChainAccount.ChainAccountState
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/ChainAccount.hs:39-52).
    """

    cas_treasury: Coin
    cas_reserves: Coin
