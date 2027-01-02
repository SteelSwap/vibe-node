"""The crafted-header injector's responder and judge (``vibe.tools.devnet.injector``), Docker-free.

The injector is the N2N responder the M7.3.8 / M7.3.9b(b) devnet battery step
runs in the toolbox image. These tests drive one connection over in-memory
streams (no socket) with the frozen cases (``tests/conformance/vectors/injector/cases.json``):

* the mux framing: every SDU the injector sends has the responder bit and a
  payload of at most 12,288 bytes, and a client message split across two
  SDUs is read whole;
* the handshake: the highest common N2N version, the victim's magic echoed,
  initiator-only, no peer sharing (V_16 adds ``perasSupport``), and a refusal
  that lists the versions when none is common;
* chain-sync: ``MsgIntersectFound`` then ``MsgRollBackward`` to the
  intersection, the served headers as ``[6, tag24(header)]``, and
  ``MsgAwaitReply`` at the end of the chain;
* the reveal gate: the invalid header is held back (``MsgAwaitReply``) until
  the block before it has been fetched, then sent;
* block-fetch: a batch of the served blocks as ``tag24(disk block)``,
  ``MsgNoBlocks`` for a range the case does not hold; keep-alive echoes;
* the case file, the victim's configuration and topology, the log scan and
  the verdict rule, and the judge's ``summary.json``/``marks.json`` and exit.

The prepared-chain injector (M7.3.8c), below the M7.3.8 tests:
``vibe.tools.devnet.injector`` serves a case's *phases* (whole
chains from genesis, over a pool of blocks) to a victim node; these tests
pin what it puts on the wire against the Haskell node's own bytes, and drive
its chain-sync and block-fetch state machines over in-memory streams:

* the era indices and envelopes: the vendored ouroboros-consensus-cardano
  goldens (``golden/cardano/CardanoNodeToNodeVersion2/Header_*`` and
  ``Block_*``, ``golden/cardano/disk/Block_*``) are ``[era, tag24(header)]``
  for a header and ``tag24(disk block)`` for a block, with the era indices
  and disk tags the cases use;
* the handshake: for an initiator-only proposal, the injector's
  ``MsgAcceptVersion`` is byte for byte the reply a live 11.2.4 node gave
  (``tests/conformance/vectors/network/n2n_handshake.json``);
* the message shapes: every message the responder sends in every case is one
  of the server rules of ``chain-sync.cddl`` and ``block-fetch.cddl``
  (cardano-diffusion/protocols/cddl/specs, transcribed below);
* phases: a fork is a ``MsgRollBackward`` to the last block the chains share
  once the victim has fetched the phase's tip, then the new blocks; a
  duplicate header is held until its first copy is fetched; a re-served chain
  rolls back and forward again; a phase ends on a time-out when the victim
  never fetches its tip; block-fetch serves a range from any phase;
* the outcome rule, the comparison of vibe with Haskell
  (``expected-before-C2``), the two-victim ``summary.json``, and vibe's log
  parsing (tip and rejections) from lines its ChainDB tracer writes.
"""

from __future__ import annotations

import asyncio
import json
import struct
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.devnet import injector as I

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
CASES = ROOT / "tests/conformance/vectors/injector/cases.json"
ENV = ROOT / "tests/conformance/vectors/block/devnet-resign-chain/env"


def _cf() -> I.CaseFile:
    return I.CaseFile.load(CASES)


class _Writer:
    """An asyncio ``StreamWriter`` stand-in that parses what the injector sends."""

    def __init__(self) -> None:
        self.sdus: list[tuple[int, bytes]] = []
        self.bufs: dict[int, bytearray] = {}
        self.msgs: dict[int, list[Any]] = {}
        self.closed = False

    def write(self, data: bytes) -> None:
        off = 0
        while off < len(data):
            _ts, num, n = struct.unpack(">IHH", data[off : off + 8])
            payload = data[off + 8 : off + 8 + n]
            self.sdus.append((num, payload))
            proto = num & 0x7FFF
            buf = self.bufs.setdefault(proto, bytearray())
            buf += payload
            while buf:
                try:
                    msg, end = I.cbor_decode(bytes(buf))
                except I.Incomplete:
                    break
                del buf[:end]
                self.msgs.setdefault(proto, []).append(msg)
            off += 8 + n

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def get_extra_info(self, _name: str) -> Any:
        return ("victim", 0)


class _Peer:
    """A victim's side of one connection: initiator SDUs in, the injector's messages out."""

    def __init__(self, case: str, reveal_delay: float = 0.05) -> None:
        cf = _cf()
        self.case = cf.cases[case]
        self.events = I.Events(None)
        self.inj = I.Injector(self.case, cf.network_magic, self.events, reveal_delay)
        self.reader = asyncio.StreamReader()
        self.writer = _Writer()
        self.task = asyncio.get_running_loop().create_task(
            self.inj.handle(self.reader, self.writer)
        )

    def send(self, proto: int, msg: Any, split: bool = False) -> None:
        payload = I.cbor_encode(msg)
        parts = [payload[:3], payload[3:]] if split else [payload]
        for p in parts:
            self.reader.feed_data(struct.pack(">IHH", 0, proto, len(p)) + p)

    async def recv(self, proto: int, n: int = 1, timeout: float = 2.0) -> list[Any]:
        """The next ``n`` messages on ``proto`` (waits for them)."""
        got = self.writer.msgs.setdefault(proto, [])
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while len(got) < n:
            if loop.time() > end:
                raise AssertionError(f"timed out waiting for {n} messages on {proto}: {got}")
            await asyncio.sleep(0.005)
        out, got[:] = got[:n], got[n:]
        return out

    async def quiet(self, proto: int, wait: float = 0.15) -> None:
        await asyncio.sleep(wait)
        assert not self.writer.msgs.get(proto), self.writer.msgs.get(proto)

    async def handshake(self, versions: dict[int, list[Any]] | None = None) -> Any:
        self.send(I.HANDSHAKE, [0, versions or {14: [42, False, 1, False]}])
        return (await self.recv(I.HANDSHAKE))[0]

    async def close(self) -> None:
        self.reader.feed_eof()
        await asyncio.wait_for(self.task, 2)


# ---------------------------------------------------------------------------
# CBOR and framing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [0, 23, 24, 255, 65536, 2**40, -1, -500, b"", b"\x00" * 300, "x", [], [1, [2, b"a"]],
     {14: [42, True, 0, False]}, True, False, None, I.Tag(24, b"\x82\x01\x02")],
)  # fmt: skip
def test_cbor_roundtrip(value: Any) -> None:
    raw = I.cbor_encode(value)
    assert I.cbor_decode(raw) == (value, len(raw))
    if len(raw) > 1:
        with pytest.raises(I.Incomplete):
            I.cbor_decode(raw[:-1])


def test_cbor_decodes_indefinite_items() -> None:
    assert I.cbor_decode(b"\x9f\x01\x02\xff") == ([1, 2], 4)
    assert I.cbor_decode(b"\xbf\x01\x02\xff") == ({1: 2}, 4)
    assert I.cbor_decode(b"\x5f\x41\x61\x41\x62\xff") == (b"ab", 6)


async def test_sdus_carry_the_responder_bit_and_split_at_the_limit() -> None:
    p = _Peer("control")
    await p.handshake()
    big = I.Tag(24, b"\x00" * (I.SDU_MAX * 2 + 5))
    conn = I._Conn(p.inj, 99, asyncio.StreamReader(), p.writer)
    await conn.send(I.BLOCK_FETCH, [4, big])
    assert all(num & 0x8000 for num, _ in p.writer.sdus)
    assert all(len(payload) <= I.SDU_MAX for _, payload in p.writer.sdus)
    assert (await p.recv(I.BLOCK_FETCH))[0] == [4, big]
    await p.close()


# ---------------------------------------------------------------------------
# Handshake
# ---------------------------------------------------------------------------


async def test_handshake_accepts_the_highest_common_version_initiator_only() -> None:
    p = _Peer("control")
    reply = await p.handshake({13: [42, False, 1, False], 14: [42, False, 1, False],
                               15: [42, False, 1, False]})  # fmt: skip
    assert reply == [1, 15, [42, True, 0, False]]
    await p.close()


async def test_handshake_v16_carries_peras_support() -> None:
    p = _Peer("control")
    reply = await p.handshake({16: [42, False, 0, False, False]})
    assert reply == [1, 16, [42, True, 0, False, False]]
    await p.close()


async def test_handshake_refuses_with_its_versions_when_none_is_common() -> None:
    p = _Peer("control")
    reply = await p.handshake({11: [42, False], 13: [42, False, 0, False]})
    assert reply == [2, [0, list(I.N2N_VERSIONS)]]
    await p.close()


async def test_a_message_split_across_sdus_is_read_whole() -> None:
    p = _Peer("control")
    p.send(I.HANDSHAKE, [0, {14: [42, False, 0, False]}], split=True)
    assert (await p.recv(I.HANDSHAKE))[0][:2] == [1, 14]
    await p.close()


# ---------------------------------------------------------------------------
# Chain-sync and block-fetch
# ---------------------------------------------------------------------------


async def test_control_serves_every_header_from_origin() -> None:
    p = _Peer("control")
    await p.handshake()
    blocks = p.case.blocks
    tip = [blocks[-1].point, blocks[-1].block_no]
    p.send(I.CHAIN_SYNC, [4, [[]]])
    assert await p.recv(I.CHAIN_SYNC) == [[5, [], tip]]
    p.send(I.CHAIN_SYNC, [0])
    assert await p.recv(I.CHAIN_SYNC) == [[3, [], tip]]
    for b in blocks:
        p.send(I.CHAIN_SYNC, [0])
        assert await p.recv(I.CHAIN_SYNC) == [[2, [6, I.Tag(24, b.header)], tip]]
    p.send(I.CHAIN_SYNC, [0])
    assert await p.recv(I.CHAIN_SYNC) == [[1]]
    await p.quiet(I.CHAIN_SYNC)
    await p.close()


async def test_intersection_at_a_served_point_rolls_back_to_it() -> None:
    p = _Peer("control")
    await p.handshake()
    b = p.case.blocks
    unknown = [b[3].slot, b"\x11" * 32]
    p.send(I.CHAIN_SYNC, [4, [unknown, b[3].point, []]])
    (found,) = await p.recv(I.CHAIN_SYNC)
    assert found[:2] == [5, b[3].point]
    p.send(I.CHAIN_SYNC, [0])
    p.send(I.CHAIN_SYNC, [0])
    rb, rf = await p.recv(I.CHAIN_SYNC, 2)
    assert rb[:2] == [3, b[3].point]
    assert rf[1] == [6, I.Tag(24, b[4].header)]
    p.send(I.CHAIN_SYNC, [4, [[b[3].slot + 1, b[3].hash]]])  # right hash, wrong slot
    assert (await p.recv(I.CHAIN_SYNC))[0][0] == 6
    await p.close()


async def test_the_invalid_header_waits_for_the_fetch_of_its_parent() -> None:
    p = _Peer("rs_block_no")
    await p.handshake()
    b = p.case.blocks
    r = p.case.first_invalid
    assert r == len(b) - 1
    p.send(I.CHAIN_SYNC, [4, [[]]])
    p.send(I.CHAIN_SYNC, [0])
    await p.recv(I.CHAIN_SYNC, 2)
    for i in range(r):
        p.send(I.CHAIN_SYNC, [0])
        assert (await p.recv(I.CHAIN_SYNC))[0][1][1].value == b[i].header
    p.send(I.CHAIN_SYNC, [0])
    assert await p.recv(I.CHAIN_SYNC) == [[1]]  # held: the parent is not fetched yet
    await p.quiet(I.CHAIN_SYNC, 0.2)
    assert b[r].hash not in p.inj.sent_headers
    p.send(I.BLOCK_FETCH, [0, b[0].point, b[r - 1].point])
    got = await p.recv(I.BLOCK_FETCH, r + 2)
    assert got[0] == [2] and got[-1] == [5]
    assert [m[1].value for m in got[1:-1]] == [x.raw for x in b[:r]]
    (rf,) = await p.recv(I.CHAIN_SYNC)
    assert rf[0] == 2 and rf[1][1].value == b[r].header
    assert [e["kind"] for e in p.events.items].count("reveal") == 1
    await p.close()


async def test_block_fetch_refuses_a_range_it_does_not_hold() -> None:
    p = _Peer("control")
    await p.handshake()
    b = p.case.blocks
    for rng in ([b[3].point, b[1].point], [[], b[1].point], [b[0].point, [9, b"\x00" * 32]]):
        p.send(I.BLOCK_FETCH, [0, *rng])
        assert await p.recv(I.BLOCK_FETCH) == [[3]]
    p.send(I.BLOCK_FETCH, [0, b[2].point, b[2].point])
    assert await p.recv(I.BLOCK_FETCH, 3) == [[2], [4, I.Tag(24, b[2].raw)], [5]]
    await p.close()


async def test_keep_alive_echoes_and_tx_submission_init_is_read() -> None:
    p = _Peer("control")
    await p.handshake()
    p.send(I.KEEP_ALIVE, [0, 4242])
    assert await p.recv(I.KEEP_ALIVE) == [[1, 4242]]
    p.send(I.TX_SUBMISSION, [6])
    await p.quiet(I.TX_SUBMISSION)
    assert any(e["kind"] == "tx_init" for e in p.events.items)
    await p.close()


