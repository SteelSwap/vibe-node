"""vibe's Conway PlutusV3 translation agrees with cardano-ledger 8af7a3a9 (the 11.2.4 ledger), module 5.9b.

Closes PLU-11 (V3 ``TxInfo``/``ScriptContext`` ``Data`` shapes) and PLU-12 (the
translation's ``ConwayContextError`` layer), with module 5.9a's V1/V2 half.
The checks, all against Haskell:

1. **Byte identity on the ledger's own goldens.** All 26 PlutusV3
   ``TranslationInstance`` values of cardano-ledger's Conway ``translations.cbor``:
   vibe's ``toPlutusTxInfo`` (Conway/TxInfo.hs:497-543) gives the ``toData`` bytes
   of Haskell's ``tiResult`` (``plutus.tx_info_to_data`` of the pinned 11.2.4
   oracle, frozen in the uplc fork's golden and re-asked live when the image is
   here). With the 74 V1/V2 ones of ``test_txinfo_v1v2.py`` that is the 100 of the
   Haskell ``GoldenTranslation`` test, which the corpus golden
   (``tests/conformance/golden``, adapter ``golden_adapters/plutus.py``) runs too.
2. **Mutation checks.** Each key rule, broken on purpose, fails goldens: V1/V2's
   zero-ADA mint, no PV 9 deposit rule, the PV 9 rule at every version, V1/V2's
   withdrawal merge, V1's wrapped ``TxId``, the votes out of order, an empty
   ``ChangedParameters``.
3. **The PV 11 rule** (``checkReferenceInputsNotDisjointFromInputs``, :512,
   :825-836) and the rules the goldens cannot reach (every purpose and
   ``ScriptInfo``, ``toPlutusV3Args`` with and without a datum, the
   ``UpdateDRep`` certificate, duplicate-credential withdrawals, map orders) are
   checked against the Haskell source.
4. **plutus-ledger-api parses what vibe builds.** Every V3 ``ScriptContext`` vibe
   builds from the goldens (one per purpose kind), and mutations of it, get
   Haskell's ``fromBuiltinData`` verdict (``plutus.ledger_api_from_data`` at
   ``V3.ScriptContext``), frozen by ``python -m
   vibe.tools.oracle.script_context_v3_vectors`` and re-asked live.

The errors of check 3 are compared with the Haskell source; Haskell's own
``ContextError`` for the PV 11 rule is checked too (``test_context_error_live``):
the pinned 11.2.4 ledger oracle's ``applyTx`` answers on a snapshot derived from the
devnet's, frozen by :mod:`.context_error_cases` (the route the coordinator chose on
2026-12-27 for VNODE-564, instead of a ``plutus.tx_info`` oracle operation). The live
cardano-cli reject battery is M7.5.9b's ``test_v3_reject_battery.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterator
from functools import cache
from pathlib import Path

import pytest

from vibe.cardano.core_types import (
    PlutusInteger,
    PlutusMap,
    Tx,
    decode_data,
    encode_data,
    ledger_api_v1,
    ledger_api_v2,
    ledger_api_v3,
)
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.plutus.language import Language, PlutusV3Args
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromOutput, trans_cred
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.alonzo.plutus.context import (
    PlutusPurpose,
    PurposeTag,
    plutus_script_context_type,
    plutus_tx_info_type,
)
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_cert as tc
from vibe.cardano.ledger.eras.conway import tx_info as conway
from vibe.cardano.ledger.eras.conway import tx_info_v3 as v3
from vibe.cardano.ledger.eras.conway.governance import procedures as gp
from vibe.cardano.ledger.eras.conway.tx_info_v1v2 import CONWAY_ERA
from vibe.tools.oracle import script_context_v3_vectors as scv3
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)

from . import context_error_cases as CE
from .translation_instance import (
    ERA_PROT_VER_HIGH,
    Instance,
    golden,
    instance,
    ledger_tx_info,
    rewrite_tx,
    uint,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

PV3 = ledger_api_v3
ROOT = Path(__file__).resolve().parents[5]


@cache
def _fork_golden() -> dict:
    """The uplc fork's frozen ``tx_info_to_data`` answers (read on first use)."""
    return json.loads(
        (ROOT / "vendor/uplc/tests/golden/ledger_api_v1v2_1.71.0.0.golden.json").read_text()
    )


