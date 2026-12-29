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

Three instances:

* **devnet** (always on): the frozen m7.0.11a chain
  (``tests/conformance/vectors/block/devnet-conway-chain``), A = its slot-0
  snapshot, B = db-analyser's 1812 snapshot: 108 blocks across epochs 0 to 3, a
  ``NewEpochState`` digest after every block; frozen in ``vectors/block/devnet-replay``.
  The chain has no transactions.
* **tx-chain** (always on; acceptance (3), "a devnet run with an NES digest after
  every block"): the frozen m7.4.25 transaction chain
  (``tests/conformance/vectors/block/devnet-conway-tx-chain``, forged by a live
  11.2.4 producer, infra/devnet/scripts/tx_block_chain.py), A = db-analyser's
  snapshot at its first block (slot 95), B = its 1462 snapshot: 63 blocks across
  epochs 0 to 2, 16 transactions in blocks 1 to 5 (Plutus V1 to V3, two ``IsValid =
  False``, certificates, a withdrawal), the ``ExtLedgerState``, UTxO and whole
  ``NewEpochState`` digests after every block; frozen in ``vectors/block/tx-chain-replay``.
  Its UTxO changes, so :class:`~vibe.tools.conformance.blockdiff.UtxoDigest` follows
  real block diffs here. Frozen (and ``--check``-ed) with ``C=tests/conformance/vectors/block/devnet-conway-tx-chain;
  python -m vibe.tools.oracle.replay_vectors --snapshot $C/snapshot/95_db-analyser
  --immutable $C/immutable --config $C/env/configuration.yaml --end-slot 1462
  --end-snapshot $C/snapshot/1462_db-analyser --nes-every 1 --out
  tests/conformance/vectors/block/tx-chain-replay``.
* **preview** (gated): ``VIBE_PREVIEW_DB`` (a preview ChainDB or its
  ``immutable`` directory), ``VIBE_PREVIEW_SNAPSHOT_A`` and
  ``VIBE_PREVIEW_SNAPSHOT_B`` (db-analyser 11.2.4 ``--in-mem`` snapshots, A at
  89735034 and B at 89771093: the epoch 1038 to 1039 boundary at 89,769,600, 1,211
  Conway blocks, 543 of them with Plutus scripts), the configuration
  ``infra/preview-deploy/haskell-preview/config/config.json``; frozen in
  ``vectors/block/preview-replay``. Every input's SHA-256 is checked against the
  frozen meta before anything is replayed. None of these files is in the repository.
  The committed freeze is the pinned amd64 e7 image's (M7.0.11c, ``replay_vectors
  --ext-digest --nes-every 25``, infra/ledger-oracle/scripts/preview_replay_devnet.sh):
  Haskell's ``ExtLedgerState`` digest after every block, the UTxO digest at every 25th
  block, the epoch-1039 block, the first and the last (51 blocks), the whole
  ``NewEpochState`` digest at every 25th block and the last (49), and a Haskell control
  whose end state equals db-analyser's B on every field, the ``NewEpochState`` included.
  It reproduces the earlier e5 freeze on every digest that one had.

Also always on (m7.4.23, m7.0.12): the devnet PV 10 to 11 hard-fork chain
(``tests/conformance/vectors/ledger/hardfork-pv11``), three segments frozen without
the oracle (``hardfork_pv11_vectors --replay``), each checked against db-analyser's
snapshot at its end; the last section below.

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
    read_immutable,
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
TX_CHAIN = VECTORS / "devnet-conway-tx-chain"
TX_OUT = VECTORS / "tx-chain-replay"
PREVIEW_OUT = VECTORS / "preview-replay"
PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
PREVIEW_ENV = ("VIBE_PREVIEW_DB", "VIBE_PREVIEW_SNAPSHOT_A", "VIBE_PREVIEW_SNAPSHOT_B")
E5 = "sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060"
E7_AMD64 = "sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173"
"""The pinned amd64 e7 build (config digest) that froze ``preview-replay`` (M7.0.11c)."""
PREVIEW_NES_EVERY = 25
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


def tx_chain_inputs() -> ReplayInputs:
    return ReplayInputs(
        TX_CHAIN / "snapshot/95_db-analyser",
        TX_CHAIN / "immutable",
        TX_CHAIN / "env/configuration.yaml",
        1462,
        TX_CHAIN / "snapshot/1462_db-analyser",
    )


