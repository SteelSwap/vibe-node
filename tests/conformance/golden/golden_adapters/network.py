"""Network system (S7) adapters: header hashes.

``HeaderHash`` goldens are ``encode exampleHeaderHash``
(Golden.hs:291): for the Cardano block, ``OneEraHash``'s ``Serialise``
instance writes the raw bytes as a CBOR byte string, as do ``ShelleyHash``
and ``ByronHash``. vibe reads and writes them with ``decodeRawHash`` /
``encodeRawHash`` (``vibe.cardano.network.block``, m7.7.1;
ouroboros-consensus Block/Abstract.hs:302-314).

A header hash's ``hash`` is the hash itself: the Byron ``HeaderHash`` is
``blockHash exampleBlock`` and is compared with the hash vibe takes from
``Block_regular`` (``vibe.tools.conformance.golden.hash_source``).

LocalStateQuery ``Query`` goldens (m7.8.6a) are ``encodeNodeToClient`` of a
``SomeBlockQuery`` at the directory's block version (``testQuery "Query"``,
Test/Util/Serialisation/Golden.hs:384): no top-level ``Query`` wrapper.

* ``cardano/n2c/Query``: the hard fork ``BlockQuery`` at
  ``CardanoNodeToClientVersion19``
  (``vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client``;
  SerialiseNodeToClient.hs:418-478). Byron's query raises
  ``ByronBlockNotSupported`` (DEFER-LOW, byron-deferred.toml) and Dijkstra's
  ``UnsupportedEra``; ``GetNonMyopicMemberRewards`` waits for M7.1.4's
  ``Credential`` decoder (part b).
* ``shelley/n2c/Query``: the bare ``ShelleyBlock (TPraos c) ShelleyEra`` query
  at ``ShelleyNodeToClientVersion15`` (``vibe.cardano.consensus.shelley.query``;
  Shelley/Ledger/Query.hs:721-889, Shelley/Node/Serialisation.hs:407-417).

LocalStateQuery ``Result`` goldens (m7.8.12a) are ``encodeBlockQueryResult
codecConfig blockVersion q r`` of a ``SomeResult q r`` (``testResult
"Result"``, Golden.hs:385-392): the file has only the result, so the adapter
names the example's query from the file name.

* ``cardano/n2c/Result``: the hard fork result codec
  (``vibe.cardano.consensus.hardfork.combinator.serialise_query_result``;
  SerialiseNodeToClient.hs:494-560). The five multi-era examples
  (Cardano/Examples.hs:480-500) and the per-era ones of Shelley to Conway
  (Shelley/Examples.hs:137-191 lifted into ``QueryIfCurrent``) pass, the latter
  through ``encodeShelleyResult`` (m7.8.13a,
  ``vibe.cardano.consensus.shelley.query_result``); Dijkstra's raise
  ``UnsupportedEra``. ``Result_Byron`` stays a missing codec: vibe has no Byron
  result codec (DEFER-LOW, byron-deferred.toml).
* ``shelley/n2c/Result``: the bare ``ShelleyBlock (TPraos c) ShelleyEra``
  result, ``encodeShelleyResult`` at ``ShelleyNodeToClientVersion15`` with no
  hard fork envelope (Shelley/Node/Serialisation.hs), the same examples.

LocalTxSubmission ``ApplyTxErr`` goldens (m7.8.10a) are ``encodeNodeToClient``
of a ``HardForkApplyTxErr`` at ``CardanoNodeToClientVersion19``
(``dispatchEncoderErr``, SerialiseNodeToClient.hs:293-322, 380-388;
``vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client``).

* ``cardano/n2c/ApplyTxErr``: ``ApplyTxErr_WrongEraByron`` and
  ``ApplyTxErr_WrongEraShelley`` (``HardForkApplyTxErrWrongEra``) pass. The
  per-era ones reach the era payload hook: ``ApplyTxError.from_cbor`` raises
  ``NotImplementedError`` for Shelley to Conway until m7.4.21, Byron raises
  ``ByronBlockNotSupported`` (DEFER-LOW) and Dijkstra ``UnsupportedEra``.

LocalTxMonitor ``SlotNo`` goldens (m7.8.11a) are ``encodeNodeToClient`` of
``exampleSlotNo = 42`` (``testSlotNo``, Golden.hs; the file is ``182a``):

* ``cardano/n2c/SlotNo``: the hard fork instance, ``Serialise.encode`` at every
  era (SerialiseNodeToClient.hs:376-381);
* ``byron/n2c/SlotNo``: ``ByronBlock``'s ``toByronCBOR`` (Byron/Node/Serialisation.hs:185-187);
* ``shelley/n2c/SlotNo``: ``ShelleyBlock``'s ``toCBOR`` (Shelley/Node/Serialisation.hs:423-425).

All three are the ``Word64`` of
``vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client.encode_slot_no``
/ ``decode_slot_no``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

from golden_adapters._base import Adapter
from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.consensus.hardfork.cardano.eras import (
    DIJKSTRA_ERA_INDEX,
    CardanoEra,
)
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_node_to_client as hfc_n2c
from vibe.cardano.consensus.hardfork.combinator import serialise_query_result as hfc_result
from vibe.cardano.consensus.ledger import query as ledger_query
from vibe.cardano.consensus.shelley import query as shelley_query
from vibe.cardano.consensus.shelley import query_result as shelley_result
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.network.block import encode_header_hash, read_header_hash
from vibe.tools.conformance.golden import MissingCodecError
from vibe.tools.oracle.types import GoldenCase, register_codec

HEADER_HASH = Adapter(
    kinds=frozenset(
        {"cardano/disk/HeaderHash", "shelley/disk/HeaderHash", "byron/disk/HeaderHash"}
    ),
    dec=lambda case: decode_full(0, "HeaderHash", read_header_hash, case.data),
    enc=lambda value, _case: encode_header_hash(value),  # type: ignore[arg-type]
    hsh=lambda value: bytes(value),  # type: ignore[call-overload]
)

register_codec(HEADER_HASH)


def _block_version(case: GoldenCase) -> object:
    if case.version != "QueryVersion3/CardanoNodeToClientVersion19":
        raise AssertionError(f"no vibe block version for {case.version}")
    return CARDANO_NODE_TO_CLIENT_VERSION_19


register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2c/Query"}),
        dec=lambda case: decode_full(
            0,
            "SomeBlockQuery",
            lambda d: hfc_n2c.decode_hard_fork_block_query(d, _block_version(case)),  # type: ignore[arg-type]
            case.data,
        ),
        enc=lambda value, case: hfc_n2c.encode_hard_fork_block_query(value, _block_version(case)),  # type: ignore[arg-type]
    )
)

_SHELLEY_V15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15

register_codec(
    Adapter(
        kinds=frozenset({"shelley/n2c/Query"}),
        # ouroboros-consensus-cardano golden/shelley: ShelleyBlock (TPraos c) ShelleyEra.
        dec=lambda case: decode_full(
            0,
            "SomeBlockQuery",
            lambda d: shelley_query.decode_shelley_query(d, CardanoEra.SHELLEY),
            case.data,
        ),
        enc=lambda value, _case: shelley_query.encode_shelley_query_node_to_client(
            value,  # type: ignore[arg-type]
            _SHELLEY_V15,
            era=CardanoEra.SHELLEY,
        ),
    )
)


# ---------------------------------------------------------------------------
# LocalStateQuery results (m7.8.12a)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SomeResult:
    """A block query and its result. Haskell: ``Test.Util.Serialisation.SomeResult``."""

    query: ledger_query.HardForkBlockQuery
    result: object


# Cardano/Examples.hs:480-500 (exampleResultEraMismatchByron .. exampleResultHardFork).
_MULTI_ERA_QUERIES: dict[str, ledger_query.HardForkBlockQuery] = {
    "EraMismatchByron": ledger_query.QueryIfCurrent(1, shelley_query.GetLedgerTip()),
    "EraMismatchShelley": ledger_query.QueryIfCurrent(
        0, hfc_result.BYRON_GET_UPDATE_INTERFACE_STATE
    ),
    "AnytimeByron": ledger_query.QueryAnytime(ledger_query.GetEraStart(), 0),
    "AnytimeShelley": ledger_query.QueryAnytime(ledger_query.GetEraStart(), 1),
    "HardFork": ledger_query.QueryHardFork(ledger_query.GetInterpreter()),
}

# Shelley/Examples.hs:137-191 (results): label -> the example's query.
_ERA_QUERIES: dict[str, object] = {
    "LedgerTip": shelley_query.GetLedgerTip(),
    "EpochNo": shelley_query.GetEpochNo(),
    "EmptyPParams": shelley_query.GetCurrentPParams(),
    "GenesisConfig": shelley_query.GetGenesisConfig(),
    # SomeResult (GetNonMyopicMemberRewards Set.empty) ... (Shelley/Examples.hs:141-146).
    "NonMyopicMemberRewards": shelley_query.GetNonMyopicMemberRewards(frozenset()),
    "GetBigLedgerPeerSnapshot": shelley_query.GetLedgerPeerSnapshot(
        shelley_query.LedgerPeersKind.BigLedgerPeers
    ),
    "GetAllLedgerPeerSnapshot": shelley_query.GetLedgerPeerSnapshot(
        shelley_query.LedgerPeersKind.AllLedgerPeers
    ),
    "GetBigLedgerPeerSnapshotAtOrigin": shelley_query.GetLedgerPeerSnapshot(
        shelley_query.LedgerPeersKind.BigLedgerPeers
    ),
    "StakeDistribution2": shelley_query.GetStakeDistribution2(),
    "MaxMajorProtocolVersion": shelley_query.GetMaxMajorProtocolVersion(),
}

_ERA_INDEX = {era.name.lower(): int(era) for era in CardanoEra} | {"dijkstra": DIJKSTRA_ERA_INDEX}


def _result_query(case: GoldenCase) -> ledger_query.HardForkBlockQuery:
    """The ``SomeResult`` query of a ``Result_*`` golden, from its file name."""
    name = PurePosixPath(case.path).name.removeprefix("Result_")
    if case.era is None:
        return _MULTI_ERA_QUERIES[name]
    if case.era == "byron":
        raise MissingCodecError(
            f"{case.path} (cardano/n2c/Result): no vibe Byron BlockQuery result codec "
            "(GetUpdateInterfaceState, DEFER-LOW)"
        )
    label = name.split("_", 1)[1]
    return ledger_query.QueryIfCurrent(_ERA_INDEX[case.era], _ERA_QUERIES[label])  # type: ignore[arg-type]


def _decode_result(case: GoldenCase) -> SomeResult:
    query = _result_query(case)
    version = _block_version(case)
    result = decode_full(
        0,
        "Result",
        lambda d: hfc_result.decode_block_query_result(d, query, version),  # type: ignore[arg-type]
        case.data,
    )
    return SomeResult(query, result)


register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2c/Result"}),
        dec=_decode_result,
        enc=lambda value, case: hfc_result.encode_block_query_result(
            value.query,  # type: ignore[attr-defined]
            value.result,  # type: ignore[attr-defined]
            _block_version(case),  # type: ignore[arg-type]
        ),
    )
)


def _shelley_result_query(case: GoldenCase) -> object:
    """The example's query of a bare ``shelley/.../Result_<Label>`` golden."""
    return _ERA_QUERIES[PurePosixPath(case.path).name.removeprefix("Result_")]


