"""LocalTxSubmission server and the hard fork N2C ``ApplyTxErr`` codec (m7.8.10a), against Haskell.

Every expectation is Haskell-produced bytes or transcribed from the Haskell
sources at the 11.2.4 pins (ouroboros-network f4bf3dd0, ouroboros-consensus
88ae3dbc), never vibe's own output:

* the vendored N2C goldens ``ApplyTxErr_*``
  (``vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/
  QueryVersion3/CardanoNodeToClientVersion19``), written by
  ``encodeNodeToClient`` of ``exampleApplyTxErrWrongEraByron`` /
  ``exampleApplyTxErrWrongEraShelley`` (``Test/Consensus/Cardano/Examples.hs:439-454``)
  and of each era's example error;
* the ``err_cbor`` of every ledger rejection in
  ``tests/conformance/vectors/ledger/apply_tx.jsonl`` (the 11.2.4 ledger
  oracle) and the ``reason_hex`` / ``answer_hex`` a live 11.2.4 node sent in
  ``tests/conformance/vectors/ledger/n2c_submit.jsonl``;
* the decoder failure texts of ``decodeEitherMismatch``
  (``HardFork/Combinator/Serialisation/Common.hs:562-584``), ``decodeNS``
  (``AcrossEras.hs:140-158``) and ``dispatchDecoder``'s disabled era
  (``SerialiseNodeToClient.hs:287-291``), and the exceptions of
  ``dispatchEncoder`` / ``encodeEitherMismatch`` (``SerialiseNodeToClient.hs:224-256``,
  ``Common.hs:534-560``, ``futureEraException`` / ``disabledEraException``
  ``Common.hs:350-361``);
* the server's state machine: ouroboros-network's ``prop_channel``
  (``protocols/tests-lib/Ouroboros/Network/Protocol/LocalTxSubmission/Test.hs:153-176``,
  the example client and server of ``Examples.hs:26-59``), consensus's
  ``localTxSubmissionServer`` (``MiniProtocol/LocalTxSubmission/Server.hs:21-38``)
  and its test ``Test/Consensus/Cardano/MiniProtocol/LocalTxSubmission/Server.hs:62-158``
  (connect a client and the server over a mempool); every local ``addTx``
  of Haskell's own mempool scripts (``tests/conformance/vectors/mempool/traces.jsonl``,
  8.7a's exporter) sent through the server, which must answer what Haskell's
  ``addTx`` answered.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import Decoder, DecoderError
from vibe.cardano.consensus.byron.network_protocol_version import ByronNodeToClientVersion
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    ByronBlockNotSupported,
    CardanoEra,
    UnsupportedEra,
)
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_node_to_client as hfc
from vibe.cardano.consensus.hardfork.combinator.mempool import (
    HardForkApplyTxErr,
    HardForkApplyTxErrFromEra,
    HardForkApplyTxErrWrongEra,
)
from vibe.cardano.consensus.hardfork.combinator.network_version import (
    EraNodeToClientDisabled,
    HardForkNodeToClientDisabled,
    HardForkNodeToClientEnabled,
)
from vibe.cardano.consensus.ledger.query import MismatchEraInfo, SingleEraInfo
from vibe.cardano.consensus.ledger.supports_mempool import ApplyTxErrException, ByteSize32
from vibe.cardano.consensus.miniprotocol.local_tx_submission import codec as consensus_codec
from vibe.cardano.consensus.miniprotocol.local_tx_submission import server as consensus_server
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.ledger.api.mempool import ApplyTxError
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    ExnMempoolTimeout,
    MempoolCapacityBytesOverride,
    MempoolTimeoutConfig,
    MempoolTxAdded,
    MempoolTxRejected,
    NoMempoolCapacityBytesOverride,
)
from vibe.cardano.mempool.init import MempoolImpl, open_mempool_without_sync_thread
from vibe.cardano.mempool.internal_state import MempoolClock, TraceMempoolAttemptingAdd
from vibe.cardano.network.node_to_client._cbor_codec import new_encoder
from vibe.cardano.network.node_to_client.local_tx_submission import codec as lts_codec
from vibe.cardano.network.node_to_client.local_tx_submission import server as lts_server
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.cardano.network.txsubmission.cardano_codec import WireGenTx, decode_wire_gentx
from vibe.cardano.testing import mock_ledger as m
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader
from vibe.core.resource_registry import ResourceRegistry, with_registry
from vibe.core.stm import TVar, atomically

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
GOLDEN = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)
LEDGER_VECTORS = ROOT / "tests/conformance/vectors/ledger"
MEMPOOL_VECTORS = ROOT / "tests/conformance/vectors/mempool/traces.jsonl"
V19 = CARDANO_NODE_TO_CLIENT_VERSION_19
CONWAY = int(CardanoEra.CONWAY)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x]


def _golden(name: str) -> bytes:
    path = GOLDEN / f"ApplyTxErr_{name}"
    if not path.is_file():
        pytest.skip("ouroboros-consensus submodule not checked out")
    return path.read_bytes()


# ===========================================================================
# Raw era payloads: the HFC envelope checked without the 4.21 ledger codec
# ===========================================================================


def _raw_era_decoder(d: Decoder, era_index: int, version: object) -> bytes:
    """An era ``ApplyTxErr`` decoder that keeps the payload's bytes (test hook)."""
    del era_index, version
    _, raw = d.with_slice(lambda d_: d_.skip_term())  # type: ignore[attr-defined]
    return bytes(raw)


def _raw_era_encoder(era_index: int, version: object, err: object) -> bytes:
    del era_index, version
    assert isinstance(err, bytes)
    return err


def _decode(data: bytes, version: Any = V19, decode_era: Any = _raw_era_decoder):
    return decode_full(
        0,
        "ApplyTxErr",
        lambda d: hfc.decode_hard_fork_apply_tx_err(d, version, decode_era=decode_era),
        data,
    )


def _encode(err: HardForkApplyTxErr, version: Any = V19, encode_era: Any = _raw_era_encoder):
    return hfc.encode_hard_fork_apply_tx_err(err, version, encode_era=encode_era)


