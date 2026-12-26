"""Freeze Haskell's verdicts on whole Conway transactions (m7.1.11).

Every row is one transaction decoded by the pinned 11.2.4 ledger oracle
(infra/ledger-oracle, op ``decode``, kind ``tx``) at Conway's ``eraProtVerLow`` = 9:
``decodeFullAnnotator`` of ``Tx TopTx ConwayEra`` (cardano-ledger-binary
Decoding.hs:171-179; ``DecCBOR (Annotator (AlonzoTx l era))``, Alonzo/Tx.hs:577-604).
An accepted row records ``txIdTx`` (the hash of the body's original bytes) and the
oracle's re-encoding (``serialize' 9 tx``, i.e. ``toCBORForMempoolSubmission`` over
the memoized parts), from which ``sizeTxF`` follows: the same items without the flag,
under a 3-item head of the same length (``toCBORForSizeComputation``,
Alonzo/Tx.hs:485-496). When the transaction has auxiliary data the oracle's kind
``auxdata`` gives ``hashTxAuxData`` of its bytes (Core.hs:506-507). A refused row
records cborg's ``DeserialiseFailure`` text and offset.

Groups:

* ``probe``: the review's probe encodings (trailing bytes, a duplicate key, key 6,
  empty sets, donation 0, a missing fee, 3- and 5-element transactions, an
  indefinite body, a non-minimal fee, ...), the witness and auxiliary-data forms, and
  the ``PlutusCore.Data`` rules (PLU-M3: ``decodeData``, plutus-core
  PlutusCore/Data.hs) in each place a transaction carries data: an inline datum, a
  witness datum and a redeemer in both of its forms;
* ``preview``: every Conway transaction of the Haskell-written preview chunks
  30380-30382 (418), with the oracle's TxId, size and auxiliary-data hash; the bytes
  are rebuilt from the chunks;
* ``witness`` (M7.1.10b, VNODE-715): the witness-set differential (``WitVKey`` and
  ``BootstrapWitness`` field sizes and counts, the non-empty and duplicate rules, the
  redeemer and datum forms) and the native scripts the pycardano fork's
  ``NativeScript`` gets wrong (``RequireMOf`` counts at the ``Int`` bounds, slots at
  the ``Word64`` bounds and negative, scripts nested 2000 and 15,000 deep), each in
  every place a Conway transaction carries a native script: witness key 1, the
  Allegra and Alonzo auxiliary-data forms, an output's reference script and the
  collateral return's. Frozen with ``--group witness`` (only these rows are asked;
  the others are kept as they are);
* ``mutation``: a seeded Hypothesis corpus (``derandomize=True``) of 1000 mutations
  of Haskell-written transactions: the ledger's Conway ``tx.cbor`` golden, accepted
  ``apply_tx`` vectors, preview ImmutableDB transactions and the pycardano fork's
  accepted vectors. Mutations are byte flips, inserts, deletes, truncations and
  appends, and structural edits of the transaction array and the body map.

Usage (needs the pinned image)::

    python -m vibe.tools.oracle.conway_tx_vectors          # write the vectors
    python -m vibe.tools.oracle.conway_tx_vectors --check  # compare with the oracle
    python -m vibe.tools.oracle.conway_tx_vectors --group witness  # only the witness rows
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from vibe.tools.oracle.certs_governance_vectors import (
    NULL,
    arr,
    bstr,
    cmap,
    h,
    head,
    indef,
    set258,
    tag,
    tstr,
    uint,
)
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = GOLDEN / "conway_tx.oracle.jsonl"
META = GOLDEN / "conway_tx.oracle.meta.json"
CONWAY_TX_GOLDEN = REPO / "vendor/cardano-ledger/eras/conway/impl/golden/tx.cbor"
APPLY_TX = REPO / "tests/conformance/vectors/ledger/apply_tx.jsonl"
FORK_VECTORS = REPO / "vendor/pycardano/test/resources/haskell/ledger_oracle/conway_tx_decode.json"
IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
PREVIEW_CHUNKS = (30380, 30381, 30382)
VERSION = 9
MUTATIONS = 1000

TRUE = b"\xf5"
FALSE = b"\xf4"

# --- the transaction around a case -------------------------------------------------

TXIN = arr(bstr(h(0xE0, 32)), uint(0))
ADDR = b"\x60" + h(0xE1)  # enterprise, key hash, testnet
OUT_LEGACY = arr(bstr(ADDR), uint(5_000_000))


def body(*extra: tuple[bytes, bytes], fee: bytes = uint(200_000)) -> bytes:
    """``{0: inputs, 1: [output], 2: fee, extra...}``."""
    return cmap((uint(0), set258(TXIN)), (uint(1), arr(OUT_LEGACY)), (uint(2), fee), *extra)


def tx(
    b: bytes | None = None, wits: bytes = cmap(), flag: bytes = TRUE, aux: bytes = NULL
) -> bytes:
    return arr(body() if b is None else b, wits, flag, aux)


def _vkey_wit(vkey: int = 32, sig: int = 64) -> bytes:
    return arr(bstr(h(0xA1, vkey)), bstr(h(0xA2, sig)))


# --- PlutusCore.Data probes (PLU-M3) -----------------------------------------------


def _chunks(*sizes: int) -> bytes:
    return b"\x5f" + b"".join(bstr(h(0x30 + i, n)) for i, n in enumerate(sizes)) + b"\xff"


def data_cases() -> list[tuple[str, bytes]]:
    """``Data`` encodings at the edges of ``decodeData`` (plutus-core PlutusCore/Data.hs)."""
    deep = b"\x81" * 200 + b"\x00"
    return [
        ("int 0", uint(0)),
        ("int non-minimal", b"\x18\x00"),
        ("int word64 max", b"\x1b" + b"\xff" * 8),
        ("int negative word64", b"\x3b" + b"\xff" * 8),
        ("bytes empty", bstr(b"")),
        ("bytes 64", bstr(h(1, 64))),
        ("bytes 65", bstr(h(1, 65))),
        ("bytes non-minimal length", b"\x58\x01\x00"),
        ("bytes indefinite 64+64", _chunks(64, 64)),
        ("bytes indefinite empty", b"\x5f\xff"),
        ("bytes indefinite chunk 65", _chunks(64, 65)),
        ("bignum 2 of 64 bytes", tag(2, bstr(h(2, 64)))),
        ("bignum 2 of 65 bytes", tag(2, bstr(h(2, 65)))),
        ("bignum 3 of 65 bytes", tag(3, bstr(h(2, 65)))),
        ("bignum 2 empty", tag(2, bstr(b""))),
        ("bignum 2 indefinite 64+1", tag(2, _chunks(64, 1))),
        ("bignum 2 indefinite chunk 65", tag(2, _chunks(65))),
        ("bignum 3 indefinite 1+1", tag(3, _chunks(1, 1))),
        ("bignum 2 nested in a list, indefinite", arr(tag(2, _chunks(64, 64)))),
        ("bignum 2 of an int", tag(2, uint(1))),
        ("constr 121 empty", tag(121, arr())),
        ("constr 121 indefinite", tag(121, indef(uint(0)))),
        ("constr 127", tag(127, arr(uint(1)))),
        ("constr 1280", tag(1280, arr())),
        ("constr 1400", tag(1400, arr())),
        ("constr 1401", tag(1401, arr())),
        ("constr 120", tag(120, arr())),
        ("constr 128", tag(128, arr())),
        ("constr 121 of a map", tag(121, cmap())),
        ("constr 102", tag(102, arr(uint(7), arr(uint(1))))),
        ("constr 102 word64 max", tag(102, arr(b"\x1b" + b"\xff" * 8, arr()))),
        ("constr 102 negative", tag(102, arr(uint(-1), arr()))),
        ("constr 102 three items", tag(102, arr(uint(0), arr(), uint(0)))),
        ("constr 102 one item", tag(102, arr(uint(0)))),
        ("constr 102 indefinite", tag(102, indef(uint(0), arr()))),
        ("constr 102 indefinite three items", tag(102, indef(uint(0), arr(), uint(0)))),
        ("constr 102 fields not a list", tag(102, arr(uint(0), uint(0)))),
        ("tag 24", tag(24, bstr(b"\x00"))),
        ("map duplicate keys", cmap((uint(0), uint(0)), (uint(0), uint(1)))),
        ("map indefinite", b"\xbf\x00\x00\xff"),
        ("list nested 200", deep),
        # ``decodeData`` has no nesting limit (PLU-M3; cbor2 stops at 400 by default).
        ("list nested 1000", b"\x81" * 1000 + b"\x00"),
        ("constr nested 1000", b"\xd8\x79\x81" * 1000 + b"\x00"),
        ("map nested 1000", b"\xa1\x00" * 1000 + b"\x00"),
        (
            "constr 102 indefinite nested 1000",
            b"\xd8\x66\x9f\x00\x81" * 1000 + b"\x00" + b"\xff" * 1000,
        ),
        ("list nested 15000", b"\x81" * 15000 + b"\x00"),
        ("text", tstr("a")),
        ("float16", b"\xf9\x00\x00"),
        ("true", TRUE),
        ("null", NULL),
        ("undefined", b"\xf7"),
    ]


def _inline_datum_tx(d: bytes) -> bytes:
    out = cmap(
        (uint(0), bstr(ADDR)),
        (uint(1), uint(5_000_000)),
        (uint(2), arr(uint(1), tag(24, bstr(d)))),
    )
    b = cmap((uint(0), set258(TXIN)), (uint(1), arr(out)), (uint(2), uint(200_000)))
    return tx(b)


def plutus_data_cases() -> list[tuple[str, bytes]]:
    cases: list[tuple[str, bytes]] = []
    exu = arr(uint(1), uint(1))
    for name, d in data_cases():
        cases.append((f"inline datum {name}", _inline_datum_tx(d)))
        cases.append((f"witness datum {name}", tx(wits=cmap((uint(4), arr(d))))))
        cases.append(
            (f"redeemer list {name}", tx(wits=cmap((uint(5), arr(arr(uint(0), uint(0), d, exu))))))
        )
        cases.append(
            (
                f"redeemer map {name}",
                tx(wits=cmap((uint(5), cmap((arr(uint(0), uint(0)), arr(d, exu)))))),
            )
        )
    return cases


# --- the review's probes and the transaction forms ---------------------------------


def probe_cases() -> list[tuple[str, bytes]]:
    b = body()
    no_fee = cmap((uint(0), set258(TXIN)), (uint(1), arr(OUT_LEGACY)))
    no_inputs = cmap((uint(1), arr(OUT_LEGACY)), (uint(2), uint(1)))
    no_outputs = cmap((uint(0), set258(TXIN)), (uint(2), uint(1)))
    dup_fee = (
        head(5, 4)
        + uint(0)
        + set258(TXIN)
        + uint(1)
        + arr(OUT_LEGACY)
        + uint(2)
        + uint(1)
        + uint(2)
        + uint(2)
    )
    indef_body = (
        b"\xbf" + uint(0) + set258(TXIN) + uint(1) + arr(OUT_LEGACY) + uint(2) + uint(1) + b"\xff"
    )
    native = arr(uint(0), bstr(h(0xB0)))
    native_nonminimal = b"\x82\x18\x00" + bstr(h(0xB0))
    return [
        ("base", tx()),
        ("base, flag false", tx(flag=FALSE)),
        ("trailing byte", tx() + b"\x00"),
        ("duplicate key 2 (fee)", tx(dup_fee)),
        ("key 6 (update)", tx(body((uint(6), arr(cmap(), uint(0)))))),
        ("key 10", tx(body((uint(10), uint(0))))),
        ("key 12", tx(body((uint(12), uint(0))))),
        ("key 23", tx(body((uint(23), uint(0))))),
        ("missing fee", tx(no_fee)),
        ("missing inputs", tx(no_inputs)),
        ("missing outputs", tx(no_outputs)),
        (
            "empty inputs",
            tx(cmap((uint(0), set258()), (uint(1), arr(OUT_LEGACY)), (uint(2), uint(1)))),
        ),
        ("empty outputs", tx(cmap((uint(0), set258(TXIN)), (uint(1), arr()), (uint(2), uint(1))))),
        ("empty certificates (4)", tx(body((uint(4), arr())))),
        ("empty withdrawals (5)", tx(body((uint(5), cmap())))),
        ("empty mint (9)", tx(body((uint(9), cmap())))),
        ("empty collateral (13)", tx(body((uint(13), set258())))),
        ("empty required signers (14)", tx(body((uint(14), set258())))),
        ("empty reference inputs (18)", tx(body((uint(18), set258())))),
        ("empty voting procedures (19)", tx(body((uint(19), cmap())))),
        ("empty proposals (20)", tx(body((uint(20), arr())))),
        ("donation 0 (22)", tx(body((uint(22), uint(0))))),
        ("donation 1 (22)", tx(body((uint(22), uint(1))))),
        ("treasury value 0 (21)", tx(body((uint(21), uint(0))))),
        ("ttl and validity start (3, 8)", tx(body((uint(3), uint(10)), (uint(8), uint(5))))),
        ("network id 0", tx(body((uint(15), uint(0))))),
        ("network id 2", tx(body((uint(15), uint(2))))),
        ("aux data hash (7)", tx(body((uint(7), bstr(h(0xAD, 32)))))),
        ("script integrity hash 31 bytes (11)", tx(body((uint(11), bstr(h(0xAE, 31)))))),
        (
            "collateral, return and total (13, 16, 17)",
            tx(body((uint(13), set258(TXIN)), (uint(16), OUT_LEGACY), (uint(17), uint(1)))),
        ),
        (
            "duplicate input",
            tx(
                cmap((uint(0), set258(TXIN, TXIN)), (uint(1), arr(OUT_LEGACY)), (uint(2), uint(1)))
            ),
        ),
        (
            "inputs without tag 258",
            tx(cmap((uint(0), arr(TXIN)), (uint(1), arr(OUT_LEGACY)), (uint(2), uint(1)))),
        ),
        (
            "inputs indefinite",
            tx(cmap((uint(0), indef(TXIN)), (uint(1), arr(OUT_LEGACY)), (uint(2), uint(1)))),
        ),
        ("non-minimal fee", tx(body(fee=b"\x1a\x00\x03\x0d\x40"))),
        (
            "non-minimal key",
            tx(b"\xa3\x18\x00" + set258(TXIN) + uint(1) + arr(OUT_LEGACY) + uint(2) + uint(1)),
        ),
        ("negative fee", tx(body(fee=uint(-1)))),
        ("fee over word64", tx(body(fee=tag(2, bstr(b"\x01" + b"\x00" * 8))))),
        ("indefinite body", tx(indef_body)),
        ("indefinite tx", b"\x9f" + body() + cmap() + TRUE + NULL + b"\xff"),
        ("3-element tx", arr(b, cmap(), NULL)),
        ("3-element tx with aux", arr(b, cmap(), cmap((uint(1), uint(1))))),
        ("5-element tx", arr(b, cmap(), TRUE, NULL, NULL)),
        ("2-element tx", arr(b, cmap())),
        ("4-element tx without a flag", arr(b, cmap(), NULL, NULL)),
        ("flag as an int", arr(b, cmap(), uint(1), NULL)),
        ("body as an array", tx(arr())),
        # Two-byte simple values below 32 (cborg reads them, RFC 8949 does not).
        ("flag as two-byte simple 21", arr(b, cmap(), b"\xf8\x15", NULL)),
        ("aux null as two-byte simple 22", arr(b, cmap(), TRUE, b"\xf8\x16")),
        ("3-element tx, aux two-byte simple 22", arr(b, cmap(), b"\xf8\x16")),
        ("witness datum two-byte simple 16", tx(wits=cmap((uint(4), arr(b"\xf8\x10"))))),
        ("aux metadata two-byte simple 20", tx(aux=cmap((uint(1), b"\xf8\x14")))),
        # Witnesses.
        ("vkey witness", tx(wits=cmap((uint(0), set258(_vkey_wit()))))),
        ("vkey witness 63-byte signature", tx(wits=cmap((uint(0), set258(_vkey_wit(sig=63)))))),
        ("vkey witness 65-byte signature", tx(wits=cmap((uint(0), set258(_vkey_wit(sig=65)))))),
        ("vkey witness 31-byte key", tx(wits=cmap((uint(0), set258(_vkey_wit(vkey=31)))))),
        ("vkey witnesses empty", tx(wits=cmap((uint(0), set258())))),
        ("vkey witness duplicate", tx(wits=cmap((uint(0), set258(_vkey_wit(), _vkey_wit()))))),
        (
            "bootstrap witness",
            tx(
                wits=cmap(
                    (
                        uint(2),
                        set258(arr(bstr(h(1, 32)), bstr(h(2, 64)), bstr(h(3, 32)), bstr(b"\xa0"))),
                    )
                )
            ),
        ),
        ("native script witness", tx(wits=cmap((uint(1), set258(native))))),
        ("native script witness non-minimal", tx(wits=cmap((uint(1), set258(native_nonminimal))))),
        ("witness key 8", tx(wits=cmap((uint(8), arr())))),
        (
            "witness duplicate key",
            tx(wits=head(5, 2) + uint(4) + arr(uint(0)) + uint(4) + arr(uint(1))),
        ),
        ("plutus v3 script witness", tx(wits=cmap((uint(7), arr(bstr(b"\x01\x02")))))),
        ("plutus v1 script witness empty", tx(wits=cmap((uint(3), arr())))),
        # Auxiliary data.
        ("aux shelley metadata", tx(aux=cmap((uint(1), tstr("hello"))))),
        ("aux metadata text 64", tx(aux=cmap((uint(1), tstr("a" * 64))))),
        ("aux metadata text 65", tx(aux=cmap((uint(1), tstr("a" * 65))))),
        ("aux metadata bytes 65", tx(aux=cmap((uint(1), bstr(h(4, 65)))))),
        ("aux metadata negative key", tx(aux=cmap((uint(-1), uint(0))))),
        (
            "aux metadata nested",
            tx(aux=cmap((uint(1), arr(cmap((uint(1), tstr("x"))), uint(-5))))),
        ),
        ("aux metadata non-minimal int", tx(aux=cmap((uint(1), b"\x19\x00\x01")))),
        ("aux metadata float", tx(aux=cmap((uint(1), b"\xf9\x00\x00")))),
        ("aux allegra form", tx(aux=arr(cmap(), arr(native)))),
        ("aux alonzo form", tx(aux=tag(259, cmap((uint(0), cmap((uint(1), uint(1)))))))),
        ("aux alonzo form empty", tx(aux=tag(259, cmap()))),
        ("aux alonzo form key 5", tx(aux=tag(259, cmap((uint(5), arr()))))),
        ("aux alonzo plutus v3", tx(aux=tag(259, cmap((uint(4), arr(bstr(b"\x01"))))))),
        ("aux as an int", tx(aux=uint(0))),
        # A null under an optional key is not an absent field: Haskell runs the field's
        # decoder on it (SparseKeyed, Coders.hs:545-592; wave I review).
        *[(f"body key {k} null", tx(body((uint(k), NULL)))) for k in (7, 11, 15, 16)],
        (
            "collateral return datum null",
            tx(body((uint(16), cmap((uint(0), bstr(ADDR)), (uint(1), uint(5)), (uint(2), NULL))))),
        ),
        *[
            (f"aux alonzo key {k} null", tx(aux=tag(259, cmap((uint(k), NULL)))))
            for k in (2, 3, 4)
        ],
        *tag_cases(),
    ]


#: Tags cborg leaves to the decoder and cbor2 resolves itself (shared values 28/29,
#: string references 256/25) or drops (self-describe 55799).
REFERENCE_TAGS = {
    28: "shareable",
    29: "shared ref",
    25: "string ref",
    256: "stringref namespace",
    55799: "self-describe",
}


def tag_cases() -> list[tuple[str, bytes]]:
    """Each tag around a ledger value: no ledger decoder skips a tag."""
    cases = []
    for t, what in REFERENCE_TAGS.items():
        cases += [
            (
                f"tag {t} ({what}) around the inputs",
                tx(
                    cmap(
                        (uint(0), tag(t, set258(TXIN))),
                        (uint(1), arr(OUT_LEGACY)),
                        (uint(2), uint(1)),
                    )
                ),
            ),
            (f"tag {t} ({what}) around the fee", tx(body(fee=tag(t, uint(1))))),
            (f"tag {t} ({what}) around the body", tx(tag(t, body()))),
            (f"tag {t} ({what}) around the witnesses", tx(wits=tag(t, cmap()))),
            (f"tag {t} ({what}) around the aux data", tx(aux=tag(t, cmap((uint(1), uint(1)))))),
            (f"tag {t} ({what}) around the tx", tag(t, tx())),
        ]
    return cases


# --- the mutation corpus -----------------------------------------------------------


def _chunk_txs() -> Iterator[bytes]:
    """Each Conway tx of the preview chunks, as ``[body, wits, valid, aux]``."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint

    for chunk in PREVIEW_CHUNKS:
        data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        for i in range(0, len(sec), 56):
            off = int.from_bytes(sec[i : i + 8])
            if data[off] != 0x82 or data[off + 1] != 7:
                continue
            parts, _ = _items(data, off + 2)
            bodies, _ = _items(data, parts[1])
            wits, _ = _items(data, parts[2])
            aux = {_uint(data, k): data[v : _skip(data, v)] for k, v in _pairs(data, parts[3])}
            invalid = {_uint(data, p) for p in _items(data, parts[4])[0]}
            for t, (b, w) in enumerate(zip(bodies, wits, strict=True)):
                yield (
                    b"\x84"
                    + data[b : _skip(data, b)]
                    + data[w : _skip(data, w)]
                    + (FALSE if t in invalid else TRUE)
                    + aux.get(t, NULL)
                )


