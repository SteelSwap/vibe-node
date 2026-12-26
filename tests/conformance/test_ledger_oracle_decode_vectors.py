"""The frozen run of the ledger oracle's acceptance tests (module m7.0.8), offline.

``tests/conformance/vectors/oracle-decode/`` holds what the pinned ledger
oracle (cardano-node 11.2.4 libraries) answered to every decode question of
``test_ledger_oracle_decode.py``, and the 1,018 Conway-tx cases on which it was
compared with ``cardano-cli conway transaction txid`` from the pinned toolbox
(``python -m vibe.tools.oracle.decode_vectors``). These tests run without
Docker. They check that:

* the files are the ones the meta records, made by pinned images;
* the questions are still the ones the acceptance tests ask: the same goldens
  (a pin bump that adds, drops or changes one fails here until re-frozen), the
  same bytes (SHA-256) and the same mutation corpus (seed reproducibility);
* Haskell's answers satisfy every acceptance claim: each golden decodes in
  its HFC era (the era index vibe's ``ERA_NAMES`` gives its name), the disk
  and node-to-node codecs give the same block hash, a header hashes like its
  block, ``txId`` of each Shelley-based GenTx golden is its GenTxId golden,
  each ledger ``tx.cbor`` re-encodes to itself, Dijkstra's ``hashTx`` is
  ``hashtx.hex``, ``HeaderHash_Byron`` is the Byron block's hash, the header
  list-length verdicts are the recorded ones, and the oracle and cardano-cli
  agree on every mutation.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import ERA_NAMES
from vibe.tools.oracle import decode_vectors as dv
from vibe.tools.oracle.ledger import is_pinned
from vibe.tools.oracle.toolbox import PINNED_IMAGES as TOOLBOX_PINS

pytestmark = pytest.mark.golden

ERA_INDEX = {name: index for index, name in enumerate(ERA_NAMES)} | {
    "Byron_EBB": 0,
    "Byron_regular": 0,
}

if not dv.DISK.is_dir() or not dv.LEDGER_ERAS.is_dir():
    pytest.skip(
        "vendor/ouroboros-consensus or vendor/cardano-ledger is not checked out",
        allow_module_level=True,
    )


def _jsonl(data: bytes) -> list[dict]:
    return [json.loads(line) for line in data.decode().splitlines()]


META = json.loads(dv.META.read_text())
GOLDENS_BYTES = dv.GOLDENS.read_bytes()
MUTATIONS_GZ = dv.MUTATIONS.read_bytes()
MUTATIONS_BYTES = gzip.decompress(MUTATIONS_GZ)
GOLDENS = _jsonl(GOLDENS_BYTES)
MUTATIONS = _jsonl(MUTATIONS_BYTES)


def _row(kind: str, name: str) -> dict:
    rows = [r for r in GOLDENS if r["kind"] == kind and r["input"].endswith("/" + name)]
    assert len(rows) == 1, (kind, name)
    return rows[0]


def _suffix(row: dict) -> str:
    return Path(row["input"]).name.split("_", 1)[1]


def _cbor_hash32(golden: bytes) -> str:
    assert golden[-34:-32] == b"\x58\x20", golden.hex()
    return golden[-32:].hex()


# ---------------------------------------------------------------------------
# Files, pins, questions
# ---------------------------------------------------------------------------


def test_meta_files_and_pins() -> None:
    """The files are the meta's, made by pinned oracle and toolbox images."""
    files = META["files"]
    assert hashlib.sha256(GOLDENS_BYTES).hexdigest() == files["goldens.jsonl"]
    assert hashlib.sha256(MUTATIONS_BYTES).hexdigest() == files["cli_mutations.jsonl"]
    assert hashlib.sha256(MUTATIONS_GZ).hexdigest() == files["cli_mutations.jsonl.gz"]
    assert is_pinned(META["oracle"]["image_id"])
    tid = META["toolbox"]["image_id"]
    assert any(tid in (p.manifest_digest, p.config_digest) for p in TOOLBOX_PINS)
    assert META["toolbox"]["cardano_cli"].startswith("cardano-cli 11.7.0.0 ")
    assert META["counts"] == {
        "decodes": len(GOLDENS),
        "cli_cases": len(MUTATIONS),
        "cli_accepted": sum(r["cli_txid"] is not None for r in MUTATIONS),
        "disagreements": 0,
    }


def test_questions_are_the_acceptance_tests() -> None:
    """Same requests, in the same order, on the same bytes as the vendored goldens."""
    keys = ("kind", "input", "era", "pv")
    frozen = [{k: r[k] for k in keys if k in r} for r in GOLDENS]
    assert frozen == dv.golden_requests()
    for row in GOLDENS:
        assert hashlib.sha256(dv.request_bytes(row)).hexdigest() == row["sha256"], row["input"]


def test_mutation_corpus_reproduces() -> None:
    """The 1 + 17 + 1,000 cases rebuild byte for byte from the golden tx and the seed."""
    assert (META["mutation_seed"], META["mutation_count"]) == (
        dv.MUTATION_SEED,
        dv.MUTATION_COUNT,
    )
    cases = dv.mutation_cases()
    assert len(cases) == len(MUTATIONS) == 1 + 17 + dv.MUTATION_COUNT
    for n, ((name, data), row) in enumerate(zip(cases, MUTATIONS, strict=True)):
        assert (row["n"], row["name"]) == (n, name)
        assert hashlib.sha256(data).hexdigest() == row["sha256"], name


