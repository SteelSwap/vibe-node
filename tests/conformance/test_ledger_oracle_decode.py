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
import json
import random
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES
from vibe.tools.oracle import types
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

LEDGER_TX_ERAS = ["shelley", "allegra", "mary", "alonzo", "babbage", "conway", "dijkstra"]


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


def _item_end(buf: bytes, pos: int) -> int:
    """Offset just past the CBOR item starting at ``pos``."""
    major, info = buf[pos] >> 5, buf[pos] & 0x1F
    pos += 1
    if info == 31 and major in (2, 3, 4, 5):  # indefinite length: items up to the break
        while buf[pos] != 0xFF:
            pos = _item_end(buf, pos)
        return pos + 1
    if info < 24:
        arg = info
    elif info <= 27:
        n = 1 << (info - 24)
        arg = int.from_bytes(buf[pos : pos + n], "big")
        pos += n
    else:
        raise ValueError(f"unsupported additional info {info} at {pos - 1}")
    if major in (0, 1, 7):
        return pos
    if major in (2, 3):
        return pos + arg
    if major == 4:
        for _ in range(arg):
            pos = _item_end(buf, pos)
        return pos
    if major == 5:
        for _ in range(2 * arg):
            pos = _item_end(buf, pos)
        return pos
    return _item_end(buf, pos)  # tag


def _conway_header() -> tuple[bytes, list[bytes], bytes]:
    """The Conway example header from the N2N golden, split into (header, body fields, sig).

    N2N header encoding for Shelley-based eras: ``[era_index, tag24(header bytes)]``.
    """
    n2n = (N2N / "Header_Conway").read_bytes()
    assert n2n[:2] == b"\x82\x06" and n2n[2:4] == b"\xd8\x18", n2n[:8].hex()
    start = 4
    info = n2n[start] & 0x1F
    hdr_start = start + 1 + (0 if info < 24 else 1 << (info - 24))
    header = n2n[hdr_start:]
    assert header[0] == 0x82 and header[1] == 0x8A, header[:2].hex()
    fields, pos = [], 2
    for _ in range(10):
        end = _item_end(header, pos)
        fields.append(header[pos:end])
        pos = end
    sig = header[pos:]
    assert _item_end(header, pos) == len(header)
    return header, fields, sig


def _header_variants() -> dict[str, bytes]:
    header, fields, sig = _conway_header()
    body = b"".join(fields)
    return {
        "golden": header,
        "body-11-fields": b"\x82\x8b" + body + b"\x00" + sig,
        "body-9-fields": b"\x82\x89" + b"".join(fields[:9]) + sig,
        "body-indefinite": b"\x82\x9f" + body + b"\xff" + sig,
        "header-indefinite": b"\x9f\x8a" + body + sig + b"\xff",
        "header-3-fields": b"\x83\x8a" + body + sig + b"\x00",
    }


# Haskell 11.2.4's verdicts (ledger oracle run, 2026-12-21), keyed by (variant,
# decoder major version); True means accepted. Below version 12 the ``RecD``
# coder counts the fields it consumed against the definite list length, so a
# wrong length fails ("Size mismatch when decoding Record RecD") and an
# indefinite-length list fails too ("Excess terms in array"). From version 12
# ``decodeRecordNamed`` still rejects a wrong length but accepts
# indefinite-length lists. The node decodes Conway headers at
# ``eraProtVerLow @ConwayEra`` = 9 (``eraDecoder``), so on the Conway chain
# every one of these variants is rejected.
HEADER_LENGTH_VERDICTS: dict[tuple[str, int], bool] = {
    **{
        (v, pv): False
        for v in ("body-11-fields", "body-9-fields", "header-3-fields")
        for pv in (9, 10, 11, 12)
    },
    **{(v, pv): False for v in ("body-indefinite", "header-indefinite") for pv in (9, 10, 11)},
    ("body-indefinite", 12): True,
    ("header-indefinite", 12): True,
}