#: How many of the pycardano fork's accepted Conway vectors start mutations.
FORK_MUTATION_BASES = 20


def mutation_bases() -> list[tuple[str, bytes]]:
    """The Haskell-written transactions the mutations start from (fixed choice)."""
    bases = [("conway tx.cbor golden", CONWAY_TX_GOLDEN.read_bytes())]
    accepted = [json.loads(x) for x in APPLY_TX.read_text().splitlines() if x]
    accepted = [r for r in accepted if r["accepted"]]
    bases += [(f"apply_tx {r['n']}", bytes.fromhex(r["cbor"])) for r in accepted[::22]]
    chunk = list(_chunk_txs())
    bases += [(f"preview tx {i}", raw) for i, raw in enumerate(chunk) if i % 21 == 0]
    fork = json.loads(FORK_VECTORS.read_text())["vectors"]
    fork = [
        v for v in fork if v["haskell_ok"] in (True, "True") and v.get("protocol_version", 10) >= 9
    ]
    # Every 20th, and only the first 20 of those: the fork appends its later vectors
    # (pycardano PRs #18 and #19 added 11,609 lines), which must not reshuffle a frozen
    # corpus. These 20 are the ones chosen at the freeze (``META["mutation_bases"]``).
    bases += [
        (f"fork {v['name']}", bytes.fromhex(v["cbor"])) for v in fork[::20][:FORK_MUTATION_BASES]
    ]
    return bases


