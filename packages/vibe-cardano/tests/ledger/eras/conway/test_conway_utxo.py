"""M7.4.6: ``ConwayUtxoPredFailure`` encodes as Haskell's, and the ported UTXO validators agree.

Evidence:

* the 75 frozen apply_tx rejections whose only failure is one of the constructors built
  here (20 expired and 20 not-yet-valid ``OutsideValidityIntervalUTxO``, 10 ``MaxTxSizeUTxO``,
  25 ``FeeTooSmallUTxO``): vibe's validator, run on values read from the transaction,
  produces the failure, and its CBOR inside the N2C envelope is the frozen ``err_cbor``
  byte for byte. Every accepted transaction passes the same validators;
* hand-checked encodings of the other constructors from the ``Sum``/``ToGroup`` coders
  (cardano-ledger 8af7a3a9 Conway/Rules/Utxo.hs:322-348) and the validators' rules,
  transcribed from the Shelley, Allegra, Alonzo and Babbage ``Rules/Utxo.hs``.
"""

from __future__ import annotations

import pytest

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder, serialize
from vibe.cardano.ledger.core.base_types import Network, ProtVer
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits
from vibe.cardano.ledger.core.tx_in import TxId, TxIn
from vibe.cardano.ledger.eras.allegra.scripts import ValidityInterval
from vibe.cardano.ledger.eras.alonzo.tx import size_alonzo_tx
from vibe.cardano.ledger.eras.conway.rules import utxo as U
from vibe.cardano.ledger.eras.conway.tx_fee import get_conway_min_fee_tx

from ._apply_tx_rows import (
    CONWAY,
    CONWAY_INDEX,
    META,
    ROWS,
    decode,
    list_items,
    map_items,
    snapshot_pparams,
    tx_parts,
)

PP = snapshot_pparams()
SLOT = META["mempool_start"]["slot"]  # the mempool's ticked slot, S + 1
JUDGED = [r for r in ROWS if r["accepted"] or r["stage"] != "decode"]


def _envelope(item: bytes) -> bytes:
    """``[[6, [[1, [0, utxo_failure]]]]]``: HFC, ApplyTxError, ConwayUtxowFailure, UtxoFailure."""
    e = Encoder(CONWAY)
    e.encode_list_len(1)
    e.encode_list_len(2)
    e.encode_word8(CONWAY_INDEX)
    e.encode_list_len(1)
    e.encode_list_len(2)
    e.encode_word(1)
    e.encode_list_len(2)
    e.encode_word(0)
    e.encode_pre_encoded(item)
    return e.result()


def _word(raw: bytes) -> int:
    return decode(raw, lambda d: d.decode_word64())


def _vi(body: dict[int, bytes]) -> ValidityInterval:
    """``vldtTxBodyL``: key 8 (validity start) and key 3 (TTL) (Conway/TxBody.hs)."""
    return ValidityInterval(
        _word(body[8]) if 8 in body else None, _word(body[3]) if 3 in body else None
    )


def _checks(r: dict) -> list:
    """The validators built so far, on the row's transaction, in ``babbageUtxoValidation`` order."""
    p = tx_parts(r["cbor"])
    body = map_items(p.body)
    inputs = list_items(body[0])
    size = size_alonzo_tx(p.body, p.wits, p.aux_data)
    fee = Coin(_word(body[2]))
    net = None if 15 not in body else Network(_word(body[15]))
    return [
        *U.validate_outside_validity_interval_utxo(SLOT, _vi(body)),
        *U.validate_input_set_empty_utxo(inputs),
        *U.validate_fee_too_small_utxo(get_conway_min_fee_tx(PP, size, ExUnits(0, 0), 0), fee),
        *U.validate_wrong_network_in_tx_body(Network.TESTNET, net),
        *U.validate_max_tx_size_utxo(PP, size),
        *U.validate_ex_units_too_big_utxo(PP, ExUnits(0, 0)),
        *U.validate_too_many_collateral_inputs(PP, []),
    ]


