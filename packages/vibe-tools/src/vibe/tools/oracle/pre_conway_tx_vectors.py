"""Freeze Haskell's verdicts on Shelley, Allegra, Mary, Alonzo and Babbage transactions (m7.1.15a).

Every row is one transaction of one era, asked twice of the pinned 11.2.4 ledger oracle
(infra/ledger-oracle, op ``decode``):

* kind ``tx`` with ``era=<era>`` at the era's ``eraProtVerLow`` (Shelley 2, Allegra 3,
  Mary 4, Alonzo 5, Babbage 7): ``decodeFullAnnotator`` of ``Tx TopTx era``
  (cardano-ledger-binary Decoding.hs:171-179). An accepted row records ``txIdTx`` and
  the length and Blake2b-256 of the oracle's re-encoding (``serialize'`` at that
  version: ``ShelleyTx``'s three items, ``AlonzoTx``'s four);
* kind ``gentx`` on ``[era_index, tag24(tx)]``: the hard-fork ``GenTx`` decoder the node
  runs on node-to-node tx-submission (``CardanoNodeToNodeVersion2``), byte for byte the
  path a submitted transaction takes (ouroboros-consensus-cardano
  Shelley/Ledger/Mempool.hs:285-290 at the era's ``eraDecoder``).

A refused row records cborg's ``DeserialiseFailure`` text (and offset when there is one).

Groups, per era:

* ``probe``: hand-built encodings: every body key 0-25 injected into the era's body
  (the cross-era keys: a mint in Shelley, Alonzo keys in Mary, Babbage keys in Alonzo,
  Conway keys 19-22 in Babbage, the update key 6), a missing ttl, three against four
  items, the is-valid flag, multi-asset values before Mary, output forms, ``MultiSig``
  against ``Timelock`` constructors, witness keys 0-8 and Plutus script lists per
  language, the auxiliary-data forms (map, ``[metadata, scripts]``, tag 259 and its
  keys), sets with tag 258, and the 1.11 probe classes (signature and key lengths,
  non-minimal and indefinite encodings, trailing bytes);
* ``mutation``: a seeded Hypothesis corpus (``@seed``) of 1000 mutations of
  Haskell-written transactions of the era: the ``GenTx_<Era>`` consensus golden's, the
  era's ``tx.cbor`` ledger golden without its update and genesis/MIR certificates
  (forms the fork could not judge when the corpus was frozen; since the M7.1.4e repin
  the whole goldens decode, in ``test_codec_goldens.py``), the Alonzo transactions of the
  preview chunks 00000-00001 (as Alonzo and Babbage, and as three items for the
  Shelley-family eras) and accepted Conway ``apply_tx`` vectors (as Babbage). Byte
  flips, inserts, deletes, truncations and appends, envelope edits (flag, length) and
  body-map edits;
* ``preview`` (Alonzo only): every Alonzo transaction of the preview chunks 00000-00001
  as it is, for the block-side check (the chunk's blocks decode with these TxIds).

Third file, ``preview-history/pre_conway_tx.oracle.jsonl`` (``--group preview-history``,
M7.1.15's full-history gate, VNODE-561): the ``preview`` group over the pre-Conway rows
of the preview history's oracle sample (:mod:`vibe.tools.oracle.preview_history`, every
Alonzo and Babbage row of ``oracle_sample.jsonl``), each transaction rebuilt from its
block as ``alonzoSegwitTx`` does (Alonzo/BlockBody/Internal.hs:294-309) and asked as
above (``tx`` at ``eraProtVerLow``, ``gentx``). The chunks are not in the repository, so
a row keeps the transaction's sample ``id``, length and Blake2b-256 in place of its
bytes; the bytes are rebuilt from a preview ImmutableDB (``--immutable``).

Second file, ``pre_conway_apply_tx.oracle.jsonl``: ``matchTx`` end to end. Each
accepted Conway ``apply_tx`` vector (``tests/conformance/vectors/ledger``) is turned
into Babbage transactions (:func:`babbage_variants`) and applied with op ``apply_tx``
``era=babbage`` to the Conway devnet ledger as the mempool had it before that vector
(LedgerOracle/Ledger.hs ``decodeGenTx``: ``GenTxBabbage``). Haskell's mempool then runs
``matchTx`` (HardFork/Combinator/InjectTxs.hs:215-246): re-serialise the Babbage
``GenTx`` and decode it as Conway; a failure is ``ApplyTxErrWrongEra``. Each row records
the verdict, the stage, whether it was ``WrongEra`` and the ``ApplyTxErr`` CBOR; the
transaction itself is rebuilt from the vector (:func:`apply_row_bytes`).

Usage (needs a pinned image)::

    python -m vibe.tools.oracle.pre_conway_tx_vectors          # write the vectors
    python -m vibe.tools.oracle.pre_conway_tx_vectors --check  # compare with the oracle
    python -m vibe.tools.oracle.pre_conway_tx_vectors --group native  # the native-script rows
    python -m vibe.tools.oracle.pre_conway_tx_vectors --group preview-history --immutable DIR
"""

from __future__ import annotations

import argparse
import hashlib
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
    tag,
    uint,
)
from vibe.tools.oracle.conway_tx_vectors import apply_patch, patch_of
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/eras/golden"
OUT = GOLDEN / "pre_conway_tx.oracle.jsonl"
META = GOLDEN / "pre_conway_tx.oracle.meta.json"
LEDGER = REPO / "vendor/cardano-ledger/eras"
N2N = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)
APPLY_TX = REPO / "tests/conformance/vectors/ledger/apply_tx.jsonl"
IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
ALONZO_CHUNKS = (0, 1)
MUTATIONS = 1000

#: ``eraProtVerLow`` and the hard-fork ``NS`` index of each era.
ERAS: dict[str, tuple[int, int]] = {
    "shelley": (2, 1),
    "allegra": (3, 2),
    "mary": (4, 3),
    "alonzo": (5, 4),
    "babbage": (7, 5),
}
_FLAGGED = frozenset({"alonzo", "babbage"})

TRUE = b"\xf5"
FALSE = b"\xf4"

# --- the transaction around a case -------------------------------------------------

TXIN = arr(bstr(h(0xE0, 32)), uint(0))
ADDR = b"\x60" + h(0xE1)  # enterprise, key hash, testnet
OUT_LEGACY = arr(bstr(ADDR), uint(5_000_000))
POLICY = h(0xD0)
ASSETS = cmap((bstr(POLICY), cmap((bstr(b"tok"), uint(1)))))
MA_VALUE = arr(uint(5_000_000), ASSETS)


