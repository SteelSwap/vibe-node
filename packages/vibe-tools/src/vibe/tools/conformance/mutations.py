"""Seeded CBOR mutations of Conway transactions for the tx differential (module m7.0.9).

Every mutation takes a transaction cardano-cli 11.2.4 built and signed (the
m7.0.10 corpus, ``tests/conformance/vectors/ledger/apply_tx.jsonl``) and
changes its bytes in one place, so the same bytes can go to the Haskell
ledger oracle and to vibe (:mod:`vibe.tools.conformance.txdiff`). Nothing is
re-signed here: the devnet keys exist only on the devnet host for one run,
so a mutation either leaves the body's bytes as they were (the TxId and the
signatures still hold) or changes them, and then Haskell also reports the
broken witnesses. :attr:`Mutation.body_changed` says which.

The short-signature class comes first: a vkey witness signature of 63 or 65
bytes and a vkey of 31 or 33 bytes, which Haskell's decoder refuses
(``WitVKey``'s ``decodeSignedDSIGN``/``decodeVerKeyDSIGN`` are fixed-size
reads: vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Keys/WitVKey.hs:106-110).
Then the structural cases the Conway decoders check (duplicate map keys,
trailing bytes, empty sets with and without tag 258, indefinite containers,
non-minimal integers, the is-valid flag, 3- and 5-element transactions, a
31-byte pool metadata hash, a negative fee) and ledger cases that need no
re-signing (wrong network, double spend, missing input, TTL and validity
start edges, an oversize transaction at and over ``maxTxSize``, an
out-of-range redeemer index). Haskell decides which of them decode; the
frozen verdicts record what it said.

Bytes are edited in a byte-exact item tree (:class:`Item`): every item keeps
its head as written, so whatever a mutation does not touch re-encodes to the
original bytes (cborg's ``Term`` and vibe's
:class:`vibe.cardano.binary.term.Term` drop the head widths and so cannot do
this). Determinism (Antithesis): a case depends only on the seed, the kind
and its index, through :func:`case_rng` (``random.Random`` of a SHA-256 of
the three); no clock, no global random state.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

__all__ = [
    "MUTATIONS",
    "Item",
    "Mutation",
    "MutationContext",
    "MutationError",
    "array",
    "bstr",
    "case_rng",
    "cbor_head",
    "encode",
    "mutate",
    "parse",
    "tag",
    "text",
    "uint",
]

_BREAK = 0xFF
#: CBOR tag 258: a set (CIP-0021 / the ledger's ``setTag``, cardano-ledger-binary
#: Cardano/Ledger/Binary/Decoding/Decoder.hs:893-894, which ``encodeSet`` writes,
#: Encoding/Encoder.hs:479-491).
SET_TAG = 258


class MutationError(ValueError):
    """The bytes are not well-formed CBOR, or a mutation does not apply to this transaction."""


# ---------------------------------------------------------------------------
# A byte-exact CBOR item tree
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Item:
    """One CBOR data item, kept as written.

    ``head`` is the initial byte and argument bytes exactly as on the wire
    (non-minimal widths included); ``arg`` is the argument (``None`` for an
    indefinite item). ``payload`` holds a definite string's content.
    ``children`` holds an array's elements, a map's keys and values
    interleaved, a tag's one item, or an indefinite string's chunks. An
    indefinite item is closed by a break byte after its children.
    """

    major: int
    head: bytes
    arg: int | None
    payload: bytes = b""
    children: list[Item] = field(default_factory=list)

    @property
    def indefinite(self) -> bool:
        """True for an indefinite-length string, array or map."""
        return self.arg is None and self.major in (2, 3, 4, 5)

    def pairs(self) -> list[tuple[Item, Item]]:
        """A map's ``(key, value)`` pairs in wire order."""
        if self.major != 5:
            raise MutationError("not a map")
        c = self.children
        return [(c[i], c[i + 1]) for i in range(0, len(c), 2)]