def _mismatch(other: int, other_name: str, ledger: int, ledger_name: str) -> MismatchEraInfo:
    return MismatchEraInfo(other, SingleEraInfo(other_name), ledger, SingleEraInfo(ledger_name))


#: ``exampleEraMismatchByron = MismatchEraInfo $ MR (Z eraInfoShelley) (LedgerEraInfo eraInfoByron)``
#: and ``exampleEraMismatchShelley = MismatchEraInfo $ ML eraInfoByron (Z (LedgerEraInfo
#: eraInfoShelley))`` (Examples.hs:439-446): ``MR`` puts the tx side one era later.
WRONG_ERA_EXAMPLES = {
    "WrongEraByron": _mismatch(1, "Shelley", 0, "Byron"),
    "WrongEraShelley": _mismatch(0, "Byron", 1, "Shelley"),
}


@pytest.mark.parametrize("name", sorted(WRONG_ERA_EXAMPLES))
def test_wrong_era_goldens_are_the_examples(name: str) -> None:
    """``ApplyTxErr_WrongEra*`` decode to ``HardForkApplyTxErrWrongEra`` of the example and back."""
    data = _golden(name)
    err = _decode(data, decode_era=hfc.decode_era_apply_tx_err)
    assert isinstance(err, HardForkApplyTxErrWrongEra)
    assert err.mismatch == WRONG_ERA_EXAMPLES[name]
    # encodeEitherMismatch never runs the era encoder for a Left (Common.hs:551-560).
    assert _encode(err, encode_era=hfc.encode_era_apply_tx_err) == data
    assert _encode(HardForkApplyTxErrWrongEra(WRONG_ERA_EXAMPLES[name])) == data


ERA_GOLDENS = {
    "Byron": 0,
    "Shelley": 1,
    "Allegra": 2,
    "Mary": 3,
    "Alonzo": 4,
    "Babbage": 5,
    "Conway": 6,
    "Dijkstra": DIJKSTRA_ERA_INDEX,
}


@pytest.mark.parametrize("name", sorted(ERA_GOLDENS))
def test_era_goldens_carry_the_hfc_envelope(name: str) -> None:
    """``[1, [era, payload]]``: ``Right`` (``[a]``, Common.hs:546-550) of ``encodeNS`` (AcrossEras.hs:128-138)."""
    data = _golden(name)
    era = ERA_GOLDENS[name]
    assert data[:3] == bytes([0x81, 0x82, era])
    if era in (0, DIJKSTRA_ERA_INDEX):
        return  # Byron and Dijkstra stop at the era hook (next test)
    err = _decode(data)
    assert isinstance(err, HardForkApplyTxErrFromEra)
    assert int(err.era) == era
    assert err.error == data[3:]
    assert _encode(err) == data


@pytest.mark.parametrize(
    ("name", "raises"),
    [
        ("Byron", ByronBlockNotSupported),
        ("Shelley", NotImplementedError),
        ("Allegra", NotImplementedError),
        ("Mary", NotImplementedError),
        ("Alonzo", NotImplementedError),
        ("Babbage", NotImplementedError),
        ("Conway", NotImplementedError),
        ("Dijkstra", UnsupportedEra),
    ],
)
def test_era_payload_is_the_ledger_hook(name: str, raises: type[Exception]) -> None:
    """The era's own decoder: ``decodeByronApplyTxError`` (DEFER-LOW), ``fromEraCBOR @era`` (4.21), Dijkstra (upgrade track)."""
    with pytest.raises(raises) as info:
        _decode(_golden(name), decode_era=hfc.decode_era_apply_tx_err)
    if raises is NotImplementedError:
        assert not isinstance(info.value, ByronBlockNotSupported)
        assert "ApplyTxError.from_cbor" in str(info.value)


def test_era_encoder_is_the_ledger_hook() -> None:
    """``toEraCBOR @era`` of the era's ``ApplyTxError`` (Shelley/Node/Serialisation.hs:398-401):
    M7.4.21's ``ApplyTxError.to_cbor``, inside ``[[6, payload]]``.
    """
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayMempoolFailure

    err = ApplyTxError((ConwayMempoolFailure("x"),))
    conway = HardForkApplyTxErrFromEra(CardanoEra.CONWAY, err)
    assert hfc.encode_hard_fork_apply_tx_err(conway, V19) == b"\x81\x82\x06" + err.to_cbor()
    with pytest.raises(ByronBlockNotSupported):
        hfc.encode_hard_fork_apply_tx_err(HardForkApplyTxErrFromEra(CardanoEra.BYRON, b"x"), V19)
    with pytest.raises(TypeError):
        hfc.encode_hard_fork_apply_tx_err(HardForkApplyTxErrFromEra(CardanoEra.CONWAY, b"x"), V19)


def test_oracle_rejections_are_conway_right_values() -> None:
    """Every 11.2.4 ledger rejection: ``Right`` (``[a]``), era 6, the ledger's bytes, re-encoded identically."""
    rows = [r for r in _jsonl(LEDGER_VECTORS / "apply_tx.jsonl") if r.get("err_cbor")]
    assert len(rows) == 275
    for r in rows:
        data = bytes.fromhex(r["err_cbor"])
        err = _decode(data)
        assert isinstance(err, HardForkApplyTxErrFromEra), r["n"]
        assert int(err.era) == CONWAY and err.error == data[3:], r["n"]
        assert _encode(err) == data, r["n"]


def test_live_node_rejections_are_conway_right_values() -> None:
    """The two ``MsgRejectTx`` a live 11.2.4 node sent: ``reason_hex`` decodes and re-encodes identically."""
    rows = [r for r in _jsonl(LEDGER_VECTORS / "n2c_submit.jsonl") if r["node"]["reason_hex"]]
    assert len(rows) == 2
    for r in rows:
        data = bytes.fromhex(r["node"]["reason_hex"])
        err = _decode(data)
        assert isinstance(err, HardForkApplyTxErrFromEra) and int(err.era) == CONWAY
        assert _encode(err) == data


