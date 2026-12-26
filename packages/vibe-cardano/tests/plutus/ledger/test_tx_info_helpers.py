"""The helpers of the PlutusV1/V2 translation, one Haskell rule at a time (module 5.9a).

The byte-identity tests (``test_txinfo_v1v2.py``) cannot see every rule: the
ledger's goldens have no two withdrawals on one credential, no transaction with
two redeemers, no past-horizon slot, and their sets are already in order on the
wire. These tests pin each such rule to the Haskell source:

* ``transValidityInterval``: Alonzo's ``PV1.to`` is closed, Conway's upper bound is
  strict (Alonzo/Plutus/TxInfo.hs:302-324, Conway/TxInfo.hs:791-811);
* ``slotToPOSIXTime`` truncates and a past-horizon slot is
  ``TimeTranslationPastHorizon``, injected per era (TxInfo.hs:171-178, 221-228);
* ``transMintValue`` keeps the zero-ADA entry, ``transValue`` puts ADA first
  (Alonzo/Plutus/TxInfo.hs:392-403);
* ``transWithdrawals`` re-keys by ``StakingCredential`` (later wins) and orders by
  plutus-ledger-api's ``Ord`` (Alonzo/Plutus/TxInfo.hs:352-356);
* the redeemers are ``Map.toList`` of a ``Map`` keyed by ``PlutusPurpose AsIx``
  (last entry wins), inputs, reference inputs and signers are ``Set.toList``, the
  witness datums ``Map.toList`` by ``DataHash``;
* ``redeemerPointerInverse`` indexes the ascending inputs, policy ids and
  ``AccountAddress``es (Conway/TxBody.hs:734-751), and ``getBabbageSpendingDatum``
  takes the inline datum, else the witness datum (Babbage/UTxO.hs:88-102);
* certificates and purposes the V1/V2 types cannot carry are
  ``CertificateNotSupported`` / ``PlutusPurposeNotSupported`` (Conway's own
  constructors in Conway, Alonzo's wrapped in Babbage);
* ``ToPlutusData`` (Cardano/Ledger/Plutus/ToPlutusData.hs) round trips and refusals.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction

import pytest

from vibe.cardano.consensus.blockchain_time import SystemStart, slot_length_from_sec
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException
from vibe.cardano.core_types import (
    PlutusConstr,
    PlutusInteger,
    PlutusList,
    PlutusMap,
    TxIn,
    TxWits,
    ledger_api_v1,
)
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.base_types import (
    Network,
    NonNegativeInterval,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.plutus import to_plutus_data as tpd
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, Prices
from vibe.cardano.ledger.core.plutus.tx_info import slot_to_posix_time, system_start_posix_seconds
from vibe.cardano.ledger.eras.alonzo.plutus import tx_info as alonzo
from vibe.cardano.ledger.eras.alonzo.plutus.context import PlutusPurpose, PurposeTag
from vibe.cardano.ledger.eras.babbage import tx_info as babbage
from vibe.cardano.ledger.eras.conway import tx_cert as tc
from vibe.cardano.ledger.eras.conway import tx_info as conway
from vibe.cardano.ledger.eras.conway import tx_info_v1v2 as c12

pytestmark = pytest.mark.unit

PV1 = ledger_api_v1
EI = fixed_epoch_info(100, slot_length_from_sec(1))
NEG = PV1.LowerBound(PV1.NegInf(), True)
POS = PV1.UpperBound(PV1.PosInf(), True)


def _t(ms: int) -> PV1.Extended:
    return PV1.Finite(PV1.POSIXTime(ms))


# --- validity intervals ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("vldt", "alonzo_iv", "conway_iv"),
    [
        ((None, None), (NEG, POS), (NEG, POS)),
        ((5, None), (PV1.LowerBound(_t(5000), True), POS), (PV1.LowerBound(_t(5000), True), POS)),
        # The one difference: Alonzo's ``PV1.to t`` is closed, Conway's bound is strict.
        ((None, 9), (NEG, PV1.UpperBound(_t(9000), True)), (NEG, PV1.UpperBound(_t(9000), False))),
        (
            (5, 9),
            (PV1.LowerBound(_t(5000), True), PV1.UpperBound(_t(9000), False)),
            (PV1.LowerBound(_t(5000), True), PV1.UpperBound(_t(9000), False)),
        ),
    ],
    ids=["always", "from", "to", "both"],
)
def test_validity_interval(vldt: tuple, alonzo_iv: tuple, conway_iv: tuple) -> None:
    a = alonzo.trans_validity_interval(babbage.BABBAGE_ERA, EI, 0, vldt)
    c = c12.trans_validity_interval(c12.CONWAY_ERA, EI, 0, vldt)
    assert a == PV1.Interval(*alonzo_iv)
    assert c == PV1.Interval(*conway_iv)


@dataclass(frozen=True)
class _PastHorizonEpochInfo:
    """An ``EpochInfo`` whose horizon is slot 10."""

    def epoch_info_slot_to_relative_time(self, slot: int) -> object:
        if slot >= 10:
            raise PastHorizonException("slotToWallclock", ())
        return EI.epoch_info_slot_to_relative_time(slot)


def test_past_horizon_is_injected_per_era() -> None:
    """``TimeTranslationPastHorizon``: in Babbage ``AlonzoContextError``-wrapped, in Conway
    through ``BabbageContextError`` (Babbage/TxInfo.hs:257-258, Conway/TxInfo.hs:224-228).
    """
    ei = _PastHorizonEpochInfo()
    inner = alonzo.TimeTranslationPastHorizon("PastHorizon slotToWallclock")
    with pytest.raises(alonzo.ContextFailure) as b:
        alonzo.trans_validity_interval(babbage.BABBAGE_ERA, ei, 0, (1, 10))
    assert b.value.error == babbage.AlonzoContextError(inner)
    with pytest.raises(alonzo.ContextFailure) as c:
        c12.trans_validity_interval(c12.CONWAY_ERA, ei, 0, (None, 10))
    assert c.value.error == conway.BabbageContextError(babbage.AlonzoContextError(inner))
    # Below the horizon both bounds translate.
    assert alonzo.trans_validity_interval(babbage.BABBAGE_ERA, ei, 0, (1, 9)) is not None


def test_slot_to_posix_time_truncates_and_takes_both_system_starts() -> None:
    """``truncate . (* 1000)`` of the slot's onset; a ``SystemStart`` or POSIX seconds."""
    ei = fixed_epoch_info(100, slot_length_from_sec(1))
    start = SystemStart(datetime(2022, 10, 25, 0, 0, 0, 123456, tzinfo=UTC))
    secs = system_start_posix_seconds(start)
    assert secs == Fraction(1666656000123456, 1_000_000)
    assert slot_to_posix_time(ei, start, 3) == PV1.POSIXTime(1666656003123)
    assert slot_to_posix_time(ei, secs, 3) == PV1.POSIXTime(1666656003123)
    # ``Globals.system_start`` (what LEDGERS and the mempool pass) is the bare UTC datetime.
    assert system_start_posix_seconds(start.utc) == secs
    assert slot_to_posix_time(ei, start.utc, 3) == PV1.POSIXTime(1666656003123)
    # The goldens' system start (year 55348) only works as POSIX seconds.
    assert slot_to_posix_time(ei, 1684445839000, 2) == PV1.POSIXTime(1684445839002000)


