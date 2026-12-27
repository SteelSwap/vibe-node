"""The ledger oracle (infra/ledger-oracle) against the Haskell goldens.

These tests check the oracle itself: that the Haskell program linked against
the cardano-node 11.2.4 libraries decodes every consensus and ledger golden in
``vendor/`` and reproduces the hashes recorded there, and that its versions
are the ones in the 11.2.4 release notes. They need the oracle image
(``docker build --provenance=false -t vibe-node/ledger-oracle:11.2.4 infra/ledger-oracle``), so
they are marked ``oracle`` and never run in CI; without the image they skip
(and fail under ``--require-oracles``).

Golden sources (cardano-node 11.2.4 pins, see vendor/pins.toml):

* ``vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/``:
  ``disk/Block_*``, ``disk/HeaderHash_*`` and
  ``CardanoNodeToNodeVersion2/{Block,Header,GenTx,GenTxId}_*``, written by
  ``Test.Util.Serialisation.Golden`` (ouroboros-consensus
  src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs:291,339)
  from ``Test.Consensus.Cardano.Examples``.
* ``vendor/cardano-ledger/eras/<era>/impl/golden/tx.cbor`` (``cborAnnGoldenSpec``
  of ``exampleTx`` at ``eraProtVerLow``, cardano-ledger-core
  testlib/Test/Cardano/Ledger/Era.hs:163-168) and
  ``eras/dijkstra/impl/golden/hashtx.hex`` (``hashTx exampleDijkstraTx``,
  eras/dijkstra/impl/test/Test/Cardano/Ledger/Dijkstra/GoldenSpec.hs:24-28).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES
from vibe.tools.oracle import types
from vibe.tools.oracle.decode_vectors import (
    HEADER_LENGTH_VERDICTS,
    HEADER_VERSIONS,
    LEDGER_TX_ERAS,
    MUTATION_COUNT,
    cardano_cli_txids,
    header_variants,
    mutation_cases,
)
from vibe.tools.oracle.ledger import (
    DEFAULT_IMAGE,
    LedgerOracleError,
    SubprocessLedgerOracle,
    image_available,
    image_id,
    is_pinned,
)
from vibe.tools.oracle.toolbox import DockerOracleToolbox

pytestmark = pytest.mark.oracle

REPO = Path(__file__).resolve().parents[2]
CONSENSUS_GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = CONSENSUS_GOLDEN / "disk"
N2N = CONSENSUS_GOLDEN / "CardanoNodeToNodeVersion2"
N2C = CONSENSUS_GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19"
LEDGER_ERAS = REPO / "vendor/cardano-ledger/eras"

# HFC era index of each golden suffix (CardanoEras, Ouroboros/Consensus/Cardano/Block.hs:245-258).
# The goldens are named with Haskell's singleEraName, so the one era index's
# ERA_NAMES gives the index (m7.3.2).
ERA_INDEX = {name: index for index, name in enumerate(ERA_NAMES)} | {
    "Byron_EBB": 0,
    "Byron_regular": 0,
}

# cardano-node 11.2.4 release notes, "Package changelogs" table.
RELEASE_NOTES_VERSIONS = {
    "cardano-ledger-allegra": "1.10.2.0",
    "cardano-ledger-alonzo": "1.18.0.0",
    "cardano-ledger-api": "1.15.0.0",
    "cardano-ledger-babbage": "1.15.0.1",
    "cardano-ledger-binary": "1.10.1.0",
    "cardano-ledger-byron": "1.3.0.0",
    "cardano-ledger-conway": "1.24.0.2",
    "cardano-ledger-core": "1.23.0.0",
    "cardano-ledger-dijkstra": "0.5.0.0",
    "cardano-ledger-mary": "1.11.1.1",
    "cardano-ledger-shelley": "1.20.0.1",
    "cardano-protocol": "0.2.0.3",
    "cardano-protocol-tpraos": "1.6.0.1",
    "ouroboros-consensus": "5.5.0.0",
    "ouroboros-network": "2.1.1.0",
    "cardano-diffusion": "1.4.1.0",
    "cardano-binary": "1.9.1.0",
    "cardano-crypto-class": "2.6.0.1",
    "cardano-crypto-praos": "2.2.4.0",
    "cardano-slotting": "0.2.2.0",
    "cardano-strict-containers": "0.1.6.0",
    "plutus-core": "1.71.0.0",
    "plutus-ledger-api": "1.71.0.0",
}


@pytest.fixture(scope="module")
def oracle() -> Iterator[SubprocessLedgerOracle]:
    """One oracle process for the whole module."""
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(
            f"ledger oracle image {DEFAULT_IMAGE} is not built "
            "(docker build -t vibe-node/ledger-oracle:11.2.4 infra/ledger-oracle)"
        )
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build (test_ledger_oracle_state.py)")
    if not DISK.is_dir() or not LEDGER_ERAS.is_dir():
        pytest.skip("vendor/ouroboros-consensus or vendor/cardano-ledger is not checked out")
    with SubprocessLedgerOracle() as o:
        yield o


def _goldens(directory: Path, prefix: str) -> list[Path]:
    return sorted(directory.glob(f"{prefix}_*")) if directory.is_dir() else []


def _suffix(path: Path) -> str:
    return path.name.split("_", 1)[1]


def _cbor_hash32(golden: bytes) -> bytes:
    """The 32-byte hash at the end of a hash golden (CBOR bytes(32): 0x58 0x20 ...)."""
    assert golden[-34:-32] == b"\x58\x20", golden.hex()
    return golden[-32:]


# ---------------------------------------------------------------------------
# --version
# ---------------------------------------------------------------------------


def test_version_matches_release_notes(oracle: SubprocessLedgerOracle) -> None:
    """The linked libraries are exactly those of the 11.2.4 release notes."""
    info = oracle.version()
    assert info["compiler"] == "ghc-9.6.7"
    packages = info["packages"]
    assert isinstance(packages, dict)
    mismatches = {
        name: (packages.get(name), want)
        for name, want in RELEASE_NOTES_VERSIONS.items()
        if packages.get(name) != want
    }
    assert not mismatches


# ---------------------------------------------------------------------------
# Consensus goldens: disk and node-to-node codecs of CardanoBlock
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", _goldens(DISK, "Block"), ids=lambda p: p.name)
def test_disk_block_golden_decodes(oracle: SubprocessLedgerOracle, path: Path) -> None:
    """``decodeDisk`` accepts every disk block golden, in the right era."""
    answer = oracle.decode_detailed("disk-block", path.read_bytes())
    assert answer.ok, answer.error
    assert answer.era_index == ERA_INDEX[_suffix(path)]
    assert answer.hash is not None and len(answer.hash) == 32


@pytest.mark.parametrize("path", _goldens(N2N, "Block"), ids=lambda p: p.name)
def test_n2n_block_golden_decodes(oracle: SubprocessLedgerOracle, path: Path) -> None:
    """``decodeNodeToNode`` accepts every N2N block golden; the hash equals the disk codec's."""
    answer = oracle.decode_detailed("n2n-block", path.read_bytes())
    assert answer.ok, answer.error
    assert answer.era_index == ERA_INDEX[_suffix(path)]
    disk = oracle.decode_detailed("disk-block", (DISK / path.name).read_bytes())
    assert answer.hash == disk.hash


