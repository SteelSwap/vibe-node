"""Genesis-file adapters (S4b, m7.4.18): the Shelley and Alonzo genesis JSON goldens.

Both Haskell checks are a decode followed by a comparison with a Haskell
example (``goldenTestJSON``,
vendor/cardano-ledger/eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/Serialisation/Golden/Genesis.hs:60-64;
``deserialized `shouldBe` Right expectedGenesis``,
vendor/cardano-ledger/eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs:222-228),
so the decode here does both: it decodes the file with vibe's ``FromJSON``
port and fails unless the value equals the ported example
(``tests/conformance/genesis_examples.py``). The check mode stays ``decode``
(:data:`vibe.tools.conformance.golden.DECODE_ONLY_KINDS`): nothing is
re-encoded, as in Haskell.
"""

from __future__ import annotations

from collections.abc import Callable

from genesis_examples import example_shelley_genesis, expected_alonzo_genesis, genesis_eq

from golden_adapters._base import Adapter
from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.eras.alonzo.genesis import alonzo_genesis_from_json
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.tools.oracle.types import GoldenCase, register_codec


def _decode_and_compare(
    decode: Callable[[object], object], example: Callable[[], object]
) -> Callable[[GoldenCase], object]:
    def dec(case: GoldenCase) -> object:
        value = a.decode_strict(case.data, decode)
        want = example()
        if not genesis_eq(value, want):
            raise AssertionError(f"{case.path}: decoded value differs from the Haskell example")
        return value

    return dec


def _no_encode(_value: object, case: GoldenCase) -> bytes:
    raise AssertionError(f"{case.kind} is decode-only")


register_codec(
    Adapter(
        kinds=frozenset({"shelley-suite/genesis-json"}),
        dec=_decode_and_compare(shelley_genesis_from_json, example_shelley_genesis),
        enc=_no_encode,
    )
)
register_codec(
    Adapter(
        kinds=frozenset({"alonzo-suite/genesis-json"}),
        dec=_decode_and_compare(alonzo_genesis_from_json, expected_alonzo_genesis),
        enc=_no_encode,
    )
)
