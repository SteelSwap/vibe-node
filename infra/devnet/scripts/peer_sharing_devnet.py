#!/usr/bin/env python3
"""Files and verdict for the M7.7.5 peer-sharing devnet check (peer_sharing_capture.sh).

Standard library only: it runs on the devnet host's own python3.

``prepare``: from the environment's ``configuration.yaml`` and node3's
``topology.json``, write into ``--out`` the configuration both nodes of the
check run with (``PeerSharing: true``, the genesis files named by absolute
``/env`` paths, since the file is mounted outside ``/env``) and
``vibe-topology.json``: node3's topology with each compose service name
replaced by that container's IP literal. vibe's peer-sharing server shares
only IP literals (``network/peersharing.py``; Haskell's server holds
``SockAddr`` values), so with service names it would share nothing.

``psrelay``: ``psrelay-topology.json`` for the PeerSharing relay: one local
root, vibe-relay's IP literal, not advertised, and no ledger peers
(``useLedgerAfterSlot`` -1; ``networkTopologyFromJSON``,
ouroboros-network/orphan-instances/Ouroboros/Network/OrphanInstances.hs:206-217,
:250-256). vibe is then the relay's only source of new peers.

``check``: the octet check over one ``n2n_peer_sharing_capture.py`` output.
The relay shares a peer only after it has connected to it with no failure
(``getPeerSharingResponsePeers``,
ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/KnownPeers.hs:580-592),
so a Haskell node with no other source shares haskell-node-1/2 only if vibe
gave it their right octets. The IPv4 word is read as Haskell writes it on a
little-endian host (``encodeRemoteAddress``,
ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-42).
Writes ``summary.json``; exit 0 pass, 1 fail, 2 void.
"""

from __future__ import annotations

import argparse
import datetime
import ipaddress
import json
import re
import sys
from pathlib import Path

PORT = 3001


def _now() -> str:
    t = datetime.datetime.now(datetime.UTC)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def patch_config(cfg: dict, env_dir: str = "/env") -> dict:
    """``PeerSharing: true`` and absolute genesis paths, in either config format."""
    body = cfg["Configuration"] if "Configuration" in cfg else cfg
    proto = body.get("Protocol", body)
    for key, value in list(proto.items()):
        if key.endswith("GenesisFile") and isinstance(value, str) and not value.startswith("/"):
            proto[key] = f"{env_dir}/{value}"
    if "Configuration" in cfg:
        body.setdefault("Network", {})["PeerSharing"] = True
    else:
        body["PeerSharing"] = True
    return cfg


def ip_topology(topo: dict, ips: dict[str, str]) -> dict:
    """``topo`` with every access point's service name replaced by its IP literal."""
    for group in topo["localRoots"]:
        for ap in group["accessPoints"]:
            name = ap["address"]
            if name in ips:
                ap["address"] = ips[name]
            else:
                ipaddress.ip_address(name)  # neither mapped nor a literal: refuse
    return topo


def psrelay_topology(vibe_ip: str, port: int = PORT) -> dict:
    return {
        "localRoots": [
            {
                "accessPoints": [{"address": vibe_ip, "port": port}],
                "advertise": False,
                "trustable": False,
                "hotValency": 1,
                "warmValency": 1,
            }
        ],
        "publicRoots": [],
        "useLedgerAfterSlot": -1,
    }


def _head(b: bytes, i: int) -> tuple[int, int | None, int]:
    major, ai = b[i] >> 5, b[i] & 31
    i += 1
    if ai < 24:
        return major, ai, i
    if ai == 31:
        return major, None, i
    size = 1 << (ai - 24)
    return major, int.from_bytes(b[i : i + size], "big"), i + size


def decode_share_peers(data: bytes) -> list[tuple[str, int]]:
    """``MsgSharePeers``: ``[1, [* [0, w32, port] / [1, w32 x4, port]]]``."""
    major, n, i = _head(data, 0)
    tag_major, tag, i = _head(data, i)
    if major != 4 or n != 2 or (tag_major, tag) != (0, 1):
        raise ValueError(f"not MsgSharePeers: {data.hex()}")
    major, count, i = _head(data, i)
    if major != 4:
        raise ValueError(f"peer list is not an array: {data.hex()}")
    peers = []
    while (count is None and data[i] != 0xFF) or (count is not None and len(peers) < count):
        _m, _n, i = _head(data, i)
        _m, kind, i = _head(data, i)
        if kind not in (0, 1):
            raise ValueError(f"unknown address tag {kind}: {data.hex()}")
        words = []
        for _ in range(1 if kind == 0 else 4):
            _m, w, i = _head(data, i)
            words.append(w)
        _m, port, i = _head(data, i)
        if kind == 0:
            peers.append((str(ipaddress.IPv4Address(words[0].to_bytes(4, "little"))), port))
        else:
            packed = b"".join(w.to_bytes(4, "big") for w in words)
            peers.append((str(ipaddress.IPv6Address(packed)), port))
    return peers


def reversed_ip(ip: str) -> str:
    return ".".join(reversed(ip.split(".")))


def _addr(spec: str) -> tuple[str, int]:
    ip, _, port = spec.rpartition(":")
    return ip.strip("[]"), int(port)


def _vibe_facts(log: str) -> dict:
    return {
        "tracebacks": log.count("Traceback (most recent call last)"),
        "keyless_start": "Node started: receive, serve and chainsel threads" in log,
        "forge_start": "Node started: receive, serve, forge and chainsel threads" in log,
    }


