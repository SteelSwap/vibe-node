"""Freeze Haskell's answers on the script integrity hash over original bytes (m7.1.10a, SER-11).

Every case is a transaction whose witness set carries redeemers (key 5) and
datums (key 4) written in a particular way: the canonical map, the list form,
empty, repeated keys or datums, unsorted, the two forms mixed, indefinite
lengths, widened heads. The pinned 11.2.4 ledger oracle (infra/ledger-oracle)
answers three questions about each:

``decode``
    the ``witnesses`` and ``tx`` decode kinds at the era's ``eraProtVerLow``
    (``DecCBOR (Annotator (AlonzoTxWitsRaw era))``, TxWits.hs:620-721, and its
    ``Redeemers``/``TxDats`` decoders, TxWits.hs:344-364, 566-615): accepted or
    refused.
``expected``
    for a Conway transaction Haskell decodes: applied to the devnet snapshot of
    the apply_tx vectors (protocol version 10) with a zero ``script_data_hash``,
    ``ppViewHashesMatch`` (Babbage/Rules/Utxow.hs:402-410) reports
    ``PPViewHashesDontMatch`` with the hash Haskell computed:
    ``hashScriptIntegrity`` (Alonzo/Tx.hs:454-455) of ``mkScriptIntegrity``
    (Tx.hs:457-476), over the original redeemer and datum bytes.
``confirm``
    the same transaction with vibe's own recomputation in key 11
    (:func:`vibe.cardano.ledger.eras.alonzo.script_integrity.hash_script_integrity`,
    from the original bytes and the snapshot's cost models): Haskell must no
    longer report ``PPViewHashesDontMatch``.

The Babbage cases are decoded only (there is no Babbage snapshot): they pin the
version 7 decoders (the list form only, an empty list allowed).

Usage (needs the pinned image)::

    python -m vibe.tools.oracle.script_integrity_vectors          # write the vectors
    python -m vibe.tools.oracle.script_integrity_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from vibe.tools.oracle.cost_model_vectors import (
    ADDRESS,
    GENESIS_INPUT,
    SCRIPT_1ARG,
    SCRIPT_2ARG,
    _script_hash,
    arr,
    bstr,
    cmap,
    head,
    tag258,
    uint,
)
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = GOLDEN / "script_integrity.oracle.jsonl"
META = GOLDEN / "script_integrity.oracle.meta.json"
RUN = REPO / "tests/conformance/vectors/ledger/devnet-conway"

_WITNESS_KEY = {0: 3, 1: 6, 2: 7}  # Conway TxWits: plutus_v1/v2/v3 scripts
EX = (1_000_000, 1_000_000_000)
V2, V3 = (1, SCRIPT_2ARG), (2, SCRIPT_1ARG)


def exu(mem: int = EX[0], steps: int = EX[1]) -> bytes:
    return arr(uint(mem), uint(steps))


def map_entry(tag: int, ix: int, data: bytes = b"\x00", ex: bytes | None = None) -> bytes:
    """One redeemer of the map form: ``[tag, index] => [data, ex_units]`` (key and value)."""
    return arr(uint(tag), uint(ix)) + arr(data, ex or exu())


def list_entry(tag: int, ix: int, data: bytes = b"\x00", ex: bytes | None = None) -> bytes:
    """One redeemer of the list form: ``[tag, index, data, ex_units]``."""
    return arr(uint(tag), uint(ix), data, ex or exu())


def rmap(*entries: bytes) -> bytes:
    return head(5, len(entries)) + b"".join(entries)


def rlist(*entries: bytes) -> bytes:
    return head(4, len(entries)) + b"".join(entries)


def _wide(major: int, n: int, size: int) -> bytes:
    """A head for ``n`` written with ``size`` argument bytes (non-minimal when ``n`` is small)."""
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[size]
    return bytes([major << 5 | ai]) + n.to_bytes(size, "big")


def policies_of(scripts: list[tuple[int, str]]) -> list[tuple[bytes, int, str]]:
    return sorted((_script_hash(lang, s), lang, s) for lang, s in scripts)


def build_tx(
    era: str,
    scripts: list[tuple[int, str]],
    wit_fields: list[tuple[int, bytes]],
    *,
    integrity: bytes | None = bytes(32),
) -> tuple[bytes, bytes]:
    """A transaction minting one token under each script, and its witness-set bytes.

    ``wit_fields`` are ``(key, value bytes)`` in order (a key may repeat); the
    scripts go after them. Conway bodies tag their input sets (258); the Babbage
    body uses plain lists.
    """
    policies = policies_of(scripts)
    txin = arr(bstr(bytes.fromhex(GENESIS_INPUT[0])), uint(GENESIS_INPUT[1]))
    ins = tag258(txin) if era == "Conway" else arr(txin)
    body_fields = [
        (uint(0), ins),
        (uint(1), arr(arr(bstr(bytes.fromhex(ADDRESS)), uint(2_000_000)))),
        (uint(2), uint(1_000_000)),
    ]
    if policies:
        mint = cmap([(bstr(p), cmap([(bstr(b""), uint(1))])) for p, _, _ in policies])
        body_fields.append((uint(9), mint))
    if integrity is not None:
        body_fields.append((uint(11), bstr(integrity)))
    if policies:
        body_fields.append((uint(13), ins))
    by_key: dict[int, list[bytes]] = {}
    for _, lang, s in policies:
        by_key.setdefault(_WITNESS_KEY[lang], []).append(bstr(bytes.fromhex(s)))
    script_fields = [
        (k, tag258(*v) if era == "Conway" else arr(*v)) for k, v in sorted(by_key.items())
    ]
    fields = [*wit_fields, *script_fields]
    wits = head(5, len(fields)) + b"".join(uint(k) + v for k, v in fields)
    return arr(cmap(body_fields), wits, b"\xf5", b"\xf6"), wits


def _r(*entries: bytes) -> list[tuple[int, bytes]]:
    return [(5, rmap(*entries))]


def conway_cases() -> list[tuple[str, list[tuple[int, str]], list[tuple[int, bytes]]]]:
    one, two = [V3], [V2, V3]
    d42 = uint(42)
    return [
        ("map_canonical", one, _r(map_entry(1, 0))),
        ("list_form", one, [(5, rlist(list_entry(1, 0)))]),
        ("map_two_sorted", two, _r(map_entry(1, 0), map_entry(1, 1))),
        ("map_two_unsorted", two, _r(map_entry(1, 1), map_entry(1, 0))),
        ("list_two_unsorted", two, [(5, rlist(list_entry(1, 1), list_entry(1, 0)))]),
        ("empty_map", one, [(5, b"\xa0")]),
        ("empty_list", one, [(5, b"\x80")]),
        ("empty_indef_map", one, [(5, b"\xbf\xff")]),
        ("empty_indef_list", one, [(5, b"\x9f\xff")]),
        ("tagged_list_form", one, [(5, b"\xd9\x01\x02" + rlist(list_entry(1, 0)))]),
        ("dup_key_map", one, _r(map_entry(1, 0, uint(0)), map_entry(1, 0, uint(1)))),
        ("dup_key_list", one, [(5, rlist(list_entry(1, 0, uint(0)), list_entry(1, 0, uint(1))))]),
        ("dup_key_map_same", one, _r(map_entry(1, 0), map_entry(1, 0))),
        (
            "mixed_list_holding_map_entry",
            one,
            [(5, rlist(arr(arr(uint(1), uint(0)), arr(b"\x00", exu()))))],
        ),
        (
            "mixed_map_holding_list_value",
            one,
            [(5, rmap(arr(uint(1), uint(0)) + arr(uint(1), uint(0), b"\x00", exu())))],
        ),
        (
            "mixed_list_and_map_keys",
            one,
            [(5, rmap(map_entry(1, 0))), (5, rlist(list_entry(1, 0)))],
        ),
        ("indef_map", one, [(5, b"\xbf" + map_entry(1, 0) + b"\xff")]),
        ("indef_list", one, [(5, b"\x9f" + list_entry(1, 0) + b"\xff")]),
        ("wide_map_head", one, [(5, _wide(5, 1, 2) + map_entry(1, 0))]),
        ("wide_list_head", one, [(5, _wide(4, 1, 4) + list_entry(1, 0))]),
        (
            "wide_index_and_ex_units",
            one,
            [
                (
                    5,
                    rmap(
                        arr(uint(1), _wide(0, 0, 4))
                        + arr(b"\x00", arr(_wide(0, EX[0], 8), uint(EX[1])))
                    ),
                )
            ],
        ),
        (
            "indef_ex_units",
            one,
            [
                (
                    5,
                    rmap(
                        arr(uint(1), uint(0))
                        + arr(b"\x00", b"\x9f" + uint(EX[0]) + uint(EX[1]) + b"\xff")
                    ),
                )
            ],
        ),
        ("wide_redeemer_data", one, _r(map_entry(1, 0, _wide(0, 7, 8)))),
        ("indef_redeemer_data", one, _r(map_entry(1, 0, b"\xd8\x79\x9f\x01\x02\xff"))),
        ("datum", one, [(4, tag258(d42)), *_r(map_entry(1, 0))]),
        ("datum_untagged", one, [(4, arr(d42)), *_r(map_entry(1, 0))]),
        ("datum_dup", one, [(4, tag258(d42, d42)), *_r(map_entry(1, 0))]),
        ("datum_dup_mixed_heads", one, [(4, tag258(d42, _wide(0, 42, 2))), *_r(map_entry(1, 0))]),
        ("datum_two_unsorted", one, [(4, tag258(uint(7), d42)), *_r(map_entry(1, 0))]),
        ("datum_indef", one, [(4, b"\xd9\x01\x02\x9f" + d42 + b"\xff"), *_r(map_entry(1, 0))]),
        (
            "datum_wide_list_head",
            one,
            [(4, b"\xd9\x01\x02" + _wide(4, 1, 1) + d42), *_r(map_entry(1, 0))],
        ),
        ("datum_wide", one, [(4, tag258(_wide(0, 42, 8))), *_r(map_entry(1, 0))]),
        ("datum_empty", one, [(4, tag258()), *_r(map_entry(1, 0))]),
        ("datum_empty_untagged", one, [(4, b"\x80"), *_r(map_entry(1, 0))]),
        ("datum_after_redeemers", one, [*_r(map_entry(1, 0)), (4, tag258(d42))]),
        ("datum_dup_key", one, [(4, tag258(d42)), (4, tag258(uint(7))), *_r(map_entry(1, 0))]),
        ("datums_only_no_scripts", [], [(4, tag258(d42))]),
        ("no_redeemers_with_script", one, []),
        ("no_redeemers_with_datum", one, [(4, tag258(d42))]),
        ("nothing_but_hash", [], []),
    ]


def babbage_cases() -> list[tuple[str, list[tuple[int, str]], list[tuple[int, bytes]]]]:
    one = [V2]
    return [
        ("babbage_list_form", one, [(5, rlist(list_entry(1, 0)))]),
        ("babbage_map_form", one, _r(map_entry(1, 0))),
        ("babbage_empty_list", one, [(5, b"\x80")]),
        ("babbage_indef_list", one, [(5, b"\x9f" + list_entry(1, 0) + b"\xff")]),
        (
            "babbage_dup_key_list",
            one,
            [(5, rlist(list_entry(1, 0, uint(0)), list_entry(1, 0, uint(1))))],
        ),
        ("babbage_datum_list", one, [(4, arr(uint(42))), (5, rlist(list_entry(1, 0)))]),
        ("babbage_datum_empty_list", one, [(4, b"\x80"), (5, rlist(list_entry(1, 0)))]),
        ("babbage_datum_tagged", one, [(4, tag258(uint(42))), (5, rlist(list_entry(1, 0)))]),
        ("babbage_datum_dup", one, [(4, arr(uint(42), uint(42))), (5, rlist(list_entry(1, 0)))]),
    ]


_EXPECTED = re.compile(
    r"PPViewHashesDontMatch Mismatch \(RelEQ\) \{supplied: [^}]*?expected: "
    r"(SNothing|SJust \(SafeHash \"([0-9a-f]{64})\"\))"
)


def _expected(text: str) -> tuple[bool, str | None]:
    """Whether ``PPViewHashesDontMatch`` was reported, and the hash Haskell expected (``None`` = ``SNothing``)."""
    m = _EXPECTED.search(text)
    if m is None:
        return False, None
    return True, m.group(2)


def vibe_hash(wits: bytes, langs: set[int]) -> str | None:
    """The ``mkScriptIntegrity`` hash vibe computes for a Conway witness set (snapshot ``PParams``)."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.alonzo.script_integrity import (
        mk_script_integrity,
        witness_script_data,
    )
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    meta = json.loads((REPO / "tests/conformance/vectors/ledger/apply_tx.meta.json").read_text())
    pp = ConwayPParams.from_cbor(bytes.fromhex(meta["snapshot_digests"]["pparams_cbor"]), 10)
    w = witness_script_data(wits, Version(9))
    si = mk_script_integrity(
        pp.cpp_protocol_version.major,
        pp.cpp_cost_models,
        {Language(x) for x in langs},
        w.redeemers,
        w.datums,
        era_version=Version(9),
    )
    if si is None:
        return None
    from vibe.cardano.binary.memo_bytes import hash_annotated

    return bytes(hash_annotated(si)).hex()


