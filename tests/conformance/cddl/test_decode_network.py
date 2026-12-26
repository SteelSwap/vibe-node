"""CDDL decode lane, network: instances generated from each spec decode in vibe.

Haskell counterpart: the ``decoding`` group of cardano-diffusion's
``protocols-cddl`` suite (ouroboros-network 2.1.1.0,
cardano-diffusion/protocols/cddl/Main.hs:205-237). ``validateDecoder``
(Main.hs:756-788) takes 100 instances from ``cddl <spec> generate 100``
(Main.hs:790-806), applies the protocol's fix-up (``handshakeFix`` for the
handshakes, ``indefiniteListFix`` for tx-submission2, Main.hs:1030-1056) and
requires that the decoder of *some* agency accepts each one (``decodeMsg``,
Main.hs:810-826). This module does the same with vibe's decoders.

Two differences, both forced by vibe's types:

* Haskell instantiates ``point`` and ``tip`` (``any`` in network.base.cddl)
  with an opaque ``Any`` term; vibe's codecs are monomorphic in Cardano's
  ``Point``/``Tip``, so generation substitutes their Cardano encodings,
  ``encodePoint``/``encodeTip`` (ouroboros-network
  ouroboros-network/api/lib/Ouroboros/Network/Block.hs:302-327, 408-427) with
  32-byte header hashes. Headers, blocks, txs and tx ids stay ``any``: vibe's
  network codecs carry them as raw terms.
* The generator is seeded (``srand(seed)``, see infra/cddl/app.py), so a
  failure reproduces from the seed in the test id.

A spec with no vibe decoder for some of its messages, or whose instances vibe
rejects, is a registered divergence (tests/conformance/divergences/*.toml).
"""

from __future__ import annotations

from collections.abc import Callable

import cbor2
import pytest
from cddl_helpers import cardano_overrides

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.binary.term import decode_term
from vibe.cardano.network import (
    chainsync,
    keepalive,
    peersharing,
)
from vibe.cardano.network.block import encode_point, read_point
from vibe.cardano.network.blockfetch import codec as blockfetch
from vibe.cardano.network.handshake import api as handshake_api
from vibe.cardano.network.handshake import codec as handshake
from vibe.cardano.network.handshake.node_to_node_version import (
    NodeToNodeVersion as N2NVersion,
)
from vibe.cardano.network.handshake.node_to_node_version import (
    node_to_node_version_codec,
    node_to_node_version_data_codec,
)
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.local_tx_submission import codec as lts_codec
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.cardano.network.node_to_client.version import (
    NodeToClientVersion,
    node_to_client_version_codec,
)
from vibe.cardano.network.txsubmission import codec as txsubmission
from vibe.tools.oracle.cddl import CddlOracle

pytestmark = pytest.mark.oracle

#: Instances per (spec, seed), as Haskell's validateDecoder (Main.hs:861-1000).
ROUNDS = 100
SEEDS = (20261222,)


class MissingDecoder(NotImplementedError):
    """vibe has no decoder for this message."""


def _handshake(version_number_codec: object, data: bytes) -> object:
    """``codecHandshake`` in ``SingPropose`` or ``SingConfirm`` (Main.hs:842-863)."""
    errors = []
    for state in (handshake_api.HandshakeState.StPropose, handshake_api.HandshakeState.StConfirm):
        try:
            msg, consumed = handshake.decode_handshake_message(version_number_codec, state, data)
        except Exception as exc:  # noqa: BLE001 - any decoder failure counts
            errors.append(f"{state.name}: {exc}")
            continue
        if consumed != len(data):
            raise ValueError(f"{state.name}: {len(data) - consumed} trailing bytes")
        return msg
    raise ValueError("; ".join(errors))


def _handshake_n2n(data: bytes) -> object:
    """``nodeToNodeHandshakeCodec`` in ``SingPropose`` or ``SingConfirm`` (Main.hs:842-851)."""
    return _handshake(node_to_node_version_codec, data)