@cache
def _context_golden() -> dict:
    """The frozen V3 ``fromBuiltinData`` verdicts (read on first use)."""
    return json.loads(
        (Path(__file__).parent / "golden" / "script_context_v3_from_data.golden.json").read_text()
    )


def _conway() -> tuple[Instance, ...]:
    return golden("conway")


def _v3() -> list[Instance]:
    return [i for i in _conway() if i.language == Language.PlutusV3]


def _v2() -> list[Instance]:
    return [i for i in _conway() if i.language == Language.PlutusV2]


def _v3_id(i: Instance) -> str:
    return i.key


# Collection keeps only the keys and ids of the V3 instances; the tests resolve each
# instance from the shared cache, which is dropped here and at teardown.
_V3_KEYS = [i.key for i in _v3()]
_V3_IDS = [_v3_id(i) for i in _v3()]
golden.cache_clear()


@pytest.fixture(scope="module", autouse=True)
def _release_module_caches() -> Iterator[None]:
    """Drop the decoded goldens, the context cases and the JSON goldens at module end."""
    yield
    golden.cache_clear()
    _context_cases.cache_clear()
    _fork_golden.cache_clear()
    _context_golden.cache_clear()


def _case_sha(inst: Instance) -> str:
    case = {"version": inst.version, "tx_info": inst.result.hex()}
    return hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()


def _bytes(info: object) -> str:
    return encode_data(info.to_data()).hex()  # type: ignore[attr-defined]


def _haskell(inst: Instance) -> str:
    return _fork_golden()["tx_info"][inst.key]["answer"]["data"]


def _lti(
    inst: Instance, tx: Tx | None = None, utxo: dict | None = None, pv: ProtVer | None = None
):
    base = ledger_tx_info(inst)
    return type(base)(
        prot_ver=base.prot_ver if pv is None else pv,
        epoch_info=base.epoch_info,
        system_start=base.system_start,
        utxo=inst.utxo if utxo is None else utxo,
        tx=inst.tx if tx is None else tx,
        scripts_used={},
    )


def _tx(inst: Instance, drop: set[int] = frozenset(), add: dict | None = None) -> Tx:
    v = ERA_PROT_VER_HIGH[inst.era]
    return Tx.from_cbor(rewrite_tx(inst.tx_bytes, v, drop, add), protocol_version=v)


def _txin_cbor(tx_in: object) -> bytes:
    h = bytes(tx_in.transaction_id)  # type: ignore[attr-defined]
    ix = int(tx_in.index)  # type: ignore[attr-defined]
    return b"\x82\x58\x20" + h + uint(ix)


def _set_cbor(items: list) -> bytes:
    head = bytearray(uint(len(items)))
    head[0] |= 0x80  # major type 4 (array) over the unsigned head
    return b"\xd9\x01\x02" + bytes(head) + b"".join(_txin_cbor(i) for i in items)


# --- the goldens -----------------------------------------------------------------------


def test_golden_counts_and_pins() -> None:
    """26 V3 instances (40 V1 and 34 V2 in 5.9a's tests); the frozen answers are pinned."""
    assert Counter(i.version for i in _conway()) == {"PV1": 40, "PV2": 34, "PV3": 26}
    assert is_pinned(_fork_golden()["oracle_image"]), _fork_golden()["oracle_image"]
    for inst in _conway():
        rec = _fork_golden()["tx_info"][inst.key]
        assert rec["request_sha256"] == _case_sha(inst), inst.key
        assert rec["answer"]["ok"] and rec["answer"]["version"] == inst.version, inst.key


@pytest.mark.parametrize("key", _V3_KEYS, ids=_V3_IDS)
def test_v3_tx_info_bytes_match_haskell(key: str) -> None:
    """Vibe's V3 ``TxInfo`` ``toData`` bytes are Haskell's ``serialise (toData tiResult)``."""
    inst = instance(key)
    info = conway.to_plutus_tx_info(Language.PlutusV3, ledger_tx_info(inst))
    assert type(info) is PV3.TxInfo, info
    assert _bytes(info) == _haskell(inst)


def test_all_100_conway_instances_match() -> None:
    """``GoldenTranslation`` for Conway: every instance, V1 to V3, equals ``tiResult``."""
    n = Counter()
    for inst in _conway():
        info = conway.to_plutus_tx_info(inst.language, ledger_tx_info(inst))
        assert type(info) is plutus_tx_info_type(int(inst.language)), inst.key
        assert _bytes(info) == _haskell(inst), inst.key
        n[inst.version] += 1
    assert n == {"PV1": 40, "PV2": 34, "PV3": 26}