@pytest.mark.parametrize("path", _goldens(N2N, "Header"), ids=lambda p: p.name)
def test_n2n_header_golden_decodes(oracle: SubprocessLedgerOracle, path: Path) -> None:
    """Every N2N header golden decodes, and hashes like the block it heads."""
    answer = oracle.decode_detailed("n2n-header", path.read_bytes())
    assert answer.ok, answer.error
    assert answer.era_index == ERA_INDEX[_suffix(path)]
    block = N2N / path.name.replace("Header_", "Block_", 1)
    if block.exists():
        assert answer.hash == oracle.decode_detailed("n2n-block", block.read_bytes()).hash


def test_header_hash_golden_byron(oracle: SubprocessLedgerOracle) -> None:
    """``HeaderHash_Byron`` is ``blockHash exampleBlock`` (Byron/Examples.hs:259-260)."""
    golden = _cbor_hash32((DISK / "HeaderHash_Byron").read_bytes())
    answer = oracle.decode_detailed("disk-block", (DISK / "Block_Byron_regular").read_bytes())
    assert answer.hash == golden


@pytest.mark.golden
@pytest.mark.parametrize(
    "era", ["Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra"]
)
def test_header_hash_golden_shelley_based_is_a_dummy(era: str) -> None:
    """``HeaderHash_<era>`` is not the example block's hash for Shelley-based eras.

    ``Test.Consensus.Shelley.Examples`` sets ``exampleHeaderHash`` to
    ``pleHashHeader`` (ouroboros-consensus-cardano
    src/unstable-shelley-testlib/Test/Consensus/Shelley/Examples.hs:103,119 for
    TPraos and :239,277 for Praos), which is
    ``mkDummyHash 0`` = blake2b-256 of the CBOR of ``0`` (cardano-protocol-tpraos
    testlib/Test/Cardano/Protocol/TPraos/Examples.hs:117-118). So these goldens
    pin the hash *encoding*, not a block hash; the block hashes are checked
    through GenTxId and cross-codec agreement instead.
    """
    golden = (DISK / f"HeaderHash_{era}").read_bytes()
    assert _cbor_hash32(golden) == hashlib.blake2b(b"\x00", digest_size=32).digest()


