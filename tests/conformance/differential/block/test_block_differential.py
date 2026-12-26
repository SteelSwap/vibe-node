"""Block differential (m7.0.11a, VNODE-560): vibe against frozen Haskell block verdicts.

The Haskell side is frozen by ``python -m vibe.tools.oracle.block_vectors``
from the pinned e5 ledger-oracle image: a real 11.2.4 chain (a
db-synthesizer ImmutableDB with ledger snapshots along it) and the
``apply_block`` verdict (the LedgerDB forker's ``tickThenApply`` and
``tickThenReapply``, ouroboros-consensus Storage/LedgerDB/Forker.hs:424-457)
of every case :mod:`vibe.tools.conformance.blockdiff` builds from it. These
tests run offline:

* the frozen side is self-consistent: every chunk's CRC and header hash,
  every case's block bytes, the meta's counts and hash, and the
  Haskell-vs-Haskell control (``apply_block`` from the first snapshot
  reaches the digests and tip db-analyser stored at every later snapshot);
* the Haskell verdict classes the harness relies on (a flipped KES
  signature is ``InvalidKesSignatureOCERT``, an indefinite-length body
  fails BBODY's hash and size checks, a duplicate or an orphan fails the
  envelope's ``UnexpectedBlockNo``);
* vibe's chain sink (today's ChainDB) agrees on the tip after every block of
  the valid chain and of the chain with duplicates; adopting the flipped-KES
  blocks is a registered divergence (EVID-MISS-1, m7.6.9);
* vibe's ledger sink (the LedgerDB's ``ApplyBlock ExtLedgerState`` over the
  HFC and the era ledgers) is compared case by case: the verdict, a rejection's
  constructor path down to the era error and, for a ``BlockTransitionError``,
  every failure's constructors in Haskell's order, and an accepted block's state
  digests. Registered divergences until the Shelley ledger glue (m7.4.25) lands
  (tests/conformance/divergences/conformance.toml). BBODY on its own (m7.4.22)
  is compared in test_bbody_differential.py, the states along the chain and at
  the db-analyser snapshots in test_era_ledger_matches_haskell.py.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    HaskellVerdict,
    LegacyChainDBSink,
    LibraryExtLedgerSink,
    VibeVerdict,
    chain_scenario,
    compare_digests,
    compare_verdicts,
    haskell_failure_spines,
    haskell_spine,
    ledger_digests,
    load_cases,
    read_immutable,
    vibe_err_path,
    vibe_failure_spines,
)
from vibe.tools.oracle.block_vectors import render
from vibe.tools.oracle.ledger import is_pinned

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/block"
CHAIN = VECTORS / "devnet-conway-chain"
KINDS = (
    "valid",
    "valid-reapply",
    "kes_flip",
    "body_indefinite",
    "foreign_body",
    "duplicate",
    "orphan",
)


@pytest.fixture(scope="module")
def chain() -> list[ChainBlock]:
    return read_immutable(CHAIN / "immutable")


@pytest.fixture(scope="module")
def cases() -> list[BlockCase]:
    return load_cases(VECTORS / "verdicts.jsonl")


@pytest.fixture(scope="module")
def meta() -> dict:
    return json.loads((VECTORS / "verdicts.meta.json").read_text())


@pytest.fixture(scope="module")
def foreign() -> bytes:
    return (CHAIN / "foreign-body.cbor").read_bytes()


def _kind(c: BlockCase) -> str:
    return c.kind if c.mode == "validate" else f"{c.kind}-{c.mode}"


# ---------------------------------------------------------------------------
# The frozen Haskell side
# ---------------------------------------------------------------------------


def test_chain_json_lists_the_immutable_db(chain: list[ChainBlock]) -> None:
    listed = json.loads((CHAIN / "chain.json").read_text())
    assert [(b["slot"], b["block_no"]) for b in listed["blocks"]] == [
        (b.slot, b.index) for b in chain
    ]
    assert len(chain) == 109
    for s in listed["snapshots"]:
        assert (CHAIN / "snapshot" / s["snapshot"] / "state").is_file()


def test_read_immutable_refuses_a_changed_chunk(tmp_path: Path) -> None:
    """A chunk whose bytes changed fails its secondary-index CRC before any verdict is read."""
    imm = tmp_path / "immutable"
    shutil.copytree(CHAIN / "immutable", imm)
    chunk = imm / "00001.chunk"
    raw = bytearray(chunk.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    chunk.write_bytes(bytes(raw))
    with pytest.raises(ValueError, match="00001.chunk entry .*: CRC mismatch"):
        read_immutable(imm)


def test_every_case_rebuilds_its_block(
    chain: list[ChainBlock], cases: list[BlockCase], foreign: bytes
) -> None:
    for c in cases:
        c.block_bytes(chain, foreign)  # raises on a SHA-256 mismatch


def test_meta_matches_verdicts(cases: list[BlockCase], meta: dict) -> None:
    text = (VECTORS / "verdicts.jsonl").read_text()
    assert render(cases) == text
    assert meta["verdicts_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert meta["cases"] == len(cases) == 659
    assert is_pinned(meta["oracle"]["image_id"])
    assert (
        hashlib.sha256((CHAIN / "foreign-body.cbor").read_bytes()).hexdigest()
        == (meta["foreign_body"]["sha256"])
    )


def test_control_apply_block_reproduces_db_analyser(cases: list[BlockCase], meta: dict) -> None:
    """``apply_block`` from the first snapshot reaches every later snapshot's tip and digests."""
    valid = {c.block: c.haskell for c in cases if c.kind == "valid" and c.mode == "validate"}
    assert [c["slot"] for c in meta["control"]] == [671, 1293, 1812]
    for ctl in meta["control"]:
        assert ctl["tip_equal"], ctl
        assert all(ctl["digests_equal"].values()), ctl
        assert dict(valid[ctl["block"]].digests) == ctl["digests"]


