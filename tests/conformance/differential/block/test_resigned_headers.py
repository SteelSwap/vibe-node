"""Re-signed header mutations (M7.0.11c, EVID-MISS-1; VNODE-748): Haskell's verdict on the field.

A byte-level header mutation breaks the KES signature, so Haskell only ever
says ``InvalidKesSignatureOCERT``. :mod:`vibe.tools.conformance.resign`
re-signs a mutated header with the pool's own keys (vibe's port of
``forgePraosFields``: the KES ``HotKey``, ``evalCertified`` of
``mkInputVRF``, an opcert re-issued by the cold key), on a db-synthesizer
chain kept with its pools' keys (``tests/conformance/vectors/block/devnet-resign-chain``).
``python -m vibe.tools.oracle.resign_vectors`` froze, from the pinned e7
ledger-oracle image, ``apply_block``'s verdict on every mutation of every
block and the ChainDB session's outcome of the chain-selection scenarios.
These tests run offline:

* **the signing path**: every block of the chain re-signs, unchanged, to its
  own bytes (the strict control: Ed25519, Sum6KES and the VRF proof are
  deterministic), and so do 5,000 of the frozen ``gen-header`` samples
  (M7.0.10c: Haskell's own generator, other keys, KES periods and nonces);
  every mutant carries a KES signature that verifies;
* **the frozen side**: the chain's record names every file, each case rebuilds
  its block byte for byte, the meta matches the verdicts, ``apply_block``
  from the first snapshot reaches db-analyser's later snapshots (the
  Haskell-vs-Haskell control), and Haskell's verdict for each mutation is
  the class it was aimed at (and never ``InvalidKesSignatureOCERT``);
* **vibe's ledger sink** (the LedgerDB's ``ApplyBlock ExtLedgerState``) gives
  Haskell's verdict, error path and, for an accepted mutant, state digests
  on every case;
* **vibe's ChainSel** (module 6.6a's library, the C2 cutover's) selects
  Haskell's tip after every step of every scenario and ends with Haskell's
  invalid set;
* **the node's ChainDB** (``ChainSelSink``: ``openChainDB`` with the real era
  ledgers, the live path since the M7.6.9d cutover) selects Haskell's tip after
  every step of all 156 scenarios, header-level and body mutations, and ends
  with Haskell's invalid set. The legacy ChainDB it replaced validated no
  header and adopted mutants Haskell rejects on 90 of them (EVID-MISS-1,
  CDB-01).

Nothing here touches the live path.
"""

from __future__ import annotations

import functools
import hashlib
import json
from collections import Counter, defaultdict

import pytest

from vibe.cardano.crypto.kes import kes_verify
from vibe.cardano.crypto.kes_serialization import deserialize_kes_sk
from vibe.cardano.ledger.core.base_types import Nonce
from vibe.cardano.protocol.praos.header import signable_representation
from vibe.tools.conformance import resign as R
from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainSelSink,
    LibraryExtLedgerSink,
    compare_digests,
    compare_verdicts,
    ledger_digests,
    load_cases,
)
from vibe.tools.conformance.chainsel_diff import (
    ScenarioOutcome,
    load_outcomes,
    run_vibe,
    steps_sha256,
)
from vibe.tools.conformance.chainsel_library import ChainSelLibrarySink
from vibe.tools.conformance.provenance import README_PINS
from vibe.tools.oracle import resign_vectors as V
from vibe.tools.oracle.block_vectors import counts, render
from vibe.tools.oracle.ledger import is_pinned

pytestmark = pytest.mark.conformance

CHAIN = V.CHAIN
HEADER = (
    "ExtValidationErrorHeader",
    "HeaderProtocolError",
    "HardForkValidationErrFromEra",
    "conway",
)
ENVELOPE = ("ExtValidationErrorHeader", "HeaderEnvelopeError")
BBODY = ("ExtValidationErrorLedger", "HardForkLedgerErrorFromEra", "conway",
         "BlockTransitionErrorInternal")  # fmt: skip
ACCEPTED = ("accepted",)

