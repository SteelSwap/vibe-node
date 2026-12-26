"""Ledger tx-rules system (S4a) adapters: Conway protocol-parameter JSON (m7.4.2) and
the Alonzo test-suite JSON goldens (m7.4.6).

* ``pparams.json`` is decode-only in Haskell: ``goldenJsonPParamsSpec`` checks
  that ``eitherDecodeFileStrict @(PParams era)`` succeeds
  (cardano-ledger libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/JSON.hs:70-76);
  the file is hand-written (compact separators, non-canonical numbers), so
  there is nothing to re-encode against.
* ``pparams-update.json`` is ``encodePretty ppu <> "\\n"`` for a seeded
  ``arbitrary`` ``PParamsUpdate`` (JSON.hs:78-87). vibe decodes it and
  re-encodes it with ``PParamsUpdate.to_json`` and :func:`_aeson.dumps`
  (aeson's number spelling). ``encodePretty`` prints the ``toJSON`` *Value*,
  whose objects are ``KeyMap``s and so come out in key order (not the
  ``toEncoding`` field order), hence :func:`_sorted`; :func:`pretty` then lays
  the text out as aeson-pretty's ``defConfig`` does (4-space indent,
  ``"key": value``, empty containers as ``{}``/``[]``, and numbers beyond
  ±1.0e19 in ``Exponent`` form, aeson-pretty's ``fromNumber`` for its default
  ``Generic`` number format; aeson-pretty is not vendored, the rule is checked
  by this golden).

Only Conway has vibe types; the other eras' JSON has no vibe codec (the case
fails, as a registered divergence).

The ``alonzo-suite/json`` kind (Alonzo/Golden.hs:190-220, cardano-ledger
eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs) is
``goldenForToJSON``: ``encodePretty value <> "\\n"`` against the file
(cardano-ledger-core testlib Test/Cardano/Ledger/Common.hs:172-257).
``ValidityInterval.json`` and ``IsValid.json`` are ``aesonGoldenSpec`` (also
``FromJSON``): vibe decodes them with the ``FromJSON`` instances and
re-encodes. ``FailureDescription.json`` and ``TagMismatchDescription.json`` are
``itGoldenToJSON`` (``ToJSON`` only, no ``FromJSON`` instance): the value is
Haskell's example, ported, and only its ``toJSON`` is compared.
"""

from __future__ import annotations

from decimal import Decimal

from golden_adapters._base import Adapter
from vibe.cardano.ledger.core import _aeson
from vibe.cardano.ledger.eras.allegra.scripts import (
    ValidityInterval,
    validity_interval_from_json,
    validity_interval_to_json,
)
from vibe.cardano.ledger.eras.alonzo.rules.utxos import (
    FailedUnexpectedly,
    PassedUnexpectedly,
    PlutusFailure,
    failure_description_to_json,
    tag_mismatch_description_to_json,
)
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams, PParamsUpdate
from vibe.tools.oracle.types import GoldenCase, register_codec


def pretty(compact: str) -> str:
    """Re-lay compact JSON text the way aeson-pretty's ``defConfig`` prints it."""
    out: list[str] = []
    depth = 0
    i, n = 0, len(compact)
    while i < n:
        ch = compact[i]
        if ch == '"':
            j = i + 1
            while compact[j] != '"':
                j += 2 if compact[j] == "\\" else 1
            out.append(compact[i : j + 1])
            i = j + 1
            continue
        if ch in "{[":
            close = "}" if ch == "{" else "]"
            if compact[i + 1] == close:
                out.append(ch + close)
                i += 2
                continue
            depth += 1
            out.append(ch + "\n" + "    " * depth)
        elif ch in "}]":
            depth -= 1
            out.append("\n" + "    " * depth + ch)
        elif ch == ",":
            out.append(",\n" + "    " * depth)
        elif ch == ":":
            out.append(": ")
        elif ch == "-" or ch.isdigit():
            j = i
            while j < n and compact[j] in "-+.eE0123456789":
                j += 1
            out.append(_number(compact[i:j]))
            i = j
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _number(text: str) -> str:
    """aeson-pretty ``Generic``: ``Exponent`` form beyond ±1.0e19, else aeson's text."""
    v = Decimal(text)
    if abs(v) <= Decimal("1e19"):
        return text
    sign, digits, exp = v.normalize().as_tuple()
    ds = "".join(map(str, digits))
    e10 = len(ds) - 1 + int(exp)
    mantissa = ds[0] + "." + (ds[1:] or "0")
    return ("-" if sign else "") + f"{mantissa}e{e10}"


