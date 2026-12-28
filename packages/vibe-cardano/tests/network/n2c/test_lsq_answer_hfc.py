"""``answerQuery`` and the hard fork ``BlockSupportsLedgerQuery`` against Haskell bytes (m7.8.12b).

Evidence, at the cardano-node 11.2.4 pins (ouroboros-consensus 88ae3dbc; paths
relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``,
``HFQ`` = ``HardFork/Combinator/Ledger/Query.hs``):

* the Haskell-written devnet snapshots (``1349_db-analyser``,
  ``1358_db-analyser``, decoded by m7.3.14a's ``decode_ext_ledger_state``) with
  the ledger oracle's ``hardForkSummary`` bytes of the same snapshots and
  configurations (``tests/conformance/vectors/consensus/hfc-summary``,
  ``encode (mkInterpreter (hardForkSummary cfg st))``): ``GetInterpreter``
  must be those bytes; ``GetEraStart`` of every era index must be the start
  of that era's summary, and ``Nothing`` past the summary's last era
  (``answerQueryAnytime``, HFQ:481-505: a past era's start, the current
  era's start, ``mkUpperBound`` at a known transition, which is the next
  summary's start, or ``Nothing``); ``GetChainPoint`` must be the snapshot's
  ``chain.json`` tip;
* the Cardano ``Result_EraMismatch*`` goldens (``Test/Consensus/Cardano/Examples.hs:438-449,
  483-493``), which are the ``ML``/``MR`` values ``interpretQueryIfCurrent``
  builds (HFQ:398-405);
* the branches of ``situate`` (``HardFork/Combinator/State/Infra.hs:117-131``),
  ``interpretQueryIfCurrent*`` (HFQ:384-456), ``distribExtLedgerState``/
  ``distribHeaderState`` (HFQ:294-335) and ``answerQuery`` (``Ledger/Query.hs:250-276``),
  each transcribed with its line.
"""

from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength, SystemStart
from vibe.cardano.consensus.config import supports_node as sn
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.cardano.protocol_params import read_cardano_protocol_params
from vibe.cardano.consensus.hardfork.combinator import query_answer as qa
from vibe.cardano.consensus.hardfork.combinator import serialise_query_result as hfr
from vibe.cardano.consensus.hardfork.combinator.block import OneEraTipInfo
from vibe.cardano.consensus.hardfork.combinator.state import (
    Current,
    HardForkLedgerConfig,
    HardForkState,
    Past,
    SituatedCurrent,
    SituatedFuture,
    SituatedNext,
    SituatedPast,
    situate,
)
from vibe.cardano.consensus.hardfork.history.era_params import EraParams, StandardSafeZone
from vibe.cardano.consensus.hardfork.history.qry import decode_interpreter
from vibe.cardano.consensus.hardfork.history.summary import (
    INIT_BOUND,
    Bound,
    Shape,
    mk_upper_bound,
)
from vibe.cardano.consensus.header_validation import AnnTip, HeaderState
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.ledger import query_result as qr
from vibe.cardano.consensus.ledger import snapshot as S
from vibe.cardano.consensus.ledger.extended import (
    ExtLedgerCfg,
    ExtLedgerState,
    PerasEpochContextResolverError,
    TopLevelConfig,
)
from vibe.cardano.consensus.shelley import query as sq
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.tools.oracle.hfc_summary_vectors import OUT, VECTORS, case_config

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
CARDANO_N2C = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)
V19 = CARDANO_NODE_TO_CLIENT_VERSION_19
ERA_NAMES = ("Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra")

ROWS = [json.loads(x) for x in OUT.read_text().splitlines()]
DEVNET_ROWS = [r for r in ROWS if not r["name"].startswith("preview-")]


class _Forker:
    """A read-only forker over one ``ExtLedgerState`` (``roforkerGetLedgerState``)."""

    def __init__(self, ext: Any) -> None:
        self.ext = ext

    def roforker_get_ledger_state(self) -> Any:
        return self.ext


def _golden(name: str) -> bytes:
    path = CARDANO_N2C / name
    if not path.is_file():
        pytest.skip(f"{path.relative_to(ROOT)} missing: git submodule update --init vendor/...")
    return path.read_bytes()


