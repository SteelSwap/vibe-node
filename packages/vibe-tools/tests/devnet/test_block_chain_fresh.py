"""Fresh chains and forks of ``infra/devnet/scripts/block_chain.py`` (M7.0.16b, VNODE-802).

The script runs in the toolbox image with the standard library only, so it
carries its own Byron canonical-JSON hash, genesis re-stamping, fork specs,
ChainDB block reader and manifest. These tests pin each against what the
Haskell side wrote or against vibe's own readers:

* ``ByronGenesisHash`` (Blake2b-256 of the canonical-JSON rendering,
  ``readGenesisData``, cardano-ledger Cardano/Chain/Genesis/Data.hs:164-181)
  and ``ShelleyGenesisHash`` (Blake2b-256 of the bytes) for every committed
  configuration that records them: cardano-testnet's ``refreshGenesisHashes``
  wrote the devnet ones, the official preprod and preview files the others.
* Re-stamping moves the Byron ``startTime`` and Shelley ``systemStart``
  together (one ``SystemStart`` across the HFC, ouroboros-consensus
  HardFork/Combinator/Node.hs:35-56) and rewrites only the two hashes; vibe's
  genesis reader (its Haskell-mirroring hash checks) accepts the result.
* The block reader against ``vibe.tools.devnet.injector.chunk_blocks`` on a
  committed db-synthesizer ImmutableDB.
* The fresh mode end to end with stand-ins for create-env, db-synthesizer and
  db-analyser (no binary runs here): segments, fork prefixes, the manifest,
  chain directories ``live_case_file`` reads, and the mode without the new
  flags unchanged.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import re
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from vibe.tools.devnet import injector

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "infra/devnet/scripts/block_chain.py"
#: A db-synthesizer chain of the conway profile with its three pools' keys
#: (M7.0.11c, ``block_chain.py --keep-keys``).
RESIGN = ROOT / "tests/conformance/vectors/block/devnet-resign-chain"
FIXTURE_ENV = RESIGN / "env"
VECTORS = ROOT / "tests/conformance/vectors"
OFFICIAL_CONFIGS = [
    ROOT / "tests/conformance/vectors/node/configs/preprod/config.json",
    ROOT / "infra/preview-deploy/haskell-preview/config/config.json",
]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("devnet_block_chain", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the module up while the class is made.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bc = _load()


def _configs() -> list[Path]:
    found = [
        p
        for p in sorted(VECTORS.rglob("configuration.yaml"))
        if "ByronGenesisHash" in p.read_text(errors="replace")
    ]
    # The official configurations are committed: the tests read them, and a
    # missing one fails there.
    return found + OFFICIAL_CONFIGS


CONFIGS = _configs()


def _proto(path: Path) -> dict[str, Any]:
    return bc._protocol(json.loads(path.read_text()))


# --- Byron canonical-JSON hash ------------------------------------------------


def test_committed_configurations_are_found() -> None:
    # 13 devnet envs plus preprod and preview at the time of writing.
    assert len(CONFIGS) >= 10


@pytest.mark.parametrize("config", CONFIGS, ids=lambda p: str(p.relative_to(ROOT)))
def test_genesis_hashes_reproduce_the_recorded_ones(config: Path) -> None:
    hashes = bc.genesis_hashes(config.parent, config.name)
    assert {"Byron", "Shelley", "Alonzo", "Conway"} <= set(hashes)
    for era, h in hashes.items():
        assert h["blake2b_256"] == h["recorded"], era
    assert bc.check_genesis_hashes(config.parent, config.name) == hashes


@pytest.mark.parametrize("config", CONFIGS, ids=lambda p: str(p.relative_to(ROOT)))
def test_byron_hash_agrees_with_vibe_reader(config: Path) -> None:
    from vibe.cardano.node.protocol import byron

    data = (config.parent / _proto(config)["ByronGenesisFile"]).read_bytes()
    assert bc.byron_genesis_hash(data) == byron.byron_genesis_hash(data)[1].hex()
    rendered = bc.render_canonical_json(bc.parse_canonical_json(data))
    assert rendered == byron.render_canonical_json(byron.parse_canonical_json(data))


def test_mainnet_byron_genesis_hash() -> None:
    path = ROOT / "vendor/cardano-node/configuration/cardano/mainnet-byron-genesis.json"
    if not path.exists():
        pytest.skip("vendor/cardano-node is not checked out")
    # mainnet-config's ByronGenesisHash.
    expected = "5f20df933584822601f9e3f8c024eb5eb252fe8cefb24d1317dc3d432e940ebb"
    assert bc.byron_genesis_hash(path.read_bytes()) == expected


def test_byron_hash_ignores_layout_and_key_order() -> None:
    data = (FIXTURE_ENV / "byron-genesis.json").read_bytes()
    reordered = json.dumps(dict(reversed(list(json.loads(data).items()))), indent=1).encode()
    assert bc.byron_genesis_hash(reordered) == bc.byron_genesis_hash(data)
    assert bc.blake2b_256(reordered) != bc.blake2b_256(data)
    assert bc.render_canonical_json({"b": [1, -2], "a": 'x"y\\z', "c": None}) == (
        b'{"a":"x\\"y\\\\z","b":[1,-2],"c":null}'
    )


@pytest.mark.parametrize(
    "text",
    [
        b'{"a": 1.5}',  # canonical-json has no fractions
        b'{"a": 1e3}',  # nor exponents
        b'{"a": -0}',  # nor a signed zero
        b'{"a": 1000000000000000}',  # nor more than 15 digits
        b'{"a": "x\\ny"}',  # an escape this reader does not model: refused
        b'{"a": "\\"q\\""}',  # even the two canonical-json knows
        b'{"a": 1, "a": 2}',  # canonical-json keeps duplicates: refused
        b'{"a": 1} trailing',  # canonical-json ignores trailing input: refused
        b'{"a": "x\ty"}',  # a raw control character: refused
        b'{"a": NaN}',
    ],
)
def test_canonical_json_refuses_what_it_does_not_model(text: bytes) -> None:
    with pytest.raises(ValueError):
        bc.parse_canonical_json(text)


# --- Genesis re-stamping ------------------------------------------------------


def _copy_env(dst: Path) -> Path:
    dst.mkdir(parents=True)
    for f in FIXTURE_ENV.iterdir():
        if f.is_file():
            shutil.copy(f, dst / f.name)
    return dst


@pytest.mark.parametrize("config", CONFIGS, ids=lambda p: str(p.relative_to(ROOT)))
def test_create_env_writes_equal_start_times(config: Path) -> None:
    """cardano-testnet stamps both genesis forms with one time; so does restamp_env."""
    times = bc.start_times(config.parent, config.name)
    assert bc.utc_seconds(times["shelley_system_start"]) == times["byron_start_time"]


def test_restamp_moves_both_start_times_and_rehashes(tmp_path: Path) -> None:
    env = _copy_env(tmp_path / "env")
    before = {f.name: f.read_bytes() for f in env.iterdir()}
    start = 1_800_000_000
    bc.restamp_env(env, start)
    after = {f.name: f.read_bytes() for f in env.iterdir()}

    assert bc.start_times(env) == {
        "shelley_system_start": "2027-01-15T08:00:00Z",
        "byron_start_time": start,
    }
    assert bc.utc_seconds("2027-01-15T08:00:00Z") == start
    hashes = bc.check_genesis_hashes(env)
    # The Alonzo and Conway genesis carry no time: untouched, same hashes.
    for name in ("alonzo-genesis.json", "conway-genesis.json"):
        assert after[name] == before[name]
    for era in ("Alonzo", "Conway"):
        assert hashes[era]["recorded"] == bc.genesis_hashes(FIXTURE_ENV)[era]["recorded"]

    # Each file changes in its one field only.
    def without(name: str, *path: str) -> Any:
        doc = json.loads(after[name])
        old = json.loads(before[name])
        inner, inner_old = doc, old
        for key in path[:-1]:
            inner, inner_old = inner[key], inner_old[key]
        assert inner[path[-1]] != inner_old[path[-1]]
        inner[path[-1]] = inner_old[path[-1]]
        return doc == old

    assert without("byron-genesis.json", "startTime")
    assert without("shelley-genesis.json", "systemStart")
    cfg, cfg_old = (
        json.loads(after["configuration.yaml"]),
        json.loads(before["configuration.yaml"]),
    )
    for key in ("ByronGenesisHash", "ShelleyGenesisHash"):
        assert cfg["Configuration"]["Protocol"][key] != cfg_old["Configuration"]["Protocol"][key]
        cfg["Configuration"]["Protocol"][key] = cfg_old["Configuration"]["Protocol"][key]
    assert cfg == cfg_old
    # And textually: the same number of lines, two of them different.
    for name, changed in (
        ("byron-genesis.json", 1),
        ("shelley-genesis.json", 1),
        ("configuration.yaml", 2),
    ):
        a, b = before[name].splitlines(), after[name].splitlines()
        assert len(a) == len(b)
        assert sum(x != y for x, y in zip(a, b)) == changed, name


def test_restamped_env_loads_in_vibe_genesis_reader(tmp_path: Path) -> None:
    """The vibe genesis reader checks both rewritten hashes as cardano-node does."""
    from vibe.cardano.node.configuration import make_node_configuration
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    env = _copy_env(tmp_path / "env")
    bc.restamp_env(env, 1_800_000_000)
    nc = make_node_configuration(["run", "--config", str(env / "configuration.yaml")])
    files = read_genesis_files(nc.protocol_config, None)
    assert files.byron_hash == nc.protocol_config.byron.genesis_file_hash
    assert files.shelley_hash == nc.protocol_config.shelley.genesis_file_hash
    assert files.byron_hash.hex() == bc.genesis_hashes(env)["Byron"]["blake2b_256"]


def test_restamp_moves_devnet_json_system_start(tmp_path: Path) -> None:
    """init_env.py's devnet.json copies the Shelley systemStart; it moves with it."""
    env = _copy_env(tmp_path / "env")
    sg = json.loads((env / "shelley-genesis.json").read_text())
    meta = {"profile": "conway", "slot_length": sg["slotLength"],
            "system_start": sg["systemStart"], "security_param": sg["securityParam"]}  # fmt: skip
    # init_env.py writes it as json.dumps(meta) + newline.
    (env / "devnet.json").write_text(json.dumps(meta) + "\n")
    bc.restamp_env(env, 1_800_000_000)
    after = json.loads((env / "devnet.json").read_text())
    assert after == {**meta, "system_start": "2027-01-15T08:00:00Z"}
    assert after["system_start"] == bc.start_times(env)["shelley_system_start"]
    # Without the file (a bare genesis directory) nothing else is needed.
    bare = _copy_env(tmp_path / "bare")
    bc.restamp_env(bare, 1_800_000_000)
    assert not (bare / "devnet.json").exists()