def _sorted(v: object) -> object:
    if isinstance(v, dict):
        return {k: _sorted(v[k]) for k in sorted(v)}
    if isinstance(v, list):
        return [_sorted(x) for x in v]
    return v


def _require_conway(case: GoldenCase) -> None:
    if case.era != "conway":
        raise NotImplementedError(f"no vibe PParams type for the {case.era} era")


def _dec_pparams(case: GoldenCase) -> object:
    _require_conway(case)
    return ConwayPParams.from_json(_aeson.loads(case.data))


def _dec_ppu(case: GoldenCase) -> object:
    _require_conway(case)
    return PParamsUpdate.from_json(_aeson.loads(case.data))


def _enc_json(value: object, _case: GoldenCase) -> bytes:
    return (pretty(_aeson.dumps(_sorted(value.to_json()))) + "\n").encode()  # type: ignore[attr-defined]


register_codec(Adapter(kinds=frozenset({"ledger/pparams-json"}), dec=_dec_pparams, enc=_enc_json))
register_codec(
    Adapter(kinds=frozenset({"ledger/pparams-update-json"}), dec=_dec_ppu, enc=_enc_json)
)


# ---------------------------------------------------------------------------
# alonzo-suite/json (m7.4.6)
# ---------------------------------------------------------------------------


def _example_failure() -> PlutusFailure:
    """``PlutusFailure "A description" "A reconstruction"`` (Alonzo/Golden.hs:215-216)."""
    return PlutusFailure("A description", b"A reconstruction")


def _is_phase2_valid_from_json(v: object) -> bool:
    """``FromJSON IsPhase2Valid``: ``toIsPhase2Valid <$> parseJSON`` of a ``Bool``
    (Alonzo/Tx.hs:193-194); vibe carries the flag as the ``Bool``.
    """
    if not isinstance(v, bool):
        raise ValueError("IsPhase2Valid: expected Bool")
    return v


def _name(case: GoldenCase) -> str:
    return case.path.rsplit("/", 1)[-1]


def _dec_alonzo_json(case: GoldenCase) -> object:
    name = _name(case)
    if name == "ValidityInterval.json":
        # aesonGoldenSpec of [ValidityInterval] (Golden.hs:193-210): FromJSON [a].
        return [validity_interval_from_json(o) for o in _aeson.loads(case.data)]
    if name == "IsValid.json":
        # aesonGoldenSpec of [Phase2Valid, Phase2Invalid] (Golden.hs:211-214).
        return [_is_phase2_valid_from_json(v) for v in _aeson.loads(case.data)]
    if name == "FailureDescription.json":
        return _example_failure()
    if name == "TagMismatchDescription.json":
        # Golden.hs:217-220.
        return [PassedUnexpectedly(), FailedUnexpectedly((_example_failure(),))]
    raise NotImplementedError(f"no vibe JSON codec for {name}")


def _to_json(value: object) -> object:
    if isinstance(value, list):
        return [_to_json(v) for v in value]
    if isinstance(value, bool):
        return value  # ToJSON IsPhase2Valid = toJSON . isPhase2Valid (Alonzo/Tx.hs:189-191)
    if isinstance(value, ValidityInterval):
        return validity_interval_to_json(value)
    if isinstance(value, PlutusFailure):
        return failure_description_to_json(value)
    if isinstance(value, PassedUnexpectedly | FailedUnexpectedly):
        return tag_mismatch_description_to_json(value)
    raise TypeError(f"no ToJSON for {type(value).__name__}")


def _enc_alonzo_json(value: object, _case: GoldenCase) -> bytes:
    return (pretty(_aeson.dumps(_sorted(_to_json(value)))) + "\n").encode()


register_codec(
    Adapter(kinds=frozenset({"alonzo-suite/json"}), dec=_dec_alonzo_json, enc=_enc_alonzo_json)
)
