#!/usr/bin/env python3
"""Files and verdict for the M7.7.5 peer-sharing devnet check (peer_sharing_capture.sh).

Standard library only: it runs on the devnet host's own python3.

``prepare``: from the environment's ``configuration.yaml`` and node3's
``topology.json``, write into ``--out`` the configuration both nodes of the
check run with (``PeerSharing: true``, the genesis files named by absolute
``/env`` paths, since the file is mounted outside ``/env``, and the
``Net.PeerSelection.Selection`` traces at ``Debug``: the environment silences
``Net.PeerSelection``, and ``severityFor`` makes ``PeerShareResults`` a
``Debug`` trace, ouroboros-network tracing/.../Governor/TracePeerSelection.hs:541) and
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
An empty share alone does not blame vibe: the relay's ``PeerShareResults``
traces (``TracePeerShareResults``, Governor/Types.hs:1752, traced by
``jobPeerShare``'s ``handler`` and ``jobPhase1``, Governor/KnownPeers.hs:288-292,
:299-324) say
whether it asked vibe and what vibe answered. No answer from vibe (or only
``PeerSharingNotRegisteredYet``, a Haskell-side state) is void, and so is an
answer naming haskell-node-1/2 that the relay has not connected to yet; a
failed request (``Left``) or answers naming neither Haskell node is a fail.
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


#: The governor's tracer (``mkDiffusionTracers``, cardano-node
#: Cardano/Node/Tracing/Tracers.hs:573-651).
SELECTION_NS = "Net.PeerSelection.Selection"


def patch_config(cfg: dict, env_dir: str = "/env") -> dict:
    """``PeerSharing: true``, absolute genesis paths and the governor's Debug traces."""
    body = cfg["Configuration"] if "Configuration" in cfg else cfg
    proto = body.get("Protocol", body)
    for key, value in list(proto.items()):
        if key.endswith("GenesisFile") and isinstance(value, str) and not value.startswith("/"):
            proto[key] = f"{env_dir}/{value}"
    if "Configuration" in cfg:
        body.setdefault("Network", {})["PeerSharing"] = True
    else:
        body["PeerSharing"] = True
    # The trace options sit under HermodTracing in the envelope format, at the
    # top in the flat one; the newer key is Options. Left alone when absent.
    for holder in (body.get("HermodTracing"), body):
        if not isinstance(holder, dict):
            continue
        key = next(
            (k for k in ("TraceOptions", "Options") if isinstance(holder.get(k), dict)), None
        )
        if key:
            holder[key][SELECTION_NS] = {"severity": "Debug"}
            break
    return cfg


def ip_topology(
    topo: dict,
    ips: dict[str, str],
    advertise: bool | None = None,
    never: tuple[tuple[str, int], ...] = (),
) -> dict:
    """``topo`` with every access point's service name replaced by its IP literal.

    ``advertise`` sets every local root group's ``advertise``; ``never`` adds
    one more group, advertised, of addresses that refuse connections: Haskell
    shares a known peer only once it has connected to it
    (``knownSuccessfulConnection``, ``getPeerSharingResponsePeers``,
    ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/KnownPeers.hs:580-592),
    so these must never be shared.
    """
    for group in topo["localRoots"]:
        for ap in group["accessPoints"]:
            name = ap["address"]
            if name in ips:
                ap["address"] = ips[name]
            else:
                ipaddress.ip_address(name)  # neither mapped nor a literal: refuse
        if advertise is not None:
            group["advertise"] = advertise
    if never:
        topo["localRoots"].append(
            {
                "accessPoints": [
                    {"address": str(ipaddress.ip_address(ip)), "port": port} for ip, port in never
                ],
                "advertise": True,
                "behindFirewall": False,
                "diffusionMode": "InitiatorAndResponder",
                "hotValency": len(never),
                "trustable": False,
                "warmValency": len(never),
            }
        )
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


def vibe_share_results(lines: list[str], vibe_ip: str) -> list:
    """The relay's ``PeerShareResults`` entries for vibe: ``{"Left": e}`` or ``{"Right": r}``.

    The trace is ``{"kind": "PeerShareResults", "result": [[addr, either]]}``
    (``forMachine``, TracePeerSelection.hs:117-120), the address
    ``{"address", "port"}`` (``instance ToJSON RemoteAddress``,
    ouroboros-network/orphan-instances/Ouroboros/Network/OrphanInstances.hs:488-499)
    and ``r`` a list of addresses or ``"PeerSharingNotRegisteredYet"``
    (``instance ToJSON (PeerSharingResult addr)``, :449-452).
    """
    out = []
    for line in lines:
        if "PeerShareResults" not in line:
            continue
        try:
            data = json.loads(line[line.index("{") :]).get("data", {})
        except (ValueError, AttributeError):
            continue
        if not isinstance(data, dict) or data.get("kind") != "PeerShareResults":
            continue
        for entry in data.get("result") or []:
            if (
                isinstance(entry, list)
                and len(entry) == 2
                and isinstance(entry[0], dict)
                and entry[0].get("address") == vibe_ip
            ):
                out.append(entry[1])
    return out


def _no_learned_verdict(results: list, expected: set[tuple[str, int]]) -> tuple[str, str]:
    """Why the relay shares nothing from vibe: Haskell-side timing (void) or vibe (fail)."""
    answers = [
        r["Right"] for r in results if isinstance(r, dict) and isinstance(r.get("Right"), list)
    ]
    errors = [r["Left"] for r in results if isinstance(r, dict) and "Left" in r]
    named = {
        (a.get("address"), int(a.get("port", 0)))
        for ans in answers
        for a in ans
        if isinstance(a, dict) and str(a.get("port", "")).isdigit()
    }
    if named & expected:
        return "void", "vibe shared a Haskell node, haskell-psrelay has not connected to it yet"
    if answers:
        return "fail", "vibe's peer-share answers to haskell-psrelay name neither Haskell node"
    if errors:
        return (
            "fail",
            f"haskell-psrelay's peer-share request to vibe failed: {str(errors[0])[:200]}",
        )
    return "void", "haskell-psrelay logged no peer-share answer from vibe yet"