def _devnet(row: dict) -> tuple[ExtLedgerCfg, _Forker]:
    with tempfile.TemporaryDirectory() as td:
        config = case_config(row, Path(td))
        npc = build_node_configuration(["run", "--config", str(config)]).protocol_config
        lcfg = cardano_ledger_config(read_cardano_protocol_params(npc))
    ext = S.decode_ext_ledger_state((VECTORS / row["snapshot"] / "state").read_bytes())
    return ExtLedgerCfg(TopLevelConfig(None, lcfg, None, None, None, {})), _Forker(ext)


def _answer(cfg: ExtLedgerCfg, forker: _Forker, query: q.Query) -> tuple[object, bytes]:
    result = q.answer_query(cfg, forker, query)
    return result, qr.encode_result(query, result, V19)


def _mismatch_bytes(other: int, ledger: int) -> bytes:
    """``encodeEitherMismatch``'s ``Left``: ``[[other, name], [ledger, name]]`` (Serialisation/Common.hs:534-560).

    Checked against both ``Result_EraMismatch*`` goldens below.
    """

    def side(i: int) -> bytes:
        name = ERA_NAMES[i].encode()
        return bytes([0x82, i, 0x60 + len(name)]) + name

    return b"\x82" + side(other) + side(ledger)


# ---------------------------------------------------------------------------
# The devnet snapshots and the oracle's hardForkSummary
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"])
def test_get_interpreter_is_haskells_hard_fork_summary(row: dict) -> None:
    """``GetInterpreter = mkInterpreter (hardForkSummary cfg st)`` (HFQ:546-547), Haskell's bytes."""
    cfg, forker = _devnet(row)
    query = q.BlockQuery(q.QueryHardFork(q.GetInterpreter()))
    _, data = _answer(cfg, forker, query)
    assert data.hex() == row["interpreter_cbor"]


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"])
def test_get_era_start_of_every_era_is_the_summarys_start(row: dict) -> None:
    """``GetEraStart`` at indices 0..7 (HFQ:481-505) against Haskell's summary of the same state.

    Conway is current: indices 0-5 are ``SituatedPast`` (the telescope's
    bounds, which the summary copies), 6 ``SituatedCurrent``, and 7
    ``SituatedNext``: ``mkUpperBound`` at ``singleEraTransition``'s epoch,
    which is the start of the eighth summary era when a Dijkstra epoch is
    configured, and ``Nothing`` (a seven-era summary) when it is not.
    """
    cfg, forker = _devnet(row)
    summary = decode_interpreter(bytes.fromhex(row["interpreter_cbor"]), 8).summary
    for era in range(8):
        query = q.BlockQuery(q.QueryAnytime(q.GetEraStart(), era))
        result, data = _answer(cfg, forker, query)
        want = summary.eras[era].era_start if era < len(summary.eras) else None
        assert result == want, era
        assert data == hfr.encode_block_query_result(query.query, want, V19)
    if len(summary.eras) == 8:
        assert summary.eras[7].era_start == summary.eras[6].era_end  # mkUpperBound at the epoch


@pytest.mark.parametrize("row", DEVNET_ROWS[:2], ids=lambda r: r["name"])
def test_top_level_and_hard_fork_queries_on_the_snapshot(row: dict) -> None:
    """``GetChainPoint`` is the ``chain.json`` tip; ``GetChainBlockNo`` the AnnTip's; Conway is current."""
    cfg, forker = _devnet(row)
    chain = json.loads((VECTORS / row["env"] / "chain.json").read_text())
    assert row["snapshot"].endswith(chain["snapshot"])
    point, data = _answer(cfg, forker, q.GetChainPoint())
    assert point == Point(chain["tip_slot"], bytes.fromhex(chain["tip_hash"]))
    assert data == bytes.fromhex(f"82190{chain['tip_slot']:03x}5820{chain['tip_hash']}")
    tip = forker.ext.header_state.header_state_tip
    block_no, data = _answer(cfg, forker, q.GetChainBlockNo())
    assert block_no == tip.ann_tip_block_no  # headerStateBlockNo (HeaderValidation.hs:249-250)
    assert data == bytes([0x82, 0x01, 0x18, block_no])
    era, data = _answer(cfg, forker, q.BlockQuery(q.QueryHardFork(q.GetCurrentEra())))
    assert (era, data) == (6, b"\x06")


