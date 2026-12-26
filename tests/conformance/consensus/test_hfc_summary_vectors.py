"""vibe's ``hard_fork_summary`` equals Haskell's ``hardForkSummary`` of real snapshots.

``tests/conformance/vectors/consensus/hfc-summary/summary.oracle.jsonl`` holds
the ledger oracle's ``summary`` answer (``encode (mkInterpreter
(hardForkSummary (configLedger cfg) st))``, the bytes of a LocalStateQuery
``GetInterpreter`` answer; HardFork/Combinator/Ledger.hs:326-331,
HardFork/History/Qry.hs:558-564) for db-analyser 11.2.4 V2 snapshots of the
Conway devnet, with their own configuration and with a
``TestDijkstraHardForkAtEpoch`` added (a known transition out of Conway).
Generator: ``python -m vibe.tools.oracle.hfc_summary_vectors``
(infra/ledger-oracle/README.md, "HFC summary vectors").

Each test decodes the same ``state`` file with vibe's disk codec into a
``HardForkLedgerState``, builds the ``HardForkLedgerConfig`` from the same
configuration file, and requires ``encode_interpreter(mk_interpreter(
hard_fork_summary(cfg, st)))`` to equal Haskell's bytes. No Docker.

The ``preview-*`` row is Haskell's verdict on the pre-10.7 preview snapshot
``state`` on the local machine (not in the repository: set
``VIBE_PREVIEW_V2_STATE`` to its path): 11.2.4 rejects it; vibe must reject
the same bytes at the same offset with the same reason.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder, enforce_size
from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
from vibe.cardano.consensus.hardfork.combinator.state import HardForkLedgerState
from vibe.cardano.consensus.hardfork.history.qry import (
    decode_interpreter,
    encode_interpreter,
    mk_interpreter,
)
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.tools.oracle.hfc_summary_vectors import CASES, META, OUT, VECTORS, case_config
from vibe.tools.oracle.ledger import PINNED_IMAGES

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROWS = [json.loads(line) for line in OUT.read_text().splitlines()]
DEVNET_ROWS = [r for r in ROWS if not r["name"].startswith("preview-")]
PREVIEW_ROWS = [r for r in ROWS if r["name"].startswith("preview-")]
PREVIEW_STATE = os.environ.get("VIBE_PREVIEW_V2_STATE")


def _decode_state(data: bytes) -> HardForkLedgerState:
    """The ledger part of a V2 snapshot ``state`` file (Snapshots.hs:401-414, 467)."""
    d = VersionedDecoder(data, 2)
    enforce_size(d, "snapshot", 2)
    d.decode_word8()
    d.decode_list_len()
    return sd.decode_disk_ledger_state_from(d)


def test_meta_records_a_pinned_image() -> None:
    meta = json.loads(META.read_text())
    pins = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert meta["oracle"]["image_id"] in pins
    assert meta["oracle"]["target"] == "cardano-node 11.2.4"
    assert meta["cases"] == len(ROWS)


def test_rows_are_the_generator_cases() -> None:
    strip = ("accepted", "interpreter_cbor", "error_text")
    assert [{k: v for k, v in r.items() if k not in strip} for r in DEVNET_ROWS] == list(CASES)
    assert all(r["accepted"] for r in DEVNET_ROWS)


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"])
def test_hard_fork_summary_matches_haskell(row: dict, tmp_path: Path) -> None:
    config = case_config(row, tmp_path)
    npc = build_node_configuration(["run", "--config", str(config)]).protocol_config
    cfg = cardano_ledger_config(read_cardano_protocol_params(npc))
    st = _decode_state((VECTORS / row["snapshot"] / "state").read_bytes())
    ours = encode_interpreter(mk_interpreter(hard_fork_summary(cfg, st)))
    assert ours.hex() == row["interpreter_cbor"]


@pytest.mark.parametrize("row", DEVNET_ROWS, ids=lambda r: r["name"])
def test_interpreter_codec_round_trips_haskell_bytes(row: dict) -> None:
    data = bytes.fromhex(row["interpreter_cbor"])
    assert encode_interpreter(decode_interpreter(data, 8)) == data


def test_dijkstra_trigger_adds_the_dijkstra_era_summary() -> None:
    """Without a Dijkstra epoch the summary ends in Conway; with one it has eight eras."""
    n = {
        r["name"]: len(decode_interpreter(bytes.fromhex(r["interpreter_cbor"]), 8).summary.eras)
        for r in DEVNET_ROWS
    }
    assert n["devnet-1349"] == n["devnet-n2c-1358"] == 7
    assert all(v == 8 for k, v in n.items() if "dijkstra" in k)


@pytest.mark.oracle  # the preview state file is outside the repository (m7.0.15)
@pytest.mark.parametrize("row", PREVIEW_ROWS, ids=lambda r: r["name"])
def test_pre_10_7_preview_state_is_rejected_like_haskell(row: dict) -> None:
    """11.2.4 cannot read the pre-10.7 preview state; vibe fails at the same byte, same reason."""
    assert row["accepted"] is False
    m = re.search(r'DeserialiseFailure (\d+) "([^"]*)"', row["error_text"])
    assert m, row["error_text"]
    offset, reason = int(m.group(1)), m.group(2)
    if not PREVIEW_STATE:
        pytest.skip("set VIBE_PREVIEW_V2_STATE to the preview snapshot's state file")
    data = Path(PREVIEW_STATE).read_bytes()
    assert hashlib.sha256(data).hexdigest() == row["source_state_sha256"]
    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        _decode_state(data)
    assert f"at byte {offset}:" in str(e.value)
    want = re.fullmatch(
        r"Number of bytes mismatch\. Expected (\d+) number of bytes, but got (\d+)", reason
    )
    assert want, reason
    assert f"expected {want.group(1)} bytes, got {want.group(2)}" in str(e.value)