@dataclass(frozen=True, slots=True)
class Frozen:
    """An always-on instance: its inputs, its freeze and what the freeze must hold."""

    inputs: Any
    out: Path
    verdicts: str
    start_slot: int
    end_slot: int
    blocks: int
    epochs: tuple[int, ...]
    txs: int
    tx_blocks: int


FROZEN = {
    "devnet": Frozen(devnet_inputs, DEVNET_OUT, "verdicts.jsonl", 0, 1812, 108, (0, 1, 2, 3), 0, 0),
    "tx-chain": Frozen(
        tx_chain_inputs, TX_OUT, "tx-chain-verdicts.jsonl", 95, 1462, 63, (0, 1, 2), 16, 5
    ),
}  # fmt: skip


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
            out.digested += 1
        # An ``--ext-digest`` freeze has the ExtLedgerState digest on every block
        # and the UTxO digest and epoch on the scheduled ones only.
        if "utxo_sha256" in row:
            got["utxo_sha256"] = utxo.hexdigest()
        if "epoch" in row:
            got["epoch"] = st.ext.ledger_state.current.current_state.shelley_ledger_state.nes_el
        if "nes_sha256" in row:
            got["nes_sha256"] = _nes_sha256(st)
            out.nes_checked += 1
        bad = sorted(k for k, value in got.items() if k in row and row[k] != value)
        if bad:
            out.disagreements.append(f"slot {b.slot} block {row.get('block_no')}: {bad}")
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


@pytest.mark.parametrize("name", FROZEN)
def test_freeze_is_e5_and_its_control_agrees(name: str) -> None:
    """The replay was frozen with the pinned e5 image and db-analyser's end snapshot is its end."""
    f = FROZEN[name]
    meta = load_meta(f.out)
    rows = load_rows(f.out)
    assert (meta["oracle"]["image_id"], meta["oracle"]["target"]) == (E5, "cardano-node 11.2.4")
    assert meta["control"]["agrees"] and all(meta["control"]["equal"].values())
    assert meta["control"]["state_file_sha256"] == meta["end"]["ext_ledger_state_sha256"]
    assert (meta["start_slot"], meta["end_slot"], meta["blocks"]) == (
        f.start_slot,
        f.end_slot,
        f.blocks,
    )
    assert (meta["txs"], meta["blocks_with_txs"]) == (f.txs, f.tx_blocks)
    assert tuple(meta["epochs"]) == f.epochs and meta["nes_every"] == meta["digest_every"] == 1
    assert meta["digested"] == f.blocks == len(rows)
    assert hashlib.sha256((f.out / ROWS).read_bytes()).hexdigest() == meta["rows_sha256"]
    assert all("nes_sha256" in r and "ext_ledger_state_sha256" in r for r in rows)
    assert (rows[-1]["slot"], rows[-1]["hash"]) == (
        meta["end"]["tip_slot"],
        meta["end"]["tip_hash"],
    )


def test_preview_freeze_is_e7s_with_every_block_digested() -> None:
    """The committed preview freeze (M7.0.11c, VNODE-529): the pinned amd64 e7 image,
    Haskell's ``ExtLedgerState`` digest after every one of the 1,211 blocks (``ext_digest``),
    the UTxO digest on the 51 scheduled blocks, the whole ``NewEpochState`` digest every
    25th block and at the end, and a control in which every field of the reached state,
    the ``NewEpochState`` included, equals db-analyser's snapshot B.
    """
    meta = load_meta(PREVIEW_OUT)
    rows = load_rows(PREVIEW_OUT)
    assert (meta["oracle"]["image_id"], meta["oracle"]["target"]) == (
        E7_AMD64,
        "cardano-node 11.2.4",
    )
    assert hashlib.sha256((PREVIEW_OUT / ROWS).read_bytes()).hexdigest() == meta["rows_sha256"]
    assert meta["ext_digest"] is True and meta["nes_every"] == PREVIEW_NES_EVERY
    assert (meta["start_slot"], meta["end_slot"], meta["blocks"], len(rows)) == (
        89735034,
        89771093,
        1211,
        1211,
    )
    assert meta["digested"] == 1211 and all("ext_ledger_state_sha256" in r for r in rows)
    assert meta["utxo_digested"] == 51 == sum(1 for r in rows if "utxo_sha256" in r)
    nes = [i for i, r in enumerate(rows, 1) if "nes_sha256" in r]
    assert nes == [*range(PREVIEW_NES_EVERY, 1211, PREVIEW_NES_EVERY), 1211]
    assert rows[-1]["nes_sha256"] == meta["end"]["nes_sha256"] is not None
    assert meta["control"]["agrees"] and all(meta["control"]["equal"].values())
    assert meta["control"]["equal"].keys() >= {"nes_sha256", "state_file", "utxo_sha256"}
    assert meta["control"]["state_file_sha256"] == meta["end"]["ext_ledger_state_sha256"]
    assert (rows[-1]["slot"], rows[-1]["hash"]) == (
        meta["end"]["tip_slot"],
        meta["end"]["tip_hash"],
    )