@pytest.mark.parametrize("kind", ["expired", "not_yet_valid", "too_big", "fee_too_small"])
def test_failure_cbor_equals_the_frozen_err_cbor(kind: str) -> None:
    rows = [r for r in JUDGED if r["kind"] == kind]
    assert (
        len(rows) == {"expired": 20, "not_yet_valid": 20, "too_big": 10, "fee_too_small": 25}[kind]
    )
    for r in rows:
        (f,) = _checks(r)
        assert _envelope(serialize(CONWAY, f)) == bytes.fromhex(r["err_cbor"]), r["n"]


def test_accepted_transactions_pass_every_built_validator() -> None:
    accepted = [r for r in JUDGED if r["accepted"]]
    assert len(accepted) == 218
    for r in accepted:
        assert _checks(r) == [], r["n"]


def test_other_rejections_raise_none_of_the_built_failures() -> None:
    """Rejections for reasons outside these validators (witnesses, value, network, outputs)."""
    for r in JUDGED:
        if not r["accepted"] and r["kind"] not in (
            "expired",
            "not_yet_valid",
            "too_big",
            "fee_too_small",
        ):
            assert _checks(r) == [], r["n"]


# ---------------------------------------------------------------------------
# Encodings (Utxo.hs:322-348)
# ---------------------------------------------------------------------------

TXIN_A = TxIn(TxId(b"\xaa" * 32), 1)  # type: ignore[arg-type]
TXIN_B = TxIn(TxId(b"\x11" * 32), 300)  # type: ignore[arg-type]
_TXIN_A = "825820" + "aa" * 32 + "01"
_TXIN_B = "825820" + "11" * 32 + "19012c"


@pytest.mark.parametrize(
    ("failure", "hex_"),
    [
        (U.BadInputsUTxO(frozenset({TXIN_A, TXIN_B})), "8201d9010282" + _TXIN_B + _TXIN_A),
        (U.OutsideValidityIntervalUTxO(ValidityInterval(5, None), 9), "830282810580" + "09"),
        (U.MaxTxSizeUTxO(20048, 16384), "8303194e50194000"),
        (U.InputSetEmptyUTxO(), "8104"),
        (U.FeeTooSmallUTxO(supplied=Coin(0), expected=Coin(192)), "830518c000"),
        (U.InsufficientCollateral(DeltaCoin(-5), Coin(300)), "830c2419012c"),
        (
            U.ExUnitsTooBigUTxO(OrdExUnits(ExUnits(9, 8)), OrdExUnits(ExUnits(2, 1))),
            "830e820201820908",
        ),
        (U.WrongNetworkInTxBody(Network.MAINNET, Network.TESTNET), "83100001"),
        (U.OutsideForecast(1234), "82111904d2"),
        (U.TooManyCollateralInputs(7, 5), "83120507"),
        (U.NoCollateralInputs(), "8113"),
        (U.IncorrectTotalCollateralField(DeltaCoin(10), Coin(11)), "83140a0b"),
        (U.BabbageNonDisjointRefInputs((TXIN_A, TXIN_B)), "821682" + _TXIN_A + _TXIN_B),
    ],
)
def test_encoding(failure: object, hex_: str) -> None:
    """``Sum C tag !> …``; the four ``swapMismatch`` constructors write expected first."""
    assert serialize(CONWAY, failure).hex() == hex_


def test_tags_are_the_constructor_order() -> None:
    """``ConwayUtxoPredFailure``'s constructors are tags 0-22 in declaration order (Utxo.hs:77-140)."""
    classes = U.ConwayUtxoPredFailure.__args__  # type: ignore[attr-defined]
    assert [c.TAG for c in classes] == list(range(23))


def test_utxos_failure_wraps_the_inner_encoding() -> None:
    class Inner:
        def enc_cbor(self, e: Encoder) -> None:
            e.encode_word(7)

    assert serialize(CONWAY, U.UtxosFailure(Inner())).hex() == "820007"


