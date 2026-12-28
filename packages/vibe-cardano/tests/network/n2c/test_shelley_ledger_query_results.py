"""The ledger-typed Shelley ``BlockQuery`` results against the Haskell node (m7.8.13b).

Haskell, at the cardano-node 11.2.4 pins: ``encodeShelleyResult``/
``decodeShelleyResult`` (ouroboros-consensus 88ae3dbc, ``S`` =
ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs:891-981).

The evidence, by kind (no oracle: every expected byte string is a vendored golden
file the Haskell test suites write, or, where no golden exists, the structure
of the Haskell codec, labelled as such):

* **ledger-api goldens** (cardano-ledger 8af7a3a9
  ``libs/cardano-ledger-api/golden/conway/cbor/query*.cbor``,
  ``cborGoldenSpec`` of ``Test.Cardano.Ledger.Api.State.Query.Examples``,
  QuerySpec.hs:95-101): each element of the golden list, decoded by vibe's
  N2C result decoder at Conway's ``eraProtVerLow`` (9) and re-encoded, is the
  golden's bytes. The goldens are written at ``eraProtVerHigh`` (11); none of
  these codecs branches between 9 and 11 (``Set`` tags and ``Rational`` tag 30
  start at 9, the pool BLS key at 12), and the identity is what this checks.
* **consensus disk goldens** (``golden/cardano/disk``, ``golden/shelley/disk``):
  ``ChainDepState_<Era>`` is the HFC telescope of the era's ``encode``
  (``Serialise PraosState``/``TPraosState``), the ``DebugChainDepState``
  result; ``LedgerState_<Era>`` holds ``toCBOR (NewEpochState era)`` (=
  ``toEraCBOR``, the ``DebugNewEpochState`` result), whose ``EpochState``
  (``DebugEpochState``), ``ChainAccountState`` (``GetAccountState``) and gov
  state (``GetGovState``) are sub-terms at the same version.
* **ledger tx goldens** (``eras/<era>/impl/golden/tx.cbor``): every transaction
  output, put in its compact in-state form, re-encodes through
  ``enc_tx_out_cbor`` (the ``UTxO`` results' ``TxOut``) to the golden's bytes.
* **structure only** (no vendored golden carries these results):
  ``GetCBOR``'s ``Serialised``, ``GetStakePools``' ``Set``,
  ``RewardProvenance`` and ``RewardInfoPools``, and the ``UTxO`` map around the
  outputs. The expected bytes are derived from the Haskell instances cited at
  each test, and the values round-trip.
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    DecoderErrorCanonicityViolation,
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
    TokenType,
)
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_name
from vibe.cardano.consensus.shelley import query as sq
from vibe.cardano.consensus.shelley import query_result as sqr
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.core_types import TxIn
from vibe.cardano.ledger.core.base_types import BlocksMade, NonNegativeInterval, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import (
    DatumHash,
    InlineDatum,
    TxOutEra,
    mk_tx_out,
    tx_out_from_wire,
)
from vibe.cardano.ledger.eras.conway.tx_out import decode_tx_out_bytes
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.api.wallet import RewardInfoPool, RewardParams
from vibe.cardano.ledger.eras.shelley.reward_provenance import (
    Desirability,
    RewardProvenance,
    RewardProvenancePool,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
CONSENSUS = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden"
LEDGER_API = ROOT / "vendor/cardano-ledger/libs/cardano-ledger-api/golden/conway/cbor"
LEDGER_ERAS = ROOT / "vendor/cardano-ledger/eras"

V15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15
SHELLEY_ERAS = tuple(CardanoEra(i) for i in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1))
H28 = bytes(range(28))


def _read(path: Path) -> bytes:
    if not path.is_file():
        pytest.skip(f"{path.relative_to(ROOT)} missing: git submodule update --init vendor/...")
    return path.read_bytes()


def _decode(era: CardanoEra, query: object, data: bytes) -> object:
    return decode_full(
        MIN_VERSION,
        "Result",
        lambda d: sqr.decode_shelley_result(d, V15, era, query),  # type: ignore[arg-type]
        data,
    )


def _encode(era: CardanoEra, query: object, result: object) -> bytes:
    return sqr.encode_shelley_result(V15, era, query, result)  # type: ignore[arg-type]


def _round_trip(era: CardanoEra, query: object, data: bytes) -> object:
    value = _decode(era, query, data)
    assert _encode(era, query, value) == data
    return value


def _span(d: VersionedDecoder) -> tuple[int, int]:
    start = d.offset()
    d.decode_term()
    return start, d.offset()


def _elements(data: bytes, version: int) -> list[bytes]:
    """The byte slices of a (definite or indefinite) CBOR array's elements."""
    d = VersionedDecoder(data, version)
    n = d.decode_list_len_or_indef()
    out: list[bytes] = []
    while (n is None and d.peek_token_type() is not TokenType.BREAK) or (
        n is not None and len(out) < n
    ):
        s, e = _span(d)
        out.append(data[s:e])
    return out


