"""The node's Cardano mempool (``MempoolImpl`` over ``CardanoMempoolInstances``) on a frozen Haskell state (m7.8.9d).

The tx differentials hold vibe's whole mempool to cardano-node 11.2.4's verdicts:
``addTx`` with its two FIFOs, ``txMeasurePhase1``, the forker read of the
transaction's keys, ``applyMempoolDiffs``, ``txMeasurePhase2``, the capacity checks,
``applyTx`` and the timeouts (ouroboros-consensus 88ae3dbc Mempool/Update.hs:60-454),
over the hard fork ``LedgerSupportsMempool`` of m7.8.9c and the Conway era entry of
m7.8.9b (:class:`vibe.cardano.mempool.node_ledger.CardanoMempoolInstances`), and its
revalidation on a ledger change (``implSyncWithLedger``, Update.hs:529-692;
``revalidateTxsFor``, Mempool/Impl/Common.hs:423-528).

The Haskell side froze a *ticked* ``NewEpochState``: the devnet-conway snapshot
(tip at slot 1349) ticked to slot 1350 by the oracle (``tick``, ``applyChainTick``
of the hard fork block), the state the node's mempool validates against
(``tickLedgerState``, Common.hs:338-358). This module puts that state where the
mempool reads its ledger:

* :class:`FrozenLedgerDB` is a ``LedgerInterface`` (Common.hs:230-245) whose LedgerDB
  tip is the devnet-conway snapshot's hard fork telescope (its past eras and
  ``currentStart`` as Haskell wrote them) with the frozen ``NewEpochState`` in its
  Conway era and its UTxO unstowed into an in-memory table
  (``unstowLedgerTables``, Shelley/Ledger/Ledger.hs:443-456), read through a
  read-only forker (``roforkerReadTables``: ``Map.restrictKeys``,
  V2/InMemory.hs:118-119);
* :class:`FrozenTick` is the Conway era's ``applyChainTickLedgerResult`` for that
  state only: the state is already Haskell's tick to ``slot``, so it is returned
  as the ticked state, and any other slot is refused. The HFC tick around it
  (``extendToSlot``, ``mostRecentTransitionInfo``) is vibe's
  (:func:`vibe.cardano.consensus.hardfork.combinator.ledger.apply_chain_tick`). The
  real Conway tick (plan module 4.25, ``ShelleyBlock``'s ``IsLedger``) is registered
  since M7.4.25, but it would tick the frozen *ticked* state a second time; this
  stand-in is installed only with :func:`frozen_tick`, for the duration of the
  mempool calls that tick (opening it and syncing it), never on a live path.

Since M7.8.9 the node's own wiring is exercised too: :class:`FrozenChainDB` is a
ChainDB the node's ``chain_db_ledger_interface`` reads, and
:func:`open_n2c_submit_chain_db` opens the node's real ChainDB with its LedgerDB at
the tip of the live 11.2.4 LocalTxSubmission session (``n2c_submit.jsonl``).

The mempool runs on a simulated clock (``SimClock``), so validation takes no time:
the timeouts of :data:`~vibe.cardano.mempool.api.MEMPOOL_TIMEOUT_DEFAULTS` are on and
never fire, as for the oracle's pure ``applyTx``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from functools import cache
from typing import Any

from vibe.tools.conformance import txdiff

__all__ = [
    "N2C_SUBMIT",
    "N2C_SUBMIT_CHAIN",
    "CardanoMempoolHarness",
    "FrozenChainDB",
    "FrozenLedgerDB",
    "FrozenTick",
    "GateCorpusMempoolSink",
    "conway_gentx",
    "devnet_ledger_config",
    "frozen_tick",
    "mempool_start_nes",
    "mempool_verdict",
    "n2c_submit_rows",
    "open_n2c_submit_chain_db",
    "sim_mempool_clock",
    "snapshot_telescope",
    "thread",
]

#: The devnet-conway node configuration and snapshot (the ticked states' origin).
CONFIG = txdiff.FIXTURE / "env/configuration.yaml"
SNAPSHOT_STATE = txdiff.FIXTURE / "snapshot/1349_db-analyser/state"
#: The slot the oracle ticked the snapshot to (the tip's slot plus one).
SLOT = 1350


@cache
def devnet_ledger_config() -> Any:
    """The hard fork ``LedgerConfig`` of the devnet-conway node configuration.

    Haskell: ``configLedger`` of ``protocolInfoCardano`` (Cardano/Node.hs:577-583,
    654-822), :func:`vibe.cardano.consensus.hardfork.cardano.node.cardano_ledger_config`.
    """
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration

    npc = build_node_configuration(["run", "--config", str(CONFIG)]).protocol_config
    return cardano_ledger_config(read_cardano_protocol_params(npc))


@cache
def snapshot_telescope() -> Any:
    """The hard fork ``LedgerState`` of the devnet-conway snapshot (``EmptyMK``)."""
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state

    return decode_ext_ledger_state(SNAPSHOT_STATE.read_bytes()).ledger_state


class FrozenTick:
    """The Conway ``applyChainTickLedgerResult`` of a state Haskell already ticked (module docstring).

    Implements :class:`vibe.cardano.consensus.hardfork.combinator.ledger.EraLedger`
    for ticking only. The result is ``TickedShelleyLedgerState`` with the state's tip
    (``untickedShelleyLedgerTip``), its transition info (no epoch boundary is
    crossed) and its ``NewEpochState``, with empty ``DiffMK`` tables: Conway's tick
    changes no UTxO entry (Shelley/Ledger/Ledger.hs:538-570).
    """

    def __init__(self, slot: int = SLOT) -> None:
        self.slot = slot

    def apply_chain_tick_ledger_result(self, evs: Any, cfg: Any, slot: int, st: Any) -> Any:
        from vibe.cardano.consensus.ledger.extended import LedgerResult
        from vibe.cardano.consensus.shelley.ledger import TickedShelleyLedgerState

        if slot != self.slot:
            raise AssertionError(
                f"the frozen state is Haskell's tick to slot {self.slot}, not {slot}"
            )
        return LedgerResult(
            (),
            TickedShelleyLedgerState(
                st.shelley_ledger_tip, st.shelley_ledger_transition, st.shelley_ledger_state, {}
            ),
        )

    def apply_block_ledger_result_with_validation(self, *args: Any) -> Any:
        raise NotImplementedError("FrozenTick ticks only")


@contextmanager
def frozen_tick(slot: int = SLOT) -> Iterator[None]:
    """Install :class:`FrozenTick` as the Conway era ledger inside the ``with`` block (this context only)."""
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator import ledger as hfl

    with hfl.with_era_ledgers({CardanoEra.CONWAY: FrozenTick(slot)}):
        yield


class _TablesForker:
    """A read-only forker over an in-memory UTxO table (``ReadOnlyForker``, Forker.hs:238-250)."""

    def __init__(self, tables: Any) -> None:
        self.tables = tables
        self.closed = False

    def roforker_close(self) -> None:
        self.closed = True

    def roforker_read_tables(self, keys: Any) -> dict[Any, Any]:
        return dict(self.tables.read(keys))


class FrozenLedgerDB:
    """A ``LedgerInterface`` over a frozen ``NewEpochState`` (module docstring).

    :meth:`set` moves the "LedgerDB tip" to another frozen state, under another tip
    (``ShelleyTip``), as adopting a block would; the mempool's sync then sees a new
    tip point and revalidates.
    """

    def __init__(self, nes: Any, tip: Any = None) -> None:
        from vibe.core.stm import TVar

        self.var = TVar(self._state(nes, tip))

    @staticmethod
    def _state(nes: Any, tip: Any) -> tuple[Any, Any]:
        from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
        from vibe.cardano.consensus.ledger.tables import unstow_ledger_tables

        base = snapshot_telescope()
        cur = base.current.current_state
        empty, tables = unstow_ledger_tables(nes)
        era_state = replace(
            cur,
            shelley_ledger_tip=cur.shelley_ledger_tip if tip is None else tip,
            shelley_ledger_state=empty,
            shelley_ledger_tables=None,
        )
        return HardForkState(base.past, Current(base.current.current_start, era_state)), tables

    def set(self, nes: Any, tip: Any) -> None:
        """Make ``nes`` (under ``tip``) the LedgerDB tip."""
        from vibe.core.stm import atomically

        new = self._state(nes, tip)
        atomically(lambda tx: tx.write(self.var, new))

    @property
    def tables(self) -> Any:
        """The current tip's UTxO table."""
        from vibe.core.stm import atomically

        return atomically(lambda tx: tx.read(self.var))[1]

    @property
    def interface(self) -> Any:
        """``LedgerInterface { getCurrentLedgerState }`` (Common.hs:230-245)."""
        from vibe.cardano.mempool.internal_state import LedgerInterface, MempoolLedgerDBView

        var = self.var

        def get_current_ledger_state(tx: Any) -> Any:
            state, tables = tx.read(var)
            return MempoolLedgerDBView(state, lambda: _TablesForker(tables))

        return LedgerInterface(get_current_ledger_state)