def test_db_analyser_and_db_synthesizer_have_no_version_option(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """app/db-analyser.hs:29-40 and app/DBSynthesizer/Parsers.hs:19-24: no version flag."""
    assert bc.VERSION_ARGS["db-analyser"] is None and bc.VERSION_ARGS["db-synthesizer"] is None
    tool = tmp_path / "tool"
    tool.write_bytes(b"#!/bin/sh\n")
    ran: list[list[str]] = []
    monkeypatch.setattr(bc.shutil, "which", lambda name: str(tool))
    monkeypatch.setattr(
        bc.subprocess,
        "run",
        lambda argv, **kw: ran.append(argv) or bc.subprocess.CompletedProcess(argv, 0, "v", ""),
    )
    facts = bc.binary_facts()
    assert facts["db-analyser"]["version"] is None and facts["db-analyser"]["sha256"]
    assert facts["cardano-node"]["version"] == "v"
    assert sorted(a[1] for a in ran) == ["--version", "--version", "version"]


def test_restamp_refuses_an_ambiguous_file(tmp_path: Path) -> None:
    env = _copy_env(tmp_path / "env")
    sg = env / "shelley-genesis.json"
    sg.write_text(sg.read_text().replace("{", '{"systemStart": "x",', 1))
    with pytest.raises(RuntimeError, match="expected one match"):
        bc.restamp_env(env, 1_800_000_000)


# --- Start-time arithmetic ----------------------------------------------------


def test_end_margin_puts_the_last_slot_just_before_now() -> None:
    """The last slot's onset lies in (now - margin - L - 1, now - margin - L]:
    its end is at most ``margin`` before now, and less than a second earlier
    (the start is a whole second, rounded down).
    """
    rng = random.Random(16)
    for _ in range(2000):
        now = rng.uniform(1.7e9, 1.9e9)
        slot_length = rng.choice([0.1, 0.2, 0.5, 1.0, 2.0])
        slots = rng.randint(1, 200_000)
        margin = rng.choice([0.0, 0.5, 3.0, rng.uniform(0, 600)])
        start = bc.system_start(now, slots, slot_length, end_margin=margin)
        assert isinstance(start, int)
        onset = start + (slots - 1) * slot_length
        eps = 1e-6
        assert now - margin - slot_length - 1 - eps < onset <= now - margin - slot_length + eps
        assert onset + slot_length <= now - margin + eps


def test_system_start_ago_is_direct() -> None:
    assert bc.system_start(1_800_000_000.7, 10, 0.1, ago=100.0) == 1_799_999_900
    assert bc.system_start(1_800_000_000.0, 36_000, 0.1, end_margin=0.0) == 1_799_996_400


@pytest.mark.parametrize(
    "kw",
    [{}, {"end_margin": 1.0, "ago": 1.0}, {"end_margin": -1.0}, {"ago": 0.0}],
)
def test_system_start_refuses(kw: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        bc.system_start(1_800_000_000.0, 10, 0.1, **kw)


def test_cutoffs_are_haskell_constants() -> None:
    # gcHistoricityCutoff (Node/Genesis.hs:151) and defaultClockSkew (InFutureCheck.hs:207).
    assert bc.HISTORICITY_CUTOFF_S == 133_200
    assert bc.CLOCK_SKEW_S == 2


# --- Fork specs ---------------------------------------------------------------


def test_parse_fork() -> None:
    f = bc.parse_fork("sparse:1200:3:800")
    assert f == bc.ForkSpec("sparse", 1200, (3,), 800) and f.end_slot == 2000
    assert bc.parse_fork("b-2.x:0:2,1,2:5").pools == (1, 2)


@pytest.mark.parametrize(
    "text",
    [
        "sparse:1200:3",
        "sparse:1200:3:800:1",
        "honest:10:1:10",
        "env:10:1:10",
        "-x:10:1:10",
        "a/b:10:1:10",
        "x:-1:1:10",
        "x:10:1:0",
        "x:10::10",
        "x:10:0:10",
        "x:ten:1:10",
    ],
)
def test_parse_fork_refuses(text: str) -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        bc.parse_fork(text)


def test_check_forks() -> None:
    a, b = bc.parse_fork("a:10:1:5"), bc.parse_fork("b:99:2,3:5")
    bc.check_forks([a, b], 100, {1, 2, 3})
    bc.check_forks([a, b], 100, None)
    with pytest.raises(ValueError, match="repeat"):
        bc.check_forks([a, a], 100, None)
    with pytest.raises(ValueError, match="honest chain has slots"):
        bc.check_forks([b], 99, None)
    with pytest.raises(ValueError, match="pools"):
        bc.check_forks([b], 100, {1, 2})


# --- Stake distribution -------------------------------------------------------


def _pool_ids() -> dict[int, str]:
    return {i: bc.pool_id(RESIGN / "keys" / f"pool{i}" / "cold.vkey") for i in (1, 2, 3)}


def test_pool_ids_are_the_genesis_pools() -> None:
    sg = json.loads((FIXTURE_ENV / "shelley-genesis.json").read_text())
    pools = sg["extraConfig"]["stakePools"]["data"]
    ids = _pool_ids()
    assert set(ids.values()) == set(pools)
    for i, pid in ids.items():
        vrf = json.loads((RESIGN / "keys" / f"pool{i}" / "vrf.vkey").read_text())
        vrf_hash = hashlib.blake2b(bytes.fromhex(vrf["cborHex"])[2:], digest_size=32).hexdigest()
        assert pools[pid]["vrf"] == vrf_hash


def test_genesis_stake() -> None:
    sg = json.loads((FIXTURE_ENV / "shelley-genesis.json").read_text())
    stake = bc.genesis_stake(sg, _pool_ids())
    # cardano-testnet: three pools, one base-address delegator of 15,000,003 ada
    # each, and three enterprise addresses that delegate nothing.
    assert stake["total_initial_funds"] == 6 * 15_000_003_000_000
    assert stake["delegated"] == 3 * 15_000_003_000_000
    assert [p["pool"] for p in stake["pools"]] == [1, 2, 3]
    for p in stake["pools"]:
        assert p["pool_id"] == _pool_ids()[p["pool"]]
        assert (p["delegators"], p["delegated_lovelace"]) == (1, 15_000_003_000_000)
        assert p["share_of_delegated"] == pytest.approx(1 / 3)


def test_genesis_stake_reads_top_level_staking() -> None:
    pid = "ab" * 28
    stake_cred = "cd" * 28
    addr = "00" + "11" * 28 + stake_cred
    sg = {
        "initialFunds": {addr: 7, "60" + "22" * 28: 5},
        "staking": {"pools": {pid: {"vrf": "ee" * 32}}, "stake": {stake_cred: pid}},
    }
    stake = bc.genesis_stake(sg, {4: pid})
    assert stake["total_initial_funds"] == 12 and stake["delegated"] == 7
    assert stake["pools"][0]["pool"] == 4 and stake["pools"][0]["delegated_lovelace"] == 7
    with pytest.raises(ValueError, match="not embedded"):
        bc.genesis_stake({"extraConfig": {"stakePools": {"file": "x"}}}, {})


# --- Reading ChainDB blocks ---------------------------------------------------


def test_disk_blocks_match_the_injector_reader() -> None:
    chunks = sorted((RESIGN / "immutable").glob("*.chunk"))
    ours = bc.immutable_blocks(RESIGN / "immutable")
    theirs = [b for c in chunks for b in injector.chunk_blocks(c.read_bytes())]
    assert [(b.slot, b.block_no, b.hash) for b in ours] == [
        (b.slot, b.block_no, b.hash.hex()) for b in theirs
    ]
    chain = json.loads((RESIGN / "chain.json").read_text())["blocks"]
    assert [(b.slot, b.block_no) for b in ours] == [(b["slot"], b["block_no"]) for b in chain]
    assert ours[0].prev is None
    h = hashlib.sha256(b"".join(c.read_bytes() for c in chunks)).hexdigest()
    assert bc.content_hash(RESIGN / "immutable") == h


def _block(slot: int, block_no: int, prev: str | None, issuer: int) -> bytes:
    body = [block_no, slot, None if prev is None else bytes.fromhex(prev), bytes([issuer]) * 32]
    return injector.cbor_encode([7, [[body, b"sig"], [], [], {}, []]])


def _chain(spec: list[tuple[int, int]], prev: str | None = None, start_no: int = 0) -> bytes:
    out = b""
    for n, (slot, issuer) in enumerate(spec):
        raw = _block(slot, start_no + n, prev, issuer)
        out += raw
        prev = bc.disk_blocks(raw)[0].hash
    return out


def test_selected_chain_and_fork_point() -> None:
    honest = bc.disk_blocks(_chain([(1, 1), (4, 2), (9, 3), (12, 1), (20, 2)]))
    # The fork shares the first three blocks, then its own pool leads.
    fork_tail = bc.disk_blocks(_chain([(13, 3), (15, 3)], prev=honest[2].hash, start_no=3))
    fork = honest[:3] + fork_tail
    assert bc.shared_prefix(honest, fork) == 3

    # Immutable holds the first two blocks; the VolatileDB the rest, with a
    # leftover copy of an immutable block (garbage collection lags).
    imm = fork[:2]
    assert bc.selected_chain(imm, [fork_tail[1], fork[1], fork[2], fork_tail[0]]) == fork
    assert bc.selected_chain([], list(reversed(fork))) == fork
    with pytest.raises(ValueError, match="two VolatileDB chains"):
        bc.selected_chain(honest[:3], [honest[3], fork_tail[0]])

    ids = {1: "p1", 3: "p3"}
    rec = bc.chain_record("f", (3,), ids, (10, 19), imm, fork, "00", ("honest", honest), 10)
    assert rec["parent"] == "honest" and rec["pool_ids"] == ["p3"]
    assert rec["tip"] == fork[-1].point() and rec["blocks"] == 5
    assert rec["immutable"] == {"blocks": 2, "tip": fork[1].point(), "sha256": "00"}
    assert rec["volatile_blocks"] == 3
    assert rec["fork"] == {
        "requested_slot": 10,
        "point": honest[2].point(),
        "shared_blocks": 3,
        "diverges": True,
        "immutable_diverges": False,
    }
    origin = bc.disk_blocks(_chain([(2, 3)]))
    rec = bc.chain_record("g", (3,), ids, (0, 9), origin, origin, "00", ("honest", honest), 0)
    assert rec["fork"]["point"] is None and rec["fork"]["immutable_diverges"]
    with pytest.raises(ValueError, match="no block"):
        bc.chain_record("e", (3,), ids, (0, 9), [], [], "00")


def test_selected_chain_hash_does_not_depend_on_the_immutable_split(tmp_path: Path) -> None:
    """Background.hs:161-200: how many blocks reached immutable/ is a race; the
    selected chain's hash is the same for every split, the ImmutableDB's is not.
    """
    raw = _chain([(1, 1), (4, 2), (9, 3), (12, 1), (20, 2)])
    items = bc.disk_block_items(raw)
    assert b"".join(data for _, data in items) == raw
    assert [b for b, _ in items] == bc.disk_blocks(raw)
    hashes = set()
    imm_hashes = set()
    for split in (1, 3, 5):
        db = tmp_path / f"db{split}"
        (db / "immutable").mkdir(parents=True)
        (db / "volatile").mkdir()
        (db / "immutable" / "00000.chunk").write_bytes(b"".join(d for _, d in items[:split]))
        # The VolatileDB in any order, with a stale copy of an immutable block.
        vol = [d for _, d in reversed(items[split:])] + [items[0][1]]
        (db / "volatile" / "blocks-0.dat").write_bytes(b"".join(vol))
        chain = bc.chain_of(db)
        hashes.add(bc.selected_chain_sha256(db, chain))
        imm_hashes.add(bc.content_hash(db / "immutable"))
    assert hashes == {hashlib.sha256(raw).hexdigest()}
    assert len(imm_hashes) == 3


def test_immutable_blocks_must_link(tmp_path: Path) -> None:
    imm = tmp_path / "immutable"
    imm.mkdir()
    (imm / "00000.chunk").write_bytes(_chain([(1, 1)]) + _chain([(2, 1)]))
    with pytest.raises(ValueError, match="does not follow"):
        bc.immutable_blocks(imm)


def test_disk_blocks_refuses_a_byron_block() -> None:
    with pytest.raises(ValueError, match="not Shelley-based"):
        bc.disk_blocks(injector.cbor_encode([1, [[[0, 0, None], b""], [], [], {}, []]]))


# --- The whole mode, with stand-ins for the binaries --------------------------

K = 2  # the stand-in ChainDB keeps its last K blocks in the VolatileDB
CHUNK_SLOTS = 40


def _leads(issuer: str, slot: int) -> bool:
    return hashlib.blake2b(f"{issuer}:{slot}".encode(), digest_size=1).digest()[0] < 40


class FakeBinaries:
    """create-env (init_env.py), db-synthesizer and db-analyser, on the files only.

    db-synthesizer: every slot from the tip's + 1 (or 0) for ``--slots``, the
    first credential in file order that "leads" forges; blocks more than K
    deep go to ``immutable/NNNNN.chunk`` (CHUNK_SLOTS slots a chunk), the rest
    to ``volatile/blocks-0.dat``, as a ChainDB leaves them.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        #: Every block forged so far, by hash: a resumed ChainDB's bytes.
        self.forged: dict[str, bytes] = {}

    def __call__(self, *argv: str) -> str:
        self.calls.append(argv)
        if argv[:2] == ("python3", "/opt/devnet/init_env.py"):
            return self.create_env(Path(argv[argv.index("--out") + 1]))
        if argv[0] == "db-synthesizer":
            return self.synth(argv)
        if argv[0] == "db-analyser":
            db = Path(argv[argv.index("--db") + 1])
            blocks = bc.immutable_blocks(db / "immutable")
            return "".join(f"BlockNo {b.block_no}\tSlotNo {b.slot}\n" for b in blocks)
        raise AssertionError(f"unexpected command {argv}")

    @staticmethod
    def create_env(env: Path) -> str:
        for f in FIXTURE_ENV.iterdir():
            shutil.copy(f, env / f.name)
        sg = json.loads((env / "shelley-genesis.json").read_text())
        # init_env.py's record of the env (json.dumps(meta) + newline).
        (env / "devnet.json").write_text(
            json.dumps({"profile": "conway", "system_start": sg["systemStart"]}) + "\n"
        )
        for i in (1, 2, 3):
            shutil.copytree(RESIGN / "keys" / f"pool{i}", env / "pools-keys" / f"pool{i}")
        return ""

    def synth(self, argv: tuple[str, ...]) -> str:
        db = Path(argv[argv.index("--db") + 1])
        n = int(argv[argv.index("--slots") + 1])
        creds = json.loads(Path(argv[argv.index("--bulk-credentials-file") + 1]).read_text())
        issuers = [c[0]["cborHex"] for c in creds]
        if db.exists() and "-a" not in argv:
            raise RuntimeError("already exists. Use -f to overwrite or -a to append.")
        # A ChainDB not created yet reads as the empty chain (no chunk, no file).
        chain = bc.chain_of(db)
        raws = [self.forged[b.hash] for b in chain]
        start = chain[-1].slot + 1 if chain else 0
        prev = chain[-1].hash if chain else None
        block_no = chain[-1].block_no + 1 if chain else 0
        forged = 0
        for slot in range(start, start + n):
            leader = next((i for i in issuers if _leads(i, slot)), None)
            if leader is None:
                continue
            issuer = int(hashlib.blake2b(leader.encode(), digest_size=1).digest()[0])
            raw = _block(slot, block_no, prev, issuer)
            raws.append(raw)
            prev, block_no, forged = bc.disk_blocks(raw)[0].hash, block_no + 1, forged + 1
            self.forged[prev] = raw
        shutil.rmtree(db, ignore_errors=True)
        (db / "immutable").mkdir(parents=True)
        (db / "volatile").mkdir()
        (db / "ledger").mkdir()
        imm, vol = raws[: max(0, len(raws) - K)], raws[max(0, len(raws) - K) :]
        chunks: dict[int, bytes] = {}
        for raw in imm:
            chunks.setdefault(bc.disk_blocks(raw)[0].slot // CHUNK_SLOTS, b"")
            chunks[bc.disk_blocks(raw)[0].slot // CHUNK_SLOTS] += raw
        for c, data in chunks.items():
            (db / "immutable" / f"{c:05d}.chunk").write_bytes(data)
            (db / "immutable" / f"{c:05d}.primary").write_bytes(b"")
        (db / "volatile" / "blocks-0.dat").write_bytes(b"".join(vol))
        return (
            f"--> starting at: SlotNo {start}\n"
            f"--> forged and adopted {forged} blocks; reached SlotNo {start + n}\n"
        )


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeBinaries:
    binaries = FakeBinaries()
    monkeypatch.setattr(bc, "run", binaries)
    monkeypatch.setattr(bc.shutil, "which", lambda name: None)
    return binaries


def test_fresh_mode_end_to_end(tmp_path: Path, fake: FakeBinaries) -> None:
    out = tmp_path / "out"
    argv = [
        "--out", str(out), "--slots", "300", "--end-margin", "5", "--keep-keys",
        "--fork", "sparse:100:3:150",
        "--fork", "pair:200:1,2:180",
        "--fork", "sparse2:100:2:60",
        "--fork", "origin:0:2:120",
        "--image-id", "sha256:" + "ab" * 32,
    ]  # fmt: skip
    before = datetime.now(UTC).timestamp()
    assert bc.main(argv) == 0
    after = datetime.now(UTC).timestamp()
    m = json.loads((out / "chains.json").read_text())

    # The honest chain is forged in segments ending at each fork slot.
    synth = [c for c in fake.calls if c[0] == "db-synthesizer" and "0" not in c]
    # Each chain's tip is read back by a zero-slot append before it is copied.
    checks = [c for c in fake.calls if c[0] == "db-synthesizer" and c[-2:] == ("0", "-a")]
    assert len(checks) == 5
    assert [s["chain"] for s in m["steps"]] == [
        "honest", "honest", "honest", "sparse", "pair", "sparse2", "origin",
    ]  # fmt: skip
    assert len(synth) == len(m["steps"])
    assert [s["mode"] for s in m["steps"]][:3] == ["create", "append", "append"]
    assert m["steps"][-1]["mode"] == "create" and m["steps"][-1]["from_slot"] == 0
    for s in m["steps"]:
        assert s["reached"] == s["from_slot"] + s["slots"]

    # Time: the longest chain (pair, slots 200..379) ends 5 s before the stamp.
    t = m["timing"]
    assert t["chain_end_slot"] == 380 and t["end_margin"] == 5
    assert before <= t["stamped_at"] <= after
    assert t["stamped_at"] - 6 < t["last_slot_end"] <= t["stamped_at"] - 5 + 1e-6
    start = m["system_start"]["byron_start_time"]
    assert bc.utc_seconds(m["system_start"]["shelley_system_start"]) == start
    assert start != m["system_start"]["created_by_create_env"]["byron_start_time"]
    assert t["last_slot_onset"] == pytest.approx(start + 379 * 0.1)
    assert t["historicity_budget_s"] == pytest.approx(133_200 - (t["stamped_at"] - start))
    for era, h in m["genesis"]["hashes"].items():
        assert h["recorded"] == h["blake2b_256"]
        if era in ("Byron", "Shelley"):
            assert h["blake2b_256"] != m["genesis"]["created_by_create_env"][era]["blake2b_256"]
        else:
            assert h == m["genesis"]["created_by_create_env"][era]
    assert m["image_id"] == "sha256:" + "ab" * 32
    assert set(m["binaries"]) == {"cardano-testnet", "cardano-node", "cardano-cli",
                                  "db-synthesizer", "db-analyser"}  # fmt: skip
    assert [p["pool"] for p in m["stake"]["pools"]] == [1, 2, 3]

    chains = {c["name"]: c for c in m["chains"]}
    assert list(chains) == ["honest", "sparse", "pair", "sparse2", "origin"]
    honest_dir = out / "honest"
    honest = bc.chain_of(honest_dir)
    assert chains["honest"]["parent"] is None and "fork" not in chains["honest"]
    assert chains["honest"]["pools"] == [1, 2, 3]
    assert chains["honest"]["pool_ids"] == [_pool_ids()[i] for i in (1, 2, 3)]
    assert chains["honest"]["tip"] == honest[-1].point()
    for name, at, pools in (("sparse", 100, [3]), ("pair", 200, [1, 2]),
                            ("sparse2", 100, [2]), ("origin", 0, [2])):  # fmt: skip
        c = chains[name]
        assert c["parent"] == "honest" and c["pools"] == pools
        assert c["fork"]["requested_slot"] == at
        mine = bc.chain_of(out / name)
        shared = bc.shared_prefix(honest, mine)
        assert c["fork"]["shared_blocks"] == shared
        assert c["fork"]["point"] == (mine[shared - 1].point() if shared else None)
        # The fork shares at least the honest chain's blocks before AT_SLOT.
        assert shared >= sum(1 for b in honest if b.slot < at)
        assert all(b.slot >= at for b in mine[shared:])
        assert c["fork"]["diverges"]
    # Stand-in check: an unsegmented run gives the same honest chain.
    assert [b.slot for b in honest] == [
        s for s in range(300) if any(_leads(i, s) for i in _issuers((1, 2, 3)))
    ]

    for name, c in chains.items():
        d = out / name
        imm = bc.immutable_blocks(d / "immutable")
        assert c["blocks"] == len(bc.chain_of(d)) == c["immutable"]["blocks"] + K
        assert (
            c["immutable"]["sha256"]
            == hashlib.sha256(
                b"".join(f.read_bytes() for f in sorted((d / "immutable").glob("*.chunk")))
            ).hexdigest()
        )
        assert (
            c["selected_sha256"]
            == hashlib.sha256(b"".join(fake.forged[b.hash] for b in bc.chain_of(d))).hexdigest()
        )
        # Every chain directory carries the one shared env, devnet.json restamped.
        for f in (out / "env").iterdir():
            assert (d / "env" / f.name).read_bytes() == f.read_bytes()
        meta = json.loads((d / "env" / "devnet.json").read_text())
        assert meta["system_start"] == m["system_start"]["shelley_system_start"]
        live = injector.live_case_file(d)
        assert [b["hash"] for b in live["chain"]] == [b.hash for b in imm]
        assert live["live"]["system_start"] == start

    assert not (out / "work").exists()
    assert all(f.is_file() for f in (out / "env").iterdir())
    assert sorted(p.name for p in (out / "keys").iterdir()) == ["pool1", "pool2", "pool3"]
    assert sorted(p.name for p in (out / "keys" / "pool1").iterdir()) == sorted(bc.KEPT_KEYS)
    assert not list(out.glob("*.json.tmp")) and not (out / "chain.json").exists()


def _issuers(pools: tuple[int, ...]) -> list[str]:
    return [
        json.loads((RESIGN / "keys" / f"pool{i}" / "opcert.cert").read_text())["cborHex"]
        for i in pools
    ]


def test_fresh_mode_with_system_start_ago(tmp_path: Path, fake: FakeBinaries) -> None:
    out = tmp_path / "out"
    assert bc.main(["--out", str(out), "--slots", "100", "--system-start-ago", "60"]) == 0
    m = json.loads((out / "chains.json").read_text())
    assert [c["name"] for c in m["chains"]] == ["honest"]
    t = m["timing"]
    assert t["stamped_at"] - 61 < m["system_start"]["byron_start_time"] <= t["stamped_at"] - 60


def test_fresh_mode_refuses_a_future_or_historic_chain(tmp_path: Path, fake: FakeBinaries) -> None:
    with pytest.raises(RuntimeError, match="from now"):
        bc.main(["--out", str(tmp_path / "a"), "--slots", "1000", "--system-start-ago", "50"])
    with pytest.raises(RuntimeError, match="historicity cutoff"):
        bc.main(["--out", str(tmp_path / "b"), "--slots", "10", "--system-start-ago", "200000"])
    # Both failures still remove the keys create-env wrote.
    for d in ("a", "b"):
        assert all(f.is_file() for f in (tmp_path / d / "env").iterdir())


def test_fresh_mode_refuses_bad_forks_before_forging(tmp_path: Path, fake: FakeBinaries) -> None:
    with pytest.raises(SystemExit):
        bc.main(["--out", str(tmp_path / "a"), "--slots", "100", "--fork", "x:100:1:5"])
    with pytest.raises(ValueError, match="the env has"):
        bc.main(["--out", str(tmp_path / "b"), "--slots", "100", "--fork", "x:10:4:5"])
    assert not [c for c in fake.calls if c[0] == "db-synthesizer"]


def test_fresh_mode_checks_the_tip_haskell_reads(
    tmp_path: Path, fake: FakeBinaries, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lying(*argv: str) -> str:
        log = fake(*argv)
        if argv[0] == "db-synthesizer" and argv[-2:] == ("0", "-a"):
            return re.sub(r"SlotNo (\d+)", lambda m: f"SlotNo {int(m.group(1)) + 1}", log)
        return log

    monkeypatch.setattr(bc, "run", lying)
    with pytest.raises(RuntimeError, match="the ChainDB's tip is not"):
        bc.main(["--out", str(tmp_path / "out"), "--slots", "100", "--end-margin", "1"])


def test_without_the_new_flags_nothing_changes(tmp_path: Path, fake: FakeBinaries) -> None:
    """The battery's live step: ``--out /live --no-snapshots --slots N`` (injector.sh)."""
    out = tmp_path / "live"
    assert bc.main(["--out", str(out), "--no-snapshots", "--slots", "200"]) == 0
    (synth,) = [c for c in fake.calls if c[0] == "db-synthesizer"]
    assert "-a" not in synth and synth[synth.index("--slots") + 1] == "200"
    assert sorted(p.name for p in out.iterdir()) == ["chain.json", "env", "immutable", "snapshot"]
    meta = json.loads((out / "chain.json").read_text())
    imm = bc.immutable_blocks(out / "immutable")
    assert meta["blocks"] == [{"slot": b.slot, "block_no": b.block_no} for b in imm]
    # create-env's start time and hashes are left as they were.
    assert bc.start_times(out / "env") == bc.start_times(FIXTURE_ENV)
    assert (out / "env" / "configuration.yaml").read_bytes() == (
        FIXTURE_ENV / "configuration.yaml"
    ).read_bytes()
    assert injector.live_case_file(out)["chain"]


@pytest.mark.parametrize("extra", [["--image-id", "x"], ["--allow-historic"]])
def test_fresh_only_flags_need_the_mode(
    tmp_path: Path, fake: FakeBinaries, extra: list[str]
) -> None:
    with pytest.raises(SystemExit):
        bc.main(["--out", str(tmp_path), *extra])
    assert not fake.calls


def test_battery_step_invocation_is_unchanged() -> None:
    step = (ROOT / "infra/devnet/scripts/battery_steps/injector.sh").read_text()
    assert re.search(r"/scripts/block_chain\.py --out /live --no-snapshots \\\s+--slots", step)
