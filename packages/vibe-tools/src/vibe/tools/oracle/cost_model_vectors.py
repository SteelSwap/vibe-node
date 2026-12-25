"""Freeze Haskell's answers on cost models, language views and Plutus script checks (m7.5.8).

Three groups of rows, all answered by the pinned 11.2.4 ledger oracle
(infra/ledger-oracle; cardano-ledger-core 1.23, cardano-ledger-conway 1.24):

``cost_models_json``
    The ``costModels`` of the cardano-ledger ``pparams.json`` goldens
    (``eras/{alonzo,babbage,conway}/impl/golden/pparams.json``) given to the
    ``encode`` op as JSON: Haskell's ``parseJSON`` (``parseCostModels True []``,
    CostModels.hs:204-237) then ``serialize' version`` of
    ``encCBOR . flattenCostModels`` (CostModels.hs:548-549) and ``toJSON``.
``cost_models_cbor``
    Hand-built ``Map Word8 [Int64]`` bytes given to the ``encode`` op as CBOR,
    at versions on both sides of 9: ``decodeCostModels`` (CostModels.hs:383-409:
    ``decodeCostModelsFailing`` with exact V1/V2 counts before 9,
    ``decodeCostModelsLenientLazy`` from 9) accepts or rejects each one; an
    accepted value is re-encoded.
``script_integrity``
    Conway transactions that mint with PlutusV1/V2/V3 always-succeeding
    policies, applied to the devnet snapshot of the apply_tx vectors
    (``tests/conformance/vectors/ledger/devnet-conway``, protocol version 10,
    cost models for V1, V2 and V3) with a deliberately wrong
    ``script_data_hash``. Haskell's ``ppViewHashesMatch`` then reports
    ``PPViewHashesDontMatch`` with the hash it expected:
    ``hashScriptIntegrity`` of the witnesses' redeemers and datums and of
    ``encodeLangViews (Set.map (getLanguageView pp) langs)``
    (Alonzo/Tx.hs:428-471, Alonzo/PParams.hs:554-585). The same answer shows
    whether each policy id (``hashPlutusScript``, Language.hs:199-205) matched
    its script (no ``MissingScriptWitnessesUTXOW``/``ExtraneousScriptWitnessesUTXOW``)
    and whether each script deserialised (``isValidPlutus`` at PV 10,
    Language.hs:237; ``MalformedScriptWitnesses`` otherwise).

Usage (needs the pinned image)::

    python -m vibe.tools.oracle.cost_model_vectors          # write the vectors
    python -m vibe.tools.oracle.cost_model_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = GOLDEN / "cost_models.oracle.jsonl"
META = GOLDEN / "cost_models.oracle.meta.json"
LEDGER_GOLDENS = REPO / "vendor/cardano-ledger/eras"
RUN = REPO / "tests/conformance/vectors/ledger/devnet-conway"

#: Always-succeeding scripts, hand-assembled flat (``program 1.0.0``) wrapped
#: once in a CBOR bytestring (the on-chain ``PlutusBinary``):
#: ``(lam a (lam b (con unit ())))`` for the two-argument V1/V2 minting
#: policies, ``(lam a (con unit ()))`` for V3's single argument.
SCRIPT_2ARG = "46010000224981"
SCRIPT_1ARG = "450100002499"
#: V3's script with one byte after the CBOR bytestring: ``deserialiseScript``
#: rejects it for V3 (``RemainderError``) and accepts it for V1/V2.
SCRIPT_1ARG_TRAILING = "45010000249900"

#: A UTxO of the snapshot (the first apply_tx vector spends it) and an address.
GENESIS_INPUT = ("5bd761de8a58c596e52e8b00cee4e832e1ffdb229972e8d0e2bdea3bf6cc575e", 0)
ADDRESS = "60bb8119b252bb346d716bc50fc5780f70c2f8dc3ad165c751b5e44116"

_LANG_TAG = {0: 0x01, 1: 0x02, 2: 0x03}  # plutusLanguageTag (Language.hs:525-586)
_WITNESS_KEY = {0: 3, 1: 6, 2: 7}  # Conway TxWits: plutus_v1/v2/v3 scripts


# --- minimal CBOR writer (definite heads; the bytes are recorded in the rows) ---


def head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
    raise ValueError(n)


def uint(n: int) -> bytes:
    return head(0, n) if n >= 0 else head(1, -1 - n)


def bstr(b: bytes) -> bytes:
    return head(2, len(b)) + b


def arr(*items: bytes) -> bytes:
    return head(4, len(items)) + b"".join(items)


def cmap(pairs: list[tuple[bytes, bytes]]) -> bytes:
    return head(5, len(pairs)) + b"".join(k + v for k, v in pairs)


def tag258(*items: bytes) -> bytes:
    return b"\xd9\x01\x02" + arr(*items)


def ints(xs: list[int]) -> bytes:
    return arr(*(uint(x) for x in xs))


# --- group 1: pparams.json goldens ---------------------------------------------


def json_cases() -> list[dict]:
    out = []
    for era in ("alonzo", "babbage", "conway"):
        pp = json.loads((LEDGER_GOLDENS / era / "impl/golden/pparams.json").read_text())
        for v in (5, 9):
            out.append(
                {
                    "group": "cost_models_json",
                    "name": f"{era}_pparams_golden",
                    "version": v,
                    "value": pp["costModels"],
                }
            )
    return out


# --- group 2: hand-built CBOR ------------------------------------------------------


def cbor_cases() -> list[dict]:
    v1, v2, v3 = list(range(166)), list(range(175)), list(range(251))
    raw: list[tuple[str, bytes, tuple[int, ...]]] = [
        ("empty", cmap([]), (5, 8, 9)),
        ("v1_166", cmap([(uint(0), ints(v1))]), (5, 8, 9, 10)),
        ("v1_165", cmap([(uint(0), ints(v1[:165]))]), (8, 9)),
        ("v1_167", cmap([(uint(0), ints(v1 + [7]))]), (8, 9)),
        ("v2_175", cmap([(uint(1), ints(v2))]), (7, 8, 9)),
        ("v2_3", cmap([(uint(1), ints([1, 2, 3]))]), (8, 9)),
        ("v1_v2", cmap([(uint(0), ints(v1)), (uint(1), ints(v2))]), (8, 9)),
        ("v2_v1_descending", cmap([(uint(1), ints(v2)), (uint(0), ints(v1))]), (8, 9)),
        ("v3_251", cmap([(uint(2), ints(v3))]), (8, 9)),
        ("v4_key3", cmap([(uint(3), ints([1, 2]))]), (8, 9)),
        ("unknown_7", cmap([(uint(7), ints([1, 2, 3]))]), (8, 9)),
        ("unknown_255", cmap([(uint(255), ints([]))]), (9,)),
        ("key_256", cmap([(uint(256), ints([1]))]), (9,)),
        ("key_negative", cmap([(uint(-1), ints([1]))]), (8, 9)),
        (
            "duplicate_key",
            head(5, 2) + uint(0) + ints(v1) + uint(0) + ints([5] * 166),
            (8, 9),
        ),
        (
            "indefinite_map_and_lists",
            b"\xbf" + uint(0) + b"\x9f" + b"".join(uint(x) for x in v1) + b"\xff" + b"\xff",
            (8, 9),
        ),
        ("negative_params", cmap([(uint(1), ints([-1, -(2**63), 2**63 - 1]))]), (9,)),
        ("int64_overflow", cmap([(uint(0), ints([2**63]))]), (9,)),
        ("int64_underflow", cmap([(uint(0), ints([-(2**63) - 1]))]), (9,)),
        ("bignum_param", cmap([(uint(0), arr(b"\xc2\x41\x01"))]), (9,)),
        ("not_a_map", ints([1]), (9,)),
    ]
    return [
        {"group": "cost_models_cbor", "name": name, "version": v, "value_cbor": b.hex()}
        for name, b, versions in raw
        for v in versions
    ]


# --- group 3: script integrity through applyTx -------------------------------------


def _script_hash(lang: int, script_hex: str) -> bytes:
    import hashlib

    tag = bytes([_LANG_TAG[lang]])
    return hashlib.blake2b(tag + bytes.fromhex(script_hex), digest_size=28).digest()


def integrity_tx(scripts: list[tuple[int, str]], datums: list[bytes]) -> dict:
    """A Conway tx minting one token under each script, with a zero ``script_data_hash``."""
    policies = sorted((_script_hash(lang, s), lang, s) for lang, s in scripts)
    mint = cmap([(bstr(p), cmap([(bstr(b""), uint(1))])) for p, _, _ in policies])
    redeemers = cmap(
        [
            (arr(uint(1), uint(i)), arr(uint(0), arr(uint(1_000_000), uint(1_000_000_000))))
            for i in range(len(policies))
        ]
    )
    txin = arr(bstr(bytes.fromhex(GENESIS_INPUT[0])), uint(GENESIS_INPUT[1]))
    body = cmap(
        [
            (uint(0), tag258(txin)),
            (uint(1), arr(arr(bstr(bytes.fromhex(ADDRESS)), uint(2_000_000)))),
            (uint(2), uint(1_000_000)),
            (uint(9), mint),
            (uint(11), bstr(bytes(32))),
            (uint(13), tag258(txin)),
        ]
    )
    by_key: dict[int, list[bytes]] = {}
    for _, lang, s in policies:
        by_key.setdefault(_WITNESS_KEY[lang], []).append(bstr(bytes.fromhex(s)))
    wits: list[tuple[bytes, bytes]] = []
    datums_cbor = tag258(*datums) if datums else b""
    if datums:
        wits.append((uint(4), datums_cbor))
    wits.append((uint(5), redeemers))
    wits += [(uint(k), tag258(*v)) for k, v in sorted(by_key.items())]
    tx = arr(body, cmap(wits), b"\xf5", b"\xf6")
    return {
        "tx_cbor": tx.hex(),
        "redeemers_cbor": redeemers.hex(),
        "datums_cbor": datums_cbor.hex(),
        "scripts": [{"language": lang, "script": s, "hash": p.hex()} for p, lang, s in policies],
    }


def integrity_cases() -> list[dict]:
    raw = [
        ("v1", [(0, SCRIPT_2ARG)], []),
        ("v2", [(1, SCRIPT_2ARG)], []),
        ("v3", [(2, SCRIPT_1ARG)], []),
        ("v1_v2_v3", [(0, SCRIPT_2ARG), (1, SCRIPT_2ARG), (2, SCRIPT_1ARG)], []),
        ("v2_v3_with_datum", [(1, SCRIPT_2ARG), (2, SCRIPT_1ARG)], [uint(42)]),
        ("v1_trailing_byte", [(0, SCRIPT_1ARG_TRAILING)], []),
        ("v3_trailing_byte", [(2, SCRIPT_1ARG_TRAILING)], []),
    ]
    return [
        {"group": "script_integrity", "name": name, "version": 10, **integrity_tx(s, d)}
        for name, s, d in raw
    ]


_EXPECTED = re.compile(
    r"PPViewHashesDontMatch Mismatch \(RelEQ\) \{supplied: [^}]*expected: SJust \(SafeHash \"([0-9a-f]{64})\"\)"
)
_FAILURE = re.compile(r"DeserialiseFailure (\d+) \"(.*)\"\)$")


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    rows: list[dict] = []
    for c in json_cases():
        a = oracle.request(
            {"op": "encode", "type": "cost_models", "version": c["version"], "value": c["value"]}
        )
        rows.append({**c, "ok": bool(a.get("ok")), "cbor": a.get("cbor"), "json": a.get("json")})
    for c in cbor_cases():
        a = oracle.request(
            {
                "op": "encode",
                "type": "cost_models",
                "version": c["version"],
                "value_cbor": c["value_cbor"],
            }
        )
        row = {**c, "ok": bool(a.get("ok"))}
        if a.get("ok"):
            row.update(cbor=a["cbor"], json=a["json"])
        else:
            text = str(a.get("error_text"))
            m = _FAILURE.search(text)
            row.update(error_text=text)
            if m:
                row.update(error_offset=int(m.group(1)), error_message=m.group(2))
        rows.append(row)
    chain = json.loads((RUN / "chain.json").read_text())
    snap = RUN / "snapshot" / chain["snapshot"]
    config = RUN / "env" / "configuration.yaml"
    state = oracle.load_snapshot(str(snap.resolve()), str(config.resolve()))
    ticked = oracle.tick(state)
    for c in integrity_cases():
        a = oracle.apply_tx_detailed(ticked, bytes.fromhex(c["tx_cbor"]))
        text = a.era_err_text or a.err_text or ""
        m = _EXPECTED.search(text)
        rows.append(
            {
                **c,
                "accepted": a.accepted,
                "stage": a.stage,
                "err_text": text,
                "expected_hash": m.group(1) if m else None,
            }
        )
    for i, r in enumerate(rows):
        r["case"] = i
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image, mounts=[str(RUN.resolve())]) as oracle:
        rows = run(oracle)
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "rows": len(rows),
            "regenerate": "python -m vibe.tools.oracle.cost_model_vectors",
        }
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    if args.check:
        same = OUT.read_text() == text
        print(f"{len(rows)} rows; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(meta["oracle"]["image_id"])
    GOLDEN.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(rows)} rows written to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