def _fails(data: bytes, text: str, version: Any = V19) -> None:
    with pytest.raises(DecoderError) as info:
        _decode(data, version)
    assert text in info.value.message, info.value.message


def test_decode_either_mismatch_failures() -> None:
    """``decodeEitherMismatch``'s branches (Common.hs:569-582)."""
    shelley = bytes.fromhex("8201675368656c6c6579")  # [1, "Shelley"]
    byron = bytes.fromhex("8200654279726f6e")  # [0, "Byron"]
    _fails(b"\x80", "dispatchDecoderErr: invalid tag 0")
    _fails(b"\x83" + shelley + byron + byron, "dispatchDecoderErr: invalid tag 3")
    # Match.matchNS succeeds on the same era twice: "unexpected match".
    _fails(b"\x82" + shelley + shelley, "dispatchDecoderErr: unexpected match")
    # decodeNS on each side: enforceSize 2 and the era index.
    _fails(b"\x82" + bytes.fromhex("8208654279726f6e") + byron, "decodeNS: invalid index 8")
    _fails(b"\x81\x82\x08\x80", "decodeNS: invalid index 8")
    with pytest.raises(DecoderError, match="decodeNS"):
        _decode(b"\x81\x83\x06\x80\x80")
    # An indefinite outer list: cborg's decodeListLen refuses it.
    with pytest.raises(DecoderError):
        _decode(b"\x9f" + shelley + byron + b"\xff")


def test_mismatch_names_are_kept_as_sent() -> None:
    """``decodeName = SingleEraInfo <$> Serialise.decode`` (Common.hs:583-584): any text."""
    data = bytes.fromhex("82820163466f6f8200634261 72".replace(" ", ""))
    err = _decode(data)
    assert isinstance(err, HardForkApplyTxErrWrongEra)
    assert err.mismatch == _mismatch(1, "Foo", 0, "Bar")
    assert _encode(err) == data


def _with_era(index: int, era_version: object) -> HardForkNodeToClientEnabled:
    eras = list(V19.era_versions)
    eras[index] = era_version
    return HardForkNodeToClientEnabled(V19.hfc_version, tuple(eras))


def test_disabled_era() -> None:
    """``dispatchEncoder``/``dispatchDecoder``'s ``aux`` for ``EraNodeToClientDisabled`` (SerialiseNodeToClient.hs:254-256, 287-291)."""
    no_conway = _with_era(CONWAY, EraNodeToClientDisabled())
    _fails(
        b"\x81\x82\x06\x80",
        'HardForkEncoderDisabledEra (SingleEraInfo {singleEraName = "Conway"})',
        no_conway,
    )
    with pytest.raises(hfc.HardForkEncoderDisabledEra) as info:
        _encode(HardForkApplyTxErrFromEra(CardanoEra.CONWAY, b"\x80"), no_conway)
    assert info.value.era_name == "Conway"
    # A Left never runs the era encoder: written even for disabled eras.
    no_shelley = _with_era(1, EraNodeToClientDisabled())
    golden = _golden("WrongEraByron")
    assert _encode(
        HardForkApplyTxErrWrongEra(WRONG_ERA_EXAMPLES["WrongEraByron"]), no_shelley
    ) == (golden)
    assert _decode(golden, no_shelley).mismatch == WRONG_ERA_EXAMPLES["WrongEraByron"]
    # The era's own version is what the era decoder receives.
    seen: list[object] = []

    def spy(d: Decoder, era_index: int, version: object) -> bytes:
        seen.append((era_index, version))
        return _raw_era_decoder(d, era_index, version)

    _decode(b"\x81\x82\x06\x80", V19, spy)
    assert seen == [(CONWAY, ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15)]


HFC_DISABLED = HardForkNodeToClientDisabled(ByronNodeToClientVersion.ByronNodeToClientVersion1)


def test_hfc_disabled() -> None:
    """``HardForkNodeToClientDisabled``: no envelope, the first era only (Common.hs:540-545; SerialiseNodeToClient.hs:239-243, 274-275)."""
    # Decode: Right <$> (Z <$> decodeNodeToClient c0 v0), Byron's decoder.
    with pytest.raises(ByronBlockNotSupported):
        _decode(b"\x80", HFC_DISABLED, hfc.decode_era_apply_tx_err)
    seen: list[object] = []

    def spy(d: Decoder, era_index: int, version: object) -> bytes:
        seen.append((era_index, version))
        return _raw_era_decoder(d, era_index, version)

    err = _decode(b"\x80", HFC_DISABLED, spy)
    assert (
        isinstance(err, HardForkApplyTxErrFromEra) and int(err.era) == 0 and err.error == b"\x80"
    )
    assert seen == [(0, ByronNodeToClientVersion.ByronNodeToClientVersion1)]
    # Encode: Right (Z x0) is era 0's encoding, unwrapped.
    assert _encode(HardForkApplyTxErrFromEra(CardanoEra.BYRON, b"\x80"), HFC_DISABLED) == b"\x80"
    with pytest.raises(ByronBlockNotSupported):
        hfc.encode_hard_fork_apply_tx_err(
            HardForkApplyTxErrFromEra(CardanoEra.BYRON, b"\x80"), HFC_DISABLED
        )
    # Right (S later): futureEraException (notFirstEra later).
    with pytest.raises(hfc.HardForkEncoderFutureEra) as fut:
        _encode(HardForkApplyTxErrFromEra(CardanoEra.CONWAY, b"\x80"), HFC_DISABLED)
    assert fut.value.era_name == "Conway"
    # Left: futureEraException (mismatchFutureEra err), the later of the two eras
    # (AcrossEras.hs:480-487; Match.mismatchNotFirst).
    for mismatch, later in [
        (WRONG_ERA_EXAMPLES["WrongEraByron"], "Shelley"),
        (WRONG_ERA_EXAMPLES["WrongEraShelley"], "Shelley"),
        (_mismatch(6, "Conway", 5, "Babbage"), "Conway"),
        (_mismatch(2, "Allegra", 3, "Mary"), "Mary"),
    ]:
        with pytest.raises(hfc.HardForkEncoderFutureEra) as fut:
            _encode(HardForkApplyTxErrWrongEra(mismatch), HFC_DISABLED)
        assert fut.value.era_name == later