async def test_a_malformed_message_drops_the_connection_and_is_recorded() -> None:
    p = _Peer("control")
    await p.handshake()
    p.send(I.CHAIN_SYNC, [9, 9])
    await asyncio.wait_for(p.task, 2)
    assert p.writer.closed
    assert any(e["kind"] == "error" for e in p.events.items)


# ---------------------------------------------------------------------------
# The case file, the victim and the verdict
# ---------------------------------------------------------------------------


def test_case_file_shape() -> None:
    cf = _cf()
    assert cf.network_magic == 42
    assert cf.cases["control"].first_invalid is None
    for c in cf.cases.values():
        if c.verdict == "reject":
            assert c.needles and c.stage in ("header", "fetch", "ledger", "decode"), c.name
            assert c.expect_tip is not None and c.expect_tip.valid
            assert c.first_invalid is not None or c.scripted, c.name
        for ph in c.phases:  # every phase is a chain, up to its first invalid block
            chain = [c.blocks[i] for i in ph]
            for x, y in zip(chain, chain[1:], strict=False):
                assert x.block_no + 1 == y.block_no or not y.valid or c.name.startswith("dup_"), (
                    c.name
                )


def test_case_file_refuses_a_reject_case_without_an_invalid_block(tmp_path: Path) -> None:
    doc = json.loads(CASES.read_text())
    doc["cases"] = [dict(doc["cases"][0], expect={"verdict": "reject", "needles": ["X"]})]
    bad = tmp_path / "cases.json"
    bad.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="invalid block"):
        I.CaseFile.load(bad)
    doc["chain"][1]["hash"] = "00" * 32
    bad.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="Blake2b"):
        I.CaseFile.load(bad)


def test_victim_config_keeps_the_network_and_raises_the_traces() -> None:
    cfg = I.victim_config(ENV)
    orig = json.loads((ENV / "configuration.yaml").read_text())
    proto, oproto = cfg["Configuration"]["Protocol"], orig["Configuration"]["Protocol"]
    for k in I._GENESIS_KEYS:
        assert proto[k] == str(ENV / oproto[k])
        assert Path(proto[k]).is_file()
        hk = k.replace("File", "Hash")
        assert proto[hk] == oproto[hk]
    opts = cfg["Configuration"]["HermodTracing"]["TraceOptions"]
    assert opts["ChainSync.Client"]["severity"] == "Info"
    assert opts["ChainDB.AddBlockEvent.AddBlockValidation"]["severity"] == "Info"
    topo = I.victim_topology(3005)
    assert topo["localRoots"][0]["accessPoints"] == [{"address": "127.0.0.1", "port": 3005}]
    assert topo["publicRoots"] == [] and topo["useLedgerAfterSlot"] == -1


def test_scan_log_matches_whole_constructor_names() -> None:
    log = (
        '{"exception":"... (VRFKeyBadProof (SlotNo 73) ...)"}\n'
        '{"x":"VRFKeyBadProofs"}\n'
        '{"y":"UnexpectedBlockNo (BlockNo 5) (BlockNo 1005)"}\n'
    )
    assert I.scan_log(log, ("VRFKeyBadProof", "UnexpectedBlockNo", "BlockSizeTooLarge")) == {
        "VRFKeyBadProof": 1,
        "UnexpectedBlockNo": 1,
        "BlockSizeTooLarge": 0,
    }


def test_the_verdict_rule() -> None:
    cf = _cf()
    acc, rej = cf.cases["control"], cf.cases["rs_block_no"]
    a_tip, r_tip = acc.expect_tip.hash.hex(), rej.expect_tip.hash.hex()
    mutant = rej.blocks[-1].hash.hex()
    d = I.decide
    assert d(acc, a_tip, {}, True, True)[0] == "pass"
    assert d(acc, a_tip, {}, False, True)[0] == "void"
    assert d(acc, r_tip, {}, True, True)[0] == "fail"
    assert d(acc, a_tip, {"UnexpectedBlockNo": 1}, True, True)[0] == "fail"
    assert d(rej, r_tip, {"UnexpectedBlockNo": 2}, True, True)[0] == "pass"
    assert d(rej, r_tip, {}, True, True)[0] == "fail"
    assert d(rej, mutant, {"UnexpectedBlockNo": 1}, True, True)[0] == "fail"
    assert (
        d(rej, r_tip, {"UnexpectedBlockNo": 1, "InvalidKesSignatureOCERT": 0}, True, True)[0]
        == "pass"
    )
    assert d(rej, r_tip, {"UnexpectedBlockNo": 1, "VRFKeyBadProof": 1}, True, True)[0] == "fail"


def _result(d: Path, name: str, verdict: str) -> None:
    (d / "cases" / name).mkdir(parents=True)
    (d / "cases" / name / "result.json").write_text(
        json.dumps({"case": name, "verdict": verdict, "reason": "r", "start": "s", "end": "e"})
    )


@pytest.mark.parametrize(
    ("verdicts", "code"),
    [(["pass", "pass"], 0), (["pass", "void"], 2), (["void", "fail"], 1), ([], 2)],
)
def test_judge_writes_the_step_summary(tmp_path: Path, verdicts: list[str], code: int) -> None:
    for i, v in enumerate(verdicts):
        _result(tmp_path, f"c{i}", v)
    got, doc = I.judge(tmp_path)
    assert got == code
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["verdict"] == {0: "pass", 1: "fail", 2: "void"}[code]
    marks = json.loads((tmp_path / "marks.json").read_text())
    assert set(marks) == {f"c{i}" for i in range(len(verdicts))}


def test_judge_voids_an_expected_case_with_no_result(tmp_path: Path) -> None:
    _result(tmp_path, "control", "pass")
    code, doc = I.judge(tmp_path, ["control", "rs_block_no"])
    assert code == 2
    assert doc["detail"]["rs_block_no"]["status"] == "void"


# ---------------------------------------------------------------------------
# The battery step's compose guard (infra/devnet/scripts/battery_steps/injector.sh)
# ---------------------------------------------------------------------------

STEP = ROOT / "infra/devnet/scripts/battery_steps/injector.sh"


def _run_step(
    tmp_path: Path,
    compose_file: str,
    extra: dict[str, str] | None = None,
    no_vibe: bool = False,
    fail_on: str = "",
) -> tuple[int, list[str]]:
    """Run the step with stub ``docker`` and ``python3``; return its exit and the stubs' calls.

    ``no_vibe``: the stub ``docker image inspect`` fails for the vibe-node image;
    ``fail_on``: a stub ``docker`` call whose arguments contain it fails.
    """
    import os
    import shutil
    import subprocess

    bin_dir, out = tmp_path / "bin", tmp_path / "out"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    for tool in ("docker", "python3"):
        stub = bin_dir / tool
        miss = (
            'case "$*" in *"image inspect"*vibe-devnet-vibe-node*) exit 1 ;; esac\n'
            if tool == "docker" and no_vibe
            else ""
        )
        if tool == "docker" and fail_on:
            miss += f'case "$*" in *{fail_on}*) exit 1 ;; esac\n'
        stub.write_text(f'#!/bin/sh\necho "{tool} $*" >>"{calls}"\n{miss}exit 0\n')
        stub.chmod(0o755)
    bash = shutil.which("bash")
    assert bash
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DEVNET_LOG_DIR": str(out),
        "COMPOSE_FILE": compose_file,
        **(extra or {}),
    }
    p = subprocess.run([bash, str(STEP), "control"], cwd=ROOT, env=env, capture_output=True)
    return p.returncode, calls.read_text().splitlines() if calls.exists() else []


@pytest.mark.parametrize(
    "compose_file",
    [
        "infra/devnet/docker-compose.yml:infra/devnet/injector/docker-compose.injector.yml",
        # The battery runner's form: battery.py compose-file joins absolute paths.
        f"{ROOT}/infra/devnet/docker-compose.yml:{ROOT}/infra/devnet/injector/docker-compose.injector.yml",
    ],
    ids=["relative", "absolute"],
)
def test_the_step_takes_the_pinned_set_relative_or_absolute(
    tmp_path: Path, compose_file: str
) -> None:
    code, calls = _run_step(tmp_path, compose_file)
    assert code == 0, calls
    assert any(c.startswith("docker compose --profile injector run") for c in calls), calls
    assert calls[-1].startswith("python3 -m vibe.tools.devnet.injector judge"), calls


PINNED = f"{ROOT}/infra/devnet/docker-compose.yml:{ROOT}/infra/devnet/injector/docker-compose.injector.yml"


def test_the_step_runs_each_victim_in_its_own_container(tmp_path: Path) -> None:
    code, calls = _run_step(tmp_path, PINNED)
    runs = [c for c in calls if c.startswith("docker compose --profile injector run")]
    assert len(runs) == 2
    assert " injector run --victim haskell " in runs[0] and "/haskell:/out" in runs[0]
    assert " injector-vibe run --victim vibe " in runs[1] and "/vibe:/out" in runs[1]
    assert "--victims haskell vibe" in calls[-1] and "--after-c2" not in calls[-1]
    assert "--landed" not in calls[-1]
    assert " --cases tests/conformance/vectors/injector/cases.json " in calls[-1]
    images = json.loads((tmp_path / "out" / "images.json").read_text())
    assert [i["image"] for i in images] == [
        "vibe-devnet-init:11.2.4",
        "vibe-devnet-vibe-node:local",
    ]


def test_the_step_skips_vibe_without_its_image_and_the_judge_voids_it(tmp_path: Path) -> None:
    code, calls = _run_step(tmp_path, PINNED, no_vibe=True)
    runs = [c for c in calls if c.startswith("docker compose --profile injector run")]
    assert len(runs) == 1 and "--victim haskell" in runs[0]
    assert "--victims haskell vibe" in calls[-1]
    assert "does not run" in (tmp_path / "out" / "run.log").read_text()


@pytest.mark.parametrize(
    ("env", "want"),
    [
        ({"INJECTOR_VICTIMS": "haskell"}, "--victims haskell --expect"),
        ({"INJECTOR_AFTER_C2": "1"}, "--victims haskell vibe --after-c2 --expect"),
        (
            {"INJECTOR_LANDED": "M7.7.13 M7.7.14"},
            "--victims haskell vibe --landed M7.7.13 --landed M7.7.14 --expect",
        ),
        (
            {"INJECTOR_AFTER_C2": "1", "INJECTOR_LANDED": " M7.7.13 "},
            "--victims haskell vibe --after-c2 --landed M7.7.13 --expect",
        ),
    ],
)
def test_the_step_takes_its_victims_and_the_c2_switch(
    tmp_path: Path, env: dict[str, str], want: str
) -> None:
    code, calls = _run_step(tmp_path, PINNED, env)
    assert code == 0 and want in calls[-1], calls


def test_the_live_step_forges_a_chain_then_runs_its_cases(tmp_path: Path) -> None:
    """INJECTOR_LIVE=1 (M7.3.8i): block_chain.py in the toolbox image, then the
    live case file, then both victims on that chain's genesis and cases.
    """
    code, calls = _run_step(tmp_path, PINNED, {"INJECTOR_LIVE": "1"})
    assert code == 0, calls
    runs = [c for c in calls if c.startswith("docker compose --profile injector run")]
    assert len(runs) == 4
    forge, cases, haskell, vibe = runs
    assert "--entrypoint python3" in forge and "injector /scripts/block_chain.py" in forge
    assert "--out /live --no-snapshots --slots 36000" in forge and "/live:/live " in forge
    assert "injector live-cases --chain /live --out /live/cases.json" in cases
    for r in (haskell, vibe):
        assert "/live:/live:ro" in r and "--cases /live/cases.json --env /live/env" in r
    out = tmp_path / "out"
    assert f" --cases {out}/live/cases.json " in calls[-1]


def test_the_m7713_battery_judges_every_case() -> None:
    """injector-m7713.toml (M7.7.13's acceptance, VNODE-574) runs every frozen
    case (rs_block_size too: Haskell's BlockSizeTooLarge is its ChainSync
    client's, before any fetch), then the live cases, each judged as landed
    with nothing excused: a case added to cases.json must join its list.
    """
    from vibe.tools.devnet.battery import load_manifest

    text = (ROOT / "infra/devnet/batteries/injector-m7713.toml").read_text()
    frozen, live = load_manifest(text, ROOT)["steps"]
    judged = {"INJECTOR_LANDED": "M7.7.13", "INJECTOR_AFTER_C2": "1"}
    for step in (frozen, live):
        assert step["argv"] == ["infra/devnet/scripts/battery_steps/injector.sh"]
        assert judged.items() <= step["env"].items(), step["env"]
    every = {c["name"] for c in json.loads(CASES.read_text())["cases"]}
    listed = frozen["env"]["INJECTOR_CASES"].split()
    assert len(listed) == len(set(listed))
    assert set(listed) == every
    assert live["env"]["INJECTOR_LIVE"] == "1" and "INJECTOR_CASES" not in live["env"]


def test_the_live_step_is_void_when_the_chain_is_not_forged(tmp_path: Path) -> None:
    code, calls = _run_step(tmp_path, PINNED, {"INJECTOR_LIVE": "1"}, fail_on="block_chain.py")
    assert code == 2
    assert not any("--victim" in c for c in calls)
    doc = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert doc["verdict"] == "void" and "not forged" in doc["reason"]


