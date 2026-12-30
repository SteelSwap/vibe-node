"""Consume the M7.0.16 Genesis vectors (VNODE-801): Haskell's answers, as frozen.

The vectors (``tests/conformance/vectors/genesis/``, README.md there) are
what cardano-node 11.2.4's Genesis code answers, run by the ``genesis-traces``
image (:mod:`vibe.tools.oracle.genesis_traces`, infra/ledger-oracle/README.md
"Genesis traces"). This module checks every family file against its meta
(file hashes, a pinned image, the vendored sources), that the frozen inputs
are this repository's generators' and that every answer has the documented
form. The Genesis library lanes (GSM, LoP, GDD, CSJ, Genesis block fetch,
config) replay the same files against their code.

The files are frozen from the pinned image (``genesis_traces.PINNED_IMAGES``)
and read directly: a missing file fails, it does not skip. The one exception
is a family whose frozen file comes with an image not built yet
(:data:`PENDING`): its checks are ``pending_evidence`` on its meta path, so
they fail once the file lands with the mark still there. A rebuilt image
re-freezes the earlier families with their first freeze's bytes
(:func:`test_earlier_families_keep_their_first_freeze_data`).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle import genesis_traces as G

pytestmark = pytest.mark.conformance

#: Families frozen with an image not built yet: family name -> why.
PENDING: dict[str, str] = {
    G.CSJ_GOVERNOR.name: (
        "M7.0.16c (VNODE-807): the csj-governor family (T1(e)) comes with the "
        "genesis-traces image rebuild; the frozen file is not committed yet"
    ),
}


def _params(fams: list[G.Family]) -> list[Any]:
    return [
        pytest.param(
            f,
            id=f.name,
            marks=[
                pytest.mark.pending_evidence(
                    path=str(f.meta_path.relative_to(G.REPO)), reason=PENDING[f.name]
                )
            ]
            if f.name in PENDING
            else [],
        )
        for f in fams
    ]


STDIN_FAMILIES = _params([f for f in G.FAMILIES if f.inputs is not None])
DRAWN_FAMILIES = _params([f for f in G.FAMILIES if f.inputs is None])

#: The exact keys each family's Haskell answer (stdin families) or record
#: (drawn families) carries (README.md, "Fields per family"): a key the
#: exporter writes that is not listed here fails, so no field goes unread.
ANSWER_KEYS: dict[str, set[str]] = {
    "config": {"id", "consensus_mode", "flags", "genesis_config"},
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
        "upstream_peer_bound",
        "initial_judgement",
        "haa_satisfied",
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
        "upstream_peer_bound",
        "initial_judgement",
        "haa_satisfied",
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
    # Every step is compared by its replay, tests/conformance/network/test_csj_governor_vectors.py.
    "csj-governor": {"id", "steps"},
}
#: ``config``'s answer when the parser rejects the file.
CONFIG_ERROR_KEYS = {"id", "error"}
#: The inputs the GSM exporter echoes in its answer (Gsm.hs writes
#: ``haa_satisfied`` in ``allPeerSets`` order, so it is compared as sets).
GSM_ECHOED = ("upstream_peer_bound", "initial_judgement", "haa_satisfied")


def _meta(path: Path) -> dict[str, Any]:
    return json.loads(path.read_bytes())


def _check_meta(
    meta: dict[str, Any],
    files: dict[str, bytes],
    command: list[str],
    function: str,
    rule: str,
    replay: str = G.GENESIS_REPLAY,
) -> None:
    assert G.is_pinned(meta["exporter"]["image_id"]), meta["exporter"]["image_id"]
    assert meta["exporter"]["command"] == command
    assert meta["haskell"]["function"] == function
    assert meta["generation"]["rule"] == rule
    assert meta["haskell"]["sources"] == G.haskell_sources()
    assert meta["haskell"]["cardano_node_sources"] == G.CARDANO_NODE_SOURCES
    assert meta["files"] == {n: hashlib.sha256(d).hexdigest() for n, d in sorted(files.items())}
    assert meta["replay"] == replay


@pytest.mark.parametrize("fam", STDIN_FAMILIES)
def test_stdin_family_inputs_are_ours_and_answers_documented(fam: G.Family) -> None:
    data = fam.path.read_bytes()
    _check_meta(
        _meta(fam.meta_path),
        {fam.path.name: data},
        list(fam.command),
        fam.function,
        fam.rule,
        fam.replay,
    )
    rows = G.load(data)
    assert fam.inputs is not None
    assert [r["case"] for r in rows] == fam.inputs()
    for r in rows:
        assert set(r) == {"case", "haskell"}, r.keys()
        assert r["haskell"]["id"] == r["case"]["id"]
        if fam.name == "config" and "error" in r["haskell"]:
            assert set(r["haskell"]) == CONFIG_ERROR_KEYS, (r["case"]["id"], r["haskell"].keys())
            continue
        assert set(r["haskell"]) == ANSWER_KEYS[fam.name], (
            fam.name,
            r["case"]["id"],
            r["haskell"].keys(),
        )
        if fam.name == "gsm-run":
            for key in GSM_ECHOED[:2]:
                assert r["haskell"][key] == r["case"][key], (r["case"]["id"], key)
            assert sorted(map(sorted, r["haskell"]["haa_satisfied"])) == sorted(
                map(sorted, r["case"]["haa_satisfied"])
            ), r["case"]["id"]
            assert [s["action"] for s in r["haskell"]["steps"]] == r["case"]["actions"], r["case"][
                "id"
            ]
            # gsm_cases() are written to satisfy the GSM test's preconditions
            # (GSM.hs:613-643); a run the exporter cut short is a bad input.
            assert r["haskell"]["precondition_failed_at"] is None, r["case"]["id"]


@pytest.mark.parametrize("fam", DRAWN_FAMILIES)
def test_drawn_family_records_are_documented(fam: G.Family) -> None:
    data = fam.path.read_bytes()
    _check_meta(
        _meta(fam.meta_path),
        {fam.path.name: data},
        list(fam.command),
        fam.function,
        fam.rule,
        fam.replay,
    )
    rows = G.load(data)
    count = int(fam.command[-2])
    assert [r["id"] for r in rows] == list(range(count))
    for r in rows:
        assert set(r) == ANSWER_KEYS[fam.name], (fam.name, r["id"], r.keys())


def test_earlier_families_keep_their_first_freeze_data() -> None:
    """A rebuilt image re-freezes the earlier families byte for byte: only metas change.

    ``genesis_traces.FIRST_FREEZE_FILES`` holds every data file's SHA-256 under
    the first frozen image; the writer refuses a family whose data differs, and
    a meta from a later image names the first one as ``data_unchanged_since``.
    """
    metas = {f.name: f.meta_path for f in G.FAMILIES} | {"peer-sim": G.PEER_SIM.meta_path}
    assert set(G.FIRST_FREEZE_FILES) == set(metas) - set(PENDING)
    for name, files in G.FIRST_FREEZE_FILES.items():
        for n, sha in files.items():
            assert hashlib.sha256((G.OUT_DIR / n).read_bytes()).hexdigest() == sha, (name, n)
        meta = _meta(metas[name])
        assert meta["files"] == files, name
        first = meta.get("data_unchanged_since", meta["exporter"]["image_id"])
        assert first == G.FIRST_FREEZE_IMAGE, name


#: The ``events`` a peer-sim record can hold. Only the node's connection
#: threads trace into the ``StateView``'s ``svTrace`` (PeerSimulator/Run.hs at
#: the pin, :530-536); the GDD watcher, the BlockFetch logic (``lrTracer``,
#: :484-505) and the scheduler (``tracer0``, :646-669) do not, so their
#: ``GDDDisconnected``, ``RotatedDynamo`` and ``NewTick`` summaries never
#: appear in the frozen records.
EVENTS = {"Csj", "ChainSyncClientTermination", "BlockFetchClientTermination"}
#: The keys of each event kind (the exporter's ``summary``, PeerSim.hs).
EVENT_KEYS = {
    "Csj": {"event", "peer", "csj"},
    "ChainSyncClientTermination": {"event", "peer", "reason"},
    "BlockFetchClientTermination": {"event", "peer", "reason"},
}
#: The termination reasons, Haskell's constructors (the exporter's ``csTermJ``
#: and ``bfTermJ``).
TERMINATION_REASONS = {
    "ChainSyncClientTermination": {
        "TraceExceededSizeLimitCS",
        "TraceExceededTimeLimitCS",
        "TraceTerminatedByGDDGovernor",
        "TraceTerminatedByLoP",
    },
    "BlockFetchClientTermination": {"TraceExceededSizeLimitBF", "TraceExceededTimeLimitBF"},
}
#: Every key of a peer-sim record that was run (README.md, "peer-sim").
RECORD_KEYS = {
    "key",
    "name",
    "case",
    "seed",
    "size",
    "discarded",
    "genesis_test",
    "selected_chain",
    "tip_block",
    "peer_results",
    "only_expected_exceptions",
    "verdict",
    "property_holds",
    "events",
    "trace_sha256",
}


def test_peer_sim_records_cover_every_key() -> None:
    keys_data = G.PEER_SIM.keys_path.read_bytes()
    keys = G.load(keys_data)
    files = {G.PEER_SIM.keys_path.name: keys_data}
    for k in keys:
        files[G.PEER_SIM.key_path(k["key"]).name] = G.PEER_SIM.key_path(k["key"]).read_bytes()
    _check_meta(
        _meta(G.PEER_SIM.meta_path),
        files,
        G.PEER_SIM.command,
        G.PEER_SIM.function,
        G.PEER_SIM.rule,
    )
    tags = {
        "EmptyBucket",
        "DensityTooLow",
        "CandidateTooSparse",
        "ExceededTimeLimit",
        "AsyncCancelled",
    }
    assert [k["key"] for k in keys] == list(range(len(keys)))
    assert all(set(k) == {"key", "name", "test_count", "max_size"} for k in keys), keys
    n = G.PEER_SIM.count
    for k in keys:
        rows = G.load(files[G.PEER_SIM.key_path(k["key"]).name])
        assert [r["case"] for r in rows] == list(range(n))
        for r in rows:
            assert (r["key"], r["name"]) == (k["key"], k["name"]), r["case"]
            assert r["seed"] == G.PEER_SIM.seed_for(k["key"]) + r["case"]
            # The generation rule (peer-sim.meta.json): size (i * max_size) // (count - 1).
            assert r["size"] == (r["case"] * k["max_size"]) // (n - 1), (k["name"], r["case"])
            if r["discarded"]:
                # The scenario's generator discarded the draw (QuickCheck's
                # discard): there is no run to record.
                assert set(r) == {"key", "name", "case", "seed", "size", "discarded"}, r
                continue
            assert set(r) == RECORD_KEYS, (k["name"], r["case"], r.keys())
            assert re.fullmatch(r"[0-9a-f]{64}", r["trace_sha256"]), r["trace_sha256"]
            for pr in r["peer_results"]:
                assert set(pr) == {"peer", "exception"}, pr
                assert pr["exception"] is None or set(pr["exception"]) == {
                    "constructor",
                    "show",
                }, pr
            ctors = [
                pr["exception"]["constructor"]
                for pr in r["peer_results"]
                if pr["exception"] is not None
            ]
            assert set(ctors) <= tags | {"unexpected"}, ctors
            # hasOnlyExpectedExceptions (Setup.hs:282-300), as the exporter writes it.
            assert r["only_expected_exceptions"] == ("unexpected" not in ctors)
            for e in r["events"]:
                assert e["event"] in EVENTS, e
                assert set(e) == EVENT_KEYS[e["event"]], e
                if e["event"] in TERMINATION_REASONS:
                    assert e["reason"] in TERMINATION_REASONS[e["event"]], e
            # Haskell's own verdict: the upstream property holds on every frozen
            # case, or discards it (==>), which QuickCheck does not count as a failure.
            assert r["verdict"] in ("holds", "discarded"), (k["name"], r["case"], r["verdict"])
            assert r["property_holds"] == (r["verdict"] == "holds")
