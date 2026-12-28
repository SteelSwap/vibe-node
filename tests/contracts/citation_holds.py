"""Held contract citations: verified modules' citations the tightened audit fails.

M7.0.0 tightened the contract citation audit (``vibe.tools.conformance.citations``):
a line range passes only when it holds the declaration or instance head of a
symbol the text names, as a whole name. Some verified contract modules
flipped under the earlier name-occurrence check and carry citations that now
fail. Each is listed here under its module, as ``"<file>: <citation>"`` (the
file under ``packages/vibe-cardano/src/vibe/cardano``, else under the
repository root) with the audit's finding. The module's owner fixes the
citation and deletes the entry; ``test_contract_citations.py`` fails on an
entry whose citation now passes, and on any failing citation of a verified
module that is not listed. Holds are for verified modules only: an unverified
contract module fixes its citations before it flips.
"""

from __future__ import annotations

HOLDS: dict[str, dict[str, str]] = {
    "m7.4.0a": {
        "ledger/core/base_types.py: StabilityWindow.hs:14-34": (
            "lines 14-34 of StabilityWindow.hs declare none of mkShelleyGlobals, Genesis, StabilityWindow (declared: mkShelleyGlobals nowhere in the file; Genesis nowhere in the file; StabilityWindow at 1)"
        ),
        "ledger/core/base_types.py: BaseTypes.hs:349-381": (
            "lines 349-381 of BaseTypes.hs declare none of boundRational, minBound, maxBound (declared: boundRational at 334, 343; minBound at 485, 505, 531, 560; maxBound at 486, 506, 532, 561; bound_rational at 334, 343)"
        ),
        "ledger/core/base_types.py: Plain.hs:159-168, 180-188": (
            "lines 159-168 of Plain.hs declare none of assertTag, decodeInteger, boundRational (declared: assertTag at 180, 181; decodeInteger nowhere in the file; boundRational nowhere in the file)"
        ),
        "ledger/core/base_types.py: DecCBOR.hs:555-561": (
            "lines 555-561 of DecCBOR.hs declare none of decodeBytes, packByteString (declared: decodeBytes nowhere in the file; packByteString nowhere in the file)"
        ),
        "ledger/core/base_types.py: BaseTypes.hs:679-686": (
            "lines 679-686 of BaseTypes.hs declare none of textDecCBOR (declared: textDecCBOR at 660, 661)"
        ),
        "ledger/core/base_types.py: BaseTypes.hs:692-698": (
            "lines 692-698 of BaseTypes.hs declare none of decode (declared: decode nowhere in the file)"
        ),
        "ledger/core/base_types.py: BaseTypes.hs:147, 152": (
            "lines 147 of BaseTypes.hs declare none of BaseTypes (declared: BaseTypes at 26)"
        ),
        "ledger/core/base_types.py: Coin.hs:248-249": (
            "lines 248-249 of Coin.hs declare none of NonZero, CompactForm, Coin (declared: NonZero nowhere in the file; CompactForm at 148, 157, 170, 190, ...; Coin at 17, 93, 108, 111, ...)"
        ),
        "ledger/core/base_types.py: BaseTypes.hs:28, 106": (
            "lines 106 of BaseTypes.hs declare none of NonZero, BaseTypes (declared: NonZero at 28; BaseTypes at 26)"
        ),
        "ledger/core/base_types.py: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:312, 502": (
            "lines 502 of Genesis.hs declare none of sgSecurityParam, NonZero (declared: sgSecurityParam at 312; NonZero nowhere in the file)"
        ),
        "ledger/core/base_types.py: vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/PackedBytes/Internal.hs:91-94, 323-330": (
            "lines 323-330 of Internal.hs declare none of KeyHash, Ord (declared: KeyHash nowhere in the file; Ord at 91)"
        ),
        "ledger/core/base_types.py: Decoder.hs:824-845, 1033-1053": (
            "lines 1033-1053 of Decoder.hs declare none of decodeMapLikeEnforceNoDuplicates (declared: decodeMapLikeEnforceNoDuplicates at 824, 829)"
        ),
        "ledger/core/coin.py: Coin.hs:100-101, 119, 150, 222": (
            "lines 100-101 of Coin.hs declare none of to_json, from_json (declared: to_json nowhere in the file; from_json nowhere in the file)"
        ),
        "ledger/core/coin.py: DecCBOR.hs:154-156": (
            "lines 154-156 of DecCBOR.hs declare none of decodeInteger (declared: decodeInteger nowhere in the file)"
        ),
        "ledger/small_steps.py: Extended.hs:715-717": (
            "lines 715-717 of Extended.hs declare none of cond, ValidateNone (declared: cond nowhere in the file; ValidateNone at 528)"
        ),
        "ledger/eras/conway/pparams.py: Shelley/PParams.hs:371-523": (
            "lines 371-523 of PParams.hs declare none of eraPParams, ConwayEra (declared: eraPParams at 203; ConwayEra nowhere in the file)"
        ),
        "ledger/eras/conway/pparams.py: Alonzo/PParams.hs:654-707": (
            "lines 654-707 of PParams.hs declare none of eraPParams, ConwayEra (declared: eraPParams at 343; ConwayEra nowhere in the file)"
        ),
        "ledger/eras/conway/pparams.py: Babbage/PParams.hs:406-411": (
            "lines 406-411 of PParams.hs declare none of eraPParams, ConwayEra (declared: eraPParams at 204; ConwayEra nowhere in the file)"
        ),
        "ledger/eras/conway/pparams.py: PParams.hs:1267-1345": (
            "lines 1267-1345 of PParams.hs declare none of eraPParams, ConwayEra (declared: eraPParams at 863; ConwayEra at 826, 827, 828, 829, ...)"
        ),
        "ledger/eras/conway/pparams.py: PParams.hs:644-711": (
            "lines 644-711 of PParams.hs declare none of THKD, PPGroups (declared: THKD at 577, 579, 582, 585, ...; PPGroups at 535, 536)"
        ),
        "ledger/eras/conway/pparams.py: Core/PParams.hs:191-195, 763-767": (
            "lines 763-767 of PParams.hs declare none of toJSON, KeyValuePairs, ppName, eraPParams, toEncoding, pairs (declared: toJSON nowhere in the file; KeyValuePairs nowhere in the file; ppName at 831; eraPParams at 525; toEncoding nowhere in the file; pairs nowhere in the file; to_json at 195, 311, 373)"
        ),
        "ledger/eras/conway/pparams.py: Core/PParams.hs:769-773": (
            "lines 769-773 of PParams.hs declare none of toJSON, KeyValuePairs, eraPParams (declared: toJSON nowhere in the file; KeyValuePairs nowhere in the file; eraPParams at 525)"
        ),
        "ledger/eras/conway/pparams.py: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Gov.hs:398": (
            "lines 398 of Gov.hs declare none of ParameterChange (declared: ParameterChange nowhere in the file)"
        ),
    },
    "m7.4.0b": {
        "ledger/core/state/governance.py: Governance.hs:96-101": (
            "lines 96-101 of Governance.hs declare none of pp, predictFuturePParams, solidifyFuturePParams, finishDRepPulser, _cell, PotentialPParamsUpdate"
        ),
        "ledger/core/state/governance.py: Shelley/Rules/Tick.hs:149-156": (
            "lines 149-156 of Tick.hs declare none of solidifyFuturePParams, Cardano (declared: solidifyFuturePParams nowhere in the file; Cardano nowhere in the file; solidify_future_pparams nowhere in the file)"
        ),
        "ledger/core/state/utxo.py: Shelley/LedgerState/Types.hs:259-261": (
            "lines 259-261 of Types.hs declare none of UTxOState, encodeMap, encodeMemPack (declared: UTxOState at 198, 208, 210, 214, ...; encodeMap nowhere in the file; encodeMemPack nowhere in the file)"
        ),
        "ledger/eras/shelley/ledger_state.py: Types.hs:357-359": (
            "lines 357-359 of Types.hs declare none of ConwayGovState, ConwayCertState, ConwayInstantStake, stashed_avvm_addresses (declared: ConwayGovState nowhere in the file; ConwayCertState nowhere in the file; ConwayInstantStake nowhere in the file; stashed_avvm_addresses at 318)"
        ),
        "ledger/eras/shelley/ledger_state.py: Types.hs:506-509": (
            "lines 506-509 of Types.hs declare none of LedgerState (declared: LedgerState at 447, 454, 456, 460, ...)"
        ),
        "ledger/eras/shelley/ledger_state.py: Types.hs:192-197": (
            "lines 192-197 of Types.hs declare none of utxos_instant_stake, utxos_utxo, UTxOState, Cardano (declared: utxos_instant_stake at 203; utxos_utxo at 199; UTxOState at 198, 208, 210, 214, ...; Cardano nowhere in the file)"
        ),
        "ledger/eras/conway/governance/state.py: NewEpoch.hs:166": (
            "lines 166 of NewEpoch.hs declare none of NoPParamsUpdate, DefinitePParamsUpdate, PotentialPParamsUpdate, newFuturePParams, rs, extractDRepPulsingState"
        ),
        "ledger/eras/conway/governance/state.py: Governance.hs:496-497": (
            "lines 496-497 of Governance.hs declare none of setFreshDRepPulsingState (declared: setFreshDRepPulsingState at 462, 473)"
        ),
        "ledger/eras/conway/governance/state.py: Governance.hs:351-356": (
            "lines 351-356 of Governance.hs declare none of decSharePlusCBOR, ConwayGovState, cgsDRepPulsingState (declared: decSharePlusCBOR at 349; ConwayGovState at 247, 265, 341, 343, ...; cgsDRepPulsingState at 254)"
        ),
        "ledger/eras/conway/governance/state.py: Governance.hs:350-358": (
            "lines 350-358 of Governance.hs declare none of decodeRecordNamedT, ConwayGovState, const (declared: decodeRecordNamedT nowhere in the file; ConwayGovState at 247, 265, 341, 343, ...; const nowhere in the file)"
        ),
        "ledger/eras/conway/governance/state.py: DRepPulser.hs:482-486": (
            "lines 482-486 of DRepPulser.hs declare none of RecD, DRComplete, PulsingSnapshot (declared: RecD nowhere in the file; DRComplete at 438; PulsingSnapshot at 98, 122, 124, 126, ...)"
        ),
        "ledger/eras/conway/genesis.py: GenesisSpec.hs:33-41": (
            "lines 33-41 of GenesisSpec.hs declare none of expectedConwayGenesis (declared: expectedConwayGenesis nowhere in the file)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:51, 60": (
            "lines 60 of Governance.hs declare none of MemberAuthorized (declared: MemberAuthorized at 51)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:53, 61": (
            "lines 61 of Governance.hs declare none of MemberNotAuthorized (declared: MemberNotAuthorized at 53)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:54, 62": (
            "lines 62 of Governance.hs declare none of MemberResigned (declared: MemberResigned at 54)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:74, 85": (
            "lines 85 of Governance.hs declare none of ToBeEnacted (declared: ToBeEnacted at 74)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:76, 86": (
            "lines 86 of Governance.hs declare none of ToBeRemoved (declared: ToBeRemoved at 76)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:77, 87": (
            "lines 87 of Governance.hs declare none of NoChangeExpected (declared: NoChangeExpected at 77)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:78, 88": (
            "lines 88 of Governance.hs declare none of ToBeExpired (declared: ToBeExpired at 78)"
        ),
        "ledger/api/state_query.py: Query/Governance.hs:79, 89": (
            "lines 89 of Governance.hs declare none of TermAdjusted (declared: TermAdjusted at 79)"
        ),
    },
    "m7.4.2": {
        "ledger/core/plutus/ex_units.py: ExUnits.hs:86": (
            "lines 86 of ExUnits.hs declare none of Ord (declared: Ord at 166, 176)"
        ),
    },
    "m7.5.0": {
        "ledger/core/plutus/language.py: Language.hs:526-527": (
            "lines 526-527 of Language.hs declare none of PlutusV1, PlutusV3, PlutusV4, deserialiseScript (declared: PlutusV1 at 274; PlutusV3 at 276; PlutusV4 at 277; deserialiseScript nowhere in the file)"
        ),
        "ledger/core/plutus/cost_models.py: CostModels.hs:557-564": (
            "lines 557-564 of CostModels.hs declare none of toJSON, CostModels (declared: toJSON at 552, 555; CostModels at 15, 204, 447, 540, ...)"
        ),
        "ledger/core/plutus/evaluate.py: Language.hs:528-529": (
            "lines 528-529 of Language.hs declare none of PlutusV1, PlutusV3, PlutusV4, evaluateScriptRestricting (declared: PlutusV1 at 274; PlutusV3 at 276; PlutusV4 at 277; evaluateScriptRestricting nowhere in the file)"
        ),
    },
}