def _body_span(raw: bytes) -> tuple[int, int]:
    from vibe.cardano.testing.tx_walk import _items, _skip

    parts, _ = _items(raw, 0)
    return parts[0], _skip(raw, parts[0])


def _rebuild_body(raw: bytes, edit: str, k: int, v: bytes) -> bytes:
    """Apply a structural ``edit`` to the body map of ``raw`` (a definite or indefinite map)."""
    from vibe.cardano.testing.tx_walk import _pairs, _skip

    s, e = _body_span(raw)
    entries = [(raw[a:b_], raw[b_ : _skip(raw, b_)]) for a, b_ in _pairs(raw, s)]
    if edit == "drop" and entries:
        entries.pop(k % len(entries))
    elif edit == "duplicate" and entries:
        entries.append(entries[k % len(entries)])
    elif edit == "add":
        entries.append((uint(k), v))
    elif edit == "swap" and len(entries) > 1:
        i = k % (len(entries) - 1)
        entries[i], entries[i + 1] = entries[i + 1], entries[i]
    elif edit == "empty" and entries:
        key, val = entries[k % len(entries)]
        entries[k % len(entries)] = (
            key,
            bytes([val[0] & 0xE0]) if val[0] >> 5 in (4, 5) else arr(),
        )
    elif edit == "nonminimal" and entries:
        i = k % len(entries)
        key, val = entries[i]
        if key[0] < 24:
            entries[i] = (b"\x18" + key, val)
    pairs = b"".join(a + b_ for a, b_ in entries)
    new = (b"\xbf" + pairs + b"\xff") if edit == "indefinite" else head(5, len(entries)) + pairs
    return raw[:s] + new + raw[e:]