def test_dispatch_decoder_err_is_generic() -> None:
    """``dispatchDecoderErr``/``dispatchEncoderErr`` (SerialiseNodeToClient.hs:293-322): ``Either`` of an ``NS``."""
    data = _golden("WrongEraShelley")
    got = decode_full(0, "x", lambda d: hfc.dispatch_decoder_err(d, V19, _raw_era_decoder), data)
    assert got == WRONG_ERA_EXAMPLES["WrongEraShelley"]
    assert hfc.dispatch_encoder_err(V19, got, _raw_era_encoder) == data
    right = decode_full(
        0, "x", lambda d: hfc.dispatch_decoder_err(d, V19, _raw_era_decoder), b"\x81\x82\x03\x80"
    )
    assert right == (3, b"\x80")
    assert hfc.dispatch_encoder_err(V19, right, _raw_era_encoder) == b"\x81\x82\x03\x80"
    with pytest.raises(ValueError, match="encodeNS"):
        hfc.dispatch_encoder(V19, 8, b"\x80", _raw_era_encoder)


# ===========================================================================
# The Cardano codec: the 12 MsgSubmitTx frames a live 11.2.4 node received
# ===========================================================================

SUBMIT_ROWS = _jsonl(LEDGER_VECTORS / "n2c_submit.jsonl")


def test_frozen_frames_decode_up_to_the_gentx_hook() -> None:
    """``codecLocalTxSubmission enc dec enc dec`` (NodeToClient.hs:209-213): ``[0, [6, #6.24(tx)]]``.

    With the envelope decoder of :mod:`vibe.cardano.network.txsubmission.cardano_codec`
    (``decodeNS`` and ``unwrapCBORinCBOR``, the same encoding for N2C,
    Shelley/Node/Serialisation.hs:385-389) every frame gives era 6 and the row's
    tx bytes. With the production decoder (m7.1.13a's ``decode_gentx``) the
    frames split as the node split them: a GenTx the node closed on (63-byte
    signature) is a codec error at the oracle's offset, the others decode with
    the node's TxId. (The legacy codec's strict xfail in
    ``tests/conformance/test_ledger_n2c_submit_vectors.py`` is M7.8.10's.)
    """
    codec = consensus_codec.default_codec_local_tx_submission(V19, decode_gentx=decode_wire_gentx)
    assert len(SUBMIT_ROWS) == 12
    for r in SUBMIT_ROWS:
        msg, rest = codec.decode(lts.StIdle, bytes.fromhex(r["sent_hex"]))
        assert rest == b""
        assert isinstance(msg, lts.MsgSubmitTx), r["label"]
        assert isinstance(msg.tx, WireGenTx)
        assert msg.tx.era_index == CONWAY and msg.tx.tx_bytes == bytes.fromhex(r["cbor"])
    production = consensus_codec.default_codec_local_tx_submission(V19)
    for r in SUBMIT_ROWS:
        frame = bytes.fromhex(r["sent_hex"])
        if r["node"]["outcome"] == "connection_closed":
            offset = int(r["oracle"]["gentx_error"].split()[1])
            with pytest.raises(CodecError, match=f"^DeserialiseFailure {offset + 2} "):
                production.decode(lts.StIdle, frame)
        else:
            msg, _ = production.decode(lts.StIdle, frame)
            assert isinstance(msg, lts.MsgSubmitTx) and msg.tx.tx_id.hex() == r["txid"], r["label"]


def test_codec_reject_frames_are_the_live_answers() -> None:
    """``MsgRejectTx`` of the decoded reason is the node's ``answer_hex``; ``MsgAcceptTx`` is ``8101``."""
    codec = lts_codec.codec_local_tx_submission(
        _no_tx,
        _no_tx_decoder,
        lambda err: _encode(err),
        lambda d: hfc.decode_hard_fork_apply_tx_err(d, V19, decode_era=_raw_era_decoder),
    )
    rejected = [r for r in SUBMIT_ROWS if r["node"]["outcome"] == "MsgRejectTx"]
    assert len(rejected) == 2
    for r in rejected:
        frame = bytes.fromhex(r["node"]["answer_hex"])
        msg, rest = codec.decode(lts.StBusy, frame)
        assert rest == b"" and isinstance(msg, lts.MsgRejectTx)
        assert codec.encode(msg) == frame
    assert codec.encode(lts.MsgAcceptTx()).hex() == "8101"


def _no_tx(_tx: object) -> bytes:
    raise AssertionError("the server never encodes a tx")


def _no_tx_decoder(_d: Decoder) -> object:
    raise AssertionError("no tx is decoded here")


# ===========================================================================
# The server peer over a channel (ouroboros-network)
# ===========================================================================


