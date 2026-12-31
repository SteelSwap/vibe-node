"""Scheduled injector peers (M7.0.16b, VNODE-802): scenarios, the Handlers port, the judge.

Every test is offline: the chains are synthetic ChainDB directories in the
shape ``infra/devnet/scripts/block_chain.py`` writes, the victims are
in-memory stand-ins speaking the mux framing, and the run clock is moved by
hand (:class:`vibe.tools.devnet.scenario.ManualClock`).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import struct
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.devnet import injector as I
from vibe.tools.devnet import scenario as S

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
ENV = ROOT / "tests/conformance/vectors/block/devnet-resign-chain/env"
SCENARIOS = ROOT / "infra/devnet/scenarios/m7.0.16b"
SYSTEM_START = "2020-01-01T00:00:00Z"
#: A wall clock long after every synthetic slot (2033).
LATE = 2.0e9


# ---------------------------------------------------------------------------
# Synthetic chains
# ---------------------------------------------------------------------------


def _block(block_no: int, slot: int, prev: bytes | None, label: bytes) -> tuple[bytes, bytes]:
    """A disk block ``[6, [header, [], [], {}, []]]`` whose header body starts
    ``[block_no, slot, prev, ...]``, and its hash.
    """
    header = I.cbor_encode([[block_no, slot, prev, label], b"sig"])
    raw = bytes([0x82, 0x06, 0x85]) + header + I.cbor_encode([]) * 2 + I.cbor_encode({})
    raw += I.cbor_encode([])
    return raw, hashlib.blake2b(header, digest_size=32).digest()


def _chain(
    d: Path,
    spec: list[tuple[int, int, bytes]],
    parent_raw: list[bytes],
    volatile: int,
    system_start: str = SYSTEM_START,
) -> list[bytes]:
    """Write ``d/{immutable,volatile,env}``: the blocks of ``parent_raw`` then ``spec``
    (``(block_no, slot, label)``), the last ``volatile`` of them in ``volatile/``.
    """
    raws = list(parent_raw)
    prev = None
    if raws:
        prev = I.chunk_blocks(raws[-1])[0].hash
    for n, slot, label in spec:
        raw, h = _block(n, slot, prev, label)
        raws.append(raw)
        prev = h
    (d / "immutable").mkdir(parents=True)
    (d / "volatile").mkdir()
    imm, vol = raws[: len(raws) - volatile], raws[len(raws) - volatile :]
    half = len(imm) // 2
    (d / "immutable" / "00000.chunk").write_bytes(b"".join(imm[:half]))
    (d / "immutable" / "00001.chunk").write_bytes(b"".join(imm[half:]))
    # Out of order on disk, as a VolatileDB may hold them.
    (d / "volatile" / "blocks-0.dat").write_bytes(b"".join(reversed(vol)))
    (d / "env").mkdir()
    (d / "env" / "shelley-genesis.json").write_text(
        json.dumps(
            {"systemStart": system_start, "slotLength": 0.1, "securityParam": 5,
             "activeSlotsCoeff": 0.05, "networkMagic": 42}
        )
    )  # fmt: skip
    return raws


def make_chains(root: Path, fork_point: Any = "auto", system_start: str = SYSTEM_START) -> Path:
    """``honest``: 30 blocks at slots 1, 11, ..., 291. ``branch``: honest's first
    10, then 10 of its own at slots 105, 115, ..., 195. ``sparse``: honest's
    first 10, then 3 blocks at slots 120, 300, 500.
    """
    ss = system_start
    honest = _chain(root / "honest", [(i, 10 * i + 1, b"h") for i in range(30)], [], 3, ss)
    _chain(root / "branch", [(i, 10 * i + 5, b"b") for i in range(10, 20)], honest[:10], 4, ss)
    _chain(
        root / "sparse", [(10, 120, b"s"), (11, 300, b"s"), (12, 500, b"s")], honest[:10], 2, ss
    )
    fp = I.chunk_blocks(honest[9])[0]
    point = {"slot": fp.slot, "block_no": fp.block_no, "hash": fp.hash.hex()}
    if fork_point != "auto":
        point = fork_point
    doc = {
        "chains": [
            {"name": "honest", "parent": None, "blocks": 30},
            {"name": "branch", "parent": "honest",
             "fork": {"requested_slot": 100, "point": point, "shared_blocks": 10}},
            {"name": "sparse", "parent": "honest"},
        ],
        "system_start": {"shelley_system_start": SYSTEM_START},
    }  # fmt: skip
    (root / "chains.json").write_text(json.dumps(doc))
    return root


@pytest.fixture
def chains(tmp_path: Path) -> S.Chains:
    return S.Chains.load(make_chains(tmp_path / "chains"))


def test_chains_read_immutable_then_volatile_along_the_selected_chain(chains: S.Chains) -> None:
    h = chains.chain("honest")
    assert [b.block_no for b in h.blocks] == list(range(30))
    assert [b.slot for b in h.blocks][-3:] == [271, 281, 291]  # the volatile ones
    assert h.parent is None and h.fork_pos is None
    br = chains.chain("branch")
    assert len(br.blocks) == 20 and br.fork_pos == 9 and br.parent == "honest"
    assert chains.chain("sparse").fork_pos == 9  # no recorded point: computed
    assert chains.stability_window == 300  # 3k/f = 3 * 5 / 0.05
    assert chains.network_magic == 42 and chains.slot_length == 0.1


def test_a_recorded_fork_point_must_be_the_last_shared_block(tmp_path: Path) -> None:
    make_chains(tmp_path / "a", fork_point={"slot": 1, "block_no": 0, "hash": "00" * 32})
    with pytest.raises(ValueError, match="fork point"):
        S.Chains.load(tmp_path / "a")
    make_chains(tmp_path / "b", fork_point=None)  # Origin: but they share 10 blocks
    with pytest.raises(ValueError, match="fork point"):
        S.Chains.load(tmp_path / "b")


def test_two_longest_volatile_paths_are_refused(tmp_path: Path) -> None:
    d = tmp_path / "c"
    raws = _chain(d / "honest", [(i, i + 1, b"h") for i in range(4)], [], 1)
    extra, _ = _block(3, 9, I.chunk_blocks(raws[2])[0].hash, b"x")
    vol = d / "honest" / "volatile" / "blocks-1.dat"
    vol.write_bytes(extra)
    with pytest.raises(ValueError, match="two VolatileDB chains"):
        S.chain_db_blocks(d / "honest")


def test_points_name_blocks_of_any_chain(chains: S.Chains) -> None:
    h, br = chains.chain("honest"), chains.chain("branch")
    assert chains.ref("honest", "tip") is h.blocks[-1]
    assert chains.ref("honest", "tip-2") is h.blocks[-3]
    assert chains.ref("honest", 4) is h.blocks[4]
    assert chains.ref("honest", "4") is h.blocks[4]
    assert chains.ref("honest", "origin") is None and chains.ref("honest", "never") is None
    assert chains.ref("branch", "fork:0").hash == h.blocks[9].hash
    assert chains.ref("branch", "fork:1") is br.blocks[10]
    assert chains.ref("honest", "branch:fork:3") is br.blocks[12]
    with pytest.raises(ValueError, match="no parent"):
        chains.ref("honest", "fork:0")
    with pytest.raises(ValueError, match="has 20 blocks"):
        chains.ref("branch", "fork:11")
    with pytest.raises(ValueError, match="no chain"):
        chains.ref("honest", "nowhere:tip")


def test_the_tree(chains: S.Chains) -> None:
    h, br = chains.chain("honest").blocks, chains.chain("branch").blocks
    assert chains.is_ancestor(None, h[3]) and not chains.is_ancestor(h[3], None)
    assert chains.is_ancestor(h[9], br[15]) and not chains.is_ancestor(h[10], br[15])
    assert chains.common(h[20], br[15]).hash == h[9].hash
    assert chains.common(h[5], br[15]) is h[5]
    assert [b.block_no for b in chains.after(h[9], br[12])] == [10, 11, 12]
    ok, b = chains.find_point(br[11].point)
    assert ok and b is br[11]
    assert chains.find_point([]) == (True, None)
    assert chains.find_point([999, br[11].hash]) == (False, None)


def test_a_point_is_clamped_to_the_newest_block_whose_slot_has_begun(chains: S.Chains) -> None:
    h = chains.chain("honest").blocks
    wall = chains.system_start + 5.0  # slot 50
    assert chains.clamp(h[29], wall) is h[4]  # slot 41
    assert chains.next_onset(h[29], wall) == pytest.approx(chains.onset(h[5]))
    assert chains.clamp(h[2], wall) is h[2]
    assert chains.next_onset(h[2], wall) is None
    assert chains.clamp(h[29], chains.system_start) is None


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


def _doc(**kw: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "name": "t",
        "module": "M7.0.16b",
        "min_end_s": 30,
        "judge_by_s": 20,
        # The staller's settings: CSJ's default jump (4320 slots) is past
        # these chains' 300-slot forecast range.
        "victim": {"genesis": {"EnableLoP": False, "EnableCSJ": False}},
        "peer": [
            {"name": "honest", "chain": "honest", "role": "honest",
             "schedule": [{"t": 0, "tip": "tip", "header": 5, "block": 5},
                          {"ramp": {"t0": 0, "t1": 25, "from": 5, "to": "tip"}}]},
            {"name": "staller", "chain": "branch", "role": "adversary",
             "schedule": [{"t": 0, "tip": "tip", "header": "fork:0", "block": "fork:0"}],
             "expect": {"disconnect": True, "reasons": ["ExceededTimeLimit"], "by_s": 20}},
        ],
    }  # fmt: skip
    doc.update(kw)
    return doc


def test_a_timeline_accumulates_points_and_ramps(chains: S.Chains) -> None:
    sc = S.Scenario.of_doc(_doc())
    tls = sc.resolve(chains)
    h = tls["honest"]
    assert h[0][0] == 0 and h[0][1].names() == {"tip": 29, "header": 5, "block": 5}
    assert [round(t, 3) for t, _ in h[1:3]] == [round(25 / 24, 3), round(50 / 24, 3)]
    assert h[-1][1].names() == {"tip": 29, "header": 29, "block": 29}
    br = chains.chain("branch").blocks
    assert tls["staller"] == [(0.0, S.NodeState(br[-1], br[9], br[9]))]


def test_ramp_every_and_the_order_check(chains: S.Chains) -> None:
    doc = _doc()
    doc["peer"][0]["schedule"] = [
        {"t": 0, "tip": "tip"},
        {
            "ramp": {
                "t0": 0,
                "every": 0.5,
                "from": "origin",
                "to": 3,
                "fields": ["header", "block"],
            }
        },
    ]
    doc["judge_by_s"] = 0
    doc["min_end_s"] = 1.5
    tl = S.Scenario.of_doc(doc).resolve(chains)["honest"]
    assert [(t, st.names()["header"]) for t, st in tl] == [
        (0, None),
        (0.5, 0),
        (1.0, 1),
        (1.5, 2),
        (2.0, 3),
    ]
    doc["peer"][0]["schedule"].append({"t": 0.2, "block": "tip"})
    with pytest.raises(ValueError, match="tip #29 >= header origin >= block #29"):
        S.Scenario.of_doc(doc).resolve(chains)


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d["peer"].pop(0), "needs an honest peer"),
        (lambda d: d["peer"][1].update(role="evil"), "role 'evil'"),
        (lambda d: d["peer"][1].update(name="honest"), "names repeat"),
        (lambda d: d.update(victim={"genesis": {"EnableLoe": False}}), "LowLevelGenesisOptions"),
        (lambda d: d["peer"][1]["expect"].update(reasons=["Timeout"]), "reason 'Timeout'"),
        (lambda d: d["peer"][0].update(expect={"disconnect": True}), "cannot be expected"),
        (lambda d: d.update(expect={"csj": {"dynamo": True}}, victim={}), "at least 3 peers"),
        (lambda d: d.update(victim={"genesis": {"EnableCSJ": False}}, expect={"csj": {"jumps": True}}),
         "EnableCSJ = false"),
        (lambda d: d.update(judge_by_s=40), "judge_by_s <= min_end_s"),
        (lambda d: d["peer"][0].update(schedule=[]), "empty schedule"),
        (lambda d: d["peer"][0]["schedule"].append({"t": 3}), "sets tip, header or block"),
        (lambda d: [p.update(start_s=1) for p in d["peer"]], "starts at 0"),
    ],
)  # fmt: skip
def test_a_scenario_is_refused(mutate: Any, match: str) -> None:
    doc = _doc()
    mutate(doc)
    with pytest.raises(ValueError, match=match):
        S.Scenario.of_doc(doc)


def test_tip_header_block_order_is_checked(chains: S.Chains) -> None:
    doc = _doc()
    doc["peer"][1]["schedule"] = [{"t": 0, "tip": "fork:0", "header": "fork:2"}]
    with pytest.raises(ValueError, match="SinglePeer.hs"):
        S.Scenario.of_doc(doc).resolve(chains)


def test_an_honest_peer_may_not_stay_silent_near_the_can_await_limit(chains: S.Chains) -> None:
    doc = _doc()
    doc["peer"][0]["schedule"] = [
        {"t": 0, "tip": "tip", "header": 5, "block": 5},
        {"t": 8.5, "header": 6, "block": 6},
        {"ramp": {"t0": 8.5, "t1": 25, "from": 6, "to": "tip"}},
    ]
    with pytest.raises(ValueError, match="from 0 s to 8.5 s while behind its tip"):
        S.Scenario.of_doc(doc).resolve(chains)
    doc["peer"][0]["schedule"] = [  # offline until 9 s: the StIntersect wait
        {"t": 9, "tip": "tip", "header": 5, "block": 5},
        {"ramp": {"t0": 9, "t1": 25, "from": 5, "to": "tip"}},
    ]
    with pytest.raises(ValueError, match="offline until 9 s"):
        S.Scenario.of_doc(doc).resolve(chains)


def test_an_honest_peer_may_not_idle_before_the_adversaries_are_judged(chains: S.Chains) -> None:
    doc = _doc()
    doc["peer"][0]["schedule"][1]["ramp"]["t1"] = 10
    with pytest.raises(ValueError, match="GSM.hs"):
        S.Scenario.of_doc(doc).resolve(chains)


def test_csj_jump_size_is_inside_the_forecast_window(chains: S.Chains) -> None:
    doc = _doc(victim={"genesis": {"CSJJumpSize": 301}}, judge_by_s=0)
    with pytest.raises(ValueError, match="3k/f = 300"):
        S.Scenario.of_doc(doc).resolve(chains)
    S.Scenario.of_doc(_doc(victim={"genesis": {"CSJJumpSize": 300}})).resolve(chains)
    # S3: CSJ on at its default jump, 4320 slots (Genesis.hs:177-182), is checked too.
    with pytest.raises(ValueError, match=r"CSJJumpSize 4320 \(the default\) is past"):
        S.Scenario.of_doc(_doc(victim={"genesis": {}})).resolve(chains)
    S.Scenario.of_doc(_doc(victim={"genesis": {"EnableCSJ": False}})).resolve(chains)


def test_scenarios_load_from_toml_and_json(tmp_path: Path) -> None:
    j = tmp_path / "s.json"
    j.write_text(json.dumps(_doc()))
    t = tmp_path / "s.toml"
    t.write_text(
        'name = "t"\nmin_end_s = 30\n[[peer]]\nname = "h"\nchain = "honest"\nrole = "honest"\n'
        'schedule = [{t = 0, tip = "tip", header = "tip", block = "tip"}]\n'
    )
    assert S.Scenario.load(j).peers[1].expect.reasons == ("ExceededTimeLimit",)
    assert S.Scenario.load(t).peers[0].schedule[0].points[0] == ("tip", "tip")


def test_preflight_checks_tip_age_and_the_gdd_premise(chains: S.Chains) -> None:
    sc = S.Scenario.of_doc(_doc(requires={"tip_age_s": {"staller": 1000}}))
    tls = sc.resolve(chains)
    tip_onset = chains.onset(chains.chain("branch").blocks[-1])
    assert S.preflight(sc, chains, tls, tip_onset + 999)[0] is not None
    assert S.preflight(sc, chains, tls, tip_onset + 1001)[0] is None
    doc = _doc(requires={"gdd": {"dense": "honest", "sparse": "staller"}})
    doc["peer"][1]["chain"] = "sparse"
    sc = S.Scenario.of_doc(doc)
    fresh = chains.system_start + 60  # every synthetic slot has begun
    void, notes = S.preflight(sc, chains, sc.resolve(chains), fresh)
    # Past slot 91: honest has 20 blocks before slot 392, sparse 2 and one after.
    assert void is None, notes
    assert any("honest 20 blocks, sparse 2" in n for n in notes), notes
    doc["requires"]["gdd"] = {"dense": "staller", "sparse": "honest"}
    sc = S.Scenario.of_doc(doc)
    assert S.preflight(sc, chains, sc.resolve(chains), fresh)[0] is not None


def test_preflight_voids_stale_chains(chains: S.Chains) -> None:
    """J5: a tip a peer may idle at, older than the historicity cutoff by the
    run's end, could drop an honest peer over HistoricityError (Genesis.hs:148-151).
    """
    sc = S.Scenario.of_doc(_doc())
    tls = sc.resolve(chains)
    tip = chains.chain("honest").blocks[-1]  # the honest peer's final tip
    edge = chains.onset(tip) + S.HISTORICITY_CUTOFF_S - sc.min_end_s
    void, notes = S.preflight(sc, chains, tls, edge - 1)
    assert void is None and any("oldest idle tip: honest #29" in n for n in notes), notes
    void, _ = S.preflight(sc, chains, tls, edge)
    assert void is not None and "historicity cutoff" in void and "honest" in void
    # A scenario that needs an old tip is not checked for it.
    sc = S.Scenario.of_doc(_doc(requires={"tip_age_s": {"staller": 10}}))
    assert S.preflight(sc, chains, sc.resolve(chains), LATE)[0] is None


def test_preflight_forecast_from_origin(chains: S.Chains) -> None:
    """S1: a header at or past slot 3k/f waits for the selection (SupportsProtocol.hs:126-127)."""
    doc = _doc(requires={"forecast_from_origin": ["staller"]})
    sc = S.Scenario.of_doc(doc)  # the staller serves to fork:0, slot 91
    void, notes = S.preflight(sc, chains, sc.resolve(chains), chains.system_start + 60)
    assert void is None and any("below slot 3k/f = 300" in n for n in notes)
    doc["peer"][1].update(chain="sparse", schedule=[{"t": 0, "tip": "tip", "header": "tip"}])
    sc = S.Scenario.of_doc(doc)
    void, _ = S.preflight(sc, chains, sc.resolve(chains), chains.system_start + 60)
    assert void is not None and "slot 500" in void
    with pytest.raises(ValueError, match="no peer 'nobody'"):
        S.Scenario.of_doc(_doc(requires={"forecast_from_origin": ["nobody"]}))


# ---------------------------------------------------------------------------
# The Handlers port
# ---------------------------------------------------------------------------


def test_request_next_follows_handlers(chains: S.Chains) -> None:
    h, br = chains.chain("honest").blocks, chains.chain("branch").blocks
    st = S.NodeState
    rn = S.request_next
    # Served up to the header point, at the tip: MsgAwaitReply (Handlers.hs:134-136).
    assert rn(chains, h[5], st(h[5], h[5], h[5])) == ("await", None)
    # Header point below the tip point: nothing (137-139).
    assert rn(chains, h[5], st(h[29], h[5], h[5])) == ("wait", None)
    # The next header (142-145).
    assert rn(chains, h[5], st(h[29], h[8], h[5])) == ("forward", h[6])
    assert rn(chains, None, st(h[29], h[8], h[5])) == ("forward", h[0])
    # The header point behind the intersection: nothing (148-159).
    assert rn(chains, h[8], st(h[29], h[5], h[5])) == ("wait", None)
    # The header point on another branch: back to where they meet (162-165).
    kind, b = rn(chains, h[12], st(br[-1], br[11], br[11]))
    assert kind == "backward" and b.hash == h[9].hash
    assert rn(chains, h[9], st(br[-1], br[11], br[11])) == ("forward", br[10])


def test_servable_follows_handler_send_blocks(chains: S.Chains) -> None:
    h, br = chains.chain("honest").blocks, chains.chain("branch").blocks
    st = S.NodeState
    assert S.servable(chains, h[4], st(h[29], h[8], h[5]))
    assert not S.servable(chains, h[6], st(h[29], h[8], h[5]))
    # The block point moved to another branch with the header point
    # (compensateForScheduleRollback, Handlers.hs:341-344).
    assert S.servable(chains, h[12], st(br[-1], br[15], br[12]))
    assert not S.servable(chains, br[14], st(br[-1], br[15], br[12]))


# ---------------------------------------------------------------------------
# Stand-in victims
# ---------------------------------------------------------------------------


class _Writer:
    """An asyncio ``StreamWriter`` stand-in that parses what a peer sends."""

    def __init__(self) -> None:
        self.bufs: dict[int, bytearray] = {}
        self.msgs: dict[int, list[Any]] = {}
        self.closed = False

    def write(self, data: bytes) -> None:
        off = 0
        while off < len(data):
            _ts, num, n = struct.unpack(">IHH", data[off : off + 8])
            assert num & 0x8000, "a responder's SDU"
            buf = self.bufs.setdefault(num & 0x7FFF, bytearray())
            buf += data[off + 8 : off + 8 + n]
            while buf:
                try:
                    msg, end = I.cbor_decode(bytes(buf))
                except I.Incomplete:
                    break
                del buf[:end]
                self.msgs.setdefault(num & 0x7FFF, []).append(msg)
            off += 8 + n

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    def get_extra_info(self, _name: str) -> Any:
        return ("victim", 0)


class _Victim:
    """A victim's side of one connection to a :class:`ScheduledPeer`."""

    def __init__(self, peer: S.ScheduledPeer) -> None:
        self.reader = asyncio.StreamReader()
        self.writer = _Writer()
        self.task = asyncio.get_running_loop().create_task(peer.handle(self.reader, self.writer))

    def send(self, proto: int, msg: Any) -> None:
        payload = I.cbor_encode(msg)
        self.reader.feed_data(struct.pack(">IHH", 0, proto, len(payload)) + payload)

    async def recv(self, proto: int, n: int = 1) -> list[Any]:
        got = self.writer.msgs.setdefault(proto, [])
        for _ in range(400):
            if len(got) >= n:
                break
            await asyncio.sleep(0.005)
        assert len(got) >= n, f"waiting for {n} messages on {proto}: {got}"
        out, got[:] = got[:n], got[n:]
        return out

    async def quiet(self, proto: int) -> None:
        await asyncio.sleep(0.05)
        assert not self.writer.msgs.get(proto), self.writer.msgs.get(proto)

    async def handshake(self) -> Any:
        self.send(I.HANDSHAKE, [0, {14: [42, False, 1, False]}])
        return (await self.recv(I.HANDSHAKE))[0]

    async def next(self) -> Any:
        self.send(I.CHAIN_SYNC, [0])
        return (await self.recv(I.CHAIN_SYNC))[0]

    async def close(self) -> None:
        self.reader.feed_eof()
        await asyncio.wait_for(self.task, 2)


