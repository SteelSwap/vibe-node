"""Ledger tx-rules system (S4a) adapters: Conway protocol-parameter JSON (m7.4.2).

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
"""

from __future__ import annotations

from decimal import Decimal

from golden_adapters._base import Adapter
from vibe.cardano.ledger.core import _aeson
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