class _Pipe:
    """One direction of an in-memory channel: ``send`` / ``recv`` (``None`` at end)."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(data)
        await self.queue.put(data)

    def close(self) -> None:
        self.queue.put_nowait(None)


class _End:
    """A channel end: sends on ``out``, receives from ``inn``."""

    def __init__(self, out: _Pipe, inn: _Pipe) -> None:
        self.out, self.inn = out, inn

    async def send(self, data: bytes) -> None:
        await self.out.send(data)

    async def recv(self) -> bytes | None:
        return await self.inn.queue.get()


def _channels() -> tuple[_End, _End, _Pipe]:
    """``createConnectedChannels``: (client end, server end, the server-to-client pipe)."""
    c2s, s2c = _Pipe(), _Pipe()
    return _End(c2s, s2c), _End(s2c, c2s), s2c


async def _client(codec: Any, channel: _End, txs: list[Any]) -> list[tuple[Any, Any]]:
    """``localTxSubmissionClientPeer (localTxSubmissionClient txs)`` (Examples.hs:26-38; Client.hs)."""
    reader = ChannelReader(channel)
    acc: list[tuple[Any, Any]] = []
    for tx in txs:
        await channel.send(codec.encode(lts.MsgSubmitTx(tx)))
        msg, _ = codec.decode(lts.StBusy, await reader.read(lts.StBusy))
        acc.append(
            (
                tx,
                lts.SubmitSuccess()
                if isinstance(msg, lts.MsgAcceptTx)
                else lts.SubmitFail(msg.reject),
            )
        )
    await channel.send(codec.encode(lts.MsgDone()))
    return acc


def _example_server(p: Callable[[Any], Any], acc: tuple[Any, ...] = ()) -> Any:
    """``localTxSubmissionServer p`` (Examples.hs:45-59): ``recvMsgDone`` is the accumulated list."""

    async def recv(tx: Any) -> tuple[Any, Any]:
        r = p(tx)
        return r, _example_server(p, (*acc, (tx, r)))

    return lts_server.LocalTxSubmissionServer(recv_msg_submit_tx=recv, recv_msg_done=list(acc))


def _serialise_int(n: int) -> bytes:
    e = new_encoder()
    e.encode_int(n)
    return e.result()


def _raw_term(d: Decoder) -> bytes:
    _, raw = d.with_slice(lambda d_: d_.skip_term())  # type: ignore[attr-defined]
    return bytes(raw)


#: Test.hs:244-250: ``codecLocalTxSubmission Serialise.encode Serialise.decode ...``
#: with ``newtype Tx = Tx Any`` and ``newtype Reject = Reject Int`` (Test.hs:92-98).
TEST_CODEC = lts_codec.codec_local_tx_submission(
    lambda tx: tx, _raw_term, _serialise_int, lambda d: d.decode_int()
)


async def _ready(server: Any) -> Any:
    """``pure server``: the peer's ``m (LocalTxSubmissionServer ...)``."""
    return server


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.mark.parametrize("seed", range(25))
def test_prop_channel(seed: int) -> None:
    """``prop_channel``: client and server results are both ``[(tx, p tx) | tx <- txs]`` (Test.hs:153-176)."""
    rnd = random.Random(seed)
    txs = [bytes([0x18, rnd.randrange(24, 256)]) for _ in range(rnd.randrange(0, 12))]
    cut = rnd.randrange(24, 256)

    def p(tx: bytes) -> Any:
        return lts.SubmitSuccess() if tx[1] < cut else lts.SubmitFail(-tx[1])

    async def main() -> tuple[Any, Any, Any]:
        client_end, server_end, _ = _channels()
        server_task = asyncio.ensure_future(
            lts_server.local_tx_submission_server_peer(
                TEST_CODEC, server_end, _ready(_example_server(p))
            )
        )
        client = await _client(TEST_CODEC, client_end, txs)
        return client, *(await server_task)

    client, server, trailing = _run(main())
    expected = [(tx, p(tx)) for tx in txs]
    assert client == expected
    assert server == expected
    assert trailing is None


def test_done_returns_recv_msg_done_and_the_trailing_bytes() -> None:
    """``MsgDone -> Done recvMsgDone`` (Server.hs:66-70); ``runPeer`` returns the unconsumed input."""

    async def main() -> Any:
        client_end, server_end, _ = _channels()
        await client_end.send(TEST_CODEC.encode(lts.MsgDone()) + b"\x01\x02")
        return await lts_server.local_tx_submission_server_peer(
            TEST_CODEC, server_end, _ready(_example_server(lambda _tx: lts.SubmitSuccess()))
        )

    assert _run(main()) == ([], b"\x01\x02")


def test_reply_frames_follow_the_submit_result() -> None:
    """``SubmitSuccess -> Yield MsgAcceptTx``, ``SubmitFail r -> Yield (MsgRejectTx r)`` (Server.hs:56-66)."""

    async def main() -> list[bytes]:
        client_end, server_end, s2c = _channels()
        task = asyncio.ensure_future(
            lts_server.local_tx_submission_server_peer(
                TEST_CODEC,
                server_end,
                _ready(
                    _example_server(
                        lambda tx: lts.SubmitSuccess() if tx == b"\x01" else lts.SubmitFail(7)
                    )
                ),
            )
        )
        await _client(TEST_CODEC, client_end, [b"\x01", b"\x02"])
        await task
        return s2c.sent

    assert [f.hex() for f in _run(main())] == ["8101", "820207"]


@pytest.mark.parametrize(
    ("frame", "what"),
    [
        (bytes.fromhex("8101"), "MsgAcceptTx is the server's message"),
        (bytes.fromhex("820201"), "MsgRejectTx is the server's message"),
        (bytes.fromhex("8104"), "no such key"),
        (bytes.fromhex("830001ff"), "MsgSubmitTx of length 3"),
        (bytes.fromhex("ff"), "not well-formed CBOR"),
    ],
)
def test_a_decoder_failure_ends_the_run_with_no_reply(frame: bytes, what: str) -> None:
    """``recvMessage``'s ``Left failure -> throwIO (DecoderFailure tok failure)`` (Driver/Simple.hs:158-170)."""

    async def main() -> list[bytes]:
        client_end, server_end, s2c = _channels()
        await client_end.send(frame)
        with pytest.raises(DecoderFailure):
            await lts_server.local_tx_submission_server_peer(
                TEST_CODEC, server_end, _ready(_example_server(lambda _tx: lts.SubmitSuccess()))
            )
        return s2c.sent

    assert _run(main()) == [], what


def test_end_of_input_is_a_decoder_failure() -> None:
    """``runDecoderWithChannel`` feeds ``Nothing`` to the decoder, which fails (Driver/Simple.hs)."""

    async def main() -> None:
        client_end, server_end, _ = _channels()
        await client_end.send(b"\x82\x00")
        client_end.out.close()
        await lts_server.local_tx_submission_server_peer(
            TEST_CODEC, server_end, _ready(_example_server(lambda _tx: lts.SubmitSuccess()))
        )

    with pytest.raises(DecoderFailure, match="end of input"):
        _run(main())


