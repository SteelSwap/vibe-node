"""Freeze Haskell's verdicts on Dijkstra ``GenTx`` transactions over a Conway ledger (m7.1.13b).

``CardanoNodeToNodeVersion2`` and ``CardanoNodeToClientVersion19`` enable Dijkstra, so a
transaction may arrive under era index 7. Each row is one transaction ``T`` asked of the
pinned 11.2.4 ledger oracle (infra/ledger-oracle) four ways:

* ``tx``: op ``decode`` kind ``tx`` with ``era=dijkstra``: Dijkstra's ``decCBOR`` at
  ``eraProtVerLow`` 12 (``decodeDijkstraTopTx``, Dijkstra/Tx.hs:152-175), all bytes
  consumed, then the annotator; an accepted row records the TxId and the bytes Haskell
  writes back (``toCBORForMempoolSubmission``, Tx.hs:500-514);
* ``n2n`` and ``n2c``: kinds ``gentx`` and ``n2c-gentx`` of ``[7, tag24(T)]``
  (``decodeNodeToNode``/``decodeNodeToClient`` at the two versions);
* ``conway``: kind ``tx`` with ``era=conway`` (version 9) of ``[body, wits, aux / null]``
  built from ``T``'s own items: what ``matchTx`` (InjectTxs.hs:216-246) decodes when the
  ledger is Conway (Dijkstra's re-encoding, as the parts' original bytes).

Groups:

* ``probe``: one transaction per Dijkstra-only refusal (D1-D10) with its control, in
  the four-item and the three-item form, the rules where Dijkstra accepts what Conway
  refuses, several refusals at once (Haskell's order) and the envelope at version 12;
* ``corpus``: every transaction Haskell's Conway decoder accepts in
  ``packages/vibe-cardano/tests/ledger/golden/conway_tx.oracle.jsonl``, in the
  four-item form (the flag as sent, ``true`` when absent) and the three-item form;
* ``mutation``: each refusal (and the ``WrongEra`` class) planted in the first
  :data:`PER_RULE` corpus transactions it applies to, deterministically.

The second output, ``dijkstra_apply_tx.oracle.jsonl``, replays the devnet's 500
``apply_tx.jsonl`` transactions under the Dijkstra index (op ``apply_tx``,
``era=dijkstra``) on the Conway devnet snapshot, alternating the two forms, with a
``WrongEra`` variant and a decode-refused variant every :data:`VARIANT_EVERY`
transactions; beside each answer it records the answer for Haskell's re-encoding as a
Conway transaction on a second state chain, so ``matchTx``'s equivalence and the
``err_cbor`` of each outcome class are frozen.

Usage (needs the pinned image ``vibe-node/ledger-oracle:11.2.4-e4`` or later)::

    python -m vibe.tools.oracle.dijkstra_gentx_vectors          # write the vectors
    python -m vibe.tools.oracle.dijkstra_gentx_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

from vibe.tools.oracle import conway_tx_vectors as conway
from vibe.tools.oracle.certs_governance_vectors import (
    NULL,
    arr,
    bstr,
    cmap,
    h,
    head,
    indef,
    pool_params,
    proposal,
    set258,
    tag,
    uint,
)
from vibe.tools.oracle.conway_tx_vectors import ADDR, FALSE, TRUE, TXIN, _vkey_wit, body, tx
from vibe.tools.oracle.gentx_vectors import gentx
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/serialization/golden"
OUT = GOLDEN / "dijkstra_gentx.oracle.jsonl"
META = GOLDEN / "dijkstra_gentx.oracle.meta.json"
APPLY_OUT = GOLDEN / "dijkstra_apply_tx.oracle.jsonl"
DEVNET = REPO / "tests/conformance/vectors/ledger/devnet-conway"
DIJKSTRA = 7
PER_RULE = 40
VARIANT_EVERY = 10

# --- transaction pieces -----------------------------------------------------------


def _items(raw: bytes, pos: int = 0) -> list[bytes]:
    """The items of the list (or set) at ``pos``, as slices."""
    from vibe.cardano.testing.tx_walk import _items as items
    from vibe.cardano.testing.tx_walk import _slice

    starts, _ = items(raw, pos)
    return [_slice(raw, p) for p in starts]


def _pairs(raw: bytes) -> list[tuple[bytes, bytes]]:
    from vibe.cardano.testing.tx_walk import _pairs as pairs
    from vibe.cardano.testing.tx_walk import _slice

    return [(_slice(raw, k), _slice(raw, v)) for k, v in pairs(raw, 0)]


def parts(raw: bytes) -> tuple[bytes, bytes, bytes | None, bytes]:
    """``(body, wits, flag or None, aux)`` of a three- or four-item transaction."""
    items = _items(raw)
    if len(items) == 4:
        return items[0], items[1], items[2], items[3]
    if len(items) == 3:
        return items[0], items[1], None, items[2]
    raise ValueError(f"a transaction of {len(items)} items")


def form(raw: bytes, n: str) -> bytes:
    """``raw`` in the four-item (``"4"``: the flag as sent, else ``true``) or three-item form."""
    b, w, flag, aux = parts(raw)
    return arr(b, w, TRUE if flag is None else flag, aux) if n == "4" else arr(b, w, aux)


def reencoded(raw: bytes) -> bytes:
    """Dijkstra's ``toCBOR``: ``[body, wits, aux / null]`` over the original items."""
    b, w, _, aux = parts(raw)
    return arr(b, w, aux)