def test_the_tx_chain_freeze_changes_the_utxo() -> None:
    """Haskell's UTxO digest changes on exactly the transaction blocks (1 to 5)."""
    rows = load_rows(TX_OUT)
    start = load_meta(TX_OUT)["start"]["utxo_sha256"]
    prev = [start, *(r["utxo_sha256"] for r in rows)]
    changed = [
        r["block_no"] for r, before in zip(rows, prev, strict=False) if r["utxo_sha256"] != before
    ]
    assert changed == [r["block_no"] for r in rows if r["txs"]] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("name", FROZEN)
def test_inputs_are_the_frozen_ones(name: str) -> None:
    """Every input file's SHA-256 is the meta's, and the rows list the ImmutableDB's blocks."""
    f = FROZEN[name]
    inputs = f.inputs()
    assert check_inputs(inputs, load_meta(f.out)) == []
    assert len(list(iter_frozen(f.out, inputs))) == f.blocks


@pytest.mark.parametrize("name", FROZEN)
def test_replay_is_the_block_vectors_haskell_states(name: str) -> None:
    """Two freezes, one Haskell: the replay's digests are the block vectors' ``valid`` cases' (validate and reapply)."""
    f = FROZEN[name]
    cases: list[BlockCase] = load_cases(VECTORS / f.verdicts)
    rows = load_rows(f.out)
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
    # One entry at a time across the limit: 23 entries is still a definite-length map, 24 not.
    for k in sorted(table)[: len(table) - 21]:
        d.apply({k: DELETE})
        table.pop(k)
        assert len(d) == len(table) and d.hexdigest() == full(), len(table)
    assert len(table) == 21


@pytest.mark.parametrize(
    ("field", "wrong"),
    [
        ("ext_ledger_state_sha256", "00" * 32),
        ("utxo_sha256", "00" * 32),
        ("nes_sha256", "00" * 32),
        ("epoch", 7),
        ("block_no", 99),
    ],
)
def test_a_wrong_frozen_digest_is_reported(field: str, wrong: object) -> None:
    """The comparison is not vacuous: one changed frozen field is one disagreement, at that block."""
    inputs = devnet_inputs()
    sink = LibraryExtLedgerSink(inputs.config)
    pairs = list(iter_frozen(DEVNET_OUT, inputs))[:12]
    b, row = pairs[10]
    pairs[10] = (b, {**row, field: wrong})
    outcome = replay(sink, sink.load_state(inputs.snapshot), pairs, "reapply")
    assert outcome.blocks == 12
    block_no = wrong if field == "block_no" else row["block_no"]
    assert outcome.disagreements == [f"slot {b.slot} block {block_no}: ['{field}']"]


def test_a_wrong_frozen_nes_digest_on_a_transaction_block_is_reported() -> None:
    """On the transaction chain too: one changed ``NewEpochState`` digest, at block 2 (the Plutus
    and ``IsValid = False`` block), is one disagreement, at that block.
    """
    inputs = tx_chain_inputs()
    sink = LibraryExtLedgerSink(inputs.config)
    pairs = list(iter_frozen(TX_OUT, inputs))[:4]
    b, row = pairs[1]
    assert row["txs"] == 7
    pairs[1] = (b, {**row, "nes_sha256": "00" * 32})
    outcome = replay(sink, sink.load_state(inputs.snapshot), pairs, "validate")
    assert (outcome.blocks, outcome.nes_checked) == (4, 4)
    assert outcome.disagreements == [f"slot {b.slot} block 2: ['nes_sha256']"]


