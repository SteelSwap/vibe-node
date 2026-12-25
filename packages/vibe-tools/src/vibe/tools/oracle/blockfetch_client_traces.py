"""Freeze Haskell's own block-fetch client and block/header checks as JSONL vectors (m7.7.9b).

The ``blockfetch-client-traces`` image (``infra/ledger-oracle/blockfetch-client-traces/``,
README.md "Block-fetch client traces") links ouroboros-network 2.1.1.0 and
ouroboros-consensus 5.5.0.0 from the cardano-node 11.2.4 build plan. It has
two modes:

* ``client``: each case is a header table, a GSV, one or more fetch requests
  and a server script (one reply per requested range: ``MsgNoBlocks``, or a
  batch of blocks). The image runs the library's ``blockFetchClient`` in
  io-sim against that server, with the requests posted by the library's
  ``addNewFetchRequest`` (the first ones before the client starts, the others
  from the tracer, after the receiver event they name), and records every
  ``TraceFetchClientState`` event with the in-flight state and status it
  carries, every ``addFetchedBlock`` call, the outcome (``done`` or the
  ``BlockFetchProtocolFailure`` constructor) and the final state.
  ``ControlMessage`` turns to ``Terminate`` once the last request has been
  acknowledged.
* ``golden``: each case is an N2N header and an N2N block (CardanoNodeToNodeVersion2).
  The image decodes both and forces, one at a time, ``blockPoint`` of each,
  ``blockMatchesHeader`` (the hard fork combinator's) and
  ``estimateBlockSize`` of the header, reporting a value or the exception.

Client cases come from :func:`client_cases` (hand-written scenarios, then
seeded random ones). Golden cases come from :func:`golden_cases`: the vendored
ouroboros-consensus ``CardanoNodeToNodeVersion2`` goldens (every era, every
pair of eras) and pairs built from the preview ImmutableDB fixture an 11.2.4
node wrote (header ``i`` with block ``i + 1``; header ``i`` in front of block
``i + 1``'s body; a Conway block whose IsValid list is made non-ascending).

The replay is ``tests/conformance/network/test_blockfetch_client_vectors.py``.

Usage (needs the pinned ``vibe-node/blockfetch-client-traces:11.2.4-m779b`` image)::

    python -m vibe.tools.oracle.blockfetch_client_traces           # write the vectors
    python -m vibe.tools.oracle.blockfetch_client_traces --check   # regenerate, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import image_id
from vibe.tools.oracle.toolbox import ImagePin

__all__ = [
    "DEFAULT_IMAGE",
    "HASKELL_SOURCES",
    "OUT_DIR",
    "PINNED_IMAGES",
    "client_cases",
    "golden_cases",
    "stored_case",
    "is_pinned",
    "main",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/network/blockfetch-client"
DEFAULT_IMAGE = "vibe-node/blockfetch-client-traces:11.2.4-m779b"
ALLOW_UNPINNED_ENV = "VIBE_BLOCKFETCH_CLIENT_TRACES_ALLOW_UNPINNED"

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:34542e0af22804f809d61d417fe5aabf0b6129173e89ff839bcbae956731ce02",
        config_digest="sha256:11291b116dca27d8f008016dd6038da3191866d9a370db6fd0014ed5b1904f29",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle/blockfetch-client-traces/Dockerfile``.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Block-fetch client
traces", records the same IDs and the build command.
"""

#: ouroboros-network commit of the 2.1.1.0 sources (vendor/ouroboros-network).
NETWORK_COMMIT = "f4bf3dd066553e48695800a4df0c5b0870060400"
#: ouroboros-consensus commit of the 5.5.0.0 release (vendor/ouroboros-consensus).
CONSENSUS_COMMIT = "88ae3dbc203891130b77247d9efd0f5606da1533"

_N = "ouroboros-network"
_C = "ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus"
_S = "ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley"

