"""The hard fork ``matchTx`` re-decode over the real ``GenTx`` codecs, and the HFC tx measures.

m7.8.9a ported ``matchTx`` over a stub codec registry; m7.8.9c (BHFC-M2,
LTX-2) replaced the stub with the real per-era ``GenTx`` codecs of
``vibe.cardano.serialization.gentx``. Every expectation is transcribed from
the Haskell node (ouroboros-consensus 88ae3dbc, cardano-ledger 8af7a3a9) or
checked against bytes it wrote:

* ``matchTx`` (``HardFork/Combinator/InjectTxs.hs:215-247``): a tx of the
  ledger's era is taken as is (``Right m``, :223); one of another era is
  serialised with its own era's ``toCBOR`` (``ser``, :239) and decoded with
  the ledger era's ``fromCBOR`` (``de``, :243-247). ``Left _`` or bytes left
  over give ``Nothing``, and so the ``MismatchEraInfo`` (tx era first, ledger
  era second, :228-232).
* The cross-era cases are the vendored ``CardanoNodeToNodeVersion2/GenTx_*``
  goldens (written by Haskell's ``toCBOR``, so ``ser`` is their payload byte
  for byte) and Babbage/Alonzo goldens with one field Conway's body decoder
  refuses added. Their verdicts are frozen in :data:`CONWAY_VERDICTS` /
  :data:`BABBAGE_VERDICTS` from the Haskell sources named per row, and the
  oracle test :func:`test_the_frozen_verdicts_are_the_live_oracle_s` checks the
  frozen table against the ledger oracle (``decode`` op, kind ``tx``, at the
  ledger era's ``eraProtVerLow``). That check needs the pinned e4 image, so it
  skips in CI, and no record of its answers is committed, so in CI the tables
  rest on the Haskell sources alone (M7.0.15 holds off freezing its answers: that
  needs an oracle run).
* ``applyHelper`` (``HardFork/Combinator/Mempool.hs:490-557``) and the HFC
  ``txMeasurePhase1``/``txMeasurePhase2`` (Mempool.hs:357-435) all start with
  ``matchTx``; ``Left`` is ``HardForkApplyTxErrWrongEra``, raised before any era
  code; the matched era's ``ApplyTxErr`` is ``HardForkApplyTxErrFromEra``.
* The ticked telescopes are the Haskell ``disk/LedgerState_*`` goldens and the
  shape is the N2C ``LedgerConfig`` golden.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import MIN_VERSION, DecoderErrorDeserialiseFailure
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.hardfork.cardano import can_hard_fork as chf
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.consensus.hardfork.combinator import inject_txs as itx
from vibe.cardano.consensus.hardfork.combinator import mempool as hfm
from vibe.cardano.consensus.hardfork.combinator.state import encode_either_mismatch
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    TrivialTxMeasurePhase2,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.consensus.shelley.mempool import AlonzoMeasure, ExUnitsNatural, RefScriptSize
from vibe.cardano.serialization import gentx as g
from vibe.cardano.serialization.cardano_block import decode_serialised, encode_serialised
from vibe.cardano.serialization.gentx import GenTx
from vibe.cardano.serialization.ns import encode_ns

from .test_hfc_wrong_era import GOLD, _cfg, _mismatch, _no_right, _read, _ticked_ledger, _tx

pytestmark = pytest.mark.golden

SRC = Path(__file__).resolve().parents[2] / "src"
N2N = GOLD / "CardanoNodeToNodeVersion2"
ALONZO, BABBAGE, CONWAY = int(CardanoEra.ALONZO), int(CardanoEra.BABBAGE), int(CardanoEra.CONWAY)
DO_NOT_INTERVENE = WhetherToIntervene.DO_NOT_INTERVENE
ERA_GOLDENS = {
    "Shelley": 1,
    "Allegra": 2,
    "Mary": 3,
    "Alonzo": 4,
    "Babbage": 5,
    "Conway": 6,
    "Dijkstra": DIJKSTRA_ERA_INDEX,
}

#: ``encodeEitherMismatch`` of ``[[5,"Babbage"],[6,"Conway"]]`` (Serialisation/Common.hs:551-556).
WRONG_ERA_BABBAGE_ON_CONWAY = bytes.fromhex("8282056742616262616765820666436f6e776179")
#: ``[[6,"Conway"],[5,"Babbage"]]``.
WRONG_ERA_CONWAY_ON_BABBAGE = bytes.fromhex("82820666436f6e77617982056742616262616765")

# ---------------------------------------------------------------------------
# The cross-era cases: GenTx goldens and one-field mutants
# ---------------------------------------------------------------------------


def golden_payload(name: str) -> bytes:
    """The tag-24 contents of ``GenTx_<name>``: Haskell's ``toCBOR`` of the era tx."""
    raw = _read(N2N / f"GenTx_{name}")

    def payload(d: Any) -> bytes:
        assert d.decode_list_len() == 2
        d.decode_word()
        return decode_serialised(d)

    return decode_full(MIN_VERSION, "NS GenTx", payload, raw)


