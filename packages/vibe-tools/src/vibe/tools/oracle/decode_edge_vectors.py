"""Decode-edge probes for the ledger oracle's ``decode`` op (module m7.0.8c, audit gap G3).

The conformance coverage audit found four decode edges with no Haskell answer
(gap G3) and asked for a generic structural mutation sweep (its section 4.1).
Both directions matter: vibe accepting bytes Haskell refuses lets a bad
transaction or block in; vibe refusing bytes Haskell accepts splits the chain
when a Haskell pool forges them. This module builds the questions; the pinned
ledger oracle answers them (``--freeze``); the answers are compared with vibe's
decoders by ``tests/conformance/test_decode_edge_vectors.py``. No expected
verdict is written here: Haskell's answer is the only expected answer.

The groups (``group`` of each case):

* ``redeemer`` (wire-113, M7.1.10): redeemer entries of every record length in
  both encodings, Alonzo ``TxWits.hs:605-614`` (``decodeRecordNamed
  "Redeemer"`` with ``listLenInt ptr + 2``) and :569-604 (the map and list
  forms, the non-empty rules), on the accepted ``plutus_spend`` corpus case;
* ``address`` (wire-104, M7.1.8): every header byte 0x00-0xff in an output
  address (both output forms) and in a withdrawal's reward account, and every
  network nibble 0-15 in the collateral return, a pool registration's reward
  account, a proposal's return account and a treasury withdrawal's account,
  cardano-ledger-core ``Address.hs:459-475`` (``fromCborBothAddr``),
  :655-700 (``decodeAddrStateLenientT``, the header bits), :769-778;
* ``metadata`` (wire-109, M7.1.11): duplicate metadata keys at the top level
  and nested at depths 1 to 8, in all three auxiliary-data forms,
  cardano-ledger-core ``Metadata.hs:154-215`` (``decodeMetadatum``: a nested
  map is a list of pairs) and the top-level ``Map Word64 Metadatum``;
* ``isvalid`` (blocks-body-12, M7.1.12): the IsValid segment of each Alonzo-
  and-later base block under tag 258 (and 259, 30), definite and indefinite,
  Alonzo ``BlockBody/Internal.hs:241-246``;
* ``structural`` (audit section 4.1): the generic edits of
  :mod:`vibe.tools.conformance.structural_mutators` on one accepted case of
  every corpus kind Haskell accepted (M7.4.21's corpus,
  ``tests/conformance/differential/tx/corpus``), capped per kind and stratified
  by edit; body edits again with the transaction re-signed (``resigned``) where
  every witness key is one of the corpus generator's own;
* ``era`` (wire envelope): the hard-fork ``GenTx`` envelope of each accepted
  kind under every era index, and the envelope's own edits on three bases.

Every transaction case is asked twice, as kind ``tx`` at Conway's
``eraProtVerLow`` (the ledger decoder) and as ``n2c-gentx`` of ``[6,
tag24(bytes)]`` (what LocalTxSubmission decodes, ``CardanoNodeToClientVersion19``);
``era`` cases are asked as ``n2c-gentx`` only, ``isvalid`` cases as ``block`` in
their era. Determinism (Antithesis): every case is a function of :data:`SEED`,
the committed corpus and the vendored goldens; nothing reads a clock or global
random state.

Files (``tests/conformance/vectors/oracle-decode/edges/``):

* ``cases.jsonl.gz``: one row per case (``id``, ``group``, ``kind``, ``era``,
  ``gentx``, ``base``, ``resigned``, ``cbor``), the oracle's input;
* ``manifest.json``: the generator version, seed, caps, counts, what the caps
  left out (per kind and edit: candidates and kept) and the SHA-256 of every
  source;
* after ``--freeze``: ``answers.jsonl.gz`` (one row per request) and
  ``meta.json`` (the pinned image ID, the counts, the SHA-256 of each file);
* after ``--freeze-n2n``: ``n2n-answers.jsonl.gz`` and ``n2n-answers.meta.json``,
  Haskell's node-to-node answer to every ``n2c-gentx`` request's bytes, asked as the
  oracle's ``gentx`` kind (``decodeNodeToNode`` at ``CardanoNodeToNodeVersion2``, the
  TxSubmission2 ``GenTx`` decoder). The N2C answers are not reused for it, and
  ``answers.jsonl.gz`` is left as frozen.

Usage::

    python -m vibe.tools.oracle.decode_edge_vectors --write          # build the inputs
    python -m vibe.tools.oracle.decode_edge_vectors --check-inputs   # rebuild and compare
    python -m vibe.tools.oracle.decode_edge_vectors --freeze         # ask the pinned oracle
    python -m vibe.tools.oracle.decode_edge_vectors --check          # re-ask and compare
    python -m vibe.tools.oracle.decode_edge_vectors --freeze-n2n     # ask N2N; write its answers
    python -m vibe.tools.oracle.decode_edge_vectors --check-n2n      # re-ask N2N and compare
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path

from vibe.tools.conformance import structural_mutators as sm
from vibe.tools.conformance.mutations import (
    Item,
    MutationError,
    array,
    bstr,
    cbor_head,
    cmap,
    encode,
    map_get,
    map_set,
    nint,
    parse,
    text,
    uint,
)

REPO = Path(__file__).resolve().parents[6]
CORPUS = REPO / "tests/conformance/differential/tx/corpus"
OUT_DIR = REPO / "tests/conformance/vectors/oracle-decode/edges"
CASES = OUT_DIR / "cases.jsonl.gz"
MANIFEST = OUT_DIR / "manifest.json"
ANSWERS = OUT_DIR / "answers.jsonl.gz"
META = OUT_DIR / "meta.json"
N2N_ANSWERS = OUT_DIR / "n2n-answers.jsonl.gz"
N2N_META = OUT_DIR / "n2n-answers.meta.json"

#: The seed of every selection (stratified edit samples per kind).
SEED = 20261229
#: Bumped whenever any generated byte changes.
GENERATOR_VERSION = 2
#: Structural edits kept per accepted kind (of several hundred candidates each).
STRUCTURAL_CAP = 96
#: Of those, body edits also asked re-signed, per kind.
RESIGNED_CAP = 48
#: Era indices asked for every accepted kind (the content decides older eras' verdicts).
ERA_SWEEP = (1, 2, 3, 4, 5, 7)
#: Bases that also get the content-independent envelope edits (era 0, 8, 255, tag 24, ...).
ENVELOPE_BASES = ("corpus_valid", "in_valid", "plutus_spend")
CONWAY = 6

GROUPS = ("redeemer", "address", "metadata", "isvalid", "structural", "era")


# ---------------------------------------------------------------------------
# The accepted corpus bases
# ---------------------------------------------------------------------------


def _jsonl_gz(path: Path) -> Iterator[dict]:
    with gzip.open(path, "rt") as f:
        for line in f:
            yield json.loads(line)


@cache
def accepted_bases() -> dict[str, dict]:
    """One case per corpus kind Haskell accepted, by kind name, in corpus order.

    Haskell's frozen ``applyTx`` stages (``pv10``/``pv11`` ``verdicts.jsonl.gz``)
    decide what is accepted. The case is the kind's first one accepted at both
    protocol versions, else its first accepted at either.
    """
    stages = {
        pv: {v["n"]: v["stage"] for v in _jsonl_gz(CORPUS / pv / "verdicts.jsonl.gz")}
        for pv in ("pv10", "pv11")
    }
    both: dict[str, dict] = {}
    either: dict[str, dict] = {}
    order: list[str] = []
    for row in _jsonl_gz(CORPUS / "cases.jsonl.gz"):
        acc = [stages[pv][row["n"]] == "accepted" for pv in ("pv10", "pv11")]
        k = row["kind"]
        if any(acc):
            if k not in either:
                either[k] = row
                order.append(k)
            if all(acc) and k not in both:
                both[k] = row
    return {k: both.get(k, either[k]) for k in order}


def _base(kind: str) -> bytes:
    return bytes.fromhex(accepted_bases()[kind]["cbor"])


# ---------------------------------------------------------------------------
# Re-signing with the corpus generator's keys
# ---------------------------------------------------------------------------


@cache
def _keys() -> dict[bytes, str]:
    """Every key the generated bases were signed with, by verification key.

    Each generated base is rebuilt with :func:`tx_corpus_gen.build_case` (from its
    kind and index, over :func:`tx_corpus.context`) while ``sign`` is watched, so the
    fresh keys (``pool<n>``, ``rs<n>``, ...) are known too; a rebuild that does not
    give the committed bytes fails here.
    """
    from vibe.tools.conformance import tx_corpus
    from vibe.tools.conformance import tx_corpus_gen as gen

    ctx = tx_corpus.context()
    names: set[str] = set()
    real = gen.sign

    def spy(name: str, msg: bytes) -> bytes:
        names.add(name)
        return real(name, msg)

    gen.sign = spy  # type: ignore[assignment]
    try:
        for row in accepted_bases().values():
            if row["family"] != "generated":
                continue
            rebuilt = gen.build_case(row["kind"], row["index"], ctx)
            assert rebuilt.hex() == row["cbor"], f"{row['kind']} {row['index']} does not rebuild"
    finally:
        gen.sign = real  # type: ignore[assignment]
    return {gen.vkey(n): n for n in sorted(names)}


def _b2b256(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=32).digest()


def resign(tx: bytes) -> bytes | None:
    """``tx`` with every vkey witness re-signed over its body's current bytes.

    ``None`` when a witness key is not one of the corpus generator's (the
    cardano-cli-built corpus cases, whose keys stayed on the devnet host) or the
    transaction is not ``[body, {0: vkeys, ...}, ...]``. Ed25519 is deterministic,
    so re-signing an unedited generated case gives back its bytes.
    """
    # A bare-name call: the one-backend scan (test_single_ed25519_backend.py)
    # refuses every ``.sign()`` attribute call in the sources, and the corpus
    # generator's ``sign`` goes through ``vibe.cardano.crypto.dsign`` anyway.
    from vibe.tools.conformance.tx_corpus_gen import sign as corpus_sign

    top = parse(tx)
    if top.major != 4 or len(top.children) < 2 or top.children[1].major != 5:
        return None
    txid = _b2b256(encode(top.children[0]))
    vk = map_get(top.children[1], 0)
    if vk is None:
        return None
    ws = vk.children[0] if vk.major == 6 else vk
    if ws.major != 4:
        return None
    keys = _keys()
    for w in ws.children:
        if w.major != 4 or len(w.children) != 2 or w.children[0].major != 2:
            return None
        name = keys.get(w.children[0].payload)
        if name is None:
            return None
        w.children[1] = bstr(corpus_sign(name, txid))
    return encode(top)


# ---------------------------------------------------------------------------
# Case rows
# ---------------------------------------------------------------------------


def _row(
    cid: str,
    group: str,
    data: bytes,
    *,
    base: str | None,
    kind: str = "tx",
    era: str | None = "conway",
    gentx: bool = True,
    resigned: bool = False,
) -> dict:
    return {
        "id": cid,
        "group": group,
        "kind": kind,
        "era": era,
        "gentx": gentx,
        "base": base,
        "resigned": resigned,
        "cbor": data.hex(),
    }


def gentx_envelope(tx: bytes) -> bytes:
    """``[6, tag24(bytes)]``: the Conway ``GenTx`` as LocalTxSubmission carries it."""
    return b"\x82\x06\xd8\x18" + cbor_head(2, len(tx)) + tx


def _edit(base: bytes, fn: Callable[[Item], None], *, sign: bool) -> bytes:
    top = parse(base)
    fn(top)
    out = encode(top)
    if sign:
        signed = resign(out)
        assert signed is not None, "the base's keys are the generator's"
        return signed
    return out


def _body(top: Item) -> Item:
    return top.children[0]


def _wits(top: Item) -> Item:
    return top.children[1]


# --- redeemers (wire-113) ----------------------------------------------------------


def _redeemer_parts(base: bytes) -> tuple[Item, Item, Item, Item]:
    """``(tag, index, data, exunits)`` of the base's one map-form redeemer."""
    rdm = map_get(_wits(parse(base)), 5)
    assert rdm is not None and rdm.major == 5 and len(rdm.children) == 2
    key, value = rdm.children
    return key.children[0], key.children[1], value.children[0], value.children[1]


