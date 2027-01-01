"""The genesis-traces exporter's inputs and provenance, offline (M7.0.16, VNODE-801).

No image runs here. These tests check what the image will compile and what
the vectors will record against ``vendor/`` at the 11.2.4 pins (ouroboros-
consensus 88ae3dbc, ouroboros-network f4bf3dd0, cardano-node 20629111):

* the source manifests the Dockerfile checks on the release tarballs equal
  the vendored sources, and the module list the cabal file compiles is the
  consensus-diffusion-test stanza's (ouroboros-consensus.cabal:1426-1475)
  plus the leaky bucket's tests (:886);
* ``vendor_upstream.sh`` makes exactly the five export-list edits it
  documents (upstream-edited.sha256);
* the ``FromJSON GenesisConfigFlags`` instance in GenesisTraces/Config.hs is
  cardano-node's (Orphans.hs:49-59) verbatim;
* the Python input generators are deterministic and their inputs satisfy the
  preconditions of the Haskell code they feed (TestBlock hash paths,
  PeersOrder's invariant at ClientState.hs:795-804, the GSM test's actions,
  the csj-governor scripts' TestBlock trees and peers);
* a rebuilt image re-freezes the earlier families only with their first
  freeze's data (``FIRST_FREEZE_FILES``).
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.tools.oracle import genesis_traces as G
from vibe.tools.oracle.csj_governor_cases import block_hash, csj_governor_cases

pytestmark = pytest.mark.unit

VENDOR = G.REPO / "vendor"
CONSENSUS_CABAL = VENDOR / "ouroboros-consensus/ouroboros-consensus.cabal"
EXPORTER_CABAL = G.EXPORTER_DIR / "genesis-traces.cabal"
APP = G.EXPORTER_DIR / "app"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stanza_modules(cabal: str, stanza: str) -> list[str]:
    """The other-modules of one stanza of a cabal file, in order."""
    lines = cabal.splitlines()
    start = lines.index(stanza)
    out: list[str] = []
    in_mods = False
    for line in lines[start + 1 :]:
        if line and not line.startswith(" "):
            break
        s = line.strip()
        if s.startswith("other-modules:"):
            in_mods = True
            rest = s.removeprefix("other-modules:").strip()
            if rest:
                out.append(rest)
            continue
        if in_mods:
            if not s or s.startswith("--"):
                if not s:
                    break
                continue
            if ":" in s:
                break
            out.append(s)
    return out


def test_manifests_match_the_vendored_sources() -> None:
    """Every manifest line is the SHA-256 of the same file under vendor/ at the pin."""
    sources = G.haskell_sources()
    assert len(sources) == 71
    for rel, sha in sources.items():
        assert _sha(VENDOR / rel) == sha, rel


def test_cardano_node_sources_match_the_vendored_node() -> None:
    for rel, sha in G.CARDANO_NODE_SOURCES.items():
        assert _sha(VENDOR / "cardano-node" / rel) == sha, rel


def test_the_copied_modules_are_the_two_upstream_test_stanzas() -> None:
    """upstream-copy.sha256 holds consensus-diffusion-test's 50 modules and the leaky bucket's tests."""
    cabal = CONSENSUS_CABAL.read_text()
    diffusion = _stanza_modules(cabal, "test-suite consensus-diffusion-test")
    assert len(diffusion) == 50
    assert "Test.Ouroboros.Consensus.Util.LeakyBucket.Tests" in _stanza_modules(
        cabal, "test-suite consensus-infra-test"
    )
    want = {
        f"ouroboros-consensus-5.5.0.0/ouroboros-consensus-diffusion/test/consensus-test/"
        f"{m.replace('.', '/')}.hs"
        for m in diffusion
    } | {
        "ouroboros-consensus-5.5.0.0/ouroboros-consensus/test/infra-test/"
        "Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs"
    }
    copied = set(G._manifest("upstream-copy.sha256"))
    assert copied == want


def test_the_exporter_compiles_every_copied_module_and_its_own() -> None:
    """genesis-traces.cabal's other-modules: the app modules, then the copied ones."""
    mods = _stanza_modules(EXPORTER_CABAL.read_text(), "executable genesis-traces")
    own = sorted("GenesisTraces." + p.stem for p in (APP / "GenesisTraces").glob("*.hs"))
    assert [m for m in mods if m.startswith("GenesisTraces.")] == own
    upstream = {m for m in mods if not m.startswith("GenesisTraces.")}
    cabal = CONSENSUS_CABAL.read_text()
    assert upstream == set(_stanza_modules(cabal, "test-suite consensus-diffusion-test")) | {
        "Test.Ouroboros.Consensus.Util.LeakyBucket.Tests"
    }