#: Haskell's answers, frozen: each mutation's verdicts as ``(path down to the
#: error constructor, count)``. Every block has every mutation (no ``NotApplicable``).
EXPECTED: dict[str, dict[tuple[str, ...], int]] = {
    "rs_block_no": {(*ENVELOPE, "UnexpectedBlockNo"): 103},
    "rs_slot": {(*HEADER, "VRFLeaderValueTooBig"): 99, ACCEPTED: 4},
    "rs_slot_stale_vrf": {(*HEADER, "VRFKeyBadProof"): 103},
    "rs_prev_hash": {(*ENVELOPE, "UnexpectedPrevHash"): 103},
    "rs_body_hash": {(*BBODY, "InvalidBodyHashBBODY"): 103},
    "rs_body_size": {(*BBODY, "WrongBlockBodySizeBBODY"): 103},
    "rs_pv_major": {ACCEPTED: 103},
    "rs_pv_minor": {ACCEPTED: 103},
    "rs_ocert_n1": {ACCEPTED: 103},
    "rs_ocert_n2": {(*HEADER, "CounterOverIncrementedOCERT"): 103},
    "rs_ocert_period": {(*HEADER, "KESBeforeStartOCERT"): 103},
    "rs_ocert_unsigned": {(*HEADER, "InvalidSignatureOCERT"): 103},
    "rs_issuer_other": {(*HEADER, "VRFLeaderValueTooBig"): 102, ACCEPTED: 1},
    "rs_issuer_unregistered": {(*HEADER, "NoCounterForKeyHashOCERT"): 103},
    "rs_vrf_vk_other": {(*HEADER, "VRFKeyWrongVRFKey"): 103},
    "valid": {ACCEPTED: 103},
}


@functools.cache
def _chain() -> R.ResignChain:
    return R.ResignChain(CHAIN)


@functools.cache
def _cases() -> tuple[BlockCase, ...]:
    return tuple(load_cases(V.VERDICTS))


def _meta() -> dict:
    return json.loads(V.META.read_text())


def _class(c: BlockCase) -> tuple[str, ...]:
    if c.haskell.accepted:
        return ACCEPTED
    p = c.haskell.err_path
    return p[:3] if p[1] == "HeaderEnvelopeError" else p[:5]


def _bytes_of(c: BlockCase) -> bytes:
    chain = _chain()
    return chain.blocks[c.block].raw if c.kind == "valid" else chain.mutant(c.block, c.kind)


# ---------------------------------------------------------------------------
# The signing path
# ---------------------------------------------------------------------------


def test_every_block_resigns_to_its_own_bytes() -> None:
    """The strict control: re-signing every header with no mutation gives its bytes back."""
    assert _chain().check() == 104
    assert _meta()["resign_control"] == {"blocks": 104, "byte_equal": 104}


def test_keys_are_the_chains_pools() -> None:
    """Each kept pool's cold key issued blocks of the chain; its opcert certifies its KES key."""
    chain = _chain()
    issuers = Counter(R.decode_praos_header(b.header).body.issuer_vk for b in chain.blocks)
    assert set(issuers) == set(chain.signer.pools)
    assert R.seeded_pool().cold_vk not in chain.signer.pools


def test_epoch_nonces_are_db_analysers() -> None:
    """The nonce of each epoch is the snapshot's ``praosStateEpochNonce``, as frozen."""
    got = {str(e): n.hash.hex() for e, n in sorted(_chain().nonces.items())}
    assert got == _meta()["epoch_nonces"]
    assert len(got) == 4


