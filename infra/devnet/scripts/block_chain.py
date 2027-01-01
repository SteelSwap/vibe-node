#!/usr/bin/env python3
"""A real 11.2.4 ImmutableDB and ledger snapshots along it (m7.0.11a, block differential).

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
python3; infra/devnet/Dockerfile.init), standard library only, with no network
and no image build::

    docker run --rm --network none --user "$(id -u):$(id -g)" -e HOME=/tmp \\
        -v "$PWD/infra/devnet/scripts:/scripts:ro" -v "$OUT:/out" \\
        vibe-devnet-init:11.2.4 python3 /scripts/block_chain.py --out /out

It runs ``cardano-testnet create-env`` with the devnet's ``conway`` profile
(/opt/devnet/init_env.py), forges ``CHAIN_SLOTS`` slots with ``db-synthesizer``
and the three pools' credentials (Cardano/Tools/DBSynthesizer of
ouroboros-consensus 88ae3dbc: it forges every slot a pool leads, through the
node's own forging and ChainDB code), lists the blocks (``db-analyser
--show-slot-block-no``) and stores the ledger (``db-analyser --store-ledger``,
Cardano/Tools/DBAnalyser/Analysis.hs:431-500: the snapshot is taken after the
first block at or after the slot) after the first block and after the last
block at or before each slot in ``CHECKPOINTS``, so consecutive snapshots are
an epoch boundary or more apart.

The prepared-chain injector's live cases (M7.3.8i, VNODE-805) run it at the
battery step's start with ``--slots`` (an hour of slots ahead) and
``--no-snapshots``: ``create-env`` stamps a fresh ``systemStart``, so the
chain's slots are the wall clock's from that moment, and the injector replays
the blocks as their slots arrive (``vibe.tools.devnet.injector``, "Live
cases"). That run keeps no keys and takes no snapshot.

``--slots-per-kes-period N`` and ``--max-kes-evolutions N`` go to
``init_env.py`` (its KES knobs, M7.3.10: patched into the Shelley genesis,
with the node's own refusals), and so does ``--active-slots-coeff F``
(create-env's own). They apply to the one-chain mode only; the fresh-chain
mode below refuses them. M7.3.9d's KES-end case (VNODE-683) forges with
``--slots-per-kes-period 20 --max-kes-evolutions 4 --active-slots-coeff 0.5
--slots 80``: db-synthesizer forges slots 0-79 (``runForge``,
Cardano/Tools/DBSynthesizer/Forging.hs:109-149, one slot per step from the
first): KES periods 0-3, the four that opcerts starting at period 0 allow,
so it never forges past their end. The coefficient is 0.5 because only the
ImmutableDB is kept and the last k = 5 blocks stay in the VolatileDB: at the
profile's 0.05, 80 slots hold about 4 blocks and the ImmutableDB none (the
first live run, M7.3.9d). The injector's ``live-cases`` then adds
``kes_period_past_max`` at slot 80, the first slot of KES period 4.

Output in ``--out``: ``env/`` (configuration and genesis files; the keys are
removed), ``immutable/`` (the chain's ImmutableDB: chunk, primary and
secondary index files, as db-synthesizer wrote them), ``snapshot/<slot>_db-analyser``
for each checkpoint, and ``chain.json`` (the blocks' slots and numbers and the
snapshots). ``python -m vibe.tools.oracle.block_vectors --run <out>`` replays the
chain through the ledger oracle's ``apply_block``, checks it against the
snapshots (the Haskell-vs-Haskell control) and freezes the block verdicts.

Fresh chains and forks (M7.0.16b, VNODE-802). ``--end-margin SECONDS`` (or
``--system-start-ago SECONDS``), ``--fork NAME:AT_SLOT:POOLS:SLOTS`` and
``--image-id ID`` switch to a second mode for the scheduled injector: chains
whose last slot ends just before the moment they are forged, so a victim in
Genesis mode sees no header past the ChainSync historicity cutoff
(``HISTORICITY_CUTOFF_S``) and none in the future. A frozen chain cannot be
moved in time: the Praos initial nonce is the Shelley genesis file's hash
(``genesisHashToPraosNonce``, cardano-node
cardano-node/src/Cardano/Node/Protocol/Cardano.hs:188-189 and
Protocol/Shelley.hs:99-100; db-synthesizer's ``mkInitialNonce``,
ouroboros-consensus Cardano/Tools/Config.hs:154-158), so a new ``systemStart``
changes every leader check. The mode therefore re-forges:

1. ``create-env`` (as above; cardano-testnet stamps now + 15 s,
   ``startTimeOffsetSeconds``, cardano-testnet
   src/Testnet/Components/Configuration.hs:82-95 and 159-175).
2. Both start times move to ``now - ago`` (``system_start``): the Byron
   ``startTime`` and the Shelley ``systemStart``, whole seconds and equal,
   because the HFC takes one ``SystemStart`` for every era
   (``getSameConfigValue``, ouroboros-consensus
   HardFork/Combinator/Node.hs:35-56; Byron's is ``gdStartTime``,
   Byron/Node.hs:292-295; Shelley's ``shelleySystemStart``,
   Shelley/Node/Common.hs:93-94). The configuration's ``ByronGenesisHash``
   (Blake2b-256 of the canonical-JSON rendering, cardano-ledger
   Cardano/Chain/Genesis/Data.hs:164-181) and ``ShelleyGenesisHash``
   (Blake2b-256 of the file bytes) are recomputed; the Alonzo and Conway
   genesis carry no time and keep their hashes. The hashes create-env wrote
   are checked against this script's hashers first, on every run.
3. db-synthesizer forges the honest chain with every pool. A fork point F
   is a copy of the honest ChainDB after slots 0..F-1, and the fork appends
   with a subset of the pools (``-a``, OpenAppend: it resumes at the tip's
   slot + 1, Cardano/Tools/DBSynthesizer/Run.hs:207-215). The honest chain
   is forged in segments that stop at each fork slot, so every fork's prefix
   is the honest chain's own ChainDB, not a truncated copy. A pool set leads
   different slots, so the fork leaves the honest chain at its first block
   that differs; the manifest records that actual fork point.

Output: ``<out>/<name>/{env,immutable,volatile}`` for the honest chain
(``honest``) and each fork, ``env/`` the one shared genesis and configuration
(``vibe.tools.devnet.injector.live_case_file`` reads a chain directory
unchanged), and ``<out>/chains.json`` (``build_manifest``). No ledger
snapshot is taken in this mode.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from typing import Any

CHAIN_SLOTS = 2000
#: The devnet-init image's environment generator (infra/devnet/scripts/init_env.py).
INIT_ENV = "/opt/devnet/init_env.py"
CHECKPOINTS = (700, 1300)
#: The files of ``pools-keys/pool<i>`` that ``--keep-keys`` keeps.
KEPT_KEYS = (
    "cold.skey",
    "cold.vkey",
    "kes.skey",
    "kes.vkey",
    "opcert.cert",
    "opcert.counter",
    "vrf.skey",
    "vrf.vkey",
)


def run(*argv: str) -> str:
    r = subprocess.run(argv, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(argv)} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout + r.stderr


def store_ledger(db: Path, config: Path, slot: int, out: Path) -> str:
    """``db-analyser --store-ledger SLOT`` on a copy of ``db``; returns the snapshot's name."""
    work = out / "analyser-db"
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(db, work)
    for sub in ("volatile", "ledger", "lsm"):
        shutil.rmtree(work / sub, ignore_errors=True)
    r = run("db-analyser", "--db", str(work), "--config", str(config),
            "--store-ledger", str(slot))  # fmt: skip
    m = re.search(r"Snapshot stored at SlotNo (\d+)", r)
    if not m or int(m.group(1)) != slot:
        raise RuntimeError(f"db-analyser did not store a snapshot at {slot}:\n{r}")
    name = f"{slot}_db-analyser"
    shutil.copytree(work / "ledger" / name, out / "snapshot" / name)
    shutil.rmtree(work)
    return name


