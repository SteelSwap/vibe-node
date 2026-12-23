"""Every consensus and ledger golden file through vibe's codecs (m7.0.4, closes EVID-5).

One test per file of the committed manifest (``corpus.sha256``), checked by
:func:`vibe.tools.conformance.golden.check_codec_case`: decode, byte-identical
re-encode (``encode example == golden``, ouroboros-consensus
Test/Util/Serialisation/Golden.hs:93-192; cardano-ledger
Test/Cardano/Ledger/Binary/Golden.hs:179-225) and, for ``GenTxId_*`` and
``hashtx.hex``, the original-bytes hash of the paired value. A case vibe
cannot pass yet is a strict xfail in ``tests/conformance/divergences/``; the
per-kind status is in docs/development/test-matrix.md. A file no Haskell
test reads (``UNREAD``) is SKIPPED with the reason, never passing.
"""

from __future__ import annotations

import pytest
from golden_support import CODEC_PARAMS, REPO, require_file

from vibe.tools.conformance.golden import check_codec_case

pytestmark = pytest.mark.golden


@pytest.mark.parametrize("case_id", CODEC_PARAMS)
def test_golden(case_id: str) -> None:
    require_file(case_id)
    check_codec_case(case_id, REPO)