@pytest.mark.parametrize(
    "failure",
    [
        U.ValueNotConservedUTxO(None, None),
        U.WrongNetwork(Network.TESTNET, frozenset()),
        U.WrongNetworkWithdrawal(Network.TESTNET, frozenset()),
        U.OutputTooSmallUTxO(()),
        U.OutputBootAddrAttrsTooBig(()),
        U.OutputTooBigUTxO(()),
        U.ScriptsNotPaidUTxO({}),
        U.CollateralContainsNonADA(None),
        U.BabbageOutputTooSmallUTxO(()),
    ],
)
def test_blocked_encodings_name_their_owner(failure: object) -> None:
    with pytest.raises(NotImplementedError, match="waits on"):
        serialize(CONWAY, failure)


def test_set_encoding_is_untagged_before_version_9() -> None:
    """``encodeSet``: tag 258 from version 9 only (cardano-ledger-binary Encoder.hs:503-514)."""
    assert serialize(Version(8), U.BadInputsUTxO(frozenset({TXIN_A}))).hex() == "820181" + _TXIN_A


# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("major", "checked"), [(9, True), (10, True), (11, False), (12, False)])
def test_disjoint_ref_inputs_only_at_pv_9_and_10(major: int, checked: bool) -> None:
    """``eraProtVerHigh @BabbageEra < pvMajor < 11`` (Babbage/Rules/Utxo.hs:222-227)."""
    from dataclasses import replace

    pp = replace(PP, cpp_protocol_version=ProtVer(major, 0))
    got = U.disjoint_ref_inputs(pp, [TXIN_A, TXIN_B], [TXIN_B, TXIN_A])
    assert got == ([U.BabbageNonDisjointRefInputs((TXIN_B, TXIN_A))] if checked else [])
    assert U.disjoint_ref_inputs(pp, [TXIN_A], [TXIN_B]) == []


@pytest.mark.parametrize(
    ("slot", "vi", "fails"),
    [
        (1350, ValidityInterval(None, 1350), True),  # invalidHereafter is exclusive
        (1350, ValidityInterval(None, 1351), False),
        (1350, ValidityInterval(1351, None), True),
        (1350, ValidityInterval(1350, None), False),
        (0, ValidityInterval(None, None), False),
    ],
)
def test_validity_interval(slot: int, vi: ValidityInterval, fails: bool) -> None:
    got = U.validate_outside_validity_interval_utxo(slot, vi)
    assert got == ([U.OutsideValidityIntervalUTxO(vi, slot)] if fails else [])


def test_bad_inputs_are_those_missing_from_the_utxo() -> None:
    utxo = {TXIN_A: object()}
    assert U.validate_bad_inputs_utxo(utxo, [TXIN_A]) == []
    assert U.validate_bad_inputs_utxo(utxo, [TXIN_A, TXIN_B]) == [
        U.BadInputsUTxO(frozenset({TXIN_B}))
    ]


def test_input_set_empty() -> None:
    assert U.validate_input_set_empty_utxo([]) == [U.InputSetEmptyUTxO()]
    assert U.validate_input_set_empty_utxo([TXIN_A]) == []


def test_max_tx_size_is_inclusive() -> None:
    assert U.validate_max_tx_size_utxo(PP, PP.cpp_max_tx_size) == []
    assert U.validate_max_tx_size_utxo(PP, PP.cpp_max_tx_size + 1) == [
        U.MaxTxSizeUTxO(PP.cpp_max_tx_size + 1, PP.cpp_max_tx_size)
    ]


def test_ex_units_are_compared_pointwise() -> None:
    """``pointWiseExUnits (<=)``: both memory and steps must fit (Alonzo/Rules/Utxo.hs:469-470)."""
    lim = PP.cpp_max_tx_ex_units.un_ord_ex_units
    assert U.validate_ex_units_too_big_utxo(PP, lim) == []
    for over in (ExUnits(lim.mem + 1, 0), ExUnits(0, lim.steps + 1)):
        assert U.validate_ex_units_too_big_utxo(PP, over) == [
            U.ExUnitsTooBigUTxO(OrdExUnits(over), OrdExUnits(lim))
        ]


