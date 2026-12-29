"""cardano-cli's queries on the preview snapshot: vibe's answers equal Haskell 11.2.4's (M7.4.19).

Module M7.4.19 (VNODE-568; findings EPOCH-10 and LTX-MISS-4), the card's first
acceptance item: ``GetCurrentPParams``, ``GetStakeSnapshots``,
``GetStakeDistribution2``, ``GetGovState``, ``GetChainAccountState``
(``GetAccountState``), ``GetUTxOWhole`` and ``GetPoolState`` from a Haskell 11.2.4
node opened on the preview LedgerDB snapshot at slot 131,397,079, through
cardano-cli 11.7.0.0, against vibe's answers on the same snapshot.

``tests/conformance/vectors/ledger/preview-snapshot-cli`` holds the Haskell side:
``infra/ledger-oracle/scripts/preview_snapshot_cli.py`` (through
``preview_snapshot_cli_devnet.sh``, on the devnet host) recorded both byte streams of
every cardano-cli connection, and ``python -m vibe.tools.oracle.preview_snapshot_queries
freeze`` copied them here after comparing them with vibe. The whole UTxO's answer
(hundreds of MB) is kept as SHA-256 and length in the record, and so are the
gov-state and pool-state answers and their cardano-cli stdout, which carry what other
preview operators registered on chain (``preview_snapshot_queries.WITHHELD``).

* Always on: the record covers every frozen file; the streams split into whole SDUs
  and messages; and the harness answers the devnet capture's same commands
  (``vectors/network/n2c_cli.jsonl``, the same cardano-cli and node build) byte for
  byte, so its mapping of each query to vibe's ledger function is checked in CI.
* Gated on ``VIBE_PREVIEW_SNAPSHOT`` (the snapshot directory, ``state``,
  ``tables`` and ``meta``; not in the repository; its SHA-256 is checked against the
  record first): every frozen ``MsgQuery`` answered by vibe and compared byte for
  byte with Haskell's ``MsgResult``, the whole UTxO by SHA-256.

vibe's pure-query hook still fails closed (m7.8.13 owns it), so the harness maps the
Conway queries to the ledger functions ``answerPureBlockQuery`` calls
(``vibe.tools.oracle.preview_snapshot_queries``); everything else goes through vibe's
``answerQuery`` on a V2 LedgerDB forker.
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle import n2c_cli
from vibe.tools.oracle import preview_snapshot_queries as P

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "tests/conformance/vectors/ledger/preview-snapshot-cli"
META_PATH = VECTORS / "preview_cli.meta.json"
META: dict[str, Any] = json.loads(META_PATH.read_text())
ROWS = list(P.iter_rows(VECTORS))


def _frozen(row: dict[str, Any]) -> bool:
    """Whether the record froze this command's server streams (``files_sha256``).

    The record, not the disk, decides: a stream it lists is read and must be there.
    Some are left out by design (the whole UTxO's server stream is 664,822,482 bytes).
    """
    return all(f"streams/{s}.s2c.bin" in META["files_sha256"] for s in row["streams"])


PREVIEW_CONFIG = ROOT / "infra/preview-deploy/haskell-preview/config/config.json"
DEVNET_COMMANDS = (
    "query-tip",
    "query-protocol-parameters",
    "query-stake-snapshot-all",
    "query-stake-distribution",
    "query-gov-state",
    "query-treasury",
    "query-pool-state",
    "query-utxo-whole",
)

pytestmark = pytest.mark.conformance


def test_the_record_covers_every_frozen_file() -> None:
    assert META, f"{META_PATH} is missing"
    files = sorted(
        str(p.relative_to(VECTORS))
        for p in VECTORS.rglob("*")
        if p.is_file() and p.name not in ("preview_cli.meta.json", "README.md")
    )
    assert files == sorted(META["files_sha256"])
    for f, want in META["files_sha256"].items():
        assert P.sha256_file(VECTORS / f) == want, f
    assert META["node_version"].startswith("cardano-node 11.2.4 ")
    assert META["tip_at_start"] == META["tip_at_end"]
    assert META["tip_at_start"]["slot"] == int(META["snapshot"])


def test_every_command_succeeded_on_haskell() -> None:
    assert [r["id"] for r in ROWS] == [c for c, _ in COMMANDS_FROM_SCRIPT()]
    assert all(r["exit_code"] == 0 for r in ROWS), [(r["id"], r["stderr"]) for r in ROWS]


def test_the_withheld_answers_are_kept_as_hashes_only() -> None:
    """Operators' on-chain relays and metadata URLs are not republished (P.WITHHELD)."""
    for row in ROWS:
        if row["id"] not in P.WITHHELD:
            continue
        assert "stdout" not in row and len(row["stdout_sha256"]) == 64, row["id"]
        for s in row["streams"]:
            assert not (VECTORS / "streams" / f"{s}.s2c.bin").exists(), s
            assert (VECTORS / "streams" / f"{s}.c2s.bin").is_file(), s


def COMMANDS_FROM_SCRIPT() -> tuple[tuple[str, tuple[str, ...]], ...]:  # noqa: N802
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "preview_snapshot_cli", ROOT / "infra/ledger-oracle/scripts/preview_snapshot_cli.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.COMMANDS  # type: ignore[no-any-return]


@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_the_frozen_streams_split_into_whole_messages(row: dict[str, Any]) -> None:
    """Every frozen stream is whole SDUs of whole messages, and matches the record's answers."""
    want = META["haskell_answers"][row["id"]]
    streams = VECTORS / "streams"
    if not _frozen(row):
        # Only the client side is frozen: its queries are the record's, in order.
        queries = [
            P.query_label(q)
            for s in row["streams"]
            for q in P.client_queries((streams / f"{s}.c2s.bin").read_bytes(), META["n2c_version"])
        ]
        assert queries == [w["query"] for w in want]
        return
    got = []
    for c2s, s2c in P.command_streams(streams, row):
        assert P.negotiated_version(c2s, s2c) & ~P.N2C_VERSION_BIT == META["n2c_version"]
        got += [(len(r), hashlib.sha256(r).hexdigest()) for r in P.haskell_replies(c2s, s2c)]
    assert got == [(w["haskell_len"], w["haskell_sha256"]) for w in want]


def _devnet_streams(conn: dict[str, Any]) -> tuple[bytes, bytes]:
    """A capture's connection rebuilt as the two mux byte streams (mode bit on the responder's)."""
    c2s, s2c = bytearray(), bytearray()
    for sdu in conn["sdus"]:
        if "payload_hex" not in sdu:
            continue
        b = bytes.fromhex(sdu["payload_hex"])
        mode = 0x8000 if sdu["dir"] == n2c_cli.S2C else 0
        out = s2c if sdu["dir"] == n2c_cli.S2C else c2s
        out += struct.pack(">IHH", 0, sdu["proto"] | mode, len(b)) + b
    return bytes(c2s), bytes(s2c)


@pytest.fixture(scope="module")
def devnet_snapshot() -> P.PreviewSnapshot:
    fixture = n2c_cli.FIXTURE
    name = json.loads((fixture / "chain.json").read_text())["snapshot"]
    return P.PreviewSnapshot.load(fixture / "snapshot" / name, fixture / "env/configuration.yaml")


@pytest.mark.parametrize("command", DEVNET_COMMANDS)
def test_the_harness_answers_the_devnet_capture_like_haskell(
    devnet_snapshot: P.PreviewSnapshot, command: str
) -> None:
    (row,) = [r for r in n2c_cli.load_transcript() if r.id == command]
    outcomes = P.compare_command(devnet_snapshot, [_devnet_streams(c) for c in row.connections])
    assert outcomes
    assert [(o.query, o.error) for o in outcomes if not o.equal] == []


@pytest.fixture(scope="module")
def preview_snapshot() -> P.PreviewSnapshot:
    snap = Path(os.environ["VIBE_PREVIEW_SNAPSHOT"])
    P.check_inputs(META, snap)
    return P.PreviewSnapshot.load(snap, PREVIEW_CONFIG)


@pytest.mark.oracle  # the preview snapshot is outside the repository (m7.0.15)
@pytest.mark.slow
@pytest.mark.skipif(
    not os.environ.get("VIBE_PREVIEW_SNAPSHOT"),
    reason="VIBE_PREVIEW_SNAPSHOT names no preview snapshot directory",
)
@pytest.mark.parametrize("row", ROWS, ids=[r["id"] for r in ROWS])
def test_vibe_answers_the_preview_snapshot_like_haskell(
    preview_snapshot: P.PreviewSnapshot, row: dict[str, Any]
) -> None:
    want = META["haskell_answers"][row["id"]]
    if _frozen(row):
        outcomes = P.compare_command(preview_snapshot, P.command_streams(VECTORS / "streams", row))
        assert [(o.query, o.error) for o in outcomes if not o.equal] == []
        got = [{"query": o.query, "haskell_len": o.haskell_len, "haskell_sha256": o.haskell_sha256}
               for o in outcomes]  # fmt: skip
        assert got == want
        return
    # Only the Haskell answers' SHA-256 is kept (the whole UTxO, WITHHELD): vibe's must hash the same.
    got = []
    for st in row["streams"]:
        c2s = (VECTORS / "streams" / f"{st}.c2s.bin").read_bytes()
        for v in P.vibe_replies(preview_snapshot, c2s, META["n2c_version"]):
            assert v.reply is not None, (v.query, v.error)
            got.append({"query": v.query, "haskell_len": len(v.reply),
                        "haskell_sha256": hashlib.sha256(v.reply).hexdigest()})  # fmt: skip
    assert got == want