def patch_of(base: bytes, mutated: bytes) -> list:
    """``[prefix, suffix, middle hex]``: ``mutated = base[:prefix] + middle + base[len - suffix:]``."""
    p = 0
    while p < min(len(base), len(mutated)) and base[p] == mutated[p]:
        p += 1
    q = 0
    while q < min(len(base), len(mutated)) - p and base[-1 - q] == mutated[-1 - q]:
        q += 1
    return [p, q, mutated[p : len(mutated) - q].hex()]


def apply_patch(base: bytes, patch: list) -> bytes:
    p, q, middle = patch
    return base[:p] + bytes.fromhex(middle) + base[len(base) - q :]


#: The Hypothesis seed of the mutation corpus (the module's number).
SEED = 71_111


def mutations(
    seed_bases: list[tuple[str, bytes]], n: int = MUTATIONS
) -> list[tuple[str, int, bytes]]:
    """``n`` distinct mutations ``(name, base index, bytes)``, drawn by Hypothesis from
    the fixed seed :data:`SEED`.

    ``@seed``, not ``derandomize=True``: a derandomized run seeds from a digest of the
    test function's source, so reformatting this file would draw another corpus. The
    draw also depends on what is imported: Hypothesis mixes in integer constants it
    finds in the loaded local modules (``_get_local_constants``). So the corpus is
    reproduced by ``python -m vibe.tools.oracle.conway_tx_vectors`` (``--check``), and
    the tests read the frozen patches instead of drawing again.
    """
    from hypothesis import HealthCheck, Phase, given, seed, settings
    from hypothesis import strategies as st

    found: dict[bytes, tuple[str, int]] = {}
    byte_ops = ("flip", "set", "insert", "delete", "truncate", "append")
    tx_ops = ("flag false", "drop flag", "aux null", "head 3", "head 5", "head indefinite")
    body_ops = ("drop", "duplicate", "add", "swap", "empty", "nonminimal", "indefinite")

    @seed(SEED)
    @settings(
        database=None,
        max_examples=2 * n,
        phases=[Phase.generate],
        suppress_health_check=list(HealthCheck),
        deadline=None,
    )
    @given(st.data())
    def draw(data: st.DataObject) -> None:
        base = data.draw(st.integers(0, len(seed_bases) - 1))
        name, raw = seed_bases[base]
        kind = data.draw(st.sampled_from(("byte", "tx", "body")))
        if kind == "byte":
            op = data.draw(st.sampled_from(byte_ops))
            i = data.draw(st.integers(0, len(raw) - 1))
            b = data.draw(st.integers(0, 255))
            mutated = {
                "flip": raw[:i] + bytes([raw[i] ^ (1 << (b % 8))]) + raw[i + 1 :],
                "set": raw[:i] + bytes([b]) + raw[i + 1 :],
                "insert": raw[:i] + bytes([b]) + raw[i:],
                "delete": raw[:i] + raw[i + 1 + b % 4 :],
                "truncate": raw[:i],
                "append": raw + bytes([b]),
            }[op]
            what = f"{op} {i} {b}"
        elif kind == "tx":
            op = data.draw(st.sampled_from(tx_ops))
            from vibe.cardano.testing.tx_walk import _items, _skip

            parts, _ = _items(raw, 0)
            items = [raw[p : _skip(raw, p)] for p in parts]
            if op == "flag false" and len(items) == 4:
                items[2] = FALSE
            elif op == "drop flag" and len(items) == 4:
                items.pop(2)
            elif op == "aux null":
                items[-1] = NULL
            if op == "head 5":
                items.append(NULL)
            if op == "head 3" and len(items) == 4:
                items.pop()
            joined = b"".join(items)
            mutated = (
                (b"\x9f" + joined + b"\xff")
                if op == "head indefinite"
                else head(4, len(items)) + joined
            )
            what = op
        else:
            op = data.draw(st.sampled_from(body_ops))
            k = data.draw(st.integers(0, 24))
            v = data.draw(st.sampled_from((uint(0), arr(), cmap(), bstr(h(9, 32)), uint(1))))
            mutated = _rebuild_body(raw, op, k, v)
            what = f"body {op} {k} {v.hex()}"
        if mutated not in found:
            found[mutated] = (f"{name}: {what}", base)

    draw()
    out = [(nm, base, raw) for raw, (nm, base) in found.items()][:n]
    if len(out) < n:
        raise RuntimeError(f"only {len(out)} distinct mutations drawn")
    return out


