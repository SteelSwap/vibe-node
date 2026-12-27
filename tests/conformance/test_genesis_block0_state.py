"""vibe's genesis ledger state after the devnet's empty first block, byte for byte against
db-analyser 11.2.4 (M7.4.18, VNODE-559; finding EPOCH-16).

The card's oracle item: on the 11.2.4 ``conway`` devnet (Conway at epoch 0), vibe's
initial ``NewEpochState`` equals the Haskell node's at an empty first block. The frozen
Haskell side is ``tests/conformance/vectors/block/devnet-conway-chain``: its ``env/`` is
the devnet's configuration and genesis files, its ``immutable/`` the chain a live 11.2.4
producer forged (block 0 at slot 0, no transactions), and ``snapshot/0_db-analyser`` the
V2 ledger snapshot db-analyser 11.2.4 wrote after block 0 (``--store-ledger 0``).

vibe builds ``pInfoInitLedger`` with ``protocolInfoCardano`` from ``env/`` (M7.3.16:
Byron genesis, the era translations to Conway at epoch 0 (M7.3.15), the ledger's
``createInitialState`` and ``injectIntoTestState`` (this module: Shelley and Conway
Transition.hs) and ``seedInitialStakeSnapshots``; ouroboros-consensus 88ae3dbc
Ouroboros/Consensus/Cardano/Node.hs:880-960), then applies block 0 through the ledger
glue the LedgerDB forker uses (M7.4.25, ``tickThenApply`` and ``tickThenReapply``,
Storage/LedgerDB/Forker.hs:424-457). The ``state`` file it writes (the
``ExtLedgerState``, with the whole ``NewEpochState``) and the ``tables`` file (the UTxO)
must be db-analyser's, byte for byte.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState
from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file
from vibe.cardano.consensus.ledger.tables import iter_tables
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.tools.conformance.blockdiff import LedgerSinkState, LibraryExtLedgerSink, read_immutable

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[2]
CHAIN = REPO / "tests/conformance/vectors/block/devnet-conway-chain"
CONFIG = CHAIN / "env/configuration.yaml"
SNAPSHOT = CHAIN / "snapshot/0_db-analyser"


def genesis_sink_state() -> LedgerSinkState:
    """``pInfoInitLedger`` of ``env/`` split as the LedgerDB holds it: the
    ``ExtLedgerState`` with ``EmptyMK`` tables and its UTxO table.
    """
    npc = build_node_configuration(["run", "--config", str(CONFIG)])
    params = read_cardano_protocol_params(npc.protocol_config)
    info = protocol_info_cardano(io_has_fs(MountPoint(str(CONFIG.parent))), params)
    ext = info.pinfo_init_ledger
    hfs = ext.ledger_state
    cur = hfs.current.current_state
    utxo = dict(iter_tables(cur.shelley_ledger_tables))
    empty = dataclasses.replace(cur, shelley_ledger_tables=None)
    ledger = HardForkState(hfs.past, Current(hfs.current.current_start, empty))
    return LedgerSinkState(dataclasses.replace(ext, ledger_state=ledger), utxo)


@pytest.fixture(scope="module")
def sink() -> LibraryExtLedgerSink:
    return LibraryExtLedgerSink(CONFIG)


@pytest.fixture(scope="module")
def block0() -> Any:
    b = read_immutable(CHAIN / "immutable")[0]
    assert (b.slot, b.index) == (0, 0)
    return b


@pytest.mark.parametrize("mode", ["validate", "reapply"])
def test_genesis_state_after_block_0_is_db_analysers(
    sink: LibraryExtLedgerSink, block0: Any, mode: str
) -> None:
    """The ``state`` and ``tables`` files after block 0 are db-analyser's bytes."""
    verdict = sink.apply(genesis_sink_state(), block0.raw, mode)  # type: ignore[arg-type]
    assert verdict.accepted, verdict.err_text
    st = verdict.state
    assert st is not None
    assert encode_ext_ledger_state_file(st.ext) == (SNAPSHOT / "state").read_bytes()
    assert sink.encode_tables(st) == (SNAPSHOT / "tables").read_bytes()


def test_block_0_is_empty_and_the_genesis_utxo_is_haskells(sink: LibraryExtLedgerSink) -> None:
    """The first block holds no transactions, so the UTxO after it is the genesis UTxO;
    vibe's genesis table equals the snapshot's before any block is applied.
    """
    haskell = sink.load_state(SNAPSHOT)
    assert genesis_sink_state().utxo == dict(haskell.utxo)
    assert len(haskell.utxo) == 9  # six Shelley initial funds, three Byron balances
