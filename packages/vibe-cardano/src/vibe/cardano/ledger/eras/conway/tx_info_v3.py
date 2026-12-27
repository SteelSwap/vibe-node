"""PlutusV3 under Conway: the V3 half of ``Cardano.Ledger.Conway.TxInfo``.

Ports cardano-ledger-conway at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxInfo.hs``
(``TxInfo.hs`` below), over the facade's ``Tx``/``TxOut``/``TxIn`` (decision 1) and
the uplc fork's ``PlutusLedgerApi.V3`` types (``core_types.ledger_api_v3``; plutus
261766ad ``plutus-ledger-api/src/PlutusLedgerApi/V3/{Contexts,Tx,MintValue}.hs``).
The contract module :mod:`vibe.cardano.ledger.eras.conway.tx_info` holds the
``ConwayContextError`` values and delegates its V3 entry points here; the V1/V2 half
is :mod:`vibe.cardano.ledger.eras.conway.tx_info_v1v2`.

| Python | Haskell |
|---|---|
| :func:`trans_tx_id`, :func:`trans_tx_in`, :func:`trans_tx_body_id` | ``transTxId``, ``transTxIn``, ``transTxBodyId`` (TxInfo.hs:549-556): the V3 ``TxId`` is a bare bytestring |
| :func:`trans_mint_value` | ``transMintValue`` (:558-559): no zero-ADA entry, unlike V1/V2 |
| :func:`trans_tx_body_withdrawals` | Conway's ``transTxBodyWithdrawals`` (:561-564): ``Credential -> Lovelace``, one entry per account address |
| :func:`trans_tx_in_info_v3` | ``transTxInInfoV3`` (:359-373): Babbage's ``transTxOutV2`` |
| :func:`trans_tx_cert` | ``transTxCert`` (:572-610): the PV 9 deposit omission |
| :func:`trans_drep`, :func:`trans_delegatee` | ``transDRep``, ``transDelegatee`` (:612-631) |
| :func:`trans_plutus_purpose_v3` | ``transPlutusPurposeV3`` (:640-659) |
| :func:`trans_voter`, :func:`trans_gov_action_id`, :func:`trans_gov_action` | ``transVoter``, ``transGovActionId``, ``transGovAction`` (:661-709) |
| :func:`trans_voting_procedures`, :func:`trans_vote`, :func:`trans_proposal`, :func:`trans_prot_ver` | (:715-740) |
| :func:`to_plutus_v3_args` | ``toPlutusV3Args`` (:742-767) |
| :func:`script_purpose_to_script_info` | ``scriptPurposeToScriptInfo`` (:769-777) |
| :func:`pparams_update_to_plutus_data` | ``toPlutusChangedParameters`` (:787-788) = ``ToPlutusData (PParamsUpdate era)`` (Conway/PParams.hs:200-206) |
| :func:`check_reference_inputs_not_disjoint_from_inputs` | ``checkReferenceInputsNotDisjointFromInputs`` (:825-836) |
| :func:`conway_tx_info_v3` | ``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV3 ConwayEra`` (:497-543) |

Haskell's maps are ``Map.toList`` (ascending keys) and its sets ``Set.toList``;
the ``*_ord`` keys below are the derived ``Ord`` instances of the ledger types
(``Voter``, ``GovActionId``, ``Credential``, ``AccountAddress``). ``PV3.unsafeFromList``
keeps duplicates, so two account addresses with one credential (two networks) are
two withdrawal entries in V3, where V1/V2's ``transWithdrawals`` keeps the later one.
"""

from __future__ import annotations

from collections.abc import Mapping
from fractions import Fraction

from vibe.cardano.core_types import (
    PlutusData,
    PlutusInteger,
    PlutusList,
    PlutusMap,
    TxIn,
    TxOut,
    ledger_api_v3,
)
from vibe.cardano.ledger.core.credential import cred_ord
from vibe.cardano.ledger.core.plutus.language import PlutusV3Args
from vibe.cardano.ledger.core.plutus.to_plutus_data import (
    bounded_ratio_to_data,
    cost_models_to_data,
    ex_units_to_data,
    integer_to_data,
    prices_to_data,
)
from vibe.cardano.ledger.core.plutus.tx_info import (
    TxOutFromInput,
    TxOutFromOutput,
    trans_account_address,
    trans_bounded_rational,
    trans_coin_to_lovelace,
    trans_cred,
    trans_datum,
    trans_epoch_no,
    trans_key_hash,
    trans_script_hash,
)
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.alonzo.plutus.context import (
    ContextFailure,
    PlutusPurpose,
    PurposeTag,
)
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_info as conway
from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA, trans_validity_interval