def test_query_if_current_of_another_era_is_the_left_mismatch() -> None:
    """``interpretQueryIfCurrent`` on the Conway snapshot: every other era is ``Left`` (HFQ:398-405)."""
    cfg, forker = _devnet(DEVNET_ROWS[0])
    for era in (0, 1, 2, 3, 4, 5, 7):
        inner = hfr.BYRON_GET_UPDATE_INTERFACE_STATE if era == 0 else sq.GetEpochNo()
        query = q.BlockQuery(q.QueryIfCurrent(era, inner))
        result, data = _answer(cfg, forker, query)
        assert result == q.MismatchEraInfo(
            era, q.SingleEraInfo(ERA_NAMES[era]), 6, q.SingleEraInfo("Conway")
        )
        assert data == _mismatch_bytes(era, 6)


def test_the_mismatch_layout_is_the_goldens() -> None:
    """``_mismatch_bytes`` writes both Cardano ``Result_EraMismatch*`` goldens."""
    assert _mismatch_bytes(1, 0) == _golden("Result_EraMismatchByron")
    assert _mismatch_bytes(0, 1) == _golden("Result_EraMismatchShelley")


def test_query_if_current_of_the_ledgers_era_fails_closed() -> None:
    """The matching era's ``answerPureBlockQuery`` is m7.8.13b: ``UnsupportedQuery``, not an answer."""
    cfg, forker = _devnet(DEVNET_ROWS[0])
    with pytest.raises(q.UnsupportedQuery, match="Conway era is plan module 8.13"):
        q.answer_query(cfg, forker, q.BlockQuery(q.QueryIfCurrent(6, sq.GetEpochNo())))


class _EmptyTables(_Forker):
    """The forker over an empty UTxO table: every range read is the final, empty one."""

    def roforker_range_read_tables(self, prev: Any) -> tuple[dict, None]:
        return {}, None


def test_table_queries_answer_at_or_before_the_ledgers_era() -> None:
    """Lookup/traverse: the era hook for any era up to the ledger's, ``Left`` after it (HFQ:407-456).

    The lookup hook is still m7.8.13's ``UnsupportedQuery``; the traverse hook
    answers since m7.8.13c (an empty table keeps nothing, so no era's
    ``ejectHardForkTxOut`` runs). The answers themselves are
    ``test_lsq_traversing_queries.py``'s.
    """
    cfg, devnet = _devnet(DEVNET_ROWS[0])
    forker = _EmptyTables(devnet.ext)
    for era in (1, 3, 6):
        with pytest.raises(q.UnsupportedQuery, match="answerBlockQueryHFLookup"):
            q.answer_query(
                cfg, forker, q.BlockQuery(q.QueryIfCurrent(era, sq.GetUTxOByTxIn(frozenset())))
            )
        result = q.answer_query(
            cfg, forker, q.BlockQuery(q.QueryIfCurrent(era, sq.GetUTxOWhole()))
        )
        assert result == UTxO({})
    for inner in (sq.GetUTxOByTxIn(frozenset()), sq.GetUTxOWhole()):
        query = q.BlockQuery(q.QueryIfCurrent(7, inner))
        result, data = _answer(cfg, forker, query)
        assert result == q.MismatchEraInfo(
            7, q.SingleEraInfo("Dijkstra"), 6, q.SingleEraInfo("Conway")
        )
        assert data == _mismatch_bytes(7, 6)


def test_debug_ledger_config_fails_closed() -> None:
    """``DebugLedgerConfig`` (Query.hs:275-276) needs the Byron ledger config codec (DEFER-LOW)."""
    cfg, forker = _devnet(DEVNET_ROWS[0])
    with pytest.raises(q.UnsupportedQuery, match="M7.4.27"):
        q.answer_query(cfg, forker, q.DebugLedgerConfig())


# ---------------------------------------------------------------------------
# The Examples mismatches on built states (Cardano/Examples.hs:438-449)
# ---------------------------------------------------------------------------