def mempool_verdict(res: Any, gtx: Any) -> txdiff.Verdict:
    """The differential's :class:`~vibe.tools.conformance.txdiff.Verdict` of one ``addTx`` result.

    ``MempoolTxAdded``: ``accepted`` under vibe's TxId. ``MempoolTxRejected``: a
    ``ledger_reject`` with the ``ApplyTxErr`` as LocalTxSubmission sends it (the node's
    encoder at ``CardanoNodeToClientVersion19``, ``[[era, ApplyTxError]]``); a
    per-transaction :class:`~vibe.cardano.mempool.node_ledger.MempoolFailClosed` has
    no bytes and the class ``("MempoolFailClosed",)`` (no Haskell verdict to compare).
    """
    from vibe.cardano.mempool.api import MempoolTxRejected
    from vibe.cardano.mempool.node_ledger import (
        MempoolFailClosed,
        MempoolFailClosedNoReply,
        encode_node_apply_tx_err,
    )

    txid = bytes(gtx.tx_id)
    if not isinstance(res, MempoolTxRejected):
        return txdiff.Verdict(txdiff.Stage.ACCEPTED, txid=txid)
    if isinstance(res.err, MempoolFailClosed):
        return txdiff.Verdict(
            txdiff.Stage.LEDGER_REJECT,
            txid=txid,
            err_class=("MempoolFailClosed",),
            err_text=res.err.reason,
        )
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        CARDANO_NODE_TO_CLIENT_VERSION_19,
    )

    try:
        err = encode_node_apply_tx_err(CARDANO_NODE_TO_CLIENT_VERSION_19)(res.err)
    except MempoolFailClosedNoReply as e:  # pragma: no cover - unwrapped above
        raise AssertionError(e) from e
    return txdiff.Verdict(txdiff.Stage.LEDGER_REJECT, txid=txid, err_cbor=err)


