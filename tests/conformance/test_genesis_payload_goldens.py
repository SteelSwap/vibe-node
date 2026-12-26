"""Genesis payload decoders and the test-state injection against the 11.2.4 ledger (m7.4.18).

The goldens (tests/conformance/vectors/node/genesis/) were recorded by
``python -m vibe.tools.oracle.genesis_payload_oracle all``: cardano-ledger at
the versions cardano-node 11.2.4 is built with, run in GHCi in the ledger
oracle's ``deps`` image.

* ``payloads.json``: aeson's ``eitherDecodeStrict'`` of each JSON text as the
  ``FromJSON`` instance a genesis payload uses. vibe's decoder
  (``vibe.cardano.ledger.core._ledger_json``, the Conway ``Delegatee``) must
  accept the same texts, give the same ``Left`` text, and read an IP address as
  the same address.
* ``injection.json``: ``createInitialState`` then ``injectIntoTestState`` for the
  Conway ``TransitionConfig`` of each case's genesis files (Shelley
  Transition.hs:412-467, Conway Transition.hs:161-185), reduced to the fields
  :func:`vibe.tools.oracle.genesis_payload_oracle.project_haskell` keeps, or the
  first line of the exception. vibe's
  ``vibe.cardano.ledger.eras.conway._transition`` must build the same fields or
  stop with the same text. The stake distribution ``resetStakeDistribution``
  sets (``pool_distr``, ``mark``) is m7.4.13's ``snapShotFromInstantStake`` and
  ``calculatePoolDistr``, compared field by field with exact rationals.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import json
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core import _ledger_json as L
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.core.credential import (
    credential_hash,
    is_key_hash_obj,
    is_script_hash_obj,
)
from vibe.cardano.ledger.core.genesis_json import parse_map
from vibe.cardano.ledger.core.state.stake_pool import MultiHostName, SingleHostAddr
from vibe.cardano.ledger.eras.alonzo.genesis import alonzo_genesis_from_json
from vibe.cardano.ledger.eras.conway import _transition as T
from vibe.cardano.ledger.eras.conway._genesis_json import delegatee_from_json
from vibe.cardano.ledger.eras.conway.genesis import conway_genesis_from_json
from vibe.cardano.ledger.eras.conway.transition import mk_transition_config
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley import _injection as inj
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parent / "vectors/node/genesis"


def _golden(name: str) -> dict[str, Any]:
    path = VECTORS / f"{name}.json"
    if not path.exists():
        pytest.skip(f"{path.name} not recorded")
    return json.loads(path.read_text())


# ---------------------------------------------------------------------------
# payloads.json
# ---------------------------------------------------------------------------

_DECODERS = {
    "Credential": L.parse_credential,
    "CredentialKey": parse_map(L.parse_credential_key, a.parse_integer),
    "KeyHash": L.parse_key_hash,
    "IPv4": L.parse_ipv4,
    "IPv6": L.parse_ipv6,
    "StakePoolRelay": L.parse_stake_pool_relay,
    "PoolMetadata": L.parse_pool_metadata,
    "BlsKey": L.parse_bls_key,
    "AccountAddress": L.parse_account_address,
    "StakePoolParams": L.parse_stake_pool_params,
    "DRep": L.parse_drep,
    "DRepState": L.parse_drep_state,
    "Delegatee": delegatee_from_json,
    "Anchor": L.parse_anchor,
}

PAYLOADS = _golden("payloads")["cases"] if (VECTORS / "payloads.json").exists() else []


@pytest.mark.parametrize(
    "case", PAYLOADS, ids=[f"{i}-{c['type']}" for i, c in enumerate(PAYLOADS)]
)
def test_payload_decodes_like_the_ledger(case: dict[str, Any]) -> None:
    try:
        value = a.decode_strict(case["json"].encode(), _DECODERS[case["type"]])
    except ValueError as e:
        assert "error" in case, f"vibe refused what Haskell accepts: {e}"
        assert str(e) == case["error"]
        return
    assert "error" not in case, f"vibe accepted what Haskell refuses: {case['error']}"
    if "show" in case:  # iproute's ``show``, read back as an address
        assert value == ipaddress.ip_address(json.loads(case["show"]))


def test_payload_goldens_cover_every_decoder() -> None:
    if not PAYLOADS:
        pytest.skip("payloads.json not recorded")
    assert {c["type"] for c in PAYLOADS} == set(_DECODERS)
    assert sum("error" not in c for c in PAYLOADS if c["type"] in ("IPv4", "IPv6")) >= 40


# ---------------------------------------------------------------------------
# injection.json
# ---------------------------------------------------------------------------

INJECTION = _golden("injection")["cases"] if (VECTORS / "injection.json").exists() else {}
OK_CASES = sorted(n for n, c in INJECTION.items() if "state" in c)
ERROR_CASES = sorted(n for n, c in INJECTION.items() if "error" in c)
HANG_CASES = sorted(n for n, c in INJECTION.items() if "hangs" in c)
_JSON_STREAM = "JSON parse error: "


def _tc(case: dict[str, Any]) -> Any:
    g = case["genesis"]
    return mk_transition_config(
        shelley_genesis_from_json(a.loads(json.dumps(g["shelley"]))),
        alonzo_genesis_from_json(a.loads(json.dumps(g["alonzo"]))),
        conway_genesis_from_json(a.loads(json.dumps(g["conway"]))),
    )


def _fs(case: dict[str, Any], tmp: Path) -> Any:
    for name, rec in case["files"].items():
        data = rec["utf8"].encode() if "utf8" in rec else bytes.fromhex(rec["hex"])
        (tmp / name).write_bytes(data)
    return io_has_fs(MountPoint(str(tmp)))


def _inject_before_reset(has_fs: Any, tc: Any) -> Any:
    """``conwayInjectIntoTestState`` up to ``resetStakeDistribution`` (CT.hs:161-185)."""
    cg = tc.ctc_conway_genesis
    nes = T.alonzo_inject_cost_models(tc, T.create_initial_state(tc))
    dreps = inj.resolve_injection_source(
        "initialDReps", cg.cg_extra_config, lambda e: e.cec_initial_dreps, cg.cg_initial_dreps
    )
    delegs = inj.resolve_injection_source(
        "delegs", cg.cg_extra_config, lambda e: e.cec_delegs, cg.cg_delegs
    )
    nes = T.inject_initial_funds_and_staking(has_fs, tc, nes)
    return T.inject_dreps_then_delegs(Network.TESTNET, has_fs, dreps, delegs, nes)


def _norm(v: object) -> object:
    """A JSON value as the golden file holds it (numbers through ``json``)."""
    return json.loads(a.dumps(v))


def _cred_text(c: object) -> str:
    if is_script_hash_obj(c):
        return "scriptHash-" + credential_hash(c).hex()
    assert is_key_hash_obj(c)
    return "keyHash-" + credential_hash(c).hex()


def _cred_obj(c: object) -> str:
    if is_script_hash_obj(c):
        return json.dumps({"scriptHash": credential_hash(c).hex()})
    assert is_key_hash_obj(c)
    return json.dumps({"keyHash": credential_hash(c).hex()})


def _drep_text(d: object) -> str | None:
    if d is None:
        return None
    if isinstance(d, DRepAlwaysAbstain):
        return "drep-alwaysAbstain"
    if isinstance(d, DRepAlwaysNoConfidence):
        return "drep-alwaysNoConfidence"
    if isinstance(d, DRepKeyHash):
        return "drep-keyHash-" + bytes(d.key_hash).hex()
    assert isinstance(d, DRepScriptHash)
    return "drep-scriptHash-" + bytes(d.script_hash).hex()


def _bytes(x: object) -> bytes:
    if isinstance(x, bytes | bytearray):
        return bytes(x)
    fs = dataclasses.fields(x)  # type: ignore[arg-type]
    assert len(fs) == 1, x
    return _bytes(getattr(x, fs[0].name))


def _relay(r: object) -> object:
    """``toJSON :: StakePoolRelay`` (StakePool.hs:396-416)."""
    if isinstance(r, SingleHostAddr):
        return {
            "single host address": {
                "IPv4": None if r.ipv4 is None else str(r.ipv4),
                "IPv6": None if r.ipv6 is None else str(r.ipv6),
                "port": None if r.port is None else r.port.port,
            }
        }
    if isinstance(r, MultiHostName):
        return {"multi host name": {"dnsName": r.dns_name.text}}
    return {
        "single host name": {
            "dnsName": r.dns_name.text,  # type: ignore[attr-defined]
            "port": None if r.port is None else r.port.port,  # type: ignore[attr-defined]
        }
    }


def _anchor(an: object) -> object:
    if an is None:
        return None
    return {"dataHash": _bytes(an.data_hash).hex(), "url": an.url}  # type: ignore[attr-defined]


def project_vibe(nes: Any) -> dict[str, Any]:
    """Return vibe's ``NewEpochState`` reduced to the fields ``project_haskell`` keeps."""
    es = nes.nes_es
    us = es.es_l_state.ls_utxo_state
    cs = es.es_l_state.ls_cert_state
    gs = us.utxos_gov_state
    pools = {}
    for pid, sps in cs.pstate.ps_stake_pools.items():
        md = sps.sps_metadata
        pools[bytes(pid).hex()] = {
            "vrf": _bytes(sps.sps_vrf).hex(),
            "pledge": sps.sps_pledge.un_coin,
            "cost": sps.sps_cost.un_coin,
            "margin": _norm(sps.sps_margin.to_json()),
            "account": json.loads(_cred_obj(sps.sps_account_id.credential)),
            "owners": sorted(bytes(o).hex() for o in sps.sps_owners),
            "relays": [_relay(r) for r in sps.sps_relays],
            "metadata": None if md is None else {"hash": md.pm_hash.hex(), "url": md.pm_url.text},
            "bls": None if sps.sps_bls_key is None else "bls",
            "deposit": sps.sps_deposit.un_compact_coin,
            "delegators": sorted(_cred_obj(c) for c in sps.sps_delegators),
        }
    dreps = {}
    for cred, st in cs.vstate.vs_dreps.items():
        dreps[_cred_text(cred)] = {
            "expiry": st.drep_expiry,
            "deposit": st.drep_deposit.un_compact_coin,
            "anchor": _anchor(st.drep_anchor),
            "delegs": sorted(_cred_obj(c) for c in st.drep_delegs),
        }
    accounts = {
        _cred_text(c): [
            st.balance.un_compact_coin,
            st.deposit.un_compact_coin,
            None if st.stake_pool_delegation is None else bytes(st.stake_pool_delegation).hex(),
            _drep_text(st.drep_delegation),
        ]
        for c, st in cs.dstate.ds_accounts.accounts_map.items()
    }
    return {
        "el": nes.nes_el,
        "treasury": es.es_chain_account_state.cas_treasury.un_coin,
        "reserves": es.es_chain_account_state.cas_reserves.un_coin,
        "deposited": us.utxos_deposited.un_coin,
        "fees": us.utxos_fees.un_coin,
        "utxo": {
            f"{_bytes(i.transaction_id).hex()}#{i.index}": [o.compact_addr().hex(), o.coin()]
            for i, o in us.utxos_utxo.un_utxo.items()
        },
        "instant_stake": {
            _cred_text(c): v.un_compact_coin
            for c, v in us.utxos_instant_stake.instant_stake_credentials.items()
        },
        "accounts": accounts,
        "gen_delegs": {
            bytes(k).hex(): {"delegate": bytes(p.key_hash).hex(), "vrf": _bytes(p.vrf_hash).hex()}
            for k, p in cs.dstate.ds_gen_delegs.gen_delegs.items()
        },
        "pools": pools,
        "dreps": dreps,
        "cur_pparams": _norm(gs.cgs_cur_pparams.to_json()),
        "prev_pparams": _norm(gs.cgs_prev_pparams.to_json()),
        "committee": None if gs.cgs_committee is None else "committee",
        "constitution": {"anchor": _anchor(gs.cgs_constitution.anchor)},
        "proposals": len(gs.cgs_proposals.p_props),
        "ratify_state": _ratify(gs.cgs_drep_pulsing_state),
    }