def test_goldens_reach_the_v3_rules() -> None:
    """What the 26 V3 goldens exercise (so a mutation of these rules fails them)."""
    seen: Counter = Counter()
    for inst in _v3():
        body = inst.tx.transaction_body  # type: ignore[union-attr]
        seen[("pv", inst.prot_ver.major)] += 1
        for c in alonzo.certs_tx_body(body, CONWAY_ERA):
            seen[type(c).__name__] += 1
        for p in alonzo.proposal_procedures_tx_body(body, CONWAY_ERA):
            seen[type(p.gov_action).__name__] += 1
        seen["votes"] += alonzo.voting_procedures_tx_body(body, CONWAY_ERA) is not None
        seen["treasury"] += body.current_treasury_value is not None
        seen["donation"] += bool(body.donation)
    assert (seen[("pv", 9)], seen[("pv", 10)], seen[("pv", 11)]) == (9, 8, 9)
    for name in (
        "RegPool",
        "RetirePool",
        "ConwayRegCert",
        "ConwayUnRegCert",
        "ConwayDelegCert",
        "ConwayRegDelegCert",
        "ConwayAuthCommitteeHotKey",
        "ConwayResignCommitteeColdKey",
        "ConwayRegDRep",
        "ConwayUnRegDRep",
        "ParameterChange",
        "HardForkInitiation",
        "TreasuryWithdrawals",
        "NoConfidence",
        "UpdateCommittee",
        "NewConstitution",
        "InfoAction",
    ):
        assert seen[name] > 0, name
    # Not in the goldens: covered by the unit tests below.
    assert seen["ConwayUpdateDRep"] == 0
    assert seen["votes"] == 26 and seen["treasury"] == 20 and seen["donation"] == 26


@pytest.fixture(scope="module")
def oracle() -> Iterator[SubprocessLedgerOracle]:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    with SubprocessLedgerOracle() as o:
        ops = o.version().get("ops", ())
        if "plutus.tx_info_to_data" not in ops or "plutus.ledger_api_from_data" not in ops:
            pytest.skip(f"{DEFAULT_IMAGE} predates the plutus.* operations (m7.5.7r)")
        yield o


@pytest.mark.oracle
def test_v3_tx_info_bytes_match_live_oracle(oracle: SubprocessLedgerOracle) -> None:
    """The live 11.2.4 oracle gives the frozen bytes, and vibe's, for the 26 V3 instances."""
    n = 0
    for inst in _v3():
        live = {k: v for k, v in oracle.plutus_tx_info_to_data(inst.result).items() if k != "id"}
        assert live == _fork_golden()["tx_info"][inst.key]["answer"], inst.key
        info = conway.to_plutus_tx_info(Language.PlutusV3, ledger_tx_info(inst))
        assert _bytes(info) == live["data"], inst.key
        n += 1
    assert n == 26


# --- mutation checks ---------------------------------------------------------------------


def _golden_failures() -> int:
    n = 0
    for inst in _v3():
        info = conway.to_plutus_tx_info(Language.PlutusV3, ledger_tx_info(inst))
        if not hasattr(info, "to_data") or _bytes(info) != _haskell(inst):
            n += 1
    return n


def _merged_withdrawals(body: object) -> object:
    return PV3.Map(
        (sc.credential, PV3.Lovelace(c)) for sc, c in alonzo.trans_tx_body_withdrawals(body)
    )


def _reversed_votes(vp: object) -> object:
    real = _REAL_VOTES(vp)
    return PV3.Map(tuple(real.un_map)[::-1])


_REAL_VOTES = v3.trans_voting_procedures

