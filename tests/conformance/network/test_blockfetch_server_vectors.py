"""Replay Haskell's block-fetch server, byte for byte (m7.7.7c, NET-10).

Haskell's side: ``immdb-server`` (ouroboros-consensus 88ae3dbc) runs
consensus's ``blockFetchServer'`` (``MiniProtocol/BlockFetch/Server.hs:87-146``)
under ``blockFetchServerPeer`` with ``cBlockFetchCodecSerialised``
(``Network/NodeToNode.hs:482-487``) over ``ImmutableDB.stream``, on the
fixture's 1125 Conway blocks. vibe's side:
:func:`vibe.cardano.network.blockfetch_server.run_block_fetch_server` over
``ChainDB.stream`` of a ChainDB holding the same blocks
(``n2n_servers_replay``). For every script the two send the same bytes after
each client message, and the connection ends the same way:

* one block, many blocks, a range across the chunk boundary, two requests;
* an unknown start or end and a wrong-hash start or end: ``MsgNoBlocks``;
* an Origin bound: ``NoGenesisBlock``, a failure;
* start after end: Haskell's ImmutableDB rejects the bounds
  (``ApiMisuse InvalidIteratorRangeError``); the ChainDB's ``stream`` raises
  ``InvalidIteratorRange`` (``ChainDB/Impl/Iterator.hs``), the same failure
  one layer up, as on a node;
* malformed messages fail at cborg's offset with cborg's message.

Skips while the vectors are absent.
"""

from __future__ import annotations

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
from vibe.cardano.network.blockfetch.server_codec import (  # noqa: E402
    codec_block_fetch_serialised,
)
from vibe.cardano.network.blockfetch_protocol import BlockFetchState  # noqa: E402
from vibe.cardano.network.blockfetch_server import (  # noqa: E402
    NoGenesisBlock,
    run_block_fetch_server,
)
from vibe.cardano.storage.chain_db.api import InvalidIteratorRange  # noqa: E402
from vibe.core.protocols.agency import PeerRole  # noqa: E402
from vibe.core.protocols.limits import DecoderFailure  # noqa: E402

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

BLOCK_FETCH = 3

#: Haskell's exception -> what vibe raises for the same script.
EXCEPTIONS: dict[str, type[BaseException]] = {
    "DecoderFailure": DecoderFailure,
    "NoGenesisBlock": NoGenesisBlock,
    "ApiMisuse": InvalidIteratorRange,
}


def _bf() -> list[dict[str, Any]]:
    if not nsr.TRACES.exists():
        return []
    return nsr.results(BLOCK_FETCH)


def _ids(rs: list[dict[str, Any]]) -> list[str]:
    return [r["script"] for r in rs]


async def _replay(tmp_path: Path, rec: dict[str, Any]) -> nsr.Replay:
    db = nsr.FixtureChainDb(tmp_path / "db", empty=rec["empty_db"])

    async def serve(ch: nsr.ScriptChannel) -> None:
        await run_block_fetch_server(db, ch)  # type: ignore[arg-type]

    return await nsr.replay(serve, [bytes.fromhex(h) for h in rec["sent"]])


@pytest.mark.parametrize("rec", _bf(), ids=_ids(_bf()))
async def test_vibe_sends_what_haskell_sent(tmp_path: Path, rec: dict[str, Any]) -> None:
    got = await _replay(tmp_path, rec)
    want = [[bytes.fromhex(m) for m in step] for step in rec["replies"]]
    # A failing script: Haskell sent nothing for the bad message.
    assert got.sent == want[: len(got.sent)]
    assert len(got.sent) == len(want) or (rec["outcome"] == "failed" and not want[-1])
    assert got.outcome == rec["outcome"], got.error
    if rec["outcome"] == "failed":
        exc = rec["haskell_exception"]
        assert isinstance(got.error, EXCEPTIONS[exc["name"]]), got.error


@pytest.mark.parametrize(
    "rec",
    [r for r in _bf() if (r["haskell_exception"] or {}).get("name") == "DecoderFailure"],
    ids=_ids([r for r in _bf() if (r["haskell_exception"] or {}).get("name") == "DecoderFailure"]),
)
def test_decode_failures_match_cborg(rec: dict[str, Any]) -> None:
    exc = rec["haskell_exception"]
    codec = codec_block_fetch_serialised(PeerRole.Responder)
    d = VersionedDecoder(bytes.fromhex(rec["sent"][-1]), MIN_VERSION)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        codec.read(BlockFetchState.BFIdle, d)
    assert (ei.value.offset, ei.value.message) == (exc["offset"], exc["message"])


def test_block_payloads_are_the_fixture_blocks(tmp_path: Path) -> None:
    """Each ``MsgBlock`` Haskell sent is ``tag24`` of a raw fixture block, in chain order."""
    from vibe.cardano.storage.immutable_db.api import (
        BlockComponent,
        iterator_to_list,
        stream_all,
    )

    db = nsr.FixtureChainDb(tmp_path / "db")
    raws = iterator_to_list(stream_all(db.imm, BlockComponent.GET_RAW_BLOCK))
    rec = {r["script"]: r for r in _bf()}.get("bf-many-blocks")
    if rec is None:
        pytest.skip("no recorded vectors")
    codec = codec_block_fetch_serialised(PeerRole.Initiator)
    blocks = [
        codec.decode_in(BlockFetchState.BFStreaming, bytes.fromhex(m)).block_cbor  # type: ignore[attr-defined]
        for m in rec["replies"][0][1:-1]
    ]
    assert blocks == [bytes(r) for r in raws[100:121]]


def test_scripts_cover_the_spec() -> None:
    rs = {r["script"]: r for r in _bf()}
    if not rs:
        pytest.skip("no recorded vectors")
    for name in (
        "bf-one-block",
        "bf-many-blocks",
        "bf-chunk-boundary",
        "bf-unknown-start",
        "bf-unknown-end",
        "bf-wrong-hash-start",
        "bf-origin-start",
        "bf-start-after-end",
        "bf-malformed-server-key",
        "bf-malformed-hash-31",
        "bf-malformed-extra-element",
    ):
        assert name in rs
    for r in rs.values():
        assert (r["outcome"] == "failed") == r["expect_close"], r["script"]
    assert rs["bf-unknown-start"]["replies"] == [["8103"]]
    assert rs["bf-origin-start"]["haskell_exception"] == {"name": "NoGenesisBlock"}
