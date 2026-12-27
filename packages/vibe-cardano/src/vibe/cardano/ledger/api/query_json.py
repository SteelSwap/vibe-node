"""``ToJSON`` of the ledger-state query results (the ``itGoldenToJSON`` values).

One function per ``query*`` result of ``ledger.api.state_query``, giving the aeson
``Value`` as Python data (``dict``/``list``/``str``/``int``/``Decimal``/``None``).
:func:`vibe.cardano.ledger.core._aeson.dumps` prints it; objects are ``KeyMap``s, so
callers print the keys sorted. The cardano-ledger-api goldens
(``libs/cardano-ledger-api/golden/conway/json``) are ``encodePretty`` of these values
(QuerySpec.hs:95-101, ``itGoldenToJSON``, cardano-ledger-core testlib
Test/Cardano/Ledger/Common.hs:172-221).

The instances, at cardano-ledger 8af7a3a9 (``LC`` = libs/cardano-ledger-core/src/Cardano/Ledger,
``CG`` = eras/conway/impl/src/Cardano/Ledger/Conway/Governance, ``Q`` =
libs/cardano-ledger-api/src/Cardano/Ledger/Api/State/Query):

* ``Credential``: ``{"keyHash": h}``/``{"scriptHash": h}``; as a key ``credToText``,
  ``"keyHash-<h>"``/``"scriptHash-<h>"`` (LC/Credential.hs:152-196). ``DRep``:
  ``dRepToText``, ``"drep-alwaysAbstain"``, ``"drep-alwaysNoConfidence"``,
  ``"drep-" <> credToText`` (LC/DRep.hs:130-143). ``KeyHash``, ``ScriptHash``,
  ``SafeHash``, ``TxId`` and the VRF key hash: hex text.
* ``AccountAddress`` ``{network, credential}`` (LC/Address.hs:224-229); ``Network``
  Generic (``"Testnet"``/``"Mainnet"``); ``Anchor`` ``{url, dataHash}``
  (LC/BaseTypes.hs:1026-1031); ``UnitInterval`` a number or a ratio
  (LC/BaseTypes.hs:430-436); ``Rational`` aeson's ``{numerator, denominator}``.
* ``StakePoolParams`` (LC/State/StakePool.hs:574-587), ``PoolMetadata`` (:338-343),
  ``StakePoolRelay`` (:396-418), ``BlsKey`` (:490-499).
* ``DRepState`` (LC/DRep.hs:201-211), ``ChainAccountState`` (LC/State/ChainAccount.hs:55-59),
  ``FuturePParams`` Generic (LC/State/Governance.hs:90-107).
* ``QueryPoolStateResult`` (Q.hs:487-494), ``StakeSnapshot(s)`` (Q.hs:572-640),
  ``QueryResultIndividualPoolStake``/``QueryResultPoolDistr`` (Q.hs:778-790);
  ``MemberStatus``, ``HotCredAuthStatus``, ``NextEpochChange`` Generic,
  ``CommitteeMember(s)State`` (Q/Governance.hs:36-175).
* Governance: ``GovActionId`` (CG/Procedures.hs:202-207), ``GovActionState``
  (:286-299), ``Vote`` Generic (:417), ``ProposalProcedure`` (:594-604),
  ``GovRelation`` (:824-836), ``GovAction`` Generic (:931), ``Committee`` (:664-669),
  ``Constitution`` (:1031-1035); ``Proposals`` the ``OMap``'s values in order
  (CG/Proposals.hs:270-272, cardano-data Data/OMap/Strict.hs:397-399);
  ``EnactState`` (CG/Internal.hs:192-205), ``RatifyState`` (:306-315);
  ``ConwayGovState`` (CG.hs:395-408); ``DefaultVote`` (CG.hs:558-562).

aeson ``Generic`` defaults (``defaultOptions``): a sum of nullary constructors is the
constructor name; any other sum is ``TaggedObject "tag" "contents"``, ``contents``
being the one field or the array of fields, and absent for a nullary constructor.
``Map k v`` with a text key is an object; with a key that has no ``ToJSONKey`` text
form (``AccountAddress``) it is the array of ``[k, v]`` pairs in ``Map`` order. A
``Set`` is the array in ``Ord`` order.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from fractions import Fraction
from typing import Any

from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.api.state_query import (
    CommitteeMembersState,
    CommitteeMemberState,
    MemberAuthorized,
    MemberNotAuthorized,
    MemberResigned,
    MemberStatus,
    NoChangeExpected,
    QueryPoolStateResult,
    QueryResultIndividualPoolStake,
    QueryResultPoolDistr,
    StakeSnapshot,
    StakeSnapshots,
    TermAdjusted,
    ToBeEnacted,
    ToBeExpired,
    ToBeRemoved,
)
from vibe.cardano.ledger.core._aeson import rational_to_json
from vibe.cardano.ledger.core.address import AccountAddress
from vibe.cardano.ledger.core.base_types import NonZero, Port, ProtVer, UnitInterval
from vibe.cardano.ledger.core.credential import cred_ord, credential_hash, is_key_hash_obj
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.governance import (
    DefinitePParamsUpdate,
    NoPParamsUpdate,
    PotentialPParamsUpdate,
)
from vibe.cardano.ledger.core.state.stake_pool import (
    BlsKey,
    MultiHostName,
    PoolMetadata,
    SingleHostAddr,
    SingleHostName,
    StakePoolParams,
    StakePoolRelay,
)
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import extract_drep_pulsing_state
from vibe.cardano.ledger.eras.conway.governance.enact import EnactState, RatifyState
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    Constitution,
    GovActionId,
    HardForkInitiation,
    InfoAction,
    NewConstitution,
    NoConfidence,
    ParameterChange,
    ProposalProcedure,
    TreasuryWithdrawals,
    UpdateCommittee,
    Vote,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    GovRelation,
    Proposals,
)
from vibe.cardano.ledger.eras.conway.governance.state import (
    Committee,
    ConwayGovState,
    DefaultVote,
)
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DRepAlwaysAbstain,
    DRepAlwaysNoConfidence,
    DRepKeyHash,
    DRepScriptHash,
)

__haskell_api__ = "Cardano.Ledger.Api.State.Query"

Json = Any
ToJson = Callable[[Any], Json]

# ---------------------------------------------------------------------------
# Leaves
# ---------------------------------------------------------------------------


def hex_json(h: bytes) -> str:
    """A hash (``KeyHash``, ``ScriptHash``, ``SafeHash``, ``TxId``, VRF key hash): hex text."""
    return bytes(h).hex()


def coin_json(c: object) -> int:
    """``Coin``, ``CompactForm Coin`` and ``NonZero Coin``: the integer (``deriving newtype``)."""
    if isinstance(c, NonZero):
        c = c.un_non_zero
    if isinstance(c, int):
        return c
    return c.to_json()  # type: ignore[attr-defined, no-any-return]


def credential_json(c: Credential) -> dict[str, str]:
    """``toJSON (Credential kr)`` (Credential.hs:152-156)."""
    return {("keyHash" if is_key_hash_obj(c) else "scriptHash"): credential_hash(c).hex()}


def credential_key(c: Credential) -> str:
    """``credToText`` (Credential.hs:167-168, 192-196): the ``ToJSONKey`` text."""
    return ("keyHash-" if is_key_hash_obj(c) else "scriptHash-") + credential_hash(c).hex()


def drep_text(d: object) -> str:
    """``dRepToText`` (DRep.hs:136-140)."""
    if isinstance(d, DRepAlwaysAbstain):
        return "drep-alwaysAbstain"
    if isinstance(d, DRepAlwaysNoConfidence):
        return "drep-alwaysNoConfidence"
    if isinstance(d, DRepKeyHash):
        return "drep-keyHash-" + hex_json(d.key_hash)
    if isinstance(d, DRepScriptHash):
        return "drep-scriptHash-" + hex_json(d.script_hash)
    raise TypeError(f"not a DRep: {d!r}")


def unit_interval_json(u: object) -> Json:
    """``toJSON (BoundedRatio b Word64)`` (BaseTypes.hs:430-436)."""
    if isinstance(u, UnitInterval):
        return u.to_json()
    bounded = UnitInterval.bound_rational(Fraction(u))  # type: ignore[arg-type]
    if bounded is None:
        raise ValueError(f"not a UnitInterval: {u!r}")
    return bounded.to_json()


def rational_json(r: Fraction) -> dict[str, int]:
    """The aeson ``ToJSON (Ratio a)``: ``{"numerator", "denominator"}``."""
    return rational_to_json(Fraction(r))


def maybe_json(f: ToJson, v: object) -> Json:
    """``Maybe``/``StrictMaybe``: ``null`` or the value."""
    return None if v is None else f(v)


def text_map(key: Callable[[Any], str], val: ToJson, m: Mapping[Any, Any]) -> dict[str, Json]:
    """``Map k v`` with a text ``ToJSONKey``: an object."""
    return {key(k): val(v) for k, v in m.items()}


def cred_set_json(s: Iterable[Credential]) -> list[Json]:
    """``Set (Credential r)``: the array in ``Ord`` order (``ScriptHashObj`` first)."""
    return [credential_json(c) for c in sorted(s, key=cred_ord)]


def tagged(tag: str, *contents: Json) -> dict[str, Json]:
    """The aeson ``Generic`` ``TaggedObject "tag" "contents"`` of a non-nullary-sum constructor."""
    if not contents:
        return {"tag": tag}
    return {"tag": tag, "contents": contents[0] if len(contents) == 1 else list(contents)}


def anchor_json(a: Anchor) -> dict[str, Json]:
    """``Anchor`` (BaseTypes.hs:1026-1031)."""
    return {"url": a.url, "dataHash": hex_json(a.data_hash)}


def account_address_json(a: AccountAddress) -> dict[str, Json]:
    """``AccountAddress`` (Address.hs:224-229); ``Network`` is Generic (``"Testnet"``)."""
    return {
        "network": a.network_id.name.capitalize(),
        "credential": credential_json(a.account_id.credential),
    }


def _account_address_ord(a: AccountAddress) -> tuple[int, tuple[int, bytes]]:
    return int(a.network_id), cred_ord(a.account_id.credential)


# ---------------------------------------------------------------------------
# Pools
# ---------------------------------------------------------------------------


def bls_key_json(k: BlsKey) -> dict[str, str]:
    """``BlsKey`` (StakePool.hs:490-499)."""
    return {
        "blsPubKey": k.bls_pub_key.hex(),
        "blsPossessionProof": k.bls_possession_proof.hex(),
    }


def pool_metadata_json(m: PoolMetadata) -> dict[str, str]:
    """``PoolMetadata`` (StakePool.hs:338-343); ``Url``/``DnsName`` are their text."""
    return {"url": m.pm_url.text, "hash": m.pm_hash.hex()}


def _port(p: Port) -> int:
    """``Port``: the ``Word16`` (``deriving newtype ToJSON``)."""
    return p.port


def relay_json(r: StakePoolRelay) -> dict[str, Json]:
    """``StakePoolRelay`` (StakePool.hs:396-418); ``IPv4``/``IPv6`` as iproute's text."""
    if isinstance(r, SingleHostAddr):
        return {
            "single host address": {
                "port": maybe_json(_port, r.port),
                "IPv4": maybe_json(str, r.ipv4),
                "IPv6": maybe_json(str, r.ipv6),
            }
        }
    if isinstance(r, SingleHostName):
        return {
            "single host name": {"port": maybe_json(_port, r.port), "dnsName": r.dns_name.text}
        }
    if isinstance(r, MultiHostName):
        return {"multi host name": {"dnsName": r.dns_name.text}}
    raise TypeError(f"not a StakePoolRelay: {r!r}")


