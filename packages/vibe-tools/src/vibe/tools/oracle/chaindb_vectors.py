"""Haskell chain selection over forked 11.2.4 chains, and its controls (m7.0.11 part b).

The forks are seven ChainDBs that ``db-synthesizer`` forged from one prefix
with different pool sets in the devnet-init image
(infra/devnet/scripts/fork_chains.py). Frozen under
``tests/conformance/vectors/chaindb/``:

* ``devnet-conway-forks/``: ``env/`` (configuration and genesis files, no
  keys), ``forks.json`` (each fork's pools and slots), ``blocks.bin`` and
  ``blocks.json`` (every block once, as the oracle's ``chaindb_blocks``
  exported it from the fork's ChainDB) and ``chains.json`` (each fork's
  block hashes from genesis, and the tip and fragment the oracle's
  ``chaindb_open`` found in db-synthesizer's ChainDB);
* ``scenarios.jsonl``: one line per scenario
  (:class:`vibe.tools.conformance.chainsel_diff.ScenarioOutcome`): its steps
  and Haskell's ChainDB after every step, at the end, and after a restart;
* ``scenarios.meta.json``: the image ID, the counts, the hashes and the
  controls.

Each scenario runs on a fresh ChainDB session (the node's ``openChainDB`` over
an empty directory, initial ledger from the genesis files), one
``chaindb_add_block`` per step, then ``chaindb_tip`` and ``chaindb_reopen``.
**The controls** (Haskell against Haskell): every fork's ``linear``
scenario must end at the tip db-synthesizer's own ChainDB recorded
(``chaindb_open`` of the exported ChainDB directory), with the same chain
fragment; the restart must select the same tip as the incremental chain
selection wherever no tie is involved (the counts of both are recorded);
and the invalid set must be the same before and after the restart wherever
the invalid block lies on a chain the restart considers.

**M7.0.11c: chains and forks of two live nodes** (``--fixture
devnet-live-forks``). ``infra/devnet/scripts/chaindb_capture.sh`` runs two
Haskell 11.2.4 devnet nodes under a transaction load and partitions them three
times; :func:`adopt_capture` takes its output: each node's chain at each split
as the node served it over chain-sync (``rN-n1``, ``rN-n2``: two competing
forks, each with the node's own tip as its recorded tip), and ``final``, the
chain Haskell's ``chaindb_open`` selects over node 1's stopped ChainDB (that
ChainDB is the recorded side, as db-synthesizer's is above). Frozen as
``devnet-live-forks/`` (the same files plus ``forks.json``: the capture's
facts, and per round the split tips and the chain both nodes healed to),
``live-scenarios.jsonl`` and ``live-scenarios.meta.json``. Its scenarios add
``body_swap`` (a block with the body of another block of its fork, both with
transactions). Its controls add, Haskell against Haskell: node 2's stopped
ChainDB selects node 1's tip; every block chain-sync served has the bytes the
ChainDB exports; and per round, the fork both live nodes healed to against the
fork the oracle's ChainDB selects given both (``pair`` in either order).
The ImmutableDB of the same run, with db-analyser snapshots, is
``block_vectors``' ``devnet-live-chain``.

Usage (needs the e6 oracle image or later, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.chaindb_vectors --run DIR   # adopt fork_chains.py's DIR, freeze
    python -m vibe.tools.oracle.chaindb_vectors --freeze    # freeze from the adopted blocks
    python -m vibe.tools.oracle.chaindb_vectors --check     # recompute, compare bytes
    python -m vibe.tools.oracle.chaindb_vectors --capture DIR   # adopt chaindb_capture.sh's DIR
    python -m vibe.tools.oracle.chaindb_vectors --freeze --fixture devnet-live-forks
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.conformance.chainsel_diff import (
    Codec,
    ScenarioOutcome,
    build_scenarios,
    final_of,
    fork_block,
    load_fixture,
    render_outcomes,
    step_of,
    steps_sha256,
)
from vibe.tools.oracle import block_vectors
from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/chaindb"
FORKS = VECTORS / "devnet-conway-forks"
SCENARIOS = VECTORS / "scenarios.jsonl"
META = VECTORS / "scenarios.meta.json"
GENESIS = (
    "configuration.yaml",
    "byron-genesis.json",
    "shelley-genesis.json",
    "alonzo-genesis.json",
    "conway-genesis.json",
)
LIVE = VECTORS / "devnet-live-forks"


@dataclass(frozen=True, slots=True)
class Fixture:
    """One frozen fork fixture and its outcomes."""

    dir: Path
    scenarios: Path
    meta: Path
    body_swaps: bool = False
    live: bool = False


FIXTURES: dict[str, Fixture] = {
    "devnet-conway-forks": Fixture(FORKS, SCENARIOS, META),
    "devnet-live-forks": Fixture(
        LIVE,
        VECTORS / "live-scenarios.jsonl",
        VECTORS / "live-scenarios.meta.json",
        body_swaps=True,
        live=True,
    ),
}
"""m7.0.11 part b's db-synthesizer forks and M7.0.11c's forks of two live nodes."""


def _tip(a: dict[str, Any]) -> list[Any]:
    return [a.get("tip_slot"), a.get("tip_hash"), a.get("tip_block_no")]


def adopt(src: Path, dst: Path = FORKS) -> None:
    """Export every fork of ``src`` through the oracle and write the fixture into ``dst``.

    ``chaindb_open`` with ``from`` is Haskell's initial chain selection over
    the ChainDB db-synthesizer left (its recorded tip); ``chaindb_blocks`` is
    that ChainDB's selected chain from genesis.
    """
    forks = json.loads((src / "forks.json").read_text())
    with tempfile.TemporaryDirectory(prefix="chaindb-adopt-") as tmp:
        stage = Path(tmp) / "forks"
        (stage / "env").mkdir(parents=True)
        for name in GENESIS:
            shutil.copy2(src / "env" / name, stage / "env" / name)
        cfg = str((stage / "env/configuration.yaml").resolve())
        blocks: dict[str, dict[str, Any]] = {}
        chains: dict[str, Any] = {}
        with SubprocessLedgerOracle(mounts=[str(src.resolve()), str(Path(tmp).resolve())]) as o:
            for name in sorted(forks["forks"]):
                opened = o.chaindb_open(cfg, str((src / "db" / name).resolve()))
                sid = int(opened["session"])  # type: ignore[call-overload]
                exported = o.chaindb_blocks(sid)
                o.chaindb_close(sid)
                for b in exported:
                    blocks.setdefault(str(b["hash"]), b)
                chains[name] = {
                    "pools": forks["forks"][name]["pools"],
                    "hashes": [str(b["hash"]) for b in exported],
                    "recorded_tip": _tip(opened),
                    "recorded_chain": [str(h["hash"]) for h in opened["chain"]],  # type: ignore[union-attr]
                    "recorded_invalid": opened["invalid"],
                }
        order = sorted(blocks.values(), key=lambda b: (b["slot"], b["block_no"], b["hash"]))
        data = bytearray()
        index = []
        for b in order:
            raw = bytes.fromhex(str(b["cbor"]))
            index.append(
                {
                    "hash": b["hash"],
                    "slot": b["slot"],
                    "block_no": b["block_no"],
                    "offset": len(data),
                    "size": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
            data += raw
        (stage / "blocks.bin").write_bytes(bytes(data))
        (stage / "blocks.json").write_text(json.dumps(index, indent=1) + "\n")
        (stage / "chains.json").write_text(json.dumps(chains, indent=1, sort_keys=True) + "\n")
        (stage / "forks.json").write_text(json.dumps(forks, indent=2, sort_keys=True) + "\n")
        load_fixture(stage)  # refuses a block whose hash does not match its header
        shutil.rmtree(dst, ignore_errors=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(stage, dst)


def compute(
    fixture: Path = FORKS, body_swaps: bool = False
) -> tuple[list[ScenarioOutcome], dict[str, Any], str | None]:
    """Every scenario's Haskell outcome, from the oracle image."""
    blocks, chains = load_fixture(fixture)
    scenarios = build_scenarios(
        {n: c["hashes"] for n, c in chains.items()}, blocks, body_swaps=body_swaps
    )
    cfg = str((fixture / "env/configuration.yaml").resolve())
    outcomes: list[ScenarioOutcome] = []
    k = None
    with SubprocessLedgerOracle(mounts=[str(fixture.resolve())]) as o:
        for sc in scenarios:
            opened = o.chaindb_open(cfg)
            k = opened["k"]
            sid = int(opened["session"])  # type: ignore[call-overload]

            def give(st: Any) -> dict[str, Any]:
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
    return outcomes, {"target": target, "k": k, "control": control(outcomes, chains)}, iid