def _with_key(m: bytes, key: int, value: Callable[[bytes | None], bytes | None]) -> bytes | None:
    """The map ``m`` with entry ``key`` replaced by ``value(old)`` (``None``: unchanged)."""
    pairs = _pairs(m)
    k = uint(key)
    old = next((v for kk, v in pairs if kk == k), None)
    new = value(old)
    if new is None:
        return None
    if old is None:
        return cmap(*pairs, (k, new))
    return cmap(*[(kk, new if kk == k else v) for kk, v in pairs])


def _set_with(old: bytes | None, *extra: bytes, first: bool = False) -> bytes:
    """A set (tag 258 kept if present) with ``extra`` added (before the rest if ``first``)."""
    items = [] if old is None else _items(old)
    items = [*extra, *items] if first else [*items, *extra]
    return set258(*items) if old is None or old.startswith(b"\xd9\x01\x02") else arr(*items)


def _dup_first(old: bytes | None) -> bytes | None:
    if old is None:
        return None
    items = _items(old)
    return _set_with(old, items[0])


# --- probes ----------------------------------------------------------------------


def neg(n: int) -> bytes:
    """``-n``."""
    return head(1, n - 1)


def big(n: int) -> bytes:
    """``n`` as a tag-2 bignum."""
    return tag(2, bstr(n.to_bytes((n.bit_length() + 7) // 8 or 1, "big")))


def ratio(n: bytes, d: bytes) -> bytes:
    return tag(30, arr(n, d))


W = _vkey_wit()
W2 = arr(bstr(h(0xA1, 32)), bstr(h(0xA3, 64)))
NATIVE = arr(uint(0), bstr(h(0x11)))
NATIVE2 = arr(uint(1), arr())
DATUM = uint(42)
CRED = arr(uint(0), bstr(h(0x21)))
POLICY = bstr(h(0x91))
REDEEMERS_LIST = arr(arr(uint(0), uint(0), uint(1), arr(uint(1), uint(1))))
REDEEMERS_MAP = cmap((arr(uint(0), uint(0)), arr(uint(1), arr(uint(1), uint(1)))))


def boot(cc: int = 32, sig: int = 0xB2) -> bytes:
    """A bootstrap witness ``[vkey, sig, chain code, attributes]``."""
    return arr(bstr(h(0xB1, 32)), bstr(h(sig, 64)), bstr(h(0xB3, cc)), bstr(b"\xa0"))


def _out(value: bytes) -> bytes:
    return arr(bstr(ADDR), value)


def _out_map(value: bytes) -> bytes:
    return cmap((uint(0), bstr(ADDR)), (uint(1), value))


def _body(*extra: tuple[bytes, bytes], outs: list[bytes] | None = None) -> bytes:
    if outs is None:
        return body(*extra)
    return cmap((uint(0), set258(TXIN)), (uint(1), arr(*outs)), (uint(2), uint(200_000)), *extra)


def _pool(margin: bytes) -> bytes:
    return arr(uint(3), *pool_params(margin=margin))


def _ppu(ppu: bytes) -> bytes:
    return proposal(arr(uint(0), NULL, ppu, NULL))


def _committee(q: bytes) -> bytes:
    return proposal(arr(uint(4), NULL, set258(), cmap(), q))


def _wits(*pairs: tuple[bytes, bytes]) -> bytes:
    return cmap(*pairs)


def _ratios(k: int, bad: int | None) -> bytes:
    good = ratio(uint(1), uint(3))
    return arr(*[ratio(neg(1), neg(3)) if i == bad else good for i in range(k)])


def rule_cases() -> list[tuple[str, bytes]]:
    """Each refusal Dijkstra adds to Conway's decoder (D1-D10) and its control."""
    ok_r = ratio(uint(1), uint(20))
    cases = [
        ("base", tx()),
        ("D1 flag false", tx(flag=FALSE)),
        ("D2 redeemers as a list", tx(wits=_wits((uint(5), REDEEMERS_LIST)))),
        ("D2 control: redeemers as a map", tx(wits=_wits((uint(5), REDEEMERS_MAP)))),
        ("D3 duplicate vkey witness", tx(wits=_wits((uint(0), arr(W, W))))),
        ("D3 duplicate vkey witness, tag 258", tx(wits=_wits((uint(0), set258(W, W))))),
        ("D3 duplicate vkey witness, indefinite", tx(wits=_wits((uint(0), indef(W, W))))),
        ("D3 three vkey witnesses, two equal", tx(wits=_wits((uint(0), arr(W, W2, W))))),
        ("D3 control: one key, two signatures", tx(wits=_wits((uint(0), arr(W, W2))))),
        ("D4 duplicate bootstrap witness", tx(wits=_wits((uint(2), arr(boot(), boot()))))),
        (
            "D4 bootstrap witnesses differing in the signature only",
            tx(wits=_wits((uint(2), arr(boot(), boot(sig=0xB4))))),
        ),
        ("D7 chain code of 31 bytes", tx(wits=_wits((uint(2), arr(boot(31)))))),
        ("D7 chain code of 33 bytes", tx(wits=_wits((uint(2), arr(boot(33)))))),
        ("D7 chain code of 0 bytes", tx(wits=_wits((uint(2), arr(boot(0)))))),
        ("D7 control: chain code of 32 bytes", tx(wits=_wits((uint(2), arr(boot()))))),
        ("D5 duplicate native script", tx(wits=_wits((uint(1), arr(NATIVE, NATIVE))))),
        ("D5 control: two native scripts", tx(wits=_wits((uint(1), arr(NATIVE, NATIVE2))))),
        ("D6 duplicate datum", tx(wits=_wits((uint(4), arr(DATUM, DATUM))))),
        ("D6 duplicate datum, tag 258", tx(wits=_wits((uint(4), set258(DATUM, DATUM))))),
        ("D6 control: two datums", tx(wits=_wits((uint(4), arr(DATUM, uint(43)))))),
        ("D8 certificate tag 0", tx(_body((uint(4), set258(arr(uint(0), CRED)))))),
        ("D8 certificate tag 1", tx(_body((uint(4), set258(arr(uint(1), CRED)))))),
        (
            "D8 control: certificate tag 2",
            tx(_body((uint(4), set258(arr(uint(2), CRED, bstr(h(0x50))))))),
        ),
        (
            "D9 empty multi-asset, legacy output",
            tx(_body(outs=[_out(arr(uint(5_000_000), cmap()))])),
        ),
        (
            "D9 empty multi-asset, map output",
            tx(_body(outs=[_out_map(arr(uint(5_000_000), cmap()))])),
        ),
        (
            "D9 empty multi-asset, indefinite map",
            tx(_body(outs=[_out(arr(uint(5_000_000), b"\xbf\xff"))])),
        ),
        (
            "D9 empty multi-asset, collateral return",
            tx(_body((uint(16), _out_map(arr(uint(5_000_000), cmap()))))),
        ),
        (
            "D9 control: one asset",
            tx(
                _body(
                    outs=[_out(arr(uint(5_000_000), cmap((POLICY, cmap((bstr(b"a"), uint(1)))))))]
                )
            ),
        ),
        ("D10 pool margin negative", tx(_body((uint(4), set258(_pool(ratio(neg(1), neg(20)))))))),
        ("D10 pool margin bignum", tx(_body((uint(4), set258(_pool(ratio(big(1), uint(20)))))))),
        (
            "D10 pool margin 2^64 over 2^65",
            tx(_body((uint(4), set258(_pool(ratio(big(2**64), big(2**65))))))),
        ),
        (
            "D10 pool margin denominator negative",
            tx(_body((uint(4), set258(_pool(ratio(uint(1), neg(20))))))),
        ),
        (
            "D10 control: pool margin indefinite list",
            tx(_body((uint(4), set258(_pool(tag(30, indef(uint(1), uint(20)))))))),
        ),
        ("D10 control: pool margin", tx(_body((uint(4), set258(_pool(ok_r)))))),
    ]
    for key in (9, 10, 11, 33):
        cases.append(
            (
                f"D10 parameter update key {key} negative",
                tx(_body((uint(20), set258(_ppu(cmap((uint(key), ratio(neg(1), neg(2))))))))),
            )
        )
        cases.append(
            (
                f"D10 control: parameter update key {key}",
                tx(_body((uint(20), set258(_ppu(cmap((uint(key), ratio(uint(1), uint(2))))))))),
            )
        )
    for key, k in ((19, 2), (25, 5), (26, 10)):
        cases.append(
            (
                f"D10 parameter update key {key}, last ratio negative",
                tx(_body((uint(20), set258(_ppu(cmap((uint(key), _ratios(k, k - 1)))))))),
            )
        )
        cases.append(
            (
                f"D10 control: parameter update key {key}",
                tx(_body((uint(20), set258(_ppu(cmap((uint(key), _ratios(k, None)))))))),
            )
        )
    cases += [
        (
            "D10 committee threshold negative",
            tx(_body((uint(20), set258(_committee(ratio(neg(2), neg(3))))))),
        ),
        (
            "D10 control: committee threshold",
            tx(_body((uint(20), set258(_committee(ratio(uint(2), uint(3))))))),
        ),
        # Several refusals: Haskell's order is the body, the witnesses in byte order,
        # the flag, then the annotator.
        (
            "order: D3 and D8",
            tx(_body((uint(4), set258(arr(uint(0), CRED)))), wits=_wits((uint(0), arr(W, W)))),
        ),
        ("order: D1 and D3", tx(wits=_wits((uint(0), arr(W, W))), flag=FALSE)),
        ("order: D1 and D5", tx(wits=_wits((uint(1), arr(NATIVE, NATIVE))), flag=FALSE)),
        (
            "order: D5 before D2 in the bytes",
            tx(wits=_wits((uint(1), arr(NATIVE, NATIVE)), (uint(5), REDEEMERS_LIST))),
        ),
        (
            "order: D2 before D3 in the bytes",
            tx(wits=_wits((uint(5), REDEEMERS_LIST), (uint(0), arr(W, W)))),
        ),
        (
            "order: D9 after D10 in the bytes",
            tx(
                _body(
                    (uint(4), set258(_pool(ratio(neg(1), neg(20))))),
                    outs=[_out(arr(uint(5_000_000), cmap()))],
                )
            ),
        ),
        # Dijkstra accepts, Conway refuses: the matchTx residual (WrongEra in Haskell).
        ("residual: empty guards (key 14)", tx(_body((uint(14), set258())))),
        ("residual: a credential guard (key 14)", tx(_body((uint(14), set258(CRED))))),
        (
            "residual: indefinite-length vkey",
            tx(
                wits=_wits(
                    (
                        uint(0),
                        arr(
                            arr(
                                b"\x5f" + bstr(h(0xA1, 16)) + bstr(h(0xA1, 16)) + b"\xff",
                                bstr(h(0xA2, 64)),
                            )
                        ),
                    )
                )
            ),
        ),
        ("residual: body key 23", tx(_body((uint(23), set258())))),
        ("residual: native script tag 6", tx(wits=_wits((uint(1), arr(arr(uint(6), CRED)))))),
    ]
    out: list[tuple[str, bytes]] = []
    for name, raw in cases:
        out.append((f"{name} [4]", raw))
        if parts(raw)[2] == TRUE:
            out.append((f"{name} [3]", form(raw, "3")))
    return out


def envelope_cases() -> list[tuple[str, bytes]]:
    """``decodeDijkstraTopTx``'s envelope at version 12."""
    b, w = body(), cmap()
    return [
        ("envelope: 3 items", arr(b, w, NULL)),
        ("envelope: 4 items", arr(b, w, TRUE, NULL)),
        ("envelope: 4 items, flag false", arr(b, w, FALSE, NULL)),
        ("envelope: indefinite, 3 items", indef(b, w, NULL)),
        ("envelope: indefinite, 4 items", indef(b, w, TRUE, NULL)),
        ("envelope: indefinite, flag false", indef(b, w, FALSE, NULL)),
        ("envelope: head non-minimal (98 03)", b"\x98\x03" + b + w + NULL),
        ("envelope: head 3, four items", b"\x83" + b + w + TRUE + NULL),
        ("envelope: head 4, three items", b"\x84" + b + w + NULL),
        ("envelope: 2 items", arr(b, w)),
        ("envelope: 3 items ending in the flag", arr(b, w, TRUE)),
        ("envelope: 5 items", arr(b, w, TRUE, NULL, NULL)),
        ("envelope: flag false, then not aux", arr(b, w, FALSE, uint(0))),
        ("envelope: flag as simple 21 (f8 15)", arr(b, w, b"\xf8\x15", NULL)),
        ("envelope: aux as a map", arr(b, w, cmap())),
        ("envelope: aux as an empty array", arr(b, w, arr())),
        ("envelope: trailing byte", arr(b, w, NULL) + b"\x00"),
        ("envelope: truncated", arr(b, w, NULL)[:-1]),
        ("envelope: not a list", cmap()),
        ("envelope: empty", b""),
    ]


def probe_cases() -> list[tuple[str, bytes]]:
    return rule_cases() + envelope_cases()


# --- the corpus --------------------------------------------------------------------


#: The ``conway_tx.oracle.jsonl`` groups this corpus was frozen from. M7.1.10b appends a
#: ``witness`` group (and may append more); those rows stay out, so merging it does not
#: shift this corpus or its frozen rows.
CORPUS_GROUPS = frozenset({"probe", "mutation", "preview"})


def conway_corpus() -> list[tuple[dict, bytes]]:
    """Every row of ``conway_tx.oracle.jsonl`` in :data:`CORPUS_GROUPS`, with its bytes."""
    rows = [json.loads(x) for x in conway.OUT.read_text().splitlines() if x]
    bases = [raw for _, raw in conway.mutation_bases()]
    preview = iter(conway._chunk_txs())
    out = []
    for r in rows:
        if r["group"] not in CORPUS_GROUPS:
            continue
        if r["group"] == "probe":
            raw = bytes.fromhex(r["cbor"])
        elif r["group"] == "mutation":
            raw = conway.apply_patch(bases[r["base"]], r["patch"])
        else:
            raw = next(preview)
        out.append((r, raw))
    return out


def accepted_conway() -> list[tuple[int, bytes]]:
    """``(conway case, bytes)`` of every transaction Haskell's Conway decoder accepts."""
    return [(r["case"], raw) for r, raw in conway_corpus() if r["haskell"]["ok"]]


def _wits_edit(
    key: int, f: Callable[[bytes | None], bytes | None]
) -> Callable[[bytes], bytes | None]:
    def mutate(raw: bytes) -> bytes | None:
        b, w, flag, aux = parts(raw)
        w2 = _with_key(w, key, f)
        return None if w2 is None else arr(b, w2, TRUE if flag is None else flag, aux)

    return mutate


def _body_edit(
    key: int, f: Callable[[bytes | None], bytes | None]
) -> Callable[[bytes], bytes | None]:
    def mutate(raw: bytes) -> bytes | None:
        b, w, flag, aux = parts(raw)
        b2 = _with_key(b, key, f)
        return None if b2 is None else arr(b2, w, TRUE if flag is None else flag, aux)

    return mutate


def _redeemers_as_list(old: bytes | None) -> bytes | None:
    if old is None or old[0] >> 5 != 5:
        return None
    out = []
    for k, v in _pairs(old):
        tag_, index = _items(k)
        data, ex = _items(v)
        out.append(arr(tag_, index, data, ex))
    return arr(*out)


def _flag_false(raw: bytes) -> bytes | None:
    b, w, _, aux = parts(raw)
    return arr(b, w, FALSE, aux)


def _add_output(value: bytes) -> Callable[[bytes | None], bytes | None]:
    def f(old: bytes | None) -> bytes | None:
        return None if old is None else arr(*_items(old), _out(value))

    return f


def _absent(value: bytes) -> Callable[[bytes | None], bytes | None]:
    return lambda old: value if old is None else None


#: ``rule -> mutation`` (``None``: not applicable to that transaction).
MUTATORS: dict[str, Callable[[bytes], bytes | None]] = {
    "D1 flag false": _flag_false,
    "D2 redeemers as a list": _wits_edit(5, _redeemers_as_list),
    "D3 duplicate vkey witness": _wits_edit(0, _dup_first),
    "D3 control: the first key with another signature": _wits_edit(
        0,
        lambda old: (
            None
            if old is None
            else _set_with(old, arr(_items(_items(old)[0])[0], bstr(h(0xC4, 64))))
        ),
    ),
    "D4 duplicate bootstrap witness": _wits_edit(2, _absent(arr(boot(), boot()))),
    "D5 duplicate native script": _wits_edit(1, _dup_first),
    "D6 duplicate datum": _wits_edit(4, _dup_first),
    "D7 short chain code": _wits_edit(2, _absent(arr(boot(31)))),
    "D8 certificate tag 0": _body_edit(
        4, lambda old: _set_with(old, arr(uint(0), CRED), first=True)
    ),
    "D9 empty multi-asset output": _body_edit(1, _add_output(arr(uint(5_000_000), cmap()))),
    "D10 pool margin negative": _body_edit(
        4, lambda old: _set_with(old, _pool(ratio(neg(1), neg(20))))
    ),
    "residual: empty guards": _body_edit(14, _absent(set258())),
}


def mutation_cases(corpus: list[tuple[int, bytes]]) -> list[tuple[str, int, str, bytes]]:
    """``(rule, conway case, form, bytes)``: each rule on the first :data:`PER_RULE`
    corpus transactions it applies to; the form alternates (D1 is always four items).
    """
    out = []
    for rule, mutate in MUTATORS.items():
        n = 0
        for case, raw in corpus:
            if n == PER_RULE:
                break
            mutated = mutate(raw)
            if mutated is None:
                continue
            f = "4" if rule.startswith("D1 ") or n % 2 == 0 else "3"
            out.append((rule, case, f, form(mutated, f)))
            n += 1
    return out


def cases() -> list[dict]:
    """Every row's identity and bytes, in order (the tests rebuild them from here)."""
    out: list[dict] = []
    for name, raw in probe_cases():
        out.append({"group": "probe", "name": name, "raw": raw})
    corpus = accepted_conway()
    for case, raw in corpus:
        for f in ("4", "3"):
            out.append(
                {
                    "group": "corpus",
                    "name": f"conway case {case} [{f}]",
                    "base": case,
                    "raw": form(raw, f),
                }
            )
    for rule, case, f, raw in mutation_cases(corpus):
        out.append(
            {
                "group": "mutation",
                "name": f"{rule}: conway case {case} [{f}]",
                "base": case,
                "raw": raw,
            }
        )
    for i, r in enumerate(out):
        r["case"] = i
    return out


# --- asking the oracle -------------------------------------------------------------

_FAILURE = re.compile(r'DeserialiseFailure (\d+) "', re.S)


def _b2b(raw: bytes) -> str:
    return hashlib.blake2b(raw, digest_size=32).hexdigest()


def _decode(oracle: SubprocessLedgerOracle, kind: str, raw: bytes, era: str | None) -> dict:
    a = oracle.decode_detailed(kind, raw, era=era)  # type: ignore[arg-type]
    row: dict[str, object] = {"ok": a.ok}
    if a.ok:
        assert a.hash is not None
        row["txid"] = a.hash.hex()
        if kind != "tx":
            row["era_index"] = a.era_index
        elif a.canonical_reencode is not None:
            row["reencode_blake2b"] = _b2b(a.canonical_reencode)
    else:
        row["error"] = a.error
        m = _FAILURE.search(a.error or "")
        if m:
            row["offset"] = int(m.group(1))
    return row


def ask(oracle: SubprocessLedgerOracle, raw: bytes) -> dict:
    """The four answers for one transaction (see the module docstring)."""
    row: dict[str, object] = {
        "tx": _decode(oracle, "tx", raw, "dijkstra"),
        "n2n": _decode(oracle, "gentx", gentx(raw, DIJKSTRA), None),
        "n2c": _decode(oracle, "n2c-gentx", gentx(raw, DIJKSTRA), None),
    }
    try:
        ser = reencoded(raw)
    except ValueError, IndexError, AssertionError:  # no three or four items
        ser = None
    if ser is not None:
        row["conway"] = _decode(oracle, "tx", ser, "conway")
    return row


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    out = []
    for c in cases():
        raw = c.pop("raw")
        c["cbor_blake2b"] = _b2b(raw)
        if c["group"] == "probe":
            c["cbor"] = raw.hex()
        c["haskell"] = ask(oracle, raw)
        out.append(c)
    return out


# --- apply_tx on the Conway devnet snapshot -----------------------------------------


def _with_guards(raw: bytes) -> bytes | None:
    return _body_edit(14, _absent(set258()))(raw)


def apply_cases() -> Iterator[dict]:
    """The devnet's transactions under index 7, with the two variants every so often."""
    txs = [json.loads(x) for x in conway.APPLY_TX.read_text().splitlines() if x]
    for i, t in enumerate(txs):
        raw = bytes.fromhex(t["cbor"])
        if i % VARIANT_EVERY == 0:
            guarded = _with_guards(raw)
            if guarded is not None:
                yield {
                    "n": t["n"],
                    "variant": "wrong era (empty guards)",
                    "raw": form(guarded, "3"),
                }
            yield {"n": t["n"], "variant": "decode (flag false)", "raw": _flag_false(raw)}
        f = "3" if i % 2 else "4"
        if f == "3" and parts(raw)[2] == FALSE:
            f = "4"
        yield {"n": t["n"], "variant": f"form {f}", "raw": form(raw, f)}


def _apply(oracle: SubprocessLedgerOracle, state: str, raw: bytes, era: str) -> tuple[dict, str]:
    a = oracle.apply_tx_detailed(state, raw, era=era)
    row: dict[str, object] = {
        "accepted": a.accepted,
        "stage": a.stage,
        "txid": None if a.txid is None else bytes(a.txid).hex(),
    }
    if not a.accepted:
        row["error"] = a.err_text
        row["err_cbor"] = None if a.err_cbor is None else a.err_cbor.hex()
    return row, (a.state_id if a.accepted and a.state_id is not None else state)


def run_apply(image: str) -> tuple[list[dict], dict]:
    chain = json.loads((DEVNET / "chain.json").read_text())
    snap = DEVNET / "snapshot" / chain["snapshot"]
    config = DEVNET / "env" / "configuration.yaml"
    out = []
    with SubprocessLedgerOracle(image=image, mounts=[str(DEVNET.resolve())]) as oracle:
        state = oracle.tick(oracle.load_snapshot(str(snap.resolve()), str(config.resolve())))
        dij = conw = state
        for c in apply_cases():
            raw = c.pop("raw")
            c["cbor_blake2b"] = _b2b(raw)
            c["haskell"], dij = _apply(oracle, dij, raw, "dijkstra")
            d = oracle.decode_detailed("tx", raw, era="dijkstra")
            if d.ok:
                assert d.canonical_reencode is not None
                c["reencode_blake2b"] = _b2b(d.canonical_reencode)
                c["conway"], conw = _apply(oracle, conw, d.canonical_reencode, "conway")
            out.append(c)
        # The state id differs by construction; every digest of the state must not.
        digests = [
            {k: v for k, v in oracle.digests_detailed(st).items() if k != "id"}
            for st in (dij, conw)
        ]
        meta = {"image_id": oracle.image_id, "target": oracle.version().get("target")}
    return out, {
        "chain": chain,
        "oracle": meta,
        "final_digests_equal": digests[0] == digests[1],
        "final_utxo_sha256": digests[0]["utxo_sha256"],
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        rows = run(oracle)
        meta: dict[str, object] = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "rows": len(rows),
            "groups": {
                g: sum(r["group"] == g for r in rows) for g in ("probe", "corpus", "mutation")
            },
            "accepted": sum(bool(r["haskell"]["tx"]["ok"]) for r in rows),
            "regenerate": "python -m vibe.tools.oracle.dijkstra_gentx_vectors",
        }
    apply_rows, apply_meta = run_apply(args.image)
    # file: what this part of the record vouches for (the evidence gate, m7.0.15b)
    meta["apply_tx"] = {**apply_meta, "rows": len(apply_rows), "file": APPLY_OUT.name}
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    apply_text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in apply_rows)
    if args.check:
        same = OUT.read_text() == text and APPLY_OUT.read_text() == apply_text
        print(f"{len(rows)} + {len(apply_rows)} rows; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(meta["oracle"]["image_id"])  # type: ignore[index]
    OUT.write_text(text)
    APPLY_OUT.write_text(apply_text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(
        f"{len(rows)} + {len(apply_rows)} rows written to {OUT.relative_to(REPO)}, {APPLY_OUT.name}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
