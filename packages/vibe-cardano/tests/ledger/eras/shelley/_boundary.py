"""A Conway ledger state to drive the epoch boundary (EPOCH and the ``nesPd`` step) in tests.

``boundary`` runs Conway's EPOCH rule (``rules.epoch.EPOCH``, ``epochTransition``,
Epoch.hs:248-376: SNAP, POOLREAP, the governance half, the recomputed deposit pot and a
fresh DRep pulser) on the ``NewEpochState``'s epoch state, then NEWEPOCH's result
record with ``nesPd = ssStakeMarkPoolDistr (esSnapshots es0)`` (NewEpoch.hs:167-188).
The reward update is not applied (``es1 = es0``, as for ``nesRu = SNothing``,
NewEpoch.hs:169), so a test sets the balances a reward update would have produced
itself. Once NEWEPOCH as a whole (``rules.new_epoch.new_epoch_transition``) lands, this
becomes that call.

The returned events are SNAP's and POOLREAP's own (unwrapped from EPOCH's
``SnapEvent``/``PoolReapEvent``) followed by EPOCH's ``GovInfoEvent`` and
``EpochBoundaryRatifyState``.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Mapping, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.cardano.core_types import Credential, KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import (
    Globals,
    UnitInterval,
    mk_shelley_globals,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj
from vibe.cardano.ledger.core.state.cert_state import CommitteeState
from vibe.cardano.ledger.core.state.stake_pool import (
    StakePoolParams,
    StakePoolState,
    mk_stake_pool_state,
)
from vibe.cardano.ledger.eras.alonzo.genesis import alonzo_genesis_from_json
from vibe.cardano.ledger.eras.conway import _transition as T
from vibe.cardano.ledger.eras.conway.genesis import conway_genesis_from_json
from vibe.cardano.ledger.eras.conway.rules.epoch import EPOCH, PoolReapEvent, SnapEvent
from vibe.cardano.ledger.eras.conway.rules.new_epoch import new_epoch_boundary_state
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.conway.transition import mk_transition_config
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import (
    POOLREAP,
    ShelleyPoolreapState,
    with_cert_state,
)
from vibe.cardano.ledger.small_steps import (
    TRC,
    VALIDATE_ALL,
    ApplySTSOpts,
    AssertionPolicy,
    EventPolicy,
    apply_sts,
    apply_sts_opts,
)

ROOT = Path(__file__).resolve().parents[6]
ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
PREPROD = ROOT / "tests/conformance/vectors/node/configs/preprod"
PREPROD_TELESCOPE = ROOT / "tests/conformance/vectors/ledger/epoch-info-preprod/telescope.json"
OPTS = ApplySTSOpts(AssertionPolicy.ASSERTIONS_OFF, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN)


def kh(n: int) -> KeyHash:
    """A distinct 28-byte key hash (test names, not real keys)."""
    return KeyHash(bytes([n]) * 28)


def vrf(n: int) -> VRFVerKeyHash:
    return VRFVerKeyHash(bytes([n]) * 32)


def cred(n: int) -> Credential:
    return key_hash_obj(kh(n))


def params(
    pool: KeyHash,
    vrf_hash: VRFVerKeyHash,
    account: Credential,
    *,
    pledge: int = 0,
    cost: int = 0,
    margin: Fraction = Fraction(0),
    owners: Sequence[KeyHash] = (),
) -> StakePoolParams:
    m = UnitInterval.bound_rational(margin)
    assert m is not None
    return StakePoolParams(
        spp_id=pool,
        spp_vrf=vrf_hash,
        spp_bls_key=None,
        spp_pledge=Coin(pledge),
        spp_cost=Coin(cost),
        spp_margin=m,
        spp_account_address=AccountAddress(0, AccountId(account)),
        spp_owners=frozenset(owners),
        spp_relays=(),
        spp_metadata=None,
    )


def pool_state(
    spp: StakePoolParams, deposit: int, delegators: Sequence[Credential], epoch: int = 0
) -> StakePoolState:
    return mk_stake_pool_state(epoch, CompactCoin(deposit), frozenset(delegators), spp)


def account(
    balance: int, pool: KeyHash | None, deposit: int = 0, drep: Any = None
) -> ConwayAccountState:
    return ConwayAccountState(CompactCoin(balance), CompactCoin(deposit), pool, drep)


def _load(name: str) -> Any:
    return a.loads((ENV / name).read_bytes())


def hfc_era_params(env: Path, n_shelley_eras: int = 6) -> tuple[Any, ...]:
    """The ``Shape`` of a config directory: Byron's ``byronEraParams`` from
    ``byron-genesis.json`` (``k`` and ``slotDuration``), then ``n_shelley_eras`` eras of
    ``shelleyEraParams`` from ``shelley-genesis.json`` (``protocolInfoCardano``'s
    ``shape``, ouroboros-consensus-cardano Cardano/Node.hs:795-809).
    """
    import json
    from types import SimpleNamespace

    from vibe.cardano.consensus.byron.ledger import byron_era_params
    from vibe.cardano.consensus.shelley.ledger import shelley_era_params

    byron = json.loads((env / "byron-genesis.json").read_text())
    shelley = shelley_genesis_from_json(a.loads((env / "shelley-genesis.json").read_bytes()))
    return (
        byron_era_params(
            SimpleNamespace(
                k=byron["protocolConsts"]["k"],
                slot_duration_ms=int(byron["blockVersionData"]["slotDuration"]),
            )
        ),
        *(shelley_era_params(shelley, i) for i in range(1, n_shelley_eras + 1)),
    )


def hfc_summary(
    env: Path,
    ledger_tip: int | None,
    transitions: Sequence[int],
    n_shelley_eras: int = 6,
    eras: Sequence[Any] | None = None,
) -> Any:
    """``summarize tip shape transitions`` (Summary.hs:400-459) over
    :func:`hfc_era_params` (or the given ``eras``): the last known era ends one safe
    zone past the tip, so a slot beyond that raises ``PastHorizonException`` as in
    Haskell.
    """
    from vibe.cardano.consensus.hardfork.history.summary import Shape, Transitions, summarize

    shape = Shape(tuple(eras) if eras is not None else hfc_era_params(env, n_shelley_eras))
    return summarize(ledger_tip, shape, Transitions(tuple(transitions)))


@functools.cache
def preprod_telescope() -> dict[str, Any]:
    """The HFC telescope a Haskell 11.2.4 preprod ledger snapshot holds, frozen
    (``vectors/ledger/epoch-info-preprod/``, ``test_epoch_info_preprod.py``).
    """
    import json

    return json.loads(PREPROD_TELESCOPE.read_text())


def preprod_transitions() -> tuple[int, ...]:
    """The epochs the eras after Byron start at in Haskell's preprod telescope."""
    return tuple(era["start"]["epoch"] for era in preprod_telescope()["eras"][1:])