# --- Fresh chains and forks (M7.0.16b) -----------------------------------------

#: Genesis mode's ChainSync historicity cutoff, in seconds: mainnet's Shelley
#: stability window (3k/f slots at one second each) plus an hour
#: (``gcHistoricityCutoff``, ouroboros-consensus-diffusion
#: Ouroboros/Consensus/Node/Genesis.hs:148-151). A MsgAwaitReply whose
#: candidate tip, or a MsgRollBackward whose oldest rewound header, is older
#: than this when it arrives is a ``HistoricityException``
#: (ChainSync/Client/HistoricityCheck.hs:46-89).
HISTORICITY_CUTOFF_S = 3 * 2160 * 20 + 3600
#: ``defaultClockSkew`` (ChainSync/Client/InFutureCheck.hs:203-207).
CLOCK_SKEW_S = 2
#: The honest chain's directory and name in the manifest.
HONEST = "honest"
#: Names a fork cannot take: the other entries of ``--out``.
RESERVED = frozenset({HONEST, "env", "keys", "work", "snapshot", "immutable", "chains.json"})
_FORK_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
#: The era names of the configuration's ``<Era>GenesisFile``/``<Era>GenesisHash`` keys.
GENESIS_ERAS = ("Byron", "Shelley", "Alonzo", "Conway", "Dijkstra")
#: How each binary reports its version. db-synthesizer has no version option
#: (``parseCommandLine``'s ``Opt.info parserCommandLine mempty``,
#: ouroboros-consensus-cardano app/DBSynthesizer/Parsers.hs:19-24), and neither
#: has db-analyser (``getCmdLine``'s ``info (parseCmdLine <**> helper)``: only
#: ``--help``, whose footer names the consensus commit, ouroboros-consensus
#: 88ae3dbc ouroboros-consensus-cardano app/db-analyser.hs:29-40;
#: app/DBAnalyser/Parsers.hs:22-23 has no version flag), so both are identified
#: by their file's SHA-256 only, like every other binary.
VERSION_ARGS: dict[str, tuple[str, ...] | None] = {
    "cardano-testnet": ("version",),
    "cardano-node": ("--version",),
    "cardano-cli": ("--version",),
    "db-synthesizer": None,
    "db-analyser": None,
}


def blake2b_256(data: bytes) -> str:
    """Blake2b-256, hex: the Shelley-based genesis hashes (of the file bytes)."""
    return hashlib.blake2b(data, digest_size=32).hexdigest()


def _canonical_int(text: str) -> int:
    """canonical-json's ``p_number``: ``-``? then 1-9 and at most 14 more digits, or ``0``."""
    digits = text.removeprefix("-")
    if (digits.startswith("0") and text != "0") or len(digits) > 15:
        raise ValueError(f"not a canonical-JSON integer: {text}")
    return int(text)


def _not_canonical(text: str) -> Any:
    raise ValueError(f"canonical JSON has only integers: {text}")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        # canonical-json keeps duplicates and renders them all; refuse instead.
        raise ValueError(f"duplicate object keys: {sorted(keys)}")
    return dict(pairs)


def parse_canonical_json(data: bytes) -> Any:
    """Parse a Byron genesis the way canonical-json's ``parseCanonicalJSON`` reads it.

    The file is read byte by byte (each byte one Latin-1 character), so
    sorting keys as Python strings sorts them by byte, as Haskell's ``String``
    order does. Where canonical-json's grammar departs from JSON this refuses
    rather than guess: any backslash (canonical-json knows only ``\\"`` and
    ``\\\\``), a fraction or exponent, ``-0`` or more than 15 digits, a
    duplicate key, raw control characters, and anything after the value. The
    genesis files cardano-testnet writes use none of them.
    """
    if b"\\" in data:
        raise ValueError("escape sequences are not supported")
    return json.loads(
        data.decode("latin-1"),
        parse_int=_canonical_int,
        parse_float=_not_canonical,
        parse_constant=_not_canonical,
        object_pairs_hook=_unique_keys,
    )


def render_canonical_json(value: Any) -> bytes:
    """canonical-json's ``renderCanonicalJSON``: no whitespace, object keys sorted,
    only ``"`` and ``\\`` escaped, integers in decimal, characters back as bytes.
    """

    def go(v: Any) -> str:
        if v is None:
            return "null"
        if v is True:
            return "true"
        if v is False:
            return "false"
        if isinstance(v, int):
            return str(v)
        if isinstance(v, str):
            return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
        if isinstance(v, list):
            return "[" + ",".join(go(x) for x in v) + "]"
        if isinstance(v, dict):
            return "{" + ",".join(go(k) + ":" + go(v[k]) for k in sorted(v)) + "}"
        raise TypeError(f"not a canonical-JSON value: {v!r}")

    return go(value).encode("latin-1")