def check(args: argparse.Namespace) -> tuple[str, str, dict]:
    expected = {_addr(e) for e in args.expect}
    vibe = _addr(args.vibe)
    rev = {(reversed_ip(ip), p) for ip, p in expected if reversed_ip(ip) != ip}
    facts: dict = {"attempt": args.attempt, "expected": sorted(f"{i}:{p}" for i, p in expected)}
    vlog = Path(args.vibe_log).read_text(errors="replace") if args.vibe_log else ""
    facts["vibe"] = dict(_vibe_facts(vlog), running=args.vibe_running == "true")
    plog = Path(args.psrelay_log).read_text(errors="replace") if args.psrelay_log else ""
    share_lines = [x for x in plog.splitlines() if "PeerShar" in x]
    log_ips = {m for x in share_lines for m in re.findall(r"\b\d+\.\d+\.\d+\.\d+\b", x)}
    facts["psrelay_peer_share_trace_lines"] = len(share_lines)
    facts["psrelay_log_reversed"] = sorted(log_ips & {ip for ip, _ in rev})
    path = Path(args.capture)
    if not path.is_file():
        return "void", "the capture wrote no file", facts
    try:
        rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    except ValueError:
        return "void", "the capture file is not JSON lines", facts
    facts["raw_requests"] = [
        {"sent_hex": r["sent_hex"], "outcome": r.get("outcome")}
        for r in rows
        if r["kind"] == "raw-request"
    ]
    hs = [r for r in rows if r["kind"] == "handshake"]
    if not hs or not hs[0]["received_hex"].startswith("8301"):
        return "void", "haskell-psrelay refused the capture's handshake", facts
    share = [r for r in rows if r["kind"] == "share-peers"]
    if not share:
        return "void", "haskell-psrelay closed the capture before MsgSharePeers", facts
    try:
        shared = set(decode_share_peers(bytes.fromhex(share[0]["received_hex"])))
    except (ValueError, IndexError, TypeError) as exc:
        return "void", f"undecodable MsgSharePeers: {exc}", facts
    learned, reversed_hits = shared & expected, shared & rev
    unknown = shared - expected - {vibe}
    facts.update(
        shared=sorted(f"{i}:{p}" for i, p in shared),
        learned=sorted(f"{i}:{p}" for i, p in learned),
        reversed=sorted(f"{i}:{p}" for i, p in reversed_hits),
        unknown=sorted(f"{i}:{p}" for i, p in unknown),
    )
    v = facts["vibe"]
    if not v["running"]:
        return "fail", "vibe-relay stopped", facts
    if v["tracebacks"] or v["forge_start"] or not v["keyless_start"]:
        return "fail", "vibe-relay: traceback, or not the keyless start", facts
    if reversed_hits or facts["psrelay_log_reversed"]:
        return "fail", "a byte-reversed address reached haskell-psrelay", facts
    if unknown:
        return "fail", "haskell-psrelay shares an address vibe was not given", facts
    if not learned:
        return "fail", "haskell-psrelay shares no address it could only learn from vibe", facts
    return (
        "pass",
        f"haskell-psrelay learned {len(learned)} address(es) from vibe, octets right",
        facts,
    )


def write_summary(out: str, verdict: str, reason: str, facts: dict | None = None) -> int:
    summary = {"verdict": verdict, "reason": reason, "module": "M7.7.5", "at": _now()}
    summary.update(facts or {})
    Path(out).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(f"peer-sharing check: {verdict}: {reason}")
    return {"pass": 0, "fail": 1}.get(verdict, 2)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--config", required=True)
    p.add_argument("--topology", required=True)
    p.add_argument("--ip", action="append", default=[], help="service=IP")
    p.add_argument("--out", required=True)
    p = sub.add_parser("psrelay")
    p.add_argument("--vibe", required=True, help="vibe-relay's IP literal")
    p.add_argument("--out", required=True)
    p = sub.add_parser("check")
    p.add_argument("--capture", required=True)
    p.add_argument("--expect", action="append", default=[], help="ip:port vibe was given")
    p.add_argument("--vibe", required=True, help="vibe-relay's ip:port")
    p.add_argument("--vibe-log", default="")
    p.add_argument("--vibe-running", default="false")
    p.add_argument("--psrelay-log", default="")
    p.add_argument("--attempt", type=int, default=1)
    p.add_argument("--out", required=True)
    p = sub.add_parser("void")
    p.add_argument("--reason", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("mark")
    p.add_argument("name")
    p.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    out = Path(args.out)
    if args.cmd == "prepare":
        cfg = patch_config(json.loads(Path(args.config).read_text()))
        ips = dict(x.split("=", 1) for x in args.ip)
        topo = ip_topology(json.loads(Path(args.topology).read_text()), ips)
        (out / "configuration.yaml").write_text(json.dumps(cfg, indent=4) + "\n")
        (out / "vibe-topology.json").write_text(json.dumps(topo, indent=4) + "\n")
        return 0
    if args.cmd == "psrelay":
        topo = psrelay_topology(str(ipaddress.ip_address(args.vibe)))
        (out / "psrelay-topology.json").write_text(json.dumps(topo, indent=4) + "\n")
        return 0
    if args.cmd == "mark":
        text = out.read_text() if out.is_file() else ""
        marks = json.loads(text) if text.strip() else {}
        marks[args.name] = _now()
        out.write_text(json.dumps(marks, sort_keys=True) + "\n")
        return 0
    if args.cmd == "void":
        return write_summary(args.out, "void", args.reason)
    return write_summary(args.out, *check(args))


if __name__ == "__main__":
    sys.exit(main())
