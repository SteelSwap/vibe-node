"""The node's mempool at a tip in an era vibe cannot tick yet (M7.8.9, the pre-Conway tip guard).

Haskell's mempool opens and syncs in every era: ``openMempool`` ticks the LedgerDB
tip to the next slot (``tickLedgerState``, Mempool/Impl/Common.hs:338-357) and
computes its capacity from the ticked state (``computeMempoolCapacity``,
Mempool/Capacity.hs:64-90), when it opens and on every sync (Mempool/Init.hs:54-82,
Update.hs:530-692). vibe's Byron and Shelley-to-Babbage era ledgers are DEFER-LOW,
so their tick raises; before the guard the sync watcher, a linked thread of the
node's registry, would raise and take the node down at a fresh database's genesis
on preview, preprod or mainnet. Since M7.8.9 ``CardanoMempoolInstances`` ticks such a
state into ``UnjudgedEraTickedState`` (vibe-only, ``docs/specs/gaps/mempool.md``):
the mempool opens, every tx is refused per transaction with ``MempoolFailClosed``
(no N2C reply), held txs are dropped on a sync, and a tick that lands in Conway
and raises still raises.

The preview chain is the official preview configuration
(``infra/preview-deploy/haskell-preview/config/config.json``): its genesis state is
in Alonzo (Shelley to Alonzo fork at epoch 0), opened through the node's
``openChainDB`` with empty databases (``InitFromGenesis``).
"""

from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import ByronBlockNotSupported
from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    MempoolCapacityBytesOverride,
    MempoolTxRejected,
)
from vibe.cardano.mempool.internal_state import chain_db_ledger_interface
from vibe.cardano.mempool.node_ledger import (
    CARDANO_MEMPOOL_INSTANCES,
    MempoolFailClosed,
    UnjudgedEraTickedState,
    open_node_mempool,
)
from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.txsubmission.cardano_codec import decode_node_to_node_gentx
from vibe.core.resource_registry import with_registry
from vibe.core.stm import atomically

_ROOT = Path(__file__).resolve().parents[4]
PREVIEW_CONFIG = _ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
_GOLDEN = (
    _ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2"
)


def _open_preview_genesis_chain_db(reg: Any) -> tuple[Any, Any]:
    from vibe.cardano.node.chain_db_open import open_chain_db
    from vibe.cardano.storage.chain_db.args import default_args
    from vibe.cardano.testing.fakes.fs import SimHasFS
    from vibe.tools.conformance.blockdiff import devnet_protocol_info

    pinfo, storage = devnet_protocol_info(PREVIEW_CONFIG)
    imm = SimHasFS()
    mounts = {"volatile": SimHasFS(), "ledger": SimHasFS(), "gsm": SimHasFS()}
    chain_db, _ = open_chain_db(
        reg,
        pinfo.pinfo_config,
        pinfo.pinfo_init_ledger,
        lambda _rel: imm,
        lambda rel: mounts[rel.path],
        storage,
        snapshot_delay_rng=random.Random(0),
        def_args=default_args(),
    )
    return chain_db, pinfo


def test_mempool_opens_and_syncs_at_a_preview_genesis_tip() -> None:
    """At the Alonzo genesis tip: the mempool opens, its watcher keeps running, a tx is refused per tx.

    The capacity is the stand-in unit (one byte, ``NoMempoolCapacityBytesOverride``
    doubles it) and an override does not divide by zero. Closing the registry ends
    the watcher without an ``ExceptionInLinkedThread``.
    """
    conway, _ = run_decoder(decode_node_to_node_gentx, (_GOLDEN / "GenTx_Conway").read_bytes())
    with with_registry() as reg:
        chain_db, pinfo = _open_preview_genesis_chain_db(reg)
        assert len(chain_db.get_current_ledger().ledger_state.past) == 4  # Alonzo
        iface = chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, chain_db)
        mp = open_node_mempool(reg, iface, pinfo.pinfo_config.ledger)
        cap = atomically(mp.get_capacity)
        assert cap.tm_phase1.byte_size == ByteSize32(2)
        over = open_node_mempool(
            reg,
            iface,
            pinfo.pinfo_config.ledger,
            capacity_override=MempoolCapacityBytesOverride(ByteSize32(100_000)),
        )
        assert atomically(over.get_capacity).tm_phase1.byte_size == ByteSize32(100_000)
        assert atomically(mp.get_snapshot).snapshot_slot_no == 0
        res = mp.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT, conway)
        assert isinstance(res, MempoolTxRejected)
        assert isinstance(res.err, MempoolFailClosed)
        time.sleep(1.2)  # one watcher re-check
        assert atomically(mp.get_snapshot).snapshot_txs == []