def byron_genesis_hash(data: bytes) -> str:
    """The configuration's ``ByronGenesisHash``: ``hashRaw (renderCanonicalJSON json)``
    (``readGenesisData``, cardano-ledger eras/byron/ledger/impl/src/Cardano/Chain/Genesis/Data.hs:164-181).
    """
    return blake2b_256(render_canonical_json(parse_canonical_json(data)))


def _protocol(cfg: dict[str, Any]) -> dict[str, Any]:
    """The genesis keys of a configuration: v2 ``Configuration.Protocol``, or the legacy top level."""
    return cfg.get("Configuration", {}).get("Protocol", cfg)


def genesis_hashes(env: Path, config: str = "configuration.yaml") -> dict[str, dict[str, Any]]:
    """Each genesis the configuration names: its file, the hash it records, the file's hash now."""
    proto = _protocol(json.loads((env / config).read_text()))
    out: dict[str, dict[str, Any]] = {}
    for era in GENESIS_ERAS:
        name = proto.get(f"{era}GenesisFile")
        if name is None:
            continue
        data = (env / name).read_bytes()
        out[era] = {
            "file": name,
            "recorded": proto.get(f"{era}GenesisHash"),
            "blake2b_256": byron_genesis_hash(data) if era == "Byron" else blake2b_256(data),
        }
    return out


def check_genesis_hashes(
    env: Path, config: str = "configuration.yaml"
) -> dict[str, dict[str, Any]]:
    """:func:`genesis_hashes`, raising unless every recorded hash is the file's."""
    hashes = genesis_hashes(env, config)
    bad = {e: h for e, h in hashes.items() if h["recorded"] != h["blake2b_256"]}
    if bad:
        raise RuntimeError(f"{env}: genesis hashes differ from the configuration: {bad}")
    return hashes


def iso_utc(seconds: int) -> str:
    """A POSIX time as the Shelley genesis writes ``systemStart``."""
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_seconds(iso: str) -> int:
    """The POSIX seconds of a whole-second ``systemStart``."""
    return int(datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp())


def system_start(
    now: float,
    end_slot: int,
    slot_length: float,
    *,
    end_margin: float | None = None,
    ago: float | None = None,
) -> int:
    """The POSIX second at which slot 0 starts.

    The chains cover slots ``0 .. end_slot - 1``. With ``end_margin`` the last
    slot ends ``end_margin`` seconds before ``now`` (``ago = end_slot *
    slot_length + end_margin``); ``ago`` gives the distance directly. The start
    is rounded down to a whole second, so the chain lands at most one second
    earlier than asked, never later: the Byron ``startTime`` is whole POSIX
    seconds (a canonical-JSON integer, Genesis/Data.hs:95) and must equal the
    Shelley ``systemStart`` (one ``SystemStart`` across the HFC,
    HardFork/Combinator/Node.hs:35-56).
    """
    if (end_margin is None) == (ago is None):
        raise ValueError("give exactly one of end_margin and ago")
    if ago is None:
        assert end_margin is not None
        if end_margin < 0:
            raise ValueError(
                f"end margin {end_margin} is negative: the chain would end in the future"
            )
        span = end_slot * Fraction(str(slot_length)) + Fraction(str(end_margin))
    else:
        if ago <= 0:
            raise ValueError(f"system start {ago} s ago is not in the past")
        span = Fraction(str(ago))
    return math.floor(Fraction(now) - span)


def _sub_once(text: str, pattern: str, repl: str, what: str) -> str:
    new, n = re.subn(pattern, repl, text)
    if n != 1:
        raise RuntimeError(f"{what}: expected one match of {pattern!r}, found {n}")
    return new


def restamp_env(env: Path, start: int) -> None:
    """Move both genesis start times to ``start`` and rewrite the two hashes.

    Edits the files in place, textually, so every other byte stays create-env's.
    ``devnet.json`` (init_env.py's record of the env, which copies the Shelley
    ``systemStart`` into ``system_start``) gets the new start too, when it is
    there, so no file of the env still names create-env's time.
    """
    cfg_path = env / "configuration.yaml"
    proto = _protocol(json.loads(cfg_path.read_text()))
    byron = env / proto["ByronGenesisFile"]
    shelley = env / proto["ShelleyGenesisFile"]

    def edit(path: Path, pattern: str, repl: str) -> None:
        text = path.read_bytes().decode("latin-1")
        path.write_bytes(_sub_once(text, pattern, repl, str(path)).encode("latin-1"))

    edit(byron, r'("startTime"\s*:\s*)-?\d+', rf"\g<1>{start}")
    edit(shelley, r'("systemStart"\s*:\s*")[^"]*(")', rf"\g<1>{iso_utc(start)}\g<2>")
    meta = env / "devnet.json"
    if meta.is_file():
        edit(meta, r'("system_start"\s*:\s*")[^"]*(")', rf"\g<1>{iso_utc(start)}\g<2>")
    for era, path in (("Byron", byron), ("Shelley", shelley)):
        data = path.read_bytes()
        h = byron_genesis_hash(data) if era == "Byron" else blake2b_256(data)
        edit(cfg_path, rf'("{era}GenesisHash"\s*:\s*")[0-9a-f]{{64}}(")', rf"\g<1>{h}\g<2>")


def start_times(env: Path, config: str = "configuration.yaml") -> dict[str, Any]:
    """Both genesis forms of the start time."""
    proto = _protocol(json.loads((env / config).read_text()))
    byron = json.loads((env / proto["ByronGenesisFile"]).read_text())
    shelley = json.loads((env / proto["ShelleyGenesisFile"]).read_text())
    return {"shelley_system_start": shelley["systemStart"], "byron_start_time": byron["startTime"]}