def test_the_block_range_is_db_analysers() -> None:
    """The blocks after A's slot up to the first at or after the end slot, read from only the
    chunks that hold them (``storeLedgerStateAt``, Analysis.hs:449-479).
    """
    every = read_immutable(DEVNET_CHAIN / "immutable")
    nonempty = sorted({b.chunk for b in every})
    full = devnet_inputs()
    # A block that is not its chunk's last, after a gap of more than one slot: the range must
    # stop at it although its chunk holds more.
    target = next(
        b
        for b, nxt in zip(every[1:], every[2:], strict=False)
        if nxt.chunk == b.chunk and every[b.index - 1].slot < b.slot - 1 and b.chunk < nonempty[-1]
    )
    for end in (target.slot, target.slot - 1):  # its slot, and the slot before: both stop at it
        inputs = ReplayInputs(full.snapshot, full.immutable, full.config, end)
        blocks = inputs.blocks()
        assert [b.index for b in blocks] == list(range(1, target.index + 1)), end
        chunks = [int(c) for c in inputs.chunks()]
        assert chunks == [c for c in nonempty if c <= target.chunk], end
    later = ReplayInputs(
        DEVNET_CHAIN / "snapshot/671_db-analyser", full.immutable, full.config, 1812
    )
    assert later.blocks()[0].slot > 671 and later.blocks()[-1].slot == 1812
    assert int(later.chunks()[0]) == next(b.chunk for b in every if b.slot > 671)


def test_check_inputs_reports_each_changed_input(tmp_path: Path) -> None:
    """A changed chunk, start or end snapshot file, or configuration is reported by name."""
    import shutil

    src = tx_chain_inputs()
    meta = load_meta(TX_OUT)
    copies = {}
    for key, path in (("snapshot", src.snapshot), ("immutable", src.immutable),
                      ("end", src.end_snapshot), ("env", src.config.parent)):  # fmt: skip
        assert path is not None
        copies[key] = tmp_path / key / path.name  # a snapshot's name is its slot
        shutil.copytree(path, copies[key])
    inputs = ReplayInputs(
        copies["snapshot"], copies["immutable"], copies["env"] / src.config.name, src.end_slot,
        copies["end"],
    )  # fmt: skip
    assert check_inputs(inputs, meta) == []
    chunk = sorted(meta["files"]["chunks"])[3]
    changes = [
        (copies["immutable"] / chunk, f"chunks/{chunk}"),
        (copies["snapshot"] / "state", "start_snapshot/state"),
        (copies["end"] / "tables", "end_snapshot/tables"),
        (inputs.config, f"config/{next(iter(meta['files']['config']))}"),
    ]
    for path, name in changes:
        path.write_bytes(path.read_bytes() + b"\x00")
        assert name in check_inputs(inputs, meta), name
    assert len(check_inputs(inputs, meta)) == len(changes)


def test_iter_frozen_refuses_rows_that_are_not_the_chains(tmp_path: Path) -> None:
    """Rows naming another block (a changed hash) or one block fewer are refused."""
    import shutil

    rows = (TX_OUT / ROWS).read_text().splitlines()
    for i, text in enumerate(
        (
            "\n".join([*rows[:5], rows[5].replace('"hash": "', '"hash": "0'), *rows[6:]]) + "\n",
            "\n".join(rows[:-1]) + "\n",
        )
    ):
        out = tmp_path / str(i)
        shutil.copytree(TX_OUT, out)
        (out / ROWS).write_text(text)
        with pytest.raises(ValueError, match="does not list the ImmutableDB's blocks"):
            list(iter_frozen(out, tx_chain_inputs()))


def test_end_files_disagree_names_the_files_that_differ() -> None:
    """A's state against B's files: both differ (the transactions changed the UTxO); B's against B's: none."""
    inputs = tx_chain_inputs()
    assert inputs.end_snapshot is not None
    sink = LibraryExtLedgerSink(inputs.config)
    assert end_files_disagree(sink, sink.load_state(inputs.snapshot), inputs.end_snapshot) == [
        "state",
        "tables",
    ]
    end = sink.load_state(inputs.end_snapshot)
    assert end_files_disagree(sink, end, inputs.end_snapshot) == []
    later = TX_CHAIN / "snapshot/1214_db-analyser"  # no transaction after 171: same tables
    assert end_files_disagree(sink, end, later) == ["state"]