class CardanoMempoolHarness:
    """A ``MempoolImpl`` over ``CardanoMempoolInstances`` and a :class:`FrozenLedgerDB`.

    Opened without the sync thread (``openMempoolWithoutSyncThread``, Init.hs:84-102);
    :meth:`sync` is ``testSyncWithLedger``. :meth:`state` and :meth:`restore` read and
    put back the mempool's ``InternalState`` (an immutable value), so one mempool can
    judge each case against the state before its base transaction, as the Haskell
    source did.
    """

    def __init__(
        self,
        nes: Any,
        *,
        tip: Any = None,
        timeout_config: Any = None,
        tracer: Callable[[Any], None] | None = None,
        capacity_override: Any = None,
    ) -> None:
        from vibe.cardano.mempool.api import (
            MEMPOOL_TIMEOUT_DEFAULTS,
            NoMempoolCapacityBytesOverride,
        )
        from vibe.cardano.mempool.init import open_mempool_without_sync_thread
        from vibe.cardano.mempool.internal_state import MempoolClock
        from vibe.cardano.mempool.node_ledger import CARDANO_MEMPOOL_INSTANCES
        from vibe.cardano.testing.mock_ledger import SimClock

        self.events: list[Any] = []
        self.ledger = FrozenLedgerDB(nes, tip)
        self.clock = SimClock()
        self.cfg = devnet_ledger_config()
        self.inst = CARDANO_MEMPOOL_INSTANCES
        with frozen_tick():
            self.mempool = open_mempool_without_sync_thread(
                CARDANO_MEMPOOL_INSTANCES,
                self.ledger.interface,
                self.cfg,
                NoMempoolCapacityBytesOverride()
                if capacity_override is None
                else capacity_override,
                MEMPOOL_TIMEOUT_DEFAULTS if timeout_config is None else timeout_config,
                self.events.append if tracer is None else tracer,
                MempoolClock(self.clock.get_monotonic_time, self.clock.thread_delay),
            )

    def add(self, gtx: Any, *, local: bool = True) -> Any:
        """``addTx`` on behalf of a local client (``Intervene``) or a remote peer."""
        from vibe.cardano.mempool.api import AddTxOnBehalfOf

        who = (
            AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
            if local
            else AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
        )
        return self.mempool.add_tx(who, gtx)

    def state(self) -> Any:
        """The ``InternalState`` now."""
        from vibe.core.stm import atomically, read_tmvar

        return atomically(lambda tx: read_tmvar(tx, self.mempool.mp_env.mp_env_state_var))

    def restore(self, is_: Any) -> None:
        """Put ``is_`` back as the mempool's ``InternalState``."""
        from vibe.core.stm import with_tmvar

        with_tmvar(self.mempool.mp_env.mp_env_state_var, lambda _old: (None, is_))

    def sync(self, slot: int = SLOT) -> Any:
        """``testSyncWithLedger`` with the frozen tick to ``slot``: the new snapshot."""
        with frozen_tick(slot):
            return self.mempool.test_sync_with_ledger()

    def snapshot(self) -> Any:
        """``getSnapshot``."""
        from vibe.core.stm import atomically

        return atomically(self.mempool.get_snapshot)