def test_genheader_samples_resign_to_haskells_bytes() -> None:
    """Haskell's own ``gen-header`` headers (M7.0.10c's frozen samples) re-sign byte for byte.

    ``genHeader`` signs with ``unsoundPureSignKES`` and the opcert of
    ``genCert`` (Test/Ouroboros/Consensus/Protocol/Praos/Header.hs:432-488) at
    protocol version 0 and random KES parameters; re-signing them with the
    context's keys must give Haskell's bytes for every sample whose header
    the context's KES key signed within its period: all but ``MutateKESKey``
    (signed by another KES key) and ``MutateKESPeriodBefore`` (a slot after
    the key's last period, which a ``HotKey`` cannot sign).
    """
    from vibe.tools.oracle.genheader_vectors import OUT_DIR, read_files, samples_from_files

    content, _ = read_files(OUT_DIR)
    got: Counter[tuple[str, str]] = Counter()
    for s in samples_from_files(content, "samples"):
        ctx = s.context
        hdr = R.decode_praos_header(s.header)
        pool = R.PoolKeys(
            "gen-header",
            ctx.cold_sign_key,
            ctx.vrf_sign_key,
            deserialize_kes_sk(ctx.kes_sign_key, R.CARDANO_KES_DEPTH),
            hdr.body.ocert,
        )
        signer = R.Signer({pool.cold_vk: pool}, ctx.praos_slots_per_kes_period,
                          ctx.praos_max_kes_evo, 1)  # fmt: skip
        try:
            same = R.resign_unchanged(s.header, signer, Nonce(ctx.nonce)) == s.header
            got[(str(s.mutation), "same" if same else "differs")] += 1
        except ValueError:
            got[(str(s.mutation), "cannot sign")] += 1
    assert got == {
        ("NoMutation", "same"): 1000,
        ("MutateColdKey", "same"): 1000,
        ("MutateCounterOver1", "same"): 1000,
        ("MutateCounterUnder", "same"): 1000,
        ("MutateKESPeriod", "same"): 1000,
        ("MutateKESKey", "differs"): 1000,
        ("MutateKESPeriodBefore", "cannot sign"): 1000,
    }


def test_every_mutant_carries_a_valid_kes_signature() -> None:
    """The KES signature of every mutant verifies at its period (Praos ``doValidateKESSignature``'s
    ``verifySignedKES``), but where the opcert's start period is after the slot.
    """
    chain = _chain()
    spkp = chain.signer.slots_per_kes_period
    checked = 0
    for c in _cases():
        hdr_raw = _bytes_of(c)
        b = chain.blocks[c.block]
        end = len(hdr_raw) - (len(b.raw) - b.header_offset - b.header_size)
        hdr = R.decode_praos_header(hdr_raw[b.header_offset : end])
        t = hdr.body.slot_no // spkp - hdr.body.ocert.kes_period
        if t < 0:
            assert c.kind == "rs_ocert_period"
            continue
        msg = signable_representation(hdr.body)
        assert kes_verify(hdr.body.ocert.vk_hot, R.CARDANO_KES_DEPTH, t, hdr.sig, msg), c.case_id
        checked += 1
    assert checked == len(_cases()) - 103


def test_mutation_names_are_the_catalogues() -> None:
    assert set(EXPECTED) - {"valid"} == set(R.MUTATIONS)
    assert set(_meta()["mutations"]) == set(R.MUTATIONS)
    assert R.header_level_kinds() == [
        n for n in R.MUTATIONS if n not in ("rs_body_hash", "rs_body_size")
    ]


def test_a_mutant_that_cannot_exist_is_refused() -> None:
    chain = _chain()
    with pytest.raises(ValueError, match="no parent"):
        chain.context(0)
    with pytest.raises(KeyError):
        chain.mutant(1, "kes_flip")


# ---------------------------------------------------------------------------
# The frozen side
# ---------------------------------------------------------------------------


def test_chain_record_names_every_file() -> None:
    record = json.loads((CHAIN / "chain.meta.json").read_text())
    assert record["covers"] == V.chain_files(CHAIN)
    assert record["image_id"] == V.DEVNET_INIT_IMAGE_ID
    assert record["image_id"] in README_PINS  # infra/devnet/README.md's pinned devnet-init builds
    listed = json.loads((CHAIN / "chain.json").read_text())
    assert [(b["slot"], b["block_no"]) for b in listed["blocks"]] == [
        (b.slot, b.index) for b in _chain().blocks
    ]


