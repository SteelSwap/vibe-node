"""Haskell verdicts on re-signed header mutations (M7.0.11c, EVID-MISS-1; VNODE-748).

The chain is a db-synthesizer Conway chain forged in the pinned devnet-init
image and kept with its three pools' keys
(``infra/devnet/scripts/block_chain.py --keep-keys``). Every block's header
re-signs to its own bytes (:meth:`vibe.tools.conformance.resign.ResignChain.check`,
the strict control), so a mutated header re-signed the same way carries a
valid KES signature and Haskell's verdict is on the mutated field. Frozen
under ``tests/conformance/vectors/``:

* ``block/devnet-resign-chain/``: ``env/`` (configuration and genesis files),
  ``keys/pool<i>/`` (throwaway test keys, cardano-cli's files),
  ``immutable/``, ``snapshot/<slot>_db-analyser`` (one per epoch) and
  ``chain.json``; ``chain.meta.json`` names every file and the image;
* ``block/resign-verdicts.jsonl`` (one
  :class:`~vibe.tools.conformance.blockdiff.BlockCase` per block and
  mutation of :data:`vibe.tools.conformance.resign.MUTATIONS`, plus the
  chain's own blocks) and ``resign-verdicts.meta.json`` (the image ID, the
  counts, the strict control and the Haskell-vs-Haskell control of
  ``block_vectors``: ``apply_block`` from the first snapshot reaches every
  later snapshot's digests and tip);
* ``chaindb/resign-scenarios.jsonl`` and ``resign-scenarios.meta.json``:
  chain-selection scenarios (:func:`build_resign_scenarios`) on a fresh
  ChainDB session each, the header-level mutations only, in the format of
  ``chaindb_vectors`` (:mod:`vibe.tools.conformance.chainsel_diff`).

A block verdict is the oracle's ``apply_block`` (``tickThenApply`` on the
parent's state, Storage/LedgerDB/Forker.hs:424-457); a scenario outcome is
the ChainDB session ops' (``addBlockAsync``, ``getTipPoint``, the invalid set,
a restart). Both need the e6 image or later; e7 is the one used.

Usage::

    python -m vibe.tools.oracle.resign_vectors --run DIR   # adopt block_chain.py --keep-keys's DIR, freeze
    python -m vibe.tools.oracle.resign_vectors --freeze    # freeze from the adopted chain
    python -m vibe.tools.oracle.resign_vectors --check     # recompute, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from vibe.tools.conformance.blockdiff import BlockCase
from vibe.tools.conformance.chainsel_diff import (
    Codec,
    ForkBlock,
    Scenario,
    ScenarioOutcome,
    Step,
    final_of,
    fork_block,
    render_outcomes,
    step_of,
    steps_sha256,
)
from vibe.tools.conformance.resign import (
    MUTATIONS,
    NotApplicable,
    ResignChain,
    header_level_kinds,
)
from vibe.tools.oracle.block_vectors import (
    DIGEST_FIELDS,
    counts,
    digest_summary,
    render,
    verdict_of,
)
from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
BLOCK_VECTORS = REPO / "tests/conformance/vectors/block"
CHAIN = BLOCK_VECTORS / "devnet-resign-chain"
VERDICTS = BLOCK_VECTORS / "resign-verdicts.jsonl"
META = BLOCK_VECTORS / "resign-verdicts.meta.json"
CHAINDB_VECTORS = REPO / "tests/conformance/vectors/chaindb"
SCENARIOS = CHAINDB_VECTORS / "resign-scenarios.jsonl"
SCENARIOS_META = CHAINDB_VECTORS / "resign-scenarios.meta.json"
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)
KEY_FILES = ("cold.skey", "cold.vkey", "kes.skey", "kes.vkey", "opcert.cert", "opcert.counter",
             "vrf.skey", "vrf.vkey")  # fmt: skip
"""``block_chain.py``'s ``KEPT_KEYS``."""
SCENARIO_EVERY = 20
"""The chain-selection scenarios mutate block 1 and every ``SCENARIO_EVERY``-th block."""
DEVNET_INIT_IMAGE_ID = "sha256:e68ae13fa31332b7762e58e9b003733bae8c0a0e977abed72c83cf1c9a6531f1"
"""The pinned arm64 devnet-init build that forged the chain (infra/devnet/README.md)."""


# ---------------------------------------------------------------------------
# Block verdicts
# ---------------------------------------------------------------------------


def mutants(chain: ResignChain) -> list[tuple[str, int, bytes]]:
    """Every ``(kind, block index, bytes)`` re-signed mutation the chain has, in case order."""
    out = []
    for b in chain.blocks[1:]:
        for kind in MUTATIONS:
            try:
                out.append((kind, b.index, chain.mutant(b.index, kind)))
            except NotApplicable:
                continue
    return out