# ---------------------------------------------------------------------------
# A. The cardano-ledger-api goldens, element by element (Conway)
# ---------------------------------------------------------------------------

# The ledger-api query each N2C constructor answers with (its result type), as
# answerPureBlockQuery calls it (S:349-460).
LEDGER_API_CASES: dict[str, object] = {
    "queryStakePoolDelegsAndRewards": sq.GetFilteredDelegationsAndRewardAccounts(frozenset()),
    "queryPoolParameters": sq.GetStakePoolParams(frozenset()),
    "queryPoolState": sq.GetPoolState(None),
    "queryStakeSnapshots": sq.GetStakeSnapshots(None),
    "queryAccountsDeposits": sq.GetStakeDelegDeposits(frozenset()),
    "queryConstitution": sq.GetConstitution(),
    "queryGovState": sq.GetGovState(),
    "queryDRepState": sq.GetDRepState(frozenset()),
    "queryDRepStakeDistr": sq.GetDRepStakeDistr(frozenset()),
    "queryCommitteeMembersState": sq.GetCommitteeMembersState(
        frozenset(), frozenset(), frozenset()
    ),
    "queryDRepDelegatees": sq.GetFilteredVoteDelegatees(frozenset()),
    "queryChainAccountState": sq.GetAccountState(),
    "querySPOStakeDistr": sq.GetSPOStakeDistr(frozenset()),
    "queryProposals": sq.GetProposals(frozenset()),
    "queryRatifyState": sq.GetRatifyState(),
    "queryFuturePParams": sq.GetFuturePParams(),
    "queryStakePoolDefaultVote": sq.QueryStakePoolDefaultVote(H28),
    "querySetSnapshotStakePoolDistr": sq.GetPoolDistr2(None),
    "queryDRepDelegations": sq.GetDRepDelegations(frozenset()),
    # Part a's, for completeness: the same identity holds.
    "queryCurrentPParams": sq.GetCurrentPParams(),
    "queryCurrentEpochNo": sq.GetEpochNo(),
}


@pytest.mark.parametrize("name", sorted(LEDGER_API_CASES))
def test_ledger_api_golden_elements_are_the_n2c_results(name: str) -> None:
    query = LEDGER_API_CASES[name]
    elements = _elements(_read(LEDGER_API / f"{name}.cbor"), 11)
    assert len(elements) >= 2
    for raw in elements:
        _round_trip(CardanoEra.CONWAY, query, raw)


def test_every_ledger_api_golden_is_covered() -> None:
    """The 24 Conway goldens: the 21 above plus three no N2C constructor returns.

    ``queryConstitutionHash`` (the cardano-cli helper), ``queryRegisteredDRepStakeDistr``
    and ``queryStakePoolRelays`` have no ``BlockQuery`` constructor at
    ouroboros-consensus 88ae3dbc (S:123-330).
    """
    names = {p.stem for p in LEDGER_API.glob("*.cbor")}
    if not names:
        pytest.skip("cardano-ledger submodule missing")
    assert names - set(LEDGER_API_CASES) == {
        "queryConstitutionHash",
        "queryRegisteredDRepStakeDistr",
        "queryStakePoolRelays",
    }


# ---------------------------------------------------------------------------
# B. The consensus disk goldens: chain-dependent state and the ledger state
# ---------------------------------------------------------------------------