# ouroboros-consensus-cardano golden/shelley: ShelleyBlock (TPraos c) ShelleyEra at
# ShelleyNodeToClientVersion15, encodeShelleyResult with no hard fork envelope (m7.8.13a).
register_codec(
    Adapter(
        kinds=frozenset({"shelley/n2c/Result"}),
        dec=lambda case: SomeResult(
            _shelley_result_query(case),  # type: ignore[arg-type]
            decode_full(
                0,
                "Result",
                lambda d: shelley_result.decode_shelley_result(
                    d,
                    _SHELLEY_V15,
                    CardanoEra.SHELLEY,
                    _shelley_result_query(case),  # type: ignore[arg-type]
                ),
                case.data,
            ),
        ),
        enc=lambda value, _case: shelley_result.encode_shelley_result(
            _SHELLEY_V15,
            CardanoEra.SHELLEY,
            value.query,  # type: ignore[attr-defined]
            value.result,  # type: ignore[attr-defined]
        ),
    )
)


# ---------------------------------------------------------------------------
# LocalTxSubmission ApplyTxErr (m7.8.10a)
# ---------------------------------------------------------------------------

register_codec(
    Adapter(
        kinds=frozenset({"cardano/n2c/ApplyTxErr"}),
        dec=lambda case: decode_full(
            0,
            "ApplyTxErr",
            lambda d: hfc_n2c.decode_hard_fork_apply_tx_err(d, _block_version(case)),  # type: ignore[arg-type]
            case.data,
        ),
        enc=lambda value, case: hfc_n2c.encode_hard_fork_apply_tx_err(
            value,  # type: ignore[arg-type]
            _block_version(case),  # type: ignore[arg-type]
        ),
    )
)


# ---------------------------------------------------------------------------
# LocalTxMonitor SlotNo (m7.8.11a)
# ---------------------------------------------------------------------------

register_codec(
    Adapter(
        kinds=frozenset({"byron/n2c/SlotNo", "shelley/n2c/SlotNo", "cardano/n2c/SlotNo"}),
        dec=lambda case: decode_full(0, "SlotNo", hfc_n2c.decode_slot_no, case.data),
        enc=lambda value, _case: hfc_n2c.encode_slot_no(value),  # type: ignore[arg-type]
    )
)