def compute_blocks(chain_dir: Path = CHAIN) -> tuple[list[BlockCase], dict[str, Any], str | None]:
    """Every re-signed mutation's Haskell verdict, the chain's own, and the controls."""
    chain = ResignChain(chain_dir)
    resigned = chain.check()
    listed = json.loads((chain_dir / "chain.json").read_text())
    snapshots = {int(s["slot"]): str(s["snapshot"]) for s in listed["snapshots"]}
    blocks = chain.blocks
    if min(snapshots) != blocks[0].slot:
        raise ValueError("the first snapshot must be after the chain's first block")
    by_parent: dict[int, list[tuple[str, int, bytes]]] = {}
    for m in mutants(chain):
        by_parent.setdefault(m[1] - 1, []).append(m)
    cfg = str((chain_dir / "env/configuration.yaml").resolve())
    cases: list[BlockCase] = []
    control: list[dict[str, Any]] = []

    def case(kind: str, b: int, raw: bytes, answer: Mapping[str, Any]) -> None:
        cases.append(
            BlockCase(
                f"{kind}/{b}",
                kind,
                b,
                b - 1,
                "validate",
                hashlib.sha256(raw).hexdigest(),
                verdict_of(answer),
            )  # fmt: skip
        )

    with SubprocessLedgerOracle(mounts=[str(chain_dir.resolve())]) as oracle:

        def snapshot(slot: int) -> tuple[str, dict[str, Any]]:
            sid = oracle.load_snapshot(
                str((chain_dir / "snapshot" / snapshots[slot]).resolve()), cfg
            )
            return sid, oracle.digests_detailed(sid)

        parent_sid, _ = snapshot(blocks[0].slot)
        for b in blocks[1:]:
            for kind, index, raw in by_parent.get(b.index - 1, ()):
                a = oracle.apply_block_detailed(parent_sid, raw, digests=True)
                if a["accepted"]:
                    oracle.drop_state(str(a["state"]))
                case(kind, index, raw, a)
            ok = oracle.apply_block_detailed(parent_sid, b.raw, digests=True)
            case("valid", b.index, b.raw, ok)
            if not ok["accepted"]:
                raise RuntimeError(f"Haskell rejects the chain's own block {b.index}")
            if b.index > 1:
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
                        "digests_equal": {n: d[k] == applied[k] for n, k in DIGEST_FIELDS},
                        "digests": digest_summary(d),
                    }
                )
        iid = oracle.image_id
        target = oracle.version().get("target")
    if len(control) != len(snapshots) - 1:
        raise RuntimeError("not every snapshot was reached")
    extra = {
        "control": control,
        "target": target,
        "resign_control": {"blocks": resigned, "byte_equal": resigned},
        "epoch_nonces": {
            str(e): (n.hash.hex() if n.hash is not None else None)
            for e, n in sorted(chain.nonces.items())
        },
    }
    return cases, extra, iid


# ---------------------------------------------------------------------------
# Chain-selection scenarios
# ---------------------------------------------------------------------------


def scenario_blocks(chain: ResignChain) -> tuple[list[str], dict[str, ForkBlock]]:
    """The chain's blocks and the scenarios' mutants: their order (chain first) and by hash."""
    order: list[str] = []
    blocks: dict[str, ForkBlock] = {}

    def add(raw: bytes) -> str:
        fb = _fork_block(raw)
        h = fb.hash.hex()
        if h not in blocks:
            blocks[h] = fb
            order.append(h)
        return h

    for b in chain.blocks:
        add(b.raw)
    for _j, _kind, raw in _scenario_mutants(chain):
        add(raw)
    return order, blocks


def _fork_block(raw: bytes) -> ForkBlock:
    from vibe.tools.conformance.chainsel_diff import cbor_item_end
    from vibe.tools.conformance.resign import decode_praos_header

    end = cbor_item_end(raw, 3)
    hdr = decode_praos_header(raw[3:end])
    return fork_block(raw, hdr.body.slot_no, hdr.body.block_no)


def scenario_positions(chain: ResignChain) -> list[int]:
    """The blocks the scenarios mutate: block 1 and every :data:`SCENARIO_EVERY`-th."""
    n = len(chain.blocks)
    return sorted({1, *range(SCENARIO_EVERY, n, SCENARIO_EVERY)})


def _scenario_mutants(chain: ResignChain) -> Iterable[tuple[int, str, bytes]]:
    for j in scenario_positions(chain):
        for kind in header_level_kinds():
            try:
                yield j, kind, chain.mutant(j, kind)
            except NotApplicable:
                continue


