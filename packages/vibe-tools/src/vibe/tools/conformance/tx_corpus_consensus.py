"""vibe's consensus mempool instance on the M7.4.21 gate corpus (plan part m7.8.9b).

:mod:`vibe.tools.conformance.tx_corpus` froze, per Conway transaction, what
cardano-node 11.2.4's mempool add path says at a protocol-version 10 and a
protocol-version 11 state: the stage, the mempool step that refused it
(``txMeasurePhase1``, ``txMeasurePhase2``, ``applyTx``), the TxId and the era-local
``ApplyTxError`` bytes. Its :class:`~vibe.tools.conformance.tx_corpus.CorpusLibrarySink`
holds the ledger's ``MEMPOOL`` to the ``applyTx`` cases only. :class:`ConsensusSink`
here runs every decodable case through vibe's Conway ``LedgerSupportsMempool`` and
``TxLimits`` instance
(:class:`vibe.cardano.consensus.shelley.mempool.ConwayLedgerSupportsMempool`) in
``pureTryAddTx``'s step order, the order the oracle's ``apply_tx`` runs
(infra/ledger-oracle/src/LedgerOracle/Ledger.hs ``applyTxOp``; ouroboros-consensus
Mempool/Update.hs:209-347):

1. ``txMeasurePhase1`` on the ticked state without values (``EmptyMK``);
2. the transaction's keys (``getTransactionKeySets``) read from the anchor's tables
   (``roforkerReadTables``: ``Map.restrictKeys``, V2/InMemory.hs:118-119), then
   ``applyMempoolDiffs`` of them through the diffs of everything applied so far;
3. ``txMeasurePhase2`` on that state (``ValuesMK``);
4. ``applyTx`` (``Intervene``, as the corpus was judged), and for an accepted
   ``corpus`` transaction ``prependMempoolDiffs`` so the next one sees its outputs
   (Mempool/Impl/Common.hs:400).

The starting state is ``pv<N>/pre.nes.cbor.gz`` (the ticked ``NewEpochState`` at slot
1350) with its UTxO unstowed into a table (``unstowLedgerTables``), so the instance
sees exactly the keys Haskell's mempool reads.

The ``DoNotIntervene`` answers (:func:`freeze_do_not_intervene`) are a second frozen
file: every decodable case whose is-valid flag is ``False``, judged again with
``intervene: false`` (a peer's transaction, ``applyAlonzoBasedTx``, Eras.hs:233-275).

Usage (needs the pinned image, infra/ledger-oracle/README.md)::

    python -m vibe.tools.conformance.tx_corpus_consensus --freeze-do-not-intervene
"""

from __future__ import annotations

import argparse
import dataclasses as dc
import gzip
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from vibe.tools.conformance import tx_corpus, txdiff

__all__ = [
    "DO_NOT_INTERVENE",
    "ConsensusSink",
    "ConsensusVerdict",
    "is_valid_false_rows",
    "load_do_not_intervene",
]

#: The frozen ``DoNotIntervene`` answers (``freeze_do_not_intervene``).
DO_NOT_INTERVENE = tx_corpus.OUT / "do_not_intervene.jsonl.gz"
DO_NOT_INTERVENE_META = tx_corpus.OUT / "do_not_intervene.meta.json"
#: The image the ``DoNotIntervene`` answers are frozen with (wave Q's pin).
IMAGE = "vibe-node/ledger-oracle:11.2.4-e4"


@dc.dataclass(frozen=True, slots=True)
class ConsensusVerdict:
    """What vibe's instance said: the same fields the corpus freezes.

    ``stage`` is ``accepted``, ``ledger_reject``, ``undecodable`` or ``fail_closed``
    (vibe-only: the instance stopped at an unported rule, ``MempoolFailClosed``);
    ``mempool_stage`` the step (``decode``, ``txMeasurePhase1``, ``txMeasurePhase2``,
    ``applyTx``); ``err`` the era-local ``ApplyTxError`` bytes (hex).
    """

    stage: str
    mempool_stage: str | None
    txid: str | None
    err: str | None
    reason: str | None = None


