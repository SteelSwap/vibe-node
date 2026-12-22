"""CDDL lane controls: the sidecar agrees with Haskell's own CDDL checks.

Control 1: Haskell-produced bytes validate against the same CDDL the vibe
tests use. For the consensus node-to-node goldens this is exactly the check
``goldenTestCBOR`` runs with ``cddlTestCase`` (cuddle) in ouroboros-consensus
5.5 (src/unstable-consensus-testlib/Test/Util/Serialisation/Golden.hs:90-125,
CDDL.hs:29-64), so a pass proves the sidecar reproduces Haskell's verdict.
The disk goldens, the ledger ``tx.cbor`` goldens, Haskell-written ImmutableDB
chunks and the Haskell-encoded peer-sharing messages are validated the same
way (Haskell has no CDDL test for those; a failure there is a Haskell-side
CDDL gap, not a vibe divergence).

Control 2: a known-bad mutation of each of those inputs fails validation, so
the validator is not accepting everything. It must fail with the tool's
schema verdict (``invalid``): a tool that could not run the check (an unknown
rule, a spec it cannot parse) raises ``CddlOracleError`` instead, and input
that is not one well-formed CBOR item is ``malformed``, so neither can pass
control 2 or read as a vibe divergence by accident.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cddl_helpers import (
    DISK_GOLDEN,
    DISK_SPECS,
    IMM_FIXTURES,
    N2N_GOLDEN,
    N2N_SPECS,
    as_bstr,
    cbor_items,
    goldens,
    has_chunked_bytes,
    ledger_tx_goldens,
    mutate,
)

from vibe.tools.oracle.cddl import CddlOracle, CddlOracleError

pytestmark = pytest.mark.oracle


def _cases() -> list[tuple[str, str, str, Path]]:
    out = []
    for kind, path in goldens(N2N_GOLDEN, N2N_SPECS):
        spec, rule = N2N_SPECS[kind]
        out.append((f"{N2N_GOLDEN.name}/{path.name}", spec, rule, path))
    for kind, path in goldens(DISK_GOLDEN, DISK_SPECS):
        spec, rule = DISK_SPECS[kind]
        out.append((f"disk/{path.name}", spec, rule, path))
    for era, path in ledger_tx_goldens():
        out.append((f"ledger/{era}/tx.cbor", f"ledger/{era}", "transaction", path))
    return out


CASES = _cases()
CHUNKS = sorted(IMM_FIXTURES.glob("*.chunk")) if IMM_FIXTURES.is_dir() else []


@pytest.mark.parametrize(
    ("spec", "rule", "path"), [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_haskell_golden_validates(cddl: CddlOracle, spec: str, rule: str, path: Path) -> None:
    """Control 1: the Haskell golden is valid against its CDDL rule."""
    v = cddl.check(spec, path.read_bytes(), rule)
    assert v.valid, v.message


@pytest.mark.parametrize(
    ("spec", "rule", "path"), [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_mutated_golden_fails(cddl: CddlOracle, spec: str, rule: str, path: Path) -> None:
    """Control 2: a known-bad mutation of the golden is rejected."""
    v = cddl.check(spec, mutate(path.read_bytes()), rule)
    assert not v.valid, f"mutated {path.name} was accepted by {spec}:{rule}"
    assert v.verdict == "invalid", f"mutated {path.name}: {v.verdict}, not a schema failure"


@pytest.mark.parametrize("path", CHUNKS, ids=lambda p: p.name)
def test_haskell_chunk_validates(cddl: CddlOracle, path: Path) -> None:
    """Control 1: every block of a Haskell-written chunk is a ``cardanoBlock``,
    and the chunk a ``chunkFile``, except blocks with chunked Plutus bytes.

    Those (``has_chunked_bytes``) are outside what the CDDL can express
    (conway.cddl:350-360), so cuddle must reject them: the test asserts the
    rejected set is exactly that set, and validates ``chunkFile`` over the
    remaining blocks.
    """
    blocks = cbor_items(path.read_bytes())
    rejected = {
        i
        for i, b in enumerate(blocks)
        if not cddl.check("consensus/disk-chunk", b, "block.cardanoBlock").valid
    }
    chunked = {i for i, b in enumerate(blocks) if has_chunked_bytes(b)}
    assert rejected == chunked, f"rejected {sorted(rejected)}, chunked-bytes {sorted(chunked)}"
    rest = b"".join(b for i, b in enumerate(blocks) if i not in chunked)
    v = cddl.check("consensus/disk-chunk", as_bstr(rest), "chunkFile")
    assert v.valid, v.message


@pytest.mark.parametrize("path", CHUNKS, ids=lambda p: p.name)
def test_mutated_chunk_fails(cddl: CddlOracle, path: Path) -> None:
    """Control 2: a chunk whose first block is mutated is not a ``chunkFile``."""
    items = [b for b in cbor_items(path.read_bytes()) if not has_chunked_bytes(b)]
    bad = mutate(items[0]) + b"".join(items[1:])
    v = cddl.check("consensus/disk-chunk", as_bstr(bad), "chunkFile")
    assert not v.valid, f"mutated {path.name} was accepted"
    assert v.verdict == "invalid", f"mutated {path.name}: {v.verdict}, not a schema failure"


def test_haskell_peer_sharing_vectors_validate(cddl: CddlOracle) -> None:
    """Control 1 and 2 for the network specs: Haskell-encoded MsgSharePeers.

    The vectors are encoded at image build time by the unmodified
    ``encodeRemoteAddress`` (ouroboros-network
    ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-42).
    """
    vectors = cddl.peer_sharing_vectors()
    assert {v["name"] for v in vectors} >= {"ipv4-loopback", "ipv6-documentation", "empty"}
    for vec in vectors:
        data = bytes.fromhex(vec["cbor_hex"])
        v = cddl.check("network/peer-sharing-v14", data)
        assert v.valid, f"{vec['name']}: {v.message}"
        v = cddl.check("network/peer-sharing-v14", mutate(data))
        assert not v.valid, f"mutated {vec['name']} was accepted"
        assert v.verdict == "invalid", f"mutated {vec['name']}: {v.verdict}, not a schema failure"


EXT_STATES = [p for _, p in goldens(DISK_GOLDEN, {"ExtLedgerState": ("", "")})]


@pytest.mark.parametrize("path", EXT_STATES, ids=lambda p: f"disk/{p.name}")
def test_haskell_state_file_validates(cddl: CddlOracle, path: Path) -> None:
    """Controls 1 and 2 for a snapshot ``state`` file: ``[1, extLedgerState]``.

    This is what ``writeExtLedgerState`` writes around the golden
    (``encodeL = encodeVersion snapshotEncodingVersion1 . encodeLedger``,
    ouroboros-consensus src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:401-414, 463-469;
    ``encodeVersion`` is ``[version, payload]``).
    """
    state_file = b"\x82\x01" + path.read_bytes()
    v = cddl.check("consensus/disk-state-file", state_file, "ledgerStateSnapshot")
    assert v.valid, v.message
    v = cddl.check(
        "consensus/disk-state-file", b"\x82\x02" + path.read_bytes(), "ledgerStateSnapshot"
    )
    assert not v.valid, "a version-2 state file was accepted"
    assert v.verdict == "invalid", f"version-2 state file: {v.verdict}, not a schema failure"


# ---------------------------------------------------------------------------
# The verdict is the tool's schema check, not a tool failure
# ---------------------------------------------------------------------------

#: One accepted input per tool: (spec, rule, bytes).
TOOL_CASES = {
    "cuddle": ("consensus/ntn-txid", "txId", N2N_GOLDEN / "GenTxId_Conway"),
    "cddl": ("network/keep-alive", "msgDone", bytes.fromhex("8102")),
}


def _tool_case(tool: str) -> tuple[str, str, bytes]:
    spec, rule, data = TOOL_CASES[tool]
    return spec, rule, data.read_bytes() if isinstance(data, Path) else data


@pytest.mark.parametrize("tool", TOOL_CASES)
def test_unknown_rule_is_a_tool_error(cddl: CddlOracle, tool: str) -> None:
    """A rule the spec does not define raises; it is never an ``invalid`` verdict.

    Both tools exit non-zero for it (cuddle ``RuleDoesNotExist``, Ruby cddl
    ``Unknown type``), the same status as a schema failure; read as a verdict,
    a mistyped rule would pass control 2 and hide behind a registered xfail.
    """
    spec, rule, data = _tool_case(tool)
    assert cddl.check(spec, data, rule).verdict == "valid"
    with pytest.raises(CddlOracleError, match="vibeNoSuchRule"):
        cddl.check(spec, data, "vibeNoSuchRule")


@pytest.mark.parametrize("tool", TOOL_CASES)
def test_not_one_cbor_item_is_malformed(cddl: CddlOracle, tool: str) -> None:
    """Trailing bytes after a valid item are rejected as ``malformed``, not as a schema failure."""
    spec, rule, data = _tool_case(tool)
    v = cddl.check(spec, data + b"\x00", rule)
    assert not v.valid
    assert v.verdict == "malformed", v.message