@dataclass(frozen=True)
class ForkSpec:
    """``--fork NAME:AT_SLOT:POOLS:SLOTS``: from the honest chain after slots
    ``0 .. AT_SLOT - 1``, forge slots up to ``AT_SLOT + SLOTS - 1`` with POOLS.
    """

    name: str
    at_slot: int
    pools: tuple[int, ...]
    slots: int

    @property
    def end_slot(self) -> int:
        """One past the fork's last forged slot."""
        return self.at_slot + self.slots


def parse_fork(text: str) -> ForkSpec:
    """``NAME:AT_SLOT:POOLS:SLOTS`` (``sparse:1200:3:800``) as an argparse type."""
    parts = text.split(":")
    if len(parts) != 4:
        raise argparse.ArgumentTypeError(f"expected NAME:AT_SLOT:POOLS:SLOTS: {text!r}")
    name, at, pools, slots = parts
    if not _FORK_NAME.match(name) or name in RESERVED:
        raise argparse.ArgumentTypeError(f"bad fork name {name!r} (reserved: {sorted(RESERVED)})")
    try:
        at_slot, n = int(at), int(slots)
        pool_ids = tuple(sorted({int(p) for p in pools.split(",")}))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"AT_SLOT, POOLS and SLOTS are integers: {text!r}"
        ) from None
    if at_slot < 0 or n <= 0 or not pool_ids or min(pool_ids) < 1:
        raise argparse.ArgumentTypeError(
            f"AT_SLOT >= 0, SLOTS > 0, POOLS pool numbers from 1: {text!r}"
        )
    return ForkSpec(name, at_slot, pool_ids, n)


def check_forks(forks: list[ForkSpec], honest_slots: int, pools: set[int] | None) -> None:
    """Raise ``ValueError`` unless the forks fit the honest chain and the pools."""
    names = [f.name for f in forks]
    if len(set(names)) != len(names):
        raise ValueError(f"fork names repeat: {names}")
    for f in forks:
        if f.at_slot >= honest_slots:
            raise ValueError(
                f"fork {f.name} at slot {f.at_slot}: the honest chain has slots 0..{honest_slots - 1}"
            )
        if pools is not None and not set(f.pools) <= pools:
            raise ValueError(f"fork {f.name}: pools {list(f.pools)}, the env has {sorted(pools)}")


def pool_id(cold_vkey: Path) -> str:
    """A pool's ``KeyHash StakePool``: Blake2b-224 of its cold verification key
    (``hashKey``, ``ADDRHASH``; cardano-ledger-core Cardano/Ledger/Keys/Internal.hs:132, 158-159).
    """
    raw = bytes.fromhex(json.loads(cold_vkey.read_text())["cborHex"])
    if raw[:2] != b"\x58\x20" or len(raw) != 34:
        raise ValueError(f"{cold_vkey}: not a CBOR 32-byte key")
    return hashlib.blake2b(raw[2:], digest_size=28).hexdigest()


def _injected(sg: dict[str, Any], top: Any, key: str) -> dict[str, Any]:
    """A genesis map from the top level and from ``extraConfig``'s embedded injection.

    ``ShelleyExtraConfig`` (cardano-ledger eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:213-260)
    holds ``initialFunds``, ``stakePools`` and ``stakeCredentials`` as
    ``InjectionData`` (Genesis.hs:796-803); cardano-testnet 11.2.4 embeds them
    (``{"data": {...}}``). A file injection is refused: its data is elsewhere.
    """
    out = dict(top or {})
    inj = (sg.get("extraConfig") or {}).get(key)
    if inj:
        if "data" not in inj:
            raise ValueError(f"extraConfig.{key} is not embedded: {sorted(inj)}")
        out.update(inj["data"])
    return out


def genesis_stake(sg: dict[str, Any], pool_ids: dict[int, str]) -> dict[str, Any]:
    """The stake distribution create-env wrote into the Shelley genesis.

    Each genesis pool with its parameters and the funds of the base addresses
    (CIP-19 header types 0-3: header, 28-byte payment part, 28-byte stake
    part) whose stake credential delegates to it; ``pool`` is the
    ``pools-keys/pool<i>`` number whose cold key hashes to the pool ID.
    """
    staking = sg.get("staking") or {}
    pools = _injected(sg, staking.get("pools"), "stakePools")
    delegs = _injected(sg, staking.get("stake"), "stakeCredentials")
    funds = _injected(sg, sg.get("initialFunds"), "initialFunds")
    by_id = {pid: i for i, pid in pool_ids.items()}
    stake: dict[str, int] = dict.fromkeys(pools, 0)
    count: dict[str, int] = dict.fromkeys(pools, 0)
    total = delegated = 0
    for addr, coin in funds.items():
        coin = int(coin)
        total += coin
        raw = bytes.fromhex(addr)
        if raw and raw[0] >> 4 <= 3 and len(raw) == 57:
            target = delegs.get(raw[29:].hex())
            if target in stake:
                stake[target] += coin
                count[target] += 1
                delegated += coin
    return {
        "total_initial_funds": total,
        "delegated": delegated,
        "pools": [
            {
                "pool": by_id.get(pid),
                "pool_id": pid,
                "vrf": params.get("vrf"),
                "pledge": params.get("pledge"),
                "cost": params.get("cost"),
                "margin": params.get("margin"),
                "delegators": count[pid],
                "delegated_lovelace": stake[pid],
                "share_of_delegated": stake[pid] / delegated if delegated else None,
            }
            for pid, params in sorted(pools.items(), key=lambda kv: (by_id.get(kv[0]) or 0, kv[0]))
        ],
    }


@dataclass(frozen=True)
class ChainBlock:
    """A block of a ChainDB file: its header's slot, number, hash and parent hash."""

    slot: int
    block_no: int
    hash: str
    prev: str | None

    def point(self) -> dict[str, Any]:
        return {"slot": self.slot, "block_no": self.block_no, "hash": self.hash}


def _cbor_head(buf: bytes, off: int) -> tuple[int, int | None, int]:
    """A CBOR item head: (major type, argument or None if indefinite, offset after)."""
    ib = buf[off]
    major, ai = ib >> 5, ib & 0x1F
    if ai < 24:
        return major, ai, off + 1
    if ai == 31:
        return major, None, off + 1
    n = {24: 1, 25: 2, 26: 4, 27: 8}.get(ai)
    if n is None:
        raise ValueError(f"reserved CBOR additional info {ai} at byte {off}")
    return major, int.from_bytes(buf[off + 1 : off + 1 + n], "big"), off + 1 + n


