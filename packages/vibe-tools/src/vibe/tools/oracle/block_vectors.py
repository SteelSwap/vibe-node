"""Haskell block verdicts over a real 11.2.4 chain, and the apply_block control (m7.0.11a).

The chain is a Haskell-format ImmutableDB that ``db-synthesizer`` forged in
the devnet-init image (infra/devnet/scripts/block_chain.py), with v1 ledger
snapshots ``db-analyser --store-ledger`` wrote after its first block and at
later checkpoints, an epoch boundary or more apart. Frozen under
``tests/conformance/vectors/block/``:

* ``devnet-conway-chain/``: ``env/`` (configuration and genesis files, no
  keys), ``immutable/`` (chunks and indexes), ``snapshot/<slot>_db-analyser``,
  ``chain.json`` (the blocks' slots and numbers, the snapshots) and
  ``foreign-body.cbor`` (the body fields of one preview block with
  transactions, from the haskell-db preview fixture, for the swapped-body
  cases);
* ``verdicts.jsonl``: one line per case (:class:`vibe.tools.conformance.blockdiff.BlockCase`);
* ``verdicts.meta.json``: the image ID, the counts and the control.

The ledger oracle loads the first snapshot and applies the chain's blocks in
order with ``apply_block`` (the LedgerDB forker's ``tickThenApply``,
Storage/LedgerDB/Forker.hs:424-457). Before each block it also asks, on the
same parent state, for the verdicts of the block with a flipped KES
signature, with its empty transaction list written indefinite-length, with a
foreign body (every ``FOREIGN_EVERY``-th block), of the parent block applied
on top of itself (a duplicate) and of the block after this one (an orphan),
and the block's ``tickThenReapply``. **The control**: at every later snapshot
slot, the digests of the state ``apply_block`` reached must equal the
digests of the snapshot db-analyser stored there (Haskell against Haskell:
two code paths of the same 11.2.4 libraries), and so must the tip.

A second chain, ``devnet-conway-tx-chain/`` (m7.4.25, acceptance (3)), is
forged by a live 11.2.4 producer node with transactions in its blocks
(infra/devnet/scripts/tx_block_chain.py); its cases are frozen in
``tx-chain-verdicts.jsonl`` and ``tx-chain-verdicts.meta.json`` (``--chain
devnet-conway-tx-chain``, :data:`CHAINS`). The indefinite-length-body case
is made only for a block whose transaction list is empty.

Usage (needs the e5 oracle image or later, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.block_vectors --run DIR   # adopt DIR as the chain, freeze
    python -m vibe.tools.oracle.block_vectors --freeze    # freeze from the adopted chain
    python -m vibe.tools.oracle.block_vectors --check     # recompute, compare bytes
    python -m vibe.tools.oracle.block_vectors --run DIR --chain devnet-conway-tx-chain
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    HaskellVerdict,
    body_indefinite,
    body_swap,
    foreign_body,
    kes_flip,
    read_immutable,
    tx_count,
)
from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/block"
CHAIN = VECTORS / "devnet-conway-chain"
VERDICTS = VECTORS / "verdicts.jsonl"
META = VECTORS / "verdicts.meta.json"
TX_CHAIN = VECTORS / "devnet-conway-tx-chain"
LIVE_CHAIN = VECTORS / "devnet-live-chain"


@dataclass(frozen=True, slots=True)
class ChainVectors:
    """Where one frozen chain and its cases live."""

    chain: Path
    verdicts: Path
    meta: Path
    body_swaps: bool = False


CHAINS: dict[str, ChainVectors] = {
    "devnet-conway-chain": ChainVectors(CHAIN, VERDICTS, META),
    "devnet-conway-tx-chain": ChainVectors(
        TX_CHAIN, VECTORS / "tx-chain-verdicts.jsonl", VECTORS / "tx-chain-verdicts.meta.json"
    ),
    "devnet-live-chain": ChainVectors(
        LIVE_CHAIN,
        VECTORS / "live-chain-verdicts.jsonl",
        VECTORS / "live-chain-verdicts.meta.json",
        body_swaps=True,
    ),
}
"""The frozen chains by name: m7.0.11a's db-synthesizer chain, m7.4.25's chain with
transactions, and M7.0.11c's chain of two live nodes (with the body-swap cases)."""
PREVIEW_IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
#: The preview block whose body the swapped-body cases carry: chunk 30380,
#: its first block (slot 131241693, 1023 body bytes, Conway).
FOREIGN_SOURCE = ("30380", 0)
FOREIGN_EVERY = 9
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)
DIGEST_FIELDS = (
    ("ext_ledger_state", "ext_ledger_state_sha256"),
    ("utxo", "utxo_sha256"),
    ("gov_state", "gov_state_sha256"),
    ("pparams", "pparams_cbor"),
    ("pool_distr", "pool_distr_cbor"),
    ("praos_state", "praos_state_cbor"),
)


