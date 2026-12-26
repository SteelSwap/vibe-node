"""Freeze Haskell's hash and order of the node's N2N peer type as JSONL vectors (m7.7.12d).

The ``peer-hash-traces`` image (``infra/ledger-oracle/peer-hash-traces/``,
README.md "Peer-hash traces") links hashable 1.5.1.0, network 3.2.9.0 and
ouroboros-network 2.1.1.0 from the cardano-node 11.2.4 build plan. For each
input line (a salt and a ``ConnectionId SockAddr``, with a second connection
id to compare against) it answers ``hashWithSalt salt connId``, the hash of
each address alone, the ``HostAddress`` of each IPv4 address, ``compare``
of the two addresses and ``compare`` of the two connection ids. The
block-fetch decision's peer tiebreak hashes this type and lists peers in its
order (:mod:`vibe.cardano.network.connection_id`).

The inputs come from :func:`generate_case` (seeded): IPv4 addresses in
``192.0.2.0/24``, IPv6 addresses in ``2001:db8::/32`` (both documentation
ranges), Unix socket names, ports and salts at their extremes and in
between, and connection ids that share one address or none, so that every
branch of both ``Ord`` instances is reached. After them come
:data:`LOOPBACK_PAIRS` (:func:`loopback_cases`): IPv4 addresses in
``127.0.0.0/8`` that vary the second, third and fourth octets, paired so
that the ``HostAddress`` word and the octets order them oppositely. Only
they can tell Haskell's host-byte-order ``Ord`` from plain octet order,
since in ``192.0.2.0/24`` only the last octet varies.

The replay is ``tests/conformance/network/test_peer_hash_vectors.py``.

Usage (needs the pinned ``vibe-node/peer-hash-traces:11.2.4-m77712d`` image)::

    python -m vibe.tools.oracle.peer_hash_traces           # write the vectors
    python -m vibe.tools.oracle.peer_hash_traces --check   # regenerate, compare bytes
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import subprocess
import sys
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import image_id
from vibe.tools.oracle.toolbox import ImagePin

__all__ = [
    "COUNT",
    "LOOPBACK_PAIRS",
    "DEFAULT_IMAGE",
    "HASKELL_SOURCES",
    "OUT",
    "PINNED_IMAGES",
    "SEED",
    "all_cases",
    "generate_case",
    "is_pinned",
    "load",
    "loopback_cases",
    "main",
]

REPO = Path(__file__).resolve().parents[6]
OUT_DIR = REPO / "tests/conformance/vectors/network/peer-hash"
OUT = OUT_DIR / "connection_id.jsonl"
META = OUT_DIR / "connection_id.meta.json"
DEFAULT_IMAGE = "vibe-node/peer-hash-traces:11.2.4-m77712d"
ALLOW_UNPINNED_ENV = "VIBE_PEER_HASH_TRACES_ALLOW_UNPINNED"
SEED = 771_204
COUNT = 400

PINNED_IMAGES: tuple[ImagePin, ...] = (
    ImagePin(
        arch="arm64",
        manifest_digest="sha256:a01172258467912a6d1a6d064498bbded2f3e25595e243b8d5858040ce8d9639",
        config_digest="sha256:caa0dd7145271975cbb48887017a1d30d42ee92723c55f69067447294f6369ff",
    ),
)
"""Reproducible builds of ``infra/ledger-oracle/peer-hash-traces/Dockerfile``.

