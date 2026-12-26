"""Conway's Imp ``UtxosSpec``, transcribed (M7.4.9b).

Haskell: vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/
UtxosSpec.hs at cardano-ledger 8af7a3a9 (``UtxosSpec.hs`` below).

The Imp tests submit a whole transaction through LEDGER. Here each case runs the part
whose verdict the case is about. For a phase-2 verdict that is UTXOS with the real
collect and evaluate (:func:`_utxos`). For a UTXOW verdict it is the UTXOW validator
that gives it (``missingRequiredDatums``). For a verdict of ``babbageUtxoValidation`` it
is Conway's whole UTXO rule on the devnet mempool state, with a balanced transaction
(:func:`utxo`). The governance-policy cases (govPolicySpec, costModelsSpec) submit whole
transactions through the Conway LEDGER rule by the mempool API (:class:`GovImp`; their
section says what of the set-up is written).

Two departures from the Haskell set-up, neither of which changes a verdict:

* The scripts. Haskell's examples (``redeemerSameAsDatum``, ``evenRedeemerNoDatum``,
  Test/Cardano/Ledger/Plutus/Examples.hs) are compiled by PlutusTx when the test suite is
  built, and the vendor tree holds no bytes for them. The scripts here are UPLC
  always-succeed scripts of the same language (phase2_cases.ALWAYS). Every case that
  runs a script checks only that it passes, and the redeemer (0) and datum (3) here
  would pass Haskell's scripts too.
* The fix-ups. Imp's ``submitTx`` fills in redeemers, collateral, the fee, the
  witnesses and the integrity hash. The fixture's ``build_tx`` does the same by hand.
"""

from __future__ import annotations

import dataclasses as dc
import functools
import hashlib
import zlib
from typing import Any

import cbor2
import pytest

from vibe.cardano.core_types import PlutusInteger, TxIn
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.plutus.evaluate import BadTranslation
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromInput
from vibe.cardano.ledger.eras.alonzo.rules import utxow as alonzo_utxow
from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
from vibe.cardano.ledger.eras.babbage import tx_info as babbage_ti
from vibe.cardano.ledger.eras.conway import tx_info as conway_ti
from vibe.cardano.ledger.eras.conway.rules import utxo as U
from vibe.cardano.ledger.eras.conway.rules import utxos as conway
from vibe.cardano.ledger.eras.conway.rules import utxow as W
from vibe.cardano.ledger.eras.conway.rules.utxo import UTXO
from vibe.cardano.ledger.eras.shelley.rules.utxo import UtxoEnv
from vibe.cardano.ledger.small_steps import (
    GLOBAL_ASSERTION_POLICY,
    TRC,
    ApplySTSOpts,
    EventPolicy,
    STSFailures,
    ValidateAll,
    apply_sts_opts_either,
)

from ...ledger.eras.conway.rules._imp import TxImp
from . import phase2_cases as P
from . import phase2_fixture as F

V1, V2, V3 = Language.PlutusV1, Language.PlutusV2, Language.PlutusV3
LANGS = (V1, V2, V3)
SPEND_DATUM = PlutusInteger(3)
"""``spendDatum = P1.I 3`` (UtxosSpec.hs:666-667)."""

# --- the UTxO the cases spend ----------------------------------------------------------

_n = iter(range(100, 200))
NO_DATUM_IN = {lang: F.tx_in(next(_n)) for lang in LANGS}
LOCKED_IN = {lang: (F.tx_in(next(_n)), F.tx_in(next(_n))) for lang in LANGS}
REF_HOLDER_IN = {lang: F.tx_in(next(_n)) for lang in LANGS}
INLINE_IN = {lang: F.tx_in(next(_n)) for lang in LANGS}
NATIVE_LOCKED_IN = F.tx_in(next(_n))
#: ``sendCoinTo addr (Coin 5_000_000)`` (Babbage UtxosSpec.hs:166): the collateral of
#: "Incorrect collateral total".
COLL_5_IN = F.tx_in(next(_n))
#: ``RequireAllOf []`` (Babbage Imp UtxosSpec): ``[1, []]``; its hash is Blake2b-224 of
#: the native tag 0 and the script.
NATIVE = [1, []]
NATIVE_HASH = hashlib.blake2b(b"\x00" + cbor2.dumps(NATIVE), digest_size=28).digest()

#: The language of the script that locks each script output.
LOCKED_BY = {
    **{NO_DATUM_IN[lang]: lang for lang in LANGS},
    **{txin: lang for lang in LANGS for txin in LOCKED_IN[lang]},
    **{INLINE_IN[lang]: lang for lang in LANGS},
}