# ---------------------------------------------------------------------------
# Haskell's answers against each acceptance claim
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind", ["disk-block", "n2n-block", "n2n-header", "gentx", "n2c-gentx", "n2c-apply-tx-err"]
)
def test_consensus_goldens_decode_in_their_era(kind: str) -> None:
    """Every consensus golden of the kind decodes, in its HFC era (vibe's era index)."""
    rows = [r for r in GOLDENS if r["kind"] == kind]
    assert rows
    for row in rows:
        assert row["ok"], (row["input"], row["error"])
        if kind == "n2c-apply-tx-err" and "WrongEra" in row["input"]:
            assert row["era_index"] == -1
            assert row["value_text"].startswith("HardForkApplyTxErrWrongEra")
            continue
        assert row["era_index"] == ERA_INDEX[_suffix(row)], row["input"]
        if kind == "n2c-apply-tx-err":
            assert row["value_text"].startswith("HardForkApplyTxErrFromEra")
        else:
            assert row["hash"] is not None and len(bytes.fromhex(row["hash"])) == 32


def test_disk_and_n2n_codecs_agree_and_headers_hash_like_blocks() -> None:
    """``decodeDisk`` and ``decodeNodeToNode`` give one block hash; a header hashes like its block."""
    n2n_blocks = {_suffix(r): r for r in GOLDENS if r["kind"] == "n2n-block"}
    disk_blocks = {_suffix(r): r for r in GOLDENS if r["kind"] == "disk-block"}
    assert n2n_blocks.keys() == disk_blocks.keys() and len(n2n_blocks) == 8
    for suffix, row in n2n_blocks.items():
        assert row["hash"] == disk_blocks[suffix]["hash"], suffix
    headers = [r for r in GOLDENS if r["kind"] == "n2n-header"]
    assert len(headers) == 9
    for row in headers:
        if _suffix(row) in n2n_blocks:
            assert row["hash"] == n2n_blocks[_suffix(row)]["hash"], row["input"]


def test_gentx_ids_equal_gentxid_goldens() -> None:
    """``txId`` of each Shelley-based GenTx golden is its N2N and N2C GenTxId golden.

    Byron's ``GenTxId`` golden is ``serializeCborHash "golden"``
    (Byron/Examples.hs:262-266; cardano-ledger byron testlib
    Test/Cardano/Chain/UTxO/Example.hs:78-79,147-148), not the hash of its GenTx.
    """
    for kind, directory in (("gentx", dv.N2N), ("n2c-gentx", dv.N2C)):
        rows = [r for r in GOLDENS if r["kind"] == kind]
        assert len(rows) == 8
        for row in rows:
            name = Path(row["input"]).name.replace("GenTx_", "GenTxId_", 1)
            txid = _cbor_hash32((directory / name).read_bytes())
            if _suffix(row) == "Byron":
                assert txid == hashlib.blake2b(b"\x66golden", digest_size=32).hexdigest()
                assert row["hash"] != txid
            else:
                assert row["hash"] == txid, name
                if kind == "gentx":
                    other = _cbor_hash32((dv.N2C / name).read_bytes())
                    assert row["hash"] == other, name


def test_header_hash_golden_byron() -> None:
    """``HeaderHash_Byron`` is ``blockHash exampleBlock`` (Byron/Examples.hs:259-260)."""
    golden = _cbor_hash32((dv.DISK / "HeaderHash_Byron").read_bytes())
    assert _row("disk-block", "Block_Byron_regular")["hash"] == golden


@pytest.mark.parametrize("era", dv.LEDGER_TX_ERAS)
def test_ledger_golden_tx_decodes_and_reencodes(era: str) -> None:
    """Each ``tx.cbor`` decodes at ``eraProtVerLow`` and re-encodes to the same bytes."""
    rows = [r for r in GOLDENS if r["kind"] == "tx" and r["era"] == era]
    assert len(rows) == 1
    assert rows[0]["ok"], rows[0]["error"]
    assert rows[0]["reencode_identical"] is True


def test_dijkstra_hashtx_golden() -> None:
    """``hashTx`` of the Dijkstra golden tx equals ``hashtx.hex`` (GoldenSpec.hs:24-28)."""
    want = (dv.LEDGER_ERAS / "dijkstra/impl/golden/hashtx.hex").read_text().strip()
    rows = [r for r in GOLDENS if r["kind"] == "tx" and r["era"] == "dijkstra"]
    assert rows[0]["extra"]["hash_tx"] == want


def test_header_list_length_verdicts() -> None:
    """Haskell's verdict on each header variant at each decoder version is the recorded one."""
    rows = [r for r in GOLDENS if r["kind"] == "header"]
    got = {(r["input"].removeprefix("variant:"), r["pv"]): r["ok"] for r in rows}
    assert got == dv.HEADER_LENGTH_VERDICTS
    for r in rows:
        assert (r["error"] is None) is r["ok"]


def test_oracle_and_cardano_cli_agree_on_every_mutation() -> None:
    """Verdict and txid of the oracle's ``tx`` decode equal ``cardano-cli conway transaction txid``."""
    for row in MUTATIONS:
        assert row["oracle_txid"] == row["cli_txid"], row["name"]
        assert row["oracle_ok"] is (row["cli_txid"] is not None), row["name"]
    golden = MUTATIONS[0]
    assert golden["name"] == "golden" and golden["cli_txid"] is not None
    assert golden["cli_txid"] == _row("tx", "conway/impl/golden/tx.cbor")["hash"]
    structural = {r["name"]: r["cli_txid"] is not None for r in MUTATIONS[1:18]}
    # The short-signature class itself is rejected by Haskell.
    for name in ("sig-63-bytes", "sig-65-bytes", "vkey-31-bytes", "vkey-33-bytes"):
        assert structural[name] is False, name