BYRON_PARAMS = EraParams(100, SlotLength(Fraction(7)), StandardSafeZone(20), 20, None)
SHELLEY_START = mk_upper_bound(BYRON_PARAMS, INIT_BOUND, 10)


def _ext(era: int, tip_era: int | None = None, cds_era: int | None = None) -> ExtLedgerState:
    """A hard fork ``ExtLedgerState`` whose ledger is in ``era`` (Byron's state an undecoded term).

    ``tip_era``/``cds_era`` set the header state's tip and ``ChainDepState``
    eras (default ``era``); ``tip_era`` ``None`` with ``cds_era`` given keeps
    an ``Origin`` tip.
    """
    past = tuple(Past(INIT_BOUND, SHELLEY_START) for _ in range(era))
    ledger = HardForkState(past, Current(SHELLEY_START if era else INIT_BOUND, f"ledger-{era}"))
    c = era if cds_era is None else cds_era
    cds = HardForkState(
        tuple(past[:c]) + (Past(INIT_BOUND, INIT_BOUND),) * max(0, c - era),
        Current(INIT_BOUND, f"cds-{c}"),
    )
    if tip_era is None and cds_era is not None:
        tip: Any = ORIGIN
    else:
        t = era if tip_era is None else tip_era
        tip = AnnTip(1000, 5, OneEraTipInfo(t, b"\x11" * 32))
    return ExtLedgerState(ledger, HeaderState(tip, cds))


NO_CFG = ExtLedgerCfg(TopLevelConfig(None, None, None, None, None, {}))


def test_examples_era_mismatches_are_what_the_walk_builds() -> None:
    """A Shelley query at a Byron ledger is ``MR``; a Byron query at a Shelley ledger ``ML`` (HFQ:398-405)."""
    query = q.BlockQuery(q.QueryIfCurrent(1, sq.GetLedgerTip()))
    _, data = _answer(NO_CFG, _Forker(_ext(0)), query)
    assert data == _golden("Result_EraMismatchByron")
    query = q.BlockQuery(q.QueryIfCurrent(0, hfr.BYRON_GET_UPDATE_INTERFACE_STATE))
    _, data = _answer(NO_CFG, _Forker(_ext(1)), query)
    assert data == _golden("Result_EraMismatchShelley")


def test_header_state_from_another_era_is_haskells_error() -> None:
    """``mustMatchNS`` (HFQ:315-318, 333-335): ``"HeaderState from wrong era"``, ``"AnnTip from wrong era"``."""
    # QFNoTables always forces distribExtLedgerState, even for a mismatching query.
    for query in (
        q.QueryIfCurrent(1, sq.GetEpochNo()),
        q.QueryIfCurrent(3, sq.GetEpochNo()),
    ):
        with pytest.raises(qa.MustMatchNSError, match="^HeaderState from wrong era$"):
            q.answer_query(NO_CFG, _Forker(_ext(1, tip_era=2, cds_era=2)), q.BlockQuery(query))
    with pytest.raises(qa.MustMatchNSError, match="^AnnTip from wrong era$"):
        q.answer_query(
            NO_CFG, _Forker(_ext(1, tip_era=2)), q.BlockQuery(q.QueryIfCurrent(1, sq.GetEpochNo()))
        )
    # At Origin the era is the ChainDepState's (HFQ:327-328): no AnnTip check.
    with pytest.raises(qa.MustMatchNSError, match="^HeaderState from wrong era$"):
        q.answer_query(
            NO_CFG, _Forker(_ext(1, cds_era=2)), q.BlockQuery(q.QueryIfCurrent(1, sq.GetEpochNo()))
        )


def test_table_query_of_the_first_era_does_not_force_the_header_state() -> None:
    """``go (idx :* _) (c :* _) (QZ qry) _`` (HFQ:425-426) never looks at the ledger's ``NS``."""
    broken = _Forker(_ext(1, tip_era=2, cds_era=2))
    lookup = sq.GetUTxOByTxIn(frozenset())
    with pytest.raises(q.UnsupportedQuery, match="Byron era"):
        qa.interpret_query_if_current_lookup(lambda: (), q.QueryIfCurrent(0, lookup), broken)
    with pytest.raises(qa.MustMatchNSError):
        qa.interpret_query_if_current_lookup(lambda: (), q.QueryIfCurrent(1, lookup), broken)
    with pytest.raises(TypeError, match="ByronBlock has no QFTraverseTables query"):
        qa.interpret_query_if_current_traverse(
            lambda: (), q.QueryIfCurrent(0, sq.GetUTxOWhole()), broken
        )