def _outputs() -> dict:
    out = dict(P.outputs())
    datum_hash = F.hash_data(SPEND_DATUM)
    for lang in LANGS:
        script = P.ALWAYS[lang]
        out[NO_DATUM_IN[lang]] = F.tx_out(script.address, 20 * F.ADA)
        for txin in LOCKED_IN[lang]:
            out[txin] = F.tx_out(script.address, 20 * F.ADA, datum_hash=datum_hash)
        out[REF_HOLDER_IN[lang]] = F.tx_out(F.KEY.address, 20 * F.ADA, script_ref=script)
        out[INLINE_IN[lang]] = F.tx_out(script.address, 20 * F.ADA, inline_datum=SPEND_DATUM)
    out[NATIVE_LOCKED_IN] = F.tx_out(bytes([0x70]) + NATIVE_HASH, 20 * F.ADA)
    out[COLL_5_IN] = F.tx_out(F.KEY.address, 5 * F.ADA)
    return out


SNAP = F.offline_snapshot(_outputs())


def native_ref_out(address: bytes, coin: int) -> bytes:
    """A key output carrying ``RequireAllOf []`` as its reference script (``[0, native]``)."""
    return cbor2.dumps({0: address, 1: coin, 3: cbor2.CBORTag(24, cbor2.dumps([0, NATIVE]))})


def byron_out() -> bytes:
    """An output to a bootstrap address (``freshBootstrapAddress``), CRC-checked."""
    payload = cbor2.dumps([b"\x11" * 28, {}, 0])
    address = cbor2.dumps([cbor2.CBORTag(24, payload), zlib.crc32(payload)])
    return F.tx_out(address, 2 * F.ADA)


def at_major(major: int) -> F.Snapshot:
    pp = dc.replace(SNAP.pparams, cpp_protocol_version=ProtVer(major, 0))
    return dc.replace(SNAP, pparams=pp)


def build(
    snap: F.Snapshot,
    inputs: list[Any],
    *,
    reference_inputs: tuple = (),
    outputs: tuple[bytes, ...] = (),
    extra_body: dict[int, object] | None = None,
    collateral: tuple = (P.COLL_IN,),
    change: int = 50 * F.ADA,
) -> bytes:
    """Imp's ``fixupTx`` by hand: a spend redeemer per script-locked input, collateral, the
    datum, the script in the witnesses unless a reference input or a spent input holds it.

    The change output is ``change`` lovelace. UTXOS alone does not read the balance; a
    case run through UTXO (:func:`utxo`) passes the change that balances the inputs
    (:func:`balancing_change`).
    """
    order = sorted([P.KEY_IN, *inputs], key=lambda t: (bytes(t.transaction_id), int(t.index)))
    scripts: dict[bytes, Any] = {}
    redeemers = []
    datums = []
    for txin in inputs:
        lang = LOCKED_BY.get(txin)
        if lang is None:
            continue
        script = P.ALWAYS[lang]
        scripts[script.hash] = script
        redeemers.append(F.Redeemer(P.SPEND, order.index(txin), P.UNIT, P.EX))
        if txin in LOCKED_IN[lang]:
            datums = [SPEND_DATUM]
    held = {lang for lang in LANGS if REF_HOLDER_IN[lang] in (*reference_inputs, *inputs)}
    witnessed = [s for s in scripts.values() if s.language not in held]
    spec = F.TxSpec(
        inputs=[P.KEY_IN, *inputs],
        outputs=[*outputs, F.tx_out(F.KEY.address, change)],
        fee=P.FEE,
        collateral=list(collateral),
        scripts=witnessed,
        datums=datums,
        redeemers=redeemers,
        reference_inputs=list(reference_inputs),
        extra_body=dict(extra_body or {}),
        reference_script_languages={s.language for s in scripts.values() if s.language in held},
    )
    return F.build_tx(spec, snap.pparams)


def _utxos(snap: F.Snapshot, tx_bytes: bytes) -> Any:
    """UTXOS on the transaction, with the real ``collectPlutusScriptsWithContext``."""
    tx = F.conway_tx(tx_bytes)
    ann = mk_alonzo_st_ann_tx(
        P.epoch_info(), P.SYSTEM_START, snap.pparams, snap.state_utxo, {}, tx
    )
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, ValidateAll(), EventPolicy.EVENT_POLICY_RETURN)
    return apply_sts_opts_either(conway.UTXOS, opts, TRC(None, None, ann))


def passes(snap: F.Snapshot, tx_bytes: bytes) -> None:
    got = _utxos(snap, tx_bytes)
    assert not isinstance(got, STSFailures), got
    _state, events = got
    assert len(events) == 1 and isinstance(events[0], conway.SuccessfulPlutusScriptsEvent)


def bad_translation(snap: F.Snapshot, tx_bytes: bytes) -> object:
    """``submitFailingTx tx [injectFailure (CollectErrors [BadTranslation e])]``: ``e``."""
    got = _utxos(snap, tx_bytes)
    assert isinstance(got, STSFailures), got
    (f,) = got.failures
    assert isinstance(f, conway.CollectErrors), f
    (err,) = f.errors
    assert isinstance(err, BadTranslation), err
    return err.error


@functools.cache
def devnet() -> TxImp:
    """The devnet mempool state M7.4.21's LEDGER tests start from (slot 1350, PV 10; its
    ``PParams`` are the committed snapshot's, :func:`F.original_pparams`). Read only.
    """
    return TxImp(10)


