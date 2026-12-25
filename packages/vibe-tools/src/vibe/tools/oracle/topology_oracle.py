"""Topology goldens from cardano-node 11.2.4: ``readTopologyFile`` and ``producerAddresses``.

Starts the 11.2.4 release binary (any image with it under
``/opt/cardano-node/bin``: the oracle toolbox image,
``vibe.tools.oracle.toolbox.DEFAULT_IMAGE``) once per topology in
:data:`CASES`, with no network, on the preview configuration, and records
what it printed:

* the ``Startup.NetworkConfig*`` trace values. ``NetworkConfig`` is
  ``producerAddresses`` of the topology ``readTopologyFile`` returned, plus
  its ledger-peer setting and snapshot path (cardano-node
  cardano-node/src/Cardano/Node/Run.hs:366-376, rendered by ``forMachine``,
  Cardano/Node/Tracing/Tracers/Startup.hs:233-242);
  ``NetworkConfigUpdateWarning``/``Info`` are ``readTopologyFile``'s own
  traces (Cardano/Node/Configuration/TopologyP2P.hs:66-108);
* for a refused topology, the lines the node printed when it stopped
  (``readTopologyFileOrError``'s ``error``, TopologyP2P.hs:145-151).

Case directory paths in the output are replaced by ``<cfg>``.

Usage (needs docker and the 11.2.4 image; nothing here runs in CI)::

    uv run python -m vibe.tools.oracle.topology_oracle [--image IMAGE]

The golden goes to ``tests/conformance/vectors/node/topology/network_config.json``
and is read by ``packages/vibe-cardano/tests/node/test_topology.py``, which
rebuilds every case's file with :func:`write_case` and runs
``vibe.cardano.node.topology`` on it.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.tools.oracle.genesis_oracle import (
    BASES,
    _image_id,
    _load_config,
    _with_startup_traces,
    extract_error_lines,
)

__all__ = ["CASES", "REPO", "VECTORS", "Case", "main", "record", "write_case"]

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/node/topology"
NODE = "/opt/cardano-node/bin/cardano-node"
DEFAULT_IMAGE = "vibe-node/haskell-oracle:11.2.4"


@dataclass(frozen=True, slots=True)
class Case:
    """One topology run.

    ``text`` is the topology file's content (``bytes`` for a non-UTF-8 file);
    ``source`` instead names a repo file to use as is. ``mode`` is the
    configuration's ``ConsensusMode``. ``path`` is where the file goes inside
    the case directory; with ``relative`` the node is started from the case
    directory with ``--topology <path>``, otherwise with the absolute path.
    ``kind`` is ``file``, ``missing`` (no file) or ``dir`` (a directory there).
    ``files`` are ``(path in the case directory, repo file)`` copies the node
    needs to keep running after the trace (a Genesis-mode node stops at once on a
    missing peer snapshot, before its traces reach stdout); vibe never reads them.
    """

    text: str | bytes | None = None
    source: str | None = None
    mode: str = "PraosMode"
    path: str = "topology.json"
    relative: bool = False
    kind: str = "file"
    files: tuple[tuple[str, str], ...] = ()


_SNAPSHOT = "infra/preview-deploy/haskell-preview/config/peer-snapshot.json"


def _j(obj: Any) -> str:
    return json.dumps(obj, indent=2)


def _ap(address: Any, port: Any = ...) -> dict[str, Any]:
    return {"address": address} if port is ... else {"address": address, "port": port}


def _topo(local: list[Any] | Any, public: list[Any] | Any = (), **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "localRoots": local,
        "publicRoots": list(public) if isinstance(public, tuple) else public,
    }
    out.update(extra)
    return out


def _group(aps: list[Any], **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"accessPoints": aps}
    out.update(kw)
    if "valency" not in kw and "hotValency" not in kw:
        out["valency"] = len(aps)
    return out


def _devnet(i: int) -> str:
    """The topology ``infra/devnet/scripts/init_env.py`` writes for node ``i``.

    cardano-testnet's ``defaultP2PTopology`` (cardano-node
    cardano-testnet/src/Testnet/Defaults.hs:574-603) encoded by
    ``networkTopologyToJSON`` (ouroboros-network
    ouroboros-network/orphan-instances/Ouroboros/Network/OrphanInstances.hs:219-239),
    then ``rewrite_topologies``: the local roots become the other two compose
    services on port 3001, both valencies their count.
    """
    services = {1: "haskell-node-1", 2: "haskell-node-2", 3: "vibe-node"}
    peers = [_ap(services[j], 3001) for j in services if j != i]
    return _j(
        {
            "bootstrapPeers": None,
            "localRoots": [
                {
                    "accessPoints": peers,
                    "advertise": False,
                    "behindFirewall": False,
                    "diffusionMode": "InitiatorAndResponder",
                    "hotValency": len(peers),
                    "trustable": True,
                    "warmValency": len(peers),
                }
            ],
            "publicRoots": [{"accessPoints": [], "advertise": False}],
            "useLedgerAfterSlot": -1,
        }
    )


# Addresses are documentation ranges (RFC 5737, RFC 3849) and example names.
_RICH = _topo(
    [
        _group(
            [_ap("relay-b.example.org", 3001), _ap("relay-a.example.org", 3001),
             _ap("relay-a.example.org", 3000), _ap("_cardano._tcp.example.org")],
            advertise=True, trustable=True, valency=2, warmValency=3,
        ),
        _group(
            [_ap("192.0.2.7", 3001), _ap("2001:db8::1", 3001), _ap("192.0.2.1", 6000),
             _ap("::ffff:192.0.2.1", 6000), _ap("::192.0.2.9", 1), _ap("::1", 2)],
            hotValency=1, behindFirewall=True, diffusionMode="InitiatorOnly",
        ),
        _group([_ap("relay-c.example.org.", 1)], valency=0, trustable=False),
    ],
    [
        {"accessPoints": [_ap("relay-a.example.org", 3001), _ap("203.0.113.5", 3001)],
         "advertise": True},
        {"accessPoints": [_ap("relay-a.example.org", 3001), _ap("pub.example.org", 3001)]},
        {"accessPoints": [_ap("203.0.113.5", 3001)], "advertise": False},
    ],
    useLedgerAfterSlot=1000,
)  # fmt: skip

_PORTS = _topo(
    [
        _group(
            [_ap("p1.example.org", 70000), _ap("p2.example.org", -1), _ap("p3.example.org", "3001"),
             _ap("p4.example.org", 1.5), _ap("p5.example.org", 2.0), _ap("p6.example.org", None),
             _ap("p7.example.org", 1e2), _ap("192.0.2.3", "1"), _ap("p8.example.org", 2**70)],
        )
    ]
)  # fmt: skip

_ADDRESSES = _topo(
    [
        _group(
            [_ap(" 192.0.2.4", 1), _ap("192.0.2.5 ", 1), _ap("192.0.2.05", 1), _ap("192.0.2", 1),
             _ap("192.0.2.256", 1), _ap("1:2:3:4:5:6:7:8", 1), _ap("2001:DB8:0:0:1:0:0:1", 1),
             _ap("fe80::1%eth0", 1), _ap("2001:db8:0:0:0:0:2:1", 1), _ap("2001:db8::", 1),
             _ap("", 1), _ap(".", 1), _ap("Relay.Example.ORG", 1)],
        )
    ]
)  # fmt: skip

_SNAPSHOT_LEDGER = _topo([], [], peerSnapshotFile="peer-snapshot.json", useLedgerAfterSlot=0)
_SNAPSHOT_NO_LEDGER = _topo([], [], peerSnapshotFile="snap/peer-snapshot.json")

_DUP_KEYS = """{
  "localRoots": [{"accessPoints": [{"address": "first.example.org", "port": 1,
                                    "address": "second.example.org", "port": 2}],
                  "valency": 1, "valency": 2}],
  "publicRoots": [],
  "publicRoots": [{"accessPoints": [{"address": "x.example.org", "port": 1}]}]
}"""

_BOOTSTRAP_TRUSTABLE = _topo(
    [_group([_ap("trusted.example.org", 3001)], trustable=True)], [], bootstrapPeers=[]
)


CASES: dict[str, Case] = {
    # -- the official and project topologies ------------------------------------------
    "mainnet-genesis": Case(
        source="vendor/cardano-node/configuration/cardano/mainnet-topology.json",
        mode="GenesisMode",
        files=(("mainnet-peer-snapshot.json", _SNAPSHOT),),
    ),
    "mainnet-praos": Case(source="vendor/cardano-node/configuration/cardano/mainnet-topology.json"),
    "empty-p2p-genesis": Case(
        source="vendor/cardano-node/configuration/cardano/testnet-template-topology-empty-p2p.json",
        mode="GenesisMode",
    ),
    "empty-p2p-praos": Case(
        source="vendor/cardano-node/configuration/cardano/testnet-template-topology-empty-p2p.json"
    ),
    "preview-genesis": Case(
        source="infra/preview-deploy/haskell-preview/config/topology.json",
        mode="GenesisMode",
        files=(("peer-snapshot.json", _SNAPSHOT),),
    ),
    "preview-praos": Case(source="infra/preview-deploy/haskell-preview/config/topology.json"),
    "preview-relative": Case(
        source="infra/preview-deploy/haskell-preview/config/topology.json", relative=True
    ),
    "devnet-node1": Case(text=_devnet(1)),
    "devnet-node2": Case(text=_devnet(2)),
    "devnet-node3": Case(text=_devnet(3)),
    # -- every field of the instances -------------------------------------------------
    "rich": Case(text=_j(_RICH)),
    "rich-genesis": Case(text=_j(_RICH), mode="GenesisMode"),
    "ports": Case(text=_j(_PORTS)),
    "addresses": Case(text=_j(_ADDRESSES)),
    "dup-keys": Case(text=_DUP_KEYS),
    "equal-keys": Case(
        text=_j(
            _topo(
                [_group([_ap("192.0.2.1", 1), _ap("::ffff:192.0.2.1", 1), _ap("::ffff:192.0.2.2", 1),
                         _ap("192.0.2.2", 1), _ap("e.example.org", 1), _ap("e.example.org.", 1)])],
                [{"accessPoints": [_ap("192.0.2.1", 1), _ap("::ffff:192.0.2.1", 1)], "advertise": True},
                 {"accessPoints": [_ap("::ffff:192.0.2.3", 1)]},
                 {"accessPoints": [_ap("192.0.2.3", 1), _ap("192.0.2.1", 1)], "advertise": True}],
            )
        )
    ),
    "spaces-and-unicode": Case(
        text=_j(
            _topo(
                [_group([_ap("192.0.2.6\u00a0", 1), _ap("192.0.2.6\t", 1), _ap("192.0.2.6\n", 1),
                         _ap("  192.0.2.8  ", 1), _ap("\u00e9.example.org", 1), _ap("z.example.org", 1),
                         _ap("::1 ", 1), _ap("::1\n", 1), _ap("192.0.2.9 x", 1),
                         _ap("::2\u00a0", 1), _ap("::3\u2003", 1), _ap("::4\u0085", 1)])]
            )
        )
    ),
    "nulls": Case(
        text=_j(
            _topo(
                [_group([_ap("n.example.org", 1)], advertise=None, trustable=None,
                        behindFirewall=None, warmValency=None, diffusionMode=None)],
                [{"accessPoints": [], "advertise": None}],
                useLedgerAfterSlot=None, peerSnapshotFile=None, bootstrapPeers=None,
            )
        )
    ),  # fmt: skip
    "minimal": Case(text='{"localRoots": [], "publicRoots": []}'),
    "unknown-keys": Case(
        text=_j(_topo([_group([], valency=1, extra="x")], [], Producers=[], topologyVersion=2))
    ),
    "valency-string-hot-number": Case(
        text=_j(_topo([_group([_ap("v.example.org", 1)], valency="2", hotValency=3)]))
    ),
    "ledger-always": Case(text=_j(_topo([], [], useLedgerAfterSlot=0))),
    "ledger-fraction": Case(text=_j(_topo([], [], useLedgerAfterSlot=1.5))),
    "ledger-small-fraction": Case(text=_j(_topo([], [], useLedgerAfterSlot=0.25))),
    "ledger-negative": Case(text=_j(_topo([], [], useLedgerAfterSlot=-7))),
    "ledger-negative-fraction": Case(text=_j(_topo([], [], useLedgerAfterSlot=-0.5))),
    "ledger-big": Case(text=_j(_topo([], [], useLedgerAfterSlot=2**64 + 5))),
    "snapshot-ledger-genesis": Case(
        text=_j(_SNAPSHOT_LEDGER), mode="GenesisMode", files=(("peer-snapshot.json", _SNAPSHOT),)
    ),
    "snapshot-ledger-praos": Case(text=_j(_SNAPSHOT_LEDGER)),
    "snapshot-no-ledger-praos": Case(text=_j(_SNAPSHOT_NO_LEDGER)),
    "snapshot-no-ledger-genesis": Case(text=_j(_SNAPSHOT_NO_LEDGER), mode="GenesisMode"),
    "snapshot-subdir": Case(text=_j(_SNAPSHOT_LEDGER), path="sub/dir/topology.json"),
    "snapshot-relative": Case(text=_j(_SNAPSHOT_LEDGER), relative=True),
    "snapshot-relative-subdir": Case(text=_j(_SNAPSHOT_LEDGER), path="sub/t.json", relative=True),
    "snapshot-absolute": Case(
        text=_j(_topo([], [], peerSnapshotFile="/opt/snap.json", useLedgerAfterSlot=0))
    ),
    "ledger-no-snapshot-genesis": Case(text=_j(_topo([], [], useLedgerAfterSlot=0)), mode="GenesisMode"),
    "bootstrap-genesis": Case(
        text=_j(_topo([], [], bootstrapPeers=[_ap("b.example.org", 3001)])), mode="GenesisMode"
    ),
    "bootstrap-empty-trustable": Case(text=_j(_BOOTSTRAP_TRUSTABLE)),
    "bootstrap-empty-trustable-genesis": Case(text=_j(_BOOTSTRAP_TRUSTABLE), mode="GenesisMode"),
    # -- refusals ----------------------------------------------------------------------
    "simpleview-node-0": Case(
        source="vendor/cardano-node/configuration/defaults/simpleview/topology-node-0.json"
    ),
    "local-missing-access-points": Case(text=_j(_topo([{"valency": 1}]))),
    "public-missing-access-points": Case(text=_j(_topo([], [{"advertise": True}]))),
    "valency-string": Case(text=_j(_topo([_group([], valency="1")]))),
    "valency-missing": Case(text=_j(_topo([{"accessPoints": []}]))),
    "valency-fraction": Case(text=_j(_topo([_group([], valency=1.5)]))),
    "hot-valency-string": Case(text=_j(_topo([_group([], hotValency="1")]))),
    "warm-valency-string": Case(text=_j(_topo([_group([], warmValency="1")]))),
    "warm-valency-fraction": Case(text=_j(_topo([_group([], warmValency=1.5)]))),
    "warm-valency-huge": Case(text=_j(_topo([_group([], warmValency=2**70)]))),
    "local-advertise-string": Case(text=_j(_topo([_group([], advertise="yes")]))),
    "public-advertise-number": Case(
        text=_j(_topo([], [{"accessPoints": [], "advertise": 1}]))
    ),
    "trustable-string": Case(text=_j(_topo([_group([], trustable="true")]))),
    "behind-firewall-string": Case(text=_j(_topo([_group([], behindFirewall="no")]))),
    "diffusion-mode-unknown": Case(text=_j(_topo([_group([], diffusionMode="Both")]))),
    "diffusion-mode-number": Case(text=_j(_topo([_group([], diffusionMode=1)]))),
    "address-number": Case(text=_j(_topo([_group([_ap(5, 1)])]))),
    "address-missing": Case(text=_j(_topo([_group([{"port": 1}])]))),
    "access-point-string": Case(text=_j(_topo([_group(["relay.example.org:3001"])]))),
    "access-points-object": Case(text=_j(_topo([_group({}, valency=1)]))),
    "address-zero-v4": Case(text=_j(_topo([], [{"accessPoints": [_ap("0.0.0.0", 1)]}]))),
    "address-zero-v6": Case(text=_j(_topo([_group([_ap("x.example.org", 1), _ap("::", 1)])]))),
    "local-roots-object": Case(text=_j(_topo({}))),
    "local-roots-missing": Case(text=_j({"publicRoots": []})),
    "local-roots-null": Case(text=_j(_topo(None))),
    "local-root-not-object": Case(text=_j(_topo([_group([]), 5]))),
    "public-roots-missing": Case(text=_j({"localRoots": []})),
    "public-roots-object": Case(text=_j(_topo([], {}))),
    "public-root-not-object": Case(text=_j(_topo([], ["x"]))),
    "top-level-array": Case(text="[]"),
    "top-level-null": Case(text="null"),
    "ledger-string": Case(text=_j(_topo([], [], useLedgerAfterSlot="abc"))),
    "ledger-bool": Case(text=_j(_topo([], [], useLedgerAfterSlot=True))),
    "ledger-object": Case(text=_j(_topo([], [], useLedgerAfterSlot={"slot": 1}))),
    "ledger-array": Case(text=_j(_topo([], [], useLedgerAfterSlot=[1, "a", None]))),
    "snapshot-number": Case(text=_j(_topo([], [], peerSnapshotFile=5))),
    "bootstrap-object": Case(text=_j(_topo([], [], bootstrapPeers={}))),
    "bootstrap-element-number": Case(text=_j(_topo([], [], bootstrapPeers=[5]))),
    "bootstrap-empty-untrusted": Case(text=_j(_topo([_group([_ap("u.example.org", 1)])], [], bootstrapPeers=[]))),
    "bootstrap-empty-trustable-no-access-points": Case(
        text=_j(_topo([_group([], valency=1, trustable=True)], [], bootstrapPeers=[]))
    ),
    "bootstrap-empty-genesis": Case(text=_j(_topo([], [], bootstrapPeers=[])), mode="GenesisMode"),
    "first-error-wins": Case(
        text=_j(_topo([_group([], advertise="x", warmValency="y")], {}, useLedgerAfterSlot="z"))
    ),
    "syntax-truncated": Case(text='{"localRoots": ['),
    "syntax-trailing-comma": Case(text='{"localRoots": [], "publicRoots": [],}'),
    "syntax-empty": Case(text=""),
    "syntax-nan": Case(text='{"localRoots": [], "publicRoots": [], "useLedgerAfterSlot": NaN}'),
    "syntax-trailing-data": Case(text='{"localRoots": [], "publicRoots": []} x'),
    "syntax-bad-utf8": Case(text=b'{"localRoots": [], "publicRoots": [], "x": "\xff"}'),
    "file-missing": Case(kind="missing"),
    "file-directory": Case(kind="dir"),
}  # fmt: skip
"""Every case, by name. The vendored and project files are used as they are."""


def case_bytes(case: Case) -> bytes | None:
    """The topology file's bytes (``None`` for ``missing``/``dir``)."""
    if case.kind != "file":
        return None
    if case.source is not None:
        return (REPO / case.source).read_bytes()
    assert case.text is not None
    return case.text.encode() if isinstance(case.text, str) else case.text