def _hfc_current(data: bytes, base: int = 0) -> tuple[int, int]:
    """The current era's payload in an HFC telescope: the last ``[bound, state]``."""
    d = VersionedDecoder(data[base:], 2)
    n = d.decode_list_len()
    for _ in range(n - 1):
        d.decode_term()
    assert d.decode_list_len() == 2
    d.decode_term()
    s, e = _span(d)
    return base + s, base + e


def _new_epoch_state(data: bytes, base: int) -> tuple[int, int]:
    """``encodeShelleyLedgerState``: ``[2, [tip, NewEpochState, transition]]`` (Ledger.hs:785-830)."""
    d = VersionedDecoder(data[base:], 2)
    assert d.decode_list_len() == 2
    assert d.decode_word() == 2
    assert d.decode_list_len() == 3
    d.decode_term()
    s, e = _span(d)
    return base + s, base + e


def _field(data: bytes, n_fields: int, index: int) -> bytes:
    """Field ``index`` of a definite ``n_fields`` record."""
    d = VersionedDecoder(data, 2)
    assert d.decode_list_len() == n_fields
    for _ in range(index):
        d.decode_term()
    s, e = _span(d)
    return data[s:e]


@pytest.mark.parametrize("era", SHELLEY_ERAS, ids=era_name)
def test_debug_chain_dep_state_is_the_disk_golden(era: CardanoEra) -> None:
    """``encode @(ChainDepState proto)``: the telescope's current state (S:910, :956)."""
    data = _read(CONSENSUS / f"cardano/disk/ChainDepState_{era_name(era)}")
    s, e = _hfc_current(data)
    value = _round_trip(era, sq.DebugChainDepState(), data[s:e])
    expected = "PraosState" if era >= CardanoEra.BABBAGE else "TPraosState"
    assert type(value).__name__ == expected


def test_debug_chain_dep_state_shelley_disk_golden() -> None:
    """``shelley/disk/ChainDepState`` is the bare ``TPraosState`` encoding."""
    _round_trip(
        CardanoEra.SHELLEY,
        sq.DebugChainDepState(),
        _read(CONSENSUS / "shelley/disk/ChainDepState"),
    )


def _disk_nes(era: CardanoEra) -> bytes:
    data = _read(CONSENSUS / f"cardano/disk/LedgerState_{era_name(era)}")
    s, _ = _hfc_current(data)
    s, e = _new_epoch_state(data, s)
    return data[s:e]


@pytest.mark.parametrize("era", SHELLEY_ERAS, ids=era_name)
def test_ledger_state_results_are_the_disk_golden(era: CardanoEra) -> None:
    """``DebugNewEpochState``, ``DebugEpochState``, ``GetAccountState`` and ``GetGovState``.

    ``toCBOR = toEraCBOR @era`` for the first two (Types.hs:163-164, 429-431);
    ``LC.toEraCBOR @era`` of ``ChainAccountState`` (S:925); ``toCBOR (GovState
    era)`` (S:920), ``ShelleyGovState`` before Conway (Shelley/Governance.hs:167-169).
    """
    nes = _disk_nes(era)
    value = _round_trip(era, sq.DebugNewEpochState(), nes)
    epoch_state = _field(nes, 7, 3)
    _round_trip(era, sq.DebugEpochState(), epoch_state)
    _round_trip(era, sq.GetAccountState(), _field(epoch_state, 4, 0))
    ledger_state = _field(epoch_state, 4, 1)
    utxo_state = _field(ledger_state, 2, 1)
    gov = _round_trip(era, sq.GetGovState(), _field(utxo_state, 6, 3))
    expected = "ConwayGovState" if era == CardanoEra.CONWAY else "ShelleyGovState"
    assert type(gov).__name__ == expected
    # GetFuturePParams: Maybe (PParams era), [] or [pp] at eraProtVerLow (S:929).
    pp = gov.cgs_cur_pparams if era == CardanoEra.CONWAY else gov.sgs_cur_pparams  # type: ignore[attr-defined]
    for future in (None, pp):
        assert (
            _decode(era, sq.GetFuturePParams(), _encode(era, sq.GetFuturePParams(), future))
            == future
        )
    assert _encode(era, sq.GetFuturePParams(), pp) == b"\x81" + _encode(
        era, sq.GetCurrentPParams(), pp
    )
    assert value.nes_el == _decode(
        era, sq.GetEpochNo(), _encode(era, sq.GetEpochNo(), value.nes_el)
    )  # type: ignore[attr-defined]


