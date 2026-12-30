"""Block-only transaction outcomes: the oracle's inputs, and vibe against Haskell (M7.0.11g).

Module M7.0.11 (block differential) with M7.4.22 (BBODY): the conformance audit's G13
and G18 and the blocks-body cheap list, as re-signed blocks
(:mod:`vibe.tools.conformance.block_only_cases`): ``BodyRefScriptsSizeTooBig`` at PV 10
and PV 11 (eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Bbody.hs:343-384), the
per-transaction reference-script limit on the block path (Conway/Rules/Ledger.hs:467-481),
an IsValid=False transaction whose LEDGER-only checks would fail (Ledger.hs:375-437),
mempool-only failures inside a block (Conway/Rules/Mempool.hs:113-140), an empty input
set (Shelley/Rules/Utxo.hs:440), same-block spends around an IsValid=False transaction
(Babbage/Rules/Utxo.hs:477-502) and mis-flagged transactions
(Babbage/Rules/Utxos.hs:139-155, 201-222).

The inputs are committed (``tests/conformance/vectors/block/block-only-cases``: the
blocks and ``manifest.json``) with **no expected answer**; the input tests below hold the
generator to the committed bytes. Haskell's answers are the pinned e7 image's
``apply_block`` (``--freeze``: ``verdicts.jsonl``, ``meta.json`` naming the image). vibe
answers through the LedgerDB's ``ExtLedgerApplyBlock`` (``tickThenApply``, the path
ChainSel's ``validateFork`` takes; :class:`~vibe.tools.conformance.blockdiff.LibraryExtLedgerSink`),
and is compared on the verdict, the stage, the whole error path, every failure's
constructors in order and every argument each failure holds (batch A's strict
``compare_verdicts``); for an accepted block, the new tip and every ledger digest Haskell
froze. The oracle's ``apply_block`` gives the error as ``Show`` text
only (``infra/ledger-oracle`` ``applyBlockOp``): a block's error has no wire encoding.
"""

from __future__ import annotations

import functools
import hashlib
from typing import Any

import pytest

from vibe.tools.conformance import block_only_cases as boc
from vibe.tools.conformance.blockdiff import (
    LibraryExtLedgerSink,
    _block_transition_error,
    compare_digests,
    compare_verdicts,
    haskell_atoms,
    haskell_failures,
    ledger_digests,
    vibe_atoms,
)

pytestmark = pytest.mark.conformance

MANIFEST = boc.load_manifest()
ROWS = MANIFEST["cases"]
CASE_PVS = [(r["case"], pv) for r in ROWS for pv in r["pvs"]]

#: The e7 image's pins (m7.0.11c; infra/ledger-oracle/README.md, "Pinned image").
E7 = {
    "sha256:47a3d1a8243b86be85a667e4cd2ee9d50016db488ff852fb62c06473e1246b6c",  # arm64
    "sha256:13c243d8bf7c334fb74b3a3196ac60eb4b3259dd5f3eb4ba84c41db9aa0964a8",
    "sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173",  # amd64
    "sha256:38c9e803aa90c5fea4cd11e2c82fe64fe43262618dde805b7f447c275f0cbb49",
}


# ---------------------------------------------------------------------------
# The inputs
# ---------------------------------------------------------------------------


@functools.cache
def _inputs() -> tuple[dict[str, bytes], dict[str, Any]]:
    return boc.inputs()


def test_the_committed_inputs_are_this_generators() -> None:
    files, manifest = _inputs()
    assert sorted(files) == sorted(r["block"] for r in ROWS)
    for name, data in files.items():
        assert (boc.OUT / name).read_bytes() == data, name
    for key in ("cases", "states", "block", "parent", "chain", "oracle", "module"):
        assert MANIFEST[key] == manifest[key], key
    assert sorted(p.name for p in boc.BLOCKS.iterdir()) == sorted(
        f"{r['case']}.cbor" for r in ROWS
    )


def test_the_manifest_holds_no_expected_answer() -> None:
    """Expected outcomes come only from the oracle: no case row carries a verdict."""
    for r in ROWS:
        assert not {"accepted", "err_text", "err_path", "stage"} & set(r), r["case"]
        assert r["pvs"] == list(boc.PVS)
    assert len({r["case"] for r in ROWS}) == len(ROWS)