@pytest.mark.parametrize("path", _goldens(N2N, "GenTx"), ids=lambda p: p.name)
def test_gentx_golden_txid_matches_gentxid(oracle: SubprocessLedgerOracle, path: Path) -> None:
    """``txId`` of every GenTx golden equals the matching GenTxId golden (N2N and N2C).

    Byron is the exception: its example ``GenTx`` carries a fixed tx id,
    ``ByronTx CC.exampleTxId ...`` (Byron/Examples.hs:262-266), and
    ``exampleTxId = exampleHashTx = serializeCborHash "golden"``
    (cardano-ledger byron testlib Test/Cardano/Chain/UTxO/Example.hs:78-79,147-148),
    so ``GenTxId_Byron`` is not the hash of ``GenTx_Byron``. Decoding recomputes
    the id from the bytes, so only the Shelley-based eras can match.
    """
    answer = oracle.decode_detailed("gentx", path.read_bytes())
    assert answer.ok, answer.error
    assert answer.era_index == ERA_INDEX[_suffix(path)]
    if _suffix(path) == "Byron":
        dummy = hashlib.blake2b(bytes.fromhex("66676f6c64656e"), digest_size=32).digest()
        assert _cbor_hash32((N2N / "GenTxId_Byron").read_bytes()) == dummy
        assert answer.hash != dummy
        return
    for directory in (N2N, N2C):
        txid_golden = directory / path.name.replace("GenTx_", "GenTxId_", 1)
        assert answer.hash == _cbor_hash32(txid_golden.read_bytes()), txid_golden


@pytest.mark.parametrize("path", _goldens(N2C, "GenTx"), ids=lambda p: p.name)
def test_n2c_gentx_golden_decodes(oracle: SubprocessLedgerOracle, path: Path) -> None:
    """``n2c-gentx`` (m7.0.10b) reads every CardanoNodeToClientVersion19 GenTx golden.

    The decoder MsgSubmitTx runs (``decodeNodeToClient``, HFC
    SerialiseNodeToClient.hs:362-367): the era index is the golden's, and for
    the Shelley-based eras the tx id is the GenTxId golden's.
    """
    answer = oracle.decode_detailed("n2c-gentx", path.read_bytes())
    assert answer.ok, answer.error
    assert answer.era_index == ERA_INDEX[_suffix(path)]
    if _suffix(path) != "Byron":
        txid_golden = N2C / path.name.replace("GenTx_", "GenTxId_", 1)
        assert answer.hash == _cbor_hash32(txid_golden.read_bytes())


@pytest.mark.parametrize("path", _goldens(N2C, "ApplyTxErr"), ids=lambda p: p.name)
def test_n2c_apply_tx_err_golden_decodes(oracle: SubprocessLedgerOracle, path: Path) -> None:
    """``n2c-apply-tx-err`` (m7.0.10b) reads every ApplyTxErr golden, the MsgRejectTx payload.

    ``HardForkApplyTxErr`` at CardanoNodeToClientVersion19
    (SerialiseNodeToClient.hs:383-388): from-era errors report their era,
    wrong-era errors -1; the answer's ``value_text`` is the ``show``.
    """
    answer = oracle.decode_detailed("n2c-apply-tx-err", path.read_bytes())
    assert answer.ok, answer.error
    assert answer.value_text
    if "WrongEra" in path.name:
        assert answer.era_index == -1
        assert answer.value_text.startswith("HardForkApplyTxErrWrongEra")
    else:
        assert answer.era_index == ERA_INDEX[_suffix(path)]
        assert answer.value_text.startswith("HardForkApplyTxErrFromEra")


# ---------------------------------------------------------------------------
# Ledger goldens: eras/<era>/impl/golden/tx.cbor
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("era", LEDGER_TX_ERAS)
def test_ledger_golden_tx_decodes(oracle: SubprocessLedgerOracle, era: str) -> None:
    """``tx.cbor`` decodes at ``eraProtVerLow`` and re-encodes to the same bytes."""
    data = (LEDGER_ERAS / era / "impl/golden/tx.cbor").read_bytes()
    answer = oracle.decode_detailed("tx", data, era=era)
    assert answer.ok, answer.error
    assert answer.hash is not None and len(answer.hash) == 32
    assert answer.canonical_reencode == data