def test_digest_schedule_is_every_nth_the_first_the_last_and_each_epochs_first() -> None:
    """``--digest-every 25 --digest-at S`` on 60 blocks: 1, 25, 50, 60 and the first at or after S."""
    from vibe.tools.oracle.replay_vectors import digest_schedule

    @dataclass
    class B:
        slot: int

    blocks = [B(100 + 3 * i) for i in range(60)]  # positions 1..60 at slots 100, 103, ...
    assert digest_schedule(blocks, 25, [131]) == {1, 12, 25, 50, 60}  # 131 -> slot 133, the 12th
    assert digest_schedule(blocks, 0) == {1, 60}
    assert digest_schedule(blocks, 1) == set(range(1, 61))
    assert digest_schedule(blocks, 25, [10_000]) == {1, 25, 50, 60}


# ---------------------------------------------------------------------------
# vibe against Haskell
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("name", FROZEN)
def test_replay_through_the_glue(name: str, mode: str) -> None:
    """Every block from A to db-analyser's B: Haskell's state and NES after each, B's files at the end."""
    f = FROZEN[name]
    outcome = run_instance(f.inputs(), f.out, mode)
    assert outcome.disagreements == [], outcome.disagreements[:5]
    assert outcome.blocks == outcome.digested == outcome.nes_checked == f.blocks


@pytest.mark.oracle  # the preview ChainDB and snapshots A and B are outside the repository (m7.0.15)
@pytest.mark.slow
@pytest.mark.skipif(preview_inputs() is None, reason=PREVIEW_SKIP)
@pytest.mark.parametrize("mode", MODES)
def test_preview_replay_through_the_glue(mode: str) -> None:
    """Preview A to B: every block accepted with its tip, Haskell's digests on the blocks the
    freeze digested (none in an ``--inputs-only`` freeze), db-analyser's B files at the end.
    """
    inputs = preview_inputs()
    assert inputs is not None
    meta = load_meta(PREVIEW_OUT)
    if meta["oracle"] is not None:  # the e7 freeze; else ``--inputs-only`` (B is db-analyser's)
        assert meta["oracle"]["image_id"] == E7_AMD64 and meta["control"]["agrees"], json.dumps(
            meta["control"], indent=2
        )
    outcome = run_instance(inputs, PREVIEW_OUT, mode)
    assert outcome.disagreements == [], (
        f"{len(outcome.disagreements)} disagreements: {outcome.disagreements[:5]}"
    )
    assert (outcome.blocks, outcome.digested) == (meta["blocks"], meta["digested"])
    assert outcome.nes_checked == sum(1 for r in load_rows(PREVIEW_OUT) if "nes_sha256" in r)
    if mode == "reapply":
        assert outcome.blocks >= REAPPLY_BLOCKS


# ---------------------------------------------------------------------------
# The PV 10 to 11 hard fork (m7.4.23, m7.0.12)
# ---------------------------------------------------------------------------
#
# infra/devnet/scripts/hardfork_pv11.sh: two Haskell 11.2.4 nodes elect a committee,
# propose a HardForkInitiation to 11.0, vote it with DReps, pools and the committee,
# ratify it at the boundary into epoch 3 and enact it at the boundary into epoch 4
# (Conway Rules/Epoch.hs:300-319, :350, :371-376; HARDFORK, HardFork.hs:66-118). The
# chain, db-analyser's snapshots around both boundaries (the pinned toolbox's
# --store-ledger) and the nodes' own answers are in vectors/ledger/hardfork-pv11
# (vibe.tools.oracle.hardfork_pv11_vectors --adopt); the segments' blocks and input
# digests are frozen without the oracle (--replay, replay_vectors --inputs-only).
# Haskell's state at each segment's end is db-analyser's own snapshot: vibe replays
# every block and must encode that snapshot's state and tables files byte for byte.

HF = ROOT / "tests/conformance/vectors/ledger/hardfork-pv11"
HF_CHAIN = HF / "chain"
TOOLBOX_AMD64 = "sha256:9ae7695cdc02f06492f741f7768451dbe5f8ea52e09b87287a12d65cac63ef38"
#: segment -> (start snapshot slot, end snapshot slot, blocks, transactions: the
#: UpdateCommittee, its votes, the hot-key authorisations, the hard fork, its votes)
HF_SEGMENTS = {
    "whole": (31, 8013, 265, 5),
    "ratify": (5996, 6037, 1, 0),
    "enact": (7999, 8013, 1, 0),
}