# --- the witness-set differential and the native scripts (M7.1.10b) -----------------

INT_MAX = 2**63 - 1
WORD64_MAX = 2**64 - 1
BIGNUM_2_64 = tag(2, bstr(b"\x01" + b"\x00" * 8))
KEY_HASH = bstr(h(0xB0))


def _require_sig() -> bytes:
    return arr(uint(0), KEY_HASH)


def nested_native(depth: int) -> bytes:
    """``[1, [[1, [... [0, keyhash] ...]]]]``: ``RequireAllOf`` nested ``depth`` deep."""
    return b"\x82\x01\x81" * depth + _require_sig()


def native_script_cases() -> list[tuple[str, bytes, bool | None]]:
    """``(name, timelock, expected)``: the bounds of ``Timelock``'s field decoders.

    ``RequireMOf``'s count is ``decodeInt`` (``Int``), a slot is ``SlotNo``'s
    ``decodeWord64`` (eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:246-259).
    ``expected`` is informational only; the oracle's answer is what is frozen.
    """
    return [
        ("mof int max", arr(uint(3), uint(INT_MAX), arr()), True),
        ("mof int max + 1", arr(uint(3), uint(INT_MAX + 1), arr()), False),
        ("mof int min", arr(uint(3), uint(-INT_MAX - 1), arr()), True),
        ("mof int min - 1", arr(uint(3), uint(-INT_MAX - 2), arr()), False),
        ("mof bignum", arr(uint(3), BIGNUM_2_64, arr()), False),
        ("start word64 max", arr(uint(4), uint(WORD64_MAX)), True),
        ("start word64 max + 1 (bignum)", arr(uint(4), BIGNUM_2_64), False),
        ("start negative", arr(uint(4), uint(-1)), False),
        ("expire word64 max", arr(uint(5), uint(WORD64_MAX)), True),
        ("expire word64 max + 1 (bignum)", arr(uint(5), BIGNUM_2_64), False),
        ("expire negative", arr(uint(5), uint(-1)), False),
        ("nested 2000", nested_native(2000), True),
        ("nested 15000", nested_native(15000), True),
    ]