def redeemer_cases() -> list[dict]:
    """Redeemer entries of every record length, both forms (Alonzo TxWits.hs:569-614)."""
    name = "plutus_spend"
    base = _base(name)
    rtag, rix, rdata, rex = _redeemer_parts(base)
    mem, steps = rex.children

    def ex(*extra: Item) -> Item:
        return array([mem, steps, *extra])

    entries: list[tuple[str, Item]] = []
    # List form: [tag, index, data, exunits], a record of length listLenInt ptr + 2 = 4.
    full = [rtag, rix, rdata, rex]
    for n in range(0, 7):
        if n == 4:
            label = "list_entry_len_4"
            items = full
        elif n < 4:
            label, items = f"list_entry_len_{n}", full[:n]
        else:
            label, items = f"list_entry_len_{n}", [*full, *([uint(0)] * (n - 4))]
        entries.append((label, array([array(items)])))
    entries += [
        ("list_entry_indefinite", array([array(full, indefinite=True)])),
        ("list_outer_indefinite", array([array(full)], indefinite=True)),
        ("list_empty", array([])),
        ("list_entry_exunits_len_1", array([array([rtag, rix, rdata, array([mem])])])),
        ("list_entry_exunits_len_3", array([array([rtag, rix, rdata, ex(uint(0))])])),
        ("list_entry_ptr_nested", array([array([array([rtag, rix]), rdata, rex])])),
        ("list_two_same_ptr", array([array(full), array(full)])),
        ("map_control", cmap([(array([rtag, rix]), array([rdata, rex]))])),
        ("map_key_len_1", cmap([(array([rtag]), array([rdata, rex]))])),
        ("map_key_len_3", cmap([(array([rtag, rix, uint(0)]), array([rdata, rex]))])),
        ("map_value_len_1", cmap([(array([rtag, rix]), array([rdata]))])),
        ("map_value_len_3", cmap([(array([rtag, rix]), array([rdata, rex, uint(0)]))])),
        (
            "map_key_indefinite",
            cmap([(array([rtag, rix], indefinite=True), array([rdata, rex]))]),
        ),
        (
            "map_value_indefinite",
            cmap([(array([rtag, rix]), array([rdata, rex], indefinite=True))]),
        ),
        ("map_value_exunits_len_1", cmap([(array([rtag, rix]), array([rdata, array([mem])]))])),
        ("map_value_exunits_len_3", cmap([(array([rtag, rix]), array([rdata, ex(uint(0))]))])),
        ("map_value_flat", cmap([(array([rtag, rix]), array([rdata, mem, steps]))])),
        ("map_empty", cmap([])),
        ("map_empty_indefinite", cmap([], indefinite=True)),
        ("map_indefinite", cmap([(array([rtag, rix]), array([rdata, rex]))], indefinite=True)),
        (
            "map_duplicate_key",
            cmap(
                [
                    (array([rtag, rix]), array([rdata, rex])),
                    (array([rtag, rix]), array([rdata, rex])),
                ]
            ),
        ),
    ]
    for t in range(8):  # Conway purposes are 0..5 (spend .. propose)
        entries.append((f"map_tag_{t}", cmap([(array([uint(t), rix]), array([rdata, rex]))])))
        entries.append((f"list_tag_{t}", array([array([uint(t), rix, rdata, rex])])))
    for ix in (2**32 - 1, 2**32):
        entries.append((f"map_index_{ix}", cmap([(array([rtag, uint(ix)]), array([rdata, rex]))])))
    rows = []
    for label, red in entries:

        def put(top: Item, red: Item = red) -> None:
            map_set(_wits(top), 5, red)

        data = _edit(base, put, sign=False)  # the body is untouched: the signatures hold
        rows.append(_row(f"redeemer/{label}", "redeemer", data, base=name))
    return rows