def digest_summary(d: Mapping[str, Any]) -> dict[str, str]:
    """SHA-256 of each digest field (the ``*_sha256`` fields as they are)."""
    out: dict[str, str] = {}
    for name, key in DIGEST_FIELDS:
        value = str(d[key])
        out[name] = (
            value if key.endswith("_sha256") else hashlib.sha256(bytes.fromhex(value)).hexdigest()
        )
    out["epoch"] = str(d["epoch"])
    return out


def verdict_of(answer: Mapping[str, Any]) -> HaskellVerdict:
    """A :class:`HaskellVerdict` from an ``apply_block`` answer."""
    if answer["accepted"]:
        dig = answer.get("digests")
        return HaskellVerdict(
            accepted=True,
            tip_slot=answer.get("tip_slot"),
            tip_hash=answer.get("tip_hash"),
            block_no=answer.get("block_no"),
            digests=digest_summary(dig) if isinstance(dig, Mapping) else {},
        )
    return HaskellVerdict(
        accepted=False,
        stage=answer.get("stage"),
        err_path=tuple(answer.get("err_path") or ()),
        err_text=answer.get("err_text"),
        block_no=answer.get("block_no"),
    )


def read_foreign_body(path: Path = PREVIEW_IMMUTABLE) -> bytes:
    """The body fields of :data:`FOREIGN_SOURCE` (read through its index)."""
    chunk, index = FOREIGN_SOURCE
    blocks = [b for b in read_immutable(path) if b.chunk == int(chunk)]
    return blocks[index].body


def swap_donor(chain: Sequence[ChainBlock], b: ChainBlock) -> ChainBlock | None:
    """The block whose body ``b``'s ``body_swap`` case carries (M7.0.11c).

    The next block after ``b`` with transactions and another body; failing
    that, the nearest such block before it. ``None`` when ``b`` has no
    transactions or no other block has.
    """
    if tx_count(b) == 0:
        return None
    later = [d for d in chain[b.index + 1 :] if tx_count(d) and d.body != b.body]
    earlier = [d for d in reversed(chain[: b.index]) if tx_count(d) and d.body != b.body]
    return (later or earlier or [None])[0]


