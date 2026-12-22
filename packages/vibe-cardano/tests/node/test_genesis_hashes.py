"""Genesis and checkpoints files: read and hash-checked exactly as Haskell does.

* Shelley, Alonzo, Conway, Dijkstra: blake2b-256 of the file bytes
  (``readGenesisAny`` / ``checkExpectedGenesisHash``, Protocol/Shelley.hs:118-149).
* Byron: blake2b-256 of the canonical-JSON rendering (cardano-ledger
  ``readGenesisData``, Chain/Genesis/Data.hs:164-181).
* Checkpoints: blake2b-256 of the file bytes (``readCheckpointsMap``,
  Protocol/Checkpoints.hs:56-79).

Every configuration below is an official one: the hashes it names are the
expected values, so a pass means our hashing agrees with the Haskell node's.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CardanoProtocolInstantiationError,
)
from vibe.cardano.node.configuration import (
    NodeCheckpointsConfiguration,
    make_node_configuration,
)
from vibe.cardano.node.protocol import byron, checkpoints, shelley
from vibe.cardano.node.protocol.cardano import read_genesis_files

ROOT = Path(__file__).resolve().parents[4]
MAINNET = ROOT / "vendor/cardano-node/configuration/cardano/mainnet-config.json"
MAINNET_YAML = ROOT / "vendor/cardano-node/configuration/cardano/mainnet-config.yaml"
PREVIEW = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
DEVNET = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"
COMPARE = ROOT / "vendor/cardano-node/cardano-node/test/cardano-config-compare/config"

CONFIGS = {
    "mainnet": MAINNET,
    "mainnet-yaml": MAINNET_YAML,
    "preview": PREVIEW,
    "devnet": DEVNET,
    "compare-legacy": COMPARE / "config.json",
    "compare-envelope": COMPARE / "config-envelope.json",
}

# (Byron, Shelley, Alonzo, Conway) hashes the official files name.
EXPECTED = {
    "mainnet": (
        "5f20df933584822601f9e3f8c024eb5eb252fe8cefb24d1317dc3d432e940ebb",
        "1a3be38bcbb7911969283716ad7aa550250226b76a61fc51cc9a9a35d9276d81",
        "7e94a15f55d1e82d10f09203fa1d40f8eede58fd8066542cf6566008068ed874",
        "15a199f895e461ec0ffc6dd4e4028af28a492ab4e806d39cb674c88f7643ef62",
    ),
    "preview": (
        "83de1d7302569ad56cf9139a41e2e11346d4cb4a31c00142557b6ab3fa550761",
        "363498d1024f84bb39d3fa9593ce391483cb40d479b87233f868d6e57c3a400d",
        "7e94a15f55d1e82d10f09203fa1d40f8eede58fd8066542cf6566008068ed874",
        "9cc5084f02e27210eacba47af0872e3dba8946ad9460b6072d793e1d2f3987ef",
    ),
}


def _skip_missing(path: Path) -> None:
    if not path.exists():
        pytest.skip(f"{path.relative_to(ROOT)} not present (submodule not checked out?)")


@pytest.mark.parametrize("name", sorted(CONFIGS))
def test_every_official_hash_verifies(name: str) -> None:
    """Resolve the configuration and read every genesis and checkpoints file it
    names: each must hash to the value the configuration states.
    """
    path = CONFIGS[name]
    _skip_missing(path)
    nc = make_node_configuration(["run", "--config", str(path)])
    files = read_genesis_files(nc.protocol_config, None)
    npc = nc.protocol_config
    assert files.byron_hash == npc.byron.genesis_file_hash
    assert files.shelley_hash == npc.shelley.genesis_file_hash
    assert files.alonzo_hash == npc.alonzo.genesis_file_hash
    assert files.conway_hash == npc.conway.genesis_file_hash
    if npc.dijkstra is not None:
        assert files.dijkstra_hash == npc.dijkstra.genesis_file_hash
    if npc.checkpoints.checkpoints_file is not None:
        assert files.checkpoints
    if name in EXPECTED:
        got = tuple(
            h.hex()
            for h in (files.byron_hash, files.shelley_hash, files.alonzo_hash, files.conway_hash)
        )
        assert got == EXPECTED[name]


def test_mainnet_checkpoints() -> None:
    _skip_missing(MAINNET)
    nc = make_node_configuration(["run", "--config", str(MAINNET)])
    cp = nc.protocol_config.checkpoints
    assert cp.checkpoints_file_hash is not None
    assert cp.checkpoints_file_hash.hex().startswith("3e6dee5b")
    cmap = checkpoints.read_checkpoints_map(cp)
    assert len(cmap) == 2767
    assert all(len(h) == 32 for h in cmap.values())


def test_preview_checkpoints() -> None:
    _skip_missing(PREVIEW)
    nc = make_node_configuration(["run", "--config", str(PREVIEW)])
    cp = nc.protocol_config.checkpoints
    assert cp.checkpoints_file_hash is not None
    assert cp.checkpoints_file_hash.hex().startswith("bb5056ff")
    assert len(checkpoints.read_checkpoints_map(cp)) > 0


def test_byron_hash_is_canonical_json_not_file_bytes() -> None:
    """The Byron hash ignores whitespace and key order; the file-byte hash does not."""
    _skip_missing(MAINNET)
    path = MAINNET.parent / "mainnet-byron-genesis.json"
    raw = path.read_bytes()
    _, h = byron.byron_genesis_hash(raw)
    reordered = json.dumps(dict(reversed(list(json.loads(raw).items()))), indent=4).encode()
    assert byron.byron_genesis_hash(reordered)[1] == h
    import hashlib

    assert hashlib.blake2b(raw, digest_size=32).digest() != h


@pytest.mark.parametrize(
    "text",
    [
        b'{"a": 1.5}',  # no fractions
        b'{"a": 1e3}',  # no exponents
        b'{"a": -0}',  # no sign on zero
        b'{"a": 1000000000000000}',  # at most 15 digits (manyN 14 digit)
        b'{"a": "x\\ny"}',  # only \" and \\ escapes
        b'{"a": "\\u0041"}',
        b'{"a": 1,}',
        b"[1,]",
        b"nul",
    ],
)
def test_canonical_json_rejects_what_parse_canonical_json_rejects(text: bytes) -> None:
    with pytest.raises(ValueError):
        byron.parse_canonical_json(text)


def test_canonical_json_grammar_differs_from_json() -> None:
    """canonical-json 0.6.0.1 ``Parse.hs``: what Python's ``json`` would get wrong."""
    # A raw control byte and a non-UTF-8 byte are ordinary string bytes (Char8).
    raw = b'{"a": "x\ny\xff"}'
    assert byron.render_canonical_json(byron.parse_canonical_json(raw)) == b'{"a":"x\ny\xff"}'
    # Duplicate keys are kept, sorted stably and all rendered (so they change the
    # hash); a field lookup sees the first (fromJSField uses lookup).
    dup = byron.parse_canonical_json(b'{"b": 1, "a": 2, "b": 0}')
    assert byron.render_canonical_json(dup) == b'{"a":2,"b":1,"b":0}'
    assert byron.to_python(dup) == {"b": 1, "a": 2}
    # U+00A0 is whitespace to Parsec's ``spaces`` on a Latin-1 Char.
    assert byron.parse_canonical_json(b"\xa0[\xa01\xa0]") == [1]
    # There is no ``eof``: input after the first value is ignored.
    assert byron.parse_canonical_json(b"[1] trailing") == [1]
    assert byron.parse_canonical_json(b"-123456789012345") == -123456789012345