def stake_pool_params_json(p: StakePoolParams) -> dict[str, Json]:
    """``StakePoolParams`` (StakePool.hs:574-587)."""
    return {
        "poolId": hex_json(p.spp_id),
        "vrf": hex_json(p.spp_vrf),
        "blsKey": maybe_json(bls_key_json, p.spp_bls_key),
        "pledge": coin_json(p.spp_pledge),
        "cost": coin_json(p.spp_cost),
        "margin": unit_interval_json(p.spp_margin),
        "accountAddress": account_address_json(p.spp_account_address),
        "owners": [hex_json(o) for o in sorted(p.spp_owners)],
        "relays": [relay_json(r) for r in p.spp_relays],
        "metadata": maybe_json(pool_metadata_json, p.spp_metadata),
    }


def query_pool_state_json(r: QueryPoolStateResult) -> dict[str, Json]:
    """``QueryPoolStateResult`` (Query.hs:487-494)."""
    return {
        "stakePoolParams": text_map(hex_json, stake_pool_params_json, r.qpsr_stake_pool_params),
        "futureStakePoolParams": text_map(
            hex_json, stake_pool_params_json, r.qpsr_future_stake_pool_params
        ),
        "retiring": text_map(hex_json, int, r.qpsr_retiring),
        "deposits": text_map(hex_json, coin_json, r.qpsr_deposits),
    }