def balancing_change(snap: F.Snapshot, inputs: list[Any]) -> int:
    """The change that balances ``P.KEY_IN`` and ``inputs`` against ``P.FEE`` (Imp's
    ``fixupFees``).
    """
    return sum(snap.state_utxo.un_utxo[i].coin() for i in [P.KEY_IN, *inputs]) - P.FEE


def utxo(snap: F.Snapshot, tx_bytes: bytes) -> Any:
    """Conway's UTXO (``conwayUtxoTransition``: ``babbageUtxoValidation``, UTXOS with the
    real collect and evaluate, the state update) on the devnet mempool state, its UTxO
    replaced by the case's, at slot 1350 under the snapshot's ``PParams``.
    """
    imp = devnet()
    g = imp.globals
    tx = F.conway_tx(tx_bytes)
    ann = mk_alonzo_st_ann_tx(g.epoch_info, g.system_start, snap.pparams, snap.state_utxo, {}, tx)
    state = dc.replace(imp.state.ls_utxo_state, utxos_utxo=snap.state_utxo)
    env = UtxoEnv(imp.env.ledger_slot_no, snap.pparams, imp.cert_state)
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, ValidateAll(), EventPolicy.EVENT_POLICY_RETURN)
    return apply_sts_opts_either(UTXO, opts, TRC(env, state, ann), g)


def utxo_fails(snap: F.Snapshot, tx_bytes: bytes, expected: list[Any]) -> None:
    """``submitFailingTx tx expected`` for UTXO failures: exactly these, in order, and
    their ``ConwayUtxoPredFailure`` CBOR.
    """
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.eras.conway.rules.utxo import enc_conway_utxo_pred_failure

    got = utxo(snap, tx_bytes)
    assert isinstance(got, STSFailures), "UTXO accepted the transaction"
    assert list(got.failures) == expected, got.failures

    def cbor(fs: list[Any]) -> list[bytes]:
        out = []
        for f in fs:
            e = Encoder(F.CONWAY)
            enc_conway_utxo_pred_failure(e, f)
            out.append(e.result())
        return out

    assert cbor(list(got.failures)) == cbor(expected)


# --- "Spending script without a Datum" (UtxosSpec.hs:65-80) ------------------------------


@pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
def test_spending_script_without_a_datum(lang: Language) -> None:
    """V3 spends a script output without a datum; V1 and V2 cannot (UtxosSpec.hs:67-80)."""
    tx_bytes = build(SNAP, [NO_DATUM_IN[lang]])
    if lang >= V3:
        passes(SNAP, tx_bytes)  # submitTx_ tx
        return
    # submitFailingTx tx [UnspendableUTxONoDatumHash {txIn}] (UTXOW, missingRequiredDatums)
    tx = F.conway_tx(tx_bytes)
    _needed, provided, _ = W.st_ann_tx_fields(SNAP.state_utxo, tx)
    got = alonzo_utxow.missing_required_datums(
        provided, SNAP.state_utxo, tx.body.raw.spend_inputs, frozenset(), frozenset()
    )
    assert got == [alonzo_utxow.UnspendableUTxONoDatumHash(frozenset({NO_DATUM_IN[lang]}))]


# --- datumAndReferenceInputsSpec (UtxosSpec.hs:82-162) -----------------------------------


@pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
def test_can_use_reference_scripts(lang: Language) -> None:
    """The script comes from the reference input; the witnesses hold none (UtxosSpec.hs:89-96)."""
    tx_bytes = build(SNAP, [LOCKED_IN[lang][0]], reference_inputs=(REF_HOLDER_IN[lang],))
    assert not W.tx_wits_fields(F.conway_tx(tx_bytes)).script_tx_wits
    passes(SNAP, tx_bytes)


@pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
def test_can_use_regular_inputs_for_reference(lang: Language) -> None:
    """The spent holder provides the script (UtxosSpec.hs:97-107)."""
    tx_bytes = build(SNAP, [REF_HOLDER_IN[lang], LOCKED_IN[lang][0]])
    assert not W.tx_wits_fields(F.conway_tx(tx_bytes)).script_tx_wits
    passes(SNAP, tx_bytes)


@pytest.mark.parametrize("lang", (V3,), ids=lambda x: x.name)
def test_same_tx_in_in_regular_and_reference_inputs_at_pv11(lang: Language) -> None:
    """PV 11, a language above Babbage's: ``ReferenceInputsNotDisjointFromInputs`` (UtxosSpec.hs:125-131)."""
    snap = at_major(11)
    holder = REF_HOLDER_IN[lang]
    tx_bytes = build(snap, [holder, LOCKED_IN[lang][0]], reference_inputs=(holder,))
    err = bad_translation(snap, tx_bytes)
    assert err == conway_ti.ReferenceInputsNotDisjointFromInputs((holder,))


@pytest.mark.parametrize("lang", (V1, V2), ids=lambda x: x.name)
def test_same_tx_in_at_pv11_is_not_a_v1_v2_translation_error(lang: Language) -> None:
    """``when (lang > eraMaxLanguage @BabbageEra)`` (UtxosSpec.hs:126): V1 and V2 do not check the overlap."""
    snap = at_major(11)
    holder = REF_HOLDER_IN[lang]
    passes(snap, build(snap, [holder, LOCKED_IN[lang][0]], reference_inputs=(holder,)))


@pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
def test_same_tx_in_at_pv10_is_babbage_non_disjoint_ref_inputs(lang: Language) -> None:
    """PV 10: ``submitFailingTx consumingTx [BabbageNonDisjointRefInputs badTxIns]``
    (UtxosSpec.hs:108-124, ``whenMajorVersionAtMost @10``), through Conway's UTXO.

    The balanced transaction spends the holder and the locked output and references the
    holder: ``babbageUtxoValidation``'s ``disjointRefInputs`` (Babbage/Rules/Utxo.hs:222-229, run at :371)
    is the only failure; UTXOS collects without an error at PV 10 and, a failure being
    recorded, evaluates nothing (``whenFailureFree``).
    """
    snap = at_major(10)
    holder = REF_HOLDER_IN[lang]
    spent = [holder, LOCKED_IN[lang][0]]
    tx_bytes = build(snap, spent, reference_inputs=(holder,), change=balancing_change(snap, spent))
    utxo_fails(snap, tx_bytes, [U.BabbageNonDisjointRefInputs((holder,))])


@pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
def test_using_inline_datums(lang: Language) -> None:
    """V1: ``InlineDatumsNotSupported (TxOutFromInput lockedTxIn)``; V2, V3 pass (UtxosSpec.hs:132-162)."""
    locked = INLINE_IN[lang]
    tx_bytes = build(SNAP, [locked], reference_inputs=(REF_HOLDER_IN[lang],))
    if lang < V2:
        err = bad_translation(SNAP, tx_bytes)
        want = babbage_ti.InlineDatumsNotSupported(TxOutFromInput(locked))
        assert err == conway_ti.BabbageContextError(want)
    else:
        passes(SNAP, tx_bytes)


# --- conwayFeaturesPlutusV1V2FailureSpec (UtxosSpec.hs:164-406) --------------------------

KH = b"\x22" * 28
CRED = [0, KH]
ANCHOR = ["https://example.com", b"\x33" * 32]


def _reward_account() -> bytes:
    return bytes([0xE0]) + KH


#: The coin fields; TreasuryDonation is UtxosSpec.hs:240-256.
UNSUPPORTED_FIELDS = {
    # CurrentTreasuryValue (UtxosSpec.hs:167-185): the Imp test donates, passes an epoch and sets the
    # field to the treasury; the translation rejects any SJust value.
    "CurrentTreasuryValue": (21, 1_000_000, conway_ti.CurrentTreasuryFieldNotSupported),
    "TreasuryDonation": (22, 10_000, conway_ti.TreasuryDonationFieldNotSupported),
}


@pytest.mark.parametrize("lang", (V1, V2), ids=lambda x: x.name)
@pytest.mark.parametrize("field", list(UNSUPPORTED_FIELDS))
def test_unsupported_coin_fields(field: str, lang: Language) -> None:
    key, coin, cls = UNSUPPORTED_FIELDS[field]
    tx_bytes = build(SNAP, [LOCKED_IN[lang][0]], extra_body={key: coin})
    assert bad_translation(SNAP, tx_bytes) == cls(coin)


@pytest.mark.parametrize("lang", (V1, V2), ids=lambda x: x.name)
def test_unsupported_voting_procedures(lang: Language) -> None:
    """``VotingProceduresFieldNotSupported`` (UtxosSpec.hs:186-218): a committee member's Yes vote."""
    body = {19: {(0, KH): {(b"\x44" * 32, 0): [1, None]}}}
    tx_bytes = build(SNAP, [LOCKED_IN[lang][0]], extra_body=body)
    err = bad_translation(SNAP, tx_bytes)
    assert isinstance(err, conway_ti.VotingProceduresFieldNotSupported)
    assert err.voting_procedures == F.conway_tx(tx_bytes).body.raw.voting_procedures


@pytest.mark.parametrize("lang", (V1, V2), ids=lambda x: x.name)
def test_unsupported_proposal_procedures(lang: Language) -> None:
    """``ProposalProceduresFieldNotSupported`` (UtxosSpec.hs:219-239): one ``InfoAction``."""
    deposit = int(SNAP.pparams.cpp_gov_action_deposit.un_compact_coin)
    proposal = [deposit, _reward_account(), [6], ANCHOR]
    tx_bytes = build(SNAP, [LOCKED_IN[lang][0]], extra_body={20: [proposal]})
    err = bad_translation(SNAP, tx_bytes)
    assert isinstance(err, conway_ti.ProposalProceduresFieldNotSupported)
    assert err.proposal_procedures == tuple(F.conway_tx(tx_bytes).body.raw.proposal_procedures)


def _deposit() -> int:
    return int(SNAP.pparams.cpp_key_deposit.un_compact_coin)


TRANSLATED = {
    "RegDepositTxCert": lambda: [7, CRED, _deposit()],
    "UnRegDepositTxCert": lambda: [8, CRED, _deposit()],
}


