"""Genesis payload and test-state injection goldens from the 11.2.4 ledger (m7.4.18).

Records what cardano-ledger itself, at the versions cardano-node 11.2.4 is built
with (cardano-ledger-core 1.23.0.0, -shelley 1.20.0.1, -conway 1.24.0.2,
cardano-base 0.1.7.1, iproute 1.7.15, base16-bytestring 1.0.2.0, aeson 2.2.5.1;
``infra/ledger-oracle/cabal.project.freeze``), does with genesis inputs:

* ``payloads``: ``eitherDecodeStrict'`` of every :data:`payload_cases` JSON
  text as the ``FromJSON`` instance the genesis staking, ``extraConfig`` and
  Conway ``delegs``/``initialDReps`` fields use (``Credential``, the
  ``FromJSONKey`` of ``Credential``, ``KeyHash``, ``IPv4``/``IPv6``,
  ``StakePoolRelay``, ``PoolMetadata``, ``BlsKey``, ``AccountAddress``,
  ``StakePoolParams``, ``DRep``, ``DRepState``, ``Delegatee``, ``Anchor``):
  ``Right`` (for an IP, ``Right`` and its ``show``) or ``Left`` and aeson's
  message (``payloads.json``).
* ``injection``: for every :func:`injection_cases` genesis triple (and the
  injection files it names), ``createInitialState`` then ``injectIntoTestState``
  for the Conway ``TransitionConfig``
  (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs:412-467,
  vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs:161-185),
  the files mounted with ``ioHasFS``. The resulting ``EpochState`` and
  ``PoolDistr`` (their ``ToJSON``) and the DReps' delegator sets (which
  ``ToJSON DRepState`` omits) are reduced by :func:`project_haskell` to the
  fields vibe compares; an exception is recorded as the first line of its
  ``displayException`` (``injection.json``).

The programs run in GHCi (``ghc -e``) in the ledger oracle's ``deps`` image
(``docker build --target deps``, infra/ledger-oracle/README.md), whose cabal
store holds exactly those package versions; nothing is built.

Usage (needs docker and the image; nothing here runs in CI)::

    uv run python -m vibe.tools.oracle.genesis_payload_oracle payloads|injection|all

The default ``--image`` is a local build that nothing pins. The committed goldens
were re-frozen with the pinned deps stage (M7.3.7c, README_PINS), so pass it::

    uv run python -m vibe.tools.oracle.genesis_payload_oracle payloads|injection --image vibe-node/ledger-oracle-deps:11.2.4-m7010

The goldens go to ``tests/conformance/vectors/node/genesis/`` and are read by
``tests/conformance/test_genesis_payload_goldens.py``.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from vibe.tools.oracle.genesis_oracle import REPO, VECTORS, _image_id

__all__ = [
    "DEPS_IMAGE",
    "injection_cases",
    "main",
    "payload_cases",
    "project_haskell",
]

DEPS_IMAGE = "vibe-node/ledger-oracle-deps:11.2.4"
"""The ledger oracle's ``deps`` stage: GHC 9.6.7 and the cabal store of the 11.2.4
dependency set; override with ``--image``."""

ENV = REPO / "tests/conformance/vectors/ledger/devnet-conway/env"

_PACKAGES = (
    "base bytestring text containers aeson base16-bytestring json-stream iproute fs-api "
    "microlens deepseq cardano-base cardano-crypto-class cardano-data cardano-ledger-binary "
    "cardano-ledger-core cardano-ledger-shelley cardano-ledger-allegra cardano-ledger-mary "
    "cardano-ledger-alonzo cardano-ledger-babbage cardano-ledger-conway cardano-ledger-api"
).split()

_GHC = (
    "export PATH=/root/.ghcup/bin:$PATH; ghc -hide-all-packages "
    "-package-db /root/.cabal/store/ghc-9.6.7/package.db "
    + " ".join(f"-package {p}" for p in _PACKAGES)
    + ' -e ":script /w/run.ghci"'
)

KH = "aa" * 28
VRF = "bb" * 32


# ---------------------------------------------------------------------------
# payloads
# ---------------------------------------------------------------------------

_PAYLOADS_GHCI = """\
:set -XOverloadedStrings -XTypeApplications -XDataKinds
import Data.Aeson
import qualified Data.ByteString.Char8 as B
import qualified Data.Map.Strict as Map
import System.IO
import Cardano.Ledger.Credential
import Cardano.Ledger.Keys
import Cardano.Ledger.Address (AccountAddress)
import Cardano.Ledger.State
import Cardano.Ledger.DRep
import Cardano.Ledger.BaseTypes (Anchor)
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Conway.TxCert (Delegatee)
import Cardano.Base.IP
:{
r :: Either String a -> String
r = either ("L " ++) (const "R")
s :: Show a => Either String a -> String
s = either ("L " ++) (("R " ++) . show)
run :: B.ByteString -> B.ByteString -> String
run t j = case B.unpack t of
  "Credential" -> r (eitherDecodeStrict' @(Credential Staking) j)
  "CredentialKey" -> r (eitherDecodeStrict' @(Map.Map (Credential Staking) Int) j)
  "KeyHash" -> r (eitherDecodeStrict' @(KeyHash Staking) j)
  "IPv4" -> s (eitherDecodeStrict' @IPv4 j)
  "IPv6" -> s (eitherDecodeStrict' @IPv6 j)
  "StakePoolRelay" -> r (eitherDecodeStrict' @StakePoolRelay j)
  "PoolMetadata" -> r (eitherDecodeStrict' @PoolMetadata j)
  "BlsKey" -> r (eitherDecodeStrict' @BlsKey j)
  "AccountAddress" -> r (eitherDecodeStrict' @AccountAddress j)
  "StakePoolParams" -> r (eitherDecodeStrict' @(StakePoolParams ConwayEra) j)
  "DRep" -> r (eitherDecodeStrict' @DRep j)
  "DRepState" -> r (eitherDecodeStrict' @DRepState j)
  "Delegatee" -> r (eitherDecodeStrict' @Delegatee j)
  "Anchor" -> r (eitherDecodeStrict' @Anchor j)
  other -> "UNKNOWN " ++ other
:}
hSetEncoding stdout utf8
ls <- fmap B.lines (B.readFile "/w/cases.txt")
mapM_ (\\l -> let (t, rest) = B.break (== '\\t') l in putStrLn (run t (B.drop 1 rest))) ls
"""


def _account(net: object = "Testnet", cred: object = None) -> dict[str, object]:
    return {"network": net, "credential": cred or {"keyHash": KH}}


def _spp(**over: object) -> dict[str, object]:
    d: dict[str, object] = {
        "poolId": KH, "vrf": VRF, "pledge": 1, "cost": 2, "margin": 0.5,
        "accountAddress": _account(), "owners": [KH], "relays": [], "metadata": None,
    }  # fmt: skip
    d.update(over)
    return {k: v for k, v in d.items() if v is not ...}


def _ip_strings(seed: int, count: int) -> list[tuple[str, str]]:
    """Seeded near-IP strings: valid forms with spaces, zeros, zones, extra groups or
    one character changed, and random strings over the characters they use.
    """
    rng = random.Random(seed)
    spaces = ["", "", "", " ", "  ", "\t", "\n", "\xa0", "\u2003", "\x85"]
    alpha4 = list("0123456789. ") + ["\t", "\xa0"]
    alpha6 = list("0123456789abcdefABCDEFg:. %") + ["\n"]

    def v4() -> str:
        parts = [rng.choice(["0", "1", "9", "10", "99", "199", "255", "256", "01", "001", "300"])
                 for _ in range(rng.choice([3, 4, 4, 4, 4, 5]))]  # fmt: skip
        return ".".join(parts)

    def group() -> str:
        return rng.choice(["0", "1", "a", "ff", "FFFF", "abcd", "0000", "00000", "12345", "g"])

    def v6() -> str:
        n = rng.choice([1, 2, 3, 6, 7, 8, 8, 9])
        gs = [group() for _ in range(n)]
        if rng.random() < 0.5:
            i = rng.randint(0, len(gs))
            gs = [*gs[:i], "", *gs[i:]]
            if i in (0, len(gs) - 1):
                gs.insert(i, "")
        x = ":".join(gs)
        if rng.random() < 0.3:
            x = x + ":" + v4()
        if rng.random() < 0.1:
            x += rng.choice(["%1", "%eth0", ":", "::"])
        return x

    # Strings holding a private, shared or loopback IPv4 address are skipped, so no
    # vector looks like a real network's address.
    quad = re.compile(r"(?<![0-9])([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})")

    def private_like(x: str) -> bool:
        if re.search(r"(?<![0-9])(100|192\.168|172\.(1[6-9]|2[0-9]|3[01]))\.", x):
            return True
        for m in quad.finditer(x):
            a, b = int(m.group(1)), int(m.group(2))
            if a in (10, 127) or (a == 169 and b == 254):
                return True
        return False

    out: list[tuple[str, str]] = []
    while len(out) < count:
        kind = rng.choice(["IPv4", "IPv6"])
        if rng.random() < 0.8:
            x = rng.choice(spaces) + (v4() if kind == "IPv4" else v6()) + rng.choice(spaces)
            if x and rng.random() < 0.15:
                i = rng.randrange(len(x))
                x = x[:i] + rng.choice(alpha4 if kind == "IPv4" else alpha6) + x[i + 1 :]
        else:
            alpha = alpha4 if kind == "IPv4" else alpha6
            x = "".join(rng.choice(alpha) for _ in range(rng.randint(0, 16)))
        if private_like(x):
            continue
        out.append((kind, json.dumps(x)))
    return out


def _bls_points() -> list[tuple[str, str]]:
    """``(blsPubKey, blsPossessionProof)`` hex pairs: valid G2/G1 points (hashed to the
    curve with pyblst), either case, the points at infinity, a point without the
    compression flag, an x past the field, the other square root, swapped groups.
    """
    import pyblst

    g1 = pyblst.BlstP1Element().hash_to_group(b"x", b"").compress().hex()
    g2 = pyblst.BlstP2Element().hash_to_group(b"y", b"").compress().hex()
    flip1 = ("a" if g1[0] == "8" else "8") + g1[1:]
    flip2 = ("a" if g2[0] == "8" else "8") + g2[1:]
    inf1, inf2 = "c0" + "00" * 47, "c0" + "00" * 95
    return [
        (g2, g1), (g2.upper(), g1.upper()), (inf2, g1), (g2, inf1), ("8" + "f" * 191, g1),
        (g2, "00" * 48), (g2, flip1), (flip2, g1), (g1 + g1, g2[:96]), ("ff" * 96, "ff" * 48),
        ("e0" + "00" * 95, g1), ("c1" + "00" * 95, g1),
    ]  # fmt: skip


def payload_cases() -> list[tuple[str, str]]:
    """``(type, JSON text)`` pairs: hand-picked boundaries for every payload type,
    then :func:`_ip_strings`.
    """
    cases: list[tuple[str, object]] = []

    def c(t: str, v: object) -> None:
        cases.append((t, v))

    for v in [{}, {"x": 1}, {"keyHash": "zz"}, {"keyHash": KH}, {"key hash": KH},
              {"scriptHash": KH, "keyHash": "bb" * 28}, {"script hash": "zz", "keyHash": KH},
              {"keyHash": KH.upper()}, {"keyHash": "aa" * 27}, [], "x", {"keyHash": 1}]:  # fmt: skip
        c("Credential", v)
    for k in ["keyHash-" + KH, "scriptHash-" + KH, "keyhash-" + KH, "keyHash-zz",
              "keyHash-" + KH + "-x", "keyHash" + KH, "", "-", "keyHash-",
              "keyHash-" + KH.upper(), "keyHash-" + "a" * 55, "keyHash-" + "\u00e9" * 28]:  # fmt: skip
        c("CredentialKey", {k: 1})
    for v in ["zz", KH, "aa", 1, "a" * 55, KH.upper(), "\u00e9a"]:
        c("KeyHash", v)
    for v in ["1.2.3.4", "01.2.3.4", "1.2.3", "256.1.1.1", " 1.2.3.4", "1.2.3.4 ", "  1.2.3.4  ",
              "\t1.2.3.4", "1.2.3.4\n", "1.2.3.4\xa0", "0x1.2.3.4", "1.2.3.04", "1.2.3.4.5", "",
              "+1.2.3.4", "1..3.4", "4294967295", "0.0.0.0", "1.2.3.4/8", "\u0661.2.3.4",
              "(1.2.3.4)", "1.2.3.4 x", "1.2.3.255", "\uff11.2.3.4"]:  # fmt: skip
        c("IPv4", v)
    for v in ["::1", "::", "1:2:3:4:5:6:7:8", "1:2:3:4:5:6:7:8:9", "::ffff:1.2.3.4",
              "fe80::1%eth0", "FE80::1", "1::2::3", "01234::1", "0001::1", "::1.2.3.4",
              "1:2:3:4:5:6:1.2.3.4", " ::1", "::1\n", "::1\xa0", "::1 x", "\u2003::1", "[::1]",
              "1:2:3:4:5:6:7::", "::01.2.3.4", "1:2:3:4:5:6:7:8::", "g::1", "", ":1", "1:",
              "1:2:3:4:5:6:7", "1::2:3:4:5:6:7:8", "::1:", "fe80::", "::ffff:256.1.1.1",
              "::0:0:0:0:0:0:0", "::0:0:0:0:0:0:0:0", "1:2:3:4:5:6::7", "1:2:3:4:5:6:7::8",
              "1:2::3:4:1.2.3.4", "1:2:3:4:5:6:7:1.2.3.4", "::1.2.3", "a::b:", "a:b::c:"]:  # fmt: skip
        c("IPv6", v)
    for v in [{}, {"single host address": {}},
              {"single host address": {"IPv4": "1.2.3.4", "port": 3001}},
              {"single host address": {"IPv4": "bad"}},
              {"single host address": {"IPv4": "bad"}, "multi host name": {"dnsName": "a"}},
              {"single host name": {"dnsName": "a", "port": 70000}},
              {"multi host name": {"dnsName": 1}}, {"single host address": None},
              {"single host address": {"port": None, "IPv4": None, "IPv6": None}},
              {"single host address": {"port": -1}}, {"single host name": {"port": 1}}]:  # fmt: skip
        c("StakePoolRelay", v)
    for h in ["zzz", "abz", "a", "zz", "0g", "\u00e9a", "\u00e9", "", "ABcd", 1, "00g0"]:
        c("PoolMetadata", {"url": "u", "hash": h})
    for v in [
        {"hash": "aa"},
        {"url": 1, "hash": "zz"},
        {"url": "u"},
        {"url": "x" * 200, "hash": "aa"},
    ]:
        c("PoolMetadata", v)
    for pk, pop in [
        ("aa" * 96, "bb" * 48),
        ("aa" * 96, "zz"),
        ("zz", "bb" * 48),
        ("aa" * 95, "bb" * 48),
        (1, "bb"),
    ]:
        c("BlsKey", {"blsPubKey": pk, "blsPossessionProof": pop})
    c("BlsKey", {"blsPubKey": "aa"})
    for pk, pop in _bls_points():
        c("BlsKey", {"blsPubKey": pk, "blsPossessionProof": pop})
    for v in [_account(), _account("Mainnet"), _account("mainnet"), _account(1),
              {"credential": {"keyHash": KH}}, {"network": "Testnet"},
              {"network": "x", "credential": {}}]:  # fmt: skip
        c("AccountAddress", v)
    for v in [_spp(), _spp(poolId=..., publicKey=KH), _spp(poolId=...), _spp(poolId="zz"),
              _spp(poolId="zz", publicKey="yy"), _spp(metadata=...), _spp(margin=1.5),
              _spp(margin=-0.1), _spp(pledge=-1), _spp(pledge=1.5),
              _spp(cost=18446744073709551616), _spp(owners=[KH, KH]), _spp(owners=["zz"]),
              _spp(relays=[{}]), _spp(accountAddress=..., rewardAccount=_account()),
              _spp(accountAddress=...), _spp(blsKey=None),
              _spp(blsKey={"blsPubKey": "zz", "blsPossessionProof": "zz"}), _spp(vrf="aa" * 28),
              _spp(margin={"numerator": 1, "denominator": 3}), _spp(margin="1/3"),
              _spp(owners={}), _spp(relays=None), _spp(metadata={"url": "u", "hash": "abz"}),
              _spp(pledge=1e3), _spp(pledge=1.0e30), _spp(margin=1), _spp(margin=0)]:  # fmt: skip
        c("StakePoolParams", v)
    for v in ["drep-alwaysAbstain", "drep-alwaysNoConfidence", "drep-keyHash-" + KH,
              "drep-scriptHash-" + KH, "drep--keyHash-" + KH, "drep", "drep-",
              "drep-alwaysabstain", "drepx-alwaysAbstain", "drep-keyHash-zz", "drep-x",
              "Drep-alwaysAbstain", 1]:  # fmt: skip
        c("DRep", v)
    for v in [{"expiry": 1, "deposit": 2}, {"expiry": 1, "deposit": -2},
              {"expiry": -1, "deposit": 2}, {"deposit": 2},
              {"expiry": 1, "deposit": 2, "anchor": None},
              {"expiry": 1, "deposit": 2, "anchor": {"url": "u", "dataHash": "cc" * 32}},
              {"expiry": 1, "deposit": 2, "anchor": {"url": "u"}},
              {"expiry": 1, "deposit": 2, "anchor": {"url": "x" * 200, "dataHash": "cc" * 32}},
              {"expiry": 1, "deposit": 18446744073709551616},
              {"expiry": 1, "deposit": 2, "delegators": ["x"]}, {"expiry": 1.5, "deposit": 2}]:  # fmt: skip
        c("DRepState", v)
    for v in [{}, {"poolId": KH}, {"dRep": "drep-alwaysAbstain"},
              {"poolId": KH, "dRep": "drep-alwaysAbstain"}, {"poolId": None}, {"poolId": "zz"},
              {"dRep": "x"}, {"poolId": KH, "dRep": None}, {"kind": "DelegStake"},
              {"dRep": 1, "poolId": "zz"}]:  # fmt: skip
        c("Delegatee", v)
    for v in [{"url": "u", "dataHash": "cc" * 32}, {"url": "u"}, {"dataHash": "cc" * 32},
              {"url": 1, "dataHash": "zz"}, {"url": "u", "dataHash": "cc"}]:  # fmt: skip
        c("Anchor", v)
    return [(t, json.dumps(v)) for t, v in cases] + _ip_strings(seed=18, count=1500)


def _run_ghci(image: str, files: dict[str, bytes], script: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        for name, data in files.items():
            p = d / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        (d / "run.ghci").write_text(script)
        d.chmod(0o777)
        proc = subprocess.run(
            [
                "docker", "run", "--rm", "--network", "none", "-v", f"{d}:/w",
                "--entrypoint", "sh", image, "-c", _GHC,
            ],
            capture_output=True, check=True,
        )  # fmt: skip
        return proc.stdout.decode("utf-8")


def record_payloads(image: str) -> dict[str, Any]:
    cases = payload_cases()
    text = "".join(f"{t}\t{j}\n" for t, j in cases)
    out = _run_ghci(image, {"cases.txt": text.encode()}, _PAYLOADS_GHCI).splitlines()
    if len(out) != len(cases):
        raise RuntimeError(f"{len(out)} results for {len(cases)} cases")
    rows = []
    for (t, j), line in zip(cases, out, strict=True):
        tag, _, rest = line.partition(" ")
        row: dict[str, Any] = {"type": t, "json": j}
        if tag == "R":
            if rest:
                row["show"] = rest
        else:
            row["error"] = rest
        rows.append(row)
    return {"cases": rows}


# ---------------------------------------------------------------------------
# injection
# ---------------------------------------------------------------------------

_INJECTION_GHCI = """\
:set -XOverloadedStrings -XTypeApplications -XDataKinds -XScopedTypeVariables
import Control.Exception
import Data.Aeson
import qualified Data.ByteString.Lazy.Char8 as L
import qualified Data.Map.Strict as Map
import System.IO
import System.Timeout (timeout)
import Lens.Micro
import Cardano.Ledger.Api.Transition
import Cardano.Ledger.Genesis (NoGenesis (..))
import Cardano.Ledger.Conway (ConwayEra)
import Cardano.Ledger.Shelley.Genesis (ShelleyGenesis)
import Cardano.Ledger.Alonzo.Genesis (AlonzoGenesis)
import Cardano.Ledger.Conway.Genesis (ConwayGenesis)
import Cardano.Ledger.Shelley.LedgerState
import Cardano.Ledger.Shelley.Transition (createInitialState)
import Cardano.Ledger.Conway.State (vsDRepsL, certVStateL, drepDelegs)
import System.FS.IO (ioHasFS)
import System.FS.API (MountPoint (..))
:{
firstLine :: SomeException -> String
firstLine = takeWhile (/= '\\n') . displayException
runCase :: String -> IO ()
runCase dir = do
  let rd :: forall a. FromJSON a => String -> IO a
      rd f = eitherDecodeFileStrict' (dir ++ "/" ++ f) >>= either (throwIO . userError . ("decode " ++)) pure
  mr <- timeout 30000000 $ try $ do
    sg <- rd @ShelleyGenesis "shelley-genesis.json"
    ag <- rd @AlonzoGenesis "alonzo-genesis.json"
    cg <- rd @ConwayGenesis "conway-genesis.json"
    let tc = mkTransitionConfig cg (mkTransitionConfig NoGenesis (mkTransitionConfig ag
               (mkTransitionConfig NoGenesis (mkTransitionConfig NoGenesis (mkShelleyTransitionConfig sg)))))
               :: TransitionConfig ConwayEra
    nes0 <- evaluate (createInitialState tc :: NewEpochState ConwayEra)
    nes <- injectIntoTestState (ioHasFS (MountPoint dir)) tc nes0
    let dreps = nes ^. nesEsL . esLStateL . lsCertStateL . certVStateL . vsDRepsL
        out = encode (object [ "es" .= nesEs nes, "pd" .= nesPd nes
                             , "drepDelegs" .= Map.map drepDelegs dreps, "el" .= nesEL nes ])
    _ <- evaluate (L.length out)
    pure out
  case mr of
    Nothing -> putStrLn "T still running after 30 s"
    Just (Left (e :: SomeException)) -> putStrLn ("E " ++ firstLine e)
    Just (Right out) -> L.putStrLn (L.append "R " out)
:}
hSetEncoding stdout utf8
ds <- fmap lines (readFile "/w/cases.txt")
mapM_ (\\d -> putStrLn ("== " ++ d) >> runCase ("/w/" ++ d)) ds
"""


def _env() -> dict[str, Any]:
    return {
        n: json.loads((ENV / f"{n}-genesis.json").read_text())
        for n in ("shelley", "alonzo", "conway")
    }


def _kh(i: int) -> str:
    return f"{i:02x}" * 28


def _pool(pool_id: str, vrf_byte: int, **over: object) -> dict[str, object]:
    d: dict[str, object] = {
        "poolId": pool_id, "vrf": f"{vrf_byte:02x}" * 32, "pledge": 7, "cost": 340, "margin": 0.25,
        "accountAddress": {"network": "Testnet", "credential": {"keyHash": _kh(0xE0)}},
        "owners": [_kh(0xE1), _kh(0xE0)], "metadata": {"url": "https://p", "hash": "ab" * 32},
        "relays": [{"single host address": {"IPv4": "10.0.0.1", "port": 3001}},
                   {"single host address": {"IPv6": "::1"}},
                   {"single host name": {"dnsName": "relay.example", "port": 6000}},
                   {"multi host name": {"dnsName": "srv.example"}}],
    }  # fmt: skip
    d.update(over)
    return d


def _base_addr(header: int, pay: str, stake: str) -> str:
    return f"{header:02x}{pay}{stake}"


def _file(name: str, obj: object) -> tuple[str, bytes]:
    return name, json.dumps(obj).encode()


def _inj(name: str, data: bytes) -> dict[str, object]:
    return {"file": [name], "hash": hashlib.blake2b(data, digest_size=32).hexdigest()}


def _file_record(data: bytes) -> dict[str, str]:
    """An injection file as stored in the vectors: its text, or hex if not UTF-8."""
    try:
        return {"utf8": data.decode()}
    except UnicodeDecodeError:
        return {"hex": data.hex()}


def injection_cases() -> dict[str, dict[str, Any]]:
    """Each case: the three genesis documents and the injection files, by name.

    ``devnet`` is the conway devnet's env as recorded; ``legacy`` moves its
    ``extraConfig`` sources to the legacy fields; ``deleg_paths`` registers two
    pools and three stake credentials and then runs every ``processDelegation``
    branch (re-delegation, same pool, unregistered credential, unregistered pool
    or DRep, script credentials, predefined DReps); ``file_sources`` streams every
    source from a file, with repeated keys; the rest stop with an error.
    """
    cases: dict[str, dict[str, Any]] = {}
    base = _env()
    cases["devnet"] = {"genesis": base, "files": {}}

    legacy = copy.deepcopy(base)
    sx = legacy["shelley"].pop("extraConfig")
    legacy["shelley"]["initialFunds"] = sx["initialFunds"]["data"]
    legacy["shelley"]["staking"] = {
        "pools": sx["stakePools"]["data"],
        "stake": sx["stakeCredentials"]["data"],
    }
    cx = legacy["conway"].pop("extraConfig")
    legacy["conway"]["delegs"] = cx["delegs"]["data"]
    legacy["conway"]["initialDReps"] = cx["initialDReps"]["data"]
    cases["legacy"] = {"genesis": legacy, "files": {}}

    p1, p2, p_unreg = _kh(0xA1), _kh(0xA2), _kh(0xAF)
    s1, s2, s3, s4, s5, s6, s7 = (_kh(i) for i in (0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57))
    d1, d2, d_unreg = _kh(0xD1), _kh(0xD2), _kh(0xDF)
    script = _kh(0x5C)
    pay = _kh(0x99)
    g = copy.deepcopy(base)
    g["shelley"].pop("extraConfig")
    g["shelley"]["initialFunds"] = {
        _base_addr(0x00, pay, s1): 1000,  # base, key/key, registered stake
        _base_addr(0x00, _kh(0x98), s4): 2000,  # base, unregistered stake
        _base_addr(0x10, script, s2): 3000,  # base, script payment / key stake
        _base_addr(0x20, pay, script): 4000,  # base, key payment / script stake
        "60" + pay: 5000,  # enterprise
        "40" + pay + "010203": 6000,  # pointer
        _base_addr(0x00, _kh(0x97), s3): 18446744073709551615,  # maxBound Word64
    }
    g["shelley"]["staking"] = {
        "pools": {p1: _pool(p1, 1), p2: _pool(p2, 2, blsKey=None, metadata=None, relays=[])},
        "stake": {s1: p1, s2: p1, s3: p2},
    }
    g["conway"].pop("extraConfig")
    g["conway"]["initialDReps"] = {
        "keyHash-" + d1: {"expiry": 300, "deposit": 5000},
        "scriptHash-" + d2: {
            "expiry": 301, "deposit": 6000, "anchor": {"url": "https://a", "dataHash": "cd" * 32}
        },
    }  # fmt: skip
    g["conway"]["delegs"] = {
        "keyHash-" + s1: {"poolId": p2},  # P1 -> P2
        "keyHash-" + s2: {"poolId": p1, "dRep": "drep-keyHash-" + d1},  # same pool, new DRep
        "keyHash-" + s3: {"dRep": "drep-scriptHash-" + d2},
        "keyHash-" + s4: {"poolId": p1},  # not registered
        "keyHash-" + s5: {"dRep": "drep-keyHash-" + d1},  # not registered
        "keyHash-" + s6: {"poolId": p_unreg, "dRep": "drep-keyHash-" + d_unreg},
        "keyHash-" + s7: {"dRep": "drep-alwaysAbstain"},
        "scriptHash-" + script: {"poolId": p2, "dRep": "drep-scriptHash-" + d2},
    }
    g["alonzo"]["extraConfig"] = {"costModels": {"PlutusV2": list(range(175))}}
    cases["deleg_paths"] = {"genesis": g, "files": {}}

    # Every source from a file; repeated keys are folded in file order.
    f = copy.deepcopy(g)
    funds = (
        "{" + f'"{"60" + pay}": 10, "{_base_addr(0x00, pay, s1)}": 20, "{"60" + pay}": 30' + "}"
    ).encode()
    pools = (
        json.dumps({p1: _pool(p1, 1), p2: _pool(p2, 2)}).encode()[:-1]
        + (", " + json.dumps(p1)[0:] + ": " + json.dumps(_pool(p1, 3, pledge=99)) + "}").encode()
    )
    stake = (
        "{" + f'"{s1}": "{p1}", "{s2}": "{p2}", "{s1}": "{p2}", "{s3}": "{p1}"' + "}"
    ).encode()
    dreps = (
        "{"
        + f'"keyHash-{d1}": {{"expiry": 1, "deposit": 1}}, '
        + f'"scriptHash-{d2}": {{"expiry": 2, "deposit": 2}}, '
        + f'"keyHash-{d1}": {{"expiry": 3, "deposit": 3}}'
        + "}"
    ).encode()
    delegs = (
        "{"
        + f'"keyHash-{s1}": {{"dRep": "drep-keyHash-{d1}"}}, '
        + f'"keyHash-{s1}": {{"dRep": "drep-scriptHash-{d2}"}}, '
        + f'"keyHash-{s2}": {{"poolId": "{p1}", "dRep": "drep-keyHash-{d1}"}}, '
        + f'"keyHash-{s1}": {{"dRep": "drep-alwaysAbstain"}}, '
        + f'"keyHash-{s2}": {{"poolId": "{p2}"}}, '
        + f'"keyHash-{s3}": {{"dRep": "drep-keyHash-{d1}"}}, '
        + f'"keyHash-{s3}": {{"dRep": "drep-keyHash-{d1}"}}'
        + "}"
    ).encode()
    files = {
        "funds.json": funds, "pools.json": pools, "stake.json": stake,
        "dreps.json": dreps, "delegs.json": delegs,
    }  # fmt: skip
    f["shelley"]["initialFunds"] = {}
    f["shelley"]["staking"] = {"pools": {}, "stake": {}}
    f["shelley"]["extraConfig"] = {
        "initialFunds": _inj("funds.json", funds),
        "stakePools": _inj("pools.json", pools),
        "stakeCredentials": _inj("stake.json", stake),
    }
    f["conway"].pop("delegs")
    f["conway"].pop("initialDReps")
    f["conway"]["extraConfig"] = {
        "delegs": _inj("delegs.json", delegs),
        "initialDReps": _inj("dreps.json", dreps),
    }
    cases["file_sources"] = {"genesis": f, "files": dict(files)}

    def variant(
        name: str, edit: Any, src: dict[str, Any] = g, extra: dict[str, bytes] | None = None
    ) -> None:
        v = copy.deepcopy(src)
        edit(v)
        cases[name] = {"genesis": v, "files": dict(extra or {})}

    variant("mainnet", lambda v: v["shelley"].__setitem__("networkId", "Mainnet"))
    variant(
        "protver_8",
        lambda v: v["shelley"]["protocolParams"].__setitem__(
            "protocolVersion", {"major": 8, "minor": 0}
        ),
    )
    variant(
        "protver_12",
        lambda v: v["shelley"]["protocolParams"].__setitem__(
            "protocolVersion", {"major": 12, "minor": 0}
        ),
    )
    variant(
        "deleg_unregistered_pool",
        lambda v: v["shelley"]["staking"]["stake"].__setitem__(s4, p_unreg),
    )
    variant(
        "negative_fund", lambda v: v["shelley"]["initialFunds"].__setitem__("60" + _kh(0x96), -1)
    )
    variant(
        "fund_above_word64",
        lambda v: v["shelley"]["initialFunds"].__setitem__("60" + _kh(0x96), 18446744073709551616),
    )
    variant(
        "conflict_funds",
        lambda v: v["shelley"].__setitem__(
            "extraConfig", {"initialFunds": {"data": {"60" + pay: 1}}}
        ),
    )
    variant(
        "conflict_delegs",
        lambda v: v["conway"].__setitem__(
            "extraConfig", {"delegs": {"data": {"keyHash-" + s1: {"poolId": p1}}}}
        ),
    )
    variant(
        "hash_mismatch",
        lambda v: v["shelley"]["extraConfig"]["initialFunds"].__setitem__("hash", "00" * 32),
        src=f,
        extra=files,
    )
    bad_value = b'{"60' + pay.encode() + b'": "x"}'
    variant(
        "file_bad_value",
        lambda v: v["shelley"]["extraConfig"].__setitem__(
            "initialFunds", _inj("bad.json", bad_value)
        ),
        src=f,
        extra={**files, "bad.json": bad_value},
    )
    bad_key = b'{"zz": 1}'
    variant(
        "file_bad_key",
        lambda v: v["shelley"]["extraConfig"].__setitem__(
            "initialFunds", _inj("bad.json", bad_key)
        ),
        src=f,
        extra={**files, "bad.json": bad_key},
    )
    bad_cred = b'{"' + s1.encode() + b'": "' + p_unreg.encode() + b'"}'
    variant(
        "file_deleg_unregistered_pool",
        lambda v: v["shelley"]["extraConfig"].__setitem__(
            "stakeCredentials", _inj("bad.json", bad_cred)
        ),
        src=f,
        extra={**files, "bad.json": bad_cred},
    )
    # json-stream framing: what is read around and inside the top-level object.
    pools_dup = (
        "{"
        + json.dumps(p1)
        + ": "
        + json.dumps(_pool(p1, 1))[:-1]
        + ', "pledge": 1234}, '
        + json.dumps(p2)
        + ": "
        + json.dumps(_pool(p2, 2))
        + "}"
    ).encode()
    for fname, body in {
        "file_trailing_garbage": funds + b" xyz",
        "file_trailing_object": funds + b" {}",
        "file_leading_space": b" \n\t" + funds,
        "file_empty": b"",
        "file_array": b"[]",
        "file_array_items": b'[{"60' + pay.encode() + b'": 1}, 2]',
        "file_string": b'"x"',
        "file_true": b"true",
        "file_object_in_string": b'"{}" {"60' + pay.encode() + b'": 1}',
        "file_array_malformed": b"[1,}",
        "file_number": b"5",
        "file_null": b"null",
        "file_whitespace_only": b" ",
        "file_bad_utf8": b'{"60' + pay.encode() + b'": 1, "\xff": 2}',
        "file_malformed": b'{"60' + pay.encode() + b'": }',
        "file_unterminated": funds[:-1],
        "file_nested_duplicate_key": pools_dup,
    }.items():
        target = "stakePools" if fname == "file_nested_duplicate_key" else "initialFunds"

        def edit(v: dict[str, Any], body: bytes = body, target: str = target) -> None:
            v["shelley"]["extraConfig"][target] = _inj("x.json", body)

        variant(fname, edit, src=f, extra={**files, "x.json": body})
    # Which 64 KiB chunks the Blake2b-256 covers: the object ends on the last byte of
    # the first chunk, or inside it with more chunks after; hashed whole or in part.
    aligned = b" " * (65536 - len(funds)) + funds + b" " * 10
    early = funds + b" " * (65536 - len(funds)) + b"xyz"
    for fname, body, hashed in (
        ("file_chunk_aligned_whole_hash", aligned, aligned),
        ("file_chunk_aligned_first_hash", aligned, aligned[:65536]),
        ("file_chunk_early_whole_hash", early, early),
        ("file_chunk_early_first_hash", early, early[:65536]),
    ):

        def edit_h(v: dict[str, Any], hashed: bytes = hashed) -> None:
            v["shelley"]["extraConfig"]["initialFunds"] = _inj("x.json", hashed)

        variant(fname, edit_h, src=f, extra={**files, "x.json": body})
    for name, word in {"coins_per_word_negative": -9, "coins_per_word_huge": 2**67 + 17}.items():
        variant(name, lambda v, w=word: v["alonzo"].__setitem__("lovelacePerUTxOWord", w))
    return cases


def project_haskell(out: dict[str, Any]) -> dict[str, Any]:
    """Reduce Haskell's ``EpochState``/``PoolDistr`` JSON to the compared fields."""
    es = out["es"]
    ls = es["esLState"]
    us = ls["utxoState"]
    ds = ls["delegationState"]
    pools = {}
    for pid, sps in ds["pstate"]["stakePools"].items():
        pools[pid] = {
            "vrf": sps["spsVrf"], "pledge": sps["spsPledge"], "cost": sps["spsCost"],
            "margin": sps["spsMargin"], "account": sps["spsAccountId"], "owners": sorted(sps["spsOwners"]),
            "relays": sps["spsRelays"], "metadata": sps["spsMetadata"], "bls": sps["spsBlsKey"],
            "deposit": sps["spsDeposit"], "delegators": sorted(map(json.dumps, sps["spsDelegators"])),
        }  # fmt: skip
    dreps = {}
    for cred, st in ds["vstate"]["dreps"].items():
        dreps[cred] = {
            "expiry": st["expiry"], "deposit": st["deposit"], "anchor": st.get("anchor"),
            "delegs": sorted(map(json.dumps, out["drepDelegs"][cred])),
        }  # fmt: skip
    gov = us["ppups"]
    return {
        "el": out["el"],
        "treasury": es["esChainAccountState"]["treasury"],
        "reserves": es["esChainAccountState"]["reserves"],
        "deposited": us["deposited"],
        "fees": us["fees"],
        "utxo": {k: [v["address"], v["value"]["lovelace"]] for k, v in us["utxo"].items()},
        "instant_stake": us["stake"]["credentials"],
        "accounts": {
            k: [v["balance"], v["deposit"], v.get("spool"), v.get("drep")]
            for k, v in ds["dstate"]["accounts"].items()
        },
        "gen_delegs": ds["dstate"]["genDelegs"],
        "pools": pools,
        "dreps": dreps,
        "cur_pparams": gov["currentPParams"],
        "prev_pparams": gov["previousPParams"],
        "future_pparams": gov["futurePParams"],
        "proposals": gov["proposals"],
        "committee": gov["committee"],
        "constitution": gov["constitution"],
        "ratify_state": gov["nextRatifyState"],
        # The stake distribution (resetStakeDistribution); m7.4.13 compares these.
        "pool_distr": out["pd"],
        "mark": es["esSnapshots"]["pstakeMark"],
    }


def record_injection(image: str) -> dict[str, Any]:
    cases = injection_cases()
    files: dict[str, bytes] = {}
    for name, case in cases.items():
        for era, doc in case["genesis"].items():
            files[f"{name}/{era}-genesis.json"] = json.dumps(doc).encode()
        for fname, data in case["files"].items():
            files[f"{name}/{fname}"] = data
    files["cases.txt"] = "".join(f"{n}\n" for n in cases).encode()
    out = _run_ghci(image, files, _INJECTION_GHCI)
    results: dict[str, Any] = {}
    for block in out.split("== ")[1:]:
        head, _, body = block.partition("\n")
        tag, _, rest = body.strip().partition(" ")
        name = head.strip()
        if tag == "R":
            results[name] = {"state": project_haskell(json.loads(rest))}
        elif tag == "T" or rest == "<<timeout>>":
            results[name] = {"hangs": "still running after 30 s"}
        else:
            results[name] = {"error": rest}
    if set(results) != set(cases):
        raise RuntimeError(f"results for {sorted(results)}, cases {sorted(cases)}")
    return {
        "cases": {
            n: {
                "genesis": c["genesis"],
                "files": {k: _file_record(v) for k, v in c["files"].items()},
                **results[n],
            }
            for n, c in cases.items()
        }
    }


def _write(name: str, data: dict[str, Any], image: str) -> None:
    VECTORS.mkdir(parents=True, exist_ok=True)
    meta = {
        "producer": "vibe.tools.oracle.genesis_payload_oracle",
        "cardano_node": "11.2.4 (git rev 206291115de9cc2c6661827e60748468062f421b)",
        "packages": "cardano-ledger-core 1.23.0.0, cardano-ledger-shelley 1.20.0.1, "
        "cardano-ledger-conway 1.24.0.2, cardano-base 0.1.7.1, iproute 1.7.15, "
        "base16-bytestring 1.0.2.0, aeson 2.2.5.1, json-stream 0.4.6.1 (GHC 9.6.7)",
        "image": image,
        "image_id": _image_id(image),
    }
    (VECTORS / f"{name}.json").write_text(json.dumps({"meta": meta, **data}, indent=1) + "\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="genesis_payload_oracle", description=__doc__.split("\n")[0])
    p.add_argument("what", choices=["payloads", "injection", "all"])
    p.add_argument("--image", default=DEPS_IMAGE)
    args = p.parse_args(argv)
    if args.what in ("payloads", "all"):
        _write("payloads", record_payloads(args.image), args.image)
    if args.what in ("injection", "all"):
        _write("injection", record_injection(args.image), args.image)
    return 0


if __name__ == "__main__":
    sys.exit(main())