def _peer(
    chains: S.Chains, schedule: list[dict[str, Any]], clock: S.ManualClock,
    chain: str = "honest", reconnect: bool = True, gate: bool = True,
) -> S.ScheduledPeer:  # fmt: skip
    doc = _doc()
    doc["peer"][0].update(schedule=schedule, chain=chain, reconnect=reconnect)
    doc["judge_by_s"] = 0
    sc = S.Scenario.of_doc(doc)
    spec = sc.peers[0]
    return S.ScheduledPeer(
        spec, S.timeline(spec, chains), chains, clock, I.Events(None), 42, gate_onsets=gate
    )


def _hdr(msg: Any) -> bytes:
    """The hash of a ``MsgRollForward``'s header (``[2, [era, tag24(header)], tip]``)."""
    assert msg[0] == 2 and msg[1][0] == I.CONWAY_ERA_INDEX, msg
    return hashlib.blake2b(msg[1][1].value, digest_size=32).digest()


async def test_offline_then_silent_then_await_reply_then_forward(chains: S.Chains) -> None:
    h = chains.chain("honest").blocks
    clock = S.ManualClock(wall=LATE)
    peer = _peer(chains, [{"t": 1, "tip": "tip", "header": 2, "block": 2},
                          {"t": 3, "tip": 3, "header": 3}, {"t": 5, "tip": 4}], clock)  # fmt: skip
    v = _Victim(peer)
    hs = await v.handshake()
    assert hs[0] == 1 and clock.now() == 0  # the first handshake starts the clock
    v.send(I.CHAIN_SYNC, [4, [h[1].point]])
    await v.quiet(I.CHAIN_SYNC)  # offline before its first entry
    clock.advance(1)
    (found,) = await v.recv(I.CHAIN_SYNC)
    assert found[0] == 5 and found[1] == h[1].point and found[2] == [h[29].point, 29]
    roll = await v.next()  # the follower's rollback to the intersection
    assert roll[0] == 3 and roll[1] == h[1].point
    assert _hdr(await v.next()) == h[2].hash
    v.send(I.CHAIN_SYNC, [0])
    await v.quiet(I.CHAIN_SYNC)  # header point below the tip point: silence
    assert peer.counts["silent"] == 1
    clock.advance(2)  # t = 3: tip = header = #3
    msg = (await v.recv(I.CHAIN_SYNC))[0]
    assert _hdr(msg) == h[3].hash and msg[2] == [h[3].point, 3]
    v.send(I.CHAIN_SYNC, [0])
    assert (await v.recv(I.CHAIN_SYNC))[0] == [1]  # caught up: MsgAwaitReply
    clock.advance(1)
    await v.quiet(I.CHAIN_SYNC)  # never a second MsgAwaitReply
    clock.advance(1)  # t = 5: the tip moves on, the header point does not
    await v.quiet(I.CHAIN_SYNC)
    assert peer.counts["await"] == 1
    await v.close()
    assert peer.disconnects and peer.disconnects[0]["reason"] == "IncompleteReadError"