# --- values --------------------------------------------------------------------------


def test_mint_value_keeps_the_zero_ada_entry() -> None:
    """``transMintValue m = transCoinToValue zero <> transMultiAsset m`` (TxInfo.hs:399-400)."""
    empty = alonzo.trans_mint_value([])
    assert empty.to_data() == PlutusMap(((_b(b""), PlutusMap(((_b(b""), PlutusInteger(0)),))),))
    v = alonzo.trans_mint_value([(b"\x01" * 28, [(b"a", -5)])])
    keys = [k for k, _ in v.get_value.un_map]
    assert keys == [PV1.CurrencySymbol(b""), PV1.CurrencySymbol(b"\x01" * 28)]


def _b(x: bytes) -> object:
    from vibe.cardano.core_types import PlutusByteString

    return PlutusByteString(x)


def test_value_puts_ada_first_and_keeps_a_zero_coin() -> None:
    """``transValue (MaryValue c m) = transCoinToValue c <> transMultiAsset m``: AssocMap union
    keeps the left map first (PlutusLedgerApi/V1/Value.hs).
    """
    v = alonzo.trans_value(0, [(b"\x00" * 28, [(b"", 1)])])
    keys = [k for k, _ in v.get_value.un_map]
    assert keys == [PV1.CurrencySymbol(b""), PV1.CurrencySymbol(b"\x00" * 28)]