def body(era: str, *extra: tuple[bytes, bytes], fee: bytes = uint(200_000)) -> bytes:
    """``{0: inputs, 1: [output], 2: fee, 3: ttl (Shelley), extra...}``."""
    base = [(uint(0), arr(TXIN)), (uint(1), arr(OUT_LEGACY)), (uint(2), fee)]
    if era == "shelley":
        base.append((uint(3), uint(10_000_000)))
    return cmap(*base, *extra)


def tx(era: str, b: bytes | None = None, wits: bytes = cmap(), aux: bytes = NULL) -> bytes:
    """The era's envelope: three items to Mary, four (with the flag) from Alonzo."""
    b = body(era) if b is None else b
    if era in _FLAGGED:
        return arr(b, wits, TRUE, aux)
    return arr(b, wits, aux)


def _vkey_wit(vkey: int = 32, sig: int = 64) -> bytes:
    return arr(bstr(h(0xA1, vkey)), bstr(h(0xA2, sig)))


def _boot_wit() -> bytes:
    return arr(bstr(h(0xB1, 32)), bstr(h(0xB2, 64)), bstr(h(0xB3, 32)), bstr(b"\xa0"))


SIG_SCRIPT = arr(uint(0), bstr(h(0xC1)))
TIME_START = arr(uint(4), uint(100))
TIME_EXPIRE = arr(uint(5), uint(100))
#: A minimal Plutus script (flat bytes: version 1.0.0, a constant) as the bytes a witness
#: set carries; Haskell checks only the language and (from Conway) well-formedness.
PLUTUS = bstr(bytes.fromhex("4e4d01000033222220051200120011"))

# Plausible values for an injected body key (the field's own type).
KEY_VALUES: dict[int, bytes] = {
    3: uint(10_000_000),
    4: arr(arr(uint(0), arr(uint(0), bstr(h(0xC2))))),
    5: cmap((bstr(b"\xe0" + h(0xC3)), uint(1))),
    6: arr(cmap(), uint(0)),
    7: bstr(h(0xAD, 32)),
    8: uint(5),
    9: ASSETS,
    10: uint(0),
    11: bstr(h(0xAE, 32)),
    12: uint(0),
    13: arr(TXIN),
    14: arr(bstr(h(0xC4))),
    15: uint(0),
    16: OUT_LEGACY,
    17: uint(1),
    18: arr(TXIN),
    19: cmap(
        (arr(uint(0), bstr(h(0xC5))), cmap((arr(bstr(h(0xC6, 32)), uint(0)), arr(uint(1), NULL))))
    ),
    20: arr(
        arr(uint(1), bstr(b"\xe0" + h(0xC7)), arr(uint(6)), arr(bstr(b"u"), bstr(h(0xC8, 32))))
    ),
    21: uint(1),
    22: uint(1),
    23: uint(0),
    24: uint(0),
    25: uint(0),
}