def _cbor_skip(buf: bytes, off: int) -> int:
    """The offset just past the CBOR item at ``off``."""
    major, arg, off = _cbor_head(buf, off)
    if major in (0, 1) or (major == 7 and arg is not None):
        return off  # integers, simple values and floats: the head is the item
    if arg is None:  # indefinite: items (or chunks) up to the break byte
        while buf[off] != 0xFF:
            off = _cbor_skip(buf, off)
        return off + 1
    if major in (2, 3):
        return off + arg
    if major == 6:
        return _cbor_skip(buf, off)
    for _ in range(arg * (2 if major == 5 else 1)):
        off = _cbor_skip(buf, off)
    return off


def disk_blocks(data: bytes) -> list[ChainBlock]:
    """The blocks of an ImmutableDB chunk or a VolatileDB file, back to back
    (:func:`disk_block_items` without the bytes).
    """
    return [b for b, _ in disk_block_items(data)]


def disk_block_items(data: bytes) -> list[tuple[ChainBlock, bytes]]:
    """The blocks of an ImmutableDB chunk or a VolatileDB file, back to back,
    each with its bytes as stored.

    Each is a Cardano disk block ``[era index, [header, bodies, witnesses,
    aux, invalid]]`` of a Shelley-based era; the header ``[header body,
    signature]`` starts with block number, slot and previous hash, and the
    block's hash is the header's Blake2b-256. The same reading as
    ``vibe.tools.devnet.injector.chunk_blocks``, kept here because the toolbox
    image has no vibe packages.
    """
    out: list[tuple[ChainBlock, bytes]] = []
    off = 0
    while off < len(data):
        end = _cbor_skip(data, off)
        major, n, p = _cbor_head(data, off)
        if major != 4 or n != 2:
            raise ValueError(f"byte {off}: not a [era, block] pair")
        _, era, p = _cbor_head(data, p)
        if era is None or era < 2:
            raise ValueError(f"byte {off}: era index {era} is not Shelley-based")
        _, _, p = _cbor_head(data, p)  # the block's array head
        header_end = _cbor_skip(data, p)
        header = data[p:header_end]
        _, _, q = _cbor_head(data, p)  # [header body, signature]
        _, _, q = _cbor_head(data, q)  # header body
        _, block_no, q = _cbor_head(data, q)
        _, slot, q = _cbor_head(data, q)
        if data[q] == 0xF6:
            prev = None
        else:
            major, size, q = _cbor_head(data, q)
            if major != 2 or size != 32:
                raise ValueError(f"byte {off}: the previous hash is not 32 bytes")
            prev = data[q : q + 32].hex()
        assert block_no is not None and slot is not None
        out.append((ChainBlock(slot, block_no, blake2b_256(header), prev), data[off:end]))
        off = end
    return out


def _numbered(directory: Path, glob: str) -> list[Path]:
    def key(p: Path) -> int:
        return int(re.sub(r"\D", "", p.stem) or "0")

    return sorted(directory.glob(glob), key=key) if directory.is_dir() else []


def immutable_blocks(immutable: Path) -> list[ChainBlock]:
    """The ImmutableDB's chain, chunk by chunk, checked to link up."""
    blocks = [b for c in _numbered(immutable, "*.chunk") for b in disk_blocks(c.read_bytes())]
    for a, b in zip(blocks, blocks[1:]):
        if b.prev != a.hash:
            raise ValueError(f"{immutable}: block {b.hash} does not follow {a.hash}")
    return blocks


def selected_chain(immutable: list[ChainBlock], volatile: list[ChainBlock]) -> list[ChainBlock]:
    """The immutable chain extended by the longest VolatileDB path from its tip.

    db-synthesizer forges one chain, so the path is unique; the ChainDB copies
    a block to the ImmutableDB only once ``k`` blocks follow it, and in the
    background (``copyToImmutableDB``, ouroboros-consensus
    Storage/ChainDB/Impl/Background.hs:161-200), so the last blocks stay in
    the VolatileDB.
    """
    children: dict[str | None, list[ChainBlock]] = {}
    for b in {b.hash: b for b in volatile}.values():
        children.setdefault(b.prev, []).append(b)

    def longest(parent: str | None) -> list[ChainBlock]:
        paths = [[c, *longest(c.hash)] for c in children.get(parent, [])]
        if not paths:
            return []
        best = max(len(p) for p in paths)
        top = [p for p in paths if len(p) == best]
        if len(top) > 1:
            raise ValueError(f"two VolatileDB chains of {best} blocks after {parent}")
        return top[0]

    return [*immutable, *longest(immutable[-1].hash if immutable else None)]


def content_hash(immutable: Path) -> str:
    """SHA-256 of the ImmutableDB's chunk files concatenated in chunk order."""
    h = hashlib.sha256()
    for chunk in _numbered(immutable, "*.chunk"):
        h.update(chunk.read_bytes())
    return h.hexdigest()


def selected_chain_sha256(db: Path, chain: list[ChainBlock]) -> str:
    """SHA-256 of the selected chain ``chain`` of ChainDB ``db``: each block's
    bytes as stored, in chain order, whichever of ``immutable/`` and
    ``volatile/`` holds it.

    Where a chain's blocks sit is not a property of the chain: the ChainDB
    copies blocks to the ImmutableDB in the background, ``k`` behind the tip
    (``copyToImmutableDB``, ouroboros-consensus 88ae3dbc
    Storage/ChainDB/Impl/Background.hs:161-200), so how many have moved when
    db-synthesizer closes it is a race. Both databases store a block as its
    ``encodeDisk`` bytes (Storage/ImmutableDB/Impl.hs:569,
    Storage/VolatileDB/Impl.hs:396), so this hash is the same for any split;
    :func:`content_hash` of the ImmutableDB alone is not.
    """
    stored: dict[str, bytes] = {}
    files = [*_numbered(db / "immutable", "*.chunk"), *_numbered(db / "volatile", "blocks-*.dat")]
    for f in files:
        for b, data in disk_block_items(f.read_bytes()):
            stored.setdefault(b.hash, data)
    h = hashlib.sha256()
    for b in chain:
        h.update(stored[b.hash])
    return h.hexdigest()


