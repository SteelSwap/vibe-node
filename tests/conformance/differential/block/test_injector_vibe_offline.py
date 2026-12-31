"""vibe against the Haskell victim's answers to the crafted-header injector, offline (M7.3.8f, G17).

The first injector run (``infra/devnet/results/m7.3.8-injector``, a fresh
cardano-node 11.2.4 per case) recorded what Haskell did with every case of
``tests/conformance/vectors/injector/cases.json``: the error constructor its
log named, its tip at the end and whether it fetched the crafted block. Until
the vibe victim runs the same cases live (PC-C, after the C2 cutover), this is
the strict comparison of vibe's library checks with those answers:
:mod:`vibe.tools.conformance.injector_offline` serves the same bytes through
vibe's chain-sync codec, the chain-sync client's ``validateHeader`` on the
forecast ledger view, the block-fetch client's point and ``blockMatchesHeader``
checks and ChainSel's ``tickThenApply``, and each case must agree with Haskell
on:

* the verdict, and the block rejected (the first crafted one);
* the stage (decode, header, fetch or ledger) and hence whether the crafted
  block was fetched (Haskell's ``invalid_block_fetched``);
* the error constructor Haskell's log named;
* the tip afterwards (its hash);
* where the run's README records them, the error's fields
  (``UnexpectedBlockNo (BlockNo 5) (BlockNo 1005)``) and the decoder's offset
  and reason (``DeserialiseFailure 856 "SigKES (SumKES ...``).

A disagreement is a conformance finding: it is marked a strict xfail naming the
Haskell site and recorded in ``docs/specs/gaps/consensus.md``, never loosened.
Chain-sync client state that the library check does not model (a repeated
header, a rollback, the in-future check) is M7.7.13's (VNODE-574); none of this
run's cases needs it.
"""

from __future__ import annotations

import dataclasses as dc
import json
from collections import Counter
from typing import Any

import pytest

from vibe.tools.conformance import injector_cases as C
from vibe.tools.conformance.blockdiff import LedgerSinkState
from vibe.tools.conformance.injector_offline import (
    RESULTS,
    RESULTS_C,
    STAGES,
    HaskellInjectorAnswer,
    OfflineVerdict,
    default_judge,
    haskell_answers,
)
from vibe.tools.devnet.injector import CaseFile

pytestmark = pytest.mark.conformance

ANSWERS = haskell_answers()
#: The M7.3.8c two-victim run's Haskell answers, for every case vibe's offline
#: judge can serve: a plain chain (no phases, repeats or extra holds, which need
#: chain-sync client state and chain selection, M7.7.13) with a frozen verdict
#: (not ``observe``).
ANSWERS_C = {
    n: h
    for n, h in haskell_answers(RESULTS_C).items()
    if not CaseFile.load(C.OUT).cases[n].scripted
    and CaseFile.load(C.OUT).cases[n].verdict != "observe"
}
RUNS = {"m7.3.8": ANSWERS, "m7.3.8c": ANSWERS_C}

#: The error fields the run's README records from the victim's log (its table,
#: ``infra/devnet/results/m7.3.8-injector/README.md``): the text, and what vibe
#: must give for it.
LOGGED_TEXT = {
    "rs_block_no": "`HeaderEnvelopeError (UnexpectedBlockNo (BlockNo 5) (BlockNo 1005))`",
    "kes_sig_truncated": 'chain-sync codec `DeserialiseFailure 856 "SigKES (SumKES ...`',
}


