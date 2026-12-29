"""Genesis and protocol-configuration goldens from cardano-node 11.2.4 (plan module 3.7).

Records what the Haskell node does with the official configurations and with
tampered copies of them, so that vibe's genesis loading
(``vibe.cardano.consensus.hardfork.cardano.protocol_params``,
``vibe.cardano.node.protocol``, the typed decoders in
``vibe.cardano.ledger.eras.*.genesis``) is checked against the node itself:

* ``errors``: each case in :data:`CASES` is built from a base configuration
  (:data:`BASES`: the preview cardano-config envelope, ``env``, and
  cardano-node's own legacy compare configuration, ``leg``) by editing one
  genesis file or one configuration key; ``cardano-node run`` is started on it
  with no network and the lines it prints when it stops are recorded (or
  ``"running"`` when it was still up after the timeout). Case directory paths
  are replaced by ``<cfg>``.
* ``startup``: the ``Startup.Common``/``Startup.Byron``/``Startup.ShelleyBased``
  trace values (network magic, system start, epoch and slot lengths, slots
  per KES period) for every official configuration in :data:`OFFICIAL`.
* ``queries``: ``query protocol-state`` and ``query protocol-parameters`` on a
  devnet and on the legacy compare configuration started "now" (their system
  start is moved to the present so the node knows the current slot).
* ``read-natural``: GHC's ``Text.Read.readEither @Natural`` (what the Byron
  genesis ``FromJSON m Natural`` runs on a string) compiled with GHC 9.6.7 /
  base 4.18.3.0, the compiler 11.2.4 is built with, on every
  :data:`SLOT_DURATIONS` string and 3000 seeded random strings
  (``read_natural.json``).

Each golden file's ``meta`` names the image and its local image ID.

Usage (needs docker and the 11.2.4 image; nothing here runs in CI)::

    uv run python -m vibe.tools.oracle.genesis_oracle errors|startup|queries|read-natural|all

The default ``--ghc-image`` of ``read-natural`` is a local build that nothing pins;
``read_natural.json`` was re-frozen with the pinned deps stage (M7.3.7c, README_PINS),
which is built on the toolchain stage, so pass it::

    uv run python -m vibe.tools.oracle.genesis_oracle read-natural --ghc-image vibe-node/ledger-oracle-deps:11.2.4-m7010

The goldens go to ``tests/conformance/vectors/node/genesis/`` and are read by
``tests/conformance/test_genesis_oracle_goldens.py``, which rebuilds every case
directory with :func:`build_case` and runs vibe's side on it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

__all__ = [
    "BASES",
    "CASES",
    "OFFICIAL",
    "SLOT_DURATIONS",
    "VECTORS",
    "build_case",
    "extract_error_lines",
    "main",
]

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/node/genesis"
NODE = "/opt/cardano-node/bin/cardano-node"
CLI = "/opt/cardano-node/bin/cardano-cli"
DEFAULT_IMAGE = "vibe-devnet-init:11.2.4"
"""Any image with the cardano-node 11.2.4 release binaries under /opt/cardano-node/bin
(the oracle toolbox image, ``vibe.tools.oracle.toolbox.DEFAULT_IMAGE``, or the devnet
init image); override with ``--image`` or ``$VIBE_ORACLE_IMAGE``."""

BASES: dict[str, tuple[Path, str]] = {
    "env": (REPO / "infra/preview-deploy/haskell-preview/config", "config.json"),
    "leg": (
        REPO / "vendor/cardano-node/cardano-node/test/cardano-config-compare/config",
        "config.json",
    ),
}
"""The two configuration dialects: directory and configuration file name."""

OFFICIAL: dict[str, tuple[Path, str]] = {
    "mainnet": (REPO / "vendor/cardano-node/configuration/cardano", "mainnet-config.json"),
    "preview": BASES["env"],
    "preprod": (REPO / "tests/conformance/vectors/node/configs/preprod", "config.json"),
    "devnet": (REPO / "tests/conformance/vectors/ledger/devnet-conway/env", "configuration.yaml"),
    "compare-legacy": BASES["leg"],
}

NO_PEER_TOPOLOGY = {
    "bootstrapPeers": None,
    "localRoots": [],
    "publicRoots": [],
    "useLedgerAfterSlot": -1,
}

_GENESIS_FILES = ("byron", "shelley", "alonzo", "conway", "dijkstra")


# ---------------------------------------------------------------------------
# Building case directories
# ---------------------------------------------------------------------------


def _load_config(path: Path) -> dict[str, Any]:
    text = path.read_text()
    if path.suffix in (".yaml", ".yml"):
        import yaml

        return yaml.safe_load(text)
    return json.loads(text)


def _protocol_section(cfg: dict[str, Any], key: str) -> dict[str, Any]:
    if "Configuration" not in cfg:
        return cfg
    body = cfg["Configuration"]
    if key.startswith("Dijkstra"):
        return body.setdefault("Testing", {})
    return body["Protocol"]


class _Case:
    """A case directory being edited: the copied configuration and genesis files."""

    def __init__(self, root: Path, config_name: str) -> None:
        self.root = root
        self.config_path = root / config_name

    def config(self) -> dict[str, Any]:
        return _load_config(self.config_path)

    def write_config(self, cfg: dict[str, Any]) -> None:
        self.config_path.write_text(json.dumps(cfg, indent=2))

    def set_key(self, key: str, value: Any) -> None:
        cfg = self.config()
        sec = _protocol_section(cfg, key)
        if value is None:
            sec.pop(key, None)
        else:
            sec[key] = value
        self.write_config(cfg)

    def genesis(self, era: str) -> Path:
        return self.root / f"{era}-genesis.json"

    def rehash(self, era: str) -> None:
        data = self.genesis(era).read_bytes()
        if era == "byron":
            from vibe.cardano.node.protocol.byron import byron_genesis_hash

            digest = byron_genesis_hash(data)[1].hex()
        else:
            digest = hashlib.blake2b(data, digest_size=32).hexdigest()
        self.set_key(f"{era.capitalize()}GenesisHash", digest)

    def edit(self, era: str, fn: Callable[[str], str], rehash: bool = True) -> None:
        path = self.genesis(era)
        before = path.read_text()
        after = fn(before)
        if after == before:
            raise AssertionError(f"case edit left {path.name} unchanged")
        path.write_text(after)
        if rehash:
            self.rehash(era)


def _sub(pattern: str, repl: str) -> Callable[[str], str]:
    return lambda s: re.sub(pattern, repl, s, count=1)


def _jedit(fn: Callable[[Any], None]) -> Callable[[str], str]:
    def go(s: str) -> str:
        obj = json.loads(s)
        fn(obj)
        return json.dumps(obj, indent=2)

    return go


_DEL = object()


def _set(path: list[str | int], value: Any) -> Callable[[str], str]:
    def fn(obj: Any) -> None:
        cur = obj
        for k in path[:-1]:
            cur = cur[k]
        if value is _DEL:
            cur.pop(path[-1])
        else:
            cur[path[-1]] = value

    return _jedit(fn)


def _rename_first_key(path: list[str], new: str) -> Callable[[str], str]:
    def fn(obj: Any) -> None:
        cur = obj
        for k in path:
            cur = cur[k]
        if not cur:  # an empty map (the compare configuration's genDelegs): add one
            cur["00" * 28] = _GEN_DELEG
        first = sorted(cur)[0]
        cur[new] = cur.pop(first)

    return _jedit(fn)


def _v1_as_list(n: int) -> Callable[[str], str]:
    def fn(obj: Any) -> None:
        values = list(obj["costModels"]["PlutusV1"].values())
        obj["costModels"]["PlutusV1"] = (values * 2)[:n]

    return _jedit(fn)


def _v1_drop_fourth(obj: Any) -> None:
    m = obj["costModels"]["PlutusV1"]
    m.pop(sorted(m)[3])


_GEN_DELEG = {"delegate": "11" * 28, "vrf": "22" * 32}


def _first_gen_deleg_vrf(obj: Any) -> None:
    delegs = obj["genDelegs"]
    if not delegs:
        delegs["00" * 28] = dict(_GEN_DELEG)
    delegs[sorted(delegs)[0]]["vrf"] = "00"


Edit = Callable[[_Case], None]


def _date(value: str) -> Edit:
    return lambda c: c.edit("shelley", _set(["systemStart"], value))


def _byron_slot_duration(text: str) -> Edit:
    """Byron ``blockVersionData.slotDuration`` set to the JSON string ``text``,
    written as raw Latin-1 bytes (canonical-json reads the file byte by byte and
    has no escapes but ``\\"`` and ``\\\\``, so a tab, a newline or U+00A0 goes in as
    itself); the Byron hash is recomputed.
    """
    assert '"' not in text and "\\" not in text

    def go(c: _Case) -> None:
        path = c.genesis("byron")
        before = path.read_bytes()
        repl = b'"slotDuration": "' + text.encode("latin-1") + b'"'
        after = re.sub(rb'"slotDuration":\s*"\d+"', lambda _m: repl, before, count=1)
        if after == before:
            raise AssertionError("case edit left byron-genesis.json unchanged")
        path.write_bytes(after)
        c.rehash("byron")

    return go


def _all(*edits: Edit) -> Edit:
    def go(c: _Case) -> None:
        for edit in edits:
            edit(c)

    return go


_EPOCH_LEN_ZERO: Edit = lambda c: c.edit("shelley", _set(["epochLength"], 0))  # noqa: E731
_SLOT_LEN_NS: Edit = lambda c: c.edit("shelley", _set(["slotLength"], 1e-7))  # noqa: E731
_BYRON_SD_ZERO: Edit = _byron_slot_duration("0")

SLOT_DURATIONS: dict[str, str] = {
    "spaces": " 20000 ",
    "hex": "0x4e20",
    "hex_upper": "0X4E20",
    "hex_spaces": " 0x4e20 ",
    "oct": "0o47040",
    "oct_upper": "0O47040",
    "bin": "0b100111000100000",
    "paren": "(20000)",
    "paren2": "((20000))",
    "paren_spaces": "( 20000 )",
    "paren_unclosed": "(20000",
    "paren_neg_zero": "(-0)",
    "plus": "+20000",
    "neg": "-1",
    "neg_zero": "-0",
    "neg_space_zero": "- 0",
    "x": "x",
    "exp": "2e4",
    "empty": "",
    "fraction": "20000.0",
    "leading_zero": "020000",
    "trailing_junk": "20000x",
    "two_numbers": "20000 1",
    "tab_newline": "\t20000\n",
    "nbsp": "\xa020000",
    "nel": "\x8520000",
    "underscore": "2_0000",
    "big": "9" * 30,
}
"""``slotDuration`` strings for GHC's ``Read Natural`` (base 4.18.3.0
``Text.Read.Lex``/``GHC.Read``): ``0x``/``0o`` literals, parentheses, spaces
(``isSpace``: U+00A0 is one, U+0085 is not), the ``-`` sign filtered after
parsing, no ``0b``, fraction, exponent or ``+``."""


CASES: dict[str, Edit] = {
    "ok": lambda c: None,
    # Hash checks: the file changes, the configured hash does not.
    "shelley_hash_mismatch": lambda c: c.edit(
        "shelley", _sub(r'"networkMagic":\s*(\d)', r'"networkMagic": 9\1'), rehash=False
    ),
    "byron_hash_mismatch": lambda c: c.edit(
        "byron", _sub(r'"k":\s*(\d+)', r'"k": 7\1'), rehash=False
    ),
    "alonzo_hash_mismatch": lambda c: c.edit("alonzo", lambda s: s + "\n", rehash=False),
    "conway_hash_mismatch": lambda c: c.edit("conway", lambda s: s + "\n", rehash=False),
    "shelley_no_hash": lambda c: c.set_key("ShelleyGenesisHash", None),
    "byron_no_hash": lambda c: c.set_key("ByronGenesisHash", None),
    # Missing files.
    "shelley_missing": lambda c: c.genesis("shelley").unlink(),
    "byron_missing": lambda c: c.genesis("byron").unlink(),
    "alonzo_missing": lambda c: c.genesis("alonzo").unlink(),
    "conway_missing": lambda c: c.genesis("conway").unlink(),
    # Security parameter.
    "shelley_k0": lambda c: c.edit(
        "shelley", _sub(r'"securityParam":\s*\d+', '"securityParam": 0')
    ),
    "shelley_k_neg": lambda c: c.edit(
        "shelley", _sub(r'"securityParam":\s*\d+', '"securityParam": -1')
    ),
    "byron_k0": lambda c: c.edit("byron", _sub(r'"k":\s*\d+', '"k": 0')),
    # Shelley genesis decoding.
    "shelley_no_epochLength": lambda c: c.edit("shelley", _jedit(lambda o: o.pop("epochLength"))),
    "shelley_bad_json": lambda c: c.edit("shelley", lambda s: s[: len(s) // 2]),
    "shelley_asc_zero": lambda c: c.edit(
        "shelley", _sub(r'"activeSlotsCoeff":\s*[0-9.]+', '"activeSlotsCoeff": 0')
    ),
    "shelley_asc_gt1": lambda c: c.edit(
        "shelley", _sub(r'"activeSlotsCoeff":\s*[0-9.]+', '"activeSlotsCoeff": 1.5')
    ),
    "shelley_slot_len_ns": lambda c: c.edit(
        "shelley", _sub(r'"slotLength":\s*[0-9.]+', '"slotLength": 0.0000001')
    ),
    "shelley_bad_network": lambda c: c.edit("shelley", _set(["networkId"], "Foo")),
    "shelley_network_number": lambda c: c.edit("shelley", _set(["networkId"], 1)),
    "shelley_magic_string": lambda c: c.edit("shelley", _set(["networkMagic"], "2")),
    "shelley_pparams_missing": lambda c: c.edit(
        "shelley", _set(["protocolParams", "minFeeA"], _DEL)
    ),
    "shelley_pparams_bad_rho": lambda c: c.edit("shelley", _set(["protocolParams", "rho"], 2)),
    "shelley_extra_entropy_bad": lambda c: c.edit(
        "shelley", _set(["protocolParams", "extraEntropy"], {"tag": "Foo"})
    ),
    "shelley_gendelegs_badkey": lambda c: c.edit(
        "shelley", _rename_first_key(["genDelegs"], "zz")
    ),
    "shelley_gendelegs_shortkey": lambda c: c.edit(
        "shelley", _rename_first_key(["genDelegs"], "abcd")
    ),
    "shelley_gendelegs_bad_vrf": lambda c: c.edit("shelley", _jedit(_first_gen_deleg_vrf)),
    "shelley_initialfunds_badhex": lambda c: c.edit("shelley", _set(["initialFunds"], {"zz": 1})),
    "shelley_initialfunds_badaddr": lambda c: c.edit("shelley", _set(["initialFunds"], {"00": 1})),
    "shelley_slot_length_string": lambda c: c.edit("shelley", _set(["slotLength"], "1")),
    "shelley_extra_both": lambda c: c.edit(
        "shelley",
        _set(["extraConfig"], {"initialFunds": {"file": ["x"], "hash": "00" * 32, "data": {}}}),
    ),
    "shelley_staking_badkey": lambda c: c.edit(
        "shelley", _set(["staking"], {"pools": {}, "stake": {"zz": "00"}})
    ),
    "shelley_system_start_number": lambda c: c.edit("shelley", _set(["systemStart"], 5)),
    "date_not_a_date": _date("not-a-date"),
    "date_no_zone": _date("2022-10-25T00:00:00"),
    "date_space": _date("2022-10-25 00:00:00Z"),
    "date_bad_day": _date("2022-02-30T00:00:00Z"),
    "date_month1": _date("2022-1-01T00:00:00Z"),
    "date_sep_x": _date("2022-01-01X00:00:00Z"),
    "date_hour1": _date("2022-01-01T0:00:00Z"),
    "date_no_seconds": _date("2022-01-01T00:00Z"),
    "date_tz_compact": _date("2022-01-01T00:00:00+0100"),
    "date_tz_hours": _date("2022-01-01T00:00:00+01"),
    "date_tz_negative": _date("2022-01-01T00:00:00-05:30"),
    "date_tz_bad": _date("2022-01-01T00:00:00+1:00"),
    "date_fraction": _date("2022-01-01T00:00:00.5Z"),
    "date_fraction_empty": _date("2022-01-01T00:00:00.Z"),
    "date_hour25": _date("2022-01-01T25:00:00Z"),
    "date_minute60": _date("2022-01-01T00:60:00Z"),
    "date_second60": _date("2022-01-01T00:00:60Z"),
    "date_second61": _date("2022-01-01T00:00:61Z"),
    "date_trailing": _date("2022-01-01T00:00:00Zjunk"),
    "date_month13": _date("2022-13-01T00:00:00Z"),
    "date_empty": _date(""),
    "date_plus_year": _date("+2022-01-01T00:00:00Z"),
    "date_year5": _date("02022-01-01T00:00:00Z"),
    "date_year3": _date("202-01-01T00:00:00Z"),
    "date_lowercase": _date("2022-01-01t00:00:00z"),
    # Byron genesis decoding.
    "byron_bad_json": lambda c: c.edit("byron", lambda s: s[: len(s) // 2], rehash=False),
    "byron_no_protocolConsts": lambda c: c.edit(
        "byron", _jedit(lambda o: o.pop("protocolConsts"))
    ),
    "byron_start_time_string": lambda c: c.edit(
        "byron", _sub(r'"startTime":\s*(\d+)', r'"startTime": "\1"')
    ),
    "byron_k_string": lambda c: c.edit("byron", _sub(r'"k":\s*(\d+)', r'"k": "\1"')),
    "byron_slot_duration_number": lambda c: c.edit(
        "byron", _sub(r'"slotDuration":\s*"(\d+)"', r'"slotDuration": \1')
    ),
    "byron_no_boot": lambda c: c.edit("byron", _jedit(lambda o: o.pop("bootStakeholders"))),
    "byron_no_k": lambda c: c.edit("byron", _jedit(lambda o: o["protocolConsts"].pop("k"))),
    "byron_no_slot_duration": lambda c: c.edit(
        "byron", _jedit(lambda o: o["blockVersionData"].pop("slotDuration"))
    ),
    # Alonzo genesis decoding.
    "alonzo_no_costmodels": lambda c: c.edit("alonzo", _jedit(lambda o: o.pop("costModels"))),
    "alonzo_v1_list_short": lambda c: c.edit("alonzo", _v1_as_list(165)),
    "alonzo_v1_list_ok": lambda c: c.edit("alonzo", _v1_as_list(166)),
    "alonzo_v1_map_missing_param": lambda c: c.edit("alonzo", _jedit(_v1_drop_fourth)),
    "alonzo_v1_map_extra_param": lambda c: c.edit(
        "alonzo", _set(["costModels", "PlutusV1", "zzz-extra"], 1)
    ),
    "alonzo_no_v1": lambda c: c.edit("alonzo", _set(["costModels"], {})),
    "alonzo_bad_costmodel_type": lambda c: c.edit("alonzo", _set(["costModels", "PlutusV1"], "x")),
    "alonzo_bad_prices": lambda c: c.edit(
        "alonzo", _set(["executionPrices"], {"prSteps": -1, "prMem": 1})
    ),
    # Conway genesis decoding.
    "conway_no_committee": lambda c: c.edit("conway", _jedit(lambda o: o.pop("committee"))),
    "conway_no_min_size": lambda c: c.edit("conway", _set(["committeeMinSize"], _DEL)),
    "conway_v3_short": lambda c: c.edit(
        "conway",
        _jedit(lambda o: o.__setitem__("plutusV3CostModel", o["plutusV3CostModel"][:250])),
    ),
    "conway_v3_bad_elem": lambda c: c.edit("conway", _set(["plutusV3CostModel", 3], "x")),
    "conway_bad_threshold": lambda c: c.edit(
        "conway", _set(["poolVotingThresholds", "motionNoConfidence"], 2)
    ),
    "conway_bad_credential": lambda c: c.edit(
        "conway", _set(["committee", "members"], {"foo-ab": 1})
    ),
    "conway_bad_cred_hash": lambda c: c.edit(
        "conway", _set(["committee", "members"], {"keyHash-ab": 1})
    ),
    "conway_bad_url_type": lambda c: c.edit("conway", _set(["constitution", "anchor", "url"], 5)),
    # A repeated object key: aeson keeps the first value, Python's json the last.
    "dup_shelley_k0_first": lambda c: c.edit("shelley", _sub(r"\{", '{"securityParam": 0,')),
    "dup_shelley_k0_last": lambda c: c.edit(
        "shelley", lambda s: s[: s.rindex("}")] + ',"securityParam": 0}'
    ),
    "dup_shelley_rho_first": lambda c: c.edit(
        "shelley", _sub(r'"rho":\s*([0-9.eE+-]+)', r'"rho": 2, "rho": \1')
    ),
    "dup_shelley_rho_last": lambda c: c.edit(
        "shelley", _sub(r'"rho":\s*([0-9.eE+-]+)', r'"rho": \1, "rho": 2')
    ),
    "dup_alonzo_first": lambda c: c.edit("alonzo", _sub(r"\{", '{"maxValueSize": -1,')),
    "dup_conway_first": lambda c: c.edit("conway", _sub(r"\{", '{"govActionLifetime": "x",')),
    "dup_byron_k0_first": lambda c: c.edit(
        "byron", _sub(r'"protocolConsts":\s*\{', '"protocolConsts": {"k": 0,')
    ),
    # A non-number where a Scientific (BoundedRatio) or an integral is parsed.
    "sci_shelley_asc_string": lambda c: c.edit("shelley", _set(["activeSlotsCoeff"], "0.05")),
    "sci_shelley_rho_string": lambda c: c.edit(
        "shelley", _set(["protocolParams", "rho"], "0.003")
    ),
    "sci_alonzo_price_string": lambda c: c.edit(
        "alonzo", _set(["executionPrices", "prSteps"], "0.1")
    ),
    "sci_conway_threshold_string": lambda c: c.edit(
        "conway", _set(["poolVotingThresholds", "motionNoConfidence"], "0.5")
    ),
    "sci_conway_refscript_string": lambda c: c.edit(
        "conway", _set(["minFeeRefScriptCostPerByte"], "1")
    ),
    "sci_shelley_asc_ratio_string": lambda c: c.edit(
        "shelley", _set(["activeSlotsCoeff"], {"numerator": "1", "denominator": 20})
    ),
    "sci_shelley_minfee_string": lambda c: c.edit(
        "shelley", _set(["protocolParams", "minFeeA"], "44")
    ),
    "sci_conway_drep_deposit_string": lambda c: c.edit("conway", _set(["dRepDeposit"], "1")),
    # Zero era parameters Haskell divides by after the database opens.
    "shelley_epoch_length_zero": _EPOCH_LEN_ZERO,
    "byron_slot_duration_zero": _BYRON_SD_ZERO,
    # Two zero parameters at once: which one 11.2.4 dies on.
    # Two zero parameters at once: which one 11.2.4 dies on.
    "zero_byron_sd_and_epoch_len": _all(_BYRON_SD_ZERO, _EPOCH_LEN_ZERO),
    "zero_epoch_len_and_slot_ns": _all(_EPOCH_LEN_ZERO, _SLOT_LEN_NS),
    "zero_byron_sd_and_slot_ns": _all(_BYRON_SD_ZERO, _SLOT_LEN_NS),
    # Contents vibe does not decode yet (strict xfails, owners m7.4.18 / Byron).
    "shelley_initialfunds_neg_coin": lambda c: c.edit(
        "shelley", _set(["initialFunds"], {"60" + "00" * 28: -1})
    ),
    "byron_avvm_bad": lambda c: c.edit("byron", _set(["avvmDistr"], {"zz": "1"})),
    "byron_nonavvm_bad": lambda c: c.edit("byron", _set(["nonAvvmBalances"], {"zz": "1"})),
    "byron_heavy_bad": lambda c: c.edit("byron", _set(["heavyDelegation"], {"zz": 1})),
}
"""Every case: an edit of a copied base configuration directory."""

CASES.update({f"byron_sd_{k}": _byron_slot_duration(v) for k, v in SLOT_DURATIONS.items()})


def build_case(dialect: str, name: str, dest: Path) -> Path:
    """Copy the ``dialect`` base configuration to ``dest``, apply case ``name``; return
    the configuration file's path. ``dest`` must not exist.
    """
    src, config_name = BASES[dialect]
    shutil.copytree(src, dest)
    (dest / "topology.json").write_text(json.dumps(NO_PEER_TOPOLOGY))
    CASES[name](_Case(dest, config_name))
    return dest / config_name


# ---------------------------------------------------------------------------
# Running the node and reading what it printed
# ---------------------------------------------------------------------------

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_GLUED_TRACE = re.compile(r'\{"at":|\[\d{4}-\d\d-\d\d \d\d:')
"""A trace line (machine or human format) that starts on the same line as an error."""


def extract_error_lines(log: str, case_dir: str) -> list[str]:
    """The lines cardano-node printed when it stopped, with ``case_dir`` as ``<cfg>``.

    Kept: the ``CardanoProtocolInstantiationError (…)`` ``Show`` line, the
    ``cardano-node: …`` line and the indented lines that continue it (a
    cardano-config error, or a ``CallStack``). Trace lines (JSON objects,
    or ``[time][host:namespace]`` lines) are dropped, also when one is glued
    to the end of an error line.
    """
    out: list[str] = []
    keep = False
    for raw in _ANSI.sub("", log).splitlines():
        line = _GLUED_TRACE.split(raw, maxsplit=1)[0] if not raw.startswith('{"at":') else ""
        if line.startswith(("CardanoProtocolInstantiationError", "cardano-node: ")):
            keep = True
            out.append(line)
        elif keep and line.startswith(("  ", "CallStack")):
            out.append(line)
        else:
            keep = False
    return [line.replace(case_dir, "<cfg>") for line in out]


def _image(args: argparse.Namespace) -> str:
    return args.image or os.environ.get("VIBE_ORACLE_IMAGE") or DEFAULT_IMAGE


def _run_batch(image: str, cases_dir: Path, logs_dir: Path, script: str) -> None:
    subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none",
            "-v", f"{cases_dir}:/cases:ro", "-v", f"{logs_dir}:/out",
            "--entrypoint", "sh", image, "-c", script,
        ],
        check=True,
    )  # fmt: skip


def record_errors(image: str, timeout_s: int) -> dict[str, Any]:
    """Run every (dialect, case) and return ``{"<dialect>/<case>": {"exit", "lines"}}``."""
    with tempfile.TemporaryDirectory() as tmp:
        cases_dir, logs_dir = Path(tmp) / "cases", Path(tmp) / "logs"
        cases_dir.mkdir()
        logs_dir.mkdir()
        logs_dir.chmod(0o777)
        names: list[tuple[str, str, str]] = []
        for dialect in BASES:
            for name in CASES:
                d = f"{dialect}-{name}"
                cfg = build_case(dialect, name, cases_dir / d)
                names.append((dialect, name, cfg.name))
        script = (
            "for d in /cases/*/; do n=$(basename $d); c=config.json; "
            f"timeout {timeout_s} {NODE} run --config $d$c --topology $d/topology.json "
            "--database-path /tmp/db-$n --socket-path /tmp/s-$n > /out/$n.log 2>&1; "
            "echo $? > /out/$n.exit; done"
        )
        _run_batch(image, cases_dir, logs_dir, script)
        result: dict[str, Any] = {}
        for dialect, name, _cfg in names:
            n = f"{dialect}-{name}"
            code = int((logs_dir / f"{n}.exit").read_text())
            log = (logs_dir / f"{n}.log").read_text(errors="replace")
            result[f"{dialect}/{name}"] = {
                "exit": "running" if code == 124 else code,
                "lines": extract_error_lines(log, f"/cases/{n}"),
            }
        return result


def _with_startup_traces(cfg: dict[str, Any]) -> dict[str, Any]:
    """Turn on the ``Startup`` namespace at ``Info``, machine format on stdout (TraceOptions)."""
    if "Configuration" in cfg:
        tracing = cfg["Configuration"].setdefault("HermodTracing", {})
        options = tracing.setdefault("TraceOptions", {})
    else:
        cfg["UseTraceDispatcher"] = True
        options = cfg.setdefault("TraceOptions", {})
    root = options.setdefault("", {"severity": "Notice"})
    root["backends"] = ["Stdout MachineFormat"]
    options["Startup"] = {"severity": "Info"}
    return cfg


_STARTUP_NS = ("Startup.Common", "Startup.Byron", "Startup.ShelleyBased")


def record_startup(image: str, timeout_s: int) -> dict[str, Any]:
    """The startup trace values for every official configuration."""
    with tempfile.TemporaryDirectory() as tmp:
        cases_dir, logs_dir = Path(tmp) / "cases", Path(tmp) / "logs"
        cases_dir.mkdir()
        logs_dir.mkdir()
        logs_dir.chmod(0o777)
        for name, (src, config_name) in OFFICIAL.items():
            d = cases_dir / name
            shutil.copytree(src, d, ignore=shutil.ignore_patterns("*.log", "db"))
            cfg = _with_startup_traces(_load_config(d / config_name))
            (d / "config.json").write_text(json.dumps(cfg, indent=2))
            (d / "topology.json").write_text(json.dumps(NO_PEER_TOPOLOGY))
        script = (
            "for d in /cases/*/; do n=$(basename $d); "
            f"timeout {timeout_s} {NODE} run --config $d/config.json --topology $d/topology.json "
            "--database-path /tmp/db-$n --socket-path /tmp/s-$n > /out/$n.log 2>&1; done; true"
        )
        _run_batch(image, cases_dir, logs_dir, script)
        result: dict[str, Any] = {}
        for name in OFFICIAL:
            entries: list[dict[str, Any]] = []
            for line in (logs_dir / f"{name}.log").read_text(errors="replace").splitlines():
                if not line.startswith("{"):
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if obj.get("ns") in _STARTUP_NS:
                    data = dict(obj.get("data") or {})
                    data.pop("nodeStartTime", None)  # the run's own clock
                    data.pop("configPath", None)  # the container's path
                    entries.append({"ns": obj["ns"], "data": data})
            result[name] = entries
        return result


def _start_now(d: Path, config_name: str) -> str:
    """Move the Byron and Shelley system start to a few seconds from now; rehash both."""
    now = int(time.time()) + 5
    iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    case = _Case(d, config_name)
    case.edit("shelley", _sub(r'"systemStart":\s*"[^"]*"', f'"systemStart": "{iso}"'))
    case.edit("byron", _sub(r'"startTime":\s*\d+', f'"startTime": {now}'))
    return iso


def record_queries(image: str) -> dict[str, Any]:
    """``query protocol-state`` and ``query protocol-parameters`` on a fresh devnet and the
    legacy compare configuration, with the Shelley genesis hash each was started with.
    """
    result: dict[str, Any] = {}
    sources = {
        "devnet": (OFFICIAL["devnet"][0], "configuration.yaml"),
        "compare-legacy": BASES["leg"],
    }
    for name, (src, config_name) in sources.items():
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / name
            shutil.copytree(src, d)
            cfg = _load_config(d / config_name)
            (d / "config.json").write_text(json.dumps(cfg, indent=2))
            (d / "topology.json").write_text(json.dumps(NO_PEER_TOPOLOGY))
            _start_now(d, "config.json")
            magic = json.loads((d / "shelley-genesis.json").read_text())["networkMagic"]
            sg_hash = hashlib.blake2b(
                (d / "shelley-genesis.json").read_bytes(), digest_size=32
            ).hexdigest()
            queries = ["protocol-parameters"] + (["protocol-state"] if name == "devnet" else [])
            q = " ".join(
                f"echo '=={x}'; {CLI} latest query {x} --testnet-magic {magic} "
                f"--socket-path /tmp/s;"
                for x in queries
            )
            script = (
                f"{NODE} run --config /cfg/config.json --topology /cfg/topology.json "
                "--database-path /tmp/db --socket-path /tmp/s > /tmp/node.log 2>&1 & pid=$!; "
                "for i in $(seq 1 60); do [ -S /tmp/s ] && break; sleep 1; done; sleep 8; "
                f"{q} kill $pid"
            )
            proc = subprocess.run(
                [
                    "docker", "run", "--rm", "--network", "none", "-v", f"{d}:/cfg:ro",
                    "--entrypoint", "sh", image, "-c", script,
                ],
                capture_output=True, text=True, check=False, timeout=300,
            )  # fmt: skip
            outputs: dict[str, Any] = {}
            for block in proc.stdout.split("==")[1:]:
                head, _, body = block.partition("\n")
                outputs[head.strip()] = json.loads(body)
            result[name] = {"shelley_genesis_hash": sg_hash, **outputs}
    return result


GHC_IMAGE = "vibe-node/ledger-oracle-toolchain:11.2.4"
"""An image with GHC 9.6.7 (base 4.18.3.0, what cardano-node 11.2.4 is built with):
the ledger oracle's ``toolchain`` stage (``docker build --target toolchain``,
infra/ledger-oracle/README.md); override with ``--ghc-image``."""

_READ_NATURAL_HS = """\
import Numeric.Natural (Natural)
import System.IO
import Text.Read (readEither)