def cbor_head(major: int, n: int, width: int | None = None) -> bytes:
    """The head of ``major`` with argument ``n``: minimal, or in ``width`` argument bytes."""
    if width is None:
        width = 0 if n < 24 else 1 if n < 1 << 8 else 2 if n < 1 << 16 else 4 if n < 1 << 32 else 8
    if width == 0:
        if n >= 24:
            raise MutationError(f"{n} does not fit in the initial byte")
        return bytes([major << 5 | n])
    info = {1: 24, 2: 25, 4: 26, 8: 27}[width]
    return bytes([major << 5 | info]) + n.to_bytes(width, "big")


def parse(data: bytes) -> Item:
    """Parse one CBOR item that spans all of ``data``."""
    item, end = _parse(data, 0)
    if end != len(data):
        raise MutationError(f"{len(data) - end} trailing bytes")
    return item


def _parse(buf: bytes, pos: int) -> tuple[Item, int]:
    if pos >= len(buf):
        raise MutationError("truncated CBOR")
    start = pos
    ib = buf[pos]
    major, info = ib >> 5, ib & 0x1F
    pos += 1
    arg: int | None
    if info < 24:
        arg = info
    elif info in (24, 25, 26, 27):
        width = 1 << (info - 24)
        if pos + width > len(buf):
            raise MutationError("truncated head")
        arg = int.from_bytes(buf[pos : pos + width], "big")
        pos += width
    elif info == 31 and major in (2, 3, 4, 5):
        arg = None
    else:
        raise MutationError(f"unsupported initial byte {ib:#04x}")
    head = buf[start:pos]
    if major in (0, 1, 7):
        return Item(major, head, arg), pos
    if major in (2, 3):
        if arg is None:
            chunks: list[Item] = []
            while buf[pos] != _BREAK:
                chunk, pos = _parse(buf, pos)
                chunks.append(chunk)
            return Item(major, head, None, children=chunks), pos + 1
        if pos + arg > len(buf):
            raise MutationError("truncated string")
        return Item(major, head, arg, payload=buf[pos : pos + arg]), pos + arg
    if major == 6:
        child, pos = _parse(buf, pos)
        return Item(major, head, arg, children=[child]), pos
    children: list[Item] = []
    if arg is None:
        while pos < len(buf) and buf[pos] != _BREAK:
            child, pos = _parse(buf, pos)
            children.append(child)
        if pos >= len(buf):
            raise MutationError("unterminated indefinite container")
        return Item(major, head, None, children=children), pos + 1
    for _ in range(arg * (2 if major == 5 else 1)):
        child, pos = _parse(buf, pos)
        children.append(child)
    return Item(major, head, arg, children=children), pos


def encode(item: Item) -> bytes:
    """The item's bytes: its head, then its payload or children, then a break if indefinite."""
    out = bytearray(item.head)
    out += item.payload
    for c in item.children:
        out += encode(c)
    if item.indefinite:
        out.append(_BREAK)
    return bytes(out)


def uint(n: int, width: int | None = None) -> Item:
    """An unsigned integer (major 0), minimal unless ``width`` argument bytes are asked for."""
    return Item(0, cbor_head(0, n, width), n)


def nint(n: int) -> Item:
    """A negative integer ``n < 0`` (major 1, argument ``-1 - n``)."""
    return Item(1, cbor_head(1, -1 - n), -1 - n)


def bstr(b: bytes) -> Item:
    """A definite byte string."""
    return Item(2, cbor_head(2, len(b)), len(b), payload=b)


def text(s: str) -> Item:
    """A definite text string."""
    raw = s.encode()
    return Item(3, cbor_head(3, len(raw)), len(raw), payload=raw)


def array(items: Sequence[Item], *, indefinite: bool = False) -> Item:
    """An array, definite (minimal head) or indefinite."""
    if indefinite:
        return Item(4, b"\x9f", None, children=list(items))
    return Item(4, cbor_head(4, len(items)), len(items), children=list(items))