def sim_mempool_clock() -> Any:
    """A ``MempoolClock`` over a fresh simulated clock (``SimClock``): validation takes no time.

    For the tests that open the node's mempool (``open_node_mempool``) to check its
    wiring, its verdicts or its revalidation, not its timeouts. ``doAddTx`` times
    ``pureTryAddTx`` with ``getMonotonicTime`` under ``timeout (mempoolTimeoutHard
    toCfg)`` (ouroboros-consensus 88ae3dbc Mempool/Update.hs:240-266). Past the hard
    limit a local client's tx (``Intervene``) is rejected with ``MempoolTxTooSlow`` and
    any other add raises ``MkExnMempoolTimeout`` (:285-292); a tx that finishes but took
    longer than ``mempoolTimeoutSoft`` is rejected with ``MempoolTxTooSlow`` whoever
    submitted it (:293-297); both rejections need an era with that error (Conway on,
    :278-284). The measured durations also add up against ``mempoolTimeoutCapacity``
    (:426-429). On the wall clock an overloaded machine trips those limits for corpus
    transactions Haskell accepts, so these tests keep the node's default timeouts on
    and run them on this clock, where they never fire (as in :class:`CardanoMempoolHarness`).
    The timeouts themselves are driven on a ``SimClock``, by ``TestingAddTx`` durations
    or an ``applyTx`` that advances the clock, in
    ``packages/vibe-cardano/tests/mempool/test_mempool_impl.py``,
    ``test_mempool_reader_writer.py`` and ``tests/conformance/test_mempool_traces.py``.
    """
    from vibe.cardano.mempool.internal_state import MempoolClock
    from vibe.cardano.testing.mock_ledger import SimClock

    clock = SimClock()
    return MempoolClock(clock.get_monotonic_time, clock.thread_delay)


def conway_gentx(cbor: bytes) -> Any:
    """The hard fork ``GenTx`` of a Conway transaction (``mkShelleyTx``, Shelley/Ledger/Mempool.hs:226-230),
    decoded as ``decodeNodeToClient`` does (at ``eraProtVerLow``).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.shelley.mempool import mk_shelley_tx

    return mk_shelley_tx(CardanoEra.CONWAY, txdiff._decode_conway_tx(cbor))


def mempool_start_nes() -> Any:
    """The m7.0.10 corpus's frozen ticked ``NewEpochState`` (``apply_tx.meta.json`` ``mempool_start``)."""
    import json

    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    start = json.loads(txdiff.CORPUS_META.read_text())["mempool_start"]
    if start["slot"] != SLOT:
        raise AssertionError(f"the corpus mempool slot is {start['slot']}, not {SLOT}")
    return decode_new_epoch_state(bytes.fromhex(start["nes_cbor"]))


def thread(
    harness: CardanoMempoolHarness, rows: Mapping[int, tuple[bytes, bool]]
) -> dict[int, Any]:
    """Add each Haskell-accepted base transaction in order; the ``InternalState`` before each.

    ``rows`` maps the base's number to ``(cbor, Haskell accepted)``. A base Haskell
    accepted that vibe's mempool rejects is an ``AssertionError``.
    """
    from vibe.cardano.mempool.api import MempoolTxRejected

    before: dict[int, Any] = {}
    for n, (cbor, accepted) in rows.items():
        before[n] = harness.state()
        if accepted:
            res = harness.add(conway_gentx(cbor))
            if isinstance(res, MempoolTxRejected):
                raise AssertionError(
                    f"base {n}: vibe's mempool rejects what Haskell accepted: {res.err!r}"
                )
    return before