#: The Haskell sources whose behaviour the vectors record, with their SHA-256
#: (path under vendor/<repo>; the Dockerfile checks the CHaP tarballs' copies,
#: the replay test the vendored ones).
HASKELL_SOURCES: dict[str, str] = {
    f"ouroboros-network/{_N}/lib/Ouroboros/Network/BlockFetch/Client.hs": (
        "fbf5ae2e9936d752abe425e6949ae586866a5bd12ab638801baf1553a1f7daaa"
    ),
    f"ouroboros-network/{_N}/lib/Ouroboros/Network/BlockFetch/ClientState.hs": (
        "b21e39a34757392ac5cacdefd7f44af55bd037408f00496293c9184f8d323e94"
    ),
    f"ouroboros-network/{_N}/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs": (
        "c1ba7cd4e63d87ba4b9fb77ff028e9bf742ba9a457b95524e78663ad22dc773e"
    ),
    f"ouroboros-network/{_N}/lib/Control/Concurrent/Class/MonadSTM/Strict/TMergeVar.hs": (
        "6acf3705b5d4321577df9ad706373e0cf78f23bf01805849aeea3312f74567e0"
    ),
    f"ouroboros-network/{_N}/api/lib/Ouroboros/Network/ControlMessage.hs": (
        "6b54968d8f42ae9b7ba9e2a9789582d895a2947362b976f197288d05fdef46fe"
    ),
    f"ouroboros-consensus/{_C}/HardFork/Combinator/Block.hs": (
        "a1e47024778283e4e61b19276e5985bb93a4209d78a35248afabf50e942a549e"
    ),
    f"ouroboros-consensus/{_C}/HardFork/Combinator/Serialisation/Common.hs": (
        "245e229866aac1df233a883284bfe2727a802a21ec4afdd392b12383953e9045"
    ),
    f"ouroboros-consensus/{_C}/MiniProtocol/BlockFetch/ClientInterface.hs": (
        "91203183efd98c2e8ddc66a0eea55fb675a92ced46f698d72bb1243e18482acb"
    ),
    f"ouroboros-consensus/{_S}/Ledger/Block.hs": (
        "65e1e24673a02d471aa5649d03a36d0f595e1a6cefbd0e870896350fa96f551d"
    ),
    f"ouroboros-consensus/{_S}/Node/Serialisation.hs": (
        "9e0ed1a90db380d20e2196df6d937e2d0f604b6ede27989bae816a890ec2db90"
    ),
}

_PS = 10**12
_MS = 10**9

#: GSVs ``[g_out, s_out, v_out, g_in, s_in, v_in]`` (picoseconds; s per byte).
#: The first gives the 192 KiB / 384 KiB floor watermarks; the second
#: (``s_in`` = 10 ns per byte, ``g`` = 50 ms each way) lifts them to
#: ceiling(120 ms / 10 ns) = 12 000 000 / 24 000 000 bytes.
GSVS: tuple[list[int], ...] = (
    [10 * _MS, 2 * 10**6, 0, 10 * _MS, 2 * 10**6, 0],
    [50 * _MS, 10**4, 0, 50 * _MS, 10**4, 0],
)

#: Block sizes the random cases draw from (bytes): small, near and above the
#: floor watermarks, and Word32-sized.
SIZES: tuple[int, ...] = (100, 5_000, 65_536, 150_000, 250_000, 400_000)

CLIENT_SEED0 = 779_200_000
CLIENT_RANDOM = 300


# ---------------------------------------------------------------------------
# Client cases
# ---------------------------------------------------------------------------


def _chain(
    n: int, *, first: int = 1, slot0: int = 10, sizes: list[int] | None = None
) -> list[list[Any]]:
    """Headers ``[hash, slot, block_no, prev, size, body]``; a header names its own hash as body."""
    out = []
    for i in range(n):
        h = first + i
        out.append(
            [h, slot0 + 10 * i, i + 1, None if i == 0 else h - 1, (sizes or [100] * n)[i], h]
        )
    return out


def _anchor(headers: list[list[Any]], i: int) -> list[int] | None:
    """The anchor in front of header ``i`` (``null`` for genesis)."""
    if i == 0:
        return None
    h = headers[i - 1]
    return [h[1], h[0], h[2]]


def _frag(headers: list[list[Any]], lo: int, hi: int) -> dict[str, Any]:
    """The fragment of headers ``lo..hi`` (inclusive), anchored in front of ``lo``."""
    return {"anchor": _anchor(headers, lo), "blocks": [headers[i][0] for i in range(lo, hi + 1)]}


def _honest(frag: dict[str, Any]) -> dict[str, Any]:
    return {"tag": "batch", "blocks": [[h, h] for h in frag["blocks"]]}