def probe_cases(era: str) -> list[tuple[str, bytes]]:
    """The hand-built encodings of one era (names are the test ids)."""
    b = body(era)
    flagged = era in _FLAGGED
    cases: list[tuple[str, bytes]] = [
        ("base", tx(era)),
        ("trailing byte", tx(era) + b"\x00"),
        ("indefinite tx", b"\x9f" + tx(era)[1:] + b"\xff"),
        ("indefinite body", tx(era, b"\xbf" + b[1:] + b"\xff")),
        ("non-minimal fee", tx(era, body(era, fee=b"\x1a\x00\x03\x0d\x40"))),
        ("negative fee", tx(era, body(era, fee=uint(-1)))),
        ("non-minimal key", tx(era, bytes([b[0]]) + b"\x18\x00" + b[1:])),
        ("duplicate key 2 (fee)", tx(era, body(era, (uint(2), uint(1))))),
        ("body as an array", tx(era, arr())),
        (
            "missing fee",
            tx(era, cmap((uint(0), arr(TXIN)), (uint(1), arr(OUT_LEGACY)), (uint(3), uint(9)))),
        ),
        (
            "missing inputs",
            tx(era, cmap((uint(1), arr(OUT_LEGACY)), (uint(2), uint(1)), (uint(3), uint(9)))),
        ),
        (
            "missing ttl",
            tx(era, cmap((uint(0), arr(TXIN)), (uint(1), arr(OUT_LEGACY)), (uint(2), uint(1)))),
        ),
        ("2-element tx", arr(b, cmap())),
        ("3-element tx", arr(b, cmap(), NULL)),
        ("3-element tx with aux", arr(b, cmap(), cmap((uint(1), uint(1))))),
        ("4-element tx, flag true", arr(b, cmap(), TRUE, NULL)),
        ("4-element tx, flag false", arr(b, cmap(), FALSE, NULL)),
        ("4-element tx without a flag", arr(b, cmap(), NULL, NULL)),
        ("5-element tx", arr(b, cmap(), TRUE, NULL, NULL)),
        ("flag as an int", arr(b, cmap(), uint(1), NULL)),
        ("inputs with tag 258", tx(era, body(era, (uint(0), tag(258, arr(TXIN)))))),
        ("inputs empty", tx(era, _with(era, 0, arr()))),
        ("inputs duplicate", tx(era, _with(era, 0, arr(TXIN, TXIN)))),
        ("inputs indefinite", tx(era, _with(era, 0, indef(TXIN)))),
        ("outputs empty", tx(era, _with(era, 1, arr()))),
        ("output multi-asset value", tx(era, _with(era, 1, arr(arr(bstr(ADDR), MA_VALUE))))),
        (
            "output multi-asset value, no assets",
            tx(era, _with(era, 1, arr(arr(bstr(ADDR), arr(uint(1), cmap()))))),
        ),
        (
            "output multi-asset zero quantity",
            tx(
                era,
                _with(
                    era,
                    1,
                    arr(
                        arr(
                            bstr(ADDR),
                            arr(uint(1), cmap((bstr(POLICY), cmap((bstr(b"t"), uint(0)))))),
                        )
                    ),
                ),
            ),
        ),
        (
            "output with a datum hash",
            tx(era, _with(era, 1, arr(arr(bstr(ADDR), uint(1), bstr(h(0xDA, 32)))))),
        ),
        (
            "output as a map",
            tx(era, _with(era, 1, arr(cmap((uint(0), bstr(ADDR)), (uint(1), uint(1)))))),
        ),
        (
            "output map, inline datum",
            tx(
                era,
                _with(
                    era,
                    1,
                    arr(
                        cmap(
                            (uint(0), bstr(ADDR)),
                            (uint(1), uint(1)),
                            (uint(2), arr(uint(1), tag(24, bstr(uint(0))))),
                        )
                    ),
                ),
            ),
        ),
        (
            "output map, reference script",
            tx(
                era,
                _with(
                    era,
                    1,
                    arr(
                        cmap(
                            (uint(0), bstr(ADDR)),
                            (uint(1), uint(1)),
                            (uint(3), tag(24, bstr(arr(uint(0), SIG_SCRIPT)))),
                        )
                    ),
                ),
            ),
        ),
        (
            "output 3-item, no datum hash",
            tx(era, _with(era, 1, arr(arr(bstr(ADDR), uint(1), NULL)))),
        ),
        (
            "output coin over word64",
            tx(era, _with(era, 1, arr(arr(bstr(ADDR), tag(2, bstr(b"\x01" + b"\x00" * 8)))))),
        ),
        ("certificates empty (4)", tx(era, body(era, (uint(4), arr())))),
        ("withdrawals empty (5)", tx(era, body(era, (uint(5), cmap())))),
        ("mint empty (9)", tx(era, body(era, (uint(9), cmap())))),
        ("mint null (9)", tx(era, body(era, (uint(9), NULL)))),
        (
            "mint negative (9)",
            tx(era, body(era, (uint(9), cmap((bstr(POLICY), cmap((bstr(b"t"), uint(-1)))))))),
        ),
        (
            "mint zero (9)",
            tx(era, body(era, (uint(9), cmap((bstr(POLICY), cmap((bstr(b"t"), uint(0)))))))),
        ),
        ("collateral empty (13)", tx(era, body(era, (uint(13), arr())))),
        ("required signers empty (14)", tx(era, body(era, (uint(14), arr())))),
        ("reference inputs empty (18)", tx(era, body(era, (uint(18), arr())))),
        ("network id 2 (15)", tx(era, body(era, (uint(15), uint(2))))),
        (
            "update with a malformed epoch (6)",
            tx(era, body(era, (uint(6), arr(cmap(), bstr(b"x"))))),
        ),
        ("update of 1 item (6)", tx(era, body(era, (uint(6), arr(cmap()))))),
        (
            "certificate genesis delegation (5)",
            tx(
                era,
                body(era, (uint(4), arr(arr(uint(5), bstr(h(1)), bstr(h(2)), bstr(h(3, 32)))))),
            ),
        ),
        (
            "certificate stake registration (0)",
            tx(era, body(era, (uint(4), arr(arr(uint(0), arr(uint(0), bstr(h(0xC2)))))))),
        ),
        (
            "certificate conway registration (7)",
            tx(era, body(era, (uint(4), arr(arr(uint(7), arr(uint(0), bstr(h(0xC2))), uint(2)))))),
        ),
    ]
    # Every body key, with a value of its own type.
    for k, v in KEY_VALUES.items():
        cases.append((f"body key {k}", tx(era, body(era, (uint(k), v)))))
    # Every body key as null (only Allegra's key 9, at type (), is nullable).
    for k in range(19):
        cases.append(
            (
                f"body key {k} null",
                tx(era, body(era, (uint(k), NULL)))
                if k > 3 or (k == 3 and era != "shelley")
                else tx(era, _with(era, k, NULL)),
            )
        )
    # Witness keys 0-8 as empty lists and as null, and the script languages.
    for k in range(9):
        cases.append((f"witness key {k} null", tx(era, wits=cmap((uint(k), NULL)))))
    for k in range(9):
        cases.append((f"witness key {k} empty", tx(era, wits=cmap((uint(k), arr())))))
    cases += [
        ("vkey witness", tx(era, wits=cmap((uint(0), arr(_vkey_wit()))))),
        ("vkey witness 63-byte signature", tx(era, wits=cmap((uint(0), arr(_vkey_wit(sig=63)))))),
        ("vkey witness 65-byte signature", tx(era, wits=cmap((uint(0), arr(_vkey_wit(sig=65)))))),
        ("vkey witness 31-byte key", tx(era, wits=cmap((uint(0), arr(_vkey_wit(vkey=31)))))),
        ("vkey witnesses with tag 258", tx(era, wits=cmap((uint(0), tag(258, arr(_vkey_wit())))))),
        ("vkey witness duplicate", tx(era, wits=cmap((uint(0), arr(_vkey_wit(), _vkey_wit()))))),
        ("bootstrap witness", tx(era, wits=cmap((uint(2), arr(_boot_wit()))))),
        ("witness duplicate key 0", tx(era, wits=b"\xa2" + uint(0) + arr() + uint(0) + arr())),
        ("native script signature", tx(era, wits=cmap((uint(1), arr(SIG_SCRIPT))))),
        (
            "native script all-of",
            tx(era, wits=cmap((uint(1), arr(arr(uint(1), arr(SIG_SCRIPT)))))),
        ),
        (
            "native script m-of-n",
            tx(era, wits=cmap((uint(1), arr(arr(uint(3), uint(1), arr(SIG_SCRIPT)))))),
        ),
        ("native script time start (4)", tx(era, wits=cmap((uint(1), arr(TIME_START))))),
        ("native script time expire (5)", tx(era, wits=cmap((uint(1), arr(TIME_EXPIRE))))),
        (
            "native script nested time start",
            tx(era, wits=cmap((uint(1), arr(arr(uint(1), arr(TIME_START)))))),
        ),
        ("native script tag 6", tx(era, wits=cmap((uint(1), arr(arr(uint(6), uint(1))))))),
        ("plutus v1 script (3)", tx(era, wits=cmap((uint(3), arr(PLUTUS))))),
        ("plutus v2 script (6)", tx(era, wits=cmap((uint(6), arr(PLUTUS))))),
        ("plutus v3 script (7)", tx(era, wits=cmap((uint(7), arr(PLUTUS))))),
        ("witness datum (4)", tx(era, wits=cmap((uint(4), arr(uint(1)))))),
        (
            "redeemer list (5)",
            tx(
                era,
                wits=cmap((uint(5), arr(arr(uint(0), uint(0), uint(1), arr(uint(1), uint(1)))))),
            ),
        ),
        (
            "redeemer map (5)",
            tx(
                era,
                wits=cmap(
                    (uint(5), cmap((arr(uint(0), uint(0)), arr(uint(1), arr(uint(1), uint(1))))))
                ),
            ),
        ),
        ("witness set as an array", tx(era, wits=arr())),
    ]
    # Auxiliary data forms.
    meta = cmap((uint(1), uint(1)))
    cases += [
        ("aux metadata map", tx(era, aux=meta)),
        ("aux metadata empty map", tx(era, aux=cmap())),
        ("aux metadata text 65 bytes", tx(era, aux=cmap((uint(1), b"\x78\x41" + b"a" * 65)))),
        ("aux metadata bytes 65", tx(era, aux=cmap((uint(1), bstr(b"\x00" * 65))))),
        ("aux metadata non-minimal int", tx(era, aux=cmap((uint(1), b"\x18\x01")))),
        ("aux list form", tx(era, aux=arr(meta, arr()))),
        ("aux list form with a timelock", tx(era, aux=arr(meta, arr(TIME_START)))),
        ("aux list form with a signature script", tx(era, aux=arr(meta, arr(SIG_SCRIPT)))),
        ("aux list form of 3", tx(era, aux=arr(meta, arr(), arr()))),
        ("aux tag 259 empty", tx(era, aux=tag(259, cmap()))),
        ("aux tag 259 metadata", tx(era, aux=tag(259, cmap((uint(0), meta))))),
        ("aux tag 259 native scripts", tx(era, aux=tag(259, cmap((uint(1), arr(SIG_SCRIPT)))))),
        ("aux tag 259 plutus v1", tx(era, aux=tag(259, cmap((uint(2), arr(PLUTUS)))))),
        ("aux tag 259 plutus v2", tx(era, aux=tag(259, cmap((uint(3), arr(PLUTUS)))))),
        ("aux tag 259 plutus v3", tx(era, aux=tag(259, cmap((uint(4), arr(PLUTUS)))))),
        ("aux tag 259 plutus v1 empty", tx(era, aux=tag(259, cmap((uint(2), arr()))))),
        ("aux tag 259 plutus v2 empty", tx(era, aux=tag(259, cmap((uint(3), arr()))))),
        ("aux tag 259 key 6", tx(era, aux=tag(259, cmap((uint(6), arr()))))),
        ("aux tag 259 metadata null", tx(era, aux=tag(259, cmap((uint(0), NULL))))),
        ("aux tag 259 native scripts null", tx(era, aux=tag(259, cmap((uint(1), NULL))))),
        ("aux tag 259 plutus v1 null", tx(era, aux=tag(259, cmap((uint(2), NULL))))),
        ("aux list form, scripts null", tx(era, aux=arr(meta, NULL))),
        ("aux metadata value null", tx(era, aux=cmap((uint(1), NULL)))),
        ("aux tag 258", tx(era, aux=tag(258, cmap()))),
        ("aux as an int", tx(era, aux=uint(1))),
    ]
    if not flagged:
        cases.append(("3-element tx, flag in the aux place", arr(b, cmap(), TRUE)))
    # The pinned fork's known defect classes (m7.1.8, m7.1.11; held for the VNODE-686 repin).
    big = cmap(*((bstr(i.to_bytes(2, "big")), uint(1)) for i in range(1489)))
    deep = b"\x81" * 450 + b"\x00"
    cases += [
        (
            "fork defect: asset name as indefinite bytes",
            tx(
                era,
                _with(
                    era,
                    1,
                    arr(
                        arr(
                            bstr(ADDR),
                            arr(
                                uint(1),
                                cmap(
                                    (bstr(POLICY), cmap((b"\x5f" + bstr(b"t") + b"\xff", uint(1))))
                                ),
                            ),
                        )
                    ),
                ),
            ),
        ),
        (
            "fork defect: 1489 assets under one policy",
            tx(era, _with(era, 1, arr(arr(bstr(ADDR), arr(uint(1), cmap((bstr(POLICY), big))))))),
        ),
        (
            "fork defect: plutus v3 reference script",
            tx(
                era,
                _with(
                    era,
                    1,
                    arr(
                        cmap(
                            (uint(0), bstr(ADDR)),
                            (uint(1), uint(1)),
                            (uint(3), tag(24, bstr(arr(uint(3), PLUTUS)))),
                        )
                    ),
                ),
            ),
        ),
        ("fork defect: witness datum nested 450 deep", tx(era, wits=cmap((uint(4), arr(deep))))),
    ]
    return cases


