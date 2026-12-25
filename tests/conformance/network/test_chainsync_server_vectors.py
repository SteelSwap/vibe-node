"""Replay Haskell's chain-sync server, byte for byte (m7.7.7b, NET-9, NET-M1, NET-M2, LIVE-6).

Haskell's side: ``immdb-server`` (ouroboros-consensus 88ae3dbc) runs
consensus's ``chainSyncServerForFollower``
(``MiniProtocol/ChainSync/Server.hs:99-166``) under ``chainSyncServerPeer``
with ``cChainSyncCodecSerialised`` (``Network/NodeToNode.hs:468-475``) over
the fixture's 1125 Conway blocks. vibe's side:
:func:`vibe.cardano.network.chainsync_server.run_chain_sync_headers_server`
over a ChainDB holding the same blocks (``n2n_servers_replay``). For every
script the two send the same bytes after each client message, and the
connection ends the same way; a decode failure fails at the same byte with
cborg's message.

Skips while the vectors are absent; the source and fixture pins always run.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import n2n_servers_replay as nsr  # noqa: E402

from vibe.cardano.binary.decoder import VersionedDecoder  # noqa: E402
from vibe.cardano.binary.decoding import (  # noqa: E402
    MIN_VERSION,
    DecoderErrorDeserialiseFailure,
)
from vibe.cardano.network.block import TIP_GENESIS, Point, encode_tip  # noqa: E402
from vibe.cardano.network.chainsync_codec import codec_chain_sync_serialised  # noqa: E402
from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken  # noqa: E402
from vibe.cardano.network.chainsync_server import (  # noqa: E402
    run_chain_sync_headers_server,
)
from vibe.cardano.storage.chain_db.api import get_current_tip  # noqa: E402
from vibe.core.protocols.agency import PeerRole  # noqa: E402
from vibe.core.protocols.limits import DecoderFailure  # noqa: E402

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

CHAIN_SYNC = 2
ORACLE = nsr.ROOT / "tests/conformance/network_oracle"


def _ids(rs: list[dict[str, Any]]) -> list[str]:
    return [r["script"] for r in rs]


def _cs() -> list[dict[str, Any]]:
    if not nsr.TRACES.exists():
        return []
    return nsr.results(CHAIN_SYNC)


# ---------------------------------------------------------------------------
# Pins: the Haskell sources, the configuration, the fixture
# ---------------------------------------------------------------------------


def test_haskell_sources_are_the_vendored_ones() -> None:
    """The image compiled exactly the vendored sources (its build checks the same hashes)."""
    for path, sha in nsr.meta()["haskell_sources"].items():
        assert nsr.sha256(nsr.ROOT / path) == sha, path


def test_dockerfile_checks_the_same_sources() -> None:
    text = (nsr.ROOT / "infra/ledger-oracle/n2n-server-traces/Dockerfile").read_text()
    for sha in nsr.meta()["haskell_sources"].values():
        assert sha in text


def test_fixture_and_config_are_pinned() -> None:
    m = nsr.meta()
    for name, sha in m["fixture"]["files"].items():
        assert nsr.sha256(nsr.FIXTURE / name) == sha, name
    for name, sha in m["config"].items():
        assert nsr.sha256(nsr.CONFIG / name) == sha, name
    if nsr.TRACES.exists():
        assert nsr.sha256(nsr.TRACES) == m["traces_sha256"]


def test_capture_script_parses_as_python_3_11() -> None:
    """The capture runs on the image's python3 (Debian bookworm: 3.11)."""
    src = (ORACLE / "capture_n2n_servers.py").read_text()
    ast.parse(src, feature_version=(3, 11))


async def test_fixture_reads_the_same_chain(tmp_path: Path) -> None:
    """Vibe's ImmutableDB reads the chain Haskell's server walked (slots, hashes, tip)."""
    doc = nsr.load()
    db = nsr.FixtureChainDb(tmp_path / "db")
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        iterator_to_list,
        stream_all,
        tuple_component,
    )

    rows = iterator_to_list(
        stream_all(
            db.imm,
            tuple_component(BlockComponent.GET_SLOT, BlockComponent.GET_HASH),
        )
    )
    assert [[s, h.hex()] for s, h in rows] == [b[:2] for b in doc["chain"]["blocks"]]
    slot, h, bno = doc["chain"]["tip"]
    tip = get_current_tip(db)  # type: ignore[arg-type]
    assert tip.point == Point(slot=slot, hash=bytes.fromhex(h))
    assert tip.block_number == bno


