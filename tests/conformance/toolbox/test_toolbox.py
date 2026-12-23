"""The Haskell oracle toolbox (m7.0.2): cardano-node 11.2.4 release binaries.

Two groups:

* Parser tests on output recorded from the 11.2.4 binaries (``recorded/``),
  so the toolbox's reading of Haskell output is checked offline in CI. The
  ``ping``, ``query tip``, ``transaction submit`` and ``db-analyser`` outputs
  were recorded from 11.2.4 nodes on a ``cardano-testnet create-env`` devnet
  (one forging pool for the synced tip and the submits; one non-forging node
  for the genesis tip).
* ``oracle`` tests that run the pinned image (docker; never in CI). They are
  the module's verification against Haskell: the binaries' identity, the
  ``cardano-cli`` tx id of cardano-ledger's Conway golden tx, and the
  ``db-analyser`` 11.2.4 interface.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest
from helpers import CLI_VERSION, CONWAY_GOLDEN_TX, NODE_GIT_REV, NODE_VERSION, golden_bytes

from vibe.cardano.serialization import legacy_cbor
from vibe.tools.oracle.toolbox import (
    DockerOracleToolbox,
    _Mounts,
    is_ledger_rejection,
    parse_ping_tip,
    parse_query_tip,
    parse_stored_snapshot_slot,
    parse_txid,
    parse_version,
    ping_hex_str,
    text_envelope_tx,
)
from vibe.tools.oracle.types import DecodeResult, OracleToolbox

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
    legacy_cbor.load(stream)
    body = tx[1 : 1 + stream.tell()]
    assert hashlib.blake2b(body, digest_size=32).hexdigest() == CONWAY_GOLDEN_TXID


def test_txid_only_for_eras_with_cli_commands():
    """cardano-cli 11.7.0.0 has era command groups for conway and dijkstra only."""
    assert '"type": "Tx ConwayEra"' in text_envelope_tx(b"\x80", "conway")
    with pytest.raises(ValueError, match="no 'babbage' era commands"):
        DockerOracleToolbox(image="unused").txid(b"\x80", "babbage")


@pytest.mark.golden
def test_parse_ping_tip_recorded():
    """``ping --mode tip`` prints ``hexStr`` hashes: no zero padding (Ping.hs:530-531).

    ``ping-tip.json`` and ``query-tip.json`` were read from the same node at
    the same tip. ``query tip`` prints the hash zero-padded; ``ping`` prints
    byte ``0x01`` as ``1``, so its string has 63 digits and cannot be decoded
    alone, but :func:`ping_hex_str` of the real hash reproduces it.
    """
    ping = parse_ping_tip(_recorded("ping-tip.json"))
    tip = parse_query_tip(_recorded("query-tip.json"))
    assert (ping.slot_no, ping.block_no) == (tip.slot, tip.block)
    assert len(ping.hash_hex) == 2 + 63 and ping.hash is None
    assert tip.hash is not None and ping_hex_str(tip.hash) == ping.hash_hex


@pytest.mark.golden
def test_parse_ping_tip_recorded_genesis():
    """``TipGenesis`` is slot 0, block 0 and ``hexStr mempty`` = ``"0x"`` (Ping.hs:812-813)."""
    ping = parse_ping_tip(_recorded("ping-tip-genesis.json"))
    assert (ping.slot_no, ping.block_no, ping.hash_hex, ping.hash) == (0, 0, "0x", b"")


def test_ping_hash_with_two_digit_bytes_decodes():
    raw = bytes(range(0x10, 0x30))
    line = json.dumps({"blockNo": 1, "hash": ping_hex_str(raw), "rtt": 0.0, "slotNo": 2})
    ping = parse_ping_tip(line)
    assert ping.hash == raw
    with pytest.raises(ValueError, match="no tip"):
        parse_ping_tip('{"network_rtt": 0.1}')


@pytest.mark.golden
def test_parse_query_tip_recorded():
    tip = parse_query_tip(_recorded("query-tip.json"))
    assert (tip.era, tip.epoch, tip.slot_in_epoch, tip.slots_to_epoch_end) == (
        "Dijkstra",
        2,
        96,
        404,
    )
    assert tip.hash is not None and len(tip.hash) == 32
    genesis = parse_query_tip(_recorded("query-tip-genesis.json"))
    assert (genesis.slot, genesis.hash, genesis.block, genesis.epoch) == (None, None, None, 0)


@pytest.mark.golden
@pytest.mark.parametrize(
    ("recording", "rejected"),
    [
        ("submit-ledger-rejection", True),  # ShelleyTxValidationError (MsgRejectTx)
        ("submit-handshake-refused", False),  # wrong magic: HandshakeError
        ("submit-no-socket", False),
        ("submit-era-mismatch-client", False),  # cardano-cli's own era check
    ],
)
def test_submit_rejection_classification_recorded(recording, rejected):
    """Only the node's ledger verdict is a rejection; everything else must raise."""
    assert is_ledger_rejection(_recorded(f"{recording}.stderr.txt")) is rejected


@pytest.mark.golden
def test_parse_store_ledger_trace_recorded():
    """``--store-ledger 502`` on a chain with no block at 502 snapshots at 530."""
    trace = _recorded("db-analyser-store-ledger-502.stderr.txt")
    assert parse_stored_snapshot_slot(trace) == 530
    assert _recorded("db-analyser-store-ledger-502.stdout.txt").startswith("ImmutableDB tip:")
    assert parse_stored_snapshot_slot("[0.1s] Done") is None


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


@pytest.mark.oracle
def test_cardano_testnet_create_env(oracle_toolbox: DockerOracleToolbox, tmp_path):
    """``cardano-testnet create-env`` runs from the image (m7.0.6 builds devnets with it)."""
    m = _Mounts()
    out = m.directory(tmp_path)
    oracle_toolbox.run("cardano-testnet", "create-env", "--output", f"{out}/env", mounts=m)
    assert (tmp_path / "env" / "configuration.yaml").is_file()