# --- withdrawals ------------------------------------------------------------------------

KH = b"\x09" * 28
SH = b"\x01" * 28


def _acct(net: Network, cred: object) -> AccountAddress:
    return AccountAddress(net, AccountId(cred))  # type: ignore[arg-type]


def test_withdrawals_rekeyed_later_wins_and_plutus_order() -> None:
    """``Map.foldlWithKey'`` over ascending ``AccountAddress`` (network, then ``ScriptHashObj``
    first); the ``StakingCredential`` map is ``PubKeyCredential`` first.
    """
    ascending = [
        (_acct(Network.TESTNET, script_hash_obj(SH)), 1),
        (_acct(Network.TESTNET, key_hash_obj(KH)), 2),
        (_acct(Network.MAINNET, script_hash_obj(SH)), 3),
    ]
    got = alonzo.trans_withdrawals(ascending)
    assert got == [
        (PV1.StakingHash(PV1.PubKeyCredential(PV1.PubKeyHash(KH))), 2),
        (PV1.StakingHash(PV1.ScriptCredential(PV1.ScriptHash(SH))), 3),
    ]


# --- sets and redeemers --------------------------------------------------------------


@dataclass
class _Body:
    inputs: list
    required_signers: list


def test_inputs_and_signers_are_set_to_list() -> None:
    a, b = TxIn(b"\x02" * 32, 0), TxIn(b"\x01" * 32, 5)
    c = TxIn(b"\x01" * 32, 1)
    body = _Body([a, b, c, a], [b"\x02" * 28, b"\x01" * 28])
    assert alonzo.inputs_tx_body(body) == [c, b, a]  # type: ignore[arg-type]
    assert alonzo.req_signer_hashes_tx_body(body) == [b"\x01" * 28, b"\x02" * 28]  # type: ignore[arg-type]


@dataclass
class _RefBody:
    reference_inputs: list


def test_reference_inputs_are_set_to_list() -> None:
    """``Set.toList (txBody ^. referenceInputsTxBodyL)``: ascending, whatever the wire order."""
    a, b = TxIn(b"\x02" * 32, 0), TxIn(b"\x01" * 32, 5)
    c = TxIn(b"\x01" * 32, 1)
    assert alonzo.reference_inputs_tx_body(_RefBody([a, b, c, a])) == [c, b, a]  # type: ignore[arg-type]


@dataclass
class _Tx:
    transaction_witness_set: object


def _wits(redeemers_hex: str) -> _Tx:
    return _Tx(TxWits.from_cbor(bytes.fromhex("a105" + redeemers_hex), protocol_version=9))


def test_witness_datums_ascending_by_hash() -> None:
    """``Map.toList (unTxDats ...)``: ascending ``DataHash``, not the witness order.

    ``hashData (I 1)`` is ``ee15...``, ``hashData (I 2)`` is ``bb30...``.
    """
    tx = _Tx(TxWits.from_cbor(bytes.fromhex("a104820102"), protocol_version=9))
    got = alonzo.dats_tx_wits(tx, c12.CONWAY_ERA)
    assert [d for _, d in got] == [PlutusInteger(2), PlutusInteger(1)]
    assert [h for h, _ in got] == sorted(h for h, _ in got)


@dataclass
class _PtrBody:
    inputs: list
    mint: dict
    withdraws: dict


def _reward(header: int, h: bytes) -> bytes:
    return bytes([header]) + h