def _merged_fragments(
    requests: list[dict[str, Any]], headers: list[list[Any]]
) -> list[dict[str, Any]]:
    """The fragments the client sends, in order: the up-front requests merged by
    ``FetchRequest``'s ``Semigroup`` (``AF.join`` when they touch), then each
    later request on its own.
    """
    pos = {h[0]: i for i, h in enumerate(headers)}

    def head_point(f: dict[str, Any]) -> Any:
        if f["blocks"]:
            h = headers[pos[f["blocks"][-1]]]
            return [h[1], h[0]]
        return None if f["anchor"] is None else [f["anchor"][0], f["anchor"][1]]

    def anchor_point(f: dict[str, Any]) -> Any:
        return None if f["anchor"] is None else [f["anchor"][0], f["anchor"][1]]

    def merge(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if a and b and head_point(a[-1]) == anchor_point(b[0]):
            joined = {"anchor": a[-1]["anchor"], "blocks": a[-1]["blocks"] + b[0]["blocks"]}
            return a[:-1] + [joined] + b[1:]
        return a + b

    up_front: list[dict[str, Any]] = []
    later: list[dict[str, Any]] = []
    for r in requests:
        if r["after"] is None:
            up_front = merge(up_front, r["fragments"])
        else:
            later.append(r)
    later.sort(key=lambda r: r["after"])
    out = list(up_front)
    for r in later:
        out.extend(r["fragments"])
    return out


def _case(
    case_id: int,
    headers: list[list[Any]],
    requests: list[dict[str, Any]],
    replies: list[dict[str, Any]],
    gsv: int = 0,
    name: str = "",
) -> dict[str, Any]:
    return {
        "id": case_id,
        "name": name,
        "headers": headers,
        "gsv": GSVS[gsv],
        "requests": requests,
        "replies": replies,
    }


def _scenarios() -> list[dict[str, Any]]:
    """Hand-written cases: one per receive branch of ``blockFetchClient`` and per
    status transition of ``ClientState``.
    """
    out: list[dict[str, Any]] = []
    c = _chain(6)
    fork = [[100 + h[0], h[1], h[2], h[3], h[4], 100 + h[0]] for h in c]
    one = [{"after": None, "fragments": [_frag(c, 0, 2)]}]

    def add(
        name: str,
        headers: list[list[Any]],
        requests: list[dict[str, Any]],
        replies: list[dict[str, Any]],
        gsv: int = 0,
    ) -> None:
        out.append(_case(len(out), headers, requests, replies, gsv, name))

    f02 = _frag(c, 0, 2)
    add("honest", c, one, [_honest(f02)])
    add("no-blocks", c, one, [{"tag": "noblocks"}])
    add("too-few", c, one, [{"tag": "batch", "blocks": [[1, 1], [2, 2]]}])
    add("empty-batch", c, one, [{"tag": "batch", "blocks": []}])
    add("too-many", c, one, [{"tag": "batch", "blocks": [[1, 1], [2, 2], [3, 3], [4, 4]]}])
    add("wrong-order", c, one, [{"tag": "batch", "blocks": [[2, 2], [1, 1], [3, 3]]}])
    add("wrong-block", c + fork, one, [{"tag": "batch", "blocks": [[1, 1], [102, 102], [3, 3]]}])
    add("swapped-body", c, one, [{"tag": "batch", "blocks": [[1, 1], [2, 3], [3, 3]]}])
    add("swapped-body-first", c, one, [{"tag": "batch", "blocks": [[1, 2], [2, 2], [3, 3]]}])
    two = [{"after": None, "fragments": [_frag(c, 0, 1), _frag(c, 3, 4)]}]
    add("two-ranges", c, two, [_honest(_frag(c, 0, 1)), _honest(_frag(c, 3, 4))])
    add("two-ranges-second-rejected", c, two, [_honest(_frag(c, 0, 1)), {"tag": "noblocks"}])
    add("two-ranges-first-rejected", c, two, [{"tag": "noblocks"}, _honest(_frag(c, 3, 4))])
    add(
        "two-ranges-second-too-many",
        c,
        two,
        [_honest(_frag(c, 0, 1)), {"tag": "batch", "blocks": [[4, 4], [5, 5], [6, 6]]}],
    )
    touching = [
        {"after": None, "fragments": [_frag(c, 0, 1)]},
        {"after": None, "fragments": [_frag(c, 2, 3)]},
    ]
    add("merge-touching", c, touching, [_honest(_frag(c, 0, 3))])
    apart = [
        {"after": None, "fragments": [_frag(c, 0, 1)]},
        {"after": None, "fragments": [_frag(c, 3, 4)]},
    ]
    add("merge-apart", c, apart, [_honest(_frag(c, 0, 1)), _honest(_frag(c, 3, 4))])
    later = [
        {"after": None, "fragments": [_frag(c, 0, 1)]},
        {"after": 1, "fragments": [_frag(c, 2, 4)]},
    ]
    add("added-while-streaming", c, later, [_honest(_frag(c, 0, 1)), _honest(_frag(c, 2, 4))])
    big = _chain(5, sizes=[150_000, 150_000, 150_000, 150_000, 150_000])
    add(
        "busy-then-ready",
        big,
        [{"after": None, "fragments": [_frag(big, 0, 4)]}],
        [_honest(_frag(big, 0, 4))],
    )
    add(
        "busy-then-rejected",
        big,
        [{"after": None, "fragments": [_frag(big, 0, 4)]}],
        [{"tag": "noblocks"}],
    )
    add(
        "busy-on-add-while-streaming",
        big,
        [
            {"after": None, "fragments": [_frag(big, 0, 1)]},
            {"after": 1, "fragments": [_frag(big, 2, 4)]},
        ],
        [_honest(_frag(big, 0, 1)), _honest(_frag(big, 2, 4))],
    )
    add(
        "high-watermarks",
        big,
        [{"after": None, "fragments": [_frag(big, 0, 4)]}],
        [_honest(_frag(big, 0, 4))],
        gsv=1,
    )
    wrap = _chain(3, sizes=[0xFFFFFFF0, 0x20, 100])
    add(
        "word32-wrap",
        wrap,
        [{"after": None, "fragments": [_frag(wrap, 0, 2)]}],
        [_honest(_frag(wrap, 0, 2))],
    )
    mid = [{"after": None, "fragments": [_frag(c, 2, 4)]}]
    add("anchored-mid-chain", c, mid, [_honest(_frag(c, 2, 4))])
    add("exhausted-script", c, two, [_honest(_frag(c, 0, 1))])
    return out


def _random_case(seed: int, case_id: int) -> dict[str, Any]:
    rng = random.Random(seed)
    n = rng.randint(3, 12)
    sizes = [rng.choice(SIZES) for _ in range(n)]
    c = _chain(n, sizes=sizes)
    fork = [[100 + h[0], h[1], h[2], h[3], h[4], 100 + h[0]] for h in c]
    # Contiguous, non-overlapping fragments over a random stretch of the chain.
    lo = rng.randint(0, n - 1)
    hi = rng.randint(lo, n - 1)
    cuts = sorted(rng.sample(range(lo + 1, hi + 1), k=min(rng.randint(0, 3), hi - lo)))
    bounds = [lo, *cuts, hi + 1]
    frags = [_frag(c, a, b - 1) for a, b in zip(bounds, bounds[1:], strict=False)]
    # Gaps: drop some fragments so that the rest do not all touch.
    frags = [f for f in frags if rng.random() < 0.8] or frags[:1]
    # Up-front requests (merged by the Semigroup before the client starts),
    # then at most one more, posted from the tracer after receiver event k.
    # One: Haskell's sender (collect-first under connectPipelined []) takes
    # it only once every reply is in, vibe's as soon as it is posted, so two
    # later requests could merge on one side and not on the other.
    cut = len(frags) if len(frags) == 1 or rng.random() < 0.5 else rng.randint(1, len(frags) - 1)
    requests: list[dict[str, Any]] = []
    i = 0
    while i < cut:
        take = rng.randint(1, cut - i)
        requests.append({"after": None, "fragments": frags[i : i + take]})
        i += take
    if cut < len(frags):
        # Event k is sure to come unless a batch fails first: every range
        # sent gives a StartedFetchBatch or a RejectedFetchBatch.
        sent = len(_merged_fragments(requests, c))
        requests.append({"after": rng.randint(0, sent - 1), "fragments": frags[cut:]})
    replies = []
    for f in _merged_fragments(requests, c):
        roll = rng.random()
        blocks = [[h, h] for h in f["blocks"]]
        if roll < 0.62:
            replies.append({"tag": "batch", "blocks": blocks})
        elif roll < 0.70:
            replies.append({"tag": "noblocks"})
        elif roll < 0.76:
            replies.append({"tag": "batch", "blocks": blocks[: rng.randint(0, len(blocks) - 1)]})
        elif roll < 0.82:
            extra = c[(c.index(next(h for h in c if h[0] == f["blocks"][-1])) + 1) % n][0]
            replies.append({"tag": "batch", "blocks": [*blocks, [extra, extra]]})
        elif roll < 0.88 and len(blocks) > 1:
            replies.append({"tag": "batch", "blocks": blocks[::-1]})
        elif roll < 0.94:
            k = rng.randrange(len(blocks))
            h = blocks[k][0]
            blocks[k] = [100 + h, 100 + h]
            replies.append({"tag": "batch", "blocks": blocks})
        else:
            k = rng.randrange(len(blocks))
            blocks[k] = [blocks[k][0], blocks[k][0] + 1]
            replies.append({"tag": "batch", "blocks": blocks})
    return _case(case_id, c + fork, requests, replies, gsv=rng.randrange(len(GSVS)), name="random")


def client_cases() -> list[dict[str, Any]]:
    """The client cases: the scenarios, then :data:`CLIENT_RANDOM` seeded random ones."""
    out = _scenarios()
    base = len(out)
    out.extend(_random_case(CLIENT_SEED0 + i, base + i) for i in range(CLIENT_RANDOM))
    return out


# ---------------------------------------------------------------------------
# Golden cases: Cardano header/block pairs
# ---------------------------------------------------------------------------

GOLDEN_DIR = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)
IMMUTABLE = REPO / "packages/vibe-cardano/tests/fixtures/haskell-db/preview/immutable"
SHELLEY_BASED = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")
#: The Byron goldens' epoch size: ``kEpochSlots dummyK`` (10 * 10).
BYRON_EPOCH_SLOTS = 100
#: Preview fixture pairs per era (consecutive blocks).
FIXTURE_PAIRS = 12