LEDGER_GOLDENS = REPO / "vendor/cardano-ledger/eras"
_PLUTUS_KEYS = {3: 0, 6: 1, 7: 2}  # witness key -> Language


def golden_tx(era: str) -> tuple[bytes, bytes, list[int]]:
    """A Conway tx carrying the whole witness set of cardano-ledger's ``<era>/impl/golden/tx.cbor``.

    The golden transactions (``exampleTx``, written by ``cborAnnGoldenSpec``,
    libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Era.hs:163-168) carry
    a dummy ``script_data_hash`` (``mkDummySafeHash 42``,
    eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Examples.hs:225) and
    spend inputs the snapshot does not hold. Their witness set is kept byte for
    byte; the body is replaced by one that spends the snapshot's input and mints
    under every Plutus script of the witness set, so ``plutusLanguagesUsed`` is
    the languages of those scripts.
    """
    import cbor2

    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras.alonzo.script_integrity import tx_witness_set_bytes

    raw = (LEDGER_GOLDENS / era.lower() / "impl/golden/tx.cbor").read_bytes()
    wits = tx_witness_set_bytes(raw, Version(9))
    decoded = cbor2.loads(wits)
    scripts: list[tuple[int, str]] = []
    for key, lang in _PLUTUS_KEYS.items():
        value = decoded.get(key)
        if value is None:
            continue
        items = value.value if isinstance(value, cbor2.CBORTag) else value
        scripts += [(lang, bytes(s).hex()) for s in items]
    policies = policies_of(scripts)
    txin = arr(bstr(bytes.fromhex(GENESIS_INPUT[0])), uint(GENESIS_INPUT[1]))
    mint = cmap([(bstr(p), cmap([(bstr(b""), uint(1))])) for p, _, _ in policies])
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
    return arr(body, wits, b"\xf5", b"\xf6"), wits, sorted({lang for _, lang, _ in policies})


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    rows: list[dict] = []
    chain = json.loads((RUN / "chain.json").read_text())
    snap = RUN / "snapshot" / chain["snapshot"]
    config = RUN / "env" / "configuration.yaml"
    ticked = oracle.tick(oracle.load_snapshot(str(snap.resolve()), str(config.resolve())))
    for era, cases in (("Conway", conway_cases()), ("Babbage", babbage_cases())):
        for name, scripts, fields in cases:
            tx, wits = build_tx(era, scripts, fields)
            dw = oracle.decode_detailed("witnesses", wits, era=era)
            dt = oracle.decode_detailed("tx", tx, era=era)
            row: dict = {
                "era": era,
                "name": name,
                "tx_cbor": tx.hex(),
                "languages": sorted({lang for lang, _ in scripts}),
                "witnesses_ok": dw.ok,
                "witnesses_error": dw.error,
                "tx_ok": dt.ok,
                "tx_error": dt.error,
            }
            if era == "Conway" and dt.ok:
                a = oracle.apply_tx_detailed(ticked, tx)
                text = a.era_err_text or a.err_text or ""
                reported, expected = _expected(text)
                row.update(stage=a.stage, err_text=text, reported=reported, expected_hash=expected)
                ours = vibe_hash(wits, set(row["languages"]))
                confirm_tx, _ = build_tx(
                    era,
                    scripts,
                    fields,
                    integrity=None if ours is None else bytes.fromhex(ours),
                )
                c = oracle.apply_tx_detailed(ticked, confirm_tx)
                ctext = c.era_err_text or c.err_text or ""
                row.update(
                    confirm_tx_cbor=confirm_tx.hex(),
                    confirm_stage=c.stage,
                    confirm_err_text=ctext,
                    confirm_reported=_expected(ctext)[0],
                )
            rows.append(row)
    for era in ("Alonzo", "Babbage", "Conway"):
        tx, wits, langs = golden_tx(era)
        dt = oracle.decode_detailed("tx", tx, era="Conway")
        a = oracle.apply_tx_detailed(ticked, tx)
        text = a.era_err_text or a.err_text or ""
        reported, expected = _expected(text)
        rows.append(
            {
                "era": "Conway",
                "name": f"golden_{era.lower()}_witness_set",
                "tx_cbor": tx.hex(),
                "languages": langs,
                "tx_ok": dt.ok,
                "tx_error": dt.error,
                "stage": a.stage,
                "err_text": text,
                "reported": reported,
                "expected_hash": expected,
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
            "regenerate": "python -m vibe.tools.oracle.script_integrity_vectors",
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
