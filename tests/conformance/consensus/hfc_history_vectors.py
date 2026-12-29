"""The 3.17a frozen hard-fork vectors, shared by two test modules.

``test_hard_fork_time_vectors.py`` describes both sets and checks the clock and the
in-future judgement against them; ``test_chainsync_slot_time_vectors.py`` checks the
chain-sync client's slot time against the same data. Both import the rows from here,
so the files are indexed once per process.

The rows are :class:`~vibe.tools.testing.lazy_jsonl.RowRef` parametrize values that
keep only the id fields; each test parses its own line (``ref.load()``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.state import HardForkLedgerState
from vibe.cardano.consensus.hardfork.history import Summary
from vibe.cardano.consensus.hardfork.history.qry import decode_interpreter
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.tools.oracle.hfc_summary_vectors import OUT, VECTORS, case_config
from vibe.tools.testing import lazy_jsonl

HISTORY = Path(__file__).resolve().parents[1] / "vectors" / "consensus" / "hfc-history"

#: Haskell's generator summaries with its ``wallclockToSlot``/``slotToWallclock``
#: answers (``hfc-history/summary.jsonl``), by seed.
CASES = lazy_jsonl.index(HISTORY / "summary.jsonl", ("seed", "n_eras"))
#: Haskell's ``hardForkSummary`` of real devnet ledger snapshots (the accepted rows).
DEVNET_ROWS = lazy_jsonl.index(OUT, ("name",), where=lambda r: r["accepted"])


def decode_state(data: bytes) -> HardForkLedgerState:
    """The ledger part of a V2 snapshot ``state`` file (Snapshots.hs:401-414, 467)."""
    d = VersionedDecoder(data, 2)
    enforce_size(d, "snapshot", 2)
    d.decode_word8()
    d.decode_list_len()
    return sd.decode_disk_ledger_state_from(d)


def devnet(row: dict[str, Any], tmp_path: Path) -> tuple[Any, HardForkLedgerState, Summary]:
    """A devnet row's ledger config, vibe's decoded state and Haskell's summary of it."""
    config = case_config(row, tmp_path)
    npc = build_node_configuration(["run", "--config", str(config)]).protocol_config
    cfg = cardano_ledger_config(read_cardano_protocol_params(npc))
    st = decode_state((VECTORS / row["snapshot"] / "state").read_bytes())
    haskell = decode_interpreter(bytes.fromhex(row["interpreter_cbor"]), 8).summary
    return cfg, st, haskell