MUTANTS = {
    # V1/V2's mint (transMintValue with the zero-ADA entry, Alonzo/Plutus/TxInfo.hs:399-400).
    "mint-with-zero-ada": (
        "trans_mint_value",
        lambda ma: PV3.MintValue(alonzo.trans_mint_value(ma).get_value),
        26,
    ),
    # The PV 9 deposit omission dropped (transTxCert, TxInfo.hs:566-595).
    "no-pv9-deposit-rule": ("_bootstrap_phase", lambda pv: False, 5),
    # The PV 9 omission applied at every version.
    "pv9-rule-always": ("_bootstrap_phase", lambda pv: True, 15),
    # V1/V2's transWithdrawals (one entry per credential, StakingCredential order).
    "withdrawals-merged": ("trans_tx_body_withdrawals", _merged_withdrawals, 20),
    # V1's TxId (Constr 0 [B id]) instead of V3's bare bytes.
    "txid-wrapped": ("trans_tx_id", lambda t: ledger_api_v1.TxId(bytes(t)), 26),
    # The votes not in ascending Voter order.
    "votes-out-of-order": ("trans_voting_procedures", _reversed_votes, 26),
    # ChangedParameters without the update's ToPlutusData.
    "changed-parameters-empty": ("pparams_update_to_plutus_data", lambda ppu: PlutusMap(()), 22),
}