def _ratify(dr: Any) -> dict[str, Any]:
    """The ``DRComplete`` ratify state of ``emptyGovState`` (Conway/Governance.hs:381-382)."""
    rs = dr.ratify_state
    ens = rs.rs_enact_state
    ids = ens.ens_prev_gov_action_ids
    return {
        "enactedGovActions": list(rs.rs_enacted),
        "expiredGovActions": sorted(rs.rs_expired),
        "ratificationDelayed": rs.rs_delayed,
        "nextEnactState": {
            "committee": None if ens.ens_committee is None else "committee",
            "constitution": {"anchor": _anchor(ens.ens_constitution.anchor)},
            "curPParams": _norm(ens.ens_cur_pparams.to_json()),
            "prevPParams": _norm(ens.ens_prev_pparams.to_json()),
            "prevGovActionIds": [getattr(ids, f.name) for f in dataclasses.fields(ids)],
        },
    }


_COMPARED = (
    "el", "treasury", "reserves", "deposited", "fees", "utxo", "instant_stake", "accounts",
    "gen_delegs", "pools", "dreps", "cur_pparams", "prev_pparams", "committee", "constitution",
    "proposals", "ratify_state",
)  # fmt: skip


def _haskell_view(state: dict[str, Any]) -> dict[str, Any]:
    out = {k: state[k] for k in _COMPARED}
    for p in out["pools"].values():
        p["bls"] = None if p["bls"] is None else "bls"
    out["committee"] = None if out["committee"] is None else "committee"
    out["constitution"] = {"anchor": out["constitution"]["anchor"]}
    rs = state["ratify_state"]
    ens = rs["nextEnactState"]
    out["ratify_state"] = {
        "enactedGovActions": rs["enactedGovActions"],
        "expiredGovActions": rs["expiredGovActions"],
        "ratificationDelayed": rs["ratificationDelayed"],
        "nextEnactState": {
            "committee": ens["committee"],
            "constitution": {"anchor": ens["constitution"]["anchor"]},
            "curPParams": ens["curPParams"],
            "prevPParams": ens["prevPParams"],
            "prevGovActionIds": list(ens["prevGovActionIds"].values()),
        },
    }
    assert state["future_pparams"] == {"tag": "NoPParamsUpdate"}
    out["proposals"] = len(state["proposals"])
    return out


