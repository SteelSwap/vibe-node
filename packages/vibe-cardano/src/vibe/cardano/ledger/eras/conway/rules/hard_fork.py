"""Conway's HARDFORK rule: the state fix-ups EPOCH runs when the protocol version changes.

EPOCH runs HARDFORK after the parameter rotation whenever the new ``cur`` protocol
version differs from the new ``prev`` (Epoch.hs:371-375), with the new version as the
signal. HARDFORK emits ``ConwayHardForkEvent newPv`` and, by the new major version:

* **10** (the end of the bootstrap phase): ``updateDRepDelegations``. Every registered
  DRep's ``drepDelegs`` is rebuilt from the accounts: an account delegating to a
  registered DRep credential is added to that DRep's set; an account delegating to an
  *unregistered* DRep credential loses its DRep delegation (``Map.updateLookupWithKey``
  finds nothing, so the account's ``dRepDelegationAccountStateL`` is set to
  ``Nothing``). ``AlwaysAbstain``/``AlwaysNoConfidence`` delegations are kept as they
  are. This removes the inconsistencies the bootstrap-phase DELEG rule left behind
  (ledger issue #4772, ``preserveIncorrectDelegation``).
* **11**: ``oldPopulateVRFKeyHashes``. ``psVRFKeyHashes`` gains one occurrence per
  registered pool's current VRF key hash and one per future pool parameters' VRF key
  hash, **on top of the counts already there** (it does not start from an empty map,
  and it counts a future VRF key hash even when it equals the current one). This is
  the bug-compatible behaviour of the 11.2.4 ledger, kept on purpose; the later
  ``populateVRFKeyHashes`` (CertState.hs:521-) starts from scratch and is not what
  HARDFORK runs.
* anything else: the epoch state is unchanged (``otherwise = id``). A minor-version
  bump within major 10 or 11 runs the update again. A change to major 12 is the
  Dijkstra era transition: the Conway rule is the identity here, and the hard-fork
  combinator's ``Translate`` into Dijkstra fails loudly
  (``consensus.hardfork.cardano.can_hard_fork``, upgrade track).

``PredicateFailure`` is ``Void``: HARDFORK never fails. Nothing on the live node's
accept/reject path calls this module before checkpoint C2.

Haskell (cardano-ledger 8af7a3a9): ``Cardano.Ledger.Conway.Rules.HardFork``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/HardFork.hs):
``ConwayHardForkEvent`` :47-49, the ``STS`` instance :53-64, ``hardforkTransition``
:66-78, ``updateDRepDelegations`` :80-103, ``oldPopulateVRFKeyHashes`` :105-118.
``addVRFKeyHashOccurrence``: libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:501-511.
The version selection is ``eras.conway.era.hard_fork_state_update``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from vibe.cardano.ledger.core.credential import KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.state.cert_state import PState, add_vrf_key_hash_occurrence
from vibe.cardano.ledger.core.state.state_map import set_with_delta
from vibe.cardano.ledger.eras.conway.era import HardForkStateUpdate, hard_fork_state_update
from vibe.cardano.ledger.eras.conway.state.cert_state import ConwayCertState
from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash, DRepScriptHash
from vibe.cardano.ledger.small_steps import STS, TRC, Rule, STSFailures, apply_sts

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals, NonZero, ProtVer
    from vibe.cardano.ledger.core.credential import Credential
    from vibe.cardano.ledger.core.keys import VRFVerKeyHash
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState

__all__ = [
    "HARDFORK",
    "ConwayHardForkEvent",
    "hardfork_transition",
    "hardfork_transition_rule",
    "old_populate_vrf_key_hashes",
    "update_drep_delegations",
]


@dataclass(frozen=True, slots=True)
class ConwayHardForkEvent:
    """``newtype ConwayHardForkEvent era = ConwayHardForkEvent ProtVer`` (HardFork.hs:47-49)."""

    pv: ProtVer


def _drep_credential(drep: Any) -> Credential | None:
    """The ``DRepCredential`` pattern (DRep.hs:157-162): a key-hash or script-hash DRep's
    credential; ``None`` for ``AlwaysAbstain``/``AlwaysNoConfidence``.
    """
    if isinstance(drep, DRepKeyHash):
        return KeyHashObj(drep.key_hash)
    if isinstance(drep, DRepScriptHash):
        return ScriptHashObj(drep.script_hash)
    return None


def update_drep_delegations(cert_state: ConwayCertState) -> ConwayCertState:
    """Rebuild every DRep's ``drepDelegs`` from the accounts; drop dangling delegations.

    ``Map.mapAccumWithKey adjustDelegations dReps accountsMap`` over every account in
    key order, starting from the registered DReps with empty ``drepDelegs``: an
    account delegating to a DRep credential is inserted into that DRep's set when the
    DRep is registered, and otherwise has its DRep delegation cleared. The result is
    the same as Haskell's whatever the fold order, since the inserts commute.

    Store-backed values stay in the store: each DRep's new set is written as a delta
    on its old one (``set_with_delta``), the DRep map and the accounts as one
    ``copy`` + ``apply_delta``/``with_delta`` each, holding only the entries that
    change. The input is not modified.

    Haskell: Cardano.Ledger.Conway.Rules.HardFork.updateDRepDelegations (HardFork.hs:80-103).
    """
    vs = cert_state.vstate
    ds = cert_state.dstate
    dreps = vs.vs_dreps
    accounts = ds.ds_accounts
    new_delegs: dict[Credential, set[Credential]] = {}
    cleared: dict[Credential, Any] = {}
    for stake_cred, account in accounts.accounts_map.items():
        drep = account.drep_delegation
        drep_cred = None if drep is None else _drep_credential(drep)
        if drep_cred is None:
            continue
        if drep_cred in dreps:
            new_delegs.setdefault(drep_cred, set()).add(stake_cred)
        else:  # ``(Nothing, _)``: the DRep is not registered.
            cleared[stake_cred] = dataclasses.replace(account, drep_delegation=None)
    drep_delta: dict[Credential, DRepState | None] = {}
    for drep_cred, drep_state in dreps.items():
        old = drep_state.drep_delegs
        new = new_delegs.get(drep_cred, set())
        delta = {c: False for c in old if c not in new}
        delta.update((c, True) for c in new if c not in old)
        if delta:
            drep_delta[drep_cred] = dataclasses.replace(
                drep_state, drep_delegs=set_with_delta(old, delta)
            )
    vs2 = vs
    if drep_delta:
        dreps2 = dreps.copy()
        dreps2.apply_delta(drep_delta)
        vs2 = dataclasses.replace(vs, vs_dreps=dreps2)
    ds2 = dataclasses.replace(ds, ds_accounts=accounts.with_delta(cleared)) if cleared else ds
    if vs2 is vs and ds2 is ds:
        return cert_state
    return ConwayCertState(vs2, cert_state.pstate, ds2)


def old_populate_vrf_key_hashes(pstate: PState) -> PState:
    """Add each pool's VRF key hash occurrences to the counts already in ``psVRFKeyHashes``.

    ``accumulateVRFKeyHashes psStakePools spsVrf . accumulateVRFKeyHashes
    psFutureStakePoolParams sppVrf`` applied to the existing map: the future
    parameters first, then the registered pools, each a ``Map.foldr'`` of
    ``addVRFKeyHashOccurrence`` (so in descending pool order; the increments commute
    except at the ``Word64`` saturation, which is order-independent too). Nothing is
    reset and a future VRF key hash equal to the current one is counted twice:
    bug-compatible with the 11.2.4 ledger, not "fixed".

    Haskell: Cardano.Ledger.Conway.Rules.HardFork.oldPopulateVRFKeyHashes (HardFork.hs:105-118).
    """
    acc: dict[VRFVerKeyHash, NonZero[int]] = dict(pstate.ps_vrf_key_hashes)
    future = pstate.ps_future_stake_pool_params
    for pool in sorted(future, key=bytes, reverse=True):
        add_vrf_key_hash_occurrence(future[pool].spp_vrf, acc)
    pools = pstate.ps_stake_pools
    for pool in sorted(pools, key=bytes, reverse=True):
        add_vrf_key_hash_occurrence(pools[pool].sps_vrf, acc)
    return dataclasses.replace(
        pstate, ps_vrf_key_hashes={k: acc[k] for k in sorted(acc, key=bytes)}
    )


def _with_cert_state(es: EpochState, cert_state: ConwayCertState) -> EpochState:
    ls = es.es_l_state
    if cert_state is ls.ls_cert_state:
        return es
    return dataclasses.replace(es, es_l_state=dataclasses.replace(ls, ls_cert_state=cert_state))


def hardfork_transition_rule(r: Rule) -> EpochState:
    """``hardforkTransition`` (HardFork.hs:66-78) as the transition rule of :class:`HARDFORK`.

    Environment ``()``; state the epoch state; signal the new protocol version.
    """
    ctx = r.judgment_context()
    es, new_pv = ctx.state, ctx.signal
    r.tell_event(ConwayHardForkEvent(new_pv))
    update = hard_fork_state_update(new_pv)
    cs = es.es_l_state.ls_cert_state
    if update is HardForkStateUpdate.UPDATE_DREP_DELEGATIONS:
        return _with_cert_state(es, update_drep_delegations(cs))
    if update is HardForkStateUpdate.POPULATE_VRF_KEY_HASHES:
        ps2 = old_populate_vrf_key_hashes(cs.pstate)
        return _with_cert_state(es, dataclasses.replace(cs, conway_cert_p_state=ps2))
    return es


class HARDFORK(STS):
    """``instance STS (HARDFORK era)`` (HardFork.hs:53-64).

    Environment ``()``; state ``EpochState``; signal ``ProtVer``; ``PredicateFailure``
    is ``Void``; ``BaseM`` is ``ShelleyBase``; event :class:`ConwayHardForkEvent`.
    EPOCH embeds it with ``wrapFailed = absurd`` and ``wrapEvent = HardForkEvent``
    (Epoch.hs:412-421).
    """

    name = "HARDFORK"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        """``transitionRules = [hardforkTransition]``."""
        return (hardfork_transition_rule,)


def hardfork_transition(globals_: Globals, es: EpochState, new_pv: ProtVer) -> EpochState:
    """HARDFORK on ``es`` for the new protocol version ``new_pv`` (events discarded).

    Haskell: Cardano.Ledger.Conway.Rules.HardFork.hardforkTransition (HardFork.hs:66-78).
    """
    out = apply_sts(HARDFORK, TRC((), es, new_pv), globals_)
    if isinstance(out, STSFailures):  # PredicateFailure HARDFORK is Void
        raise AssertionError(f"HARDFORK failed: {out.failures!r}")
    return out