def test_the_step_refuses_an_unknown_victim(tmp_path: Path) -> None:
    code, calls = _run_step(tmp_path, PINNED, {"INJECTOR_VICTIMS": "rust"})
    assert code == 2 and not calls


def test_the_step_is_void_without_the_injector_override(tmp_path: Path) -> None:
    code, calls = _run_step(tmp_path, f"{ROOT}/infra/devnet/docker-compose.yml")
    assert code == 2
    assert not calls


# ---------------------------------------------------------------------------
# A whole case run against a stand-in victim (localhost TCP)
# ---------------------------------------------------------------------------

#: A stand-in for ``cardano-node run``: it dials the topology's one local root,
#: syncs, fetches each header's block, keeps its tip in the "socket" file, and
#: refuses a header whose block number is not its tip's + 1 the way the
#: Haskell node logs it (an ``UnexpectedBlockNo`` trace line), dropping the link.
STAND_IN_NODE = r"""
import asyncio, json, struct, sys
sys.path.insert(0, {src!r})
from vibe.tools.devnet import injector as I
a = sys.argv[1:]
arg = lambda k: a[a.index(k) + 1]
port = json.load(open(arg("--topology")))["localRoots"][0]["accessPoints"][0]["port"]
sock = arg("--socket-path")

async def main():
    r, w = await asyncio.open_connection("127.0.0.1", port)
    bufs = {{}}
    def send(p, m):
        b = I.cbor_encode(m)
        w.write(struct.pack(">IHH", 0, p, len(b)) + b)
    async def recv(p):
        while True:
            buf = bufs.setdefault(p, b"")
            try:
                m, end = I.cbor_decode(buf)
                bufs[p] = buf[end:]
                return m
            except I.Incomplete:
                pass
            _t, num, n = struct.unpack(">IHH", await r.readexactly(8))
            q = num & 0x7FFF
            bufs[q] = bufs.get(q, b"") + await r.readexactly(n)
    send(0, [0, {{14: [42, False, 0, False]}}]); await recv(0)
    send(2, [4, [[]]]); await recv(2)
    tip_no = -1
    while True:
        send(2, [0])
        m = await recv(2)
        if m[0] != 2:
            continue
        hdr = m[1][1].value
        body = I.cbor_decode(hdr)[0][0]
        if body[0] != tip_no + 1:
            print(json.dumps({{"exception": f"UnexpectedBlockNo (BlockNo {{tip_no + 1}}) (BlockNo {{body[0]}})"}}), flush=True)
            w.close()
            await asyncio.sleep(3600)
        import hashlib
        h = hashlib.blake2b(hdr, digest_size=32).digest()
        send(3, [0, [body[1], h], [body[1], h]])
        while (await recv(3))[0] != 5:
            pass
        tip_no = body[0]
        open(sock, "w").write(json.dumps({{"hash": h.hex(), "block": tip_no, "slot": body[1]}}))

asyncio.run(main())
"""
STAND_IN_CLI = r"""
import sys
a = sys.argv[1:]
print(open(a[a.index("--socket-path") + 1]).read())
"""


def _script(path: Path, text: str) -> str:
    import sys

    path.write_text(f"#!{sys.executable}\n{text}")
    path.chmod(0o755)
    return str(path)


@pytest.mark.tcp
@pytest.mark.parametrize("name", ["control", "rs_block_no"])
async def test_run_case_against_a_stand_in_victim(tmp_path: Path, name: str) -> None:
    src = str(ROOT / "packages/vibe-tools/src")
    rc = I.RunConfig(
        env_dir=ENV,
        node=_script(tmp_path / "node", STAND_IN_NODE.format(src=src)),
        cli=_script(tmp_path / "cli", STAND_IN_CLI),
        port=0,
        timeout_s=30,
        settle_s=0.5,
        reveal_delay=0.1,
        poll_s=0.2,
    )
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        rc.port = s.getsockname()[1]
    res = await I.run_case(_cf(), name, tmp_path / "out", rc)
    assert res["verdict"] == "pass", res
    case = _cf().cases[name]
    assert res["observed"]["tip"]["hash"] == case.expect_tip.hash.hex()
    assert res["observed"]["invalid_block_fetched"] is False
    assert res["observed"]["invalid_header_sent"] is (name == "rs_block_no")
    saved = json.loads((tmp_path / "out" / name / "result.json").read_text())
    assert saved["verdict"] == "pass"
    assert (tmp_path / "out" / name / "events.jsonl").is_file()


# ===========================================================================
# M7.3.8c: the prepared-chain injector
# ===========================================================================

GOLDEN = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
N2N = GOLDEN / "CardanoNodeToNodeVersion2"
HANDSHAKES = ROOT / "tests/conformance/vectors/network/n2n_handshake.json"


# ---------------------------------------------------------------------------
# Against the Haskell node's bytes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("era", "index", "disk_tag"), [("Babbage", 5, 6), ("Conway", 6, 7)])
def test_era_indices_and_disk_tags_are_the_goldens(era: str, index: int, disk_tag: int) -> None:
    hdr, _ = I.cbor_decode((N2N / f"Header_{era}").read_bytes())
    assert hdr[0] == index and isinstance(hdr[1], I.Tag) and hdr[1].tag == 24
    disk = (GOLDEN / "disk" / f"Block_{era}").read_bytes()
    assert disk[:2] == bytes([0x82, disk_tag])  # [tag, block]
    assert {"Babbage": I.BABBAGE_ERA_INDEX, "Conway": I.CONWAY_ERA_INDEX}[era] == index
    from vibe.tools.conformance.injector_cases import BABBAGE_DISK_TAG

    assert BABBAGE_DISK_TAG == 6


def test_header_envelope_is_the_n2n_golden() -> None:
    """``[era, tag24(header)]``: SerialiseNodeToNode.hs:143-148, golden ``Header_Conway``."""
    golden = (N2N / "Header_Conway").read_bytes()
    (era, wrapped), _ = I.cbor_decode(golden)
    assert I.cbor_encode([I.CONWAY_ERA_INDEX, I.Tag(24, wrapped.value)]) == golden


def test_block_envelope_is_the_n2n_golden_of_the_disk_block() -> None:
    """``MsgBlock``'s block is ``tag24`` of the disk bytes: S2N:136-141, goldens ``Block_Conway``."""
    disk = (GOLDEN / "disk" / "Block_Conway").read_bytes()
    assert I.cbor_encode(I.Tag(24, disk)) == (N2N / "Block_Conway").read_bytes()


def _handshake_rows() -> list[dict[str, Any]]:
    rows = json.loads(HANDSHAKES.read_text())["rows"]
    out = []
    for r in rows:
        if r["outcome"] != "reply" or len(r["payloads_hex"]) != 1:
            continue
        try:
            prop, _ = I.cbor_decode(bytes.fromhex(r["payloads_hex"][0]))
        except ValueError:  # a malformed proposal row (Incomplete is a ValueError)
            continue
        if not (isinstance(prop, list) and prop[:1] == [0] and isinstance(prop[1], dict)):
            continue
        common = [v for v in prop[1] if v in I.N2N_VERSIONS]
        reply, _ = I.cbor_decode(bytes.fromhex(r["reply_hex"]))
        # Initiator-only proposals the node accepted with our magic and no query.
        if (
            common
            and reply[0] == 1
            and prop[1][max(common)][1] is True
            and not prop[1][max(common)][3]
        ):
            out.append(r)
    return out


@pytest.mark.parametrize("row", _handshake_rows(), ids=lambda r: r["label"])
async def test_accept_version_is_the_live_nodes_reply(row: dict[str, Any]) -> None:
    prop, _ = I.cbor_decode(bytes.fromhex(row["payloads_hex"][0]))
    p = _Peer("control")
    p.send(I.HANDSHAKE, prop)
    await p.recv(I.HANDSHAKE)
    (num, payload) = p.writer.sdus[0]
    assert num == I.HANDSHAKE | 0x8000
    assert payload.hex() == row["reply_hex"]
    await p.close()


def test_the_capture_has_initiator_only_rows() -> None:
    assert {r["label"] for r in _handshake_rows()} >= {"ping", "v14", "v16-only"}


#: The server-side rules (tag, arity) of chain-sync.cddl:11-18 (msgAwaitReply,
#: msgRollForward, msgRollBackward, msgIntersectFound, msgIntersectNotFound)
#: and block-fetch.cddl:18-23 (msgStartBatch, msgNoBlocks, msgBlock, msgBatchDone).
SERVER_RULES = {
    I.CHAIN_SYNC: {1: 1, 2: 3, 3: 3, 5: 3, 6: 2},
    I.BLOCK_FETCH: {2: 1, 3: 1, 4: 2, 5: 1},
}


def _point_ok(p: Any) -> bool:
    """``encodePoint`` (Block.hs:408-414): ``[]`` or ``[slot, 32-byte hash]``."""
    return p == [] or (
        isinstance(p, list) and len(p) == 2 and isinstance(p[0], int) and len(p[1]) == 32
    )


def _tip_ok(t: Any) -> bool:
    """``encodeTip`` (Block.hs:302-313): ``[point, blockNo]``."""
    return isinstance(t, list) and len(t) == 2 and _point_ok(t[0]) and isinstance(t[1], int)


def check_shape(proto: int, msg: Any) -> None:
    assert isinstance(msg, list) and msg, msg
    assert SERVER_RULES[proto].get(msg[0]) == len(msg), (proto, msg)
    if proto == I.CHAIN_SYNC:
        if msg[0] == 2:
            era, wrapped = msg[1]
            assert era in (I.BABBAGE_ERA_INDEX, I.CONWAY_ERA_INDEX)
            assert (
                isinstance(wrapped, I.Tag)
                and wrapped.tag == 24
                and isinstance(wrapped.value, bytes)
            )
        if msg[0] in (3, 5):
            assert _point_ok(msg[1])
        if msg[0] in (2, 3, 5, 6):
            assert _tip_ok(msg[-1])
    if proto == I.BLOCK_FETCH and msg[0] == 4:
        assert isinstance(msg[1], I.Tag) and msg[1].tag == 24


# ---------------------------------------------------------------------------
# Phases, holds and the block-fetch server
# ---------------------------------------------------------------------------


class _Victim(_Peer):
    """A cooperative victim: follows chain-sync and fetches each new header's block."""

    async def next(self, timeout: float = 1.0) -> Any:
        self.send(I.CHAIN_SYNC, [0])
        (m,) = await self.recv(I.CHAIN_SYNC, timeout=timeout)
        check_shape(I.CHAIN_SYNC, m)
        if m == [1]:
            (m,) = await self.recv(I.CHAIN_SYNC, timeout=timeout)
            check_shape(I.CHAIN_SYNC, m)
        return m

    async def fetch(self, b: I.Block) -> None:
        self.send(I.BLOCK_FETCH, [0, b.point, b.point])
        got = await self.recv(I.BLOCK_FETCH, 3)
        for m in got:
            check_shape(I.BLOCK_FETCH, m)
        assert got[1] == [4, I.Tag(24, b.raw)]

    async def start(self) -> None:
        await self.handshake()
        self.send(I.CHAIN_SYNC, [4, [[]]])
        (found,) = await self.recv(I.CHAIN_SYNC)
        check_shape(I.CHAIN_SYNC, found)
        rb = await self.next()
        assert rb[:2] == [3, []]

    async def follow(self, n: int) -> list[Any]:
        """``n`` chain-sync answers, fetching the block of each header (in order)."""
        out = []
        for _ in range(n):
            m = await self.next()
            out.append(m)
            if m[0] == 2:
                h = I.cbor_decode(m[1][1].value)[0]
                pool = {b.hash: b for b in self.case.blocks}
                import hashlib

                await self.fetch(pool[hashlib.blake2b(m[1][1].value, digest_size=32).digest()])
                assert (
                    h[0][0]
                    == pool[hashlib.blake2b(m[1][1].value, digest_size=32).digest()].block_no
                )
        return out


def _hashes(case: I.Case, msgs: list[Any]) -> list[Any]:
    import hashlib

    names = {b.hash: i for i, b in enumerate(case.blocks)}
    out: list[Any] = []
    for m in msgs:
        if m[0] == 2:
            out.append(names[hashlib.blake2b(m[1][1].value, digest_size=32).digest()])
        elif m[0] == 3:
            out.append(("rollback", None if m[1] == [] else names[bytes(m[1][1])]))
    return out


async def test_a_deep_fork_rolls_back_to_the_shared_block_then_serves_the_fork() -> None:
    v = _Victim("fork_switch_depth3", reveal_delay=0.02)
    await v.start()
    first = await v.follow(6)
    assert _hashes(v.case, first) == [0, 1, 2, 3, 4, 5]
    second = await v.follow(5)
    assert _hashes(v.case, second) == [("rollback", 2), 6, 7, 8, 9]
    assert second[-1][2] == [v.case.blocks[9].point, 6]  # the advertised tip is the fork's
    assert v.inj.phase == 1 and [e["kind"] for e in v.events.items].count("phase") == 1
    await v.close()


async def test_a_fork_past_k_rolls_back_to_genesis_block() -> None:
    v = _Victim("fork_beyond_k", reveal_delay=0.02)
    await v.start()
    await v.follow(8)
    (rb,) = await v.follow(1)
    assert _hashes(v.case, [rb]) == [("rollback", 0)]
    await v.close()