def test_too_many_collateral_inputs() -> None:
    limit = PP.cpp_max_collateral_inputs
    ins = [TxIn(TxId(bytes([i]) * 32), 0) for i in range(limit + 1)]  # type: ignore[arg-type]
    assert U.validate_too_many_collateral_inputs(PP, ins[:limit]) == []
    assert U.validate_too_many_collateral_inputs(PP, ins) == [
        U.TooManyCollateralInputs(limit + 1, limit)
    ]


def test_the_collateral_count_is_a_word16() -> None:
    """``numColl = fromIntegral (Set.size collateralInputs) :: Word16``
    (Alonzo/Rules/Utxo.hs:481-492): the count wraps modulo 2^16 before the compare.
    """
    limit = PP.cpp_max_collateral_inputs
    ins = [TxIn(TxId(i.to_bytes(32, "big")), 0) for i in range(2**16 + limit + 1)]  # type: ignore[arg-type]
    assert U.validate_too_many_collateral_inputs(PP, ins[: 2**16]) == []
    assert U.validate_too_many_collateral_inputs(PP, ins) == [
        U.TooManyCollateralInputs(limit + 1, limit)
    ]


def test_wrong_network_in_tx_body() -> None:
    assert U.validate_wrong_network_in_tx_body(Network.TESTNET, None) == []
    assert U.validate_wrong_network_in_tx_body(Network.TESTNET, Network.TESTNET) == []
    assert U.validate_wrong_network_in_tx_body(Network.TESTNET, Network.MAINNET) == [
        U.WrongNetworkInTxBody(Network.MAINNET, Network.TESTNET)
    ]


def test_collateral_over_coins() -> None:
    """Parts 5-7 of ``validateTotalCollateral`` (Babbage/Rules/Utxo.hs:231-257)."""
    perc = PP.cpp_collateral_percentage
    assert perc == 150
    bal = U.coll_ada_balance([Coin(300), Coin(200)], Coin(100))
    assert bal == DeltaCoin(400)
    assert U.coll_ada_balance([Coin(5)], Coin(9)) == DeltaCoin(-4)
    # 100 × 400 >= 150 × 266 = 39 900; 150 × 267 = 40 050 fails with ⌈40 050 / 100⌉ = 401.
    assert U.validate_insufficient_collateral(PP, Coin(266), bal) == []
    assert U.validate_insufficient_collateral(PP, Coin(267), bal) == [
        U.InsufficientCollateral(bal, Coin(401))
    ]
    # The comparison is ``>=`` (Alonzo/Rules/Utxo.hs:356): 100 × 300 = 150 × 200 passes.
    assert U.validate_insufficient_collateral(PP, Coin(200), DeltaCoin(300)) == []
    assert U.validate_insufficient_collateral(PP, Coin(201), DeltaCoin(300)) == [
        U.InsufficientCollateral(DeltaCoin(300), Coin(302))
    ]
    assert U.validate_collateral_eq_balance(bal, None) == []
    assert U.validate_collateral_eq_balance(bal, Coin(400)) == []
    assert U.validate_collateral_eq_balance(bal, Coin(399)) == [
        U.IncorrectTotalCollateralField(bal, Coin(399))
    ]
    assert U.validate_no_collateral_inputs({}) == [U.NoCollateralInputs()]
    assert U.validate_no_collateral_inputs({TXIN_A: object()}) == []


def test_fee_too_small_is_inclusive() -> None:
    assert U.validate_fee_too_small_utxo(Coin(192), Coin(192)) == []
    assert U.validate_fee_too_small_utxo(Coin(192), Coin(191)) == [
        U.FeeTooSmallUTxO(Coin(191), Coin(192))
    ]