def _with(era: str, key: int, value: bytes) -> bytes:
    """The era's base body with ``key`` replaced by ``value``."""
    entries = {0: arr(TXIN), 1: arr(OUT_LEGACY), 2: uint(200_000)}
    if era == "shelley":
        entries[3] = uint(10_000_000)
    entries[key] = value
    return cmap(*((uint(k), v) for k, v in entries.items()))


# --- Haskell-written bases ----------------------------------------------------------


def _items_of(raw: bytes, pos: int) -> list[bytes]:
    from vibe.cardano.testing.tx_walk import _items, _skip

    parts, _ = _items(raw, pos)
    return [raw[p : _skip(raw, p)] for p in parts]


def _gentx_tx(era: str) -> bytes:
    from vibe.cardano.testing.tx_walk import _items

    data = (N2N / f"GenTx_{era.capitalize()}").read_bytes()
    parts, _ = _items(data, 0)
    tagged = data[parts[1] :]
    # tag 24 (0xd8 0x18), then a byte string head.
    from vibe.cardano.testing.tx_walk import _bytes

    assert tagged[:2] == b"\xd8\x18"
    return _bytes(tagged, 2)


def _ledger_golden_without_unjudgeable(era: str) -> bytes:
    """The era's ``tx.cbor`` without key 6 and without certificates 5 and 6.

    The mutation base of the frozen corpus, chosen before the fork decoded those forms
    (pycardano PR #18, M7.1.4e); kept so the frozen rows stand.
    """
    from vibe.cardano.testing.tx_walk import _pairs, _skip, _uint

    raw = (LEDGER / era / "impl/golden/tx.cbor").read_bytes()
    items = _items_of(raw, 0)
    b = items[0]
    entries = []
    for k, v in _pairs(b, 0):
        key = _uint(b, k)
        val = b[v : _skip(b, v)]
        if key == 6:
            continue
        if key == 4:
            certs = [c for c in _items_of(val, 0) if c[1] not in (5, 6)]
            val = arr(*certs)
        entries.append((b[k:v], val))
    items[0] = head(5, len(entries)) + b"".join(k + v for k, v in entries)
    return head(4, len(items)) + b"".join(items)


