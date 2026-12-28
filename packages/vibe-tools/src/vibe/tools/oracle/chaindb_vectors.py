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

Usage (needs the e6 oracle image or later, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.chaindb_vectors --run DIR   # adopt fork_chains.py's DIR, freeze
    python -m vibe.tools.oracle.chaindb_vectors --freeze    # freeze from the adopted blocks
    python -m vibe.tools.oracle.chaindb_vectors --check     # recompute, compare bytes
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
from pathlib import Path
from typing import Any

from vibe.tools.conformance.chainsel_diff import (
    Codec,
    ScenarioOutcome,
    build_scenarios,
    final_of,
    load_fixture,
    render_outcomes,
    step_of,
    steps_sha256,
)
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


def compute(fixture: Path = FORKS) -> tuple[list[ScenarioOutcome], dict[str, Any], str | None]:
    """Every scenario's Haskell outcome, from the oracle image."""
    blocks, chains = load_fixture(fixture)
    scenarios = build_scenarios({n: c["hashes"] for n, c in chains.items()}, blocks)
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


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", type=Path, help="adopt fork_chains.py's output directory and freeze")
    g.add_argument("--freeze", action="store_true", help="freeze from the adopted blocks")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    args = p.parse_args(argv)
    if args.run:
        adopt(args.run)
    outcomes, extra, iid = compute()
    blocks, _ = load_fixture(FORKS)
    text = render_outcomes(outcomes, Codec(list(blocks), blocks))
    if args.check:
        meta = json.loads(META.read_text())
        print(f"{len(outcomes)} scenarios; image {iid} (frozen with {meta['oracle']['image_id']})")
        bad = []
        if SCENARIOS.read_text() != text:
            bad.append("scenarios.jsonl")
        if extra["control"] != meta["control"]:
            bad.append("control")
        if fixture_hashes() != meta["fixture_sha256"]:
            bad.append("fixture")
        if bad:
            print("differ:", *bad)
            return 1
        print("every outcome and the controls agree")
        return 0
    iid = require_freezable(iid)
    VECTORS.mkdir(parents=True, exist_ok=True)
    SCENARIOS.write_text(text)
    meta = {
        # The pinned image's ID, never a tag (a tag can name any build).
        "oracle": {"image_id": iid, "target": extra["target"]},
        "fixture": FORKS.name,
        "fixture_sha256": fixture_hashes(),
        "k": extra["k"],
        "scenarios": len(outcomes),
        "steps": sum(len(o.steps) for o in outcomes),
        "counts": counts(outcomes),
        "scenarios_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "control": extra["control"],
        # The files this record vouches for, by path (the evidence gate, m7.0.15b);
        # env/ is fork_chains.py's devnet-init output, not the oracle's.
        "covers": sorted(f"{FORKS.name}/{n}" for n in fixture_hashes()),
    }
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(outcomes)} scenarios into {VECTORS.relative_to(REPO)}")
    bad = [n for n, c in extra["control"]["linear_vs_recorded"].items() if not all(c.values())]
    if bad:
        print("CONTROL DISAGREES (linear vs recorded):", bad)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
