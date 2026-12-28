"""M7.4.5: Conway's minimum fee, the tx size and the minimum UTxO coin equal Haskell's.

Two kinds of evidence:

* expectations transcribed from the Haskell test suites (cardano-ledger 8af7a3a9):
  ``tierRefScriptFee`` (eras/conway/impl/test/Main.hs:57-63) and the Conway Imp
  ``Reference scripts`` cases (eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/
  UtxoSpec.hs:143-185);
* the values Haskell put in its own failures for the 500 frozen apply_tx vectors
  (cardano-node 11.2.4 and the 11.2.4 ledger oracle agreed on every verdict): the tx
  size in ``MaxTxSizeUTxO``, the minimum fee in ``FeeTooSmallUTxO`` and the minimum
  coin of each output in ``BabbageOutputTooSmallUTxO``; and, for every accepted
  transaction, that the fee and every output clear vibe's minimums.
"""

from __future__ import annotations

from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Decoder, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import TxId, TxIn
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.eras.alonzo.tx import alonzo_min_fee_tx, size_alonzo_tx
from vibe.cardano.ledger.eras.babbage.tx_out import babbage_min_utxo_value, get_min_coin_tx_out
from vibe.cardano.ledger.eras.conway.tx import (
    ConwayTx,
    decode_conway_tx,
    get_conway_min_fee_tx,
    min_fee_of_size,
    tier_ref_script_fee,
)
from vibe.cardano.ledger.eras.conway.utxo import (
    get_conway_min_fee_tx_utxo,
    tx_non_distinct_ref_scripts_size,
)

from ._apply_tx_rows import (
    ROWS,
    decode,
    list_items,
    map_items,
    output_coin,
    snapshot_pparams,
    tx_parts,
    utxo_failures,
)

PP = snapshot_pparams()
JUDGED = [r for r in ROWS if r["accepted"] or r["stage"] != "decode"]
NO_EX_UNITS = ExUnits(0, 0)


# ---------------------------------------------------------------------------
# tierRefScriptFee (Conway/Tx.hs:126-145)
# ---------------------------------------------------------------------------


def test_tier_ref_script_fee_haskell_table() -> None:
    """Main.hs:60-63: growth 1.5, stride 25 600, base 15, sizes 0, 25 600 .. 204 800."""
    step = 25_600
    got = [
        tier_ref_script_fee(Fraction(3, 2), step, Fraction(15), n) for n in range(0, 204_801, step)
    ]
    assert got == [
        Coin(c)
        for c in [0, 384000, 960000, 1824000, 3120000, 5064000, 7980000, 12354000, 18915000]
    ]


@settings(derandomize=True, database=None, max_examples=200, deadline=None)
@given(
    size_increment=st.integers(min_value=1, max_value=100_000),
    base_fee=st.fractions(max_denominator=10_000),
    size=st.integers(min_value=0, max_value=50_000),
)
def test_tier_ref_script_fee_is_linear_when_growth_is_1(
    size_increment: int, base_fee: Fraction, size: int
) -> None:
    """Main.hs:57-59: ``tierRefScriptFee 1 inc base size == Coin (floor (size * base))``."""
    assert tier_ref_script_fee(Fraction(1), size_increment, base_fee, size) == Coin(
        (size * base_fee).__floor__()
    )


def test_tier_ref_script_fee_floors_once_at_the_end() -> None:
    """The sum of the tiers is exact; only the total is rounded down (Tx.hs:141-143).

    Base 1/3 with growth 6/5: each full tier of 3 bytes costs 1, then 6/5; flooring per
    tier would give 1 + 1 + 0 = 2 for 7 bytes, Haskell's sum is 1 + 6/5 + 36/75 = 2.68.
    """
    assert tier_ref_script_fee(Fraction(6, 5), 3, Fraction(1, 3), 7) == Coin(2)
    assert tier_ref_script_fee(Fraction(6, 5), 3, Fraction(1, 3), 8) == Coin(3)  # 3.16


@pytest.mark.parametrize(
    ("multiplier", "increment"),
    [(Fraction(0), 1), (Fraction(-1), 1), (Fraction(1), 0), (Fraction(1), -5)],
)
def test_tier_ref_script_fee_rejects_non_positive_arguments(
    multiplier: Fraction, increment: int
) -> None:
    """``error "Size increment and multiplier must be positive"`` (Tx.hs:138)."""
    with pytest.raises(ValueError, match="must be positive"):
        tier_ref_script_fee(multiplier, increment, Fraction(15), 100)