def check_control(args: argparse.Namespace) -> tuple[str, str, dict]:
    """The advertise-false control: vibe's own answers to the relay name no Haskell node.

    Read from the relay's ``PeerShareResults`` traces (what vibe answered), not
    from what the relay shares: with nothing learned it shares no one either way.
    """
    named_ok = {_addr(e) for e in args.expect} | {_addr(e) for e in args.never}
    vibe = _addr(args.vibe)
    vlog = Path(args.vibe_log).read_text(errors="replace") if args.vibe_log else ""
    plog = Path(args.psrelay_log).read_text(errors="replace") if args.psrelay_log else ""
    facts: dict = {
        "phase": "control",
        "vibe": dict(_vibe_facts(vlog), running=args.vibe_running == "true"),
    }
    results = vibe_share_results([x for x in plog.splitlines() if "PeerShar" in x], vibe[0])
    facts["psrelay_results_from_vibe"] = results
    answers = [
        r["Right"] for r in results if isinstance(r, dict) and isinstance(r.get("Right"), list)
    ]
    errors = [r["Left"] for r in results if isinstance(r, dict) and "Left" in r]
    named = {
        (a.get("address"), int(a.get("port", 0)))
        for ans in answers
        for a in ans
        if isinstance(a, dict) and str(a.get("port", "")).isdigit()
    }
    facts["named"] = sorted(f"{i}:{p}" for i, p in named)
    v = facts["vibe"]
    if not v["running"]:
        return "fail", "control: vibe-relay stopped", facts
    if v["tracebacks"] or v["forge_start"] or not v["keyless_start"]:
        return "fail", "control: vibe-relay: traceback, or not the keyless start", facts
    if named & named_ok:
        shared = ", ".join(sorted(f"{i}:{p}" for i, p in named & named_ok))
        return "fail", f"control: with advertise false vibe shared {shared}", facts
    if errors:
        return (
            "fail",
            f"control: the relay's request to vibe failed: {str(errors[0])[:200]}",
            facts,
        )
    if answers:
        return "pass", f"control: vibe answered {len(answers)} request(s), no peer shared", facts
    return "void", "control: haskell-psrelay logged no peer-share answer from vibe yet", facts


def check(args: argparse.Namespace) -> tuple[str, str, dict]:
    expected = {_addr(e) for e in args.expect}
    never = {_addr(e) for e in args.never}
    vibe = _addr(args.vibe)
    rev = {(reversed_ip(ip), p) for ip, p in expected if reversed_ip(ip) != ip}
    facts: dict = {"attempt": args.attempt, "expected": sorted(f"{i}:{p}" for i, p in expected)}
    vlog = Path(args.vibe_log).read_text(errors="replace") if args.vibe_log else ""
    facts["vibe"] = dict(_vibe_facts(vlog), running=args.vibe_running == "true")
    plog = Path(args.psrelay_log).read_text(errors="replace") if args.psrelay_log else ""
    share_lines = [x for x in plog.splitlines() if "PeerShar" in x]
    log_ips = {m for x in share_lines for m in re.findall(r"\b\d+\.\d+\.\d+\.\d+\b", x)}
    facts["psrelay_peer_share_trace_lines"] = len(share_lines)
    results = vibe_share_results(share_lines, vibe[0])
    facts["psrelay_results_from_vibe"] = results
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
    unknown = shared - expected - never - {vibe}
    never_named = (
        shared
        | {
            (a.get("address"), int(a.get("port", 0)))
            for r in results
            if isinstance(r, dict) and isinstance(r.get("Right"), list)
            for a in r["Right"]
            if isinstance(a, dict) and str(a.get("port", "")).isdigit()
        }
    ) & never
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
    if never_named:
        return "fail", "a peer vibe never connected to was shared", facts
    if unknown:
        return "fail", "haskell-psrelay shares an address vibe was not given", facts
    if not learned:
        return (*_no_learned_verdict(results, expected), facts)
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
    p.add_argument("--advertise", choices=("true", "false"), default=None)
    p.add_argument("--never", action="append", default=[], help="ip:port that refuses")
    p.add_argument("--out", required=True)
    p = sub.add_parser("psrelay")
    p.add_argument("--vibe", required=True, help="vibe-relay's IP literal")
    p.add_argument("--out", required=True)
    for name in ("check", "check-control"):
        p = sub.add_parser(name)
        p.add_argument("--expect", action="append", default=[], help="ip:port vibe was given")
        p.add_argument("--never", action="append", default=[], help="ip:port never connected")
        p.add_argument("--vibe", required=True, help="vibe-relay's ip:port")
        p.add_argument("--vibe-log", default="")
        p.add_argument("--vibe-running", default="false")
        p.add_argument("--psrelay-log", default="")
        p.add_argument("--out", required=True)
        if name == "check":
            p.add_argument("--capture", required=True)
            p.add_argument("--attempt", type=int, default=1)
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
        adv = None if args.advertise is None else args.advertise == "true"
        never = tuple(_addr(e) for e in args.never)
        topo = ip_topology(json.loads(Path(args.topology).read_text()), ips, adv, never)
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
    if args.cmd == "check-control":
        return write_summary(args.out, *check_control(args))
    return write_summary(args.out, *check(args))


if __name__ == "__main__":
    sys.exit(main())