def hfc_epoch_info(
    env: Path, ledger_tip: int | None, transitions: Sequence[int], n_shelley_eras: int = 6
) -> Any:
    """The HFC ``EpochInfo`` a ledger state at ``ledger_tip`` sees, from a config directory.

    ``summaryToEpochInfo (summarize tip shape transitions)`` (EpochInfo.hs:22-23) of
    :func:`hfc_summary`.
    """
    from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info

    return summary_to_epoch_info(hfc_summary(env, ledger_tip, transitions, n_shelley_eras))


def devnet_globals(ledger_tip: int | None) -> Globals:
    """:func:`globals_` with the devnet's HFC ``EpochInfo`` at ``ledger_tip``: every era
    from epoch 0 (Byron's ends at slot 0), epochs of 500 slots, the horizon a safe zone
    (300 slots) past the tip, rounded up to an epoch boundary.
    """
    return dataclasses.replace(
        globals_(), epoch_info=hfc_epoch_info(ENV, ledger_tip, (0, 0, 0, 0, 0, 0))
    )


@functools.cache
def globals_() -> Globals:
    """``mkShelleyGlobals`` of the devnet genesis (k = 5); the ``EpochInfo`` is unused."""
    return mk_shelley_globals(shelley_genesis_from_json(_load("shelley-genesis.json")), None)


def base_nes() -> NewEpochState:
    """``createInitialState`` of the 11.2.4 devnet genesis (no funds, no pools)."""
    load = _load
    tc = mk_transition_config(
        shelley_genesis_from_json(load("shelley-genesis.json")),
        alonzo_genesis_from_json(load("alonzo-genesis.json")),
        conway_genesis_from_json(load("conway-genesis.json")),
    )
    return T.create_initial_state(tc)