def test_conway_ref_script_fee_uses_the_conway_constants() -> None:
    """Conway's growth 6/5 and stride 25 600 (PParams.hs:984-985) on top of alonzoMinFeeTx."""
    cost = PP.cpp_min_fee_ref_script_cost_per_byte.unbound_rational()
    base = alonzo_min_fee_tx(PP, 300, NO_EX_UNITS)
    for size in (0, 1, 25_599, 25_600, 25_601, 51_200, 200 * 1024):
        want = tier_ref_script_fee(Fraction(6, 5), 25_600, cost, size)
        assert min_fee_of_size(PP, 300, NO_EX_UNITS, size) == base + want
    # One full tier at 15/byte, then 1 byte at 18/byte.
    assert min_fee_of_size(PP, 0, NO_EX_UNITS, 25_601) - alonzo_min_fee_tx(
        PP, 0, NO_EX_UNITS
    ) == Coin(25_600 * 15 + 18)


def test_alonzo_min_fee_tx_adds_the_script_fee_rounded_up() -> None:
    """``size × a + b + txscriptfee`` (Alonzo/Tx.hs:498-508; ExUnits.hs:198-203)."""
    # prices 577/10000 per mem unit and 721/10000000 per step (the snapshot's).
    ex = ExUnits(mem=1_000, steps=1_000_000)
    script_fee = (1_000 * Fraction(577, 10_000) + 1_000_000 * Fraction(721, 10_000_000)).__ceil__()
    assert script_fee == 130  # 57.7 + 72.1 = 129.8, rounded up
    assert alonzo_min_fee_tx(PP, 250, ex) == Coin(250 * 1 + 0 + script_fee)


def test_size_alonzo_tx_counts_null_aux_data_and_not_the_is_valid_flag() -> None:
    """``encodeListLen 3 <> body <> wits <> encodeNullStrictMaybe aux`` (Alonzo/Tx.hs:485-496)."""
    assert size_alonzo_tx(b"\xa0", b"\xa0", None) == 4
    assert size_alonzo_tx(b"\xa1\x02\x00", b"\xa0", b"\xa0") == 6


# ---------------------------------------------------------------------------
# txNonDistinctRefScriptsSize (Conway/UTxO.hs:160-170) and the Imp cases
# ---------------------------------------------------------------------------


def _txin(i: int) -> TxIn:
    return TxIn(TxId(bytes([i]) * 32), 0)


def _utxo(sizes: dict[int, int | None]) -> UTxO:
    return UTxO({_txin(i): s for i, s in sizes.items()})


def _size_of(out: int | None) -> int | None:
    return out


def test_ref_scripts_union_counts_an_input_once_but_each_input_that_carries_a_script() -> None:
    """``referenceInputs ∪ inputs``, then every output's script (Conway/UTxO.hs:166-170)."""
    utxo = _utxo({1: 100, 2: 100, 3: None, 4: 7})
    # Input 1 is both spent and referenced: once. 2 carries the same script as 1: counts.
    assert (
        tx_non_distinct_ref_scripts_size(
            utxo, [_txin(1), _txin(3)], [_txin(1), _txin(2)], _size_of
        )
        == 200
    )
    # An input missing from the UTxO contributes nothing (Map.restrictKeys).
    assert tx_non_distinct_ref_scripts_size(utxo, [_txin(9)], [_txin(4)], _size_of) == 7
    assert tx_non_distinct_ref_scripts_size(utxo, [], [], _size_of) == 0