def test_the_era_hook_gets_the_eras_state_and_lazy_configs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``Right $ answerPureBlockQuery c qry st`` with ``distribExtLedgerState``'s era state (HFQ:296-321)."""
    seen: list[tuple[int, Any, Any, Any]] = []

    def hook(era: int, cfgs: Any, query: Any, ext: Any) -> str:
        seen.append((era, cfgs, query, ext))
        return "answer"

    built: list[Any] = []

    def distrib(ei: Any, tlc: Any) -> tuple[Any, ...]:
        built.append(tlc)
        return ("era0", "era1")

    monkeypatch.setattr(qa, "answer_era_pure_block_query", hook)
    monkeypatch.setattr(qa, "distrib_top_level_config", distrib)
    monkeypatch.setattr(qa, "epoch_info_ledger", lambda cfg, st: ("ei", st))
    st = _ext(1)
    result = q.answer_query(
        NO_CFG, _Forker(st), q.BlockQuery(q.QueryIfCurrent(1, sq.GetEpochNo()))
    )
    assert result == "answer"
    ((era, cfgs, query, era_ext),) = seen
    assert (era, query) == (1, sq.GetEpochNo())
    assert built == []  # distribTopLevelConfig is built only when the era forces it
    assert cfgs() == (ExtLedgerCfg("era0"), ExtLedgerCfg("era1"))
    assert built == [NO_CFG.top_level_config]
    assert era_ext.ledger_state == "ledger-1"
    assert era_ext.header_state == HeaderState(AnnTip(1000, 5, b"\x11" * 32), "cds-1")
    assert era_ext.peras_state.peras_epoch_context_resolver == PerasEpochContextResolverError(
        qa.PERAS_DISTRIB_ERROR
    )
    assert era_ext.peras_state.latest_peras_cert_on_chain_round is None
    # A mismatch never builds the configs.
    built.clear()
    q.answer_query(NO_CFG, _Forker(st), q.BlockQuery(q.QueryIfCurrent(3, sq.GetEpochNo())))
    assert built == [] and len(seen) == 1


# ---------------------------------------------------------------------------
# situate and answerQueryAnytime (State/Infra.hs:117-131; HFQ:481-505)
# ---------------------------------------------------------------------------

B1 = Bound(RelativeTime(Fraction(10)), 100, 1, 0)
B2 = Bound(RelativeTime(Fraction(20)), 200, 2, 0)
B3 = Bound(RelativeTime(Fraction(30)), 300, 3, 0)
TELESCOPE = HardForkState((Past(INIT_BOUND, B1), Past(B1, B2)), Current(B2, "st"))


def test_situate_every_clause() -> None:
    """``go (S era) (TS _ st) = SituatedShift``, then the four base clauses (Infra.hs:125-131)."""
    assert situate(0, TELESCOPE) == SituatedPast(Past(INIT_BOUND, B1), 0)  # Z / TS
    assert situate(1, TELESCOPE) == SituatedPast(Past(B1, B2), 1)  # S (Z) / TS (TS)
    assert situate(2, TELESCOPE) == SituatedCurrent(TELESCOPE.current, 2)  # Z / TZ
    assert situate(3, TELESCOPE) == SituatedNext(TELESCOPE.current, 2)  # S (Z) / TZ
    assert situate(4, TELESCOPE) == SituatedFuture(TELESCOPE.current, 2, 4)  # S (S) / TZ
    assert situate(7, TELESCOPE) == SituatedFuture(TELESCOPE.current, 2, 7)
    with pytest.raises(ValueError):
        situate(-1, TELESCOPE)


class _Partial:
    """A per-era partial ledger config: ``singleEraTransition`` returns ``epoch``."""

    def __init__(self, epoch: int | None) -> None:
        self.epoch = epoch
        self.calls: list[tuple[Any, Any, Any]] = []

    def single_era_transition(self, params: Any, start: Any, state: Any) -> int | None:
        self.calls.append((params, start, state))
        return self.epoch