def test_every_case_rebuilds_its_block() -> None:
    for c in _cases():
        assert hashlib.sha256(_bytes_of(c)).hexdigest() == c.block_sha256, c.case_id


def test_meta_matches_verdicts() -> None:
    meta = _meta()
    cases = list(_cases())
    assert is_pinned(meta["oracle"]["image_id"])
    assert meta["cases"] == len(cases) == 1648
    assert meta["counts"] == counts(cases)
    assert meta["verdicts_sha256"] == hashlib.sha256(render(cases).encode()).hexdigest()


def test_control_apply_block_reproduces_db_analyser() -> None:
    control = _meta()["control"]
    assert [c["slot"] for c in control] == [699, 1285, 1956]
    for c in control:
        assert c["tip_equal"] and all(c["digests_equal"].values()), c


def test_haskell_verdict_classes() -> None:
    """Each mutation's Haskell verdicts, frozen (:data:`EXPECTED`); no case is a KES failure."""
    got: dict[str, Counter[tuple[str, ...]]] = defaultdict(Counter)
    for c in _cases():
        got[c.kind][_class(c)] += 1
        assert "InvalidKesSignatureOCERT" not in c.haskell.err_path, c.case_id
    assert {k: dict(v) for k, v in got.items()} == EXPECTED


def test_header_level_mutations_never_reach_the_ledger() -> None:
    """The chain-selection scenarios' mutations fail (if at all) in the header, not in BBODY."""
    for c in _cases():
        if c.kind in R.header_level_kinds() and not c.haskell.accepted:
            assert c.haskell.err_path[0] == "ExtValidationErrorHeader", c.case_id


# ---------------------------------------------------------------------------
# vibe: the ledger sink
# ---------------------------------------------------------------------------


@functools.cache
def _ledger_sink_disagreements() -> dict[str, tuple[str, ...]]:
    """Vibe's ledger sink on every case, on its own state after the case's parent."""
    chain = _chain()
    listed = json.loads((CHAIN / "chain.json").read_text())
    sink = LibraryExtLedgerSink(CHAIN / "env/configuration.yaml")
    state = sink.load_state(CHAIN / "snapshot" / listed["snapshots"][0]["snapshot"])
    by_parent: dict[int, list[BlockCase]] = defaultdict(list)
    for c in _cases():
        by_parent[c.parent].append(c)
    out: dict[str, list[str]] = defaultdict(list)
    for b in chain.blocks[1:]:
        for c in by_parent[b.index - 1]:
            v = sink.apply(state, _bytes_of(c), "validate")
            diff = compare_verdicts(c.haskell, v)
            if diff is None and v.accepted:
                diff = compare_digests(c.haskell, ledger_digests(v.state))
            if diff:
                out[c.kind].append(f"{c.case_id}: {diff}")
        step = sink.apply(state, b.raw, "validate")
        assert step.accepted, f"vibe rejects the chain's own block {b.index}: {step.err_text}"
        state = step.state
    return {k: tuple(v) for k, v in out.items()}


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_ledger_sink_verdicts(kind: str) -> None:
    """Vibe's ``tickThenApply`` gives Haskell's verdict, error path (every BBODY failure in
    order) and, for an accepted block, the state digests (``ext_ledger_state``, ``utxo``,
    ``gov_state``, ``pparams``, ``pool_distr``, ``praos_state``, ``epoch``).
    """
    assert all(c.haskell.digests for c in _cases() if c.haskell.accepted)
    bad = _ledger_sink_disagreements().get(kind, ())
    assert not bad, bad[:5]


# ---------------------------------------------------------------------------
# Chain selection
# ---------------------------------------------------------------------------


@functools.cache
def _outcomes() -> tuple[ScenarioOutcome, ...]:
    return tuple(load_outcomes(V.SCENARIOS, V.scenario_codec(_chain())))


def _scenario_meta() -> dict:
    return json.loads(V.SCENARIOS_META.read_text())