async def test_a_duplicate_header_waits_for_its_first_copys_fetch() -> None:
    v = _Victim("dup_header_repeat", reveal_delay=0.02)
    await v.start()
    for i in range(6):
        m = await v.next()
        assert _hashes(v.case, [m]) == [i]
    v.send(I.CHAIN_SYNC, [0])
    assert await v.recv(I.CHAIN_SYNC) == [[1]]  # held: block 5 not fetched yet
    await v.quiet(I.CHAIN_SYNC, 0.1)
    await v.fetch(v.case.blocks[5])
    (m,) = await v.recv(I.CHAIN_SYNC)
    print("DBG", repr(m)[:300])
    assert _hashes(v.case, [m]) == [5]
    await v.close()


async def test_a_reserved_chain_rolls_back_and_forward_again() -> None:
    v = _Victim("dup_rollback_reserve", reveal_delay=0.02)
    await v.start()
    await v.follow(6)
    msgs = await v.follow(3)
    assert _hashes(v.case, msgs) == [("rollback", 3), 4, 5]
    assert v.inj.phase == 2
    await v.close()


async def test_a_wrong_era_header_goes_out_in_the_babbage_envelope() -> None:
    v = _Victim("wrong_era_header", reveal_delay=0.02)
    await v.start()
    msgs = await v.follow(6)
    assert [m[1][0] for m in msgs] == [6, 6, 6, 6, 6, 5]
    await v.close()


async def test_a_phase_ends_on_its_timeout_when_its_tip_is_never_fetched() -> None:
    cf = _cf()
    case = cf.cases["fork_shorter_depth3"]
    p = _Peer("fork_shorter_depth3")
    p.inj = I.Injector(case, cf.network_magic, p.events, reveal_delay=5, phase_timeout=0.05)
    p.task.cancel()
    p.reader = asyncio.StreamReader()
    p.task = asyncio.get_running_loop().create_task(p.inj.handle(p.reader, p.writer))
    await p.handshake()
    p.send(I.CHAIN_SYNC, [4, [[]]])
    p.send(I.CHAIN_SYNC, [0])
    await p.recv(I.CHAIN_SYNC, 2)
    for _ in range(6):
        p.send(I.CHAIN_SYNC, [0])
        await p.recv(I.CHAIN_SYNC)
    p.send(I.CHAIN_SYNC, [0])
    assert await p.recv(I.CHAIN_SYNC) == [[1]]
    (rb,) = await p.recv(I.CHAIN_SYNC, timeout=2)
    assert rb[:2] == [3, case.blocks[2].point]
    p.inj.close()
    await p.close()


async def test_block_fetch_serves_a_range_of_an_earlier_phase() -> None:
    v = _Victim("fork_switch_depth3", reveal_delay=0.02)
    await v.start()
    await v.follow(6)
    await v.follow(5)  # now phase 1
    b = v.case.blocks
    v.send(I.BLOCK_FETCH, [0, b[3].point, b[5].point])  # A's blocks, not on the fork
    got = await v.recv(I.BLOCK_FETCH, 5)
    assert [m[1].value for m in got[1:-1]] == [b[3].raw, b[4].raw, b[5].raw]
    await v.close()


@pytest.mark.parametrize("name", sorted(json.loads(CASES.read_text())["cases"], key=str), ids=str)
async def test_every_case_speaks_the_cddl(name: Any) -> None:
    """A cooperative victim follows the case to its end; every message has a server rule's shape."""
    v = _Victim(name["name"], reveal_delay=0.01)
    v.inj.phase_timeout = 0.2
    await v.start()
    headers = 0
    while True:
        try:
            (m,) = await v.follow(1)
        except AssertionError as exc:
            assert "timed out" in str(exc)
            break
        headers += m[0] == 2
    assert headers >= len(v.case.phases[0])
    v.inj.close()
    await v.close()


def test_every_case_loads_with_its_phases_holds_and_tip() -> None:
    cf = _cf()
    assert len(cf.cases) == 39
    for c in cf.cases.values():
        assert c.phases and all(c.phases)
        if c.verdict == "observe":
            assert c.expect_tip is None
        else:
            assert c.expect_tip is not None
        if c.verdict == "reject":
            assert c.needles
    f = cf.cases["fork_switch_depth3"]
    assert f.phases == ((0, 1, 2, 3, 4, 5), (0, 1, 2, 6, 7, 8, 9)) and f.expect_tip == f.served_tip
    assert cf.cases["dup_header_repeat"].holds == frozenset({(0, 6)})
    assert cf.cases["rs_block_no"].holds == frozenset({(0, 5)})
    assert not cf.cases["control"].scripted and cf.cases["fork_beyond_k"].scripted
    # M7.3.8g: dup_header_repeat and M7.3.8h's known_invalid_header wait on a
    # module (M7.7.13, VNODE-574); only the latter judges a disconnect.
    assert {n: c.pending for n, c in cf.cases.items() if c.pending} == {
        "dup_header_repeat": "M7.7.13",
        "known_invalid_header": "M7.7.13",
    }
    assert {n: c.disconnect for n, c in cf.cases.items() if c.disconnect} == {
        "known_invalid_header": '"exception":"InvalidBlock'
    }


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"phases": [[0, 99]]}, "does not hold"),
        ({"phases": [[0, 1]], "expect": {"verdict": "accept"}}, "names its expected tip"),
        ({"holds": [[0, 0]]}, "after the first"),
        ({"expect": {"verdict": "reject", "tip": 1}}, "constructors"),
        ({"expect": {"verdict": "maybe"}}, "verdict"),
        # cases[0] is the control: an accept case cannot wait on a module,
        # nor expect a disconnect.
        ({"pending": "M7.7.13"}, "pending"),
        ({"expect": {"verdict": "accept", "disconnect": "X"}}, "disconnect"),
    ],
)
def test_case_file_refuses_a_bad_script(tmp_path: Path, change: dict, match: str) -> None:
    doc = json.loads(CASES.read_text())
    doc["cases"] = [dict(doc["cases"][0], **change)]
    bad = tmp_path / "cases.json"
    bad.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match=match):
        I.CaseFile.load(bad)


def test_a_disconnect_must_be_one_of_the_cases_needles(tmp_path: Path) -> None:
    doc = json.loads(CASES.read_text())
    (c,) = [c for c in doc["cases"] if c["name"] == "known_invalid_header"]
    c["expect"] = dict(c["expect"], disconnect="NotANeedle")
    doc["cases"] = [c]
    bad = tmp_path / "cases.json"
    bad.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="disconnect"):
        I.CaseFile.load(bad)


async def test_a_close_after_the_crafted_header_counts_as_a_drop() -> None:
    """known_invalid_header: block 6 waits for block 5's fetch; the victim's
    close counts as a drop only once the trigger (block 6, the header on top
    of the invalid block) has gone out on that connection.
    """
    v = _Victim("known_invalid_header", reveal_delay=0.02)
    await v.start()
    got = await v.follow(7)  # blocks 0-4, then the invalid 5, then 6 on top of it
    assert _hashes(v.case, got) == [0, 1, 2, 3, 4, 5, 6]
    assert v.inj.drops == 0
    await v.close()
    assert v.inj.drops == 1 and v.inj.early_drops == 0
    (d,) = [e for e in v.events.items if e["kind"] == "disconnect"]
    assert d["after_trigger"] is True and d["before_trigger"] is False
    assert v.inj.trigger == v.case.blocks[v.case.phases[0][6]].hash
    clean = _Victim("known_invalid_header", reveal_delay=0.02)
    await clean.start()
    await clean.follow(3)
    await clean.close()
    assert clean.inj.drops == 0 and clean.inj.early_drops == 0


async def test_a_drop_over_the_invalid_tip_itself_is_early() -> None:
    """A victim that drops the peer once block 5 is fetched, before block 6
    went out (no pipelining forgiveness), does not make Haskell's drop.
    """
    v = _Victim("known_invalid_header", reveal_delay=0.02)
    await v.start()
    assert _hashes(v.case, await v.follow(5)) == [0, 1, 2, 3, 4]
    v.send(I.CHAIN_SYNC, [0])  # header 5, its block not fetched: 6 stays held
    got: list[Any] = []
    while not _hashes(v.case, got):  # MsgAwaitReply first: 5 waits on 4's fetch
        got += await v.recv(I.CHAIN_SYNC)
    assert _hashes(v.case, got) == [5]
    await v.close()
    assert v.inj.drops == 0 and v.inj.early_drops == 1
    (d,) = [e for e in v.events.items if e["kind"] == "disconnect"]
    assert d["before_trigger"] is True


async def test_a_drop_with_no_invalid_header_is_counted_too() -> None:
    """An accept case has no trigger: a drop there is ``other_drops``, which
    the judge compares like the others (Haskell keeps the peer).
    """
    v = _Victim("control", reveal_delay=0.02)
    await v.start()
    assert _hashes(v.case, await v.follow(2)) == [0, 1]
    await v.close()
    assert (v.inj.drops, v.inj.early_drops, v.inj.other_drops) == (0, 0, 1)
    (d,) = [e for e in v.events.items if e["kind"] == "disconnect"]
    assert d["after_trigger"] is False and d["before_trigger"] is False
    case = v.case
    assert I.outcome(case, None, [], True, True, "", 0, 0, 1)["dropped_other"] is True


def test_a_disconnect_case_needs_the_drop_and_for_haskell_its_needle() -> None:
    case = _cf().cases["known_invalid_header"]
    tip = case.expect_tip.hash.hex()
    exc, body = case.needles
    both = {exc: 1, body: 1}
    assert I.decide(case, tip, both, True, True, 0)[0] == "fail"
    assert I.decide(case, tip, both, True, True, 1) == (
        "pass",
        f"rejected with {exc} and dropped the connection; tip stays at {tip[:16]}",
    )
    assert I.decide(case, tip, {body: 1}, True, True, 1)[0] == "fail"
    # vibe names its exceptions its own way: the drop is its whole check.
    assert I.decide(case, tip, {body: 1}, True, True, 1, "vibe")[0] == "pass"
    # A drop over the invalid tip itself fails, whatever came after.
    assert I.decide(case, tip, both, True, True, 1, "haskell", 1)[1].endswith(
        "before the trigger header (over the invalid block itself)"
    )
    assert I.outcome(case, tip, ["x"], True, True, "", 1, 1)["dropped_early"] is True
    assert I.outcome(case, tip, ["x"], True, True, "", 2)["disconnected"] is True
    assert I.outcome(case, tip, ["x"], True, True)["disconnected"] is False


# ---------------------------------------------------------------------------
# Outcomes, the comparison and the judge
# ---------------------------------------------------------------------------


def test_the_outcome_rule() -> None:
    cf = _cf()
    rej = cf.cases["rs_block_no"]
    parent, mutant = rej.blocks[4].hash.hex(), rej.blocks[5].hash.hex()
    o = I.outcome
    assert o(rej, mutant, [], True, True)["verdict"] == "adopted"
    assert o(rej, parent, ["UnexpectedBlockNo"], True, True)["verdict"] == "rejected"
    kept = o(rej, parent, [], True, True)
    assert kept["verdict"] == "rejected" and kept["tip_name"] == "pool[4] #4"
    assert o(rej, None, [], True, True)["verdict"] == "stalled"
    assert o(rej, None, [], False, True)["verdict"] == "void"
    ex = o(rej, parent, [], True, False, "boom")
    assert ex["verdict"] == "exited" and "boom" in ex["reason"]


def _res(
    verdict: str, outcome: str, tip: str | None = "t", stage: str | None = "header"
) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "reason": "r",
        "expect": {"stage": stage},
        "outcome": {"verdict": outcome, "tip": tip},
    }


@pytest.mark.parametrize(
    ("h", "v", "status"),
    [
        (_res("pass", "rejected"), _res("fail", "rejected"), "pass"),
        (_res("pass", "rejected"), _res("fail", "adopted", "u"), "expected-before-C2"),
        (_res("pass", "adopted"), _res("fail", "rejected"), "fail"),
        (_res("pass", "rejected"), _res("fail", "rejected", "u"), "fail"),
        (_res("pass", "rejected"), _res("fail", "stalled", None), "fail"),
        (_res("fail", "adopted"), _res("pass", "adopted"), "fail"),
        (_res("pass", "adopted"), _res("void", "void", None), "void"),
        (_res("pass", "adopted"), None, "void"),
        # Only the header stage is excused before C2: vibe already checks
        # bodies, decodes and the ledger, and chain selection is not C2's.
        (_res("pass", "rejected", stage="ledger"), _res("fail", "adopted", "u"), "fail"),
        (_res("pass", "rejected", stage="fetch"), _res("fail", "adopted", "u"), "fail"),
        (_res("pass", "rejected", stage="decode"), _res("fail", "adopted", "u"), "fail"),
        (_res("pass", "rejected", stage=None), _res("fail", "adopted", "u", None), "fail"),
    ],
)
def test_vibe_is_judged_against_haskell(h: Any, v: Any, status: str) -> None:
    assert I.compare(h, v, True, True)[0] == status


def test_after_c2_an_adoption_haskell_rejects_fails() -> None:
    assert (
        I.compare(_res("pass", "rejected"), _res("fail", "adopted", "u"), True, False)[0] == "fail"
    )