def test_redeemer_pointer_inverse_indexes_the_ascending_items() -> None:
    """``conwayRedeemerPointerInverse`` (Conway/TxBody.hs:734-751): ``fromIndex`` over
    ``Set.toList`` of the inputs and the minted policy ids, ``Map.keys`` of the
    withdrawals (``AccountAddress`` order: the network, then ``ScriptHashObj`` first);
    out of range is ``SNothing``.
    """
    a, b = TxIn(b"\x02" * 32, 0), TxIn(b"\x01" * 32, 5)
    p_hi, p_lo = b"\x07" * 28, b"\x03" * 28
    key_main = _reward(0xE1, KH)  # key-hash reward account, mainnet
    script_test = _reward(0xF0, SH)  # script-hash reward account, testnet
    key_test = _reward(0xE0, KH)  # key-hash reward account, testnet
    body = _PtrBody(
        [a, b],
        {p_hi: {b"x": 1}, p_lo: {b"y": -1}},
        {key_main: 1, key_test: 2, script_test: 3},
    )

    def item(tag: PurposeTag, ix: int) -> object:
        r = alonzo.redeemer_pointer_inverse(body, c12.CONWAY_ERA, PlutusPurpose(tag, ix))  # type: ignore[arg-type]
        return None if r is None else r.item

    assert [item(PurposeTag.SPENDING, i) for i in range(3)] == [b, a, None]
    assert [item(PurposeTag.MINTING, i) for i in range(3)] == [p_lo, p_hi, None]
    rewarding = [item(PurposeTag.REWARDING, i) for i in range(4)]
    assert rewarding[3] is None
    assert [
        (int(r.network_id), r.account_id.credential)
        for r in rewarding[:3]  # type: ignore[union-attr]
    ] == [
        (int(Network.TESTNET), script_hash_obj(SH)),
        (int(Network.TESTNET), key_hash_obj(KH)),
        (int(Network.MAINNET), key_hash_obj(KH)),
    ]


_ADDR = bytes.fromhex("581d61") + b"\x05" * 28  # enterprise key-hash address, CBOR bytes
_COIN = bytes.fromhex("1a000f4240")


def _out(datum_hex: str | None) -> object:
    from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes

    fields = b"\x00" + _ADDR + b"\x01" + _COIN
    if datum_hex is None:
        return decode_tx_out_bytes(b"\xa2" + fields, 9)
    return decode_tx_out_bytes(b"\xa3" + fields + b"\x02" + bytes.fromhex(datum_hex), 9)


def test_spending_datum_inline_or_from_the_witnesses() -> None:
    """``getBabbageSpendingDatum`` (Babbage/UTxO.hs:88-102): the inline datum, else the
    witness datum with the output's hash; ``Nothing`` without either, for an input not
    in the UTxO, and for any other purpose.
    """
    import hashlib

    h3 = hashlib.blake2b(b"\x03", digest_size=32).digest()
    inline, hashed, bare = TxIn(b"\x01" * 32, 0), TxIn(b"\x01" * 32, 1), TxIn(b"\x01" * 32, 2)
    utxo = {
        inline: _out("8201d8184107"),  # [1, #6.24(I 7)]
        hashed: _out("8200" + "5820" + h3.hex()),  # [0, hash (I 3)]
        bare: _out(None),
    }
    tx = _Tx(TxWits.from_cbor(bytes.fromhex("a1048103"), protocol_version=9))

    def datum(tag: PurposeTag, item: object) -> object:
        return alonzo.get_spending_datum(utxo, tx, c12.CONWAY_ERA, PlutusPurpose(tag, None, item))  # type: ignore[arg-type]

    assert datum(PurposeTag.SPENDING, inline) == PlutusInteger(7)
    assert datum(PurposeTag.SPENDING, hashed) == PlutusInteger(3)
    assert datum(PurposeTag.SPENDING, bare) is None
    assert datum(PurposeTag.SPENDING, TxIn(b"\x09" * 32, 0)) is None
    assert datum(PurposeTag.MINTING, b"\x01" * 28) is None