def with_body_field(tx_bytes: bytes, field: bytes) -> bytes:
    """``tx_bytes`` with one more body entry (``field`` = key and value CBOR) appended.

    The golden bodies are small definite maps (``0xa0 | n``, ``n < 23``); every
    other byte is kept, so the witnesses and auxiliary data are untouched.
    """
    r = CborReader(tx_bytes)
    r.decode_list_len()
    start = r.offset()
    r.skip_term()
    end = r.offset()
    head = tx_bytes[start]
    assert head & 0xE0 == 0xA0 and (head & 0x1F) < 23, hex(head)
    return (
        tx_bytes[:start] + bytes([head + 1]) + tx_bytes[start + 1 : end] + field + tx_bytes[end:]
    )


def case_payload(case: str) -> tuple[int, bytes]:
    """``(era index, tx bytes)`` of a case: ``"<Era>"`` or ``"<Era>+<field hex>"``."""
    name, _, field = case.partition("+")
    data = golden_payload(name)
    return ERA_GOLDENS[name], with_body_field(data, bytes.fromhex(field)) if field else data


def case_gentx(case: str) -> GenTx:
    """The case decoded as vibe's ``GenTx`` of its own era (``decode_gentx`` of ``[i, tag24]``)."""
    era, data = case_payload(case)
    return decode_full(
        MIN_VERSION, "GenTx", g.decode_gentx, encode_ns(era, encode_serialised(data))
    )


#: Whether Haskell's Conway ``fromCBOR`` (``eraDecoder @ConwayEra``, ``eraProtVerLow`` 9)
#: decodes each case's ``ser``. Sources (cardano-ledger 8af7a3a9):
#: ``C`` = eras/conway/impl/src/Cardano/Ledger/Conway/TxBody.hs, the ``SparseKeyed``
#: body decoder (:182-262); ``B`` = eras/babbage/impl/src/Cardano/Ledger/Babbage/TxBody.hs
#: (:535-558); ``A`` = eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs, the tx decoder
#: that takes 3 or 4 items (:587-604).
CONWAY_VERDICTS = {
    # The Examples txs (Test.Consensus.Cardano.Examples) carry body keys 0-3 only, all
    # ``field``/``ofield`` in C:192-198; a 3-item Shelley-family tx is A's 3-item form.
    "Shelley": True,
    "Allegra": True,
    "Mary": True,
    "Alonzo": True,
    "Babbage": True,
    "Conway": True,
    # Dijkstra's Example omits isValid (``OmitC``), a 3-item tx A:587-604 takes.
    "Dijkstra": True,
    # 5 = withdrawals: B:547 ``field``; C:205-210 ``fieldGuarded (emptyFailure "Withdrawals"
    # "non-empty")``.
    "Babbage+05a0": False,
    # 14 = required signers: B:556 ``field``; C:229-234 ``emptyFailure "Required Signer Hashes"``.
    "Babbage+0e80": False,
    # 9 = mint: B:554 ``field``; C:216-221 ``emptyFailure "Mint"``.
    "Babbage+09a0": False,
    # Alonzo's body decoder takes an empty withdrawals map too (Alonzo/TxBody.hs ``field``).
    "Alonzo+05a0": False,
}