@pytest.fixture(autouse=True)
def _node_codecs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts from the node's N2N codecs, whatever ran before it in the process.

    The golden adapter (``tests/conformance/golden/golden_adapters/serialization.py``)
    installs its own Shelley-based header decoders when it is imported, and
    ``register_header_decoders`` refuses to replace a decoder it did not install.
    So when a golden test ran first in the same xdist worker, building the judge
    raised ``a header decoder for era 1 is already registered``. Here the
    registries go back to their defaults, the node's ledger decoders are
    installed (what ``node.n2n_apps`` does), and monkeypatch puts the other
    module's registration back afterwards.
    """
    from vibe.cardano.ledger.eras.block import (
        register_block_decoders,
        register_header_decoders,
    )
    from vibe.cardano.serialization import cardano_block as cb

    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    register_header_decoders()
    register_block_decoders()


def _cases() -> CaseFile:
    return CaseFile.load(C.OUT)


def _run(name: str) -> OfflineVerdict:
    return default_judge().run(_cases().cases[name])


@pytest.mark.parametrize("run", sorted(RUNS))
def test_every_answer_is_a_case_haskell_passed(run: str) -> None:
    """Each run's answers: each one a case of the file, as the run judged it."""
    cases = _cases().cases
    answers = RUNS[run]
    summary = json.loads(
        ((RESULTS if run == "m7.3.8" else RESULTS_C) / "summary.json").read_text()
    )
    if run == "m7.3.8":
        assert len(answers) == 21
        assert set(summary["detail"]) == set(answers)
    else:
        # The first run's 21, and the three plain chains M7.3.8c added.
        assert set(answers) == set(ANSWERS) | {
            "foreign_tx_ledger",
            "wrong_era_header",
            "wrong_era_block",
        }
        assert set(answers) <= set(summary["detail"])
    for name, h in answers.items():
        assert name in cases, name
        assert h.passed, name
        c = cases[name]
        assert h.constructors == c.needles, name
        assert h.stage == c.stage, name
        assert h.tip == c.expect_tip.hash, name
        assert h.fetched == (h.stage in ("fetch", "ledger")), name


def _constructor(v: OfflineVerdict) -> str:
    """The constructor Haskell's log needle names: the innermost one, except at the ledger.

    At the ledger stage the needle is the BBODY rule's failure (``LedgersFailure``,
    ``WrongBlockBodySizeBBODY``: the constructor inside ``BlockTransitionError``),
    because the run's log needles name that level; so vibe's constructor there is
    the one that follows ``BlockTransitionErrorInternal`` in its error path.
    """
    if v.stage != "ledger":
        return v.constructor
    path = v.err_path
    i = (
        path.index("BlockTransitionErrorInternal")
        if "BlockTransitionErrorInternal" in path
        else -1
    )
    return path[i + 1] if 0 <= i < len(path) - 1 else v.constructor


def _differences(name: str, h: HaskellInjectorAnswer, v: OfflineVerdict) -> list[str]:
    case = _cases().cases[name]
    out = []
    haskell_accepts = not h.constructors
    if v.accepted != haskell_accepts:
        out.append(
            f"verdict: Haskell {'adopts' if haskell_accepts else 'rejects'}, "
            f"vibe {'adopts' if v.accepted else f'rejects ({v.stage} {v.constructor})'}"
        )
    if v.tip != h.tip:
        out.append(f"tip: Haskell {h.tip.hex()[:16]}, vibe {v.tip.hex()[:16]}")
    if not haskell_accepts:
        if v.rejected_at != case.first_invalid:
            out.append(f"rejected block: Haskell #{case.first_invalid}, vibe #{v.rejected_at}")
        if v.stage != h.stage:
            out.append(f"stage: Haskell {h.stage}, vibe {v.stage} ({v.err_path})")
        if (_constructor(v),) != h.constructors:
            out.append(
                f"constructor: Haskell {h.constructors}, vibe {_constructor(v)} ({v.err_path})"
            )
        if v.fetched != h.fetched:
            out.append(f"fetched: Haskell {h.fetched}, vibe {v.fetched}")
    return out


@pytest.mark.parametrize(("run", "name"), [(r, n) for r in sorted(RUNS) for n in sorted(RUNS[r])])
def test_vibe_gives_haskells_answer(run: str, name: str) -> None:
    """The verdict, rejected block, stage, constructor, fetch and tip are Haskell's."""
    diff = _differences(name, RUNS[run][name], _run(name))
    assert not diff, f"{name}: " + "; ".join(diff)


def test_logged_fields_are_the_readmes() -> None:
    readme = (RESULTS / "README.md").read_text()
    for name, text in LOGGED_TEXT.items():
        assert f"| `{name}` | {text} |" in readme, name