``manifest_digest`` is the image ID under Docker's containerd image store,
``config_digest`` under the classic store. README.md, "Peer-hash traces",
records the same IDs and the build command.
"""

#: ouroboros-network commit of the 2.1.1.0 sources (vendor/ouroboros-network).
NETWORK_COMMIT = "f4bf3dd066553e48695800a4df0c5b0870060400"

_F = "ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network"

#: The Haskell sources whose behaviour the vectors record, with their SHA-256:
#: ouroboros-network's under vendor/ (the Dockerfile checks the CHaP
#: tarball's copies, the replay test the vendored ones); hashable's and
#: network's from Hackage (checked by the Dockerfile only).
HASKELL_SOURCES: dict[str, str] = {
    f"{_F}/ConnectionId.hs": "eb92bf53a2d0c7e6a6787f2bdd36a6837295e5f7a1582b6b9b674578e56215aa",
    f"{_F}/Socket.hs": "500ae50c89b7a26eca84358ca502a225e49bd5bda583a2d6f8297130c503470a",
}
HACKAGE_SOURCES: dict[str, str] = {
    "hashable-1.5.1.0/src/Data/Hashable/Class.hs": (
        "00b27734d2fa5c2b57b67860ca08a38a1c5638510e49f9508277b9c9009af880"
    ),
    "hashable-1.5.1.0/src/Data/Hashable/Generic/Instances.hs": (
        "2394265db2352dfde2180a0f1172917427e9204be9d7a5477fb17fe4ce983116"
    ),
    "network-3.2.9.0/Network/Socket/Types.hsc": (
        "24148fec49adc476a2d5f62d4f6edee14deb696d3aed59fb29bdc7ad5e858fec"
    ),
}

_EDGE_SALTS = (0, 1, -1, (1 << 63) - 1, -(1 << 63))
_EDGE_PORTS = (0, 1, 3001, 65535)


def _addr(rnd: random.Random) -> list[Any]:
    kind = rnd.choices(("inet", "inet6", "unix"), weights=(6, 3, 1))[0]
    port = rnd.choice(_EDGE_PORTS) if rnd.random() < 0.2 else rnd.randrange(65536)
    if kind == "inet":
        return ["inet", port, [192, 0, 2, rnd.randrange(256)]]
    if kind == "inet6":
        groups = [0x2001, 0x0DB8] + [rnd.choice((0, rnd.randrange(65536))) for _ in range(6)]
        flow = rnd.choice((0, 0, rnd.randrange(1 << 20)))
        scope = rnd.choice((0, 0, rnd.randrange(1 << 32)))
        return ["inet6", port, flow, groups, scope]
    return ["unix", rnd.choice(("", f"node-{rnd.randrange(100)}.socket"))]


def generate_case(i: int) -> dict[str, Any]:
    """Case ``i``: a salt, a connection id and one to compare it with."""
    rnd = random.Random(SEED + i)
    salt = _EDGE_SALTS[i] if i < len(_EDGE_SALTS) else rnd.randrange(-(1 << 63), 1 << 63)
    local, remote = _addr(rnd), _addr(rnd)
    shape = rnd.randrange(5)
    if shape == 0:  # the same remote, another local: the tie falls to the local address
        other = [_addr(rnd), remote]
    elif shape == 1:  # the same connection id
        other = [local, remote]
    elif shape == 2:  # the same local address: the remote one decides
        other = [local, _addr(rnd)]
    elif shape == 3:  # the same kind and host, another port
        alt = list(remote)
        if alt[0] != "unix":
            alt[1] = (alt[1] + 1) % 65536
        other = [local, alt]
    else:
        other = [_addr(rnd), _addr(rnd)]
    return {"id": i, "salt": salt, "conn": [local, remote], "other": other}


#: IPv4 pairs ``(port_a, octets_a, port_b, octets_b)`` in ``127.0.0.0/8``. In
#: each pair the ``HostAddress`` words (first octet lowest) and the octets
#: (first octet highest) order the two addresses oppositely; with equal ports
#: that is the address order, with different ports the port decides first.
LOOPBACK_PAIRS: tuple[tuple[int, tuple[int, ...], int, tuple[int, ...]], ...] = (
    (3001, (127, 0, 1, 0), 3001, (127, 0, 0, 2)),
    (3001, (127, 1, 0, 0), 3001, (127, 0, 255, 255)),
    (0, (127, 0, 0, 1), 0, (127, 255, 255, 0)),
    (65535, (127, 2, 0, 1), 65535, (127, 1, 0, 2)),
    (3001, (127, 255, 0, 0), 3001, (127, 0, 0, 255)),
    (1, (127, 0, 2, 1), 1, (127, 0, 1, 2)),
    (40000, (127, 10, 20, 30), 40000, (127, 30, 20, 10)),
    (3001, (127, 128, 0, 1), 3001, (127, 1, 0, 128)),
    (3001, (127, 0, 0, 2), 3002, (127, 0, 1, 0)),
    (1, (127, 0, 1, 0), 256, (127, 0, 0, 2)),
)
_LOOPBACK_REMOTE = ["inet", 3001, [127, 0, 0, 1]]


def loopback_cases() -> list[dict[str, Any]]:
    """Two cases per :data:`LOOPBACK_PAIRS` entry ``(a, b)``, ids from :data:`COUNT`.

    The first is ``conn = [a, b]`` and ``other = [b, a]``: ``compare_addrs``
    is ``compare a b`` and ``compare_other`` ``compare b a`` (the remote
    addresses differ, so they decide). The second is ``conn = [a, r]`` and
    ``other = [b, r]`` with one remote ``r``: the local addresses decide.
    """
    out: list[dict[str, Any]] = []
    for k, (pa, oa, pb, ob) in enumerate(LOOPBACK_PAIRS):
        a, b = ["inet", pa, list(oa)], ["inet", pb, list(ob)]
        salt = _EDGE_SALTS[k % len(_EDGE_SALTS)]
        i = COUNT + 2 * k
        out.append({"id": i, "salt": salt, "conn": [a, b], "other": [b, a]})
        out.append(
            {
                "id": i + 1,
                "salt": salt,
                "conn": [a, _LOOPBACK_REMOTE],
                "other": [b, _LOOPBACK_REMOTE],
            }
        )
    return out


def all_cases() -> list[dict[str, Any]]:
    """Every exported case: ``generate_case(i)`` for ``i < COUNT``, then :func:`loopback_cases`."""
    return [generate_case(i) for i in range(COUNT)] + loopback_cases()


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
        raise RuntimeError(f"peer-hash-traces {' '.join(args)} failed: {proc.stderr.decode()}")
    return proc.stdout


def _line(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode() + b"\n"


def load(data: bytes) -> list[dict[str, Any]]:
    """The vectors: ``{"case": input, "haskell": output}`` per line."""
    return [json.loads(line) for line in data.splitlines() if line.strip()]


def _build(iid: str) -> tuple[list[dict[str, Any]], bytes]:
    cases = all_cases()
    out = _docker(iid, ["run"], b"".join(_line(c) for c in cases))
    answers = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert len(answers) == len(cases), (len(answers), len(cases))
    vectors = [{"case": c, "haskell": a} for c, a in zip(cases, answers, strict=True)]
    return vectors, b"".join(_line(v) for v in vectors)


def coverage(vectors: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts of address kinds and orderings (also recomputed by the replay test)."""
    kinds: dict[str, int] = {}
    orders: dict[str, int] = {}
    for v in vectors:
        for a in (*v["case"]["conn"], *v["case"]["other"]):
            kinds[a[0]] = kinds.get(a[0], 0) + 1
        for key in ("compare_addrs", "compare_other"):
            o = f"{key} {v['haskell'][key]}"
            orders[o] = orders.get(o, 0) + 1
    return {"cases": len(vectors), "addresses": kinds, "orderings": orders}