@pytest.mark.parametrize(
    ("h", "v", "before_c2", "landed", "status"),
    [
        # A pending module not landed: an adoption of what Haskell rejects is
        # expected-pending, before C2 and after, whatever the stage.
        (_res("pass", "rejected"), _res("fail", "adopted", "u"), False, set(), "expected-pending"),
        (_res("pass", "rejected"), _res("fail", "adopted", "u"), True, set(), "expected-pending"),
        (
            _res("pass", "rejected", stage="ledger"),
            _res("fail", "adopted", "u", "ledger"),
            False,
            {"M7.1.1"},
            "expected-pending",
        ),
        # Landed: judged as a case without pending.
        (_res("pass", "rejected"), _res("fail", "adopted", "u"), False, {"M7.7.13"}, "fail"),
        (
            _res("pass", "rejected"),
            _res("fail", "adopted", "u"),
            True,
            {"M7.7.13"},
            "expected-before-C2",
        ),
        # Only an adoption of a rejection waits: other disagreements fail,
        # an agreement passes.
        (_res("pass", "rejected"), _res("fail", "rejected", "u"), False, set(), "fail"),
        (_res("pass", "adopted"), _res("fail", "rejected"), False, set(), "fail"),
        (_res("pass", "rejected"), _res("fail", "stalled", None), False, set(), "fail"),
        (_res("pass", "rejected"), _res("fail", "rejected"), False, set(), "pass"),
    ],
)
def test_a_pending_module_holds_its_rejection_until_it_lands(
    h: Any, v: Any, before_c2: bool, landed: set[str], status: str
) -> None:
    got, reason = I.compare(h, v, True, before_c2, "M7.7.13", landed)
    assert got == status
    if status == "expected-pending":
        assert "pending M7.7.13" in reason


def _disc(
    verdict: str, dropped: bool, tip: str | None = "t", early: bool = False
) -> dict[str, Any]:
    r = _res(verdict, "rejected", tip)
    r["expect"]["disconnect"] = "X"
    r["outcome"]["disconnected"] = dropped
    r["outcome"]["dropped_early"] = early
    return r


@pytest.mark.parametrize(
    ("v", "landed", "status"),
    [
        # Haskell dropped the peer: vibe keeping it waits for M7.7.13 ...
        (_disc("fail", False), set(), "expected-pending"),
        # ... and fails once it has landed.
        (_disc("fail", False), {"M7.7.13"}, "fail"),
        (_disc("pass", True), set(), "pass"),
        (_disc("pass", True), {"M7.7.13"}, "pass"),
        # Another tip is a disagreement whatever the connection did.
        (_disc("pass", True, "u"), set(), "fail"),
        # Dropping over the invalid tip itself, which Haskell forgives, fails
        # whether or not M7.7.13 has landed: vibe must keep that connection.
        (_disc("pass", True, early=True), set(), "fail"),
        (_disc("pass", True, early=True), {"M7.7.13"}, "fail"),
    ],
)
def test_a_disconnect_case_compares_the_connection_too(
    v: Any, landed: set[str], status: str
) -> None:
    got, reason = I.compare(_disc("pass", True), v, True, False, "M7.7.13", landed)
    assert got == status
    assert "haskell dropped the connection after the trigger header" in reason


def _drop(r: dict[str, Any], after: bool = False, early: bool = False, other: bool = False):
    r["outcome"].update(disconnected=after, dropped_early=early, dropped_other=other)
    return r


@pytest.mark.parametrize(
    ("h", "v", "landed", "status"),
    [
        # Every case compares the connection, not only a disconnect case: a
        # header-stage reject Haskell's client drops the peer over ...
        (_drop(_res("pass", "rejected"), after=True), _res("pass", "rejected"), (), "expected-pending"),
        (_drop(_res("pass", "rejected"), after=True), _res("pass", "rejected"), ("M7.7.13",), "fail"),
        (_drop(_res("pass", "rejected"), after=True), _drop(_res("pass", "rejected"), after=True), (), "pass"),
        # ... a body the ledger refuses (invalidBlockRejector) ...
        (_drop(_res("pass", "rejected", stage="ledger"), after=True), _res("pass", "rejected", stage="ledger"), (), "expected-pending"),
        # ... but a decode-stage drop is the codec's, not the client's.
        (_drop(_res("pass", "rejected", stage="decode"), after=True), _res("pass", "rejected", stage="decode"), (), "fail"),
        # A deep fork or repeated header (no invalid block) drops too.
        (_drop(_res("pass", "rejected"), other=True), _res("pass", "rejected"), (), "expected-pending"),
        # Where Haskell keeps the connection vibe must keep it too.
        (_res("pass", "adopted", stage=None), _drop(_res("pass", "adopted", stage=None), other=True), (), "fail"),
        (_res("pass", "rejected"), _drop(_res("pass", "rejected"), after=True), (), "fail"),
        # A tip disagreement stays a fail whatever the connection did.
        (_drop(_res("pass", "rejected"), after=True), _res("fail", "rejected", "u"), (), "fail"),
        # An excused adoption with an excused drop stays excused.
        (_drop(_res("pass", "rejected"), after=True), _res("fail", "adopted", "u"), (), "expected-before-C2"),
    ],
)  # fmt: skip
def test_every_case_compares_the_connection(
    h: dict[str, Any], v: dict[str, Any], landed: tuple[str, ...], status: str
) -> None:
    got, reason = I.compare(h, v, True, True, "", set(landed))
    assert got == status, reason
    assert "dropped the connection" in reason


VT, HT = I.NEEDLE_EQUIVALENTS["aligned_valid_flags_dup"]