def test_debug_new_epoch_state_shelley_disk_golden() -> None:
    data = _read(CONSENSUS / "shelley/disk/LedgerState")
    s, e = _new_epoch_state(data, 0)
    _round_trip(CardanoEra.SHELLEY, sq.DebugNewEpochState(), data[s:e])


# ---------------------------------------------------------------------------
# C. The UTxO results: the era's CBOR TxOut from the compact form
# ---------------------------------------------------------------------------

TX_OUT_ERAS = {
    "shelley": (CardanoEra.SHELLEY, TxOutEra.SHELLEY),
    "allegra": (CardanoEra.ALLEGRA, TxOutEra.ALLEGRA),
    "mary": (CardanoEra.MARY, TxOutEra.MARY),
    "alonzo": (CardanoEra.ALONZO, TxOutEra.ALONZO),
    "babbage": (CardanoEra.BABBAGE, TxOutEra.BABBAGE),
    "conway": (CardanoEra.CONWAY, TxOutEra.CONWAY),
}


def _tx_outputs(data: bytes, version: int) -> list[bytes]:
    """The outputs (body key 1) of a ``tx.cbor`` golden: ``[body, witnesses, ...]``."""
    d = VersionedDecoder(data, version)
    d.decode_list_len_or_indef()
    n = d.decode_map_len_or_indef()
    for _ in range(n if n is not None else 1 << 16):
        if n is None and d.peek_token_type() is TokenType.BREAK:
            break
        if d.decode_word() == 1:
            s, e = _span(d)
            return _elements(data[s:e], version)
        d.decode_term()
    raise AssertionError("no outputs")


@pytest.mark.parametrize("name", list(TX_OUT_ERAS))
def test_utxo_results_from_the_tx_golden_outputs(name: str) -> None:
    """``ToCBOR (UTxO era)`` (S:903-904, 912): each golden output re-encodes from its compact form.

    The outputs of ``eras/<era>/impl/golden/tx.cbor`` are ``EncCBOR (TxOut era)``
    of in-memory (compact) outputs; put in vibe's compact form (``mkTxOut``) and
    written back by ``enc_tx_out_cbor`` they are the golden's bytes. They then
    form a ``UTxO`` whose ``GetUTxOWhole`` result decodes back.
    """
    era, tx_out_era = TX_OUT_ERAS[name]
    version = int(tx_out_era)
    outputs = _tx_outputs(_read(LEDGER_ERAS / name / "impl/golden/tx.cbor"), version)
    assert outputs
    compact = []
    for raw in outputs:
        out = tx_out_from_wire(decode_tx_out_bytes(raw, version), tx_out_era)
        utxo = UTxO({TxIn(bytes(32), 0): out})
        encoded = _encode(era, sq.GetUTxOWhole(), utxo)
        # {[txid, 0]: out}: a1 82 5820 <32 zero bytes> 00, then the output.
        assert encoded == b"\xa1\x82\x58\x20" + bytes(32) + b"\x00" + raw
        compact.append(out)
    utxo = UTxO({TxIn(bytes([i]) * 32, i): out for i, out in enumerate(compact)})
    for query in (
        sq.GetUTxOWhole(),
        sq.GetUTxOByTxIn(frozenset()),
        sq.GetUTxOByAddress(frozenset()),
    ):
        data = _encode(era, query, utxo)
        if tx_out_era in (TxOutEra.ALLEGRA, TxOutEra.MARY, TxOutEra.ALONZO):
            # The CBOR TxOut decoder of these eras is M7.1.15's.
            with pytest.raises(NotImplementedError, match="M7.1.15"):
                _decode(era, query, data)
        else:
            assert _decode(era, query, data) == utxo