class GateCorpusMempoolSink:
    """The M7.4.21 gate corpus through ``MempoolImpl`` over ``CardanoMempoolInstances`` (m7.8.9d).

    The node's whole add path on the corpus's frozen ``pv<N>/pre.nes.cbor.gz`` (the
    ticked ``NewEpochState`` at slot 1350): ``addTx`` on behalf of a local client
    (``Intervene``, as the corpus was judged), the FIFOs and the timeouts on a
    simulated clock. The ``corpus`` family is threaded as Haskell did; every case is
    judged against the mempool's state before its base (or the tick), and the state is
    put back after it. A verdict is ``(stage, txid, err)``: ``err`` the era-local
    ``ApplyTxError`` bytes inside the hard fork error, ``stage`` ``fail_closed`` for a
    transaction the ledger cannot judge yet (a Plutus script, m7.4.9b).
    """

    def __init__(self, pv: int) -> None:
        from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
        from vibe.tools.conformance import tx_corpus

        self.pv = pv
        nes = nes_codec.decode_new_epoch_state(tx_corpus.load_pre(pv), nes_codec.CONWAY)
        self.harness = CardanoMempoolHarness(nes)
        self.start = self.harness.state()
        self.before: dict[int, Any] = {}
        self.setup: Any = None

    def prepare(self, rows: Any, verdicts: Any) -> None:
        """Thread the ``corpus`` family's Haskell-accepted transactions in order, then the
        ``setup`` family (generator version 3) from the tick.
        """
        from vibe.tools.conformance import tx_corpus

        for r, v in zip(rows, verdicts, strict=True):
            if r["family"] != "corpus":
                continue
            self.before[r["index"]] = self.harness.state()
            if v["stage"] == "accepted":
                got = self.add_now(bytes.fromhex(r["cbor"]))
                if got[0] != "accepted":
                    raise AssertionError(f"pv{self.pv} corpus case {r['n']}: {got}")
        self.end = self.harness.state()
        setup_rows = [
            (r, v)
            for r, v in zip(rows, verdicts, strict=True)
            if r["family"] == tx_corpus.SETUP_FAMILY
        ]
        if setup_rows:
            self.harness.restore(self.start)
            self.setup = self.harness.state()
            for r, v in setup_rows:
                if (
                    v["stage"] != "accepted"
                    or self.add_now(bytes.fromhex(r["cbor"]))[0] != "accepted"
                ):
                    self.setup = None
                    break
                self.setup = self.harness.state()
            self.harness.restore(self.end)

    def state_for(self, row: Any) -> Any:
        """The mempool state a case is judged against (``tx_corpus.state_key``)."""
        from vibe.tools.conformance import tx_corpus

        key = tx_corpus.state_key(row)
        if key == "setup":
            if self.setup is None:
                raise AssertionError(f"pv{self.pv}: vibe did not reach the setup state")
            return self.setup
        return self.before[key] if isinstance(key, int) else self.start

    def add_now(self, cbor: bytes) -> tuple[str, str | None, str | None]:
        """``addTx`` on the mempool as it stands; the verdict."""
        from vibe.cardano.binary.decoding import DecoderError
        from vibe.cardano.consensus.hardfork.combinator.mempool import HardForkApplyTxErrFromEra
        from vibe.cardano.mempool.api import MempoolTxRejected
        from vibe.cardano.mempool.node_ledger import MempoolFailClosed

        try:
            gtx = conway_gentx(cbor)
        except DecoderError:
            return ("undecodable", None, None)
        txid = bytes(gtx.tx_id).hex()
        res = self.harness.add(gtx)
        if not isinstance(res, MempoolTxRejected):
            return ("accepted", txid, None)
        if isinstance(res.err, MempoolFailClosed):
            return ("fail_closed", txid, None)
        if not isinstance(res.err, HardForkApplyTxErrFromEra):
            raise AssertionError(f"not an era's ApplyTxErr: {res.err!r}")
        return ("ledger_reject", txid, res.err.error.to_cbor().hex())

    def judge(self, row: Any) -> tuple[str, str | None, str | None]:
        """One case against the mempool's state before its base."""
        state = self.state_for(row)
        self.harness.restore(state)
        try:
            return self.add_now(bytes.fromhex(row["cbor"]))
        finally:
            self.harness.restore(state)