def with_ledger(
    nes: NewEpochState,
    *,
    accounts: Mapping[Credential, ConwayAccountState] | None = None,
    instant: Mapping[Credential, int] | None = None,
    pools: Mapping[KeyHash, StakePoolState] | None = None,
    future: Mapping[KeyHash, StakePoolParams] | None = None,
    retiring: Mapping[KeyHash, int] | None = None,
    vrfs: Mapping[VRFVerKeyHash, int] | None = None,
    fees: int | None = None,
    deposited: int | None = None,
    treasury: int | None = None,
    donation: int | None = None,
    dreps: Mapping[Credential, Any] | None = None,
    committee_creds: Mapping[Credential, Any] | None = None,
    dormant: int | None = None,
    gov: Any = None,
) -> NewEpochState:
    """``nes`` with the named parts of its ledger state replaced.

    ``dreps`` (``vsDReps``), ``committee_creds`` (``vsCommitteeState``) and ``dormant``
    (``vsNumDormantEpochs``) edit the VState; ``gov`` replaces the whole gov state.
    """
    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    cs = ls.ls_cert_state
    ds, ps = cs.dstate, cs.pstate
    if accounts is not None:
        ds = dataclasses.replace(ds, ds_accounts=ConwayAccounts(dict(accounts)))
    ps_changes: dict[str, Any] = {}
    if pools is not None:
        ps_changes["ps_stake_pools"] = dict(pools)
    if future is not None:
        ps_changes["ps_future_stake_pool_params"] = dict(future)
    if retiring is not None:
        ps_changes["ps_retiring"] = dict(retiring)
    if vrfs is not None:
        ps_changes["ps_vrf_key_hashes"] = {k: unsafe_non_zero(v) for k, v in vrfs.items()}
    ps = dataclasses.replace(ps, **ps_changes)
    us_changes: dict[str, Any] = {}
    if instant is not None:
        us_changes["utxos_instant_stake"] = ConwayInstantStake(
            {c: CompactCoin(v) for c, v in instant.items()}
        )
    if fees is not None:
        us_changes["utxos_fees"] = Coin(fees)
    if deposited is not None:
        us_changes["utxos_deposited"] = Coin(deposited)
    if donation is not None:
        us_changes["utxos_donation"] = Coin(donation)
    if gov is not None:
        us_changes["utxos_gov_state"] = gov
    us = dataclasses.replace(us, **us_changes)
    vs = cs.vstate
    vs_changes: dict[str, Any] = {}
    if dreps is not None:
        vs_changes["vs_dreps"] = dict(dreps)
    if committee_creds is not None:
        vs_changes["vs_committee_state"] = CommitteeState(dict(committee_creds))
    if dormant is not None:
        vs_changes["vs_num_dormant_epochs"] = dormant
    if vs_changes:
        cs = dataclasses.replace(cs, conway_cert_v_state=dataclasses.replace(vs, **vs_changes))
    cas = es.es_chain_account_state
    if treasury is not None:
        cas = dataclasses.replace(cas, cas_treasury=Coin(treasury))
    ls = dataclasses.replace(
        ls, ls_utxo_state=us, ls_cert_state=with_cert_state(cs, dstate=ds, pstate=ps)
    )
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_l_state=ls, es_chain_account_state=cas)
    )


def boundary(nes: NewEpochState, e_no: int | None = None) -> tuple[NewEpochState, list[Any]]:
    """EPOCH and ``nesPd`` at the boundary into ``e_no`` (default: the next epoch)."""
    e = nes.nes_el + 1 if e_no is None else e_no
    es0 = nes.nes_es
    (es2, failures), events = apply_sts_opts(EPOCH, OPTS, TRC((), es0, e), globals_())
    assert failures == ()
    flat = [ev.event if isinstance(ev, (SnapEvent, PoolReapEvent)) else ev for ev in events]
    return new_epoch_boundary_state(nes, e, es0, es2), flat


def pool_reap(nes: NewEpochState, e_no: int) -> ShelleyPoolreapState:
    """POOLREAP alone on ``nes``' epoch state (Epoch.hs:292-294), for checks of its own
    output that EPOCH overwrites later (``utxosDeposited`` is recomputed, :357).
    """
    es0 = nes.nes_es
    ls0 = es0.es_l_state
    pr0 = ShelleyPoolreapState(ls0.ls_utxo_state, es0.es_chain_account_state, ls0.ls_cert_state)
    return apply_sts(POOLREAP, TRC((), pr0, e_no))