def _handshake_n2c(data: bytes) -> object:
    """``nodeToClientHandshakeCodec`` in ``SingPropose`` or ``SingConfirm`` (Main.hs:854-863)."""
    return _handshake(node_to_client_version_codec, data)


def _version_data_at(*versions: N2NVersion) -> Callable[[bytes], object]:
    """``validateVersionDataDecoder`` for each version (Main.hs:705-744, 995-1007).

    Haskell requires every instance to decode at *every* listed version
    (``forM_ [NodeToNodeV_14 .. NodeToNodeV_15]``), so one decoder checks them all.
    """

    def decode(data: bytes) -> object:
        r = CborReader(data)
        term = decode_term(r)
        if not r.at_end():
            raise ValueError("trailing bytes")
        out = None
        for v in versions:
            out = node_to_node_version_data_codec.decode_data(v, term)
            if isinstance(out, str):
                raise ValueError(f"{v.name}: {out}")
        return out

    return decode


def _raw(b: bytes) -> bytes:
    return b


def _read_raw(d: Decoder) -> bytes:
    """An opaque payload (Haskell's ``Any``): the bytes of one CBOR term."""
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[attr-defined]


def _read_int(d: Decoder) -> int:
    """``Serialise Int``: the CDDL suite's ``Reject`` (LocalTxSubmission/Test.hs:97)."""
    return d.decode_int()


def _read_word64(d: Decoder) -> int:
    """``Serialise SlotNo``."""
    return d.decode_word64()


# The codecs as the CDDL suite instantiates them (ouroboros-network/protocols/
# tests-lib/.../Codec/CDDL.hs); LocalTxMonitor and LocalStateQuery through the
# node's wrappers at NodeToClientV_23.
_LTS = lts_codec.codec_local_tx_submission(_raw, _read_raw, _raw, _read_int)
_LTM = ltm_codec.cardano_codec_local_tx_monitor(
    NodeToClientVersion.NodeToClientV_23, _raw, _read_raw, _raw, _read_raw, _raw, _read_word64
)
_LSQ = lsq_codec.cardano_codec_local_state_query(
    NodeToClientVersion.NodeToClientV_23,
    encode_point,
    read_point,
    _raw,
    _read_raw,
    lambda _q, r: r,
    lambda _q, d: _read_raw(d),
)


def _at(decode: Callable[[bytes], object], name: str) -> Callable[[bytes], object]:
    decode.__name__ = name
    return decode


_TS = txsubmission.codec_tx_submission2(_raw, _read_raw, _raw, _read_raw)


def _ts_decode(stok: txsubmission.TxSubmissionStateToken, data: bytes) -> object:
    msg, rest = _TS.decode_in(stok, data)
    if rest:
        raise ValueError(f"{len(rest)} trailing bytes")
    return msg


#: The agencies of unit_decodeTxSubmission2 (Main.hs:893-903), opaque txids and txs.
_TST = txsubmission.TxSubmissionStateToken
TS_DECODERS = tuple(
    _at(lambda b, s=s: _ts_decode(s, b), f"ts@{s.value}")
    for s in (
        _TST.StInit,
        _TST.StTxIdsBlocking,
        _TST.StTxIdsNonBlocking,
        _TST.StTxs,
        _TST.StIdle,
    )
)
#: The agencies of unit_decodeLocalTxSubmission / unit_decodeLocalTxMonitor /
#: unit_decodeLocalStateQuery (Main.hs:935-981); the query of SingQuerying is
#: never looked at, as in Haskell.
LTS_DECODERS = tuple(
    _at(lambda b, s=s: _LTS.decode(s, b), f"lts@{s.value}") for s in (lts.StIdle, lts.StBusy)
)
LTM_DECODERS = tuple(
    _at(lambda b, s=s: _LTM.decode(s, b), f"ltm@{ltm.state_name(s)}")
    for s in (
        ltm.StIdle,
        ltm.StAcquired,
        ltm.StAcquiring,
        *(ltm.StBusy(k) for k in ltm.StBusyKind),
    )
)
LSQ_DECODERS = tuple(
    _at(lambda b, s=s, f=f: _LSQ.decode(s, f, b), f"lsq@{s.value}")
    for s, f in (
        (lsq.StIdle, lsq.STATE_IDLE),
        (lsq.StAcquired, lsq.STATE_ACQUIRED),
        (lsq.StAcquiring, lsq.STATE_ACQUIRING),
        (lsq.StQuerying, lsq.StateQuerying(None)),
    )
)


