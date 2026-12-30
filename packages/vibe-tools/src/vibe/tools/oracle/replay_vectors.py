"""Haskell's ledger state after every block of a snapshot-to-slot replay (m7.4.25, VNODE-529).

Generic over any (start snapshot, ImmutableDB, node configuration, end slot):
the pinned e5 ledger oracle loads the start snapshot (``load_snapshot``), then
applies each block after it, in chain order, up to and including the first
block at or after the end slot (``apply_block`` in ``validate`` mode, the
LedgerDB forker's ``tickThenApply``, Storage/LedgerDB/Forker.hs:424-457, with
``digests``). That block range is the one ``db-analyser --analyse-from START
--store-ledger END`` replays (``storeLedgerStateAt``,
Cardano/Tools/DBAnalyser/Analysis.hs:431-479; ``--store-ledger`` replays with
``tickThenReapply`` unless ``--full-ledger-validation``, app/DBAnalyser/Parsers.hs:193-200).

Frozen into ``OUT/replay.jsonl``, one line per block (digests only: never the
blocks, the chunks or the snapshots):

* ``slot``, ``hash``, ``block_no``: the block, as the oracle decoded and
  accepted it; ``txs``, its transaction count;
* on the digested blocks (``--digest-every N``, default every block, plus the
  first, the last and the first at or after each ``--digest-at`` slot):
  ``ext_ledger_state_sha256``, SHA-256 of the new ``ExtLedgerState`` as a
  snapshot ``state`` file encodes it (no tables); ``utxo_sha256``, SHA-256 of
  the UTxO table, ``EncCBOR (UTxO era)`` at the era's ``eraProtVerLow`` (the
  oracle's tables digest: no existing op returns a ``tables`` file's bytes, so
  the end state's ``tables`` file is compared byte for byte by the control and
  by the vibe test instead); and ``epoch``. The ``digests`` op encodes the
  whole UTxO, which for a preview-sized table (2.8 million entries) takes the
  oracle about 20 s and 6 GB, so a preview freeze digests a sample;
* ``ext_ledger_state_sha256`` alone on every other block with ``--ext-digest``
  (M7.0.11c, the e7 image): ``apply_block``'s ``ext_digest`` hashes the new
  ``ExtLedgerState``'s ``state`` file encoding without encoding the UTxO, so
  a preview freeze has Haskell's ``ExtLedgerState`` after every block. On the
  digested blocks both are asked and must be equal (``ext_digest`` against
  ``digests``: Haskell against Haskell), else the freeze stops;
* ``nes_sha256`` (with ``--nes-every N``: every N-th block, the last, the end
  state and the control): SHA-256 of the oracle's ``digests`` ``nes_cbor``, the
  whole ``NewEpochState`` with its UTxO. Off by default: ``ext_ledger_state``
  and ``utxo`` already cover the whole state, and a preview-sized ``nes_cbor``
  is a line of over a gigabyte of hex on the oracle's pipe (read buffered since
  m7.0.11c). The preview freeze uses ``--nes-every 25`` (M7.0.11c: 49 NES
  digests and the control's two, about 110 minutes in all with the pinned
  amd64 e7 image and ``--rts "-c -M5g"``).

and ``OUT/replay.meta.json``: the oracle image ID, the start and end slots,
SHA-256 of the start snapshot's files, of every chunk and secondary index file
read and of the configuration file, the start and end digests, the jsonl's
SHA-256 and **the control**: when an end snapshot is given (db-analyser's
``--store-ledger`` output at the end slot), the state the oracle reached must
be that snapshot: the same tip, SHA-256 of its ``state`` file equal to the
reached ``ext_ledger_state_sha256``, and the same UTxO, NES and other digests
of the snapshot loaded back (Haskell against Haskell: ``tickThenApply`` in the
oracle against db-analyser's own replay). Nothing is frozen unless the image is
a pinned build; a disagreeing control is frozen and reported (exit 1).

``--inputs-only`` freezes the same rows without the oracle (slot, hash and
transaction count from the ImmutableDB) and the input digests, for when the
oracle cannot run (:func:`compute_inputs_only`).

Paths in the meta are repository-relative when the file is in the repository,
else only the file name: the inputs may live anywhere.

No new oracle op: ``load_snapshot``, ``apply_block`` with ``digests`` and
``digests`` with ``nes`` exist since the e5 image (infra/ledger-oracle/README.md).

Usage::

    python -m vibe.tools.oracle.replay_vectors --snapshot DIR --immutable DIR \\
        --config FILE --end-slot N [--end-snapshot DIR] [--digest-every N] \\
        [--digest-at SLOT] [--ext-digest] [--nes-every N] [--rts "-c -M5g"] --out DIR
    python -m vibe.tools.oracle.replay_vectors ... --check   # recompute, compare
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.conformance.blockdiff import ChainBlock, chunks_between, read_immutable, tx_count

REPO = Path(__file__).resolve().parents[6]
ROWS = "replay.jsonl"
META = "replay.meta.json"
SNAPSHOT_FILES = ("meta", "state", "tables")
CONTROL_DIGESTS = (
    "ext_ledger_state_sha256",
    "utxo_sha256",
    "gov_state_sha256",
    "pparams_cbor",
    "pool_distr_cbor",
    "praos_state_cbor",
    "epoch",
)
"""The ``digests`` fields the control compares (``nes_sha256`` and the tip besides)."""


def sha256_file(path: Path) -> str:
    """SHA-256 of a file, streamed."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def snapshot_slot(snapshot: Path) -> int:
    """The slot in a snapshot directory's name (``<slot>[_<suffix>]``, ``snapshotFromPath``)."""
    return int(snapshot.name.split("_", 1)[0])