def meta_for(vectors: list[dict[str, Any]], data: bytes, iid: str, version: str) -> str:
    meta = {
        "exporter": {
            "command": ["run"],
            "dockerfile": "infra/ledger-oracle/peer-hash-traces/Dockerfile",
            "freeze": "infra/ledger-oracle/cabal.project.freeze (cardano-node 11.2.4)",
            "image": DEFAULT_IMAGE,
            "image_id": iid,
            "version": version,
        },
        "haskell": {
            "target": "cardano-node 11.2.4",
            "packages": ["hashable-1.5.1.0", "network-3.2.9.0", "ouroboros-network-2.1.1.0"],
            "ouroboros_network_commit": NETWORK_COMMIT,
            "sources": HASKELL_SOURCES,
            "hackage": HACKAGE_SOURCES,
            "function": (
                "hashWithSalt of ConnectionId SockAddr (generic over Socket.hs's "
                "Hashable SockAddr), compare of ConnectionId and of SockAddr"
            ),
            "host_byte_order": "little-endian (HostAddress is ntohl of the octets)",
        },
        "generation": {
            "seed": SEED,
            "count": COUNT,
            "rule": "case i (from 0): generate_case(i) of vibe.tools.oracle.peer_hash_traces",
            "loopback": {
                "count": 2 * len(LOOPBACK_PAIRS),
                "rule": (
                    f"cases {COUNT} on: loopback_cases() of vibe.tools.oracle.peer_hash_traces, "
                    "IPv4 pairs in 127.0.0.0/8 that HostAddress order and octet order "
                    "order oppositely"
                ),
            },
        },
        "files": {OUT.name: hashlib.sha256(data).hexdigest()},
        "coverage": coverage(vectors),
        "replay": "tests/conformance/network/test_peer_hash_vectors.py",
        "regenerate": "python -m vibe.tools.oracle.peer_hash_traces",
    }
    return json.dumps(meta, indent=2, sort_keys=True) + "\n"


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
    version = _docker(iid, ["--version"]).decode().strip()
    vectors, data = _build(iid)
    meta = meta_for(vectors, data, iid, version)
    if args.check:
        same = OUT.exists() and OUT.read_bytes() == data and META.read_text() == meta
        print(f"{OUT.name}: {len(vectors)} cases; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    if not pinned:
        print("unpinned image, not written", file=sys.stderr)
        return 2
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(data)
    META.write_text(meta)
    print(f"{len(vectors)} cases written to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
