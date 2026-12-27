"""The hard fork ``matchTx`` re-decode and the HFC tx measures (m7.8.9a).

Every expectation is transcribed from the Haskell node (ouroboros-consensus
88ae3dbc) or checked against bytes it wrote:

* ``matchTx`` (``HardFork/Combinator/InjectTxs.hs:215-247``): a tx of the
  ledger's era is taken as is (``Right m``, :223); one of another era is
  serialised with its own era's ``toCBOR`` (``ser``, :239) and decoded with
  the ledger era's ``fromCBOR`` (``de``, :243-247). ``Left _`` (a
  ``DeserialiseFailure``) or bytes left over give ``Nothing``, and so the
  ``MismatchEraInfo`` (tx era first, ledger era second, :228-232).
* ``applyHelper`` (``HardFork/Combinator/Mempool.hs:490-557``) and the HFC
  ``txMeasurePhase1``/``txMeasurePhase2`` (Mempool.hs:357-435) all start with
  ``matchTx``; ``Left`` is ``HardForkApplyTxErrWrongEra``, raised before any era
  code; the matched era's ``ApplyTxErr`` is ``HardForkApplyTxErrFromEra``.
* ``hardForkInjTxMeasurePhase1/2`` of the Cardano ``CanHardFork`` instance
  (``ouroboros-consensus-cardano`` ``Cardano/CanHardFork.hs:185-231, 295-299``).
* The ticked telescopes are the Haskell ``disk/LedgerState_*`` goldens and the
  shape is the N2C ``LedgerConfig`` golden; the ``WrongEra`` bytes use the
  ``encodeEitherMismatch`` layout that the ``ApplyTxErr_WrongEra*`` goldens
  prove (``test_hfc_wrong_era.py``).

No oracle answer exists yet for a real cross-era tx: the per-era ``GenTx``
codecs are plan module 1.13's, and the codecs here are fakes installed with
``with_gentx_era_codecs``. The Haskell ``Just``/``Nothing`` verdict for real
``(tx era, ledger era, bytes)`` triples is the deferred oracle check.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.consensus.hardfork.cardano import can_hard_fork as chf
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
)
from vibe.cardano.consensus.hardfork.combinator import inject_txs as itx
from vibe.cardano.consensus.hardfork.combinator import mempool as hfm
from vibe.cardano.consensus.hardfork.combinator.state import encode_either_mismatch
from vibe.cardano.consensus.ledger.query import MismatchEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    ByteSize32,
    TrivialTxMeasurePhase2,
)
from vibe.cardano.consensus.shelley.mempool import AlonzoMeasure, ExUnitsNatural, RefScriptSize
from vibe.cardano.serialization.gentx import GenTx

from .test_hfc_wrong_era import _cfg, _mismatch, _no_right, _ticked_ledger, _tx

pytestmark = pytest.mark.golden

SRC = Path(__file__).resolve().parents[2] / "src"
BABBAGE, CONWAY = int(CardanoEra.BABBAGE), int(CardanoEra.CONWAY)

#: ``encodeEitherMismatch`` of ``[[5,"Babbage"],[6,"Conway"]]`` (Serialisation/Common.hs:551-556).
WRONG_ERA_BABBAGE_ON_CONWAY = bytes.fromhex("8282056742616262616765820666436f6e776179")
#: ``[[7,"Dijkstra"],[6,"Conway"]]``; ``singleEraName = eraName @era`` (ShelleyHFC.hs:255) and
#: ``type EraName DijkstraEra = "Dijkstra"`` (cardano-ledger-core
#: internal/Cardano/Ledger/Internal/Definition/Era.hs:138).
WRONG_ERA_DIJKSTRA_ON_CONWAY = bytes.fromhex("8282076844696a6b73747261820666436f6e776179")


class FakeCodec:
    """A stand-in ``GenTxEraCodec`` that records every call."""

    def __init__(
        self,
        era_index: int,
        encode: Callable[[GenTx], bytes] | None = None,
        decode: Callable[[bytes], tuple[bytes, GenTx]] | None = None,
    ) -> None:
        self.era_index = era_index
        self._encode = encode
        self._decode = decode
        self.encoded: list[GenTx] = []
        self.decoded: list[bytes] = []

    def to_cbor(self, tx: GenTx) -> bytes:
        self.encoded.append(tx)
        if self._encode is None:
            raise AssertionError(f"to_cbor of era {self.era_index} must not be called")
        return self._encode(tx)

    def deserialise_from_bytes(self, data: bytes) -> tuple[bytes, GenTx]:
        self.decoded.append(data)
        if self._decode is None:
            raise AssertionError(f"fromCBOR of era {self.era_index} must not be called")
        return self._decode(data)


def _fails(_data: bytes) -> tuple[bytes, GenTx]:
    raise DecoderErrorDeserialiseFailure("GenTx", 0, "end of input")


def _ser(_tx: GenTx) -> bytes:
    return b"SER"


def _era_apply_recording(seen: list[Any]) -> Callable[..., Any]:
    def era_apply(
        era: CardanoEra, _c: Any, _ei: Any, _w: Any, _s: Any, tx: GenTx, _st: Any
    ) -> Any:
        seen.append((era, tx))
        return "st'", "vtx"

    return era_apply


def _must_not_run(*_a: Any) -> Any:
    raise AssertionError("the era hook runs only after matchTx succeeds")


# ---------------------------------------------------------------------------
# matchTx on applyTx
# ---------------------------------------------------------------------------


def test_babbage_tx_that_does_not_decode_as_conway_is_wrong_era(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``de``'s ``Left _`` → ``Nothing`` → ``WrongEra`` (InjectTxs.hs:226-232, 243-244)."""
    monkeypatch.setattr(hfm, "_era_apply_tx", _must_not_run)
    tx = _tx(BABBAGE)
    babbage, conway = FakeCodec(BABBAGE, encode=_ser), FakeCodec(CONWAY, decode=_fails)
    with itx.with_gentx_era_codecs({BABBAGE: babbage, CONWAY: conway}):
        with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
            hfm.apply_tx(_cfg(), None, 0, tx, _ticked_ledger("Conway"))
    assert ei.value.mismatch == _mismatch(BABBAGE, CONWAY)
    left, right = hfm.hard_fork_apply_tx_err_to_either(ei.value)
    assert right is None
    assert encode_either_mismatch(_no_right, left) == WRONG_ERA_BABBAGE_ON_CONWAY
    assert babbage.encoded == [tx] and conway.decoded == [b"SER"]