def test_tx_golden_outputs_cover_the_compact_forms() -> None:
    """The tx goldens exercise tags 0, 1, 2 and 5 and multi-asset values.

    Tags 3 and 4 appear in no vendored golden output:
    :func:`test_inline_datum_and_hash32_outputs_structure` covers them.
    """
    tags: set[int] = set()
    multi = False
    for name, (_, tx_out_era) in TX_OUT_ERAS.items():
        version = int(tx_out_era)
        for raw in _tx_outputs(_read(LEDGER_ERAS / name / "impl/golden/tx.cbor"), version):
            out = tx_out_from_wire(decode_tx_out_bytes(raw, version), tx_out_era)
            tags.add(out.tag)
            multi |= bool(out.value(tx_out_era)[1])
    assert multi
    assert tags == {0, 1, 2, 5}, tags


def test_inline_datum_and_hash32_outputs_structure() -> None:
    """Tags 4 and 3: no golden, so the bytes follow the Haskell instances (structure only).

    ``TxOutCompactDatum addr cv d -> encodeTxOut addr cv (Datum d) SNothing``
    (Babbage/TxOut.hs:517, 594-608): ``{0: addr, 1: value, 2: [1, #6.24(bytes)]}``;
    ``TxOut_AddrHash28_AdaOnly_DataHash32`` is a ``TxOutCompactDH`` (:518):
    ``[addr, coin, dataHash]``, the address rebuilt by ``decodeAddress28``.
    """
    base = bytes([0x00]) + b"\x11" * 28 + b"\x22" * 28  # base address, key/key, testnet
    datum = b"\xd8\x79\x80"  # Constr 0 []
    out = mk_tx_out(base, 7, datum=InlineDatum(datum), era=TxOutEra.CONWAY)
    assert out.tag == 4
    data = _encode(CardanoEra.CONWAY, sq.GetUTxOWhole(), UTxO({TxIn(bytes(32), 0): out}))
    expected_out = b"\xa3\x00\x58\x39" + base + b"\x01\x07\x02\x82\x01\xd8\x18\x43" + datum
    assert data.endswith(expected_out)
    dh = bytes(range(32))
    out3 = mk_tx_out(base, 7, datum=DatumHash(dh), era=TxOutEra.CONWAY)
    assert out3.tag == 3
    data3 = _encode(CardanoEra.CONWAY, sq.GetUTxOWhole(), UTxO({TxIn(bytes(32), 0): out3}))
    assert data3.endswith(b"\x83\x58\x39" + base + b"\x07\x58\x20" + dh)
    for blob, value in ((data, out), (data3, out3)):
        assert _decode(CardanoEra.CONWAY, sq.GetUTxOWhole(), blob) == UTxO(
            {TxIn(bytes(32), 0): value}
        )


def test_utxo_map_is_ascending_tx_in() -> None:
    """``encodeMap`` in ``Ord TxIn`` (id, then index): structure of the ``Map TxIn TxOut`` codec."""
    nes = nes_codec.decode_new_epoch_state(_disk_nes(CardanoEra.CONWAY), nes_codec.CONWAY)
    (out,) = nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo.values()
    keys = [TxIn(b"\x02" * 32, 0), TxIn(b"\x01" * 32, 7), TxIn(b"\x01" * 32, 3)]
    data = _encode(CardanoEra.CONWAY, sq.GetUTxOWhole(), UTxO(dict.fromkeys(keys, out)))
    d = VersionedDecoder(data, 9)
    assert d.decode_map_len() == 3
    seen = []
    for _ in range(3):
        d.decode_list_len()
        seen.append((d.decode_bytes(), d.decode_word()))
        d.decode_term()
    assert seen == [(b"\x01" * 32, 3), (b"\x01" * 32, 7), (b"\x02" * 32, 0)]


# ---------------------------------------------------------------------------
# D. Structure only: no vendored golden carries these results
# ---------------------------------------------------------------------------


def test_get_cbor_is_tag_24_of_the_inner_result() -> None:
    """``encode (Serialised bs) = encodeTag 24 <> encodeBytes bs`` (Block.hs:495-504).

    The result is the wrapped query's own result bytes; decoding returns them
    unparsed. A tag other than 24 fails with Haskell's text.
    """
    inner = _encode(CardanoEra.CONWAY, sq.GetEpochNo(), 300)
    query = sq.GetCBOR(sq.GetEpochNo())
    data = _encode(CardanoEra.CONWAY, query, inner)
    assert data == b"\xd8\x18\x43" + inner
    assert _decode(CardanoEra.CONWAY, query, data) == inner
    with pytest.raises(DecoderErrorDeserialiseFailure) as excinfo:
        _decode(CardanoEra.CONWAY, query, b"\xd8\x19\x43" + inner)
    assert excinfo.value.message == "expected tag 24 (CBOR-in-CBOR)"