async def test_empty_chain_db_tip_is_tip_genesis(tmp_path: Path) -> None:
    """``getCurrentTip`` of an empty ChainDB is ``TipGenesis`` (``anchorToTip AnchorGenesis``)."""
    db = nsr.FixtureChainDb(tmp_path / "empty", empty=True)
    tip = get_current_tip(db)  # type: ignore[arg-type]
    assert tip == TIP_GENESIS
    assert encode_tip(tip) == bytes.fromhex("828000")


# ---------------------------------------------------------------------------
# The replay
# ---------------------------------------------------------------------------


async def _replay(tmp_path: Path, rec: dict[str, Any]) -> nsr.Replay:
    db = nsr.FixtureChainDb(tmp_path / "db", empty=rec["empty_db"])

    async def serve(ch: nsr.ScriptChannel) -> None:
        await run_chain_sync_headers_server(db, ch)  # type: ignore[arg-type]

    return await nsr.replay(serve, [bytes.fromhex(h) for h in rec["sent"]])


@pytest.mark.parametrize("rec", _cs(), ids=_ids(_cs()))
async def test_vibe_sends_what_haskell_sent(tmp_path: Path, rec: dict[str, Any]) -> None:
    got = await _replay(tmp_path, rec)
    want = [[bytes.fromhex(m) for m in step] for step in rec["replies"]]
    # A failing script: Haskell sent nothing for the bad message.
    assert got.sent == want[: len(got.sent)]
    assert len(got.sent) == len(want) or (rec["outcome"] == "failed" and not want[-1])
    assert got.outcome == rec["outcome"], got.error


@pytest.mark.parametrize(
    "rec",
    [r for r in _cs() if r["outcome"] == "failed"],
    ids=_ids([r for r in _cs() if r["outcome"] == "failed"]),
)
async def test_decode_failures_match_cborg(tmp_path: Path, rec: dict[str, Any]) -> None:
    """The bad message fails at Haskell's byte offset with Haskell's message.

    The runner's head-by-head check raises the ``DecoderFailure`` as the
    first wrong token arrives; the full decode of the same bytes in
    ``StIdle`` gives ``DeserialiseFailure offset message`` as cborg does.
    """
    exc = rec["haskell_exception"]
    assert exc["name"] == "DecoderFailure"
    got = await _replay(tmp_path, rec)
    assert isinstance(got.error, DecoderFailure)
    codec = codec_chain_sync_serialised(PeerRole.Responder)
    d = VersionedDecoder(bytes.fromhex(rec["sent"][-1]), MIN_VERSION)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        codec.read(ChainSyncStateToken.StIdle, d)
    assert (ei.value.offset, ei.value.message) == (exc["offset"], exc["message"])


def test_scripts_cover_the_spec() -> None:
    """Every case the build names was recorded, with the outcome Haskell's source implies."""
    rs = {r["script"]: r for r in _cs()}
    if not rs:
        pytest.skip("no recorded vectors")
    for name in (
        "cs-find-intersect-empty-db",
        "cs-find-intersect-origin",
        "cs-find-intersect-mid",
        "cs-find-intersect-first-match",
        "cs-find-intersect-wrong-hash",
        "cs-find-intersect-unknown",
        "cs-request-next",
        "cs-malformed-server-key",
        "cs-malformed-indefinite-outer",
        "cs-malformed-hash-31",
    ):
        assert name in rs
    for r in rs.values():
        assert (r["outcome"] == "failed") == r["expect_close"], r["script"]
    # FindIntersect [] on an empty DB: MsgIntersectNotFound TipGenesis.
    assert rs["cs-find-intersect-empty-db"]["replies"] == [["8206828000"]]