def test_an_unported_tick_gives_the_unjudged_state_but_a_conway_tick_failure_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``apply_chain_tick``: a raising tick of a pre-Conway state (Byron's ``ByronBlockNotSupported``
    included) is caught; the same failure of a Conway state propagates, as Haskell's would
    fail the watcher.
    """
    from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
    from vibe.tools.conformance.cardano_mempool import open_n2c_submit_chain_db

    with with_registry() as reg:
        preview, pinfo = _open_preview_genesis_chain_db(reg)
        conway_db, conway_pinfo = open_n2c_submit_chain_db(reg)
        pre = preview.get_current_ledger().ledger_state
        con = conway_db.get_current_ledger().ledger_state
        inst = CARDANO_MEMPOOL_INSTANCES

        ticked = inst.apply_chain_tick(pinfo.pinfo_config.ledger, 1, pre)
        assert isinstance(ticked, UnjudgedEraTickedState)
        assert inst.get_tip(ticked) == inst.get_tip(pre)
        assert "ALONZO ledger" in ticked.reason.reason

        def byron(*_a: Any) -> Any:
            raise ByronBlockNotSupported("ledger (Byron applyChainTick)")

        monkeypatch.setattr(hfl, "apply_chain_tick", byron)
        assert isinstance(
            inst.apply_chain_tick(pinfo.pinfo_config.ledger, 1, pre), UnjudgedEraTickedState
        )
        with pytest.raises(ByronBlockNotSupported):
            inst.apply_chain_tick(conway_pinfo.pinfo_config.ledger, 1359, con)


def test_the_tick_into_conway_is_not_guarded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard goes by the era the tick lands in (``extendToSlot`` first, HFC Ledger.hs:168-209).

    A pre-Conway tip whose next slot is in Conway (a Babbage tip at the Babbage/Conway
    boundary) ticks with the Conway rules: if that tick, or the Babbage-to-Conway
    translation, raises, the error propagates as Haskell's would fail its watcher. Only
    a pre-Conway era's own transition, translation or tick gives the unjudged state.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
    from vibe.cardano.mempool import node_ledger as nl

    with with_registry() as reg:
        preview, pinfo = _open_preview_genesis_chain_db(reg)
        pre = preview.get_current_ledger().ledger_state
        cfg = pinfo.pinfo_config.ledger
        inst = CARDANO_MEMPOOL_INSTANCES

        def raising(*_a: Any) -> Any:
            raise NotImplementedError("the tick")

        monkeypatch.setattr(hfl, "apply_chain_tick", raising)
        # The tick stays in the tip's era (Alonzo): guarded.
        assert nl._ticked_era_index(cfg, 1, pre) == CardanoEra.ALONZO
        assert isinstance(inst.apply_chain_tick(cfg, 1, pre), UnjudgedEraTickedState)

        # The tick lands in Conway: the Conway tick's failure raises.
        monkeypatch.setattr(nl, "_ticked_era_index", lambda *_a: int(CardanoEra.CONWAY))
        with pytest.raises(NotImplementedError, match="the tick"):
            inst.apply_chain_tick(cfg, 1, pre)

        # The Babbage-to-Conway translation raised: that raises too.
        def into_conway(*_a: Any) -> int:
            raise nl._IntoConwayFailed(NotImplementedError("Babbage to Conway"))

        monkeypatch.setattr(nl, "_ticked_era_index", into_conway)
        with pytest.raises(NotImplementedError, match="Babbage to Conway"):
            inst.apply_chain_tick(cfg, 1, pre)

        # A pre-Conway transition or translation that raises is guarded.
        def pre_conway(*_a: Any) -> int:
            raise NotImplementedError("Alonzo to Babbage")

        monkeypatch.setattr(nl, "_ticked_era_index", pre_conway)
        ticked = inst.apply_chain_tick(cfg, 1, pre)
        assert isinstance(ticked, UnjudgedEraTickedState)
        assert "Alonzo to Babbage" in ticked.reason.reason


def test_reapply_at_the_unjudged_state_invalidates_every_held_tx() -> None:
    """``reapplyTxs`` at an :class:`UnjudgedEraTickedState`: every held tx is invalidated with its
    refusal, none is kept, and the state is returned as it is (SupportsMempool.hs:184-201).
    """
    from vibe.cardano.consensus.ledger.supports_mempool import Invalidated

    st = UnjudgedEraTickedState(object(), 7, MempoolFailClosed("unjudged"))
    txs = [("vtx-a", "ticket-a", "size-a"), ("vtx-b", "ticket-b", "size-b")]
    res = CARDANO_MEMPOOL_INSTANCES.reapply_txs(None, 7, txs, st)
    assert res.invalidated_txs == (
        Invalidated("vtx-a", st.reason),
        Invalidated("vtx-b", st.reason),
    )
    assert res.validated_txs == ()
    assert res.resulting_state is st


def test_a_sync_onto_a_pre_conway_tip_drops_the_held_conway_tx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A mempool holding a Conway tx whose LedgerDB tip moves to a pre-Conway state drops it.

    Haskell: ``implSyncWithLedger`` re-applies the held txs on the new tip and drops the
    ones the ledger rejects, tracing ``TraceMempoolRemoveTxs`` (Mempool/Update.hs:530-692).
    Here the tip moves from the live 11.2.4 node's Conway state (slot 1358, with
    ``control_valid`` admitted) to the official preview genesis state (Alonzo), as a
    rollback across the era boundary would. That state's tick under this mempool's
    configuration is pinned to the unjudged state, so the test exercises the reapply arm
    only; the tick itself is covered above.
    """
    from vibe.cardano.mempool.api import MempoolTxAdded
    from vibe.cardano.mempool.internal_state import LedgerInterface, TraceMempoolRemoveTxs
    from vibe.cardano.mempool.node_ledger import CardanoMempoolInstances
    from vibe.cardano.serialization.gentx import decode_gentx, encode_gentx
    from vibe.tools.conformance import cardano_mempool as cm

    by_label = {r["label"]: r for r in cm.n2c_submit_rows()}
    frame = bytes.fromhex(by_label["control_valid"]["sent_hex"])
    valid, _ = run_decoder(decode_gentx, frame[2:])
    inst = CARDANO_MEMPOOL_INSTANCES
    reason = MempoolFailClosed("the ledger cannot judge this transaction yet (test)")
    traces: list[Any] = []

    with with_registry() as reg:
        conway_db, cpinfo = cm.open_n2c_submit_chain_db(reg)
        preview_db, _ = _open_preview_genesis_chain_db(reg)
        pre = preview_db.get_current_ledger().ledger_state
        current = {"iface": chain_db_ledger_interface(inst, conway_db)}
        iface = LedgerInterface(lambda tx: current["iface"].get_current_ledger_state(tx))

        real_tick = CardanoMempoolInstances.apply_chain_tick

        def tick(self: Any, cfg: Any, slot: int, st: Any) -> Any:
            if st is pre:
                return UnjudgedEraTickedState(st, slot, reason)
            return real_tick(self, cfg, slot, st)

        monkeypatch.setattr(CardanoMempoolInstances, "apply_chain_tick", tick)
        # A simulated clock: the Conway rules judge ``control_valid``, and the wall clock
        # of a loaded machine would trip the timeouts this test does not check (VNODE-814).
        mp = open_node_mempool(
            reg,
            iface,
            cpinfo.pinfo_config.ledger,
            tracer=traces.append,
            clock=cm.sim_mempool_clock(),
        )
        assert isinstance(
            mp.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT, valid), MempoolTxAdded
        )
        assert len(atomically(mp.get_snapshot).snapshot_txs) == 1

        current["iface"] = chain_db_ledger_interface(inst, preview_db)
        snap = mp.test_sync_with_ledger()
        assert snap.snapshot_txs == []
        assert atomically(mp.get_snapshot).snapshot_txs == []
        removed = [t for t in traces if isinstance(t, TraceMempoolRemoveTxs)]
        assert len(removed) == 1
        ((tx, err),) = removed[0].txs
        assert encode_gentx(inst.tx_forget_validated(tx)) == encode_gentx(valid)
        assert err == reason
        assert removed[0].size.ms_num_txs == 0