@pytest.mark.skipif(shutil.which("perl") is None, reason="vendor_upstream.sh needs perl")
def test_vendor_upstream_makes_only_the_documented_edits(tmp_path: Path) -> None:
    """The script's output on vendor/ hashes to upstream-edited.sha256 (five export-list edits)."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "ouroboros-consensus-5.5.0.0").symlink_to(VENDOR / "ouroboros-consensus")
    (src / "ouroboros-network-2.1.1.0").symlink_to(VENDOR / "ouroboros-network/ouroboros-network")
    (src / "cardano-diffusion-1.4.1.0").symlink_to(VENDOR / "ouroboros-network/cardano-diffusion")
    dest = tmp_path / "upstream"
    proc = subprocess.run(
        ["bash", str(G.EXPORTER_DIR / "vendor_upstream.sh"), str(src), str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "51 modules copied and checked" in proc.stdout
    gsm = (dest / "consensus-test/Test/Consensus/GSM.hs").read_text().splitlines()
    assert gsm[26] == "module Test.Consensus.GSM where"  # GSM.hs:27
    setup = (dest / "consensus-test/Test/Consensus/Genesis/Setup.hs").read_text()
    assert "  , runConformanceTest\n  , runGenesisTest\n" in setup
    suite = (dest / "consensus-test/Test/Consensus/Genesis/TestSuite.hs").read_text()
    assert "  , toTestTree\n  , TestSuiteData (..)\n  ) where" in suite


def test_config_instance_is_cardano_node_s_own() -> None:
    """GenesisTraces/Config.hs carries Orphans.hs:49-59 line for line."""
    orphans = (VENDOR / "cardano-node/cardano-node/src/Cardano/Node/Orphans.hs").read_text()
    upstream = orphans.splitlines()[48:59]
    assert upstream[0] == "instance FromJSON GenesisConfigFlags where"
    config = (APP / "GenesisTraces/Config.hs").read_text().splitlines()
    i = config.index("instance A.FromJSON GenesisConfigFlags where")
    copy = config[i : i + 11]
    # The copy qualifies aeson's names (A.); nothing else differs.
    assert [
        line.replace("A.FromJSON", "FromJSON").replace("A.withObject", "withObject")
        for line in copy
    ] == upstream


_T = "ouroboros-consensus/ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus"
_LB = "ouroboros-consensus/ouroboros-consensus/test/infra-test/Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs"
_SRC = "ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus"
_DIFF = "ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus"
_POM = "cardano-node/cardano-node/src/Cardano/Node/Configuration/POM.hs"
_CSJ = f"{_SRC}/MiniProtocol/ChainSync/Client"

#: The line numbers the exporter's docstrings rely on, with what is there at the pin.
ANCHORS: list[tuple[str, int, str]] = [
    (f"{_T}/GSM.hs", 160, "setupGsm ::"),
    (f"{_T}/GSM.hs", 189, "prop_sequential_iosim1 ::"),
    (f"{_T}/GSM.hs", 289, "initModel ::"),
    (f"{_T}/GSM.hs", 445, "instance IOLike m => QD.RunModel Model (RunMonad m) where"),
    (f"{_T}/GSM.hs", 528, "takeActionInBoth ::"),
    (f"{_T}/GSM.hs", 613, "precondition ::"),
    (f"{_T}/GSM.hs", 645, "generator ::"),
    (f"{_T}/GSM.hs", 745, "transition ::"),
    (f"{_T}/Genesis/Setup.hs", 157, "runGenesisTest ::"),
    (f"{_T}/Genesis/Setup.hs", 219, "runConformanceTest ::"),
    (
        f"{_T}/Genesis/Setup.hs",
        270,
        "ctProperty genesisTest stateView .&&. hasOnlyExpectedExceptions",
    ),
    (
        f"{_T}/Genesis/Setup.hs",
        282,
        "hasOnlyExpectedExceptions StateView{svPeerSimulatorResults} =",
    ),
    (f"{_T}/Genesis/Tests.hs", 48, "testSuite ::"),
    (f"{_T}/Genesis/Tests/DensityDisconnect.hs", 178, "staticCandidates ::"),
    (f"{_T}/Genesis/Tests/DensityDisconnect.hs", 218, "attachTimeUsingTestConfig ::"),
    (f"{_T}/Genesis/Tests/DensityDisconnect.hs", 225, "prop_densityDisconnectStatic :: Property"),
    (f"{_T}/Genesis/Tests/DensityDisconnect.hs", 234, "mkState ::"),
    (f"{_T}/Genesis/Tests/DensityDisconnect.hs", 241, "gen = do"),
    (f"{_T}/Genesis/Tests/LoE/CaughtUp.hs", 215, "mkTestChainSyncClientHandle ::"),
    (f"{_T}/PeerSimulator/Run.hs", 530, "StateViewTracers{svtTraceTracer} = lnStateViewTracers"),
    (f"{_CSJ}/Jumping.hs", 287, "mkJumping ::"),
    (f"{_CSJ}/Jumping.hs", 341, "makeContext ::"),
    (f"{_CSJ}/Jumping.hs", 424, "nextInstruction ::"),
    (f"{_CSJ}/Jumping.hs", 495, 'error "onRollForward: Dynamo without jump info"'),
    (f"{_CSJ}/Jumping.hs", 638, 'error "processJumpResult: Jumpers in state FoundIntersection'),
    (
        f"{_CSJ}/Jumping.hs",
        657,
        "processJumpResult (rejected): Jumpers in state FoundIntersection",
    ),
    (f"{_CSJ}/Jumping.hs", 737, "updateJumpInfo ::"),
    (f"{_CSJ}/Jumping.hs", 842, "registerClient ::"),
    (f"{_CSJ}/Jumping.hs", 886, "unregisterClient ::"),
    (f"{_CSJ}/Jumping.hs", 908, "rotateDynamo ::"),
    (f"{_CSJ}/Jumping.hs", 934, 'error "rotateDynamo: no engaged peer found"'),
    (f"{_CSJ}/Jumping.hs", 1078, "data TraceEventDbf peer"),
    (f"{_CSJ}/State.hs", 144, "newChainSyncClientHandleCollection ::"),
    (f"{_CSJ}/State.hs", 276, "Eq (JumpInfo blk) where"),
    (f"{_CSJ}.hs", 404, "mkChainSyncClientHandleState ="),
    (f"{_CSJ}.hs", 441, "acquireContext lopBucket cschState (CSJEnabledConfig jumpSize) = do"),
    (f"{_CSJ}.hs", 459, "releaseContext (peerContext, _mbEv) = do"),
    (f"{_CSJ}.hs", 1154, "updateJumpInfoSTM jumping kis"),
    (f"{_CSJ}.hs", 1270, "instruction <- Jumping.jgNextInstruction jumping"),
    (
        "ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/TestBlock.hs",
        232,
        "testHashFromList ::",
    ),
    (f"{_T}/Genesis/TestSuite/SmallKey.hs", 48, "getAllKeys ::"),
    (_LB, 131, "mkConfig ::"),
    (_LB, 383, "applyActions ::"),
    (_LB, 394, "modelActions ::"),
    (_LB, 424, "prop_random :: Property"),
    (_LB, 448, "result == modelResult"),
    (f"{_SRC}/Util/LeakyBucket.hs", 197, "evalAgainstBucket ::"),
    (f"{_SRC}/Genesis/Governor.hs", 294, "sharedCandidatePrefix ::"),
    (f"{_SRC}/Genesis/Governor.hs", 377, "densityDisconnect ::"),
    (f"{_DIFF}/Node/Genesis.hs", 108, "mkGenesisConfig ::"),
    (f"{_DIFF}/Node/Genesis.hs", 192, "newtype LoEAndGDDParams = LoEAndGDDParams"),
    (
        "ouroboros-network/ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision/Genesis.hs",
        162,
        "fetchDecisionsGenesisM",
    ),
    (
        "ouroboros-network/ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientState.hs",
        795,
        "data PeersOrder peer",
    ),
    (
        "ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Types.hs",
        59,
        "outboundConnectionsState",
    ),
    (
        "ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Types.hs",
        184,
        "readAssociationMode",
    ),
    (_POM, 398, 'pncConsensusMode <- Last <$> v .:? "ConsensusMode"'),
    (_POM, 410, 'pncGenesisConfigFlags <- Last <$> v .:? "LowLevelGenesisOptions"'),
    (_POM, 835, "pncConsensusMode = Last (Just defaultConsensusMode)"),
    (_POM, 839, "pncGenesisConfigFlags = Last (Just defaultGenesisConfigFlags)"),
    (_POM, 957, "mGenesisConfigFlags <- case ncConsensusMode of"),
]


@pytest.mark.parametrize(("rel", "line", "text"), ANCHORS, ids=lambda x: str(x).rsplit("/", 1)[-1])
def test_cited_lines_hold_what_the_exporter_says(rel: str, line: int, text: str) -> None:
    """Each line the exporter cites (file:line at the pin) holds the cited definition."""
    lines = (VENDOR / rel).read_text().splitlines()
    assert text in lines[line - 1], (rel, line, lines[line - 1])


def test_generators_are_deterministic_with_sequential_ids() -> None:
    for fam in G.FAMILIES:
        if fam.inputs is None:
            continue
        a, b = fam.inputs(), fam.inputs()
        assert a == b, fam.name
        assert [c["id"] for c in a] == list(range(len(a))), fam.name
    assert len(G.outbound_cases()) == 1200
    assert len(G.fetch_genesis_cases()) == 200


def test_config_cases_cover_both_modes_every_flag_and_bad_values() -> None:
    configs = [c["config"] for c in G.config_cases()]
    modes = {c.get("ConsensusMode", "absent") if isinstance(c, dict) else "x" for c in configs}
    assert {"absent", "PraosMode", "GenesisMode"} <= modes
    opts = [c["LowLevelGenesisOptions"] for c in configs if "LowLevelGenesisOptions" in c]
    keys = {k for o in opts if isinstance(o, dict) for k in o}
    assert keys >= {
        "EnableCSJ",
        "EnableLoEAndGDD",
        "EnableLoP",
        "BlockFetchGracePeriod",
        "BucketCapacity",
        "BucketRate",
        "CSJJumpSize",
        "GDDRateLimit",
    }
    assert any(not isinstance(o, dict) for o in opts)  # the parser's withObject rejects these


def _blocks_ok(blocks: list[dict]) -> None:
    """A TestBlock chain: hash paths extend by one fork number per block, slots increase."""
    for prev, cur in zip(blocks, blocks[1:], strict=False):
        assert cur["hash"][:-1] == prev["hash"], (prev, cur)
        assert cur["slot"] > prev["slot"], (prev, cur)
    for b in blocks:
        assert b["hash"], b


def test_gdd_inputs_are_testblock_chains() -> None:
    for case in G.gdd_cases():
        _blocks_ok(case["cur_chain"]["blocks"])
        for c in case["candidates"]:
            _blocks_ok(c["fragment"]["blocks"])
            assert c["fragment"]["anchor"] == "genesis"
            assert len(c["fragment"]["blocks"][0]["hash"]) == 1
        peers = {c["peer"] for c in case["candidates"]}
        assert {s["peer"] for s in case["states"]} <= peers
        assert case["k"] >= 1


def test_gsm_inputs_use_the_test_s_peers_and_actions() -> None:
    peers = {"Amara", "Bao", "Cait", "Dhani", "Eric"}
    tags = {
        "Disconnect",
        "ExtendSelection",
        "ModifyCandidate",
        "NewCandidate",
        "ReadGsmState",
        "ReadMarker",
        "StartIdling",
        "TimePasses",
    }
    for case in G.gsm_cases():
        assert case["upstream_peer_bound"] in peers | {None}
        assert case["initial_judgement"] in ("TooOld", "YoungEnough")
        for s in case["haa_satisfied"]:
            assert set(s) <= peers
        for act in case["actions"]:
            assert act["tag"] in tags
            assert act.get("peer", "Amara") in peers
            if act["tag"] == "TimePasses":
                assert act["tenths"] > 0  # the test's precondition (GSM.hs:640-642)
    # prop_yield_regression's sequence (GSM.hs:104-109) is case 0.
    assert [a["tag"] for a in G.gsm_cases()[0]["actions"]] == [
        "NewCandidate",
        "StartIdling",
        "TimePasses",
        "ExtendSelection",
        "ReadMarker",
    ]


# A hand-traced port of the GSM test's model, only to check that gsm_cases()
# satisfy its preconditions (the exporter stops a run at the first action
# whose precondition fails). Test/Consensus/GSM.hs at 88ae3dbc: initModel
# :289-307, selectionIsBehind :581-588, selectionIsNotEarly :590-597,
# precondition :613-643, transition :745-789, fixupModelState :793-894,
# onset/ageLimit/thrashLimit :1057-1064, boringDurImpl :1096-1120. Times are
# seconds as Fractions; the state is ("Pre",), ("Sync",) or ("CU", timestamp).
_AGE, _THRASH = Fraction(10), Fraction(8)


@dataclass(frozen=True)
class _GsmModel:
    cands: tuple[tuple[str, int], ...]
    clk: Fraction
    idlers: frozenset[str]
    sel: tuple[int, int]
    st: tuple


def _boring(clk: Fraction, sel: tuple[int, int], st: tuple, dur: int) -> bool:
    expiry_age = _AGE + sel[1]
    clk2 = clk + Fraction(dur, 10)
    if clk2 == expiry_age:
        return False
    if st[0] != "CU":
        return True
    gap = clk2 - max(expiry_age, st[1] + _THRASH)
    return gap < 0 or (gap * 10**12) % (_THRASH * 10**12) != 0


def _fixup(act: dict, m: _GsmModel, haa) -> _GsmModel:
    cands = dict(m.cands)
    satisfied = haa(frozenset(cands))
    caught_up = (
        bool(cands) and m.idlers == frozenset(cands) and all(c <= m.sel[0] for c in cands.values())
    )
    expiry_age = _AGE + m.sel[1]
    if m.st[0] == "Pre":
        return _fixup(act, replace(m, st=("Sync",)), haa) if satisfied else m
    if m.st[0] == "Sync":
        if not satisfied:
            return replace(m, st=("Pre",))
        return replace(m, st=("CU", m.clk)) if caught_up else m
    expiry = max(expiry_age, m.st[1] + _THRASH)
    if expiry < m.clk and caught_up and satisfied:  # flicker
        if act["tag"] == "ExtendSelection" and act["slots"] < 0:
            return replace(m, st=("CU", m.clk))
        assert act["tag"] == "TimePasses", act  # GSM.hs: "impossible! flicker but ..."
        t, last = expiry, expiry
        while t < m.clk:
            last, t = t, t + _THRASH
        return replace(m, st=("CU", last))
    if expiry < m.clk:  # fell behind
        return _fixup(act, replace(m, st=("Pre",)), haa)
    return m


def _transition(m: _GsmModel, act: dict, haa) -> _GsmModel:
    cands = dict(m.cands)
    tag, b, s = act["tag"], m.sel[0], m.sel[1]
    if tag == "Disconnect":
        del cands[act["peer"]]
        m = replace(m, idlers=m.idlers - {act["peer"]})
    elif tag == "ExtendSelection":
        m = replace(m, sel=(b + 1, s + act["slots"]))
    elif tag == "ModifyCandidate":
        cands[act["peer"]] += act["blocks"]
        m = replace(m, idlers=m.idlers - {act["peer"]})
    elif tag == "NewCandidate":
        cands[act["peer"]] = b + act["blocks"]
    elif tag == "StartIdling":
        m = replace(m, idlers=m.idlers | {act["peer"]})
    elif tag == "TimePasses":
        m = replace(m, clk=m.clk + Fraction(act["tenths"], 10))
    return _fixup(act, replace(m, cands=tuple(sorted(cands.items()))), haa)


def _precondition(m: _GsmModel, act: dict, haa) -> bool:
    cands = dict(m.cands)
    tag = act["tag"]
    if tag == "ExtendSelection":
        m2 = _transition(m, act, haa)
        behind = any(c > m.sel[0] for c in cands.values())
        return behind and m2.sel[1] <= m2.clk and _boring(m2.clk, m2.sel, m2.st, 0)
    if tag in ("Disconnect", "ModifyCandidate"):
        return act["peer"] in cands
    if tag == "NewCandidate":
        return act["peer"] not in cands
    if tag == "StartIdling":
        return act["peer"] in cands and act["peer"] not in m.idlers
    if tag == "TimePasses":
        return act["tenths"] > 0 and _boring(m.clk, m.sel, m.st, act["tenths"])
    return True


def test_gsm_inputs_satisfy_the_test_s_preconditions() -> None:
    """Every action of gsm_cases() passes the GSM test's precondition, so no run is cut short."""
    for case in G.gsm_cases():
        sets = {frozenset(x) for x in case["haa_satisfied"]}

        def haa(peers: frozenset[str], sets: set = sets) -> bool:
            return peers in sets

        if case["initial_judgement"] == "TooOld":
            st: tuple = ("Sync",) if haa(frozenset()) else ("Pre",)
            sel = (0, -11)
        else:
            st, sel = ("CU", Fraction(-10000)), (0, 0)
        m = _GsmModel((), Fraction(0), frozenset(), sel, st)
        for i, act in enumerate(case["actions"]):
            assert _precondition(m, act, haa), (case["id"], i, act, m)
            m = _transition(m, act, haa)


