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

A second chain, ``vectors/block/devnet-conway-genesis-staking``
(``infra/devnet/scripts/genesis_staking_chain.py``, through
``genesis_staking_chain_devnet.sh``), checks the injection with content through the
other source (M7.4.18's held row): create-env writes the pools, stake credentials,
DReps and delegations into the genesis files' ``extraConfig`` (the ``EmbeddedInjection``
source the first chain checks), and the second chain moves them to the legacy fields
(Shelley ``initialFunds`` and ``staking``, Conway ``initialDReps`` and ``delegs``;
``resolveInjectionSource`` with no ``extraConfig`` entry, cardano-ledger Shelley
Transition.hs:497-517) and adds two pools with the old and new field names (owners, a
script reward account, relays of all three kinds, metadata), three staked
credentials, a funded base address, a key and a script DRep, and delegations to a
pool, to a DRep, to both, to ``alwaysAbstain`` and ``alwaysNoConfidence``, and from an
unregistered script credential (``processDelegation``, Conway Deleg.hs:308-375). Its
first block is at slot 4, ``db-analyser --store-ledger 4``.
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
VECTORS = REPO / "tests/conformance/vectors/block"


@dataclasses.dataclass(frozen=True)
class Chain:
    """A frozen devnet chain: its first block's slot and the genesis UTxO size."""

    name: str
    first_slot: int
    snapshot: str
    utxo: int  # Shelley initial funds plus the three Byron balances

    @property
    def dir(self) -> Path:
        return VECTORS / self.name

    @property
    def config(self) -> Path:
        return self.dir / "env/configuration.yaml"


CHAINS = (
    Chain("devnet-conway-chain", 0, "0_db-analyser", 9),
    Chain("devnet-conway-genesis-staking", 4, "4_db-analyser", 10),
)
CHAIN = CHAINS[0].dir
CONFIG = CHAINS[0].config
SNAPSHOT = CHAIN / "snapshot/0_db-analyser"


@pytest.fixture(scope="module", params=CHAINS, ids=[c.name for c in CHAINS])
def chain(request: pytest.FixtureRequest) -> Chain:
    return request.param  # type: ignore[no-any-return]


def genesis_sink_state(config: Path = CONFIG) -> LedgerSinkState:
    """``pInfoInitLedger`` of ``env/`` split as the LedgerDB holds it: the
    ``ExtLedgerState`` with ``EmptyMK`` tables and its UTxO table.
    """
    npc = build_node_configuration(["run", "--config", str(config)])
    params = read_cardano_protocol_params(npc.protocol_config)
    info = protocol_info_cardano(io_has_fs(MountPoint(str(config.parent))), params)
    ext = info.pinfo_init_ledger
    hfs = ext.ledger_state
    cur = hfs.current.current_state
    utxo = dict(iter_tables(cur.shelley_ledger_tables))
    empty = dataclasses.replace(cur, shelley_ledger_tables=None)
    ledger = HardForkState(hfs.past, Current(hfs.current.current_start, empty))
    return LedgerSinkState(dataclasses.replace(ext, ledger_state=ledger), utxo)


@pytest.fixture(scope="module")
def sink(chain: Chain) -> LibraryExtLedgerSink:
    return LibraryExtLedgerSink(chain.config)


@pytest.fixture(scope="module")
def block0(chain: Chain) -> Any:
    b = read_immutable(chain.dir / "immutable")[0]
    assert (b.slot, b.index) == (chain.first_slot, 0)
    return b


@pytest.mark.parametrize("mode", ["validate", "reapply"])
def test_genesis_state_after_block_0_is_db_analysers(
    chain: Chain, sink: LibraryExtLedgerSink, block0: Any, mode: str
) -> None:
    """The ``state`` and ``tables`` files after block 0 are db-analyser's bytes."""
    snapshot = chain.dir / "snapshot" / chain.snapshot
    verdict = sink.apply(genesis_sink_state(chain.config), block0.raw, mode)  # type: ignore[arg-type]
    assert verdict.accepted, verdict.err_text
    st = verdict.state
    assert st is not None
    assert encode_ext_ledger_state_file(st.ext) == (snapshot / "state").read_bytes()
    assert sink.encode_tables(st) == (snapshot / "tables").read_bytes()


def test_block_0_is_empty_and_the_genesis_utxo_is_haskells(
    chain: Chain, sink: LibraryExtLedgerSink
) -> None:
    """The first block holds no transactions, so the UTxO after it is the genesis UTxO;
    vibe's genesis table equals the snapshot's before any block is applied.
    """
    haskell = sink.load_state(chain.dir / "snapshot" / chain.snapshot)
    assert genesis_sink_state(chain.config).utxo == dict(haskell.utxo)
    assert len(haskell.utxo) == chain.utxo