def _anytime_cfg(transition: int | None) -> tuple[HardForkLedgerConfig, list[EraParams]]:
    params = [
        EraParams(100 * (i + 1), SlotLength(Fraction(1)), StandardSafeZone(5), 5, None)
        for i in range(5)
    ]
    per_era = tuple(_Partial(transition if i == 2 else 99) for i in range(5))
    return HardForkLedgerConfig(Shape(tuple(params)), per_era), params


def test_answer_query_anytime_every_clause() -> None:
    """``GetEraStart``: Past start, Current start, Next ``mkUpperBound`` or ``Nothing``, Future ``Nothing``."""
    cfg, params = _anytime_cfg(7)
    assert qa.interpret_query_anytime(cfg, q.GetEraStart(), 0, TELESCOPE) == INIT_BOUND
    assert qa.interpret_query_anytime(cfg, q.GetEraStart(), 1, TELESCOPE) == B1
    assert qa.interpret_query_anytime(cfg, q.GetEraStart(), 2, TELESCOPE) == B2
    nxt = qa.interpret_query_anytime(cfg, q.GetEraStart(), 3, TELESCOPE)
    # The current era's (x's) config and parameters, at the current start and state.
    assert nxt == mk_upper_bound(params[2], B2, 7)
    assert cfg.per_era[2].calls == [(params[2], B2, "st")]
    assert all(not c.calls for i, c in enumerate(cfg.per_era) if i != 2)
    assert qa.interpret_query_anytime(cfg, q.GetEraStart(), 4, TELESCOPE) is None
    cfg_unknown, _ = _anytime_cfg(None)
    assert qa.interpret_query_anytime(cfg_unknown, q.GetEraStart(), 3, TELESCOPE) is None
    with pytest.raises(TypeError):
        qa.answer_query_anytime(cfg, q.GetInterpreter(), situate(0, TELESCOPE))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# GetSystemStart and ConfigSupportsNode
# ---------------------------------------------------------------------------


def test_get_system_start_is_the_first_eras() -> None:
    """``getSameConfigValue`` (HardFork/Combinator/Node.hs:43-56): no check in a release build."""
    byron = SystemStart(datetime(2026, 12, 24, 9, 15, 7, tzinfo=UTC))
    other = SystemStart(datetime(2020, 5, 14, tzinfo=UTC))
    cfgs = (sn.ByronBlockConfig(byron, 42), sn.ShelleyBlockConfig(None, other, 7))
    assert sn.get_system_start(cfgs) == byron
    assert sn.get_network_magic(cfgs) == 42
    assert sn.get_system_start(cfgs[1]) == other and sn.get_network_magic(cfgs[1]) == 7
    with pytest.raises(ValueError):
        sn.get_system_start(())
    cfg = ExtLedgerCfg(TopLevelConfig(None, None, cfgs, None, None, {}))
    result = q.answer_query(cfg, None, q.GetSystemStart())  # the forker is not read
    assert qr.encode_result(q.GetSystemStart(), result, V19) == bytes.fromhex(
        "831907ea1901661b0076548a3f88b000"  # the live 11.2.4 reply's payload (session step 1)
    )


def test_byron_and_shelley_block_configs_from_the_devnet_genesis() -> None:
    """The devnet's Byron ``startTime`` and Shelley ``systemStart`` give one ``SystemStart``."""
    env = VECTORS / "ledger/devnet-conway/env"
    byron = json.loads((env / "byron-genesis.json").read_text())
    shelley = json.loads((env / "shelley-genesis.json").read_text())
    b = sn.byron_block_config(byron["startTime"], byron["protocolConsts"]["protocolMagic"])

    class _G:
        sg_system_start = datetime.fromisoformat(shelley["systemStart"].replace("Z", "+00:00"))
        sg_network_magic = shelley["networkMagic"]

    s = sn.mk_shelley_block_config(None, _G, is_before_conway=False)
    assert b.get_system_start() == s.get_system_start()
    assert b.get_network_magic() == s.get_network_magic() == 42
    assert isinstance(b, sn.ConfigSupportsNode) and isinstance(s, sn.ConfigSupportsNode)