def test_redeemers_ascending_last_wins_list_form() -> None:
    """The list form ``[tag, index, data, ex_units]``: ``Map.fromList``, then ``Map.toList``."""
    tx = _wits(
        "838401010182 0102".replace(" ", "")  # mint 1 -> 1
        + "8400000282 0304".replace(" ", "")  # spend 0 -> 2
        + "8401010382 0506".replace(" ", "")  # mint 1 -> 3 (wins)
    )
    got = alonzo.rdmrs_tx_wits(tx, c12.CONWAY_ERA)
    assert [(p.tag, p.index, d, u) for p, (d, u) in got] == [
        (PurposeTag.SPENDING, 0, PlutusInteger(2), (3, 4)),
        (PurposeTag.MINTING, 1, PlutusInteger(3), (5, 6)),
    ]


def test_redeemers_map_form() -> None:
    """The map form ``{[tag, index]: [data, ex_units]}`` (from version 9), ascending."""
    tx = _wits("a2" + "820101" + "8202820102" + "820000" + "8203820304")
    got = alonzo.rdmrs_tx_wits(tx, c12.CONWAY_ERA)
    assert [(p.tag, p.index) for p, _ in got] == [
        (PurposeTag.SPENDING, 0),
        (PurposeTag.MINTING, 1),
    ]


# --- certificates and purposes ----------------------------------------------------------

CRED = key_hash_obj(KH)


@pytest.mark.parametrize(
    ("cert", "expected"),
    [
        (
            tc.ConwayRegCert(CRED, None),
            PV1.DCertDelegRegKey(PV1.StakingHash(PV1.PubKeyCredential(PV1.PubKeyHash(KH)))),
        ),
        (
            tc.ConwayRegCert(CRED, 2_000_000),
            PV1.DCertDelegRegKey(PV1.StakingHash(PV1.PubKeyCredential(PV1.PubKeyHash(KH)))),
        ),
        (
            tc.ConwayUnRegCert(CRED, 2_000_000),
            PV1.DCertDelegDeRegKey(PV1.StakingHash(PV1.PubKeyCredential(PV1.PubKeyHash(KH)))),
        ),
        (tc.RetirePool(KH, 7), PV1.DCertPoolRetire(PV1.PubKeyHash(KH), 7)),
    ],
    ids=["reg", "reg-deposit", "unreg-deposit", "retire-pool"],
)
def test_conway_tx_cert_v1v2(cert: object, expected: object) -> None:
    """``transTxCertV1V2`` (Conway/TxInfo.hs:406-417): the deposit forms drop the deposit."""
    assert c12.trans_tx_cert_v1v2(cert) == expected


def test_conway_only_certificate_is_not_supported() -> None:
    """A vote delegation has no V1/V2 ``DCert``: Conway's own ``CertificateNotSupported``;
    in Babbage's instance the Alonzo error wrapped (``AlonzoContextError``).
    """
    cert = tc.ConwayDelegCert(CRED, tc.DelegVote(tc.DRepAlwaysAbstain()))
    with pytest.raises(alonzo.ContextFailure) as c:
        c12.trans_tx_cert_v1v2(cert)
    assert c.value.error == conway.CertificateNotSupported(cert)
    with pytest.raises(alonzo.ContextFailure) as b:
        alonzo.trans_tx_cert(babbage.BABBAGE_ERA, cert)
    assert b.value.error == babbage.AlonzoContextError(alonzo.CertificateNotSupported(cert))


def test_voting_purpose_is_not_supported() -> None:
    """``transPlutusPurpose`` has no V1/V2 ``ScriptPurpose`` for voting or proposing."""
    p = PlutusPurpose(PurposeTag.VOTING, 3, object())
    got = conway.to_plutus_script_purpose(0, None, p)  # type: ignore[arg-type]
    assert got == conway.PlutusPurposeNotSupported(p.to_as_item())
    with pytest.raises(alonzo.ContextFailure) as b:
        babbage.babbage_purpose(p)
    assert b.value.error == babbage.AlonzoContextError(
        alonzo.PlutusPurposeNotSupported(p.to_as_item())
    )


def test_conway_has_no_v4_instance() -> None:
    """Conway's ``SupportedLanguage`` stops at PlutusV3 (V3 is module 5.9b's, ``test_txinfo_v3.py``)."""
    with pytest.raises(ValueError, match="language 3"):
        conway.to_plutus_tx_info(3, None)  # type: ignore[arg-type]