def test_unexpected_block_no_fields() -> None:
    """``UnexpectedBlockNo expected actual`` (HeaderValidation.hs:263-266, raised at :380)."""
    v = _run("rs_block_no")
    assert v.err_path == ("HeaderEnvelopeError", "UnexpectedBlockNo")
    inner = v.error.error  # type: ignore[union-attr]  # HeaderError's HeaderEnvelopeError
    assert (inner.expected, inner.actual) == (5, 1005)


def test_truncated_kes_signature_offset_and_reason() -> None:
    """The chain-sync message's ``DeserialiseFailure offset reason`` (cborg), as Haskell logged it."""
    v = _run("kes_sig_truncated")
    assert v.stage == "decode"
    assert v.error.offset == 856  # type: ignore[union-attr]
    assert v.error.message.startswith("SigKES (SumKES")  # type: ignore[union-attr]


def test_every_stage_is_exercised() -> None:
    """The comparison is not vacuous: adoptions and rejections at all four stages."""
    got = Counter(_run(n).stage or "adopted" for n in ANSWERS)
    assert set(got) == {"adopted", *STAGES}
    assert got == {"adopted": 3, "decode": 1, "header": 14, "fetch": 2, "ledger": 1}
    new = Counter(_run(n).stage for n in set(ANSWERS_C) - set(ANSWERS))
    assert new == {"header": 1, "fetch": 1, "ledger": 1}


def test_the_wrong_era_header_is_served_in_its_envelope() -> None:
    """The chain-sync message carries the block's ``header_era`` (Babbage's 5 here), as the injector sends it.

    Served in Conway's envelope the same bytes are ``control``'s block 5, so a
    judge that ignored the era (in the message or in its memo key) would adopt
    it after ``control`` and miss ``HardForkEnvelopeErrWrongEra``
    (HardFork/Combinator/Ledger.hs:391-404).
    """
    judge = default_judge()
    assert judge.run(_cases().cases["control"]).accepted  # the same bytes, Conway's envelope
    v = judge.run(_cases().cases["wrong_era_header"])
    assert v.err_path == (
        "HeaderEnvelopeError",
        "OtherHeaderEnvelopeError",
        "HardForkEnvelopeErrWrongEra",
    )


def test_a_scripted_case_is_refused() -> None:
    """A phased case is not a plain chain: the judge refuses it rather than guess."""
    with pytest.raises(ValueError, match="scripted"):
        default_judge().run(_cases().cases["fork_switch_depth3"])


def test_a_swapped_body_is_judged_after_its_honest_block() -> None:
    """The judge's memo is keyed by the blocks' bytes, not their header hashes.

    ``body_swap`` serves the honest block 5's header (same hash) with another
    body; judged after ``control`` in the same process, it must still be refused.
    """
    judge = default_judge()
    assert judge.run(_cases().cases["control"]).accepted
    v = judge.run(_cases().cases["body_swap"])
    assert (v.stage, v.constructor) == ("fetch", "BlockFetchProtocolFailureInvalidBody")


# ---------------------------------------------------------------------------
# M7.3.8j: the envelope's size checks in ChainSel's ExtLedgerState apply
# ---------------------------------------------------------------------------
#
# The strict judge's rs_block_size finding (Haskell BlockSizeTooLarge, vibe
# WrongBlockBodySizeBBODY) is a stage difference, not an order bug in the
# ExtLedgerState apply. Haskell's ChainSync client runs validateHeader on the
# header (checkValid, MiniProtocol/ChainSync/Client.hs:1914-1933; the envelope
# validateEnvelope, HeaderValidation.hs:377-389, then Praos's envelopeChecks,
# Shelley/Protocol/Praos.hs:59-75 and EnvelopeChecks.hs:82-91) and never fetches
# the block (the run's invalid_block_fetched is false). ChainSel's apply of the
# same block, had it reached the ChainDB, runs the ledger rules first
# (applyHelper, Ledger/Extended.hs:288-302): BBODY's WrongBlockBodySizeBBODY,
# the actual body size against the header's claim (validateBlockBodySize,
# Shelley/Rules/Bbody.hs:251-272, which Alonzo/Rules/Bbody.hs:197 runs for
# Conway), comes before any envelope check. vibe's live chain-sync client validates no
# header before M7.7.13 (UnvalidatedHeaderChecks), so its block reached ChainSel.


