"""Consume the M7.0.16 Genesis vectors (VNODE-801): Haskell's answers, as frozen.

The vectors (``tests/conformance/vectors/genesis/``, README.md there) are
what cardano-node 11.2.4's Genesis code answers, run by the ``genesis-traces``
image (:mod:`vibe.tools.oracle.genesis_traces`, infra/ledger-oracle/README.md
"Genesis traces"). This module checks every family file against its meta
(file hashes, a pinned image, the vendored sources), that the frozen inputs
are this repository's generators' and that every answer has the documented
form. The Genesis library lanes (GSM, LoP, GDD, CSJ, Genesis block fetch,
config) replay the same files against their code.

Until the image is built and pinned on the devnet host, no vector file
exists and each test skips as pending evidence (``require_frozen``); the
freezing PR replaces those calls with direct reads.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance.divergences import require_frozen
from vibe.tools.oracle import genesis_traces as G

pytestmark = pytest.mark.conformance

REASON = "VNODE-801: M7.0.16 genesis-traces vectors are not frozen yet (image not built)"

STDIN_FAMILIES = [f for f in G.FAMILIES if f.inputs is not None]
DRAWN_FAMILIES = [f for f in G.FAMILIES if f.inputs is None]

#: The keys each family's Haskell answer carries (README.md, "Fields per family").
ANSWER_KEYS: dict[str, set[str]] = {
    "config": {"id"},
    "leaky-bucket-run": {
        "id",
        "config",
        "actions",
        "steps",
        "final",
        "on_empty",
        "model",
        "model_agrees",
    },
    "leaky-bucket-gen": {
        "id",
        "config",
        "actions",
        "steps",
        "final",
        "on_empty",
        "model",
        "model_agrees",
    },
    "gsm-run": {
        "id",
        "initial_model",
        "steps",
        "precondition_failed_at",
        "final_sut_gsm_state",
        "final_model",
        "gsm_died",
        "events",
    },
    "gsm-gen": {
        "id",
        "initial_model",
        "steps",
        "precondition_failed_at",
        "final_sut_gsm_state",
        "final_model",
        "gsm_died",
        "events",
    },
    "gdd-run": {"id", "loe_fragment", "suffixes", "disconnect", "density_bounds"},
    "gdd-static": {
        "id",
        "k",
        "genesis_window",
        "cur_chain",
        "candidates",
        "loe_fragment",
        "suffixes",
        "disconnect",
        "density_bounds",
        "property_holds",
    },
    "outbound-state": {
        "id",
        "association_mode",
        "outbound_state",
        "trustable_local_roots",
        "local_roots_kept",
    },
    "fetch-genesis": {"id", "decisions", "peers_order_written", "demoted_dynamos", "trace"},
}


def _read(path: Path) -> bytes:
    require_frozen(path, REASON)
    return path.read_bytes()  # pragma: no cover - reached once the vectors are frozen


def _meta(path: Path) -> dict[str, Any]:
    return json.loads(_read(path))


def _check_meta(meta: dict[str, Any], files: dict[str, bytes]) -> None:
    assert G.is_pinned(meta["exporter"]["image_id"]), meta["exporter"]["image_id"]
    assert meta["haskell"]["sources"] == G.haskell_sources()
    assert meta["haskell"]["cardano_node_sources"] == G.CARDANO_NODE_SOURCES
    assert meta["files"] == {n: hashlib.sha256(d).hexdigest() for n, d in sorted(files.items())}


@pytest.mark.parametrize("fam", STDIN_FAMILIES, ids=lambda f: f.name)
def test_stdin_family_inputs_are_ours_and_answers_documented(fam: G.Family) -> None:
    data = _read(fam.path)
    _check_meta(_meta(fam.meta_path), {fam.path.name: data})
    rows = G.load(data)
    assert fam.inputs is not None
    assert [r["case"] for r in rows] == fam.inputs()
    for r in rows:
        assert r["haskell"]["id"] == r["case"]["id"]
        if fam.name == "config" and "error" in r["haskell"]:
            continue
        missing = ANSWER_KEYS[fam.name] - set(r["haskell"])
        assert not missing, (fam.name, r["case"]["id"], missing)
        if fam.name == "gsm-run":
            # gsm_cases() are written to satisfy the GSM test's preconditions
            # (GSM.hs:613-643); a run the exporter cut short is a bad input.
            assert r["haskell"]["precondition_failed_at"] is None, r["case"]["id"]


@pytest.mark.parametrize("fam", DRAWN_FAMILIES, ids=lambda f: f.name)
def test_drawn_family_records_are_documented(fam: G.Family) -> None:
    data = _read(fam.path)
    _check_meta(_meta(fam.meta_path), {fam.path.name: data})
    rows = G.load(data)
    count = int(fam.command[-2])
    assert [r["id"] for r in rows] == list(range(count))
    for r in rows:
        missing = ANSWER_KEYS[fam.name] - set(r)
        assert not missing, (fam.name, r["id"], missing)


def test_peer_sim_records_cover_every_key() -> None:
    keys_data = _read(G.PEER_SIM.keys_path)
    keys = G.load(keys_data)
    files = {G.PEER_SIM.keys_path.name: keys_data}
    for k in keys:
        files[G.PEER_SIM.key_path(k["key"]).name] = G.PEER_SIM.key_path(k["key"]).read_bytes()
    _check_meta(_meta(G.PEER_SIM.meta_path), files)
    tags = {
        "EmptyBucket",
        "DensityTooLow",
        "CandidateTooSparse",
        "ExceededTimeLimit",
        "AsyncCancelled",
    }
    for k in keys:
        rows = G.load(files[G.PEER_SIM.key_path(k["key"]).name])
        assert [r["case"] for r in rows] == list(range(G.PEER_SIM.count))
        for r in rows:
            assert r["seed"] == G.PEER_SIM.seed_for(k["key"]) + r["case"]
            if r["discarded"]:
                # The scenario's generator discarded the draw (QuickCheck's
                # discard): there is no run to record.
                assert set(r) == {"key", "name", "case", "seed", "size", "discarded"}, r
                continue
            for pr in r["peer_results"]:
                if pr["exception"] is not None:
                    assert pr["exception"]["constructor"] in tags | {"unexpected"}
            # Haskell's own verdict: the upstream property holds on every frozen
            # case, or discards it (==>), which QuickCheck does not count as a failure.
            assert r["verdict"] in ("holds", "discarded"), (k["name"], r["case"], r["verdict"])
            assert r["property_holds"] == (r["verdict"] == "holds")