@pytest.mark.parametrize("major", [9, 10, 11, 12])
@pytest.mark.parametrize("variant", list(_header_variants()) if N2N.is_dir() else [])
def test_praos_header_list_length(
    oracle: SubprocessLedgerOracle, variant: str, major: int
) -> None:
    """Haskell's verdict on malformed header list lengths, per decoder version.

    cardano-protocol 0.2.0.3 decodes ``HeaderBody``/``HeaderRaw`` with ``RecD``
    below version 12 and with ``decodeRecordNamed`` from 12 on
    (cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/BlockHeader.hs:207-248).
    """
    data = _header_variants()[variant]
    answer = oracle.decode_detailed("header", data, era="conway", protocol_version=(major, 0))
    if variant == "golden":
        assert answer.ok, answer.error
        return
    want = HEADER_LENGTH_VERDICTS.get((variant, major))
    if want is None:
        pytest.fail(f"no recorded verdict for {variant} at PV {major}: oracle says {answer}")
    assert answer.ok is want, answer.error


# ---------------------------------------------------------------------------
# Cross-check: oracle vs cardano-cli 11.2.4 (toolbox image, m7.0.2)
# ---------------------------------------------------------------------------

MUTATION_SEED = 20261221
MUTATION_COUNT = 1000


def _mutations(base: bytes, seed: int, count: int) -> list[bytes]:
    """Deterministic byte-level mutations of ``base`` (bit flips, cuts, inserts)."""
    rng = random.Random(seed)
    out: list[bytes] = []
    while len(out) < count:
        data = bytearray(base)
        op = rng.randrange(6)
        i = rng.randrange(len(data))
        if op == 0:
            data[i] ^= 1 << rng.randrange(8)
        elif op == 1:
            data[i] = rng.randrange(256)
        elif op == 2:
            del data[i]
        elif op == 3:
            data.insert(i, rng.randrange(256))
        elif op == 4:
            data = data[: rng.randrange(1, len(data))]
        else:
            data += bytes([rng.randrange(256)])
        out.append(bytes(data))
    return out


def _short_signature_class_mutations(base: bytes) -> dict[str, bytes]:
    """Structural mutations of the Conway golden tx, one per short-signature-class defect.

    These are the malformed-input classes the conformance plan names (short
    and long signatures and keys, duplicate map keys, trailing bytes, sets
    with and without tag 258, empty sets, indefinite-length containers,
    non-minimal integers), applied by byte surgery so that each case differs
    from the golden in exactly one place. The verdict on each one is
    cardano-cli's, not ours: the test only checks that the oracle agrees.
    """
    assert base[0] == 0x84 and base[1] == 0xB4, base[:2].hex()  # [body{20}, wits, valid, aux]
    body_end = _item_end(base, 1)
    wits_end = _item_end(base, body_end)
    # body key 0 (inputs): d9 0102 (tag 258) 81 [txid, ix]
    assert base[2:6] == b"\x00\xd9\x01\x02", base[2:6].hex()
    inputs_end = _item_end(base, 3)
    first_input = base[6:inputs_end]
    assert first_input[:2] == b"\x81\x82" and first_input[-1] == 0x00, first_input.hex()
    index_pos = inputs_end - 1
    first_key_end = _item_end(base, _item_end(base, 2))
    # witness set key 0 (vkey witnesses): d9 0102 82 [vkey, sig] [vkey, sig]
    w = body_end
    assert base[w] & 0xE0 == 0xA0 and base[w + 1 : w + 5] == b"\x00\xd9\x01\x02"
    vkeys_end = _item_end(base, w + 2)
    assert base[w + 5] == 0x82
    first_wit_end = _item_end(base, w + 6)
    first_wit = base[w + 6 : first_wit_end]
    assert first_wit[:3] == b"\x82\x58\x20" and first_wit[35:37] == b"\x58\x40"
    vkey, sig = first_wit[3:35], first_wit[37:101]

    def with_wit(new: bytes) -> bytes:
        return base[: w + 6] + new + base[first_wit_end:]

    assert base[wits_end] == 0xF5  # is_valid = true
    return {
        "sig-63-bytes": with_wit(b"\x82\x58\x20" + vkey + b"\x58\x3f" + sig[:63]),
        "sig-65-bytes": with_wit(b"\x82\x58\x20" + vkey + b"\x58\x41" + sig + b"\x00"),
        "vkey-31-bytes": with_wit(b"\x82\x58\x1f" + vkey[:31] + b"\x58\x40" + sig),
        "vkey-33-bytes": with_wit(b"\x82\x58\x21" + vkey + b"\x00\x58\x40" + sig),
        "trailing-byte": base + b"\x00",
        "body-duplicate-key-fee": base[:1] + b"\xb5\x02\x00" + base[2:],
        "body-duplicate-key-inputs": base[:1] + b"\xb5" + base[2:body_end] + base[2:first_key_end],
        "body-indefinite-map": base[:1] + b"\xbf" + base[2:body_end] + b"\xff" + base[body_end:],
        "tx-indefinite-array": b"\x9f" + base[1:] + b"\xff",
        "inputs-untagged-set": base[:3] + base[6:],
        "inputs-empty-tagged-set": base[:3] + b"\xd9\x01\x02\x80" + base[inputs_end:],
        "inputs-empty-untagged-set": base[:3] + b"\x80" + base[inputs_end:],
        "inputs-duplicate-element": base[:6] + b"\x82" + first_input[1:] * 2 + base[inputs_end:],
        "input-index-non-minimal": base[:index_pos] + b"\x18\x00" + base[index_pos + 1 :],
        "vkey-witnesses-empty-tagged-set": base[: w + 2] + b"\xd9\x01\x02\x80" + base[vkeys_end:],
        "vkey-witnesses-duplicate-element": base[: w + 5] + b"\x83" + first_wit + base[w + 6 :],
        "is-valid-as-int": base[:wits_end] + b"\x01" + base[wits_end + 1 :],
    }


