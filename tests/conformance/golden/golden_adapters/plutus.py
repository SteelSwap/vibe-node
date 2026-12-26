"""Plutus system (S5) adapter: the Conway ``translations.cbor`` golden (m7.5.9b, closes PLU-11).

Haskell's check is ``GoldenTranslation`` (cardano-ledger 8af7a3a9,
``eras/conway/impl/test/Test/Cardano/Ledger/Conway/GoldenTranslation.hs:32-36``
calling ``assertTranslationResultsMatchGolden @ConwayEra``,
``eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Translation/Golden.hs:46-81``):
decode every ``TranslationInstance``, recompute its ``TxInfo`` with
``mkPlutusTxInfo`` (``toPlutusTxInfoForPurpose`` with the generator's
``epochInfo``/``systemStart``) and ``assertEqual`` it with the stored
``tiResult``. It never re-encodes the file.

:func:`_dec_translations` does exactly that for the Conway golden: every one of the
100 instances (PlutusV1, V2 and V3) is translated by vibe
(:func:`vibe.cardano.ledger.eras.conway.tx_info.to_plutus_tx_info`) and its
``toData`` bytes must equal Haskell's ``serialise (toData tiResult)``, the pinned
11.2.4 oracle's ``plutus.tx_info_to_data`` answers frozen in the uplc fork's
``tests/golden/ledger_api_v1v2_1.71.0.0.golden.json`` (each answer's
``request_sha256`` is checked against the instance's ``tiResult`` bytes, and the
image id against :data:`~vibe.tools.oracle.ledger.PINNED_IMAGES`). ``toData`` is
injective on these types, so equal bytes are equal values; the uplc fork's own
tests decode ``tiResult`` (Generic ``Serialise``) into the V3 types and check
``fromData`` of the oracle's bytes gives back that value.

The corpus harness runs this kind as a ``round-trip``; as Haskell has no
re-encoding, :func:`_enc_translations` gives back the bytes the decode step
checked (the real check is the recompute). The kind-level gap
(``CHECK_GAPS["ledger/translations"]``) stays while the Alonzo and Babbage files
have no recompute (module 5.11, DEFER-LOW): those two raise
:class:`~vibe.tools.conformance.golden.MissingCodecError`, their registered
divergence.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from functools import cache
from pathlib import Path
from types import ModuleType

from golden_adapters._base import Adapter
from vibe.tools.conformance.golden import GoldenCheckError, MissingCodecError
from vibe.tools.oracle.ledger import is_pinned
from vibe.tools.oracle.types import GoldenCase, register_codec

ROOT = Path(__file__).resolve().parents[4]
READER = ROOT / "packages/vibe-cardano/tests/plutus/ledger/translation_instance.py"
FROZEN = ROOT / "vendor/uplc/tests/golden/ledger_api_v1v2_1.71.0.0.golden.json"


@cache
def _reader() -> ModuleType:
    """The plutus tests' ``translation_instance`` reader, loaded from its file."""
    spec = importlib.util.spec_from_file_location("vibe_golden_translation_instance", READER)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@cache
def _frozen() -> dict:
    return json.loads(FROZEN.read_text())


def _request_sha256(version: str, result: bytes) -> str:
    """The fork recorder's ``request_sha256`` of one ``tx_info_to_data`` case."""
    case = {"version": version, "tx_info": result.hex()}
    return hashlib.sha256(json.dumps(case, sort_keys=True).encode()).hexdigest()


def _dec_translations(case: GoldenCase) -> object:
    if case.era != "conway":
        raise MissingCodecError(
            f"{case.path}: the {case.era} TxInfo recompute is module 5.11's (DEFER-LOW)"
        )
    from vibe.cardano.core_types import encode_data
    from vibe.cardano.ledger.eras.conway import tx_info as conway

    reader = _reader()
    frozen = _frozen()
    if not is_pinned(frozen["oracle_image"]):
        raise GoldenCheckError(
            f"{FROZEN.name}: oracle image {frozen['oracle_image']} is not pinned"
        )
    instances = reader.read_instances(case.data, "conway")
    bad: list[str] = []
    for inst in instances:
        rec = frozen["tx_info"].get(inst.key)
        if rec is None or rec["request_sha256"] != _request_sha256(inst.version, inst.result):
            bad.append(f"{inst.key}: no frozen Haskell answer for this tiResult")
            continue
        info = conway.to_plutus_tx_info(inst.language, reader.ledger_tx_info(inst))
        if not hasattr(info, "to_data"):
            bad.append(f"{inst.key} ({inst.version}): vibe gives {info!r}, Haskell a TxInfo")
            continue
        answer = rec["answer"]
        if (
            answer.get("version") != inst.version
            or encode_data(info.to_data()).hex() != answer["data"]
        ):
            bad.append(f"{inst.key} ({inst.version}): TxInfo differs from tiResult")
    if bad:
        raise GoldenCheckError(
            f"{case.path}: {len(bad)} of {len(instances)}: " + "; ".join(bad[:5])
        )
    return case.data


def _enc_translations(value: object, _case: GoldenCase) -> bytes:
    return value  # type: ignore[return-value]


register_codec(
    Adapter(kinds=frozenset({"ledger/translations"}), dec=_dec_translations, enc=_enc_translations)
)