def control(outcomes: Sequence[ScenarioOutcome], chains: dict[str, Any]) -> dict[str, Any]:
    """The Haskell-vs-Haskell controls (see the module docstring)."""
    linear = {}
    for o in outcomes:
        if o.scenario.kind == "linear":
            name = o.scenario.sid.split("/", 1)[1]
            c = chains[name]
            linear[name] = {
                "tip_equal": list(o.final.tip) == c["recorded_tip"],
                "chain_equal": list(o.final.chain) == c["recorded_chain"],
            }
    restart: Counter[str] = Counter()
    invalid_kept: Counter[str] = Counter()
    for o in outcomes:
        restart["same_tip" if o.reopen.tip == o.final.tip else "other_tip"] += 1
        if o.final.invalid:
            invalid_kept["same" if o.reopen.invalid == o.final.invalid else "differs"] += 1
    differing = sorted(o.scenario.sid for o in outcomes if o.reopen.tip != o.final.tip)
    return {
        "linear_vs_recorded": dict(sorted(linear.items())),
        "restart_tip": dict(sorted(restart.items())),
        "restart_tip_differs": differing,
        "restart_invalid": dict(sorted(invalid_kept.items())),
    }


def counts(outcomes: Sequence[ScenarioOutcome]) -> dict[str, int]:
    """Scenarios per kind."""
    return dict(sorted(Counter(o.scenario.kind for o in outcomes).items()))


