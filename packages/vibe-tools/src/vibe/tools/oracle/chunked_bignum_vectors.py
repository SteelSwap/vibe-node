"""Freeze Haskell's verdicts on Plutus integers written as chunked bignums (m7.1.10, m7.5.9a).

plutus-core's ``encodeInteger`` writes an integer whose magnitude needs more than 64
bytes as a bignum tag (2, or 3 for a negative one) over an *indefinite* byte string of
64-byte chunks (``c2 5f 58 40 … ff``). plutus-core's ``decodeData`` reads it back; cborg's
``decodeTerm`` refuses it (a bignum's content must be a definite byte string there). A
redeemer or a datum holding such an integer is legal, and cardano-node 11.2.4 accepts
the transaction: it decodes the witness set with its typed decoders (``DecCBOR
(Annotator (AlonzoTxWitsRaw era))``, Alonzo/TxWits.hs:620-721; ``TxDats``, 344-379;
``Redeemers``, 566-615), hashes the original redeemer and datum bytes into
``script_data_hash`` (``hashScriptIntegrity``, Alonzo/Tx.hs:444-476) and runs the scripts
with a ``TxInfo`` built from the typed ``TxWits`` (Alonzo/Plutus/TxInfo.hs:368-372,
Babbage/TxInfo.hs:192-225).

Two kinds of Haskell evidence, frozen under
``packages/vibe-cardano/tests/ledger/golden/chunked_bignum/``:

``preview``
    A real preview block (Babbage, slot 7995211, chunk 01850 of the ImmutableDB, block
    ``89340fd7…``, its file bytes in ``preview-01850-126.block.cbor``): its second
    transaction's redeemer holds two 256-byte integers. The oracle's ``disk-block`` and
    ``block`` decoders, and its Babbage ``tx`` and ``witnesses`` decoders on the
    transaction, accept it. (Its ``script_data_hash`` is checked offline against the
    preview chain's own PlutusV2 cost model; see the test.)
``cases``
    Conway transactions on module m7.4.10's PV 10 set-up state of the devnet snapshot
    (:func:`vibe.tools.oracle.deleg_pool_vectors.write_setup_snapshot`, with one
    collateral output ``FUND_TXID#1`` of the ``pay`` key): each mints one token under an
    always-succeeding PlutusV2 or PlutusV3 policy, carries the redeemer and one witness
    datum as chunked bignums (a one-chunk crafted form, ``c2 5f 41 05 ff`` and
    ``c3 5f 41 01 ff``, also inside an indefinite redeemer map and datum list, and the
    ``encodeInteger`` form of a 65-byte integer), pays an
    output whose datum hash is the datum's (so the datum is an allowed supplemental
    one), and is signed by ``pay``. ``zero`` carries a zero ``script_data_hash``: Haskell
    reports ``PPViewHashesDontMatch`` with the hash it computed. ``vibe`` carries vibe's
    own hash: Haskell accepts the transaction (phase 1 and phase 2).

Usage (needs a pinned ``vibe-node/ledger-oracle`` image; set
``VIBE_LEDGER_ORACLE_IMAGE`` to its tag)::

    python -m vibe.tools.oracle.chunked_bignum_vectors --run     # compute and freeze
    python -m vibe.tools.oracle.chunked_bignum_vectors --check   # recompute and compare
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from vibe.tools.oracle import deleg_pool_vectors as dp
from vibe.tools.oracle.cost_model_vectors import (
    SCRIPT_1ARG,
    SCRIPT_2ARG,
    _script_hash,
    arr,
    bstr,
    cmap,
    tag258,
    uint,
)

# The witnesses' signer is vibe.cardano.crypto.dsign's (through deleg_pool_vectors),
# called by name: test_single_ed25519_backend flags any ``.sign()`` attribute call.
from vibe.tools.oracle.deleg_pool_vectors import sign as dsign_sign

REPO = dp.REPO
VECTORS = REPO / "packages/vibe-cardano/tests/ledger/golden/chunked_bignum"
BLOCK = VECTORS / "preview-01850-126.block.cbor"
META = VECTORS / "meta.json"
PV = 10

FEE = 1_000_000
COLL = 10_000_000
OUT_COIN = 2_000_000
EX_UNITS = (1_000_000, 500_000_000)
ASSET = b"vibe"
#: Witness-set keys of the Plutus scripts (Conway TxWits): V2 at 6, V3 at 7.
SCRIPT_KEY = {1: 6, 2: 7}
SCRIPTS = {1: SCRIPT_2ARG, 2: SCRIPT_1ARG}

#: The preview block's second transaction (``2977beac…``): its body and witness set
#: start at these offsets of the block file, the witness set is this long.
PREVIEW_TX1 = {"body": (1289, 1613), "wits": (1718, 4351)}


def chunked_bignum(n: int, *, chunk: int = 64) -> bytes:
    """A bignum (tag 2, or 3 for ``-1 - m``) over an indefinite byte string of ``chunk``-byte chunks.

    With ``chunk = 64`` and a magnitude above 64 bytes this is plutus-core's
    ``encodeInteger`` (``PlutusCore.Data``); a small magnitude in one chunk is the
    crafted form.
    """
    tag, m = (b"\xc2", n) if n >= 0 else (b"\xc3", -1 - n)
    raw = m.to_bytes(max(1, (m.bit_length() + 7) // 8), "big")
    return (
        tag
        + b"\x5f"
        + b"".join(bstr(raw[i : i + chunk]) for i in range(0, len(raw), chunk))
        + b"\xff"
    )


#: The 65-byte integers of the ``big`` cases (one 64-byte chunk and a 1-byte chunk).
BIG_RDMR = int.from_bytes(bytes(range(1, 66)), "big")
BIG_DATUM = -1 - int.from_bytes(bytes(range(66, 131)), "big")

#: ``(name, redeemer Data bytes, datum Data bytes, the two integers, indefinite)``:
#: with ``indefinite`` the redeemer map and the datum list have indefinite lengths.
DATA: list[tuple[str, bytes, bytes, tuple[int, int], bool]] = [
    ("small", bytes.fromhex("c25f4105ff"), bytes.fromhex("c35f4101ff"), (5, -2), False),
    ("big", chunked_bignum(BIG_RDMR), chunked_bignum(BIG_DATUM), (BIG_RDMR, BIG_DATUM), False),
    ("small_indef", bytes.fromhex("c25f4105ff"), bytes.fromhex("c35f4101ff"), (5, -2), True),
]


def _txin(ix: int) -> bytes:
    return arr(bstr(dp.FUND_TXID), uint(ix))


def redeemers_bytes(rdmr: bytes, indef: bool = False) -> bytes:
    """``{[1, 0]: [rdmr, ex_units]}``: the mint redeemer of policy index 0 (map form)."""
    entry = arr(uint(1), uint(0)) + arr(rdmr, arr(uint(EX_UNITS[0]), uint(EX_UNITS[1])))
    return b"\xbf" + entry + b"\xff" if indef else b"\xa1" + entry


def datums_bytes(datum: bytes, indef: bool = False) -> bytes:
    return b"\xd9\x01\x02\x9f" + datum + b"\xff" if indef else tag258(datum)


def vibe_script_data_hash(pp: Any, lang: int, rdmr: bytes, datum: bytes, indef: bool) -> bytes:
    """Vibe's ``hashScriptIntegrity`` of the redeemers, the datums and ``lang``'s language view."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.plutus.cost_models import get_language_view
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.alonzo.script_integrity import (
        hash_script_integrity,
        witness_script_data,
    )

    w = witness_script_data(witness_set(lang, rdmr, datum, None, indef), Version(9))
    view = get_language_view(pp.cpp_protocol_version.major, pp.cpp_cost_models, Language(lang))
    return bytes(hash_script_integrity(w.redeemers, w.datums, [view], era_version=Version(9)))