# --- addresses (wire-104) -------------------------------------------------------------


def _addr_payload(header: int, label: str) -> bytes:
    """A payload of the length the header's type asks for (or 56 bytes when it names none)."""
    filler = hashlib.blake2b(label.encode(), digest_size=56).digest()
    t = header >> 4
    if t in (4, 5):
        return filler[:28] + b"\x81\x00\x02\x03"  # pointer: slot 128, tx 2, cert 3
    if t in (6, 7, 14, 15):
        return filler[:28]
    return filler


def _first_output(top: Item) -> Item:
    outs = map_get(_body(top), 1)
    assert outs is not None and outs.children
    return outs


def _with_output_address(addr: bytes, form: str) -> Callable[[Item], None]:
    def put(top: Item) -> None:
        outs = _first_output(top)
        old = outs.children[0]
        if old.major == 4:
            coin = old.children[1]
        else:
            coin = map_get(old, 1)
            assert coin is not None
        outs.children[0] = (
            array([bstr(addr), coin])
            if form == "legacy"
            else cmap([(uint(0), bstr(addr)), (uint(1), coin)])
        )

    return put


def _with_reward_account(
    locate: Callable[[Item], tuple[Item, int]], header: int
) -> Callable[[Item], None]:
    """Set the first byte of the reward account (a byte string) ``locate`` finds."""

    def put(top: Item) -> None:
        parent, i = locate(top)
        old = parent.children[i]
        assert old.major == 2 and len(old.payload) == 29, old.payload.hex()
        parent.children[i] = bstr(bytes([header]) + old.payload[1:])

    return put


