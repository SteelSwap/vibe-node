"""A snapshot-to-slot replay through the Shelley ledger glue, block by block against Haskell (m7.4.25).

VNODE-529, finding LTX-1, acceptance (1) "a Mithril/preview A->B replay through
the glue" and (2) "a 1,000-block tick_then_reapply checked against db-analyser
--store-ledger". The Haskell side is frozen by ``python -m
vibe.tools.oracle.replay_vectors`` with the pinned e5 ledger oracle: from a
db-analyser 11.2.4 start snapshot A, every block after A up to the first at or
after the end slot, through ``apply_block`` (the LedgerDB forker's
``tickThenApply``, Storage/LedgerDB/Forker.hs:424-457), each new state's
``ExtLedgerState`` and UTxO digests (and the whole ``NewEpochState``'s where the
freeze asked for it), plus the control: the state the oracle reached is
db-analyser's own snapshot B at the end slot (``db-analyser --analyse-from A
--store-ledger B``, which replays with ``tickThenReapply``,
Cardano/Tools/DBAnalyser/Analysis.hs:431-479, app/DBAnalyser/Parsers.hs:193-200).

vibe loads A's ``state`` and ``tables`` files (both re-encode to A's bytes), then
runs every block through
:class:`~vibe.cardano.storage.ledger_db.ext_ledger.ExtLedgerApplyBlock` with the
forker's restricted-table contract (:class:`~vibe.tools.conformance.blockdiff.LibraryExtLedgerSink`:
``getBlockKeySets``, those keys' values, ``tickThenApply`` or ``tickThenReapply``
through the HFC and the Conway era ledger, the diff written back), in each mode
separately from A, and asserts:

* every block is accepted, with Haskell's tip (slot, block number, hash), and on every block whose
  Haskell state was digested (all of the devnet's; on preview those an e5 freeze
  digests, e.g. ``--digest-every 25 --digest-at 89769600``) the new state's
  ``ExtLedgerState`` file encoding and UTxO table (``EncCBOR (UTxO era)``, kept
  incrementally by :class:`~vibe.tools.conformance.blockdiff.UtxoDigest`) hash to
  Haskell's, and the ``NewEpochState`` with its UTxO too where it was frozen;
* at the end, vibe's encoded ``state`` and ``tables`` files are B's, byte for byte.

Two instances:

* **devnet** (always on): the frozen m7.0.11a chain
  (``tests/conformance/vectors/block/devnet-conway-chain``), A = its slot-0
  snapshot, B = db-analyser's 1812 snapshot: 108 blocks across epochs 0 to 3, a
  ``NewEpochState`` digest after every block; frozen in ``vectors/block/devnet-replay``.
  The chain has no transactions.
* **preview** (gated): ``VIBE_PREVIEW_DB`` (a preview ChainDB or its
  ``immutable`` directory), ``VIBE_PREVIEW_SNAPSHOT_A`` and
  ``VIBE_PREVIEW_SNAPSHOT_B`` (db-analyser 11.2.4 ``--in-mem`` snapshots, A at
  89735034 and B at 89771093: the epoch 1038 to 1039 boundary at 89,769,600, 1,211
  Conway blocks, 543 of them with Plutus scripts), the configuration
  ``infra/preview-deploy/haskell-preview/config/config.json``; frozen in
  ``vectors/block/preview-replay``. Every input's SHA-256 is checked against the
  frozen meta before anything is replayed. None of these files is in the repository.
  The committed freeze is ``--inputs-only`` (no oracle: the blocks' slots, hashes and
  transaction counts and the input digests): the e5 freeze needs about 6 GB of container
  memory to itself (replay_vectors), so the per-block Haskell digests wait for it, and the
  end state compared is db-analyser's own B.

Haskell: ``tickThenApply``/``tickThenReapply`` (Ledger/Abstract.hs:244-262) over
``ApplyBlock ExtLedgerState`` (Ledger/Extended.hs:371-405), the HFC ``ApplyBlock``
(HardFork/Combinator/Ledger.hs:244-284), ouroboros-consensus-cardano
Shelley/Ledger/Ledger.hs:538-721.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    LedgerSinkState,
    LibraryExtLedgerSink,
    UtxoDigest,
    _enc_utxo,
    load_cases,
)
from vibe.tools.oracle.replay_vectors import (
    META,
    ROWS,
    ReplayInputs,
    check_inputs,
    iter_frozen,
    load_meta,
    load_rows,
)

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/block"
DEVNET_CHAIN = VECTORS / "devnet-conway-chain"
DEVNET_OUT = VECTORS / "devnet-replay"
PREVIEW_OUT = VECTORS / "preview-replay"
PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
PREVIEW_ENV = ("VIBE_PREVIEW_DB", "VIBE_PREVIEW_SNAPSHOT_A", "VIBE_PREVIEW_SNAPSHOT_B")
E5 = "sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060"
MODES = ("validate", "reapply")
REAPPLY_BLOCKS = 1000
"""Acceptance (2): at least this many blocks of ``tickThenReapply`` against db-analyser."""


def devnet_inputs() -> ReplayInputs:
    return ReplayInputs(
        DEVNET_CHAIN / "snapshot/0_db-analyser",
        DEVNET_CHAIN / "immutable",
        DEVNET_CHAIN / "env/configuration.yaml",
        1812,
        DEVNET_CHAIN / "snapshot/1812_db-analyser",
    )


def preview_inputs() -> ReplayInputs | None:
    """The preview inputs the environment names, or ``None`` when any variable is unset."""
    env = [os.environ.get(v) for v in PREVIEW_ENV]
    if not all(env) or not (PREVIEW_OUT / META).exists():
        return None
    db, a, b = (Path(str(p)) for p in env)
    immutable = db / "immutable" if (db / "immutable").is_dir() else db
    return ReplayInputs(
        Path(a), immutable, PREVIEW_CONFIG, load_meta(PREVIEW_OUT)["end_slot"], Path(b)
    )


PREVIEW_SKIP = (
    f"set {', '.join(PREVIEW_ENV)} (a preview ChainDB and db-analyser 11.2.4 snapshots A and B; "
    f"not in the repository) and freeze {PREVIEW_OUT.relative_to(ROOT)} with "
    "vibe.tools.oracle.replay_vectors"
)


# ---------------------------------------------------------------------------
# The comparison
# ---------------------------------------------------------------------------


@dataclass
class ReplayOutcome:
    """What one replay found: the blocks compared, every disagreement, the end state."""

    blocks: int = 0
    digested: int = 0
    nes_checked: int = 0
    disagreements: list[str] = field(default_factory=list)
    state: LedgerSinkState | None = None


def _version(st: LedgerSinkState) -> int:
    from vibe.cardano.consensus.shelley.ledger import era_codec

    return era_codec(st.ext.ledger_state.era).version


def _nes_sha256(st: LedgerSinkState) -> str:
    """SHA-256 of ``EncCBOR (NewEpochState era)`` with the UTxO table stowed: the oracle's ``nes_cbor``."""
    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state
    from vibe.cardano.ledger.eras.shelley.ledger_state import encode_new_epoch_state

    hfs = st.ext.ledger_state
    nes = with_typed_gov_state(hfs.era, hfs.current.current_state).shelley_ledger_state
    tables = InMemoryUTxOTables(dict(st.utxo))
    return hashlib.sha256(encode_new_epoch_state(nes, tables)).hexdigest()