def test_get_stake_pools_is_a_plain_set() -> None:
    """``toCBOR (Set (KeyHash StakePool))``: cardano-binary ``encodeSetSkel`` (ToCBOR.hs:779-808).

    Tag 258, a definite array in ascending order, at every era (version 0);
    the decoder (``decodeSetSkel``) refuses another order or a duplicate.
    """
    a, b = b"\x01" * 28, b"\x02" * 28
    expected = b"\xd9\x01\x02\x82\x58\x1c" + a + b"\x58\x1c" + b
    for era in SHELLEY_ERAS:
        assert _encode(era, sq.GetStakePools(), frozenset({b, a})) == expected
        assert _decode(era, sq.GetStakePools(), expected) == frozenset({a, b})
    head = b"\xd9\x01\x02\x82\x58\x1c"
    for bad in (head + b + b"\x58\x1c" + a, head + a + b"\x58\x1c" + a):
        with pytest.raises(DecoderErrorDeserialiseFailure) as excinfo:
            _decode(CardanoEra.CONWAY, sq.GetStakePools(), bad)
        assert isinstance(excinfo.value.__cause__, DecoderErrorCanonicityViolation)
        assert excinfo.value.__cause__.label == "Set"


ZERO = Coin(0)


def _default_reward_provenance() -> RewardProvenance:
    """``def :: RewardProvenance`` (RewardProvenance.hs:139-158): zeros and empty maps."""
    return RewardProvenance(
        0, BlocksMade(), ZERO, ZERO, ZERO, ZERO, ZERO, 0, Fraction(0), 0, Fraction(0),
        ZERO, ZERO, ZERO, {}, {},
    )  # fmt: skip


def test_reward_provenance_default_structure() -> None:
    """``Rec RewardProvenance`` of 16 ``To`` fields at ``eraProtVerLow`` (RewardProvenance.hs:273-313).

    ``def``: ``Word64`` 0, ``BlocksMade`` ``{}``, five coins, ``Integer`` 0, the
    ``Rational`` 0 (``[0, 1]``, tag 30 from version 9), ``Integer`` 0, the
    ``Rational`` 0, three coins, two empty maps.
    """
    rp = _default_reward_provenance()
    for era, rational in (
        (CardanoEra.SHELLEY, b"\x82\x00\x01"),
        (CardanoEra.CONWAY, b"\xd8\x1e\x82\x00\x01"),
    ):
        data = _encode(era, sq.GetRewardProvenance(), rp)
        assert (
            data
            == b"\x90\x00\xa0"
            + b"\x00" * 6
            + rational
            + b"\x00"
            + rational
            + b"\x00" * 3
            + b"\xa0\xa0"
        )
        assert _decode(era, sq.GetRewardProvenance(), data) == rp
    # RecD: 17 elements, all 16 fields present plus one, fails on the length.
    data = _encode(CardanoEra.CONWAY, sq.GetRewardProvenance(), rp)
    _assert_record_size(sq.GetRewardProvenance(), b"\x91" + data[1:] + b"\x00", 16, 17)


def _example_pool_params():  # type: ignore[no-untyped-def]
    raw = _elements(_read(LEDGER_API / "queryPoolParameters.cbor"), 11)[1]
    params = _decode(CardanoEra.CONWAY, sq.GetStakePoolParams(frozenset()), raw)
    return next(iter(params.values()))  # type: ignore[attr-defined]