def _withdrawal(top: Item) -> tuple[Item, int]:
    wd = map_get(_body(top), 5)
    assert wd is not None and wd.major == 5
    return wd, 0


def _set_items(item: Item) -> Item:
    return item.children[0] if item.major == 6 else item


def _pool_reward(top: Item) -> tuple[Item, int]:
    certs = map_get(_body(top), 4)
    assert certs is not None
    for c in _set_items(certs).children:
        if c.children[0].major == 0 and c.children[0].arg == 3:
            return c, 6
    raise AssertionError("no pool registration")


def _proposal_return(top: Item) -> tuple[Item, int]:
    props = map_get(_body(top), 20)
    assert props is not None
    return _set_items(props).children[0], 1


def _treasury_account(top: Item) -> tuple[Item, int]:
    props = map_get(_body(top), 20)
    assert props is not None
    action = _set_items(props).children[0].children[2]
    assert action.children[0].arg == 2, "not a treasury withdrawal"
    return action.children[1], 0


def _with_collateral_return_nibble(nibble: int) -> Callable[[Item], None]:
    def put(top: Item) -> None:
        out = map_get(_body(top), 16)
        assert out is not None
        a = out.children[0] if out.major == 4 else map_get(out, 0)
        assert a is not None and a.major == 2
        a.payload = bytes([(a.payload[0] & 0xF0) | nibble]) + a.payload[1:]

    return put