def test_a_tx_decoder_exception_propagates() -> None:
    """A ``GenTx`` the production decoder refuses (a 63-byte signature) ends the run with a
    codec failure: no ``MsgRejectTx``, no mempool call (the live node closed the connection).
    """
    calls: list[object] = []

    async def main() -> list[bytes]:
        client_end, server_end, s2c = _channels()
        await client_end.send(bytes.fromhex(SUBMIT_ROWS[0]["sent_hex"]))
        with pytest.raises(DecoderFailure):
            await lts_server.local_tx_submission_server_peer(
                consensus_codec.default_codec_local_tx_submission(V19),
                server_end,
                _ready(_example_server(lambda tx: calls.append(tx) or lts.SubmitSuccess())),
            )
        return s2c.sent

    assert _run(main()) == []
    assert calls == []


def test_a_ledger_decode_failure_is_a_codec_failure() -> None:
    """A ``GenTx`` the decoder rejects is ``DecoderFailure``, never ``MsgRejectTx`` (the live node's ``Net.Mux.Local.ExceptionExit``)."""

    def short_signature(d: Decoder) -> object:
        d.fail("PinnedSizedBytes 64: wrong length, expected 64 bytes but got 63")

    codec = consensus_codec.default_codec_local_tx_submission(V19, decode_gentx=short_signature)

    async def main() -> list[bytes]:
        client_end, server_end, s2c = _channels()
        await client_end.send(bytes.fromhex(SUBMIT_ROWS[0]["sent_hex"]))
        with pytest.raises(DecoderFailure, match="expected 64 bytes but got 63"):
            await lts_server.local_tx_submission_server_peer(
                codec, server_end, _ready(_example_server(lambda _tx: lts.SubmitSuccess()))
            )
        return s2c.sent

    assert SUBMIT_ROWS[0]["node"]["outcome"] == "connection_closed"
    assert _run(main()) == []


# ===========================================================================
# The consensus server: localTxSubmissionServer over a mempool
# ===========================================================================


class _ScriptedMempool:
    """A ``Mempool`` whose ``addTx`` answers from a table (only ``add_tx`` is used by the server)."""

    def __init__(self, answer: Callable[[Any], Any]) -> None:
        self.answer = answer
        self.calls: list[tuple[AddTxOnBehalfOf, Any]] = []

    def add_tx(self, on_behalf_of: AddTxOnBehalfOf, tx: Any) -> Any:
        self.calls.append((on_behalf_of, tx))
        return self.answer(tx)


def test_live_node_answers_through_the_consensus_server() -> None:
    """The decodable frames: added gives ``8101``, rejected ``82 02 <reason>``, the live node's exact bytes."""
    by_tx: dict[bytes, Any] = {}
    rows = [r for r in SUBMIT_ROWS if r["node"]["outcome"] != "connection_closed"]
    assert sorted(r["node"]["outcome"] for r in rows) == ["MsgAcceptTx", "MsgRejectTx"] + [
        "MsgRejectTx"
    ]
    codec = lts_codec.codec_local_tx_submission(
        _no_tx,
        decode_wire_gentx,
        lambda err: _encode(err),
        lambda d: hfc.decode_hard_fork_apply_tx_err(d, V19, decode_era=_raw_era_decoder),
    )
    events: list[Any] = []

    def answer(tx: WireGenTx) -> Any:
        reason = by_tx[tx.tx_bytes]
        if reason is None:
            return MempoolTxAdded(tx, {})
        return MempoolTxRejected(tx, _decode(bytes.fromhex(reason)))

    async def main(reg: ResourceRegistry) -> list[bytes]:
        frames: list[bytes] = []
        for r in rows:
            by_tx[bytes.fromhex(r["cbor"])] = r["node"]["reason_hex"]
            mempool = _ScriptedMempool(answer)
            client_end, server_end, s2c = _channels()
            srv = consensus_server.local_tx_submission_server(events.append, mempool, reg)
            task = asyncio.ensure_future(
                lts_server.local_tx_submission_server_peer(codec, server_end, _ready(srv))
            )
            await client_end.send(bytes.fromhex(r["sent_hex"]))
            reply = await ChannelReader(client_end).read(lts.StBusy)
            await client_end.send(codec.encode(lts.MsgDone()))
            assert await task == (None, None)
            assert s2c.sent == [reply]
            assert [c[0] for c in mempool.calls] == [AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT]
            frames.append(reply)
        return frames

    with with_registry() as reg:
        frames = _run(main(reg))
    assert [f.hex() for f in frames] == [r["node"]["answer_hex"] for r in rows]
    # TraceReceivedTx before addLocalTxs (Server.hs:31-32), one per submission.
    assert [type(e) for e in events] == [consensus_server.TraceReceivedTx] * 3
    assert [e.tx.tx_bytes for e in events] == [bytes.fromhex(r["cbor"]) for r in rows]


# --- Haskell's own mempool scripts, local adds through the server -----------


def _ms(x: int) -> Fraction:
    return Fraction(x, 1000)


def _tx(j: dict[str, Any]) -> m.SimpleGenTx:
    """A script tx (the exporter's JSON form, as tests/conformance/test_mempool_traces.py reads it)."""
    expiry = m.DO_NOT_EXPIRE if j["expiry"] is None else m.ExpireAtOnsetOf(j["expiry"])
    ins = frozenset((bytes.fromhex(h), ix) for h, ix in j["ins"])
    return m.mk_simple_gen_tx(m.MockTx(expiry, ins, tuple((a, n) for a, n in j["outs"])))


def _err(e: Any) -> dict[str, Any]:
    """A mock ``ApplyTxErr`` in the exporter's JSON form (Main.hs ``errJ``)."""
    if isinstance(e, m.MockExpired):
        return {"MockExpired": [e.expired_at, e.now]}
    if isinstance(e, m.MockUtxoError):
        if isinstance(e.err, m.MissingInput):
            return {"MissingInput": [e.err.tx_in[0].hex(), e.err.tx_in[1]]}
        return {"InputOutputMismatch": [e.err.input_amount, e.err.output_amount]}
    if isinstance(e, m.MockTxSizeTooBig):
        return {"MockTxSizeTooBig": [e.actual, e.limit]}
    if isinstance(e, m.MockMempoolError):
        return {"MockMempoolError": e.text}
    raise AssertionError(f"unexpected error {e!r}")