def body_bytes(lang: int, datum: bytes, integrity: bytes) -> bytes:
    policy = _script_hash(lang, SCRIPTS[lang])
    token = cmap([(bstr(policy), cmap([(bstr(ASSET), uint(1))]))])
    datum_hash = hashlib.blake2b(datum, digest_size=32).digest()
    pay = bstr(dp.pay_address())
    return cmap(
        [
            (uint(0), tag258(_txin(0))),
            (
                uint(1),
                arr(
                    arr(pay, uint(dp.FUNDS - FEE - OUT_COIN)),
                    arr(pay, arr(uint(OUT_COIN), token), bstr(datum_hash)),
                ),
            ),
            (uint(2), uint(FEE)),
            (uint(9), token),
            (uint(11), bstr(integrity)),
            (uint(13), tag258(_txin(1))),
        ]
    )


def witness_set(
    lang: int, rdmr: bytes, datum: bytes, body: bytes | None, indef: bool = False
) -> bytes:
    """``{0: vkeys, 4: datums, 5: redeemers, 6|7: script}``; no vkey witness without ``body``."""
    fields: list[tuple[bytes, bytes]] = []
    if body is not None:
        txid = hashlib.blake2b(body, digest_size=32).digest()
        fields.append((uint(0), tag258(arr(bstr(dp.vkey("pay")), bstr(dsign_sign("pay", txid))))))
    fields += [
        (uint(4), datums_bytes(datum, indef)),
        (uint(5), redeemers_bytes(rdmr, indef)),
        (uint(SCRIPT_KEY[lang]), tag258(bstr(bytes.fromhex(SCRIPTS[lang])))),
    ]
    return cmap(fields)