def address_cases() -> list[dict]:
    """Every header byte in an output and a withdrawal; every network nibble elsewhere."""
    rows: list[dict] = []
    out_base = _base("out_valid")
    for form in ("legacy", "map"):
        for h in range(256):
            label = f"address/output_{form}/header_{h:02x}"
            addr = bytes([h]) + _addr_payload(h, label)
            data = _edit(out_base, _with_output_address(addr, form), sign=True)
            rows.append(_row(label, "address", data, base="out_valid", resigned=True))
    wd_base = _base("wd_full")
    for h in range(256):
        data = _edit(wd_base, _with_reward_account(_withdrawal, h), sign=True)
        rows.append(
            _row(
                f"address/withdrawal/header_{h:02x}",
                "address",
                data,
                base="wd_full",
                resigned=True,
            )
        )
    sweeps: list[tuple[str, str, Callable[[int], Callable[[Item], None]]]] = [
        ("collateral_return", "coll_return", _with_collateral_return_nibble),
        (
            "pool_reward_account",
            "pool_reg_new",
            lambda n: _with_reward_account(_pool_reward, 0xE0 | n),
        ),
        (
            "proposal_return",
            "prop_info",
            lambda n: _with_reward_account(_proposal_return, 0xE0 | n),
        ),
        (
            "treasury_withdrawal",
            "prop_treasury_withdrawal",
            lambda n: _with_reward_account(_treasury_account, 0xE0 | n),
        ),
    ]
    for label, kind, make in sweeps:
        base = _base(kind)
        signable = resign(base) == base
        for n in range(16):
            data = _edit(base, make(n), sign=signable)
            rows.append(
                _row(
                    f"address/{label}/nibble_{n:x}", "address", data, base=kind, resigned=signable
                )
            )
    return rows


# --- metadata (wire-109) --------------------------------------------------------------


def _nest(depth: int, leaf: Item) -> Item:
    for _ in range(depth):
        leaf = cmap([(uint(0), leaf)])
    return leaf


def metadata_variants() -> list[tuple[str, Item]]:
    """Top-level metadata maps (label to metadatum) with duplicate keys and their neighbours."""
    dup = cmap([(uint(2), text("a")), (uint(2), text("b"))])
    return [
        ("control", cmap([(uint(1), cmap([(uint(2), text("a")), (uint(3), text("b"))]))])),
        ("top_dup_label", cmap([(uint(1), uint(0)), (uint(1), uint(1))])),
        ("top_dup_label_same", cmap([(uint(1), uint(0)), (uint(1), uint(0))])),
        (
            "top_dup_label_indefinite",
            cmap([(uint(1), uint(0)), (uint(1), uint(1))], indefinite=True),
        ),
        ("top_unsorted", cmap([(uint(2), uint(0)), (uint(1), uint(0))])),
        ("nested_dup_uint", cmap([(uint(1), dup)])),
        (
            "nested_dup_uint_same",
            cmap([(uint(1), cmap([(uint(2), uint(0)), (uint(2), uint(0))]))]),
        ),
        ("nested_dup_nint", cmap([(uint(1), cmap([(nint(-1), uint(0)), (nint(-1), uint(1))]))])),
        (
            "nested_dup_bytes",
            cmap([(uint(1), cmap([(bstr(b"\x00"), uint(0)), (bstr(b"\x00"), uint(1))]))]),
        ),
        ("nested_dup_text", cmap([(uint(1), cmap([(text("k"), uint(0)), (text("k"), uint(1))]))])),
        (
            "nested_dup_list_key",
            cmap(
                [
                    (
                        uint(1),
                        cmap(
                            [
                                (array([uint(1), uint(2)]), uint(0)),
                                (array([uint(1), uint(2)]), uint(1)),
                            ]
                        ),
                    )
                ]
            ),
        ),
        (
            "nested_dup_map_key",
            cmap(
                [
                    (
                        uint(1),
                        cmap(
                            [
                                (cmap([(uint(1), uint(2))]), uint(0)),
                                (cmap([(uint(1), uint(2))]), uint(1)),
                            ]
                        ),
                    )
                ]
            ),
        ),
        (
            "nested_dup_widened_key",
            cmap([(uint(1), cmap([(uint(2), uint(0)), (uint(2, 1), uint(1))]))]),
        ),
        (
            "nested_dup_indefinite",
            cmap([(uint(1), cmap([(uint(2), uint(0)), (uint(2), uint(1))], indefinite=True))]),
        ),
        (
            "nested_dup_in_list",
            cmap([(uint(1), array([cmap([(uint(7), uint(0)), (uint(7), uint(0))])]))]),
        ),
        (
            "nested_dup_many",
            cmap(
                [
                    (
                        uint(1),
                        cmap(
                            [
                                (uint(0), uint(0)),
                                (uint(1), uint(0)),
                                (uint(0), uint(0)),
                                (uint(1), uint(0)),
                            ]
                        ),
                    )
                ]
            ),
        ),
        ("nested_unsorted", cmap([(uint(1), cmap([(uint(3), uint(0)), (uint(2), uint(0))]))])),
        ("nested_dup_depth_2", cmap([(uint(1), _nest(1, dup))])),
        ("nested_dup_depth_3", cmap([(uint(1), array([_nest(1, dup)]))])),
        ("nested_dup_depth_8", cmap([(uint(1), _nest(7, dup))])),
        ("top_and_nested_dup", cmap([(uint(1), dup), (uint(1), dup)])),
    ]