def test_the_signing_path_is_trusted() -> None:
    """``resign``'s strict control on block 68, and the empty-body case is block 68's own bytes."""
    from vibe.tools.conformance.resign import resign_unchanged

    rc = boc.resign_chain()
    b = rc.blocks[boc.BLOCK_INDEX]
    assert resign_unchanged(b.header, rc.signer, rc.nonce_at(b.slot)) == b.header
    assert (boc.OUT / "blocks/control_empty_body.cbor").read_bytes() == b.raw
    assert MANIFEST["block"]["original_sha256"] == hashlib.sha256(b.raw).hexdigest()


def _header_of(raw: bytes) -> Any:
    from vibe.tools.conformance.blockdiff import cbor_item_end
    from vibe.tools.conformance.resign import decode_praos_header

    b = boc.resign_chain().blocks[boc.BLOCK_INDEX]
    end = cbor_item_end(raw, b.header_offset)
    return decode_praos_header(raw[b.header_offset : end]), raw[end:]


@pytest.mark.parametrize("case", [r["case"] for r in ROWS])
def test_only_the_body_fields_of_the_header_change(case: str) -> None:
    """The re-signed header is block 68's but for ``hbBodySize`` and ``hbBodyHash``, and those
    are the body's (Alonzo/BlockBody/Internal.hs:104, 182-211).
    """
    import dataclasses

    from vibe.cardano.ledger.eras.alonzo.block_body import hash_alonzo_seg_wits
    from vibe.tools.conformance.mutations import _parse

    raw = (boc.OUT / f"blocks/{case}.cbor").read_bytes()
    hdr, body = _header_of(raw)
    honest, _ = _header_of(boc.resign_chain().blocks[boc.BLOCK_INDEX].raw)
    segs, pos = [], 0
    while pos < len(body):
        _, end = _parse(body, pos)
        segs.append(body[pos:end])
        pos = end
    assert len(segs) == 4
    assert hdr.body.body_size == len(body)
    assert bytes(hdr.body.body_hash) == bytes(hash_alonzo_seg_wits(*segs))
    same = ("body_size", "body_hash")
    for f in dataclasses.fields(hdr.body):
        if f.name not in same and not f.name.startswith("_"):
            assert getattr(hdr.body, f.name) == getattr(honest.body, f.name), f.name


@pytest.mark.parametrize("case", [r["case"] for r in ROWS])
def test_the_blocks_carry_the_cases_transactions_and_flags(case: str) -> None:
    """The bodies are the manifest's transactions, the IsValid index list its flags."""
    from vibe.tools.conformance.mutations import _parse, encode

    row = next(r for r in ROWS if r["case"] == case)
    _, body = _header_of((boc.OUT / f"blocks/{case}.cbor").read_bytes())
    bodies, pos = _parse(body, 0)
    for _ in range(2):  # the witness sets, the auxiliary-data map
        _, pos = _parse(body, pos)
    invalid, _ = _parse(body, pos)
    txids = [hashlib.blake2b(encode(b), digest_size=32).hexdigest() for b in bodies.children]
    assert txids == row["txids"]
    assert [int(i.arg) for i in invalid.children] == [
        i for i, v in enumerate(row["is_valid"]) if not v
    ]


def test_the_reference_script_budgets_sit_on_the_limits() -> None:
    """The sizes the G18 and tx-utxo-53 cases are built from (Conway/PParams.hs:982-983)."""
    p = boc.PLANTED
    assert boc.MAX_REF_BLOCK == 1_048_576 and boc.MAX_REF_TX == 204_800
    assert 5 * p[30].ref_size + p[31].ref_size == boc.MAX_REF_BLOCK
    assert p[32].ref_size == p[31].ref_size + 1 == p[33].ref_size + 1
    assert p[34].ref_size + p[35].ref_size == boc.MAX_REF_TX
    assert p[36].ref_size == p[35].ref_size + 1
    assert all(p[i].ref_size <= boc.MAX_REF_TX for i in (30, 31, 32, 33, 34, 35, 36))


