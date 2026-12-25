"""``verifyHeaderIntegrity`` (m7.3.8b) against the frozen gen-header verdicts (m7.0.10c).

The gen-header vectors (``tests/conformance/vectors/consensus/gen-header/``,
``test_genheader_vectors.py``) are 7,000 Praos headers Haskell's generator
made and Haskell's ``validate`` judged with ``doValidateKESSignature`` then
``doValidateVRFSignature`` (``Cardano/Tools/Headers.hs:80-112``). Haskell's
``doValidateKESSignature`` (ouroboros-consensus-protocol
``Ouroboros/Consensus/Protocol/Praos.hs:626-671`` at 88ae3dbc) checks, in this
order, the KES-period window (``KESBeforeStartOCERT``, ``KESAfterEndOCERT``),
the opcert's cold signature (``InvalidSignatureOCERT``), then
``verifySignedKES () vk_hot t hvSigned hvSignature`` with ``t = kp - c0``
(``InvalidKesSignatureOCERT``), then the counters. Inside the window that is
exactly ``verifyHeaderIntegrity`` (``Shelley/Protocol/Praos.hs:80-96``), so a
verdict tells what Haskell's ``verifyHeaderIntegrity`` returns:

* ``NoMutation`` (accepted), ``MutateCounterOver1`` and ``MutateCounterUnder``
  (rejected only after the KES check passed): **true**;
* ``MutateKESKey`` (``InvalidKesSignatureOCERT``: the window and the cold
  signature passed, the KES signature did not): **false**.

The other three mutations stop before the KES check, so their verdicts say
nothing about it; the ``verify_header_integrity`` oracle op answers those
(``test_envelope_oracle.py``, live against the pinned e3 image).
"""

from __future__ import annotations

from collections import Counter

import pytest

from vibe.cardano.binary.decoding import MAX_VERSION, decode_full_decoder
from vibe.cardano.consensus.shelley.integrity import verify_header_integrity
from vibe.cardano.protocol.praos.header import decode_header
from vibe.tools.oracle.genheader import EXPECTED_ERROR
from vibe.tools.oracle.genheader_vectors import (
    OUT_DIR,
    PER_MUTATION,
    read_files,
    samples_from_files,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

#: What each Haskell verdict implies for ``verifyHeaderIntegrity``.
IMPLIED = {
    "NoMutation": True,
    "MutateCounterOver1": True,
    "MutateCounterUnder": True,
    "MutateKESKey": False,
}


def test_the_implied_verdicts_are_the_expected_errors() -> None:
    """The mutations read here are the ones whose ``expectedError`` comes at or after the KES check."""
    assert EXPECTED_ERROR["NoMutation"] is None
    assert EXPECTED_ERROR["MutateKESKey"] == "InvalidKesSignatureOCERT"
    assert EXPECTED_ERROR["MutateCounterOver1"] == "CounterOverIncrementedOCERT"
    assert EXPECTED_ERROR["MutateCounterUnder"] == "CounterTooSmallOCERT"


def test_header_integrity_agrees_with_haskells_kes_verdicts() -> None:
    content, _ = read_files(OUT_DIR)
    samples = samples_from_files(content, "samples")
    seen: Counter[str] = Counter()
    wrong = []
    for i, s in enumerate(samples):
        if s.mutation not in IMPLIED:
            continue
        seen[s.mutation] += 1
        # decodeFullAnnotator testVersion "Header" decCBOR (Praos/Header.hs:303-307).
        h = decode_full_decoder(MAX_VERSION, "Header", decode_header, s.header)
        if verify_header_integrity(s.context.praos_slots_per_kes_period, h) != IMPLIED[s.mutation]:
            wrong.append((i, s.mutation))
    assert seen == dict.fromkeys(IMPLIED, PER_MUTATION)
    assert not wrong, f"{len(wrong)} disagree, first: {wrong[:5]}"