def cmap(pairs: Sequence[tuple[Item, Item]], *, indefinite: bool = False) -> Item:
    """A map from ``(key, value)`` pairs, definite (minimal head) or indefinite."""
    flat = [x for kv in pairs for x in kv]
    if indefinite:
        return Item(5, b"\xbf", None, children=flat)
    return Item(5, cbor_head(5, len(pairs)), len(pairs), children=flat)


def tag(t: int, child: Item) -> Item:
    """A tagged item."""
    return Item(6, cbor_head(6, t), t, children=[child])


def simple(byte: int) -> Item:
    """A major-7 item with an inline value: ``0xf4`` false, ``0xf5`` true, ``0xf6`` null."""
    return Item(7, bytes([byte]), byte & 0x1F)


def _recount(item: Item) -> None:
    """Rewrite a definite container's head (minimal) after its children changed."""
    if item.indefinite:
        return
    n = len(item.children) // 2 if item.major == 5 else len(item.children)
    item.head = cbor_head(item.major, n)
    item.arg = n


def _to_indefinite(item: Item) -> None:
    if item.major not in (4, 5):
        raise MutationError("not a container")
    item.head = bytes([item.major << 5 | 31])
    item.arg = None


# ---------------------------------------------------------------------------
# Transaction navigation: [body, wits, is_valid, aux_data]
# (Alonzo/Tx.hs:577-604 under Conway/Tx.hs:152-153)
# ---------------------------------------------------------------------------


def _uint_value(item: Item) -> int | None:
    return item.arg if item.major == 0 else None


def map_get(m: Item, key: int) -> Item | None:
    """The value at unsigned-integer key ``key`` (first occurrence)."""
    for k, v in m.pairs():
        if _uint_value(k) == key:
            return v
    return None


def map_set(m: Item, key: int, value: Item) -> None:
    """Replace the value at ``key``, or append the pair; the head is recounted."""
    c = m.children
    for i in range(0, len(c), 2):
        if _uint_value(c[i]) == key:
            c[i + 1] = value
            return
    c += [uint(key), value]
    _recount(m)


def _untag(item: Item) -> Item:
    """The set's array, inside tag 258 or bare."""
    return item.children[0] if item.major == 6 and item.arg == SET_TAG else item


def _tx(top: Item) -> tuple[Item, Item]:
    if top.major != 4 or len(top.children) < 2:
        raise MutationError("not a transaction array")
    body, wits = top.children[0], top.children[1]
    if body.major != 5 or wits.major != 5:
        raise MutationError("body or witness set is not a map")
    return body, wits


def _vkey_witnesses(wits: Item) -> list[Item]:
    vk = map_get(wits, 0)
    if vk is None:
        raise MutationError("no vkey witnesses")
    ws = _untag(vk).children
    if not ws:
        raise MutationError("no vkey witnesses")
    return ws


# ---------------------------------------------------------------------------
# The mutations
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MutationContext:
    """What some mutations need to know about the ledger the case is judged against.

    ``mempool_slot`` is the slot the mempool ticked to (``S + 1``);
    ``max_tx_size`` is ``ppMaxTxSize``; ``network_id`` the ledger's network
    as the body field and address headers encode it (0 ``Testnet``, 1
    ``Mainnet``; cardano-ledger-core Cardano/Ledger/BaseTypes.hs ``Network``).
    """

    mempool_slot: int
    max_tx_size: int
    network_id: int


@dataclass(frozen=True, slots=True)
class Mutation:
    """One mutation kind.

    ``group`` is ``"short-signature"``, ``"structure"`` (what the decoders
    check) or ``"ledger"`` (bytes that should decode, judged by the rules);
    Haskell's verdict, not the group, decides the stage. ``body_changed``:
    the body's bytes change, so the TxId and every signature no longer match.
    ``haskell`` names the Haskell code that decides the case.
    """

    kind: str
    group: str
    body_changed: bool
    haskell: str
    apply: Callable[[Item, random.Random, MutationContext], None]