def test_reward_provenance_round_trips() -> None:
    """A full ``RewardProvenance``: pools (``RewardProvenancePool``, 10 fields) and desirabilities."""
    pool = RewardProvenancePool(
        3, Fraction(1, 3), Fraction(2, 7), Coin(5), _example_pool_params(), Fraction(1, 2),
        Coin(9), Fraction(5, 4), Coin(11), Coin(12),
    )  # fmt: skip
    rp = RewardProvenance(
        432000, BlocksMade({H28: 4}), Coin(1), Coin(2), Coin(3), Coin(4), Coin(5), -1,
        Fraction(1, 2), 21600, Fraction(3, 5), Coin(6), Coin(7), Coin(8),
        {H28: pool}, {H28: Desirability(0.5, 1.25)},
    )  # fmt: skip
    for era in SHELLEY_ERAS:
        data = _encode(era, sq.GetRewardProvenance(), rp)
        assert _decode(era, sq.GetRewardProvenance(), data) == rp
    # Desirability: [encodeDouble, encodeDouble], 8-byte floats (cborg TkFloat64).
    data = _encode(CardanoEra.CONWAY, sq.GetRewardProvenance(), rp)
    assert data.endswith(
        b"\xa1\x58\x1c" + H28 + b"\x82\xfb\x3f\xe0" + bytes(6) + b"\xfb\x3f\xf4" + bytes(6)
    )


def test_reward_info_pools_structure() -> None:
    """``(RewardParams, Map (KeyHash StakePool) RewardInfoPool)`` (Wallet.hs:406-444).

    ``[[nOpt, a0, rPot, totalStake], {pool: [stake, pledge, ownerStake, cost,
    margin, performance]}]``: ``a0``/``margin`` tag 30 ``[n, d]`` (the
    ``BoundedRatio`` codec), the performance ``encodeDouble``.
    """
    a0 = NonNegativeInterval.bound_rational(Fraction(3, 10))
    margin = UnitInterval.bound_rational(Fraction(1, 20))
    assert a0 is not None and margin is not None
    params = RewardParams(500, a0, Coin(1000), Coin(2000))
    info = RewardInfoPool(Coin(1), Coin(2), Coin(3), Coin(340), margin, 1.0)
    result = (params, {H28: info})
    data = _encode(CardanoEra.CONWAY, sq.GetRewardInfoPools(), result)
    assert data == (
        b"\x82\x84\x19\x01\xf4\xd8\x1e\x82\x03\x0a\x19\x03\xe8\x19\x07\xd0"
        + b"\xa1\x58\x1c"
        + H28
        + b"\x86\x01\x02\x03\x19\x01\x54\xd8\x1e\x82\x01\x14\xfb\x3f\xf0"
        + bytes(6)
    )
    for era in SHELLEY_ERAS:
        assert (
            _decode(era, sq.GetRewardInfoPools(), _encode(era, sq.GetRewardInfoPools(), result))
            == result
        )
    # RecD: a 7-element array, all six fields present plus one, fails on its length
    # ("Record RecD", Coders.hs:482) before any field is read.
    _assert_record_size(
        sq.GetRewardInfoPools(), data.replace(b"\x86\x01", b"\x87\x01", 1) + b"\x00", 6, 7
    )
    # RewardParams is RecD too: a 5-element array with an extra trailing field.
    _assert_record_size(
        sq.GetRewardInfoPools(), b"\x82\x85" + data[2:16] + b"\x00" + data[16:], 4, 5
    )


def _assert_record_size(query: object, bad: bytes, fields: int, length: int) -> None:
    """``matchSize ("Record RecD") n fields`` (Decoder.hs:644-658, 1358-1366): the array's ``n`` first."""
    with pytest.raises(DecoderErrorDeserialiseFailure) as excinfo:
        _decode(CardanoEra.CONWAY, query, bad)
    cause = excinfo.value.__cause__
    assert isinstance(cause, DecoderErrorSizeMismatch), repr(cause)
    assert cause.label == "Record RecD"
    assert (cause.expected, cause.actual) == (length, fields)


def test_reward_info_pools_pair_is_definite_below_12() -> None:
    """``decCBOR (a, b) = decodeTuple 2`` (DecCBOR.hs:297-309): ``decodeListLenOf 2`` below 12.

    At every Shelley-based era's ``eraProtVerLow`` (2 to 9) an indefinite pair is refused.
    """
    params = RewardParams(1, NonNegativeInterval.bound_rational(Fraction(0)), ZERO, ZERO)  # type: ignore[arg-type]
    data = _encode(CardanoEra.CONWAY, sq.GetRewardInfoPools(), (params, {}))
    assert data[0] == 0x82
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(CardanoEra.CONWAY, sq.GetRewardInfoPools(), b"\x9f" + data[1:] + b"\xff")