def test_babbage_tx_that_decodes_as_conway_is_applied_as_conway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Right (rest, v) | BS.null rest`` → ``Just v`` (InjectTxs.hs:239-246); the
    ledger era's ``applyTx`` then runs on ``v`` (Mempool.hs:496-557).
    """
    seen: list[Any] = []
    monkeypatch.setattr(hfm, "_era_apply_tx", _era_apply_recording(seen))
    tx, conway_tx = _tx(BABBAGE), _tx(CONWAY)
    babbage = FakeCodec(BABBAGE, encode=_ser)
    conway = FakeCodec(CONWAY, decode=lambda _d: (b"", conway_tx))
    st = _ticked_ledger("Conway")
    with itx.with_gentx_era_codecs({BABBAGE: babbage, CONWAY: conway}):
        new, vtx = hfm.apply_tx(_cfg(), None, 0, tx, st)
    assert vtx == "vtx"
    assert seen == [(CardanoEra.CONWAY, conway_tx)]
    assert babbage.encoded == [tx]
    assert conway.decoded == [b"SER"]
    assert new.per_era.past == st.per_era.past


def test_bytes_left_over_after_the_decode_are_wrong_era(monkeypatch: pytest.MonkeyPatch) -> None:
    """``| otherwise -> Comp Nothing`` when ``rest`` is not empty (InjectTxs.hs:245-247)."""
    monkeypatch.setattr(hfm, "_era_apply_tx", _must_not_run)
    babbage = FakeCodec(BABBAGE, encode=_ser)
    conway = FakeCodec(CONWAY, decode=lambda _d: (b"\x00", _tx(CONWAY)))
    with itx.with_gentx_era_codecs({BABBAGE: babbage, CONWAY: conway}):
        with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
            hfm.apply_tx(_cfg(), None, 0, _tx(BABBAGE), _ticked_ledger("Conway"))
    assert ei.value.mismatch == _mismatch(BABBAGE, CONWAY)


@pytest.mark.parametrize("where", ["decode", "encode"])
def test_a_codec_bug_propagates_and_is_not_wrong_era(where: str) -> None:
    """Only a ``DeserialiseFailure`` is ``Left``; anything else is a bug, not a verdict."""

    def boom(*_a: Any) -> Any:
        raise RuntimeError("codec bug")

    babbage = FakeCodec(BABBAGE, encode=boom if where == "encode" else _ser)
    conway = FakeCodec(CONWAY, decode=boom if where == "decode" else _fails)
    with itx.with_gentx_era_codecs({BABBAGE: babbage, CONWAY: conway}):
        with pytest.raises(RuntimeError, match="codec bug"):
            hfm.apply_tx(_cfg(), None, 0, _tx(BABBAGE), _ticked_ledger("Conway"))


def test_dijkstra_tagged_tx_on_conway_both_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    """``matchTx`` re-decodes a tx of a *later* era too (InjectTxs.hs:226-247)."""
    tx = _tx(DIJKSTRA_ERA_INDEX)
    dijkstra = FakeCodec(DIJKSTRA_ERA_INDEX, encode=_ser)
    monkeypatch.setattr(hfm, "_era_apply_tx", _must_not_run)
    with itx.with_gentx_era_codecs(
        {DIJKSTRA_ERA_INDEX: dijkstra, CONWAY: FakeCodec(CONWAY, decode=_fails)}
    ):
        with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
            hfm.apply_tx(_cfg(), None, 0, tx, _ticked_ledger("Conway"))
    assert ei.value.mismatch == _mismatch(DIJKSTRA_ERA_INDEX, CONWAY)
    assert encode_either_mismatch(_no_right, ei.value.mismatch) == WRONG_ERA_DIJKSTRA_ON_CONWAY

    seen: list[Any] = []
    monkeypatch.setattr(hfm, "_era_apply_tx", _era_apply_recording(seen))
    conway_tx = _tx(CONWAY)
    conway = FakeCodec(CONWAY, decode=lambda _d: (b"", conway_tx))
    with itx.with_gentx_era_codecs({DIJKSTRA_ERA_INDEX: dijkstra, CONWAY: conway}):
        _new, vtx = hfm.apply_tx(_cfg(), None, 0, tx, _ticked_ledger("Conway"))
    assert vtx == "vtx" and seen == [(CardanoEra.CONWAY, conway_tx)]
    assert dijkstra.encoded == [tx, tx] and conway.decoded == [b"SER"]


def test_a_decode_that_yields_another_era_is_a_codec_bug() -> None:
    """``fromCBOR`` of the ledger era always yields that era's ``GenTx``; anything else is a bug."""
    babbage = FakeCodec(BABBAGE, encode=_ser)
    conway = FakeCodec(CONWAY, decode=lambda _d: (b"", _tx(BABBAGE)))
    with itx.with_gentx_era_codecs({BABBAGE: babbage, CONWAY: conway}):
        with pytest.raises(RuntimeError, match="codec"):
            hfm.apply_tx(_cfg(), None, 0, _tx(BABBAGE), _ticked_ledger("Conway"))