def _with_metadata(md: Item) -> Callable[[Item], None]:
    """Put ``md`` in the base's auxiliary data (whichever form) and fix the body's hash."""

    def put(top: Item) -> None:
        aux = top.children[3]
        if aux.major == 5:  # Shelley form: the metadata map itself
            aux = md
        elif aux.major == 4:  # Allegra form: [metadata, scripts]
            aux.children[0] = md
        else:  # Alonzo form: tag 259 {0: metadata, ...}
            assert aux.major == 6 and aux.arg == 259
            map_set(aux.children[0], 0, md)
        top.children[3] = aux
        map_set(_body(top), 7, bstr(_b2b256(encode(aux))))

    return put


def metadata_cases() -> list[dict]:
    rows = []
    for kind in ("md_ok", "md_allegra_form", "md_alonzo_form"):
        base = _base(kind)
        for label, md in metadata_variants():
            data = _edit(base, _with_metadata(md), sign=True)
            rows.append(
                _row(f"metadata/{kind}/{label}", "metadata", data, base=kind, resigned=True)
            )
    return rows


# --- IsValid under tag 258 (blocks-body-12) ---------------------------------------------


def isvalid_cases() -> list[dict]:
    """The IsValid segment of each Alonzo-and-later base block, tagged."""
    from vibe.tools.oracle import block_body_vectors as bbv

    def ints(xs: list[int]) -> bytes:
        return b"".join(bbv._int(x) for x in xs)

    rows = []
    for label, era, blk in bbv.bases():
        if era in bbv._SHELLEY_BODY:
            continue
        header, segs = bbv._split_block(blk)
        _, bodies = bbv._container(segs[0])
        n = len(bodies)
        t258 = b"\xd9\x01\x02"
        variants: list[tuple[str, list[bytes]]] = [
            ("control", segs),
            ("tag258_empty", [*segs[:3], t258 + bbv._list([])]),
            ("tag258_own", [*segs[:3], t258 + segs[3]]),
            ("tag258_first", [*segs[:3], t258 + bbv._list([bbv._int(0)])]),
            ("tag258_last", [*segs[:3], t258 + bbv._list([bbv._int(max(n - 1, 0))])]),
            ("tag258_duplicate", [*segs[:3], t258 + bbv._list([bbv._int(0), bbv._int(0)])]),
            ("tag258_indefinite_empty", [*segs[:3], t258 + b"\x9f\xff"]),
            ("tag258_indefinite_first", [*segs[:3], t258 + b"\x9f" + ints([0]) + b"\xff"]),
            ("tag258_widened", [*segs[:3], b"\xda\x00\x00\x01\x02" + bbv._list([bbv._int(0)])]),
            ("tag259_first", [*segs[:3], b"\xd9\x01\x03" + bbv._list([bbv._int(0)])]),
            ("tag30_first", [*segs[:3], b"\xd8\x1e" + bbv._list([bbv._int(0)])]),
            ("tag258_bodies", [t258 + segs[0], *segs[1:]]),
            ("tag258_witnesses", [segs[0], t258 + segs[1], *segs[2:]]),
        ]
        if n >= 2:
            variants += [
                (
                    "tag258_two_sorted",
                    [*segs[:3], t258 + bbv._list([bbv._int(0), bbv._int(n - 1)])],
                ),
                ("tag258_unsorted", [*segs[:3], t258 + bbv._list([bbv._int(1), bbv._int(0)])]),
            ]
        for name, parts in variants:
            data = bbv._join(header, parts)
            rows.append(
                _row(
                    f"isvalid/{label}/{name}",
                    "isvalid",
                    data,
                    base=label,
                    kind="block",
                    era=era.lower(),
                    gentx=False,
                )
            )
    return rows


# --- the structural sweep (audit section 4.1) -----------------------------------------


def structural_cases() -> tuple[list[dict], dict]:
    """The generic edits on every accepted kind; the per-kind selection statistics."""
    rows: list[dict] = []
    stats: dict[str, dict] = {}
    for kind in accepted_bases():
        base = _base(kind)
        signable = resign(base) == base
        all_sites = sm.sites(parse(base))
        picks, by_op = sm.select(all_sites, STRUCTURAL_CAP, f"m7.0.8c:{SEED}:{kind}")
        kept = resigned = 0
        for site in picks:
            try:
                data = sm.apply(base, site)
            except MutationError:
                continue
            rows.append(_row(f"structural/{kind}/{site.label}", "structural", data, base=kind))
            kept += 1
            if signable and site.path[:1] == (0,) and resigned < RESIGNED_CAP:
                signed = resign(data)
                if signed is not None and signed != data:
                    rows.append(
                        _row(
                            f"structural/{kind}/{site.label}+resigned",
                            "structural",
                            signed,
                            base=kind,
                            resigned=True,
                        )
                    )
                    resigned += 1
        stats[kind] = {
            "candidates": len(all_sites),
            "kept": kept,
            "resigned": resigned,
            "signable": signable,
            "by_op": {op: list(v) for op, v in by_op.items()},
        }
    return rows, stats