def _snapshot_json(s: StakeSnapshot) -> dict[str, int]:
    """``stakeSnapshotToPair`` (Query.hs:572-586)."""
    return {
        "stakeMark": coin_json(s.ss_mark_pool),
        "stakeSet": coin_json(s.ss_set_pool),
        "stakeGo": coin_json(s.ss_go_pool),
    }


def stake_snapshots_json(s: StakeSnapshots) -> dict[str, Json]:
    """``stakeSnapshotsToPair`` (Query.hs:621-640)."""
    return {
        "pools": text_map(hex_json, _snapshot_json, s.ss_stake_snapshots),
        "total": {
            "stakeMark": coin_json(s.ss_mark_total),
            "stakeSet": coin_json(s.ss_set_total),
            "stakeGo": coin_json(s.ss_go_total),
        },
    }


def _individual_pool_stake_json(s: QueryResultIndividualPoolStake) -> dict[str, Json]:
    """``QueryResultIndividualPoolStake`` (Query.hs:778-784): the BLS key only when present."""
    out: dict[str, Json] = {
        "individualPoolStake": rational_json(s.qrips_stake),
        "individualTotalPoolStake": coin_json(s.qrips_total_stake),
        "individualPoolStakeVrf": hex_json(s.qrips_vrf),
    }
    if s.qrips_bls is not None:
        out["individualPoolStakeBls"] = bls_key_json(s.qrips_bls)
    return out