def _script_ref_out(timelock: bytes) -> bytes:
    """A map-form output whose key 3 is ``24(bytes([0, timelock]))``."""
    ref = tag(24, bstr(arr(uint(0), timelock)))
    return cmap((uint(0), bstr(ADDR)), (uint(1), uint(5_000_000)), (uint(3), ref))


NATIVE_SCRIPT_PLACES = (
    "witness key 1",
    "aux allegra",
    "aux alonzo",
    "output ref",
    "collateral ref",
)


def native_script_tx(place: str, timelock: bytes) -> bytes:
    """A transaction whose only native script is ``timelock``, at ``place``."""
    if place == "witness key 1":
        return tx(wits=cmap((uint(1), set258(timelock))))
    if place == "aux allegra":
        return tx(aux=arr(cmap(), arr(timelock)))
    if place == "aux alonzo":
        return tx(aux=tag(259, cmap((uint(1), arr(timelock)))))
    if place == "output ref":
        return tx(
            cmap(
                (uint(0), set258(TXIN)),
                (uint(1), arr(_script_ref_out(timelock))),
                (uint(2), uint(1)),
            )
        )
    if place == "collateral ref":
        return tx(body((uint(13), set258(TXIN)), (uint(16), _script_ref_out(timelock))))
    raise ValueError(place)


def _boot_wit(
    vk: bytes = bstr(h(1, 32)),
    sig: bytes = bstr(h(2, 64)),
    cc: bytes = bstr(h(3, 32)),
    attrs: bytes = bstr(b"\xa0"),
    *extra: bytes,
) -> bytes:
    return arr(vk, sig, cc, attrs, *extra)


def _wits(key_: int, value: bytes) -> bytes:
    return tx(wits=cmap((uint(key_), value)))


_RDMR = arr(uint(0), uint(0), uint(0), arr(uint(1), uint(1)))  # [tag, index, data, ex units]
_RDMR_MAP_ENTRY = (arr(uint(0), uint(0)), arr(uint(0), arr(uint(1), uint(1))))