def test_the_states_are_the_manifests(tmp_path: Any) -> None:
    for pv in boc.PVS:
        snap = boc.derive_snapshot(tmp_path, pv)
        want = MANIFEST["states"][f"pv{pv}"]
        assert hashlib.sha256((snap / "state").read_bytes()).hexdigest() == want["state_sha256"]
        assert hashlib.sha256((snap / "tables").read_bytes()).hexdigest() == want["tables_sha256"]


# ---------------------------------------------------------------------------
# vibe's side
# ---------------------------------------------------------------------------


@functools.cache
def _sink_states() -> tuple[LibraryExtLedgerSink, dict[int, Any]]:
    import tempfile
    from pathlib import Path

    work = Path(tempfile.mkdtemp(prefix="vibe-m7011g-test-"))
    sink = LibraryExtLedgerSink(boc.CHAIN / "env/configuration.yaml")
    return sink, {pv: sink.load_state(boc.derive_snapshot(work, pv)) for pv in boc.PVS}


@functools.cache
def _vibe(case: str, pv: int) -> Any:
    sink, states = _sink_states()
    return sink.apply(states[pv], (boc.OUT / f"blocks/{case}.cbor").read_bytes(), "validate")


@pytest.mark.parametrize(("case", "pv"), CASE_PVS)
def test_vibe_gives_a_verdict(case: str, pv: int) -> None:
    """Vibe answers every case with a verdict, never an exception.

    ``flag_valid_script_fails`` once raised ``NotImplementedError`` here: the block path
    formats the ``BlockTransitionError``, and ``PlutusFailure``'s ``repr`` forced the
    held ``show (pretty pwcArgs)`` text (M7.8.10), so the rejection Haskell gives
    (``ValidationTagMismatch``, Babbage/Rules/Utxos.hs:139-155) became a crash. Whether
    the verdict is Haskell's is :func:`test_vibe_gives_haskells_verdict`'s question.
    """
    v = _vibe(case, pv)
    assert isinstance(v.accepted, bool)
    if not v.accepted:
        assert v.err_path and v.err_path[0] == "ExtValidationErrorLedger", v.err_path


# ---------------------------------------------------------------------------
# vibe against Haskell
# ---------------------------------------------------------------------------


def _haskell() -> dict[tuple[str, int], Any]:
    """Haskell's frozen answers by ``(case, pv)`` (``verdicts.jsonl``, frozen with the
    pinned e7 ledger oracle; ``meta.json`` names the image).
    """
    return {(r["case"], r["pv"]): r for r in boc.load_verdicts()}


def test_the_frozen_verdicts_cover_the_manifest() -> None:
    import json

    frozen = _haskell()
    meta = json.loads(boc.META.read_text())
    assert meta["oracle"]["image_id"] in E7
    assert meta["oracle"]["target"] == "cardano-node 11.2.4"
    assert meta["manifest_sha256"] == hashlib.sha256(boc.MANIFEST.read_bytes()).hexdigest()
    assert sorted(frozen) == sorted(CASE_PVS)


@pytest.mark.parametrize(("case", "pv"), CASE_PVS)
def test_vibe_gives_haskells_verdict(case: str, pv: int) -> None:
    """Same verdict. For a rejection: the stage, the whole error path to its leaf, every
    failure in Haskell's order to its leaf, and every argument of every failure
    (:func:`~vibe.tools.conformance.blockdiff.compare_verdicts`: sizes, coins, hashes,
    inputs, networks, credential kinds). For an acceptance: the new tip and every ledger
    digest Haskell froze (:func:`~vibe.tools.conformance.blockdiff.compare_digests`).
    """
    h = boc.haskell_verdict(_haskell()[(case, pv)])
    v = _vibe(case, pv)
    diff = compare_verdicts(h, v)
    assert diff is None, diff
    if h.accepted:
        tip = v.state.ext.header_state.header_state_tip
        assert (h.tip_slot, h.tip_hash, h.block_no) == (
            tip.ann_tip_slot_no,
            tip.ann_tip_info.tip_info.hex(),
            tip.ann_tip_block_no,
        )
        assert h.digests, "an accepted case is frozen with its digests"
        diff = compare_digests(h, ledger_digests(v.state))
        assert diff is None, diff
    else:
        assert (h.stage, v.stage) == ("tickThenApply", "tickThenApply")


