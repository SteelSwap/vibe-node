"""Generic structural CBOR mutators for the decode differential (module m7.0.8, G3).

:mod:`vibe.tools.conformance.mutations` holds hand-picked mutation kinds, each
aimed at one ledger rule. This module holds the generic ones the conformance
coverage audit asked for (section 4.1, "one seeded mutation differential"):
every edit of one CBOR item that a decoder can get wrong in either direction,
applied at every place it fits in a transaction (or any other CBOR value), so
the hand-picked rows become a generator.

The edits, by name (:data:`OPS`), on the byte-exact :class:`Item` tree of
:mod:`~vibe.tools.conformance.mutations` (whatever an edit does not touch keeps
its bytes, non-minimal heads included):

* ``del``, ``dup``, ``swap``: delete one array element or map entry, duplicate
  it in place (a duplicate map key, a repeated set element), or swap it with
  the next one (out-of-order map keys and set elements);
* ``flip_len``: definite to indefinite length or back, for arrays, maps and
  strings (an indefinite string gets one chunk, or two when it has two bytes);
* ``widen``: the item's head one width wider (``0x01`` to ``0x18 0x01``): a
  non-minimal integer, length or tag;
* ``bytes_plus``, ``bytes_minus``: a definite byte string one byte longer
  (``0x00`` appended) or shorter (last byte dropped): hashes, keys,
  signatures, addresses one byte off;
* ``untag``, ``retag_<t>``: drop tag 24, 258, 259 or 30, or replace it with
  another of the four;
* ``add258``: tag 258 around an untagged array (a list where only a set may
  carry the tag, or a set written without it);
* ``arity_plus``: one more element at the end of an array (``0x00``): a record
  of the wrong arity (``arity_minus`` is ``del`` of the last element);
* ``map_extra_key``: a map whose keys are all unsigned integers gets one more
  entry, its largest key plus one, value ``0x00``: an unknown field.

The era index of a hard-fork envelope (``[era, tag24(bytes)]``) is changed by
:func:`era_index_variants`.

Haskell decides what each edit means: nothing here predicts a verdict. The
Haskell decoders these edits probe are cardano-ledger-binary's
(``Cardano.Ledger.Binary.Decoding.Decoder``: ``decodeSetLikeEnforceNoDuplicates``,
``decodeMapLikeEnforceNoDuplicates``, ``decodeRecordNamed``, ``allowTag setTag``)
and each era's ``DecCBOR`` instances; the hard-fork envelope is
``decodeNS``/``unwrapCBORinCBOR`` (ouroboros-consensus
HardFork/Combinator/Serialisation/Common.hs, cardano-ledger-binary
``decodeNestedCborBytes``).

Determinism (Antithesis): :func:`sites` lists every edit in a fixed walk order;
:func:`select` picks a bounded, stratified subset with a ``random.Random``
seeded from SHA-256 of its label, so a case depends only on its inputs.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from vibe.tools.conformance.mutations import (
    Item,
    MutationError,
    cbor_head,
    encode,
    parse,
    tag,
    uint,
)

__all__ = [
    "OPS",
    "TAGS",
    "Site",
    "apply",
    "era_index_variants",
    "select",
    "sites",
]

#: The tags whose removal or replacement is probed: 24 (CBOR-in-CBOR), 258 (set),
#: 259 (Alonzo auxiliary data), 30 (rational).
TAGS: tuple[int, ...] = (24, 258, 259, 30)

#: Every edit name, in the fixed order :func:`select` takes them round-robin.
OPS: tuple[str, ...] = (
    "del",
    "dup",
    "swap",
    "flip_len",
    "widen",
    "bytes_plus",
    "bytes_minus",
    "untag",
    *(f"retag_{t}" for t in TAGS),
    "add258",
    "arity_plus",
    "map_extra_key",
)


@dataclass(frozen=True, slots=True)
class Site:
    """One edit: ``op`` at the item reached by ``path`` (child indices), on entry ``index``.

    ``index`` is the array element or map entry (pair) index for ``del``, ``dup`` and
    ``swap``, and ``-1`` for the edits of the item itself.
    """

    op: str
    path: tuple[int, ...]
    index: int = -1

    @property
    def label(self) -> str:
        """``op@path[:index]``, e.g. ``dup@0.1:2``."""
        p = ".".join(map(str, self.path)) or "root"
        return f"{self.op}@{p}" + (f":{self.index}" if self.index >= 0 else "")


def _entries(item: Item) -> int:
    return len(item.children) // 2 if item.major == 5 else len(item.children)


def _widenable(item: Item) -> bool:
    if item.major == 7 or item.arg is None:
        return False
    info = item.head[0] & 0x1F
    return info != 27  # already 8 argument bytes


def _walk(item: Item, path: tuple[int, ...]) -> Iterator[tuple[tuple[int, ...], Item]]:
    yield path, item
    if item.major in (2, 3):
        return  # an indefinite string's chunks are not edited one by one
    for i, c in enumerate(item.children):
        yield from _walk(c, (*path, i))


def sites(root: Item) -> list[Site]:
    """Every edit that applies to ``root`` and its descendants, in walk order."""
    out: list[Site] = []
    tagged: set[tuple[int, ...]] = set()
    for path, item in _walk(root, ()):
        if item.major == 6:
            tagged.add((*path, 0))
    for path, item in _walk(root, ()):
        if item.major in (4, 5):
            n = _entries(item)
            for i in range(n):
                out.append(Site("del", path, i))
                out.append(Site("dup", path, i))
                if i + 1 < n:
                    out.append(Site("swap", path, i))
        if item.major in (2, 3, 4, 5):
            out.append(Site("flip_len", path))
        if _widenable(item):
            out.append(Site("widen", path))
        if item.major == 2 and not item.indefinite:
            out.append(Site("bytes_plus", path))
            if item.arg:
                out.append(Site("bytes_minus", path))
        if item.major == 6 and item.arg in TAGS:
            out.append(Site("untag", path))
            out += [Site(f"retag_{t}", path) for t in TAGS if t != item.arg]
        if item.major == 4 and path not in tagged:
            out.append(Site("add258", path))
        if item.major == 4:
            out.append(Site("arity_plus", path))
        if item.major == 5 and all(k.major == 0 for k in item.children[0::2]):
            out.append(Site("map_extra_key", path))
    return out


def _at(root: Item, path: Sequence[int]) -> Item:
    item = root
    for i in path:
        item = item.children[i]
    return item


def _replace(root: Item, path: Sequence[int], new: Item) -> Item:
    if not path:
        return new
    _at(root, path[:-1]).children[path[-1]] = new
    return root


def _recount(item: Item) -> None:
    """A definite container's head after its children changed: minimal if it was, else
    the same width while the new count fits (only the count is meant to change).
    """
    if item.indefinite:
        return
    n = _entries(item)
    info = item.head[0] & 0x1F
    width = None
    if info >= 24 and n < 1 << (8 << (info - 24)):
        width = 1 << (info - 24)
    item.head = cbor_head(item.major, n, width)
    item.arg = n


def _widen(item: Item) -> None:
    info = item.head[0] & 0x1F
    width = 0 if info < 24 else 1 << (info - 24)
    nxt = {0: 1, 1: 2, 2: 4, 4: 8}[width]
    assert item.arg is not None
    item.head = cbor_head(item.major, item.arg, nxt)


def _flip_len(item: Item) -> None:
    if item.major in (4, 5):
        if item.indefinite:
            n = _entries(item)
            item.head, item.arg = cbor_head(item.major, n), n
        else:
            item.head, item.arg = bytes([item.major << 5 | 31]), None
        return
    if item.indefinite:  # string: concatenate the chunks
        raw = b"".join(c.payload for c in item.children)
        item.head, item.arg = cbor_head(item.major, len(raw)), len(raw)
        item.payload, item.children = raw, []
        return
    raw = item.payload
    cut = len(raw) // 2 if len(raw) >= 2 else len(raw)
    parts = [raw[:cut], raw[cut:]] if 0 < cut < len(raw) else [raw]
    item.children = [
        Item(item.major, cbor_head(item.major, len(p)), len(p), payload=p) for p in parts
    ]
    item.head, item.arg, item.payload = bytes([item.major << 5 | 31]), None, b""


def apply(data: bytes, site: Site) -> bytes:
    """``data`` with ``site``'s edit applied; :class:`MutationError` if it changes nothing."""
    root = parse(data)
    item = _at(root, site.path)
    op = site.op
    if op in ("del", "dup", "swap"):
        k = 2 if item.major == 5 else 1
        lo = site.index * k
        entry = item.children[lo : lo + k]
        if op == "del":
            del item.children[lo : lo + k]
        elif op == "dup":
            item.children[lo + k : lo + k] = [parse(encode(c)) for c in entry]
        else:
            nxt = item.children[lo + k : lo + 2 * k]
            item.children[lo : lo + 2 * k] = nxt + entry
        _recount(item)
    elif op == "flip_len":
        _flip_len(item)
    elif op == "widen":
        _widen(item)
    elif op == "bytes_plus":
        item.payload += b"\x00"
        item.head, item.arg = cbor_head(2, len(item.payload)), len(item.payload)
    elif op == "bytes_minus":
        item.payload = item.payload[:-1]
        item.head, item.arg = cbor_head(2, len(item.payload)), len(item.payload)
    elif op == "untag":
        root = _replace(root, site.path, item.children[0])
    elif op.startswith("retag_"):
        t = int(op.removeprefix("retag_"))
        item.head, item.arg = cbor_head(6, t), t
    elif op == "add258":
        root = _replace(root, site.path, tag(258, item))
    elif op == "arity_plus":
        item.children.append(uint(0))
        _recount(item)
    elif op == "map_extra_key":
        keys = [k.arg or 0 for k in item.children[0::2]]
        item.children += [uint(max(keys, default=-1) + 1), uint(0)]
        _recount(item)
    else:
        raise MutationError(f"unknown op {op}")
    out = encode(root)
    if out == data:
        raise MutationError(f"{site.label} left the bytes unchanged")
    return out