def witness_set_cases() -> list[tuple[str, bytes]]:
    """The witness-set differential: ``WitVKey``, ``BootstrapWitness``, redeemers, datums.

    ``WitVKey`` is ``decodeRecordNamed "WitVKey" (const 2)`` of a ``VKey`` and a
    ``SignedDSIGN`` (libs/cardano-ledger-core/src/Cardano/Ledger/Keys/WitVKey.hs:106-110),
    each ``decodeFixedSized`` (cardano-crypto-class Cardano/Crypto/DSIGN/Ed25519.hs:356-375:
    32 and 64 bytes). ``BootstrapWitness`` is ``decodeRecordNamed "BootstrapWitness"
    (const 4)`` (Keys/Bootstrap.hs:109-113): key, signature, a ``ChainCode`` whose 32-byte
    check starts at version 12 (Bootstrap.hs:79-85) and the attributes, a ``ByteArray``.
    The vkey and bootstrap sets are ``addrWitsSetDecoder`` (non-empty from 9, duplicates
    collapsed until 12; eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxWits.hs:633-649).
    """
    vk = _vkey_wit()
    vk_indef = indef(bstr(h(0xA1, 32)), bstr(h(0xA2, 64)))
    datum = uint(7)
    return [
        # WitVKey.
        ("wit vkey 33-byte key", _wits(0, set258(_vkey_wit(vkey=33)))),
        ("wit vkey empty key", _wits(0, set258(_vkey_wit(vkey=0)))),
        ("wit vkey empty signature", _wits(0, set258(_vkey_wit(sig=0)))),
        (
            "wit vkey 3 elements",
            _wits(0, set258(arr(bstr(h(0xA1, 32)), bstr(h(0xA2, 64)), uint(0)))),
        ),
        ("wit vkey 1 element", _wits(0, set258(arr(bstr(h(0xA1, 32)))))),
        ("wit vkey indefinite record", _wits(0, set258(vk_indef))),
        ("wit vkey key as text", _wits(0, set258(arr(tstr("a" * 32), bstr(h(0xA2, 64)))))),
        (
            "wit vkey signature in chunks",
            _wits(0, set258(arr(bstr(h(0xA1, 32)), _chunks(32, 32)))),
        ),
        ("wit vkey key in chunks", _wits(0, set258(arr(_chunks(16, 16), bstr(h(0xA2, 64)))))),
        ("wit vkey list without tag 258", _wits(0, arr(vk))),
        ("wit vkey indefinite list", _wits(0, indef(vk))),
        ("wit vkey two distinct", _wits(0, set258(vk, arr(bstr(h(0xA3, 32)), bstr(h(0xA4, 64)))))),
        ("wit vkey duplicate, list without tag", _wits(0, arr(vk, vk))),
        # BootstrapWitness.
        ("boot 31-byte key", _wits(2, set258(_boot_wit(vk=bstr(h(1, 31)))))),
        ("boot 33-byte key", _wits(2, set258(_boot_wit(vk=bstr(h(1, 33)))))),
        ("boot 63-byte signature", _wits(2, set258(_boot_wit(sig=bstr(h(2, 63)))))),
        ("boot 65-byte signature", _wits(2, set258(_boot_wit(sig=bstr(h(2, 65)))))),
        ("boot key in chunks", _wits(2, set258(_boot_wit(vk=_chunks(16, 16))))),
        ("boot signature in chunks", _wits(2, set258(_boot_wit(sig=_chunks(32, 32))))),
        ("boot chain code in chunks", _wits(2, set258(_boot_wit(cc=_chunks(16, 16))))),
        ("boot attributes in chunks", _wits(2, set258(_boot_wit(attrs=_chunks(1))))),
        ("boot 31-byte chain code", _wits(2, set258(_boot_wit(cc=bstr(h(3, 31)))))),
        ("boot 33-byte chain code", _wits(2, set258(_boot_wit(cc=bstr(h(3, 33)))))),
        ("boot empty chain code", _wits(2, set258(_boot_wit(cc=bstr(b""))))),
        ("boot chain code as text", _wits(2, set258(_boot_wit(cc=tstr("c" * 32))))),
        ("boot attributes empty bytes", _wits(2, set258(_boot_wit(attrs=bstr(b""))))),
        ("boot attributes not cbor", _wits(2, set258(_boot_wit(attrs=bstr(b"\xff\x00"))))),
        ("boot attributes as a map", _wits(2, set258(_boot_wit(attrs=cmap())))),
        ("boot attributes as text", _wits(2, set258(_boot_wit(attrs=tstr("a"))))),
        ("boot attributes as an int", _wits(2, set258(_boot_wit(attrs=uint(0))))),
        ("boot 3 elements", _wits(2, set258(arr(bstr(h(1, 32)), bstr(h(2, 64)), bstr(h(3, 32)))))),
        (
            "boot 5 elements",
            _wits(
                2,
                set258(
                    _boot_wit(
                        bstr(h(1, 32)), bstr(h(2, 64)), bstr(h(3, 32)), bstr(b"\xa0"), uint(0)
                    )
                ),
            ),
        ),
        (
            "boot indefinite record",
            _wits(2, set258(indef(bstr(h(1, 32)), bstr(h(2, 64)), bstr(h(3, 32)), bstr(b"\xa0")))),
        ),
        ("boot witnesses empty", _wits(2, set258())),
        ("boot witness duplicate", _wits(2, set258(_boot_wit(), _boot_wit()))),
        # Redeemers and datums (the forms; M7.1.10a's table has their hashes).
        ("redeemers empty map", _wits(5, cmap())),
        ("redeemers empty list", _wits(5, arr())),
        ("redeemers list form", _wits(5, arr(_RDMR))),
        ("redeemers map form", _wits(5, cmap(_RDMR_MAP_ENTRY))),
        ("redeemers list holding a map entry", _wits(5, arr(_RDMR, cmap(_RDMR_MAP_ENTRY)))),
        ("redeemers map holding a list entry", _wits(5, cmap((arr(uint(0), uint(0)), _RDMR)))),
        ("redeemers map duplicate pointer", _wits(5, head(5, 2) + b"".join(_RDMR_MAP_ENTRY) * 2)),
        ("redeemers list duplicate pointer", _wits(5, arr(_RDMR, _RDMR))),
        ("datums duplicate", _wits(4, set258(datum, datum))),
        ("datums duplicate, list without tag", _wits(4, arr(datum, datum))),
        ("datums empty", _wits(4, set258())),
        # The auxiliary data is chosen by its first token; a tag must be 259 (``TagD 259``).
        ("aux metadata map under tag 28", tx(aux=tag(28, cmap((uint(0), cmap()))))),
        ("aux metadata map under tag 260", tx(aux=tag(260, cmap((uint(0), cmap()))))),
    ]


def _script_ref_out_raw(key3: bytes) -> bytes:
    """A map-form output whose key 3 is ``key3`` as given."""
    return cmap((uint(0), bstr(ADDR)), (uint(1), uint(5_000_000)), (uint(3), key3))


def _ref_tx(place: str, out: bytes) -> bytes:
    if place == "output ref":
        return tx(cmap((uint(0), set258(TXIN)), (uint(1), arr(out)), (uint(2), uint(1))))
    return tx(body((uint(13), set258(TXIN)), (uint(16), out)))


def script_ref_head_cases() -> list[tuple[str, bytes]]:
    """The heads around a reference script (wave K review of M7.1.10b).

    ``decodeCIC "Script"`` is ``decodeNestedCborBytes`` = ``decodeNestedCborTag >>
    decodeBytes`` (libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:238-239):
    cborg's ``decodeTag`` takes tag 24 at any head width (an 8-byte head included), and
    ``decodeBytes`` is definite-only below version 12 (Decoding/Decoder.hs:358-363).
    """
    bad = arr(uint(3), uint(INT_MAX + 1), arr())  # ``RequireMOf`` count outside ``Int``
    good = arr(uint(3), uint(1), arr(_require_sig()))
    tag24_8 = b"\xdb" + (24).to_bytes(8, "big")
    out = []
    for place in ("output ref", "collateral ref"):
        for name, key3 in (
            ("tag 24 with an 8-byte head, script out of range", tag24_8 + bstr(arr(uint(0), bad))),
            ("tag 24 with an 8-byte head", tag24_8 + bstr(arr(uint(0), good))),
            (
                "tag 24 around indefinite-length bytes",
                tag(24, b"\x5f" + bstr(arr(uint(0), good)) + b"\xff"),
            ),
        ):
            out.append((f"script ref {name}, {place}", _ref_tx(place, _script_ref_out_raw(key3))))
    return out