@pytest.mark.parametrize("name", OK_CASES)
def test_injected_state_equals_the_ledger(name: str, tmp_path: Path) -> None:
    case = INJECTION[name]
    nes = _inject_before_reset(_fs(case, tmp_path), _tc(case))
    want = _haskell_view(case["state"])
    got = project_vibe(nes)
    for k in _COMPARED:
        assert got[k] == want[k], k


@pytest.mark.parametrize("name", ERROR_CASES)
def test_injection_error_equals_the_ledger(name: str, tmp_path: Path) -> None:
    case = INJECTION[name]
    with pytest.raises(Exception) as ei:
        T.inject_into_test_state(_fs(case, tmp_path), _tc(case), T.create_initial_state(_tc(case)))
    got, want = str(ei.value).split("\n")[0], case["error"]
    if _JSON_STREAM in want and "decodeUtf8" not in want:
        # json-stream's own syntax messages are not ported (gap "Genesis files:
        # injection file parse errors are not json-stream's"): the prefix must agree.
        cut = want.index(_JSON_STREAM) + len(_JSON_STREAM)
        assert got[:cut] == want[:cut]
    else:
        assert got == want


@pytest.mark.parametrize("name", HANG_CASES)
def test_injection_file_haskell_never_finishes(name: str, tmp_path: Path) -> None:
    """json-stream asks for more input after the end of the file and the fold spins
    (``go (cont BS.empty) (pure ())``, Genesis.hs:917-921): an empty, blank or
    unterminated file, or a bare number or literal. vibe stops with a parse error
    instead (gap "Genesis files: injection file parse errors are not json-stream's").
    """
    case = INJECTION[name]
    with pytest.raises(inj.InjectionParseError, match=r"^Parse error in injection file x\.json: "):
        T.inject_into_test_state(_fs(case, tmp_path), _tc(case), T.create_initial_state(_tc(case)))


