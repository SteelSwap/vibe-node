"""CDDL lane, N2C handshake: vibe's ``codecHandshake`` port against handshake-node-to-client.cddl.

Haskell counterpart: the ``NodeToClient.Handshake`` cases of cardano-diffusion's
``protocols-cddl`` suite (ouroboros-network 2.1.1.0,
cardano-diffusion/protocols/cddl/Main.hs:171-179, 209-212):

* encoding, ``prop_encodeHandshakeNodeToClient`` (Main.hs:523-527): every
  message ``nodeToClientHandshakeCodec`` writes is valid against the spec;
* decoding, ``unit_decodeHandshakeNodeToClient`` (Main.hs:854-858): 100
  instances generated from the spec, put through ``handshakeFix`` (sort the
  version table, ``[3, table]`` becomes ``[0, table]``, Main.hs:1044-1056),
  decode with the codec in some agency (``StPropose`` or ``StConfirm``).

The codec is :func:`vibe.cardano.network.handshake.codec.encode_handshake_message`
/ ``decode_handshake_message`` with the bit-15 ``nodeToClientVersionCodec``
(m7.8.1a); the spec and the tool are Haskell's (the infra/cddl sidecar).

:func:`test_running_listener_replies_validate` (m7.8.1 part b) sends the
proposals of the live 11.2.4 capture
(``tests/conformance/vectors/network/n2c_handshake.jsonl``) to vibe's running
N2C listener (``run_n2c_server``) and checks every message it writes against
the spec.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import struct
import tempfile
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.network.handshake import api as hs
from vibe.cardano.network.handshake import codec as hc
from vibe.cardano.network.handshake import server as srv
from vibe.cardano.network.node_to_client import version as n2c
from vibe.cardano.network.node_to_client import versions as n2cv
from vibe.tools.oracle.cddl import CddlOracle

pytestmark = pytest.mark.oracle

SPEC = "network/handshake-node-to-client"
V23 = n2c.NodeToClientVersion.NodeToClientV_23
VC = n2c.node_to_client_version_codec
DC = n2c.node_to_client_version_data_codec
PREVIEW = 2
SEEDS = (20261222, 20261224)
ROUNDS = 100

LOCAL = n2cv.local_responder_versions(PREVIEW, lambda v, b, d: None)
TABLE = hs.encode_versions(DC.encode_data, LOCAL)
DATA = DC.encode_data(V23, n2c.NodeToClientVersionData(PREVIEW, False))
QUERY = DC.encode_data(V23, n2c.NodeToClientVersionData(PREVIEW, True))

#: id -> (message rule, message)
CASES: dict[str, tuple[str, hs.HandshakeMessage]] = {
    "propose-versions": ("msgProposeVersions", hs.MsgProposeVersions(TABLE)),
    "propose-versions-query": ("msgProposeVersions", hs.MsgProposeVersions({V23: QUERY})),
    "accept-version": ("msgAcceptVersion", hs.MsgAcceptVersion(V23, DATA)),
    "refuse-version-mismatch": (
        "msgRefuse",
        hs.MsgRefuse(hs.VersionMismatch(tuple(LOCAL.get_versions), ())),
    ),
    "refuse-version-mismatch-empty": ("msgRefuse", hs.MsgRefuse(hs.VersionMismatch((), ()))),
    "refuse-decode-error": (
        "msgRefuse",
        hs.MsgRefuse(hs.HandshakeDecodeError(V23, "unknown encoding: TList [TInt 2]")),
    ),
    "refuse-refused": (
        "msgRefuse",
        hs.MsgRefuse(
            hs.Refused(
                V23,
                n2c.NodeToClientVersionData(PREVIEW, False)
                .acceptable_version(n2c.NodeToClientVersionData(1, False))
                .reason,
            )
        ),
    ),
    "query-reply": ("msgQueryReply", hs.MsgQueryReply(TABLE)),
}


@pytest.mark.parametrize(("rule", "msg"), list(CASES.values()), ids=list(CASES))
def test_vibe_encoding_validates(cddl: CddlOracle, rule: str, msg: hs.HandshakeMessage) -> None:
    """The encoded message is valid against its own message rule."""
    data = hc.encode_handshake_message(VC, msg)
    v = cddl.check(SPEC, data, rule)
    assert v.valid, f"{data.hex()} is not {rule}: {v.message[:1500]}"


#: Proposals whose answers the server must write in the spec's shape.
PROPOSALS = {
    "accept": b"\x82\x00\xa1\x19\x80\x17\x82\x02\xf4",
    "query": b"\x82\x00\xa1\x19\x80\x17\x82\x02\xf5",
    "mismatch": b"\x82\x00\xa1\x10\x82\x02\xf4",
    "refused": b"\x82\x00\xa1\x19\x80\x17\x82\x01\xf4",
    "decode-error": b"\x82\x00\xa1\x19\x80\x17\x81\x02",
}


@pytest.mark.parametrize("proposal", list(PROPOSALS.values()), ids=list(PROPOSALS))
def test_server_reply_validates(cddl: CddlOracle, proposal: bytes) -> None:
    """The pure server's reply to each kind of proposal is a ``handshakeMessage``."""
    run = srv.run_n2c_handshake_server(proposal, LOCAL)
    assert run.reply is not None, run.outcome
    v = cddl.check(SPEC, run.reply, "handshakeMessage")
    assert v.valid, f"{run.reply.hex()}: {v.message[:1500]}"