class _MockCodec:
    """The LocalTxSubmission codec for the mock block, as the test's client and server share it.

    The tx goes as its index in the session's table; the rejection as the
    ``errJ`` JSON text, so the client reads back exactly the error the
    mempool returned. The codec is parametric (Codec.hs:241-292); only the
    payloads are the test's.
    """

    def __init__(self) -> None:
        self.txs: list[m.SimpleGenTx] = []
        self.codec = lts_codec.codec_local_tx_submission(
            self._enc_tx, self._dec_tx, self._enc_err, lambda d: json.loads(d.decode_string())
        )

    def _enc_tx(self, tx: m.SimpleGenTx) -> bytes:
        self.txs.append(tx)
        return _serialise_int(len(self.txs) - 1)

    def _dec_tx(self, d: Decoder) -> m.SimpleGenTx:
        return self.txs[d.decode_int()]

    @staticmethod
    def _enc_err(err: Any) -> bytes:
        e = new_encoder()
        e.encode_string(json.dumps(_err(err), sort_keys=True))
        return e.result()


class _ServerReplay:
    """One script: a mempool as Main.hs ``execScript`` builds it, local adds through the server."""

    def __init__(self, script: dict[str, Any], reg: ResourceRegistry) -> None:
        self.cfg = m.MockConfig(script["max_tx_size"])
        self.ledger_var = TVar(m.test_init_ledger())
        self.events: list[Any] = []
        clock = m.SimClock()
        override = (
            NoMempoolCapacityBytesOverride()
            if script["capacity_override"] is None
            else MempoolCapacityBytesOverride(ByteSize32(script["capacity_override"]))
        )
        to = script["timeouts_ms"]
        timeouts = None if to is None else MempoolTimeoutConfig(_ms(to[0]), _ms(to[1]), _ms(to[2]))
        self.mempool: MempoolImpl = open_mempool_without_sync_thread(
            m.SimpleBlockMempool(),
            m.mock_ledger_interface(self.ledger_var),
            self.cfg,
            override,
            timeouts,  # type: ignore[arg-type]
            self.events.append,
            MempoolClock(clock.get_monotonic_time, clock.thread_delay),
        )
        self.reg = reg
        self.mc = _MockCodec()
        self.received: list[Any] = []
        self.local_adds = 0
        self.blocked = 0
        self._connect()

    def _connect(self) -> None:
        """A new client connection: ``runPeer`` of the server on a fresh channel (NodeToClient.hs:455-465)."""
        client_end, server_end, _ = _channels()
        self.client_end = client_end
        self.reader = ChannelReader(client_end)
        self.task = asyncio.ensure_future(
            lts_server.local_tx_submission_server_peer(
                self.mc.codec,
                server_end,
                _ready(
                    consensus_server.local_tx_submission_server(
                        self.received.append, self.mempool, self.reg
                    )
                ),
            )
        )

    async def submit(self, tx: m.SimpleGenTx) -> Any:
        await self.client_end.send(self.mc.codec.encode(lts.MsgSubmitTx(tx)))
        msg, _ = self.mc.codec.decode(lts.StBusy, await self.reader.read(lts.StBusy))
        return msg

    async def step(self, step: dict[str, Any], expected: dict[str, Any], where: str) -> None:
        op, mp = step["op"], self.mempool
        tx = _tx(step["tx"]) if "tx" in step else None
        if op == "add" and step["who"] == "local":
            self.local_adds += 1
            result = expected["result"]
            if result == "blocked":
                await self._blocked(tx)
                return
            msg = await self.submit(tx)
            if "added" in result:
                assert isinstance(msg, lts.MsgAcceptTx), where
            else:
                assert isinstance(msg, lts.MsgRejectTx), where
                assert msg.reject == result["err"], where
            return
        if op == "add":
            if expected["result"] == "blocked":
                return  # a blocked remote add: not this server's (8.7a and 8.7b replay it)
            try:
                mp.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER, tx)
            except ExnMempoolTimeout:
                pass
        elif op == "try_add":
            who = (
                AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT
                if step["who"] == "local"
                else AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER
            )
            try:
                mp.test_try_add_tx(_ms(step["dt_ms"]), who, tx)
            except ExnMempoolTimeout:
                pass
        elif op == "remove":
            mp.remove_txs_even_if_valid([bytes.fromhex(h) for h in step["txids"]])
        elif op == "apply_to_ledger":
            try:
                st2 = m.apply_tx_to_ledger(self.cfg, self.ledger_var.value, tx)
            except ApplyTxErrException:
                return
            atomically(lambda t: t.write(self.ledger_var, st2))
        elif op == "bump_tip":
            st = self.ledger_var.value
            atomically(lambda t: t.write(self.ledger_var, m.bump_tip(st)))
        elif op == "sync":
            mp.test_sync_with_ledger()
        elif op in ("snapshot", "snapshot_for", "capacity"):
            pass  # no state change
        else:
            raise AssertionError(op)

    async def _blocked(self, tx: m.SimpleGenTx) -> None:
        """Haskell left this local add blocked: no reply while the loop runs; then the connection ends."""
        n0 = len(self.events)
        await self.client_end.send(self.mc.codec.encode(lts.MsgSubmitTx(tx)))
        await _await(
            lambda: sum(isinstance(e, TraceMempoolAttemptingAdd) for e in self.events[n0:]) >= 2
        )
        await asyncio.sleep(0.2)
        assert not self.task.done()
        assert self.client_end.inn.queue.empty()
        self.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await self.task
        env = self.mempool.mp_env
        assert env.mp_env_add_txs_remote_fifo._state.value == (False, ())  # noqa: SLF001
        assert env.mp_env_add_txs_all_fifo._state.value == (False, ())  # noqa: SLF001
        self.blocked += 1
        self._connect()  # the script goes on, as Haskell's exporter's does, on a new connection

    async def finish(self) -> None:
        if not self.task.done():
            await self.client_end.send(self.mc.codec.encode(lts.MsgDone()))
            assert await self.task == (None, None)