def _avf(
    name: str = "aligned_valid_flags_dup",
    vibe_text: bool = True,
    h_needle: str = HT,
    v_drop: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    h = _drop(_res("pass", "rejected", stage="decode"), after=True)
    v = _drop(_res("pass", "rejected", stage="decode"), after=v_drop)
    h["case"] = v["case"] = name
    h["observed"] = {"needles": {h_needle: 2}}
    v["observed"] = {"needles": {}, "equivalents": {VT: 1 if vibe_text else 0}}
    return h, v


def test_the_equivalence_stands_in_for_haskells_text_on_its_case_only() -> None:
    """GHC's ErrorCall from cardano-ledger's ``alignedValidFlags``
    (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:284-291,
    Seq.replicate at 287 and 289, called from the decoder at 233; the vendored
    pin 8af7a3a9) is Haskell's only class for aligned_valid_flags_dup.
    """
    got, reason = I.compare(*_avf(), True, False)
    assert got == "pass" and "stands for haskell's" in reason
    # Any other case, vibe's text missing or another Haskell class: no mapping.
    assert I.compare(*_avf(name="kes_sig_truncated"), True, False)[0] == "tip-only"
    assert I.compare(*_avf(vibe_text=False), True, False)[0] == "tip-only"
    other = I.compare(*_avf(h_needle="DeserialiseFailure"), True, False)
    assert other[0] == "tip-only" and "stands for" not in other[1]
    # The drops must agree too: vibe keeping what Haskell dropped keeps its status.
    kept = I.compare(*_avf(v_drop=False), True, False)
    assert kept[0] == "fail" and "stands for" not in kept[1]
    # A different tip keeps its status as well.
    h, v = _avf()
    v["outcome"]["tip"] = "u"
    assert I.compare(h, v, True, False)[0] == "fail"


def test_judge_rescans_an_older_victim_log_for_the_equivalent(tmp_path: Path) -> None:
    h, v = _avf()
    del v["observed"]["equivalents"]
    _write(tmp_path, "haskell", "aligned_valid_flags_dup", h)
    _write(tmp_path, "vibe", "aligned_valid_flags_dup", v)
    log = tmp_path / "vibe" / "cases" / "aligned_valid_flags_dup" / "victim.log"
    log.write_text(
        f"WARNING connection ended: DecoderFailure block-fetch: {VT} -1 (indices [0, 0])\n"
    )
    code, doc = I.judge(tmp_path, ["aligned_valid_flags_dup"], ["haskell", "vibe"], False)
    assert code == 0 and doc["detail"]["aligned_valid_flags_dup"]["status"] == "pass"


def test_judge_counts_expected_pending_as_no_failure(tmp_path: Path) -> None:
    """``pending`` recorded in the results (``expect.pending``) is used when
    no case file is given; the step's exit stays 0.
    """
    h = _res("pass", "rejected")
    h["expect"]["pending"] = "M7.7.13"
    _write(tmp_path, "haskell", "p", h)
    _write(tmp_path, "vibe", "p", {**_res("fail", "adopted", "u"), "expect": h["expect"]})
    code, doc = I.judge(tmp_path, ["p"], ["haskell", "vibe"], before_c2=False)
    assert code == 0 and doc["verdict"] == "pass"
    assert doc["counts"]["expected-pending"] == 1 and doc["detail"]["p"]["pending"] == "M7.7.13"
    marks = json.loads((tmp_path / "marks.json").read_text())
    assert marks["p"]["verdict"] == "expected-pending"
    code, doc = I.judge(tmp_path, ["p"], ["haskell", "vibe"], False, ["M7.7.13"])
    assert code == 1 and doc["detail"]["p"]["status"] == "fail"
    # A case file without pending for the case overrides the records.
    code, doc = I.judge(tmp_path, ["p"], ["haskell", "vibe"], False, [], {"p": ""})
    assert code == 1 and doc["detail"]["p"]["pending"] is None


def _write(d: Path, victim: str, name: str, r: dict[str, Any]) -> None:
    p = d / victim / "cases" / name
    p.mkdir(parents=True)
    (p / "result.json").write_text(json.dumps({"case": name, "start": "s", "end": "e", **r}))


def test_judge_sets_vibe_against_haskell(tmp_path: Path) -> None:
    _write(tmp_path, "haskell", "a", _res("pass", "adopted"))
    _write(tmp_path, "vibe", "a", _res("pass", "adopted"))
    _write(tmp_path, "haskell", "b", _res("pass", "rejected"))
    _write(tmp_path, "vibe", "b", _res("fail", "adopted", "u"))
    code, doc = I.judge(tmp_path, ["a", "b"], ["haskell", "vibe"])
    assert code == 0 and doc["verdict"] == "pass"
    assert doc["counts"] == {
        "pass": 1,
        "tip-only": 0,
        "expected-before-C2": 1,
        "expected-pending": 0,
        "void": 0,
        "fail": 0,
    }
    assert doc["detail"]["b"]["status"] == "expected-before-C2" and not doc["detail"]["b"]["pass"]
    assert doc["victims"] == ["haskell", "vibe"] and doc["oracle"] == "haskell"
    saved = json.loads((tmp_path / "summary.json").read_text())
    assert saved["detail"]["a"]["vibe"]["outcome"]["verdict"] == "adopted"
    marks = json.loads((tmp_path / "marks.json").read_text())
    assert marks["b"]["verdict"] == "expected-before-C2"


def test_a_deliberate_mismatch_fails_the_step(tmp_path: Path) -> None:
    """A vibe rejection on another tip than Haskell's: the judge exits 1."""
    _write(tmp_path, "haskell", "x", _res("pass", "rejected", "aa"))
    _write(tmp_path, "vibe", "x", _res("fail", "rejected", "bb"))
    _write(tmp_path, "haskell", "y", _res("pass", "rejected", "aa", "ledger"))
    _write(tmp_path, "vibe", "y", _res("fail", "adopted", "bb", "ledger"))
    argv = ["judge", "--out", str(tmp_path), "--victims", "haskell", "vibe", "--expect", "x"]
    assert I.main(argv) == 1
    doc = json.loads((tmp_path / "summary.json").read_text())
    assert doc["verdict"] == "fail" and doc["detail"]["x"]["status"] == "fail"
    assert I.main([*argv[:-1], "y"]) == 1


def _named(r: dict[str, Any], *needles: str, disconnect: str = "") -> dict[str, Any]:
    r = dict(r, observed={"needles": {n: 1 for n in needles}})
    if disconnect:
        r["expect"] = {**r["expect"], "disconnect": disconnect}
    return r


@pytest.mark.parametrize(
    ("h", "v", "status", "says"),
    [
        (("UnexpectedBlockNo",), ("UnexpectedBlockNo",), "pass", ""),
        (
            ("UnexpectedPrevHash",),
            ("UnexpectedBlockNo",),
            "fail",
            "but haskell rejected with UnexpectedPrevHash, vibe with UnexpectedBlockNo",
        ),
        (
            ("UnexpectedPrevHash",),
            (),
            "tip-only",
            "haskell rejected with UnexpectedPrevHash, vibe's log names no rejection class",
        ),
        # Both classes, in any order; one of two is another class.
        (("A", "B"), ("B", "A"), "pass", ""),
        (("A", "B"), ("A",), "fail", "vibe with A"),
        # Haskell's log names none (a fork it kept): verdict and tip only.
        ((), (), "pass", ""),
        ((), ("A",), "pass", ""),
    ],
)
def test_a_rejection_compares_its_class(
    h: tuple[str, ...], v: tuple[str, ...], status: str, says: str
) -> None:
    """VNODE-804: agreeing on verdict and tip is not enough for a rejection;
    the constructors each victim's log named must be the same.
    """
    got, reason = I.compare(
        _named(_res("pass", "rejected"), *h), _named(_res("fail", "rejected"), *v), True, True
    )
    assert got == status and says in reason


def test_the_class_leaves_out_the_disconnect_needle() -> None:
    """The disconnect needle is Haskell's trace form of the client's
    exception: vibe's drop is compared, not its wording.
    """
    d = '"exception":"InvalidBlock'
    h = _named(_res("pass", "rejected"), d, "WrongBlockBodySizeBBODY", disconnect=d)
    h["outcome"]["disconnected"] = True
    v = _named(_res("fail", "rejected"), "WrongBlockBodySizeBBODY", disconnect=d)
    v["outcome"]["disconnected"] = True
    assert I.compare(h, v, True, True)[0] == "pass"
    assert I.rejection_classes(h) == ["WrongBlockBodySizeBBODY"]


def test_judge_voids_a_missing_vibe_run(tmp_path: Path) -> None:
    _write(tmp_path, "haskell", "a", _res("pass", "adopted"))
    code, doc = I.judge(tmp_path, ["a"], ["haskell", "vibe"])
    assert code == 2 and doc["detail"]["a"]["status"] == "void"
    code, doc = I.judge(tmp_path, ["a"], ["haskell"])
    assert code == 0


def _reached(r: dict[str, Any], phase: int, phases: int, sent: bool | None = None) -> dict:
    r = dict(r, expect={**r["expect"], "phases": phases}, observed={"phase": phase})
    if sent is not None:
        r["observed"]["invalid_header_sent"] = sent
    return r


@pytest.mark.parametrize(
    ("h", "v", "status"),
    [
        # Both met the whole two-phase case and agree: pass.
        (
            _reached(_res("pass", "rejected"), 1, 2),
            _reached(_res("fail", "rejected"), 1, 2),
            "pass",
        ),
        # vibe stopped in phase 0 on Haskell's tip: it never weighed the fork.
        (
            _reached(_res("pass", "rejected"), 1, 2),
            _reached(_res("fail", "rejected"), 0, 2),
            "void",
        ),
        # Haskell stopped before the last phase: the oracle's answer is incomplete.
        (_reached(_res("pass", "adopted"), 1, 3), _reached(_res("pass", "adopted"), 2, 3), "void"),
        # Haskell met the crafted header, vibe was never served it.
        (
            _reached(_res("pass", "rejected"), 0, 1, True),
            _reached(_res("fail", "rejected"), 0, 1, False),
            "void",
        ),
        # A disagreement stays a disagreement however far vibe got.
        (
            _reached(_res("pass", "rejected", stage="ledger"), 1, 2),
            _reached(_res("fail", "adopted", "u", "ledger"), 0, 2),
            "fail",
        ),
    ],
)
def test_a_run_that_missed_part_of_its_case_is_void_not_pass(h: Any, v: Any, status: str) -> None:
    assert I.compare(h, v, True, True)[0] == status


def test_the_settle_window_waits_for_the_last_phase() -> None:
    """A keep case's expected tip is phase 0's: the run must not settle there
    before the fork (phase 1) has been served.
    """
    cf = _cf()
    case = cf.cases["tie_outside_window_keep_first"]
    inj = I.Injector(case, cf.network_magic, I.Events(None))
    tip = case.expect_tip.hash.hex()
    assert case.phases[0][-1] == case.tip_index  # the expected tip is phase 0's tip
    assert not I.finished(case, inj, tip, {})
    inj.phase = len(case.phases) - 1
    assert I.finished(case, inj, tip, {})
    assert not I.finished(case, inj, case.served_tip.hash.hex(), {})
    rej = cf.cases["fork_beyond_k"]
    inj = I.Injector(rej, cf.network_magic, I.Events(None))
    inj.phase = len(rej.phases) - 1
    tip = rej.expect_tip.hash.hex()
    assert not I.finished(rej, inj, tip, {})  # no constructor logged yet
    assert I.finished(rej, inj, tip, {"NoMoreIntersection": 1})


FROZEN = ROOT / "infra/devnet/results/m7.3.8c-injector"


#: The 2026-12-29 smoke's rejections both victims agreed on by verdict and tip
#: but not by class (VNODE-804's strict comparison): vibe named other
#: constructors than Haskell's ...
CLASS_FAIL = {"body_swap", "rs_block_size", "rs_prev_hash"}
#: ... or none at all (it dropped the peer at block-fetch, no ChainDB line).
TIP_ONLY = {"aligned_valid_flags_dup", "fork_beyond_k", "rs_body_hash", "wrong_era_block"}


def test_the_frozen_smoke_rejudged(tmp_path: Path) -> None:
    """The 2026-12-29 smoke under the current judge: ``dup_rollback_reserve``
    is void, because its Haskell run settled in phase 1 of 0-2 (the run loop
    then settled on an earlier phase's tip); the rejection-class comparison
    fails ``CLASS_FAIL`` and marks ``TIP_ONLY``; the rest is the frozen summary.
    """
    for p in sorted((FROZEN / "cases").glob("*/*.json")):
        d = tmp_path / p.parent.name / "cases" / p.stem
        d.mkdir(parents=True)
        (d / "result.json").write_bytes(p.read_bytes())
    frozen = json.loads((FROZEN / "summary.json").read_text())
    code, doc = I.judge(tmp_path, list(frozen["detail"]), ["haskell", "vibe"])
    assert code == 1
    assert doc["counts"] == {
        "pass": 26,
        "tip-only": 4,
        "expected-before-C2": 2,
        "expected-pending": 0,
        "void": 1,
        "fail": 3,
    }
    changed = {n for n, c in doc["detail"].items() if c["status"] != frozen["detail"][n]["status"]}
    assert changed == {"dup_rollback_reserve"} | CLASS_FAIL | TIP_ONLY
    assert doc["detail"]["dup_rollback_reserve"]["status"] == "void"
    assert {n for n, c in doc["detail"].items() if c["status"] == "fail"} == CLASS_FAIL
    assert {n for n, c in doc["detail"].items() if c["status"] == "tip-only"} == TIP_ONLY
    assert doc["detail"]["rs_prev_hash"]["reason"].endswith(
        "but haskell rejected with UnexpectedPrevHash, vibe with UnexpectedBlockNo"
    )


def _frozen_smoke(tmp_path: Path) -> list[str]:
    for p in sorted((FROZEN / "cases").glob("*/*.json")):
        d = tmp_path / p.parent.name / "cases" / p.stem
        d.mkdir(parents=True)
        (d / "result.json").write_bytes(p.read_bytes())
    return list(json.loads((FROZEN / "summary.json").read_text())["detail"])


def _pending() -> dict[str, str]:
    return {n: c.pending for n, c in I.CaseFile.load(CASES).cases.items()}


@pytest.mark.parametrize(
    ("before_c2", "landed", "code", "counts", "dup", "wrong_era"),
    [
        # Before C2 the case file's pending module wins over the C2 excuse.
        (True, [], 1, (26, 4, 1, 1, 1, 3), "expected-pending", "expected-before-C2"),
        # After C2: dup_header_repeat still waits for M7.7.13; wrong_era_header
        # (no pending) is judged, and these pre-C2 records fail it.
        (False, [], 1, (26, 4, 0, 1, 1, 4), "expected-pending", "fail"),
        (False, ["M7.7.13"], 1, (26, 4, 0, 0, 1, 5), "fail", "fail"),
        (True, ["M7.7.13"], 1, (26, 4, 2, 0, 1, 3), "expected-before-C2", "expected-before-C2"),
    ],
    ids=["before-c2", "after-c2", "after-c2-landed", "before-c2-landed"],
)
def test_the_frozen_smoke_rejudged_with_the_pending_modules(
    tmp_path: Path,
    before_c2: bool,
    landed: list[str],
    code: int,
    counts: tuple[int, ...],
    dup: str,
    wrong_era: str,
) -> None:
    """The 2026-12-29 records with the case file's ``pending`` (M7.3.8g):
    ``dup_header_repeat`` is ``expected-pending`` on M7.7.13 until
    ``--landed M7.7.13``, whatever ``--after-c2`` says.
    """
    names = _frozen_smoke(tmp_path)
    got, doc = I.judge(tmp_path, names, ["haskell", "vibe"], before_c2, landed, _pending())
    assert got == code
    assert tuple(doc["counts"][k] for k in I.STATUSES) == counts
    assert doc["detail"]["dup_header_repeat"]["status"] == dup
    assert doc["detail"]["dup_header_repeat"]["pending"] == "M7.7.13"
    assert doc["detail"]["wrong_era_header"]["status"] == wrong_era
    assert doc["landed"] == landed
    if dup == "expected-pending":
        assert "pending M7.7.13" in doc["detail"]["dup_header_repeat"]["reason"]


def test_the_judge_cli_reads_pending_from_the_case_file(tmp_path: Path) -> None:
    """``judge --after-c2 --cases``: exit 1 on ``wrong_era_header`` and the
    three ``CLASS_FAIL`` cases; ``--landed M7.7.13`` adds ``dup_header_repeat``.
    """
    names = _frozen_smoke(tmp_path)
    base = ["judge", "--out", str(tmp_path), "--victims", "haskell", "vibe", "--after-c2"]
    base += ["--cases", str(CASES)]
    assert I.main([*base, "--expect", *names]) == 1
    doc = json.loads((tmp_path / "summary.json").read_text())
    assert doc["counts"]["expected-pending"] == 1 and doc["counts"]["fail"] == 4
    assert I.main([*base, "--landed", "M7.7.13", "--expect", *names]) == 1
    doc = json.loads((tmp_path / "summary.json").read_text())
    assert doc["counts"]["expected-pending"] == 0 and doc["counts"]["fail"] == 5
    assert doc["landed"] == ["M7.7.13"]
    # Without --cases the records name no pending (they predate it).
    assert I.main(base[:-2] + ["--expect", *names]) == 1
    doc = json.loads((tmp_path / "summary.json").read_text())
    assert doc["counts"]["expected-pending"] == 0 and doc["counts"]["fail"] == 5


ACCEPTANCE = ROOT / "infra/devnet/results/m7.7.13-injector"


@pytest.mark.parametrize(("step", "n"), [("header", 39), ("live", 2)])
def test_the_m7713_acceptance_record_rejudged(tmp_path: Path, step: str, n: int) -> None:
    """M7.7.13's acceptance (``batteries/injector-m7713.toml``, vibe at main
    7a31ed75): the recorded ``result.json`` files under the current judge,
    ``--landed M7.7.13 --after-c2``, are every case a pass, as the run's own
    summary says. The header step is every case of the case file.
    """
    frozen = ACCEPTANCE / step
    for p in sorted((frozen / "cases").glob("*/*.json")):
        d = tmp_path / p.parent.name / "cases" / p.stem
        d.mkdir(parents=True)
        (d / "result.json").write_bytes(p.read_bytes())
    names = list(json.loads((frozen / "summary.json").read_text())["detail"])
    if step == "header":
        assert set(names) == set(_pending())
    code, doc = I.judge(tmp_path, names, ["haskell", "vibe"], False, ["M7.7.13"], _pending())
    assert code == 0
    assert doc["counts"] == {s: (n if s == "pass" else 0) for s in I.STATUSES}


@pytest.mark.parametrize("bad", ["m7.7.13", "M7.7.13,", "7.7.13", "M7.7.13 M7.7.14", ""])
def test_the_judge_refuses_a_misspelt_landed_module(tmp_path: Path, bad: str) -> None:
    """A ``--landed`` value that is no module ID would match no case's
    ``pending`` and leave its rejection silently expected-pending: refused.
    """
    with pytest.raises(SystemExit) as e:
        I.main(["judge", "--out", str(tmp_path), "--landed", bad])
    assert e.value.code == 2
    assert not (tmp_path / "summary.json").exists()


# ---------------------------------------------------------------------------
# vibe's log
# ---------------------------------------------------------------------------

VIBE_LOG = """\
2026-12-29 12:20:35,1 vibe.cardano.node.chain_db_trace.add_block INFO TraceAddBlockEvent.AddedToCurrentChain {"kind":"AddedToCurrentChain","newtip":[65,"ee",4],"headers":[[65,"ee",4]],"prev":"bb","rollback":0,"intersection":null}
2026-12-29 12:20:36,1 vibe.cardano.node.chain_db_trace.add_block INFO TraceAddBlockEvent.AddBlockValidation.InvalidBlock {"kind":"InvalidBlock","block":[73,"0d"],"error":"ExtValidationErrorHeader(UnexpectedBlockNo(expected=5, actual=1005))"}
2026-12-29 12:20:37,1 vibe.cardano.node.miniprotocol_bundle WARNING Initiator 127.0.0.1:3001: block-fetch error, closing the connection: DecoderFailure: x
2026-12-29 12:20:38,1 vibe.cardano.node.chain_db_trace.add_block INFO TraceAddBlockEvent.SwitchedToAFork {"kind":"SwitchedToAFork","newtip":[95,"ff",6],"headers":[],"prev":"aa","rollback":3,"intersection":[49,"cc",2]}
"""


def test_vibe_tip_and_rejections_come_from_its_log() -> None:
    assert I.vibe_tip(VIBE_LOG) == {"hash": "ff", "slot": 95, "block": 6}
    assert I.vibe_tip("nothing\n") is None
    rej = I.vibe_rejections(VIBE_LOG)
    assert rej[0].startswith("InvalidBlock: ExtValidationErrorHeader(UnexpectedBlockNo")
    assert "closing the connection" in rej[1] and len(rej) == 2
    assert I.scan_log(VIBE_LOG, ("UnexpectedBlockNo",)) == {"UnexpectedBlockNo": 1}


# ---------------------------------------------------------------------------
# Live cases (M7.3.8i, VNODE-805): a chain forged at the step's start
# ---------------------------------------------------------------------------

CHAIN_DIR = ENV.parent


def _live_doc(start: float, slot_length: float, **live: float) -> dict[str, Any]:
    """The frozen chain as a live case file whose chain started at ``start``."""
    doc = I.live_case_file(CHAIN_DIR)
    doc["live"] = {"system_start": start, "slot_length": slot_length}
    if live:
        for c in doc["cases"]:
            c["live"] = dict(c["live"], **live)
    return doc


def _live_cf(tmp_path: Path, doc: dict[str, Any]) -> I.CaseFile:
    p = tmp_path / "live.json"
    p.write_text(json.dumps(doc))
    return I.CaseFile.load(p)


def test_chunk_blocks_are_the_frozen_chains_records() -> None:
    """The stdlib chunk splitter gives the blocks the vibe-side case builder froze."""
    got = [
        b
        for chunk in sorted((CHAIN_DIR / "immutable").glob("*.chunk"))
        for b in I.chunk_blocks(chunk.read_bytes())
    ]
    frozen = [I.Block.of_json(b) for b in json.loads(CASES.read_text())["chain"]]
    assert got[: len(frozen)] == frozen
    assert [b.block_no for b in got] == list(range(len(got)))


def test_the_live_case_file_of_a_forged_chain(tmp_path: Path) -> None:
    out = tmp_path / "live.json"
    assert I.main(["live-cases", "--chain", str(CHAIN_DIR), "--out", str(out)]) == 0
    doc = json.loads(out.read_text())
    # systemStart 2026-12-28T18:22:41Z, 0.1 s slots
    assert doc["live"] == {"system_start": 1798482161.0, "slot_length": 0.1}
    cf = I.CaseFile.load(out)
    far, near = cf.cases["far_future_header"], cf.cases["near_future_header"]
    assert far.live is not None and far.live[2:] == (5.0, 6.0, 30.0)
    assert far.disconnect == "FarFutureHeaderException" and far.pending == "M7.7.13"
    assert near.verdict == "accept" and near.wait and near.pending == "M7.7.13"
    assert far.expect_tip is None and far.target is None  # resolved at the case's start
    assert len(far.blocks) == len(doc["chain"]) > 10


def test_a_live_target_is_the_first_far_enough_block_after_a_gap(tmp_path: Path) -> None:
    start, sl = 1_000_000.0, 0.1
    cf = _live_cf(tmp_path, _live_doc(start, sl))
    far, near = cf.cases["far_future_header"], cf.cases["near_future_header"]
    slots = [b.slot for b in far.blocks]
    now = start + 300 * sl  # slot 300
    for case in (far, near):
        r = I.resolve_live(case, now)
        _ss, _sl, lead, gap, warm = case.live
        on = [start + s * sl for s in slots]
        p = r.target
        assert on[p] - lead >= now + warm and on[p] - on[p - 1] >= gap
        assert not any(
            on[i] - lead >= now + warm and on[i] - on[i - 1] >= gap for i in range(1, p)
        )
        assert r.phases == (tuple(range(p + 1)),) and len(r.blocks) == p + 1
        rel = {(ph, pos): t for ph, pos, t in r.release}
        assert rel[(0, p)] == pytest.approx(on[p] - lead)
        assert {pos for _, pos in rel} == {i for i in range(p) if on[i] > now} | {p}
        assert all(rel[(0, i)] == on[i] for i in range(p) if on[i] > now)
    rf = I.resolve_live(far, now)
    assert not rf.blocks[rf.target].valid and rf.tip_index == rf.target - 1
    assert rf.first_invalid == rf.target
    rn = I.resolve_live(near, now)
    assert all(b.valid for b in rn.blocks) and rn.tip_index == rn.target
    with pytest.raises(ValueError, match="no block of the forged chain"):
        I.resolve_live(far, start + slots[-1] * sl)
    # A target that goes out past the run's budget is no target.
    p = rf.target
    budget = start + slots[p] * sl - 5.0 - now
    assert I.resolve_live(far, now, budget).target == p
    with pytest.raises(ValueError, match="past the run's"):
        I.resolve_live(far, now, budget - 0.5)


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"expect": {"verdict": "reject"}}, "named constructors"),
        ({"expect": {"verdict": "observe"}}, "named constructors"),
        ({"expect": {"verdict": "reject", "needles": ["X"], "wait": True}}, "wait"),
        ({"expect": {"verdict": "accept", "disconnect": "X"}}, "disconnect"),
        ({"live": {"lead_s": 6.0, "min_gap_s": 5.0, "warmup_s": 1.0}}, "lead_s"),
        ({"pending": "m7.7.13"}, "module ID"),
    ],
)
def test_a_live_case_file_refuses_a_bad_case(
    tmp_path: Path, change: dict[str, Any], match: str
) -> None:
    doc = _live_doc(0.0, 0.1)
    doc["cases"] = [dict(doc["cases"][0], **change)]
    with pytest.raises(ValueError, match=match):
        _live_cf(tmp_path, doc)
    doc = _live_doc(0.0, 0.1)
    del doc["live"]
    with pytest.raises(ValueError, match="system_start"):
        _live_cf(tmp_path, doc)