def shared_prefix(a: list[ChainBlock], b: list[ChainBlock]) -> int:
    """How many leading blocks two chains share."""
    n = 0
    for x, y in zip(a, b):
        if x.hash != y.hash:
            break
        n += 1
    return n


def chain_record(
    name: str,
    pools: tuple[int, ...],
    pool_ids: dict[int, str],
    slots: tuple[int, int],
    immutable: list[ChainBlock],
    full: list[ChainBlock],
    sha256: str,
    parent: tuple[str, list[ChainBlock]] | None = None,
    at_slot: int | None = None,
    selected_sha256: str | None = None,
) -> dict[str, Any]:
    """One chain's manifest entry; ``parent`` is the chain it forks from.

    ``sha256`` is the ImmutableDB's chunk files' (:func:`content_hash`),
    ``selected_sha256`` the selected chain's blocks' (:func:`selected_chain_sha256`).
    """
    if not full:
        raise ValueError(f"chain {name}: no block was forged")
    rec: dict[str, Any] = {
        "name": name,
        "parent": None,
        "pools": list(pools),
        "pool_ids": [pool_ids.get(i) for i in pools],
        "slots": list(slots),
        "tip": full[-1].point(),
        "blocks": len(full),
        "selected_sha256": selected_sha256,
        "immutable": {
            "blocks": len(immutable),
            "tip": immutable[-1].point() if immutable else None,
            "sha256": sha256,
        },
        "volatile_blocks": len(full) - len(immutable),
    }
    if parent is not None:
        parent_name, parent_chain = parent
        shared = shared_prefix(parent_chain, full)
        served = shared_prefix(parent_chain, immutable)
        rec["parent"] = parent_name
        rec["fork"] = {
            "requested_slot": at_slot,
            # The last shared block; None is Origin (no block in common).
            "point": full[shared - 1].point() if shared else None,
            "shared_blocks": shared,
            "diverges": shared < len(full),
            "immutable_diverges": served < len(immutable),
        }
    return rec


def binary_facts() -> dict[str, Any]:
    """Each binary the run uses: its path, SHA-256 and version output."""
    facts: dict[str, Any] = {}
    for name, version_args in VERSION_ARGS.items():
        path = shutil.which(name)
        entry: dict[str, Any] = {"path": path, "sha256": None, "version": None}
        if path:
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            entry["sha256"] = h.hexdigest()
            if version_args is not None:
                r = subprocess.run([path, *version_args], capture_output=True, text=True,
                                   check=False, timeout=60)  # fmt: skip
                if r.returncode == 0:
                    entry["version"] = (r.stdout + r.stderr).strip()
        facts[name] = entry
    return facts


def creds_for(env: Path, pools: tuple[int, ...], path: Path) -> Path:
    """A ``--bulk-credentials-file`` with ``pools``' opcert, VRF and KES keys."""
    creds = []
    for i in pools:
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    path.write_text(json.dumps(creds))
    return path


def chain_of(db: Path) -> list[ChainBlock]:
    """A ChainDB's selected chain (ImmutableDB plus VolatileDB).

    The VolatileDB's files are ``volatile/blocks-<n>.dat`` (``filePath``,
    ouroboros-consensus Storage/VolatileDB/Impl/Util.hs:74), blocks back to back.
    """
    vol = [
        b for f in _numbered(db / "volatile", "blocks-*.dat") for b in disk_blocks(f.read_bytes())
    ]
    return selected_chain(immutable_blocks(db / "immutable"), vol)


def synthesize(
    db: Path, config: Path, creds: Path, label: str, pools: tuple[int, ...], until: int
) -> dict[str, Any] | None:
    """Forge ``db`` with ``creds`` up to slot ``until - 1``; the step for the manifest.

    A new ChainDB starts at slot 0; an existing one is appended to from its
    tip's slot + 1 (Run.hs:207-215), for ``until - start`` slots
    (``ForgeLimitSlot`` counts processed slots, Forging.hs:122-145).
    """
    existing = db.is_dir()
    chain = chain_of(db) if existing else []
    start = chain[-1].slot + 1 if chain else 0
    n = until - start
    if n <= 0:
        return None
    argv = ["db-synthesizer", "--config", str(config), "--db", str(db),
            "--bulk-credentials-file", str(creds), "--slots", str(n)]  # fmt: skip
    if existing:
        argv.append("-a")
    log = run(*argv)
    began = re.search(r"--> starting at: SlotNo (\d+)", log)
    if began and int(began.group(1)) != start:
        raise RuntimeError(f"{label}: db-synthesizer started at {began.group(1)}, not {start}")
    done = re.search(r"forged and adopted (\d+) blocks; reached SlotNo (\d+)", log)
    return {
        "chain": label,
        "mode": "append" if existing else "create",
        "pools": list(pools),
        "from_slot": start,
        "slots": n,
        "forged": int(done.group(1)) if done else None,
        "reached": int(done.group(2)) if done else None,
    }


def init_args(args: argparse.Namespace) -> list[str]:
    """The KES knobs and ``f`` given, as ``init_env.py`` arguments (it checks the values)."""
    out = []
    for flag, v in (
        ("--slots-per-kes-period", args.slots_per_kes_period),
        ("--max-kes-evolutions", args.max_kes_evolutions),
        ("--active-slots-coeff", args.active_slots_coeff),
    ):
        if v is not None:
            out += [flag, str(v)]
    return out