def test_leaky_bucket_inputs_have_valid_rationals() -> None:
    for case in G.leaky_bucket_cases():
        assert case["config"]["capacity"][1] > 0 and case["config"]["rate"][1] > 0
        for act in case["actions"]:
            if act["tag"] in ("Wait", "SetConfigWait"):
                assert act["delay"] >= 0


def test_fetch_genesis_peers_order_keeps_its_invariant() -> None:
    """If there is a current peer it heads peersOrderAll (ClientState.hs:795-804)."""
    for case in G.fetch_genesis_cases():
        assert "mode" not in case and case["comparison"] == "praos"
        order = case["peers_order"]
        if order["current"] is not None:
            assert order["all"][0] == order["current"]
        assert order["start"] <= case["now"]
        assert case["policy"]["grace_period"] >= 0


def test_nothing_runs_without_a_pinned_image(monkeypatch: pytest.MonkeyPatch) -> None:
    assert G.PINNED_IMAGES
    assert not G.is_pinned("") and not G.is_pinned(None)
    monkeypatch.setattr(G, "image_id", lambda _image: None)
    assert G.main([]) == 2
    monkeypatch.setattr(G, "image_id", lambda _image: "sha256:" + "0" * 64)
    monkeypatch.delenv(G.ALLOW_UNPINNED_ENV, raising=False)
    assert G.main([]) == 2