def _head(buf: bytes, off: int) -> tuple[int, int, int]:
    """(major, argument, offset after the head) of the CBOR head at ``off``."""
    b = buf[off]
    major, info = b >> 5, b & 0x1F
    off += 1
    if info < 24:
        return major, info, off
    if info == 31:
        return major, -1, off
    n = {24: 1, 25: 2, 26: 4, 27: 8}[info]
    return major, int.from_bytes(buf[off : off + n]), off + n


def _item_end(buf: bytes, off: int) -> int:
    """The offset just past the CBOR item at ``off``."""
    major, arg, off = _head(buf, off)
    if major in (0, 1, 7):
        return off
    if major in (2, 3):
        if arg >= 0:
            return off + arg
        while buf[off] != 0xFF:
            off = _item_end(buf, off)
        return off + 1
    if major == 6:
        return _item_end(buf, off)
    count = arg if arg < 0 else arg * (2 if major == 5 else 1)
    if arg < 0:
        while buf[off] != 0xFF:
            off = _item_end(buf, off)
        return off + 1
    for _ in range(count):
        off = _item_end(buf, off)
    return off


def _items(buf: bytes, off: int) -> tuple[int, list[bytes]]:
    """The head bytes' end and the elements (as slices) of the definite list at ``off``."""
    major, n, p = _head(buf, off)
    assert major == 4 and n >= 0
    out = []
    for _ in range(n):
        e = _item_end(buf, p)
        out.append(buf[p:e])
        p = e
    return p, out