def test_byron_network_magic_and_system_start() -> None:
    _skip_missing(MAINNET)
    genesis, _ = byron.read_genesis(str(MAINNET.parent / "mainnet-byron-genesis.json"), None)
    magic, start = byron.network_magic_and_system_start(genesis)
    assert magic == 764824073
    assert start.isoformat() == "2017-09-23T21:44:51+00:00"
    assert (
        byron.network_magic_and_system_start(
            {"startTime": 0, "protocolConsts": {"protocolMagic": -1}}
        )[0]
        == 2**32 - 1
    )  # Word32 from fromIntegral wraps
    for bad in ({}, {"startTime": 0}, {"startTime": "0", "protocolConsts": {"protocolMagic": 1}}):
        with pytest.raises(ValueError):
            byron.network_magic_and_system_start(bad)


def test_byron_schema_error_is_a_read_error(tmp_path: Path) -> None:
    path = tmp_path / "byron.json"
    path.write_bytes(b'{"startTime": 1}')
    with pytest.raises(byron.GenesisReadError, match="GenesisDataSchemaError"):
        byron.read_genesis(str(path), None)


def test_canonical_json_rejects_non_integers() -> None:
    with pytest.raises(ValueError):
        byron.parse_canonical_json(b'{"a": 1.5}')
    with pytest.raises(ValueError):
        byron.parse_canonical_json(b'{"a": 9007199254740992}')
    assert (
        byron.render_canonical_json({"b": [1, "x\\"], "a": None}) == b'{"a":null,"b":[1,"x\\\\"]}'
    )


# ---------------------------------------------------------------------------
# Tampering: one changed byte is refused
# ---------------------------------------------------------------------------


@pytest.fixture
def preview_copy(tmp_path: Path) -> Path:
    _skip_missing(PREVIEW)
    for f in PREVIEW.parent.iterdir():
        if f.is_file():
            shutil.copy(f, tmp_path / f.name)
    return tmp_path


def _flip_one_byte(path: Path) -> None:
    data = bytearray(path.read_bytes())
    i = data.index(b'"networkMagic"') if b'"networkMagic"' in data else len(data) // 2
    # Change one digit inside the value so the file stays valid JSON.
    j = i
    while not chr(data[j]).isdigit():
        j += 1
    data[j] = ord("1") if data[j] != ord("1") else ord("2")
    path.write_bytes(bytes(data))