PLUTUS_CASES = [
    (r["case"], r["pv"]) for r in boc.load_verdicts() if "PlutusFailure" in (r["err_text"] or "")
]


def test_the_plutus_cases_are_the_mis_flagged_failing_script() -> None:
    """The cases whose comparison waits on M7.8.10's message (PLU-1, conformance.toml)."""
    assert PLUTUS_CASES == [("flag_valid_script_fails", 10), ("flag_valid_script_fails", 11)]


@pytest.mark.parametrize(("case", "pv"), PLUTUS_CASES)
def test_vibe_gives_haskells_plutus_failure_but_its_message(case: str, pv: int) -> None:
    """While the ``PlutusFailure`` message is held (M7.8.10), all of the rest.

    :func:`test_vibe_gives_haskells_verdict` is a registered divergence for these
    cases (PLU-1): reading the message raises. Here: the verdict, the stage, the
    path and every failure's spine (``arguments=False``); every argument of the
    failure but the message (the ``IsPhase2Valid`` flag and the base64
    ``PlutusWithContext``, ``B64.encode (Plain.serialize' pwc)``,
    Alonzo/Rules/Utxos.hs:290, byte for byte), compared with Haskell's message put in
    vibe's place; and the message's first seven lines, the part vibe writes
    (``script_failure_header_lines``, ``explainPlutusEvaluationError``'s lines before
    ``show (pretty pwcArgs)``, cardano-ledger-core Plutus/Evaluate.hs:406-419).
    """
    import dataclasses

    from vibe.cardano.ledger.core.plutus.evaluate import script_failure_header_lines
    from vibe.cardano.ledger.eras.alonzo.rules.utxos import PlutusFailure

    h = boc.haskell_verdict(_haskell()[(case, pv)])
    v = _vibe(case, pv)
    diff = compare_verdicts(h, v, arguments=False)
    assert diff is None, diff
    assert (h.stage, v.stage) == ("tickThenApply", "tickThenApply")
    (text,) = haskell_failures(h.err_text or "")
    bte = _block_transition_error(v.exception)
    vtm = bte.failures[0]
    while type(vtm).__name__ != "ValidationTagMismatch":
        vtm = vtm.failure
    (pf,) = vtm.description.failures
    message = bytes.fromhex(haskell_atoms(text)[1]).decode("utf-8")
    with_haskells_message = dataclasses.replace(
        vtm,
        description=dataclasses.replace(
            vtm.description, failures=(PlutusFailure(message, pf.reconstruction),)
        ),
    )
    assert vibe_atoms(with_haskells_message) == haskell_atoms(text)
    # The message is still unread (lazy, PlutusFailure): its ScriptFailure is the closure's.
    held = pf._message
    assert callable(held) and held.__closure__ is not None
    (cell,) = held.__closure__
    header = "".join(line + "\n" for line in script_failure_header_lines(cell.cell_contents))
    assert message.startswith(header) and len(message) > len(header)


def test_the_strict_comparison_sees_a_wrong_argument() -> None:
    """One integer off in a failure's ``Mismatch`` is a difference (``arguments``)."""
    import dataclasses

    from vibe.cardano.ledger.core.base_types import Mismatch

    h = boc.haskell_verdict(_haskell()[("refs_block_over_by_one", 10)])
    v = _vibe("refs_block_over_by_one", 10)
    assert compare_verdicts(h, v) is None
    bte = _block_transition_error(v.exception)
    (f,) = bte.failures
    assert f.mismatch == Mismatch(1_048_577, 1_048_576)
    off = dataclasses.replace(f, mismatch=Mismatch(1_048_578, 1_048_576))
    object.__setattr__(bte, "failures", (off,))
    try:
        assert "arguments differ" in (compare_verdicts(h, v) or "")
    finally:
        object.__setattr__(bte, "failures", (f,))


def test_the_leaf_after_a_bare_nullary_argument_is_compared() -> None:
    """The oracle's path stops at ``UtxoFailure`` before ``InputSetEmptyUTxO``
    (``showSpine`` follows only a bracketed argument); the leaf comes from the failure's
    text, so a vibe path without it is a difference.
    """
    import dataclasses

    h = boc.haskell_verdict(_haskell()[("input_set_empty", 10)])
    assert h.err_path[-1] == "UtxoFailure"
    v = _vibe("input_set_empty", 10)
    assert v.err_path[-1] == "InputSetEmptyUTxO"
    assert compare_verdicts(h, v) is None
    short = dataclasses.replace(v, err_path=v.err_path[:-1])
    assert "error path differs" in (compare_verdicts(h, short) or "")