main :: IO ()
main = do
  hSetEncoding stdout utf8
  ls <- lines <$> getContents
  mapM_ (putStrLn . either ("L " ++) (("R " ++) . show) . readNat . map (toEnum . read) . words) ls
  where
    readNat :: String -> Either String Natural
    readNat = readEither
"""
"""``Text.Read.readEither @Natural`` on each input line (code points, space-separated):
``R <value>`` or ``L <error>``."""


def read_natural_inputs(seed: int = 4, count: int = 3000) -> list[str]:
    """The ``read_natural`` golden inputs: every :data:`SLOT_DURATIONS` string, then
    ``count`` seeded strings: half near-numbers (space-like characters,
    parentheses, a sign, a decimal, hex, octal, binary, fraction or exponent
    literal, sometimes with one character changed), half random strings over the
    characters those use.
    """
    import random

    rng = random.Random(seed)
    spaces = [" ", " ", "", "", "", "\t", "\n", "\r", "\v", "\f", "\xa0", "\x85", "\u2003"]
    alphabet = list(" ()-+0123456789xXoObBeE.\t\n\xa0\x85_aFf',~") + ["\u2003", "\xac"]

    def sp() -> str:
        return "".join(rng.choice(spaces) for _ in range(rng.randint(0, 2)))

    def literal() -> str:
        n = rng.choice([0, rng.randint(0, 10 ** rng.randint(1, 25))])
        return rng.choice(
            [str(n), str(n), str(n), f"0x{n:x}", f"0X{n:X}", f"0o{n:o}", f"0O{n:o}", f"0{n}",
             f"0b{n:b}",
             f"{n}.{rng.randint(0, 99)}", f"{n}e{rng.randint(0, 5)}", f"{n}E-1", f"{n}e+2",
             f"{n}.", f"{n}e", "0x", "0o"]
        )  # fmt: skip

    def near() -> str:
        body = rng.choice(["", "", "", "", "-", "- ", "+", "--"]) + literal()
        for _ in range(rng.randint(0, 3)):
            body = (
                rng.choice(["(", "( "])
                + sp()
                + body
                + sp()
                + rng.choice([")", ")", ")", " )", ""])
            )
        x = sp() + body + sp()
        if x and rng.random() < 0.15:
            i = rng.randrange(len(x))
            x = x[:i] + rng.choice(alphabet) + x[i + 1 :]
        return x

    out = list(dict.fromkeys(SLOT_DURATIONS.values()))
    while len(out) < len(SLOT_DURATIONS) + count:
        if rng.random() < 0.5:
            out.append(near())
        else:
            out.append("".join(rng.choice(alphabet) for _ in range(rng.randint(0, 10))))
    return out


def record_read_natural(ghc_image: str) -> dict[str, Any]:
    """Run GHC's ``readEither @Natural`` on :func:`read_natural_inputs`."""
    inputs = read_natural_inputs()
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        (d / "ReadNat.hs").write_text(_READ_NATURAL_HS)
        (d / "inputs.txt").write_text(
            "".join(" ".join(str(ord(ch)) for ch in x) + "\n" for x in inputs)
        )
        script = (
            "ghc --numeric-version > /w/ghc.txt && ghc-pkg field base version --simple-output "
            "--global > /w/base.txt && cd /tmp && cp /w/ReadNat.hs . && "
            "ghc -O0 -o readnat ReadNat.hs > /dev/null && ./readnat < /w/inputs.txt > /w/out.txt"
        )
        d.chmod(0o777)
        subprocess.run(
            [
                "docker", "run", "--rm", "--network", "none", "-v", f"{d}:/w",
                "--entrypoint", "sh", ghc_image, "-c", script,
            ],
            check=True,
        )  # fmt: skip
        outputs = (d / "out.txt").read_text(encoding="utf-8").splitlines()
        ghc = (d / "ghc.txt").read_text().strip()
        base = (d / "base.txt").read_text().strip()
    if len(outputs) != len(inputs):
        raise RuntimeError(f"{len(outputs)} results for {len(inputs)} inputs")
    cases = []
    for x, line in zip(inputs, outputs, strict=True):
        tag, _, rest = line.partition(" ")
        cases.append(
            {"input": x, "value": int(rest)} if tag == "R" else {"input": x, "error": rest}
        )
    return {"ghc": ghc, "base": base, "cases": cases}