def write_case(case: Case, case_dir: Path) -> Path:
    """Create ``case``'s topology under ``case_dir``; return the ``--topology`` argument.

    The argument is ``case.path`` itself for a ``relative`` case (the node is
    started from ``case_dir``), else the absolute path.
    """
    target = case_dir / case.path
    target.parent.mkdir(parents=True, exist_ok=True)
    data = case_bytes(case)
    if case.kind == "dir":
        target.mkdir()
    elif data is not None:
        target.write_bytes(data)
    for dest, src in case.files:
        shutil.copyfile(REPO / src, case_dir / dest)
    return Path(case.path) if case.relative else target


def _base_config(dest: Path, mode: str) -> Path:
    """The preview configuration (``BASES["env"]``) with ``ConsensusMode`` set and
    the ``Startup`` traces on stdout in machine format.
    """
    src, name = BASES["env"]
    shutil.copytree(src, dest, ignore=shutil.ignore_patterns("*.log", "db", "topology*.json"))
    cfg = _with_startup_traces(_load_config(dest / name))
    cfg["Configuration"].setdefault("Consensus", {})["ConsensusMode"] = mode
    (dest / "config.json").write_text(json.dumps(cfg, indent=2))
    return dest / "config.json"


_NS_PREFIX = "Startup.NetworkConfig"