class _LiveVictim(_Victim):
    """A cooperative victim of an already resolved case (a live one)."""

    def __init__(self, case: I.Case, inj: I.Injector | None = None) -> None:
        self.case = case
        self.events = inj.events if inj is not None else I.Events(None)
        self.inj = inj or I.Injector(case, 42, self.events, 0.02)
        self.reader = asyncio.StreamReader()
        self.writer = _Writer()
        self.task = asyncio.get_running_loop().create_task(
            self.inj.handle(self.reader, self.writer)
        )


def _resolved(tmp_path: Path, name: str) -> I.Case:
    """``name`` on the frozen chain at 0.01 s slots, started so the target goes out soon."""
    import time

    lv = {"lead_s": 0.05, "min_gap_s": 0.1, "warmup_s": 0.2}
    case = _live_cf(tmp_path, _live_doc(0.0, 0.01, **lv)).cases[name]
    start = time.time() - 0.3  # slots 0-30 are past, the rest arrive within ~2 s
    case = replace(case, live=(start, *case.live[1:]))
    return I.resolve_live(case, time.time())


async def test_live_headers_go_out_no_sooner_than_their_release(tmp_path: Path) -> None:
    import time

    case = _resolved(tmp_path, "near_future_header")
    rel = {pos: t for _, pos, t in case.release}
    v = _LiveVictim(case)
    await v.start()
    for pos in range(case.target + 1):
        (m,) = await v.follow(1)
        assert _hashes(case, [m]) == [pos]
        assert time.time() >= rel.get(pos, 0.0) - 0.01
    p = case.target
    assert v.inj.fetched_at[case.blocks[p].hash] < case.onset(p)  # this victim does not wait
    lead = case.onset(p) - v.inj.sent_at[case.blocks[p].hash]
    assert lead == pytest.approx(case.live[2], abs=0.04)  # the target went out lead_s early
    assert I.short_lead(case, lead) is None
    assert not v.inj.pending()
    await v.close()


async def test_a_live_reject_target_is_withheld_after_a_drop(tmp_path: Path) -> None:
    case = _resolved(tmp_path, "far_future_header")
    p = case.target
    v = _LiveVictim(case)
    await v.start()
    got = await v.follow(p + 1)
    assert _hashes(case, got) == list(range(p + 1))
    await v.close()
    assert v.inj.drops == 1 and v.inj.withheld() and not v.inj.pending()
    again = _LiveVictim(case, v.inj)  # the victim reconnects
    await again.start()
    assert _hashes(case, await again.follow(p)) == list(range(p))
    again.send(I.CHAIN_SYNC, [0])
    assert await again.recv(I.CHAIN_SYNC) == [[1]]  # the target is not served again
    await again.quiet(I.CHAIN_SYNC, 0.2)
    await again.close()


def test_a_wait_case_needs_the_target_fetched_on_time(tmp_path: Path) -> None:
    case = I.resolve_live(
        _live_cf(tmp_path, _live_doc(0.0, 0.1)).cases["near_future_header"], 30.0
    )
    tip = case.expect_tip.hash.hex()
    assert I.decide(case, tip, {}, True, True, early=-0.4)[0] == "pass"
    assert I.decide(case, tip, {}, True, True, early=0.03)[0] == "pass"  # the tolerance
    assert I.decide(case, tip, {}, True, True, early=0.8) == (
        "fail",
        "fetched the target 0.80 s before its slot's onset",
    )
    assert I.outcome(case, tip, [], True, True, early=0.8)["early_fetch"] is True
    assert I.outcome(case, tip, [], True, True, early=-1.0)["early_fetch"] is False
    assert I.outcome(case, tip, [], True, True)["early_fetch"] is None


def _waited(early: bool, tip: str = "t") -> dict[str, Any]:
    r = _res("pass", "adopted", tip)
    r["expect"]["wait"] = True
    r["outcome"]["early_fetch"] = early
    return r


@pytest.mark.parametrize(
    ("v", "landed", "status"),
    [
        (_waited(True), set(), "expected-pending"),
        (_waited(True), {"M7.7.13"}, "fail"),
        (_waited(False), set(), "pass"),
        (_waited(False, "u"), set(), "fail"),
    ],
)
def test_a_wait_case_compares_the_fetch_time_too(v: Any, landed: set[str], status: str) -> None:
    got, reason = I.compare(_waited(False), v, True, False, "M7.7.13", landed)
    assert got == status and "haskell fetched the target on time" in reason


def test_a_live_run_without_its_lead_is_void(tmp_path: Path) -> None:
    """A victim that asks for the target after its release gets it with less
    than ``lead_s``: the far case would be on time, the near one could not be
    early, so the run did not test its case.
    """
    cf = _live_cf(tmp_path, _live_doc(0.0, 0.1))
    far = I.resolve_live(cf.cases["far_future_header"], 30.0)
    assert I.short_lead(far, 5.0) is None
    assert I.short_lead(far, 4.75) is None  # within LEAD_TOLERANCE_S
    assert "went out 1.50 s before its slot's onset, not 5 s" in I.short_lead(far, 1.5)
    assert "never went out" in I.short_lead(far, None)
    assert I.short_lead(cf.cases["far_future_header"], None) is None  # unresolved
    assert I.short_lead(_cf().cases["control"], None) is None  # not live


def test_live_tips_compare_by_their_role(tmp_path: Path) -> None:
    """Each victim's target is picked when its run starts: the two tips are
    different blocks, the same place in the replay.
    """
    cf = _live_cf(tmp_path, _live_doc(0.0, 0.1))
    far = I.resolve_live(cf.cases["far_future_header"], 30.0)
    p = far.target
    parent, target = far.blocks[p - 1].hash.hex(), far.blocks[p].hash.hex()
    assert I.tip_role(far, parent) == "parent" and I.tip_role(far, target) == "target"
    assert I.tip_role(far, far.blocks[0].hash.hex()) == "other"
    assert I.tip_role(far, None) is None
    assert "tip_role" not in I.outcome(_cf().cases["control"], None, [], True, True)

    def res(role: str, tip: str, dropped: bool) -> dict[str, Any]:
        r = _disc("pass", dropped, tip)
        r["outcome"]["tip_role"] = role
        return r

    h = res("parent", "aa", True)
    assert (
        I.compare(h, res("parent", "bb", True), True, False, "M7.7.13", {"M7.7.13"})[0] == "pass"
    )
    got = I.compare(h, res("target", "cc", False), True, False, "M7.7.13", {"M7.7.13"})
    assert got[0] == "fail"
    # Before M7.7.13 lands, vibe adopting the far target and keeping the peer
    # (the live run's answer) waits for it ...
    adopted = res("target", "cc", False)
    adopted["outcome"]["verdict"] = "adopted"
    got = I.compare(h, adopted, True, False, "M7.7.13")
    assert got[0] == "expected-pending"
    # ... but a rejection that kept another block is a tip disagreement.
    assert I.compare(h, res("target", "cc", False), True, False, "M7.7.13")[0] == "fail"
    w = _waited(False, "aa")
    w["outcome"]["tip_role"] = "target"
    v = _waited(False, "bb")
    v["outcome"]["tip_role"] = "target"
    assert I.compare(w, v, True, False, "M7.7.13", {"M7.7.13"})[0] == "pass"


# ---------------------------------------------------------------------------
# The KES-end case (M7.3.9d, VNODE-683): kes_period_past_max on a chain forged
# with short KES knobs
# ---------------------------------------------------------------------------

#: The frozen chain's last block is at slot 1956 and its opcerts start at KES
#: period 0: with 500 slots a period and 4 evolutions, period 4 starts at slot
#: 2000, the chain's ``chain_slots``, the shape of the live run's 20/4/80.
KES_SPKP, KES_EVO = 500, 4


def _kes_chain(
    tmp_path: Path, spkp: int = KES_SPKP, evo: int = KES_EVO, chain_slots: int = 2000
) -> Path:
    """The frozen chain as block_chain.py's ``--out`` with its KES knobs patched."""
    import shutil

    d = tmp_path / "chain"
    shutil.copytree(CHAIN_DIR / "immutable", d / "immutable")
    shutil.copytree(CHAIN_DIR / "env", d / "env")
    sg_path = d / "env" / "shelley-genesis.json"
    sg = json.loads(sg_path.read_text())
    sg.update(slotsPerKESPeriod=spkp, maxKESEvolutions=evo)
    sg_path.write_text(json.dumps(sg))
    (d / "chain.json").write_text(json.dumps({"chain_slots": chain_slots}))
    return d