async def test_a_branch_switch_rolls_back_to_where_the_chains_meet(chains: S.Chains) -> None:
    h, br = chains.chain("honest").blocks, chains.chain("branch").blocks
    clock = S.ManualClock(wall=LATE)
    peer = _peer(chains, [{"t": 0, "tip": "tip", "header": 11, "block": 11},
                          {"t": 1, "tip": "branch:tip", "header": "branch:fork:2"}], clock)  # fmt: skip
    v = _Victim(peer)
    await v.handshake()
    v.send(I.CHAIN_SYNC, [4, [h[10].point]])
    assert (await v.recv(I.CHAIN_SYNC))[0][0] == 5
    assert (await v.next())[0] == 3
    assert _hdr(await v.next()) == h[11].hash
    clock.advance(1)
    back = await v.next()
    assert back[0] == 3 and back[1] == h[9].point and back[2] == [br[-1].point, 19]
    assert _hdr(await v.next()) == br[10].hash
    assert _hdr(await v.next()) == br[11].hash
    v.send(I.CHAIN_SYNC, [0])
    await v.quiet(I.CHAIN_SYNC)  # header point fork:2, tip point further: silence
    await v.close()


async def test_find_intersect_is_on_the_chain_up_to_the_tip_point(chains: S.Chains) -> None:
    h = chains.chain("honest").blocks
    clock = S.ManualClock(wall=LATE)
    peer = _peer(chains, [{"t": 0, "tip": 5, "header": 5, "block": 5}], clock)
    v = _Victim(peer)
    await v.handshake()
    v.send(I.CHAIN_SYNC, [4, [h[8].point, [7, b"\x00" * 32], h[4].point]])
    found = (await v.recv(I.CHAIN_SYNC))[0]
    assert found[:2] == [5, h[4].point]
    v.send(I.CHAIN_SYNC, [4, [h[8].point]])
    assert (await v.recv(I.CHAIN_SYNC))[0] == [6, [h[5].point, 5]]
    await v.close()