def display_path(path: Path) -> str:
    """``path`` relative to the repository when it is inside it, else its name only."""
    p = path.resolve()
    try:
        return p.relative_to(REPO).as_posix()
    except ValueError:
        return p.name


@dataclass(frozen=True, slots=True)
class ReplayInputs:
    """One replay: a start snapshot, the ImmutableDB holding the blocks after it, the end."""

    snapshot: Path
    immutable: Path
    config: Path
    end_slot: int
    end_snapshot: Path | None = None

    @property
    def start_slot(self) -> int:
        return snapshot_slot(self.snapshot)

    def chunks(self) -> list[str]:
        """The chunk stems the replay reads (:func:`chunks_between`)."""
        return chunks_between(self.immutable, self.start_slot, self.end_slot)

    def blocks(self) -> list[ChainBlock]:
        """The blocks after the start snapshot, up to the first at or after the end slot."""
        out: list[ChainBlock] = []
        for b in read_immutable(self.immutable, self.chunks()):
            if b.slot <= self.start_slot:
                continue
            out.append(b)
            if b.slot >= self.end_slot:
                break
        return out

    def file_digests(self) -> dict[str, Any]:
        """SHA-256 of every input file: the start snapshot's, the chunks read, the configuration."""
        out: dict[str, Any] = {
            "start_snapshot": {
                n: sha256_file(self.snapshot / n)
                for n in SNAPSHOT_FILES
                if (self.snapshot / n).exists()
            },
            "chunks": {},
            "config": {display_path(self.config): sha256_file(self.config)},
        }
        for c in self.chunks():
            for ext in ("chunk", "secondary"):
                name = f"{c}.{ext}"
                out["chunks"][name] = sha256_file(self.immutable / name)
        if self.end_snapshot is not None:
            out["end_snapshot"] = {
                n: sha256_file(self.end_snapshot / n)
                for n in SNAPSHOT_FILES
                if (self.end_snapshot / n).exists()
            }
        return out


def _row(answer: Mapping[str, Any], b: ChainBlock) -> dict[str, Any]:
    if answer["block_hash"] != b.hash.hex() or answer["block_slot"] != b.slot:
        raise RuntimeError(f"the oracle applied another block than slot {b.slot}")
    return {
        "slot": b.slot,
        "hash": b.hash.hex(),
        "block_no": answer["block_no"],
        "txs": tx_count(b),
    }


def _digest_row(row: dict[str, Any], d: Mapping[str, Any]) -> None:
    row["ext_ledger_state_sha256"] = d["ext_ledger_state_sha256"]
    row["utxo_sha256"] = d["utxo_sha256"]
    row["epoch"] = d["epoch"]


def digest_schedule(
    blocks: Sequence[ChainBlock], every: int, at_slots: Sequence[int] = ()
) -> set[int]:
    """The 1-based positions of the blocks whose state is digested.

    Every ``every``-th block, the first and the last, and the first block at or
    after each slot of ``at_slots`` (an epoch's first slot: the block whose tick
    ran NEWEPOCH).
    """
    n = len(blocks)
    out = {1, n} | {i for i in range(1, n + 1) if every and i % every == 0}
    for s in at_slots:
        out |= {next((i for i, b in enumerate(blocks, 1) if b.slot >= s), n)}
    return out