def test_scenarios_rebuild() -> None:
    """The frozen scenarios are :func:`build_resign_scenarios`'s, over the same block bytes."""
    codec = V.scenario_codec(_chain())
    built = V.build_resign_scenarios(_chain())
    assert [o.scenario for o in _outcomes()] == built
    for o in _outcomes():
        assert steps_sha256(o.scenario, codec.blocks) == o.blocks_sha256, o.scenario.sid


def test_scenario_meta_matches() -> None:
    meta = _scenario_meta()
    outs = _outcomes()
    assert is_pinned(meta["oracle"]["image_id"])
    assert meta["scenarios"] == len(outs) == 156
    assert meta["counts"] == V.scenario_counts(outs)
    assert meta["control"] == {"restart_tip": {"same_tip": 156}}
    text = V.SCENARIOS.read_text()
    assert meta["scenarios_sha256"] == hashlib.sha256(text.encode()).hexdigest()


def _parts(o: ScenarioOutcome) -> tuple[str, str, str, str]:
    """``(mutant, genuine block, next block or "", mutation)`` hashes of a scenario."""
    kind, mutation, _ = o.scenario.sid.split("/")
    st = [s.block for s in o.scenario.steps]
    m, b = (st[0], st[1]) if kind == "rs_first" else (st[1], st[0])
    return m, b, st[2] if len(st) > 2 else "", mutation


def test_haskell_chain_selection_facts() -> None:
    """What the frozen outcomes say, stated: an accepted mutant ties with the genuine block
    (same block number) and the incumbent stays, but for a higher opcert counter from the
    same issuer (``comparePraos``: ``ocertN`` decides between one pool's blocks); a
    rejected mutant never becomes the tip; the next block always wins.
    """
    accepted = {"rs_ocert_n1", "rs_pv_major", "rs_pv_minor"}
    for o in _outcomes():
        m, b, n, mutation = _parts(o)
        first = o.scenario.kind == "rs_first"
        after_pair = o.steps[1].tip[1]
        if mutation in accepted:
            want = m if (first or mutation == "rs_ocert_n1") else b
            assert after_pair == want, o.scenario.sid
        else:
            assert after_pair == b, o.scenario.sid
            assert m not in {s.tip[1] for s in o.steps}, o.scenario.sid
        if first and mutation not in accepted:
            assert m in dict(o.final.invalid), o.scenario.sid
        assert o.final.tip[1] == n, o.scenario.sid


GROUPS = tuple(f"{k}/{m}" for k in ("rs_first", "rs_second") for m in R.header_level_kinds())


@pytest.mark.parametrize("group", GROUPS)
def test_vibe_chainsel_library_sink(group: str) -> None:
    """Module 6.6a's ChainSel port selects Haskell's tip after every step and ends with
    Haskell's invalid set (hash and the error's first three constructors).

    The forker validates with the real HFC tick and header checks (Praos and the
    envelope) and the real Conway era ledger (M7.0.11d, ``ChainSelLibrarySink``).
    Only the header-level mutations are here: they are the ones whose
    chain-selection scenarios Haskell froze (e7), from before the library ran
    the real era ledger.
    """
    codec = V.scenario_codec(_chain())
    scenarios = [o for o in _outcomes() if o.scenario.sid.startswith(f"{group}/")]
    assert len(scenarios) == 6
    for o in scenarios:
        sink = ChainSelLibrarySink(CHAIN / "env/configuration.yaml")
        try:
            diff = run_vibe(sink, o, codec.blocks)
            invalid = sink.invalid_paths()
        finally:
            sink.close()
        assert diff is None, diff
        want = dict(o.final.invalid)
        assert invalid == want, f"{o.scenario.sid}: vibe invalid {invalid}, Haskell {want}"


def test_vibe_chainsel_library_sink_needs_its_validators() -> None:
    """Control: with nothing validated behind the forker, the library adopts some rejected
    mutant, so its agreement above is the header checks', not chain selection's alone.
    """
    codec = V.scenario_codec(_chain())
    for o in _outcomes():
        if o.scenario.kind != "rs_first" or not o.final.invalid:
            continue
        sink = ChainSelLibrarySink(CHAIN / "env/configuration.yaml", validate=False)
        try:
            diff = run_vibe(sink, o, codec.blocks)
        finally:
            sink.close()
        if diff is not None:
            return
    pytest.fail("every rejected mutant is refused without validation")