def _ratio(r: Fraction) -> dict[str, int]:
    return {"denominator": r.denominator, "numerator": r.numerator}


def project_vibe_stake(nes: Any) -> dict[str, Any]:
    """Vibe's ``nesPd`` and mark snapshot in the shape of Haskell's ``ToJSON``
    (``PoolDistr``, ``SnapShot``/``StakePoolSnapShot``, SnapShots.hs, PoolDistr.hs).
    """
    pd = nes.nes_pd
    ms = nes.nes_es.es_snapshots.ss_stake_mark
    snap = ms.ms_snap_shot
    return {
        "pool_distr": {
            "pdTotalActiveStake": pd.pd_total_active_stake.un_non_zero.un_coin,
            "unPoolDistr": {
                bytes(pid).hex(): {
                    "individualPoolStake": _ratio(ips.individual_pool_stake),
                    "individualPoolStakeVrf": _bytes(ips.individual_pool_stake_vrf).hex(),
                    "individualTotalPoolStake": ips.individual_total_pool_stake.un_compact_coin,
                }
                for pid, ips in pd.un_pool_distr.items()
            },
        },
        "mark": {
            "epochNo": ms.ms_epoch_no,
            "leiosCommitteeSize": ms.ms_leios_committee_size,
            "snapShot": {
                "activeStake": {
                    _cred_text(c): {
                        "swdDelegation": bytes(swd.swd_delegation).hex(),
                        "swdStake": swd.swd_stake.un_non_zero.un_compact_coin,
                    }
                    for c, swd in snap.ss_active_stake.un_active_stake.items()
                },
                "stakePoolsSnapShot": {
                    bytes(pid).hex(): {
                        "accountId": json.loads(_cred_obj(spss.spss_account_id.credential)),
                        "blsKey": None if spss.spss_bls_key is None else "bls",
                        "cost": spss.spss_cost.un_coin,
                        "margin": _norm(spss.spss_margin.to_json()),
                        "numDelegators": spss.spss_num_delegators,
                        "pledge": spss.spss_pledge.un_coin,
                        "selfDelegatedOwners": sorted(
                            bytes(o).hex() for o in spss.spss_self_delegated_owners
                        ),
                        "selfDelegatedOwnersStake": spss.spss_self_delegated_owners_stake.un_coin,
                        "stake": spss.spss_stake.un_compact_coin,
                        "stakeRatio": _ratio(spss.spss_stake_ratio),
                        "vrf": _bytes(spss.spss_vrf).hex(),
                    }
                    for pid, spss in snap.ss_stake_pools_snap_shot.items()
                },
            },
        },
    }


