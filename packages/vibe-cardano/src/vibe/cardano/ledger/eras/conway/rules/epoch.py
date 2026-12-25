"""Conway's EPOCH rule: the epoch-boundary step NEWEPOCH runs after the reward update.

In Haskell order (``epochTransition``): SNAP takes the new mark snapshot and rotates
mark -> set -> go; POOLREAP promotes future pool parameters and retires pools; the DRep
pulser started at the previous boundary is finished (``extractDRepPulsingState``); the
enacted treasury withdrawals are paid to registered accounts; the enacted, expired and
superseded proposals leave the proposal forest and their deposits are refunded (to the
treasury when the return account is gone); the protocol parameters rotate (``cur`` from
``nextEpochPParams``, ``prev`` the old ``cur``, the future reset to a potential update);
the dormant-epoch counter and the committee hot keys are updated; the donations and
unclaimed deposits go to the treasury; the deposit pot is recomputed from the
obligations; HARDFORK runs when the protocol version changed; and a fresh DRep pulser
is started over the new state, with ``predictFuturePParams`` on its gov state.

**Status: signatures only (M7.4.23a step 0).** Every function raises
``NotImplementedError("m7.4.23a unit A/B")`` until unit B fills it in; nothing calls
them yet, and nothing on the live node's accept/reject path will before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Epoch``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Epoch.hs):
``returnProposalDeposits`` :183-197, ``updateNumDormantEpochs`` :201-205,
``applyEnactedWithdrawals`` :213-246, ``epochTransition`` :248-376 (the HARDFORK gate
:371-375, ``setFreshDRepPulsingState`` :376), ``updateCommitteeState`` :423-427.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.account import Accounts
    from vibe.cardano.ledger.core.state.cert_state import CommitteeState, DState
    from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
    from vibe.cardano.ledger.eras.conway.governance.enact import EnactState
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId
    from vibe.cardano.ledger.eras.conway.governance.proposals import GovActionState, Proposals
    from vibe.cardano.ledger.eras.conway.governance.state import Committee
    from vibe.cardano.ledger.eras.conway.state.vstate import VState
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState

__all__ = [
    "apply_enacted_withdrawals",
    "epoch_transition",
    "return_proposal_deposits",
    "update_committee_state",
    "update_num_dormant_epochs",
]

_PENDING = "m7.4.23a unit A/B"


def return_proposal_deposits(
    removed: Mapping[GovActionId, GovActionState], accounts: Accounts
) -> tuple[Accounts, dict[GovActionId, Coin]]:
    """Refund removed proposals' deposits to their return accounts; collect the rest.

    ``foldr'`` over ``removed`` (so in descending ``GovActionId`` order): each
    ``gasDeposit`` is added to the balance of the return address's credential when that
    account is registered (``updateLookupAccountState``, ``compactCoinOrError``),
    otherwise it is recorded under the action's id in the ``unclaimed`` map, which EPOCH
    later adds to the treasury.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.returnProposalDeposits (Epoch.hs:183-197).
    """
    raise NotImplementedError(_PENDING)


def update_num_dormant_epochs(e: int, ps: Proposals, vs: VState) -> VState:
    """``succ vsNumDormantEpochs`` unless some proposal has ``e <= gasExpiresAfter``.

    ``e`` is the epoch being entered and ``ps`` the proposals left after enactment.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.updateNumDormantEpochs (Epoch.hs:201-205).
    """
    raise NotImplementedError(_PENDING)


def apply_enacted_withdrawals(
    cas: ChainAccountState, dstate: DState, ens: EnactState
) -> tuple[ChainAccountState, DState, EnactState]:
    """Pay the enacted treasury withdrawals to registered accounts.

    Only ``ensWithdrawals`` entries whose credential is registered are paid
    (``compactCoinOrError``); the treasury drops by their ``CompactCoin`` ``fold`` and
    the balances rise by them (``addToBalanceAccounts``); unregistered withdrawals stay
    in the treasury. The returned enact state has ``ensWithdrawals = {}`` and
    ``ensTreasury = mempty``.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.applyEnactedWithdrawals (Epoch.hs:213-246).
    """
    raise NotImplementedError(_PENDING)


def update_committee_state(committee: Committee | None, cs: CommitteeState) -> CommitteeState:
    """Keep the hot-key authorizations of committee members only.

    ``CommitteeState (Map.intersection creds (foldMap' committeeMembers committee))``:
    an expired member is still a member and keeps its entry; ``SNothing`` (``None``)
    wipes every entry.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.updateCommitteeState (Epoch.hs:423-427).
    """
    raise NotImplementedError(_PENDING)


def epoch_transition(globals_: Globals, es1: EpochState, e_no: int) -> EpochState:
    """EPOCH on ``es1`` (the epoch state after the reward update) entering epoch ``e_no``.

    Haskell order: SNAP, POOLREAP, ``stakePoolDistr`` from the new mark,
    ``extractDRepPulsingState``, ``applyEnactedWithdrawals``, ``proposalsApplyEnactment``,
    the gov-state rotation, ``returnProposalDeposits``, ``mkConwayCertState`` with the
    dormant-epoch and committee updates, donations and unclaimed deposits to the
    treasury, the recomputed deposit pot, the HARDFORK gate (``cur.pv /= prev.pv``; a
    change raises ``NotImplementedError("m7.4.23b-hardfork")``, checked first so no
    store group is built for nothing) and ``setFreshDRepPulsingState`` with the empty-
    signal RATIFY (``rules.ratify.ratify_transition``). ``globals_`` is the
    ``ReaderT Globals`` of ``setFreshDRepPulsingState``. The input is not modified.

    Haskell: Cardano.Ledger.Conway.Rules.Epoch.epochTransition (Epoch.hs:248-376).
    """
    raise NotImplementedError(_PENDING)