def _bstr(data: bytes) -> bytes:
    n = len(data)
    if n < 24:
        h = bytes([0x40 | n])
    elif n < 256:
        h = bytes([0x58, n])
    elif n < 65536:
        h = b"\x59" + n.to_bytes(2)
    else:
        h = b"\x5a" + n.to_bytes(4)
    return h + data


def _list(items: list[bytes]) -> bytes:
    assert len(items) < 24
    return bytes([0x80 | len(items)]) + b"".join(items)


def _uint(n: int) -> bytes:
    assert 0 <= n < 24
    return bytes([n])


def n2n_header(era_index: int, header: bytes) -> bytes:
    """``[era_index, tag24(header)]``: a Shelley-based era's N2N header."""
    return _list([_uint(era_index), b"\xd8\x18" + _bstr(header)])


def n2n_block(disk_block: bytes) -> bytes:
    """``tag24(disk block)``: the N2N block (``wrapCBORinCBOR encodeDiskHfcBlock``)."""
    return b"\xd8\x18" + _bstr(disk_block)


def _fixture_blocks() -> list[bytes]:
    out = []
    for chunk in sorted(IMMUTABLE.glob("*.chunk")):
        data = chunk.read_bytes()
        sec = chunk.with_suffix(".secondary").read_bytes()
        entries = [sec[i : i + 56] for i in range(0, len(sec), 56)]
        offs = [int.from_bytes(e[0:8]) for e in entries] + [len(data)]
        out.extend(data[offs[i] : offs[i + 1]] for i in range(len(entries)))
    return out


