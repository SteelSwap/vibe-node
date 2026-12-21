"""The Haskell oracle toolbox (m7.0.2): cardano-node 11.2.4 release binaries.

Two groups:

* Parser tests on output recorded from the 11.2.4 binaries (``recorded/``),
  so the toolbox's reading of Haskell output is checked offline in CI.
* ``oracle`` tests that run the pinned image (docker; never in CI). They are
  the module's verification against Haskell: the binaries' identity, the
  ``cardano-cli`` tx id of cardano-ledger's Conway golden tx, and the
  ``db-analyser`` 11.2.4 interface.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import cbor2pure
import pytest
from helpers import CLI_VERSION, CONWAY_GOLDEN_TX, NODE_GIT_REV, NODE_VERSION, golden_bytes

from vibe.tools.oracle.toolbox import (
    DockerOracleToolbox,
    parse_ping_tip,
    parse_query_tip,
    parse_txid,
    parse_version,
    text_envelope_tx,
)
from vibe.tools.oracle.types import DecodeResult, OracleToolbox, PingTip

RECORDED = Path(__file__).parent / "recorded"

# ``cardano-cli 11.7.0.0 conway transaction txid`` on the Conway golden tx
# (recorded/conway-txid.json, produced by the pinned 11.2.4 image).
CONWAY_GOLDEN_TXID = "38cc794b8eb75c242a0fb06531ac938e7c1d660c9352dc0aece214187acd43c2"


def _recorded(name: str) -> str:
    return (RECORDED / name).read_text()


# ---------------------------------------------------------------------------
# Offline: parsers on recorded 11.2.4 output
# ---------------------------------------------------------------------------


def test_toolbox_implements_contract():
    assert isinstance(DockerOracleToolbox(image="unused"), OracleToolbox)


@pytest.mark.parametrize(
    ("tool", "version", "rev"),
    [
        ("cardano-node", NODE_VERSION, NODE_GIT_REV),
        ("cardano-cli", CLI_VERSION, NODE_GIT_REV),
        ("snapshot-converter", "5.5.0.0", None),  # "git rev unavailable" in the release build
    ],
)
def test_parse_version_recorded(tool, version, rev):
    v = parse_version(tool, _recorded(f"{tool}--version.txt"))
    assert (v.version, v.git_rev) == (version, rev)
    assert v.platform is not None and v.platform.startswith("linux-")


@pytest.mark.golden
def test_parse_txid_recorded():
    assert parse_txid(_recorded("conway-txid.json")).hex() == CONWAY_GOLDEN_TXID


@pytest.mark.golden
def test_recorded_txid_is_hash_of_original_body_bytes():
    """The CLI's id is blake2b-256 of the body's original bytes (``hashAnnotated``).

    Consistency check of the recorded oracle answer against the golden bytes,
    not a vibe verification: the body slice is taken from the golden file.
    """
    tx = golden_bytes(CONWAY_GOLDEN_TX)
    assert tx[0] == 0x84  # [body, wits, is_valid, aux]
    stream = io.BytesIO(tx[1:])
    cbor2pure.CBORDecoder(stream).decode()
    body = tx[1 : 1 + stream.tell()]
    assert hashlib.blake2b(body, digest_size=32).hexdigest() == CONWAY_GOLDEN_TXID


def test_txid_only_for_eras_with_cli_commands():
    """cardano-cli 11.7.0.0 has era command groups for conway and dijkstra only."""
    assert '"type": "Tx ConwayEra"' in text_envelope_tx(b"\x80", "conway")
    with pytest.raises(ValueError, match="no 'babbage' era commands"):
        DockerOracleToolbox(image="unused").txid(b"\x80", "babbage")


def test_parse_ping_tip_shapes():
    # PingTip's ToJSON (Ping.hs:555-561), with and without WithHost's "host" key.
    line = '{"blockNo":42,"hash":"%s","host":"127.0.0.1:3001","rtt":0.01,"slotNo":4200}' % (
        "ab" * 32
    )
    assert parse_ping_tip("negotiated\n" + line + "\n") == PingTip(4200, b"\xab" * 32, 42, 0.01)
    genesis = '[{"blockNo":0,"hash":"","rtt":0.0,"slotNo":0}]'
    assert parse_ping_tip(genesis) == PingTip(0, b"", 0, 0.0)
    with pytest.raises(ValueError, match="no tip"):
        parse_ping_tip('{"network_rtt": 0.1}')


def test_parse_query_tip_at_genesis_and_synced():
    assert parse_query_tip('{"era": "Conway", "syncProgress": "0.00"}').slot is None
    tip = parse_query_tip(
        '{"block": 7, "epoch": 1, "era": "Conway", "hash": "%s", "slot": 99,'
        ' "slotInEpoch": 9, "slotsToEpochEnd": 1, "syncProgress": "100.00"}' % ("cd" * 32)
    )
    assert (tip.slot, tip.block, tip.hash) == (99, 7, b"\xcd" * 32)


# ---------------------------------------------------------------------------
# Oracle: the pinned 11.2.4 image (docker; not in CI)
# ---------------------------------------------------------------------------


@pytest.mark.oracle
def test_image_is_pinned(oracle_toolbox: DockerOracleToolbox):
    assert oracle_toolbox.is_pinned(), (
        f"{oracle_toolbox.image} has image ID {oracle_toolbox.image_id()}, not one of the "
        "PINNED_IMAGES (infra/haskell-oracle/README.md)"
    )


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("tool", "version"), [("cardano-node", NODE_VERSION), ("cardano-cli", CLI_VERSION)]
)
def test_binaries_are_release_11_2_4(oracle_toolbox: DockerOracleToolbox, tool, version):
    v = oracle_toolbox.version(tool)
    assert (v.version, v.git_rev) == (version, NODE_GIT_REV)


@pytest.mark.oracle
def test_cli_txid_of_conway_golden_tx(oracle_toolbox: DockerOracleToolbox):
    tx = golden_bytes(CONWAY_GOLDEN_TX)
    assert oracle_toolbox.txid(tx, "conway") == DecodeResult(
        True, bytes.fromhex(CONWAY_GOLDEN_TXID), None
    )


@pytest.mark.oracle
@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (lambda b: b[:-1], "DeserialiseFailure"),  # truncated
        (lambda b: b + b"\x00", "DecoderErrorLeftover"),  # trailing byte
    ],
    ids=["truncated", "trailing-byte"],
)
def test_cli_txid_rejects_malformed_conway_tx(oracle_toolbox: DockerOracleToolbox, mutate, error):
    r = oracle_toolbox.txid(mutate(golden_bytes(CONWAY_GOLDEN_TX)), "conway")
    assert not r.ok and r.hash is None and error in (r.error or "")


@pytest.mark.oracle
def test_db_analyser_interface(oracle_toolbox: DockerOracleToolbox):
    """db-analyser 11.2.4 has ``--store-ledger`` and ``--db-validation``.

    ``--only-immutable-db`` no longer exists: db-analyser always reads only the
    ImmutableDB and ledger snapshots (vendor/ouroboros-consensus/docs/website/
    contents/references/consensus_tools.md:89-92; flags in
    ouroboros-consensus-cardano/app/DBAnalyser/Parsers.hs:108-310).
    """
    out = oracle_toolbox.run("db-analyser", "--help", check=False)
    text = out.stdout + out.stderr
    assert "--store-ledger SLOT_NUMBER" in text
    assert "--db-validation" in text and "validate-all-blocks" in text
    assert "--only-immutable-db" not in text