def _hf_inputs(segment: str) -> ReplayInputs:
    a, b, _, _ = HF_SEGMENTS[segment]
    return ReplayInputs(
        HF_CHAIN / f"snapshot/{a}_db-analyser",
        HF_CHAIN / "immutable",
        HF_CHAIN / "env/configuration.yaml",
        b,
        HF_CHAIN / f"snapshot/{b}_db-analyser",
    )


def _hf_run(name: str) -> Any:
    return json.loads((HF / "run" / name).read_text())


def _pv(st: LedgerSinkState) -> tuple[int, int]:
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state

    hfs = st.ext.ledger_state
    nes = with_typed_gov_state(hfs.era, hfs.current.current_state).shelley_ledger_state
    pv = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams.cpp_protocol_version
    return (int(pv.major), int(pv.minor))


def test_the_hard_fork_run_is_haskells_and_pinned() -> None:
    """The run passed, both nodes report 11.0 after the enacting boundary (10.0 at the
    start), the nodes and db-analyser ran from the pinned toolbox, and the ratifying
    boundary's pulser lists the hard fork as enacted while the version is still 10.0.
    """
    meta = json.loads((HF / "meta.json").read_text())
    assert meta["devnet"]["toolbox_image_id"] == TOOLBOX_AMD64
    facts = _hf_run("facts.json")
    assert (
        _hf_run("result.json")["ok"]
        and facts == json.loads((HF_CHAIN / "chain.json").read_text())["governance"]
    )
    assert (facts["protocol_version_from"], facts["protocol_version_to"]) == ([10, 0], [11, 0])
    assert _hf_run("protocol-parameters.start.haskell-node-1.json")["protocolVersion"] == {
        "major": 10,
        "minor": 0,
    }
    for node in (1, 2):
        pp = _hf_run(f"protocol-parameters.enacted.haskell-node-{node}.json")
        assert pp["protocolVersion"] == {"major": 11, "minor": 0}
        gs = _hf_run(f"gov-state.ratified.haskell-node-{node}.json")
        enacted = gs["nextRatifyState"]["enactedGovActions"]
        hf_tx, hf_ix = facts["hard_fork_action"].split("#")
        assert [(a["actionId"]["txId"], a["actionId"]["govActionIx"]) for a in enacted] == [
            (hf_tx, int(hf_ix))
        ]
        assert gs["currentPParams"]["protocolVersion"] == {"major": 10, "minor": 0}


@pytest.mark.parametrize("segment", HF_SEGMENTS)
def test_hard_fork_inputs_are_the_frozen_ones(segment: str) -> None:
    a, b, blocks, txs = HF_SEGMENTS[segment]
    out = HF / "replay" / segment
    meta = load_meta(out)
    assert meta["oracle"] is None and (meta["start_slot"], meta["end_slot"]) == (a, b)
    assert (meta["blocks"], meta["txs"]) == (blocks, txs)
    assert check_inputs(_hf_inputs(segment), meta) == []
    assert len(list(iter_frozen(out, _hf_inputs(segment)))) == blocks


def test_db_analysers_snapshots_hold_the_hard_fork() -> None:
    """Haskell's own states, as vibe reads them: 10.0 up to the enacting boundary, 11.0 after."""
    sink = LibraryExtLedgerSink(HF_CHAIN / "env/configuration.yaml")
    want = {31: (10, 0), 5996: (10, 0), 6037: (10, 0), 7999: (10, 0), 8013: (11, 0)}
    got = {s: _pv(sink.load_state(HF_CHAIN / f"snapshot/{s}_db-analyser")) for s in want}
    assert got == want


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("segment", HF_SEGMENTS)
def test_replay_across_the_hard_fork(segment: str, mode: str) -> None:
    """Every block of the segment accepted with Haskell's tip; at the end vibe's state and
    tables files are db-analyser's snapshot's, byte for byte: the governance
    transactions, the ratifying boundary, and the enacting one with HARDFORK at 11.
    """
    outcome = run_instance(_hf_inputs(segment), HF / "replay" / segment, mode)
    assert outcome.disagreements == [], outcome.disagreements[:5]
    assert outcome.blocks == HF_SEGMENTS[segment][2]
    assert outcome.state is not None
    assert _pv(outcome.state) == ((10, 0) if segment == "ratify" else (11, 0))
