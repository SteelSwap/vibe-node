"""cardano-cli's queries on the preview snapshot: Haskell 11.2.4's answers against vibe's (M7.4.19).

Module M7.4.19 (VNODE-568; findings EPOCH-10 and LTX-MISS-4), the card's first
acceptance item. ``infra/ledger-oracle/scripts/preview_snapshot_cli.py`` ran
cardano-cli 11.7.0.0 against a Haskell cardano-node 11.2.4 opened on the preview
LedgerDB snapshot at slot 131,397,079 and recorded both byte streams of every
connection. This module reads those streams, walks every LocalStateQuery exchange
in them, answers each ``MsgQuery`` from vibe's own decode of the same snapshot
(``state`` and ``tables``) and encodes vibe's ``MsgResult`` with the node's codec at
the negotiated version, for a byte comparison with Haskell's.

How vibe answers each query:

* ``QueryIfCurrent`` Conway queries with no tables (``QFNoTables``): the server's
  pure-query hook still fails closed (``UnsupportedQuery``; its owner is
  m7.8.13), so :func:`answer_conway_pure` maps each query cardano-cli sends to the
  ledger function Haskell's ``answerPureBlockQuery`` arm calls
  (ouroboros-consensus-cardano Shelley/Ledger/Query.hs:409-525): ``GetEpochNo`` is
  ``nesEL``, ``GetCurrentPParams`` ``getPParams``, ``GetGenesisConfig``
  ``shelleyLedgerCompactGenesis``, ``GetStakePools`` ``getPools``,
  ``GetPoolState`` ``queryPoolState``, ``GetStakeSnapshots``
  ``queryStakeSnapshots``, ``GetGovState`` ``queryGovState``,
  ``GetAccountState`` ``queryChainAccountState``, ``GetStakeDistribution2``
  ``poolsByTotalStakeFraction``, and ``GetCBOR q`` the bytes of
  ``encodeShelleyResult maxBound q`` of ``q``'s answer. Every function is vibe's
  port (``vibe.cardano.ledger.api.state_query``, ``...shelley.api.wallet``).
* Every other query goes through vibe's own ``answerQuery``
  (``vibe.cardano.consensus.ledger.query.answer_query``) on a read-only forker of a
  V2 LedgerDB whose tip is the snapshot: ``QueryHardFork GetCurrentEra``,
  ``GetSystemStart``, ``GetChainBlockNo``, ``GetChainPoint`` and ``GetUTxOWhole``
  (the traversing path, m7.8.13c).

The streams are the mux's: 8-byte SDU headers (a 32-bit timestamp, the mode bit and
mini-protocol number, the payload length; network-mux Codec.hs:39-90), payloads per
mini-protocol and direction concatenated and cut into CBOR terms. The handshake's
accepted version is read from the stream, not assumed.
"""

from __future__ import annotations

import hashlib
import json
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HANDSHAKE = 0
LOCAL_STATE_QUERY = 7
SDU_HEADER = struct.Struct(">IHH")
N2C_VERSION_BIT = 1 << 15

__all__ = [
    "Exchange",
    "Outcome",
    "PreviewSnapshot",
    "VibeReply",
    "answer_conway_pure",
    "check_inputs",
    "client_queries",
    "command_streams",
    "compare_command",
    "compare_run",
    "freeze",
    "haskell_replies",
    "iter_rows",
    "lsq_exchanges",
    "main",
    "negotiated_version",
    "query_label",
    "sha256_file",
    "split_stream",
    "vibe_replies",
]


def split_stream(data: bytes) -> dict[int, bytes]:
    """One direction's SDU payloads, concatenated per mini-protocol (the mode bit dropped).

    Raises ``ValueError`` on a truncated SDU.
    """
    out: dict[int, bytearray] = {}
    i = 0
    while i < len(data):
        if len(data) - i < SDU_HEADER.size:
            raise ValueError(f"a truncated SDU header at byte {i}")
        _, proto, n = SDU_HEADER.unpack_from(data, i)
        i += SDU_HEADER.size
        if len(data) - i < n:
            raise ValueError(f"a truncated SDU payload at byte {i}")
        out.setdefault(proto & 0x7FFF, bytearray()).extend(data[i : i + n])
        i += n
    return {k: bytes(v) for k, v in out.items()}


def _terms(data: bytes) -> list[bytes]:
    from vibe.tools.oracle.n2c_cli import split_terms

    return split_terms(data)