def test_tarball_paths_map_to_vendor() -> None:
    assert G.tarball_to_vendor("ouroboros-network-2.1.1.0/lib/X.hs") == (
        "ouroboros-network/ouroboros-network/lib/X.hs"
    )
    assert G.tarball_to_vendor("cardano-diffusion-1.4.1.0/api/lib/Y.hs") == (
        "ouroboros-network/cardano-diffusion/api/lib/Y.hs"
    )


# ---------------------------------------------------------------------------
# csj-governor (M7.0.16c)
# ---------------------------------------------------------------------------


def _csj_path(h: str) -> list[int]:
    """A hash's TestHash path; hex of 8-byte big-endian fork numbers, one reading only."""
    assert h and len(h) % 16 == 0 and h == h.lower(), h
    path = [int(h[i : i + 16], 16) for i in range(0, len(h), 16)]
    assert block_hash(path) == h
    return path


def test_csj_governor_cases_are_what_the_exporter_accepts() -> None:
    """Every case passes GenesisTraces/Csj.hs's checks (it fails the whole run otherwise).

    The blocks are a TestBlock tree (Test/Util/TestBlock.hs:218-233: block
    number the path's length, every parent listed, slots rising), every
    fragment chains from its anchor, every anchor and point is a block of the
    tree with its slot, and every op but ``rotate_dynamo`` names a registered
    peer. That no script reaches one of Jumping.hs's ``error`` calls is checked
    by replaying them (tests/conformance/network/test_csj_governor_vectors.py).
    """
    cases = csj_governor_cases()
    assert [c["id"] for c in cases] == list(range(17))
    for case in cases:
        cid = case["id"]
        assert set(case) == {"id", "jump_size", "blocks", "ops"}
        assert isinstance(case["jump_size"], int) and case["jump_size"] >= 0
        tree: dict[str, tuple[list[int], int]] = {}
        for h, slot, block_no in case["blocks"]:
            path = _csj_path(h)
            assert block_no == len(path) and h not in tree, (cid, h)
            tree[h] = (path, slot)
        for h, (path, slot) in tree.items():
            if len(path) > 1:
                parent = block_hash(path[:-1])
                assert parent in tree and tree[parent][1] < slot, (cid, h)

        def fragment(f: dict, cid: int = cid, tree: dict = tree) -> None:
            assert set(f) == {"anchor", "blocks"}
            prev: list[int] = []
            if f["anchor"] is not None:
                slot, h, block_no = f["anchor"]
                prev = tree[h][0]
                assert (tree[h][1], len(prev)) == (slot, block_no), (cid, f)
            for h in f["blocks"]:
                assert tree[h][0][:-1] == prev, (cid, f)
                prev = tree[h][0]

        registered: set[str] = set()
        for op in case["ops"]:
            kind, peer = op["op"], op["peer"]
            assert isinstance(peer, str)
            if kind == "rotate_dynamo":
                assert set(op) == {"op", "peer"}
                continue
            if kind == "register":
                assert peer not in registered and op["gsm"] in (
                    "PreSyncing",
                    "Syncing",
                    "CaughtUp",
                )
                registered.add(peer)
                continue
            assert peer in registered, (cid, op)
            if kind == "unregister":
                registered.discard(peer)
            elif kind in ("set_candidate", "jump_result"):
                fragment(op["fragment"])
                if kind == "jump_result":
                    assert isinstance(op["accepted"], bool)
                    assert op["kind"] in ("JumpTo", "JumpToGoodPoint")
            elif kind == "roll_forward":
                if op["point"] is not None:
                    slot, h = op["point"]
                    assert tree[h][1] == slot, (cid, op)
            elif kind == "roll_backward":
                assert op["slot"] is None or isinstance(op["slot"], int)
            else:
                assert kind in ("next_instruction", "await_reply"), (cid, op)