def era_cases() -> list[dict]:
    """Each accepted kind's ``GenTx`` envelope under the other era indices; envelope edits."""
    rows = []
    for kind in accepted_bases():
        base = _base(kind)
        for label, data in sm.era_index_variants(CONWAY, base):
            index = label.removeprefix("era_")
            sweep = index.isdigit() and int(index) in ERA_SWEEP
            if sweep or kind in ENVELOPE_BASES:
                rows.append(
                    _row(
                        f"era/{kind}/{label}",
                        "era",
                        data,
                        base=kind,
                        kind="n2c-gentx",
                        era=None,
                        gentx=False,
                    )
                )
    return rows


# ---------------------------------------------------------------------------
# Writing and checking the inputs
# ---------------------------------------------------------------------------


def build() -> tuple[list[dict], dict]:
    """Every case, in group order, and the manifest (without the cases file's hash)."""
    structural, stats = structural_cases()
    rows = [
        *redeemer_cases(),
        *address_cases(),
        *metadata_cases(),
        *isvalid_cases(),
        *structural,
        *era_cases(),
    ]
    ids = [r["id"] for r in rows]
    dups = [i for i, c in Counter(ids).items() if c > 1]
    assert not dups, f"duplicate case ids: {dups[:5]}"
    requests = sum(2 if r["gentx"] else 1 for r in rows)
    manifest = {
        "module": "m7.0.8c",
        "generator": "vibe.tools.oracle.decode_edge_vectors",
        "generator_version": GENERATOR_VERSION,
        "seed": SEED,
        "caps": {
            "structural_per_kind": STRUCTURAL_CAP,
            "resigned_per_kind": RESIGNED_CAP,
            "era_sweep": list(ERA_SWEEP),
            "envelope_bases": list(ENVELOPE_BASES),
        },
        "cases": len(rows),
        "requests": requests,
        "by_group": dict(Counter(r["group"] for r in rows)),
        "resigned": sum(r["resigned"] for r in rows),
        "accepted_kinds": {k: v["n"] for k, v in accepted_bases().items()},
        "structural_selection": stats,
        "sources": _sources(),
        "answers": "not frozen: run --freeze with a pinned ledger-oracle image",
    }
    return rows, manifest


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sources() -> dict[str, str]:
    from vibe.tools.oracle import block_body_vectors as bbv

    paths = [
        CORPUS / "cases.jsonl.gz",
        CORPUS / "pv10/verdicts.jsonl.gz",
        CORPUS / "pv11/verdicts.jsonl.gz",
        *(bbv.CONSENSUS_DISK / f"Block_{e}" for e in ("Alonzo", "Babbage", "Conway")),
        bbv.ALONZO_GOLDEN / "block.cbor",
        bbv.ALONZO_GOLDEN / "hex-block-node-issue-4228.cbor",
        bbv.IMMUTABLE / "30380.chunk",
    ]
    return {p.relative_to(REPO).as_posix(): _sha256(p) for p in paths}