def pool_distr_json(p: QueryResultPoolDistr) -> dict[str, Json]:
    """``QueryResultPoolDistr`` (Query.hs:786-790)."""
    return {
        "unPoolDistr": text_map(hex_json, _individual_pool_stake_json, p.qrpd_distr),
        "pdTotalActiveStake": coin_json(p.qrpd_total_active_stake),
    }


def chain_account_state_json(s: ChainAccountState) -> dict[str, int]:
    """``ChainAccountState`` (ChainAccount.hs:55-59)."""
    return {"treasury": coin_json(s.cas_treasury), "reserves": coin_json(s.cas_reserves)}


# ---------------------------------------------------------------------------
# DReps and the committee
# ---------------------------------------------------------------------------


def drep_state_json(s: DRepState) -> dict[str, Json]:
    """``DRepState`` (DRep.hs:201-211): no delegators; the anchor only when present."""
    out: dict[str, Json] = {"expiry": s.drep_expiry, "deposit": coin_json(s.drep_deposit)}
    if s.drep_anchor is not None:
        out["anchor"] = anchor_json(s.drep_anchor)
    return out


def _hot_cred_auth_status_json(s: object) -> dict[str, Json]:
    """``HotCredAuthStatus`` Generic (Governance.hs:57-61)."""
    if isinstance(s, MemberAuthorized):
        return tagged("MemberAuthorized", credential_json(s.credential))
    if isinstance(s, MemberNotAuthorized):
        return tagged("MemberNotAuthorized")
    if isinstance(s, MemberResigned):
        return tagged("MemberResigned", maybe_json(anchor_json, s.anchor))
    raise TypeError(f"not a HotCredAuthStatus: {s!r}")