def _traces(log: str, case_dir: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in log.split("\n"):  # not splitlines: a trace may hold U+0085
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(obj.get("ns", "")).startswith(_NS_PREFIX):
            text = json.dumps(obj.get("data") or {}).replace(case_dir, "<cfg>")
            out.append({"ns": obj["ns"], "data": json.loads(text)})
    return out


def record(image: str, timeout_s: int, jobs: int) -> dict[str, Any]:
    """Run every case; ``{name: {"exit", "traces", "lines"}}``."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cases_dir, logs_dir = root / "cases", root / "logs"
        cases_dir.mkdir()
        logs_dir.mkdir()
        logs_dir.chmod(0o777)
        for mode in ("PraosMode", "GenesisMode"):
            _base_config(root / f"base-{mode}", mode)
        lines: list[str] = []
        for i, (name, case) in enumerate(CASES.items()):
            d = cases_dir / name
            d.mkdir()
            write_case(case, d)
            topo = case.path if case.relative else f"/cases/{name}/{case.path}"
            lines.append(
                f"cd /cases/{name} && timeout {timeout_s} {NODE} run "
                f"--config /base-{case.mode}/config.json --topology {topo} "
                f"--database-path /tmp/db-{name} --socket-path /tmp/s-{name} "
                f"--host-addr 127.0.0.1 --port {4000 + i} "
                f"> /out/{name}.log 2>&1; echo $? > /out/{name}.exit"
            )
        (root / "jobs.txt").write_text("\n".join(lines) + "\n")
        mounts = ["-v", f"{cases_dir}:/cases:ro", "-v", f"{logs_dir}:/out",
                  "-v", f"{root / 'jobs.txt'}:/jobs.txt:ro"]  # fmt: skip
        for mode in ("PraosMode", "GenesisMode"):
            mounts += ["-v", f"{root / f'base-{mode}'}:/base-{mode}:ro"]
        script = f"tr '\\n' '\\0' < /jobs.txt | xargs -0 -P {jobs} -I CMD sh -c CMD; true"
        subprocess.run(
            ["docker", "run", "--rm", "--network", "none", *mounts,
             "--entrypoint", "sh", image, "-c", script],
            check=True,
        )  # fmt: skip
        result: dict[str, Any] = {}
        for name in CASES:
            code = int((logs_dir / f"{name}.exit").read_text())
            log = (logs_dir / f"{name}.log").read_text(errors="replace")
            cdir = f"/cases/{name}"
            result[name] = {
                "exit": "running" if code == 124 else code,
                "traces": _traces(log, cdir),
                "lines": extract_error_lines(log, cdir),
            }
        return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="topology_oracle", description=__doc__.split("\n")[0])
    p.add_argument("--image", default=os.environ.get("VIBE_ORACLE_IMAGE") or DEFAULT_IMAGE)
    p.add_argument("--timeout", type=int, default=15, help="seconds a starting node may run")
    p.add_argument("--jobs", type=int, default=6, help="nodes started at once")
    args = p.parse_args(argv)
    cases = record(args.image, args.timeout, args.jobs)
    VECTORS.mkdir(parents=True, exist_ok=True)
    meta = {
        "producer": "vibe.tools.oracle.topology_oracle",
        "cardano_node": "11.2.4 (git rev 206291115de9cc2c6661827e60748468062f421b)",
        "image": args.image,
        "image_id": _image_id(args.image),
        "base_config": "infra/preview-deploy/haskell-preview/config/config.json",
    }
    out = VECTORS / "network_config.json"
    out.write_text(json.dumps({"meta": meta, "cases": cases}, indent=1) + "\n")
    print(f"wrote {out.relative_to(REPO)} ({len(cases)} cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