def compute(
    chain_dir: Path = CHAIN, body_swaps: bool = False
) -> tuple[list[BlockCase], dict[str, Any], str | None]:
    """Every case's Haskell verdict and the control, from the oracle image.

    ``body_swaps`` adds, for every block with transactions, the block with
    the body of another such block of the chain (:func:`swap_donor`).
    """
    chain = read_immutable(chain_dir / "immutable")
    meta = json.loads((chain_dir / "chain.json").read_text())
    if [(b.slot, i) for i, b in enumerate(chain)] != [
        (x["slot"], x["block_no"]) for x in meta["blocks"]
    ]:
        raise ValueError("chain.json does not list the ImmutableDB's blocks")
    foreign = (chain_dir / "foreign-body.cbor").read_bytes()
    snapshots = {int(s["slot"]): str(s["snapshot"]) for s in meta["snapshots"]}
    first = chain[0]
    if min(snapshots) != first.slot:
        raise ValueError("the first snapshot must be after the chain's first block")
    cfg = str((chain_dir / "env/configuration.yaml").resolve())
    cases: list[BlockCase] = []
    control: list[dict[str, Any]] = []

    def case(
        kind: str,
        b: int,
        parent: int,
        mode: str,
        raw: bytes,
        answer: Mapping[str, Any],
        donor: int | None = None,
    ) -> None:
        cid = f"{kind}/{b}" if mode == "validate" else f"{kind}-{mode}/{b}"
        cases.append(
            BlockCase(
                cid,
                kind,
                b,
                parent,
                mode,  # type: ignore[arg-type]
                hashlib.sha256(raw).hexdigest(),
                verdict_of(answer),
                donor,
            )
        )

    with SubprocessLedgerOracle(mounts=[str(chain_dir.resolve())]) as oracle:

        def snapshot(slot: int) -> tuple[str, dict[str, Any]]:
            sid = oracle.load_snapshot(
                str((chain_dir / "snapshot" / snapshots[slot]).resolve()), cfg
            )
            return sid, oracle.digests_detailed(sid)

        def probe(
            sid: str, raw: bytes, mode: str = "validate", digests: bool = False
        ) -> dict[str, Any]:
            a = oracle.apply_block_detailed(sid, raw, mode, digests=digests)  # type: ignore[arg-type]
            if a["accepted"] and not digests:
                oracle.drop_state(str(a["state"]))
            return a

        parent_sid, _ = snapshot(first.slot)
        for b in chain[1:]:
            p = b.index - 1
            case("kes_flip", b.index, p, "validate", kes_flip(b), probe(parent_sid, kes_flip(b)))
            if b.body.startswith(b"\x80"):  # an empty transaction list only
                raw = body_indefinite(b)
                case("body_indefinite", b.index, p, "validate", raw, probe(parent_sid, raw))
            if b.index % FOREIGN_EVERY == 0:
                raw = foreign_body(b, foreign)
                case("foreign_body", b.index, p, "validate", raw, probe(parent_sid, raw))
            donor = swap_donor(chain, b) if body_swaps else None
            if donor is not None:
                raw = body_swap(b, donor)
                case("body_swap", b.index, p, "validate", raw, probe(parent_sid, raw), donor.index)
            case("duplicate", p, p, "validate", chain[p].raw, probe(parent_sid, chain[p].raw))
            if b.index + 1 < len(chain):
                nxt = chain[b.index + 1]
                case("orphan", nxt.index, p, "validate", nxt.raw, probe(parent_sid, nxt.raw))
            re = probe(parent_sid, b.raw, "reapply", digests=True)
            case("valid", b.index, p, "reapply", b.raw, re)
            oracle.drop_state(str(re["state"]))
            ok = probe(parent_sid, b.raw, "validate", digests=True)
            case("valid", b.index, p, "validate", b.raw, ok)
            if not ok["accepted"]:
                raise RuntimeError(
                    f"Haskell rejects the chain's own block {b.index}: {ok.get('err_text')}"
                )
            if p != 0:
                oracle.drop_state(parent_sid)
            parent_sid = str(ok["state"])
            if b.slot in snapshots:
                sid, d = snapshot(b.slot)
                oracle.drop_state(sid)
                applied = ok["digests"]
                control.append(
                    {
                        "slot": b.slot,
                        "snapshot": snapshots[b.slot],
                        "block": b.index,
                        "tip_equal": (d.get("tip_slot"), d.get("tip_hash"))
                        == (ok["tip_slot"], ok["tip_hash"]),
                        "digests_equal": {
                            name: d[key] == applied[key] for name, key in DIGEST_FIELDS
                        },
                        "digests": digest_summary(d),
                    }
                )
        iid = oracle.image_id
        target = oracle.version().get("target")
    if len(control) != len(snapshots) - 1:
        raise RuntimeError("not every snapshot was reached")
    return cases, {"control": control, "target": target}, iid