_NULLARY_CHANGES = {
    ToBeEnacted: "ToBeEnacted",
    ToBeRemoved: "ToBeRemoved",
    NoChangeExpected: "NoChangeExpected",
    ToBeExpired: "ToBeExpired",
}


def _next_epoch_change_json(c: object) -> dict[str, Json]:
    """``NextEpochChange`` Generic (Governance.hs:72-80): not all nullary, so tagged."""
    if isinstance(c, TermAdjusted):
        return tagged("TermAdjusted", c.epoch_no)
    return tagged(_NULLARY_CHANGES[type(c)])


_MEMBER_STATUS = {
    MemberStatus.ACTIVE: "Active",
    MemberStatus.EXPIRED: "Expired",
    MemberStatus.UNRECOGNIZED: "Unrecognized",
}


def _member_state_json(s: CommitteeMemberState) -> dict[str, Json]:
    """``CommitteeMemberState`` (Governance.hs:132-139); ``MemberStatus`` all nullary."""
    return {
        "hotCredsAuthStatus": _hot_cred_auth_status_json(s.cms_hot_cred_auth_status),
        "status": _MEMBER_STATUS[s.cms_status],
        "expiration": s.cms_expiration,
        "nextEpochChange": _next_epoch_change_json(s.cms_next_epoch_change),
    }


def committee_members_state_json(s: CommitteeMembersState) -> dict[str, Json]:
    """``CommitteeMembersState`` (Governance.hs:169-175)."""
    return {
        "committee": text_map(credential_key, _member_state_json, s.cs_committee),
        "threshold": maybe_json(unit_interval_json, s.cs_threshold),
        "epoch": s.cs_epoch_no,
    }


# ---------------------------------------------------------------------------
# Governance
# ---------------------------------------------------------------------------


def gov_action_id_json(g: GovActionId) -> dict[str, Json]:
    """``GovActionId`` (Procedures.hs:202-207); ``GovActionIx`` the ``Word16``."""
    return {"txId": hex_json(g.tx_id), "govActionIx": g.gov_action_ix}


_VOTE = {Vote.VOTE_NO: "VoteNo", Vote.VOTE_YES: "VoteYes", Vote.ABSTAIN: "Abstain"}


def vote_json(v: Vote) -> str:
    """``Vote`` Generic (Procedures.hs:408-417): the constructor name."""
    return _VOTE[Vote(v)]


def constitution_json(c: Constitution) -> dict[str, Json]:
    """``Constitution`` (Procedures.hs:1031-1035): the script only when present."""
    out: dict[str, Json] = {"anchor": anchor_json(c.anchor)}
    if c.guardrails_script_hash is not None:
        out["script"] = hex_json(c.guardrails_script_hash)
    return out


def committee_json(c: Committee) -> dict[str, Json]:
    """``Committee`` (Procedures.hs:664-669)."""
    return {
        "members": text_map(credential_key, int, c.committee_members),
        "threshold": unit_interval_json(c.committee_threshold),
    }


def _prot_ver_json(pv: object) -> dict[str, int]:
    if isinstance(pv, ProtVer):
        return pv.to_json()
    major, minor = pv  # type: ignore[misc]
    return {"major": major, "minor": minor}


def gov_action_json(a: object) -> dict[str, Json]:
    """``GovAction`` Generic (Procedures.hs:868-931)."""
    gid = lambda g: maybe_json(gov_action_id_json, g)  # noqa: E731
    script = lambda s: maybe_json(hex_json, s)  # noqa: E731
    if isinstance(a, ParameterChange):
        return tagged(
            "ParameterChange",
            gid(a.prev_gov_action_id),
            a.pparams_update.to_json(),
            script(a.guardrails_script_hash),
        )
    if isinstance(a, HardForkInitiation):
        return tagged(
            "HardForkInitiation", gid(a.prev_gov_action_id), _prot_ver_json(a.protocol_version)
        )
    if isinstance(a, TreasuryWithdrawals):
        pairs = sorted(a.withdrawals.items(), key=lambda kv: _account_address_ord(kv[0]))
        return tagged(
            "TreasuryWithdrawals",
            [[account_address_json(k), coin_json(v)] for k, v in pairs],
            script(a.guardrails_script_hash),
        )
    if isinstance(a, NoConfidence):
        return tagged("NoConfidence", gid(a.prev_gov_action_id))
    if isinstance(a, UpdateCommittee):
        return tagged(
            "UpdateCommittee",
            gid(a.prev_gov_action_id),
            cred_set_json(a.members_to_remove),
            text_map(credential_key, int, a.members_to_add),
            unit_interval_json(a.threshold),
        )
    if isinstance(a, NewConstitution):
        return tagged(
            "NewConstitution", gid(a.prev_gov_action_id), constitution_json(a.constitution)
        )
    if isinstance(a, InfoAction):
        return tagged("InfoAction")
    raise TypeError(f"not a GovAction: {a!r}")