#: The same at Babbage's ``eraProtVerLow`` (7). The Conway Example's inputs are a
#: tag-258 set, which ``decodeSet`` refuses below version 9 ("set tag 258 is not
#: permitted", cardano-ledger-binary src/Cardano/Ledger/Binary/Decoding/Decoder.hs:935-951).
BABBAGE_VERDICTS = {
    "Conway": False,
    "Babbage": True,
    "Babbage+05a0": True,
}


def _matched_era(case: str, ledger: str) -> bool:
    got = itx.match_tx(case_gentx(case), _ticked_ledger(ledger).per_era)
    return not isinstance(got, MismatchEraInfo)


@pytest.mark.parametrize(("case", "decodes"), sorted(CONWAY_VERDICTS.items()))
def test_match_tx_at_conway_is_haskells_decode(case: str, decodes: bool) -> None:
    """``de`` in the Conway era of each case: ``Just v`` re-decodes, ``Nothing`` is ``WrongEra``."""
    tx = case_gentx(case)
    got = itx.match_tx(tx, _ticked_ledger("Conway").per_era)
    if decodes:
        assert isinstance(got, GenTx) and got.era_index == CONWAY
        # The body keeps its bytes, so the TxId does not change (txIdTx, Core.hs:671-672).
        assert got.tx_id == tx.tx_id
        if tx.era_index == CONWAY:
            assert got is tx
    else:
        assert got == _mismatch(tx.era_index, CONWAY)
        if tx.era_index == BABBAGE:
            assert encode_either_mismatch(_no_right, got) == WRONG_ERA_BABBAGE_ON_CONWAY


@pytest.mark.parametrize(("case", "decodes"), sorted(BABBAGE_VERDICTS.items()))
def test_match_tx_at_babbage_is_haskells_decode(case: str, decodes: bool) -> None:
    """A *later* era's tx is decoded again too (the ledger tip retracted, InjectTxs.hs:226-247)."""
    got = itx.match_tx(case_gentx(case), _ticked_ledger("Babbage").per_era)
    if decodes:
        assert isinstance(got, GenTx) and got.era_index == BABBAGE
    else:
        assert got == _mismatch(CONWAY, BABBAGE)
        assert encode_either_mismatch(_no_right, got) == WRONG_ERA_CONWAY_ON_BABBAGE


#: The e4 ledger oracle (``vibe-node/ledger-oracle:11.2.4-e4``) the frozen tables were checked with.
PINNED_IMAGE = "sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f"


@pytest.mark.oracle
def test_the_frozen_verdicts_are_the_live_oracle_s() -> None:
    """Haskell's own decode of every case's ``ser``, at each ledger era's ``eraProtVerLow``.

    The ``decode`` op with kind ``tx`` is ``decodeFullAnnotator`` of ``Tx TopTx era`` at
    ``eraProtVerLow`` (``infra/ledger-oracle``), which is what the ledger era's ``fromCBOR``
    runs inside ``unwrapCBORinCBOR`` (Shelley/Ledger/Mempool.hs:285-290). Skips without
    the pinned image (``VIBE_LEDGER_ORACLE_IMAGE``).
    """
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or image_id(DEFAULT_IMAGE) != PINNED_IMAGE:
        pytest.skip(f"the e4 ledger oracle image is not {DEFAULT_IMAGE}")
    assert is_pinned(PINNED_IMAGE)
    tables = {"conway": CONWAY_VERDICTS, "babbage": BABBAGE_VERDICTS}
    with SubprocessLedgerOracle() as oracle:
        live = {
            era: {
                case: oracle.decode_detailed("tx", case_payload(case)[1], era=era).ok for case in t
            }
            for era, t in tables.items()
        }
    assert live == tables
    assert {c: _matched_era(c, "Conway") for c in CONWAY_VERDICTS} == CONWAY_VERDICTS
    assert {c: _matched_era(c, "Babbage") for c in BABBAGE_VERDICTS} == BABBAGE_VERDICTS