@pytest.mark.parametrize("name", OK_CASES)
def test_reset_stake_distribution_equals_the_ledger(name: str, tmp_path: Path) -> None:
    """``resetStakeDistribution`` (T.hs:596-614): ``nesPd`` and the mark, exactly
    (rationals as numerator/denominator, Word64 per-pool sums, Integer totals).
    """
    case = INJECTION[name]
    tc = _tc(case)
    nes = T.inject_into_test_state(_fs(case, tmp_path), tc, T.create_initial_state(tc))
    want = {"pool_distr": case["state"]["pool_distr"], "mark": case["state"]["mark"]}
    for p in want["mark"]["snapShot"]["stakePoolsSnapShot"].values():
        p["blsKey"] = None if p["blsKey"] is None else "bls"
        p["selfDelegatedOwners"] = sorted(p["selfDelegatedOwners"])
    got = project_vibe_stake(nes)
    assert got["pool_distr"] == want["pool_distr"]
    assert got["mark"] == want["mark"]
    assert nes.nes_es.es_snapshots.ss_stake_mark_pool_distr == nes.nes_pd


def test_injection_goldens_cover_the_branches() -> None:
    if not INJECTION:
        pytest.skip("injection.json not recorded")
    assert {"devnet", "legacy", "deleg_paths", "file_sources"} <= set(OK_CASES)
    assert len(ERROR_CASES) >= 10
    # The value checked against a hand-written expectation, so the projection is not vacuous.
    s = INJECTION["deleg_paths"]["state"]
    assert sorted(s["pools"]["a1" * 28]["delegators"]) == [
        json.dumps({"keyHash": "52" * 28}),
        json.dumps({"keyHash": "54" * 28}),
    ]