def proposal_procedure_json(p: ProposalProcedure) -> dict[str, Json]:
    """``ProposalProcedure`` (Procedures.hs:594-604)."""
    return {
        "deposit": coin_json(p.deposit),
        "returnAddr": account_address_json(p.return_addr),
        "govAction": gov_action_json(p.gov_action),
        "anchor": anchor_json(p.anchor),
    }


def gov_action_state_json(g: GovActionState) -> dict[str, Json]:
    """``GovActionState`` (Procedures.hs:286-299)."""
    return {
        "actionId": gov_action_id_json(g.gas_id),
        "committeeVotes": text_map(credential_key, vote_json, g.gas_committee_votes),
        "dRepVotes": text_map(credential_key, vote_json, g.gas_drep_votes),
        "stakePoolVotes": text_map(hex_json, vote_json, g.gas_stake_pool_votes),
        "proposalProcedure": proposal_procedure_json(g.gas_proposal_procedure),
        "proposedIn": g.gas_proposed_in,
        "expiresAfter": g.gas_expires_after,
    }


def proposals_json(p: Proposals | Iterable[GovActionState]) -> list[Json]:
    """``Proposals``: ``toJSON . pProps``, the ``OMap``'s values in order (Proposals.hs:270-272)."""
    props = p.p_props.values() if isinstance(p, Proposals) else p
    return [gov_action_state_json(g) for g in props]


def gov_relation_json(r: GovRelation[Any]) -> dict[str, Json]:
    """``GovRelation StrictMaybe`` (Procedures.hs:824-836)."""
    gid = lambda g: maybe_json(gov_action_id_json, g)  # noqa: E731
    return {
        "PParamUpdate": gid(r.gr_pparam_update),
        "HardFork": gid(r.gr_hard_fork),
        "Committee": gid(r.gr_committee),
        "Constitution": gid(r.gr_constitution),
    }


def enact_state_json(s: EnactState) -> dict[str, Json]:
    """``EnactState`` (Internal.hs:192-205): no treasury or withdrawals."""
    return {
        "committee": maybe_json(committee_json, s.ens_committee),
        "constitution": constitution_json(s.ens_constitution),
        "curPParams": s.ens_cur_pparams.to_json(),
        "prevPParams": s.ens_prev_pparams.to_json(),
        "prevGovActionIds": gov_relation_json(s.ens_prev_gov_action_ids),
    }


def _gov_action_id_ord(g: GovActionId) -> tuple[bytes, int]:
    return bytes(g.tx_id), g.gov_action_ix


def ratify_state_json(s: RatifyState) -> dict[str, Json]:
    """``RatifyState`` (Internal.hs:306-315): ``Seq`` enacted, ``Set`` expired in ``Ord``."""
    return {
        "nextEnactState": enact_state_json(s.rs_enact_state),
        "enactedGovActions": [gov_action_state_json(g) for g in s.rs_enacted],
        "expiredGovActions": [
            gov_action_id_json(g) for g in sorted(s.rs_expired, key=_gov_action_id_ord)
        ],
        "ratificationDelayed": s.rs_delayed,
    }


def future_pparams_json(f: object) -> dict[str, Json]:
    """``FuturePParams`` Generic (Governance.hs:90-107)."""
    if isinstance(f, NoPParamsUpdate):
        return tagged("NoPParamsUpdate")
    if isinstance(f, DefinitePParamsUpdate):
        return tagged("DefinitePParamsUpdate", f.pparams.to_json())
    if isinstance(f, PotentialPParamsUpdate):
        return tagged("PotentialPParamsUpdate", maybe_json(lambda pp: pp.to_json(), f.pparams))
    raise TypeError(f"not a FuturePParams: {f!r}")