async def test_block_fetch_waits_for_the_block_point(chains: S.Chains) -> None:
    h = chains.chain("honest").blocks
    clock = S.ManualClock(wall=LATE)
    peer = _peer(chains, [{"t": 0, "tip": "tip", "header": 6, "block": 3},
                          {"t": 2, "block": 6}], clock)  # fmt: skip
    v = _Victim(peer)
    await v.handshake()
    v.send(I.BLOCK_FETCH, [0, h[2].point, h[5].point])
    start, b2, b3 = await v.recv(I.BLOCK_FETCH, 3)
    assert start == [2] and b2[0] == 4 and b2[1].value == h[2].raw and b3[1].value == h[3].raw
    await v.quiet(I.BLOCK_FETCH)  # #4 is past the block point
    clock.advance(2)
    b4, b5, done = await v.recv(I.BLOCK_FETCH, 3)
    assert b4[1].value == h[4].raw and b5[1].value == h[5].raw and done == [5]
    v.send(I.BLOCK_FETCH, [0, h[5].point, [3, b"\x01" * 32]])
    assert (await v.recv(I.BLOCK_FETCH))[0] == [3]  # MsgNoBlocks: no chain holds it
    v.send(I.BLOCK_FETCH, [0, h[5].point, h[2].point])
    assert (await v.recv(I.BLOCK_FETCH))[0] == [3]
    assert len(peer.fetched) == 4
    await v.close()


async def test_points_wait_for_their_slots_onset(chains: S.Chains) -> None:
    h = chains.chain("honest").blocks
    clock = S.ManualClock(wall=chains.system_start + 2.5)  # slot 25: #2 (slot 21) is out
    peer = _peer(chains, [{"t": 0, "tip": "tip", "header": "tip", "block": "tip"}], clock)
    v = _Victim(peer)
    await v.handshake()
    v.send(I.CHAIN_SYNC, [4, [h[1].point]])
    assert (await v.recv(I.CHAIN_SYNC))[0][2] == [h[2].point, 2]  # the tip, as of now
    await v.next()
    assert _hdr(await v.next()) == h[2].hash
    assert (await v.next()) == [1]  # caught up with the wall clock
    clock.advance(0.7)  # slot 32: #3 (slot 31) begins
    msg = (await v.recv(I.CHAIN_SYNC))[0]
    assert _hdr(msg) == h[3].hash
    await v.close()


async def test_ports_are_independent_and_count_their_own(chains: S.Chains) -> None:
    h, br = chains.chain("honest").blocks, chains.chain("branch").blocks
    clock = S.ManualClock(wall=LATE)
    a = _peer(chains, [{"t": 0, "tip": "tip", "header": "tip", "block": "tip"}], clock)
    b = _peer(chains, [{"t": 0, "tip": "tip", "header": "fork:0", "block": "fork:0"}],
              clock, chain="branch", reconnect=False)  # fmt: skip
    va, vb = _Victim(a), _Victim(b)
    await va.handshake()
    await vb.handshake()
    for v in (va, vb):
        v.send(I.CHAIN_SYNC, [4, [h[8].point]])
    assert (await va.recv(I.CHAIN_SYNC))[0][2] == [h[29].point, 29]
    assert (await vb.recv(I.CHAIN_SYNC))[0][2] == [br[19].point, 19]
    for v in (va, vb):
        assert (await v.next())[0] == 3
        assert _hdr(await v.next()) == h[9].hash
    assert a.sent_headers == {h[9].hash} and b.sent_headers == {h[9].hash}
    vb.send(I.CHAIN_SYNC, [0])
    await vb.quiet(I.CHAIN_SYNC)  # the staller: fork:0 served, its tip never
    assert b.counts["silent"] == 1 and a.counts["silent"] == 0
    await vb.close()
    assert len(b.disconnects) == 1 and not a.disconnects
    again = _Victim(b)  # reconnect = false: closed at once
    await asyncio.wait_for(again.task, 2)
    assert again.writer.closed and b.refused == 1 and b.connections == 1
    await va.close()


