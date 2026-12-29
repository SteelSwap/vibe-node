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
(no N2C reply), and a Conway tick that raises still raises.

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