def test_tampered_shelley_genesis_is_refused_at_config_time(preview_copy: Path) -> None:
    """The envelope reads and checks every genesis file while parsing the
    configuration (cardano-config ``parseConfigurationBody``).
    """
    _flip_one_byte(preview_copy / "shelley-genesis.json")
    with pytest.raises(shelley.GenesisHashMismatch) as info:
        make_node_configuration(["run", "--config", str(preview_copy / "config.json")])
    assert info.value.expected.hex() == EXPECTED["preview"][1]
    assert info.value.actual != info.value.expected
    assert "Wrong genesis file" in str(info.value)


def test_tampered_byron_genesis_is_refused(preview_copy: Path) -> None:
    path = preview_copy / "byron-genesis.json"
    data = path.read_bytes().replace(b'"k": 432', b'"k": 433', 1)
    assert data != path.read_bytes()
    path.write_bytes(data)
    with pytest.raises(byron.GenesisHashMismatch):
        make_node_configuration(["run", "--config", str(preview_copy / "config.json")])


def test_tampered_genesis_in_legacy_dialect(tmp_path: Path) -> None:
    """The legacy dialect checks the hashes when the protocol is instantiated:
    ``CardanoProtocolInstantiationShelleyGenesisReadError (GenesisHashMismatch …)``.
    """
    _skip_missing(COMPARE / "config.json")
    for f in COMPARE.iterdir():
        shutil.copy(f, tmp_path / f.name)
    _flip_one_byte(tmp_path / "shelley-genesis.json")
    nc = make_node_configuration(["run", "--config", str(tmp_path / "config.json")])
    with pytest.raises(CardanoProtocolInstantiationError) as info:
        read_genesis_files(nc.protocol_config, nc.protocol_files)
    assert info.value.kind == "CardanoProtocolInstantiationShelleyGenesisReadError"
    assert isinstance(info.value.detail, shelley.GenesisHashMismatch)


def test_tampered_checkpoints_are_refused(preview_copy: Path) -> None:
    path = preview_copy / "checkpoints.json"
    path.write_bytes(path.read_bytes() + b"\n")
    nc = make_node_configuration(["run", "--config", str(preview_copy / "config.json")])
    with pytest.raises(checkpoints.CheckpointsHashMismatch):
        checkpoints.read_checkpoints_map(nc.protocol_config.checkpoints)


def test_checkpoints_decoding_errors(tmp_path: Path) -> None:
    def read(obj: object) -> dict[int, bytes]:
        p = tmp_path / "cp.json"
        p.write_text(json.dumps(obj))
        return checkpoints.read_checkpoints_map(NodeCheckpointsConfiguration(str(p), None))

    h = "ab" * 32
    assert read({"checkpoints": [{"blockNo": 1, "hash": h}]}) == {1: bytes.fromhex(h)}
    with pytest.raises(checkpoints.CheckpointsDecodeError, match="Duplicate"):
        read({"checkpoints": [{"blockNo": 1, "hash": h}, {"blockNo": 1, "hash": h}]})
    with pytest.raises(checkpoints.CheckpointsDecodeError, match="hash size"):
        read({"checkpoints": [{"blockNo": 1, "hash": "abcd"}]})
    assert checkpoints.read_checkpoints_map(NodeCheckpointsConfiguration(None, None)) == {}


def test_check_expected_genesis_hash() -> None:
    import hashlib

    data = b'{"x": 1}'
    h = hashlib.blake2b(data, digest_size=32).digest()
    assert shelley.check_expected_genesis_hash(data, h) == h
    assert shelley.check_expected_genesis_hash(data, None) == h
    with pytest.raises(shelley.GenesisHashMismatch):
        shelley.check_expected_genesis_hash(data + b" ", h)
    assert shelley.genesis_hash_to_praos_nonce(h).hash == h


# ---------------------------------------------------------------------------
# The Haskell side
# ---------------------------------------------------------------------------


def haskell_node_startup_error(node_bin: str, config: Path, workdir: Path) -> str:
    """Start ``cardano-node run`` on ``config`` and return what it prints when it
    stops (it refuses a mismatched genesis file before opening a socket).
    """
    proc = subprocess.run(
        [
            node_bin,
            "run",
            "--config",
            str(config),
            "--topology",
            str(config.parent / "topology.json"),
            "--database-path",
            str(workdir / "db"),
            "--socket-path",
            str(workdir / "node.socket"),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    return proc.stdout + proc.stderr


@pytest.mark.skipif(
    not os.environ.get("VIBE_HASKELL_NODE_BIN"),
    reason=(
        "needs a cardano-node 11.2.4 binary (set VIBE_HASKELL_NODE_BIN, or run it in the "
        "oracle image): compares the Haskell node's refusal of the same tampered genesis file"
    ),
)
def test_haskell_refuses_the_same_tampered_genesis(preview_copy: Path, tmp_path: Path) -> None:
    _flip_one_byte(preview_copy / "shelley-genesis.json")
    with pytest.raises(shelley.GenesisHashMismatch) as info:
        make_node_configuration(["run", "--config", str(preview_copy / "config.json")])
    out = haskell_node_startup_error(
        os.environ["VIBE_HASKELL_NODE_BIN"], preview_copy / "config.json", tmp_path
    )
    assert info.value.actual.hex() in out
    assert info.value.expected.hex() in out