def gzip_jsonl(rows: list[dict]) -> bytes:
    """Reproducible gzip (level 9, mtime 0, no name) of one JSON object per line."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=9, mtime=0) as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True).encode() + b"\n")
    return buf.getvalue()


def load_cases() -> list[dict]:
    """The committed cases."""
    return list(_jsonl_gz(CASES))


def write_inputs() -> dict:
    rows, manifest = build()
    blob = gzip_jsonl(rows)
    manifest["cases_sha256"] = hashlib.sha256(blob).hexdigest()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    CASES.write_bytes(blob)
    MANIFEST.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    return manifest


# ---------------------------------------------------------------------------
# Freezing Haskell's answers (needs a pinned image)
# ---------------------------------------------------------------------------


def requests_of(row: dict) -> list[tuple[str, dict]]:
    """``(request name, oracle payload)`` of each question a case asks."""
    data = bytes.fromhex(row["cbor"])
    out = []
    if row["kind"] in ("tx", "block"):
        out.append(
            (
                row["kind"],
                {"op": "decode", "kind": row["kind"], "cbor": data.hex(), "era": row["era"]},
            )
        )
    else:
        out.append((row["kind"], {"op": "decode", "kind": row["kind"], "cbor": data.hex()}))
    if row["gentx"]:
        out.append(
            (
                "n2c-gentx",
                {"op": "decode", "kind": "n2c-gentx", "cbor": gentx_envelope(data).hex()},
            )
        )
    return out


def n2n_requests_of(row: dict) -> list[tuple[str, dict]]:
    """The node-to-node question of a case: its ``n2c-gentx`` bytes as kind ``gentx``.

    The same ``GenTx`` bytes, decoded by ``decodeNodeToNode`` at
    ``CardanoNodeToNodeVersion2`` (``LedgerOracle.Decode``), TxSubmission2's decoder
    (ouroboros-consensus ``Network/NodeToNode.hs``, ``cTxSubmission2Codec``).
    """
    return [
        ("gentx", {**payload, "kind": "gentx"})
        for name, payload in requests_of(row)
        if name == "n2c-gentx"
    ]


def answer_row(cid: str, request: str, answer: dict) -> dict:
    """One frozen answer. A request-level error (an exception Haskell threw while forcing
    the value, LedgerOracle.Rpc) is kept as ``exception`` with ``ok`` null.
    """
    if "hash_from_original_bytes" not in answer:
        return {"id": cid, "request": request, "ok": None, "exception": answer.get("error_text")}
    return {
        "id": cid,
        "request": request,
        "ok": bool(answer.get("ok")),
        "hash": answer.get("hash_from_original_bytes"),
        "hash_kind": answer.get("hash_kind"),
        "error": answer.get("error_text"),
        "decoder_version": answer.get("decoder_version"),
        "era_index": answer.get("era_index"),
    }


def ask(
    oracle: object,
    rows: list[dict],
    batch: int = 2000,
    requests: Callable[[dict], list[tuple[str, dict]]] = requests_of,
) -> list[dict]:
    """Haskell's answer to every request of ``rows``, pipelined in batches."""
    names: list[tuple[str, str]] = []
    payloads: list[dict] = []
    for r in rows:
        for name, p in requests(r):
            names.append((r["id"], name))
            payloads.append(p)
    out: list[dict] = []
    for i in range(0, len(payloads), batch):
        answers = oracle.request_many(payloads[i : i + batch])  # type: ignore[attr-defined]
        out += [
            answer_row(cid, name, a)
            for (cid, name), a in zip(names[i : i + batch], answers, strict=True)
        ]
        print(f"{len(out)}/{len(payloads)} answers", file=sys.stderr)
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true", help="build and write the inputs")
    g.add_argument("--check-inputs", action="store_true", help="rebuild and compare the inputs")
    g.add_argument(
        "--freeze", action="store_true", help="ask the pinned oracle; write the answers"
    )
    g.add_argument("--check", action="store_true", help="re-ask the oracle; compare the answers")
    g.add_argument(
        "--freeze-n2n",
        action="store_true",
        help="ask the pinned oracle the N2N GenTx questions; write their answers",
    )
    g.add_argument(
        "--check-n2n", action="store_true", help="re-ask the N2N questions; compare the answers"
    )
    args = p.parse_args(argv)
    if args.write:
        m = write_inputs()
        print(f"{m['cases']} cases, {m['requests']} requests: {m['by_group']}")
        return 0
    if args.check_inputs:
        rows, _ = build()
        same = gzip_jsonl(rows) == CASES.read_bytes()
        print("inputs reproduce" if same else "inputs differ from the generator", file=sys.stderr)
        return 0 if same else 1

    from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

    rows = load_cases()
    manifest = json.loads(MANIFEST.read_text())
    if hashlib.sha256(CASES.read_bytes()).hexdigest() != manifest["cases_sha256"]:
        print("cases.jsonl.gz is not the manifest's", file=sys.stderr)
        return 1
    n2n = args.freeze_n2n or args.check_n2n
    answers_file, meta_file = (N2N_ANSWERS, N2N_META) if n2n else (ANSWERS, META)
    t0 = time.monotonic()
    with SubprocessLedgerOracle() as oracle:
        iid = oracle.image_id
        answers = ask(oracle, rows, requests=n2n_requests_of if n2n else requests_of)
    blob = gzip_jsonl(answers)
    if args.check or args.check_n2n:
        if blob != answers_file.read_bytes():
            print("frozen answers differ from the oracle's", file=sys.stderr)
            return 1
        print(f"{len(answers)} answers agree with {DEFAULT_IMAGE}")
        return 0
    iid = require_freezable(iid)
    answers_file.write_bytes(blob)
    meta: dict[str, object] = {
        "module": "m7.0.8c",
        "image": DEFAULT_IMAGE,
        "image_id": iid,
        "target": "cardano-node 11.2.4",
        "op": "decode",
        "cases": len(rows),
        "answers": len(answers),
        "accepted": sum(1 for a in answers if a["ok"] is True),
        "rejected": sum(1 for a in answers if a["ok"] is False),
        "exceptions": sum(1 for a in answers if a["ok"] is None),
        "seconds": round(time.monotonic() - t0, 1),
        "files": {
            "cases.jsonl.gz": manifest["cases_sha256"],
            "manifest.json": _sha256(MANIFEST),
            answers_file.name: hashlib.sha256(blob).hexdigest(),
        },
    }
    if n2n:
        meta["kind"] = "gentx"
        meta["decoder"] = "decodeNodeToNode at CardanoNodeToNodeVersion2"
    meta_file.write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n")
    print(f"froze {len(answers)} answers from {iid} in {meta['seconds']} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