def _image_id(image: str) -> str:
    """The local image ID (``docker image inspect``) the goldens were recorded with."""
    proc = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", image],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return proc.stdout.strip()


def _write(name: str, data: dict[str, Any], image: str) -> None:
    VECTORS.mkdir(parents=True, exist_ok=True)
    meta = {
        "producer": "vibe.tools.oracle.genesis_oracle",
        "cardano_node": "11.2.4 (git rev 206291115de9cc2c6661827e60748468062f421b)",
        "image": image,
        "image_id": _image_id(image),
    }
    (VECTORS / f"{name}.json").write_text(json.dumps({"meta": meta, **data}, indent=1) + "\n")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="genesis_oracle", description=__doc__.split("\n")[0])
    p.add_argument("what", choices=["errors", "startup", "queries", "read-natural", "all"])
    p.add_argument("--image", default=None)
    p.add_argument("--ghc-image", default=GHC_IMAGE, help="GHC 9.6.7 image (read-natural)")
    p.add_argument("--timeout", type=int, default=6, help="seconds a starting node may run")
    args = p.parse_args(argv)
    image = _image(args)
    if args.what in ("errors", "all"):
        _write("errors", {"cases": record_errors(image, args.timeout)}, image)
    if args.what in ("startup", "all"):
        _write("startup", {"configs": record_startup(image, max(args.timeout, 10))}, image)
    if args.what in ("queries", "all"):
        _write("queries", {"configs": record_queries(image)}, image)
    if args.what in ("read-natural", "all"):
        _write("read_natural", record_read_natural(args.ghc_image), args.ghc_image)
    return 0


if __name__ == "__main__":
    sys.exit(main())