async def test_a_close_while_the_run_stops_the_victim_is_not_a_drop(chains: S.Chains) -> None:
    clock = S.ManualClock(wall=LATE)
    peer = _peer(chains, [{"t": 0, "tip": "tip", "header": "tip", "block": "tip"}], clock)
    v = _Victim(peer)
    await v.handshake()
    peer.stopping = True
    await v.close()
    assert peer.disconnects == [] and peer.summary()["handshakes"] == 1


# ---------------------------------------------------------------------------
# The victim's topology and configuration
# ---------------------------------------------------------------------------


def test_victim_topology_one_port_is_unchanged() -> None:
    assert I.victim_topology(3005)["localRoots"] == [
        {"accessPoints": [{"address": "127.0.0.1", "port": 3005}], "advertise": False,
         "trustable": True, "valency": 1}
    ]  # fmt: skip


def test_victim_topology_many_ports_is_one_trustable_group() -> None:
    t = I.victim_topology([3101, 3102, 3103])
    (g,) = t["localRoots"]
    assert [a["port"] for a in g["accessPoints"]] == [3101, 3102, 3103]
    assert g["trustable"] is True and g["advertise"] is False
    assert g["hotValency"] == g["warmValency"] == g["valency"] == 3
    assert t["publicRoots"] == [] and t["useLedgerAfterSlot"] == -1 and t["bootstrapPeers"] is None
    with pytest.raises(ValueError, match="distinct"):
        I.victim_topology([3101, 3101])


def test_victim_config_without_genesis_is_unchanged() -> None:
    assert I.victim_config(ENV) == I.victim_config(ENV, genesis=None)
    cfg = I.victim_config(ENV)
    assert "Consensus" not in cfg["Configuration"] or "ConsensusMode" not in cfg[
        "Configuration"
    ].get("Consensus", {})


def test_victim_config_genesis_mode_in_the_envelope() -> None:
    cfg = I.victim_config(ENV, genesis={"EnableLoP": False, "CSJJumpSize": 100})
    c = cfg["Configuration"]
    assert c["Consensus"]["ConsensusMode"] == "GenesisMode"
    assert c["Consensus"]["LowLevelGenesisOptions"] == {"EnableLoP": False, "CSJJumpSize": 100}
    assert c["Network"]["PeerSharing"] is False
    opts = c["HermodTracing"]["TraceOptions"]
    assert opts["Consensus.GDD"] == {"severity": "Debug"}
    assert opts["ChainSync.Client"] == {"severity": "Debug"}
    assert opts["ChainDB.AddBlockEvent.ChainSelectionLoEDebug"] == {"severity": "Debug"}
    assert opts["Net.Mux.Remote"] == {"severity": "Info"}
    assert (
        "LowLevelGenesisOptions"
        not in I.victim_config(ENV, genesis={})["Configuration"]["Consensus"]
    )
    with pytest.raises(ValueError, match="LowLevelGenesisOptions"):
        I.victim_config(ENV, genesis={"EnableGDD": True})


def test_victim_config_genesis_mode_in_the_legacy_file(tmp_path: Path) -> None:
    (tmp_path / "configuration.yaml").write_text(
        json.dumps({"ShelleyGenesisFile": "shelley-genesis.json", "Protocol": "Cardano",
                    "TraceOptions": {"": {"severity": "Notice"}}})
    )  # fmt: skip
    cfg = I.victim_config(tmp_path, genesis={"EnableCSJ": False})
    assert cfg["ConsensusMode"] == "GenesisMode" and cfg["PeerSharing"] is False
    assert cfg["LowLevelGenesisOptions"] == {"EnableCSJ": False}
    assert cfg["ShelleyGenesisFile"] == str(tmp_path / "shelley-genesis.json")
    assert cfg["TraceOptions"]["Consensus.CSJ"] == {"severity": "Debug"}
    assert "Configuration" not in cfg


# ---------------------------------------------------------------------------
# The judge
# ---------------------------------------------------------------------------

T0 = 1_800_000_000.0