def _handshake_fix(data: bytes) -> bytes:
    """``handshakeFix`` (Main.hs:1044-1056): sort the version table, ``[3, t]`` -> ``[0, t]``."""
    term = cbor2.loads(data)
    if (
        isinstance(term, list)
        and len(term) == 2
        and term[0] in (0, 3)
        and isinstance(term[1], dict)
    ):
        return cbor2.dumps([0, dict(sorted(term[1].items()))])
    return data


@pytest.mark.parametrize("seed", SEEDS)
def test_generated_instances_decode(cddl: CddlOracle, seed: int) -> None:
    """Every generated instance decodes in ``StPropose`` or ``StConfirm`` (``decodeMsg``)."""
    instances = cddl.generate_instances(SPEC, None, ROUNDS, seed)
    assert len(instances) == ROUNDS
    failures = []
    for i, inst in enumerate(instances):
        data = _handshake_fix(inst.cbor)
        errors = []
        for state in (hs.HandshakeState.StPropose, hs.HandshakeState.StConfirm):
            try:
                msg, consumed = hc.decode_handshake_message(VC, state, data)
            except Exception as exc:  # noqa: BLE001 - any decoder failure counts
                errors.append(f"{state.name}: {type(exc).__name__}: {exc}")
                continue
            assert consumed == len(data), inst.diag
            # The spec's only versionNumber is 32791: nothing is dropped.
            if isinstance(msg, hs.MsgProposeVersions):
                assert set(msg.versions) <= {V23}, inst.diag
            break
        else:
            failures.append(f"#{i} {inst.diag[:200]} -> {'; '.join(errors)[:300]}")
    assert not failures, f"{len(failures)}/{ROUNDS} failed (seed {seed}):\n" + "\n".join(
        failures[:10]
    )


_CAPTURE = Path(__file__).resolve().parents[1] / "vectors" / "network" / "n2c_handshake.jsonl"


async def _listener_replies(magic: int, proposals: list[bytes]) -> list[bytes]:
    """What vibe's running N2C listener writes to each proposal, one connection each."""
    from vibe.cardano.node.inbound_server import run_n2c_server

    tmp = tempfile.mkdtemp(prefix="vn-cddl-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    server = asyncio.create_task(run_n2c_server(path, magic, None, None, None, shutdown))
    try:
        for _ in range(500):
            if os.path.exists(path):
                break
            await asyncio.sleep(0.01)
        replies = []
        for proposal in proposals:
            reader, writer = await asyncio.open_unix_connection(path)
            for at in range(0, len(proposal), 12288):
                chunk = proposal[at : at + 12288]
                writer.write(struct.pack(">IHH", 0, 0, len(chunk)) + chunk)
            await writer.drain()
            buf = b""
            while True:
                try:
                    head = await asyncio.wait_for(reader.readexactly(8), 0.5)
                    _ts, mode_proto, length = struct.unpack(">IHH", head)
                    buf += await asyncio.wait_for(reader.readexactly(length), 0.5)
                except TimeoutError, asyncio.IncompleteReadError, ConnectionError:
                    break
                try:
                    cbor2.loads(buf)
                    break
                except Exception:  # noqa: BLE001 - not a whole message yet
                    continue
            writer.close()
            replies.append(buf)
        return replies
    finally:
        shutdown.set()
        await asyncio.wait_for(server, 10)
        shutil.rmtree(tmp, ignore_errors=True)


def test_running_listener_replies_validate(cddl: CddlOracle) -> None:
    """Every message the running listener writes is a ``handshakeMessage``.

    The listener's answers are byte-compared with the 11.2.4 node's in
    packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py; here
    the spec checks them (``prop_encodeHandshakeNodeToClient``,
    cardano-diffusion/protocols/cddl/Main.hs:523-527).
    """
    rows = [json.loads(x) for x in _CAPTURE.read_text().splitlines() if x.strip()]
    magic = json.loads(_CAPTURE.with_suffix("").with_suffix(".meta.json").read_text())[
        "network_magic"
    ]
    replies = asyncio.run(
        _listener_replies(magic, [bytes.fromhex(r["proposal_hex"]) for r in rows])
    )
    written = [(r["label"], b) for r, b in zip(rows, replies, strict=True) if b]
    assert len(written) == sum(r["outcome"] == "reply" for r in rows)
    bad = []
    for label, data in written:
        v = cddl.check(SPEC, data, "handshakeMessage")
        if not v.valid:
            bad.append(f"{label}: {data.hex()[:80]}: {v.message[:300]}")
    assert not bad, "\n".join(bad)