def _disk_tag(disk: bytes) -> int:
    """The era tag of a disk block (``[tag, block]``; tags below 24)."""
    return _items(disk, 0)[1][0][0]


def _disk_parts(disk: bytes) -> tuple[int, list[bytes]]:
    """(disk tag, the era block's elements) of a Shelley-based disk block."""
    _, elems = _items(disk, 0)
    tag = elems[0][0]
    _, parts = _items(elems[1], 0)
    return tag, parts


def _disk(tag: int, parts: list[bytes]) -> bytes:
    return _list([_uint(tag), _list(parts)])


def golden_cases() -> list[dict[str, Any]]:
    """The golden pairs (``{"id", "name", "header", "block", "byron_epoch_slots"}``, hex)."""
    out: list[dict[str, Any]] = []

    def add(name: str, header: bytes, block: bytes) -> None:
        out.append(
            {
                "id": len(out),
                "name": name,
                "header": header.hex(),
                "block": block.hex(),
                "byron_epoch_slots": BYRON_EPOCH_SLOTS,
            }
        )

    g = {p.name: p.read_bytes() for p in GOLDEN_DIR.iterdir()}
    for era in (*SHELLEY_BASED, "Byron_regular", "Byron_EBB"):
        add(f"golden/{era}", g[f"Header_{era}"], g[f"Block_{era}"])
    for a in SHELLEY_BASED:
        for b in SHELLEY_BASED:
            if a != b:
                add(f"golden/cross/{a}-{b}", g[f"Header_{a}"], g[f"Block_{b}"])
    add("golden/cross/Byron_regular-Shelley", g["Header_Byron_regular"], g["Block_Shelley"])
    add("golden/cross/Conway-Byron_regular", g["Header_Conway"], g["Block_Byron_regular"])

    blocks = _fixture_blocks()
    by_tag: dict[int, list[bytes]] = {}
    for b in blocks:
        tag = _disk_tag(b)
        if tag >= 2:
            by_tag.setdefault(tag, []).append(b)
    for tag, bs in sorted(by_tag.items()):
        era_index = tag - 1
        for i in range(min(FIXTURE_PAIRS, len(bs) - 1)):
            _, p0 = _disk_parts(bs[i])
            _, p1 = _disk_parts(bs[i + 1])
            add(f"fixture/{tag}/{i}/own", n2n_header(era_index, p0[0]), n2n_block(bs[i]))
            add(
                f"fixture/{tag}/{i}/next-block", n2n_header(era_index, p0[0]), n2n_block(bs[i + 1])
            )
            swapped = _disk(tag, [p0[0], *p1[1:]])
            add(f"fixture/{tag}/{i}/next-body", n2n_header(era_index, p0[0]), n2n_block(swapped))
        # IsValid lists that are not strictly ascending: alignedValidFlags is bottom.
        multi = [b for b in bs if _ntx(b) >= 2]
        if multi and len(_disk_parts(multi[0])[1]) == 5:
            _, parts = _disk_parts(multi[0])
            for label, invalid in (("unsorted", b"\x82\x01\x00"), ("duplicate", b"\x82\x00\x00")):
                mutated = _disk(tag, [*parts[:4], invalid])
                add(
                    f"fixture/{tag}/is-valid-{label}",
                    n2n_header(era_index, parts[0]),
                    n2n_block(mutated),
                )
    return out


