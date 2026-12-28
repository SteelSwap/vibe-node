"""Answering the hard fork ``BlockQuery``: the HFC's ``BlockSupportsLedgerQuery`` instance.

Haskell, at the cardano-node 11.2.4 pins (ouroboros-consensus 88ae3dbc), in
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Ledger/Query.hs``
(``HFQ`` below):

* ``instance BlockSupportsLedgerQuery (HardForkBlock xs)`` (HFQ:211-266):
  ``answerPureBlockQuery`` dispatches on the three constructors;
  ``answerBlockQueryLookup``/``answerBlockQueryTraverse`` take only
  ``QueryIfCurrent`` (the other two are ``QFNoTables``);
* ``answerBlockQueryHelper`` (HFQ:269-291), ``distribExtLedgerState``
  (HFQ:296-321), ``distribHeaderState`` (HFQ:326-336);
* ``interpretQueryIfCurrent`` (HFQ:384-406), ``interpretQueryIfCurrentLookup``
  (HFQ:408-431), ``interpretQueryIfCurrentTraverse`` (HFQ:433-456);
* ``interpretQueryAnytime``/``answerQueryAnytime`` (HFQ:473-514);
* ``interpretQueryHardFork`` (HFQ:540-551).

Haskell's ``QueryIfCurrent`` is an ``NS`` walked in step with the ledger's
``NS``; vibe holds the query's era as an index. The walk comes down to:

* ``QFNoTables``: the query's era equals the ledger's, so the era answers
  (``Right``); otherwise ``Left`` the :class:`MismatchEraInfo` of the query's
  era against the ledger's (``ML`` when the query's era is earlier, ``MR``
  when it is later; one flat value here, :func:`match_era`).
* ``QFLookupTables``/``QFTraverseTables``: the walk answers as soon as it
  reaches the query's era, **whether or not the ledger is in that era**
  (HFQ:426-427, 451-452: ``go (idx :* _) (c :* _) (QZ qry) _``), and gives
  ``Left`` only for a query from an era later than the ledger's. So a lookup
  query of an earlier era goes to the era's ``answerBlockQueryHFLookup``.

Haskell is lazy and vibe follows its forcing order: the per-era configs
(``distribTopLevelConfig`` over ``epochInfoLedger``) are built only for an
era that answers, and ``distribExtLedgerState``'s ``mustMatchNS`` checks run
where Haskell's pattern match forces them (every ``QFNoTables`` query; a
lookup or traverse query of an era after the first).

The era's own answer (``answerPureBlockQuery`` of the Shelley block,
``answerBlockQueryHFLookup``/``answerBlockQueryHFTraverse`` of
``BlockSupportsHFLedgerQuery``) is plan module 8.13. The traverse hook is the
Cardano instance's since m7.8.13c
(:mod:`vibe.cardano.consensus.hardfork.cardano.query_hf`); until their parts
land the pure and lookup hooks raise
:class:`~vibe.cardano.consensus.ledger.query.UnsupportedQuery`, so the
connection closes instead of answering (gap entry "LocalStateQuery fails
closed on the queries vibe cannot answer yet").

Implementation module (plan module 8.12, part b), called by
:func:`vibe.cardano.consensus.ledger.query.answer_query`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import era_name
from vibe.cardano.consensus.hardfork.combinator.basics import distrib_top_level_config
from vibe.cardano.consensus.hardfork.combinator.block import distrib_ann_tip
from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
from vibe.cardano.consensus.hardfork.combinator.state import (
    HardForkLedgerConfig,
    HardForkLedgerState,
    SituatedCurrent,
    SituatedFuture,
    SituatedNext,
    SituatedPast,
    epoch_info_ledger,
    match_era,
    situate,
)
from vibe.cardano.consensus.hardfork.history.qry import Interpreter, mk_interpreter
from vibe.cardano.consensus.hardfork.history.summary import Bound, mk_upper_bound
from vibe.cardano.consensus.header_validation import HeaderState
from vibe.cardano.consensus.ledger.extended import (
    ExtLedgerCfg,
    ExtLedgerState,
    PerasEpochContextResolverError,
    PerasState,
)
from vibe.cardano.consensus.ledger.query import (
    GetCurrentEra,
    GetEraStart,
    GetInterpreter,
    HardForkBlockQuery,
    MismatchEraInfo,
    QueryAnytime,
    QueryAnytimeQuery,
    QueryHardFork,
    QueryHardForkQuery,
    QueryIfCurrent,
    UnsupportedQuery,
)
from vibe.cardano.network.block import Origin

__all__ = [
    "PERAS_DISTRIB_ERROR",
    "MustMatchNSError",
    "answer_block_query_hf_lookup",
    "answer_block_query_hf_traverse",
    "answer_block_query_lookup",
    "answer_block_query_traverse",
    "answer_era_pure_block_query",
    "answer_pure_block_query",
    "answer_query_anytime",
    "distrib_ext_ledger_state",
    "distrib_header_state",
    "interpret_query_anytime",
    "interpret_query_hard_fork",
    "interpret_query_if_current",
    "interpret_query_if_current_lookup",
    "interpret_query_if_current_traverse",
]

type EraConfigs = Callable[[], tuple[ExtLedgerCfg, ...]]
"""The lazy ``NP ExtLedgerCfg xs``: built only when an era answers."""

PERAS_DISTRIB_ERROR = (
    "distribExtLedgerState: single-era Peras epoch context resolution queries are not "
    "supported. Implement them via Hard Fork queries instead."
)
"""The ``PerasEpochContextResolverError`` text of a per-era ``ExtLedgerState`` (HFQ:309-312)."""


class MustMatchNSError(RuntimeError):
    """Two ``NS`` values that must name the same era do not: Haskell's ``error``.

    ``mustMatchNS lbl f g`` calls ``error (lbl <> " from wrong era")`` (sop-extras
    ``Data.SOP.Match``, read at ouroboros-consensus ``61cf7744c^:sop-extras/src/Data/SOP/Match.hs:251-257``,
    before the library left the tree; not vendored at the pins). The LSQ
    server thread dies with it and the connection closes.
    """

    def __init__(self, label: str) -> None:
        """``label`` is ``"HeaderState"`` or ``"AnnTip"``."""
        super().__init__(f"{label} from wrong era")
        self.label = label


# ---------------------------------------------------------------------------
# distribExtLedgerState / distribHeaderState (HFQ:296-336)
# ---------------------------------------------------------------------------


def distrib_header_state(hs: HeaderState[Any]) -> tuple[int, HeaderState[Any]]:
    """``distribHeaderState``: the era of a hard fork header state and that era's header state.

    At ``Origin`` the era is the ``ChainDepState`` telescope's; otherwise the
    tip's era must be the telescope's (``mustMatchNS "AnnTip"``).

    Haskell: ``distribHeaderState`` (HFQ:326-336).
    """
    cds = hs.header_state_chain_dep
    cds_era = len(cds.past)
    tip = hs.header_state_tip
    if isinstance(tip, Origin):
        return cds_era, HeaderState(tip, cds.current.current_state)
    tip_era, era_tip = distrib_ann_tip(tip)
    if tip_era != cds_era:
        raise MustMatchNSError("AnnTip")
    return cds_era, HeaderState(era_tip, cds.current.current_state)


def distrib_ext_ledger_state(
    ext: ExtLedgerState[HardForkLedgerState],
) -> tuple[int, ExtLedgerState]:
    """``distribExtLedgerState``: the ledger's era and that era's ``ExtLedgerState``.

    The header state's era must be the ledger's (``mustMatchNS
    "HeaderState"``). The era's ``PerasState`` keeps the latest certificate
    round and replaces the resolver with :data:`PERAS_DISTRIB_ERROR`.

    Haskell: ``distribExtLedgerState`` (HFQ:296-321).
    """
    hs_era, era_hs = distrib_header_state(ext.header_state)
    st = ext.ledger_state
    ledger_era = len(st.past)
    if hs_era != ledger_era:
        raise MustMatchNSError("HeaderState")
    peras = PerasState(
        PerasEpochContextResolverError(PERAS_DISTRIB_ERROR),
        ext.peras_state.latest_peras_cert_on_chain_round,
    )
    return ledger_era, ExtLedgerState(st.current.current_state, era_hs, peras)


def _era_configs(config: ExtLedgerCfg, st: HardForkLedgerState) -> EraConfigs:
    """``hmap ExtLedgerCfg $ distribTopLevelConfig ei cfg`` with ``ei = epochInfoLedger lcfg st``,
    as a thunk (HFQ:240-242, 285-288).
    """
    cfg = config.top_level_config

    def build() -> tuple[ExtLedgerCfg, ...]:
        ei = epoch_info_ledger(cfg.ledger, st)
        return tuple(ExtLedgerCfg(c) for c in distrib_top_level_config(ei, cfg))

    return build


# ---------------------------------------------------------------------------
# The era hooks (plan module 8.13)
# ---------------------------------------------------------------------------


def _not_yet(era: int, what: str, query: object) -> UnsupportedQuery:
    return UnsupportedQuery(
        query,
        f"{what} of the {era_name(era)} era is plan module 8.13 (m7.8.13b)",
    )


def answer_era_pure_block_query(
    era: int, cfgs: EraConfigs, query: object, ext: ExtLedgerState
) -> object:
    """The era's ``answerPureBlockQuery c qry st`` (HFQ:398-399); fails closed until 8.13.

    ``cfgs()[era]`` is the era's ``ExtLedgerCfg``, ``ext`` the era's
    ``ExtLedgerState`` (:func:`distrib_ext_ledger_state`).
    """
    raise _not_yet(era, "answerPureBlockQuery", query)


def answer_block_query_hf_lookup(
    era: int, cfgs: EraConfigs, query: object, forker: object
) -> object:
    """``answerBlockQueryHFLookup idx c qry forker`` (HFQ:426-427); fails closed until 8.13."""
    raise _not_yet(era, "answerBlockQueryHFLookup", query)


def answer_block_query_hf_traverse(
    era: int, cfgs: EraConfigs, query: object, forker: object
) -> object:
    """``answerBlockQueryHFTraverse idx c qry forker`` (HFQ:451-452): the Cardano instance's (m7.8.13c).

    :func:`vibe.cardano.consensus.hardfork.cardano.query_hf.answer_block_query_hf_traverse`
    range-reads the forker's tables. ``cfgs`` is not forced: no traversing
    answer reads the era's ``ExtLedgerCfg``.
    """
    from vibe.cardano.consensus.hardfork.cardano.query_hf import (
        answer_block_query_hf_traverse as cardano_traverse,
    )

    return cardano_traverse(era, query, forker)


# ---------------------------------------------------------------------------
# QueryIfCurrent (HFQ:384-456)
# ---------------------------------------------------------------------------


def _mismatch(query: QueryIfCurrent, ledger: HardForkLedgerState) -> MismatchEraInfo:
    """``ML (queryInfo qry) (ledgerInfo <$> st)`` or ``MR (hardForkQueryInfo qry) (ledgerInfo st)``.

    Both sides are era names (``singleEraInfo``), so the flat value is
    :func:`match_era`'s.
    """
    m = match_era(query.era_index, ledger)
    assert m is not None  # the callers compare the eras first
    return m


def interpret_query_if_current(
    cfgs: EraConfigs, query: QueryIfCurrent, ext: ExtLedgerState[HardForkLedgerState]
) -> object:
    """``interpretQueryIfCurrent``: the era's answer, or ``Left`` the mismatch.

    ``distribExtLedgerState`` is always forced (the walk matches on the
    ledger's ``NS``), so a header state from another era than the ledger
    raises :class:`MustMatchNSError` first.

    Haskell: ``interpretQueryIfCurrent`` (HFQ:384-406).
    """
    ledger_era, era_ext = distrib_ext_ledger_state(ext)
    if query.era_index == ledger_era:
        return answer_era_pure_block_query(ledger_era, cfgs, query.query, era_ext)
    return _mismatch(query, ext.ledger_state)


def _interpret_tables(
    hook: Callable[[int, EraConfigs, object, object], object],
    cfgs: EraConfigs,
    query: QueryIfCurrent,
    forker: object,
) -> object:
    """The shared walk of ``interpretQueryIfCurrentLookup``/``...Traverse`` (HFQ:408-456)."""
    ext = forker.roforker_get_ledger_state()  # type: ignore[attr-defined]
    era = query.era_index
    if era == 0:
        # go (idx :* _) (c :* _) (QZ qry) _: the ledger's NS is not looked at.
        return hook(era, cfgs, query.query, forker)
    ledger_era, _ = distrib_ext_ledger_state(ext)  # forced by the (S st) pattern
    if era <= ledger_era:
        return hook(era, cfgs, query.query, forker)
    return _mismatch(query, ext.ledger_state)


def interpret_query_if_current_lookup(
    cfgs: EraConfigs, query: QueryIfCurrent, forker: object
) -> object:
    """``interpretQueryIfCurrentLookup``: answer at the query's era, ``Left`` only for a later era.

    Haskell: ``interpretQueryIfCurrentLookup`` (HFQ:408-431).
    """
    return _interpret_tables(answer_block_query_hf_lookup, cfgs, query, forker)


def interpret_query_if_current_traverse(
    cfgs: EraConfigs, query: QueryIfCurrent, forker: object
) -> object:
    """``interpretQueryIfCurrentTraverse``: as the lookup walk, with the traverse hook.

    Haskell: ``interpretQueryIfCurrentTraverse`` (HFQ:433-456).
    """
    return _interpret_tables(answer_block_query_hf_traverse, cfgs, query, forker)


# ---------------------------------------------------------------------------
# QueryAnytime (HFQ:473-514)
# ---------------------------------------------------------------------------


def answer_query_anytime(
    cfg: HardForkLedgerConfig, query: QueryAnytimeQuery, situated: object
) -> Bound | None:
    """``answerQueryAnytime``: ``GetEraStart`` of a situated era.

    Past: its start. Current: its start. Next: the current era's end, if the
    current era knows it (``mkUpperBound`` of the current era's parameters
    and start at ``singleEraTransition``'s epoch), else ``Nothing``. Future:
    ``Nothing``. ``SituatedShift`` is the situated value's position, so the
    configuration and parameters read are those of that era (the ``x`` of
    each constructor).

    Haskell: ``answerQueryAnytime`` (HFQ:484-514).
    """
    if not isinstance(query, GetEraStart):
        raise TypeError(f"not a QueryAnytime: {query!r}")
    match situated:
        case SituatedFuture():
            return None
        case SituatedPast(past=past):
            return past.past_start
        case SituatedCurrent(current=cur):
            return cur.current_start
        case SituatedNext(current=cur, position=x):
            params = cfg.shape.eras[x]
            epoch = cfg.per_era[x].single_era_transition(
                params, cur.current_start, cur.current_state
            )
            if epoch is None:
                return None
            return mk_upper_bound(params, cur.current_start, epoch)
    raise TypeError(f"not a Situated: {situated!r}")


def interpret_query_anytime(
    cfg: HardForkLedgerConfig, query: QueryAnytimeQuery, era: int, st: HardForkLedgerState
) -> Bound | None:
    """``interpretQueryAnytime cfg query (EraIndex era) st = answerQueryAnytime cfg query (situate era st)``.

    Haskell: ``interpretQueryAnytime`` (HFQ:473-482).
    """
    return answer_query_anytime(cfg, query, situate(era, st))


# ---------------------------------------------------------------------------
# QueryHardFork (HFQ:540-551)
# ---------------------------------------------------------------------------


def interpret_query_hard_fork(
    cfg: HardForkLedgerConfig, query: QueryHardForkQuery, st: HardForkLedgerState
) -> Interpreter | int:
    """``GetInterpreter``: ``mkInterpreter (hardForkSummary cfg st)``; ``GetCurrentEra``: the tip's era.

    Haskell: ``interpretQueryHardFork`` (HFQ:540-551).
    """
    match query:
        case GetInterpreter():
            return mk_interpreter(hard_fork_summary(cfg, st))
        case GetCurrentEra():
            return len(st.past)  # eraIndexFromNS (State.tip st)
    raise TypeError(f"not a QueryHardFork: {query!r}")


# ---------------------------------------------------------------------------
# BlockSupportsLedgerQuery (HardForkBlock xs) (HFQ:211-291)
# ---------------------------------------------------------------------------


def answer_pure_block_query(
    config: ExtLedgerCfg, query: HardForkBlockQuery, ext: ExtLedgerState[HardForkLedgerState]
) -> object:
    """``answerPureBlockQuery`` of the hard fork block: a ``QFNoTables`` query on the ledger state.

    ``QueryIfCurrent`` to :func:`interpret_query_if_current` with the per-era
    configs (``distribTopLevelConfig`` over ``epochInfoLedger``, built only if
    the era answers); ``QueryAnytime`` to :func:`interpret_query_anytime` and
    ``QueryHardFork`` to :func:`interpret_query_hard_fork`, both with the
    ``HardForkLedgerConfig`` (``configLedger cfg``).

    Haskell: ``answerPureBlockQuery`` (HFQ:219-243).
    """
    st = ext.ledger_state
    lcfg = config.top_level_config.ledger
    match query:
        case QueryIfCurrent():
            return interpret_query_if_current(_era_configs(config, st), query, ext)
        case QueryAnytime(query=q, era_index=era):
            return interpret_query_anytime(lcfg, q, era, st)
        case QueryHardFork(query=q):
            return interpret_query_hard_fork(lcfg, q, st)
    raise TypeError(f"not a hard fork BlockQuery: {query!r}")


def _answer_block_query_helper(
    f: Callable[[EraConfigs, QueryIfCurrent, object], object],
    config: ExtLedgerCfg,
    query: HardForkBlockQuery,
    forker: object,
) -> object:
    """``answerBlockQueryHelper``: the per-era configs of the forker's state, then ``f``.

    Haskell: ``answerBlockQueryHelper`` (HFQ:269-291); the instance applies it
    to ``QueryIfCurrent`` only (HFQ:245-248), the one constructor with table
    footprints.
    """
    if not isinstance(query, QueryIfCurrent):
        raise TypeError(f"only QueryIfCurrent reads the ledger tables: {query!r}")
    st = forker.roforker_get_ledger_state().ledger_state  # type: ignore[attr-defined]
    return f(_era_configs(config, st), query, forker)


def answer_block_query_lookup(
    config: ExtLedgerCfg, query: HardForkBlockQuery, forker: object
) -> object:
    """``answerBlockQueryLookup cfg (QueryIfCurrent q)`` (HFQ:245-246)."""
    return _answer_block_query_helper(interpret_query_if_current_lookup, config, query, forker)


def answer_block_query_traverse(
    config: ExtLedgerCfg, query: HardForkBlockQuery, forker: object
) -> object:
    """``answerBlockQueryTraverse cfg (QueryIfCurrent q)`` (HFQ:247-248)."""
    return _answer_block_query_helper(interpret_query_if_current_traverse, config, query, forker)