def test_reward_params_n_opt_is_a_word16() -> None:
    """``nOpt`` is a ``Word16`` (Wallet.hs:298-308, 406-422): 65535 passes, 65536 is refused both ways."""
    a0 = NonNegativeInterval.bound_rational(Fraction(0))
    assert a0 is not None
    top = (RewardParams(2**16 - 1, a0, ZERO, ZERO), {})
    data = _encode(CardanoEra.CONWAY, sq.GetRewardInfoPools(), top)
    assert data[:5] == b"\x82\x84\x19\xff\xff"
    assert _decode(CardanoEra.CONWAY, sq.GetRewardInfoPools(), data) == top
    with pytest.raises(ValueError, match="Word16"):
        _encode(
            CardanoEra.CONWAY, sq.GetRewardInfoPools(), (RewardParams(2**16, a0, ZERO, ZERO), {})
        )
    over = b"\x82\x84\x1a\x00\x01\x00\x00" + data[5:]
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _decode(CardanoEra.CONWAY, sq.GetRewardInfoPools(), over)


def test_reward_info_pool_nan_performance_is_canonical() -> None:
    """``encodeDouble`` of a NaN is cborg's canonical NaN, the half float ``f9 7e00``.

    cborg ``doubleMP`` (Codec/CBOR/Write.hs:593-595), as ``Encoder.encode_double``;
    cborg is not vendored, so this is transcribed.
    """
    margin = UnitInterval.bound_rational(Fraction(0))
    a0 = NonNegativeInterval.bound_rational(Fraction(0))
    assert margin is not None and a0 is not None
    info = RewardInfoPool(ZERO, ZERO, ZERO, ZERO, margin, float("nan"))
    data = _encode(
        CardanoEra.CONWAY, sq.GetRewardInfoPools(), (RewardParams(0, a0, ZERO, ZERO), {H28: info})
    )
    assert data.endswith(b"\x86\x00\x00\x00\x00\xd8\x1e\x82\x00\x01\xf9\x7e\x00")


# ---------------------------------------------------------------------------
# E. The Conway-only constructors and the wrong types
# ---------------------------------------------------------------------------

CONWAY_ONLY: tuple[Callable[[], object], ...] = (
    sq.GetConstitution,
    lambda: sq.GetDRepState(frozenset()),
    lambda: sq.GetDRepStakeDistr(frozenset()),
    lambda: sq.GetCommitteeMembersState(frozenset(), frozenset(), frozenset()),
    lambda: sq.GetFilteredVoteDelegatees(frozenset()),
    lambda: sq.GetSPOStakeDistr(frozenset()),
    lambda: sq.GetProposals(frozenset()),
    sq.GetRatifyState,
    lambda: sq.QueryStakePoolDefaultVote(H28),
    lambda: sq.GetDRepDelegations(frozenset()),
)


@pytest.mark.parametrize("make", CONWAY_ONLY, ids=lambda m: type(m()).__name__)
def test_conway_only_results_do_not_exist_before_conway(make: Callable[[], object]) -> None:
    """``CG.ConwayEraGov era`` (S:227-331): no such query, so no result, before Conway."""
    query = make()
    for era in SHELLEY_ERAS[:-1]:
        with pytest.raises(TypeError, match="Conway-only"):
            _encode(era, query, {})
        d = VersionedDecoder(b"\xa0", MIN_VERSION)
        with pytest.raises(TypeError, match="Conway-only"):
            sqr.decode_shelley_result(d, V15, era, query)  # type: ignore[arg-type]
        assert d.offset() == 0


def test_wrong_result_types_are_refused() -> None:
    with pytest.raises(TypeError, match="GetCBOR result must be"):
        _encode(CardanoEra.CONWAY, sq.GetCBOR(sq.GetEpochNo()), 300)
    with pytest.raises(TypeError, match="GetUTxOWhole result must be"):
        _encode(CardanoEra.CONWAY, sq.GetUTxOWhole(), {})
    with pytest.raises(TypeError, match="DebugChainDepState result must be"):
        _encode(CardanoEra.CONWAY, sq.DebugChainDepState(), None)
    with pytest.raises(TypeError, match="GetGovState result must be"):
        _encode(CardanoEra.SHELLEY, sq.GetGovState(), None)