def build_resign_scenarios(chain: ResignChain) -> list[Scenario]:
    """Every scenario (deterministic: positions, then :func:`header_level_kinds` order).

    For block ``j`` and mutation ``m`` (``M`` the mutant, ``B`` block ``j``,
    ``N`` block ``j + 1``), each on a ChainDB holding blocks ``0 .. j - 1``:

    * ``rs_first/<m>/<j>``: ``M``, ``B``, ``N`` (the mutant arrives first);
    * ``rs_second/<m>/<j>``: ``B``, ``M``, ``N`` (the genuine block first).

    An accepted mutant has ``B``'s block number (but ``rs_block_no``), so the
    pair is a tie that the Praos tiebreaker or the arrival order decides,
    and ``N`` extends ``B``. ``N`` is left out at the chain's last block.
    """
    out: list[Scenario] = []
    blocks = chain.blocks
    by_hash = {b.hash.hex() for b in blocks}
    for j, kind, raw in _scenario_mutants(chain):
        m = Step(_fork_block(raw).hash.hex())
        if m.block in by_hash:
            raise ValueError(f"{kind}/{j}: the mutant is the genuine block")
        setup = tuple(Step(b.hash.hex()) for b in blocks[:j])
        b = Step(blocks[j].hash.hex())
        tail = (Step(blocks[j + 1].hash.hex()),) if j + 1 < len(blocks) else ()
        out.append(Scenario(f"rs_first/{kind}/{j}", "rs_first", setup, (m, b, *tail)))
        out.append(Scenario(f"rs_second/{kind}/{j}", "rs_second", setup, (b, m, *tail)))
    return out


def compute_scenarios(
    chain_dir: Path = CHAIN,
) -> tuple[list[ScenarioOutcome], dict[str, Any], str | None]:
    """Every scenario's Haskell outcome, from the oracle image."""
    chain = ResignChain(chain_dir)
    chain.check()
    order, blocks = scenario_blocks(chain)
    scenarios = build_resign_scenarios(chain)
    cfg = str((chain_dir / "env/configuration.yaml").resolve())
    outcomes: list[ScenarioOutcome] = []
    k = None
    with SubprocessLedgerOracle(mounts=[str(chain_dir.resolve())]) as o:
        for sc in scenarios:
            opened = o.chaindb_open(cfg)
            k = opened["k"]
            sid = int(opened["session"])  # type: ignore[call-overload]

            def give(st: Step) -> dict[str, Any]:
                a = o.chaindb_add_block(sid, st.raw(blocks))  # noqa: B023
                if not a.get("given"):
                    raise RuntimeError(f"{sc.sid}: a block does not decode: {a.get('err_text')}")  # noqa: B023
                return a

            for st in sc.setup:
                give(st)
            setup_tip = final_of(o.chaindb_tip(sid)).tip
            steps = tuple(step_of(give(st)) for st in sc.steps)
            final = final_of(o.chaindb_tip(sid))
            reopen = final_of(o.chaindb_reopen(sid), with_events=True)
            o.chaindb_close(sid)
            outcomes.append(
                ScenarioOutcome(sc, setup_tip, steps, final, reopen, steps_sha256(sc, blocks))
            )
        iid = o.image_id
        target = o.version().get("target")
    restart = Counter("same_tip" if x.reopen.tip == x.final.tip else "other_tip" for x in outcomes)
    extra = {
        "target": target,
        "k": k,
        "blocks": len(order),
        "control": {"restart_tip": dict(sorted(restart.items()))},
    }
    return outcomes, extra, iid


def scenario_codec(chain: ResignChain) -> Codec:
    """The :class:`Codec` of the frozen scenarios (blocks by their index in :func:`scenario_blocks`)."""
    order, blocks = scenario_blocks(chain)
    return Codec(order, blocks)


# ---------------------------------------------------------------------------
# Adopting and freezing
# ---------------------------------------------------------------------------


def chain_files(chain_dir: Path = CHAIN) -> list[str]:
    """Every data file of the adopted chain, relative to it.

    The record itself and ``README.md`` files (they describe the data; the
    evidence gate reads them the same way) are left out.
    """
    return sorted(
        str(p.relative_to(chain_dir))
        for p in chain_dir.rglob("*")
        if p.is_file() and p.name not in ("chain.meta.json", "README.md")
    )


