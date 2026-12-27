"""The Imp ``UtxoSpec`` cases that run at Conway, transcribed (M7.4.6, VNODE-463).

Conway's Imp suite (cardano-ledger 8af7a3a9,
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp.hs:47-80) runs ``Babbage.spec``,
which runs Alonzo's, Mary's, Allegra's and Shelley's, so every earlier era's ``UTXO``
spec also runs at ``ConwayEra``, each at every Conway protocol version
(``withImpInitEachEraVersion``: 9, 10 and 11). The cases, paths under
vendor/cardano-ledger/eras/ (``.../Imp/UtxoSpec.hs``):

====  ==========================================================  ===========================
id    case                                                        here
====  ==========================================================  ===========================
S1    Shelley "ValueNotConservedUTxO" (shelley :22-48)             :func:`test_shelley_value_not_conserved`
A1    Allegra "corner cases around the current slot" (:52-54)     :func:`test_allegra_validity_interval`
A2    Allegra "cases around the current slot" (:56-59)            :func:`test_allegra_validity_interval`
M1    Mary "Mint a Token" (:50)                                   :func:`test_mary_mint_and_burn_too_much`
M2    Mary "ValueNotConservedUTxO" (burn too much, :54-77)        :func:`test_mary_mint_and_burn_too_much`
AL1   Alonzo "Wrong network ID" (:40-45)                          :func:`test_alonzo_wrong_network_id`
AL2   Alonzo "Collateral input not in UTxO" (:47-55)              :func:`test_alonzo_collateral_input_not_in_utxo`
AL3   Alonzo "Collateral input already spent" (:57-66)            :func:`test_alonzo_collateral_input_already_spent`
AL4   Alonzo "Too many execution units for tx", V1-V3 (:73-90)    :func:`test_alonzo_too_many_execution_units`
AL5   Alonzo "Insufficient collateral", V1-V3 (:92-117)           :func:`test_alonzo_insufficient_collateral`
B1    Babbage "Min-utxo value with output too large" (:41-53)     :func:`test_babbage_min_utxo_with_a_large_inline_datum`
C1    Conway "Reg/UnReg collect and refund ..." (:46-112)         :func:`test_conway_reg_unreg_collect_and_refund`
C2    Conway "DRepNotRegistered" (:113-142)                       :func:`test_conway_drep_not_registered`
C3-5  Conway "Reference scripts" (:143-185)                       ``test_fees.py::test_imp_utxo_spec_reference_scripts``
C6    Conway ``conwayOnlySpec`` "Reg/UnReg ..." (:195-261)         :func:`test_conway_reg_unreg_collect_and_refund`
U1    Shelley UnitTests "does not consume input" (see below)      :func:`test_shelley_unit_test_empty_input_set`
====  ==========================================================  ===========================

Every case submits through the Conway LEDGER rule alone, as Imp's ``trySubmitTx`` does
(``tryRunImpRule @"LEDGER"``, Shelley ImpTest.hs:1344-1369), on the real devnet mempool
state (:mod:`._imp`), and expects Haskell's failures in Haskell's order: the
interpreter prepends (small-steps Extended.hs:720, :733), so through LEDGER alone a
later rule's failures come first (UTXOW's after CERTS', C2) and the CBOR of each is
compared too. AL4 and AL5 spend Plutus scripts; they run Conway's whole UTXO rule on
the M7.4.9b phase-2 fixture's UTxO (the Plutus outputs are not in the mempool state),
UTXOW's checks being out of their verdict.

C1 and C6 end with ``passEpoch`` then ``getBalance cred0 == poolDeposit``: the pool
deposit POOLREAP refunds at the boundary. Here the boundary is Conway's EPOCH rule
(``rules.epoch.EPOCH``, run as ``..shelley._boundary.boundary`` runs it) on the
``NewEpochState`` the two transactions leave; ``passEpoch``'s reward update is not
applied, and Haskell's equality shows it adds nothing to ``cred0`` (its pool was
registered in this epoch, so it is in no stake snapshot a reward is computed from).
U1 is Shelley's unit test "Invalid Ledger - Alice's transaction does not consume input"
(eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/UnitTests.hs:407-428, listed
at :637), the only Haskell verdict on ``InputSetEmptyUTxO``: through ``applyTx`` Conway's
MEMPOOL rejects an input-less transaction first ("All inputs are spent",
Conway/Rules/Mempool.hs:117-123). Not transcribed: the Imp ``fixupTx`` (vibe builds each
transaction balanced and signed by hand, as :mod:`._imp` does). C3-C5 are transcribed by
M7.4.5 as a property of the minimum fee (``test_fees.py``). The scripts of AL4/AL5 are
UPLC always-succeed scripts of the same language (``phase2_cases.ALWAYS``): Haskell's
``alwaysSucceedsWithDatum`` is compiled by PlutusTx, and neither case evaluates a script.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

import cbor2
import pytest

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import TxId, TxIn, TxOut
from vibe.cardano.ledger.api import mempool
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, DeltaCoin
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.tx_out import tx_out_from_wire
from vibe.cardano.ledger.eras.allegra.scripts import ValidityInterval
from vibe.cardano.ledger.eras.babbage.tx_out import babbage_min_utxo_value
from vibe.cardano.ledger.eras.conway.rules import utxo as U
from vibe.cardano.ledger.eras.conway.rules.cert import GovCertFailure
from vibe.cardano.ledger.eras.conway.rules.certs import CertFailure
from vibe.cardano.ledger.eras.conway.rules.govcert import ConwayDRepNotRegistered
from vibe.cardano.ledger.eras.conway.rules.ledger import (
    ConwayCertsFailure,
    ConwayUtxowFailure,
    ConwayWithdrawalsMissingAccounts,
    enc_conway_ledger_pred_failure,
)
from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure
from vibe.cardano.ledger.eras.mary.value import MaryValue
from vibe.cardano.ledger.small_steps import STSFailures

from ._imp import FEE, FUND, Key, TxImp, cset, h28, h32

PVS = (9, 10, 11)
pv_each = pytest.mark.parametrize("pv", PVS)


# ---------------------------------------------------------------------------
# Transactions and expectations
# ---------------------------------------------------------------------------


def _in(i: TxIn) -> list[Any]:
    return [bytes(i.transaction_id), i.index]


def build(
    imp: TxImp,
    inputs: Sequence[TxIn],
    outputs: Sequence[Any],
    *,
    fee: int = FEE,
    signers: Sequence[Key] = (),
    witnesses: dict[int, Any] | None = None,
    **body: Any,
) -> bytes:
    """A transaction with exactly these inputs and outputs (wire forms), signed by the
    payment key and ``signers``; ``body`` takes other body fields by key (``k9`` mint,
    ``k13`` collateral inputs, ``k15`` network id, ``k4`` certificates).
    """
    b: dict[int, Any] = {0: cset([_in(i) for i in inputs]), 1: list(outputs), 2: fee}
    for k, v in body.items():
        n = int(k[1:])
        b[n] = cset([_in(i) for i in v]) if n == 13 else v
    body_bytes = cbor2.dumps(dict(sorted(b.items())))
    bh = h32(body_bytes)
    wits: dict[int, Any] = {0: [k.witness(bh) for k in (imp.payer, *signers)]}
    wits.update(witnesses or {})
    return (
        b"\x84"
        + body_bytes
        + cbor2.dumps(dict(sorted(wits.items())))
        + cbor2.dumps(True)
        + cbor2.dumps(None)
    )


def utxo_failure(f: Any) -> ConwayUtxowFailure:
    """``injectFailure`` of a ``ConwayUtxoPredFailure`` into LEDGER (Conway Rules/Utxow.hs:
    146-165, Rules/Ledger.hs:196-215).
    """
    return ConwayUtxowFailure(UtxoFailure(f))


def _cbor(fs: Sequence[Any]) -> list[bytes]:
    from vibe.cardano.binary.decoding import Version

    out = []
    for f in fs:
        e = Encoder(Version(9))
        enc_conway_ledger_pred_failure(e, f)
        out.append(e.result())
    return out


def ledger_accepts(imp: TxImp, cbor: bytes) -> None:
    """``submitTx_``: LEDGER accepts and the state moves on."""
    out = imp.apply_ledger(cbor)
    assert not isinstance(out, mempool.ApplyTxError), out.failures


def ledger_fails(imp: TxImp, cbor: bytes, expected: Sequence[Any]) -> None:
    """``submitFailingTx tx expected``: exactly these failures, in Haskell's order, and
    their ``ConwayLedgerPredFailure`` CBOR; the state does not move.
    """
    before = imp.state
    out = imp.apply_ledger(cbor)
    assert isinstance(out, mempool.ApplyTxError), "LEDGER accepted the transaction"
    assert _cbor(out.failures) == _cbor(expected), out.failures
    assert list(out.failures) == list(expected)
    assert imp.state is before


def fund(imp: TxImp, coin: int, key: Key | None = None) -> TxIn:
    """``sendCoinTo``: an output of ``coin`` to ``key`` (default: the payment key)."""
    return imp.add_output([(key or imp.payer).address(), coin])


# ---------------------------------------------------------------------------
# Shelley (shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/UtxoSpec.hs)
# ---------------------------------------------------------------------------


@pv_each
def test_shelley_value_not_conserved(pv: int) -> None:
    """S1, :22-48: a balanced payment whose first output then gets 3 lovelace more is
    ``ValueNotConservedUTxO (Mismatch consumed (consumed <> inject 3))``.
    """
    imp = TxImp(pv)
    tx_in = fund(imp, 2_000_000)
    root = imp.fresh_funded_tx_in()
    addr2 = imp.fresh_key().address()
    paid = 1_500_000
    change = FUND + 2_000_000 - paid - FEE
    extra = 3
    cbor = build(imp, [tx_in, root], [[addr2, paid + extra], [imp.address, change]])
    consumed = MaryValue.inject(FUND + 2_000_000)
    ledger_fails(
        imp,
        cbor,
        [
            utxo_failure(
                U.ValueNotConservedUTxO(
                    supplied=consumed, expected=consumed + MaryValue.inject(extra)
                )
            )
        ],
    )
    # Without the extra lovelace the transaction is balanced and accepted.
    ledger_accepts(imp, build(imp, [tx_in, root], [[addr2, paid], [imp.address, change]]))


# ---------------------------------------------------------------------------
# Allegra (allegra/impl/testlib/Test/Cardano/Ledger/Allegra/Imp/UtxoSpec.hs)
# ---------------------------------------------------------------------------


def _situations(x: int, d: int) -> list[tuple[int | None, int | None, bool]]:
    """``situations x d`` (:26-40): each bound below, at or above the slot, and whether the
    interval holds it (``[lo, hi)``).
    """
    los = [(None, True), (x - d, True), (x, True), (x + d, False)]
    his = [(None, True), (x - d, False), (x, False), (x + d, True)]
    return [(lo, hi, lo_ok and hi_ok) for lo, lo_ok in los for hi, hi_ok in his]


@pv_each
@pytest.mark.parametrize("d", [1, 2, 37, 1350], ids=lambda d: f"d{d}")
def test_allegra_validity_interval(pv: int, d: int) -> None:
    """A1 (``test currentSlot 1``, :52-54) and A2 (``d <- choose (2, currentSlot)``,
    :56-59; here fixed values, the boundary ``currentSlot`` among them): each of the 16
    intervals is accepted exactly when it holds the slot, else
    ``OutsideValidityIntervalUTxO validityInterval currentSlot``.
    """
    imp = TxImp(pv)
    slot = imp.env.ledger_slot_no
    for lo, hi, ok in _situations(slot, d):
        fields: dict[str, Any] = {}
        if hi is not None:
            fields["k3"] = hi
        if lo is not None:
            fields["k8"] = lo
        cbor = imp.tx(**fields)
        if ok:
            ledger_accepts(imp, cbor)
        else:
            vi = ValidityInterval(lo, hi)
            ledger_fails(imp, cbor, [utxo_failure(U.OutsideValidityIntervalUTxO(vi, slot))])


# ---------------------------------------------------------------------------
# Mary (mary/impl/testlib/Test/Cardano/Ledger/Mary/Imp/UtxoSpec.hs)
# ---------------------------------------------------------------------------


def _require_signature(k: Key) -> tuple[list[Any], bytes]:
    """``RequireSignature keyHash`` (conway.cddl ``script_pubkey = (0, addr_keyhash)``) and
    its policy id: Blake2b-224 of the native-script tag 0 and the script's bytes.
    """
    script = [0, k.key_hash]
    return script, h28(b"\x00" + cbor2.dumps(script))


@pv_each
@pytest.mark.parametrize("too_much", [1, 7_000])
def test_mary_mint_and_burn_too_much(pv: int, too_much: int) -> None:
    """M1 ("Mint a Token", :26-50): a ``RequireSignature`` policy mints ``amount`` of
    ``testAsset`` to an output. M2 (:54-77): spending that output and burning ``amount +
    tooMuch`` is ``ValueNotConservedUTxO (Mismatch (root <> MaryValue c minted) (root <>
    MaryValue c (amount + tooMuch)))``: the burned quantity is produced.
    """
    imp = TxImp(pv)
    signer = imp.fresh_key()
    script, policy = _require_signature(signer)
    amount, c = 1_000, 2_000_000
    name = b"testAsset"
    root = imp.fresh_funded_tx_in()
    mint_cbor = build(
        imp,
        [root],
        [[imp.address, [c, {policy: {name: amount}}]], [imp.address, FUND - c - FEE]],
        signers=[signer],
        witnesses={1: [script]},
        k9={policy: {name: amount}},
    )
    ledger_accepts(imp, mint_cbor)  # M1
    minted = TxIn(TxId(TxImp.tx_id(mint_cbor)), 0)
    assert imp.utxo_has(minted)
    root2 = imp.fresh_funded_tx_in()
    burn = {policy: {name: -(amount + too_much)}}
    cbor = build(
        imp,
        [minted, root2],
        [[imp.address, FUND + c - FEE]],
        signers=[signer],
        witnesses={1: [script]},
        k9=burn,
    )
    consumed = MaryValue(FUND + c, {policy: {name: amount}})
    produced = MaryValue(FUND + c, {policy: {name: amount + too_much}})
    ledger_fails(imp, cbor, [utxo_failure(U.ValueNotConservedUTxO(consumed, produced))])


# ---------------------------------------------------------------------------
# Alonzo (alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Imp/UtxoSpec.hs)
# ---------------------------------------------------------------------------


@pv_each
def test_alonzo_wrong_network_id(pv: int) -> None:
    """AL1, :40-45: a body network id of ``Mainnet`` on the testnet is
    ``WrongNetworkInTxBody (Mismatch Mainnet Testnet)``; ``Testnet`` is accepted.
    """
    imp = TxImp(pv)
    ledger_fails(
        imp,
        imp.tx(k15=1),
        [utxo_failure(U.WrongNetworkInTxBody(supplied=Network.MAINNET, expected=Network.TESTNET))],
    )
    ledger_accepts(imp, imp.tx(k15=0))


@pv_each
def test_alonzo_collateral_input_not_in_utxo(pv: int) -> None:
    """AL2, :47-55: a collateral input of a transaction never submitted is a bad input."""
    imp = TxImp(pv)
    bogus = TxIn(TxId(h32(b"never submitted")), 0)
    ledger_fails(
        imp, _with_collateral(imp, [bogus]), [utxo_failure(U.BadInputsUTxO(frozenset({bogus})))]
    )


def _with_collateral(imp: TxImp, collateral: Sequence[TxIn]) -> bytes:
    root = imp.fresh_funded_tx_in()
    return build(imp, [root], [[imp.address, FUND - FEE]], k13=list(collateral))


@pv_each
def test_alonzo_collateral_input_already_spent(pv: int) -> None:
    """AL3, :57-66: an input spent by an accepted transaction, then named as collateral,
    is a bad input.
    """
    imp = TxImp(pv)
    spent = fund(imp, 10_000_000)
    ledger_accepts(imp, imp.tx(inputs=[spent], spent=10_000_000))
    ledger_fails(
        imp, _with_collateral(imp, [spent]), [utxo_failure(U.BadInputsUTxO(frozenset({spent})))]
    )


# AL4 and AL5 spend a Plutus script output: the phase-2 fixture's UTxO (M7.4.9b), run
# through Conway's whole UTXO rule.

LANGS = (Language.PlutusV1, Language.PlutusV2, Language.PlutusV3)


def _plutus_spend(
    lang: Language, ex_units: tuple[int, int], collateral: TxIn, fee: int
) -> tuple[Any, bytes]:
    """``produceScript (hashPlutusScript (alwaysSucceedsWithDatum slang))`` spent with one
    spending redeemer (``mkSpendingPurpose (AsIx 0)``), the collateral and the fee given.
    """
    from .....plutus.ledger import phase2_cases as P
    from .....plutus.ledger import phase2_fixture as F

    script = P.ALWAYS[lang]
    locked, key_in = F.tx_in(300), P.KEY_IN
    outputs = dict(P.outputs())
    outputs[locked] = F.tx_out(script.address, 20 * F.ADA, datum_hash=F.hash_data(P.DATUM))
    outputs[_SMALL_COLL] = F.tx_out(F.KEY.address, 1 * F.ADA)
    outputs[_BIG_COLL] = F.tx_out(F.KEY.address, 100 * F.ADA)
    snap = F.offline_snapshot(outputs)
    order = sorted([key_in, locked], key=lambda t: (bytes(t.transaction_id), int(t.index)))
    total = snap.state_utxo.un_utxo[key_in].coin() + snap.state_utxo.un_utxo[locked].coin()
    spec = F.TxSpec(
        inputs=[key_in, locked],
        outputs=[F.tx_out(F.KEY.address, total - fee)],
        fee=fee,
        collateral=[collateral],
        scripts=[script],
        datums=[P.DATUM],
        redeemers=[F.Redeemer(P.SPEND, order.index(locked), P.UNIT, ex_units)],
    )
    return snap, F.build_tx(spec, snap.pparams)


def _utxo(snap: Any, tx_bytes: bytes) -> Any:
    """Conway's UTXO on the devnet mempool state with the fixture's UTxO (as
    ``test_conway_utxos_spec_imp.utxo``).
    """
    from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
    from vibe.cardano.ledger.eras.shelley.rules.utxo import UtxoEnv
    from vibe.cardano.ledger.small_steps import (
        GLOBAL_ASSERTION_POLICY,
        TRC,
        ApplySTSOpts,
        EventPolicy,
        ValidateAll,
        apply_sts_opts_either,
    )

    from .....plutus.ledger import phase2_fixture as F

    imp = TxImp(10)
    g = imp.globals
    tx = F.conway_tx(tx_bytes)
    ann = mk_alonzo_st_ann_tx(g.epoch_info, g.system_start, snap.pparams, snap.state_utxo, {}, tx)
    state = dataclasses.replace(imp.state.ls_utxo_state, utxos_utxo=snap.state_utxo)
    env = UtxoEnv(imp.env.ledger_slot_no, snap.pparams, imp.cert_state)
    opts = ApplySTSOpts(GLOBAL_ASSERTION_POLICY, ValidateAll(), EventPolicy.EVENT_POLICY_RETURN)
    return apply_sts_opts_either(U.UTXO, opts, TRC(env, state, ann), g)


def _utxo_cbor(fs: Sequence[Any]) -> list[bytes]:
    from vibe.cardano.binary.decoding import Version

    out = []
    for f in fs:
        e = Encoder(Version(9))
        U.enc_conway_utxo_pred_failure(e, f)
        out.append(e.result())
    return out


#: A 1-ada key output: ``sendCoinTo collateralAddr mempty`` (AL5, the minimum coin).
_SMALL_COLL = TxIn(TxId(h32(b"m7.4.6 imp: small collateral")), 0)
#: Collateral that covers 150% of AL4's fee (the fee of ``maxTxExUnits`` is about 9 ada).
_BIG_COLL = TxIn(TxId(h32(b"m7.4.6 imp: large collateral")), 0)


@pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
def test_alonzo_too_many_execution_units(lang: Language) -> None:
    """AL4, :73-90: a redeemer with ``maxTxExUnits <> ExUnits 1 1`` is
    ``ExUnitsTooBigUTxO (Mismatch (OrdExUnits txExUnits) (OrdExUnits maxExUnits))``; the
    fee and collateral cover it (Imp's ``fixupFees``), so it is the only failure.
    """
    from .....plutus.ledger import phase2_cases as P

    pp = P.F.original_pparams()
    limit = pp.cpp_max_tx_ex_units.un_ord_ex_units
    over = (limit.mem + 1, limit.steps + 1)
    snap, cbor = _plutus_spend(lang, over, _BIG_COLL, 12 * P.F.ADA)
    got = _utxo(snap, cbor)
    assert isinstance(got, STSFailures), "UTXO accepted the transaction"
    want = [U.ExUnitsTooBigUTxO(OrdExUnits(ExUnits(*over)), OrdExUnits(limit))]
    assert list(got.failures) == want
    assert _utxo_cbor(got.failures) == _utxo_cbor(want)


@pytest.mark.parametrize("lang", LANGS, ids=lambda x: x.name)
def test_alonzo_insufficient_collateral(lang: Language) -> None:
    """AL5, :92-117: collateral of the minimum coin against a fee whose
    ``collateralPercentage`` is more is ``InsufficientCollateral (toDeltaCoin collateral)
    (Coin (ceiling (fee * percentage % 100)))``. (Haskell blows the fee up with 12 KiB of
    metadata; here the fee is set, which is the same check.)
    """
    from .....plutus.ledger import phase2_cases as P

    fee = 2 * P.F.ADA + 1  # odd: the ceiling rounds
    snap, cbor = _plutus_spend(lang, P.EX, _SMALL_COLL, fee)
    pct = snap.pparams.cpp_collateral_percentage
    got = _utxo(snap, cbor)
    assert isinstance(got, STSFailures), "UTXO accepted the transaction"
    required = Coin(-(-fee * pct // 100))
    want = [U.InsufficientCollateral(DeltaCoin(1 * P.F.ADA), required)]
    assert list(got.failures) == want
    assert _utxo_cbor(got.failures) == _utxo_cbor(want)
    assert required.un_coin == (fee * pct + 99) // 100 and (fee * pct) % 100 != 0


# ---------------------------------------------------------------------------
# Babbage (babbage/impl/testlib/Test/Cardano/Ledger/Babbage/Imp/UtxoSpec.hs)
# ---------------------------------------------------------------------------


def _plutus_bytes(b: bytes) -> bytes:
    """``encodeData (B b)``: past 64 bytes an indefinite byte string of 64-byte chunks
    (plutus-core ``PlutusCore.Data`` ``encodeBs``).
    """
    if len(b) <= 64:
        return cbor2.dumps(b)
    return b"\x5f" + b"".join(cbor2.dumps(b[i : i + 64]) for i in range(0, len(b), 64)) + b"\xff"


@pv_each
def test_babbage_min_utxo_with_a_large_inline_datum(pv: int) -> None:
    """B1, :41-53: 5 ada with an inline datum of 1500 zero bytes is below the output's
    minimum: ``BabbageOutputTooSmallUTxO [(txOut, getMinCoinTxOut pp txOut)]``, the
    minimum ``(160 + size) * coinsPerUTxOByte`` of the serialised output
    (Babbage/TxOut.hs:678-701).
    """
    imp = TxImp(pv)
    addr = imp.fresh_key().address()
    datum = cbor2.CBORTag(24, _plutus_bytes(b"\x00" * 1500))
    out = {0: addr, 1: 5_000_000, 2: [1, datum]}
    root = imp.fresh_funded_tx_in()
    cbor = build(imp, [root], [out, [imp.address, FUND - 5_000_000 - FEE]])
    size = len(cbor2.dumps(out))
    per_byte = imp.pparams.cpp_coins_per_u_tx_o_byte.un_coin_per_byte.un_compact_coin
    min_coin = Coin((160 + size) * per_byte)
    assert babbage_min_utxo_value(imp.pparams, size) == min_coin
    assert min_coin.un_coin > 5_000_000
    tx_out = tx_out_from_wire(TxOut.from_cbor(cbor2.dumps(out)))
    ledger_fails(imp, cbor, [utxo_failure(U.BabbageOutputTooSmallUTxO(((tx_out, min_coin),)))])


# ---------------------------------------------------------------------------
# Conway (conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/UtxoSpec.hs)
# ---------------------------------------------------------------------------

KEY_DEPOSIT = 400_000  # the devnet's ppKeyDeposit
POOL_DEPOSIT = 500_000_000  # the devnet's ppPoolDeposit is 0: set so that it is seen
DREP_DEPOSIT = 1_000_000  # ppDRepDeposit


def _stake_cred(k: Key) -> list[Any]:
    return [0, k.key_hash]


def _pool_reg(imp: TxImp, operator: Key, reward: Key) -> list[Any]:
    """``RegPoolTxCert (freshPoolParams poolId (AccountAddress Testnet cred0))``: no owners,
    no relays, no metadata (conway.cddl ``pool_registration``).
    """
    vrf = h32(b"m7.4.6 vrf " + operator.key_hash)
    cost = imp.pparams.cpp_min_pool_cost.un_compact_coin
    margin = cbor2.CBORTag(30, [0, 1])
    return [
        3,
        operator.key_hash,
        vrf,
        0,
        cost,
        margin,
        reward.reward_address(),
        cset([]),
        [],
        None,
    ]


@pytest.mark.parametrize("pv", PVS)
@pytest.mark.parametrize("legacy", [False, True], ids=["spec", "conwayOnlySpec"])
def test_conway_reg_unreg_collect_and_refund(pv: int, legacy: bool) -> None:
    """C1 (:46-112) and C6 (``conwayOnlySpec``, :195-261, the legacy ``RegTxCert`` and
    ``UnRegTxCert`` certificates): one transaction registers a pool, a DRep and five
    accounts and unregisters two of them; the UTxO pays the fee and the deposits of what
    is still registered. The deposit parameters then change; a second transaction
    retires the pool and unregisters the DRep and two accounts, refunded what was paid
    (not the new parameters). The fee pot is the two fees. ``passEpoch``: the pool is
    reaped and its deposit (the one it paid, not the new ``ppPoolDeposit``) goes to
    ``cred0``'s account, the pool's reward account.
    """
    imp = TxImp(pv)
    imp.set_pparams(cpp_pool_deposit=CompactCoin(POOL_DEPOSIT))
    pp = imp.pparams
    assert pp.cpp_key_deposit.un_compact_coin == KEY_DEPOSIT
    assert pp.cpp_pool_deposit.un_compact_coin == POOL_DEPOSIT
    assert pp.cpp_d_rep_deposit.un_compact_coin == DREP_DEPOSIT
    creds = [imp.fresh_key() for _ in range(5)]
    operator, drep = imp.fresh_key(), imp.fresh_key()
    fees0 = imp.state.ls_utxo_state.utxos_fees.un_coin
    c = [_stake_cred(k) for k in creds]
    delegatee = [operator.key_hash, [0, drep.key_hash]]  # DelegStakeVote poolId (DRepCredential)
    if legacy:
        regs = [[0, c[1]], [7, c[2], KEY_DEPOSIT], [7, c[3], KEY_DEPOSIT], [1, c[2]]]
        regs += [[8, c[1], KEY_DEPOSIT], [7, c[4], KEY_DEPOSIT]]
    else:
        regs = [[7, c[i], KEY_DEPOSIT] for i in (1, 2, 3)]
        regs += [[8, c[1], KEY_DEPOSIT], [8, c[2], KEY_DEPOSIT], [7, c[4], KEY_DEPOSIT]]
    certs = [
        _pool_reg(imp, operator, creds[0]),
        [16, [0, drep.key_hash], DREP_DEPOSIT, None],
        [13, c[0], *delegatee, KEY_DEPOSIT],
        *regs,
    ]
    deposits = POOL_DEPOSIT + DREP_DEPOSIT + 5 * KEY_DEPOSIT
    refunds = 2 * KEY_DEPOSIT
    root = imp.fresh_funded_tx_in()
    utxo_start = _utxo_sum(imp)
    ledger_accepts(
        imp,
        imp.tx(
            inputs=[root],
            k4=certs,
            signers=[operator, drep, *creds],
            deposits=deposits,
            refunds=refunds,
        ),
    )
    # sumUTxO utxoStart <-> sumUTxO utxoAfterRegister == fee <+> 3 deposits <+> pool <+> DRep
    assert utxo_start - _utxo_sum(imp) == FEE + 3 * KEY_DEPOSIT + POOL_DEPOSIT + DREP_DEPOSIT
    imp.set_pparams(
        cpp_key_deposit=CompactCoin(1),
        cpp_pool_deposit=CompactCoin(2),
        cpp_d_rep_deposit=CompactCoin(3),
    )
    unregs = (
        [[1, c[3]], [8, c[4], KEY_DEPOSIT]] if legacy else [[8, c[i], KEY_DEPOSIT] for i in (3, 4)]
    )
    retire = [4, operator.key_hash, imp.epoch + 1]
    ledger_accepts(
        imp,
        imp.tx(
            k4=[retire, [17, [0, drep.key_hash], DREP_DEPOSIT], *unregs],
            signers=[operator, drep, creds[3], creds[4]],
            refunds=DREP_DEPOSIT + 2 * KEY_DEPOSIT,
        ),
    )
    assert imp.state.ls_utxo_state.utxos_fees.un_coin - fees0 == 2 * FEE
    # Only the pool's deposit and cred0's are still held.
    assert utxo_start + FUND - _utxo_sum(imp) == 2 * FEE + POOL_DEPOSIT + KEY_DEPOSIT
    # passEpoch; getBalance cred0 `shouldReturn` stakePoolDeposit (:111-112, :260-261)
    cred0 = creds[0].credential()
    assert _accounts(imp.state)[cred0].balance.un_compact_coin == 0
    nes = _pass_epoch(imp)
    assert operator.key_hash not in nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools
    assert _accounts(nes.nes_es.es_l_state)[cred0].balance.un_compact_coin == POOL_DEPOSIT


def _accounts(ls: Any) -> Any:
    return ls.ls_cert_state.dstate.ds_accounts.accounts_map


def _pass_epoch(imp: TxImp) -> Any:
    """``passEpoch`` from the harness's ledger state: its ``NewEpochState`` (the devnet
    mempool state's, ``esLState`` the harness's) through Conway's EPOCH into the next
    epoch (``..shelley._boundary.boundary``: EPOCH and NEWEPOCH's ``nesPd``).
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    from ...shelley._boundary import boundary
    from .._apply_tx_rows import META

    nes = decode_new_epoch_state(bytes.fromhex(META["mempool_start"]["nes_cbor"]))
    assert nes.nes_el == imp.epoch
    es = dataclasses.replace(nes.nes_es, es_l_state=imp.state)
    out, _ = boundary(dataclasses.replace(nes, nes_es=es))
    assert out.nes_el == imp.epoch + 1
    return out


def _utxo_sum(imp: TxImp) -> int:
    """``coin (sumUTxO utxo)`` of the ledger state."""
    return sum(o.coin() for o in imp.state.ls_utxo_state.utxos_utxo.un_utxo.values())


@pv_each
def test_conway_drep_not_registered(pv: int) -> None:
    """C2, :113-142: a balanced payment to which ``UnRegDRepTxCert dRepCred dRepDeposit``
    of an unregistered DRep is added (witnessed, ``updateAddrTxWits``) fails twice: the
    refund the certificate claims unbalances it, and GOVCERT finds no DRep. UTXOW runs
    after CERTS, so through LEDGER its failure comes first.
    """
    imp = TxImp(pv)
    drep = imp.fresh_key()
    deposit = DREP_DEPOSIT + 1  # ``(<> Coin 1) <$> arbitrary``: positive
    tx_in = fund(imp, 2_000_000)
    addr2 = imp.fresh_key().address()
    cbor = build(
        imp,
        [tx_in],
        [[addr2, 2_000_000 - FEE]],
        signers=[drep],
        k4=[[17, [0, drep.key_hash], deposit]],
    )
    ledger_fails(
        imp,
        cbor,
        [
            utxo_failure(
                U.ValueNotConservedUTxO(
                    MaryValue.inject(2_000_000 + deposit), MaryValue.inject(2_000_000)
                )
            ),
            ConwayCertsFailure(
                CertFailure(GovCertFailure(ConwayDRepNotRegistered(drep.credential())))
            ),
        ],
    )


# ---------------------------------------------------------------------------
# CertsSpec "Withdrawing with the wrong network" (the UTXO half, held by M7.4.11)
# ---------------------------------------------------------------------------


@pv_each
def test_certs_spec_withdrawing_with_the_wrong_network(pv: int) -> None:
    """Conway Imp/CertsSpec.hs:91-105: a registered, DRep-delegated credential's account on
    ``Mainnet`` is ``[WrongNetworkWithdrawal Testnet {account}, ConwayWithdrawalsMissingAccounts
    {account: 0}]``: UTXO's failure first, LEDGER's after it (``submitFailingTx``, the
    LEDGER rule alone). M7.4.11's ``test_govcert_spec_imp.py`` holds the LEDGER half.
    """
    from vibe.cardano.ledger.core.address import AccountAddress, decode_account_address

    from .test_ledger import ALWAYS_ABSTAIN, delegate_to_drep, register_stake_credential

    imp = TxImp(pv)
    k = imp.fresh_key()
    register_stake_credential(imp, k)
    delegate_to_drep(imp, k, ALWAYS_ABSTAIN)
    wrong_bytes = b"\xe1" + k.key_hash
    wrong = decode_account_address(wrong_bytes)
    assert isinstance(wrong, AccountAddress) and wrong.network_id == Network.MAINNET
    ledger_fails(
        imp,
        imp.tx(k5={wrong_bytes: 0}, signers=[k]),
        [
            utxo_failure(U.WrongNetworkWithdrawal(Network.TESTNET, frozenset({wrong}))),
            ConwayWithdrawalsMissingAccounts({wrong: 0}),
        ],
    )


# ---------------------------------------------------------------------------
# Shelley UnitTests "does not consume input" (InputSetEmptyUTxO)
# ---------------------------------------------------------------------------


@pv_each
def test_shelley_unit_test_empty_input_set(pv: int) -> None:
    """U1, Shelley UnitTests.hs:407-428 (``testEmptyInputSet``): a transaction with no
    inputs, one output to Alice, a withdrawal of Alice's whole reward balance and the
    fee, witnessed by her stake key, balances, and LEDGER fails with ``[UtxowFailure
    (UtxoFailure InputSetEmptyUTxO)]`` alone.

    At Conway the amounts are lifted over the minimum UTxO and fee (the unit test's 1000
    lovelace output and fee are Shelley's ``ppMinUTxOValue 100``), the TTL is left out
    (Shelley's ``ttl >= slot`` at slot 0; Allegra's ``invalidHereafter`` is exclusive),
    and the account is vote-delegated (from PV 10 a withdrawal needs it, Conway
    Rules/Ledger.hs ``validateWithdrawalsDelegated``). Through ``applyTx`` the MEMPOOL
    rule's "All inputs are spent" comes first (Conway/Rules/Mempool.hs:117-123).
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayMempoolFailure
    from vibe.cardano.ledger.eras.conway.rules.mempool import ALL_INPUTS_SPENT

    from .test_ledger import ALWAYS_ABSTAIN, delegate_to_drep, register_stake_credential

    imp = TxImp(pv)
    alice = imp.fresh_key()
    register_stake_credential(imp, alice)
    delegate_to_drep(imp, alice, ALWAYS_ABSTAIN)
    reward = 5_000_000
    imp.set_balance(alice.credential(), reward)
    cbor = imp.tx(inputs=[], spent=0, k5={alice.reward_address(): reward}, signers=[alice])
    body = cbor2.loads(cbor)[0]
    assert not body[0] and body[1] == [[imp.address, reward - FEE]]
    ledger_fails(imp, cbor, [utxo_failure(U.InputSetEmptyUTxO())])
    out = imp.try_submit(cbor)
    assert isinstance(out, mempool.ApplyTxError)
    assert list(out.failures) == [ConwayMempoolFailure(ALL_INPUTS_SPENT)]
