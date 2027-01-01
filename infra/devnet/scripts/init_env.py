"""Generate the devnet environment with cardano-testnet and apply a profile.

Runs inside the devnet-init container (stdlib only). The environment is
generated fresh at bring-up and never committed: genesis files, the node
configuration, every key and operational certificate, and the topologies.

Haskell counterpart: ``cardano-testnet create-env`` of cardano-node 11.2.4
(``commands``, vendor/cardano-node/cardano-testnet/src/Parsers/Run.hs:72-97,
and Testnet/Start/Cardano.hs). Its output is a Dijkstra chain from epoch 0
(``defaultEra``, Testnet/Defaults.hs:222-226, which ``pCreationOptions``
sets, Parsers/Cardano.hs:68-71): the ``Testing`` section
of the v2 configuration sets ``ExperimentalHardForksEnabled: true`` and
``TestDijkstraHardForkAtEpoch: 0``, and the Shelley genesis carries protocol
version 12.0. Dijkstra is outside the repair target, so the two Conway profiles
patch that output (rework plan §2.4, decision D1):

* ``conway``: drop ``TestDijkstraHardForkAtEpoch`` and the Dijkstra genesis,
  set ``ExperimentalHardForksEnabled: false`` and the Shelley genesis
  ``protocolVersion`` to 10.0 (cardano-testnet's Conway mapping). Headers then
  carry ProtVer 11.6, like preview and mainnet nodes (the
  ``cardanoProtocolVersion`` that ``mkSomeConsensusProtocolCardano`` sets,
  cardano-node/src/Cardano/Node/Protocol/Cardano.hs:63-194).
* ``conway-experimental``: drop ``TestDijkstraHardForkAtEpoch`` only, keep
  ``ExperimentalHardForksEnabled: true`` and set the Shelley genesis
  ``protocolVersion`` to 10.0 (header ProtVer 12.0, Conway ledger). The
  Dijkstra genesis stays: 11.2.4 refuses a configuration with experimental
  hard forks enabled and no ``DijkstraGenesisFile``/``DijkstraGenesisHash``
  ("The configuration is inconsistent"; the node's v2 configuration is
  resolved by cardano-config in ``buildFromCardanoConfigWith``,
  CardanoConfigResolve.hs:195-203). Without the
  test hard-fork epoch, Dijkstra starts only on a protocol-version-12 update.
* ``testnet-default``: cardano-testnet's output unpatched (informational only;
  expected to fail until the upgrade track).
* ``conway-k10`` (the M7.0.6d profile P2, VNODE-809): the ``conway`` patches
  on an environment made with k = 10 and f = 0.1. create-env gets
  ``--epoch-length 500 --slot-length 0.1 --active-slots-coeff 0.1`` (500 and
  0.1 are its own defaults, given so the profile does not move with them,
  Testnet/Start/Types.hs:303-309), and the security parameter below sets k =
  10 in both genesis files and recomputes both hashes. 3k/f and 4k/f stay 300
  and 400 slots and an epoch stays 50 s, as on ``conway``, while the measured
  halt rate of the two-producer devnet falls from about 0.03 an hour to about
  1.4e-6 (infra/devnet/README.md, "Profiles"). The ``conway`` profile and its
  frozen vectors are unchanged. The profile's values are fixed:
  ``DEVNET_INIT_ARGS`` may repeat them but not change them.

Every profile rewrites the topologies from cardano-testnet's 127.0.0.1
ports to the compose service names, and restrict key file permissions.

``--ledgerdb-snapshots INTERVAL[,RATE_LIMIT]`` (default: the configuration as
generated) writes a LedgerDB snapshot policy into ``configuration.yaml``, so
that ledger snapshots are written often enough on a 0.1 s-slot devnet for the
power-loss lane's ``ledger-snapshot`` cuts to fire (VNODE-482): see
:func:`apply_ledger_snapshots`.

Two KES knobs (M7.3.10, for the CPH-14/FORGE-5 devnet run) set the Shelley
genesis ``slotsPerKESPeriod`` and ``maxKESEvolutions`` on any profile.
cardano-testnet 11.2.4 has no create-env flag for either (its genesis options
are the network magic, epoch length, slot length and active slot coefficient,
``pGenesisOptions``, Parsers/Cardano.hs:319-350; ``defaultShelleyGenesis`` keeps
``shelleyGenesisDefaults`` for the rest, Testnet/Defaults.hs:410-441: 129600 and 60
in the 11.2.4 output of tests/conformance/vectors/ledger/devnet-conway/env), so they are patched into the generated genesis
like the profiles' ``protocolVersion``, and the configuration's
``ShelleyGenesisHash`` is recomputed. They are the ``ShelleyGenesis`` fields
``sgSlotsPerKESPeriod``/``sgMaxKESEvolutions``, read from these JSON keys by
``instance FromJSON ShelleyGenesis`` (cardano-ledger
eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:494-505). The guards
are the ones the Haskell node would hit later:

* ``maxKESEvolutions`` above the 64 periods of ``Sum6KES`` fails the node's
  start-up ``validateGenesis`` (cardano-node Cardano/Node/Protocol/Shelley.hs:
  151-155, calling the ledger's ``validateGenesis``, Genesis.hs:718-756, with
  the ``describeValidationErr`` text of Genesis.hs:696-703; ``TotalPeriodsKES``
  doubles per ``SumKES`` level from 1 for ``SingleKES``, cardano-base
  cardano-crypto-class KES/Sum.hs:198 and KES/Single.hs:102);
* ``slotsPerKESPeriod`` 0 makes every header validation call ``error``
  (``doValidateKESSignature``, ouroboros-consensus-protocol
  Ouroboros/Consensus/Protocol/Praos.hs:626-662), so it is refused here.

The opcerts cardano-testnet issues start at KES period 0 whatever the period
length (measured: the opcerts of the devnet fixture
tests/conformance/vectors/block/devnet-resign-chain/keys encode KES period 0),
so nothing else in the environment depends on the two knobs.

Security parameter (``--security-param K``, M7.0.6d, VNODE-809). cardano-testnet
11.2.4 hard-codes k = 5 in the Shelley genesis (``securityParam``,
Testnet/Components/Configuration.hs:138-142) and writes the same 5 as the
Byron genesis ``protocolConsts.k``; create-env has no flag for either. The
Cardano protocol takes consensus k from the Byron genesis and only
``assert``s that it equals the Shelley one (``k = assert (kByron == kShelley)
kByron``, ouroboros-consensus-cardano Ouroboros/Consensus/Cardano/Node.hs:
790-791), while the ledger globals, the stability window 3k/f (the forecast
horizon and the HFC safe zone) and the randomness window 4k/f use the Shelley
value (``mkShelleyGlobals``, Shelley/Genesis.hs:768-789; Node.hs:561, 632).
So the knob patches both files together and recomputes both hashes:
``ShelleyGenesisHash`` is Blake2b-256 of the file bytes, ``ByronGenesisHash``
is Blake2b-256 of the canonical JSON rendering of the parsed file
(``readGenesisData``, cardano-ledger eras/byron/ledger/impl/src/Cardano/Chain/
Genesis/Data.hs:165-181; ``canonical_json`` below). Byron k is a ``BlockCount``
read as an Int54 (Data.hs:100), Shelley k a ``NonZero Word64`` (Genesis.hs:312),
so 0 is refused. Byron k also sets the ImmutableDB chunk size (10k slots, the
Byron ``kEpochSlots`` the HFC's first era gives the chunk info), so a run with
another k has other chunk boundaries (100 slots on ``conway-k10``, 50 at k =
5). It is a measurement knob for candidate profiles (the stall-rate soak,
``scripts/stall_soak.sh``); ``conway-k10`` sets it to 10 and the other
committed profiles keep k = 5.

Scripts and batteries built for k = 5 and f = 0.05 refuse another
environment: the batteries through ``requires`` (``security_param``, ``f``,
``profile``), the fixture scripts that call this one with ``--profile conway``
through :func:`require_env`.

Era triggers (``--era-trigger ERA=EPOCH``, repeatable; M7.3.12, M7.3.15,
M7.8.13). cardano-testnet forks every era at epoch 0
(``defaultYamlHardforkViaConfig``, Testnet/Defaults.hs:246-325). The knob
rewrites the ``TestXHardForkAtEpoch`` keys of the ``Testing`` section for
Shelley through Conway, so a devnet starts in an earlier era and forks into
each later one at a given epoch. The node reads each key into
``npcTestXHardForkAtEpoch`` (``hardforkConfig``,
Configuration/CardanoConfigAdapter.hs:421-438) and
``mkSomeConsensusProtocolCardano`` (Protocol/Cardano.hs:63-73) turns it into
``CardanoTriggerHardForkAtEpoch``, which ``toTriggerHardFork``
(Consensus/Cardano/Node.hs:366-376) makes ``TriggerHardForkAtEpoch``. The rules:

* Shelley stays at epoch 0 (no Byron start). Eras not named fork at epoch 0
  and must come before every named era with a non-zero epoch; each era after
  the first staged one is named. Epochs never decrease, and two eras share an
  epoch only at 0: a later era at the same non-zero epoch would leave an
  empty era, which the HFC's ``invariantSummary`` rejects
  (History/Summary.hs:487-488, the "Empty era" check).
* Protocol version: the Shelley genesis keeps 10.0, cardano-testnet's Conway
  value (``eraToProtocolVersion``, Testnet/Defaults.hs:444-456), in every
  staging. An epoch trigger does not touch the protocol version: Babbage to
  Conway copies it (``upgradeConwayPParams``, Conway/PParams.hs:1098-1104),
  so the genesis value is the Conway ledger's. A start-era value (Babbage
  8.0, Allegra 3.0) would leave Conway below its ``eraProtVerLow`` of 9.
  Conway's header check (``bbodyTransition``, Conway/Rules/Bbody.hs:288-303)
  rejects a header major above the ledger major + 1, but only when the
  network is Mainnet; the devnet is Testnet, so that check is off here
  either way. The earlier eras then run at 10.0, above their own
  ``eraProtVerHigh``; the Cardano injection never calls
  ``validateProtVerBounds`` (Shelley/Transition.hs:474-479), only the
  single-era ``createInitialState`` does (Shelley/Transition.hs:412-417).
* Header protocol version: unchanged in every era. Each Shelley-based era's
  block config takes ``cardanoProtocolVersion`` (``blockConfigShelley``,
  Consensus/Cardano/Node.hs:645 to ``blockConfigConway`` at 753).
* Initial state: the starting era gets the genesis injection and the seeded
  stake snapshots (``seedInitialStakeSnapshots``,
  Consensus/Cardano/Node.hs:398-403, applied to the epoch-0 era only). A
  Conway reached by a trigger gets the Conway genesis committee and
  constitution from the translation (``translateGovState``,
  Conway/Translation.hs:166-170) but not its initial DReps or delegations,
  which only the epoch-0 injection registers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PROFILES = ("conway", "conway-experimental", "testnet-default", "conway-k10")
#: The patch set of a profile that reuses another's (``apply_profile``).
PROFILE_PATCHES = {"conway-k10": "conway"}
#: The parameters a named profile fixes, by ``init_env.py`` option (argparse
#: dest). ``conway-k10`` is the M7.0.6d profile P2 (Elder's decision of
#: 2026-12-30): k = 10, f = 0.1, 500-slot epochs of 0.1 s.
PROFILE_PARAMS: dict[str, dict[str, float | int]] = {
    "conway-k10": {
        "epoch_length": 500,
        "slot_length": 0.1,
        "active_slots_coeff": 0.1,
        "security_param": 10,
    },
}
NODE_PORT = 3001
# Pool i of cardano-testnet runs as this compose service. Pool 3 is vibe-node.
SERVICES = {1: "haskell-node-1", 2: "haskell-node-2", 3: "vibe-node"}
# Header protocol version each profile must produce (Cardano.hs:192-194).
EXPECTED_HEADER_PV = {
    "conway": [11, 6],
    "conway-experimental": [12, 0],
    "testnet-default": [12, 0],
    "conway-k10": [11, 6],
}


# ``totalPeriodsKES (Proxy @(Sum6KES Ed25519DSIGN Blake2b_256))``: 2^6 periods,
# the bound of the ledger's ``checkKesEvolutions`` (Genesis.hs:752-756).
SUM6KES_TOTAL_PERIODS = 2**6
# Both knobs are Word64 fields of ShelleyGenesis (Genesis.hs:306-315).
WORD64_MAX = 2**64 - 1


#: The Shelley-based eras the knob stages, in fork order, with their
#: ``TestXHardForkAtEpoch`` keys. Dijkstra is outside the repair target.
ERAS = ("shelley", "allegra", "mary", "alonzo", "babbage", "conway")
#: Genesis protocol version for every staging that ends in Conway
#: (``eraToProtocolVersion``, Testnet/Defaults.hs:444-456).
GENESIS_PROTOCOL_VERSION = {"major": 10, "minor": 0}


def trigger_key(era: str) -> str:
    """The configuration key of ``era``'s epoch trigger."""
    return f"Test{era.capitalize()}HardForkAtEpoch"


