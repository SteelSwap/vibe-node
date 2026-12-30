#!/usr/bin/env python3
"""The N2C bad-prefix differential (M7.8.2b, M7.8.10 protocol 6): one malformed head per connection.

Haskell's driver feeds each chunk to the codec's incremental ``cborg``
decoder (``runDecoderWithChannel``, ouroboros-network
framework/lib/Ouroboros/Network/Driver/Simple.hs:322-336, Stateful.hs:166-180),
and each N2C codec's decoder reads ``decodeListLen`` then ``decodeWord`` and
matches ``(state, len, key)`` (``decodeLocalTxSubmission``,
LocalTxSubmission/Codec.hs:148-169; ``decode`` in LocalTxMonitor/Codec.hs:120-172
and LocalStateQuery/Codec.hs:148-206; all under
ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/). So a wrong key,
or a token that is not a list head, fails at once with the rest of the item
never sent, and the mux closes the connection with no reply; a lone ``[]``
leaves ``decodeWord`` waiting, and N2C has no time limit, so the connection
stays open. Each case is a fresh connection: handshake V23 (``n2c_submit.py``
framing), for ``StAcquired`` a ``MsgAcquire``, then the bytes, then up to
``--wait`` seconds for a reply, the close or nothing. After every case a fresh
handshake checks the node still serves.

Subcommands: ``run`` (against ``--socket``, or ``--observer DIR``: a forged
chain and a peerless 11.2.4 node, network-less, as n2c_submit.py) writes one
JSON row per case; ``summarize`` turns rows into ``summary.json`` (half
``haskell``: the freeze; half ``vibe``: compared with the frozen rows) and
exits 0 pass, 1 fail, 2 void. Standard library only (python3 3.11 or later).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from n2c_submit import (  # noqa: E402
    HANDSHAKE,
    N2C_V23,
    Bearer,
    Closed,
    _head,
    msg_propose_versions,
)

LTS, LSQ, LTM = 6, 7, 9
# The pre-M7 flat frame [0, 6, h'tx'] (vibe's old server read it); fails at its head 83 00.
FLAT = "830006590005" + "84a0a0f5f6"
# (id, mini-protocol, state, bytes, the outcome the Codec.hs tables above give): the M7.8.10
# protocol-6 heads, then per protocol and state a wrong key, a byte-string head and a lone [].
CASES = [
    ("lts-idle-key-5", LTS, "StIdle", "8205", "closed"),
    ("lts-idle-submit-len-3", LTS, "StIdle", "8300", "closed"),
    ("lts-idle-submit-len-1", LTS, "StIdle", "8100", "closed"),
    ("lts-idle-done-len-2", LTS, "StIdle", "8203", "closed"),
    ("lts-idle-flat-frame", LTS, "StIdle", FLAT, "closed"),
    ("lts-idle-bytes-head", LTS, "StIdle", "5820", "closed"),
    ("lts-idle-empty-list", LTS, "StIdle", "80", "open"),
    ("ltm-idle-key-5", LTM, "StIdle", "8205", "closed"),
    ("ltm-idle-bytes-head", LTM, "StIdle", "5820", "closed"),
    ("ltm-idle-empty-list", LTM, "StIdle", "80", "open"),
    ("ltm-acquired-key-5", LTM, "StAcquired", "8205", "closed"),
    ("ltm-acquired-bytes-head", LTM, "StAcquired", "5820", "closed"),
    ("ltm-acquired-empty-list", LTM, "StAcquired", "80", "open"),
    ("lsq-idle-key-5", LSQ, "StIdle", "8205", "closed"),
    ("lsq-idle-bytes-head", LSQ, "StIdle", "5820", "closed"),
    ("lsq-idle-empty-list", LSQ, "StIdle", "80", "open"),
]
OK_OUTCOMES = ("closed", "open", "reply")


def _connect(sock: str, magic: int) -> Bearer:
    b = Bearer(sock)
    b.send(HANDSHAKE, msg_propose_versions(magic))
    if not b.recv(HANDSHAKE).startswith(b"\x83\x01" + _head(0, N2C_V23)):
        b.close()
        raise Closed("handshake refused")
    return b


def alive(sock: str, magic: int) -> bool:
    """A fresh connection still gets the V23 handshake accepted."""
    try:
        _connect(sock, magic).close()
        return True
    except (OSError, Closed, RuntimeError, ValueError):
        return False


def run_case(sock: str, magic: int, case: tuple, wait: float) -> dict:
    cid, proto, state, sent, expected = case
    row = {"case": cid, "protocol": proto, "state": state, "sent_hex": sent, "expected": expected}
    try:
        b = _connect(sock, magic)
    except (OSError, Closed, RuntimeError, ValueError) as e:
        return row | {"outcome": "connect_failed", "error": str(e)}
    try:
        if state == "StAcquired":  # MsgAcquire [1]; MsgAcquired [2, slot]
            b.send(LTM, b"\x81\x01")
            got = b.recv(LTM)
            row["setup_hex"] = got.hex()
            if not got.startswith(b"\x82\x02"):
                return row | {"outcome": "setup_failed"}
        b.sock.settimeout(wait)
        t0 = time.monotonic()
        try:
            b.send(proto, bytes.fromhex(sent))
            row |= {"outcome": "reply", "reply_hex": b.recv(proto).hex()}
        except (Closed, BrokenPipeError, ConnectionResetError) as e:
            row |= {"outcome": "closed", "closed_by": str(e)}
        except TimeoutError:
            row["outcome"] = "open"
        row["elapsed_ms"] = round((time.monotonic() - t0) * 1000)
        return row
    except (OSError, Closed, RuntimeError, ValueError) as e:
        return row | {"outcome": "setup_failed", "error": str(e)}
    finally:
        b.close()


def run_all(sock: str, magic: int, wait: float, node=None) -> list[dict]:
    """Every case in order, each followed by the fresh-handshake liveness check."""
    rows = []
    for case in CASES:
        row = run_case(sock, magic, case, wait)
        row["alive_after"] = alive(sock, magic) and (node is None or node.poll() is None)
        rows.append(row)
    return rows


def cmd_run(a: argparse.Namespace) -> int:
    def go(sock: str, magic: int, node=None) -> int:
        if not alive(sock, magic):
            print(f"preflight: no V23 handshake on {sock}", file=sys.stderr)
            return 3
        text = "".join(json.dumps(r) + "\n" for r in run_all(sock, magic, a.wait, node))
        if a.out == "-":
            sys.stdout.write(text)
        else:
            Path(a.out).write_text(text)
        return 0

    if a.observer:
        import apply_tx_corpus as corpus

        work = Path(a.observer)
        corpus.chain(work)
        with corpus.observer(work) as (node, cli_env, _tip, _log):
            return go(cli_env[-1], corpus.MAGIC, node)
    magic = a.magic or json.loads(Path(a.env).read_text())["testnet_magic"]
    return go(a.socket, int(magic))


def _rows(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def summarize(half: str, rows: list[dict], frozen: Path | None) -> dict:
    """The verdict of one half: ``haskell`` freezes, ``vibe`` is compared with the frozen rows."""
    ids = [c[0] for c in CASES]
    if [r["case"] for r in rows] != ids:
        return {"verdict": "void", "reason": "rows do not cover this driver's case list"}
    undocumented = [r["case"] for r in rows if r["outcome"] != r["expected"]]
    if half == "haskell":
        bad = [r["case"] for r in rows if r["outcome"] not in OK_OUTCOMES or not r["alive_after"]]
        if bad:
            return {"verdict": "void", "reason": f"Haskell half unusable at {bad[0]}", "bad": bad}
        note = (
            f"; {len(undocumented)} differ from Codec.hs: {undocumented}" if undocumented else ""
        )
        reason = f"froze {len(rows)} cases{note}"
        return {"verdict": "pass", "reason": reason, "differs_from_documented": undocumented}
    if frozen is None or not frozen.is_file():
        return {"verdict": "void", "reason": f"no frozen Haskell half at {frozen}"}
    ref = {r["case"]: r for r in _rows(frozen)}
    if sorted(ref) != sorted(ids):
        return {"verdict": "void", "reason": "frozen Haskell half has another case list"}
    out = {"frozen_sha256": hashlib.sha256(frozen.read_bytes()).hexdigest()}
    dead = next((r["case"] for r in rows if not r["alive_after"]), None)
    mismatches = []
    for r in rows:
        h = ref[r["case"]]
        if (r["outcome"], r.get("reply_hex")) != (h["outcome"], h.get("reply_hex")):
            mismatches.append({"case": r["case"], "haskell": h["outcome"], "vibe": r["outcome"]})
    out |= {"mismatches": mismatches, "crashed_after": dead}
    if dead:
        return out | {"verdict": "fail", "reason": f"vibe stopped serving after case {dead}"}
    if mismatches:
        m = ", ".join(
            f"{x['case']} (haskell {x['haskell']}, vibe {x['vibe']})" for x in mismatches
        )
        return out | {"verdict": "fail", "reason": f"{len(mismatches)} differ: {m}"}
    return out | {"verdict": "pass", "reason": f"all {len(rows)} cases agree with Haskell"}


def cmd_summarize(a: argparse.Namespace) -> int:
    if a.void:
        s = {"verdict": "void", "reason": a.void}
    else:
        s = summarize(a.half, _rows(Path(a.rows)), Path(a.frozen) if a.frozen else None)
    if a.crash:  # the service exited or restarted during the step: a finding, never void
        s |= {"verdict": "fail", "reason": f"{a.crash}; {s['reason']}", "crashed": True}
    s = {"verdict": s.pop("verdict"), "reason": s.pop("reason"), "half": a.half} | s
    Path(a.summary).write_text(json.dumps(s, indent=2) + "\n")
    print(f"n2c_bad_prefix {a.half}: {s['verdict']}: {s['reason']}")
    return {"pass": 0, "fail": 1}.get(s["verdict"], 2)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--socket", default="/data/node.socket")
    r.add_argument("--env", default="/env/devnet.json", help="its testnet_magic")
    r.add_argument("--magic", type=int)
    r.add_argument("--observer", help="work dir: forge a chain, run a peerless node on it")
    r.add_argument("--wait", type=float, default=3.0)
    r.add_argument("--out", default="-")
    s = sub.add_parser("summarize")
    s.add_argument("--half", choices=("haskell", "vibe"), required=True)
    s.add_argument("--rows")
    s.add_argument("--frozen")
    s.add_argument("--summary", required=True)
    s.add_argument("--void", help="write a void summary with this reason")
    s.add_argument("--crash", help="the service exited or restarted: fail, with this reason")
    a = p.parse_args(argv)
    return cmd_run(a) if a.cmd == "run" else cmd_summarize(a)


if __name__ == "__main__":
    sys.exit(main())