# ---------------------------------------------------------------------------
# Revalidation: implSyncWithLedger against Haskell (m7.8.9d)
# ---------------------------------------------------------------------------

#: The frozen revalidation differential (:func:`freeze_revalidation`).
REVALIDATION = txdiff.FIXTURE.parents[1] / "mempool" / "revalidation_devnet.json"
#: The image the revalidation answers are frozen with (wave Q's pin; ``apply_tx`` and
#: ``digests`` with ``nes``).
REVALIDATION_IMAGE = "vibe-node/ledger-oracle:11.2.4-e4"
#: Every ``REVALIDATION_STRIDE``-th mempool transaction (in order) is in the new tip.
REVALIDATION_STRIDE = 5


def _accepted_rows() -> list[Mapping[str, Any]]:
    return [r for r in txdiff.corpus_rows() if r["accepted"]]


def freeze_revalidation(image: str = REVALIDATION_IMAGE) -> dict[str, Any]:
    """Haskell's answers for a mempool revalidated on a new ledger tip.

    The oracle loads the devnet-conway snapshot and ticks it to slot 1350 (the
    corpus's ``mempool_start``). The mempool holds the corpus's 218 Haskell-accepted
    transactions, in order. The new tip is that ticked state with every
    :data:`REVALIDATION_STRIDE`-th of them applied (``apply_tx`` threaded; one whose
    parent is not in the new tip is not applied): the transactions a block adopted
    on top of the old tip would carry. Then each of the 218 is applied on the new tip
    in order, threading the accepted ones: the transactions Haskell keeps and the
    ``ApplyTxErr`` (``encodeNodeToClient`` at ``CardanoNodeToClientVersion19``) of
    the ones it drops. The new tip's whole ``NewEpochState`` is frozen too
    (``digests`` with ``nes``), so vibe's mempool revalidates against Haskell's own
    state.

    The oracle cannot tick a ticked state, so the new tip is at the old tip's slot
    with the old mempool slot; a block would also move the tip's slot and bump the
    block counts (``nesBcur``), which no transaction's validity reads here. The
    variant with a real block (``apply_block``) is VNODE-755's oracle-ops item.
    """
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    rows = _accepted_rows()
    config = str((txdiff.FIXTURE / "env/configuration.yaml").resolve())
    with SubprocessLedgerOracle(image=image, mounts=[str(txdiff.FIXTURE.resolve())]) as o:
        s0 = o.load_snapshot(str(SNAPSHOT_STATE.parent.resolve()), config)
        t0 = o.tick(s0)
        start = o.digests_detailed(t0, nes=True)
        st, in_tip = t0, []
        for i, r in enumerate(rows):
            if i % REVALIDATION_STRIDE:
                continue
            a = o.apply_tx_detailed(st, bytes.fromhex(r["cbor"]))
            if a.accepted:
                st = str(a.state_id)
                in_tip.append(r["n"])
        tip = o.digests_detailed(st, nes=True)
        cur, answers = st, []
        for r in rows:
            a = o.apply_tx_detailed(cur, bytes.fromhex(r["cbor"]))
            if a.accepted:
                cur = str(a.state_id)
            answers.append(
                {
                    "n": r["n"],
                    "accepted": a.accepted,
                    "err_cbor": None if a.err_cbor is None else a.err_cbor.hex(),
                }
            )
        iid = o.image_id
        target = o.version().get("target")
    require_freezable(iid)
    return {
        "module": "m7.8.9d",
        "what": freeze_revalidation.__doc__.split("\n\n")[1].strip()
        if freeze_revalidation.__doc__
        else "",
        "oracle": {"image_id": iid, "target": target},
        "start_nes_sha256": _sha256_hex(start["nes_cbor"]),
        "slot": SLOT,
        "mempool": [r["n"] for r in rows],
        "in_new_tip": in_tip,
        "new_tip_nes_cbor": tip["nes_cbor"],
        "answers": answers,
    }


def _sha256_hex(h: str) -> str:
    import hashlib

    return hashlib.sha256(bytes.fromhex(h)).hexdigest()