def test_ser_is_the_golden_payload() -> None:
    """``ser`` (``toCBOR`` in the tx's own era) of every golden is the bytes Haskell wrote."""
    for name in ERA_GOLDENS:
        tx = case_gentx(name)
        assert decode_full(MIN_VERSION, "x", decode_serialised, g.encode_gentx_payload(tx)) == (
            golden_payload(name)
        ), name


def test_same_era_tx_never_touches_a_codec(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Right m`` of ``matchTelescope``: no ``ser``/``de`` at all (InjectTxs.hs:223)."""
    tx = case_gentx("Conway")

    def must_not_run(*_a: Any) -> Any:
        raise AssertionError("no codec for a same-era tx")

    monkeypatch.setattr(itx, "rematch_gentx", must_not_run)
    assert itx.match_tx(tx, _ticked_ledger("Conway").per_era) is tx


@pytest.mark.parametrize(("ledger", "tx_era"), [("Byron", 1), ("Shelley", 0)])
def test_byron_shelley_boundary_needs_no_codec(
    monkeypatch: pytest.MonkeyPatch, ledger: str, tx_era: int
) -> None:
    """A Byron ``MempoolPayload`` and a tag-24 Shelley-based tx never decode as each other."""

    def must_not_run(*_a: Any) -> Any:
        raise AssertionError("no codec across the Byron boundary")

    monkeypatch.setattr(g, "encode_gentx_payload", must_not_run)
    monkeypatch.setattr(g, "decode_gentx_in_era", must_not_run)
    got = itx.match_tx(_tx(tx_era), _ticked_ledger(ledger).per_era)
    assert got == _mismatch(tx_era, 1 - tx_era)


def test_a_decode_that_yields_another_era_is_a_codec_bug(monkeypatch: pytest.MonkeyPatch) -> None:
    """``fromCBOR`` of the ledger era always yields that era's ``GenTx``; anything else is a bug."""
    monkeypatch.setattr(itx, "rematch_gentx", lambda tx, _era: tx)
    with pytest.raises(RuntimeError, match="codec bug"):
        itx.match_tx(case_gentx("Babbage"), _ticked_ledger("Conway").per_era)


def test_only_a_decoder_error_is_wrong_era(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Left DeserialiseFailure`` is ``Nothing``; any other exception is a bug, not a verdict."""
    tx = case_gentx("Babbage")

    def deserialise_failure(_era: int, _d: Any) -> GenTx:
        raise DecoderErrorDeserialiseFailure("GenTx", 0, "end of input")

    monkeypatch.setattr(g, "decode_gentx_in_era", deserialise_failure)
    assert itx.match_tx(tx, _ticked_ledger("Conway").per_era) == _mismatch(BABBAGE, CONWAY)

    def boom(_era: int, _d: Any) -> GenTx:
        raise RuntimeError("codec bug")

    monkeypatch.setattr(g, "decode_gentx_in_era", boom)
    with pytest.raises(RuntimeError, match="codec bug"):
        itx.match_tx(tx, _ticked_ledger("Conway").per_era)


def test_the_stub_registry_is_gone() -> None:
    """m7.8.9c deleted the m7.8.9a stub (``GenTxEraCodec`` and its override)."""
    for name in (
        "GenTxEraCodec",
        "_REAL_GENTX_ERA_CODECS",
        "_GENTX_ERA_CODEC_OVERRIDES",
        "with_gentx_era_codecs",
        "gentx_era_codec",
    ):
        assert not hasattr(itx, name), name


# ---------------------------------------------------------------------------
# The era table: fakes for the tests
# ---------------------------------------------------------------------------


class FakeEra:
    """A stand-in ``EraLedgerSupportsMempool`` that records every call."""

    def __init__(self, **impl: Callable[..., Any]) -> None:
        self.impl = impl
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("__"):
            raise AttributeError(name)

        def method(*args: Any) -> Any:
            self.calls.append((name, args))
            if name not in self.impl:
                raise AssertionError(f"{name} of the fake era must not be called")
            return self.impl[name](*args)

        return method


def _never(*_a: Any) -> Any:
    raise AssertionError("must not run")


def test_era_table_holds_the_m7_8_9b_instances() -> None:
    """Byron is DEFER-LOW and Dijkstra the upgrade track; Shelley..Babbage are m7.8.9b's
    fail-closed entries and Conway its ``ConwayLedgerSupportsMempool``, registered on first
    use (m7.8.9d). Anything else is not a ``CardanoEras`` index.
    """
    from vibe.cardano.consensus.shelley.mempool import (
        CONWAY_LEDGER_SUPPORTS_MEMPOOL,
        PreConwayLedgerSupportsMempool,
    )

    with pytest.raises(ByronBlockNotSupported):
        hfm.era_ledger_supports_mempool(0)
    with pytest.raises(UnsupportedEra):
        hfm.era_ledger_supports_mempool(DIJKSTRA_ERA_INDEX)
    for i in range(1, 6):
        entry = hfm.era_ledger_supports_mempool(i)
        assert isinstance(entry, PreConwayLedgerSupportsMempool)
        assert int(entry.era) == i
    assert hfm.era_ledger_supports_mempool(CONWAY) is CONWAY_LEDGER_SUPPORTS_MEMPOOL
    with pytest.raises(ValueError, match="CardanoEras"):
        hfm.era_ledger_supports_mempool(DIJKSTRA_ERA_INDEX + 1)


def test_with_era_ledger_supports_mempool_is_scoped() -> None:
    outer_b, outer_c, inner_c = FakeEra(), FakeEra(), FakeEra()
    with hfm.with_era_ledger_supports_mempool({BABBAGE: outer_b, CONWAY: outer_c}):
        assert hfm.era_ledger_supports_mempool(CONWAY) is outer_c
        with hfm.with_era_ledger_supports_mempool({CONWAY: inner_c}):
            assert hfm.era_ledger_supports_mempool(CONWAY) is inner_c
            assert hfm.era_ledger_supports_mempool(BABBAGE) is outer_b
        assert hfm.era_ledger_supports_mempool(CONWAY) is outer_c
    from vibe.cardano.consensus.shelley.mempool import CONWAY_LEDGER_SUPPORTS_MEMPOOL

    assert hfm.era_ledger_supports_mempool(CONWAY) is CONWAY_LEDGER_SUPPORTS_MEMPOOL


def test_with_era_ledger_supports_mempool_is_never_used_from_src() -> None:
    """The fakes reach the HFC only through tests, never through a live path."""
    names = {"with_era_ledger_supports_mempool", "_ERA_MEMPOOL_OVERRIDES"}
    hits = []
    for path in SRC.rglob("*.py"):
        if path.name == "mempool.py" and path.parent.name == "combinator":
            continue
        text = path.read_text()
        if not any(n in text for n in names):
            continue
        for node in ast.walk(ast.parse(text)):
            found = {getattr(node, "attr", None), getattr(node, "id", None)}
            if isinstance(node, ast.alias):
                found.add(node.name)
            if found & names:
                hits.append(str(path.relative_to(SRC)))
    assert hits == []


# ---------------------------------------------------------------------------
# applyTx: matchTx, then the era's applyTx (BHFC-M2)
# ---------------------------------------------------------------------------


def test_apply_tx_of_a_babbage_tx_that_does_not_decode_as_conway_is_wrong_era() -> None:
    """``de``'s ``Left _`` → ``Nothing`` → ``WrongEra`` before any era code (Mempool.hs:496-497)."""
    conway = FakeEra()
    with hfm.with_era_ledger_supports_mempool({CONWAY: conway}):
        with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
            hfm.apply_tx(
                _cfg(), DO_NOT_INTERVENE, 0, case_gentx("Babbage+05a0"), _ticked_ledger("Conway")
            )
    left, right = hfm.hard_fork_apply_tx_err_to_either(ei.value)
    assert right is None
    assert encode_either_mismatch(_no_right, left) == WRONG_ERA_BABBAGE_ON_CONWAY
    assert conway.calls == []


@pytest.mark.parametrize("name", ["Shelley", "Babbage", "Dijkstra"])
def test_apply_tx_of_a_redecoded_tx_reaches_the_conway_apply_tx(name: str) -> None:
    """``Just v`` → the ledger era's ``applyTx lcfg wti slot v st`` (Mempool.hs:549-557),
    its validated tx injected (``injectValidatedGenTx``, :610-616), the state's
    current era replaced and ``TransitionInfo`` kept.
    """
    st, cfg = _ticked_ledger("Conway"), _cfg()
    conway = FakeEra(apply_tx=lambda *_a: ("st'", "vtx"))
    tx = case_gentx(name)
    with hfm.with_era_ledger_supports_mempool({CONWAY: conway}):
        new, vtx = hfm.apply_tx(cfg, DO_NOT_INTERVENE, 17, tx, st)
    assert vtx == hfm.HardForkValidatedGenTx(CONWAY, "vtx")
    ((method, (lcfg, wti, slot, era_tx, era_st)),) = conway.calls
    assert method == "apply_tx" and (wti, slot) == (DO_NOT_INTERVENE, 17)
    # ``completeLedgerConfig'' ei`` of a config that is not Byron's or Shelley's is ``id``
    # (PartialConfig.hs:79-106), so the era gets its own per-era entry.
    assert lcfg is cfg.per_era[CONWAY]
    assert era_tx.era_index == CONWAY and era_tx.tx_id == tx.tx_id
    assert era_st is st.per_era.current.current_state
    assert new.transition == st.transition and new.per_era.past == st.per_era.past
    assert new.per_era.current.current_state == "st'"


def test_apply_tx_wraps_the_era_error() -> None:
    def rejects(*_a: Any) -> Any:
        raise ApplyTxErrException("era error")

    with hfm.with_era_ledger_supports_mempool({CONWAY: FakeEra(apply_tx=rejects)}):
        with pytest.raises(hfm.HardForkApplyTxErrFromEra) as ei:
            hfm.apply_tx(
                _cfg(), DO_NOT_INTERVENE, 0, case_gentx("Conway"), _ticked_ledger("Conway")
            )
    assert (ei.value.era, ei.value.error) == (CardanoEra.CONWAY, "era error")
    assert isinstance(ei.value.__cause__, ApplyTxErrException)


def test_apply_tx_of_an_unported_era_is_no_verdict() -> None:
    """A pre-Conway ledger's entry fails closed (DEFER-LOW): the era's ``MempoolFailClosed``
    inside ``HardForkApplyTxErrFromEra``, never an era ``ApplyTxError``; Byron raises.
    """
    from vibe.cardano.mempool.node_ledger import MempoolFailClosed

    with pytest.raises(hfm.HardForkApplyTxErrFromEra) as ei:
        hfm.apply_tx(_cfg(), DO_NOT_INTERVENE, 0, case_gentx("Babbage"), _ticked_ledger("Babbage"))
    assert isinstance(ei.value.error, MempoolFailClosed)
    with pytest.raises(ByronBlockNotSupported):
        hfm.apply_tx(_cfg(), DO_NOT_INTERVENE, 0, _tx(0), _ticked_ledger("Byron"))


# ---------------------------------------------------------------------------
# HFC txMeasurePhase1 / txMeasurePhase2
# ---------------------------------------------------------------------------

_MEASURES = ["tx_measure_phase1", "tx_measure_phase2"]


@pytest.mark.parametrize("fn", _MEASURES)
def test_tx_measure_wrong_era_is_raised_before_the_era(fn: str) -> None:
    """``Left mismatch -> throwError (HardForkApplyTxErrWrongEra mismatch)`` (Mempool.hs:361-362, 401-402)."""
    conway = FakeEra()
    with hfm.with_era_ledger_supports_mempool({CONWAY: conway}):
        with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
            getattr(hfm, fn)(_cfg(), _ticked_ledger("Conway"), case_gentx("Babbage+0e80"))
    assert encode_either_mismatch(_no_right, ei.value.mismatch) == WRONG_ERA_BABBAGE_ON_CONWAY
    assert conway.calls == []


@pytest.mark.parametrize(
    ("fn", "measure"),
    [
        (_MEASURES[0], AlonzoMeasure(ByteSize32(321), ExUnitsNatural(7, 9))),
        (_MEASURES[1], RefScriptSize(ByteSize32(4096))),
    ],
)
def test_tx_measure_of_a_redecoded_tx_runs_the_ledger_era(fn: str, measure: object) -> None:
    """The matched era's measure, ``injectNS idx`` then ``hardForkInjTxMeasurePhaseN``;
    its error is ``HardForkApplyTxErrFromEra`` (Mempool.hs:375-395, 415-435).
    """
    tx, cfg, ledger = case_gentx("Babbage"), _cfg(), _ticked_ledger("Conway")
    conway = FakeEra(**{fn: lambda *_a: measure})
    with hfm.with_era_ledger_supports_mempool({CONWAY: conway}):
        got = getattr(hfm, fn)(cfg, ledger, tx)
    assert got == measure
    ((name, (lcfg, st, era_tx)),) = conway.calls
    assert name == fn and era_tx.era_index == CONWAY and era_tx.tx_id == tx.tx_id
    assert lcfg is cfg.per_era[CONWAY] and st is ledger.per_era.current.current_state

    def rejects(*_a: Any) -> Any:
        raise ApplyTxErrException("e")

    with hfm.with_era_ledger_supports_mempool({CONWAY: FakeEra(**{fn: rejects})}):
        with pytest.raises(hfm.HardForkApplyTxErrFromEra) as fe:
            getattr(hfm, fn)(_cfg(), _ticked_ledger("Conway"), tx)
    assert (fe.value.era, fe.value.error) == (CardanoEra.CONWAY, "e")
    assert isinstance(fe.value.__cause__, ApplyTxErrException)


@pytest.mark.parametrize("fn", _MEASURES)
def test_tx_measure_of_an_unported_era_fails_closed(fn: str) -> None:
    from vibe.cardano.mempool.node_ledger import MempoolFailClosed

    with pytest.raises(hfm.HardForkApplyTxErrFromEra) as ei:
        getattr(hfm, fn)(_cfg(), _ticked_ledger("Babbage"), case_gentx("Babbage"))
    assert isinstance(ei.value.error, MempoolFailClosed)
    with pytest.raises(ByronBlockNotSupported):
        getattr(hfm, fn)(_cfg(), _ticked_ledger("Byron"), _tx(0))


def test_tx_measure_injection_follows_can_hard_fork() -> None:
    """``hardForkInjTxMeasurePhase1 = fromByteSize`o`x4 `o` id`o`x4`` and
    ``hardForkInjTxMeasurePhase2 = fromTrivial`o`x6 `o` id`o`x2`` (CanHardFork.hs:185-231),
    ``fromByteSize x = AlonzoMeasure x mempty``, ``fromTrivial _ = mempty`` (:295-299).
    """
    b = ByteSize32(123)
    alonzo = AlonzoMeasure(ByteSize32(5), ExUnitsNatural(1, 2))
    for i in range(4):
        assert chf.hard_fork_inj_tx_measure_phase1(i, b) == AlonzoMeasure(b, ExUnitsNatural.zero())
    for i in range(4, 8):
        assert chf.hard_fork_inj_tx_measure_phase1(i, alonzo) is alonzo
    ref = RefScriptSize(ByteSize32(77))
    for i in range(6):
        assert (
            chf.hard_fork_inj_tx_measure_phase2(i, TrivialTxMeasurePhase2())
            == RefScriptSize.zero()
        )
    for i in range(6, 8):
        assert chf.hard_fork_inj_tx_measure_phase2(i, ref) is ref
    for bad in (-1, 8):
        with pytest.raises(ValueError):
            chf.hard_fork_inj_tx_measure_phase1(bad, b)
        with pytest.raises(ValueError):
            chf.hard_fork_inj_tx_measure_phase2(bad, ref)


@pytest.mark.parametrize("fn", _MEASURES)
def test_tx_measure_injects_the_matched_era_measure(fn: str) -> None:
    """A Mary-ledger measure (``IgnoringOverflow ByteSize32``/``Trivial``) comes out as the
    Cardano HFC measure (``AlonzoMeasure``/``RefScriptSize``).
    """
    era_m = ByteSize32(55) if fn == "tx_measure_phase1" else TrivialTxMeasurePhase2()
    mary = FakeEra(**{fn: lambda *_a: era_m})
    with hfm.with_era_ledger_supports_mempool({int(CardanoEra.MARY): mary}):
        got = getattr(hfm, fn)(_cfg(), _ticked_ledger("Mary"), case_gentx("Mary"))
    if fn == "tx_measure_phase1":
        assert got == AlonzoMeasure(ByteSize32(55), ExUnitsNatural.zero())
    else:
        assert got == RefScriptSize.zero()


def test_block_capacity_is_the_current_era_s_injected() -> None:
    """``blockCapacityTxMeasure`` of the current era, both phases injected (Mempool.hs:328-355)."""
    mary_cap = TxMeasure(ByteSize32(65536 - 1024), TrivialTxMeasurePhase2())
    conway_cap = TxMeasure(
        AlonzoMeasure(ByteSize32(89088), ExUnitsNatural(62_000_000, 20_000_000_000)),
        RefScriptSize(ByteSize32(1024 * 1024)),
    )
    eras = {
        int(CardanoEra.MARY): FakeEra(block_capacity_tx_measure=lambda *_a: mary_cap),
        CONWAY: FakeEra(block_capacity_tx_measure=lambda *_a: conway_cap),
    }
    cfg, conway = _cfg(), _ticked_ledger("Conway")
    with hfm.with_era_ledger_supports_mempool(eras):
        assert hfm.block_capacity_tx_measure(cfg, _ticked_ledger("Mary")) == TxMeasure(
            AlonzoMeasure(ByteSize32(65536 - 1024), ExUnitsNatural.zero()), RefScriptSize.zero()
        )
        assert hfm.block_capacity_tx_measure(cfg, conway) == conway_cap
    ((_, (lcfg, st)),) = eras[CONWAY].calls
    assert lcfg is cfg.per_era[CONWAY] and st is conway.per_era.current.current_state


# ---------------------------------------------------------------------------
# txWireSize and HasTxId over the goldens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(ERA_GOLDENS))
def test_tx_wire_size_is_the_golden_s_length(name: str) -> None:
    """``txWireSize`` = the era's ``wrapCBORinCBOROverhead (tx ^. wireSizeTxF)`` plus 2 for the
    ``NS`` envelope (Mempool.hs:314-326; Shelley/Ledger/Mempool.hs:531-549): the length of
    the ``[index, tag24(tx)]`` Haskell wrote.
    """
    raw = _read(N2N / f"GenTx_{name}")
    assert hfm.tx_wire_size(case_gentx(name)) == len(raw)


def test_tx_wire_size_overhead_and_byron() -> None:
    tx = case_gentx("Conway")
    assert hfm.tx_wire_size(tx) == hfm._era_tx_wire_size(tx) + 2
    with pytest.raises(ByronBlockNotSupported):
        hfm.tx_wire_size(_tx(0))


@pytest.mark.parametrize("name", sorted(ERA_GOLDENS))
def test_tx_id_is_the_gentxid_golden(name: str) -> None:
    """``txId`` (Mempool.hs:567-573) of each era's ``GenTx`` golden is its ``GenTxId`` golden."""
    want = decode_full(MIN_VERSION, "GenTxId", g.decode_gentxid, _read(N2N / f"GenTxId_{name}"))
    assert hfm.tx_id(case_gentx(name)) == want
    with pytest.raises(ByronBlockNotSupported):
        hfm.tx_id(_tx(0))