__all__ = [
    "check_reference_inputs_not_disjoint_from_inputs",
    "conway_tx_info_v3",
    "pparams_update_to_plutus_data",
    "script_purpose_to_script_info",
    "to_plutus_v3_args",
    "trans_delegatee",
    "trans_drep",
    "trans_gov_action",
    "trans_gov_action_id",
    "trans_mint_value",
    "trans_plutus_purpose_v3",
    "trans_proposal",
    "trans_prot_ver",
    "trans_tx_body_id",
    "trans_tx_body_withdrawals",
    "trans_tx_cert",
    "trans_tx_id",
    "trans_tx_in",
    "trans_tx_in_info_v3",
    "trans_vote",
    "trans_voter",
    "trans_voting_procedures",
]

PV3 = ledger_api_v3

#: ``natVersion @11``: from this major version the V3 translation refuses a reference
#: input that is also a spending input (TxInfo.hs:512).
PV11 = 11


# --- ids and inputs (TxInfo.hs:549-556) ----------------------------------------------


def trans_tx_id(tx_id: object) -> ledger_api_v3.TxId:
    """``transTxId txId = PV3.TxId (transSafeHash (unTxId txId))`` (TxInfo.hs:549-550)."""
    return PV3.TxId(bytes(tx_id))  # type: ignore[call-overload]


def trans_tx_in(tx_in: TxIn) -> ledger_api_v3.TxOutRef:
    """``transTxIn (TxIn txid txIx) = PV3.TxOutRef (transTxId txid) (toInteger (txIxToInt txIx))``."""
    return PV3.TxOutRef(trans_tx_id(tx_in.transaction_id), int(tx_in.index))


def trans_tx_body_id(body: object) -> ledger_api_v3.TxId:
    """``transTxBodyId``: the V3 ``TxId`` of the Blake2b-256 of the body's original bytes."""
    return PV3.TxId(alonzo.trans_tx_body_id(body).get_tx_id)  # type: ignore[arg-type]


def trans_tx_in_info_v3(utxo: Mapping[TxIn, TxOut], tx_in: TxIn) -> ledger_api_v3.TxInInfo:
    """``transTxInInfoV3`` (TxInfo.hs:359-373): ``transLookupTxOut``, then ``transTxOutV2``.

    Raises:
        ContextFailure: ``TranslationLogicMissingInput`` or ``ByronTxOutInContext``.
    """
    out = alonzo.trans_lookup_tx_out(CONWAY_ERA, utxo, tx_in)
    tx_out = babbage.trans_tx_out_v2(CONWAY_ERA, TxOutFromInput(tx_in), out)
    return PV3.TxInInfo(trans_tx_in(tx_in), tx_out)


# --- values and withdrawals (TxInfo.hs:558-564) --------------------------------------


def trans_mint_value(
    ma: list[tuple[bytes, list[tuple[bytes, int]]]],
) -> ledger_api_v3.MintValue:
    """``transMintValue = PV3.UnsafeMintValue . PV1.getValue . Alonzo.transMultiAsset``.

    The ascending policies and asset names, with no ADA entry (V1/V2's mint has a
    zero-ADA one; ``Alonzo.transMintValue``).
    """
    return PV3.MintValue(alonzo.trans_multi_asset(ma).get_value)


def _account_address_ord(acct: object) -> tuple:
    """``AccountAddress``'s derived ``Ord``: the network, then the credential."""
    return (int(acct.network_id), cred_ord(acct.account_id.credential))  # type: ignore[attr-defined]