@pytest.mark.parametrize("lang", (V1, V2), ids=lambda x: x.name)
@pytest.mark.parametrize("cert", list(TRANSLATED))
def test_certificates_translated(cert: str, lang: Language) -> None:
    """``RegDepositTxCert`` and ``UnRegDepositTxCert`` translate in V1 and V2 (UtxosSpec.hs:258-292)."""
    passes(SNAP, build(SNAP, [LOCKED_IN[lang][0]], extra_body={4: [TRANSLATED[cert]()]}))


DREP = [0, b"\x55" * 28]
UNSUPPORTED_CERTS = {
    "DelegTxCert": lambda: [9, CRED, DREP],
    "RegDepositDelegTxCert": lambda: [12, CRED, DREP, _deposit()],
    "AuthCommitteeHotKeyTxCert": lambda: [14, CRED, [0, b"\x66" * 28]],
    "ResignCommitteeColdTxCert": lambda: [15, CRED, None],
    "RegDRepTxCert": lambda: [16, CRED, int(SNAP.pparams.cpp_d_rep_deposit.un_compact_coin), None],
    "UnRegDRepTxCert": lambda: [17, CRED, int(SNAP.pparams.cpp_d_rep_deposit.un_compact_coin)],
    "UpdateDRepTxCert": lambda: [18, CRED, None],
}


@pytest.mark.parametrize("lang", (V1, V2), ids=lambda x: x.name)
@pytest.mark.parametrize("cert", list(UNSUPPORTED_CERTS))
def test_certificates_unsupported(cert: str, lang: Language) -> None:
    """``CertificateNotSupported badCert`` (UtxosSpec.hs:293-406).

    Haskell's ``UnRegDRepTxCert`` pair is named ``V1`` twice (UtxosSpec.hs:383-392); the second runs V2.
    """
    tx_bytes = build(SNAP, [LOCKED_IN[lang][0]], extra_body={4: [UNSUPPORTED_CERTS[cert]()]})
    err = bad_translation(SNAP, tx_bytes)
    (decoded,) = F.conway_tx(tx_bytes).body.raw.certs
    assert err == conway_ti.CertificateNotSupported(decoded)


# --- govPolicySpec (UtxosSpec.hs:403-486) and costModelsSpec (:488-581) -------------------
#
# Each case submits its transactions through the Conway LEDGER rule, by the mempool API
# (``apply_tx_with_full_validation``, M7.4.21), on the devnet mempool state (:class:`TxImp`,
# PV 10: post-bootstrap, as ``whenPostBootstrap`` asks). The set-up the Imp test reaches by
# letting epochs pass is written, as :class:`TxImp` does for its other Imp
# transcriptions: ``enactConstitution`` and ``enactCostModels`` (propose, vote, ``passNEpochs
# 2``) are the constitution, the cost models and the purpose root that ENACT leaves; the
# committee and the DRep of ``registerInitialCommittee`` and ``setupSingleDRep`` only vote,
# so they are not made. ``modifyPParams`` is :meth:`TxImp.set_pparams`, with the devnet's
# cost models for ``testingCostModels``. The scripts are the always-succeed and
# always-fail UPLC scripts of phase2_cases (module docstring); the minting policy
# ``evenRedeemerNoDatum`` is ``P.WORK``, another V3 script that passes.

REQUIRE_TIME_START = [4, 1]
"""``RequireTimeStart (SlotNo 1)``: ``script_invalid_before = (4, slot)`` (conway.cddl)."""
REQUIRE_TIME_START_HASH = hashlib.blake2b(
    b"\x00" + cbor2.dumps(REQUIRE_TIME_START), digest_size=28
).digest()
GOV_ANCHOR = ["https://example.com/constitution", b"\x77" * 32]
FUND = 10_000 * F.ADA
PROPOSING = 5  # ConwayProposing, the redeemer tag (conway.cddl ``redeemer_tag``)
MINTING = 1