def witness_group_cases() -> list[tuple[str, bytes]]:
    """Every row of the ``witness`` group, in order."""
    out = list(witness_set_cases())
    for name, timelock, _ in native_script_cases():
        for place in NATIVE_SCRIPT_PLACES:
            out.append((f"native script {name}, {place}", native_script_tx(place, timelock)))
    out.extend(script_ref_head_cases())
    return out


# --- asking the oracle -------------------------------------------------------------

_FAILURE = re.compile(r'DeserialiseFailure (\d+) "', re.S)


def _aux_slice(raw: bytes) -> bytes | None:
    from vibe.cardano.testing.tx_walk import _items, _skip

    parts, _ = _items(raw, 0)
    last = parts[-1]
    if raw[last] == 0xF6:
        return None
    return raw[last : _skip(raw, last)]


def _ask(oracle: SubprocessLedgerOracle, raw: bytes) -> dict:
    a = oracle.decode_detailed("tx", raw, era="conway", protocol_version=(VERSION, 0))  # type: ignore[arg-type]
    row: dict[str, object] = {"ok": a.ok}
    if a.ok:
        assert a.hash is not None and a.canonical_reencode is not None
        row["txid"] = a.hash.hex()
        row["reencode"] = a.canonical_reencode.hex()
        aux = _aux_slice(raw)
        if aux is not None:
            ax = oracle.decode_detailed(
                "auxdata", aux, era="conway", protocol_version=(VERSION, 0)
            )  # type: ignore[arg-type]
            assert ax.ok and ax.hash is not None, ax.error
            row["aux_hash"] = ax.hash.hex()
    else:
        row["error"] = a.error
        m = _FAILURE.search(a.error or "")
        if m:
            row["offset"] = int(m.group(1))
    return row


def _compact(row: dict) -> dict:
    """The oracle's re-encoding kept as its length and Blake2b-256 (the bytes are long)."""
    import hashlib

    if row["ok"]:
        reencode = bytes.fromhex(row.pop("reencode"))  # type: ignore[arg-type]
        row["reencode_len"] = len(reencode)
        row["reencode_blake2b"] = hashlib.blake2b(reencode, digest_size=32).hexdigest()
    return row


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    """Every row; a mutation is stored as a patch of its base, a preview tx by index."""
    out: list[dict] = []
    for name, raw in probe_cases() + plutus_data_cases():
        out.append(
            {"group": "probe", "name": name, "cbor": raw.hex(), "haskell": _ask(oracle, raw)}
        )
    bases = mutation_bases()
    for name, base, raw in mutations(bases):
        out.append(
            {
                "group": "mutation",
                "name": name,
                "base": base,
                "patch": patch_of(bases[base][1], raw),
                "haskell": _compact(_ask(oracle, raw)),
            }
        )
    # The preview ImmutableDB transactions, rebuilt from the chunks (``_chunk_txs`` order).
    for i, raw in enumerate(_chunk_txs()):
        out.append(
            {"group": "preview", "name": f"preview tx {i}", "haskell": _compact(_ask(oracle, raw))}
        )
    out.extend(witness_rows(oracle))
    return _numbered(out)


def witness_rows(oracle: SubprocessLedgerOracle) -> list[dict]:
    """The ``witness`` group (M7.1.10b): the encoding is stored, the answer compacted."""
    return [
        {
            "group": "witness",
            "name": name,
            "cbor": raw.hex(),
            "haskell": _compact(_ask(oracle, raw)),
        }
        for name, raw in witness_group_cases()
    ]


def _numbered(out: list[dict]) -> list[dict]:
    for i, r in enumerate(out):
        r["case"] = i
        r["version"] = VERSION
    return out


def _meta(rows: list[dict], image_id: str | None, target: object, witness_oracle: dict) -> dict:
    return {
        "oracle": {"image_id": image_id, "target": target},
        "witness_oracle": witness_oracle,
        "rows": len(rows),
        "probes": sum(r["group"] == "probe" for r in rows),
        "mutations": sum(r["group"] == "mutation" for r in rows),
        "preview": sum(r["group"] == "preview" for r in rows),
        "witness": sum(r["group"] == "witness" for r in rows),
        "mutation_bases": base_digests(),
        "accepted": sum(bool(r["haskell"]["ok"]) for r in rows),
        "regenerate": "python -m vibe.tools.oracle.conway_tx_vectors",
    }


def base_digests() -> list[list[str]]:
    """``[name, blake2b-256]`` of each mutation base, so a test sees a changed base."""
    import hashlib

    return [[n, hashlib.blake2b(raw, digest_size=32).hexdigest()] for n, raw in mutation_bases()]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument(
        "--group",
        choices=("witness",),
        help="ask the oracle for this group only and keep the other committed rows",
    )
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        this = {"image_id": oracle.image_id, "target": oracle.version().get("target")}
        if args.group == "witness":
            kept = [
                r
                for r in (json.loads(x) for x in OUT.read_text().splitlines() if x)
                if r["group"] != "witness"
            ]
            rows = _numbered(kept + witness_rows(oracle))
            old = json.loads(META.read_text())["oracle"]
            meta = _meta(rows, old["image_id"], old["target"], this)
        else:
            rows = run(oracle)
            meta = _meta(rows, this["image_id"], this["target"], this)
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    if args.check:
        same = OUT.read_text() == text
        print(f"{len(rows)} rows; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(this["image_id"])
    GOLDEN.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(rows)} rows written to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