def _alonzo_chunk_txs() -> Iterator[bytes]:
    """Each Alonzo transaction of the preview chunks 00000-00001, as ``[body, wits, valid, aux]``."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint

    for chunk in ALONZO_CHUNKS:
        data = (IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        for i in range(0, len(sec), 56):
            off = int.from_bytes(sec[i : i + 8])
            if data[off] != 0x82 or data[off + 1] != 5:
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


def _three(raw: bytes) -> bytes:
    """A four-item transaction as ``[body, wits, aux]`` (the Shelley envelope)."""
    items = _items_of(raw, 0)
    if len(items) == 4:
        items.pop(2)
    return arr(*items)


def mutation_bases(era: str) -> list[tuple[str, bytes]]:
    """The Haskell-written transactions the era's mutations start from (fixed choice)."""
    flagged = era in _FLAGGED
    bases = [
        (f"GenTx_{era.capitalize()} golden tx", _gentx_tx(era)),
        (
            f"{era} tx.cbor golden without update and genesis/MIR certificates",
            _ledger_golden_without_unjudgeable(era),
        ),
    ]
    preview = list(_alonzo_chunk_txs())
    pick = preview[:: max(1, len(preview) // 6)][:6]
    bases += [
        (f"preview alonzo tx {i}", raw if flagged else _three(raw)) for i, raw in enumerate(pick)
    ]
    if era == "babbage":
        accepted = [json.loads(x) for x in APPLY_TX.read_text().splitlines() if x]
        accepted = [r for r in accepted if r["accepted"]]
        bases += [(f"apply_tx {r['n']}", bytes.fromhex(r["cbor"])) for r in accepted[::40]]
    return bases


#: The Hypothesis seed of each era's mutation corpus.
SEEDS = {"shelley": 71_152, "allegra": 71_153, "mary": 71_154, "alonzo": 71_155, "babbage": 71_157}


def _rebuild_map(raw: bytes, item: int, edit: str, k: int, v: bytes) -> bytes:
    """Apply a structural ``edit`` to the map that is item ``item`` of ``raw`` (0 the body,
    1 the witness set); a non-map item is left as it is.
    """
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip

    parts, _ = _items(raw, 0)
    if item >= len(parts) or raw[parts[item]] >> 5 != 5:
        return raw
    s, e = parts[item], _skip(raw, parts[item])
    entries = [(raw[a:b_], raw[b_ : _skip(raw, b_)]) for a, b_ in _pairs(raw, s)]
    if edit == "drop" and entries:
        entries.pop(k % len(entries))
    elif edit == "duplicate" and entries:
        entries.append(entries[k % len(entries)])
    elif edit == "add":
        entries.append((uint(k), v))
    elif edit == "replace" and entries:
        entries[k % len(entries)] = (entries[k % len(entries)][0], v)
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


#: Values the body edits draw from (each a field type of some era).
BODY_VALUES = (
    uint(0),
    arr(),
    cmap(),
    bstr(h(9, 32)),
    uint(1),
    NULL,
    MA_VALUE,
    ASSETS,
    arr(TXIN),
    OUT_LEGACY,
)
#: Values the witness-set edits draw from.
WITS_VALUES = (
    arr(),
    NULL,
    arr(_vkey_wit()),
    arr(_vkey_wit(sig=63)),
    arr(SIG_SCRIPT),
    arr(TIME_START),
    arr(PLUTUS),
    arr(uint(1)),
    tag(258, arr(_vkey_wit())),
)
#: Auxiliary data the aux edits put in the last item.
AUX_VALUES = (
    cmap((uint(1), uint(1))),
    arr(cmap(), arr()),
    arr(cmap(), arr(TIME_START)),
    tag(259, cmap()),
    tag(259, cmap((uint(1), arr(SIG_SCRIPT)))),
    tag(259, cmap((uint(2), arr(PLUTUS)))),
    tag(259, cmap((uint(3), arr()))),
    uint(0),
)


def mutations(
    era: str, seed_bases: list[tuple[str, bytes]], n: int = MUTATIONS
) -> list[tuple[str, int, bytes]]:
    """``n`` distinct mutations ``(name, base index, bytes)`` drawn from the era's seed.

    As in :func:`vibe.tools.oracle.conway_tx_vectors.mutations`, the draw depends on the
    loaded modules, so the corpus is reproduced by this module's ``--check`` and the
    tests read the frozen patches.
    """
    from hypothesis import HealthCheck, Phase, given, seed, settings
    from hypothesis import strategies as st

    found: dict[bytes, tuple[str, int]] = {}
    byte_ops = ("flip", "set", "insert", "delete", "truncate", "append")
    tx_ops = (
        "flag false",
        "flag true",
        "drop flag",
        "aux null",
        "head 3",
        "head 4",
        "head 5",
        "head indefinite",
    )
    body_ops = (
        "drop",
        "duplicate",
        "add",
        "add",
        "replace",
        "swap",
        "empty",
        "nonminimal",
        "indefinite",
    )

    @seed(SEEDS[era])
    @settings(
        database=None,
        max_examples=3 * n,
        phases=[Phase.generate],
        suppress_health_check=list(HealthCheck),
        deadline=None,
    )
    @given(st.data())
    def draw(data: st.DataObject) -> None:
        base = data.draw(st.integers(0, len(seed_bases) - 1))
        name, raw = seed_bases[base]
        kind = data.draw(st.sampled_from(("byte", "byte", "tx", "body", "body", "wits", "aux")))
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
            items = _items_of(raw, 0)
            flagged = len(items) == 4
            if op == "flag false" and flagged:
                items[2] = FALSE
            elif op == "flag true" and not flagged:
                items.insert(2, TRUE)
            elif op == "drop flag" and flagged:
                items.pop(2)
            elif op == "aux null":
                items[-1] = NULL
            elif op == "head 5":
                items.append(NULL)
            elif op == "head 3" and flagged:
                items.pop()
            elif op == "head 4" and not flagged:
                items.append(NULL)
            joined = b"".join(items)
            mutated = (
                (b"\x9f" + joined + b"\xff")
                if op == "head indefinite"
                else head(4, len(items)) + joined
            )
            what = op
        elif kind == "aux":
            v = data.draw(st.sampled_from(AUX_VALUES))
            items = _items_of(raw, 0)
            items[-1] = v
            mutated = head(4, len(items)) + b"".join(items)
            what = f"aux {v.hex()}"
        else:
            item = 0 if kind == "body" else 1
            op = data.draw(st.sampled_from(body_ops))
            k = data.draw(st.integers(0, 24 if item == 0 else 9))
            v = data.draw(st.sampled_from(BODY_VALUES if item == 0 else WITS_VALUES))
            mutated = _rebuild_map(raw, item, op, k, v)
            what = f"{kind} {op} {k} {v.hex()}"
        if mutated not in found:
            found[mutated] = (f"{name}: {what}", base)

    draw()
    out = [(nm, base, raw) for raw, (nm, base) in found.items()][:n]
    if len(out) < n:
        raise RuntimeError(f"only {len(out)} distinct mutations drawn for {era}")
    return out


# --- asking the oracle -------------------------------------------------------------

_FAILURE = re.compile(r'DeserialiseFailure (\d+) "', re.S)


def gentx_of(era: str, raw: bytes) -> bytes:
    """``[era_index, tag24(raw)]``: the transaction as a hard-fork ``GenTx``."""
    return arr(uint(ERAS[era][1]), tag(24, bstr(raw)))


def _refusal(error: str | None) -> dict:
    row: dict[str, object] = {"ok": False, "error": error}
    m = _FAILURE.search(error or "")
    if m:
        row["offset"] = int(m.group(1))
    return row


def ask(oracle: SubprocessLedgerOracle, era: str, raw: bytes) -> dict:
    """Haskell's ``tx`` and ``gentx`` answers on ``raw`` (compact: re-encodings as length and hash)."""
    v = ERAS[era][0]
    a = oracle.decode_detailed("tx", raw, era=era, protocol_version=(v, 0))  # type: ignore[arg-type]
    if a.ok:
        assert a.hash is not None and a.canonical_reencode is not None
        re_ = a.canonical_reencode
        tx_row: dict[str, object] = {
            "ok": True,
            "txid": a.hash.hex(),
            "reencode_len": len(re_),
            "reencode_blake2b": hashlib.blake2b(re_, digest_size=32).hexdigest(),
        }
    else:
        tx_row = _refusal(a.error)
    g = oracle.decode_detailed("gentx", gentx_of(era, raw))  # type: ignore[arg-type]
    gentx_row: dict[str, object] = (
        {"ok": True, "era_index": g.era_index, "txid": g.hash.hex()}
        if g.ok and g.hash
        else _refusal(g.error)
    )
    return {"tx": tx_row, "gentx": gentx_row}


def run(oracle: SubprocessLedgerOracle, eras: tuple[str, ...] = tuple(ERAS)) -> list[dict]:
    """Every row; a mutation is stored as a patch of its base."""
    out: list[dict] = []
    for era in eras:
        for name, raw in probe_cases(era):
            out.append(
                {
                    "era": era,
                    "group": "probe",
                    "name": name,
                    "cbor": raw.hex(),
                    "haskell": ask(oracle, era, raw),
                }
            )
        bases = mutation_bases(era)
        for name, base, raw in mutations(era, bases):
            out.append(
                {
                    "era": era,
                    "group": "mutation",
                    "name": name,
                    "base": base,
                    "patch": patch_of(bases[base][1], raw),
                    "haskell": ask(oracle, era, raw),
                }
            )
        if era == "alonzo":
            for i, raw in enumerate(_alonzo_chunk_txs()):
                out.append(
                    {
                        "era": era,
                        "group": "preview",
                        "name": f"preview alonzo tx {i}",
                        "cbor": raw.hex(),
                        "haskell": ask(oracle, era, raw),
                    }
                )
    for i, r in enumerate(out):
        r["case"] = i
        r["version"] = ERAS[r["era"]][0]
    return out


def base_digests() -> dict[str, list[list[str]]]:
    """``[name, blake2b-256]`` of each era's mutation bases, so a test sees a changed base."""
    return {
        era: [
            [n, hashlib.blake2b(raw, digest_size=32).hexdigest()] for n, raw in mutation_bases(era)
        ]
        for era in ERAS
    }


def row_bytes(row: dict, bases: dict[str, list[tuple[str, bytes]]]) -> bytes:
    """A row's transaction bytes (a probe's or preview row's own, a mutation's patch over its base)."""
    if row["group"] in ("probe", "preview"):
        return bytes.fromhex(row["cbor"])
    return apply_patch(bases[row["era"]][row["base"]][1], row["patch"])


# --- the preview history's pre-Conway sample (M7.1.15, VNODE-561) ----------------------

HISTORY_DIR = REPO / "tests/conformance/vectors/serialization/preview-history"
HISTORY_OUT = HISTORY_DIR / "pre_conway_tx.oracle.jsonl"
HISTORY_META = HISTORY_DIR / "pre_conway_tx.oracle.meta.json"


def history_sample_rows() -> list[dict]:
    """The Alonzo and Babbage rows of the history's oracle sample, in its order."""
    from vibe.tools.oracle.preview_history import SAMPLE

    rows = [json.loads(x) for x in SAMPLE.read_text().splitlines() if x]
    return [r for r in rows if r["era"] in ("alonzo", "babbage")]


def history_rows(oracle: SubprocessLedgerOracle, immutable: Path) -> list[dict]:
    """Each pre-Conway sample transaction, rebuilt from ``immutable``, asked as :func:`ask`."""
    from vibe.tools.oracle.preview_history import sample_bytes

    out: list[dict] = []
    for row, raw in sample_bytes(immutable, history_sample_rows()):
        era = row["era"]
        out.append(
            {
                "era": era,
                "group": "preview-history",
                "id": row["id"],
                "version": ERAS[era][0],
                "tx_len": len(raw),
                "tx_blake2b": hashlib.blake2b(raw, digest_size=32).hexdigest(),
                "haskell": ask(oracle, era, raw),
            }
        )
    return out


def _main_history(args: argparse.Namespace) -> int:
    if args.immutable is None:
        print("--group preview-history needs --immutable", file=sys.stderr)
        return 2
    with SubprocessLedgerOracle(image=args.image) as oracle:
        iid = oracle.image_id
        target = oracle.version().get("target")
        rows = history_rows(oracle, args.immutable)
    text = "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in rows)
    if args.check:
        same = HISTORY_OUT.read_text() == text
        print(f"{len(rows)} rows; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(iid)
    HISTORY_OUT.write_text(text)
    meta = {
        "oracle": {"image": args.image, "image_id": iid, "target": target},
        "rows": len(rows),
        "per_era": {
            era: {
                "rows": sum(r["era"] == era for r in rows),
                "accepted": sum(r["era"] == era and bool(r["haskell"]["tx"]["ok"]) for r in rows),
                "gentx_accepted": sum(
                    r["era"] == era and bool(r["haskell"]["gentx"]["ok"]) for r in rows
                ),
            }
            for era in ("alonzo", "babbage")
        },
        "source": "the Alonzo and Babbage rows of preview-history/oracle_sample.jsonl, "
        "rebuilt from the preview ImmutableDB the summary was taken from",
        "row": "tx_len and tx_blake2b of [body, wits, flag, aux / null]; haskell = "
        "op decode kind tx at eraProtVerLow and kind gentx, as the preview group",
        "regenerate": "python -m vibe.tools.oracle.pre_conway_tx_vectors --group "
        "preview-history --immutable DIR",
    }
    HISTORY_META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(rows)} rows written to {HISTORY_OUT.relative_to(REPO)}")
    return 0


# --- matchTx end to end: Babbage GenTxs on the Conway devnet ledger ----------------

APPLY_OUT = GOLDEN / "pre_conway_apply_tx.oracle.jsonl"
NATIVE_OUT = GOLDEN / "pre_conway_native_script.oracle.jsonl"
NATIVE_META = GOLDEN / "pre_conway_native_script.oracle.meta.json"
FIXTURE = REPO / "tests/conformance/vectors/ledger/devnet-conway"
SET_TAG = b"\xd9\x01\x02"


def _untag_map(raw: bytes, item: int) -> bytes:
    """Item ``item`` of ``raw`` (a map) with every value's leading tag 258 removed."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip

    parts, _ = _items(raw, 0)
    s, e = parts[item], _skip(raw, parts[item])
    entries = [(raw[a:b_], raw[b_ : _skip(raw, b_)]) for a, b_ in _pairs(raw, s)]
    pairs = b"".join(k + (v[3:] if v.startswith(SET_TAG) else v) for k, v in entries)
    return raw[:s] + head(5, len(entries)) + pairs + raw[e:]


def _first_input(raw: bytes) -> bytes:
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint

    parts, _ = _items(raw, 0)
    for k, v in _pairs(raw, parts[0]):
        if _uint(raw, k) == 0:
            return raw[_items(raw, v)[0][0] : _skip(raw, _items(raw, v)[0][0])]
    raise ValueError("no inputs")


def babbage_variants(conway_tx: bytes) -> list[tuple[str, bytes]]:
    """A Conway ``apply_tx`` vector as Babbage transactions: the sets untagged (Babbage
    refuses tag 258 at version 7), then the forms Babbage's decoder takes and Conway's
    refuses (``matchTx``'s re-decode fails: ``WrongEra``), and Conway-only keys.
    """
    plain = _untag_map(_untag_map(conway_tx, 0), 1)
    dup = arr(_first_input(plain), _first_input(plain))
    out = [("as is", conway_tx), ("sets untagged", plain)]
    for name, k, val in (
        ("empty certificates (4)", 4, arr()),
        ("empty withdrawals (5)", 5, cmap()),
        ("empty mint (9)", 9, cmap()),
        ("empty collateral (13)", 13, arr()),
        ("empty required signers (14)", 14, arr()),
        ("empty reference inputs (18)", 18, arr()),
        ("Conway voting procedures (19)", 19, cmap()),
        ("Conway donation (22)", 22, uint(1)),
    ):
        out.append((f"sets untagged, {name}", _rebuild_map(plain, 0, "add", k, val)))
    out.append(("sets untagged, duplicate input", _rebuild_map(plain, 0, "replace", 0, dup)))
    return out


def apply_row_bytes(row: dict) -> bytes:
    """An ``apply_tx`` row's Babbage transaction, rebuilt from its Conway vector ``n``."""
    vec = next(
        json.loads(x)
        for x in APPLY_TX.read_text().splitlines()
        if x and json.loads(x)["n"] == row["n"]
    )
    return dict(babbage_variants(bytes.fromhex(vec["cbor"])))[row["name"]]


def run_apply(oracle: SubprocessLedgerOracle) -> list[dict]:
    """Every accepted Conway vector's Babbage variants, applied (as ``GenTxBabbage``) to
    the mempool state the Conway vector itself was applied to (``apply_tx`` replay).
    """
    chain = json.loads((FIXTURE / "chain.json").read_text())
    config = str((FIXTURE / "env/configuration.yaml").resolve())
    state = oracle.load_snapshot(str((FIXTURE / "snapshot" / chain["snapshot"]).resolve()), config)
    ticked = oracle.tick(state)
    out: list[dict] = []
    for vec in (json.loads(x) for x in APPLY_TX.read_text().splitlines() if x):
        conway = bytes.fromhex(vec["cbor"])
        if vec["accepted"]:
            for name, raw in babbage_variants(conway):
                a = oracle.apply_tx_detailed(ticked, raw, era="babbage")
                out.append(
                    {
                        "n": vec["n"],
                        "name": name,
                        "haskell": {
                            "accepted": a.accepted,
                            "txid": a.txid.hex() if a.txid else None,
                            "stage": a.stage,
                            "wrong_era": a.err_text is not None and "WrongEra" in a.err_text,
                            "err_cbor": a.err_cbor.hex() if a.err_cbor else None,
                        },
                    }
                )
        c = oracle.apply_tx_detailed(ticked, conway)
        if c.accepted:
            assert c.state_id is not None
            ticked = c.state_id
    for i, r in enumerate(out):
        r["case"] = i
    return out


# --- native scripts and reference-script heads (wave K review) -------------------------

_INT_MAX = 2**63 - 1
_BIGNUM_2_64 = b"\xc2\x49\x01" + b"\x00" * 8
_KEY_HASH = bstr(h(0xC0, 28))


def native_script_bounds() -> list[tuple[str, bytes, bool]]:
    """``(name, script, expected)``: the bounds of the native-script field decoders.

    ``RequireMOf``'s count is an ``Int`` and a slot a ``Word64`` (Allegra Scripts.hs:246-287;
    Shelley's ``MultiSig`` count is ``decCBOR`` of ``Int``, Shelley Scripts.hs:271-285).
    ``expected`` is informational; the oracle's answer is what is frozen.
    """
    sig = arr(uint(0), _KEY_HASH)
    return [
        ("mof int max", arr(uint(3), uint(_INT_MAX), arr()), True),
        ("mof int max + 1", arr(uint(3), uint(_INT_MAX + 1), arr()), False),
        ("mof int min - 1", arr(uint(3), uint(-_INT_MAX - 2), arr()), False),
        ("mof bignum", arr(uint(3), _BIGNUM_2_64, arr()), False),
        ("start negative", arr(uint(4), uint(-1)), False),
        ("start bignum", arr(uint(4), _BIGNUM_2_64), False),
        ("expire negative", arr(uint(5), uint(-1)), False),
        ("signature", sig, True),
    ]


def _ref_out(key3: bytes) -> bytes:
    return cmap((uint(0), bstr(ADDR)), (uint(1), uint(5_000_000)), (uint(3), key3))


def native_script_cases() -> list[tuple[str, str, bytes]]:
    """``(era, name, tx)``: each bound in every place the era carries a native script.

    Witness key 1 (every era; Shelley's ``MultiSig`` takes only tags 0-3, so only the
    ``RequireMOf`` and signature rows there), the ``[metadata, scripts]`` auxiliary data
    (Allegra onwards), the tag-259 auxiliary data's key 1 (Alonzo, Babbage), and in
    Babbage an output's and the collateral return's reference script, with tag 24 at
    the 1-byte and the 8-byte head (cborg's ``decodeTag`` takes either) and around
    indefinite-length bytes (``decodeBytes``: definite below version 12).
    """
    out: list[tuple[str, str, bytes]] = []
    for era in ERAS:
        for name, script, _ in native_script_bounds():
            if era == "shelley" and not name.startswith(("mof", "signature")):
                continue
            out.append((era, f"{name}, witness key 1", tx(era, wits=cmap((uint(1), arr(script))))))
            if era != "shelley":
                out.append((era, f"{name}, aux allegra", tx(era, aux=arr(cmap(), arr(script)))))
            if era in _FLAGGED:
                out.append(
                    (
                        era,
                        f"{name}, aux alonzo",
                        tx(era, aux=tag(259, cmap((uint(1), arr(script))))),
                    )
                )
    tag24_8 = b"\xdb" + (24).to_bytes(8, "big")
    for name, script in (
        ("out of range", native_script_bounds()[1][1]),
        ("signature", native_script_bounds()[-1][1]),
    ):
        inner = arr(uint(0), script)
        for head_name, key3 in (
            ("tag 24", tag(24, bstr(inner))),
            ("tag 24 with an 8-byte head", tag24_8 + bstr(inner)),
            ("tag 24 around indefinite-length bytes", tag(24, b"\x5f" + bstr(inner) + b"\xff")),
        ):
            ref = _ref_out(key3)
            out.append(
                (
                    "babbage",
                    f"script ref {name}, {head_name}, output",
                    tx(
                        "babbage",
                        cmap((uint(0), arr(TXIN)), (uint(1), arr(ref)), (uint(2), uint(200_000))),
                    ),
                )
            )
            out.append(
                (
                    "babbage",
                    f"script ref {name}, {head_name}, collateral return",
                    tx("babbage", body("babbage", (uint(13), arr(TXIN)), (uint(16), ref))),
                )
            )
    return out


def native_script_rows(oracle: SubprocessLedgerOracle) -> list[dict]:
    """The native-script rows: the encoding stored, Haskell's ``tx`` and ``gentx`` answers."""
    return [
        {"case": i, "era": era, "name": name, "cbor": raw.hex(), "haskell": ask(oracle, era, raw)}
        for i, (era, name, raw) in enumerate(native_script_cases())
    ]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    p.add_argument(
        "--group",
        choices=("native", "preview-history"),
        help="only the native-script rows (pre_conway_native_script.oracle.jsonl), or the "
        "preview history's pre-Conway sample (preview-history/pre_conway_tx.oracle.jsonl)",
    )
    p.add_argument(
        "--immutable", type=Path, help="a preview ImmutableDB's immutable/ (preview-history)"
    )
    args = p.parse_args(argv)
    if args.group == "preview-history":
        return _main_history(args)
    if args.group == "native":
        with SubprocessLedgerOracle(image=args.image) as oracle:
            iid = oracle.image_id
            target = oracle.version().get("target")
            rows = native_script_rows(oracle)
        text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
        if args.check:
            same = NATIVE_OUT.read_text() == text
            print(f"{len(rows)} rows; " + ("identical" if same else "DIFFERENT"))
            return 0 if same else 1
        require_freezable(iid)
        NATIVE_OUT.write_text(text)
        meta = {
            "oracle": {"image_id": iid, "target": target},
            "rows": len(rows),
            "accepted": sum(bool(r["haskell"]["tx"]["ok"]) for r in rows),
            "regenerate": "python -m vibe.tools.oracle.pre_conway_tx_vectors --group native",
        }
        NATIVE_META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
        print(f"{len(rows)} rows written to {NATIVE_OUT.relative_to(REPO)}")
        return 0
    with SubprocessLedgerOracle(image=args.image, mounts=[str(FIXTURE.resolve())]) as oracle:
        rows = run(oracle)
        apply_rows = run_apply(oracle)
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "rows": len(rows),
            "per_era": {
                era: {
                    "rows": sum(r["era"] == era for r in rows),
                    "probes": sum(r["era"] == era and r["group"] == "probe" for r in rows),
                    "mutations": sum(r["era"] == era and r["group"] == "mutation" for r in rows),
                    "preview": sum(r["era"] == era and r["group"] == "preview" for r in rows),
                    "accepted": sum(
                        r["era"] == era and bool(r["haskell"]["tx"]["ok"]) for r in rows
                    ),
                }
                for era in ERAS
            },
            "mutation_bases": base_digests(),
            "apply_tx": {
                # the file this part of the record vouches for (the evidence gate, m7.0.15b)
                "file": APPLY_OUT.name,
                "rows": len(apply_rows),
                "accepted": sum(r["haskell"]["accepted"] for r in apply_rows),
                "wrong_era": sum(r["haskell"]["wrong_era"] for r in apply_rows),
                "decode": sum(r["haskell"]["stage"] == "decode" for r in apply_rows),
            },
            "regenerate": "python -m vibe.tools.oracle.pre_conway_tx_vectors",
        }
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    apply_text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in apply_rows)
    if args.check:
        same = OUT.read_text() == text and APPLY_OUT.read_text() == apply_text
        print(f"{len(rows)} + {len(apply_rows)} rows; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(meta["oracle"]["image_id"])
    GOLDEN.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    APPLY_OUT.write_text(apply_text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(rows)} rows written to {OUT.relative_to(REPO)}")
    print(f"{len(apply_rows)} rows written to {APPLY_OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