def _trans_account_map(m: Mapping[object, int]) -> ledger_api_v3.Map:
    """``transMap transAccountAddress transCoinToLovelace`` of a ``Map AccountAddress Coin``."""
    return PV3.Map(
        (trans_account_address(a), trans_coin_to_lovelace(m[a]))  # type: ignore[arg-type]
        for a in sorted(m, key=_account_address_ord)
    )


def trans_tx_body_withdrawals(body: object) -> ledger_api_v3.Map:
    """Conway's ``transTxBodyWithdrawals`` (TxInfo.hs:561-564).

    ``transMap transAccountAddress transCoinToLovelace``: ``unsafeFromList`` over
    ``Map.toList`` of the withdrawals, so every account address keeps its entry
    (no merge of equal credentials, unlike ``Alonzo.transWithdrawals``).
    """
    return PV3.Map(
        (trans_account_address(a), trans_coin_to_lovelace(c))
        for a, c in alonzo.withdrawals_tx_body(body)  # type: ignore[arg-type]
    )


# --- certificates (TxInfo.hs:566-631) ------------------------------------------------


def _drep_cred(cred: object) -> ledger_api_v3.DRepCredential:
    """``transDRepCred = PV3.DRepCredential . transCred`` (TxInfo.hs:612-613)."""
    return PV3.DRepCredential(trans_cred(cred))  # type: ignore[arg-type]


def _cold_cred(cred: object) -> ledger_api_v3.ColdCommitteeCredential:
    """``transColdCommitteeCred`` (TxInfo.hs:615-616)."""
    return PV3.ColdCommitteeCredential(trans_cred(cred))  # type: ignore[arg-type]


def _hot_cred(cred: object) -> ledger_api_v3.HotCommitteeCredential:
    """``transHotCommitteeCred`` (TxInfo.hs:618-619)."""
    return PV3.HotCommitteeCredential(trans_cred(cred))  # type: ignore[arg-type]


def trans_drep(drep: object) -> ledger_api_v3.DRep:
    """``transDRep`` (TxInfo.hs:627-631).

    ``DRepCredential`` is the ledger's ``DRepKeyHash``/``DRepScriptHash`` pattern
    (Credential/DRep.hs); its ``PV3.DRep`` constructor is the fork's
    ``DRepWithCredential``.
    """
    from vibe.cardano.ledger.eras.conway import tx_cert as tc

    if isinstance(drep, tc.DRepKeyHash):
        return PV3.DRepWithCredential(
            PV3.DRepCredential(PV3.PubKeyCredential(trans_key_hash(drep.key_hash)))
        )
    if isinstance(drep, tc.DRepScriptHash):
        return PV3.DRepWithCredential(
            PV3.DRepCredential(PV3.ScriptCredential(trans_script_hash(drep.script_hash)))
        )
    if isinstance(drep, tc.DRepAlwaysAbstain):
        return PV3.DRepAlwaysAbstain()
    if isinstance(drep, tc.DRepAlwaysNoConfidence):
        return PV3.DRepAlwaysNoConfidence()
    raise TypeError(f"not a DRep: {drep!r}")


def trans_delegatee(delegatee: object) -> ledger_api_v3.Delegatee:
    """``transDelegatee`` (TxInfo.hs:621-625)."""
    from vibe.cardano.ledger.eras.conway import tx_cert as tc

    if isinstance(delegatee, tc.DelegStake):
        return PV3.DelegStake(trans_key_hash(delegatee.pool_id))
    if isinstance(delegatee, tc.DelegVote):
        return PV3.DelegVote(trans_drep(delegatee.drep))
    if isinstance(delegatee, tc.DelegStakeVote):
        return PV3.DelegStakeVote(trans_key_hash(delegatee.pool_id), trans_drep(delegatee.drep))
    raise TypeError(f"not a Delegatee: {delegatee!r}")


def _bootstrap_phase(prot_ver: object) -> bool:
    """``hardforkConwayBootstrapPhase pv = pvMajor pv == natVersion @9`` (Conway/Era.hs:256-257)."""
    return int(prot_ver.major) == 9  # type: ignore[attr-defined]


