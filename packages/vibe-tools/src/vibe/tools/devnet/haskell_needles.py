"""Error needles in the Haskell devnet nodes' logs (the M7.7.12c cutover battery).

The devnet's Haskell 11.2.4 nodes log in trace-dispatcher's machine format,
one JSON object per line, with ``Net.Mux.Remote`` at ``Info`` and
``ChainSync.Client`` at ``Warning`` (the devnet ``configuration.yaml``). A
passive window in which vibe-relay follows both nodes must show none of:

``exceeded_time_limit``
    ``ExceededTimeLimit``: a mini-protocol state held past its time limit.
    ``ProtocolLimitFailure``'s ``Show`` writes ``ExceededTimeLimit (<protocol>)
    <agency> (<state>)`` (ouroboros-network
    ``ouroboros-network/api/lib/Ouroboros/Network/Protocol/Limits.hs:42-77``);
    the mux exit and the connection-manager traces carry it shown.
``mux_exception_exit``
    ``Mux.TraceExceptionExit``: a mini-protocol ended with an exception
    (``forMachine`` of ``TraceExceptionExit``, kind ``Mux.TraceExceptionExit``,
    message ``Miniprotocol terminated with exception``, severity ``Notice``;
    ``ouroboros-network/tracing/Network/Mux/Tracing.hs:383-389``).
``mux_error``
    A ``Network.Mux.Trace`` ``Error`` (``network-mux/src/Network/Mux/Trace.hs:60-87``):
    its constructors as ``Show`` writes them (``BearerClosed``,
    ``IngressQueueOverRun``, ``SDUReadTimeout``, ...), or its
    ``displayException`` texts (``bearer closed:``, ``ingress queue overrun
    for``, ``SDU read timeout expired``, ..., ``Trace.hs:93-111``), and the
    bearer's timeout traces ``Mux.TraceSDUReadTimeoutException`` /
    ``Mux.TraceSDUWriteTimeoutException`` (``Tracing.hs:120-127``).
    ``MuxError`` (the type's name before network-mux renamed it ``Error``),
    which the other battery steps grep, too.
``chain_sync_client_exception``
    ``ChainSync.Client.Exception``: the node's chain-sync client against a
    peer threw ``TraceException``, which ``forMachine`` writes with kind
    ``Exception`` (ouroboros-consensus
    ``tracing/Ouroboros/Consensus/Tracing/Consensus.hs:262-277``) and
    ``namespaceFor`` puts under ``Exception`` (``Consensus.hs:379-385``), at
    severity ``Warning``.
    It fails only when the line names one of vibe-relay's addresses (the
    peer of the ``TraceLabelPeer``); one against the other Haskell node is
    reported. This narrows the row's "no ``ChainSync.Client.Exception`` in
    the Haskell logs" on purpose: a Haskell node's client against the other
    Haskell node is not vibe's to answer for. It can fire only when a
    Haskell node runs a chain-sync client against vibe, which the devnet
    does only with ``docker-compose.relay-alias.yml`` in the compose set
    (``--haskell-dials-vibe yes``); without it the pass reason says the
    check was vacuous.

``exceeded_size_limit`` (``ExceededSizeLimit``) is reported, not judged.
Every other needle fails on any line, whichever peer it names: the row asks
for none in the Haskell logs. Each hit records whether it names vibe.

vibe-relay's address is its current one, which is right only when the
window holds no recreate of vibe-relay: the battery step reads its own soak
window, or ``LOG_SINCE`` after the last state-changing step. The verdict is
void when no line of either log names that address: the window then shows
no connection with vibe, so nothing about vibe was observed.

Standard library only: the battery step
``infra/devnet/scripts/battery_steps/haskell_needles.sh`` runs it on the
devnet host's own python3 with ``PYTHONPATH=packages/vibe-tools/src``::

    python3 -m vibe.tools.devnet.haskell_needles --out report.json \\
        --log haskell-node-1=h1.log --log haskell-node-2=h2.log --vibe-addr 192.0.2.7 \\
        [--haskell-dials-vibe yes|no]

Exit 0 pass, 1 fail, 2 void (a log with no line, no vibe address, or no line
naming it).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

#: The constructors of ``Network.Mux.Trace.Error`` as ``Show`` writes them.
_MUX_ERROR_CONSTRUCTORS = (
    "UnknownMiniProtocol",
    "BearerClosed",
    "IngressQueueOverRun",
    "InitiatorOnly",
    "UnexpectedIngress",
    "SDUDecodeError",
    "SDUReadTimeout",
    "SDUWriteTimeout",
    "MiniProtocolAsyncException",
)
#: Their ``displayException`` texts.
_MUX_ERROR_TEXTS = (
    "unknown mini-protocol",
    "bearer closed:",
    "ingress queue overrun for",
    "received data on initiator only protocol",
    "unexpected ingress for eager mini-protocol",
    "SDU decode error:",
    "SDU read timeout expired",
    "SDU write timeout expired",
    "mux shutdown error",
    "received async exception",
)

NEEDLES: dict[str, re.Pattern[str]] = {
    "exceeded_time_limit": re.compile(r"\bExceededTimeLimit\b"),
    "mux_exception_exit": re.compile(
        r"Mux\.TraceExceptionExit|Miniprotocol terminated with exception"
    ),
    "mux_error": re.compile(
        "|".join(
            [rf"\b{c}\b" for c in _MUX_ERROR_CONSTRUCTORS]
            + [r"\bShutdown (?:Nothing|\(Just)", r"\bMuxError\b"]
            + [re.escape(t) for t in _MUX_ERROR_TEXTS]
            + [
                r"Mux\.TraceSDU(?:Read|Write)TimeoutException",
                r"Timed out (?:reading|writing) SDU",
            ]
        )
    ),
    "chain_sync_client_exception": re.compile(
        r"ChainSync\.Client\.Exception|An exception was thrown by the Chain Sync Client"
    ),
    "exceeded_size_limit": re.compile(r"\bExceededSizeLimit\b"),
}
#: Needles that fail on any line.
FAIL_ANY = ("exceeded_time_limit", "mux_exception_exit", "mux_error")
#: Needles that fail only on a line naming vibe.
FAIL_VIBE = ("chain_sync_client_exception",)
#: Lines kept per service and needle in the report.
FIRST_LINES = 5
_LINE_CHARS = 600


def names_addr(line: str, addrs: list[str]) -> bool:
    """Whether ``line`` names one of ``addrs`` (whole, not a prefix of a longer address)."""
    return any(re.search(rf"(?<![\w.]){re.escape(a)}(?![\w.])", line) for a in addrs if a)


def scan(text: str, vibe_addrs: list[str]) -> dict[str, Any]:
    """Counts and first lines of every needle in one service's log."""
    lines = text.splitlines()
    out: dict[str, Any] = {
        "lines": len(lines),
        "lines_naming_vibe": sum(1 for ln in lines if names_addr(ln, vibe_addrs)),
    }
    for name, pat in NEEDLES.items():
        hits = [ln for ln in lines if pat.search(ln)]
        vibe = [ln for ln in hits if names_addr(ln, vibe_addrs)]
        out[name] = {
            "count": len(hits),
            "naming_vibe": len(vibe),
            "first": [ln[:_LINE_CHARS] for ln in hits[:FIRST_LINES]],
        }
    return out