def load_revalidation() -> dict[str, Any]:
    """The frozen revalidation answers."""
    import json

    return json.loads(REVALIDATION.read_text())


#: The new tip's hash: any hash other than the snapshot's makes the mempool sync.
NEW_TIP_HASH = bytes(32)


def revalidate(frozen: Mapping[str, Any]) -> tuple[list[int], dict[int, bytes]]:
    """Vibe's ``implSyncWithLedger`` on the frozen new tip: the kept and the dropped.

    The mempool (:class:`CardanoMempoolHarness`) admits the 218 transactions on the
    corpus's start state; the LedgerDB tip then becomes the frozen new tip state
    (under a new tip point at the same slot) and ``testSyncWithLedger`` revalidates
    (``revalidateTxsFor``, Common.hs:423-528; ``reapplyTxs`` of the hard fork block).
    Returns the corpus numbers of the transactions kept, in order, and the
    ``ApplyTxErr`` bytes (at ``CardanoNodeToClientVersion19``) of each dropped one,
    from ``TraceMempoolRemoveTxs``.
    """
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        CARDANO_NODE_TO_CLIENT_VERSION_19,
    )
    from vibe.cardano.consensus.shelley.ledger import ShelleyTip
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state
    from vibe.cardano.mempool.internal_state import TraceMempoolRemoveTxs
    from vibe.cardano.mempool.node_ledger import encode_node_apply_tx_err

    rows = {r["n"]: r for r in _accepted_rows()}
    harness = CardanoMempoolHarness(mempool_start_nes())
    by_txid: dict[bytes, int] = {}
    for n in frozen["mempool"]:
        gtx = conway_gentx(bytes.fromhex(rows[n]["cbor"]))
        by_txid[bytes(gtx.tx_id)] = n
        harness.add(gtx)
    old = snapshot_telescope().current.current_state.shelley_ledger_tip
    harness.ledger.set(
        decode_new_epoch_state(bytes.fromhex(frozen["new_tip_nes_cbor"])),
        ShelleyTip(old.shelley_tip_slot_no, old.shelley_tip_block_no + 1, NEW_TIP_HASH),
    )
    harness.events.clear()
    snap = harness.sync()
    kept = [
        by_txid[bytes(harness.inst.tx_forget_validated(t[0]).tx_id)] for t in snap.snapshot_txs
    ]
    enc = encode_node_apply_tx_err(CARDANO_NODE_TO_CLIENT_VERSION_19)
    dropped: dict[int, bytes] = {}
    for ev in harness.events:
        if isinstance(ev, TraceMempoolRemoveTxs):
            for gtx, err in ev.txs:
                n = by_txid[bytes(gtx.tx_id)]  # already a GenTx (Common.hs:706-712)
                dropped[n] = enc(err)
    return kept, dropped


# ---------------------------------------------------------------------------
# The node's wiring: chainDBLedgerInterface over a ChainDB (M7.8.9)
# ---------------------------------------------------------------------------


class FrozenChainDB:
    """The two fields of the ``ChainDB`` record ``chainDBLedgerInterface`` reads, over frozen states.

    ``get_current_ledger`` (``getCurrentLedger``, Storage/ChainDB/API.hs:248) gives an
    ``ExtLedgerState``-shaped value whose ``ledger_state`` is a :class:`FrozenLedgerDB`
    state; ``open_read_only_forker_at_point`` (Query.hs:347-352) gives a read-only forker
    over that state's UTxO table. :meth:`set` moves the tip as adopting a block would.

    The tip is held in a plain attribute, not a ``vibe.core.stm`` ``TVar``, as vibe's
    LedgerDB publishes its tip (``chain_db_ledger_interface``'s docstring): a waiting
    sync watcher sees a new tip at its next re-run, within ``atomically``'s 1 s re-check.
    A test adapter for the node's wiring
    (``open_node_mempool(registry, chain_db_ledger_interface(...), cfg)``), never on a
    live path.
    """

    def __init__(self, nes: Any, tip: Any = None) -> None:
        self._state = FrozenLedgerDB._state(nes, tip)
        self.opened: list[Any] = []

    def set(self, nes: Any, tip: Any) -> None:
        """Make ``nes`` (under ``tip``) the LedgerDB tip."""
        self._state = FrozenLedgerDB._state(nes, tip)

    def get_current_ledger(self) -> Any:
        from types import SimpleNamespace

        return SimpleNamespace(ledger_state=self._state[0])

    def open_read_only_forker_at_point(self, target: Any) -> Any:
        self.opened.append(target)
        return _TablesForker(self._state[1])