def adopt(src: Path, dst: Path = CHAIN) -> None:
    """Copy ``block_chain.py --keep-keys``'s output into ``dst`` and write its record.

    The keys folder's ``README.md`` (why these throwaway keys are committed) is
    kept across a re-adoption.
    """
    keys_readme = dst / "keys" / "README.md"
    readme = keys_readme.read_text() if keys_readme.is_file() else None
    shutil.rmtree(dst, ignore_errors=True)
    (dst / "env").mkdir(parents=True)
    for name in GENESIS:
        shutil.copy2(src / "env" / name, dst / "env" / name)
    for pool in sorted((src / "keys").iterdir()):
        (dst / "keys" / pool.name).mkdir(parents=True)
        for name in KEY_FILES:
            shutil.copy2(pool / name, dst / "keys" / pool.name / name)
            (dst / "keys" / pool.name / name).chmod(0o644)
    if readme is not None:
        keys_readme.write_text(readme)
    shutil.copytree(src / "immutable", dst / "immutable")
    shutil.copytree(src / "snapshot", dst / "snapshot")
    shutil.copy2(src / "chain.json", dst / "chain.json")
    record = {
        "what": (
            "a db-synthesizer Conway chain of the devnet's conway profile, its db-analyser "
            "snapshots, its genesis and configuration files, and its three pools' keys "
            "(throwaway test keys cardano-cli wrote for cardano-testnet create-env; no "
            "network runs this chain)"
        ),
        "generator": "infra/devnet/scripts/block_chain.py --keep-keys",
        "written_by": "vibe.tools.oracle.resign_vectors.adopt",
        "image_id": DEVNET_INIT_IMAGE_ID,
        "covers": chain_files(dst),
    }
    (dst / "chain.meta.json").write_text(json.dumps(record, indent=2) + "\n")


def scenario_counts(outcomes: Sequence[ScenarioOutcome]) -> dict[str, int]:
    """Scenarios per kind and mutation."""
    return dict(sorted(Counter("/".join(o.scenario.sid.split("/")[:2]) for o in outcomes).items()))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=Path, help="adopt block_chain.py --keep-keys's output and freeze")
    g.add_argument("--freeze", action="store_true", help="freeze from the adopted chain")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--part", choices=("all", "blocks", "chainsel"), default="all")
    args = p.parse_args(argv)
    if args.run:
        adopt(args.run)
    status = 0
    if args.part in ("all", "blocks"):
        status |= _blocks(args.check)
    if args.part in ("all", "chainsel"):
        status |= _chainsel(args.check)
    return status


def _blocks(check: bool) -> int:
    cases, extra, iid = compute_blocks()
    text = render(cases)
    if check:
        meta = json.loads(META.read_text())
        print(f"{len(cases)} cases; image {iid} (frozen with {meta['oracle']['image_id']})")
        bad = [n for n, ok in (
            (VERDICTS.name, VERDICTS.read_text() == text),
            ("control", extra["control"] == meta["control"]),
        ) if not ok]  # fmt: skip
        if bad:
            print("differ:", *bad)
            return 1
        print("every verdict and the control agree")
        return 0
    iid = require_freezable(iid)
    VERDICTS.write_text(text)
    meta = {
        "oracle": {"image_id": iid, "target": extra["target"]},
        "chain": CHAIN.name,
        "mutations": {n: {"what": m.what, "aims_at": m.aims_at} for n, m in MUTATIONS.items()},
        "cases": len(cases),
        "counts": counts(cases),
        "verdicts_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "resign_control": extra["resign_control"],
        "epoch_nonces": extra["epoch_nonces"],
        "control": extra["control"],
    }
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(cases)} cases into {VERDICTS.relative_to(REPO)}")
    bad = [
        c for c in extra["control"] if not (c["tip_equal"] and all(c["digests_equal"].values()))
    ]
    if bad:
        print("CONTROL DISAGREES:", json.dumps(bad, indent=2))
        return 1
    return 0


def _chainsel(check: bool) -> int:
    outcomes, extra, iid = compute_scenarios()
    text = render_outcomes(outcomes, scenario_codec(ResignChain(CHAIN)))
    if check:
        meta = json.loads(SCENARIOS_META.read_text())
        print(f"{len(outcomes)} scenarios; image {iid} (frozen with {meta['oracle']['image_id']})")
        if SCENARIOS.read_text() != text or extra["control"] != meta["control"]:
            print("differ: resign-scenarios")
            return 1
        print("every outcome and the control agree")
        return 0
    iid = require_freezable(iid)
    SCENARIOS.write_text(text)
    meta = {
        "oracle": {"image_id": iid, "target": extra["target"]},
        "chain": f"block/{CHAIN.name}",
        "k": extra["k"],
        "blocks": extra["blocks"],
        "scenarios": len(outcomes),
        "steps": sum(len(o.steps) for o in outcomes),
        "counts": scenario_counts(outcomes),
        "scenarios_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "control": extra["control"],
    }
    SCENARIOS_META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(outcomes)} scenarios into {SCENARIOS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