#: spec -> (decoders tried in turn: the agencies of decodeMsg; fix-up name)
DECODERS: dict[str, tuple[tuple[Callable[[bytes], object], ...], str | None]] = {
    "network/handshake-node-to-node-v14": ((_handshake_n2n,), "handshake"),
    "network/handshake-node-to-client": ((_handshake_n2c,), "handshake"),
    "network/node-to-node-version-data-v14": (
        (_version_data_at(N2NVersion.NodeToNodeV_14, N2NVersion.NodeToNodeV_15),),
        None,
    ),
    "network/node-to-node-version-data-v16": (
        (_version_data_at(N2NVersion.NodeToNodeV_16),),
        None,
    ),
    "network/chain-sync": (
        (chainsync.decode_client_message, chainsync.decode_server_message),
        None,
    ),
    "network/block-fetch": (
        (blockfetch.decode_client_message, blockfetch.decode_server_message),
        None,
    ),
    "network/tx-submission2": (
        TS_DECODERS,
        "indefinite-list",
    ),
    "network/keep-alive": ((keepalive.decode_message,), None),
    "network/peer-sharing-v14": ((peersharing.decode_message,), None),
    "network/local-tx-submission": (LTS_DECODERS, None),
    "network/local-tx-monitor": (LTM_DECODERS, None),
    "network/local-state-query": (LSQ_DECODERS, None),
}


def _handshake_fix(data: bytes) -> bytes:
    """``handshakeFix`` (Main.hs:1044-1056): sort the version table, query reply -> propose."""
    term = cbor2.loads(data)
    if (
        isinstance(term, list)
        and len(term) == 2
        and term[0] in (0, 3)
        and isinstance(term[1], dict)
    ):
        return cbor2.dumps([0, dict(sorted(term[1].items()))])
    return data


def _indefinite_list_fix(data: bytes) -> bytes:
    """``indefiniteListFix`` (Main.hs:1030-1042): ``[tag, [..]]`` -> ``[tag, [_ ..]]``."""
    term = cbor2.loads(data)
    if (
        isinstance(term, list)
        and len(term) == 2
        and isinstance(term[0], int)
        and not isinstance(term[0], bool)
        and isinstance(term[1], list)
    ):
        body = b"".join(cbor2.dumps(x) for x in term[1])
        return b"\x82" + cbor2.dumps(term[0]) + b"\x9f" + body + b"\xff"
    return data


FIXES = {"handshake": _handshake_fix, "indefinite-list": _indefinite_list_fix}


CASES = [(spec, seed) for spec in DECODERS for seed in SEEDS]


@pytest.mark.parametrize(
    ("spec", "seed"), CASES, ids=[f"{s.removeprefix('network/')}-seed{seed}" for s, seed in CASES]
)
def test_generated_instances_decode(cddl: CddlOracle, spec: str, seed: int) -> None:
    """Every generated instance decodes with some vibe decoder of the protocol."""
    decoders, fix = DECODERS[spec]
    overrides = cardano_overrides(cddl.spec_text(spec))
    instances = cddl.generate_instances(spec, None, ROUNDS, seed, overrides)
    assert len(instances) == ROUNDS
    failures = []
    for i, inst in enumerate(instances):
        data = FIXES[fix](inst.cbor) if fix else inst.cbor
        errors = []
        for decode in decoders:
            try:
                decode(data)
                break
            except Exception as exc:  # noqa: BLE001 - any decoder failure counts
                errors.append(f"{decode.__name__}: {type(exc).__name__}: {exc}")
        else:
            failures.append(f"#{i} {inst.diag[:200]} -> {'; '.join(errors)[:300]}")
    assert not failures, f"{len(failures)}/{ROUNDS} failed (seed {seed}):\n" + "\n".join(
        failures[:10]
    )