def test_a_text_literal_past_latin1_is_its_utf8() -> None:
    """``Show Text`` writes U+221E as ``\\8734``; vibe's ``str`` atoms are UTF-8."""
    assert haskell_atoms('PlutusFailure "(-\\8734 , +\\8734)" "QQ=="') == [
        "(-∞ , +∞)".encode().hex(),
        b"QQ==".hex(),
    ]
    assert vibe_atoms("(-∞ , +∞)") == ["(-∞ , +∞)".encode().hex()]


def test_the_strict_comparison_sees_the_phase2_flag() -> None:
    """``ValidationTagMismatch``'s ``IsPhase2Valid`` (Alonzo/Tx.hs:159-161) is an argument:
    a vibe failure with the flag flipped is a difference, though no hash or number changes.
    """
    import dataclasses

    h = boc.haskell_verdict(_haskell()[("flag_invalid_script_passes", 10)])
    assert "ValidationTagMismatch Phase2Invalid PassedUnexpectedly" in (h.err_text or "")
    v = _vibe("flag_invalid_script_passes", 10)
    assert compare_verdicts(h, v) is None
    bte = _block_transition_error(v.exception)
    (f,) = bte.failures
    path = [f]
    while dataclasses.is_dataclass(path[-1]) and hasattr(path[-1], "failure"):
        path.append(path[-1].failure)
    vtm = path[-1]
    assert type(vtm).__name__ == "ValidationTagMismatch" and vtm.is_valid is False
    flipped = dataclasses.replace(vtm, is_valid=True)
    for outer in reversed(path[:-1]):
        flipped = dataclasses.replace(outer, failure=flipped)
    object.__setattr__(bte, "failures", (flipped,))
    try:
        assert "arguments differ" in (compare_verdicts(h, v) or "")
    finally:
        object.__setattr__(bte, "failures", (f,))


def test_the_strict_comparison_sees_the_voter_kind() -> None:
    """``Voter``'s constructor (Conway/Governance/Procedures.hs:351-354) is an argument: the
    ``DRepVoter`` of ``VotersDoNotExist`` given as a ``CommitteeVoter`` over the same
    credential is a difference.
    """
    import dataclasses

    from vibe.cardano.ledger.eras.conway.governance.procedures import CommitteeVoter

    h = boc.haskell_verdict(_haskell()[("x2_control_valid", 10)])
    v = _vibe("x2_control_valid", 10)
    assert compare_verdicts(h, v) is None
    bte = _block_transition_error(v.exception)
    f = bte.failures[1]
    gov = f.failure.failure
    vdne = gov.failure
    (voter,) = vdne.voters
    assert type(voter).__name__ == "DRepVoter"
    other = dataclasses.replace(
        f,
        failure=dataclasses.replace(
            f.failure,
            failure=dataclasses.replace(
                gov,
                failure=dataclasses.replace(vdne, voters=(CommitteeVoter(voter.credential),)),
            ),
        ),
    )
    object.__setattr__(bte, "failures", (bte.failures[0], other, *bte.failures[2:]))
    try:
        assert "failure 1 arguments differ" in (compare_verdicts(h, v) or "")
    finally:
        object.__setattr__(bte, "failures", (bte.failures[0], f, *bte.failures[2:]))


def test_haskells_path_must_lead_to_its_first_failure() -> None:
    """The leaf read from the first failure's text replaces nothing Haskell's path names:
    a path whose wrappers are not the first failure's is a difference, not overwritten.
    """
    import dataclasses

    h = boc.haskell_verdict(_haskell()[("input_set_empty", 10)])
    at = h.err_path.index("BlockTransitionErrorInternal") + 1
    wrong = (*h.err_path[: at + 2], "ConwayGovFailure")
    assert "is not its first failure's" in (
        compare_verdicts(dataclasses.replace(h, err_path=wrong), _vibe("input_set_empty", 10))
        or ""
    )
