"""The ENACT rule: apply one ratified governance action to the enact state.

RATIFY runs ENACT on each action it ratifies, in ratification order, threading the
``EnactState``. ENACT never fails (``PredicateFailure`` is ``Void``) and has no
environment. Per action:

* ``ParameterChange``: the update is applied to the current parameters
  (``applyPPUpdates``) and the action becomes the last enacted parameter change;
* ``HardForkInitiation``: the current parameters' protocol version becomes the new one,
  the action the last enacted hard fork;
* ``TreasuryWithdrawals``: the withdrawals, re-keyed by credential (``Map.mapKeys``, so
  of two account addresses with one credential the greater address's amount is kept),
  are added to ``ensWithdrawals`` (``Map.unionWith (<>)``), and the treasury drops by
  the sum of all of them (``fold``, every address counted);
* ``NoConfidence``: there is no committee any more;
* ``UpdateCommittee``: the committee is :func:`updated_committee`;
* ``NewConstitution``: the constitution is replaced;
* ``InfoAction``: nothing changes.

The four purposes with a parent (parameter change, hard fork, committee, constitution)
record the action as the last enacted one of that purpose (``ensPrev*L .~ SJust
(GovPurposeId govActionId)``).

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.Enact``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Enact.hs):
``EnactSignal`` :57-61, the ``STS`` instance :73-81, ``enactmentTransition`` :83-116,
``updatedCommittee`` :118-134.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Set
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.base_types import ProtVer, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    GovPurposeId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    TreasuryWithdrawals,
    UpdateCommittee,
)
from vibe.cardano.ledger.eras.conway.governance.state import Committee

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.credential import Credential
    from vibe.cardano.ledger.eras.conway.governance.enact import EnactState
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovAction, GovActionId

__all__ = ["EnactSignal", "enactment_transition", "updated_committee"]


@dataclass(frozen=True, slots=True)
class EnactSignal:
    """ENACT's signal: the ratified action and its id.

    Haskell: ``data EnactSignal era = EnactSignal {esGovActionId, esGovAction}``
    (Enact.hs:57-61).
    """

    es_gov_action_id: GovActionId
    es_gov_action: GovAction


def _coin(c: Coin | int) -> Coin:
    # The procedure wire types hold amounts as ``Coin`` or a plain ``int`` (placeholder).
    return c if isinstance(c, Coin) else Coin(int(c))


def _unit_interval(u: UnitInterval | Fraction) -> UnitInterval:
    # ``UpdateCommittee``'s threshold is a ``UnitInterval`` or the ``Fraction`` placeholder.
    if isinstance(u, UnitInterval):
        return u
    bounded = UnitInterval.bound_rational(u)
    if bounded is None:
        raise ValueError(f"{u} is not a UnitInterval")
    return bounded


def _prot_ver(pv: ProtVer | tuple[int, int]) -> ProtVer:
    # ``HardForkInitiation``'s version is a ``ProtVer`` or the ``(major, minor)`` placeholder.
    return pv if isinstance(pv, ProtVer) else ProtVer(*pv)


def _set_prev(es: EnactState, field: str, gai: GovActionId) -> EnactState:
    prev = dataclasses.replace(es.ens_prev_gov_action_ids, **{field: GovPurposeId(gai)})
    return dataclasses.replace(es, ens_prev_gov_action_ids=prev)


def updated_committee(
    members_to_remove: Set[Credential],
    members_to_add: Mapping[Credential, int],
    new_threshold: UnitInterval | Fraction,
    committee: Committee | None,
) -> Committee:
    """The committee an ``UpdateCommittee`` leaves.

    With no committee: exactly the added members. Otherwise ``Map.union membersToAdd
    (currentMembers `Map.withoutKeys` membersToRemove)``: the removed members go, the
    added ones join, and an added member already on the committee takes its new term
    (``Map.union`` is left-biased). The threshold is always the new one.

    Haskell: ``updatedCommittee`` (Enact.hs:118-134).
    """
    threshold = _unit_interval(new_threshold)
    if committee is None:
        return Committee(dict(members_to_add), threshold)
    kept = {c: e for c, e in committee.committee_members.items() if c not in members_to_remove}
    kept.update(members_to_add)
    return Committee(kept, threshold)


def _withdrawals_by_credential(wdrls: Mapping[Any, Coin | int]) -> dict[Credential, Coin]:
    """``Map.mapKeys (^. accountAddressCredentialL)``: the greatest address wins a collision.

    ``Map.mapKeys`` keeps the value at the greatest original key when two keys map to
    one (Data.Map docs); ``Ord AccountAddress`` is network, then credential
    (``_wire.account_address_key``). Folding in ascending key order and overwriting
    gives that.
    """
    out: dict[Credential, Coin] = {}
    for addr in sorted(wdrls, key=_wire.account_address_key):
        out[addr.account_id.credential] = _coin(wdrls[addr])
    return out


def enactment_transition(st: EnactState, sig: EnactSignal) -> EnactState:
    """One ENACT step: ``TRC ((), st, EnactSignal govActionId act)``.

    Haskell: ``enactmentTransition`` (Enact.hs:83-116).
    """
    gai = sig.es_gov_action_id
    act = sig.es_gov_action
    if isinstance(act, ParameterChange):
        pp = st.ens_cur_pparams.apply_pp_update(act.pparams_update)  # type: ignore[arg-type]
        return _set_prev(dataclasses.replace(st, ens_cur_pparams=pp), "gr_pparam_update", gai)
    if isinstance(act, HardForkInitiation):
        pp = dataclasses.replace(
            st.ens_cur_pparams, cpp_protocol_version=_prot_ver(act.protocol_version)
        )
        return _set_prev(dataclasses.replace(st, ens_cur_pparams=pp), "gr_hard_fork", gai)
    if isinstance(act, TreasuryWithdrawals):
        amount = Coin(sum(_coin(c).un_coin for c in act.withdrawals.values()))
        new = _withdrawals_by_credential(act.withdrawals)
        merged: dict[Credential, Coin] = dict(st.ens_withdrawals)
        for c, v in new.items():
            merged[c] = v + merged[c] if c in merged else v
        return dataclasses.replace(
            st, ens_withdrawals=merged, ens_treasury=st.ens_treasury - amount
        )
    if isinstance(act, NoConfidence):
        return _set_prev(dataclasses.replace(st, ens_committee=None), "gr_committee", gai)
    if isinstance(act, UpdateCommittee):
        committee = updated_committee(
            act.members_to_remove, act.members_to_add, act.threshold, st.ens_committee
        )
        return _set_prev(dataclasses.replace(st, ens_committee=committee), "gr_committee", gai)
    if isinstance(act, NewConstitution):
        return _set_prev(
            dataclasses.replace(st, ens_constitution=act.constitution), "gr_constitution", gai
        )
    if isinstance(act, InfoAction):
        return st
    raise TypeError(f"not a GovAction: {act!r}")
