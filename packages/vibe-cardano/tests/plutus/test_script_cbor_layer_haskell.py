"""The outer CBOR layer of a Plutus script, as plutus-ledger-api 1.71.0.0 reads it.

``isValidPlutus`` (cardano-ledger-core Plutus/Language.hs:237-238) is
``deserialiseScript`` (plutus-ledger-api SerialisedScript.hs:244-278), whose
``scriptCBORDecoder`` reads the script with cborg's ``decodeBytes``
(plutus-core Codec/Extras/SerialiseViaFlat.hs:28-32). ``decodeBytes`` takes
only a definite-length bytestring, so an indefinite-length one (``5f ... ff``)
is ``CBORDeserialiseError (DeserialiseFailureInfo {dfOffset = 0, dfReason =
ExpectedBytes})`` whatever its chunks hold, in every ledger language.

Each row's verdict and ``show`` text is the 11.2.4 ledger oracle's answer
(``infra/ledger-oracle``, op ``plutus.deserialise_script``, image m7.5.7 in
``vibe.tools.oracle.ledger.PINNED_IMAGES``) for the same bytes. The flat
program is ``(program 1.1.0 (con unit ()))``.

At the pinned uplc the core-types facade's ``deserialiseScript`` accepts the
indefinite-length rows (``docs/specs/gaps/plutus.md``, "the pinned uplc
accepts an indefinite-length outer script bytestring"); they are strict
xfails in ``tests/conformance/divergences/plutus.toml`` until module 5.10's
pin bump, which must delete those entries.
"""

from __future__ import annotations

import pytest

from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    decode_plutus_runnable,
    is_valid_plutus,
)

pytestmark = [pytest.mark.unit, pytest.mark.conformance]

EXPECTED_BYTES = (
    "CBORDeserialiseError (DeserialiseFailureInfo {dfOffset = 0, dfReason = ExpectedBytes})"
)

#: (name, ledger language, major protocol version, script hex, Haskell accepts, Haskell's show).
ROWS = [
    ("definite_v1", "PlutusV1", 10, "450101004981", True, None),
    ("definite_v3", "PlutusV3", 10, "450101004981", True, None),
    ("indefinite_one_chunk_v1", "PlutusV1", 10, "5f450101004981ff", False, EXPECTED_BYTES),
    ("indefinite_one_chunk_v2", "PlutusV2", 10, "5f450101004981ff", False, EXPECTED_BYTES),
    ("indefinite_one_chunk_v3", "PlutusV3", 10, "5f450101004981ff", False, EXPECTED_BYTES),
    ("indefinite_two_chunks_v1", "PlutusV1", 10, "5f41014401004981ff", False, EXPECTED_BYTES),
    ("indefinite_two_chunks_v3", "PlutusV3", 10, "5f41014401004981ff", False, EXPECTED_BYTES),
    ("indefinite_empty_v1", "PlutusV1", 10, "5fff", False, EXPECTED_BYTES),
]


@pytest.mark.parametrize(
    "ll, pv, script, ok, show", [r[1:] for r in ROWS], ids=[r[0] for r in ROWS]
)
def test_is_valid_plutus_matches_haskell(ll: str, pv: int, script: str, ok: bool, show) -> None:
    p = Plutus(Language[ll], PlutusBinary(bytes.fromhex(script)))
    assert is_valid_plutus(pv, p) is ok
    if not ok:
        # The constructor; the text (``show``) reaches no ledger rule: phase 1
        # reports MalformedScriptWitnesses with script hashes only.
        assert show.startswith("CBORDeserialiseError ")
        assert decode_plutus_runnable(pv, p).decoded.kind == "CBORDeserialiseError"