@pytest.mark.parametrize(
    "script_sizes",
    [
        [45],  # "required reference script counts towards the minFee calculation" (:170-172)
        [45, 45, 46, 47, 1300, 2400],  # "... not required for spending the input ..." (:174-177)
        [
            45,
            45,
            45,
            46,
            47,
            1300,
            2400,
            46,
            47,
            1300,
            2400,
        ],  # "... referenced several times ..." (:179-185)
    ],
)
def test_imp_utxo_spec_reference_scripts(script_sizes: list[int]) -> None:
    """Imp UtxoSpec.hs:146-163: with 10 lovelace/byte, the Conway fee exceeds Shelley's by
    ``floor (sum (originalBytesSize <$> refScripts) * 10)``.

    The Imp test spends one script input and references one output per listed script,
    duplicates included (``produceRefScripts``). The script sizes here are stand-ins: the
    property is over any sizes below one stride.
    """
    from dataclasses import replace

    from vibe.cardano.ledger.core.base_types import NonNegativeInterval

    pp = replace(
        PP, cpp_min_fee_ref_script_cost_per_byte=NonNegativeInterval.bound_rational(Fraction(10))
    )
    utxo = _utxo({i: s for i, s in enumerate(script_sizes)})
    refs = [_txin(i) for i in range(len(script_sizes))]
    tx = _StubTx(400, spend=[_txin(200)], refs=refs)
    diff = get_conway_min_fee_tx_utxo(pp, tx, utxo, _size_of) - alonzo_min_fee_tx(  # type: ignore[arg-type]
        pp, 400, NO_EX_UNITS
    )
    assert diff == Coin(sum(script_sizes) * 10)


class _StubTx:
    """A transaction as ``getConwayMinFeeTxUtxo`` reads it: ``sizeTxF``, the witness set
    (no redeemers: ``getTotalExUnits`` is ``mempty``), the spending and reference inputs.
    """

    def __init__(self, size: int, spend: list[TxIn], refs: list[TxIn]) -> None:
        from types import SimpleNamespace

        self._size = size
        self.wits = SimpleNamespace(redeemer=None)
        self.body = SimpleNamespace(raw=SimpleNamespace(spend_inputs=spend, reference_inputs=refs))

    def size(self) -> int:
        return self._size


# ---------------------------------------------------------------------------
# The frozen Haskell values (apply_tx.jsonl)
# ---------------------------------------------------------------------------


def _size(r: dict) -> int:
    p = tx_parts(r["cbor"])
    return size_alonzo_tx(p.body, p.wits, p.aux_data)


def _utxo_failure(r: dict, tag: int) -> bytes:
    (f,) = [f for f in utxo_failures(r["err_cbor"]) if decode(f, _sum_tag) == tag]
    return f


def _sum_tag(d: Decoder) -> int:
    d.decode_list_len()
    t = d.decode_word()
    while d.peek_available():
        d.skip_term()  # type: ignore[attr-defined]
    return t


def _two_words(f: bytes) -> tuple[int, int]:
    def go(d: Decoder) -> tuple[int, int]:
        d.decode_list_len_of(3)
        d.decode_word()
        return d.decode_word64(), d.decode_word64()

    return decode(f, go)


def test_the_corpus_has_no_redeemers_and_no_reference_inputs() -> None:
    """So ``getTotalExUnits`` is 0 and no reference input adds a script fee here."""
    for r in JUDGED:
        p = tx_parts(r["cbor"])
        assert 5 not in map_items(p.wits), r["n"]
        assert 18 not in map_items(p.body), r["n"]


def test_tx_size_equals_haskell_max_tx_size_utxo() -> None:
    """``MaxTxSizeUTxO (Mismatch supplied expected)``: Haskell's ``sizeTxF`` of the tx."""
    rows = [r for r in JUDGED if r["kind"] == "too_big"]
    assert len(rows) == 10
    for r in rows:
        supplied, expected = _two_words(_utxo_failure(r, 3))
        assert supplied == _size(r), r["n"]
        assert expected == PP.cpp_max_tx_size and supplied > expected


def test_min_fee_equals_haskell_fee_too_small_utxo() -> None:
    """``FeeTooSmallUTxO`` is encoded ``[5, expected, supplied]`` (swapMismatch, Utxo.hs:331)."""
    rows = [r for r in JUDGED if r["kind"] == "fee_too_small"]
    assert len(rows) == 25
    for r in rows:
        expected, supplied = _two_words(_utxo_failure(r, 5))
        assert min_fee_of_size(PP, _size(r), NO_EX_UNITS, 0) == Coin(expected), r["n"]
        fee = decode(map_items(tx_parts(r["cbor"]).body)[2], lambda d: d.decode_word64())
        assert supplied == fee < expected, r["n"]


def _typed(r: dict) -> ConwayTx:
    return decode_full(Version(9), "Tx", decode_conway_tx, bytes.fromhex(r["cbor"]))