def test_no_codec_registered_is_not_implemented_never_a_verdict() -> None:
    with pytest.raises(NotImplementedError, match="m7.1.13") as ei:
        hfm.apply_tx(_cfg(), None, 0, _tx(BABBAGE), _ticked_ledger("Conway"))
    assert not isinstance(ei.value, hfm.HardForkApplyTxErr)
    with pytest.raises(NotImplementedError, match="m7.1.13"):
        hfm.tx_measure_phase1(_cfg(), _ticked_ledger("Conway"), _tx(BABBAGE))


def test_same_era_tx_never_touches_a_codec(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Right m`` of ``matchTelescope``: no ``ser``/``de`` at all (InjectTxs.hs:223)."""
    seen: list[Any] = []
    monkeypatch.setattr(hfm, "_era_apply_tx", _era_apply_recording(seen))
    tx = _tx(CONWAY)
    fakes = {i: FakeCodec(i) for i in range(8)}
    with itx.with_gentx_era_codecs(fakes):
        hfm.apply_tx(_cfg(), None, 0, tx, _ticked_ledger("Conway"))
        assert itx.match_tx(tx, _ticked_ledger("Conway").per_era) is tx
    assert seen == [(CardanoEra.CONWAY, tx)]
    assert all(not f.encoded and not f.decoded for f in fakes.values())


@pytest.mark.parametrize(("ledger", "tx_era"), [("Byron", 1), ("Shelley", 0)])
def test_byron_shelley_boundary_needs_no_codec(ledger: str, tx_era: int) -> None:
    """A Byron ``MempoolPayload`` and a tag-24 Shelley-based tx never decode as each other."""
    fakes = {i: FakeCodec(i) for i in range(8)}
    with itx.with_gentx_era_codecs(fakes):
        got = itx.match_tx(_tx(tx_era), _ticked_ledger(ledger).per_era)
    assert isinstance(got, MismatchEraInfo)
    assert got == _mismatch(tx_era, 1 - tx_era)
    assert all(not f.encoded and not f.decoded for f in fakes.values())


def test_with_gentx_era_codecs_is_scoped() -> None:
    with pytest.raises(NotImplementedError, match="Conway GenTx codec.*m7.1.13"):
        itx.gentx_era_codec(CONWAY)
    with pytest.raises(NotImplementedError, match="Dijkstra GenTx codec"):
        itx.gentx_era_codec(DIJKSTRA_ERA_INDEX)
    outer_b, outer_c, inner_c = FakeCodec(BABBAGE), FakeCodec(CONWAY), FakeCodec(CONWAY)
    with itx.with_gentx_era_codecs({BABBAGE: outer_b, CONWAY: outer_c}):
        assert itx.gentx_era_codec(CONWAY) is outer_c
        with itx.with_gentx_era_codecs({CONWAY: inner_c}):
            assert itx.gentx_era_codec(CONWAY) is inner_c
            assert itx.gentx_era_codec(BABBAGE) is outer_b
        assert itx.gentx_era_codec(CONWAY) is outer_c
    with pytest.raises(NotImplementedError, match="m7.1.13"):
        itx.gentx_era_codec(CONWAY)
    assert itx._REAL_GENTX_ERA_CODECS == {}


def test_with_gentx_era_codecs_is_never_used_from_src() -> None:
    """The fakes reach the HFC only through tests, never through a live path."""
    hits = []
    for path in SRC.rglob("*.py"):
        if path.name == "inject_txs.py" and path.parent.name == "combinator":
            continue
        text = path.read_text()
        if "with_gentx_era_codecs" not in text and "_GENTX_ERA_CODEC_OVERRIDES" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            names = {getattr(node, "attr", None), getattr(node, "id", None)}
            if isinstance(node, ast.alias):
                names.add(node.name)
            if names & {"with_gentx_era_codecs", "_GENTX_ERA_CODEC_OVERRIDES"}:
                hits.append(str(path.relative_to(SRC)))
    assert hits == []


# ---------------------------------------------------------------------------
# HFC txMeasurePhase1 / txMeasurePhase2
# ---------------------------------------------------------------------------

_MEASURES = [
    ("tx_measure_phase1", "_era_tx_measure_phase1"),
    ("tx_measure_phase2", "_era_tx_measure_phase2"),
]


@pytest.mark.parametrize(("fn", "hook"), _MEASURES)
def test_tx_measure_wrong_era_is_raised_before_the_era_hook(
    monkeypatch: pytest.MonkeyPatch, fn: str, hook: str
) -> None:
    """``Left mismatch -> throwError (HardForkApplyTxErrWrongEra mismatch)`` (Mempool.hs:361-362, 401-402)."""
    monkeypatch.setattr(hfm, hook, _must_not_run)
    babbage, conway = FakeCodec(BABBAGE, encode=_ser), FakeCodec(CONWAY, decode=_fails)
    with itx.with_gentx_era_codecs({BABBAGE: babbage, CONWAY: conway}):
        with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
            getattr(hfm, fn)(_cfg(), _ticked_ledger("Conway"), _tx(BABBAGE))
    assert encode_either_mismatch(_no_right, ei.value.mismatch) == WRONG_ERA_BABBAGE_ON_CONWAY


@pytest.mark.parametrize(
    ("fn", "hook", "measure"),
    [
        (*_MEASURES[0], AlonzoMeasure(ByteSize32(321), ExUnitsNatural(7, 9))),
        (*_MEASURES[1], RefScriptSize(ByteSize32(4096))),
    ],
)
def test_tx_measure_of_a_redecoded_tx_runs_the_ledger_era(
    monkeypatch: pytest.MonkeyPatch, fn: str, hook: str, measure: object
) -> None:
    """The matched era's measure, ``injectNS idx`` then ``hardForkInjTxMeasurePhaseN``;
    its error is ``HardForkApplyTxErrFromEra`` (Mempool.hs:375-395, 415-435).
    """
    conway_tx = _tx(CONWAY)
    seen: list[Any] = []
    cfg = _cfg()

    def era_measure(era: CardanoEra, pcfg: Any, ei: Any, st: Any, tx: GenTx) -> Any:
        seen.append((era, pcfg, tx))
        assert ei is not None and st is not None
        return measure

    monkeypatch.setattr(hfm, hook, era_measure)
    codecs = {
        BABBAGE: FakeCodec(BABBAGE, encode=_ser),
        CONWAY: FakeCodec(CONWAY, decode=lambda _d: (b"", conway_tx)),
    }
    with itx.with_gentx_era_codecs(codecs):
        got = getattr(hfm, fn)(cfg, _ticked_ledger("Conway"), _tx(BABBAGE))
    assert got == measure
    assert seen == [(CardanoEra.CONWAY, cfg.per_era[CONWAY], conway_tx)]

    def rejects(*_a: Any) -> Any:
        raise ApplyTxErrException("e")

    monkeypatch.setattr(hfm, hook, rejects)
    with itx.with_gentx_era_codecs(codecs):
        with pytest.raises(hfm.HardForkApplyTxErrFromEra) as fe:
            getattr(hfm, fn)(cfg, _ticked_ledger("Conway"), _tx(BABBAGE))
    assert (fe.value.era, fe.value.error) == (CardanoEra.CONWAY, "e")
    assert isinstance(fe.value.__cause__, ApplyTxErrException)
    # Same era: no codec, straight to the hook.
    with pytest.raises(hfm.HardForkApplyTxErrFromEra):
        getattr(hfm, fn)(cfg, _ticked_ledger("Conway"), conway_tx)


@pytest.mark.parametrize(("fn", "_hook"), _MEASURES)
def test_tx_measure_era_hooks_name_their_owners(fn: str, _hook: str) -> None:
    with pytest.raises(NotImplementedError, match="m7.8.9") as ei:
        getattr(hfm, fn)(_cfg(), _ticked_ledger("Conway"), _tx(CONWAY))
    assert not isinstance(ei.value, ByronBlockNotSupported)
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


@pytest.mark.parametrize(("fn", "hook"), _MEASURES)
def test_tx_measure_injects_the_matched_era_measure(
    monkeypatch: pytest.MonkeyPatch, fn: str, hook: str
) -> None:
    """A Mary-ledger measure (``IgnoringOverflow ByteSize32``/``Trivial``) comes out as the
    Cardano HFC measure (``AlonzoMeasure``/``RefScriptSize``).
    """
    era_m = ByteSize32(55) if fn == "tx_measure_phase1" else TrivialTxMeasurePhase2()
    monkeypatch.setattr(hfm, hook, lambda *_a: era_m)
    got = getattr(hfm, fn)(_cfg(), _ticked_ledger("Mary"), _tx(int(CardanoEra.MARY)))
    if fn == "tx_measure_phase1":
        assert got == AlonzoMeasure(ByteSize32(55), ExUnitsNatural.zero())
    else:
        assert got == RefScriptSize.zero()