def replay(
    sink: LibraryExtLedgerSink,
    start: LedgerSinkState,
    frozen: Iterable[tuple[ChainBlock, dict[str, Any]]],
    mode: str,
) -> ReplayOutcome:
    """Apply every block from ``start`` in ``mode``, comparing each new state with its frozen row."""
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file

    out = ReplayOutcome()
    st = start
    utxo = UtxoDigest(st.utxo, _version(st))
    for b, row in frozen:
        v = sink.apply(st, b.raw, mode)  # type: ignore[arg-type]
        if not v.accepted:
            out.disagreements.append(f"slot {b.slot}: vibe rejects ({v.err_path}): {v.err_text}")
            break
        st = v.state
        utxo.apply(v.diff)
        out.blocks += 1
        tip = st.ext.header_state.header_state_tip
        got: dict[str, Any] = {
            "slot": tip.ann_tip_slot_no,
            "block_no": tip.ann_tip_block_no,
            "hash": tip.ann_tip_info.tip_info.hex(),
        }
        if "ext_ledger_state_sha256" in row:
            got["ext_ledger_state_sha256"] = hashlib.sha256(
                encode_ext_ledger_state_file(st.ext)
            ).hexdigest()
            got["utxo_sha256"] = utxo.hexdigest()
            got["epoch"] = st.ext.ledger_state.current.current_state.shelley_ledger_state.nes_el
            out.digested += 1
        if "nes_sha256" in row:
            got["nes_sha256"] = _nes_sha256(st)
            out.nes_checked += 1
        bad = sorted(k for k, value in got.items() if k in row and row[k] != value)
        if bad:
            out.disagreements.append(f"slot {b.slot} block {row['block_no']}: {bad}")
    out.state = st
    return out


