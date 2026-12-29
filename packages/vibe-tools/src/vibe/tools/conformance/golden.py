"""The Haskell golden corpus: every vendored golden file as a :class:`GoldenCase` (m7.0.4).

Haskell counterparts (paths under ``vendor/``):

* ``Test.Util.Serialisation.Golden`` (ouroboros-consensus
  ``ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs``):
  ``goldenTest_all`` (:251-276) runs ``goldenTest_SerialiseDisk`` (:278-306),
  ``goldenTest_SerialiseNodeToNode`` (:311-347, one directory per
  ``BlockNodeToNodeVersion``) and ``goldenTest_SerialiseNodeToClient``
  (:352-406, one directory per ``(QueryVersion, BlockNodeToClientVersion)``).
  Each golden file is ``encode example`` for one labelled example
  (``goldenTests``, :194-226; the file is ``<Name>_<label>``). The drivers
  are ``test/{cardano,shelley,byron}-test/Test/Consensus/*/Golden.hs`` in
  ``ouroboros-consensus-cardano``, writing to ``golden/{cardano,shelley,byron}``.
* cardano-ledger: ``cborAnnGoldenSpec`` of ``exampleTx`` at ``eraProtVerLow``
  (``libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Era.hs:163-168``,
  ``libs/cardano-ledger-binary/testlib/Test/Cardano/Ledger/Binary/Golden.hs:204-225``)
  writes ``eras/<era>/impl/golden/tx.cbor``; ``goldenJsonPParamsSpec`` and
  ``goldenJsonPParamsUpdateSpec``
  (``libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/JSON.hs:70-87``)
  check ``pparams.json`` (decode only) and ``pparams-update.json``
  (``encodePretty`` text); ``GoldenTranslation`` checks ``translations.cbor``
  (``eras/{alonzo,babbage,conway}/impl/test/Test/Cardano/Ledger/*/GoldenTranslation.hs``:
  recompute each instance's TxInfo, :data:`CHECK_GAPS`; Dijkstra's
  ``translations.cbor`` is read by no test, :data:`UNREAD`);
  Dijkstra's ``GoldenSpec`` checks ``hashtx.hex`` = ``hashTx exampleDijkstraTx``
  (``eras/dijkstra/impl/test/Test/Cardano/Ledger/Dijkstra/GoldenSpec.hs``,
  ``goldenForHashHex``, Binary/Golden.hs:161-176); and the ledger-binary
  ``GoldenSpec`` writes the Leios ``*PV12``/``*PV13`` files
  (``libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/GoldenSpec.hs``).
* cardano-base: ``Test.Crypto.VRF`` (``cardano-crypto-praos/testlib/Test/Crypto/VRF.hs:48-160``)
  reads ``cardano-crypto-praos/test_vectors/vrf_ver{03,13}_*`` and
  ``Test.Crypto.EllipticCurve`` (``cardano-crypto-class/testlib/Test/Crypto/EllipticCurve.hs:181-396``)
  reads ``bls12-381-test-vectors/test_vectors/*``.

* m7.0.4b adds the golden directories outside those drivers' roots, each
  with the Haskell test that consumes it (``CORPORA``; per-file check modes in
  :func:`check_mode`, re-derived from the Haskell sources by
  ``tests/conformance/golden/test_check_modes.py``):

  - ``eras/byron/ledger/impl/golden`` and ``eras/byron/crypto/golden``:
    ``goldenTestCBOR``/``goldenTestCBORExplicit`` (hex dump of ``serialize
    byronProtVer``, round-trip; cardano-ledger-binary
    ``testlib/Test/Cardano/Ledger/Binary/Vintage/Helpers/GoldenRoundTrip.hs:111-155``),
    ``deprecatedGoldenDecode`` (decode only, :177-182) and the
    ``goldenTestJSONDec``/``goldenTestCanonicalJSONDec`` JSON decodes, called
    from ``eras/byron/{ledger/impl,crypto}/testlib/Test/Cardano/{Chain,Crypto}/*``.
    Fifteen of these files are read by no test at the pin (:data:`UNREAD`;
    their tests are skipped, never counted as passing).
  - ``eras/alonzo/test-suite/golden``: ``Test.Cardano.Ledger.Alonzo.Golden``
    (``eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs:181-268``):
    ``block.cbor`` by ``cborAnnGoldenSpec`` at ``eraProtVerLow`` (5), the JSON
    files by ``aesonGoldenSpec``/``itGoldenToJSON``, the mainnet Alonzo genesis
    decoded, and the hex block of node issue 4228 decoded at ``eraProtVerHigh``
    (6) for its first transaction's minimum fee.
  - ``libs/cardano-ledger-api/golden``: ``Test.Cardano.Ledger.Api.State.QuerySpec``
    (``libs/cardano-ledger-api/test/Test/Cardano/Ledger/Api/State/QuerySpec.hs:92-151``):
    per era and query, ``cborGoldenSpec`` at ``eraProtVerHigh`` and ``itGoldenToJSON``.
  - ``eras/shelley/test-suite/test/Golden/ShelleyGenesis``: ``goldenTestJSON``
    (``Test/Cardano/Ledger/Shelley/Serialisation/Golden/Genesis.hs:51-64``),
    which decodes the file and compares it with ``exampleShelleyGenesis``.
  - cardano-base ``cardano-binary/test/golden``: read by no test at the pin
    (:data:`UNREAD`).

The harness reads the files where the submodules put them; nothing is copied.
A committed manifest (``tests/conformance/golden/corpus.sha256``: one
``<sha256>  <case id>`` line per file, in ``sha256sum`` format) lets the tests
parametrise, and the docs build its table, without the submodules; the
accounting test checks it against the checkout, so a vendor bump that adds,
removes or changes a golden fails until the manifest and the divergence
registry are updated (``python -m vibe.tools.conformance.golden --write``).

Per codec case the check is Haskell's ``encode example == golden`` turned
around: vibe decodes the golden, re-encodes the value, and the bytes must be
the golden's. Where the Haskell helper also compares the decoded value with
the Haskell example (``cborGoldenSpec``, ``cborAnnGoldenSpec``,
``aesonGoldenSpec``, the Byron ``goldenTestCBOR``), vibe cannot: it has no
example, a gap (:data:`VALUE_GAP_KINDS`). Where the corpus has a hash golden
(Shelley-based ``GenTxId_*``, the Byron ``HeaderHash``, ``hashtx.hex``;
:func:`hash_source`), the hash vibe takes from the **original** bytes of the
paired value must equal it. The
Shelley-based ``HeaderHash_*`` are not such a pair: they are ``mkDummyHash 0``
(ouroboros-consensus-cardano
``src/unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:119,277``
over ``exampleHashHeader``, cardano-ledger
``libs/cardano-protocol-tpraos/testlib/Test/Cardano/Protocol/TPraos/Examples.hs:117-118``),
not the hash of ``Block_*``, so they are plain codec cases; nor is the Byron
``GenTxId`` (a dummy hash, see :func:`hash_source`).

A kind with no registered :class:`~vibe.tools.oracle.types.CodecAdapter` fails
(never skips); the divergence registry turns that failure into a strict xfail
owned by the system that must provide the codec.

Layering: standard library and :mod:`vibe.tools.oracle.types` (plus the
divergence registry loader in :func:`main`), so the docs hook can import it
without the vendor submodules or vibe-cardano.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import tomllib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from typing import cast

from vibe.tools.oracle.types import Era, GoldenCase, codec_for

__all__ = [
    "CODEC_TEST",
    "CORPORA",
    "GOLDEN_NAME",
    "OUTSIDE_CORPUS",
    "OUTSIDE_USES",
    "PINS",
    "Outside",
    "account",
    "golden_named_files",
    "outside_entry",
    "render_outside_table",
    "BYRON_DECODE_ONLY",
    "CHECK_MODES",
    "CRYPTO_TESTS",
    "BYTES_ONLY_CASES",
    "CHECK_GAPS",
    "DECODE_COMPARED",
    "DECODE_GAPS",
    "DECODE_ONLY_KINDS",
    "ERA_PROT_VER_HIGH",
    "UNREAD",
    "MANIFEST",
    "ROUND_TRIP_VALUE_GAP",
    "VALUE_GAP_KINDS",
    "CaseInfo",
    "GoldenCheckError",
    "MissingCodecError",
    "UnreadGoldenError",
    "check_codec_case",
    "check_gap",
    "check_mode",
    "describe",
    "golden_case",
    "hash_source",
    "hexdump_bytes",
    "iter_golden",
    "kind_table",
    "load_manifest",
    "render_kind_table",
    "scan",
    "test_node_id",
    "unread_reason",
    "write_manifest",
]

MANIFEST = "tests/conformance/golden/corpus.sha256"
"""The committed manifest, relative to the repo root."""

CODEC_TEST = "tests/conformance/golden/test_codec_goldens.py::test_golden"
"""The parametrised test that checks every codec case."""

CRYPTO_TESTS = {
    "vrf": "tests/conformance/golden/test_crypto_vectors.py::test_vrf_vector",
    "bls": "tests/conformance/golden/test_crypto_vectors.py::test_bls_vector",
}
"""The parametrised tests for the cardano-base crypto vectors, by case-id prefix."""


@dataclass(frozen=True, slots=True)
class Corpus:
    """One vendored golden root: case ids are ``<prefix>/<path below root>``."""

    prefix: str
    root: str
    pattern: str


CORPORA: tuple[Corpus, ...] = (
    Corpus(
        "cardano", "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano", "**/*"
    ),
    Corpus(
        "shelley", "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/shelley", "**/*"
    ),
    Corpus("byron", "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/byron", "**/*"),
    Corpus("ledger", "vendor/cardano-ledger/eras", "*/impl/golden/*"),
    Corpus("ledger-binary", "vendor/cardano-ledger/libs/cardano-ledger-binary/golden", "*"),
    Corpus("vrf", "vendor/cardano-base/cardano-crypto-praos/test_vectors", "*"),
    Corpus(
        "bls", "vendor/cardano-base/cardano-crypto-class/bls12-381-test-vectors/test_vectors", "*"
    ),
    # m7.0.4b: the vendored golden directories outside the roots above.
    Corpus("byron-ledger", "vendor/cardano-ledger/eras/byron/ledger/impl/golden", "**/*"),
    Corpus("byron-crypto", "vendor/cardano-ledger/eras/byron/crypto/golden", "**/*"),
    Corpus("alonzo-suite", "vendor/cardano-ledger/eras/alonzo/test-suite/golden", "*"),
    Corpus("ledger-api", "vendor/cardano-ledger/libs/cardano-ledger-api/golden", "**/*"),
    Corpus("shelley-suite", "vendor/cardano-ledger/eras/shelley/test-suite/test/Golden", "*"),
    Corpus("cardano-binary", "vendor/cardano-base/cardano-binary/test/golden", "*"),
)
"""The golden roots of the 11.2.4 pins (``vendor/pins.toml``)."""

PINS = "vendor/pins.toml"
"""The vendored Haskell sources: every ``[[pin]]`` path is searched by :func:`account`."""

GOLDEN_NAME = re.compile(r"golden|test[_-]vectors", re.IGNORECASE)
"""What makes a vendored file golden-named: a path component (below its pin's
root) that says ``golden`` or ``test_vectors`` in any case. :func:`account`
accounts for every such file under the Haskell pins."""

OUTSIDE_USES = ("run", "duplicate", "held", "no-counterpart", "not-golden")
"""How a golden-named file outside :data:`CORPORA` is accounted for (:data:`OUTSIDE_CORPUS`)."""


@dataclass(frozen=True, slots=True)
class Outside:
    """One group of golden-named vendored files outside the corpus, and why.

    ``pattern`` is an :func:`fnmatch.fnmatchcase` pattern over the repo-relative
    posix path (``*`` also matches ``/``); the first matching entry wins.
    ``use`` is one of :data:`OUTSIDE_USES`. ``by`` is, for ``run``, the vibe
    test file that reads the files (it must name each one) and, for
    ``duplicate``, the primary pin whose same-path files they equal byte for
    byte.
    """

    pattern: str
    use: str
    owner: str
    reason: str
    by: str = ""


OUTSIDE_CORPUS: tuple[Outside, ...] = (
    Outside(
        "*.hs",
        "not-golden",
        "m7.0.4, S0b",
        "Haskell test source, not a golden file: a golden test's driver or helper, or a "
        "spec that holds its expected values inline (Shelley's Serialisation/Golden/"
        "Encoding.hs, the eras' Binary/Golden.hs); inline cases are outside this file "
        "audit, which covers the golden files and vectors (EVID-5, EVID-16)",
    ),
    Outside(
        "vendor/cardano-base*/cardano-crypto-class/bls12-381-test-vectors/[!t]*",
        "not-golden",
        "m7.0.4, S0b",
        "the generator of the BLS12-381 vectors (README, Cargo manifest, source), not "
        "golden data; the vectors themselves are the bls corpus",
    ),
    Outside(
        "vendor/cardano-ledger-protocol/*",
        "duplicate",
        "m7.0.4, S0b",
        "second checkout of cardano-ledger, read only for libs/cardano-protocol "
        "(vendor/pins.toml); its golden files are the primary pin's, byte for byte",
        by="vendor/cardano-ledger",
    ),
    Outside(
        "vendor/cardano-base-leios/*",
        "duplicate",
        "m7.0.4, S0b",
        "second checkout of cardano-base, read only for cardano-crypto-leios "
        "(vendor/pins.toml); its golden files are the primary pin's, byte for byte",
        by="vendor/cardano-base",
    ),
    Outside(
        "vendor/serialise/cborg/*",
        "no-counterpart",
        "M7.0.1, S0a",
        "the cborg library's own test vectors (RFC 7049 appendix A, its generic-deriving "
        "outputs) in the well-typed/cborg checkout, which is vendored read only for "
        "serialise/ (vendor/pins.toml): this checkout's cborg is 0.2.9.0, not the "
        "0.2.10.0 the 11.2.4 freeze builds, so they are not the node's library; the "
        "node's wire formats are the ledger, consensus and network corpora",
    ),
    Outside(
        "vendor/cardano-ledger/libs/non-integral/reference/golden_tests*.txt",
        "run",
        "m7.4 ledger, S4",
        "the non-integral exp'/ln' reference vectors (written by reference/"
        "non_integral_test.cpp), all 100,000 lines checked",
        by="packages/vibe-cardano/tests/ledger/test_non_integral.py",
    ),
    Outside(
        "vendor/cardano-node/cardano-testnet/test/cardano-testnet-test/files/golden/queries/tipOut.json",
        "run",
        "m7.8 N2C, S8a",
        "cardano-cli's query tip output shape (Cli/Query.hs), checked against vibe's answer",
        by="tests/conformance/test_n2c_cli_vectors.py",
    ),
    Outside(
        "vendor/cardano-node/cardano-testnet/test/cardano-testnet-test/files/golden/*",
        "held",
        "M7.0.12b, S0b (VNODE-749, scenario s2: cardano-cli against vibe)",
        "cardano-cli outputs that cardano-testnet's Cli/Query.hs and transaction "
        "tests compare against a live Haskell testnet; they need a running node, so "
        "they belong to the devnet scenario lane, not the codec corpus",
    ),
    Outside(
        "vendor/cardano-node/cardano-testnet/test/cardano-testnet-golden/*",
        "no-counterpart",
        "none (cardano-testnet's own CLI)",
        "help and status text of the cardano-testnet tool itself; the node has no "
        "counterpart and the challenge does not test the tool",
    ),
    Outside(
        "vendor/ouroboros-consensus/golden/tracing/*",
        "no-counterpart",
        "none (m7.2.12 trace-namespace is retired)",
        "log text of the consensus tracing render helpers "
        "(Test.Consensus.Tracing.Golden, ouroboros-consensus/tracing/test/Test/"
        "Consensus/Tracing/Golden.hs:73); vibe-node does not reproduce Haskell trace "
        "text, which decides no block, transaction or tip",
    ),
    *(
        Outside(
            f"vendor/plutus/{sub}/*",
            "held",
            "S5 plutus (M7.5.6 conformance lane)",
            f"{what}: next to the evaluator, but no vibe test reads it; vibe's Plutus "
            "evidence is the plutus-conformance corpus (m7.5.6) and the ledger-API "
            "goldens (m7.5.7). Held for S5 to decide (milestones, held off, S0/S4)",
        )
        for sub, what in (
            ("plutus-core/untyped-plutus-core/test/Evaluation", "Haskell CEK results and budgets"),
            ("plutus-core/flat/test/golden", "flat encoding stability"),
            ("plutus-core/plutus-core/test/Flat/golden", "flat encoding stability"),
            ("plutus-core/test-crypto-hash-parity", "hash builtin outputs"),
            ("plutus-ledger-api", "cost-model parameter names and ledger-API Eq/Ord"),
            ("plutus-benchmark", "budgets of the benchmark validators"),
            ("cardano-constitution", "budgets and sizes of the guardrail script"),
        )
    ),
    Outside(
        "vendor/plutus/*",
        "no-counterpart",
        "none (S5 plutus: no node counterpart)",
        "the Plutus compilers and tooling (PlutusTx and its plugin, Plutus IR, typed "
        "Plutus Core type checking and pretty printing, the UPLC parser, de Bruijn and "
        "optimiser passes, the certifier and metatheory reports, CI scripts): a node "
        "only deserialises and evaluates untyped Plutus Core",
    ),
)
"""Every golden-named file under the Haskell pins that is not in :data:`CORPORA`,
by group (m7.0.4 audit, EVID-5). ``tests/conformance/golden/test_corpus_accounting.py``
checks that :func:`account` leaves nothing out, that every entry still matches a
file, that each ``duplicate`` equals its primary and that each ``run`` file is
named by its test. ``held`` groups are rows of the S0/S4 held-off table in
``docs/development/milestones.md``."""


def golden_named_files(root: Path) -> list[str]:
    """Every golden-named (:data:`GOLDEN_NAME`) file under the Haskell pins, repo-relative."""
    pins = tomllib.loads((root / PINS).read_text())["pin"]
    out: list[str] = []
    for pin in pins:
        base = root / pin["path"]
        for p in base.rglob("*"):
            rel = p.relative_to(base)
            if ".git" in rel.parts or not p.is_file():
                continue
            if any(GOLDEN_NAME.search(part) for part in rel.parts):
                out.append(p.relative_to(root).as_posix())
    return sorted(out)


def outside_entry(path: str) -> Outside | None:
    """The :data:`OUTSIDE_CORPUS` entry that accounts for ``path``, or ``None``."""
    return next((e for e in OUTSIDE_CORPUS if fnmatchcase(path, e.pattern)), None)


def render_outside_table() -> str:
    """:data:`OUTSIDE_CORPUS` as a markdown table (static data: no vendor checkout needed)."""
    lines = [
        "| Vendored files | Accounted as | Owner | Why |",
        "|---|---|---|---|",
    ]
    for e in OUTSIDE_CORPUS:
        why = e.reason
        if e.use == "run":
            why += f"; read by `{e.by}`"
        elif e.use == "duplicate":
            why += f"; equal to `{e.by}`"
        lines.append(f"| `{e.pattern}` | {e.use} | {e.owner} | {why} |")
    return "\n".join(lines)


def account(root: Path) -> tuple[dict[str, Outside], list[str]]:
    """Account for every golden-named file under the Haskell pins.

    Returns the files outside :data:`CORPORA` with their :data:`OUTSIDE_CORPUS`
    entry, and the golden-named files that neither covers (must be empty).
    """
    inside = {p.relative_to(root).as_posix() for p in scan(root).values()}
    outside: dict[str, Outside] = {}
    missing: list[str] = []
    for path in golden_named_files(root):
        if path in inside:
            continue
        entry = outside_entry(path)
        if entry is None:
            missing.append(path)
        else:
            outside[path] = entry
    return outside, missing


_ERAS: dict[str, Era] = {
    "Byron": "byron",
    "Shelley": "shelley",
    "Allegra": "allegra",
    "Mary": "mary",
    "Alonzo": "alonzo",
    "Babbage": "babbage",
    "Conway": "conway",
    "Dijkstra": "dijkstra",
}

ERA_PROT_VER_HIGH: dict[str, int] = {"alonzo": 6, "conway": 11, "dijkstra": 12}
"""``eraProtVerHigh`` (cardano-ledger-core
``internal/Cardano/Ledger/Internal/Definition/Era.hs``: Alonzo 6, Conway
:129-133, Dijkstra :137-141), the version ``cborGoldenSpec`` encodes the
ledger-api query goldens at and the Alonzo min-fee block is decoded at."""

ERA_PROT_VER_LOW: dict[str, int] = {
    "shelley": 2,
    "allegra": 3,
    "mary": 4,
    "alonzo": 5,
    "babbage": 7,
    "conway": 9,
    "dijkstra": 12,
}
"""``eraProtVerLow`` per era (cardano-ledger ``Core/Era.hs`` instances), the
version ``cborAnnGoldenSpec`` decodes ``tx.cbor`` at."""

_LEDGER_FILES = {
    "tx.cbor": "ledger/tx",
    "pparams.json": "ledger/pparams-json",
    "pparams-update.json": "ledger/pparams-update-json",
    "translations.cbor": "ledger/translations",
    "hashtx.hex": "ledger/hashtx",
}


DECODE_ONLY_KINDS: Mapping[str, str] = {
    "ledger/pparams-json": "goldenJsonPParamsSpec only decodes the hand-written file (JSON.hs:70-76)",
    "byron-ledger/json-genesis": "goldenTestCanonicalJSONDec decodes GenesisData0 and compares "
    "it with exampleGenesisData0 (Chain/Genesis/Json.hs:66-72)",
    "byron-crypto/json": "goldenTestJSONDec decodes a legacy ProtocolMagic (Crypto/Json.hs:22-33)",
    "alonzo-suite/genesis-json": "eitherDecodeFileStrict of the mainnet Alonzo genesis must "
    "equal expectedGenesis (Alonzo/Golden.hs:222-228)",
    "alonzo-suite/min-fee-block": "decodeFullAnnotator at eraProtVerHigh, then alonzoMinFeeTx "
    "of the first tx must be 1006053 lovelace (Alonzo/Golden.hs:230-268)",
    "shelley-suite/genesis-json": "goldenTestJSON decodes the file and compares it with "
    "exampleShelleyGenesis (Shelley/Serialisation/Golden/Genesis.hs:51-64)",
}
"""Kinds whose Haskell golden check is a decode, not ``encode example == golden``."""

DECODE_GAPS: Mapping[str, str] = {
    "byron-ledger/json-genesis": "conformance-the-byron-legacy-genesis-golden-is-decoded-but-"
    "not-compared-with-the-haskell-example",
    "byron-crypto/json": "conformance-the-byron-legacy-protocolmagic-goldens-are-decoded-but-"
    "not-compared-with-the-haskell-examples",
}
"""Decode-only kinds whose Haskell test does more than decode: it compares the
decoded value with an example, while vibe's ``decode`` check stops at the
decode. Each is a gap in
``docs/specs/gap-analysis.md`` (value: the heading's anchor), to deepen later
(Elder's decision, 2026-12-23). The other decode-only checks match Haskell's:
``ledger/pparams-json`` (``goldenJsonPParamsSpec`` decodes and forces the
value, ``expectRightDeepExpr_``, JSON.hs:70-76) and :data:`BYRON_DECODE_ONLY`
(``deprecatedGoldenDecode`` decodes with a ``drop*`` decoder and compares with
``Right ()``, Vintage/Helpers/GoldenRoundTrip.hs:177-182).
``tests/conformance/golden/test_check_modes.py`` re-derives this split from
the Haskell sources."""

DECODE_COMPARED: Mapping[str, str] = {
    "alonzo-suite/genesis-json": "expectedGenesis (Alonzo/Golden.hs:325-513), ported in "
    "tests/conformance/genesis_examples.py",
    "shelley-suite/genesis-json": "exampleShelleyGenesis (Shelley/Serialisation/Golden/"
    "Genesis.hs:192-285), ported in tests/conformance/genesis_examples.py",
    "alonzo-suite/min-fee-block": "alonzoMinFeeTx of the first tx = 1006053 (Alonzo/Golden.hs:"
    "257-268), computed in tests/conformance/golden/golden_adapters/serialization.py (M7.4.5)",
}
"""Decode-only kinds whose Haskell test compares the decoded value with an
example (or, for the min-fee block, computes the fee from it), and whose vibe
adapter does the same comparison (value: the ported example or computation). With :data:`DECODE_GAPS` these are every comparing decode-only kind
(``test_check_modes.py``)."""

ROUND_TRIP_VALUE_GAP = (
    "conformance-round-trip-goldens-are-re-encoded-but-the-decoded-value-is-not-compared-"
    "with-the-haskell-example"
)
"""The anchor of the round-trip decoded-value gap in ``docs/specs/gap-analysis.md``."""

VALUE_GAP_KINDS: Mapping[str, str] = {
    **{
        f"byron-ledger/{k}": "goldenTestCBOR (cardano-base GoldenRoundTrip.hs:139-153)"
        for k in ("common", "delegation", "slotting", "update", "utxo")
    },
    "byron-ledger/block": "goldenTestCBOR, goldenTestCBORExplicit "
    "(Vintage/Helpers/GoldenRoundTrip.hs:111-155)",
    "byron-ledger/mempoolpayload": "goldenTestCBOR, filledInGoldenTestCBOR "
    "(Vintage/Helpers/GoldenRoundTrip.hs:111-155, Chain/MempoolPayload/CBOR.hs:66-84)",
    "byron-crypto/cbor": "goldenTestCBOR (Vintage/Helpers/GoldenRoundTrip.hs:141-155)",
    "alonzo-suite/block": "cborAnnGoldenSpec (Binary/Golden.hs:204-225, RoundTrip.hs:254-264)",
    "alonzo-suite/json": "aesonGoldenSpec for ValidityInterval.json and IsValid.json "
    "(cardano-ledger-core Ledger/Common.hs:224-257)",
    "ledger/tx": "cborAnnGoldenSpec (Binary/Golden.hs:204-225, RoundTrip.hs:254-264)",
    "ledger-api/cbor": "cborGoldenSpec (Binary/Golden.hs:179-200, RoundTrip.hs:214-246)",
    **{
        f"ledger-binary/Leios{k}": "cborGoldenSpec (Binary/Golden.hs:179-200, RoundTrip.hs:214-246)"
        for k in ("Cert", "Committee", "Seat")
    },
}
"""Round-trip kinds whose Haskell helper also asserts that the decoded value
equals the Haskell example (value: the helper). vibe's ``round-trip`` check
decodes the golden and re-encodes it, but has no Haskell example to compare
the decoded value with: :data:`ROUND_TRIP_VALUE_GAP`, to deepen later (Elder's
decision, 2026-12-23). Only the round-trip cases of these kinds are affected
(the Byron ``deprecatedGoldenDecode`` files are ``decode``), and in
``alonzo-suite/json`` only the two ``aesonGoldenSpec`` files
(:data:`BYTES_ONLY_CASES`). The other round-trip kinds match Haskell: the
consensus ``goldenTestCBOR`` (Golden.hs:93-192) and ``itGoldenToJSON``
(Ledger/Common.hs:172-221) compare bytes only, and ``goldenJsonPParamsUpdateSpec``
(Core/JSON.hs:78-87) compares text only. (The consensus helper also validates
the ``cardano`` N2N ``Block``, ``Header``, ``GenTx`` and ``GenTxId`` goldens
against their CDDL, ``cddlTestCase``; the CDDL lane, ``tests/conformance/cddl``,
does that, so it is no gap here.) ``test_check_modes.py`` re-derives
the affected set from the Haskell sources."""

BYTES_ONLY_CASES: frozenset[str] = frozenset(
    {"alonzo-suite/FailureDescription.json", "alonzo-suite/TagMismatchDescription.json"}
)
"""Cases of a :data:`VALUE_GAP_KINDS` kind whose helper compares bytes only
(``itGoldenToJSON``, Alonzo/Golden.hs:215-220)."""

CHECK_GAPS: Mapping[str, str] = {
    **DECODE_GAPS,
    "ledger/translations": "conformance-the-ledger-translations-goldens-are-round-tripped-but-"
    "the-txinfo-is-not-recomputed",
    **dict.fromkeys(VALUE_GAP_KINDS, ROUND_TRIP_VALUE_GAP),
}
"""Every kind whose Haskell test checks more than vibe's check (value: the
gap's anchor in ``docs/specs/gap-analysis.md``): :data:`DECODE_GAPS`, the read
``translations.cbor`` goldens (Alonzo, Babbage, Conway) and
:data:`VALUE_GAP_KINDS`. The translations' Haskell test
(``assertTranslationResultsMatchGolden``,
``eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Translation/Golden.hs:46-81``)
decodes each ``TranslationInstance``, recomputes its TxInfo with
``mkPlutusTxInfo`` and compares it with the stored one; vibe's ``round-trip``
check re-encodes the bytes and never computes a TxInfo. To deepen later, as
the decode-only gaps (m7.0.4b review). Per case, see :func:`check_gap`."""


def check_gap(case_id: str) -> str | None:
    """The anchor of the gap ``case_id``'s check falls short of Haskell by, or ``None``.

    A kind in :data:`CHECK_GAPS` names its gap, except for an unread case (no
    Haskell check), and, for :data:`VALUE_GAP_KINDS`, a case whose check is
    not a round-trip or that is in :data:`BYTES_ONLY_CASES`.
    """
    if case_id in UNREAD:
        return None
    kind = describe(case_id).kind
    if kind in VALUE_GAP_KINDS:
        rt = check_mode(case_id) in ("round-trip", "round-trip+hash")
        return ROUND_TRIP_VALUE_GAP if rt and case_id not in BYTES_ONLY_CASES else None
    return CHECK_GAPS.get(kind)


BYRON_DECODE_ONLY: frozenset[str] = frozenset(
    {
        *(
            f"byron-crypto/{n}"
            for n in ("VssPublicKey", "DecShare", "EncShare", "Secret", "SecretProof")
        ),
        *(
            f"byron-ledger/cbor/block/{n}"
            for n in (
                "BoundaryBlockHeader",
                "BoundaryBody",
                "BoundaryConsensusData",
                "BoundaryProof",
            )
        ),
        *(
            f"byron-ledger/cbor/ssc/{n}"
            for n in (
                "Commitment",
                "CommitmentsMap",
                "InnerSharesMap",
                "Opening",
                "OpeningsMap",
                "SignedCommitment",
                "SharesMap",
                "SscPayload_CommitmentsPayload",
                "SscPayload_OpeningsPayload",
                "SscPayload_SharesPayload",
                "SscPayload_CertificatesPayload",
                "SscProof_CommitmentsProof",
                "SscProof_OpeningsProof",
                "SscProof_SharesProof",
                "SscProof_CertificatesProof",
                "VssCertificate",
                "VssCertificatesHash",
                "VssCertificatesMap",
            )
        ),
    }
)
"""Byron CBOR goldens Haskell only decodes: ``deprecatedGoldenDecode``
(Vintage/Helpers/GoldenRoundTrip.hs:177-182) with a ``drop*`` decoder, for the
SSC payloads, the boundary (EBB) parts and the VSS crypto types."""

_BYRON_LEDGER_UNREAD = (
    "block/ExtraBodyData",
    "block/StaticConfig_GCSpec",
    "common/Address",
    "update/AttackTarget_NetworkAddressTarget",
    "update/AttackTarget_PubKeyAddressTarget",
    "update/BlockHeader_Boundary",
    "update/CommitmentSignature",
    "update/HashTx",
    "update/SharesDistribution",
    "update/StaticConfig_GCSpec",
    "update/StaticConfig_GCSrc",
    "utxo/TxOutList1",
)

UNREAD: Mapping[str, str] = {
    **{
        f"byron-ledger/cbor/{n}": (
            f"no Haskell test reads golden/cbor/{n} at the 11.2.4 pin: it is listed in "
            "cardano-ledger-byron.cabal data-files only, and no test source in "
            "cardano-ledger names it"
        )
        for n in _BYRON_LEDGER_UNREAD
    },
    **{
        f"byron-crypto/json/ProtocolMagic{i}_Legacy_HasNetworkMagic": (
            f"no Haskell test reads golden/json/ProtocolMagic{i}_Legacy_HasNetworkMagic at "
            "the 11.2.4 pin: it is listed in cardano-crypto-wrapper.cabal data-files only; "
            "its goldenTestJSONDec reader was removed by cardano-ledger d1674af7de (2019, "
            "'Revamp ProtocolMagic/Id in Genesis datatypes') and Test/Cardano/Crypto/Json.hs "
            "reads only the two _NMMustBe* files"
        )
        for i in range(3)
    },
    "ledger/dijkstra/impl/golden/translations.cbor": (
        "no Haskell test reads eras/dijkstra/impl/golden/translations.cbor at the 11.2.4 pin: "
        "it is covered by the golden/*.cbor glob in cardano-ledger-dijkstra.cabal data-files "
        "only; Dijkstra has no GoldenTranslation test or gen-golden executable (Alonzo, "
        "Babbage and Conway do)"
    ),
    **{
        f"cardano-binary/TestSimpleIndexed{i}": (
            f"no Haskell test reads cardano-binary/test/golden/TestSimpleIndexed{i} at the "
            "11.2.4 pin: no cardano-base source or .cabal file names it"
        )
        for i in range(1, 6)
    },
}
"""Vendored golden files no Haskell test reads at the pins, with the reason.

Listed in the packages' ``data-files`` (Byron, the Dijkstra ``translations.cbor``)
or nowhere (cardano-binary), but no test source names them, so there is nothing to compare. They are
SKIPPED, never passing (Elder's decision, 2026-12-23): the case test carries
``no_haskell_check(reason=...)``, which the divergence plugin turns into a
skip with that reason; :func:`check_codec_case` raises
:class:`UnreadGoldenError`; the status table counts them as skipped, outside
the pass and divergent counts; and a registry entry for one is an error
(:func:`kind_table`). ``test_check_modes.py`` re-checks from the Haskell
sources that they stay unread (a vendor bump that starts reading one fails
there)."""


def unread_reason(case_id: str) -> str | None:
    """Why no Haskell test reads ``case_id``, or ``None`` when one does."""
    return UNREAD.get(case_id)


_HEXDUMP_PREFIXES = ("byron-ledger/cbor/", "byron-crypto/", "cardano-binary/")


class GoldenCheckError(AssertionError):
    """A golden case failed a check: vibe's bytes or hash differ from Haskell's."""


class UnreadGoldenError(Exception):
    """The case is unread (:data:`UNREAD`): there is no Haskell check to run.

    Raised instead of returning, so no caller can count an unread case as
    passing. Deliberately not in the registry's ``raises`` vocabulary.
    """


class MissingCodecError(Exception):
    """No vibe :class:`~vibe.tools.oracle.types.CodecAdapter` is registered for the kind.

    Deliberately not an :class:`AssertionError` (nor a ``KeyError``): a
    divergence registered as ``raises = ["MissingCodecError"]`` must turn into
    a real failure, not an XFAIL, once an adapter exists and the bytes differ.
    """


@dataclass(frozen=True, slots=True)
class CaseInfo:
    """What a case id says about its file: the ``GoldenCase`` fields but the bytes."""

    case_id: str
    kind: str
    era: Era | None
    version: str
    path: str
    label: str


def _corpus(case_id: str) -> Corpus:
    prefix = case_id.split("/", 1)[0]
    for c in CORPORA:
        if c.prefix == prefix:
            return c
    raise ValueError(f"not a golden case id: {case_id!r}")


def describe(case_id: str) -> CaseInfo:
    """Classify a case id into kind, era, codec version and label.

    Consensus kinds are ``<driver>/<disk|n2n|n2c>/<Name>`` where ``Name`` is the
    ``goldenTests`` test name (``Block``, ``Query``, ...). The rest of the
    file name is the example label: an era (``_Conway``) and/or a further
    label (``_Byron_EBB``, ``_Conway_GetEpochNo``, ``_WrongEraByron``).
    """
    corpus = _corpus(case_id)
    rel = case_id.split("/", 1)[1]
    path = f"{corpus.root}/{rel}"
    parts = rel.split("/")
    name = parts[-1]
    if corpus.prefix in ("cardano", "shelley", "byron"):
        if parts[0] == "disk":
            area, version = "disk", "disk"
        elif "NodeToNode" in parts[0]:
            area, version = "n2n", parts[0]
        else:
            area, version = "n2c", "/".join(parts[:-1])
        test_name, *label_parts = name.split("_")
        era: Era | None = None
        if corpus.prefix != "cardano":
            era = cast(Era, corpus.prefix)
        elif label_parts and label_parts[0] in _ERAS:
            era = _ERAS[label_parts[0]]
            label_parts = label_parts[1:]
        return CaseInfo(
            case_id,
            f"{corpus.prefix}/{area}/{test_name}",
            era,
            version,
            path,
            "_".join(label_parts),
        )
    if corpus.prefix == "ledger":
        era_dir, _impl, _golden, fname = parts
        era = cast(Era, era_dir)
        kind = _LEDGER_FILES.get(fname, f"ledger/{fname}")
        version = "json" if fname.endswith(".json") else f"pv{ERA_PROT_VER_LOW[era_dir]}"
        if case_id in UNREAD:
            kind, version = "ledger/unread", "unread"
        return CaseInfo(case_id, kind, era, version, path, "")
    if corpus.prefix in _EXTRA_DESCRIBERS:
        kind, era, version, label = _EXTRA_DESCRIBERS[corpus.prefix](case_id, parts)
        if case_id in UNREAD:
            kind, version = f"{corpus.prefix}/unread", "unread"
        return CaseInfo(case_id, kind, era, version, path, label)
    if corpus.prefix == "ledger-binary":
        m = re.fullmatch(r"(\w+?)PV(\d+)\.cbor", name)
        if not m:
            raise ValueError(f"unexpected ledger-binary golden {name!r}")
        return CaseInfo(case_id, f"ledger-binary/{m[1]}", None, f"pv{m[2]}", path, "")
    if corpus.prefix == "vrf":
        m = re.fullmatch(r"vrf_ver(03|13)_(\w+)", name)
        if not m:
            raise ValueError(f"unexpected VRF vector {name!r}")
        kind = "crypto/vrf-praos" if m[1] == "03" else "crypto/vrf-praos-batchcompat"
        return CaseInfo(case_id, kind, None, f"ietfdraft{m[1]}", path, m[2])
    stem = name.removesuffix("_test_vectors").replace("_", "-")
    return CaseInfo(case_id, f"crypto/bls12-381-{stem}", None, "bls12-381", path, "")


def _describe_byron_ledger(case_id: str, parts: list[str]) -> tuple[str, Era | None, str, str]:
    if parts[0] == "json":
        return "byron-ledger/json-genesis", "byron", "json", parts[-1]
    return f"byron-ledger/{parts[1]}", "byron", "pv1", parts[-1]


def _describe_byron_crypto(case_id: str, parts: list[str]) -> tuple[str, Era | None, str, str]:
    if parts[0] == "json":
        return "byron-crypto/json", "byron", "json", parts[-1]
    return "byron-crypto/cbor", "byron", "pv1", parts[-1]


def _describe_alonzo_suite(case_id: str, parts: list[str]) -> tuple[str, Era | None, str, str]:
    name = parts[-1]
    if name == "block.cbor":
        return "alonzo-suite/block", "alonzo", f"pv{ERA_PROT_VER_LOW['alonzo']}", ""
    if name == "hex-block-node-issue-4228.cbor":
        return "alonzo-suite/min-fee-block", "alonzo", f"pv{ERA_PROT_VER_HIGH['alonzo']}", ""
    if name == "mainnet-alonzo-genesis.json":
        return "alonzo-suite/genesis-json", "alonzo", "json", ""
    if name.endswith(".json"):
        return "alonzo-suite/json", "alonzo", "json", name.removesuffix(".json")
    raise ValueError(f"unexpected Alonzo test-suite golden {name!r}")


def _describe_ledger_api(case_id: str, parts: list[str]) -> tuple[str, Era | None, str, str]:
    era_dir, fmt, name = parts
    era = cast(Era, era_dir)
    version = "json" if fmt == "json" else f"pv{ERA_PROT_VER_HIGH[era_dir]}"
    return f"ledger-api/{fmt}", era, version, name.rsplit(".", 1)[0]


def _describe_shelley_suite(case_id: str, parts: list[str]) -> tuple[str, Era | None, str, str]:
    if parts != ["ShelleyGenesis"]:
        raise ValueError(f"unexpected Shelley test-suite golden {parts!r}")
    return "shelley-suite/genesis-json", "shelley", "json", ""


def _describe_cardano_binary(case_id: str, parts: list[str]) -> tuple[str, Era | None, str, str]:
    return "cardano-binary/unread", None, "unread", parts[-1]


_EXTRA_DESCRIBERS = {
    "byron-ledger": _describe_byron_ledger,
    "byron-crypto": _describe_byron_crypto,
    "alonzo-suite": _describe_alonzo_suite,
    "ledger-api": _describe_ledger_api,
    "shelley-suite": _describe_shelley_suite,
    "cardano-binary": _describe_cardano_binary,
}


CHECK_MODES = ("round-trip", "round-trip+hash", "decode", "hash", "vector", "unread")
"""What a case's test checks, after the Haskell test that reads the file."""


def check_mode(case_id: str) -> str:
    """The check a case gets (one of :data:`CHECK_MODES`).

    ``round-trip``: decode, then re-encode to the golden's bytes; ``decode``:
    Haskell only decodes the file; ``hash``: the golden is a hash of a paired
    case; ``round-trip+hash``: both; ``vector``: a cardano-base crypto vector;
    ``unread``: no Haskell test reads the file (:data:`UNREAD`).
    """
    info = describe(case_id)
    prefix = case_id.split("/", 1)[0]
    if prefix in CRYPTO_TESTS:
        return "vector"
    if case_id in UNREAD:
        return "unread"
    if info.kind == "ledger/hashtx":
        return "hash"
    if info.kind in DECODE_ONLY_KINDS or case_id in BYRON_DECODE_ONLY:
        return "decode"
    return "round-trip+hash" if hash_source(case_id) else "round-trip"


def hexdump_bytes(text: str) -> bytes:
    """The bytes of a hex dump with offsets (``NNN: 0123...``, 16 bytes a line).

    The format ``goldenTestExplicit`` writes and reads (``encodeWithIndex`` /
    ``decodeBase16`` from cardano-prelude-test's ``Test.Cardano.Prelude``, which
    is not vendored; Vintage/Helpers/GoldenRoundTrip.hs:149-155 and cardano-binary
    ``testlib/Test/Cardano/Binary/Helpers/GoldenRoundTrip.hs:139-153``). Each
    line's offset must be the running byte count. A dump that fits on one
    line (up to 16 bytes) is written without an offset, as plain hex.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) == 1 and ":" not in lines[0]:
        return bytes.fromhex(lines[0].strip())
    out = bytearray()
    for n, line in enumerate(lines, 1):
        offset, sep, digits = line.partition(":")
        if not sep or int(offset, 16) != len(out):
            raise ValueError(f"hex dump line {n}: offset {offset!r} is not {len(out):x}")
        out += bytes.fromhex(digits.strip())
    return bytes(out)


def test_node_id(case_id: str) -> str:
    """The pytest node id of the test that checks ``case_id``."""
    prefix = case_id.split("/", 1)[0]
    return f"{CRYPTO_TESTS.get(prefix, CODEC_TEST)}[{case_id}]"


test_node_id.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


def scan(root: Path) -> dict[str, Path]:
    """Every golden file under the corpora in the checkout at ``root``, by case id."""
    found: dict[str, Path] = {}
    for c in CORPORA:
        base = root / c.root
        for p in sorted(base.glob(c.pattern)):
            if p.is_file():
                found[f"{c.prefix}/{p.relative_to(base).as_posix()}"] = p
    return found


def load_manifest(root: Path) -> dict[str, str]:
    """The committed manifest: case id to sha256 hex."""
    out: dict[str, str] = {}
    for n, line in enumerate((root / MANIFEST).read_text().splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        digest, sep, case_id = line.partition("  ")
        if not sep or len(digest) != 64 or case_id in out:
            raise ValueError(f"{MANIFEST}:{n}: malformed or duplicate line {line!r}")
        describe(case_id)  # every id must classify
        out[case_id] = digest
    return out


def write_manifest(root: Path) -> int:
    """Rewrite the manifest from the checkout; returns the number of files."""
    files = scan(root)
    lines = [
        "# Golden corpus manifest (m7.0.4): sha256 and case id of every vendored golden file.",
        "# Regenerate with: python -m vibe.tools.conformance.golden --write",
    ]
    lines += [f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {cid}" for cid, p in files.items()]
    (root / MANIFEST).write_text("\n".join(lines) + "\n")
    return len(files)


def golden_case(case_id: str, root: Path) -> GoldenCase:
    """Read one case from the checkout at ``root``.

    ``data`` is what the codec sees: the CBOR behind a Byron/cardano-binary
    hex dump (:func:`hexdump_bytes`), the bytes of the Alonzo hex block, and
    the file's bytes otherwise.
    """
    info = describe(case_id)
    data = (root / info.path).read_bytes()
    if case_id.startswith(_HEXDUMP_PREFIXES) and info.version != "json":
        data = hexdump_bytes(data.decode("ascii"))
    elif info.kind == "alonzo-suite/min-fee-block":
        data = bytes.fromhex(data.decode("ascii").strip())  # B16L.decode (Golden.hs:243-247)
    return GoldenCase(
        kind=info.kind, era=info.era, version=info.version, path=info.path, data=data
    )


def iter_golden(kind_prefix: str = "", root: Path | None = None) -> Iterator[GoldenCase]:
    """Every golden case whose kind starts with ``kind_prefix`` (the ``vibe.tools.oracle.types`` contract)."""
    base = root if root is not None else _find_root()
    for case_id in scan(base):
        if describe(case_id).kind.startswith(kind_prefix):
            yield golden_case(case_id, base)


def _find_root() -> Path:
    for p in (Path.cwd(), *Path.cwd().parents):
        if (p / "vendor/pins.toml").is_file():
            return p
    raise FileNotFoundError("repo root (vendor/pins.toml) not found above the working directory")


def hash_source(case_id: str) -> str | None:
    """The case whose original-bytes hash the hash golden ``case_id`` holds, if any.

    * Shelley-based ``GenTxId_<label>`` is ``txId`` of ``GenTx_<label>`` in the
      same directory (``exampleGenTxId = unlabelled $ txId tx``,
      Shelley/Examples.hs:104-105, 240-241). The Byron ``GenTxId`` is not: it
      is ``ByronTxId CC.exampleTxId`` (Byron/Examples.hs:265-266), the dummy
      ``serializeCborHash "golden"`` (cardano-ledger
      ``eras/byron/ledger/impl/testlib/Test/Cardano/Chain/UTxO/Example.hs:78-79,147-148``),
      so it is a plain codec case.
    * The Byron ``HeaderHash`` is ``blockHash exampleBlock``
      (Byron/Examples.hs:259-260), the hash of ``Block_regular`` (cardano:
      ``Block_Byron_regular``) in the ``disk`` directory. The Shelley-based
      ones are ``mkDummyHash 0`` and unpaired.
    * ``ledger/dijkstra/hashtx.hex`` is ``hashTx`` (not ``txId``) of that
      era's ``exampleTx`` (``tx.cbor``).

    ``tests/conformance/golden/test_hash_pairs.py`` checks this table against
    the golden bytes.
    """
    head, _, name = case_id.rpartition("/")
    byron = case_id.startswith("byron/") or name.endswith("_Byron")
    if name == "hashtx.hex":
        return f"{head}/tx.cbor"
    if (name == "GenTxId" or name.startswith("GenTxId_")) and not byron:
        return f"{head}/GenTx{name.removeprefix('GenTxId')}"
    if name == "HeaderHash" and case_id.startswith("byron/"):
        return f"{head}/Block_regular"
    if name == "HeaderHash_Byron":
        return f"{head}/Block_Byron_regular"
    return None


def _fail(case: GoldenCase, msg: str) -> GoldenCheckError:
    return GoldenCheckError(f"{case.path} ({case.kind}): {msg}")


def _adapter(case: GoldenCase):  # type: ignore[no-untyped-def]
    adapter = codec_for(case.kind)
    if adapter is None:
        raise MissingCodecError(
            f"{case.path} ({case.kind}): no vibe codec registered for kind {case.kind!r}"
        )
    return adapter


def check_codec_case(case_id: str, root: Path) -> None:
    """Run the golden checks for one codec case; raises :class:`GoldenCheckError`.

    An unread case (:data:`UNREAD`) raises :class:`UnreadGoldenError`: it has
    no check, so it can neither pass nor fail (its test is skipped).

    1. vibe decodes the golden (``CodecAdapter.decode``);
    2. vibe re-encodes the value to exactly the golden bytes (``encode example ==
       golden``, Golden.hs:93-192), except where :func:`check_mode` is
       ``decode`` (Haskell's check is the decode alone);
    3. for a hash golden, the hash vibe takes from the original bytes of the
       paired case equals the golden's hash.
    """
    mode = check_mode(case_id)
    if mode == "unread":
        raise UnreadGoldenError(f"{case_id}: {UNREAD[case_id]}")
    case = golden_case(case_id, root)
    source = hash_source(case_id)
    if case.kind == "ledger/hashtx":
        text = case.data.decode("ascii")
        if not re.fullmatch(r"[0-9a-f]{64}", text):
            raise _fail(case, "not hashToStringAsHex output (64 lowercase hex digits)")
        expected = bytes.fromhex(text)
    else:
        adapter = _adapter(case)
        value = adapter.decode(case)
        got = case.data if mode == "decode" else adapter.encode(value, case)
        if got != case.data:
            raise _fail(
                case,
                f"re-encoding differs from the golden ({len(got)} vs {len(case.data)} bytes; "
                f"first difference at byte {_first_diff(got, case.data)})",
            )
        expected = adapter.hash(value) if source else None
    if source is not None:
        src = golden_case(source, root)
        src_adapter = _adapter(src)
        got_hash = src_adapter.hash(src_adapter.decode(src))
        if got_hash is None or got_hash != expected:
            raise _fail(
                case,
                f"hash of {src.path} from its original bytes is "
                f"{None if got_hash is None else got_hash.hex()}, golden says "
                f"{None if expected is None else expected.hex()}",
            )


def _first_diff(a: bytes, b: bytes) -> int:
    return next(
        (i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b))
    )


# ---------------------------------------------------------------------------
# Per-kind status table (docs/development/test-matrix.md, the accounting test)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KindRow:
    """Per-kind totals: files, passing, skipped (unread) and divergent cases by owner.

    ``files == passing + skipped + divergent``. An unread case is only ever
    ``skipped``: never passing, never divergent.
    """

    kind: str
    files: int
    passing: int
    owners: Mapping[str, int]
    findings: tuple[str, ...]
    systems: tuple[str, ...]
    checks: Mapping[str, int] = ()  # type: ignore[assignment]
    skipped: int = 0

    @property
    def divergent(self) -> int:
        """Cases registered as divergences."""
        return sum(self.owners.values())


def kind_table(
    case_ids: Iterable[str], registry: Mapping[str, object]
) -> tuple[list[KindRow], list[str], list[str]]:
    """Join the manifest with the divergence registry.

    ``registry`` maps pytest node ids to entries with ``owner_branch``,
    ``finding`` and ``system`` attributes
    (:class:`vibe.tools.conformance.divergences.Divergence`). Returns the
    rows, the golden test ids registered for no manifest case, and the test
    ids registered for an unread case (an error: such a case is skipped, and
    an entry must not make it count as divergent, or as passing once deleted).
    """
    files: Counter[str] = Counter()
    skipped: Counter[str] = Counter()
    unread_registered: list[str] = []
    checks: dict[str, Counter[str]] = defaultdict(Counter)
    owners: dict[str, Counter[str]] = defaultdict(Counter)
    findings: dict[str, set[str]] = defaultdict(set)
    systems: dict[str, set[str]] = defaultdict(set)
    known: set[str] = set()
    for cid in case_ids:
        kind = describe(cid).kind
        files[kind] += 1
        checks[kind][check_mode(cid)] += 1
        node = test_node_id(cid)
        known.add(node)
        if cid in UNREAD:
            skipped[kind] += 1
            if node in registry:
                unread_registered.append(node)
            continue
        if (div := registry.get(node)) is not None:
            owners[kind][div.owner_branch] += 1  # type: ignore[attr-defined]
            findings[kind].add(div.finding)  # type: ignore[attr-defined]
            systems[kind].add(div.system)  # type: ignore[attr-defined]
    golden_tests = (CODEC_TEST, *CRYPTO_TESTS.values())
    stray = sorted(t for t in registry if t.split("[", 1)[0] in golden_tests and t not in known)
    rows = [
        KindRow(
            kind=k,
            files=n,
            passing=n - sum(owners[k].values()) - skipped[k],
            owners=dict(sorted(owners[k].items())),
            findings=tuple(sorted(findings[k])),
            systems=tuple(sorted(systems[k])),
            checks=dict(sorted(checks[k].items())),
            skipped=skipped[k],
        )
        for k, n in sorted(files.items())
    ]
    return rows, stray, sorted(unread_registered)


def _checks(r: KindRow, sep: str) -> str:
    if len(r.checks) == 1:
        return next(iter(r.checks))
    return sep.join(f"{c} ({n})" for c, n in r.checks.items())


def render_kind_table(rows: Iterable[KindRow], markdown: bool = True) -> str:
    """The per-kind table as markdown (docs) or plain text (terminal).

    ``Skipped`` counts the ``unread`` cases (no Haskell test reads the file,
    :data:`UNREAD`); they are in neither the pass nor the divergent count.
    """
    rows = list(rows)
    total = sum(r.files for r in rows)
    passing = sum(r.passing for r in rows)
    skipped = sum(r.skipped for r in rows)
    divergent = sum(r.divergent for r in rows)
    if markdown:
        out = [
            "| Kind | Files | Check | Pass | Skipped | Divergent | Owner branches (files) "
            "| Findings |",
            "|------|------:|-------|-----:|--------:|----------:|------------------------"
            "|----------|",
        ]
        for r in rows:
            own = "<br>".join(f"`{b}` ({n})" for b, n in r.owners.items()) or "—"
            out.append(
                f"| `{r.kind}` | {r.files} | {_checks(r, '<br>')} | {r.passing} | {r.skipped} | "
                f"{r.divergent} | {own} | {', '.join(r.findings) or '—'} |"
            )
        out.append(
            f"| **Total** | **{total}** | | **{passing}** | **{skipped}** | **{divergent}** | | |"
        )
        return "\n".join(out)
    width = max(len(r.kind) for r in rows)
    out = [f"{'kind':<{width}}  files  pass  skip  div  check / owners"]
    for r in rows:
        own = ", ".join(f"{b}:{n}" for b, n in r.owners.items())
        out.append(
            f"{r.kind:<{width}}  {r.files:5}  {r.passing:4}  {r.skipped:4}  {r.divergent:3}  "
            f"[{_checks(r, ', ')}] {own}"
        )
    out.append(f"{'TOTAL':<{width}}  {total:5}  {passing:4}  {skipped:4}  {divergent:3}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    """``--write``: regenerate the manifest; default: print the per-kind table."""
    from vibe.tools.conformance.divergences import DEFAULT_REGISTRY, load_registry

    ap = argparse.ArgumentParser(prog="python -m vibe.tools.conformance.golden")
    ap.add_argument("--root", type=Path, default=None, help="repo root (default: search upward)")
    ap.add_argument("--write", action="store_true", help="rewrite the manifest from vendor/")
    args = ap.parse_args(argv)
    root = args.root or _find_root()
    if args.write:
        print(f"wrote {write_manifest(root)} cases to {MANIFEST}")
        return 0
    rows, stray, unread = kind_table(load_manifest(root), load_registry(root / DEFAULT_REGISTRY))
    print(render_kind_table(rows, markdown=False))
    for t in stray:
        print(f"registered but not in the manifest: {t}", file=sys.stderr)
    for t in unread:
        print(f"registered but unread (it is skipped, delete the entry): {t}", file=sys.stderr)
    return 1 if stray or unread else 0


if __name__ == "__main__":
    raise SystemExit(main())
