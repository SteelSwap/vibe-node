"""HTTP wrapper around the CDDL tools the Haskell test suites call (the CDDL sidecar).

Haskell counterparts (cardano-node 11.2.4 pins, vendor/pins.toml):

* cardano-diffusion ``protocols-cddl`` (ouroboros-network 2.1.1.0,
  ``vendor/ouroboros-network/cardano-diffusion/protocols/cddl/Main.hs``):
  each spec is resolved with ``cddlc -u -2 -t cddl`` and
  ``CDDL_INCLUDE_PATH=<specs dir>:`` (Main.hs:265-311), an encoding is
  validated with ``cddl <spec> validate -`` on stdin (Main.hs:405-419), and
  instances are generated with ``cddl <spec> generate N`` then turned into
  CBOR one line at a time by ``diag2cbor.rb -`` (Main.hs:790-806).
* ouroboros-consensus 5.5.0.0 ``Test.Util.Serialisation.CDDL``
  (``vendor/ouroboros-consensus/ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/CDDL.hs:46-64``):
  ``cuddle validate-cbor RULE FILE SPEC -f binary``, on specs that
  ``Test.Consensus.Cardano.GenCDDLs`` resolves with ``cddlc`` against the
  ledger era CDDLs and patches with ``fixupLedgerCDDL``
  (``vendor/ouroboros-consensus/ouroboros-consensus-cardano/test/cardano-test/Test/Consensus/Cardano/GenCDDLs.hs:37-121``).

Spec ids (``GET /specs`` lists them with their tool and default rule):

``network/<name>``
    ``cardano-diffusion/protocols/cddl/specs/<name>.cddl``; validated with Ruby
    ``cddl``, as Main.hs does. The default rule is the spec's first rule.
``consensus/ntn-block``, ``ntn-header``, ``ntn-tx``, ``ntn-txid``
    The four node-to-node specs of GenCDDLs.hs:47-59 (block and tx with
    ``fixupLedgerCDDL``); validated with ``cuddle`` at the rules of
    ``Test.Consensus.Cardano.Golden`` (Golden.hs:28-34).
``consensus/disk-chunk``, ``disk-blocks-dat``, ``disk-state-file``, ``disk-ledger-state``, ``disk-header-state``
    ``ouroboros-consensus-cardano/cddl/disk/**``. No Haskell test validates
    these (GenCDDLs only builds the node-to-node ones), so their include path
    and fixups are ours: the same as ``ntn-block`` plus the directories of the
    files they import. Validated with ``cuddle``.
``ledger/<era>``
    ``cardano-ledger/eras/<era>/impl/cddl/data/<era>.cddl`` (Byron:
    ``eras/byron/ledger/impl/cddl-spec/byron.cddl``), self-contained, validated
    with ``cuddle``, the tool cardano-ledger's own CDDL tests use.

Endpoints:

``GET /health``
    ``{"status": "ok", "tools": {...versions...}}``.
``GET /specs`` and ``GET /spec/<id>``
    The catalogue, and one resolved spec text.
``POST /validate`` ``{"spec", "rule"?, "cbor_hex", "overrides"?}``
    ``{"valid": bool, "verdict", "tool", "rule", "stdout", "stderr"}``.
    ``valid`` is the tool's exit status, as in Main.hs ``unpackResult`` and
    CDDL.hs. Both tools also exit non-zero when they cannot run the check at
    all, so ``verdict`` says which failure it was (``_verdict``): ``valid``,
    ``invalid`` (the schema check failed), or ``malformed`` (the input is not
    one well-formed CBOR item). A check the tool could not run (unknown rule,
    spec it cannot parse, crash) is HTTP 422, never a verdict.
``POST /generate`` ``{"spec", "rule"?, "n", "seed", "overrides"?}``
    ``{"instances": [{"diag", "cbor_hex"}...]}`` from Ruby ``cddl generate``
    with Ruby's PRNG seeded by ``srand(seed)``, each line through
    ``diag2cbor.rb``. The same seed gives the same instances.
``GET /vectors/peer-sharing``
    MsgSharePeers messages encoded at image build time by the unmodified
    ouroboros-network ``encodeRemoteAddress`` (see haskell/app/Main.hs).

Any other spec can be named by its path, ``vendor/<path>.cddl``; it gets the
tool and include path of its tree (``_lookup``).

A rule other than a ``network/*`` spec's first rule is validated by
prepending ``vibe-cddl-root = <rule>`` (Ruby ``cddl`` always starts at the
first rule). The sidecar is a verification tool: it never runs in CI.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VENDOR = Path(os.environ.get("VENDOR_DIR", "/vendor"))
TIMEOUT_S = float(os.environ.get("CDDL_TIMEOUT_S", "300"))
VECTORS = Path(os.environ.get("VECTORS_DIR", "/opt/vectors"))
CDDL_GEM_BIN = "/opt/gems/cddl/bin/cddl"
CDDL_ENV = {
    "GEM_HOME": "/opt/gems/cddl",
    "GEM_PATH": "/opt/gems/cddl",
    "RUBY_THREAD_VM_STACK_SIZE": "5000000",
}
ROOT_RULE = "vibe-cddl-root"
# Seed Ruby's default PRNG (Kernel#rand, Array#sample: cddl and
# regexp-examples) and make the one unseeded ``Random.new`` in cddl 0.12.9
# (lib/cddl.rb:482, sized byte strings) draw its seed from it, so a seed
# fixes every generated instance.
_SEEDED_CDDL = (
    "srand(Integer(ARGV.shift)); "
    "class << Random; alias_method :vibe_new, :new; "
    "def new(*a) = a.empty? ? vibe_new(rand(2**64)) : vibe_new(*a); end; "
    "prog = ARGV.shift; $0 = prog; load prog"
)
_RULE_RE = re.compile(r"^[A-Za-z@_$][A-Za-z0-9@_$.\-]*$")

NETWORK = VENDOR / "ouroboros-network/cardano-diffusion/protocols/cddl/specs"
CONSENSUS = VENDOR / "ouroboros-consensus/ouroboros-consensus-cardano/cddl"
LEDGER = VENDOR / "cardano-ledger/eras"
ERAS = ("shelley", "allegra", "mary", "alonzo", "babbage", "conway", "dijkstra")


def _era_file(era: str) -> Path:
    if era == "byron":
        return LEDGER / "byron/ledger/impl/cddl-spec/byron.cddl"
    return LEDGER / f"{era}/impl/cddl/data/{era}.cddl"


# GenCDDLs.hs:99-121: the eight era directories, then the consensus cddl dir.
_CONSENSUS_INCLUDE = [str(_era_file(e).parent) for e in ("byron", *ERAS)] + [str(CONSENSUS)]

# GenCDDLs.hs:72-96 (fixupLedgerCDDL), the same sed scripts in the same order.
_FIXUPS = [
    ["-i", r"s/\(alonzo\.distinct_bytes = \)/\1 bytes ;\//g"],
    ["-i", r"s/\(babbage\.distinct_bytes = \)/\1 bytes ;\//g"],
    ["-i", r"s/\(conway\.distinct_bytes = \)/\1 bytes ;\//g"],
    ["-i", r"s/\(dijkstra\.distinct_bytes = \)/\1 bytes ;\//g"],
    ["-i", r"s/\([yaoye]\.address = \)/\1 bytes ;/g"],
    ["-i", r"s/\(reward_account = \)/\1 bytes ;/g"],
    [
        "-i",
        "-z",
        r"s/unit_interval = #6\.30(\[\n\s*1,\n\s*2,\n\])/unit_interval = #6.30([uint, uint])/g",
    ],
    ["-i", r"s/\(chain_code: bytes\)/\1, ;/g"],
]


# The disk CDDLs are checked by no Haskell test, and two rules have drifted
# from the encoders that write the files (docs/specs/gap-analysis.md, "Disk
# CDDLs vs the Haskell encoders"). Each fix-up makes the rule say what the
# Haskell encoder at the pinned commit writes; without them the Haskell disk
# goldens themselves fail. (regex, replacement, Haskell encoder)
_DISK_FIXUPS = [
    (
        # Bound gained boundNextPerasRound; ``encode`` writes 4 fields
        # (ouroboros-consensus .../HardFork/History/Summary.hs:573-581).
        r"^(bound = \[\n\s*relativeTime,\n\s*slotno,\n\s*epochno,\n)",
        r"\1  uint .size 8,\n",  # PerasRoundNo, a Word64 (base.cddl roundno)
        "Summary.hs:573-581",
    ),
    (
        # encodeShelleyLedgerState writes 3 fields; latestPerasCertRound is
        # not on disk (ouroboros-consensus-cardano .../Shelley/Ledger/Ledger.hs:829-845).
        r"(^shelleyLedgerState<eraSt2> = \[\n(?:\s*[^\n]+,\n){2}\s*shelleyTransition,\n)"
        r"\s*latestPerasCertRound,\n",
        r"\1",
        "Ledger.hs:829-845",
    ),
    (
        # PraosState's last slot is written with the generic ``Serialise
        # (WithOrigin SlotNo)`` (``[0]`` / ``[1, slot]``, cardano-base
        # cardano-slotting/src/Cardano/Slotting/Slot.hs:54-63), not base.cddl's
        # ``withOrigin`` (ouroboros-consensus-protocol .../Protocol/Praos.hs:298-322).
        r"(^praosState = \[\n\s*)withOrigin<slotno>,",
        r"\1([0] / [1, slotno]),",
        "Praos.hs:298-322",
    ),
    (
        # ExtLedgerState gained its PerasState: ``encodeExtLedgerState`` writes
        # [ledgerState, headerState, perasState] (ouroboros-consensus
        # .../Ledger/Extended.hs:411-433) and ``encodePerasState`` writes
        # [resolver, strictMaybe roundNo] (.../Ledger/Peras.hs:76-88). The
        # epoch-context resolver has no CDDL; it stays ``any``.
        r"(^extLedgerState = \[\n\s*ledgerState,\n\s*headerState,\n)",
        r"\1  [any, [] / [uint .size 8]],\n",
        "Extended.hs:411-433, Peras.hs:76-88",
    ),
]


_RULE_END = r"(?=^[A-Za-z@_$][^\n]*=|\Z)"  # a rule runs to the next "name ... =" line


def _split_generics(text: str, user: str, generics: tuple[str, ...]) -> str:
    """Give rule ``user`` private copies of the generic rules it instantiates.

    cuddle 1.8.0.0 mis-validates the second instantiation of a generic rule
    in one spec: ``stateFile.cddl`` instantiates ``telescope8`` (and
    ``currentEra``) once for ``ledgerState`` and once for
    ``headerStateChainDep``, and cuddle then rejects the Haskell
    ``ChainDepState`` goldens it accepts in ``headerstate.cddl`` alone. Copies
    under new names are the same types, so this changes no verdict but the
    tool's.
    """
    for g in generics:
        m = re.search(rf"^{g}<[^>]*>\s*=.*?{_RULE_END}", text, re.MULTILINE | re.DOTALL)
        if m is None:
            raise BadRequest(f"generic {g} not found while splitting it for {user}")
        clone = m.group(0)
        for g2 in generics:
            clone = re.sub(rf"\b{g2}<", f"vibe-{user}-{g2}<", clone)
        text = f"{text}\n{clone}"

    def private(mm: re.Match) -> str:
        body = mm.group(0)
        for g2 in generics:
            body = re.sub(rf"\b{g2}<", f"vibe-{user}-{g2}<", body)
        return body

    text, count = re.subn(
        rf"^{user}\s*=.*?{_RULE_END}", private, text, count=1, flags=re.MULTILINE | re.DOTALL
    )
    if count != 1:
        raise BadRequest(f"rule {user} not found while splitting generics")
    return text


@dataclass(frozen=True)
class Spec:
    """One validatable spec."""

    id: str
    path: Path
    tool: str  # "cddl" (Ruby) or "cuddle"
    rule: str | None  # default rule; None = first rule (Ruby cddl)
    include: tuple[str, ...] = ()  # CDDL_INCLUDE_PATH for cddlc; () = no cddlc
    fixup: bool = False
    source: str = ""
    disk_fixup: bool = False
    split: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (user, generics) for _split_generics


def _catalogue() -> dict[str, Spec]:
    specs: dict[str, Spec] = {}
    for name in (
        "handshake-node-to-node-v14",
        "handshake-node-to-client",
        "chain-sync",
        "block-fetch",
        "tx-submission2",
        "object-diffusion",
        "keep-alive",
        "local-tx-submission",
        "local-tx-monitor",
        "local-state-query",
        "peer-sharing-v14",
        "node-to-node-version-data-v14",
        "node-to-node-version-data-v16",
    ):
        specs[f"network/{name}"] = Spec(
            f"network/{name}",
            NETWORK / f"{name}.cddl",
            "cddl",
            None,
            (str(NETWORK),),
            source="cardano-diffusion protocols-cddl (Main.hs:273-311)",
        )
    ntn = CONSENSUS / "node-to-node"
    for sid, rel, rule, fix in (
        ("ntn-block", "blockfetch/block.cddl", "serialisedCardanoBlock", True),
        ("ntn-header", "chainsync/header.cddl", "header", False),
        ("ntn-tx", "txsubmission2/tx.cddl", "tx", True),
        ("ntn-txid", "txsubmission2/txId.cddl", "txId", False),
    ):
        specs[f"consensus/{sid}"] = Spec(
            f"consensus/{sid}",
            ntn / rel,
            "cuddle",
            rule,
            tuple(_CONSENSUS_INCLUDE),
            fix,
            source="GenCDDLs.withCDDLs + Golden.hs:28-34",
        )
    disk = CONSENSUS / "disk"
    disk_include = (*_CONSENSUS_INCLUDE, str(disk / "ledger"), str(ntn / "blockfetch"))
    telescopes = (("ledgerState", ("telescope8", "currentEra")),)
    for sid, rel, rule, split in (
        ("disk-chunk", "immutable/chunkFile.cddl", "chunkFile", ()),
        ("disk-blocks-dat", "volatile/blocksDatFile.cddl", "blockDatFile", ()),
        ("disk-state-file", "ledger/stateFile.cddl", "ledgerStateSnapshot", telescopes),
        ("disk-ledger-state", "ledger/ledgerstate.cddl", "ledgerState", ()),
        ("disk-header-state", "ledger/headerstate.cddl", "headerState", ()),
    ):
        specs[f"consensus/{sid}"] = Spec(
            f"consensus/{sid}",
            disk / rel,
            "cuddle",
            rule,
            disk_include,
            True,
            source="ouroboros-consensus-cardano/cddl/disk (no Haskell test; include path ours)",
            disk_fixup=True,
            split=split,
        )
    for era in ("byron", *ERAS):
        specs[f"ledger/{era}"] = Spec(
            f"ledger/{era}",
            _era_file(era),
            "cuddle",
            "block",
            source="cardano-ledger era CDDL (self-contained)",
        )
    return specs


SPECS = _catalogue()
_resolved: dict[str, str] = {}
_lock = threading.Lock()


class BadRequest(Exception):
    """A request the sidecar cannot serve (HTTP 400)."""


def _run(args: list[str], *, stdin: bytes = b"", env: dict[str, str] | None = None):
    full_env = {**os.environ, **(env or {})}
    return subprocess.run(
        args, input=stdin, capture_output=True, timeout=TIMEOUT_S, env=full_env, check=False
    )


def _resolve(spec: Spec) -> str:
    """The spec text the tool reads: cddlc output (plus fixups), or the file itself."""
    with _lock:
        if spec.id in _resolved:
            return _resolved[spec.id]
    if not spec.path.is_file():
        raise BadRequest(f"spec file missing: {spec.path} (is vendor/ mounted and initialised?)")
    if spec.include:
        include = ":".join((str(spec.path.parent), *spec.include)) + ":"
        proc = _run(
            ["cddlc", "-u", "-2", "-t", "cddl", str(spec.path)],
            env={"CDDL_INCLUDE_PATH": include},
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            raise BadRequest(f"cddlc failed for {spec.id}: {proc.stderr.decode(errors='replace')}")
        text = proc.stdout.decode()
    else:
        text = spec.path.read_text()
    if spec.fixup:
        with tempfile.TemporaryDirectory() as d:
            fp = Path(d) / "spec.cddl"
            fp.write_text(text)
            for args in _FIXUPS:  # Monad.void in GenCDDLs.hs:124-126: exit codes ignored
                _run(["sed", *args, str(fp)])
            text = fp.read_text()
    if spec.disk_fixup:
        for pattern, repl, cite in _DISK_FIXUPS:
            rule = re.match(r"\^?\(?\^?([A-Za-z]+)", pattern).group(1)
            if not re.search(rf"^{rule}\b", text, flags=re.MULTILINE):
                continue  # this spec does not include the rule
            text, count = re.subn(pattern, repl, text, flags=re.MULTILINE)
            if count != 1:  # the CDDL changed: re-check the fix-up against the encoder
                raise BadRequest(f"disk fix-up for {rule} ({cite}) no longer applies to {spec.id}")
    for user, generics in spec.split:
        text = _split_generics(text, user, generics)
    with _lock:
        _resolved[spec.id] = text
    return text


def _lookup(sid: object) -> Spec:
    """A catalogue spec by id, or by its ``vendor/...cddl`` path.

    A path outside the catalogue (say ``cddl/base.cddl``) gets the tool and
    include path of its tree: network specs Ruby ``cddl``, everything else
    ``cuddle`` after ``cddlc`` with the consensus include path.
    """
    if isinstance(sid, str) and sid in SPECS:
        return SPECS[sid]
    if not (isinstance(sid, str) and sid.startswith("vendor/") and sid.endswith(".cddl")):
        raise BadRequest(f"unknown spec {sid!r}; GET /specs lists them, or pass a vendor/ path")
    path = (VENDOR / sid.removeprefix("vendor/")).resolve()
    if not path.is_relative_to(VENDOR.resolve()) or not path.is_file():
        raise BadRequest(f"no spec file {sid!r} under vendor/")
    for spec in SPECS.values():
        if spec.path.resolve() == path:
            return spec
    if path.is_relative_to(NETWORK.resolve()):
        spec = Spec(sid, path, "cddl", None, (str(NETWORK),), source="vendor path")
    elif path.is_relative_to(LEDGER.resolve()):
        spec = Spec(sid, path, "cuddle", None, source="vendor path")
    else:
        spec = Spec(sid, path, "cuddle", None, tuple(_CONSENSUS_INCLUDE), True, "vendor path")
    with _lock:
        SPECS.setdefault(sid, spec)
    return spec


def _spec_and_rule(body: dict) -> tuple[Spec, str | None, str]:
    spec = _lookup(body.get("spec"))
    rule = body.get("rule") or spec.rule
    if rule is not None and not _RULE_RE.match(rule):
        raise BadRequest(f"bad rule name {rule!r}")
    text = _override(_resolve(spec), body.get("overrides") or {})
    if spec.tool == "cddl" and rule is not None:
        text = f"{ROOT_RULE} = {rule}\n{text}"
    return spec, rule, text


def _override(text: str, overrides: dict) -> str:
    """Replace whole rule definitions: ``{"point": "[] / [word64, bstr .size 32]"}``.

    The network specs type points, tips, headers, blocks and transactions as
    ``any`` (network.base.cddl) because the codecs are polymorphic; a caller
    that needs the Cardano instantiation substitutes it here. The original
    definition is renamed out of the way (it must be on one line, as cddlc
    writes the ``any`` rules), and the override is appended.
    """
    if not isinstance(overrides, dict):
        raise BadRequest("overrides must be an object {rule: definition}")
    for name, definition in overrides.items():
        if (
            not isinstance(name, str)
            or not _RULE_RE.match(name)
            or not isinstance(definition, str)
        ):
            raise BadRequest(f"bad override {name!r}")
        pattern = re.compile(rf"^{re.escape(name)}(\s*=[^\n]*)$", re.MULTILINE)
        text, count = pattern.subn(rf"vibe-replaced-{name}\1", text)
        if count != 1:
            raise BadRequest(f"override {name!r}: expected one definition, found {count}")
        text = f"{text}\n{name} = {definition}\n"
    return text


def _cbor(body: dict) -> bytes:
    try:
        return bytes.fromhex(body["cbor_hex"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BadRequest(f"cbor_hex missing or not hex: {exc}") from None


class ToolError(Exception):
    """The tool could not run the check (HTTP 422): not a verdict on the input."""


# cuddle 1.8.0.0 reports a CBOR decoding failure of the input on stderr after
# "CBOR validation failed:"; any other stderr report there (RuleDoesNotExist,
# a spec parse error) means the check did not run.
_CUDDLE_MALFORMED = re.compile(r"^(DecodingFailed|LeftoverBytes)\b", re.MULTILINE)


def _verdict(tool: str, data: bytes, proc: subprocess.CompletedProcess) -> str:
    """``valid``, ``invalid`` or ``malformed``; raises ``ToolError`` otherwise.

    Both tools exit 1 for a schema failure and for a check they could not run,
    so the exit status alone cannot tell "vibe's bytes are wrong" from "the
    rule does not exist". The markers are the tools' own: Ruby cddl 0.12.9
    prints ``CDDL validation failure (`` (lib/cddl.rb:837) and falls back to
    JSON when CBOR decoding fails (bin/cddl ``validate``), so a JSON parse
    error means the input was not one CBOR item; cuddle prints ``Validation
    successful`` / ``Validation failed`` on stdout for a check it ran.
    """
    out = proc.stdout.decode(errors="replace")
    err = proc.stderr.decode(errors="replace")
    if not data:
        return "malformed"
    if tool == "cddl":
        if proc.returncode == 0:
            return "valid"
        if "CDDL validation failure (" in err:
            return "invalid"
        if "JSON::ParserError" in err:
            return "malformed"
    else:
        if proc.returncode == 0 and "Validation successful" in out:
            return "valid"
        if proc.returncode != 0 and re.search(r"^Validation failed$", out, re.MULTILINE):
            return "invalid"
        if proc.returncode != 0 and _CUDDLE_MALFORMED.search(err):
            return "malformed"
    raise ToolError(
        f"{tool} could not run the check (exit {proc.returncode}): {(err or out).strip()[-2000:]}"
    )


def validate(body: dict) -> dict:
    """Validate one CBOR item against a spec rule with the spec's tool."""
    spec, rule, text = _spec_and_rule(body)
    data = _cbor(body)
    with tempfile.TemporaryDirectory() as d:
        sp = Path(d) / "spec.cddl"
        sp.write_text(text)
        if spec.tool == "cddl":
            proc = _run(["cddl", str(sp), "validate", "-"], stdin=data)
        else:
            cf = Path(d) / "testcase.cbor"
            cf.write_bytes(data)
            proc = _run(["cuddle", "validate-cbor", rule, str(cf), str(sp), "-f", "binary"])
    verdict = _verdict(spec.tool, data, proc)
    return {
        "valid": proc.returncode == 0 and verdict == "valid",
        "verdict": verdict,
        "tool": spec.tool,
        "spec": spec.id,
        "rule": rule,
        "stdout": proc.stdout.decode(errors="replace")[:4000],
        "stderr": proc.stderr.decode(errors="replace")[:4000],
    }


def generate(body: dict) -> dict:
    """``n`` instances of a rule from Ruby ``cddl generate``, seeded by ``srand(seed)``."""
    spec, rule, text = _spec_and_rule(body)
    if spec.tool != "cddl" and rule is not None:
        text = f"{ROOT_RULE} = {rule}\n{text}"
    try:
        n = int(body.get("n", 1))
        seed = int(body["seed"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BadRequest(f"n and seed must be integers: {exc}") from None
    if not 1 <= n <= 1000:
        raise BadRequest("n must be in 1..1000")
    with tempfile.TemporaryDirectory() as d:
        sp = Path(d) / "spec.cddl"
        sp.write_text(text)
        proc = _run(
            [
                "ruby",
                "-e",
                _SEEDED_CDDL,
                str(seed),
                CDDL_GEM_BIN,
                str(sp),
                "generate",
                str(n),
            ],
            env=CDDL_ENV,
        )
    if proc.returncode != 0:
        return {"error": proc.stderr.decode(errors="replace")[-4000:], "instances": []}
    instances = []
    for line in proc.stdout.decode().splitlines():
        if not line.strip():
            continue
        conv = _run(["diag2cbor.rb", "-"], stdin=line.encode())
        if conv.returncode != 0:
            return {
                "error": f"diag2cbor.rb failed on {line!r}: {conv.stderr.decode(errors='replace')}",
                "instances": instances,
            }
        instances.append({"diag": line, "cbor_hex": conv.stdout.hex()})
    return {"spec": spec.id, "rule": rule, "seed": seed, "instances": instances}


def _version(args: list[str]) -> str:
    try:
        proc = _run(args)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"unavailable: {exc}"
    lines = (proc.stdout or proc.stderr).decode(errors="replace").strip().splitlines()
    return lines[0] if lines else ""


def _gem_versions() -> dict[str, str]:
    out = {}
    for bundle in ("cddl", "cbor-diag", "cddlc"):
        specs_dir = Path(f"/opt/gems/{bundle}/specifications")
        out[bundle] = sorted(p.name.removesuffix(".gemspec") for p in specs_dir.glob("*.gemspec"))
    return out


_TOOLS: dict | None = None


def health() -> dict:
    """Liveness plus the tool versions."""
    global _TOOLS
    if _TOOLS is None:
        _TOOLS = {
            "ruby": _version(["ruby", "--version"]),
            "cuddle": _version(["cuddle", "--version"]),
            "gems": _gem_versions(),
        }
    return {"status": "ok", "tools": _TOOLS, "vendor": str(VENDOR), "vendor_ok": NETWORK.is_dir()}


def specs() -> dict:
    """The spec catalogue."""
    return {
        sid: {
            "tool": s.tool,
            "rule": s.rule,
            "path": str(s.path.relative_to(VENDOR))
            if s.path.is_relative_to(VENDOR)
            else str(s.path),
            "cddlc": bool(s.include),
            "fixupLedgerCDDL": s.fixup,
            "diskFixups": [c for _, _, c in _DISK_FIXUPS] if s.disk_fixup else [],
            "source": s.source,
        }
        for sid, s in SPECS.items()
    }


def peer_sharing_vectors() -> dict:
    """The Haskell-encoded MsgSharePeers vectors built into the image."""
    path = VECTORS / "peer-sharing-haskell.jsonl"
    lines = path.read_text().splitlines() if path.is_file() else []
    return {"vectors": [json.loads(line) for line in lines if line.strip()]}


class Handler(BaseHTTPRequestHandler):
    """JSON in, JSON out."""

    protocol_version = "HTTP/1.1"

    def _send(self, code: int, obj: dict) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _guard(self, fn, *args) -> None:
        try:
            self._send(200, fn(*args))
        except BadRequest as exc:
            self._send(400, {"error": str(exc)})
        except ToolError as exc:
            self._send(422, {"error": str(exc)})
        except subprocess.TimeoutExpired as exc:
            self._send(504, {"error": f"timeout: {exc}"})
        except Exception as exc:  # noqa: BLE001 - report, never crash the server
            self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._guard(health)
        elif path == "/specs":
            self._guard(specs)
        elif path.startswith("/spec/"):
            sid = path[len("/spec/") :]

            def one() -> dict:
                return {"spec": sid, "text": _resolve(_lookup(sid))}

            self._guard(one)
        elif path == "/vectors/peer-sharing":
            self._guard(peer_sharing_vectors)
        else:
            self._send(404, {"error": f"no route {path}"})

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("body must be a JSON object")
        except ValueError as exc:
            self._send(400, {"error": f"bad JSON: {exc}"})
            return
        if self.path == "/validate":
            self._guard(validate, body)
        elif self.path == "/generate":
            self._guard(generate, body)
        else:
            self._send(404, {"error": f"no route {self.path}"})

    def log_message(self, fmt: str, *args) -> None:
        """Quiet access log (one line per request on stderr)."""
        super().log_message(fmt, *args)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8091"))), Handler).serve_forever()