def parse_era_trigger(text: str) -> tuple[str, int]:
    """``ERA=EPOCH`` (``conway=2``) as an argparse type."""
    era, sep, epoch = text.partition("=")
    era = era.strip().lower()
    if not sep or era not in ERAS:
        raise argparse.ArgumentTypeError(
            f"expected ERA=EPOCH with ERA one of {', '.join(ERAS)}: {text!r}"
        )
    try:
        value = int(epoch)
    except ValueError:
        raise argparse.ArgumentTypeError(f"epoch is not an integer: {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError(f"epoch is negative: {text!r}")
    return era, value


def era_schedule(triggers: list[tuple[str, int]]) -> dict[str, int]:
    """Each staged era's fork epoch, from the ``--era-trigger`` pairs.

    Raises ``ValueError`` on a schedule the module docstring's rules refuse.
    """
    given: dict[str, int] = {}
    for era, epoch in triggers:
        if era in given and given[era] != epoch:
            raise ValueError(f"{era} is given twice ({given[era]} and {epoch})")
        given[era] = epoch
    if given.get("shelley", 0) != 0:
        raise ValueError("shelley must fork at epoch 0: a Byron start is not supported")
    staged = [ERAS.index(e) for e, n in given.items() if n > 0]
    first_staged = min(staged, default=len(ERAS))
    missing = [e for e in ERAS[first_staged:] if e not in given]
    if missing:
        raise ValueError(
            f"every era after {ERAS[first_staged]} needs its own epoch; missing: {', '.join(missing)}"
        )
    schedule = {e: given.get(e, 0) for e in ERAS}
    for prev, era in zip(ERAS, ERAS[1:]):
        if schedule[era] < schedule[prev]:
            raise ValueError(
                f"{era} (epoch {schedule[era]}) forks before {prev} (epoch {schedule[prev]})"
            )
        if schedule[era] == schedule[prev] > 0:
            raise ValueError(
                f"{prev} and {era} share epoch {schedule[era]}: {prev} would be an empty era"
            )
    return schedule


def start_era(schedule: dict[str, int]) -> str:
    """The era of slot 0: the last era that forks at epoch 0."""
    return [e for e in ERAS if schedule[e] == 0][-1]


def apply_era_triggers(out: Path, schedule: dict[str, int]) -> None:
    """Write ``schedule`` into the ``Testing`` section's epoch triggers."""
    cfg_path = out / "configuration.yaml"
    cfg = json.loads(cfg_path.read_text())
    testing = cfg["Configuration"]["Testing"]
    for era in ERAS:
        testing[trigger_key(era)] = schedule[era]
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")


def blake2b_256(path: Path) -> str:
    """Genesis hash as cardano-node computes it: Blake2b-256 of the file bytes."""
    return hashlib.blake2b(path.read_bytes(), digest_size=32).hexdigest()


def create_env(out: Path, args: argparse.Namespace) -> None:
    """Run ``cardano-testnet create-env`` into ``out``."""
    env = dict(os.environ)
    # Outside a cabal tree cardano-testnet needs the binaries named explicitly.
    env["CARDANO_CLI"] = shutil.which("cardano-cli") or "cardano-cli"
    env["CARDANO_NODE"] = shutil.which("cardano-node") or "cardano-node"
    cmd = [
        "cardano-testnet",
        "create-env",
        "--num-pool-nodes",
        "3",
        "--testnet-magic",
        str(args.testnet_magic),
        "--output",
        str(out),
    ]
    for flag, value in (
        ("--epoch-length", args.epoch_length),
        ("--slot-length", args.slot_length),
        ("--active-slots-coeff", args.active_slots_coeff),
        ("--num-dreps", args.num_dreps),
    ):
        if value is not None:
            cmd += [flag, str(value)]
    subprocess.run(cmd, check=True, env=env)


def apply_profile(out: Path, profile: str) -> None:
    """Patch cardano-testnet's output into ``profile``."""
    profile = PROFILE_PATCHES.get(profile, profile)
    cfg_path = out / "configuration.yaml"  # JSON content, v2 schema
    cfg = json.loads(cfg_path.read_text())
    if profile != "testnet-default":
        testing = cfg["Configuration"]["Testing"]
        experimental = profile == "conway-experimental"
        testing.pop("TestDijkstraHardForkAtEpoch", None)
        testing["ExperimentalHardForksEnabled"] = experimental
        if not experimental:
            testing.pop("DijkstraGenesisFile", None)
            testing.pop("DijkstraGenesisHash", None)
            (out / "dijkstra-genesis.json").unlink(missing_ok=True)

        sg_path = out / "shelley-genesis.json"
        sg = json.loads(sg_path.read_text())
        sg["protocolParams"]["protocolVersion"] = dict(GENESIS_PROTOCOL_VERSION)
        sg_path.write_text(json.dumps(sg, indent=4) + "\n")
        cfg["Configuration"]["Protocol"]["ShelleyGenesisHash"] = blake2b_256(sg_path)
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")


#: The snapshot policy's keys, as the 11.2.4 release's own v2 configuration
#: spells them (vendor/cardano-node/configuration/cardano/mainnet-config.json:113,
#: ``Configuration.Storage.LedgerDB.Snapshots``) and as vibe reads them
#: (vibe.cardano.node.cardano_config._snapshot_policy).
SNAPSHOT_KEYS = ("Interval", "RateLimit", "MinDelay", "MaxDelay")


def parse_ledger_snapshots(text: str) -> tuple[int, int]:
    """``INTERVAL[,RATE_LIMIT]`` -> (interval in slots, rate limit in seconds, default 0)."""
    parts = text.split(",")
    if len(parts) > 2 or not all(p.strip().isdigit() for p in parts):
        raise argparse.ArgumentTypeError(
            f"--ledgerdb-snapshots wants INTERVAL[,RATE_LIMIT] (whole numbers), not {text!r}"
        )
    interval, rate = int(parts[0]), int(parts[1]) if len(parts) == 2 else 0
    if interval <= 0:
        # cardano-node: "Non-positive SnapshotInterval" (POM.hs:494); the
        # envelope's Interval is a NonZero too (CardanoConfigAdapter.hs:250).
        raise argparse.ArgumentTypeError("--ledgerdb-snapshots: INTERVAL must be positive")
    return interval, rate


def apply_ledger_snapshots(out: Path, interval: int, rate_limit: int) -> dict:
    """Set ``Configuration.Storage.LedgerDB.Snapshots`` in ``configuration.yaml``.

    cardano-node 11.2.4 maps the envelope's policy onto ``SnapshotPolicyArgs``
    in ``fromCfgSnapshotPolicy``
    (vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/CardanoConfigAdapter.hs:244-267):
    ``Interval`` is in slots, ``RateLimit``, ``MinDelay`` and ``MaxDelay`` in
    seconds, and a key left out keeps the default, which is
    ``mithrilSnapshotPolicyArgs`` (ouroboros-consensus
    Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:672-686): 40k slots, a
    600 s rate limit and a 300 s to 6 h write delay. On the devnet (k = 5,
    0.1 s slots) that is a snapshot due every 20 s whose write waits at least
    5 minutes, so a power-loss cycle never sees one; both Haskell nodes trace
    ``ImplausibleSnapshotPolicy`` for it (``snapshotPolicyMismatches``,
    Snapshots.hs:776-790: the longest delay, and the rate limit, are at least
    the interval's wall-clock time).

    Here the delay range is 0 to 0 (write at once) and the rate limit is
    ``rate_limit`` (0, the default, disables it: Snapshots.hs:620-623). A rate
    limit at least the interval's wall-clock time is refused, since Haskell
    would trace it as implausible (RateLimitExceedsInterval). ``Offset`` and
    ``NumOfDiskSnapshots`` keep their defaults (0 and 2).
    """
    sg = json.loads((out / "shelley-genesis.json").read_text())
    interval_s = interval * float(sg["slotLength"])
    if rate_limit >= interval_s:
        raise SystemExit(
            f"init_env: --ledgerdb-snapshots rate limit {rate_limit}s is not below the interval "
            f"({interval} slots = {interval_s:g}s): Haskell traces ImplausibleSnapshotPolicy "
            "(RateLimitExceedsInterval)"
        )
    policy = dict(zip(SNAPSHOT_KEYS, (interval, rate_limit, 0, 0), strict=True))
    cfg_path = out / "configuration.yaml"  # JSON content, v2 schema
    cfg = json.loads(cfg_path.read_text())
    storage = cfg["Configuration"].setdefault("Storage", {})
    storage.setdefault("LedgerDB", {})["Snapshots"] = policy
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")
    return policy


def slots_per_kes_period(text: str) -> int:
    """``--slots-per-kes-period``: a Word64 above 0 (``doValidateKESSignature``, Praos.hs:626-662)."""
    value = int(text)
    if value > WORD64_MAX:
        raise argparse.ArgumentTypeError(f"{value}: slotsPerKESPeriod is a Word64")
    if value <= 0:
        raise argparse.ArgumentTypeError(
            f"{value}: slotsPerKESPeriod must be positive "
            "(kesPeriod: slots per KES period was set to zero)"
        )
    return value


def max_kes_evolutions(text: str) -> int:
    """``--max-kes-evolutions``: a Word64 the node's validateGenesis accepts."""
    value = int(text)
    if not 0 <= value <= WORD64_MAX:
        raise argparse.ArgumentTypeError(f"{value}: maxKESEvolutions is a Word64")
    if value > SUM6KES_TOTAL_PERIODS:
        # describeValidationErr (MaxKESEvolutionsUnsupported ...), Genesis.hs:696-703.
        raise argparse.ArgumentTypeError(
            "You have specified a 'maxKESEvolutions' higher than that supported by "
            f"the underlying algorithm. You requested {value} but the algorithm "
            f"supports a maximum of {SUM6KES_TOTAL_PERIODS}"
        )
    return value


def apply_kes_knobs(out: Path, slots_per_period: int | None, max_evolutions: int | None) -> None:
    """Set the genesis ``slotsPerKESPeriod``/``maxKESEvolutions`` and rehash it.

    Leaves the files untouched when neither knob is given, so the default
    environment stays byte for byte what the profile wrote.
    """
    knobs = {"slotsPerKESPeriod": slots_per_period, "maxKESEvolutions": max_evolutions}
    knobs = {k: v for k, v in knobs.items() if v is not None}
    if not knobs:
        return
    sg_path = out / "shelley-genesis.json"
    sg = json.loads(sg_path.read_text())
    sg.update(knobs)
    sg_path.write_text(json.dumps(sg, indent=4) + "\n")
    cfg_path = out / "configuration.yaml"  # JSON content, v2 schema
    cfg = json.loads(cfg_path.read_text())
    cfg["Configuration"]["Protocol"]["ShelleyGenesisHash"] = blake2b_256(sg_path)
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")


def security_param(text: str) -> int:
    """``--security-param``: a positive k both genesis files can carry."""
    value = int(text)
    # Shelley: NonZero Word64 (Genesis.hs:312); Byron: an Int54 BlockCount (Data.hs:100).
    if not 0 < value < 2**53:
        raise argparse.ArgumentTypeError(f"{value}: k must be positive and fit the Byron Int54")
    return value


def _canonical_string(text: str) -> bytes:
    # Text.JSON.Canonical escapes only the quote and the backslash.
    return b'"' + text.replace("\\", "\\\\").replace('"', '\\"').encode() + b'"'


def canonical_json(value: object) -> bytes:
    """``renderCanonicalJSON``: no whitespace, keys sorted bytewise, integers only."""
    if isinstance(value, dict):
        items = sorted(value.items(), key=lambda kv: kv[0].encode())
        body = b",".join(_canonical_string(k) + b":" + canonical_json(v) for k, v in items)
        return b"{" + body + b"}"
    if isinstance(value, list):
        return b"[" + b",".join(canonical_json(v) for v in value) + b"]"
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if value is None:
        return b"null"
    if isinstance(value, int):
        return str(value).encode()
    if isinstance(value, str):
        return _canonical_string(value)
    raise TypeError(f"canonical JSON has no {type(value).__name__}: {value!r}")


def byron_genesis_hash(path: Path) -> str:
    """``ByronGenesisHash``: Blake2b-256 of the canonical rendering (Data.hs:179)."""
    return hashlib.blake2b(
        canonical_json(json.loads(path.read_text())), digest_size=32
    ).hexdigest()


def apply_security_param(out: Path, k: int | None) -> None:
    """Set k in the Shelley and the Byron genesis and rehash both.

    No knob leaves both files byte for byte what create-env and the profile wrote.
    """
    if k is None:
        return
    sg_path = out / "shelley-genesis.json"
    sg = json.loads(sg_path.read_text())
    sg["securityParam"] = k
    sg_path.write_text(json.dumps(sg, indent=4) + "\n")
    bg_path = out / "byron-genesis.json"
    bg = json.loads(bg_path.read_text())
    bg["protocolConsts"]["k"] = k
    bg_path.write_text(json.dumps(bg, indent=4, ensure_ascii=False) + "\n")
    cfg_path = out / "configuration.yaml"  # JSON content, v2 schema
    cfg = json.loads(cfg_path.read_text())
    proto = cfg["Configuration"]["Protocol"]
    proto["ShelleyGenesisHash"] = blake2b_256(sg_path)
    proto["ByronGenesisHash"] = byron_genesis_hash(bg_path)
    cfg_path.write_text(json.dumps(cfg, indent=4) + "\n")


def apply_profile_params(args: argparse.Namespace) -> str | None:
    """Fill in the parameters ``args.profile`` fixes; the refusal text if an option changes one."""
    for dest, value in PROFILE_PARAMS.get(args.profile, {}).items():
        given = getattr(args, dest)
        if given is not None and float(given) != float(value):
            flag = "--" + dest.replace("_", "-")
            return (
                f"--profile {args.profile} fixes {flag} {value}, not {given} "
                "(use --profile conway with the knob for another value)"
            )
        setattr(args, dest, value)
    return None


def require_env(out: Path, want: dict[str, object], who: str) -> None:
    """Refuse (SystemExit) an environment whose ``devnet.json`` differs from ``want``.

    For the scripts whose constants assume one profile's values (k = 5 and
    f = 0.05 of ``conway``): they call it after generating their environment,
    so a changed profile stops them before they run, never silently.
    """
    meta = json.loads((out / "devnet.json").read_text())
    bad = [
        f"{key} wants {value}, the environment has {meta.get(key, 'none')}"
        for key, value in want.items()
        if meta.get(key) is None
        or (
            float(meta[key]) != float(value)  # type: ignore[arg-type]
            if isinstance(value, int | float)
            else meta[key] != value
        )
    ]
    if bad:
        raise SystemExit(f"{who}: refused, built for {want}: " + "; ".join(bad))


def rewrite_topologies(out: Path) -> None:
    """Point each node's local roots at the other pools' compose services."""
    for i, _service in SERVICES.items():
        node_dir = out / "node-data" / f"node{i}"
        topo_path = node_dir / "topology.json"
        topo = json.loads(topo_path.read_text())
        peers = [{"address": SERVICES[j], "port": NODE_PORT} for j in SERVICES if j != i]
        (root,) = topo["localRoots"]
        root["accessPoints"] = peers
        root["hotValency"] = root["warmValency"] = len(peers)
        topo_path.write_text(json.dumps(topo, indent=4) + "\n")
        (node_dir / "port").write_text(f"{NODE_PORT}\n")


def restrict_keys(out: Path) -> None:
    """cardano-node refuses signing keys readable by group or others."""
    for path in out.rglob("*"):
        if path.is_file() and path.suffix in (".skey", ".key", ".counter", ".cert"):
            path.chmod(0o600)


def main(argv: list[str] | None = None) -> int:
    """Generate (once) and print the environment summary."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--profile", choices=PROFILES, default="conway")
    p.add_argument("--out", type=Path, default=Path("/env"))
    p.add_argument("--testnet-magic", type=int, default=42)
    p.add_argument("--epoch-length", type=int)
    p.add_argument("--slot-length", type=float)
    p.add_argument("--active-slots-coeff", type=float)
    p.add_argument("--num-dreps", type=int)
    p.add_argument(
        "--ledgerdb-snapshots",
        dest="ledger_snapshots",
        type=parse_ledger_snapshots,
        metavar="INTERVAL[,RATE_LIMIT]",
        help="write a LedgerDB snapshot policy: every INTERVAL slots, written at once, "
        "rate limit RATE_LIMIT seconds (default 0: none)",
    )
    p.add_argument("--slots-per-kes-period", type=slots_per_kes_period)
    p.add_argument("--max-kes-evolutions", type=max_kes_evolutions)
    p.add_argument(
        "--security-param",
        type=security_param,
        metavar="K",
        help="k in both the Shelley and the Byron genesis (measurement profiles only)",
    )
    p.add_argument(
        "--era-trigger",
        type=parse_era_trigger,
        action="append",
        default=[],
        metavar="ERA=EPOCH",
        help="fork into ERA at EPOCH (repeatable; eras not named fork at epoch 0)",
    )
    args = p.parse_args(argv)
    refusal = apply_profile_params(args)
    if refusal:
        p.error(refusal)
    if args.era_trigger and args.profile == "testnet-default":
        p.error("--era-trigger needs the conway, conway-experimental or conway-k10 profile")
    try:
        schedule = era_schedule(args.era_trigger)
    except ValueError as exc:
        p.error(str(exc))

    out: Path = args.out
    meta_path = out / "devnet.json"
    if meta_path.exists():
        print(f"environment already generated: {meta_path.read_text().strip()}")
        return 0
    staging = out / "generated"
    shutil.rmtree(staging, ignore_errors=True)
    create_env(staging, args)
    apply_profile(staging, args.profile)
    snapshots = None
    if args.ledger_snapshots is not None:
        snapshots = apply_ledger_snapshots(staging, *args.ledger_snapshots)
    apply_kes_knobs(staging, args.slots_per_kes_period, args.max_kes_evolutions)
    apply_security_param(staging, args.security_param)
    if args.profile != "testnet-default":
        apply_era_triggers(staging, schedule)
    rewrite_topologies(staging)
    restrict_keys(staging)
    for item in staging.iterdir():
        item.rename(out / item.name)
    staging.rmdir()

    sg = json.loads((out / "shelley-genesis.json").read_text())
    meta = {
        "profile": args.profile,
        "testnet_magic": args.testnet_magic,
        "epoch_length": sg["epochLength"],
        "slot_length": sg["slotLength"],
        "active_slots_coeff": sg["activeSlotsCoeff"],
        "system_start": sg["systemStart"],
        "security_param": sg["securityParam"],
        "byron_security_param": json.loads((out / "byron-genesis.json").read_text())[
            "protocolConsts"
        ]["k"],
        "slots_per_kes_period": sg["slotsPerKESPeriod"],
        "max_kes_evolutions": sg["maxKESEvolutions"],
        "genesis_protocol_version": sg["protocolParams"]["protocolVersion"],
        "expected_header_protocol_version": EXPECTED_HEADER_PV[args.profile],
    }
    if snapshots is not None:
        meta["ledger_snapshots"] = snapshots
    if args.profile != "testnet-default":
        meta["start_era"] = start_era(schedule)
        meta["era_triggers"] = schedule
        # First slot of each era that a trigger enters after slot 0.
        meta["era_fork_slots"] = {e: n * sg["epochLength"] for e, n in schedule.items() if n > 0}
    meta_path.write_text(json.dumps(meta) + "\n")
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