def _nes_sha(d: Mapping[str, Any]) -> str:
    return hashlib.sha256(bytes.fromhex(str(d["nes_cbor"]))).hexdigest()


def _summary(d: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: d.get(k) for k in CONTROL_DIGESTS}
    for k in ("pparams_cbor", "pool_distr_cbor", "praos_state_cbor"):
        v = out.pop(k)
        out[k.removesuffix("_cbor") + "_sha256"] = (
            None if v is None else hashlib.sha256(bytes.fromhex(str(v))).hexdigest()
        )
    out["tip_slot"], out["tip_hash"] = d.get("tip_slot"), d.get("tip_hash")
    out["nes_sha256"] = _nes_sha(d) if "nes_cbor" in d else None
    return out


def _oracle(mounts: Sequence[str], rts: str | None) -> Any:
    """The pinned oracle, run by its image ID; ``rts`` sets ``GHCRTS`` (the executable has ``-rtsopts``).

    RTS options change how the oracle's heap is collected, never an answer: a
    preview-sized ledger needs ``-c -M5g`` (compacting the old generation, a
    5 GB heap limit) to stay near 6 GB; without them the container grows past
    that at the first ``digests`` (measured: 2.8 GB resident after
    ``load_snapshot``, 6 GB peaks while ``digests`` encodes the UTxO).
    """
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        default_command,
        require_pinned,
    )

    if not rts:
        return SubprocessLedgerOracle(mounts=mounts)
    iid = require_pinned(DEFAULT_IMAGE)
    command = default_command(iid, mounts)
    at = command.index(iid)
    oracle = SubprocessLedgerOracle([*command[:at], "-e", f"GHCRTS={rts}", *command[at:]])
    oracle.image_id = iid
    return oracle


