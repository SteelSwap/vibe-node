"""Freeze Haskell's verdicts on Cardano ``GenTx`` envelopes and their transactions (m7.1.13a).

Every row is one ``GenTx`` (the hard-fork ``NS`` of ``tag24(tx)``) decoded by the
pinned 11.2.4 ledger oracle (infra/ledger-oracle, op ``decode``) twice: kind
``gentx`` is ``decodeNodeToNode`` at ``CardanoNodeToNodeVersion2`` (tx-submission)
and kind ``n2c-gentx`` is ``decodeNodeToClient`` at ``CardanoNodeToClientVersion19``
(local tx-submission). Both run ``dispatchDecoder``/``decodeNS`` and the era's
``fromCBOR = mkShelleyTx <$> unwrapCBORinCBOR (eraDecoder @era decCBOR)``
(ouroboros-consensus-cardano Shelley/Ledger/Mempool.hs:285-290; ouroboros-network
Block.hs:465-504), with all bytes consumed. An accepted row records the era index
and ``txId`` (the hash of the body's original bytes); a Conway one also records the
bytes Haskell writes back for its transaction (kind ``tx``: ``serialize' 9 tx``, i.e.
``toCBORForMempoolSubmission``, Alonzo/Tx.hs:540-564), so the ``GenTx`` re-encoding
``[6, tag24(that)]`` is checked. A refused row records cborg's ``DeserialiseFailure``
text and offset.

Groups:

* ``probe``: the envelope probes (the ``NS`` list and index, tag 24 and its
  encodings, the byte string's forms, trailing bytes inside and outside the tag),
  the short-signature class (a vkey signature of 63 and 65 bytes, a 31-byte key,
  empty and duplicated witnesses), the transaction forms of the M7.1.11 review that
  sit at the decode boundary, and the 12 frames a live 11.2.4 node answered over
  N2C (``tests/conformance/vectors/ledger/n2c_submit.jsonl``: it closed the
  connection on every 63-byte-signature ``GenTx``);
* ``mutation``: a seeded Hypothesis corpus (:data:`SEED`) of :data:`MUTATIONS`
  mutations of Haskell-written Conway transactions in their ``GenTx``: shortened and
  lengthened vkey signatures and keys, shortened and lengthened byte strings,
  truncations, trailing bytes, bit flips, the transaction's list head and flag, and
  the envelope (wrong tag, non-minimal tag, no tag, tag 24 over a non-byte-string,
  indefinite and non-minimal byte strings, the ``NS`` list head, index 8 and up,
  other eras' indices).

Usage (needs the pinned image ``vibe-node/ledger-oracle:11.2.4-e4`` or later)::

    python -m vibe.tools.oracle.gentx_vectors          # write the vectors
    python -m vibe.tools.oracle.gentx_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from vibe.tools.oracle.certs_governance_vectors import NULL, arr, bstr, cmap, h, head, set258, uint
from vibe.tools.oracle.conway_tx_vectors import (
    APPLY_TX,
    CONWAY_TX_GOLDEN,
    FALSE,
    TRUE,
    _chunk_txs,
    apply_patch,
    body,
    patch_of,
    tx,
)
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/serialization/golden"
OUT = GOLDEN / "gentx.oracle.jsonl"
META = GOLDEN / "gentx.oracle.meta.json"
CONSENSUS_GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
GENTX_CONWAY = CONSENSUS_GOLDEN / "CardanoNodeToNodeVersion2/GenTx_Conway"
N2C_SUBMIT = REPO / "tests/conformance/vectors/ledger/n2c_submit.jsonl"
CONWAY = 6
MUTATIONS = 1100
#: The Hypothesis seed of the mutation corpus (the module's number).
SEED = 71_131

# --- the envelope ------------------------------------------------------------------


def ns(index: bytes, payload: bytes) -> bytes:
    """``[index, payload]`` with an already-encoded index."""
    return b"\x82" + index + payload


def gentx(inner: bytes, index: int = CONWAY) -> bytes:
    """``[index, tag24(inner)]``, Haskell's own encoding."""
    return ns(uint(index), b"\xd8\x18" + bstr(inner))