def test_typed_tx_size_and_min_fee_equal_haskell() -> None:
    """``sizeTxF`` and ``getConwayMinFeeTx`` over the decoded :class:`ConwayTx` (M7.4.5):
    the size Haskell put in each ``MaxTxSizeUTxO`` and the fee in each ``FeeTooSmallUTxO``.
    """
    for r in [r for r in JUDGED if r["kind"] == "too_big"]:
        supplied, _ = _two_words(_utxo_failure(r, 3))
        assert _typed(r).size() == supplied, r["n"]
    rows = [r for r in JUDGED if r["kind"] == "fee_too_small"]
    for r in rows:
        expected, _ = _two_words(_utxo_failure(r, 5))
        tx = _typed(r)
        assert get_conway_min_fee_tx(PP, tx, 0) == Coin(expected), r["n"]
        assert get_conway_min_fee_tx_utxo(PP, tx, UTxO({})) == Coin(expected), r["n"]


def test_every_accepted_tx_pays_at_least_the_min_fee() -> None:
    accepted = [r for r in JUDGED if r["accepted"]]
    assert len(accepted) == 218
    for r in accepted:
        fee = decode(map_items(tx_parts(r["cbor"]).body)[2], lambda d: d.decode_word64())
        assert Coin(fee) >= min_fee_of_size(PP, _size(r), NO_EX_UNITS, 0), r["n"]


def _outputs(r: dict) -> list[bytes]:
    return list_items(map_items(tx_parts(r["cbor"]).body)[1])


def _too_small(r: dict) -> list[tuple[bytes, int]]:
    """``BabbageOutputTooSmallUTxO [(TxOut, Coin)]`` (Utxo.hs:347): each output and its minimum."""
    f = _utxo_failure(r, 21)

    def go(d: Decoder) -> list[tuple[bytes, int]]:
        from ._apply_tx_rows import raw

        d.decode_list_len_of(2)
        d.decode_word()
        out = []
        for _ in range(d.decode_list_len()):
            d.decode_list_len_of(2)
            out.append((raw(d), d.decode_word64()))
        return out

    return decode(f, go)


def test_min_coin_equals_haskell_babbage_output_too_small_utxo() -> None:
    """``getMinCoinSizedTxOut`` of each output's original size (Babbage/TxOut.hs:678-701).

    The outputs below vibe's minimum are exactly the ones Haskell lists, in output order,
    each with Haskell's minimum coin. Here every output's wire bytes are canonical, so the
    re-encoded ``TxOut`` in the failure equals the original output bytes.
    """
    rows = [r for r in JUDGED if r["kind"] == "output_too_small"]
    assert len(rows) == 20
    for r in rows:
        mine = [
            (o, babbage_min_utxo_value(PP, len(o)).un_coin)
            for o in _outputs(r)
            if Coin(output_coin(o)) < babbage_min_utxo_value(PP, len(o))
        ]
        assert mine == _too_small(r), r["n"]


def test_get_min_coin_tx_out_reencodes_as_haskell() -> None:
    """``getMinCoinTxOut`` (Core.hs:405-408): the output re-serialised at the parameters' PV.

    Each ``(TxOut, Coin)`` of a ``BabbageOutputTooSmallUTxO`` carries the output as Haskell
    re-encodes it (``EncCBOR (BabbageTxOut era)``): vibe's ``mkTxOut`` and encoder give
    those bytes, and ``babbageMinUTxOValue`` of their length is Haskell's minimum.
    """
    from vibe.cardano.ledger.core.tx_out import enc_babbage_tx_out, tx_out_from_wire
    from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

    rows = [r for r in JUDGED if r["kind"] == "output_too_small"]
    n = 0
    for r in rows:
        for out, coin in _too_small(r):
            compact = tx_out_from_wire(decode_tx_out_bytes(out, 9))
            e = Encoder(Version(9))
            enc_babbage_tx_out(e, compact)
            assert e.result() == out, r["n"]
            assert get_min_coin_tx_out(PP, compact) == Coin(coin), r["n"]
            assert get_min_coin_tx_out(PP, decode_tx_out_bytes(out, 9)) == Coin(coin), r["n"]
            n += 1
    assert n >= 20


def test_every_accepted_output_clears_the_min_coin() -> None:
    for r in JUDGED:
        if r["accepted"]:
            for o in _outputs(r):
                assert Coin(output_coin(o)) >= babbage_min_utxo_value(PP, len(o)), r["n"]