def compute(
    inputs: ReplayInputs,
    *,
    digest_every: int = 1,
    digest_at: Sequence[int] = (),
    nes_every: int = 0,
    ext_digest: bool = False,
    progress: bool = False,
    rts: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], str | None]:
    """Every block's Haskell verdict and scheduled digests, the end state and the control.

    With ``ext_digest`` every block also gets ``apply_block``'s ``ext_digest``
    (the e7 image): the ``ExtLedgerState`` digest alone on the blocks off the
    schedule, and on the scheduled ones a control that it equals the
    ``digests`` field of the same name (a :class:`RuntimeError` if not).
    """
    blocks = inputs.blocks()
    if not blocks or blocks[-1].slot < inputs.end_slot:
        raise ValueError(f"the ImmutableDB has no block at or after slot {inputs.end_slot}")
    schedule = digest_schedule(blocks, digest_every, digest_at)
    mounts = {inputs.snapshot.resolve().parent, inputs.config.resolve().parent}
    if inputs.end_snapshot is not None:
        mounts.add(inputs.end_snapshot.resolve().parent)
    cfg = str(inputs.config.resolve())
    rows: list[dict[str, Any]] = []
    with _oracle(sorted(map(str, mounts)), rts) as oracle:
        sid = oracle.load_snapshot(str(inputs.snapshot.resolve()), cfg)
        start = _summary(oracle.digests_detailed(sid))
        if start["tip_slot"] != inputs.start_slot:
            raise RuntimeError(f"the start snapshot's tip is slot {start['tip_slot']}")
        for i, b in enumerate(blocks, 1):
            digested = i in schedule
            a = oracle.apply_block_detailed(
                sid, b.raw, "validate", digests=digested, ext_digest=ext_digest
            )
            if not a["accepted"]:
                raise RuntimeError(
                    f"Haskell rejects the chain's own block at slot {b.slot}: {a.get('err_text')}"
                )
            oracle.drop_state(sid)
            sid = str(a["state"])
            row = _row(a, b)
            if digested:
                _digest_row(row, a["digests"])
            if ext_digest:
                ext = a["ext_ledger_state_sha256"]
                if digested and ext != row["ext_ledger_state_sha256"]:
                    raise RuntimeError(f"ext_digest and digests differ at slot {b.slot}")
                row["ext_ledger_state_sha256"] = ext
            if nes_every and (i == len(blocks) or i % nes_every == 0):
                row["nes_sha256"] = _nes_sha(oracle.digests_detailed(sid, nes=True))
            rows.append(row)
            if progress and (i % 50 == 0 or digested):
                print(f"{i}/{len(blocks)} slot {b.slot}", file=sys.stderr, flush=True)
        nes = nes_every > 0
        end = _summary(oracle.digests_detailed(sid, nes=nes))
        # Free the reached state before loading the end snapshot: two preview-sized
        # states do not fit the oracle's heap.
        oracle.drop_state(sid)
        control: dict[str, Any] | None = None
        if inputs.end_snapshot is not None:
            eid = oracle.load_snapshot(str(inputs.end_snapshot.resolve()), cfg)
            snap = _summary(oracle.digests_detailed(eid, nes=nes))
            oracle.drop_state(eid)
            state_file = sha256_file(inputs.end_snapshot / "state")
            equal = {k: snap[k] == end[k] for k in sorted(end)}
            equal["state_file"] = state_file == end["ext_ledger_state_sha256"]
            control = {
                "snapshot": inputs.end_snapshot.name,
                "state_file_sha256": state_file,
                "tables_file_sha256": sha256_file(inputs.end_snapshot / "tables"),
                "equal": equal,
                "agrees": all(equal.values()),
            }
        iid = oracle.image_id
        target = oracle.version().get("target")
    if end["tip_slot"] != rows[-1]["slot"] or end["tip_hash"] != rows[-1]["hash"]:
        raise RuntimeError("the oracle's end tip is not the last block")
    meta = {
        "oracle": {"image_id": iid, "target": target, "ghcrts": rts},
        "start_slot": inputs.start_slot,
        "end_slot": inputs.end_slot,
        "start_snapshot": inputs.snapshot.name,
        "blocks": len(rows),
        "digested": sum(1 for r in rows if "ext_ledger_state_sha256" in r),
        "utxo_digested": sum(1 for r in rows if "utxo_sha256" in r),
        "ext_digest": ext_digest,
        "digest_every": digest_every,
        "digest_at": sorted(digest_at),
        "txs": sum(r["txs"] for r in rows),
        "blocks_with_txs": sum(1 for r in rows if r["txs"]),
        "epochs": sorted({r["epoch"] for r in rows if "epoch" in r}),
        "start": start,
        "end": end,
        "files": inputs.file_digests(),
        "control": control,
    }
    return rows, meta, iid


