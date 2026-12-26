"""The hard fork combinator's era match (``WrongEra``) and the ``PerasState`` codec (m7.3.13a).

Every check compares vibe with bytes the Haskell node or its test suite wrote:

* ``ApplyTxErr_WrongEraByron``/``ApplyTxErr_WrongEraShelley`` (the N2C goldens
  of ouroboros-consensus-cardano, ``CardanoNodeToClientVersion19``): HFC
  ``apply_tx`` on the Haskell ``LedgerState_Byron``/``LedgerState_Shelley``
  telescopes with a tx of the other era (which ``matchTx`` cannot decode
  again across the Byron/Shelley boundary) raises the ``WrongEra`` error whose
  ``encodeEitherMismatch`` is the golden byte for byte. Haskell's encoder is
  ``dispatchEncoderErr . hardForkApplyTxErrToEither``
  (Serialisation/SerialiseNodeToClient.hs:385-388); its ``FromEra`` half needs
  each era's ``ApplyTxErr`` codec, which is plan module 8.10's, so the
  golden-harness rows for these files stay with 8.10 (LTX-13).
* ``Result_EraMismatchByron``/``Result_EraMismatchShelley``: the same
  ``MismatchEraInfo`` values (``exampleEraMismatchByron``/``Shelley``,
  Test/Consensus/Cardano/Examples.hs:438-446) are what a wrong-era block and a
  wrong-era header give against the Haskell ``LedgerState_*`` and
  ``ChainDepState_*`` telescopes.
* ``ExtLedgerState_*`` (disk goldens): the third element decodes as the
  ``PerasState`` and re-encodes byte for byte.
* HFC ``reupdate`` on the Conway telescope replays real preview headers to the
  ``PraosState`` a Haskell node wrote (the fixtures of
  ``test_praos_chain_dep_state.py``).

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.{Mempool,Ledger,Protocol}``
and ``Ouroboros.Consensus.Ledger.Peras`` (ouroboros-consensus 88ae3dbc).
"""

from __future__ import annotations

import os
from fractions import Fraction
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
from vibe.cardano.consensus.hardfork.combinator import mempool as hfm
from vibe.cardano.consensus.hardfork.combinator import protocol as hfp
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.state import (
    TRANSITION_IMPOSSIBLE,
    Current,
    HardForkLedgerConfig,
    HardForkState,
    decode_either_mismatch,
    encode_either_mismatch,
)
from vibe.cardano.consensus.hardfork.history import era_params as ep
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.hardfork.history.summary import Shape
from vibe.cardano.consensus.ledger.extended import (
    DEFAULT_PERAS_STATE,
    DEFAULT_PERAS_STATE_CBOR,
    ComputeLedgerEvents,
    LedgerResult,
    PerasEnabledNotSupported,
    PerasEpochContextResolver,
    PerasEpochContextResolverError,
    PerasState,
    decode_peras_state,
    decode_peras_state_from,
    encode_peras_state,
)
from vibe.cardano.consensus.ledger.query import MismatchEraInfo, SingleEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import ApplyTxErrException
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.ledger.core.base_types import PositiveUnitInterval, mk_active_slot_coeff
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.protocol.praos.header import OCert
from vibe.cardano.serialization.cardano_block import decode_disk_block_bytes
from vibe.cardano.serialization.gentx import GenTx

pytestmark = pytest.mark.golden

REPO_ROOT = Path(__file__).resolve().parents[4]
GOLD = REPO_ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = GOLD / "disk"
N2C = GOLD / "QueryVersion3/CardanoNodeToClientVersion19"
PREVIEW = Path(__file__).resolve().parents[1] / "fixtures/praos/preview"
EVS = ComputeLedgerEvents.OmitLedgerEvents
ERAS = ["Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra"]


def _read(path: Path) -> bytes:
    if not path.is_file():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell golden {path}: check out submodules")
        pytest.skip(f"{path.name} not checked out (git submodule update)")
    return path.read_bytes()


def _shape() -> Shape:
    """The Cardano shape of the Haskell N2C ``LedgerConfig`` golden (8 eras)."""
    r = CborReader(_read(N2C / "LedgerConfig"))
    assert r.decode_list_len() == 2
    assert r.decode_list_len() == 8
    return Shape(tuple(ep.decode_era_params_from(r) for _ in range(8)))


def _cfg() -> HardForkLedgerConfig:
    return HardForkLedgerConfig(_shape(), tuple(object() for _ in range(8)))