def test_dijkstra_hashtx_golden(oracle: SubprocessLedgerOracle) -> None:
    """``hashTx`` of the Dijkstra golden tx equals ``hashtx.hex``."""
    data = (LEDGER_ERAS / "dijkstra/impl/golden/tx.cbor").read_bytes()
    want = bytes.fromhex((LEDGER_ERAS / "dijkstra/impl/golden/hashtx.hex").read_text().strip())
    answer = oracle.decode_detailed("tx", data, era="dijkstra")
    assert answer.ok, answer.error
    assert answer.extra["hash_tx"] == want


# ---------------------------------------------------------------------------
# Header list length (rework plan §7.2 open question)
# ---------------------------------------------------------------------------
# The variants and Haskell's recorded verdicts are in
# vibe.tools.oracle.decode_vectors (HEADER_LENGTH_VERDICTS), shared with the
# frozen run (tests/conformance/vectors/oracle-decode/).


@pytest.mark.parametrize("major", list(HEADER_VERSIONS))
@pytest.mark.parametrize("variant", list(header_variants()) if N2N.is_dir() else [])
def test_praos_header_list_length(
    oracle: SubprocessLedgerOracle, variant: str, major: int
) -> None:
    """Haskell's verdict on malformed header list lengths, per decoder version.

    cardano-protocol 0.2.0.3 decodes ``HeaderBody``/``HeaderRaw`` with ``RecD``
    below version 12 and with ``decodeRecordNamed`` from 12 on
    (cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:207-248).
    """
    data = header_variants()[variant]
    answer = oracle.decode_detailed("header", data, era="conway", protocol_version=(major, 0))
    want = HEADER_LENGTH_VERDICTS.get((variant, major))
    if want is None:
        pytest.fail(f"no recorded verdict for {variant} at PV {major}: oracle says {answer}")
    assert answer.ok is want, answer.error


# ---------------------------------------------------------------------------
# Cross-check: oracle vs cardano-cli 11.2.4 (toolbox image, m7.0.2)
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_conway_tx_mutations_agree_with_cardano_cli(
    oracle: SubprocessLedgerOracle, oracle_toolbox: DockerOracleToolbox
) -> None:
    """On the short-signature-class mutations plus 1,000 seeded byte mutations of the
    Conway golden tx, the oracle's verdict and txid equal
    ``cardano-cli conway transaction txid`` from the 11.2.4 release.
    """
    cases = mutation_cases()
    assert len(cases) == 1 + 17 + MUTATION_COUNT
    assert all(data != cases[0][1] for _, data in cases[1:18])
    _, cli = cardano_cli_txids(oracle_toolbox, [data for _, data in cases])
    disagreements = []
    for (name, data), cli_txid in zip(cases, cli, strict=True):
        answer = oracle.decode_detailed("tx", data, era="conway")
        oracle_txid = answer.hash if answer.ok else None
        if oracle_txid != cli_txid:
            disagreements.append((name, data.hex(), oracle_txid, cli_txid, answer.error))
    assert cli[0] is not None
    assert not disagreements, disagreements[:5]


def test_implements_ledger_oracle_contract(oracle: SubprocessLedgerOracle) -> None:
    """The client satisfies the ``LedgerOracle`` contract (m7.0.2) and returns its types."""
    assert isinstance(oracle, types.LedgerOracle)
    data = (LEDGER_ERAS / "conway/impl/golden/tx.cbor").read_bytes()
    result = oracle.decode("tx", "conway", (9, 0), data)
    assert isinstance(result, types.DecodeResult)
    assert result.ok and result.hash == oracle.decode_detailed("tx", data, era="conway").hash


def test_malformed_request_raises(oracle: SubprocessLedgerOracle) -> None:
    """A question the oracle cannot answer raises; it is never reported as a rejection.

    Otherwise a differential test would read "unknown era" as Haskell
    rejecting the bytes and could agree with a wrong vibe-node rejection.
    """
    data = (LEDGER_ERAS / "conway/impl/golden/tx.cbor").read_bytes()
    for kwargs in (
        {"era": "byron"},
        {"era": "no-such-era"},
        {},
        {"era": "conway", "protocol_version": (99, 0)},
    ):
        with pytest.raises(LedgerOracleError):
            oracle.decode_detailed("tx", data, **kwargs)  # type: ignore[arg-type]
    with pytest.raises(LedgerOracleError):
        oracle.decode_detailed("no-such-kind", data, era="conway")  # type: ignore[arg-type]