def fresh(args: argparse.Namespace) -> int:
    """The fresh-chain mode: see the module docstring."""
    forks: list[ForkSpec] = args.fork
    out: Path = args.out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    run("python3", INIT_ENV, "--profile", "conway", "--out", str(env))
    work = out / "work"
    try:
        config = env / "configuration.yaml"
        keys = env / "pools-keys"
        pools = sorted(int(p.name[4:]) for p in keys.glob("pool*") if p.name[4:].isdigit())
        check_forks(forks, args.slots, set(pools))
        pool_ids = {i: pool_id(keys / f"pool{i}" / "cold.vkey") for i in pools}
        # The hashes cardano-testnet wrote (refreshGenesisHashes) are this
        # script's hashes of its files: a check of the hashers on every run.
        created_hashes = check_genesis_hashes(env)
        created_start = start_times(env)
        sg = json.loads((env / "shelley-genesis.json").read_text())
        slot_length = float(sg["slotLength"])
        end_slot = max([args.slots] + [f.end_slot for f in forks])
        timing: dict[str, Any] = {
            "slot_length": slot_length,
            "chain_end_slot": end_slot,
            "end_margin": args.end_margin,
            "system_start_ago": args.system_start_ago,
            "historicity_cutoff_s": HISTORICITY_CUTOFF_S,
            "clock_skew_s": CLOCK_SKEW_S,
        }
        if args.end_margin is not None or args.system_start_ago is not None:
            now = time.time()
            start = system_start(now, end_slot, slot_length,
                                 end_margin=args.end_margin, ago=args.system_start_ago)  # fmt: skip
            last_onset = start + (end_slot - 1) * slot_length
            if last_onset > now:
                raise RuntimeError(
                    f"slot {end_slot - 1} would start {last_onset - now:.1f} s from now"
                )
            if now - start > HISTORICITY_CUTOFF_S and not args.allow_historic:
                raise RuntimeError(
                    f"slot 0 would be {now - start:.0f} s old, past the {HISTORICITY_CUTOFF_S} s "
                    "historicity cutoff (--allow-historic to forge it anyway)"
                )
            restamp_env(env, start)
            timing.update(
                stamped_at=now,
                stamped_at_utc=datetime.fromtimestamp(now, UTC).isoformat(),
                last_slot_onset=last_onset,
                last_slot_end=last_onset + slot_length,
                # Seconds left, from the stamp, before slot 0 passes the cutoff.
                historicity_budget_s=HISTORICITY_CUTOFF_S - (now - start),
            )
        hashes = check_genesis_hashes(env)
        if args.keep_keys:
            for i in pools:
                kept = out / "keys" / f"pool{i}"
                kept.mkdir(parents=True, exist_ok=True)
                for f in KEPT_KEYS:
                    shutil.copy(keys / f"pool{i}" / f, kept / f)

        shutil.rmtree(work, ignore_errors=True)
        work.mkdir()
        all_pools = tuple(pools)
        all_creds = creds_for(env, all_pools, work / "creds-all.json")
        honest = work / HONEST
        steps: list[dict[str, Any]] = []

        def step(s: dict[str, Any] | None) -> None:
            if s is not None:
                steps.append(s)

        prefixes: dict[int, Path] = {}
        for at in sorted({f.at_slot for f in forks if f.at_slot > 0}):
            step(synthesize(honest, config, all_creds, HONEST, all_pools, at))
            prefixes[at] = work / f"prefix-{at}"
            if honest.is_dir():
                shutil.copytree(honest, prefixes[at])
        step(synthesize(honest, config, all_creds, HONEST, all_pools, args.slots))
        for f in forks:
            db = work / f.name
            if f.at_slot in prefixes and prefixes[f.at_slot].is_dir():
                shutil.copytree(prefixes[f.at_slot], db)
            creds = creds_for(env, f.pools, work / f"creds-{f.name}.json")
            step(synthesize(db, config, creds, f.name, f.pools, f.end_slot))

        records: list[dict[str, Any]] = []
        honest_chain: list[ChainBlock] = []
        for name, pools_used, slots, spec in [(HONEST, all_pools, (0, args.slots - 1), None)] + [
            (f.name, f.pools, (f.at_slot, f.end_slot - 1), f) for f in forks
        ]:
            db = work / name
            # Haskell's own reading of the tip: an append of zero slots opens
            # the ChainDB, prints the slot after its tip and forges nothing
            # (Run.hs:207-215; ForgeLimitSlot 0 is done at once, Forging.hs:122-130).
            log = run("db-synthesizer", "--config", str(config), "--db", str(db),
                      "--bulk-credentials-file", str(all_creds), "--slots", "0", "-a")  # fmt: skip
            began = re.search(r"--> starting at: SlotNo (\d+)", log)
            mine = chain_of(db)
            if not began or int(began.group(1)) != (mine[-1].slot + 1 if mine else 0):
                raise RuntimeError(f"{name}: the ChainDB's tip is not the chain read here: {log}")
            listing = run("db-analyser", "--db", str(db), "--config", str(config),
                          "--show-slot-block-no")  # fmt: skip
            listed = sorted(
                (int(s), int(b)) for b, s in re.findall(r"BlockNo (\d+)\tSlotNo (\d+)", listing)
            )
            imm = immutable_blocks(db / "immutable")
            if listed != [(b.slot, b.block_no) for b in imm]:
                raise RuntimeError(f"{name}: db-analyser lists other blocks than the chunks hold")
            full = chain_of(db)
            dst = out / name
            shutil.rmtree(dst, ignore_errors=True)
            (dst / "env").mkdir(parents=True)
            for item in env.iterdir():
                if item.is_file():
                    shutil.copy(item, dst / "env" / item.name)
            shutil.copytree(db / "immutable", dst / "immutable")
            if (db / "volatile").is_dir():
                shutil.copytree(db / "volatile", dst / "volatile")
            rec = chain_record(
                name, pools_used, pool_ids, slots, imm, full, content_hash(dst / "immutable"),
                parent=None if spec is None else (HONEST, honest_chain),
                at_slot=None if spec is None else spec.at_slot,
                selected_sha256=selected_chain_sha256(dst, full),
            )  # fmt: skip
            if spec is None:
                honest_chain = full
            elif not rec["fork"]["immutable_diverges"]:
                print(f"block_chain.py: fork {name}'s ImmutableDB holds no block off the "
                      "honest chain (its own blocks are all in volatile/)", file=sys.stderr)  # fmt: skip
            records.append(rec)
        manifest = {
            "what": "fresh db-synthesizer chains and forks (M7.0.16b, VNODE-802)",
            "generator": "infra/devnet/scripts/block_chain.py",
            "argv": args.argv,
            "image_id": args.image_id,
            "binaries": binary_facts(),
            "profile": "conway",
            "system_start": {**start_times(env), "created_by_create_env": created_start},
            "timing": timing,
            "genesis": {
                "hashes": hashes,
                "created_by_create_env": created_hashes,
                "network_magic": sg["networkMagic"],
                "epoch_length": sg["epochLength"],
                "active_slots_coeff": sg["activeSlotsCoeff"],
                "security_param": sg["securityParam"],
            },
            "stake": genesis_stake(sg, pool_ids),
            "steps": steps,
            "chains": records,
        }
        (out / "chains.json").write_text(json.dumps(manifest, indent=2) + "\n")
        print(json.dumps([{"name": r["name"], "tip": r["tip"]} for r in records]))
    finally:
        shutil.rmtree(work, ignore_errors=True)
        # create-env keeps every key in a subdirectory of env/; only the top-level
        # genesis and configuration files stay.
        for d in env.iterdir():
            if d.is_dir():
                shutil.rmtree(d)
    return 0