def _chain_blocks() -> list[I.Block]:
    return [
        b
        for chunk in sorted((CHAIN_DIR / "immutable").glob("*.chunk"))
        for b in I.chunk_blocks(chunk.read_bytes())
    ]


def test_the_kes_end_case_copies_the_last_header_into_the_first_expired_period(
    tmp_path: Path,
) -> None:
    doc = I.live_case_file(_kes_chain(tmp_path))
    names = [c["name"] for c in doc["cases"]]
    assert names == ["far_future_header", "near_future_header", "kes_period_past_max"]
    row = doc["cases"][-1]
    blocks = _chain_blocks()
    last = blocks[-1]
    assert row["prefix"] == len(blocks) == len(doc["chain"])
    (rec,) = row["blocks"]
    crafted = I.Block.of_json(rec)  # the hash is the new header's
    assert crafted.slot == KES_SPKP * KES_EVO == 2000 and crafted.block_no == last.block_no + 1
    assert rec["valid"] is False
    new, old = I.cbor_decode(crafted.header)[0], I.cbor_decode(last.header)[0]
    assert new[0][:3] == [last.block_no + 1, 2000, last.hash]
    assert new[0][3:] == old[0][3:]  # issuer, VRF, body size and hash, opcert, version
    assert new[1] == old[1]  # the KES signature, stale on purpose
    # The disk envelope and the body are the last block's own.
    assert crafted.raw[: crafted.header_offset] == last.raw[: last.header_offset]
    body = crafted.raw[crafted.header_offset + crafted.header_size :]
    assert body == last.raw[last.header_offset + last.header_size :]
    assert row["expect"] == {
        "verdict": "reject",
        "stage": "header",
        "needles": ["KESAfterEndOCERT"],
    }
    assert "pending" not in row and "disconnect" not in row["expect"]
    assert "Praos.hs:637" in row["haskell"]
    assert "KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4" in row["haskell"]
    assert row["not_before"] == doc["live"]["system_start"] + 2000 * 0.1 + 1.0


def test_the_kes_end_case_loads_as_a_plain_reject_case(tmp_path: Path) -> None:
    out = tmp_path / "live.json"
    assert I.main(["live-cases", "--chain", str(_kes_chain(tmp_path)), "--out", str(out)]) == 0
    cf = I.CaseFile.load(out)
    case = cf.cases["kes_period_past_max"]
    n = len(case.blocks)
    assert case.live is None and case.phases == (tuple(range(n)),)
    assert case.first_invalid == n - 1 and case.tip_index == n - 2
    assert case.holds == frozenset({(0, n - 1)})  # held until its parent is fetched
    assert I._trigger(case) == case.blocks[-1].hash  # nothing is served on top of it
    assert case.not_before == json.loads(out.read_text())["cases"][-1]["not_before"]
    assert "KESAfterEndOCERT" in cf.rejection_needles()
    assert cf.cases["far_future_header"].not_before is None


@pytest.mark.parametrize(
    ("spkp", "evo", "chain_slots"),
    [
        (129600, 60, 2000),  # the default knobs: the KES end is days past the chain
        (KES_SPKP, KES_EVO, 1999),  # a chain forged short of its KES end
    ],
)
def test_a_chain_not_forged_to_its_kes_end_has_no_kes_end_case(
    tmp_path: Path, spkp: int, evo: int, chain_slots: int
) -> None:
    doc = I.live_case_file(_kes_chain(tmp_path, spkp, evo, chain_slots))
    assert [c["name"] for c in doc["cases"]] == ["far_future_header", "near_future_header"]


def test_the_frozen_chain_without_chain_slots_has_no_kes_end_case(tmp_path: Path) -> None:
    d = _kes_chain(tmp_path)
    (d / "chain.json").write_text("{}")
    assert len(I.live_case_file(d)["cases"]) == 2


def test_a_chain_forged_past_its_kes_end_is_refused(tmp_path: Path) -> None:
    # 400 slots a period: period 4 starts at slot 1600, before the last block.
    with pytest.raises(ValueError, match="forged past its KES end"):
        I.live_case_file(_kes_chain(tmp_path, 400, KES_EVO, 2000))


def test_not_before_needs_a_live_chain(tmp_path: Path) -> None:
    doc = json.loads(CASES.read_text())
    doc["cases"] = [dict(doc["cases"][0], not_before=1.0)]
    p = tmp_path / "cases.json"
    p.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="not_before needs the file's live chain"):
        I.CaseFile.load(p)


async def test_a_case_that_may_not_go_out_within_the_run_is_void(tmp_path: Path) -> None:
    import time

    out = tmp_path / "live.json"
    out.write_text(json.dumps(I.live_case_file(_kes_chain(tmp_path))))
    cf = I.CaseFile.load(out)
    cf.cases["kes_period_past_max"] = replace(
        cf.cases["kes_period_past_max"], not_before=time.time() + 10_000
    )
    rc = I.RunConfig(env_dir=tmp_path / "chain" / "env", timeout_s=150.0)
    r = await I.run_case(cf, "kes_period_past_max", tmp_path / "cases", rc)
    assert r["verdict"] == "void" and "past the run's 120 s" in r["reason"]


def test_the_live_step_passes_its_chain_args(tmp_path: Path) -> None:
    extra = {
        "INJECTOR_LIVE": "1",
        "INJECTOR_LIVE_SLOTS": "80",
        "INJECTOR_LIVE_CHAIN_ARGS": "--slots-per-kes-period 20 --max-kes-evolutions 4 "
        "--active-slots-coeff 0.5",
    }
    code, calls = _run_step(tmp_path, PINNED, extra)
    assert code == 0, calls
    forge = next(c for c in calls if "block_chain.py" in c)
    assert forge.endswith(
        "--out /live --no-snapshots --slots 80 --slots-per-kes-period 20 "
        "--max-kes-evolutions 4 --active-slots-coeff 0.5"
    )


def test_the_live_battery_runs_the_kes_end_case_in_its_own_step() -> None:
    """injector-live.toml (M7.3.9d): the KES step forges its chain with the
    knobs its env names and requires, and the battery's env carries them; in
    another env the step is void. No devnet node runs: none would forge past
    slot 80 and the battery would halt on the stall.
    """
    from vibe.tools.devnet.battery import env_mismatch, load_manifest

    plan = load_manifest((ROOT / "infra/devnet/batteries/injector-live.toml").read_text(), ROOT)
    live, kes = plan["steps"]
    assert live["requires"] == {} and "INJECTOR_CASES" not in live["env"]
    want = {"slots_per_kes_period": 20, "max_kes_evolutions": 4}
    assert kes["requires"] == want
    assert kes["env"]["INJECTOR_CASES"] == "kes_period_past_max"
    assert kes["env"]["INJECTOR_LIVE"] == "1" and kes["env"]["INJECTOR_LIVE_SLOTS"] == "80"
    knobs = "--slots-per-kes-period 20 --max-kes-evolutions 4"
    assert kes["env"]["INJECTOR_LIVE_CHAIN_ARGS"] == knobs + " --active-slots-coeff 0.5"
    assert " ".join(plan["init_args"]) == knobs
    assert kes["env"]["INJECTOR_AFTER_C2"] == "1" and "INJECTOR_LANDED" not in kes["env"]
    assert not {"haskell-node-1", "haskell-node-2", "vibe-node"} & set(plan["up"])
    assert (
        env_mismatch(kes["requires"], {}, {"slotsPerKESPeriod": 20, "maxKESEvolutions": 4}) is None
    )
    default = {"slotsPerKESPeriod": 129600, "maxKESEvolutions": 60}
    assert "slots_per_kes_period wants 20" in env_mismatch(kes["requires"], {}, default)


def _kes_res(victim_dropped: bool, vibe_needle: bool = True) -> tuple[dict, dict]:
    """Haskell's and vibe's results of kes_period_past_max, as run_case writes them."""

    def res(dropped: bool, needle: bool) -> dict[str, Any]:
        r = _drop(_res("pass", "rejected", "parent"), after=dropped)
        r["case"] = "kes_period_past_max"
        r["expect"].update(needles=["KESAfterEndOCERT"])
        r["observed"] = {"needles": {"KESAfterEndOCERT": 1} if needle else {}}
        return r

    return res(True, True), res(victim_dropped, vibe_needle)


@pytest.mark.parametrize(
    ("dropped", "needle", "landed", "status"),
    [
        # vibe's ChainDB refuses it with Haskell's constructor and keeps the
        # peer: pending M7.7.13, the chain-sync client's header validation ...
        (False, True, (), "expected-pending"),
        # ... a fail once M7.7.13 has landed ...
        (False, True, ("M7.7.13",), "fail"),
        # ... and a pass when vibe drops the peer too.
        (True, True, ("M7.7.13",), "pass"),
        # Another class (or none named) is not Haskell's answer.
        (True, False, ("M7.7.13",), "tip-only"),
    ],
)
def test_the_kes_end_case_is_judged_on_class_tip_and_connection(
    dropped: bool, needle: bool, landed: tuple[str, ...], status: str
) -> None:
    h, v = _kes_res(dropped, needle)
    got, reason = I.compare(h, v, True, False, "", set(landed))
    assert got == status, reason


KES_RUN = ROOT / "infra/devnet/results/m7.3.9d-injector/kes-after-end"


@pytest.mark.parametrize(
    ("landed", "code", "status"),
    [((), 0, "expected-pending"), (("M7.7.13",), 1, "fail")],
)
def test_the_recorded_kes_end_run_rejudged(
    tmp_path: Path, landed: tuple[str, ...], code: int, status: str
) -> None:
    """The 2026-12-31 live run (M7.3.9d): Haskell 11.2.4 refused the header in
    its ChainSync client with ``KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4``
    and dropped the peer, the block unfetched; vibe (the C2 train, before
    M7.7.13) refused it in ChainDB with the same constructor and fields after
    the fetch and kept the peer. Same tip. Pending M7.7.13 on the connection
    alone; with M7.7.13 named as landed, the same records fail.
    """
    for p in sorted((KES_RUN / "cases").glob("*/*.json")):
        d = tmp_path / p.parent.name / "cases" / p.stem
        d.mkdir(parents=True)
        (d / "result.json").write_bytes(p.read_bytes())
    got, doc = I.judge(tmp_path, ["kes_period_past_max"], ["haskell", "vibe"], False, list(landed))
    assert got == code
    row = doc["detail"]["kes_period_past_max"]
    assert row["status"] == status
    h, v = row["haskell"], row["vibe"]
    assert h["verdict"] == "pass" and h["outcome"]["disconnected"] is True
    assert h["observed"]["invalid_block_fetched"] is False
    assert v["outcome"]["disconnected"] is False and v["observed"]["invalid_block_fetched"]
    assert h["outcome"]["tip"] == v["outcome"]["tip"] == row["expect"]["tip"]
    assert (
        "KESAfterEndOCERT(current_period=4, ocert_start_period=0, max_kes_evolutions=4)"
        in (v["outcome"]["reason"])
    )
    if not landed:
        assert doc == json.loads((KES_RUN / "summary.json").read_text())
    log = (KES_RUN / "haskell-kes-after-end.log").read_text()
    assert "KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4" in log


KES_RUN_G = ROOT / "infra/devnet/results/m7.3.9g-injector"


def test_the_m739g_kes_end_record_rejudged(tmp_path: Path) -> None:
    """M7.3.9g's re-run on main 8e25059442b7, with M7.7.13 (#360) landed: both
    victims refuse the slot-80 header in their ChainSync client, before the
    fetch, with ``KESAfterEndOCERT`` period 4, start 0, 4 evolutions, drop the
    peer and keep the parent. Under ``--landed M7.7.13 --after-c2`` it is a
    pass, and the current judge reproduces the run's own summary.
    """
    run = KES_RUN_G / "kes-after-end"
    for p in sorted((run / "cases").glob("*/*.json")):
        d = tmp_path / p.parent.name / "cases" / p.stem
        d.mkdir(parents=True)
        (d / "result.json").write_bytes(p.read_bytes())
    got, doc = I.judge(tmp_path, ["kes_period_past_max"], ["haskell", "vibe"], False, ["M7.7.13"])
    assert got == 0
    row = doc["detail"]["kes_period_past_max"]
    assert row["status"] == "pass"
    h, v = row["haskell"], row["vibe"]
    for side in (h, v):
        assert side["outcome"]["disconnected"] is True
        assert side["observed"]["invalid_block_fetched"] is False
    assert h["outcome"]["tip"] == v["outcome"]["tip"] == row["expect"]["tip"]
    assert (
        "KESAfterEndOCERT(current_period=4, ocert_start_period=0, max_kes_evolutions=4)"
        in v["outcome"]["reason"]
    )
    assert doc == json.loads((run / "summary.json").read_text())
    log = (run / "haskell-kes-after-end.log").read_text()
    assert "KESAfterEndOCERT (KESPeriod 4) (KESPeriod 0) 4" in log
    assert "ChainSync.Client.Exception" in (run / "vibe-kes-after-end.log").read_text()
    runs = json.loads((KES_RUN_G / "runs.json").read_text())
    assert [r["counts"]["pass"] for r in runs] == [2, 1]