def test_context_error_tags() -> None:
    """The ``EncCBOR`` sum tags (Alonzo/Plutus/TxInfo.hs:254-264, Babbage/TxInfo.hs:280-302)."""
    assert {t.__name__: v for t, v in alonzo.ALONZO_CONTEXT_ERROR_TAGS.items()} == {
        "TranslationLogicMissingInput": 1,
        "TimeTranslationPastHorizon": 7,
        "CertificateNotSupported": 9,
        "PlutusPurposeNotSupported": 10,
        "ImpossibleContextError": 11,
    }
    assert {t.__name__: v for t, v in babbage.BABBAGE_CONTEXT_ERROR_TAGS.items()} == {
        "ByronTxOutInContext": 0,
        "RedeemerPointerPointsToNothing": 2,
        "InlineDatumsNotSupported": 4,
        "ReferenceScriptsNotSupported": 5,
        "ReferenceInputsNotSupported": 6,
        "AlonzoContextError": 8,
    }


# --- ToPlutusData ---------------------------------------------------------------------


def test_to_plutus_data_round_trips() -> None:
    pv = ProtVer(10, 2)
    assert tpd.prot_ver_from_data(tpd.prot_ver_to_data(pv)) == pv
    r = Fraction(-6, 4)
    assert tpd.rational_to_data(r) == PlutusList([PlutusInteger(-3), PlutusInteger(2)])
    assert tpd.rational_from_data(PlutusList([PlutusInteger(6), PlutusInteger(-4)])) == r
    ui = UnitInterval.bound_rational(Fraction(1, 3))
    assert tpd.bounded_ratio_from_data(tpd.bounded_ratio_to_data(ui), UnitInterval) == ui
    ex = ExUnits(3, 4)
    assert tpd.ex_units_from_data(tpd.ex_units_to_data(ex)) == ex
    pr = Prices(
        NonNegativeInterval.bound_rational(Fraction(1, 2)), NonNegativeInterval.bound_rational(2)
    )
    assert tpd.prices_from_data(tpd.prices_to_data(pr)) == pr
    m = {2: 20, 1: 10}
    d = tpd.map_to_data(m, tpd.integer_to_data, tpd.integer_to_data)
    assert d == PlutusMap(
        ((PlutusInteger(1), PlutusInteger(10)), (PlutusInteger(2), PlutusInteger(20)))
    )
    assert tpd.map_from_data(d, tpd.integer_from_data, tpd.integer_from_data) == {1: 10, 2: 20}
    assert tpd.strict_maybe_to_data(None, tpd.integer_to_data) == PlutusConstr(1, [])
    assert tpd.strict_maybe_from_data(
        PlutusConstr(0, [PlutusInteger(4)]), tpd.integer_from_data
    ) == (True, 4)


@pytest.mark.parametrize(
    ("f", "d"),
    [
        (tpd.rational_from_data, PlutusList([PlutusInteger(1), PlutusInteger(0)])),
        (
            lambda d: tpd.bounded_ratio_from_data(d, UnitInterval),
            PlutusList([PlutusInteger(3), PlutusInteger(2)]),
        ),
        (tpd.version_from_data, PlutusInteger(14)),
        (tpd.version_from_data, PlutusInteger(-1)),
        (tpd.prot_ver_from_data, PlutusList([PlutusInteger(9), PlutusInteger(2**32)])),
        (lambda d: tpd.word_from_data(d, 8), PlutusInteger(256)),
        (tpd.natural_from_data, PlutusInteger(-1)),
        (tpd.ex_units_from_data, PlutusList([PlutusInteger(1)])),
        (
            lambda d: tpd.strict_maybe_from_data(d, tpd.integer_from_data),
            PlutusConstr(1, [PlutusInteger(0)]),
        ),
        (
            lambda d: tpd.map_from_data(d, tpd.integer_from_data, tpd.integer_from_data),
            PlutusList([]),
        ),
    ],
)
def test_from_plutus_data_refusals(f: object, d: object) -> None:
    """``fromPlutusData`` is ``Nothing`` (``None``) where Haskell's is."""
    assert f(d) is None  # type: ignore[operator]


def test_nonce_is_unsupported() -> None:
    with pytest.raises(NotImplementedError):
        tpd.nonce_to_data(None)