def test_reapply_reaches_the_validated_state(cases: list[BlockCase]) -> None:
    """``tickThenReapply`` of a valid block gives ``tickThenApply``'s state, digest for digest."""
    by = {(c.block, c.mode): c.haskell for c in cases if c.kind == "valid"}
    for (block, mode), h in by.items():
        if mode == "reapply":
            assert h == by[(block, "validate")], block


def test_valid_blocks_extend_the_tip(chain: list[ChainBlock], cases: list[BlockCase]) -> None:
    for c in cases:
        if c.kind == "valid":
            b = chain[c.block]
            assert c.haskell.accepted
            assert (c.haskell.tip_slot, c.haskell.tip_hash, c.haskell.block_no) == (
                b.slot,
                b.hash.hex(),
                b.index,
            )


EXPECTED_PATHS = {
    "kes_flip": (
        "ExtValidationErrorHeader",
        "HeaderProtocolError",
        "HardForkValidationErrFromEra",
        "conway",
        "InvalidKesSignatureOCERT",
    ),
    "body_indefinite": (
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        "InvalidBodyHashBBODY",
    ),
    "duplicate": ("ExtValidationErrorHeader", "HeaderEnvelopeError", "UnexpectedBlockNo"),
    "orphan": ("ExtValidationErrorHeader", "HeaderEnvelopeError", "UnexpectedBlockNo"),
    "foreign_body": (
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        "LedgersFailure",
    ),
}


@pytest.mark.parametrize("kind", sorted(EXPECTED_PATHS))
def test_haskell_rejection_classes(cases: list[BlockCase], kind: str) -> None:
    """The constructor paths Haskell gives each mutation (what vibe must reproduce)."""
    mine = [c for c in cases if c.kind == kind]
    assert mine
    for c in mine:
        h = c.haskell
        assert not h.accepted and h.stage == "tickThenApply", c.case_id
        assert h.err_path[: len(EXPECTED_PATHS[kind])] == EXPECTED_PATHS[kind], c.case_id
        if kind == "body_indefinite":
            # One more byte than the header claims: BBODY reports both checks.
            assert (
                "WrongBlockBodySizeBBODY Mismatch (RelEQ) {supplied: 5, expected: 4}" in h.err_text
            )
        if kind == "foreign_body":
            assert "InvalidBodyHashBBODY" in h.err_text and "WrongBlockBodySizeBBODY" in h.err_text


# ---------------------------------------------------------------------------
# vibe: the chain sink (today's ChainDB)
# ---------------------------------------------------------------------------


@pytest.fixture
def legacy_sink() -> Iterator[LegacyChainDBSink]:
    sink = LegacyChainDBSink()
    try:
        yield sink
    finally:
        sink.close()


def _run_chain(sink: LegacyChainDBSink, steps) -> None:  # noqa: ANN001
    for step in steps:
        sink.add_block(step.raw)
        tip = sink.tip()
        got = (tip.point.slot, tip.point.hash, tip.block_number)
        want = (step.tip_slot, step.tip_hash, step.tip_block_no)
        assert got == want, f"after {step.label}: vibe tip {got}, Haskell tip {want}"


