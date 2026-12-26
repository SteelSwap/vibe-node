"""Replay Haskell's hash and order of the node's N2N peer type (m7.7.12d).

The vectors (``tests/conformance/vectors/network/peer-hash/``) hold, for 400
generated ``ConnectionId SockAddr`` values and salts, what the libraries of
the cardano-node 11.2.4 build answer, as the ``peer-hash-traces`` exporter
computed them (:mod:`vibe.tools.oracle.peer_hash_traces`,
infra/ledger-oracle/README.md "Peer-hash traces"): ``hashWithSalt`` of the
connection id and of each address, the IPv4 ``HostAddress``, and ``compare``
of the two addresses and of two connection ids. This test computes the same
with :mod:`vibe.cardano.network.connection_id` and compares every answer. It
skips when the vectors are absent.
"""

from __future__ import annotations

import functools
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.blockfetch_decision import compare_peer_gsv
from vibe.cardano.network.connection_id import (
    ConnectionId,
    SockAddrInet,
    SockAddrInet6,
    SockAddrUnix,
    peer_hash_with_salt,
)
from vibe.cardano.network.peer_gsv import GSV, PeerGSV
from vibe.tools.oracle import peer_hash_traces as ph

REPO = Path(__file__).resolve().parents[3]

pytestmark = [
    pytest.mark.conformance,
    pytest.mark.golden,
    pytest.mark.skipif(not ph.META.exists(), reason="peer-hash vectors absent"),
]


def _vectors() -> list[dict[str, Any]]:
    return ph.load(ph.OUT.read_bytes())


def _addr(a: list[Any]) -> SockAddrInet | SockAddrInet6 | SockAddrUnix:
    if a[0] == "inet":
        return SockAddrInet(a[1], bytes(a[2]))
    if a[0] == "inet6":
        return SockAddrInet6(a[1], a[2], tuple(a[3]), a[4])  # type: ignore[arg-type]
    return SockAddrUnix(a[1])


def _conn(c: list[Any]) -> ConnectionId:
    return ConnectionId(_addr(c[0]), _addr(c[1]))


def _order(a: Any, b: Any) -> str:
    return "LT" if a < b else "GT" if b < a else "EQ"


def test_meta_matches_files_and_vendored_sources() -> None:
    meta = json.loads(ph.META.read_text())
    assert meta["files"] == {ph.OUT.name: hashlib.sha256(ph.OUT.read_bytes()).hexdigest()}
    assert meta["exporter"]["image_id"] in {
        d for p in ph.PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)
    }
    for rel, digest in meta["haskell"]["sources"].items():
        assert hashlib.sha256((REPO / "vendor" / rel).read_bytes()).hexdigest() == digest, rel
    vectors = _vectors()
    assert ph.coverage(vectors) == meta["coverage"]
    assert [v["case"] for v in vectors] == [ph.generate_case(i) for i in range(ph.COUNT)]


def test_every_hash_is_haskells() -> None:
    for v in _vectors():
        c, h = v["case"], v["haskell"]
        conn = _conn(c["conn"])
        salt = c["salt"]
        assert conn.local_address.hash_with_salt(salt) == h["hash_local"], c["id"]
        assert conn.remote_address.hash_with_salt(salt) == h["hash_remote"], c["id"]
        assert peer_hash_with_salt(salt, conn) == h["hash"], c["id"]
        ha = [a.host_address if isinstance(a, SockAddrInet) else None for a in
              (conn.local_address, conn.remote_address)]  # fmt: skip
        assert ha == h["host_address"], c["id"]


def test_every_order_is_haskells() -> None:
    for v in _vectors():
        c, h = v["case"], v["haskell"]
        conn, other = _conn(c["conn"]), _conn(c["other"])
        assert _order(conn.local_address, conn.remote_address) == h["compare_addrs"], c["id"]
        assert _order(conn, other) == h["compare_other"], c["id"]
        assert (conn == other) == (h["compare_other"] == "EQ")


def test_sorting_follows_haskells_pairwise_order() -> None:
    """``sorted`` (as ``Map.toList`` lists the decision's peers) agrees with every Haskell answer."""
    pairs = [
        (_conn(v["case"]["conn"]), _conn(v["case"]["other"]), v["haskell"]) for v in _vectors()
    ]
    want = {"LT": -1, "EQ": 0, "GT": 1}
    known = {(a, b): want[h["compare_other"]] for a, b, h in pairs}
    peers = sorted({p for a, b, _ in pairs for p in (a, b)})
    rank = {p: i for i, p in enumerate(peers)}
    for (a, b), o in known.items():
        assert (rank[a] > rank[b]) - (rank[a] < rank[b]) == o


def test_tiebreak_uses_the_connection_id_hash() -> None:
    """Two peers within 5% of each other's G are ordered by Haskell's hash of the connection id."""
    v = next(v for v in _vectors() if v["haskell"]["compare_other"] != "EQ")
    salt = v["case"]["salt"]
    a, b = _conn(v["case"]["conn"]), _conn(v["case"]["other"])
    gsv = PeerGSV(sample_time=0, outbound=GSV(10**9, 0, 0), inbound=GSV(10**9, 0, 0))
    cmp = functools.partial(compare_peer_gsv, frozenset(), salt, peer_hash=peer_hash_with_salt)
    ha, hb = peer_hash_with_salt(salt, a), peer_hash_with_salt(salt, b)
    assert cmp((gsv, a), (gsv, b)) == ((ha > hb) - (ha < hb))