def _ticked_ledger(era: str) -> hfl.TickedHardForkLedgerState:
    st = sd.decode_disk_ledger_state(_read(DISK / f"LedgerState_{era}"))
    return hfl.TickedHardForkLedgerState(TRANSITION_IMPOSSIBLE, st)


def _tx(era_index: int) -> GenTx:
    # The era match reads only the NS index; vibe has no Byron tx decoder
    # (DEFER-LOW), so the tx body is a placeholder.
    return GenTx(era_index=era_index, tx_id=b"\x00" * 32, tx=object())  # type: ignore[arg-type]


def _mismatch(other: int, ledger: int) -> MismatchEraInfo:
    return MismatchEraInfo(other, SingleEraInfo(ERAS[other]), ledger, SingleEraInfo(ERAS[ledger]))


def _no_right(_b: bytes) -> bytes:
    raise AssertionError("a WrongEra error is the Left of encodeEitherMismatch")


# ---------------------------------------------------------------------------
# Mempool: applyTx WrongEra and the ApplyTxErr_WrongEra* goldens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("golden", "ledger_era", "tx_era"),
    [("ApplyTxErr_WrongEraByron", "Byron", 1), ("ApplyTxErr_WrongEraShelley", "Shelley", 0)],
)
def test_apply_tx_wrong_era_gives_the_haskell_golden(
    golden: str, ledger_era: str, tx_era: int
) -> None:
    data = _read(N2C / golden)
    with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
        hfm.apply_tx(_cfg(), None, 0, _tx(tx_era), _ticked_ledger(ledger_era))
    left, right = hfm.hard_fork_apply_tx_err_to_either(ei.value)
    assert right is None and left is not None
    assert encode_either_mismatch(_no_right, left) == data
    assert decode_either_mismatch(lambda d: d.decode_word(), data) == left
    assert left == _mismatch(tx_era, ERAS.index(ledger_era))


def test_apply_tx_matched_era_runs_the_era_and_wraps_its_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    st = _ticked_ledger("Conway")
    with pytest.raises(NotImplementedError, match="m7.8.9"):
        hfm.apply_tx(_cfg(), None, 0, _tx(6), st)
    with pytest.raises(ByronBlockNotSupported):
        hfm.apply_tx(_cfg(), None, 0, _tx(0), _ticked_ledger("Byron"))

    def rejects(*_a: Any) -> Any:
        raise ApplyTxErrException("era error")

    monkeypatch.setattr(hfm, "_era_apply_tx", rejects)
    with pytest.raises(hfm.HardForkApplyTxErrFromEra) as ei:
        hfm.apply_tx(_cfg(), None, 0, _tx(6), st)
    assert (ei.value.era, ei.value.error) == (CardanoEra.CONWAY, "era error")
    assert hfm.hard_fork_apply_tx_err_to_either(ei.value) == (
        None,
        (CardanoEra.CONWAY, "era error"),
    )

    monkeypatch.setattr(hfm, "_era_apply_tx", lambda *_a: ("st'", "vtx"))
    new, vtx = hfm.apply_tx(_cfg(), None, 0, _tx(6), st)
    assert vtx == "vtx"
    assert new.transition == st.transition
    assert new.per_era.past == st.per_era.past
    assert new.per_era.current == Current(st.per_era.current.current_start, "st'")