def negotiated_version(c2s: bytes, s2c: bytes) -> int:
    """The N2C version number of the handshake's ``MsgAcceptVersion`` ([1, version, data])."""
    from vibe.cardano.network.node_to_client._cbor_codec import run_decoder

    del c2s

    def read(d: Any) -> int:
        n = d.decode_list_len()
        key = d.decode_word()
        if n != 3 or key != 1:
            raise ValueError(f"the handshake reply is not MsgAcceptVersion (key {key})")
        return int(d.decode_word())

    (reply,) = _terms(split_stream(s2c)[HANDSHAKE])
    return run_decoder(read, reply)[0]


@dataclass(frozen=True, slots=True)
class Exchange:
    """A LocalStateQuery client message and Haskell's reply (``None`` for none)."""

    sent: bytes
    reply: bytes | None


def lsq_exchanges(c2s: bytes, s2c: bytes) -> list[Exchange]:
    """Every LocalStateQuery client message with the server message that answers it.

    The acquire and re-acquire forms and ``MsgQuery`` (3) take one reply;
    ``MsgRelease`` (5) and ``MsgDone`` (7) take none (LocalStateQuery/Type.hs).
    """
    from vibe.tools.oracle.n2c_cli import message_key

    sent = _terms(split_stream(c2s).get(LOCAL_STATE_QUERY, b""))
    got = _terms(split_stream(s2c).get(LOCAL_STATE_QUERY, b""))
    out = []
    for msg in sent:
        key = message_key(msg)
        reply = got.pop(0) if key not in (5, 7) and got else None
        out.append(Exchange(msg, reply))
    if got:
        raise ValueError(f"{len(got)} server messages answer no client message")
    return out