def _innermost(e: Any) -> Any:
    """Follow the ``error`` fields of a wrapped validation error to its innermost value."""
    while hasattr(e, "error"):
        e = e.error
    return e


def _with_limits(st: LedgerSinkState, **pparams: int) -> LedgerSinkState:
    """``st`` with the current Conway protocol parameters' fields replaced.

    ``cpp_max_b_b_size`` and ``cpp_max_b_h_size`` are the ``maxBlockBodySize``
    and ``maxBlockHeaderSize`` the ledger view carries into the envelope check
    (``plvMaxBodySize``, ``plvMaxHeaderSize``: ``protocolLedgerView`` of
    ``LedgerSupportsProtocol (ShelleyBlock (Praos crypto) era)``, which reads
    ``ppMaxBBSizeL`` and ``ppMaxBHSizeL`` of the ticked state's current
    protocol parameters, Shelley/Ledger/SupportsProtocol.hs:86-98 of
    ouroboros-consensus-cardano).
    The BBODY rule reads neither (Shelley/Rules/Bbody.hs, Conway/Rules/Bbody.hs).
    """
    ext = st.ext
    hf = ext.ledger_state
    cur = hf.current
    sls = cur.current_state
    nes = sls.shelley_ledger_state
    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    gov = us.utxos_gov_state
    gov2 = dc.replace(gov, cgs_cur_pparams=dc.replace(gov.cgs_cur_pparams, **pparams))
    nes2 = dc.replace(
        nes,
        nes_es=dc.replace(
            es, es_l_state=dc.replace(ls, ls_utxo_state=dc.replace(us, utxos_gov_state=gov2))
        ),
    )
    hf2 = dc.replace(
        hf, current=dc.replace(cur, current_state=dc.replace(sls, shelley_ledger_state=nes2))
    )
    return dc.replace(st, ext=dc.replace(ext, ledger_state=hf2))


def _sizes(case: str, index: int) -> tuple[int, int]:
    """Praos's ``headerSize`` (the header's original bytes) and the body size the header claims."""
    from vibe.cardano.protocol.praos.header import header_size

    b = _cases().cases[case].blocks[index]
    hdr = default_judge()._decode_header(b, [[b.slot, b.hash], b.block_no])
    raw = hdr.header.shelley_header_raw
    return header_size(raw), raw.body.body_size


ENVELOPE_PATH = (
    "ExtValidationErrorHeader",
    "HeaderEnvelopeError",
    "OtherHeaderEnvelopeError",
    "HardForkEnvelopeErrFromEra",
    "conway",
)
BBODY_PATH = (
    "ExtValidationErrorLedger",
    "HardForkLedgerErrorFromEra",
    "conway",
    "BlockTransitionErrorInternal",
    "WrongBlockBodySizeBBODY",
)


def test_rs_block_size_is_the_chain_sync_stages_and_chainsels_is_bbody() -> None:
    """``rs_block_size``: ``BlockSizeTooLarge`` at the header stage, BBODY's class in ChainSel.

    The header claims 65537 bytes of body (``maxBlockBodySize`` 65536 + 1) over
    an empty 4-byte body. In chain-sync order (Haskell's stage) vibe's library
    gives ``BlockSizeTooLarge 65537 65536``, the live Haskell victim's
    constructor; ChainSel's ``ExtLedgerState`` apply of the same block on the
    same parent gives the ledger's ``WrongBlockBodySizeBBODY`` (supplied 4,
    expected 65537), as ``applyHelper`` would: the ledger runs first.
    """
    from vibe.cardano.consensus.shelley.block import BlockSizeTooLarge

    case = _cases().cases["rs_block_size"]
    v = _run("rs_block_size")
    assert (v.rejected_at, v.stage) == (5, "header")
    assert _innermost(v.error) == BlockSizeTooLarge(65537, 65536)

    judge = default_judge()
    r = judge.ext_ledger_apply(judge.state_before(case, 5), case.blocks[5].raw)
    assert not r.accepted
    assert r.err_path == BBODY_PATH
    assert r.failures == (("WrongBlockBodySizeBBODY",),)
    (failure,) = _innermost(r.exception).failures
    assert (failure.mismatch.supplied, failure.mismatch.expected) == (4, 65537)