def judge(
    logs: dict[str, str], vibe_addrs: list[str], haskell_dials_vibe: bool | None = None
) -> dict[str, Any]:
    """The report over each service's log: per service the scan, and a verdict.

    ``haskell_dials_vibe``: whether a Haskell node runs a chain-sync client
    against vibe (``None``: not stated), for the reason only.
    """
    services = {svc: scan(text, vibe_addrs) for svc, text in logs.items()}
    report: dict[str, Any] = {
        "vibe_addrs": vibe_addrs,
        "haskell_dials_vibe": haskell_dials_vibe,
        "services": services,
    }
    empty = [svc for svc, s in services.items() if s["lines"] == 0]
    naming_vibe = sum(s["lines_naming_vibe"] for s in services.values())
    failed = [
        f"{svc} {name} {s[name]['count']}"
        for svc, s in services.items()
        for name in FAIL_ANY
        if s[name]["count"]
    ] + [
        f"{svc} {name} against vibe {s[name]['naming_vibe']}"
        for svc, s in services.items()
        for name in FAIL_VIBE
        if s[name]["naming_vibe"]
    ]
    if failed:
        report["verdict"], report["reason"] = "fail", "; ".join(failed)
    elif not vibe_addrs:
        report["verdict"] = "void"
        report["reason"] = "no vibe-relay address: a chain-sync exception cannot be attributed"
    elif empty:
        report["verdict"] = "void"
        report["reason"] = f"no log line in the window from {', '.join(empty)}"
    elif not naming_vibe:
        report["verdict"] = "void"
        report["reason"] = (
            f"no line of {', '.join(services)} names vibe-relay's address "
            f"({', '.join(vibe_addrs)}): the window shows no connection with vibe"
        )
    else:
        chain_sync = {
            True: "a Haskell node runs a chain-sync client against vibe",
            False: "the ChainSync.Client check was vacuous: no Haskell node runs a chain-sync "
            "client against vibe without docker-compose.relay-alias.yml",
            None: "whether a Haskell node runs a chain-sync client against vibe is not stated",
        }[haskell_dials_vibe]
        report["verdict"] = "pass"
        report["reason"] = (
            f"no ExceededTimeLimit, mux error or exit, or ChainSync.Client exception against "
            f"vibe in {', '.join(services)} ({sum(s['lines'] for s in services.values())} "
            f"lines, {naming_vibe} naming vibe; {chain_sync})"
        )
    return report


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m vibe.tools.devnet.haskell_needles")
    p.add_argument("--log", action="append", default=[], help="SERVICE=FILE, repeated")
    p.add_argument("--vibe-addr", action="append", default=[], help="vibe-relay's address")
    p.add_argument(
        "--haskell-dials-vibe",
        choices=("yes", "no"),
        help="whether a Haskell node runs a chain-sync client against vibe (relay-alias)",
    )
    p.add_argument("--out", type=Path, required=True)
    a = p.parse_args(argv)
    logs: dict[str, str] = {}
    for item in a.log:
        svc, sep, path = item.partition("=")
        if not sep or not svc or not path:
            p.error(f"--log takes SERVICE=FILE, got {item!r}")
        logs[svc] = Path(path).read_text(errors="replace")
    if not logs:
        p.error("no --log")
    dials = None if a.haskell_dials_vibe is None else a.haskell_dials_vibe == "yes"
    report = judge(logs, [x for x in a.vibe_addr if x], dials)
    a.out.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    print(f"haskell needles: {report['verdict']}: {report['reason']}")
    return {"pass": 0, "fail": 1}.get(report["verdict"], 2)


if __name__ == "__main__":
    sys.exit(main())