def _ticked(nes: Any) -> tuple[Any, Any]:
    """The ticked Conway state with its UTxO unstowed (``EmptyMK`` state, the anchor's table)."""
    from vibe.cardano.consensus.ledger.tables import unstow_ledger_tables
    from vibe.cardano.consensus.shelley.ledger import (
        ShelleyTransitionInfo,
        TickedShelleyLedgerState,
    )

    empty, tables = unstow_ledger_tables(nes)
    return TickedShelleyLedgerState(None, ShelleyTransitionInfo(0), empty, {}), tables


class ConsensusSink:
    """vibe's Conway mempool instance in ``pureTryAddTx``'s step order, on one corpus state.

    ``store``: decode the starting ``NewEpochState`` into this ``StateStore`` (its gov
    state then is a ``StoredPulserGovState``), as a node that loads a snapshot into the
    store holds it.
    """

    def __init__(self, pv: int, store: Any = None) -> None:
        from vibe.cardano.consensus.shelley.mempool import CONWAY_LEDGER_SUPPORTS_MEMPOOL
        from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

        self.pv = pv
        self.inst = CONWAY_LEDGER_SUPPORTS_MEMPOOL
        self.cfg = SimpleNamespace(shelley_ledger_globals=txdiff.devnet_globals())
        nes = nes_codec.decode_new_epoch_state(tx_corpus.load_pre(pv), nes_codec.CONWAY, store)
        self.nes = nes
        self.start, self.tables = _ticked(nes)
        self.before: dict[int, Any] = {}
        self.setup: Any = None

    def prepare(
        self, rows: Sequence[Mapping[str, Any]], verdicts: Sequence[Mapping[str, Any]]
    ) -> None:
        """Thread the ``corpus`` family as Haskell did: each Haskell-accepted one's diffs prepended."""
        from vibe.cardano.consensus.ledger.supports_mempool import WhetherToIntervene

        st = self.start
        for r, v in zip(rows, verdicts, strict=True):
            if r["family"] != "corpus":
                continue
            self.before[r["index"]] = st
            if v["stage"] == "accepted":
                out = self.add(st, bytes.fromhex(r["cbor"]), WhetherToIntervene.INTERVENE)
                if out[0].stage != "accepted":
                    raise AssertionError(f"pv{self.pv} corpus case {r['n']}: {out[0]}")
                st = out[1]
        # Generator version 3's setup family, threaded from the tick (tx_corpus.judge).
        setup = self.start
        for r, v in zip(rows, verdicts, strict=True):
            if r["family"] != tx_corpus.SETUP_FAMILY:
                continue
            out = self.add(setup, bytes.fromhex(r["cbor"]), WhetherToIntervene.INTERVENE)
            if v["stage"] != "accepted" or out[0].stage != "accepted":
                setup = None
                break
            setup = out[1]
        self.setup = setup

    def state_for(self, row: Mapping[str, Any]) -> Any:
        """The mempool state a case is judged against: before its base, the setup state
        (generator version 3), or the tick (:func:`vibe.tools.conformance.tx_corpus.state_key`).
        """
        key = tx_corpus.state_key(row)
        if key == "setup":
            if self.setup is None:
                raise AssertionError(f"pv{self.pv}: vibe did not reach the setup state")
            return self.setup
        return self.before[key] if isinstance(key, int) else self.start

    def add(
        self, is_state: Any, cbor: bytes, wti: Any
    ) -> tuple[ConsensusVerdict, Any | None, Any | None]:
        """One ``pureTryAddTx``: the verdict, the new mempool state and the validated tx."""
        from vibe.cardano.binary.decoding import DecoderError
        from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
        from vibe.cardano.consensus.ledger.supports_mempool import ApplyTxErrException
        from vibe.cardano.consensus.shelley.mempool import mk_shelley_tx
        from vibe.cardano.ledger.api.mempool import ApplyTxError

        inst = self.inst
        try:
            tx = txdiff._decode_conway_tx(cbor)
        except DecoderError:
            return ConsensusVerdict("undecodable", "decode", None, None), None, None
        gtx = mk_shelley_tx(CardanoEra.CONWAY, tx)
        txid = bytes(gtx.tx_id).hex()

        def rejected(stage: str, e: ApplyTxErrException[Any]) -> ConsensusVerdict:
            if isinstance(e.err, ApplyTxError):
                return ConsensusVerdict("ledger_reject", stage, txid, e.err.to_cbor().hex())
            return ConsensusVerdict("fail_closed", stage, txid, None, e.err.reason)

        try:
            inst.tx_measure_phase1(self.cfg, inst.forget_ledger_tables(is_state), gtx)
        except ApplyTxErrException as e:
            return rejected("txMeasurePhase1", e), None, None
        keys = inst.get_transaction_key_sets(gtx)
        values = self.tables.read(keys)
        st = inst.apply_mempool_diffs(values, keys, is_state)
        try:
            inst.tx_measure_phase2(self.cfg, st, gtx)
        except ApplyTxErrException as e:
            return rejected("txMeasurePhase2", e), None, None
        try:
            st2, vtx = inst.apply_tx(self.cfg, wti, tx_corpus.MEMPOOL_SLOT, gtx, st)
        except ApplyTxErrException as e:
            return rejected("applyTx", e), None, None
        return (
            ConsensusVerdict("accepted", None, txid, None),
            inst.prepend_mempool_diffs(is_state, st2),
            (st, st2, vtx),
        )

    def judge(self, row: Mapping[str, Any], wti: Any = None) -> ConsensusVerdict:
        """One case, ``Intervene`` unless ``wti`` says otherwise."""
        from vibe.cardano.consensus.ledger.supports_mempool import WhetherToIntervene

        w = WhetherToIntervene.INTERVENE if wti is None else wti
        return self.add(self.state_for(row), bytes.fromhex(row["cbor"]), w)[0]

    def post_state_sha256(self, row: Mapping[str, Any]) -> str | None:
        """SHA-256 of the ``NewEpochState`` after the instance's ``applyTx`` of ``row``, the
        whole UTxO stowed in (the anchor's table with the mempool's diffs applied), as the
        oracle's ``digestNes`` encodes it; ``None`` when vibe does not accept it.
        """
        from vibe.cardano.consensus.ledger.supports_mempool import WhetherToIntervene
        from vibe.cardano.consensus.ledger.tables import iter_tables
        from vibe.cardano.ledger.core.state.utxo import UTxO
        from vibe.cardano.ledger.eras.shelley.ledger_state import encode_new_epoch_state
        from vibe.cardano.storage.ledger_db.diff import apply_diff

        v, new_state, _ = self.add(
            self.state_for(row), bytes.fromhex(row["cbor"]), WhetherToIntervene.INTERVENE
        )
        if v.stage != "accepted":
            return None
        utxo = apply_diff(dict(iter_tables(self.tables)), new_state.ticked_shelley_ledger_tables)
        nes = new_state.ticked_shelley_ledger_state
        ls = nes.nes_es.es_l_state
        us = dc.replace(ls.ls_utxo_state, utxos_utxo=UTxO(utxo))
        es = dc.replace(nes.nes_es, es_l_state=dc.replace(ls, ls_utxo_state=us))
        return hashlib.sha256(encode_new_epoch_state(dc.replace(nes, nes_es=es))).hexdigest()