@pytest.mark.parametrize(
    "limits",
    [
        pytest.param({}, id="as-is"),
        pytest.param({"cpp_max_b_b_size": 70_000}, id="envelope-passes"),
        pytest.param({"cpp_max_b_h_size": 100}, id="header-size-too"),
    ],
)
def test_chainsel_runs_bbody_before_the_envelope(limits: dict[str, int]) -> None:
    """A body-size mismatch is BBODY's in ChainSel, whether the envelope passes or fails.

    ``applyHelper`` runs the ledger first and returns its failure without
    looking at the header (Ledger/Extended.hs:288-294); ``validateHeader``
    (:295-302) only sees a block the ledger accepted. So the class does not
    depend on the size limits, which only the envelope reads.
    """
    case = _cases().cases["rs_block_size"]
    judge = default_judge()
    st = _with_limits(judge.state_before(case, 5), **limits)
    r = judge.ext_ledger_apply(st, case.blocks[5].raw)
    assert (r.accepted, r.err_path) == (False, BBODY_PATH)


def test_an_honest_body_over_the_limit_is_block_size_too_large_in_chainsel() -> None:
    """A body larger than ``maxBlockBodySize`` with an honest size claim: ``BlockSizeTooLarge``.

    BBODY has no size limit of its own (it compares the body with the
    header's claim only), so the ledger accepts the block and ``validateHeader``
    refuses it in Praos's ``envelopeCheck`` (``ehvBodySize <= ccMaxBBSize``,
    EnvelopeChecks.hs:89-91): ``ExtValidationErrorHeader``. The limit is lowered
    below ``control``'s honest block 5 rather than the body grown past 65536,
    which would need 64 KiB of valid transactions; at the limit it is adopted.
    """
    from vibe.cardano.consensus.shelley.block import BlockSizeTooLarge

    case = _cases().cases["control"]
    _, body = _sizes("control", 5)
    judge = default_judge()
    parent = judge.state_before(case, 5)
    r = judge.ext_ledger_apply(_with_limits(parent, cpp_max_b_b_size=body - 1), case.blocks[5].raw)
    assert (r.accepted, r.err_path) == (False, (*ENVELOPE_PATH, "BlockSizeTooLarge"))
    assert _innermost(r.exception) == BlockSizeTooLarge(body, body - 1)
    ok = judge.ext_ledger_apply(_with_limits(parent, cpp_max_b_b_size=body), case.blocks[5].raw)
    assert ok.accepted


def test_a_header_over_the_limit_is_header_size_too_large_in_chainsel() -> None:
    """``headerSize`` over ``maxBlockHeaderSize``: ``HeaderSizeTooLarge`` (EnvelopeChecks.hs:86-88).

    ``headerSize`` is the header's original byte length (``originalBytesSize``);
    the check is ``<=``, so a header exactly at the limit is adopted.
    """
    from vibe.cardano.consensus.shelley.block import HeaderSizeTooLarge

    case = _cases().cases["control"]
    size, _ = _sizes("control", 5)
    judge = default_judge()
    parent = judge.state_before(case, 5)
    r = judge.ext_ledger_apply(_with_limits(parent, cpp_max_b_h_size=size - 1), case.blocks[5].raw)
    assert (r.accepted, r.err_path) == (False, (*ENVELOPE_PATH, "HeaderSizeTooLarge"))
    assert _innermost(r.exception) == HeaderSizeTooLarge(size, size - 1)
    assert judge.ext_ledger_apply(
        _with_limits(parent, cpp_max_b_h_size=size), case.blocks[5].raw
    ).accepted


def test_the_header_size_is_checked_before_the_body_size() -> None:
    """Both limits broken: ``HeaderSizeTooLarge``, the earlier ``unless`` (EnvelopeChecks.hs:86-91)."""
    case = _cases().cases["control"]
    size, body = _sizes("control", 5)
    judge = default_judge()
    st = _with_limits(
        judge.state_before(case, 5), cpp_max_b_h_size=size - 1, cpp_max_b_b_size=body - 1
    )
    r = judge.ext_ledger_apply(st, case.blocks[5].raw)
    assert r.err_path == (*ENVELOPE_PATH, "HeaderSizeTooLarge")