def _sig(delta: int) -> Callable[[Item, random.Random, MutationContext], None]:
    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        _, wits = _tx(top)
        w = rng.choice(_vkey_witnesses(wits))
        sig = w.children[1].payload
        w.children[1] = bstr(sig[:-1] if delta < 0 else sig + bytes([rng.randrange(256)]))

    return go


def _vkey(delta: int) -> Callable[[Item, random.Random, MutationContext], None]:
    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        _, wits = _tx(top)
        w = rng.choice(_vkey_witnesses(wits))
        vk = w.children[0].payload
        w.children[0] = bstr(vk[:-1] if delta < 0 else vk + bytes([rng.randrange(256)]))

    return go


def _dup_key(which: int, key: int) -> Callable[[Item, random.Random, MutationContext], None]:
    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        m = _tx(top)[which]
        v = map_get(m, key)
        if v is None:
            raise MutationError(f"no key {key}")
        m.children += [uint(key), parse(encode(v))]
        _recount(m)

    return go


def _trailing(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    # Applied to the bytes by ``mutate``: a marker that is never called.
    raise AssertionError("trailing_byte is applied to the encoded bytes")


def _set_body(key: int, make: Callable[[MutationContext, random.Random], Item]):
    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        body, _ = _tx(top)
        map_set(body, key, make(ctx, rng))

    return go


def _empty_vkey_wits(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    _, wits = _tx(top)
    map_set(wits, 0, tag(SET_TAG, array([])))


def _untag_inputs(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    body, _ = _tx(top)
    ins = map_get(body, 0)
    if ins is None or ins.major != 6:
        raise MutationError("inputs are not tagged")
    map_set(body, 0, ins.children[0])


def _indef(path: str) -> Callable[[Item, random.Random, MutationContext], None]:
    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        body, wits = _tx(top)
        if path == "tx":
            _to_indefinite(top)
        elif path == "body":
            _to_indefinite(body)
        elif path == "inputs":
            ins = map_get(body, 0)
            assert ins is not None
            _to_indefinite(_untag(ins))
        elif path == "wits":
            _to_indefinite(wits)
            vk = map_get(wits, 0)
            if vk is not None:
                _to_indefinite(_untag(vk))
        else:
            raise AssertionError(path)

    return go


def _nonminimal_fee(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    body, _ = _tx(top)
    fee = map_get(body, 2)
    assert fee is not None and fee.arg is not None
    map_set(body, 2, uint(fee.arg, width=8))


def _nonminimal_wits_key(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    _, wits = _tx(top)
    for i in range(0, len(wits.children), 2):
        if _uint_value(wits.children[i]) == 0:
            wits.children[i] = uint(0, width=1)
            return
    raise MutationError("no vkey witnesses")


def _nonminimal_wits_len(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    _, wits = _tx(top)
    if wits.indefinite or wits.arg is None:
        raise MutationError("indefinite witness set")
    wits.head = cbor_head(5, wits.arg, width=2)


def _is_valid(byte: int | None) -> Callable[[Item, random.Random, MutationContext], None]:
    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        if len(top.children) != 4:
            raise MutationError("no is-valid flag")
        top.children[2] = uint(1) if byte is None else simple(byte)

    return go


def _tx_len(n: int) -> Callable[[Item, random.Random, MutationContext], None]:
    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        if len(top.children) != 4:
            raise MutationError("not a 4-element transaction")
        if n == 5:
            top.children.append(simple(0xF6))
        else:
            del top.children[2]
        _recount(top)

    return go


def _pool_registration(hash_len: int) -> Callable[[MutationContext, random.Random], Item]:
    """``[3, operator, vrf_keyhash, pledge, cost, margin, reward_account, owners, relays, metadata]``.

    Conway's ``RegPoolTxCert`` (the ``PoolParams`` fields, cardano-ledger
    Cardano/Ledger/PoolParams.hs ``EncCBORGroup``); ``PoolMetadata`` is
    ``[url, hash]`` with a 32-byte hash.
    """

    def make(ctx: MutationContext, rng: random.Random) -> Item:
        operator = rng.randbytes(28)
        reward = bytes([0xE0 | ctx.network_id]) + rng.randbytes(28)
        cert = array(
            [
                uint(3),
                bstr(operator),
                bstr(rng.randbytes(32)),
                uint(1_000_000),
                uint(340_000_000),
                tag(30, array([uint(1), uint(10)])),
                bstr(reward),
                tag(SET_TAG, array([bstr(operator)])),
                array([]),
                array([text("https://example.com/pool.json"), bstr(rng.randbytes(hash_len))]),
            ]
        )
        return tag(SET_TAG, array([cert]))

    return make


def _fee_negative(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    body, _ = _tx(top)
    map_set(body, 2, nint(-1))


def _network_id(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    body, _ = _tx(top)
    map_set(body, 15, uint(1 - ctx.network_id))


def _output_network(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    body, _ = _tx(top)
    outs = map_get(body, 1)
    if outs is None or not outs.children:
        raise MutationError("no outputs")
    out = rng.choice(outs.children)
    addr = out.children[0] if out.major == 4 else map_get(out, 0)
    assert addr is not None and addr.major == 2
    raw = bytearray(addr.payload)
    raw[0] = (raw[0] & 0xF0) | (1 - ctx.network_id)
    new = bstr(bytes(raw))
    if out.major == 4:
        out.children[0] = new
    else:
        map_set(out, 0, new)


def _inputs(top: Item) -> Item:
    body, _ = _tx(top)
    ins = map_get(body, 0)
    if ins is None or not _untag(ins).children:
        raise MutationError("no inputs")
    return _untag(ins)


def _dup_input(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    ins = _inputs(top)
    ins.children.append(parse(encode(rng.choice(ins.children))))
    _recount(ins)


def _missing_input(top: Item, rng: random.Random, ctx: MutationContext) -> None:
    ins = _inputs(top)
    i = rng.randrange(len(ins.children))
    ins.children[i].children[0] = bstr(rng.randbytes(32))


def _slot_field(key: int, offset: int):
    return _set_body(key, lambda ctx, rng: uint(ctx.mempool_slot + offset))


def _metadata(chunks: int, last: int, rng: random.Random) -> Item:
    """Shelley-form auxiliary data ``{674: [bytes .size 64, ...]}`` (metadatum strings are at most 64 bytes)."""
    fill = rng.randrange(256)  # one byte value: the content is irrelevant, the size is the case
    parts = [bstr(bytes([fill]) * 64) for _ in range(chunks)] + [bstr(bytes([fill]) * last)]
    return cmap([(uint(674), array(parts))])


def _oversize(excess: int) -> Callable[[Item, random.Random, MutationContext], None]:
    """Auxiliary data that makes the size ``max_tx_size + excess``.

    The size the limit checks is ``sizeAlonzoTxF``: ``[body, wits, aux]``
    without the is-valid flag (Alonzo/Tx.hs:377-385, 485-496), i.e. the
    transaction's length less the flag's one byte (the 4- and 3-element
    array heads are both one byte).
    """

    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        if len(top.children) != 4:
            raise MutationError("not a 4-element transaction")
        target = ctx.max_tx_size + excess + 1
        top.children[3] = simple(0xF6)
        room = target - (len(encode(top)) - 1)  # the bytes the aux data must take

        def size(chunks: int, last: int) -> int:
            # {674: [chunks x bytes(64), bytes(last)]}: map head, key 674
            # (0x19 0x02a2), array head, the full chunks, the last chunk.
            return 4 + len(cbor_head(4, chunks + 1)) + 66 * chunks + len(cbor_head(2, last)) + last

        for chunks in range(max(room // 66, 0), -1, -1):
            for last in range(64, -1, -1):
                if size(chunks, last) == room:
                    aux = _metadata(chunks, last, rng)
                    top.children[3] = aux
                    assert len(encode(top)) == target
                    return
        raise MutationError("no metadata reaches the target size")

    return go


def _redeemers(form: str) -> Callable[[Item, random.Random, MutationContext], None]:
    """A spend redeemer at index 99, out of range of the inputs.

    Conway's redeemers are a map ``{[tag, index] => [data, ex_units]}`` or
    the legacy list ``[[tag, index, data, ex_units]]``
    (Cardano/Ledger/Alonzo/TxWits.hs ``Redeemers`` ``DecCBOR``).
    """

    def go(top: Item, rng: random.Random, ctx: MutationContext) -> None:
        _, wits = _tx(top)
        units = array([uint(0), uint(0)])
        if form == "map":
            value = cmap([(array([uint(0), uint(99)]), array([uint(0), units]))])
        else:
            value = array([array([uint(0), uint(99), uint(0), units])])
        map_set(wits, 5, value)

    return go


_WITVKEY = "cardano-ledger-core Cardano/Ledger/Keys/WitVKey.hs:106-110 (decodeVerKeyDSIGN, decodeSignedDSIGN: fixed-size reads)"
_ALONZO_TX = "cardano-ledger-alonzo Cardano/Ledger/Alonzo/Tx.hs:577-604 (DecCBOR (Annotator (AlonzoTx l era)))"
_CONWAY_BODY = "cardano-ledger-conway Cardano/Ledger/Conway/TxBody/Internal.hs (DecCBOR ConwayTxBodyRaw, decodeSparse)"
_TXWITS = "cardano-ledger-alonzo Cardano/Ledger/Alonzo/TxWits.hs (DecCBOR (Annotator (AlonzoTxWitsRaw era)))"
_SETS = "cardano-ledger-binary Cardano/Ledger/Binary/Decoding/Decoder.hs (decodeSetLikeEnforceNoDuplicates, allowTag setTag)"
_LEDGER = "cardano-ledger-conway Cardano/Ledger/Conway/Rules (LEDGER, UTXOW, UTXO); Shelley/API/Mempool.hs:363-456"
_FULL = "cardano-ledger-binary Cardano/Ledger/Binary/Decoding.hs:171-179 (decodeFullAnnotator: Leftover)"
_SIZE = "ouroboros-consensus-cardano Shelley/Ledger/Mempool.hs (txMeasure: TxSizeTooBig, Alonzo/Tx.hs:377-385)"
_CERTS = "cardano-ledger-core Cardano/Ledger/PoolParams.hs (PoolMetadata: [url, hash32])"

MUTATIONS: Mapping[str, Mutation] = {
    m.kind: m
    for m in (
        Mutation("sig_63", "short-signature", False, _WITVKEY, _sig(-1)),
        Mutation("sig_65", "short-signature", False, _WITVKEY, _sig(+1)),
        Mutation("vkey_31", "short-signature", False, _WITVKEY, _vkey(-1)),
        Mutation("vkey_33", "short-signature", False, _WITVKEY, _vkey(+1)),
        Mutation("dup_key_body", "structure", True, _CONWAY_BODY, _dup_key(0, 2)),
        Mutation("dup_key_wits", "structure", False, _TXWITS, _dup_key(1, 0)),
        Mutation("trailing_byte", "structure", False, _FULL, _trailing),
        Mutation(
            "empty_certs_tagged",
            "structure",
            True,
            _SETS,
            _set_body(4, lambda ctx, rng: tag(SET_TAG, array([]))),
        ),
        Mutation(
            "empty_certs_untagged", "structure", True, _SETS, _set_body(4, lambda c, r: array([]))
        ),
        Mutation("empty_vkey_wits_tagged", "structure", False, _SETS, _empty_vkey_wits),
        Mutation("untagged_inputs", "structure", True, _SETS, _untag_inputs),
        Mutation("indef_tx", "structure", False, _ALONZO_TX, _indef("tx")),
        Mutation("indef_body", "structure", True, _CONWAY_BODY, _indef("body")),
        Mutation("indef_inputs", "structure", True, _SETS, _indef("inputs")),
        Mutation("indef_wits", "structure", False, _TXWITS, _indef("wits")),
        Mutation("nonminimal_fee", "structure", True, _CONWAY_BODY, _nonminimal_fee),
        Mutation("nonminimal_wits_key", "structure", False, _TXWITS, _nonminimal_wits_key),
        Mutation("nonminimal_wits_len", "structure", False, _TXWITS, _nonminimal_wits_len),
        Mutation("is_valid_int", "structure", False, _ALONZO_TX, _is_valid(None)),
        Mutation("is_valid_false", "ledger", False, _ALONZO_TX, _is_valid(0xF4)),
        Mutation("tx_3_elements", "structure", False, _ALONZO_TX, _tx_len(3)),
        Mutation("tx_5_elements", "structure", False, _ALONZO_TX, _tx_len(5)),
        Mutation(
            "pool_metadata_hash_31",
            "structure",
            True,
            _CERTS,
            _set_body(4, _pool_registration(31)),
        ),
        Mutation(
            "pool_metadata_hash_32", "ledger", True, _CERTS, _set_body(4, _pool_registration(32))
        ),
        Mutation("fee_negative", "structure", True, _CONWAY_BODY, _fee_negative),
        Mutation("network_id_wrong", "ledger", True, _LEDGER, _network_id),
        Mutation("output_network_wrong", "ledger", True, _LEDGER, _output_network),
        Mutation("dup_input", "ledger", True, _SETS, _dup_input),
        Mutation("missing_input", "ledger", True, _LEDGER, _missing_input),
        Mutation("ttl_at_slot", "ledger", True, _LEDGER, _slot_field(3, 0)),
        Mutation("ttl_after_slot", "ledger", True, _LEDGER, _slot_field(3, 1)),
        Mutation("start_at_slot", "ledger", True, _LEDGER, _slot_field(8, 0)),
        Mutation("start_after_slot", "ledger", True, _LEDGER, _slot_field(8, 1)),
        Mutation("oversize_at_limit", "ledger", False, _SIZE, _oversize(0)),
        Mutation("oversize_over_limit", "ledger", False, _SIZE, _oversize(1)),
        Mutation("redeemer_index_oob_map", "ledger", False, _TXWITS, _redeemers("map")),
        Mutation("redeemer_index_oob_list", "ledger", False, _TXWITS, _redeemers("list")),
    )
}
"""Every mutation kind, short-signature class first."""


def case_rng(seed: int, kind: str, index: int) -> random.Random:
    """The random source of one case: ``random.Random`` of SHA-256(seed, kind, index)."""
    digest = hashlib.sha256(f"m7.0.9:{seed}:{kind}:{index}".encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


def mutate(tx: bytes, kind: str, rng: random.Random, ctx: MutationContext) -> bytes:
    """``tx`` with mutation ``kind`` applied; :class:`MutationError` if it does not apply."""
    if kind == "trailing_byte":
        return tx + bytes([rng.randrange(256)])
    top = parse(tx)
    MUTATIONS[kind].apply(top, rng, ctx)
    out = encode(top)
    if out == tx:
        raise MutationError(f"{kind} left the bytes unchanged")
    return out


def body_bytes(tx: bytes) -> bytes:
    """The body's bytes as written (what ``txIdTx`` hashes, Core.hs:671-672)."""
    return encode(_tx(parse(tx))[0])


def select_bases(bases: Iterable[int], seed: int, kind: str, count: int) -> list[int]:
    """``count`` base transactions for ``kind``, a seeded sample in corpus order."""
    pool = sorted(bases)
    rng = case_rng(seed, kind, -1)
    return sorted(rng.sample(pool, min(count, len(pool))))