def trans_tx_cert(prot_ver: object, cert: object) -> ledger_api_v3.TxCert:
    """``transTxCert pv`` (TxInfo.hs:572-610), over vibe's ``ConwayTxCert`` values.

    The patterns (Conway/TxCert.hs:144-235): ``RegTxCert``/``UnRegTxCert`` are the
    deposit-less ``ConwayRegCert``/``ConwayUnRegCert`` (no deposit in V3 either);
    ``RegDepositTxCert``/``UnRegDepositTxCert`` the ones with a deposit, which is
    dropped at protocol version 9 (the bootstrap phase; #4863, "can never be
    removed") and kept from 10; ``DelegTxCert`` is any ``ConwayDelegCert``. A pool
    registration shows its operator and VRF key hash; anchors are not translated.
    Total: every Conway certificate has a V3 form.
    """
    from vibe.cardano.ledger.eras.conway import tx_cert as tc

    if isinstance(cert, tc.RegPool):
        p = cert.params
        return PV3.TxCertPoolRegister(trans_key_hash(p.spp_id), PV3.PubKeyHash(bytes(p.spp_vrf)))
    if isinstance(cert, tc.RetirePool):
        return PV3.TxCertPoolRetire(trans_key_hash(cert.pool_id), trans_epoch_no(cert.epoch))
    if isinstance(cert, tc.ConwayRegCert):
        dep = None
        if cert.deposit is not None and not _bootstrap_phase(prot_ver):
            dep = trans_coin_to_lovelace(cert.deposit)
        return PV3.TxCertRegStaking(trans_cred(cert.credential), dep)
    if isinstance(cert, tc.ConwayUnRegCert):
        refund = None
        if cert.deposit is not None and not _bootstrap_phase(prot_ver):
            refund = trans_coin_to_lovelace(cert.deposit)
        return PV3.TxCertUnRegStaking(trans_cred(cert.credential), refund)
    if isinstance(cert, tc.ConwayDelegCert):
        return PV3.TxCertDelegStaking(trans_cred(cert.credential), trans_delegatee(cert.delegatee))
    if isinstance(cert, tc.ConwayRegDelegCert):
        return PV3.TxCertRegDeleg(
            trans_cred(cert.credential),
            trans_delegatee(cert.delegatee),
            trans_coin_to_lovelace(cert.deposit),
        )
    if isinstance(cert, tc.ConwayAuthCommitteeHotKey):
        return PV3.TxCertAuthHotCommittee(
            _cold_cred(cert.cold_credential), _hot_cred(cert.hot_credential)
        )
    if isinstance(cert, tc.ConwayResignCommitteeColdKey):
        return PV3.TxCertResignColdCommittee(_cold_cred(cert.cold_credential))
    if isinstance(cert, tc.ConwayRegDRep):
        return PV3.TxCertRegDRep(_drep_cred(cert.credential), trans_coin_to_lovelace(cert.deposit))
    if isinstance(cert, tc.ConwayUnRegDRep):
        return PV3.TxCertUnRegDRep(
            _drep_cred(cert.credential), trans_coin_to_lovelace(cert.deposit)
        )
    if isinstance(cert, tc.ConwayUpdateDRep):
        return PV3.TxCertUpdateDRep(_drep_cred(cert.credential))
    # Haskell: ``error "Impossible: All TxCerts should have been accounted for"``.
    raise TypeError(f"Impossible: All TxCerts should have been accounted for: {cert!r}")


# --- governance (TxInfo.hs:661-740) --------------------------------------------------


def trans_voter(voter: object) -> ledger_api_v3.Voter:
    """``transVoter`` (TxInfo.hs:661-665)."""
    from vibe.cardano.ledger.eras.conway.governance import procedures as gp

    if isinstance(voter, gp.CommitteeVoter):
        return PV3.CommitteeVoter(_hot_cred(voter.credential))
    if isinstance(voter, gp.DRepVoter):
        return PV3.DRepVoter(_drep_cred(voter.credential))
    if isinstance(voter, gp.StakePoolVoter):
        return PV3.StakePoolVoter(trans_key_hash(voter.pool_id))
    raise TypeError(f"not a Voter: {voter!r}")