def test_apply_tx_of_another_shelley_based_era_is_decoded_again_not_wrong_era(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``matchTx`` (InjectTxs.hs:215-247): a Babbage tx on a Conway ledger is
    decoded again as a Conway tx; it is ``WrongEra`` only if that decode fails.
    """
    st = _ticked_ledger("Conway")
    with pytest.raises(NotImplementedError, match="m7.1.13"):
        hfm.apply_tx(_cfg(), None, 0, _tx(5), st)

    monkeypatch.setattr(hfm, "_redecode_in_era", lambda _era, _tx: None)
    with pytest.raises(hfm.HardForkApplyTxErrWrongEra) as ei:
        hfm.apply_tx(_cfg(), None, 0, _tx(5), st)
    assert ei.value.mismatch == _mismatch(5, 6)

    conway_tx = _tx(6)
    seen: list[Any] = []

    def era_apply(
        era: CardanoEra, _c: Any, _ei: Any, _w: Any, _s: Any, tx: GenTx, _st: Any
    ) -> Any:
        seen.append((era, tx))
        return "st'", "vtx"

    monkeypatch.setattr(hfm, "_redecode_in_era", lambda _era, _tx: conway_tx)
    monkeypatch.setattr(hfm, "_era_apply_tx", era_apply)
    _new, vtx = hfm.apply_tx(_cfg(), None, 0, _tx(5), st)
    assert vtx == "vtx"
    assert seen == [(CardanoEra.CONWAY, conway_tx)]


def test_dijkstra_header_era_is_unsupported_not_tpraos() -> None:
    with pytest.raises(UnsupportedEra):
        hfp._complete_consensus_config(DIJKSTRA_ERA_INDEX, _praos_params(), PREVIEW_EI)  # type: ignore[arg-type]


def test_either_mismatch_codec_rejects_what_haskell_rejects() -> None:
    dec = lambda data: decode_either_mismatch(lambda d: d.decode_word(), data)  # noqa: E731
    assert dec(bytes.fromhex("8105")) == 5  # Right a = [a]
    assert encode_either_mismatch(lambda a: cbor2.dumps(a), 5) == bytes.fromhex("8105")
    for bad in (
        "80",  # dispatchDecoderErr: invalid tag 0
        "83820065427972 6f6e820167536865 6c6c6579".replace(" ", ""),  # length 3
        "8282006542 79726f6e8200654279726f6e".replace(" ", ""),  # same era twice
        "828208654279726f6e8200654279726f6e",  # decodeNS: invalid index 8
    ):
        with pytest.raises(DecoderError):
            dec(bytes.fromhex(bad))


# ---------------------------------------------------------------------------
# Ledger: applyBlockLedgerResult WrongEra
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("block", "ledger_era", "result_golden"),
    [
        ("Block_Shelley", "Byron", "Result_EraMismatchByron"),
        ("Block_Byron_regular", "Shelley", "Result_EraMismatchShelley"),
        ("Block_Babbage", "Conway", None),
        ("Block_Conway", "Babbage", None),
    ],
)
def test_wrong_era_block_is_hard_fork_ledger_error_wrong_era(
    block: str, ledger_era: str, result_golden: str | None
) -> None:
    blk = decode_disk_block_bytes(_read(DISK / block))
    st = _ticked_ledger(ledger_era)
    with pytest.raises(hfl.HardForkLedgerErrorWrongEra) as ei:
        hfl.apply_block_ledger_result(EVS, _cfg(), blk, st)
    mismatch = ei.value.mismatch
    assert mismatch == _mismatch(blk.era_index, ERAS.index(ledger_era))
    if result_golden is not None:
        assert encode_either_mismatch(_no_right, mismatch) == _read(N2C / result_golden)
    # Reapplying a block from another era is Haskell's `error`, not a verdict.
    with pytest.raises(RuntimeError, match="can't be from other era"):
        hfl.reapply_block_ledger_result(EVS, _cfg(), blk, st)


def test_matched_era_block_runs_the_era_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    blk = decode_disk_block_bytes(_read(DISK / "Block_Conway"))
    st = _ticked_ledger("Conway")
    # The matched era's own instance gets the block and the era's ticked state
    # (Conway's is the real ShelleyBlock ledger, m7.4.25; a recorder stands in here).
    got: list[Any] = []

    class _Recorder:
        def apply_block_ledger_result_with_validation(self, *a: Any) -> Any:
            got.append(a)
            return LedgerResult((), "conway'")

    with hfl.with_era_ledgers({CardanoEra.CONWAY: _Recorder()}):  # type: ignore[dict-item]
        hfl.apply_block_ledger_result(EVS, _cfg(), blk, st)
    assert got[0][3] is blk and got[0][4] is st.per_era.current.current_state

    seen: list[Any] = []

    def era_rules(policy: Any, *_a: Any) -> Any:
        seen.append(type(policy).__name__)
        return LedgerResult(("ev",), "conway'")

    monkeypatch.setattr(hfl, "_era_apply_block_ledger_result_with_validation", era_rules)
    res = hfl.apply_block_ledger_result(EVS, _cfg(), blk, st)
    assert res.lr_events == ("ev",)
    assert res.lr_result == HardForkState(
        st.per_era.past, Current(st.per_era.current.current_start, "conway'")
    )
    assert hfl.reapply_block_ledger_result(EVS, _cfg(), blk, st) == res
    assert seen == ["ValidateAll", "ValidateNone"]

    monkeypatch.setattr(hfl, "_era_apply_block_ledger_result_with_validation", lambda *_a: "bad")
    with pytest.raises(hfl.HardForkLedgerErrorFromEra) as ei:
        hfl.apply_block_ledger_result(EVS, _cfg(), blk, st)
    assert (ei.value.era, ei.value.error) == (CardanoEra.CONWAY, "bad")
    with pytest.raises(RuntimeError, match="can't be from other era"):
        hfl.reapply_block_ledger_result(EVS, _cfg(), blk, st)


# ---------------------------------------------------------------------------
# Protocol: updateChainDepState / reupdateChainDepState WrongEra
# ---------------------------------------------------------------------------

PREVIEW_ASC = mk_active_slot_coeff(PositiveUnitInterval.bound_rational(Fraction(1, 20)))
PREVIEW_EI = fixed_epoch_info(86400, SlotLength(Fraction(1)))


def _praos_params() -> P.PraosParams:
    return P.mk_praos_params(
        CardanoEra.CONWAY,
        slots_per_kes_period=129600,
        active_slots_coeff=PREVIEW_ASC,
        security_param=432,
        max_kes_evolutions=62,
        max_major_pv=MaxMajorProtVer(11),
    )


def _consensus_cfg() -> hfp.HardForkConsensusConfig:
    params = _praos_params()
    return hfp.HardForkConsensusConfig(432, _shape(), tuple(params for _ in range(8)))


def _ticked_chain_dep(st: HardForkState[Any]) -> hfp.TickedHardForkChainDepState:
    cur = st.current
    return hfp.TickedHardForkChainDepState(
        HardForkState(st.past, Current(cur.current_start, cur.current_state)), PREVIEW_EI
    )


@pytest.mark.parametrize(
    ("chain_dep", "header_era", "result_golden"),
    [
        ("ChainDepState_Byron", CardanoEra.SHELLEY, "Result_EraMismatchByron"),
        ("ChainDepState_Shelley", CardanoEra.BYRON, "Result_EraMismatchShelley"),
        ("ChainDepState_Conway", CardanoEra.BABBAGE, None),
        ("ChainDepState_Babbage", CardanoEra.CONWAY, None),
    ],
)
def test_wrong_era_header_is_hard_fork_validation_err_wrong_era(
    chain_dep: str, header_era: CardanoEra, result_golden: str | None
) -> None:
    st = sd.decode_disk_chain_dep_state(_read(DISK / chain_dep))
    ticked = _ticked_chain_dep(st)
    view = (header_era, object())
    with pytest.raises(hfp.HardForkValidationErrWrongEra) as ei:
        hfp.update(_consensus_cfg(), view, 0, ticked)  # type: ignore[arg-type]
    mismatch = ei.value.mismatch
    assert mismatch == _mismatch(int(header_era), len(st.past))
    if result_golden is not None:
        assert encode_either_mismatch(_no_right, mismatch) == _read(N2C / result_golden)
    with pytest.raises(RuntimeError, match="reupdate") as ri:
        hfp.reupdate(_consensus_cfg(), view, 0, ticked)  # type: ignore[arg-type]
    assert isinstance(ri.value.__cause__, hfp.HardForkValidationErrWrongEra)


def _preview(name: str) -> bytes:
    path = PREVIEW / name
    if not path.is_file():
        pytest.skip(f"fixture {name} not present")
    return path.read_bytes()


def _headers(name: str) -> list[tuple[int, P.HeaderView]]:
    data = _preview(name)
    r = CborReader(data)
    out = []
    while not r.at_end():
        start = r.offset()
        r.skip_term()
        body, sig = cbor2.loads(data[start : r.offset()])
        _bno, slot, prev, vk, vrf_vk, (out_, proof), _size, _hash, ocert, _pv = body
        out.append(
            (
                slot,
                P.HeaderView(
                    hv_prev_hash=prev,
                    hv_vk=VKey(vk),
                    hv_vrf_vk=vrf_vk,
                    hv_vrf_res=CertifiedVRF(out_, proof),
                    hv_ocert=OCert(*ocert),
                    hv_slot_no=slot,
                    hv_signed=None,  # type: ignore[arg-type]  # not read by reupdate
                    hv_signature=sig,
                ),
            )
        )
    return out


def test_matched_era_reupdate_replays_preview_headers_to_the_haskell_state() -> None:
    """HFC ``reupdate`` in the Conway era over real preview headers (epoch 1038,
    across both randomness-window cut-offs) ends in the ``PraosState`` a
    Haskell node wrote.
    """
    telescope = sd.decode_disk_chain_dep_state(_read(DISK / "ChainDepState_Conway"))
    start, end = 89735034, 89743744
    state = P.decode_praos_state(_preview(f"praos_state_{start}.cbor"))
    expected = _preview(f"praos_state_{end}.cbor")
    cfg = _consensus_cfg()
    praos_cfg = P.PraosConfig(_praos_params(), PREVIEW_EI)
    st: HardForkState[Any] = HardForkState(
        telescope.past, Current(telescope.current.current_start, state)
    )
    n = 0
    for slot, view in _headers("headers_89735035_89743744.cbor"):
        if start < slot <= end:
            # The HFC tick (``tick``, plan module 3.13b) ticks the current era with Praos.
            ticked_era = P.tick_chain_dep_state(praos_cfg, None, slot, st.current.current_state)  # type: ignore[arg-type]
            ticked = hfp.TickedHardForkChainDepState(
                HardForkState(st.past, Current(st.current.current_start, ticked_era)), PREVIEW_EI
            )
            st = hfp.reupdate(cfg, (CardanoEra.CONWAY, view), slot, ticked)
            assert st.past == telescope.past
            n += 1
    assert n > 0
    assert P.encode_praos_state(st.current.current_state) == expected


def test_matched_era_update_wraps_the_praos_error(monkeypatch: pytest.MonkeyPatch) -> None:
    st = sd.decode_disk_chain_dep_state(_read(DISK / "ChainDepState_Conway"))
    ticked = _ticked_chain_dep(st)
    err = P.VRFKeyUnknown(b"\x00" * 28)

    def rejects(cfg: P.PraosConfig, *_a: Any) -> Any:
        assert cfg == P.PraosConfig(_praos_params(), PREVIEW_EI)
        raise err

    monkeypatch.setattr(P, "update_chain_dep_state", rejects)
    with pytest.raises(hfp.HardForkValidationErrFromEra) as ei:
        hfp.update(_consensus_cfg(), (CardanoEra.CONWAY, object()), 0, ticked)  # type: ignore[arg-type]
    assert (ei.value.era, ei.value.error) == (CardanoEra.CONWAY, err)
    shelley = _ticked_chain_dep(
        sd.decode_disk_chain_dep_state(_read(DISK / "ChainDepState_Shelley"))
    )
    with pytest.raises(NotImplementedError, match="m7.3.18"):
        hfp.update(_consensus_cfg(), (CardanoEra.SHELLEY, object()), 0, shelley)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# PerasState codec
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("era", ERAS)
def test_peras_state_of_every_ext_ledger_state_golden(era: str) -> None:
    """The third element of ``encodeExtLedgerState`` (Extended.hs:411-438)."""
    data = _read(DISK / f"ExtLedgerState_{era}")
    d = VersionedDecoder(data, Version(2))
    assert d.decode_list_len() == 3
    d.skip_term()
    d.skip_term()
    at = d.offset()
    st = decode_peras_state_from(d)
    assert d.at_end()
    assert st == DEFAULT_PERAS_STATE
    assert encode_peras_state(st) == data[at:] == DEFAULT_PERAS_STATE_CBOR


def test_peras_state_codec_branches() -> None:
    err = PerasState(PerasEpochContextResolverError("no ctx \xff"), 7)
    raw = encode_peras_state(err)
    # [[0, h'6e6f2063747820ff'], [7]]
    assert raw == bytes.fromhex("82820048") + b"no ctx \xff" + bytes.fromhex("8107")
    assert decode_peras_state(raw) == err
    window = PerasState(PerasEpochContextResolver(None, None), 2**64 - 1)
    assert decode_peras_state(encode_peras_state(window)) == window
    with pytest.raises(PerasEnabledNotSupported):
        decode_peras_state(bytes.fromhex("8283018100808080"))  # PerasEnabled current
    for bad in (
        "83830180808080",  # decodeListLenOf 2
        "828201808080",  # (2, 1): unexpected list length and tag
        "8283018080820102",  # decodeMaybe of 2 elements
        "82830180808080",  # trailing bytes
    ):
        with pytest.raises(DecoderError):
            decode_peras_state(bytes.fromhex(bad))