@pytest.mark.slow
def test_conway_tx_mutations_agree_with_cardano_cli(
    oracle: SubprocessLedgerOracle, oracle_toolbox: DockerOracleToolbox, tmp_path: Path
) -> None:
    """On the short-signature-class mutations plus 1,000 seeded byte mutations of the
    Conway golden tx, the oracle's verdict and txid equal
    ``cardano-cli conway transaction txid`` from the 11.2.4 release.
    """
    base = (LEDGER_ERAS / "conway/impl/golden/tx.cbor").read_bytes()
    structural = _short_signature_class_mutations(base)
    seeded = _mutations(base, MUTATION_SEED, MUTATION_COUNT)
    names = ["golden", *structural, *(f"seeded-{i}" for i in range(len(seeded)))]
    cases = [base, *structural.values(), *seeded]
    assert all(data != base for data in cases[1 : 1 + len(structural)])
    for n, data in enumerate(cases):
        envelope = {"type": "Tx ConwayEra", "description": "", "cborHex": data.hex()}
        (tmp_path / f"{n:04d}.json").write_text(json.dumps(envelope))
    script = (
        "for f in /cases/*.json; do "
        'out=$(cardano-cli conway transaction txid --tx-file "$f" --output-text 2>/dev/null) '
        '&& echo "$(basename $f) ok $out" || echo "$(basename $f) err"; done'
    )
    proc = subprocess.run(
        ["docker", "run", "--rm", "-v", f"{tmp_path}:/cases:ro", "--entrypoint", "bash"]
        + [oracle_toolbox.image, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        timeout=1800,
    )
    cli: dict[int, bytes | None] = {}
    for line in proc.stdout.splitlines():
        name, verdict, *rest = line.split()
        cli[int(name.removesuffix(".json"))] = bytes.fromhex(rest[0]) if verdict == "ok" else None
    assert len(cli) == len(cases)
    disagreements = []
    for n, data in enumerate(cases):
        answer = oracle.decode_detailed("tx", data, era="conway")
        oracle_txid = answer.hash if answer.ok else None
        if oracle_txid != cli[n]:
            disagreements.append((names[n], data.hex(), oracle_txid, cli[n], answer.error))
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