def compute_inputs_only(inputs: ReplayInputs) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The replay's blocks and input digests without the oracle (``--inputs-only``).

    Each row is the block's slot, hash and transaction count, read from the
    ImmutableDB (every block's CRC and header hash checked against the index); the
    meta has no oracle, no Haskell digests and no control (``"oracle": null``). The
    vibe test then still checks every input's SHA-256, every block's tip and, at the
    end, db-analyser's snapshot files byte for byte: the Haskell state at B is
    db-analyser's own. A later oracle freeze of the same inputs replaces it.
    """
    blocks = inputs.blocks()
    if not blocks or blocks[-1].slot < inputs.end_slot:
        raise ValueError(f"the ImmutableDB has no block at or after slot {inputs.end_slot}")
    rows = [{"slot": b.slot, "hash": b.hash.hex(), "txs": tx_count(b)} for b in blocks]
    meta = {
        "oracle": None,
        "start_slot": inputs.start_slot,
        "end_slot": inputs.end_slot,
        "start_snapshot": inputs.snapshot.name,
        "end_snapshot": None if inputs.end_snapshot is None else inputs.end_snapshot.name,
        "blocks": len(rows),
        "digested": 0,
        "txs": sum(r["txs"] for r in rows),
        "blocks_with_txs": sum(1 for r in rows if r["txs"]),
        "files": inputs.file_digests(),
        "control": None,
    }
    return rows, meta


def render(rows: Sequence[Mapping[str, Any]]) -> str:
    """The ``replay.jsonl`` text."""
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)


def load_rows(out: Path) -> list[dict[str, Any]]:
    """The frozen per-block rows of ``out``."""
    return [json.loads(line) for line in (out / ROWS).read_text().splitlines() if line]


def load_meta(out: Path) -> dict[str, Any]:
    """The frozen meta of ``out``."""
    return json.loads((out / META).read_text())


def check_inputs(inputs: ReplayInputs, meta: Mapping[str, Any]) -> list[str]:
    """The input files whose SHA-256 is not the frozen one (empty when every input is the frozen one)."""
    got = inputs.file_digests()
    want = meta["files"]
    bad: list[str] = []
    for group in ("start_snapshot", "chunks", "end_snapshot"):
        if group not in want:
            continue
        if group not in got:
            bad.append(f"{group}: missing")
            continue
        for name in sorted(set(want[group]) | set(got[group])):
            if want[group].get(name) != got[group].get(name):
                bad.append(f"{group}/{name}")
    for name, sha in want["config"].items():
        if sha not in got["config"].values():
            bad.append(f"config/{name}")
    return bad


def iter_frozen(out: Path, inputs: ReplayInputs) -> Iterator[tuple[ChainBlock, dict[str, Any]]]:
    """The replay's blocks, each with its frozen Haskell row (raises if the two lists differ)."""
    rows = load_rows(out)
    blocks = inputs.blocks()
    if [(b.slot, b.hash.hex()) for b in blocks] != [(r["slot"], r["hash"]) for r in rows]:
        raise ValueError(f"{out / ROWS} does not list the ImmutableDB's blocks")
    yield from zip(blocks, rows, strict=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--snapshot", type=Path, required=True, help="start snapshot directory")
    p.add_argument("--immutable", type=Path, required=True, help="ImmutableDB directory")
    p.add_argument("--config", type=Path, required=True, help="node configuration file")
    p.add_argument("--end-slot", type=int, required=True, help="db-analyser --store-ledger slot")
    p.add_argument("--end-snapshot", type=Path, help="db-analyser's snapshot at the end slot")
    p.add_argument("--digest-every", type=int, default=1, help="state digests every N blocks")
    p.add_argument(
        "--digest-at", type=int, action="append", default=[], help="also the first block at SLOT"
    )
    p.add_argument("--nes-every", type=int, default=0, help="NES digest every N blocks")
    p.add_argument(
        "--ext-digest",
        action="store_true",
        help="the ExtLedgerState digest after every block (apply_block's ext_digest, e7)",
    )
    p.add_argument("--out", type=Path, required=True, help="vectors directory")
    p.add_argument("--check", action="store_true", help="recompute and compare with OUT")
    p.add_argument("--progress", action="store_true", help="report every 100 blocks")
    p.add_argument("--rts", help="GHC RTS options for the oracle (GHCRTS), e.g. -c")
    p.add_argument(
        "--inputs-only", action="store_true", help="freeze the blocks and input digests only"
    )
    args = p.parse_args(argv)
    inputs = ReplayInputs(
        args.snapshot, args.immutable, args.config, args.end_slot, args.end_snapshot
    )
    if args.inputs_only:
        rows, meta = compute_inputs_only(inputs)
        text = render(rows)
        meta["rows_sha256"] = hashlib.sha256(text.encode()).hexdigest()
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / ROWS).write_text(text)
        (args.out / META).write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        print(f"froze {len(rows)} blocks (inputs only, no oracle) into {display_path(args.out)}")
        return 0
    rows, meta, iid = compute(
        inputs,
        digest_every=args.digest_every,
        digest_at=args.digest_at,
        nes_every=args.nes_every,
        ext_digest=args.ext_digest,
        progress=args.progress,
        rts=args.rts,
    )
    text = render(rows)
    meta["rows_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    meta["nes_every"] = args.nes_every
    if args.check:
        frozen = load_meta(args.out)
        print(f"{len(rows)} blocks; image {iid} (frozen with {frozen['oracle']['image_id']})")
        bad = []
        if (args.out / ROWS).read_text() != text:
            bad.append(ROWS)
        for k in ("start", "end", "files", "control"):
            if frozen.get(k) != meta.get(k):
                bad.append(k)
        if bad:
            print("differ:", *bad)
            return 1
        print("every block, the end state and the control agree")
        return 0
    from vibe.tools.oracle.ledger import require_freezable

    meta["oracle"]["image_id"] = require_freezable(iid)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / ROWS).write_text(text)
    (args.out / META).write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(rows)} blocks into {display_path(args.out)}")
    control = meta["control"]
    if control is not None and not control["agrees"]:
        print("CONTROL DISAGREES:", json.dumps(control, indent=2))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