def build_tx(
    pp: Any, lang: int, rdmr: bytes, datum: bytes, *, zero: bool, indef: bool = False
) -> bytes:
    """``[body, wits, true, null]``; ``script_data_hash`` zero or vibe's."""
    integrity = bytes(32) if zero else vibe_script_data_hash(pp, lang, rdmr, datum, indef)
    body = body_bytes(lang, datum, integrity)
    return arr(body, witness_set(lang, rdmr, datum, body, indef), b"\xf5", b"\xf6")


_EXPECTED = re.compile(
    r"PPViewHashesDontMatch Mismatch \(RelEQ\) \{supplied: [^}]*?expected: "
    r"(SNothing|SJust \(SafeHash \"([0-9a-f]{64})\"\))"
)


def preview_parts() -> tuple[bytes, bytes, bytes]:
    """The block file's bytes, its Babbage block (``[6, block]``'s second item) and tx 1."""
    raw = BLOCK.read_bytes()
    if raw[:2] != b"\x82\x06":
        raise ValueError(f"{BLOCK.name}: not a [6, Babbage block]")
    b0, b1 = PREVIEW_TX1["body"]
    w0, w1 = PREVIEW_TX1["wits"]
    tx = arr(raw[b0:b1], raw[w0:w1], b"\xf5", b"\xf6")
    return raw, raw[2:], tx