def legacy(args: argparse.Namespace) -> int:
    """One chain in ``--out``, its blocks and snapshots: the mode without the fresh-chain flags."""
    out = args.out
    env = out / "env"
    env.mkdir(parents=True, exist_ok=True)
    run("python3", INIT_ENV, "--profile", "conway", "--out", str(env), *init_args(args))
    config = env / "configuration.yaml"
    creds = []
    for i in (1, 2, 3):
        pool = env / "pools-keys" / f"pool{i}"
        creds.append(
            [json.loads((pool / f).read_text()) for f in ("opcert.cert", "vrf.skey", "kes.skey")]
        )
    creds_file = out / "bulk-creds.json"
    creds_file.write_text(json.dumps(creds))
    if args.keep_keys:
        for i in (1, 2, 3):
            kept = out / "keys" / f"pool{i}"
            kept.mkdir(parents=True, exist_ok=True)
            for f in KEPT_KEYS:
                shutil.copy(env / "pools-keys" / f"pool{i}" / f, kept / f)
    db = out / "chain-db"
    shutil.rmtree(db, ignore_errors=True)
    try:
        run("db-synthesizer", "--config", str(config), "--db", str(db),
            "--bulk-credentials-file", str(creds_file), "--slots", str(args.slots))  # fmt: skip
        listing = run("db-analyser", "--db", str(db), "--config", str(config),
                      "--show-slot-block-no")  # fmt: skip
        blocks = sorted(
            (int(s), int(b)) for b, s in re.findall(r"BlockNo (\d+)\tSlotNo (\d+)", listing)
        )
        if not blocks:
            raise RuntimeError(f"db-analyser listed no blocks:\n{listing}")
        slots = [s for s, _ in blocks]
        stops = [] if args.no_snapshots else [slots[0]]
        for c in () if args.no_snapshots else CHECKPOINTS:
            before = [s for s in slots if s <= c]
            if before and before[-1] > stops[-1]:
                stops.append(before[-1])
        if stops and slots[-1] > stops[-1]:
            stops.append(slots[-1])
        (out / "snapshot").mkdir(exist_ok=True)
        snapshots = [{"slot": s, "snapshot": store_ledger(db, config, s, out)} for s in stops]
        shutil.rmtree(out / "immutable", ignore_errors=True)
        shutil.copytree(db / "immutable", out / "immutable")
        meta = {
            "chain_slots": args.slots,
            "blocks": [{"slot": s, "block_no": b} for s, b in blocks],
            "snapshots": snapshots,
        }
        (out / "chain.json").write_text(json.dumps(meta, indent=2) + "\n")
        print(json.dumps(snapshots))
    finally:
        shutil.rmtree(db, ignore_errors=True)
        creds_file.unlink(missing_ok=True)
        # create-env keeps every key in a subdirectory of env/; only the top-level
        # genesis and configuration files stay.
        for d in env.iterdir():
            if d.is_dir():
                shutil.rmtree(d)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--keep-keys", action="store_true", help="keep the pools' keys in keys/")
    p.add_argument("--slots", type=int, default=CHAIN_SLOTS, help="slots to forge")
    p.add_argument(
        "--no-snapshots", action="store_true", help="list the blocks, store no ledger snapshot"
    )
    p.add_argument("--slots-per-kes-period", type=int, help="init_env.py's KES knob")
    p.add_argument("--max-kes-evolutions", type=int, help="init_env.py's KES knob")
    p.add_argument("--active-slots-coeff", type=float, help="create-env's f")
    fresh_group = p.add_argument_group("fresh chains and forks (M7.0.16b)")
    when = fresh_group.add_mutually_exclusive_group()
    when.add_argument(
        "--end-margin",
        type=float,
        metavar="SECONDS",
        help="move systemStart so the last slot of the longest chain ends SECONDS before now",
    )
    when.add_argument(
        "--system-start-ago",
        type=float,
        metavar="SECONDS",
        help="move systemStart to SECONDS before now",
    )
    fresh_group.add_argument(
        "--fork",
        type=parse_fork,
        action="append",
        default=[],
        metavar="NAME:AT_SLOT:POOLS:SLOTS",
        help="a fork from the honest chain after slots 0..AT_SLOT-1, forging SLOTS slots with "
        "the pools POOLS (comma-separated numbers); repeatable",
    )
    fresh_group.add_argument("--image-id", help="the toolbox image's ID, recorded in chains.json")
    fresh_group.add_argument(
        "--allow-historic",
        action="store_true",
        help="forge even if slot 0 is older than the historicity cutoff",
    )
    args = p.parse_args(argv)
    args.argv = sys.argv[1:] if argv is None else list(argv)
    is_fresh = bool(args.fork) or args.end_margin is not None or args.system_start_ago is not None
    if not is_fresh:
        if args.image_id is not None or args.allow_historic:
            p.error(
                "--image-id and --allow-historic need --fork, --end-margin or --system-start-ago"
            )
        return legacy(args)
    if init_args(args):
        p.error(
            "--slots-per-kes-period, --max-kes-evolutions and --active-slots-coeff "
            "apply to the one-chain mode only"
        )
    try:
        check_forks(args.fork, args.slots, None)
    except ValueError as exc:
        p.error(str(exc))
    return fresh(args)


if __name__ == "__main__":
    raise SystemExit(main())