async def _await(pred: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.005)


MEMPOOL_LINES = _jsonl(MEMPOOL_VECTORS)


@pytest.mark.parametrize("line", MEMPOOL_LINES, ids=[x["script"]["name"] for x in MEMPOOL_LINES])
def test_local_adds_through_the_server_match_haskell(line: dict[str, Any]) -> None:
    """Every local ``addTx`` Haskell answered: ``MempoolTxAdded`` is ``MsgAcceptTx``, ``MempoolTxRejected`` the error."""
    script, answer = line["script"], line["answer"]

    async def main(reg: ResourceRegistry) -> _ServerReplay:
        r = _ServerReplay(script, reg)
        for i, (step, expected) in enumerate(zip(script["steps"], answer["steps"], strict=True)):
            await r.step(step, expected, f"{script['name']} step {i} {step['op']}")
        await r.finish()
        return r

    with with_registry() as reg:
        r = _run(main(reg))
    # TraceReceivedTx for every submission, the blocked ones included (Server.hs:31).
    assert len(r.received) == r.local_adds
    assert r.blocked == sum(
        s["op"] == "add" and s["who"] == "local" and a["result"] == "blocked"
        for s, a in zip(script["steps"], answer["steps"], strict=True)
    )


def test_the_scripts_reach_every_answer() -> None:
    """Haskell's local adds: 94 added, 216 rejected, 2 blocked (the server's three branches)."""
    seen = {"added": 0, "rejected": 0, "blocked": 0}
    for line in MEMPOOL_LINES:
        for s, a in zip(line["script"]["steps"], line["answer"]["steps"], strict=True):
            if s["op"] == "add" and s["who"] == "local":
                res = a["result"]
                seen[
                    "blocked" if res == "blocked" else "added" if "added" in res else "rejected"
                ] += 1
    assert seen == {"added": 94, "rejected": 216, "blocked": 2}


# --- A full mempool holds the reply; the event loop keeps running ------------


def _genesis_in(ix: int) -> tuple[bytes, int]:
    return (m.mock_tx_id(m.genesis_tx(m.mk_addr_dist(5))), ix)


def _mk(ins: list[tuple[bytes, int]], outs: list[tuple[str, int]]) -> m.SimpleGenTx:
    return m.mk_simple_gen_tx(m.MockTx(m.DO_NOT_EXPIRE, frozenset(ins), tuple(outs)))


def test_a_full_mempool_holds_the_reply_until_a_sync_frees_room() -> None:
    """``addLocalTxs`` blocks on a full mempool (Update.hs:81-110, 196-205): no reply, the loop runs, a sync frees room.

    The default capacity is two blocks of 512 bytes (Capacity.hs:56-90): 21
    of these 48-byte txs. The 22nd submission waits; another
    coroutine keeps ticking; once the first tx is applied to the ledger and
    the mempool syncs (``implSyncWithLedger`` drops it), the waiting add
    goes in and the server answers ``MsgAcceptTx``.
    """
    n = 22
    fan_out = _mk([_genesis_in(0)], [("a", 45)] * n + [("c", 10)])  # genesis output 0 holds 1000
    cfg = m.MockConfig()
    ledger = TVar(m.apply_tx_to_ledger(cfg, m.test_init_ledger(), fan_out))
    spends = [_mk([(fan_out.simple_gen_tx_id, i)], [("b", 45)]) for i in range(n)]
    size = m.gen_tx_size(spends[0])
    assert {m.gen_tx_size(t) for t in spends} == {size}
    events: list[Any] = []
    clock = m.SimClock()
    mempool = open_mempool_without_sync_thread(
        m.SimpleBlockMempool(),
        m.mock_ledger_interface(ledger),
        cfg,
        NoMempoolCapacityBytesOverride(),
        None,
        events.append,
        MempoolClock(clock.get_monotonic_time, clock.thread_delay),
    )
    mc = _MockCodec()

    async def main(reg: ResourceRegistry) -> int:
        client_end, server_end, _ = _channels()
        reader = ChannelReader(client_end)
        task = asyncio.ensure_future(
            lts_server.local_tx_submission_server_peer(
                mc.codec,
                server_end,
                _ready(consensus_server.local_tx_submission_server(lambda _e: None, mempool, reg)),
            )
        )
        assert 21 * size <= 1024 < 22 * size
        for tx in spends[:-1]:
            await client_end.send(mc.codec.encode(lts.MsgSubmitTx(tx)))
            msg, _ = mc.codec.decode(lts.StBusy, await reader.read(lts.StBusy))
            assert isinstance(msg, lts.MsgAcceptTx)
        n0 = len(events)
        await client_end.send(mc.codec.encode(lts.MsgSubmitTx(spends[-1])))
        await _await(
            lambda: sum(isinstance(e, TraceMempoolAttemptingAdd) for e in events[n0:]) >= 1
        )
        ticks = 0
        for _ in range(20):
            await asyncio.sleep(0.01)
            ticks += 1
        assert client_end.inn.queue.empty() and not task.done()
        st = m.apply_tx_to_ledger(cfg, ledger.value, spends[0])
        atomically(lambda t: t.write(ledger, st))
        await asyncio.to_thread(mempool.test_sync_with_ledger)
        msg, _ = mc.codec.decode(lts.StBusy, await reader.read(lts.StBusy))
        assert isinstance(msg, lts.MsgAcceptTx)
        await client_end.send(mc.codec.encode(lts.MsgDone()))
        assert await task == (None, None)
        return ticks

    with with_registry() as reg:
        assert _run(main(reg)) == 20
    snap = atomically(mempool.get_snapshot)
    ids = [v.forget_validated_simple_gen_tx.simple_gen_tx_id for v, _, _ in snap.snapshot_txs]
    assert ids == [t.simple_gen_tx_id for t in spends[1:]]