def _ntx(disk: bytes) -> int:
    _, parts = _disk_parts(disk)
    _, n, _ = _head(parts[1], 0)
    return n


# ---------------------------------------------------------------------------
# Running the image
# ---------------------------------------------------------------------------


def is_pinned(iid: str | None) -> bool:
    """True if ``iid`` is one of :data:`PINNED_IMAGES` (either store's ID)."""
    return iid is not None and any(
        iid in (p.manifest_digest, p.config_digest) for p in PINNED_IMAGES
    )


def _docker(iid: str, args: list[str], stdin: bytes = b"") -> bytes:
    proc = subprocess.run(
        ["docker", "run", "--rm", "-i", "--network", "none", iid, *args],
        input=stdin,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"blockfetch-client-traces {' '.join(args)} failed: {proc.stderr.decode()}"
        )
    return proc.stdout


def _line(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode() + b"\n"


def load(data: bytes) -> list[dict[str, Any]]:
    """The vectors of one file: ``{"case": input, "haskell": output}`` per line."""
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def coverage(client: list[dict[str, Any]], golden: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of outcomes and events (recomputed by the replay test)."""
    outcomes: Counter[str] = Counter()
    events: Counter[str] = Counter()
    statuses: Counter[str] = Counter()
    for v in client:
        h = v["haskell"]
        outcomes[h["outcome"]] += 1
        for e in h["events"]:
            events[e["ev"]] += 1
            if "status" in e:
                statuses[f"{e['ev']} {e['status']['tag']}"] += 1
    verdicts: Counter[str] = Counter()
    for v in golden:
        h = v["haskell"]
        if "matches" in h:
            m = h["matches"]
            verdicts["matches " + (str(m["value"]) if m["ok"] else "bottom")] += 1
        else:
            verdicts["decode failure"] += 1
    return {
        "client_cases": len(client),
        "outcomes": dict(sorted(outcomes.items())),
        "events": dict(sorted(events.items())),
        "statuses": dict(sorted(statuses.items())),
        "golden_cases": len(golden),
        "golden": dict(sorted(verdicts.items())),
    }


JSON_FORM = {
    "header row": "[hash, slot, block_no, prev hash or null, size (Word32), body]",
    "block": "[header hash, body]: the block carries that header; it matches a header iff the bodies are equal",
    "anchor": "null (AnchorGenesis) or [slot, hash, block_no]",
    "fragment": '{"anchor": anchor, "blocks": [hash, ...]} (oldest first)',
    "request": (
        '{"after": null | k, "fragments": [fragment]}: null = addNewFetchRequest before the '
        "client starts; k = from the tracer, right after the k-th (from 0) receiver event "
        "(started, completed_block, completed_batch, rejected)"
    ),
    "reply": '{"tag": "noblocks"} or {"tag": "batch", "blocks": [block, ...]}, one per range sent',
    "gsv": "[g_out, s_out, v_out, g_in, s_in, v_in] in picoseconds (s per byte)",
    "control": "Continue until an AcknowledgedFetchRequest finds no request still to post, then Terminate",
    "point": "[slot, hash] (null = genesis); sets of points are in Set order",
    "status": '{"tag": "starting" | "busy" | ...} or {"tag": "ready", "blocks": [point], "idle": bool}',
    "inflight": '{"reqs", "bytes", "blocks": [point], "max_slot": null | slot}',
    "event": (
        '{"ev": "added" | "acknowledged" | "send" | "started" | "completed_block" | '
        '"completed_batch" | "rejected" | "terminating", ...} with the fields of the '
        "TraceFetchClientState constructor (times left out)"
    ),
    "outcome": '"done", a BlockFetchProtocolFailure constructor, or "other: ..."',
    "golden case": (
        "{id, name, byron_epoch_slots, header_sha256, block_sha256}: the N2N header and "
        "block bytes are golden_cases()[id]'s, kept by hash only"
    ),
    "golden": (
        "header_point / block_point / matches / size: {ok: true, value} or "
        "{ok: false, error, error_call}; header_decode / block_decode on a decode failure"
    ),
}


def meta_for(
    client: list[dict[str, Any]],
    golden: list[dict[str, Any]],
    files: dict[str, bytes],
    iid: str,
    version: dict[str, Any],
    image: str,
) -> dict[str, Any]:
    return {
        "exporter": {
            "image": image,
            "image_id": iid,
            "dockerfile": "infra/ledger-oracle/blockfetch-client-traces/Dockerfile",
            "compiler": version["compiler"],
            "packages": version["linked"],
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "commands": [["client"], ["golden"]],
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "packages": ["ouroboros-network-2.1.1.0", "ouroboros-consensus-5.5.0.0"],
            "ouroboros_network_commit": NETWORK_COMMIT,
            "ouroboros_consensus_commit": CONSENSUS_COMMIT,
            "sources": HASKELL_SOURCES,
            "function": (
                "blockFetchClient (Client.hs:72-296) with addNewFetchRequest and the "
                "ClientState actions, in io-sim, joined to the scripted server by "
                "connectPipelined []; blockMatchesHeader (HFC Block.hs:62-71) and "
                "estimateBlockSize (estimateHfcBlockSize) on decoded Cardano pairs"
            ),
        },
        "generation": {
            "client": (
                f"vibe.tools.oracle.blockfetch_client_traces.client_cases(): the scenarios, "
                f"then _random_case({CLIENT_SEED0} + i, ...) for i < {CLIENT_RANDOM}"
            ),
            "golden": "vibe.tools.oracle.blockfetch_client_traces.golden_cases()",
        },
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())},
        "coverage": coverage(client, golden),
        "json_form": JSON_FORM,
        "replay": "tests/conformance/network/test_blockfetch_client_vectors.py",
        "regenerate": "python -m vibe.tools.oracle.blockfetch_client_traces",
    }


def _run(iid: str, mode: str, cases: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bytes]:
    out = _docker(iid, [mode], b"".join(_line(c) for c in cases))
    answers = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert len(answers) == len(cases), (mode, len(answers), len(cases))
    vectors = []
    for c, a in zip(cases, answers, strict=True):
        assert a["id"] == c["id"], (mode, c["id"], a)
        vectors.append({"case": stored_case(c) if mode == "golden" else c, "haskell": a})
    return vectors, b"".join(_line(v) for v in vectors)


def stored_case(case: dict[str, Any]) -> dict[str, Any]:
    """A golden case as the vector file keeps it: the bytes by SHA-256 only.

    The bytes are the vendored goldens' and the preview fixture's, so the
    replay rebuilds them with :func:`golden_cases` and checks the hashes.
    """
    out = {k: v for k, v in case.items() if k not in ("header", "block")}
    for k in ("header", "block"):
        out[f"{k}_sha256"] = hashlib.sha256(bytes.fromhex(case[k])).hexdigest()
    return out


META = OUT_DIR / "blockfetch-client.meta.json"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="regenerate and compare with the files")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)

    iid = image_id(args.image)
    if iid is None:
        print(f"{args.image} is not built (infra/ledger-oracle/README.md)", file=sys.stderr)
        return 2
    pinned = is_pinned(iid)
    if not pinned and os.environ.get(ALLOW_UNPINNED_ENV) != "1":
        print(f"{args.image} is {iid}, not a pinned build; nothing is run", file=sys.stderr)
        return 2
    version = json.loads(_docker(iid, ["--version"]))
    client, client_bytes = _run(iid, "client", client_cases())
    golden, golden_bytes = _run(iid, "golden", golden_cases())
    files = {"client.jsonl": client_bytes, "golden.jsonl": golden_bytes}
    meta = (
        json.dumps(
            meta_for(client, golden, files, iid, version, DEFAULT_IMAGE), indent=2, sort_keys=True
        )
        + "\n"
    )
    if args.check:
        same = all(
            (OUT_DIR / n).exists() and (OUT_DIR / n).read_bytes() == d for n, d in files.items()
        )
        same = same and META.exists() and META.read_text() == meta
        print(
            f"blockfetch-client: {len(client)} + {len(golden)} cases; "
            + ("identical" if same else "DIFFERENT")
        )
        return 0 if same else 1
    if not pinned:
        print("unpinned image, not written", file=sys.stderr)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (OUT_DIR / name).write_bytes(data)
    META.write_text(meta)
    print(
        f"blockfetch-client: {len(client)} + {len(golden)} cases written to {OUT_DIR.relative_to(REPO)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