def end_files_disagree(
    sink: LibraryExtLedgerSink, st: LedgerSinkState, snapshot: Path
) -> list[str]:
    """Which of db-analyser's snapshot files vibe's state does not encode to, byte for byte."""
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file

    bad = []
    if encode_ext_ledger_state_file(st.ext) != (snapshot / "state").read_bytes():
        bad.append("state")
    if sink.encode_tables(st) != (snapshot / "tables").read_bytes():
        bad.append("tables")
    return bad


def run_instance(inputs: ReplayInputs, out: Path, mode: str) -> ReplayOutcome:
    """Load A, check it re-encodes to A's files, replay every frozen block, check B's files."""
    assert check_inputs(inputs, load_meta(out)) == [], "inputs are not the frozen ones"
    sink = LibraryExtLedgerSink(inputs.config)
    start = sink.load_state(inputs.snapshot)
    assert end_files_disagree(sink, start, inputs.snapshot) == [], "A does not round-trip"
    outcome = replay(sink, start, iter_frozen(out, inputs), mode)
    assert outcome.state is not None and inputs.end_snapshot is not None
    if not outcome.disagreements:
        outcome.disagreements += [
            f"end: {f} file differs from {inputs.end_snapshot.name}"
            for f in end_files_disagree(sink, outcome.state, inputs.end_snapshot)
        ]
    return outcome


# ---------------------------------------------------------------------------
# The frozen side (devnet)
# ---------------------------------------------------------------------------


def test_devnet_freeze_is_e5_and_its_control_agrees() -> None:
    """The devnet replay was frozen with the pinned e5 image and db-analyser's 1812 snapshot is its end."""
    meta = load_meta(DEVNET_OUT)
    rows = load_rows(DEVNET_OUT)
    assert (meta["oracle"]["image_id"], meta["oracle"]["target"]) == (E5, "cardano-node 11.2.4")
    assert meta["control"]["agrees"] and all(meta["control"]["equal"].values())
    assert meta["control"]["state_file_sha256"] == meta["end"]["ext_ledger_state_sha256"]
    assert (meta["start_slot"], meta["end_slot"], meta["blocks"]) == (0, 1812, 108)
    assert meta["epochs"] == [0, 1, 2, 3] and meta["nes_every"] == meta["digest_every"] == 1
    assert meta["digested"] == 108
    assert hashlib.sha256((DEVNET_OUT / ROWS).read_bytes()).hexdigest() == meta["rows_sha256"]
    assert all("nes_sha256" in r for r in rows)
    assert (rows[-1]["slot"], rows[-1]["hash"]) == (
        meta["end"]["tip_slot"],
        meta["end"]["tip_hash"],
    )


def test_devnet_inputs_are_the_frozen_ones() -> None:
    """Every input file's SHA-256 is the meta's, and the rows list the ImmutableDB's blocks."""
    inputs = devnet_inputs()
    assert check_inputs(inputs, load_meta(DEVNET_OUT)) == []
    assert len(list(iter_frozen(DEVNET_OUT, inputs))) == 108


