"""Conway's Imp ``UtxosSpec``, transcribed (M7.4.9b).

Haskell: vendor/cardano-ledger/eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/
UtxosSpec.hs at cardano-ledger 8af7a3a9 (``UtxosSpec.hs`` below).

The Imp tests submit a whole transaction through LEDGER. Here each case runs the part
whose verdict the case is about. For a phase-2 verdict that is UTXOS with the real
collect and evaluate (:func:`_utxos`). For a UTXOW verdict it is the UTXOW validator
that gives it (``missingRequiredDatums``). A case whose verdict needs a part not on this
branch (the UTXO validators of module 4.6, the governance set-up of module 4.21) is a
strict xfail, registered in tests/conformance/divergences/ledger-tx.toml with its owner,
that calls that part.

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
import hashlib
import zlib
from typing import Any

import cbor2
import pytest

from vibe.cardano.core_types import PlutusInteger
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.plutus.evaluate import BadTranslation
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.plutus.tx_info import TxOutFromInput
from vibe.cardano.ledger.eras.alonzo.rules import utxow as alonzo_utxow
from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
from vibe.cardano.ledger.eras.babbage import tx_info as babbage_ti
from vibe.cardano.ledger.eras.conway import tx_info as conway_ti
from vibe.cardano.ledger.eras.conway.rules import utxos as conway
from vibe.cardano.ledger.eras.conway.rules import utxow as W
from vibe.cardano.ledger.small_steps import (
    GLOBAL_ASSERTION_POLICY,
    TRC,
    ApplySTSOpts,
    EventPolicy,
    STSFailures,
    ValidateAll,
    apply_sts_opts_either,
)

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
) -> bytes:
    """Imp's ``fixupTx`` by hand: a spend redeemer per script-locked input, collateral, the
    datum, the script in the witnesses unless a reference input or a spent input holds it.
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
        outputs=[*outputs, F.tx_out(F.KEY.address, 50 * F.ADA)],
        fee=P.FEE,
        collateral=[P.COLL_IN],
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
    """PV 10: UTXO's ``BabbageNonDisjointRefInputs`` (UtxosSpec.hs:121-124), module 4.6's validator."""
    from vibe.cardano.ledger.eras.conway.rules.utxo import babbage_utxo_validation

    babbage_utxo_validation(None)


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


# --- govPolicySpec (UtxosSpec.hs:408-490) and costModelsSpec (:492-580) -------------------

GOVERNANCE_CASES = (
    "failing native script govPolicy",
    "alwaysSucceeds Plutus govPolicy validates",
    "alwaysFails Plutus govPolicy does not validate",
    "Updating CostModels with alwaysFails govPolicy does not validate",
    "Updating CostModels with alwaysSucceeds govPolicy but no PlutusV3 CostModels fails",
    "Updating CostModels and setting the govPolicy afterwards succeeds",
)


@pytest.mark.parametrize("case", GOVERNANCE_CASES)
def test_governance_policy_cases(case: str) -> None:
    """These enact a constitution (``enactConstitution``, ``passEpoch``) or a cost-model
    change first (UtxosSpec.hs:411-580): GOV, RATIFY and the epoch boundary through
    LEDGER, module 4.21's. The LEDGER seam raises until then.
    """
    from vibe.cardano.ledger.eras.shelley.rules.ledgers import LedgerSeam

    (seam,) = LedgerSeam.transition_rules()
    seam(None)