def fixture_hashes(fixture: Path = FORKS) -> dict[str, str]:
    """SHA-256 of each frozen fixture file other than the genesis files."""
    return {
        n: hashlib.sha256((fixture / n).read_bytes()).hexdigest()
        for n in ("blocks.bin", "blocks.json", "chains.json", "forks.json")
    }


def adopt_capture(src: Path, dst: Path = LIVE) -> None:
    """Adopt ``chaindb_capture.sh``'s output: the fork fixture and the block chain (M7.0.11c).

    Chains: each round's split chains as each node served them (``rN-n1``,
    ``rN-n2``; a chain equal to one already taken is left out, and
    ``forks.json`` says so), and ``final``, Haskell's initial chain selection
    over node 1's stopped ChainDB, exported through the oracle
    (``chaindb_blocks``). The ImmutableDB and its db-analyser snapshots go to
    ``block_vectors``' ``devnet-live-chain``, with a ``chain.meta.json``
    naming the producing node build and every file.
    """
    facts = json.loads((src / "facts.json").read_text())
    k = None
    with tempfile.TemporaryDirectory(prefix="chaindb-capture-") as tmp:
        stage = Path(tmp) / "forks"
        (stage / "env").mkdir(parents=True)
        for name in GENESIS:
            shutil.copy2(src / "env" / name, stage / "env" / name)
        cfg = str((stage / "env/configuration.yaml").resolve())
        served: dict[str, bytes] = {
            f.stem: f.read_bytes() for f in sorted((src / "blocks").glob("*.cbor"))
        }
        blocks: dict[str, dict[str, Any]] = {}
        chains: dict[str, Any] = {}
        recorded: dict[str, Any] = {}
        with SubprocessLedgerOracle(mounts=[str(src.resolve()), str(Path(tmp).resolve())]) as o:
            for node in ("node1", "node2"):
                opened = o.chaindb_open(cfg, str((src / "db" / node).resolve()))
                k = opened["k"]
                sid = int(opened["session"])  # type: ignore[call-overload]
                exported = o.chaindb_blocks(sid)
                o.chaindb_close(sid)
                recorded[node] = {
                    "tip": _tip(opened),
                    "chain": [str(h["hash"]) for h in opened["chain"]],  # type: ignore[union-attr]
                    "invalid": opened["invalid"],
                    "hashes": [str(b["hash"]) for b in exported],
                }
                if node == "node1":
                    for b in exported:
                        blocks.setdefault(str(b["hash"]), b)
        assert isinstance(k, int)
        same_bytes = sum(
            1 for h, b in blocks.items() if h in served and served[h].hex() == b["cbor"]
        )
        differ = sorted(
            h for h, b in blocks.items() if h in served and served[h].hex() != b["cbor"]
        )
        r1 = recorded["node1"]
        chains["final"] = {
            "source": "chaindb_open over haskell-node-1's stopped ChainDB",
            "hashes": r1["hashes"],
            "recorded_tip": r1["tip"],
            "recorded_chain": r1["chain"],
            "recorded_invalid": r1["invalid"],
        }
        taken = {tuple(r1["hashes"]): "final"}
        skipped = {}
        rounds = []
        for rd in facts["rounds"]:
            r = int(rd["round"])
            split = json.loads((src / "snaps" / f"r{r}-split.json").read_text())
            healed_file = src / "snaps" / f"r{r}-healed.json"
            healed = json.loads(healed_file.read_text()) if healed_file.exists() else None
            info: dict[str, Any] = {"round": r, "split_tips": {}, "chains": {}}
            for node in ("n1", "n2"):
                hs = split[node]["hashes"]
                name = f"r{r}-{node}"
                info["split_tips"][node] = split[node]["tip"]
                if tuple(hs) in taken:
                    skipped[name] = taken[tuple(hs)]
                    info["chains"][node] = taken[tuple(hs)]
                    continue
                taken[tuple(hs)] = name
                info["chains"][node] = name
                for h in hs:
                    if h not in blocks:
                        raw = served[h]
                        b = fork_block(raw, *_slot_no(raw))
                        blocks[h] = {
                            "hash": h,
                            "slot": b.slot,
                            "block_no": b.block_no,
                            "cbor": raw.hex(),
                        }
                chains[name] = {
                    "source": f"chain-sync from haskell-node-{node[1]} at the round {r} split",
                    "hashes": hs,
                    "recorded_tip": split[node]["tip"],
                    "recorded_chain": hs[-k:],
                    "recorded_invalid": [],
                }
            h1, h2 = split["n1"]["hashes"], split["n2"]["hashes"]
            fp = next((i for i, (a, b) in enumerate(zip(h1, h2, strict=False)) if a != b), None)
            info["forked"] = fp is not None and fp < min(len(h1), len(h2))
            info["fork_after_block_no"] = (fp if fp is not None else min(len(h1), len(h2))) - 1
            if healed is not None:
                hh = healed["n1"]["hashes"]
                info["healed_tip"] = healed["n1"]["tip"]
                info["healed_extends"] = sorted(
                    n for n in ("n1", "n2") if split[n]["hashes"] and split[n]["hashes"][-1] in hh
                )
            else:
                info["healed_tip"] = None
            rounds.append(info)
        order = sorted(blocks.values(), key=lambda b: (b["slot"], b["block_no"], b["hash"]))
        data = bytearray()
        index = []
        for b in order:
            raw = bytes.fromhex(str(b["cbor"]))
            index.append(
                {
                    "hash": b["hash"],
                    "slot": b["slot"],
                    "block_no": b["block_no"],
                    "offset": len(data),
                    "size": len(raw),
                    "sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
            data += raw
        forks = {
            "capture": {
                "script": facts["script"],
                "node_image": facts["node_image"],
                "node_image_id": facts["node_image_id"],
                "node_version": facts["node_version"].strip(),
                "partition_seconds": facts["partition_seconds"],
                "connected_seconds": facts["connected_seconds"],
            },
            "k": k,
            "rounds": rounds,
            "skipped_equal_chains": skipped,
            "node2_db": {
                "tip": recorded["node2"]["tip"],
                "chain": recorded["node2"]["chain"],
                "hashes_equal_node1": recorded["node2"]["hashes"] == r1["hashes"],
            },
            "served_vs_disk": {"same_bytes": same_bytes, "differ": differ},
        }
        (stage / "blocks.bin").write_bytes(bytes(data))
        (stage / "blocks.json").write_text(json.dumps(index, indent=1) + "\n")
        (stage / "chains.json").write_text(json.dumps(chains, indent=1, sort_keys=True) + "\n")
        (stage / "forks.json").write_text(json.dumps(forks, indent=2, sort_keys=True) + "\n")
        load_fixture(stage)
        # The live side's record: the nodes served the chains and wrote the ChainDBs,
        # devnet-init's create-env wrote env/ (the evidence gate, m7.0.15b).
        (stage / "capture.meta.json").write_text(
            json.dumps(
                {
                    "what": "the M7.0.11c two-node capture: each node's chain at each split "
                    "(chain-sync), node 1's stopped ChainDB (exported by the oracle), the "
                    "rounds' facts, and the genesis and configuration files",
                    "generator": facts["script"],
                    "node_image_id": facts["node_image_id"],
                    "node_version": facts["node_version"].strip(),
                    "devnet_init_image_id": facts["devnet_init_build"],
                    "covers": sorted(
                        [f"env/{n}" for n in GENESIS]
                        + ["blocks.bin", "blocks.json", "chains.json", "forks.json"]
                    ),
                },
                indent=2,
            )
            + "\n"
        )
        shutil.rmtree(dst, ignore_errors=True)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(stage, dst)
    chain = block_vectors.CHAINS["devnet-live-chain"].chain
    block_vectors.adopt(src / "chain", chain)
    files = sorted(
        str(f.relative_to(chain))
        for f in chain.rglob("*")
        if f.is_file() and f.name != "chain.meta.json"
    )
    (chain / "chain.meta.json").write_text(
        json.dumps(
            {
                "what": "node 1's ImmutableDB of the M7.0.11c two-node capture, the db-analyser "
                "snapshots along it, and the genesis and configuration files",
                "written_by": "vibe.tools.oracle.chaindb_vectors.adopt_capture; "
                "foreign-body.cbor is a preview block's body (live-chain-verdicts.meta.json)",
                "generator": facts["script"],
                "node_image_id": facts["node_image_id"],
                "node_version": facts["node_version"].strip(),
                "devnet_init_image_id": facts["devnet_init_build"],
                "devnet_init_built_from_node_image": facts["devnet_init_built_from_node_image"],
                "covers": files,
            },
            indent=2,
        )
        + "\n"
    )


def _slot_no(raw: bytes) -> tuple[int, int]:
    """``(slot, block_no)`` from a Shelley-based block's header body."""
    import io

    import cbor2

    _era, block = cbor2.CBORDecoder(io.BytesIO(raw)).decode()
    hb = block[0][0]
    return int(hb[1]), int(hb[0])


def live_control(outcomes: Sequence[ScenarioOutcome], fixture: Path = LIVE) -> dict[str, Any]:
    """The live fixture's own controls (Haskell against Haskell; see the module docstring)."""
    forks = json.loads((fixture / "forks.json").read_text())
    by_id = {o.scenario.sid: o for o in outcomes}
    rounds = []
    for rd in forks["rounds"]:
        a, b = rd["chains"]["n1"], rd["chains"]["n2"]
        entry: dict[str, Any] = {"round": rd["round"], "forked": rd["forked"]}
        if rd["forked"] and a != b:
            ta, tb = rd["split_tips"]["n1"], rd["split_tips"]["n2"]
            oracle = {}
            for x, y in ((a, b), (b, a)):
                o = by_id.get(f"pair/{x}/{y}")
                oracle[f"{x}_then_{y}"] = None if o is None else list(o.final.tip)
            entry["oracle_pair_tips"] = oracle
            entry["split_block_nos"] = [ta[2], tb[2]]
            entry["healed_extends"] = rd.get("healed_extends")
            if ta[2] != tb[2]:
                longer = "n1" if ta[2] > tb[2] else "n2"
                want = rd["split_tips"][longer]
                entry["longer"] = longer
                entry["agree"] = all(t == want for t in oracle.values()) and rd.get(
                    "healed_extends"
                ) == [longer]
        rounds.append(entry)
    # Node 2's stopped ChainDB, opened by the oracle: the same exported blocks as
    # node 1's, and the same selected tip and fragment as ``final`` (node 1's).
    final = json.loads((fixture / "chains.json").read_text())["final"]
    n2 = forks["node2_db"]
    return {
        "node2_db_selects_node1_tip": bool(
            n2["hashes_equal_node1"]
            and n2["tip"] == final["recorded_tip"]
            and n2["chain"] == final["recorded_chain"]
        ),
        "served_bytes_equal_disk": not forks["served_vs_disk"]["differ"],
        "served_blocks_on_disk": forks["served_vs_disk"]["same_bytes"],
        "rounds": rounds,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=Path, help="adopt fork_chains.py's output directory and freeze")
    g.add_argument(
        "--capture", type=Path, help="adopt chaindb_capture.sh's output directory (no freeze)"
    )
    g.add_argument("--freeze", action="store_true", help="freeze from the adopted blocks")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--fixture", choices=sorted(FIXTURES), default="devnet-conway-forks")
    args = p.parse_args(argv)
    if args.capture:
        adopt_capture(args.capture)
        print(f"adopted {args.capture} into {LIVE.relative_to(REPO)} and devnet-live-chain")
        return 0
    fx = FIXTURES["devnet-conway-forks" if args.run else args.fixture]
    if args.run:
        adopt(args.run)
    outcomes, extra, iid = compute(fx.dir, fx.body_swaps)
    if fx.live:
        extra["control"]["live"] = live_control(outcomes, fx.dir)
    blocks, _ = load_fixture(fx.dir)
    text = render_outcomes(outcomes, Codec(list(blocks), blocks))
    if args.check:
        meta = json.loads(fx.meta.read_text())
        print(f"{len(outcomes)} scenarios; image {iid} (frozen with {meta['oracle']['image_id']})")
        bad = []
        if fx.scenarios.read_text() != text:
            bad.append(fx.scenarios.name)
        if extra["control"] != meta["control"]:
            bad.append("control")
        if fixture_hashes(fx.dir) != meta["fixture_sha256"]:
            bad.append("fixture")
        if bad:
            print("differ:", *bad)
            return 1
        print("every outcome and the controls agree")
        return 0
    iid = require_freezable(iid)
    VECTORS.mkdir(parents=True, exist_ok=True)
    fx.scenarios.write_text(text)
    meta = {
        # The pinned image's ID, never a tag (a tag can name any build).
        "oracle": {"image_id": iid, "target": extra["target"]},
        "fixture": fx.dir.name,
        "fixture_sha256": fixture_hashes(fx.dir),
        "k": extra["k"],
        "scenarios": len(outcomes),
        "steps": sum(len(o.steps) for o in outcomes),
        "counts": counts(outcomes),
        "scenarios_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "control": extra["control"],
        # The files this record vouches for, by path (the evidence gate, m7.0.15b);
        # env/ is the generator's devnet-init output, not the oracle's.
        "covers": sorted(f"{fx.dir.name}/{n}" for n in fixture_hashes(fx.dir)),
    }
    if fx.live:
        # The live nodes' side of the fixture (chains.json's recorded split tips).
        forks = json.loads((fx.dir / "forks.json").read_text())
        meta["capture"] = {
            "node_image_id": forks["capture"]["node_image_id"],
            "node_version": forks["capture"]["node_version"],
        }
    fx.meta.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(outcomes)} scenarios into {fx.scenarios.relative_to(REPO)}")
    bad = [n for n, c in extra["control"]["linear_vs_recorded"].items() if not all(c.values())]
    if bad:
        print("CONTROL DISAGREES (linear vs recorded):", bad)
        return 1
    live = extra["control"].get("live")
    if live and not (
        live["node2_db_selects_node1_tip"]
        and live["served_bytes_equal_disk"]
        and all(r.get("agree", True) for r in live["rounds"])
    ):
        print("LIVE CONTROL DISAGREES:", json.dumps(live, indent=2))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