def _chain_sel_sink_runs(group: str) -> list[tuple[str, str | None, dict, dict]]:
    """Each scenario of ``group`` through the node's ChainDB: (sid, tip diff, vibe's
    invalid set, Haskell's).

    Each scenario gets a fresh ChainDB opened from the node configuration alone (an
    empty ImmutableDB, from genesis), as the Haskell half's ``chaindb_open`` opened
    each session (``resign_vectors``), so the setup's block 0 is volatile in both.
    Opened on the chain directory instead, with block 0 already immutable, the
    ``/1`` mutants that fork from genesis are behind the immutable tip, and
    ``constructPreferableCandidates`` gives no candidate (``StoreButDontChange``, as
    Haskell's would there): the invalid set differed on rs_first/rs_prev_hash/1
    (CDB-INV-1).
    """
    codec = V.scenario_codec(_chain())
    scenarios = [o for o in _outcomes() if o.scenario.sid.startswith(f"{group}/")]
    assert len(scenarios) == 6
    out = []
    for o in scenarios:
        sink = ChainSelSink(config=CHAIN / "env/configuration.yaml")
        try:
            diff = run_vibe(sink, o, codec.blocks)
            invalid = sink.invalid_paths()
        finally:
            sink.close()
        out.append((o.scenario.sid, diff, invalid, dict(o.final.invalid)))
    return out


@pytest.mark.parametrize("group", GROUPS)
def test_vibe_chain_sel_sink(group: str) -> None:
    """The node's ChainDB (``ChainSelSink``, ``openChainDB`` with the real era ledgers,
    the live path since the M7.6.9d cutover) selects Haskell's tip after every step of
    every scenario.

    ``chainSelectionForBlock`` validates the candidate with the header checks and the
    era ledger, so a re-signed mutant Haskell rejects is not adopted. The legacy
    ChainDB this replaced differed on 90 of the 156 scenarios (EVID-MISS-1, CDB-01).
    One group per test keeps each well under CI's per-test limit.
    """
    for sid, diff, _vibe, _haskell in _chain_sel_sink_runs(group):
        assert diff is None, f"{sid}: {diff}"


@pytest.mark.parametrize("group", GROUPS)
def test_vibe_chain_sel_sink_invalid_set(group: str) -> None:
    """The node's ChainDB ends with Haskell's invalid set (``cdbInvalid``: hash and the
    error's first three constructors), in every scenario.
    """
    differ = [
        f"{sid}: vibe invalid {vibe}, Haskell {haskell}"
        for sid, _diff, vibe, haskell in _chain_sel_sink_runs(group)
        if vibe != haskell
    ]
    assert not differ, f"invalid set differs on {len(differ)} of 6: " + "; ".join(differ)


def test_chainsel_error_paths_use_haskell_names() -> None:
    """The library sink names vibe's ``HeaderEnvelopeFailure`` as Haskell's constructor."""
    from vibe.tools.conformance.chainsel_library import _err_path

    class HeaderEnvelopeFailure:
        def __init__(self) -> None:
            self.error = None

    class ExtValidationErrorHeader:
        def __init__(self) -> None:
            self.error = HeaderEnvelopeFailure()

    assert _err_path(ExtValidationErrorHeader()) == (
        "ExtValidationErrorHeader",
        "HeaderEnvelopeError",
    )


def test_resigned_blocks_keep_the_body() -> None:
    """A re-signed block differs from the genuine one in the header only."""
    chain = _chain()
    b = chain.blocks[5]
    raw = chain.mutant(5, "rs_pv_minor")
    tail = len(b.raw) - b.header_offset - b.header_size
    assert raw[: b.header_offset] == b.raw[: b.header_offset]
    assert raw[-tail:] == b.raw[-tail:]
    assert raw != b.raw