#: The live 11.2.4 LocalTxSubmission session (m7.0.10b) and its chain's snapshot at the tip.
N2C_SUBMIT = txdiff.VECTORS / "n2c_submit.jsonl"
N2C_SUBMIT_CHAIN = txdiff.VECTORS / "devnet-conway-n2c"


def n2c_submit_rows() -> list[dict[str, Any]]:
    """The 12 frames the live node received, in order, with its answers."""
    import json

    return [json.loads(x) for x in N2C_SUBMIT.read_text().splitlines() if x.strip()]


def open_n2c_submit_chain_db(registry: Any) -> tuple[Any, Any]:
    """The node's ChainDB (``openChainDB``) with its LedgerDB at the session's tip state; and the ``ProtocolInfo``.

    ``protocolInfoCardano`` of the devnet-conway-n2c node configuration
    (:func:`vibe.tools.conformance.blockdiff.devnet_protocol_info`), and
    :func:`vibe.cardano.node.chain_db_open.open_chain_db` with an empty ImmutableDB,
    VolatileDB and ``ledger/`` mount over an in-memory file system, so the LedgerDB's
    ``initialize`` starts from its genesis argument (``InitFromGenesis``, LedgerDB/API.hs:
    590-606). That argument (``pInfoInitLedger`` in the node) is the frozen
    ``1358_db-analyser`` snapshot instead: the ``ExtLedgerState`` the live node held at
    the session's tip, slot 1358, with its UTxO table. The fixture has no ImmutableDB
    chunks, so this is how the LedgerDB anchor becomes that state. The ChainDB's
    background threads run, as in the node. The real era ledgers are registered
    (Conway's tick, M7.4.25).
    """
    import dataclasses
    import random

    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator.ledger import era_ledger
    from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
    from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
    from vibe.cardano.consensus.shelley.snapshot_codec import decode_snapshot_tables
    from vibe.cardano.node.chain_db_open import open_chain_db
    from vibe.cardano.storage.chain_db.args import default_args
    from vibe.cardano.testing.fakes.fs import SimHasFS
    from vibe.tools.conformance.blockdiff import devnet_protocol_info

    pinfo, storage = devnet_protocol_info(N2C_SUBMIT_CHAIN / "env/configuration.yaml")
    snap = N2C_SUBMIT_CHAIN / "snapshot/1358_db-analyser"
    ext = decode_ext_ledger_state((snap / "state").read_bytes())
    tables = decode_snapshot_tables(ext.ledger_state, (snap / "tables").read_bytes())
    tele = ext.ledger_state
    cur = dataclasses.replace(tele.current.current_state, shelley_ledger_tables=tables)
    init = dataclasses.replace(
        ext, ledger_state=HardForkState(tele.past, Current(tele.current.current_start, cur))
    )
    era_ledger(CardanoEra.CONWAY)  # registers the real era ledgers, as run.py does
    imm = SimHasFS()
    mounts = {"volatile": SimHasFS(), "ledger": SimHasFS(), "gsm": SimHasFS()}
    chain_db, _args = open_chain_db(
        registry,
        pinfo.pinfo_config,
        init,
        lambda _rel: imm,
        lambda rel: mounts[rel.path],
        storage,
        snapshot_delay_rng=random.Random(0),
        def_args=default_args(),
    )
    return chain_db, pinfo


def main(argv: list[str] | None = None) -> int:
    import argparse
    import json
    import os

    p = argparse.ArgumentParser(description="m7.8.9d: freeze the mempool revalidation answers")
    p.add_argument("--freeze-revalidation", action="store_true", required=True)
    p.add_argument(
        "--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", REVALIDATION_IMAGE)
    )
    args = p.parse_args(argv)
    frozen = freeze_revalidation(args.image)
    REVALIDATION.parent.mkdir(parents=True, exist_ok=True)
    REVALIDATION.write_text(json.dumps(frozen, indent=1, sort_keys=True) + "\n")
    kept = sum(a["accepted"] for a in frozen["answers"])
    print(
        f"froze {len(frozen['answers'])} answers ({kept} kept) with {frozen['oracle']['image_id']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