@pytest.mark.parametrize("name", sorted(MUTANTS))
def test_mutants_fail_goldens(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each broken rule fails the stated number of the 26 V3 goldens."""
    attr, fake, want = MUTANTS[name]
    assert _golden_failures() == 0
    monkeypatch.setattr(v3, attr, fake)
    assert _golden_failures() == want


# --- PV 11: reference inputs disjoint from inputs ----------------------------------------


def _overlap_tx(inst: Instance, extra: list | None = None) -> tuple[Tx, list]:
    """The instance's tx with its first input (and ``extra``) added to the reference inputs."""
    body = inst.tx.transaction_body  # type: ignore[union-attr]
    first = sorted(set(body.inputs))[0]
    refs = sorted(set(body.reference_inputs or ()) | {first} | set(extra or ()))
    return _tx(inst, add={18: _set_cbor(refs)}), refs


@pytest.mark.parametrize("major", [9, 10, 11])
def test_pv11_disjointness_rule(major: int) -> None:
    """From protocol version 11, a V3 reference input that is also an input is refused.

    TxInfo.hs:512: ``when (pvMajor ltiProtVer >= natVersion @11)
    checkReferenceInputsNotDisjointFromInputs``; before 11 the input shows in both
    lists.
    """
    kinds: Counter = Counter()
    for inst in _v3():
        tx, _ = _overlap_tx(inst)
        body = tx.transaction_body
        common = tuple(sorted(set(body.inputs) & set(body.reference_inputs)))
        got = conway.to_plutus_tx_info(Language.PlutusV3, _lti(inst, tx, pv=ProtVer(major, 0)))
        if major >= 11:
            assert got == conway.ReferenceInputsNotDisjointFromInputs(common), inst.key
            assert conway.check_reference_inputs_not_disjoint_from_inputs(body) == got
            kinds["refused"] += 1
        else:
            assert type(got) is PV3.TxInfo, (inst.key, got)
            ins = {r.tx_in_info_out_ref for r in got.tx_info_inputs}
            refs = {r.tx_in_info_out_ref for r in got.tx_info_reference_inputs}
            assert v3.trans_tx_in(common[0]) in ins & refs
            kinds["shown"] += 1
    assert sum(kinds.values()) == 26


def test_pv11_lists_every_shared_input_ascending() -> None:
    """``toList (txInputs `Set.intersection` refInputs)``: all of them, ascending."""
    inst = next(i for i in _v3() if len(set(i.tx.transaction_body.inputs)) >= 2)  # type: ignore[union-attr]
    ins = sorted(set(inst.tx.transaction_body.inputs))  # type: ignore[union-attr]
    tx, _ = _overlap_tx(inst, extra=ins)
    got = conway.to_plutus_tx_info(Language.PlutusV3, _lti(inst, tx, pv=ProtVer(11, 0)))
    assert got == conway.ReferenceInputsNotDisjointFromInputs(tuple(ins))
    assert list(got.common) == sorted(got.common)  # type: ignore[union-attr]


def test_pv11_check_runs_after_the_inputs_before_the_outputs() -> None:
    """The order of TxInfo.hs:508-517: inputs, reference inputs, the check, outputs."""
    inst = next(i for i in _v3() if i.tx.transaction_body.reference_inputs)  # type: ignore[union-attr]
    tx, refs = _overlap_tx(inst)
    pv = ProtVer(11, 0)
    # A reference input missing from the UTxO fails first (transTxInInfoV3 of refInputs).
    missing = next(r for r in refs if r not in set(tx.transaction_body.inputs))
    utxo = {k: v for k, v in inst.utxo.items() if k != missing}
    got = conway.to_plutus_tx_info(Language.PlutusV3, _lti(inst, tx, utxo, pv))
    assert got == conway.BabbageContextError(
        babbage.AlonzoContextError(alonzo.TranslationLogicMissingInput(missing))
    )
    # A Byron output after it does not hide it.
    from .test_txinfo_v1v2 import BYRON_ADDR  # the same Byron address bytes

    raw_out = b"\x82\x58" + bytes([len(BYRON_ADDR)]) + BYRON_ADDR + b"\x1a\x00\x0f\x42\x40"
    from vibe.cardano.core_types import original_cbor

    outs = [original_cbor(o) for o in tx.transaction_body.outputs] + [raw_out]
    head = bytearray(uint(len(outs)))
    head[0] |= 0x80
    tx2 = _tx(inst, add={18: _set_cbor(refs), 1: bytes(head) + b"".join(outs)})  # type: ignore[arg-type]
    got = conway.to_plutus_tx_info(Language.PlutusV3, _lti(inst, tx2, pv=pv))
    assert type(got) is conway.ReferenceInputsNotDisjointFromInputs, got
    got10 = conway.to_plutus_tx_info(Language.PlutusV3, _lti(inst, tx2, pv=ProtVer(10, 0)))
    assert got10 == conway.BabbageContextError(
        babbage.ByronTxOutInContext(TxOutFromOutput(len(outs) - 1))
    ), got10


def test_pv11_rule_is_v3_only() -> None:
    """V1/V2 have no disjointness check (TxInfo.hs:419-494): a V2 tx with an overlap translates."""
    n = 0
    for inst in _v2():
        tx, _ = _overlap_tx(inst)
        got = conway.to_plutus_tx_info(Language.PlutusV2, _lti(inst, tx, pv=ProtVer(11, 0)))
        assert type(got) is ledger_api_v2.TxInfo, (inst.key, got)
        n += 1
    assert n == 34


def test_disjoint_body_passes_the_check() -> None:
    for inst in _conway():
        assert (
            conway.check_reference_inputs_not_disjoint_from_inputs(
                inst.tx.transaction_body  # type: ignore[union-attr]
            )
            is None
        )


# --- certificates, purposes, ScriptInfo, arguments ---------------------------------------

K1, K2 = b"\x11" * 28, b"\x22" * 28


def test_update_drep_and_the_pv9_deposits() -> None:
    """``transTxCert`` (TxInfo.hs:572-610): the cases the goldens miss or must pin per version."""
    kc = key_hash_obj(K1)
    upd = tc.ConwayUpdateDRep(kc, None)
    for major in (9, 10, 11):
        pv = ProtVer(major, 0)
        assert v3.trans_tx_cert(pv, upd) == PV3.TxCertUpdateDRep(
            PV3.DRepCredential(PV3.PubKeyCredential(PV3.PubKeyHash(K1)))
        )
        dep = None if major == 9 else PV3.Lovelace(2_000_000)
        cred = PV3.PubKeyCredential(PV3.PubKeyHash(K1))
        assert v3.trans_tx_cert(pv, tc.ConwayRegCert(kc, 2_000_000)) == PV3.TxCertRegStaking(
            cred, dep
        )
        assert v3.trans_tx_cert(pv, tc.ConwayUnRegCert(kc, 2_000_000)) == PV3.TxCertUnRegStaking(
            cred, dep
        )
        # The deposit-less (Shelley) forms never show one; RegDeleg always does.
        assert v3.trans_tx_cert(pv, tc.ConwayRegCert(kc, None)) == PV3.TxCertRegStaking(cred, None)
        assert v3.trans_tx_cert(
            pv, tc.ConwayRegDelegCert(kc, tc.DelegStake(K2), 5)
        ) == PV3.TxCertRegDeleg(cred, PV3.DelegStake(PV3.PubKeyHash(K2)), PV3.Lovelace(5))


def test_drep_forms() -> None:
    """``transDRep`` (TxInfo.hs:627-631) inside ``DelegVote``."""
    sc = PV3.ScriptCredential(PV3.ScriptHash(K2))
    cases = {
        tc.DRepKeyHash(K1): PV3.DRepWithCredential(
            PV3.DRepCredential(PV3.PubKeyCredential(PV3.PubKeyHash(K1)))
        ),
        tc.DRepScriptHash(K2): PV3.DRepWithCredential(PV3.DRepCredential(sc)),
        tc.DRepAlwaysAbstain(): PV3.DRepAlwaysAbstain(),
        tc.DRepAlwaysNoConfidence(): PV3.DRepAlwaysNoConfidence(),
    }
    for drep, want in cases.items():
        cert = tc.ConwayDelegCert(script_hash_obj(K2), tc.DelegVote(drep))
        assert v3.trans_tx_cert(ProtVer(10, 0), cert) == PV3.TxCertDelegStaking(
            sc, PV3.DelegVote(want)
        )


def _items(inst: Instance) -> dict[PurposeTag, list[object]]:
    """The items of each purpose kind in the instance's body (``redeemerPointerInverse`` order)."""
    body = inst.tx.transaction_body  # type: ignore[union-attr]
    out: dict[PurposeTag, list[object]] = {}
    for tag in PurposeTag:
        items = []
        for ix in range(8):
            p = alonzo.redeemer_pointer_inverse(body, CONWAY_ERA, PlutusPurpose(tag, ix))
            if p is None:
                break
            items.append(p)
        out[tag] = items
    return out


def test_every_purpose_and_its_script_info() -> None:
    """``transPlutusPurposeV3`` (TxInfo.hs:640-659) and ``scriptPurposeToScriptInfo`` (:769-777)."""
    want = {
        PurposeTag.SPENDING: (PV3.Spending, PV3.SpendingScript),
        PurposeTag.MINTING: (PV3.Minting, PV3.MintingScript),
        PurposeTag.CERTIFYING: (PV3.Certifying, PV3.CertifyingScript),
        PurposeTag.REWARDING: (PV3.Rewarding, PV3.RewardingScript),
        PurposeTag.VOTING: (PV3.Voting, PV3.VotingScript),
        PurposeTag.PROPOSING: (PV3.Proposing, PV3.ProposingScript),
    }
    seen: Counter = Counter()
    for inst in _v3():
        lti = ledger_tx_info(inst)
        for tag, items in _items(inst).items():
            for p in items:
                sp = conway.to_plutus_script_purpose(Language.PlutusV3, lti, p)
                sp_cls, si_cls = want[tag]
                assert type(sp) is sp_cls, (inst.key, tag, sp)
                si = conway.script_purpose_to_script_info(sp, None)
                assert type(si) is si_cls
                if tag in (PurposeTag.CERTIFYING, PurposeTag.PROPOSING):
                    assert sp.index == p.index and si.index == p.index  # type: ignore[attr-defined]
                # The ScriptInfo is the purpose plus (for spending) the datum: same Data
                # fields, except SpendingScript's Maybe Datum.
                d_sp, d_si = sp.to_data(), si.to_data()
                assert d_sp.constructor == d_si.constructor
                extra = [d_si.fields[-1]] if tag == PurposeTag.SPENDING else []
                assert list(d_si.fields) == list(d_sp.fields) + extra
                seen[tag] += 1
    assert all(seen[t] > 0 for t in PurposeTag), seen


def test_v3_arguments_are_one_script_context() -> None:
    """``toPlutusV3Args`` (TxInfo.hs:742-767): ``ScriptContext txInfo redeemer scriptInfo``.

    A spending script's ``ScriptInfo`` carries the input's datum (inline, or the
    witness datum of its hash; ``getSpendingDatum``); other purposes carry none.
    """
    red = PlutusInteger(42)
    kinds: Counter = Counter()
    for inst in _v3():
        lti = ledger_tx_info(inst)
        info = conway.to_plutus_tx_info(Language.PlutusV3, lti)
        for tag, items in _items(inst).items():
            for p in items[:1]:
                args = conway.to_plutus_args(Language.PlutusV3, lti, info, p, red)
                assert type(args) is PlutusV3Args
                ctx = args.script_context
                assert type(ctx) is plutus_script_context_type(2)
                assert ctx.script_context_tx_info is info
                assert ctx.script_context_redeemer == PV3.Redeemer(red)
                si = ctx.script_context_script_info
                if tag == PurposeTag.SPENDING:
                    want = alonzo.get_spending_datum(
                        inst.utxo, inst.tx, CONWAY_ERA, p.to_as_item()
                    )
                    assert si.datum == (None if want is None else PV3.Datum(want))
                    kinds["datum" if want is not None else "no-datum"] += 1
                else:
                    assert not hasattr(si, "datum")
                    kinds[tag.name] += 1
    assert kinds["datum"] > 0 and kinds["no-datum"] > 0, kinds


def test_duplicate_credential_withdrawals_stay_two_entries_in_v3() -> None:
    """Conway's ``transTxBodyWithdrawals`` is ``unsafeFromList`` over ``Map.toList`` (:561-564).

    Two account addresses with one credential (testnet and mainnet) are two V3
    entries, ascending by network; V1/V2's ``transWithdrawals`` folds them into the
    later one (Alonzo/Plutus/TxInfo.hs:352-356).
    """
    wd = b"\xa2" + b"\x58\x1d\xe0" + K1 + b"\x01" + b"\x58\x1d\xe1" + K1 + b"\x02"
    cred = PV3.PubKeyCredential(PV3.PubKeyHash(K1))
    inst3 = _v3()[0]
    tx = _tx(inst3, add={5: wd})
    got = v3.trans_tx_body_withdrawals(tx.transaction_body)
    assert list(got.un_map) == [(cred, PV3.Lovelace(1)), (cred, PV3.Lovelace(2))]
    inst2 = _v2()[0]
    info2 = conway.to_plutus_tx_info(Language.PlutusV2, _lti(inst2, _tx(inst2, add={5: wd})))
    assert list(info2.tx_info_wdrl.un_map) == [(ledger_api_v1.StakingHash(cred), 2)]  # type: ignore[union-attr]


def test_governance_maps_and_sets_are_ascending() -> None:
    """``transMap`` is ``Map.toList`` and ``Set.toList`` ascends (TxInfo.hs:690-713)."""
    a, b = key_hash_obj(K2), key_hash_obj(K1)  # K1 < K2
    s = script_hash_obj(b"\x33" * 28)  # ScriptHashObj sorts first
    from fractions import Fraction

    uc = gp.UpdateCommittee(None, frozenset({a, b, s}), {a: 9, s: 7, b: 8}, Fraction(2, 4))
    got = v3.trans_gov_action(uc)
    order = [s, b, a]
    assert got.removed == tuple(PV3.ColdCommitteeCredential(trans_cred(c)) for c in order)  # type: ignore[attr-defined]
    assert [k for k, _ in got.added.un_map] == [  # type: ignore[attr-defined]
        PV3.ColdCommitteeCredential(trans_cred(c)) for c in order
    ]
    assert got.quorum == PV3.Rational(1, 2)  # type: ignore[attr-defined]
    from vibe.cardano.ledger.core.address import decode_account_address

    hi = decode_account_address(b"\xe1" + K1)
    lo = decode_account_address(b"\xe0" + K2)
    tw = v3.trans_gov_action(gp.TreasuryWithdrawals({hi: 1, lo: 2}, None))
    assert [int(v.get_lovelace) for _, v in tw.withdrawals.un_map] == [2, 1]  # type: ignore[attr-defined]


def test_treasury_and_donation_fields() -> None:
    """``txInfoCurrentTreasuryAmount`` is ``Just`` when set; ``txInfoTreasuryDonation`` ``Nothing`` at 0.

    TxInfo.hs:537-542: ``strictMaybe Nothing (Just . transCoinToLovelace)`` and
    ``case ... of Coin 0 -> Nothing``; an absent field is ``SNothing``/``Coin 0``.
    """
    inst = _v3()[0]
    for add, treasury, donation in (
        ({21: b"\x07", 22: b"\x05"}, 7, 5),
        # No donation field: Nothing (a zero donation does not decode: the Conway
        # body refuses it, "Treasury Donation" must be non-zero).
        ({}, None, None),
    ):
        tx = _tx(inst, drop={21, 22}, add=add)
        got = conway.to_plutus_tx_info(Language.PlutusV3, _lti(inst, tx))
        assert got.tx_info_current_treasury_amount == (  # type: ignore[union-attr]
            None if treasury is None else PV3.Lovelace(treasury)
        )
        assert got.tx_info_treasury_donation == (  # type: ignore[union-attr]
            None if donation is None else PV3.Lovelace(donation)
        )


def test_type_families_reach_v3() -> None:
    assert plutus_tx_info_type(2) is PV3.TxInfo
    assert plutus_script_context_type(2) is PV3.ScriptContext
    with pytest.raises(ValueError, match="language 3"):
        conway.to_plutus_tx_info(3, None)  # type: ignore[arg-type]


# --- acceptance 4: plutus-ledger-api's fromData on vibe's V3 contexts --------------------


@cache
def _context_cases() -> dict[str, dict[str, str]]:
    return scv3.cases()


def _verdict(data: bytes) -> dict[str, object]:
    parsed = PV3.ScriptContext.from_data(decode_data(data))
    if parsed is None:
        return {"ok": True, "parsed": False}
    out = encode_data(parsed.to_data())
    return {"ok": True, "parsed": True, "data_sha256": hashlib.sha256(out).hexdigest()}


def test_v3_script_context_cases_are_current() -> None:
    """The frozen cases are the ones vibe builds now."""
    cases = _context_cases()
    recorded = _context_golden()["cases"]
    assert set(cases) == set(recorded)
    assert is_pinned(_context_golden()["oracle"]["image_id"]), _context_golden()["oracle"]
    for name, case in cases.items():
        assert recorded[name]["request_sha256"] == scv3.request_sha256(case), name


def test_v3_script_context_from_data_matches_haskell() -> None:
    """The facade's ``from_data`` gives Haskell's ``fromBuiltinData`` verdict on every case."""
    verdicts: Counter = Counter()
    for name, case in _context_cases().items():
        want = _context_golden()["cases"][name]["answer"]
        if case["type"] == "V3.ScriptContext":
            got = _verdict(bytes.fromhex(case["data"]))
        else:
            parsed = ledger_api_v2.ScriptContext.from_data(
                decode_data(bytes.fromhex(case["data"]))
            )
            got = {"ok": True, "parsed": parsed is not None}
            if parsed is not None:
                got["data_sha256"] = hashlib.sha256(encode_data(parsed.to_data())).hexdigest()
        assert got == want, name
        verdicts[f"{name.rsplit('/', 1)[1]}:{want['parsed']}"] += 1
    assert dict(verdicts) == _context_golden()["verdicts"], verdicts
    # vibe's own contexts parse, every ScriptInfo kind; the PLU-11 shapes do not.
    for kind in ("spending", "minting", "certifying", "rewarding", "voting", "proposing"):
        assert verdicts[f"{kind}:True"] > 0, kind
    for bad in ("fee-as-value", "txid-wrapped", "script-info-as-purpose", "ctx-as-v2"):
        assert verdicts[f"{bad}:False"] == 26, bad


@pytest.mark.oracle
def test_v3_script_context_from_data_live(oracle: SubprocessLedgerOracle) -> None:
    """The live oracle gives the frozen verdicts."""
    from vibe.tools.oracle.script_context_vectors import _digest

    for name, case in _context_cases().items():
        live = oracle.plutus_ledger_api_from_data(case["type"], bytes.fromhex(case["data"]))
        assert _digest(live) == _context_golden()["cases"][name]["answer"], name


def test_context_error_live(tmp_path: Path) -> None:
    """Haskell's own ``ConwayContextError`` for the PV 11 reference-input overlap.

    Frozen ``applyTx`` answers of the pinned 11.2.4 ledger (:mod:`.context_error_cases`):
    at PV 11 a PlutusV3 spend whose spent input is also a reference input is
    ``ReferenceInputsNotDisjointFromInputs`` (tag 15, the shared inputs; TxInfo.hs:512,
    :825-836), and its PlutusV2 twin passes.
    """
    assert CE.check_module("v3", tmp_path) == [
        "v2_spend_input_also_referenced_pv11",
        "v3_spend_input_also_referenced_pv11",
    ]


@pytest.mark.oracle
def test_context_error_oracle_answers_as_frozen(tmp_path: Path) -> None:
    """The live oracle gives the frozen ``applyTx`` answers (re-asked when the image is here)."""
    try:
        _, rows, digests = CE.ask(tmp_path)
    except LookupError as e:
        pytest.skip(str(e))
    assert digests == CE.frozen_meta()["snapshots"]
    frozen = CE.frozen()
    for name, case in CE.CASES.items():
        if case.module == "v3":
            assert rows[name] == frozen[name], name