@dataclass
class PreviewSnapshot:
    """vibe's decode of the snapshot, the node's configuration, and a forker at the snapshot.

    ``conway_cfg`` is the Conway era's ``ShelleyLedgerConfig``, completed with
    ``epochInfoLedger`` of the snapshot (``completeLedgerConfig'``, Basics.hs:217-225),
    as ``distribTopLevelConfig`` hands it to the era's query answer.
    """

    cfg: Any
    ext: Any
    nes: Any
    conway_cfg: Any
    forker: Any
    db: Any
    utxo_count: int
    utxo_lovelace: int

    @classmethod
    def load(cls, snapshot: Path, config: Path) -> PreviewSnapshot:
        """Decode ``snapshot/state`` and ``snapshot/tables`` with the configuration at ``config``.

        The configuration is the node's ``config.json`` (``build_node_configuration``
        and ``cardano_ledger_config``, as the node builds them), the block configs
        ``GetSystemStart`` reads are the Byron genesis's start and the network
        magic (``getSameConfigValue``, Node.hs:43-56). The current era's
        ``GovState`` is decoded into m7.4.3's types (``with_typed_gov_state_nes``).
        """
        from datetime import UTC, datetime

        from vibe.cardano.consensus.blockchain_time import SystemStart
        from vibe.cardano.consensus.config.supports_node import (
            ByronBlockConfig,
            ShelleyBlockConfig,
        )
        from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
        from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
        from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
            read_cardano_protocol_params,
        )
        from vibe.cardano.consensus.hardfork.combinator.basics import complete_ledger_config
        from vibe.cardano.consensus.hardfork.combinator.state import epoch_info_ledger
        from vibe.cardano.consensus.ledger import snapshot as S
        from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg, TopLevelConfig
        from vibe.cardano.consensus.ledger.tables import iter_tables
        from vibe.cardano.consensus.shelley import snapshot_codec as sc
        from vibe.cardano.node.cardano_config import build_node_configuration
        from vibe.cardano.storage.ledger_db.api import VolatileTip, open_read_only_forker
        from vibe.cardano.storage.ledger_db.ext_ledger import ExtLedgerApplyBlock
        from vibe.cardano.testing.ledger_db_v2 import open_ledger_db

        npc = build_node_configuration(["run", "--config", str(config)]).protocol_config
        lcfg = cardano_ledger_config(read_cardano_protocol_params(npc))
        sg = json.loads((config.parent / "shelley-genesis.json").read_text())
        start = SystemStart(
            datetime.strptime(sg["systemStart"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        )
        magic = int(sg["networkMagic"])
        block_cfgs = (
            ByronBlockConfig(start, magic),
            *(ShelleyBlockConfig(None, start, magic) for _ in range(6)),
        )
        cfg = ExtLedgerCfg(TopLevelConfig(None, lcfg, block_cfgs, None, None, {}))
        ext = S.decode_ext_ledger_state((snapshot / "state").read_bytes())
        values = dict(
            iter_tables(
                sc.decode_snapshot_tables(ext.ledger_state, (snapshot / "tables").read_bytes())
            )
        )
        lovelace = sum(_lovelace(v) for v in values.values())
        nes = sc.with_typed_gov_state_nes(
            CardanoEra.CONWAY,
            sc.current_shelley_ledger_state(ext.ledger_state).shelley_ledger_state,
        )
        conway_cfg = complete_ledger_config(
            lcfg.per_era[CardanoEra.CONWAY], epoch_info_ledger(lcfg, ext.ledger_state)
        )
        db = open_ledger_db(
            int(sg["securityParam"]),
            ops=ExtLedgerApplyBlock(cfg),
            genesis_fn=lambda: (ext, values),
            query_batch_size=100_000,
        )
        forker = open_read_only_forker(db.ldb, VolatileTip())
        return cls(cfg, ext, nes, conway_cfg, forker, db, len(values), lovelace)


def _lovelace(out: Any) -> int:
    return int(out.coin())


def answer_conway_pure(snap: PreviewSnapshot, query: Any) -> Any:
    """The Conway era's ``answerPureBlockQuery`` arm for the queries cardano-cli sends.

    ``UnsupportedQuery``-free: a query outside the list raises ``NotImplementedError``
    (the harness does not answer it; the comparison reports it).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.shelley import query as sq
    from vibe.cardano.consensus.shelley.legacy_shelley_genesis import compact_genesis
    from vibe.cardano.consensus.shelley.query_result import encode_shelley_result
    from vibe.cardano.consensus.shelley.query_tables import max_bound_version
    from vibe.cardano.ledger.api import state_query as Q
    from vibe.cardano.ledger.eras.shelley.api.wallet import pools_by_total_stake_fraction

    nes = snap.nes
    lcfg = snap.conway_cfg
    globals_ = lcfg.shelley_ledger_globals
    match query:
        case sq.GetEpochNo():
            return nes.nes_el
        case sq.GetCurrentPParams():
            return Q.query_current_pparams(nes)
        case sq.GetGenesisConfig():
            return compact_genesis(lcfg.shelley_ledger_genesis)
        case sq.GetStakePools():
            return frozenset(nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools)
        case sq.GetPoolState(pool_ids=pools):
            return Q.query_pool_state(nes, pools, globals_.network_id)
        case sq.GetStakeSnapshots(pool_ids=pools):
            return Q.query_stake_snapshots(nes, pools)
        case sq.GetGovState():
            return Q.query_gov_state(nes)
        case sq.GetAccountState():
            return Q.query_chain_account_state(nes)
        case sq.GetStakeDistribution2():
            return pools_by_total_stake_fraction(globals_, nes)
        case sq.GetCBOR(query=inner):
            result = answer_conway_pure(snap, inner)
            return encode_shelley_result(max_bound_version(), CardanoEra.CONWAY, inner, result)
    raise NotImplementedError(f"the harness does not answer {query!r}")


def _answer(snap: PreviewSnapshot, query: Any) -> tuple[str, Any]:
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.ledger.query import (
        BlockQuery,
        QueryFootprint,
        QueryIfCurrent,
        answer_query,
    )

    match query:
        case BlockQuery(QueryIfCurrent(era_index=CardanoEra.CONWAY, query=q)) if (
            q.footprint is QueryFootprint.QFNoTables
        ):
            return "ledger", answer_conway_pure(snap, q)
    return "answerQuery", answer_query(snap.cfg, snap.forker, query)


@dataclass
class Outcome:
    """One ``MsgQuery`` of a command: what vibe answered against Haskell's reply."""

    query: str
    path: str
    haskell_len: int
    haskell_sha256: str
    vibe_sha256: str | None
    equal: bool
    error: str | None = None
    haskell_hex: str | None = field(default=None, repr=False)


def _codec(n2c_version: int) -> Any:
    """The node's LocalStateQuery codec (``default_codec_local_state_query``) at an N2C version.

    The block version is ``supportedNodeToClientVersions``'s for it (11.2.4's
    ``CardanoNodeToClientVersion`` table).
    """
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        supported_node_to_client_versions,
    )
    from vibe.cardano.consensus.miniprotocol.local_state_query.codec import (
        default_codec_local_state_query,
    )
    from vibe.cardano.network.node_to_client.version import NodeToClientVersion

    n2c = NodeToClientVersion(n2c_version & ~N2C_VERSION_BIT)
    return default_codec_local_state_query(supported_node_to_client_versions()[n2c], n2c)


@dataclass(frozen=True, slots=True)
class VibeReply:
    """vibe's ``MsgResult`` for one ``MsgQuery`` of a client stream (or why there is none)."""

    query: str
    path: str
    reply: bytes | None
    error: str | None
    query_value: Any = field(default=None, compare=False, repr=False)


def vibe_replies(snap: PreviewSnapshot, c2s: bytes, n2c_version: int) -> list[VibeReply]:
    """The ``MsgResult`` vibe gives every ``MsgQuery`` of a client byte stream, in order.

    Only the client's messages are read: every acquire is taken to succeed (the
    snapshot is the node's only state), so the walk is the protocol's
    (LocalStateQuery/Type.hs) without the server's side.
    """
    from vibe.cardano.network.node_to_client.local_state_query import type as lsq

    codec = _codec(n2c_version)
    state: tuple[Any, Any] = (lsq.StIdle, lsq.STATE_IDLE)
    out: list[VibeReply] = []
    for sent in _terms(split_stream(c2s).get(LOCAL_STATE_QUERY, b"")):
        msg, rest = codec.decode(*state, sent)
        if rest != b"":
            raise ValueError(f"bytes after a client message: {sent.hex()[:64]}")
        match msg:
            case lsq.MsgAcquire() | lsq.MsgReAcquire():
                state = (lsq.StAcquired, lsq.STATE_ACQUIRED)
            case lsq.MsgQuery(query=query):
                querying = lsq.StateQuerying(query)
                label = query_label(query)
                try:
                    path, result = _answer(snap, query)
                    reply = codec.encode(querying, lsq.MsgResult(result))
                    out.append(VibeReply(label, path, reply, None, query))
                except Exception as err:  # reported per query, never swallowed
                    out.append(VibeReply(label, "", None, f"{type(err).__name__}: {err}", query))
                state = (lsq.StAcquired, lsq.STATE_ACQUIRED)
            case lsq.MsgRelease() | lsq.MsgDone():
                state = (lsq.StIdle, lsq.STATE_IDLE)
    return out


def client_queries(c2s: bytes, n2c_version: int) -> list[Any]:
    """The query of every ``MsgQuery`` of a client byte stream, in order."""
    from vibe.cardano.network.node_to_client.local_state_query import type as lsq

    codec = _codec(n2c_version)
    state: tuple[Any, Any] = (lsq.StIdle, lsq.STATE_IDLE)
    out = []
    for sent in _terms(split_stream(c2s).get(LOCAL_STATE_QUERY, b"")):
        msg, _ = codec.decode(*state, sent)
        match msg:
            case lsq.MsgQuery(query=query):
                out.append(query)
                state = (lsq.StAcquired, lsq.STATE_ACQUIRED)
            case lsq.MsgAcquire() | lsq.MsgReAcquire():
                state = (lsq.StAcquired, lsq.STATE_ACQUIRED)
            case _:
                state = (lsq.StIdle, lsq.STATE_IDLE)
    return out


def haskell_replies(c2s: bytes, s2c: bytes) -> list[bytes]:
    """Haskell's ``MsgResult`` for every ``MsgQuery`` of a connection, in order."""
    from vibe.tools.oracle.n2c_cli import message_key

    return [ex.reply for ex in lsq_exchanges(c2s, s2c) if message_key(ex.sent) == 3 and ex.reply]


def compare_command(snap: PreviewSnapshot, streams: list[tuple[bytes, bytes]]) -> list[Outcome]:
    """Every ``MsgQuery`` of a command's connections, answered by vibe and compared byte for byte.

    The codec is the node's at the connection's negotiated version (read from
    the handshake). Haskell's replies are also decoded by vibe's codec and must
    re-encode to themselves.
    """
    from vibe.cardano.network.node_to_client.local_state_query import type as lsq

    outcomes: list[Outcome] = []
    for c2s, s2c in streams:
        if not split_stream(c2s).get(LOCAL_STATE_QUERY):
            continue
        version = negotiated_version(c2s, s2c)
        ours = vibe_replies(snap, c2s, version)
        theirs = haskell_replies(c2s, s2c)
        if len(ours) != len(theirs):
            raise ValueError(f"{len(ours)} queries but {len(theirs)} Haskell results")
        codec = _codec(version)
        for v, hs in zip(ours, theirs, strict=True):
            error = v.error
            if error is None:
                # Haskell's reply read back with vibe's codec.
                query = v.query_value
                got, rest = codec.decode(lsq.StQuerying, lsq.StateQuerying(query), hs)
                if rest != b"" or codec.encode(lsq.StateQuerying(query), got) != hs:
                    error = "Haskell's reply does not round-trip through vibe's codec"
            outcomes.append(
                Outcome(
                    v.query,
                    v.path,
                    len(hs),
                    hashlib.sha256(hs).hexdigest(),
                    None if v.reply is None else hashlib.sha256(v.reply).hexdigest(),
                    v.reply == hs and error is None,
                    error,
                    haskell_hex=hs.hex() if len(hs) <= 1 << 20 else None,
                )
            )
    return outcomes


def query_label(query: Any) -> str:
    """``BlockQuery`` constructors down to the era query (``QueryIfCurrent/GetCBOR/GetPoolState``)."""
    from vibe.cardano.consensus.ledger.query import (
        BlockQuery,
        QueryAnytime,
        QueryHardFork,
        QueryIfCurrent,
    )
    from vibe.cardano.consensus.shelley.query import GetCBOR

    parts = []
    x: Any = query
    while True:
        match x:
            case BlockQuery(inner):
                x = inner
            case (
                QueryIfCurrent(query=inner)
                | QueryHardFork(query=inner)
                | QueryAnytime(query=inner)
            ):
                parts.append(type(x).__name__)
                x = inner
            case GetCBOR(query=inner):
                parts.append("GetCBOR")
                x = inner
            case _:
                parts.append(type(x).__name__)
                return "/".join(parts)


def command_streams(streams_dir: Path, row: dict[str, Any]) -> list[tuple[bytes, bytes]]:
    """A transcript row's connections as (client-to-server, server-to-client) byte streams."""
    return [
        ((streams_dir / f"{s}.c2s.bin").read_bytes(), (streams_dir / f"{s}.s2c.bin").read_bytes())
        for s in row["streams"]
    ]


def iter_rows(out: Path) -> Iterator[dict[str, Any]]:
    """The rows of ``preview_cli.jsonl`` in ``out``."""
    for line in (out / "preview_cli.jsonl").read_text().splitlines():
        if line.strip():
            yield json.loads(line)


#: A command whose streams are larger than this is not frozen; its Haskell answers
#: are kept as SHA-256 and length (the whole UTxO).
FREEZE_LIMIT = 8 << 20
#: Commands whose answers are kept as SHA-256 and length whatever their size, with
#: the reason. Their answers carry what other preview operators registered on chain
#: (pool relays, many of them private-network addresses, and pool and DRep
#: metadata URLs); the repository does not republish those, so the server streams
#: and cardano-cli's stdout of these commands are not frozen. The client streams
#: are, and the comparison with vibe still covers them through the record's hashes.
WITHHELD = {
    "query-gov-state": "DRep and proposal anchors registered by preview operators",
    "query-pool-state-all": "pool relays and metadata URLs registered by preview operators",
}
VECTORS = (
    Path(__file__).resolve().parents[6] / "tests/conformance/vectors/ledger/preview-snapshot-cli"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def check_inputs(meta: dict[str, Any], snapshot: Path) -> None:
    """The snapshot directory is the one the Haskell node opened (its files' SHA-256)."""
    for name in ("state", "tables", "meta"):
        want = meta["seed_sha256"][f"db/ledger/{meta['snapshot']}/{name}"]
        got = sha256_file(snapshot / name)
        if got != want:
            raise SystemExit(f"{snapshot / name}: SHA-256 {got}, the Haskell run opened {want}")


def compare_run(
    snap: PreviewSnapshot, rows: list[dict[str, Any]], streams_dir: Path
) -> list[dict[str, Any]]:
    """Every row's outcomes (``query``, ``path``, ``equal``, ...) for a run directory."""
    out = []
    for row in rows:
        outcomes = compare_command(snap, command_streams(streams_dir, row))
        out.append(
            {
                "id": row["id"],
                "outcomes": [
                    {k: v for k, v in o.__dict__.items() if k != "haskell_hex"} for o in outcomes
                ],
            }
        )
    return out


def freeze(run: Path, snapshot: Path, config: Path, out: Path) -> list[dict[str, Any]]:
    """Copy a run's Haskell answers into ``out`` with their record, after comparing them with vibe.

    Every client stream is copied, and every server stream of a command whose
    server streams total at most :data:`FREEZE_LIMIT` and which is not in
    :data:`WITHHELD`; the other commands' answers (the whole UTxO, and the
    withheld ones) are kept as SHA-256 and length only, in
    ``preview_cli.meta.json``'s ``haskell_answers``, which lists every answer. A
    withheld command's cardano-cli stdout is replaced in ``preview_cli.jsonl`` by
    its length and SHA-256 (of its UTF-8 bytes). Raises ``SystemExit`` if vibe
    disagrees anywhere: a disagreement is a verdict-level finding, never frozen as
    agreement.
    """
    import shutil

    meta = json.loads((run / "preview_cli.meta.json").read_text())
    check_inputs(meta, snapshot)
    rows = list(iter_rows(run))
    snap = PreviewSnapshot.load(snapshot, config)
    results = compare_run(snap, rows, run / "streams")
    bad = [(r["id"], o) for r in results for o in r["outcomes"] if not o["equal"]]
    if bad:
        raise SystemExit(f"vibe disagrees with Haskell: {json.dumps(bad, indent=1)}")
    (out / "streams").mkdir(parents=True, exist_ok=True)
    kept: list[str] = []
    versions = set()
    for row in rows:
        s2c = [f"{st}.s2c.bin" for st in row["streams"]]
        c2s = [f"{st}.c2s.bin" for st in row["streams"]]
        small = sum((run / "streams" / f).stat().st_size for f in s2c) <= FREEZE_LIMIT
        small = small and row["id"] not in WITHHELD
        for f in c2s + (s2c if small else []):
            shutil.copyfile(run / "streams" / f, out / "streams" / f)
            kept.append(f"streams/{f}")
        for st in row["streams"]:
            c, sc = (run / "streams" / f"{st}.{d}.bin" for d in ("c2s", "s2c"))
            versions.add(negotiated_version(c.read_bytes(), sc.read_bytes()))
    (version,) = versions
    meta["n2c_version"] = version & ~N2C_VERSION_BIT
    with (out / "preview_cli.jsonl").open("w") as f:
        for row in rows:
            if row["id"] in WITHHELD and "stdout" in row:
                text = row.pop("stdout").encode()
                row["stdout_len"] = len(text)
                row["stdout_sha256"] = hashlib.sha256(text).hexdigest()
                row["withheld"] = WITHHELD[row["id"]]
            f.write(json.dumps(row) + "\n")
    for stale in (out / "streams").iterdir():
        if f"streams/{stale.name}" not in kept:
            stale.unlink()
    meta["haskell_answers"] = {
        r["id"]: [
            {k: o[k] for k in ("query", "haskell_len", "haskell_sha256")} for o in r["outcomes"]
        ]
        for r in results
    }
    meta["vibe_utxo"] = {"count": snap.utxo_count, "lovelace": snap.utxo_lovelace}
    meta["files_sha256"] = {f: sha256_file(out / f) for f in ("preview_cli.jsonl", *sorted(kept))}
    (out / "preview_cli.meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    return results


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(prog="python -m vibe.tools.oracle.preview_snapshot_queries")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("compare", "freeze"):
        s = sub.add_parser(name)
        s.add_argument("--run", type=Path, required=True, help="the host run's output directory")
        s.add_argument("--snapshot", type=Path, required=True, help="the snapshot directory")
        s.add_argument(
            "--config",
            type=Path,
            default=Path("infra/preview-deploy/haskell-preview/config/config.json"),
        )
    sub.choices["freeze"].add_argument("--out", type=Path, default=VECTORS)
    a = p.parse_args(argv)
    if a.cmd == "freeze":
        results = freeze(a.run, a.snapshot, a.config, a.out)
    else:
        meta = json.loads((a.run / "preview_cli.meta.json").read_text())
        check_inputs(meta, a.snapshot)
        snap = PreviewSnapshot.load(a.snapshot, a.config)
        results = compare_run(snap, list(iter_rows(a.run)), a.run / "streams")
    print(json.dumps(results, indent=1))
    return 0 if all(o["equal"] for r in results for o in r["outcomes"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