def test_metas_name_the_first_freeze_when_a_later_image_refreezes() -> None:
    version = {"compiler": "ghc", "linked": {}}
    files = {"config.jsonl": b"x\n"}
    later = "sha256:" + "1" * 64
    first = G.meta_for("config", ["config"], files, G.FIRST_FREEZE_IMAGE, version, "f", "r")
    assert "data_unchanged_since" not in first
    assert first["replay"] == G.GENESIS_REPLAY
    again = G.meta_for("config", ["config"], files, later, version, "f", "r")
    assert again["data_unchanged_since"] == G.FIRST_FREEZE_IMAGE
    csj = G.CSJ_GOVERNOR
    new = G.meta_for(csj.name, list(csj.command), {}, later, version, "f", "r", csj.replay)
    assert "data_unchanged_since" not in new
    assert new["replay"] == "tests/conformance/network/test_csj_governor_vectors.py"


def test_the_writer_refuses_changed_first_freeze_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(G, "OUT_DIR", tmp_path)
    monkeypatch.setattr(G, "image_id", lambda _image: G.PINNED_IMAGES[0].config_digest)
    monkeypatch.setattr(G, "_docker", lambda *_a, **_k: b'{"compiler": "ghc", "linked": {}}')
    monkeypatch.setattr(G, "_run_family", lambda _iid, _fam: b"changed\n")
    assert G.main(["--family", "config"]) == 1
    assert list(tmp_path.iterdir()) == []
    assert "config: DATA CHANGED" in capsys.readouterr().err