def compute(image: str | None = None) -> tuple[bytes, dict[str, Any], str, object]:
    """``(pre, vectors, image id, target)``."""
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    fixture = dp.FIXTURE
    snap = fixture / "snapshot" / json.loads((fixture / "chain.json").read_text())["snapshot"]
    cfg = str((fixture / "env/configuration.yaml").resolve())
    work = Path(tempfile.mkdtemp(prefix="vibe-chunked-bignum-"))
    kw = {} if image is None else {"image": image}
    out: dict[str, Any] = {"preview": {}, "cases": []}
    try:
        with SubprocessLedgerOracle(
            mounts=[str(fixture.resolve()), str(work.resolve())], **kw
        ) as oracle:
            disk, block, tx1 = preview_parts()
            wits1 = disk[PREVIEW_TX1["wits"][0] : PREVIEW_TX1["wits"][1]]
            for name, kind, cbor in (
                ("disk_block", "disk-block", disk),
                ("block", "block", block),
                ("tx1", "tx", tx1),
                ("tx1_witnesses", "witnesses", wits1),
            ):
                a = oracle.decode_detailed(kind, cbor, era="Babbage")  # type: ignore[arg-type]
                out["preview"][name] = {
                    "ok": a.ok,
                    "error": a.error,
                    "hash": None if a.hash is None else a.hash.hex(),
                    "hash_kind": a.hash_kind,
                }
            path = dp.write_setup_snapshot(snap, work / "pv", PV, [(dp.pay_address(), COLL)])
            s = oracle.load_snapshot(str(path.resolve()), cfg)
            t = oracle.tick(s)
            pre = bytes.fromhex(str(oracle.digests_detailed(t, nes=True)["nes_cbor"]))
            pre_nes = nes_codec.decode_new_epoch_state(pre, nes_codec.CONWAY)
            pp = cur_pparams_epoch_state(pre_nes.nes_es)
            for lang in (1, 2):
                for dname, rdmr, datum, ints, indef in DATA:
                    for zero in (True, False):
                        tx = build_tx(pp, lang, rdmr, datum, zero=zero, indef=indef)
                        wits = witness_set(lang, rdmr, datum, None, indef)
                        dw = oracle.decode_detailed("witnesses", wits, era="Conway")
                        dt = oracle.decode_detailed("tx", tx, era="Conway")
                        a = oracle.apply_tx_detailed(t, tx, intervene=True)
                        text = a.era_err_text or a.err_text or ""
                        m = _EXPECTED.search(text)
                        out["cases"].append(
                            {
                                "name": f"v{lang + 1}_{dname}_{'zero' if zero else 'vibe'}",
                                "language": lang,
                                "redeemer": rdmr.hex(),
                                "datum": datum.hex(),
                                "integers": [str(x) for x in ints],
                                "indefinite": indef,
                                "tx": tx.hex(),
                                "witnesses_ok": dw.ok,
                                "tx_ok": dt.ok,
                                "accepted": a.accepted,
                                "stage": a.stage,
                                "era_err_text": a.era_err_text,
                                "err_cbor": None if a.err_cbor is None else a.err_cbor.hex(),
                                "expected_hash": None if m is None else m.group(2),
                            }
                        )
                        if a.state_id is not None:
                            oracle.drop_state(a.state_id)
            oracle.drop_state(t)
            oracle.drop_state(s)
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return pre, out, require_freezable(iid), target


def _rows_bytes(vectors: dict[str, Any]) -> bytes:
    lines = [json.dumps({"preview": vectors["preview"]}, sort_keys=True)]
    lines += [json.dumps(r, sort_keys=True) for r in vectors["cases"]]
    return ("\n".join(lines) + "\n").encode()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", action="store_true", help="compute every case and freeze it")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--image", help="oracle image (default: VIBE_LEDGER_ORACLE_IMAGE or the pin)")
    args = p.parse_args(argv)
    pre, vectors, iid, target = compute(args.image)
    files = {"pre.nes.cbor": pre, "cases.jsonl": _rows_bytes(vectors)}
    if args.check:
        bad = [f for f, data in files.items() if (VECTORS / f).read_bytes() != data]
        meta = json.loads(META.read_text())
        print(f"image {iid} (frozen with {meta['oracle']['image_id']})")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    if (VECTORS / "cases.jsonl").exists():
        raise SystemExit(f"{VECTORS.relative_to(REPO)} is frozen: vectors are never rewritten")
    for f, data in files.items():
        (VECTORS / f).write_bytes(data)
    meta = {
        "oracle": {"image_id": iid, "target": target},
        "fixture": str(dp.FIXTURE.relative_to(REPO)),
        "pv": PV,
        "cases": [r["name"] for r in vectors["cases"]],
        "sha256": {
            f: hashlib.sha256(data).hexdigest()
            for f, data in {**files, BLOCK.name: BLOCK.read_bytes()}.items()
        },
        "regenerate": "python -m vibe.tools.oracle.chunked_bignum_vectors --run",
    }
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(vectors['cases'])} cases into {VECTORS.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