def is_valid_false_rows(rows: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The decodable cases whose is-valid flag is ``False``: where ``DoNotIntervene``
    differs from ``Intervene`` (``tx & isPhase2ValidTxL .~ Phase2Valid``, Eras.hs:257-259).
    """
    from vibe.cardano.binary.decoding import DecoderError

    out = []
    for r in rows:
        try:
            tx = txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
        except DecoderError:
            continue
        if not tx.is_valid:
            out.append(r)
    return out


@cache
def load_do_not_intervene() -> dict[int, dict[int, dict[str, Any]]]:
    """The frozen ``DoNotIntervene`` answers: ``{pv: {n: verdict}}``."""
    out: dict[int, dict[int, dict[str, Any]]] = {}
    for line in gzip.decompress(DO_NOT_INTERVENE.read_bytes()).decode().splitlines():
        if line:
            row = json.loads(line)
            out.setdefault(row["pv"], {})[row["n"]] = row
    return out


def _judge_do_not_intervene(
    oracle: Any, snapshot: Path, rows: Sequence[Mapping[str, Any]], targets: set[int]
) -> list[dict[str, Any]]:
    """``intervene: false`` answers for ``targets``, each against the state Haskell judged
    it on with ``Intervene`` (:func:`vibe.tools.conformance.tx_corpus.judge`).
    """
    config = str((tx_corpus.FIXTURE / "env/configuration.yaml").resolve())
    s0 = oracle.load_snapshot(str(snapshot.resolve()), config)
    t0 = oracle.tick(s0)
    state = t0
    before: dict[int, str] = {}
    threaded = [t0]
    for r in rows:
        if r["family"] == "corpus":
            before[r["index"]] = state
            a = oracle.apply_tx_detailed(state, bytes.fromhex(r["cbor"]))
            if a.accepted:
                state = a.state_id
                threaded.append(state)
    setup = t0
    for r in rows:
        if r["family"] == tx_corpus.SETUP_FAMILY:
            a = oracle.apply_tx_detailed(setup, bytes.fromhex(r["cbor"]))
            if not a.accepted:
                raise ValueError(f"Haskell refuses the setup transaction: {a.era_err_text}")
            setup = a.state_id
            threaded.append(setup)

    def state_of(r: Mapping[str, Any]) -> str:
        key = tx_corpus.state_key(r)
        return setup if key == "setup" else before[key] if isinstance(key, int) else t0

    pick = [r for r in rows if r["n"] in targets]
    got = oracle.request_many(
        [
            {"op": "apply_tx", "state": int(state_of(r)), "cbor": r["cbor"], "intervene": False}
            for r in pick
        ]
    )
    out = []
    drop = list(threaded) + [s0]
    for r, a in zip(pick, got, strict=True):
        v = tx_corpus._verdict(tx_corpus._apply_answer(a))
        if a.get("accepted"):
            drop.append(a["state"])
        out.append({"n": r["n"], "kind": r["kind"], **v})
    oracle.request_many([{"op": "drop_state", "state": int(sid)} for sid in drop])
    return out


def freeze_do_not_intervene(image: str) -> int:
    """Freeze the ``DoNotIntervene`` answers of :func:`is_valid_false_rows` at both PVs."""
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    rows = tx_corpus.load_cases()
    targets = {r["n"] for r in is_valid_false_rows(rows)}
    work = Path(tempfile.mkdtemp(prefix="vibe-m789b-"))
    try:
        snaps = {pv: tx_corpus.derive_snapshot(work, pv) for pv in tx_corpus.PVS}
        out: list[dict[str, Any]] = []
        with SubprocessLedgerOracle(
            image=image, mounts=[str(tx_corpus.FIXTURE.resolve()), str(work.resolve())]
        ) as oracle:
            for pv in tx_corpus.PVS:
                for row in _judge_do_not_intervene(oracle, snaps[pv], rows, targets):
                    out.append({"pv": pv, **row})
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    require_freezable(iid)
    data = tx_corpus.gz(tx_corpus.jsonl(out))
    DO_NOT_INTERVENE.write_bytes(data)
    meta = {
        "module": "m7.8.9b",
        "what": "apply_tx with intervene=false (DoNotIntervene) for every decodable corpus case whose is-valid flag is False, against the state its intervene=true verdict was judged on",
        "oracle": {"image_id": iid, "target": target},
        "corpus_meta_sha256": hashlib.sha256(tx_corpus.META.read_bytes()).hexdigest(),
        "cases_per_pv": len(targets),
        "file": {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)},
    }
    DO_NOT_INTERVENE_META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(out)} DoNotIntervene answers with {iid}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    p.add_argument("--freeze-do-not-intervene", action="store_true", required=True)
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", IMAGE))
    args = p.parse_args(argv)
    return freeze_do_not_intervene(args.image)


if __name__ == "__main__":
    raise SystemExit(main())