def test_chain_sink_valid_chain(
    legacy_sink: LegacyChainDBSink, chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """Every block of the valid chain becomes the tip, as it does in Haskell's ChainDB."""
    _run_chain(legacy_sink, chain_scenario(chain, cases, kinds=()))


def test_chain_sink_duplicates(
    legacy_sink: LegacyChainDBSink, chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """A block already on the chain, given again, leaves the tip where it is."""
    _run_chain(legacy_sink, chain_scenario(chain, cases, kinds=("duplicate",)))


def test_chain_sink_rejects_kes_flips(
    legacy_sink: LegacyChainDBSink, chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """A header with a flipped KES signature extending the tip is never adopted.

    Registered divergence: the legacy ChainDB validates nothing (EVID-MISS-1,
    m7.6.9 cuts over to ChainSel with ``validateCandidate``).
    """
    _run_chain(legacy_sink, chain_scenario(chain, cases, kinds=("kes_flip",)))


# ---------------------------------------------------------------------------
# vibe: the ledger sink (the extended-ledger library)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_ledger_sink_verdicts(
    chain: list[ChainBlock], cases: list[BlockCase], foreign: bytes, kind: str
) -> None:
    """The ledger sink gives Haskell's answer for every case of ``kind``.

    vibe replays the chain from the first snapshot with its own states and
    applies each case to its own state after the case's parent, with
    ``tickThenApply`` or ``tickThenReapply`` as the case says: the same verdict,
    a rejection's error path down to the era error with every
    ``BlockTransitionError`` failure in Haskell's order
    (:func:`~vibe.tools.conformance.blockdiff.compare_verdicts`), and an accepted
    block's digests (``ext_ledger_state``, ``utxo``, ``gov_state``, ``pparams``,
    ``pool_distr``, ``praos_state``, ``epoch``). Registered divergences until the
    Shelley ledger glue (m7.4.25) exists.
    """
    listed = json.loads((CHAIN / "chain.json").read_text())
    sink = LibraryExtLedgerSink(CHAIN / "env/configuration.yaml")
    state = sink.load(CHAIN / "snapshot" / listed["snapshots"][0]["snapshot"])
    mine = {c.parent: [] for c in cases}
    for c in cases:
        if _kind(c) == kind:
            mine[c.parent].append(c)
    disagreements = []
    for b in chain[1:]:
        for c in mine.get(b.index - 1, ()):
            v = sink.apply(state, c.block_bytes(chain, foreign), c.mode)
            diff = compare_verdicts(c.haskell, v)
            if diff is None and v.accepted:
                diff = compare_digests(c.haskell, ledger_digests(v.state))
            if diff:
                disagreements.append(f"{c.case_id}: {diff}")
        step = sink.apply(state, b.raw, "validate")
        assert step.accepted, f"vibe rejects the chain's own block {b.index}: {step.err_text}"
        state = step.state
    assert not disagreements, disagreements[:5]


# ---------------------------------------------------------------------------
# The harness itself
# ---------------------------------------------------------------------------


def test_compare_verdicts() -> None:
    h_ok = HaskellVerdict(accepted=True)
    h_kes = HaskellVerdict(accepted=False, err_path=EXPECTED_PATHS["kes_flip"])
    assert compare_verdicts(h_ok, VibeVerdict(True)) is None
    assert compare_verdicts(h_kes, VibeVerdict(True)) == "Haskell rejects, vibe accepts"
    assert compare_verdicts(h_ok, VibeVerdict(False)) == "Haskell accepts, vibe rejects"
    same = VibeVerdict(False, EXPECTED_PATHS["kes_flip"])
    assert compare_verdicts(h_kes, same) is None
    shallow = VibeVerdict(False, ("ExtValidationErrorHeader", "HeaderProtocolError", "X"))
    assert compare_verdicts(h_kes, shallow, depth=2) is None
    assert compare_verdicts(h_kes, shallow) is not None  # the era error differs
    short = VibeVerdict(False, EXPECTED_PATHS["kes_flip"][:4])
    assert "error path differs" in (compare_verdicts(h_kes, short) or "")
    other = VibeVerdict(False, ("ExtValidationErrorLedger", "HardForkLedgerErrorFromEra"))
    assert compare_verdicts(h_kes, other) is not None


FOREIGN_BODY_FAILURES = (
    "ExtraRedeemers",
    "PPViewHashesDontMatch",
    "ValueNotConservedUTxO",
    "BadInputsUTxO",
    "NoCollateralInputs",
    "IncorrectTotalCollateralField",
    "InsufficientCollateral",
    "OutsideValidityIntervalUTxO",
    "InvalidBodyHashBBODY",
    "WrongBlockBodySizeBBODY",
)
"""Haskell's failures for a foreign body, in order: LEDGERS's, then BBODY's two."""


def test_compare_verdicts_checks_every_failure_in_order(cases: list[BlockCase]) -> None:
    """A ``BlockTransitionError`` agrees only with Haskell's failures, all of them, in order."""
    c = next(c for c in cases if c.kind == "foreign_body")
    spines = haskell_failure_spines(c.haskell.err_text or "")
    assert [next(n for n in s if n in FOREIGN_BODY_FAILURES) for s in spines] == list(
        FOREIGN_BODY_FAILURES
    )
    path = c.haskell.err_path
    assert compare_verdicts(c.haskell, VibeVerdict(False, path, failures=spines)) is None
    swapped = (spines[1], spines[0], *spines[2:])
    assert "failure 0 differs" in (
        compare_verdicts(c.haskell, VibeVerdict(False, path, failures=swapped)) or ""
    )
    assert "10 failures in Haskell, 9 in vibe" in (
        compare_verdicts(c.haskell, VibeVerdict(False, path, failures=spines[:-1])) or ""
    )


def test_haskell_spine_is_the_oracles() -> None:
    """``showSpine`` follows parenthesised, list and record arguments; ``bare`` also nullary ones."""
    text = "UtxoFailure NoCollateralInputs"
    assert haskell_spine(text) == ("UtxoFailure",)
    assert haskell_spine(text, bare=True) == ("UtxoFailure", "NoCollateralInputs")
    assert haskell_spine("A (B [C {f = D 1}])") == ("A", "B", "C", "D")


def test_vibe_err_path_uses_haskell_names() -> None:
    from vibe.cardano.consensus.header_validation import HeaderEnvelopeFailure, UnexpectedBlockNo
    from vibe.cardano.consensus.ledger.extended import ExtValidationErrorHeader

    inner = UnexpectedBlockNo(2, 1)
    exc = ExtValidationErrorHeader(HeaderEnvelopeFailure(inner))
    assert vibe_err_path(exc)[:3] == (
        "ExtValidationErrorHeader",
        "HeaderEnvelopeError",
        "UnexpectedBlockNo",
    )


def test_vibe_err_path_descends_into_the_era_error() -> None:
    """A ledger rejection's path names the era and every failure's wrappers, as the oracle's does."""
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator.ledger import HardForkLedgerErrorFromEra
    from vibe.cardano.consensus.ledger.extended import ExtValidationErrorLedger
    from vibe.cardano.ledger.core.base_types import Mismatch
    from vibe.cardano.ledger.eras.conway.rules.bbody import LedgersFailure, WrongBlockBodySizeBBODY
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure
    from vibe.cardano.ledger.eras.conway.rules.utxo import NoCollateralInputs
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure
    from vibe.cardano.ledger.eras.shelley.api.validation import BlockTransitionError
    from vibe.cardano.ledger.eras.shelley.rules.ledgers import LedgerFailure

    ledgers = LedgersFailure(LedgerFailure(ConwayUtxowFailure(UtxoFailure(NoCollateralInputs()))))
    size = WrongBlockBodySizeBBODY(Mismatch(5, 4))
    exc = ExtValidationErrorLedger(
        HardForkLedgerErrorFromEra(CardanoEra.CONWAY, BlockTransitionError((ledgers, size)))
    )
    spine = ("LedgersFailure", "LedgerFailure", "ConwayUtxowFailure", "UtxoFailure")
    assert vibe_err_path(exc) == (
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        *spine,
        "NoCollateralInputs",
    )
    assert vibe_failure_spines(exc) == (
        (*spine, "NoCollateralInputs"),
        ("WrongBlockBodySizeBBODY",),
    )


def test_chain_scenario_refuses_hash_colliding_kinds(
    chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """Body mutations keep the valid block's hash: their ChainDB effect is part b's."""
    with pytest.raises(ValueError, match="chain scenarios take only"):
        list(chain_scenario(chain, cases, kinds=("body_indefinite",)))