def adopt(src: Path, dst: Path = CHAIN) -> None:
    """Copy the chain directory's genesis files, ImmutableDB, snapshots and chain.json into ``dst``."""
    shutil.rmtree(dst, ignore_errors=True)
    (dst / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(src / "env" / name, dst / "env" / name)
    shutil.copytree(src / "immutable", dst / "immutable")
    shutil.copytree(src / "snapshot", dst / "snapshot")
    shutil.copy2(src / "chain.json", dst / "chain.json")
    (dst / "foreign-body.cbor").write_bytes(read_foreign_body())


def render(cases: Sequence[BlockCase]) -> str:
    """The ``verdicts.jsonl`` text."""
    return "".join(json.dumps(c.to_json(), sort_keys=True) + "\n" for c in cases)


def counts(cases: Sequence[BlockCase]) -> dict[str, dict[str, int]]:
    """Accepted and rejected cases per kind and mode."""
    out: dict[str, dict[str, int]] = {}
    for c in cases:
        key = c.kind if c.mode == "validate" else f"{c.kind}-{c.mode}"
        d = out.setdefault(key, {"accepted": 0, "rejected": 0})
        d["accepted" if c.haskell.accepted else "rejected"] += 1
    return dict(sorted(out.items()))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=Path, help="adopt this chain directory and freeze every case")
    g.add_argument(
        "--freeze", action="store_true", help="freeze every case from the adopted chain"
    )
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--chain", choices=sorted(CHAINS), default="devnet-conway-chain")
    args = p.parse_args(argv)
    target = CHAINS[args.chain]
    if args.run:
        adopt(args.run, target.chain)
    cases, extra, iid = compute(target.chain, target.body_swaps)
    text = render(cases)
    if args.check:
        meta = json.loads(target.meta.read_text())
        print(f"{len(cases)} cases; image {iid} (frozen with {meta['oracle']['image_id']})")
        bad = []
        if target.verdicts.read_text() != text:
            bad.append(target.verdicts.name)
        if extra["control"] != meta["control"]:
            bad.append("control")
        if bad:
            print("differ:", *bad)
            return 1
        print("every verdict and the control agree")
        return 0
    iid = require_freezable(iid)
    bad_control = [
        c for c in extra["control"] if not (c["tip_equal"] and all(c["digests_equal"].values()))
    ]
    VECTORS.mkdir(parents=True, exist_ok=True)
    target.verdicts.write_text(text)
    meta = {
        # The pinned image's ID, never a tag (a tag can name any build).
        "oracle": {"image_id": iid, "target": extra["target"]},
        "chain": args.chain,
        "foreign_body": {
            # the file, by path from this record (the evidence gate, m7.0.15b)
            "file": f"{target.chain.name}/foreign-body.cbor",
            "source": "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable",
            "chunk": FOREIGN_SOURCE[0],
            "entry": FOREIGN_SOURCE[1],
            "sha256": hashlib.sha256(
                (target.chain / "foreign-body.cbor").read_bytes()
            ).hexdigest(),
        },
        "cases": len(cases),
        "counts": counts(cases),
        "verdicts_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "control": extra["control"],
    }
    target.meta.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(cases)} cases into {target.verdicts.relative_to(REPO)}")
    if bad_control:
        print("CONTROL DISAGREES:", json.dumps(bad_control, indent=2))
        return 1
    return 0


def blocks(chain_dir: Path = CHAIN) -> list[ChainBlock]:
    """The frozen chain's blocks (:func:`~vibe.tools.conformance.blockdiff.read_immutable`)."""
    return read_immutable(chain_dir / "immutable")


if __name__ == "__main__":
    sys.exit(main())