def _gov_action_id_ord(g: object) -> tuple[bytes, int]:
    """``GovActionId``'s derived ``Ord``: the ``TxId`` (hash bytes), then the ``Word16`` index."""
    return (bytes(g.tx_id), int(g.gov_action_ix))  # type: ignore[attr-defined]


def trans_gov_action_id(g: object) -> ledger_api_v3.GovernanceActionId:
    """``transGovActionId`` (TxInfo.hs:667-672)."""
    return PV3.GovernanceActionId(trans_tx_id(g.tx_id), int(g.gov_action_ix))  # type: ignore[attr-defined]


def trans_vote(vote: object) -> ledger_api_v3.Vote:
    """``transVote`` (TxInfo.hs:720-724): ``VoteNo``, ``VoteYes``, ``Abstain``."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import Vote

    v = Vote(int(vote))  # type: ignore[call-overload]
    if v == Vote.VOTE_NO:
        return PV3.VoteNo()
    if v == Vote.VOTE_YES:
        return PV3.VoteYes()
    return PV3.Abstain()


def trans_voting_procedures(vp: object | None) -> ledger_api_v3.Map:
    """``transVotingProcedures`` (TxInfo.hs:715-718).

    ``transMap transVoter (transMap transGovActionId (transVote . vProcVote))`` of
    ``unVotingProcedures``: voters ascending, each voter's actions ascending; the
    anchors are not translated. An absent field is the empty map.
    """
    from vibe.cardano.ledger.eras.conway.governance.procedures import voter_ord

    if vp is None:
        return PV3.Map(())
    procs = vp.procedures  # type: ignore[attr-defined]
    return PV3.Map(
        (
            trans_voter(voter),
            PV3.Map(
                (trans_gov_action_id(g), trans_vote(procs[voter][g].vote))
                for g in sorted(procs[voter], key=_gov_action_id_ord)
            ),
        )
        for voter in sorted(procs, key=voter_ord)
    )


def trans_prot_ver(pv: object) -> ledger_api_v3.ProtocolVersion:
    """``transProtVer (ProtVer major minor)`` (TxInfo.hs:738-740)."""
    if isinstance(pv, tuple):
        major, minor = pv
    else:
        major, minor = pv.major, pv.minor  # type: ignore[attr-defined]
    return PV3.ProtocolVersion(int(major), int(minor))


def _rational(x: object) -> ledger_api_v3.Rational:
    if isinstance(x, Fraction):
        return PV3.Rational(x.numerator, x.denominator)
    return trans_bounded_rational(x)


def _prev(gid: object | None) -> ledger_api_v3.GovernanceActionId | None:
    """``transPrevGovActionId``: ``SJust (GovPurposeId gaId)`` is ``Just (transGovActionId gaId)``."""
    return None if gid is None else trans_gov_action_id(gid)


def _policy(h: object | None) -> ledger_api_v3.ScriptHash | None:
    """``transGovPolicy``: ``SJust govPolicy`` is ``Just (transScriptHash govPolicy)``."""
    return None if h is None else trans_script_hash(h)  # type: ignore[arg-type]


def trans_gov_action(ga: object) -> ledger_api_v3.GovernanceAction:
    """``transGovAction`` (TxInfo.hs:674-709).

    ``ParameterChange`` carries ``toPlutusChangedParameters``, the ``ToPlutusData``
    of the update (:func:`pparams_update_to_plutus_data`); a committee update lists
    the removed members ascending and the added ones as an ascending map to their
    term epochs; the threshold is ``transBoundedRational``; a constitution keeps only
    its guardrails script hash.
    """
    from vibe.cardano.ledger.eras.conway.governance import procedures as gp

    if isinstance(ga, gp.ParameterChange):
        return PV3.ParameterChange(
            _prev(ga.prev_gov_action_id),
            PV3.ChangedParameters(pparams_update_to_plutus_data(ga.pparams_update)),
            _policy(ga.guardrails_script_hash),
        )
    if isinstance(ga, gp.HardForkInitiation):
        return PV3.HardForkInitiation(
            _prev(ga.prev_gov_action_id), trans_prot_ver(ga.protocol_version)
        )
    if isinstance(ga, gp.TreasuryWithdrawals):
        return PV3.TreasuryWithdrawals(
            _trans_account_map(ga.withdrawals), _policy(ga.guardrails_script_hash)
        )
    if isinstance(ga, gp.NoConfidence):
        return PV3.NoConfidence(_prev(ga.prev_gov_action_id))
    if isinstance(ga, gp.UpdateCommittee):
        add = ga.members_to_add
        return PV3.UpdateCommittee(
            _prev(ga.prev_gov_action_id),
            tuple(_cold_cred(c) for c in sorted(ga.members_to_remove, key=cred_ord)),
            PV3.Map((_cold_cred(c), trans_epoch_no(add[c])) for c in sorted(add, key=cred_ord)),
            _rational(ga.threshold),
        )
    if isinstance(ga, gp.NewConstitution):
        return PV3.NewConstitution(
            _prev(ga.prev_gov_action_id),
            PV3.Constitution(_policy(ga.constitution.guardrails_script_hash)),
        )
    if isinstance(ga, gp.InfoAction):
        return PV3.InfoAction()
    raise TypeError(f"not a GovAction: {ga!r}")


def trans_proposal(pp: object) -> ledger_api_v3.ProposalProcedure:
    """``transProposal`` (TxInfo.hs:726-736): deposit, return account, action; no anchor."""
    return PV3.ProposalProcedure(
        trans_coin_to_lovelace(pp.deposit),  # type: ignore[attr-defined]
        trans_account_address(pp.return_addr),  # type: ignore[attr-defined]
        trans_gov_action(pp.gov_action),  # type: ignore[attr-defined]
    )


# --- ChangedParameters (Conway/PParams.hs:200-206) -----------------------------------


def _pparam_to_data(attr: str, value: object) -> PlutusData:
    """``toPlutusData`` of one ``PParamsUpdate`` field (ToPlutusData.hs, Conway/PParams.hs:377-460).

    ``CoinPerByte`` and ``CompactForm Coin`` are their ``Coin``; ``Word16``/``Word32``,
    ``EpochInterval`` (derived) and ``Integer`` are ``I``; the intervals are
    ``List [I n, I d]``; ``OrdExUnits`` is ``ExUnits``' ``List [mem, steps]``; the
    threshold records are a ``List`` of their ``UnitInterval`` fields in record order.
    """
    from dataclasses import fields

    from vibe.cardano.ledger.core.base_types import EpochInterval
    from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
    from vibe.cardano.ledger.core.plutus.cost_models import CostModels
    from vibe.cardano.ledger.core.plutus.ex_units import OrdExUnits, Prices
    from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds

    if isinstance(value, CoinPerByte):
        return integer_to_data(value.un_coin_per_byte.un_compact_coin)
    if isinstance(value, CompactCoin):
        return integer_to_data(value.un_compact_coin)
    if isinstance(value, EpochInterval):
        return integer_to_data(value.un_epoch_interval)
    if isinstance(value, OrdExUnits):
        return ex_units_to_data(value.un_ord_ex_units)
    if isinstance(value, Prices):
        return prices_to_data(value)
    if isinstance(value, CostModels):
        return cost_models_to_data(value)
    if isinstance(value, PoolVotingThresholds | DRepVotingThresholds):
        return PlutusList([bounded_ratio_to_data(getattr(value, f.name)) for f in fields(value)])
    if isinstance(value, bool):
        raise TypeError(f"{attr}: unexpected bool")
    if isinstance(value, int):
        return integer_to_data(value)
    if hasattr(value, "unbound_rational"):
        return bounded_ratio_to_data(value)
    raise TypeError(f"{attr}: no ToPlutusData for {type(value).__name__}")


def pparams_update_to_plutus_data(ppu: object) -> PlutusData:
    """``toPlutusData ppu = P.Map $ mapMaybe ppToData (eraPParams @era)`` (Conway/PParams.hs:200-206).

    One ``(I tag, toPlutusData value)`` pair per set field with an update tag, in
    ``eraPParams`` order (PParams.hs:863-895, the order of
    :data:`~vibe.cardano.ledger.eras.conway.pparams.ERA_PPARAMS`); the protocol
    version has no update tag and never appears.
    """
    from vibe.cardano.ledger.eras.conway.pparams import ERA_PPARAMS

    pairs = []
    for p in ERA_PPARAMS:
        if p.tag is None:
            continue
        v = getattr(ppu, p.attr)
        if v is not None:
            pairs.append((PlutusInteger(p.tag), _pparam_to_data(p.attr, v)))
    return PlutusMap(tuple(pairs))


# --- purposes, script info and arguments (TxInfo.hs:640-659, 742-777) ---------------


def trans_plutus_purpose_v3(
    prot_ver: object, purpose: PlutusPurpose
) -> ledger_api_v3.ScriptPurpose:
    """``transPlutusPurposeV3 proxy pv`` (TxInfo.hs:640-659): a ``PlutusPurpose AsIxItem``.

    Certifying and proposing carry the item's index (anchors are not translated, so
    the index is what tells two equal items apart); the others carry the item only.
    Every Conway purpose has a V3 form; Haskell's fall-through
    (``PlutusPurposeNotSupported``) is kept for a tag Conway does not have.

    Raises:
        ContextFailure: ``PlutusPurposeNotSupported`` (unreachable for Conway's six).
    """
    item = purpose.item
    tag = purpose.tag
    if tag == PurposeTag.SPENDING:
        return PV3.Spending(trans_tx_in(item))  # type: ignore[arg-type]
    if tag == PurposeTag.MINTING:
        return PV3.Minting(alonzo.trans_policy_id(item))  # type: ignore[arg-type]
    if tag == PurposeTag.CERTIFYING:
        return PV3.Certifying(int(purpose.index), trans_tx_cert(prot_ver, item))  # type: ignore[arg-type]
    if tag == PurposeTag.REWARDING:
        return PV3.Rewarding(trans_account_address(item))  # type: ignore[arg-type]
    if tag == PurposeTag.VOTING:
        return PV3.Voting(trans_voter(item))
    if tag == PurposeTag.PROPOSING:
        return PV3.Proposing(int(purpose.index), trans_proposal(item))  # type: ignore[arg-type]
    raise CONWAY_ERA.fail_alonzo(alonzo.PlutusPurposeNotSupported(purpose.to_as_item()))


def script_purpose_to_script_info(
    sp: ledger_api_v3.ScriptPurpose, spending_datum: object | None
) -> ledger_api_v3.ScriptInfo:
    """``scriptPurposeToScriptInfo`` (TxInfo.hs:769-777): the purpose, with the datum for spending.

    ``spending_datum`` is the ``Maybe PV1.Datum``; only ``SpendingScript`` carries it.
    """
    if isinstance(sp, PV3.Spending):
        return PV3.SpendingScript(sp.tx_out_ref, spending_datum)  # type: ignore[arg-type]
    if isinstance(sp, PV3.Minting):
        return PV3.MintingScript(sp.currency_symbol)
    if isinstance(sp, PV3.Certifying):
        return PV3.CertifyingScript(sp.index, sp.tx_cert)
    if isinstance(sp, PV3.Rewarding):
        return PV3.RewardingScript(sp.credential)
    if isinstance(sp, PV3.Voting):
        return PV3.VotingScript(sp.voter)
    if isinstance(sp, PV3.Proposing):
        return PV3.ProposingScript(sp.index, sp.proposal_procedure)
    raise TypeError(f"not a V3 ScriptPurpose: {sp!r}")


def to_plutus_v3_args(
    lti: object, tx_info: ledger_api_v3.TxInfo, purpose: PlutusPurpose, redeemer: PlutusData
) -> PlutusV3Args:
    """``toPlutusV3Args`` (TxInfo.hs:742-767): the single ``ScriptContext`` argument.

    The purpose (``AsIxItem``) is translated, the spending datum is looked up
    (``getSpendingDatum`` of the ``AsItem`` purpose: the inline datum, or the
    witness datum of the output's hash) and goes into ``ScriptInfo``; the
    redeemer is the context's second field.

    Raises:
        ContextFailure: the purpose's ``ConwayContextError``.
    """
    sp = trans_plutus_purpose_v3(lti.prot_ver, purpose)  # type: ignore[attr-defined]
    datum = alonzo.get_spending_datum(
        lti.utxo,  # type: ignore[attr-defined]
        lti.tx,  # type: ignore[attr-defined]
        CONWAY_ERA,
        purpose.to_as_item(),
    )
    info = script_purpose_to_script_info(sp, None if datum is None else trans_datum(datum))
    return PlutusV3Args(PV3.ScriptContext(tx_info, babbage.trans_redeemer(redeemer), info))


# --- PV 11 and the TxInfo (TxInfo.hs:497-543, 825-836) ------------------------------


def check_reference_inputs_not_disjoint_from_inputs(body: object) -> None:
    """``checkReferenceInputsNotDisjointFromInputs`` (TxInfo.hs:825-836).

    ``toList (txInputs `Set.intersection` refInputs)``: the shared inputs ascending.

    Raises:
        ContextFailure: ``ReferenceInputsNotDisjointFromInputs`` when they share one.
    """
    common = sorted(set(alonzo.inputs_tx_body(body)) & set(alonzo.reference_inputs_tx_body(body)))  # type: ignore[arg-type]
    if common:
        raise ContextFailure(conway.ReferenceInputsNotDisjointFromInputs(tuple(common)))


def conway_tx_info_v3(lti: object) -> ledger_api_v3.TxInfo:
    """``toPlutusTxInfo`` of ``EraPlutusTxInfo 'PlutusV3 ConwayEra`` (TxInfo.hs:497-543).

    In order: the validity interval, the inputs, the reference inputs, from protocol
    version 11 the disjointness check, the outputs, the certificates, the redeemers.
    No Conway-feature guard (V3 shows them all). The fee and the deposits are
    ``Lovelace``; the treasury donation is ``Nothing`` when zero.

    Raises:
        ContextFailure: the first ``ConwayContextError``.
    """
    tx = lti.tx  # type: ignore[attr-defined]
    body = tx.transaction_body
    utxo = lti.utxo  # type: ignore[attr-defined]
    pv = lti.prot_ver  # type: ignore[attr-defined]
    time_range = trans_validity_interval(
        CONWAY_ERA,
        lti.epoch_info,
        lti.system_start,
        alonzo.vldt_tx_body(body),  # type: ignore[attr-defined]
    )
    inputs = [trans_tx_in_info_v3(utxo, i) for i in alonzo.inputs_tx_body(body)]
    refs = [trans_tx_in_info_v3(utxo, i) for i in alonzo.reference_inputs_tx_body(body)]
    if int(pv.major) >= PV11:
        check_reference_inputs_not_disjoint_from_inputs(body)
    outputs = [
        babbage.trans_tx_out_v2(CONWAY_ERA, TxOutFromOutput(ix), o)
        for ix, o in enumerate(alonzo.outputs_tx_body(body))
    ]
    certs = alonzo.trans_tx_body_certs(CONWAY_ERA, body, lambda c: trans_tx_cert(pv, c))
    redeemers = babbage.trans_tx_redeemers(
        CONWAY_ERA, tx, lambda p: trans_plutus_purpose_v3(pv, p)
    )
    treasury = body.current_treasury_value
    donation = int(body.donation or 0)
    return PV3.TxInfo(
        tuple(inputs),
        tuple(refs),
        tuple(outputs),
        trans_coin_to_lovelace(alonzo.fee_tx_body(body)),
        trans_mint_value(alonzo.mint_tx_body(body)),
        tuple(certs),
        trans_tx_body_withdrawals(body),
        time_range,
        tuple(alonzo.trans_tx_body_req_signer_hashes(body)),
        redeemers,
        PV3.Map(alonzo.trans_tx_wits_datums(tx, CONWAY_ERA)),
        trans_tx_body_id(body),
        trans_voting_procedures(alonzo.voting_procedures_tx_body(body, CONWAY_ERA)),
        tuple(trans_proposal(p) for p in alonzo.proposal_procedures_tx_body(body, CONWAY_ERA)),
        None if treasury is None else trans_coin_to_lovelace(int(treasury)),
        None if donation == 0 else trans_coin_to_lovelace(donation),
    )