def _chunked(inner: bytes, cuts: list[int]) -> bytes:
    """``inner`` as an indefinite byte string cut at ``cuts``."""
    points = [0, *sorted({c for c in cuts if 0 < c < len(inner)}), len(inner)]
    return b"\x5f" + b"".join(bstr(inner[a:b]) for a, b in zip(points, points[1:])) + b"\xff"


def _bytes_head(n: int, width: int) -> bytes:
    """A byte-string head of length ``n`` in ``width`` extra bytes (0 = in the head byte)."""
    if width == 0:
        return head(2, n)
    ai = {1: 24, 2: 25, 4: 26, 8: 27}[width]
    return bytes([0x40 | ai]) + n.to_bytes(width, "big")


def envelope_cases(inner: bytes) -> list[tuple[str, bytes]]:
    """Envelope probes around one valid Conway transaction ``inner``."""
    t24 = b"\xd8\x18" + bstr(inner)
    return [
        ("envelope: valid", gentx(inner)),
        ("envelope: NS of 1 item", b"\x81" + uint(6)),
        ("envelope: NS of 3 items", b"\x83" + uint(6) + t24 + NULL),
        ("envelope: NS indefinite", b"\x9f" + uint(6) + t24 + b"\xff"),
        ("envelope: NS head non-minimal", b"\x98\x02" + uint(6) + t24),
        ("envelope: NS as a map", b"\xa1" + uint(6) + t24),
        ("envelope: index non-minimal (18 06)", ns(b"\x18\x06", t24)),
        ("envelope: index non-minimal (19 0006)", ns(b"\x19\x00\x06", t24)),
        ("envelope: index 8", gentx(inner, 8)),
        ("envelope: index 9", gentx(inner, 9)),
        ("envelope: index 255", gentx(inner, 255)),
        ("envelope: index 256", ns(uint(256), t24)),
        ("envelope: index negative", ns(uint(-1), t24)),
        ("envelope: index as bytes", ns(bstr(b"\x06"), t24)),
        ("envelope: tag 23", ns(uint(6), b"\xd7" + bstr(inner))),
        ("envelope: tag 25", ns(uint(6), b"\xd8\x19" + bstr(inner))),
        ("envelope: tag 55799 around tag 24", ns(uint(6), b"\xd9\xd9\xf7" + t24)),
        ("envelope: tag 24 non-minimal (d9 0018)", ns(uint(6), b"\xd9\x00\x18" + bstr(inner))),
        (
            "envelope: tag 24 non-minimal (da 00000018)",
            ns(uint(6), b"\xda\x00\x00\x00\x18" + bstr(inner)),
        ),
        ("envelope: no tag, bytes", ns(uint(6), bstr(inner))),
        ("envelope: no tag, the tx", ns(uint(6), inner)),
        ("envelope: tag 24 over the tx", ns(uint(6), b"\xd8\x18" + inner)),
        ("envelope: tag 24 over text", ns(uint(6), b"\xd8\x18" + head(3, 1) + b"a")),
        ("envelope: tag 24 over empty bytes", ns(uint(6), b"\xd8\x18\x40")),
        ("envelope: indefinite bytes, one chunk", ns(uint(6), b"\xd8\x18" + _chunked(inner, []))),
        (
            "envelope: indefinite bytes, two chunks",
            ns(uint(6), b"\xd8\x18" + _chunked(inner, [len(inner) // 2])),
        ),
        (
            "envelope: bytes head 1 extra byte",
            ns(uint(6), b"\xd8\x18" + _bytes_head(len(inner), 1) + inner),
        ),
        (
            "envelope: bytes head 2 extra bytes",
            ns(uint(6), b"\xd8\x18" + _bytes_head(len(inner), 2) + inner),
        ),
        (
            "envelope: bytes head 8 extra bytes",
            ns(uint(6), b"\xd8\x18" + _bytes_head(len(inner), 8) + inner),
        ),
        ("envelope: trailing byte inside tag 24", gentx(inner + b"\x00")),
        ("envelope: trailing item inside tag 24", gentx(inner + NULL)),
        ("envelope: trailing byte after the NS", gentx(inner) + b"\x00"),
        (
            "envelope: bytes longer than the input",
            ns(uint(6), b"\xd8\x18" + head(2, len(inner) + 1) + inner),
        ),
        ("envelope: truncated inside the tx", gentx(inner[:-1])),
        ("envelope: truncated envelope", gentx(inner)[:-1]),
        ("envelope: empty input", b""),
        ("envelope: Byron index, tag 24", gentx(inner, 0)),
        (
            "envelope: Byron index, MempoolPayload of 3",
            ns(uint(0), arr(uint(0), uint(0), uint(0))),
        ),
        ("envelope: Byron index, not a list", ns(uint(0), uint(0))),
        ("envelope: Dijkstra index", gentx(inner, 7)),
        ("envelope: Babbage index", gentx(inner, 5)),
        ("envelope: Shelley index", gentx(inner, 1)),
    ]


def _vkey_wit(vkey: int = 32, sig: int = 64) -> bytes:
    return arr(bstr(h(0xA1, vkey)), bstr(h(0xA2, sig)))


def tx_cases() -> list[tuple[str, bytes]]:
    """The short-signature class and the transaction forms at the decode boundary."""
    b = body()
    cases = [
        ("tx: base", tx()),
        ("tx: base, flag false", tx(flag=FALSE)),
        ("tx: 3-element", arr(b, cmap(), NULL)),
        ("tx: 5-element", arr(b, cmap(), TRUE, NULL, NULL)),
        ("tx: 2-element", arr(b, cmap())),
        ("tx: indefinite", b"\x9f" + b + cmap() + TRUE + NULL + b"\xff"),
        ("tx: missing fee", tx(cmap((uint(0), set258()), (uint(1), arr())))),
        ("tx: vkey witness", tx(wits=cmap((uint(0), set258(_vkey_wit()))))),
    ]
    for sig in (0, 1, 32, 62, 63, 65, 66, 128):
        cases.append(
            (
                f"tx: vkey signature {sig} bytes",
                tx(wits=cmap((uint(0), set258(_vkey_wit(sig=sig))))),
            )
        )
    for vk in (0, 31, 33):
        cases.append(
            (f"tx: vkey {vk} bytes", tx(wits=cmap((uint(0), set258(_vkey_wit(vkey=vk))))))
        )
    cases += [
        (
            "tx: second witness signature 63 bytes",
            tx(
                wits=cmap(
                    (uint(0), set258(_vkey_wit(), arr(bstr(h(0xB1, 32)), bstr(h(0xB2, 63)))))
                )
            ),
        ),
        ("tx: vkey witnesses empty", tx(wits=cmap((uint(0), set258())))),
        (
            "tx: vkey witness of 3 items",
            tx(wits=cmap((uint(0), set258(arr(bstr(h(1, 32)), bstr(h(2, 64)), NULL))))),
        ),
        ("tx: vkey witness of 1 item", tx(wits=cmap((uint(0), set258(arr(bstr(h(1, 32)))))))),
        ("tx: vkey witnesses without tag 258", tx(wits=cmap((uint(0), arr(_vkey_wit()))))),
        (
            "tx: bootstrap witness signature 63 bytes",
            tx(
                wits=cmap(
                    (
                        uint(2),
                        set258(arr(bstr(h(1, 32)), bstr(h(2, 63)), bstr(h(3, 32)), bstr(b"\xa0"))),
                    )
                )
            ),
        ),
    ]
    return cases


def n2c_submit_rows() -> list[dict]:
    return [json.loads(x) for x in N2C_SUBMIT.read_text().splitlines() if x]


def probe_cases() -> list[tuple[str, bytes]]:
    golden_inner = _inner(GENTX_CONWAY.read_bytes())
    cases = envelope_cases(golden_inner)
    cases += [(name, gentx(raw)) for name, raw in tx_cases()]
    cases += [
        (f"n2c frame: {r['label']}", gentx(bytes.fromhex(r["cbor"]))) for r in n2c_submit_rows()
    ]
    return cases


def _inner(gentx_bytes: bytes) -> bytes:
    """The tag-24 contents of a well-formed ``[6, tag24(bytes)]`` (Haskell-written)."""
    from vibe.cardano.testing.tx_walk import _bytes

    assert gentx_bytes[:4] == b"\x82\x06\xd8\x18", gentx_bytes[:4].hex()
    return _bytes(gentx_bytes, 4)


# --- the mutation corpus -----------------------------------------------------------


def mutation_bases() -> list[tuple[str, bytes]]:
    """The Haskell-written Conway transactions the mutations start from (fixed choice)."""
    bases = [("GenTx_Conway golden", _inner(GENTX_CONWAY.read_bytes()))]
    bases.append(("conway tx.cbor golden", CONWAY_TX_GOLDEN.read_bytes()))
    for r in n2c_submit_rows():
        if r["label"] in ("control_valid", "control_flip"):
            bases.append((f"n2c {r['label']}", bytes.fromhex(r["cbor"])))
    accepted = [json.loads(x) for x in APPLY_TX.read_text().splitlines() if x]
    accepted = [r for r in accepted if r["accepted"]]
    bases += [(f"apply_tx {r['n']}", bytes.fromhex(r["cbor"])) for r in accepted[::22]]
    chunk = list(_chunk_txs())
    bases += [(f"preview tx {i}", raw) for i, raw in enumerate(chunk) if i % 42 == 0]
    return bases


def _byte_strings(buf: bytes, pos: int = 0) -> list[tuple[int, int, int]]:
    """``(item start, payload start, payload end)`` of every definite byte string in the
    item at ``pos``, outermost first.
    """
    from vibe.cardano.testing.tx_walk import _head

    out: list[tuple[int, int, int]] = []
    stack = [1]
    while stack:
        if stack[-1] == 0:
            stack.pop()
            continue
        if stack[-1] < 0 and buf[pos] == 0xFF:
            pos += 1
            stack.pop()
            continue
        if stack[-1] > 0:
            stack[-1] -= 1
        start = pos
        major, arg, pos = _head(buf, pos)
        if major == 2 and arg is not None:
            out.append((start, pos, pos + arg))
            pos += arg
        elif major in (2, 3) and arg is None:
            stack.append(-1)
        elif major == 3:
            pos += arg  # type: ignore[operator]
        elif major == 4:
            stack.append(-1 if arg is None else arg)
        elif major == 5:
            stack.append(-1 if arg is None else 2 * arg)
        elif major == 6:
            stack.append(1)
    return out


def vkey_witnesses(raw: bytes) -> list[tuple[tuple[int, int, int], tuple[int, int, int]]]:
    """The (vkey, signature) byte strings of each vkey witness (witness-set key 0)."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _uint

    parts, _ = _items(raw, 0)
    out = []
    for k, v in _pairs(raw, parts[1]):
        if raw[k] >> 5 != 0 or _uint(raw, k) != 0:
            continue
        for w in _items(raw, v)[0]:
            strings = _byte_strings(raw, w)
            if len(strings) == 2:
                out.append((strings[0], strings[1]))
    return out


def _resize(raw: bytes, item: tuple[int, int, int], delta: int, fill: int) -> bytes:
    """The byte string ``item`` of ``raw`` with ``delta`` bytes cut (< 0) or appended."""
    start, a, b = item
    payload = raw[a:b]
    payload = payload[: len(payload) + delta] if delta < 0 else payload + bytes([fill]) * delta
    return raw[:start] + bstr(payload) + raw[b:]


def mutations(
    seed_bases: list[tuple[str, bytes]], n: int = MUTATIONS
) -> list[tuple[str, int, bytes]]:
    """``n`` distinct mutated ``GenTx`` byte strings ``(name, base index, bytes)``.

    Drawn by Hypothesis from :data:`SEED` (``@seed``; see
    ``conway_tx_vectors.mutations`` for why the tests read the frozen patches).
    """
    from hypothesis import HealthCheck, Phase, given, seed, settings
    from hypothesis import strategies as st

    found: dict[bytes, tuple[str, int]] = {}
    with_wits = [i for i, (_, raw) in enumerate(seed_bases) if vkey_witnesses(raw)]
    with_strings = [i for i, (_, raw) in enumerate(seed_bases) if _byte_strings(raw)]
    inner_ops = (
        *("short sig",) * 6,
        "long sig",
        "short vkey",
        "long vkey",
        "short bytes",
        "long bytes",
        "truncate inner",
        "trailing inner",
        "flip inner",
        "tx head",
    )
    envelope_ops = (
        "tag",
        "tag non-minimal",
        "no tag",
        "tag 24 over non-bytes",
        "indefinite bytes",
        "bytes head",
        "index",
        "ns head",
        "trailing outer",
        "truncate outer",
        "flip outer",
    )

    @seed(SEED)
    @settings(
        database=None,
        max_examples=3 * n,
        phases=[Phase.generate],
        suppress_health_check=list(HealthCheck),
        deadline=None,
    )
    @given(st.data())
    def draw(data: st.DataObject) -> None:
        kind = data.draw(st.sampled_from(("inner", "inner", "envelope")))
        op = data.draw(st.sampled_from(inner_ops if kind == "inner" else envelope_ops))
        pool = (
            with_wits
            if op in ("short sig", "long sig", "short vkey", "long vkey")
            else with_strings
            if op in ("short bytes", "long bytes")
            else None
        )
        base = data.draw(st.sampled_from(pool) if pool else st.integers(0, len(seed_bases) - 1))
        name, raw = seed_bases[base]
        inner, what = raw, op
        outer: bytes | None = None
        if op in ("short sig", "long sig", "short vkey", "long vkey"):
            wits = vkey_witnesses(raw)
            w = data.draw(st.integers(0, len(wits) - 1))
            item = wits[w][1 if "sig" in op else 0]
            size = data.draw(st.integers(1, 3 if op.startswith("long") else 32))
            delta = size if op.startswith("long") else -size
            inner = _resize(raw, item, delta, data.draw(st.integers(0, 255)))
            what = f"{op} witness {w} by {size}"
        elif op in ("short bytes", "long bytes"):
            strings = _byte_strings(raw)
            i = data.draw(st.integers(0, len(strings) - 1))
            size = data.draw(st.integers(1, 4))
            delta = size if op == "long bytes" else -min(size, strings[i][2] - strings[i][1])
            inner = _resize(raw, strings[i], delta, data.draw(st.integers(0, 255)))
            what = f"{op} string {i} by {abs(delta)}"
        elif op == "truncate inner":
            i = data.draw(st.integers(0, len(raw) - 1))
            inner, what = raw[:i], f"truncate inner at {i}"
        elif op == "trailing inner":
            extra = data.draw(st.sampled_from((b"\x00", NULL, b"\xff", b"\x80", raw[:1])))
            inner, what = raw + extra, f"trailing inner {extra.hex()}"
        elif op == "flip inner":
            i = data.draw(st.integers(0, len(raw) - 1))
            bit = data.draw(st.integers(0, 7))
            inner = raw[:i] + bytes([raw[i] ^ (1 << bit)]) + raw[i + 1 :]
            what = f"flip inner {i} bit {bit}"
        elif op == "tx head":
            from vibe.cardano.testing.tx_walk import _items, _skip

            parts, _ = _items(raw, 0)
            items = [raw[p : _skip(raw, p)] for p in parts]
            form = data.draw(
                st.sampled_from(("drop flag", "head 3", "head 5", "indefinite", "flag false"))
            )
            if form == "drop flag" and len(items) == 4:
                items.pop(2)
            elif form == "head 3" and len(items) == 4:
                items.pop()
            elif form == "head 5":
                items.append(NULL)
            elif form == "flag false" and len(items) == 4:
                items[2] = FALSE
            joined = b"".join(items)
            inner = (
                (b"\x9f" + joined + b"\xff")
                if form == "indefinite"
                else head(4, len(items)) + joined
            )
            what = f"tx {form}"
        elif op == "tag":
            t = data.draw(st.sampled_from((0, 2, 23, 25, 26, 30, 258, 55799)))
            outer, what = ns(uint(6), head(6, t) + bstr(raw)), f"tag {t}"
        elif op == "tag non-minimal":
            form = data.draw(
                st.sampled_from(
                    (b"\xd9\x00\x18", b"\xda\x00\x00\x00\x18", b"\xdb" + (24).to_bytes(8, "big"))
                )
            )
            outer, what = ns(uint(6), form + bstr(raw)), f"tag 24 as {form.hex()}"
        elif op == "no tag":
            form = data.draw(st.sampled_from(("bytes", "tx")))
            outer = ns(uint(6), bstr(raw) if form == "bytes" else raw)
            what = f"no tag, {form}"
        elif op == "tag 24 over non-bytes":
            form = data.draw(st.sampled_from(("tx", "text", "int", "null")))
            payload = {"tx": raw, "text": head(3, 1) + b"a", "int": uint(0), "null": NULL}[form]
            outer, what = ns(uint(6), b"\xd8\x18" + payload), f"tag 24 over {form}"
        elif op == "indefinite bytes":
            cuts = data.draw(st.lists(st.integers(0, len(raw)), max_size=4))
            outer, what = (
                ns(uint(6), b"\xd8\x18" + _chunked(raw, cuts)),
                f"indefinite bytes cut {sorted(set(cuts))}",
            )
        elif op == "bytes head":
            width = data.draw(st.sampled_from((1, 2, 4, 8)))
            if width == 1 and len(raw) > 255:
                width = 2
            outer = ns(uint(6), b"\xd8\x18" + _bytes_head(len(raw), width) + raw)
            what = f"bytes head width {width}"
        elif op == "index":
            i = data.draw(
                st.sampled_from((0, 1, 2, 3, 4, 5, 7, 8, 9, 23, 24, 100, 255, 256, 65535))
            )
            enc = data.draw(st.sampled_from(("minimal", "non-minimal")))
            idx = uint(i) if enc == "minimal" or i >= 256 else b"\x19" + i.to_bytes(2, "big")
            outer, what = ns(idx, b"\xd8\x18" + bstr(raw)), f"index {i} {enc}"
        elif op == "ns head":
            form = data.draw(st.sampled_from(("1", "3", "indefinite", "non-minimal", "map")))
            t24 = b"\xd8\x18" + bstr(raw)
            outer = {
                "1": b"\x81" + uint(6),
                "3": b"\x83" + uint(6) + t24 + NULL,
                "indefinite": b"\x9f" + uint(6) + t24 + b"\xff",
                "non-minimal": b"\x98\x02" + uint(6) + t24,
                "map": b"\xa1" + uint(6) + t24,
            }[form]
            what = f"NS head {form}"
        elif op == "trailing outer":
            extra = data.draw(st.sampled_from((b"\x00", NULL, b"\xff", gentx(raw)[:3])))
            outer, what = gentx(raw) + extra, f"trailing outer {extra.hex()}"
        elif op == "truncate outer":
            full = gentx(raw)
            i = data.draw(st.integers(0, len(full) - 1))
            outer, what = full[:i], f"truncate outer at {i}"
        else:  # flip outer: inside the envelope bytes only (the first 6 bytes)
            full = gentx(raw)
            i = data.draw(st.integers(0, min(6, len(full) - 1)))
            bit = data.draw(st.integers(0, 7))
            outer = full[:i] + bytes([full[i] ^ (1 << bit)]) + full[i + 1 :]
            what = f"flip outer {i} bit {bit}"
        mutated = gentx(inner) if outer is None else outer
        if mutated not in found and mutated != gentx(raw):
            found[mutated] = (f"{name}: {what}", base)

    draw()
    out = [(nm, base, raw) for raw, (nm, base) in found.items()][:n]
    if len(out) < n:
        raise RuntimeError(f"only {len(out)} distinct mutations drawn")
    return out


# --- asking the oracle -------------------------------------------------------------

_FAILURE = re.compile(r'DeserialiseFailure (\d+) "', re.S)


def _answer(oracle: SubprocessLedgerOracle, kind: str, raw: bytes) -> dict:
    a = oracle.decode_detailed(kind, raw)  # type: ignore[arg-type]
    row: dict[str, object] = {"ok": a.ok}
    if a.ok:
        assert a.hash is not None
        row["era_index"] = a.era_index
        row["txid"] = a.hash.hex()
    else:
        row["error"] = a.error
        m = _FAILURE.search(a.error or "")
        if m:
            row["offset"] = int(m.group(1))
    return row


def _reencode(oracle: SubprocessLedgerOracle, raw: bytes) -> bytes:
    """The bytes Haskell writes back for the Conway transaction inside an accepted GenTx."""
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.serialization.cardano_block import decode_serialised
    from vibe.cardano.serialization.ns import decode_ns

    _, inner = decode_full(
        0, "GenTx", lambda d: decode_ns(d, lambda _i, d: decode_serialised(d)), raw
    )
    a = oracle.decode_detailed("tx", inner, era="conway", protocol_version=(9, 0))
    assert a.ok and a.canonical_reencode is not None, a.error
    return a.canonical_reencode


def ask(oracle: SubprocessLedgerOracle, raw: bytes, compact: bool) -> dict:
    """The N2N answer, the N2C answer, and for an accepted Conway row the re-encoding."""
    n2n = _answer(oracle, "gentx", raw)
    n2c = _answer(oracle, "n2c-gentx", raw)
    row: dict[str, object] = {"n2n": n2n, "n2c": n2c}
    if n2n["ok"] and n2n["era_index"] == CONWAY:
        re_ = _reencode(oracle, raw)
        if compact:
            row["reencode_len"] = len(re_)
            row["reencode_blake2b"] = hashlib.blake2b(re_, digest_size=32).hexdigest()
        else:
            row["reencode"] = re_.hex()
    return row


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    out: list[dict] = []
    for name, raw in probe_cases():
        out.append(
            {"group": "probe", "name": name, "cbor": raw.hex(), "haskell": ask(oracle, raw, False)}
        )
    bases = mutation_bases()
    for name, base, raw in mutations(bases):
        out.append(
            {
                "group": "mutation",
                "name": name,
                "base": base,
                "patch": patch_of(gentx(bases[base][1]), raw),
                "haskell": ask(oracle, raw, True),
            }
        )
    for i, r in enumerate(out):
        r["case"] = i
    return out


def base_digests() -> list[list[str]]:
    return [[n, hashlib.blake2b(raw, digest_size=32).hexdigest()] for n, raw in mutation_bases()]


def mutated_bytes(row: dict, bases: list[bytes]) -> bytes:
    """A mutation row's ``GenTx`` bytes from its base transaction and patch."""
    return apply_patch(gentx(bases[row["base"]]), row["patch"])


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        rows = run(oracle)
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "rows": len(rows),
            "probes": sum(r["group"] == "probe" for r in rows),
            "mutations": sum(r["group"] == "mutation" for r in rows),
            "mutation_bases": base_digests(),
            "accepted": sum(bool(r["haskell"]["n2n"]["ok"]) for r in rows),
            "regenerate": "python -m vibe.tools.oracle.gentx_vectors",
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