class GovImp:
    """:class:`TxImp` with the pieces govPolicySpec and costModelsSpec use."""

    def __init__(self) -> None:
        self.imp = TxImp(10)
        self.original_cost_models = self.imp.pparams.cpp_cost_models
        self._ids = 0

    @property
    def deposit(self) -> int:
        return int(self.imp.pparams.cpp_gov_action_deposit.un_compact_coin)

    # -- the written set-up ---------------------------------------------------------------

    def cost_models_only(self, *langs: Language) -> None:
        """``modifyPParams $ ppCostModelsL .~ testingCostModels langs`` (the devnet's models)."""
        from vibe.cardano.ledger.core.plutus.cost_models import CostModels

        cms = self.original_cost_models
        valid = {lang: cms.valid[lang] for lang in langs}
        self.imp.set_pparams(cpp_cost_models=CostModels(valid, dict(cms.unknown)))

    def _gov_action_id(self) -> Any:
        from vibe.cardano.core_types import TxId
        from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId

        self._ids += 1
        return GovActionId(
            TxId(hashlib.blake2b(b"enacted-%d" % self._ids, digest_size=32).digest()), 0
        )

    def _enact_root(self, field_name: str) -> Any:
        """The new root of a purpose after ENACT: a fresh ``GovActionId``."""
        from vibe.cardano.ledger.eras.conway.governance.proposals import (
            from_prev_gov_action_ids,
            to_prev_gov_action_ids,
        )

        gaid = self._gov_action_id()
        gs = self.imp.gov_state
        props = gs.cgs_proposals
        prev = dc.replace(to_prev_gov_action_ids(props.p_roots), **{field_name: gaid})
        props = dc.replace(props, p_roots=from_prev_gov_action_ids(prev))
        self.imp.set_gov_state(dc.replace(gs, cgs_proposals=props))
        return gaid

    def enact_constitution(self, policy: bytes | None) -> Any:
        """``enactConstitution``: the constitution and the constitution purpose's root."""
        from vibe.cardano.core_types import ScriptHash
        from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor, Constitution

        gaid = self._enact_root("gr_constitution")
        anchor = Anchor(GOV_ANCHOR[0], GOV_ANCHOR[1])
        sh = None if policy is None else ScriptHash(policy)
        gs = self.imp.gov_state
        self.imp.set_gov_state(dc.replace(gs, cgs_constitution=Constitution(anchor, sh)))
        return gaid

    def enact_cost_models(self, *langs: Language) -> Any:
        """``enactCostModels``: ``initialCms <> cms`` in the pparams, and the root."""
        from vibe.cardano.ledger.core.plutus.cost_models import CostModels

        cms = self.imp.pparams.cpp_cost_models
        valid = {**cms.valid, **{lang: self.original_cost_models.valid[lang] for lang in langs}}
        self.imp.set_pparams(cpp_cost_models=CostModels(valid, dict(cms.unknown)))
        return self._enact_root("gr_pparam_update")

    # -- transactions ---------------------------------------------------------------------

    def register_account_address(self) -> Any:
        """``registerAccountAddress``: a ``RegDepositTxCert`` submitted through LEDGER."""
        imp = self.imp
        k = imp.fresh_key()
        key_deposit = int(imp.pparams.cpp_key_deposit.un_compact_coin)
        imp.submit(imp.tx(k4=[[7, k.cred(), key_deposit]], signers=[k], deposits=key_deposit))
        return k

    def proposal(self, action: list[Any]) -> list[Any]:
        """``mkProposal``: the deposit, a freshly registered return account, the anchor."""
        return [self.deposit, self.register_account_address().reward_address(), action, GOV_ANCHOR]

    def v3_cost_model_update(self) -> dict[int, Any]:
        """``ppuCostModelsL .~ SJust (testingCostModels [PlutusV3])``: key 18 (conway.cddl)."""
        return {18: {2: list(self.original_cost_models.valid[V3].params)}}

    def plutus_tx(
        self,
        script: F.Script,
        *,
        proposal: list[Any] | None = None,
        mint: bool = False,
        is_valid: bool = True,
    ) -> tuple[bytes, TxIn]:
        """``fixupTx`` of a transaction running ``script`` once, as the proposal's policy
        (one ``Proposing 0`` redeemer) or as a minting policy: a funded input, a
        collateral input, the redeemer, the witness and the integrity hash. Returns the
        CBOR and the collateral input.
        """
        imp = self.imp
        fund = imp.add_output([F.KEY.address, FUND])
        coll = imp.add_output([F.KEY.address, 10 * F.ADA])
        deposit = self.deposit if proposal is not None else 0
        change = FUND - P.FEE - deposit
        extra: dict[int, object] = {}
        mint_map: dict[bytes, dict[bytes, int]] = {}
        if proposal is not None:
            extra[20] = [proposal]
            redeemer = F.Redeemer(PROPOSING, 0, P.UNIT, P.EX)
            out = F.tx_out(F.KEY.address, change)
        else:
            assert mint
            mint_map = {script.hash: {b"token": 1}}
            redeemer = F.Redeemer(MINTING, 0, P.UNIT, P.EX)
            out = F.tx_out(F.KEY.address, change, multi_asset=mint_map)
        spec = F.TxSpec(
            inputs=[fund],
            outputs=[out],
            fee=P.FEE,
            collateral=[coll],
            mint=mint_map,
            scripts=[script],
            redeemers=[redeemer],
            is_valid=is_valid,
            extra_body=extra,
        )
        return F.build_tx(spec, imp.pparams), coll

    def native_policy_tx(self, proposal: list[Any]) -> bytes:
        """A proposal transaction with the native policy script in the witnesses (key 1)
        and no validity interval (``vldtTxBodyL .~ ValidityInterval SNothing SNothing``).
        """
        return self.imp.tx(
            k20=[proposal], deposits=self.deposit, witnesses={1: [REQUIRE_TIME_START]}
        )

    def proposed(self, tx_bytes: bytes) -> bool:
        from vibe.cardano.core_types import TxId
        from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId

        gaid = GovActionId(TxId(TxImp.tx_id(tx_bytes)), 0)
        return gaid in self.imp.gov_state.cgs_proposals.p_props

    def submit_proposal(self, tx_bytes: bytes) -> None:
        """``submitProposal_``: LEDGER accepts and the proposal is in the gov state."""
        self.imp.submit(tx_bytes)
        assert self.proposed(tx_bytes)

    def submit_phase2_invalid(self, script: F.Script, proposal: list[Any]) -> None:
        """``submitPhase2Invalid_`` (Alonzo ImpTest.hs:514-539).

        With ``IsValid True``: exactly one failure, ``impScriptPredicateFailure``'s
        ``ValidationTagMismatch (IsValid True) (FailedUnexpectedly [the one script's
        PlutusFailure])`` from UTXOS. Its text needs ``show (pretty pwcArgs)`` (PLU-1,
        held for M7.8.10), so the constructors and the count are compared, not the
        bytes. Then the same transaction with ``IsValid False`` (``withNoFixup``):
        accepted, the collateral is collected, and no proposal is added (LEDGER runs
        GOV only on a valid transaction, Conway Rules/Ledger.hs:388-440).
        """
        from vibe.cardano.ledger.api.mempool import ApplyTxError
        from vibe.cardano.ledger.eras.alonzo.rules.utxos import FailedUnexpectedly, PlutusFailure
        from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure

        imp = self.imp
        tx_bytes, coll = self.plutus_tx(script, proposal=proposal)
        before = imp.state
        out = imp.try_submit(tx_bytes)
        assert isinstance(out, ApplyTxError), "the transaction was accepted"
        (f,) = out.failures
        assert isinstance(f, ConwayUtxowFailure) and isinstance(f.failure, W.UtxoFailure)
        assert isinstance(f.failure.failure, U.UtxosFailure)
        mismatch = f.failure.failure.failure
        assert isinstance(mismatch, conway.ValidationTagMismatch)
        assert mismatch.is_valid is True
        assert isinstance(mismatch.description, FailedUnexpectedly)
        (pf,) = mismatch.description.failures
        assert isinstance(pf, PlutusFailure)
        assert imp.state is before

        invalid = tx_bytes[:-2] + b"\xf4\xf6"  # isPhase2ValidTxL .~ Phase2Invalid
        assert tx_bytes[-2:] == b"\xf5\xf6"
        props = imp.gov_state.cgs_proposals
        imp.submit(invalid)
        assert not imp.utxo_has(coll)
        assert imp.gov_state.cgs_proposals == props

    def submit_failing(self, tx_bytes: bytes, expected: list[Any]) -> None:
        """``submitFailingTx``: exactly these LEDGER failures, typed and as CBOR."""
        self.imp.submit_failing(tx_bytes, expected)