def conway_gov_state_json(g: ConwayGovState) -> dict[str, Json]:
    """``ConwayGovState`` (Governance.hs:395-408): the pulser's ``extractDRepPulsingState``."""
    return {
        "proposals": proposals_json(g.cgs_proposals),
        "nextRatifyState": ratify_state_json(extract_drep_pulsing_state(g.cgs_drep_pulsing_state)),
        "committee": maybe_json(committee_json, g.cgs_committee),
        "constitution": constitution_json(g.cgs_constitution),
        "currentPParams": g.cgs_cur_pparams.to_json(),
        "previousPParams": g.cgs_prev_pparams.to_json(),
        "futurePParams": future_pparams_json(g.cgs_future_pparams),
    }


def default_vote_json(v: DefaultVote) -> str:
    """``DefaultVote`` (Governance.hs:558-562)."""
    return {
        DefaultVote.DEFAULT_NO: "DefaultNo",
        DefaultVote.DEFAULT_ABSTAIN: "DefaultAbstain",
        DefaultVote.DEFAULT_NO_CONFIDENCE: "DefaultNoConfidence",
    }[DefaultVote(v)]


# ---------------------------------------------------------------------------
# The query results, by cardano-ledger-api golden name
# ---------------------------------------------------------------------------

QUERY_RESULT_JSON: Mapping[str, ToJson] = {
    "queryAccountsDeposits": lambda m: text_map(credential_key, coin_json, m),
    "queryChainAccountState": chain_account_state_json,
    "queryCommitteeMembersState": committee_members_state_json,
    "queryConstitution": constitution_json,
    "queryConstitutionHash": hex_json,
    "queryCurrentEpochNo": int,
    "queryCurrentPParams": lambda pp: pp.to_json(),
    "queryDRepDelegatees": lambda m: text_map(credential_key, drep_text, m),
    "queryDRepDelegations": lambda m: text_map(drep_text, cred_set_json, m),
    "queryDRepStakeDistr": lambda m: text_map(drep_text, coin_json, m),
    "queryDRepState": lambda m: text_map(credential_key, drep_state_json, m),
    "queryFuturePParams": lambda pp: maybe_json(lambda p: p.to_json(), pp),
    "queryGovState": conway_gov_state_json,
    "queryPoolParameters": lambda m: text_map(hex_json, stake_pool_params_json, m),
    "queryPoolState": query_pool_state_json,
    "queryProposals": proposals_json,
    "queryRatifyState": ratify_state_json,
    "queryRegisteredDRepStakeDistr": lambda m: text_map(credential_key, coin_json, m),
    "querySPOStakeDistr": lambda m: text_map(hex_json, coin_json, m),
    "querySetSnapshotStakePoolDistr": pool_distr_json,
    "queryStakePoolDefaultVote": default_vote_json,
    "queryStakePoolDelegsAndRewards": lambda r: [
        text_map(credential_key, hex_json, r[0]),
        text_map(credential_key, coin_json, r[1]),
    ],
    "queryStakePoolRelays": lambda m: text_map(
        hex_json, lambda v: [rational_json(v[0]), [relay_json(x) for x in v[1]]], m
    ),
    "queryStakeSnapshots": stake_snapshots_json,
}
"""The ``ToJSON`` of each cardano-ledger-api query result, keyed like
``ledger.api.query_codec.QUERY_RESULT_CODECS``."""

__all__ = [
    "QUERY_RESULT_JSON",
    "account_address_json",
    "anchor_json",
    "committee_json",
    "committee_members_state_json",
    "constitution_json",
    "conway_gov_state_json",
    "credential_json",
    "credential_key",
    "drep_text",
    "enact_state_json",
    "gov_action_json",
    "gov_action_state_json",
    "proposals_json",
    "ratify_state_json",
    "relay_json",
    "stake_pool_params_json",
]