def test_devnet_replay_is_the_block_vectors_haskell_states() -> None:
    """Two freezes, one Haskell: the replay's digests are m7.0.11a's ``valid`` cases' (validate and reapply)."""
    cases: list[BlockCase] = load_cases(VECTORS / "verdicts.jsonl")
    rows = load_rows(DEVNET_OUT)
    for mode in MODES:
        valid = sorted(
            (c for c in cases if c.kind == "valid" and c.mode == mode), key=lambda c: c.block
        )
        assert [c.haskell.digests["ext_ledger_state"] for c in valid] == [
            r["ext_ledger_state_sha256"] for r in rows
        ], mode
        assert [c.haskell.digests["utxo"] for c in valid] == [r["utxo_sha256"] for r in rows]
        assert [c.haskell.block_no for c in valid] == [r["block_no"] for r in rows]


# ---------------------------------------------------------------------------
# The comparison's own pieces
# ---------------------------------------------------------------------------


def test_utxo_digest_follows_diffs_across_the_definite_length_limit() -> None:
    """:class:`UtxoDigest` after inserts and deletes is :func:`_enc_utxo`'s hash of the whole table."""
    from vibe.cardano.core_types import TxIn
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes
    from vibe.cardano.storage.ledger_db.diff import DELETE, Insert

    sink = LibraryExtLedgerSink(DEVNET_CHAIN / "env/configuration.yaml")
    st = sink.load_state(DEVNET_CHAIN / "snapshot/0_db-analyser")
    version = _version(st)
    table = dict(st.utxo)
    keys = sorted(table)
    d = UtxoDigest(table, version)

    def full() -> str:
        return hashlib.sha256(_enc_utxo(list(table.items()), version)).hexdigest()

    assert d.hexdigest() == full() and len(d) == len(table) < 23
    value = table[keys[0]]
    inserts = {TxIn(tx_in_id_bytes(keys[0]), 1000 + i): Insert(value) for i in range(30)}
    for diff in (inserts, {keys[1]: DELETE, keys[2]: Insert(table[keys[3]])}, {keys[1]: DELETE}):
        d.apply(diff)
        for k, delta in diff.items():
            if isinstance(delta, Insert):
                table[k] = delta.value
            else:
                table.pop(k, None)
        assert len(d) == len(table) and d.hexdigest() == full()
    assert len(table) > 23  # the indefinite-length map, with its break


def test_a_wrong_frozen_digest_is_reported() -> None:
    """The comparison is not vacuous: one changed frozen digest is one disagreement, at that block."""
    inputs = devnet_inputs()
    sink = LibraryExtLedgerSink(inputs.config)
    pairs = list(iter_frozen(DEVNET_OUT, inputs))[:12]
    b, row = pairs[10]
    pairs[10] = (b, {**row, "utxo_sha256": "00" * 32})
    outcome = replay(sink, sink.load_state(inputs.snapshot), pairs, "reapply")
    assert outcome.blocks == 12
    assert outcome.disagreements == [f"slot {b.slot} block {row['block_no']}: ['utxo_sha256']"]


# ---------------------------------------------------------------------------
# vibe against Haskell
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
def test_devnet_replay_through_the_glue(mode: str) -> None:
    """Every block from the slot-0 snapshot to db-analyser's 1812 one: Haskell's state after each, B's files at the end."""
    outcome = run_instance(devnet_inputs(), DEVNET_OUT, mode)
    assert outcome.disagreements == [], outcome.disagreements[:5]
    assert outcome.blocks == outcome.digested == outcome.nes_checked == 108


@pytest.mark.slow
@pytest.mark.skipif(preview_inputs() is None, reason=PREVIEW_SKIP)
@pytest.mark.parametrize("mode", MODES)
def test_preview_replay_through_the_glue(mode: str) -> None:
    """Preview A to B: Haskell's state after every block, db-analyser's B files at the end."""
    inputs = preview_inputs()
    assert inputs is not None
    meta = load_meta(PREVIEW_OUT)
    if meta["oracle"] is not None:  # an e5 freeze; else ``--inputs-only`` (B is db-analyser's)
        assert meta["oracle"]["image_id"] == E5 and meta["control"]["agrees"], json.dumps(
            meta["control"], indent=2
        )
    outcome = run_instance(inputs, PREVIEW_OUT, mode)
    assert outcome.disagreements == [], (
        f"{len(outcome.disagreements)} disagreements: {outcome.disagreements[:5]}"
    )
    assert (outcome.blocks, outcome.digested) == (meta["blocks"], meta["digested"])
    if mode == "reapply":
        assert outcome.blocks >= REAPPLY_BLOCKS