def _line(rt: float, ns: str, data: dict[str, Any], sev: str = "Info") -> str:
    from datetime import UTC, datetime

    at = datetime.fromtimestamp(T0 + rt, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return json.dumps({"at": at, "ns": ns, "data": data, "sev": sev, "thread": "1", "host": "h"})


def _conn(port: int) -> dict[str, Any]:
    return {"connectionId": f"127.0.0.1:3103 127.0.0.1:{port}"}


#: The ``show`` 11.2.4 traces for the staller's drop, measured on the devnet
#: (M7.0.16b smoke), with the era list cut to two of its eight entries: the
#: protocol proxy carries its type arguments (Limits.hs:58-78).
ETL_CHAINSYNC = (
    "ExceededTimeLimit (ChainSync (Header (HardForkBlock (': * ByronBlock (': * (ShelleyBlock"
    " (Praos StandardCrypto) ConwayEra) ('[] *))))) (Tip HardForkBlock (': * ByronBlock (': *"
    " (ShelleyBlock (Praos StandardCrypto) ConwayEra) ('[] *))))) ServerHasAgency"
    " (SingNext SingCanAwait)"
)


def _etl(port: int, rt: float, exception: str = ETL_CHAINSYNC) -> str:
    return _line(rt, "Net.Mux.Remote.ExceptionExit", {
        "kind": "MuxTrace", "bearer": _conn(port),
        "event": {"kind": "Mux.TraceExceptionExit", "miniProtocolNum": "MiniProtocolNum 2",
                  "exception": exception},
    }, "Notice")  # fmt: skip


def test_limit_failure_reads_the_traced_show() -> None:
    """The protocol proxy nests its type arguments; agency and state follow it."""
    assert S.limit_failure(ETL_CHAINSYNC) == (
        "ChainSync", "ServerHasAgency", "SingNext SingCanAwait")  # fmt: skip
    assert S.limit_failure("ExceededTimeLimit (BlockFetch) ServerHasAgency (SingBusy)") == (
        "BlockFetch", "ServerHasAgency", "SingBusy")  # fmt: skip
    assert S.limit_failure("ExceededSizeLimit (KeepAlive) ClientHasAgency (SingClient)") == (
        "KeepAlive", "ClientHasAgency", "SingClient")  # fmt: skip
    # An unclosed proxy (a cut line) is not read as a protocol.
    assert S.limit_failure("ExceededTimeLimit (ChainSync (Header") is None
    assert S.limit_failure("DensityTooLow") is None


def _loe(rt: float, enabled: bool = True) -> str:
    """A ``ChainSelectionLoEDebug`` line (Tracing/ChainDB.hs:795-808)."""
    frag: Any = {"anchor": "origin", "head": "origin"} if enabled else S.LOE_DISABLED
    return _line(rt, "ChainDB.AddBlockEvent.ChainSelectionLoEDebug",
                 {"kind": "ChainSelectionLoEDebug", "curChain": {}, "loeFrag": frag}, "Debug")  # fmt: skip


def _gsm(rt: float, event: str) -> str:
    return _line(rt, f"Consensus.GSM.{event}", {"kind": f"GsmEvent{event}"}, "Notice")


#: A victim in GenesisMode with the LoE on, Syncing from 0.5 s.
GENESIS = [_gsm(-2.0, "InitializedInPreSyncing"), _gsm(0.5, "PreSyncingToSyncing"), _loe(1.0)]


def _run_dir(
    tmp: Path, lines: list[str], drops: dict[str, float], tip: str, genesis: bool = True,
    **run_kw: Any,
) -> Path:  # fmt: skip
    d = tmp / "run"
    d.mkdir(parents=True)
    peers = {
        n: {"connections": 1, "handshakes": 1, "headers_sent": 3, "blocks_fetched": 3,
            "connects": [{"conn": 1, "rt": 0.1}],
            "counts": {"find_intersect": 1, "request_next": 4},
            "disconnects": [{"conn": 1, "rt": drops[n], "reason": "IncompleteReadError"}]
            if n in drops else []}
        for n in ("honest", "staller")
    }  # fmt: skip
    run = {"ports": {"honest": 3101, "staller": 3102}, "victim_port": 3103, "t0_wall": T0,
           "peers": peers, "tip": {"hash": tip, "slot": 291, "block": 29},
           "expect_tip": {"hash": "ab" * 32, "slot": 291, "block_no": 29}, "notes": []}  # fmt: skip
    run.update(run_kw)
    (d / "run.json").write_text(json.dumps(run))
    (d / "victim.log").write_text("\n".join((GENESIS if genesis else []) + lines) + "\n")
    return d


def test_parse_trace_attributes_lines_to_peers() -> None:
    lines = [
        _line(0.1, "Consensus.GSM.PreSyncingToSyncing", {"kind": "PreSyncingToSyncing"}, "Notice"),
        _line(
            1.0,
            "ChainSync.Client.DownloadedHeader",
            {
                "kind": "DownloadedHeader",
                "slot": 11,
                "block": "aa",
                "blockNo": 1,
                "peer": _conn(3101),
            },
        ),  # fmt: skip
        _etl(3102, 12.5),
        _line(
            13.0,
            "ChainSync.Client.Exception",
            {"kind": "Exception", "exception": "DensityTooLow", "peer": _conn(3101)},
            "Warning",
        ),
        _line(
            13.1,
            "Consensus.GDD.TraceGDDEvent",
            {"kind": "TraceGDDDisconnected", "peers": ["127.0.0.1:3101"]},
            "Debug",
        ),  # fmt: skip
        _line(14.0, "ChainDB.AddBlockEvent.ChainSelectionLoEDebug", {"loeFrag": "x"}, "Debug"),
        _line(14.0, "Consensus.CSJ.InitializedAsDynamo", {"peer": _conn(3102)}, "Debug"),
        _line(15.0, "ChainDB.AddBlockEvent.AddedToCurrentChain", {"newtip": "ab@291"}, "Notice"),
        "not json",
    ]
    f = S.parse_trace("\n".join(lines), {"honest": 3101, "staller": 3102}, T0)
    st = f["peers"]["staller"]
    assert [e["name"] for e in st["exceptions"]] == ["ExceededTimeLimit"]
    e = st["exceptions"][0]
    assert e["ns"] == "Net.Mux.Remote.ExceptionExit" and e["rt"] == 12.5
    assert (e["protocol"], e["agency"], e["state"]) == (
        "ChainSync",
        "ServerHasAgency",
        "SingNext SingCanAwait",
    )
    hon = f["peers"]["honest"]
    assert hon["downloaded"] == [[11, "aa"]] and hon["exceptions"][0]["name"] == "DensityTooLow"
    assert hon["gdd_disconnected"] == 1 and f["gdd_disconnected"][0]["peers"] == ["honest"]
    assert f["gsm"] == [{"rt": 0.1, "event": "PreSyncingToSyncing"}]
    assert f["loe_debug"] == 1 and f["tip"] == "ab@291" and st["csj"] == {"InitializedAsDynamo": 1}


def test_judge_run_passes_the_expected_drop(tmp_path: Path) -> None:
    sc = S.Scenario.of_doc(_doc())
    d = _run_dir(tmp_path, [_etl(3102, 12.0)], {"staller": 12.1}, "ab" * 32)
    res = S.judge_run(sc, d)
    assert res["verdict"] == "pass", res["reason"]
    assert res["observed"]["peers"]["staller"]["observed"]["reason_namespaces"] == [
        "Net.Mux.Remote.ExceptionExit"
    ]
    assert json.loads((d / "result.json").read_text())["verdict"] == "pass"


@pytest.mark.parametrize(
    ("lines", "drops", "tip", "verdict", "why"),
    [
        ([], {"staller": 12.0}, "ab" * 32, "void", "to be measured"),
        ([_etl(3102, 12.0).replace("ExceededTimeLimit", "DensityTooLow")], {"staller": 12.0},
         "ab" * 32, "fail", "not ExceededTimeLimit"),
        ([_etl(3102, 12.0)], {"staller": 25.0}, "ab" * 32, "fail", "after by_s"),
        ([_etl(3102, 12.0)], {}, "ab" * 32, "fail", "never dropped"),
        ([_etl(3102, 12.0)], {"staller": 12.0, "honest": 3.0}, "ab" * 32, "fail", "dropped it"),
        ([_etl(3102, 12.0)], {"staller": 12.0}, "cd" * 32, "fail", "tip"),
    ],
)  # fmt: skip
def test_judge_run_verdicts(
    tmp_path: Path, lines: list[str], drops: dict[str, float], tip: str, verdict: str, why: str
) -> None:
    res = S.judge_run(S.Scenario.of_doc(_doc()), _run_dir(tmp_path, lines, drops, tip))
    assert res["verdict"] == verdict and why in res["reason"], res["reason"]


def test_a_void_preflight_is_a_void_result(tmp_path: Path) -> None:
    d = tmp_path / "r"
    d.mkdir()
    (d / "run.json").write_text(json.dumps({"ports": {}, "void": "too young"}))
    res = S.judge_run(S.Scenario.of_doc(_doc()), d)
    assert res["verdict"] == "void" and res["reason"] == "too young"


def _judge(tmp: Path, lines: list[str], drops: dict[str, float], doc: dict[str, Any] | None = None,
           **kw: Any) -> dict[str, Any]:  # fmt: skip
    return S.judge_run(
        S.Scenario.of_doc(doc or _doc()), _run_dir(tmp, lines, drops, "ab" * 32, **kw)
    )


def test_a_praos_only_log_is_void(tmp_path: Path) -> None:
    """J1: a victim not in GenesisMode renders the LoE as disabled (ChainDB.hs:795-808)."""
    lines = [_gsm(-2.0, "InitializedInPreSyncing"), _gsm(0.5, "PreSyncingToSyncing"),
             _loe(1.0, enabled=False), _etl(3102, 12.0)]  # fmt: skip
    res = _judge(tmp_path, lines, {"staller": 12.1}, genesis=False)
    assert res["verdict"] == "void" and "LoE fragment" in res["reason"], res["reason"]
    assert res["observed"]["peers"]["staller"]["verdict"] == "pass"
    assert res["observed"]["genesis"]["loe_disabled_lines"] == 1


def test_the_gsm_must_be_syncing_at_the_drop(tmp_path: Path) -> None:
    """J1: in PreSyncing the LoE does not move and the GDD and LoP do not run."""
    lines = [_gsm(-2.0, "InitializedInPreSyncing"), _loe(1.0), _etl(3102, 12.0),
             _gsm(13.0, "PreSyncingToSyncing")]  # fmt: skip
    res = _judge(tmp_path, lines, {"staller": 12.1}, genesis=False)
    assert res["verdict"] == "void" and "GSM was PreSyncing at 12.0 s" in res["reason"]
    assert res["observed"]["genesis"]["at_drop"]["staller"]["gsm"] == "PreSyncing"
    # The historicity check runs in PreSyncing too (HistoricityCheck.hs:153-160).
    doc = _doc()
    doc["peer"][1]["expect"]["reasons"] = ["HistoricityError"]
    hist = [_gsm(-2.0, "InitializedInPreSyncing"), _loe(1.0),
            _line(12.0, "ChainSync.Client.Exception",
                  {"kind": "Exception", "exception": "HistoricityError (HistoricityException ..)",
                   "peer": _conn(3102)}, "Warning")]  # fmt: skip
    res = S.judge_run(S.Scenario.of_doc(doc), _run_dir(tmp_path / "h", hist, {"staller": 12.1},
                                                        "ab" * 32, genesis=False))  # fmt: skip
    assert res["verdict"] == "pass", res["reason"]


def test_caught_up_before_judge_by_is_void(tmp_path: Path) -> None:
    """J1: CaughtUp switches LoE, GDD, LoP and CSJ off (GSM.hs:377-405)."""
    res = _judge(tmp_path, [_etl(3102, 12.0), _gsm(15.0, "EnterCaughtUp")], {"staller": 12.1})
    assert res["verdict"] == "void" and "CaughtUp at 15.0 s" in res["reason"], res["reason"]
    res = _judge(
        tmp_path / "b", [_etl(3102, 12.0), _gsm(21.0, "EnterCaughtUp")], {"staller": 12.1}
    )
    assert res["verdict"] == "pass", res["reason"]


def test_no_adversary_needs_syncing(tmp_path: Path) -> None:
    doc = _doc(judge_by_s=0)
    doc["peer"].pop(1)
    res = _judge(tmp_path, [_gsm(-2.0, "InitializedInPreSyncing"), _loe(1.0)], {}, doc=doc,
                 genesis=False)  # fmt: skip
    assert res["verdict"] == "void" and "did not reach Syncing" in res["reason"]
    assert _judge(tmp_path / "b", [], {}, doc=doc)["verdict"] == "pass"


@pytest.mark.parametrize(
    ("genesis", "line", "why"),
    [
        ({"EnableCSJ": False}, _line(3.0, "Consensus.CSJ.InitializedAsDynamo", {"peer": _conn(3101)}),
         "CSJ-only"),
        ({"EnableCSJ": False}, _line(3.0, "ChainSync.Client.JumpResult",
                                     {"result": "AcceptedJump", "peer": _conn(3101)}), "CSJ-only"),
        ({"EnableCSJ": False, "EnableLoEAndGDD": False},
         _line(3.0, "Consensus.GDD.TraceGDDEvent", {"kind": "TraceGDDEvent"}), "Consensus.GDD"),
        ({"EnableCSJ": False, "EnableLoP": False},
         _line(3.0, "ChainSync.Client.Exception", {"exception": "EmptyBucket", "peer": _conn(3101)}),
         "EmptyBucket"),
    ],
)  # fmt: skip
def test_a_switch_the_log_contradicts_is_void(
    tmp_path: Path, genesis: dict[str, Any], line: str, why: str
) -> None:
    """J2: the log shows an option off in the scenario was on: not honoured."""
    doc = _doc(victim={"genesis": genesis})
    res = _judge(tmp_path, [_etl(3102, 12.0), line], {"staller": 12.1}, doc=doc)
    assert res["verdict"] == "void" and why in res["reason"], res["reason"]
    opts = res["observed"]["options"]
    assert opts["configured"] == genesis
    assert any(v.get("contradicted") for v in opts.values() if isinstance(v, dict))


def test_option_evidence_is_recorded(tmp_path: Path) -> None:
    """J2: the record that measures whether LowLevelGenesisOptions is honoured (Q7)."""
    gaveLoP = _line(2.0, "ChainSync.Client.GaveLoPToken", {"peer": _conn(3101)}, "Debug")
    res = _judge(tmp_path, [_etl(3102, 12.0), gaveLoP], {"staller": 12.1})
    assert res["verdict"] == "pass", res["reason"]  # GaveLoPToken is traced with LoP off too
    opts = res["observed"]["options"]
    assert opts["EnableCSJ"] == {"on": False, "csj_only_lines": 0, "contradicted": False}
    assert opts["EnableLoP"]["on"] is False and opts["EnableLoP"]["empty_bucket_lines"] == 0
    assert opts["EnableLoEAndGDD"]["loe_enabled_lines"] == 1


def test_a_victim_crash_is_void_even_over_a_fail(tmp_path: Path) -> None:
    """J3: an early exit means the run did not finish testing anything."""
    res = _judge(tmp_path, [_etl(3102, 12.0)], {"staller": 12.1, "honest": 3.0}, victim_exit=1)
    assert res["verdict"] == "void" and "exited (1)" in res["reason"]
    assert res["observed"]["peers"]["honest"]["verdict"] == "fail"


def test_a_tool_error_is_void_with_run_json(tmp_path: Path) -> None:
    """J4: a tool error says nothing about the victim: void, exit 2, recorded."""
    f = tmp_path / "t.json"
    f.write_text(json.dumps(_doc()))
    out = tmp_path / "runs"
    a = argparse.Namespace(scenario=f, chains=tmp_path / "no-chains", node=None, cli=None,
                           port=3101, out=out)  # fmt: skip
    assert S.main_run(a) == 2
    run = json.loads((out / "t" / "run.json").read_text())
    res = json.loads((out / "t" / "result.json").read_text())
    assert run["tool_error"].startswith("tool error:") and run["void"] == run["tool_error"]
    assert res["verdict"] == "void" and "Traceback" in res["traceback"]
    # judge-scenario on a directory with no run.json: void, run.json not made.
    empty = tmp_path / "empty"
    empty.mkdir()
    assert S.main_judge(argparse.Namespace(scenario=f, run=empty)) == 2
    assert not (empty / "run.json").exists()
    assert json.loads((empty / "result.json").read_text())["verdict"] == "void"
    # A scenario file that does not load is a tool error too.
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    a.scenario = bad
    assert S.main_run(a) == 2 and (out / "bad" / "result.json").is_file()


def test_a_limit_in_another_protocol_does_not_satisfy_the_staller(tmp_path: Path) -> None:
    """J6: the staller's limit is StNext CanAwait (TimeLimits.hs:63-64)."""
    doc = _doc()
    doc["peer"][1]["expect"].update(protocol="ChainSync", state="SingNext SingCanAwait")
    bf = _etl(3102, 12.0, "ExceededTimeLimit (BlockFetch) ServerHasAgency (SingBusy)")
    res = _judge(tmp_path, [bf], {"staller": 12.1}, doc=doc)
    assert res["verdict"] == "fail" and "BlockFetch" in res["reason"], res["reason"]
    res = _judge(tmp_path / "b", [_etl(3102, 12.0)], {"staller": 12.1}, doc=doc)
    assert res["verdict"] == "pass", res["reason"]
    assert res["expect"]["peers"]["staller"]["state"] == "SingNext SingCanAwait"
    with pytest.raises(ValueError, match="pin an ExceededTimeLimit"):
        d2 = _doc()
        d2["peer"][1]["expect"].update(reasons=["DensityTooLow"], protocol="ChainSync")
        S.Scenario.of_doc(d2)


def test_only_the_first_drop_has_reasons(tmp_path: Path) -> None:
    """J7: a reconnection's own drop is not the first drop's reason."""
    d = _run_dir(tmp_path, [_etl(3102, 30.0)], {"staller": 12.1}, "ab" * 32)
    run = json.loads((d / "run.json").read_text())
    st = run["peers"]["staller"]
    st["connects"].append({"conn": 2, "rt": 20.0})
    st["disconnects"].append({"conn": 2, "rt": 30.1, "reason": "IncompleteReadError"})
    (d / "run.json").write_text(json.dumps(run))
    res = S.judge_run(S.Scenario.of_doc(_doc()), d)
    p = res["observed"]["peers"]["staller"]
    assert p["verdict"] == "void" and "later drops: ExceededTimeLimit" in p["reason"], p
    assert p["observed"]["first_drop_reasons"] == []
    # An exception within DROP_SLACK_S of the close is the first drop's.
    res = _judge(tmp_path / "b", [_etl(3102, 12.1 + S.DROP_SLACK_S)], {"staller": 12.1})
    assert res["verdict"] == "pass", res["reason"]


def test_adversaries_do_not_reconnect_by_default() -> None:
    sc = S.Scenario.of_doc(_doc())
    assert sc.peer("staller").reconnect is False and sc.peer("honest").reconnect is True
    doc = _doc()
    doc["peer"][1]["reconnect"] = True
    assert S.Scenario.of_doc(doc).peer("staller").reconnect is True


def test_an_adversary_never_asked_for_headers_is_void(tmp_path: Path) -> None:
    """J9: a handshake alone did not test it; "never dropped" would be a false fail."""
    d = _run_dir(tmp_path, [], {}, "ab" * 32)
    run = json.loads((d / "run.json").read_text())
    run["peers"]["staller"]["counts"] = {"find_intersect": 0, "request_next": 0}
    (d / "run.json").write_text(json.dumps(run))
    res = S.judge_run(S.Scenario.of_doc(_doc()), d)
    p = res["observed"]["peers"]["staller"]
    assert p["verdict"] == "void" and "never sent it a chain-sync request" in p["reason"]
    assert res["verdict"] == "void"


def test_csj_bound_counts_from_the_honest_tip_not_a_fork(chains: S.Chains) -> None:
    """J8: CSJ.hs:226-232 counts back from the trunk's tip; sparse ends later (slot 500)."""
    doc = _doc(victim={"genesis": {"CSJJumpSize": 10}}, judge_by_s=0,
               expect={"tip": "honest:tip", "csj": {"headers_once": True}})  # fmt: skip
    doc["peer"] = [
        {"name": f"h{i}", "chain": "honest", "role": "honest",
         "schedule": [{"t": 0, "tip": "tip", "header": "tip", "block": "tip"}]}
        for i in range(3)
    ]  # fmt: skip
    sc = S.Scenario.of_doc(doc)
    assert max(c.blocks[-1].slot for c in chains.chains.values()) == 500
    assert S.csj_tip_slot(sc, chains) == 291
    doc.pop("expect")
    doc["expect"] = {"csj": {"headers_once": True}}
    assert S.csj_tip_slot(S.Scenario.of_doc(doc), chains) == 291


def test_judge_csj_bounds_honest_downloads() -> None:
    doc = _doc(expect={"csj": {"dynamo": True, "jumps": True, "headers_once": True}},
               victim={"genesis": {"CSJJumpSize": 10}}, judge_by_s=0)  # fmt: skip
    doc["peer"].append(dict(doc["peer"][0], name="honest2"))
    doc["peer"][1] = dict(doc["peer"][0], name="honest3")
    sc = S.Scenario.of_doc(doc)
    peers = {n: {"exceptions": [], "downloaded": [], "csj": {}, "jump_results": {},
                 "gdd_disconnected": 0} for n in ("honest", "honest2", "honest3")}  # fmt: skip
    peers["honest"]["csj"] = {"InitializedAsDynamo": 1}
    peers["honest2"]["jump_results"] = {"AcceptedJump": 2}
    peers["honest"]["downloaded"] = [[s, f"h{s}"] for s in range(0, 100, 5)]
    peers["honest2"]["downloaded"] = [[s, f"h{s}"] for s in range(0, 30, 5)]  # 6 twice
    ns = {"Consensus.CSJ.InitializedAsDynamo": 1}
    r = S.judge_csj(sc, {"peers": peers, "namespaces": ns}, tip_slot=200)
    assert r["verdict"] == "pass" and r["downloads"] == 26 and r["distinct"] == 20
    # The stricter per-peer diagnostic is recorded, not judged.
    assert r["per_peer"]["honest2"] == {"downloads": 6, "distinct": 6, "also_from_another": 6}
    assert r["per_peer"]["honest"]["also_from_another"] == 6
    peers["honest3"]["downloaded"] = [[s, f"h{s}"] for s in range(0, 100, 5)]
    r = S.judge_csj(sc, {"peers": peers, "namespaces": ns}, tip_slot=200)
    assert r["verdict"] == "fail" and r["checks"]["headers_once"] is False


def test_judge_csj_counts_a_line_naming_two_peers_once() -> None:
    """A NoLongerDynamo names the old dynamo and its newDynamo (11.2.4's trace,
    measured in the M7.0.16b smoke): the event happened once.
    """
    doc = _doc(expect={"csj": {"dynamo": True}}, victim={"genesis": {"EnableCSJ": True}},
               judge_by_s=0)  # fmt: skip
    doc["peer"].append(dict(doc["peer"][0], name="honest2"))
    doc["peer"][1] = dict(doc["peer"][0], name="honest3")
    sc = S.Scenario.of_doc(doc)
    lines = [
        _line(1.0, "Consensus.CSJ.InitializedAsDynamo", {"peer": _conn(3101)}, "Debug"),
        _line(2.0, "Consensus.CSJ.NoLongerDynamo", {"kind": "NoLongerDynamo",
              "newDynamo": _conn(3102), "peer": _conn(3101)}, "Debug"),
    ]  # fmt: skip
    f = S.parse_trace("\n".join(lines), {"honest": 3101, "honest2": 3102, "honest3": 3103}, T0)
    r = S.judge_csj(sc, f, tip_slot=None)
    assert r["events"]["NoLongerDynamo"] == 1 and r["events"]["InitializedAsDynamo"] == 1


# ---------------------------------------------------------------------------
# The scenario files
# ---------------------------------------------------------------------------


def test_every_scenario_file_loads() -> None:
    files = sorted(SCENARIOS.glob("*.toml"))
    assert {f.stem for f in files} >= {
        "staller", "slow_server", "slow_server_tuned", "sparse_fork", "csj", "historicity"
    }  # fmt: skip
    for f in files:
        sc = S.Scenario.load(f)
        assert sc.name == f.stem and sc.module == "M7.0.16b" and "VNODE-802" in sc.findings
        assert sc.haskell and any(p.role == "honest" for p in sc.peers)
        assert all(p.expect.disconnect for p in sc.peers if p.role == "adversary")
        text = f.read_text()
        assert "block_chain.py" in text and "--end-margin" in text or "--system-start-ago" in text


def _iso(t: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(int(t), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_the_historicity_and_csj_files_pass_their_own_preflight(tmp_path: Path) -> None:
    """S1 and S2 on chains in block_chain.py's shape: they resolve, and the
    preflight holds (the stale tip old and inside 3k/f; a fresh chain for csj).
    """
    chains = S.Chains.load(make_chains(tmp_path / "chains"))
    hist = S.Scenario.load(SCENARIOS / "historicity.toml")
    tls = hist.resolve(chains)
    stale = tls["stale"][-1][1]
    assert stale.tip is stale.header and stale.header.slot < chains.stability_window
    assert hist.requires["forecast_from_origin"] == ["stale"]
    void, notes = S.preflight(hist, chains, tls, chains.system_start + 140_000)
    assert void is None, void
    assert any("below slot 3k/f" in n for n in notes)
    void, _ = S.preflight(hist, chains, tls, chains.system_start + 1000)  # not old yet
    assert void is not None and "stale" in void
    csj = S.Scenario.load(SCENARIOS / "csj.toml")
    assert csj.jump_size == 100 and csj.min_end_s <= 300
    tls = csj.resolve(chains)
    tip = chains.chain("honest").blocks[-1]
    assert S.preflight(csj, chains, tls, chains.onset(tip) + 60)[0] is None
    assert S.csj_tip_slot(csj, chains) == tip.slot
    # The staller's limit is pinned to StNext CanAwait.
    st = S.Scenario.load(SCENARIOS / "staller.toml").peer("staller").expect
    assert (st.protocol, st.state) == ("ChainSync", "SingNext SingCanAwait")


def test_check_scenario_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import time

    f = tmp_path / "t.json"
    f.write_text(json.dumps(_doc()))
    root = make_chains(tmp_path / "chains", system_start=_iso(time.time() - 60))
    assert I.main(["check-scenario", "--scenario", str(f)]) == 0
    assert I.main(["check-scenario", "--scenario", str(f), "--chains", str(root)]) == 0
    out = capsys.readouterr().out
    plan = json.loads(out[out.index("{") :])
    assert plan["stability_window"] == 300 and plan["peers"]["staller"][0]["header"] == 9
    # Chains from 2020 are past the historicity cutoff: the preflight voids, exit 2.
    old = make_chains(tmp_path / "old")
    assert I.main(["check-scenario", "--scenario", str(f), "--chains", str(old)]) == 2