def select(
    all_sites: Sequence[Site], cap: int, label: str
) -> tuple[list[Site], dict[str, tuple[int, int]]]:
    """At most ``cap`` sites, stratified by op: round-robin over :data:`OPS`, each op's
    sites in a seeded shuffle (SHA-256 of ``label``). Returns the picks (in pick order)
    and, per op, ``(candidates, kept)`` so a capped run says what it left out.
    """
    rng = random.Random(int.from_bytes(hashlib.sha256(label.encode()).digest(), "big"))
    by_op: dict[str, list[Site]] = {op: [] for op in OPS}
    for s in all_sites:
        by_op[s.op].append(s)
    for op in OPS:
        rng.shuffle(by_op[op])
    picks: list[Site] = []
    taken = dict.fromkeys(OPS, 0)
    while len(picks) < cap and any(taken[op] < len(by_op[op]) for op in OPS):
        for op in OPS:
            if len(picks) >= cap:
                break
            if taken[op] < len(by_op[op]):
                picks.append(by_op[op][taken[op]])
                taken[op] += 1
    stats = {op: (len(by_op[op]), taken[op]) for op in OPS if by_op[op]}
    return picks, stats


def era_index_variants(era_index: int, payload: bytes) -> list[tuple[str, bytes]]:
    """A hard-fork envelope ``[era, tag24(payload)]`` under every era index and its edges.

    Indices 0 (Byron) to 7 (Dijkstra) other than ``era_index``, 8 (one past the last
    era) and 255; then ``era_index`` itself with a widened head, the envelope
    indefinite, of arity 1 and 3, the tag-24 dropped (the transaction inline) or
    replaced by 258, 259 or 30, the payload as an indefinite byte string, and the
    payload's byte-string head widened.
    """
    inner = cbor_head(2, len(payload)) + payload
    wrapped = b"\xd8\x18" + inner

    def env(era: bytes, body: bytes, head: bytes = b"\x82") -> bytes:
        return head + era + body

    out: list[tuple[str, bytes]] = []
    for e in [*range(8), 8, 255]:
        if e != era_index:
            out.append((f"era_{e}", env(cbor_head(0, e), wrapped)))
    era = cbor_head(0, era_index)
    out += [
        ("era_widened", env(cbor_head(0, era_index, 1), wrapped)),
        ("envelope_indefinite", b"\x9f" + era + wrapped + b"\xff"),
        ("envelope_arity_1", b"\x81" + era),
        ("envelope_arity_3", env(era, wrapped + b"\x00", b"\x83")),
        ("tag24_dropped", env(era, payload)),
        ("tag24_dropped_bytes", env(era, inner)),
        *((f"tag24_retag_{t}", env(era, cbor_head(6, t) + inner)) for t in (258, 259, 30)),
        ("tag24_widened", env(era, b"\xd9\x00\x18" + inner)),
        ("payload_indefinite", env(era, b"\xd8\x18\x5f" + inner + b"\xff")),
        ("payload_len_widened", env(era, b"\xd8\x18" + cbor_head(2, len(payload), 4) + payload)),
    ]
    return out