def _collect_errors(*errors: Any) -> Any:
    """``injectFailure (Alonzo.CollectErrors errors)``: UTXOS's, under UTXO and UTXOW."""
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure

    return ConwayUtxowFailure(W.UtxoFailure(U.UtxosFailure(conway.CollectErrors(errors))))


def _parameter_change(prev: Any, update: dict[int, Any], policy: bytes) -> list[Any]:
    """``ParameterChange prev update (SJust policy)``: ``[0, prev, update, policy]``."""
    prev_cbor = None if prev is None else [bytes(prev.tx_id), prev.gov_action_ix]
    return [0, prev_cbor, update, policy]


def _treasury_withdrawals(g: GovImp, policy: bytes) -> list[Any]:
    """``TreasuryWithdrawals [(registerAccountAddress, Coin 1000)] (SJust policy)``."""
    account = g.register_account_address().reward_address()
    return [2, {account: 1000}, policy]


MIN_COMMITTEE_SIZE_1 = {27: 1}
"""``def & ppuCommitteeMinSizeL .~ SJust 1``: key 27 (conway.cddl)."""


def _failing_native_script_gov_policy() -> None:
    """UtxosSpec.hs:411-441: a ``RequireTimeStart (SlotNo 1)`` guardrail and a transaction
    with no validity interval: ``ScriptWitnessNotValidatingUTXOW {scriptHash}`` for a
    ``ParameterChange`` and for a ``TreasuryWithdrawals``.
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure

    g = GovImp()
    sh = REQUIRE_TIME_START_HASH
    g.enact_constitution(sh)
    want = [ConwayUtxowFailure(W.ScriptWitnessNotValidatingUTXOW(frozenset({sh})))]
    # impAnn "ParameterChange"
    pc = g.proposal(_parameter_change(None, MIN_COMMITTEE_SIZE_1, sh))
    g.submit_failing(g.native_policy_tx(pc), want)
    # impAnn "TreasuryWithdrawals"
    tw = g.proposal(_treasury_withdrawals(g, sh))
    g.submit_failing(g.native_policy_tx(tw), want)


def _always_succeeds_gov_policy_validates() -> None:
    """UtxosSpec.hs:443-463: both proposals under an ``alwaysSucceedsNoDatum`` V3
    guardrail are accepted.
    """
    g = GovImp()
    script = P.ALWAYS[V3]
    g.enact_constitution(script.hash)
    account = g.register_account_address().reward_address()
    pc = g.proposal(_parameter_change(None, MIN_COMMITTEE_SIZE_1, script.hash))
    g.submit_proposal(g.plutus_tx(script, proposal=pc)[0])
    tw = g.proposal([2, {account: 1000}, script.hash])
    g.submit_proposal(g.plutus_tx(script, proposal=tw)[0])


def _always_fails_gov_policy_does_not_validate() -> None:
    """UtxosSpec.hs:465-486: under an ``alwaysFailsNoDatum`` V3 guardrail both proposals
    are phase-2 invalid (``submitPhase2Invalid_``).
    """
    g = GovImp()
    script = P.V3_FAIL
    g.enact_constitution(script.hash)
    pc = g.proposal(_parameter_change(None, MIN_COMMITTEE_SIZE_1, script.hash))
    g.submit_phase2_invalid(script, pc)
    tw = g.proposal(_treasury_withdrawals(g, script.hash))
    g.submit_phase2_invalid(script, tw)


def _updating_cost_models_with_always_fails_gov_policy() -> None:
    """UtxosSpec.hs:493-519: no V3 cost model, then a constitution with no guardrail, V3
    enacted (``govIdPPUpdate1``), an ``alwaysFailsNoDatum`` V3 guardrail; the V3
    cost-model ``ParameterChange`` after ``govIdPPUpdate1`` is phase-2 invalid.
    """
    g = GovImp()
    g.cost_models_only(V1, V2)
    g.enact_constitution(None)
    pp_update_1 = g.enact_cost_models(V3)
    script = P.V3_FAIL
    g.enact_constitution(script.hash)
    pc = g.proposal(_parameter_change(pp_update_1, g.v3_cost_model_update(), script.hash))
    g.submit_phase2_invalid(script, pc)


def _updating_cost_models_with_no_v3_cost_models_fails() -> None:
    """UtxosSpec.hs:521-539: no V3 cost model and an ``alwaysSucceedsNoDatum`` V3
    guardrail: ``submitFailingGovAction`` with ``CollectErrors [NoCostModel PlutusV3]``.
    """
    from vibe.cardano.ledger.core.plutus.evaluate import NoCostModel

    g = GovImp()
    g.cost_models_only(V1, V2)
    script = P.ALWAYS[V3]
    g.enact_constitution(script.hash)
    pc = g.proposal(_parameter_change(None, g.v3_cost_model_update(), script.hash))
    g.submit_failing(g.plutus_tx(script, proposal=pc)[0], [_collect_errors(NoCostModel(V3))])


def _updating_cost_models_then_setting_the_gov_policy_succeeds() -> None:
    """UtxosSpec.hs:541-581 (disabled in conformance only, formal-ledger-specifications
    issue 1104): with no V3 cost model a V3 mint fails with ``CollectErrors [NoCostModel
    PlutusV3]``; once V3 is enacted and the guardrail is ``alwaysSucceedsNoDatum`` V3 the
    same mint is accepted, and so is the V3 cost-model ``ParameterChange`` after
    ``govIdPPUpdate1`` (``enactCostModels``'s proposal). The votes and the enactment that
    follow it (``passNEpochs 2``, ``enactedCms `shouldBe` ...``) are RATIFY's and ENACT's.
    """
    from vibe.cardano.ledger.core.plutus.evaluate import NoCostModel

    g = GovImp()
    g.cost_models_only(V1, V2)
    g.enact_constitution(None)
    minting = P.WORK
    # impAnn "Minting token fails"
    g.submit_failing(g.plutus_tx(minting, mint=True)[0], [_collect_errors(NoCostModel(V3))])
    pp_update_1 = g.enact_cost_models(V3)
    script = P.ALWAYS[V3]
    g.enact_constitution(script.hash)
    # impAnn "Minting token succeeds": fixupTx recomputes the integrity hash.
    g.imp.submit(g.plutus_tx(minting, mint=True)[0])
    # impAnn "Updating CostModels succeeds": the proposal enactCostModels submits.
    pc = g.proposal(_parameter_change(pp_update_1, g.v3_cost_model_update(), script.hash))
    g.submit_proposal(g.plutus_tx(script, proposal=pc)[0])


GOVERNANCE_CASES = {
    "failing native script govPolicy": _failing_native_script_gov_policy,
    "alwaysSucceeds Plutus govPolicy validates": _always_succeeds_gov_policy_validates,
    "alwaysFails Plutus govPolicy does not validate": _always_fails_gov_policy_does_not_validate,
    "Updating CostModels with alwaysFails govPolicy does not validate": (
        _updating_cost_models_with_always_fails_gov_policy
    ),
    "Updating CostModels with alwaysSucceeds govPolicy but no PlutusV3 CostModels fails": (
        _updating_cost_models_with_no_v3_cost_models_fails
    ),
    "Updating CostModels and setting the govPolicy afterwards succeeds": (
        _updating_cost_models_then_setting_the_gov_policy_succeeds
    ),
}


@pytest.mark.parametrize("case", list(GOVERNANCE_CASES))
def test_governance_policy_cases(case: str) -> None:
    """The Imp govPolicySpec and costModelsSpec (UtxosSpec.hs:403-581) through LEDGER."""
    GOVERNANCE_CASES[case]()
