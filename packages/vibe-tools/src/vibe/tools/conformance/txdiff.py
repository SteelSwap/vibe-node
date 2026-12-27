"""The vibe-vs-Haskell transaction differential (module m7.0.9).

The same transaction bytes go to a Haskell 11.2.4 source and to vibe, and
the two verdicts are compared. Every S1 decoder module and S4a rule module
plugs in by deleting the strict-xfail entries its PR turns into passes
(``tests/conformance/differential/tx/``); no rule module edits this file.

Verdict
    Haskell has four outcomes for a transaction, not two
    (:class:`Stage`):

    * ``accepted``: ``MsgAcceptTx``; the mempool holds it under its TxId
      (``txIdTx`` hashes the body's original bytes,
      cardano-ledger-core Cardano/Ledger/Core.hs:671-675);
    * ``ledger_reject``: ``MsgRejectTx`` with the ``ApplyTxErr``: the
      mempool's ``txMeasurePhase1``/``txMeasurePhase2``/``applyTx`` refused
      it (ouroboros-consensus Mempool/Update.hs:209-347; the oracle's
      ``mempool_stage``);
    * ``undecodable``: the GenTx codec fails. Over N2C this is a codec
      failure of the mini-protocol, not a rejection: the mux ends the
      connection and the client sees EOF, with **no** ``MsgRejectTx``
      (ouroboros-consensus-cardano Shelley/Ledger/Mempool.hs:285-290 inside
      ouroboros-network Ouroboros/Network/Block.hs:477-486 and
      Protocol/LocalTxSubmission/Codec.hs; the live 11.2.4 run in
      ``tests/conformance/vectors/ledger/n2c_submit.jsonl``);
    * ``timeout``: the mempool's soft or hard validation timeout
      (Mempool/API.hs:272-300, ``MempoolTimeoutConfig``). The oracle's pure
      ``applyTx`` has none; a live node can.

Sources of Haskell verdicts (:class:`VerdictSource`)
    :class:`OracleVerdicts` replays the m7.0.10 mempool path in the ledger
    oracle: ``load_snapshot`` of the devnet-conway snapshot, ``tick`` to
    ``S + 1`` (Mempool/Impl/Common.hs:338-358), the base corpus applied in
    order with each accepted transaction's state threaded on
    (Update.hs:342-347). A case is judged against the state *before* its
    base transaction, so a mutation is what the mempool would say had it
    arrived just before the base (the oracle's ``apply_tx`` leaves its parent
    state as it was, infra/ledger-oracle Ledger.hs:389-451). The TxId of every
    decodable case is the oracle ``decode`` op's original-bytes hash.
    :class:`FrozenVerdicts` reads verdicts frozen from a pinned image.

vibe's side (:class:`TxVerdictSink`, each also a
:class:`~vibe.tools.oracle.types.VibeTxSink`)
    :class:`DecodeOnlySink` (the Conway ``Tx`` decoder),
    :class:`LibraryMempoolSink` (the ledger's ``MEMPOOL`` entry point),
    :class:`MempoolImplSink` (the consensus mempool, failing closed as the
    node's will until M7.8.9) and :class:`N2CSink` (the node's wired
    LocalTxSubmission run, in process; m7.8.10b).

Comparison (:func:`compare`)
    The stage first. Then an accepted case's TxId, and a rejection's
    ``ApplyTxErr``: byte-equal when both sides have the N2C bytes, else the
    Haskell constructor class (:func:`failure_classes`, parsed from the
    ``Show`` text; brittle on purpose to be short-lived). The library sink has
    the bytes since M7.4.21 (``ApplyTxError.to_cbor``). An undecodable case
    compares the stage only: nothing goes on the wire but the closed
    connection. A sink's ``scope`` narrows this: ``decode`` compares
    decodability and the TxId, ``n2c`` everything but the TxId (``MsgAcceptTx``
    carries none).

Usage (needs a pinned oracle image, infra/ledger-oracle/README.md)::

    python -m vibe.tools.conformance.txdiff --freeze   # record the mutation corpus
    python -m vibe.tools.conformance.txdiff --check    # replay it, compare
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol, runtime_checkable

from vibe.tools.conformance import mutations
from vibe.tools.oracle.types import ApplyTxResult

__all__ = [
    "CONWAY_INDEX",
    "CORPUS",
    "FROZEN",
    "PER_KIND",
    "SEED",
    "DecodeOnlySink",
    "DiffReport",
    "Disagreement",
    "FrozenVerdicts",
    "LibraryMempoolSink",
    "MempoolImplSink",
    "N2CSink",
    "OracleVerdicts",
    "Stage",
    "TxCase",
    "TxVerdictSink",
    "Verdict",
    "VerdictSource",
    "build_cases",
    "compare",
    "corpus_cases",
    "decoder_error_class",
    "failure_classes",
    "gentx",
    "in_process_n2c_transport",
    "main",
    "msg_submit_tx",
    "run",
]

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/ledger"
FIXTURE = VECTORS / "devnet-conway"
CORPUS = VECTORS / "apply_tx.jsonl"
CORPUS_META = VECTORS / "apply_tx.meta.json"
FROZEN = REPO / "tests/conformance/differential/tx/vectors"
FROZEN_ROWS = FROZEN / "mutations.jsonl.gz"
FROZEN_META = FROZEN / "mutations.meta.json"

#: The corpus seed and size: every case is a function of these
#: (:func:`vibe.tools.conformance.mutations.case_rng`).
SEED = 9
PER_KIND = 12
#: Conway's index in ``CardanoEras`` (Ouroboros/Consensus/Cardano/Block.hs:245-258).
CONWAY_INDEX = 6
#: Conway's ``eraProtVerLow``: the version the node decodes a GenTx at
#: (Shelley/Ledger/Mempool.hs:285-290; cardano-ledger-core Core/Era.hs:232-233).
CONWAY_DECODE_VERSION = 9


class Stage(StrEnum):
    """The four outcomes of submitting a transaction (module docstring)."""

    ACCEPTED = "accepted"
    LEDGER_REJECT = "ledger_reject"
    UNDECODABLE = "undecodable"
    TIMEOUT = "timeout"


@dataclass(frozen=True, slots=True)
class TxCase:
    """One transaction of the differential.

    ``kind`` is a :data:`~vibe.tools.conformance.mutations.MUTATIONS` key, or
    ``corpus_<kind>`` for an unmutated m7.0.10 transaction. ``base_n`` is
    the corpus transaction it was made from (its own ``n`` for a corpus
    case): the case is judged against the mempool state just before it.
    ``pv`` is the ledger's protocol version (the snapshot's ``ppProtocolVersion``).
    """

    n: int
    kind: str
    seed: int
    base_n: int
    cbor: bytes
    era: str = "conway"
    pv: tuple[int, int] = (10, 0)


@dataclass(frozen=True, slots=True)
class Verdict:
    """What one side said about one transaction.

    ``txid`` is the accepted TxId, or for a decodable rejection the TxId of
    its bytes when the side knows it. ``err_cbor`` is the ``ApplyTxErr`` as
    LocalTxSubmission sends it (``encodeNodeToClient`` at
    ``CardanoNodeToClientVersion19``: ``[[era index, ApplyTxError]]``).
    ``err_class`` is the Haskell constructor class (:func:`failure_classes`,
    :func:`decoder_error_class`). ``mempool_stage`` is the Haskell mempool
    step that refused it (``decode``, ``txMeasurePhase1``,
    ``txMeasurePhase2``, ``applyTx``). ``elapsed_ns`` is the timing column
    (never compared, never frozen: a clock is not deterministic).
    """

    stage: Stage
    txid: bytes | None = None
    err_cbor: bytes | None = None
    err_class: tuple[str, ...] | None = None
    err_text: str | None = None
    mempool_stage: str | None = None
    elapsed_ns: int | None = None

    def result(self) -> ApplyTxResult:
        """The :class:`~vibe.tools.oracle.types.ApplyTxResult` of the contract."""
        return ApplyTxResult(self.stage is Stage.ACCEPTED, self.txid, self.err_cbor, self.err_text)

    def to_json(self) -> dict[str, Any]:
        """The frozen form (no timing)."""
        return {
            "stage": str(self.stage),
            "txid": self.txid.hex() if self.txid else None,
            "err_cbor": self.err_cbor.hex() if self.err_cbor else None,
            "err_class": list(self.err_class) if self.err_class is not None else None,
            "err_text": self.err_text,
            "mempool_stage": self.mempool_stage,
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Verdict:
        """Inverse of :meth:`to_json`."""
        return cls(
            stage=Stage(d["stage"]),
            txid=bytes.fromhex(d["txid"]) if d.get("txid") else None,
            err_cbor=bytes.fromhex(d["err_cbor"]) if d.get("err_cbor") else None,
            err_class=tuple(d["err_class"]) if d.get("err_class") is not None else None,
            err_text=d.get("err_text"),
            mempool_stage=d.get("mempool_stage"),
        )


# ---------------------------------------------------------------------------
# Haskell error classes from Show text
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|:\||[()\[\]{},]|[^\s()\[\]{},"]+')


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text)


def _groups(tokens: list[str], i: int) -> tuple[list[str], int]:
    """The tokens of the bracketed group opening at ``tokens[i]``, and the index after it."""
    depth, j = 0, i
    while True:
        t = tokens[j]
        if t in "([{":
            depth += 1
        elif t in ")]}":
            depth -= 1
            if depth == 0:
                return tokens[i + 1 : j], j + 1
        j += 1


def _split_top(tokens: list[str], sep: str) -> list[list[str]]:
    parts: list[list[str]] = [[]]
    depth = 0
    for t in tokens:
        if t in "([{":
            depth += 1
        elif t in ")]}":
            depth -= 1
        if depth == 0 and t == sep:
            parts.append([])
        else:
            parts[-1].append(t)
    return parts


def _strip_parens(tokens: list[str]) -> list[str]:
    while tokens and tokens[0] == "(":
        inner, end = _groups(tokens, 0)
        if end != len(tokens):
            break
        tokens = inner
    return tokens


def _path(tokens: list[str]) -> str:
    """``A (B (C x) y)`` -> ``A.B.C``: descend while the constructor embeds a sub-rule's failure.

    The STS embeddings are the constructors named ``...Failure``
    (``ConwayUtxowFailure``, ``UtxoFailure``, ``UtxosFailure``,
    ``ConwayCertsFailure``...; Cardano/Ledger/Conway/Rules/*.hs ``Embed``
    instances), each with the sub-rule's failure as its one argument.
    """
    out: list[str] = []
    tokens = _strip_parens(tokens)
    while tokens:
        out.append(tokens[0])
        if not tokens[0].endswith("Failure") or len(tokens) < 2:
            break
        nxt = tokens[1:]
        if nxt[0] == "(":
            inner, _ = _groups(nxt, 0)
            tokens = inner
        elif nxt[0][:1].isupper():
            tokens = nxt
        else:
            break
    return ".".join(out)


def failure_classes(show_text: str) -> tuple[str, ...]:
    """The constructor class of every failure in an ``ApplyTxError``'s ``show`` text.

    ``ConwayApplyTxError (f1 :| [f2, ...])`` (cardano-ledger-conway
    Cardano/Ledger/Conway.hs:48-57, a derived ``Show`` of the ``NonEmpty``)
    gives one dotted path per failure, in order, e.g.
    ``ConwayUtxowFailure.UtxoFailure.WrongNetworkInTxBody``.
    """
    toks = _tokens(show_text)
    if not toks:
        return ()
    if toks[0] == "ConwayApplyTxError":
        toks = toks[1:]
    toks = _strip_parens(toks)
    head_tail = _split_top(toks, ":|")
    classes = [_path(head_tail[0])]
    if len(head_tail) > 1:
        rest = _strip_parens(head_tail[1])
        if rest and rest[0] == "[":
            inner, _ = _groups(rest, 0)
            classes += [_path(p) for p in _split_top(inner, ",") if p]
    return tuple(classes)


def decoder_error_class(show_text: str) -> tuple[str, ...]:
    """The ``DecoderError`` constructor of a decode failure's ``show`` text.

    cardano-binary Cardano/Binary/FromCBOR.hs:105-116
    (``DecoderErrorDeserialiseFailure``, ``DecoderErrorLeftover``, ...).
    """
    toks = _tokens(show_text)
    return (toks[0],) if toks else ()


# ---------------------------------------------------------------------------
# Wire frames
# ---------------------------------------------------------------------------


def gentx(tx: bytes) -> bytes:
    """A Conway GenTx as the N2C codec sends it: ``[6, #6.24(tx)]``.

    ``encodeNS`` (HardFork/Combinator/AcrossEras.hs:128-138) around the
    Shelley-based ``wrapCBORinCBOR toCBOR tx`` (Shelley/Ledger/Mempool.hs:280-283).
    """
    return (
        b"\x82"
        + mutations.cbor_head(0, CONWAY_INDEX)
        + b"\xd8\x18"
        + mutations.cbor_head(2, len(tx))
        + tx
    )


def msg_submit_tx(tx: bytes) -> bytes:
    """``MsgSubmitTx`` ``[0, gentx]`` (LocalTxSubmission/Codec.hs:112-115)."""
    return b"\x82\x00" + gentx(tx)


def apply_tx_err(era_local: bytes) -> bytes:
    """The N2C ``ApplyTxErr`` of a Conway ``ApplyTxError``: ``[[6, err]]``.

    ``encodeEitherMismatch``'s one-element list (HardFork/Combinator/
    Serialisation/Common.hs:540-550) around ``encodeNS``'s ``[era, x]``.
    """
    return b"\x81\x82" + mutations.cbor_head(0, CONWAY_INDEX) + era_local


# ---------------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------------


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """The rows of a (possibly gzipped) JSON-lines file."""
    raw = path.read_bytes()
    if path.suffix == ".gz":
        raw = gzip.decompress(raw)
    return [json.loads(x) for x in raw.decode().splitlines() if x]


def corpus_rows() -> list[dict[str, Any]]:
    """The m7.0.10 corpus, in submission order."""
    return read_jsonl(CORPUS)


def mutation_context() -> mutations.MutationContext:
    """The devnet-conway ledger's slot, size limit and network (apply_tx.meta.json, genesis)."""
    meta = json.loads(CORPUS_META.read_text())
    g = json.loads((FIXTURE / "env/shelley-genesis.json").read_text())
    return mutations.MutationContext(
        mempool_slot=meta["mempool_start"]["slot"],
        max_tx_size=g["protocolParams"]["maxTxSize"],
        network_id=0 if g["networkId"] == "Testnet" else 1,
    )


def build_cases(
    rows: Sequence[Mapping[str, Any]],
    *,
    seed: int = SEED,
    per_kind: int = PER_KIND,
    ctx: mutations.MutationContext | None = None,
    kinds: Iterable[str] = mutations.MUTATIONS,
) -> list[TxCase]:
    """The mutation corpus: ``per_kind`` accepted base transactions per kind, mutated.

    Bases are the corpus transactions Haskell accepted, a seeded sample per
    kind (:func:`~vibe.tools.conformance.mutations.select_bases`). Deterministic in ``seed``.
    """
    ctx = ctx or mutation_context()
    by_n = {r["n"]: r for r in rows}
    accepted = [r["n"] for r in rows if r["accepted"]]
    cases: list[TxCase] = []
    for kind in kinds:
        for i, base in enumerate(mutations.select_bases(accepted, seed, kind, per_kind)):
            raw = bytes.fromhex(by_n[base]["cbor"])
            out = mutations.mutate(raw, kind, mutations.case_rng(seed, kind, i), ctx)
            cases.append(TxCase(len(cases), kind, seed, base, out))
    return cases


def corpus_cases(rows: Sequence[Mapping[str, Any]]) -> list[tuple[TxCase, Verdict]]:
    """The unmutated corpus as cases, with the verdicts both Haskell sources agreed on."""
    out = []
    for r in rows:
        case = TxCase(r["n"], f"corpus_{r['kind']}", 0, r["n"], bytes.fromhex(r["cbor"]))
        if r["accepted"]:
            v = Verdict(Stage.ACCEPTED, txid=bytes.fromhex(r["txid"]))
        elif r["stage"] == "decode":
            v = Verdict(
                Stage.UNDECODABLE,
                err_class=decoder_error_class(r["err_text"]),
                err_text=r["err_text"],
                mempool_stage="decode",
            )
        else:
            v = Verdict(
                Stage.LEDGER_REJECT,
                err_cbor=bytes.fromhex(r["err_cbor"]),
                err_class=failure_classes(r["err_text"]),
                err_text=r["err_text"],
                mempool_stage=r["stage"],
            )
        out.append((case, v))
    return out


# ---------------------------------------------------------------------------
# Haskell verdict sources
# ---------------------------------------------------------------------------


@runtime_checkable
class VerdictSource(Protocol):
    """A source of Haskell verdicts."""

    def verdict(self, case: TxCase) -> Verdict:
        """Haskell's verdict on ``case``."""
        ...


class OracleVerdicts:
    """Haskell verdicts from the ledger oracle (module docstring, "Sources").

    Also answers :meth:`gentx_decodes`: ``decodeNodeToClient`` of the GenTx
    at ``CardanoNodeToClientVersion19`` (the oracle's ``n2c-gentx`` kind),
    the codec a live node runs before its mempool sees anything.
    """

    def __init__(self, oracle: Any, rows: Sequence[Mapping[str, Any]] | None = None) -> None:
        self.oracle = oracle
        rows = list(rows if rows is not None else corpus_rows())
        chain = json.loads((FIXTURE / "chain.json").read_text())
        snap = FIXTURE / "snapshot" / chain["snapshot"]
        config = FIXTURE / "env" / "configuration.yaml"
        state = oracle.tick(oracle.load_snapshot(str(snap.resolve()), str(config.resolve())))
        self.pre: dict[int, str] = {}
        for r in rows:
            self.pre[r["n"]] = state
            a = oracle.apply_tx_detailed(state, bytes.fromhex(r["cbor"]))
            if a.accepted != r["accepted"]:
                raise RuntimeError(f"corpus tx {r['n']}: the oracle no longer agrees")
            if a.accepted:
                state = a.state_id
        self.final = oracle.digests_detailed(state)

    def verdict(self, case: TxCase) -> Verdict:
        """``apply_tx`` against the state before the base, and the ``decode`` TxId."""
        a = self.oracle.apply_tx_detailed(self.pre[case.base_n], case.cbor)
        if a.accepted:
            return Verdict(Stage.ACCEPTED, txid=a.txid)
        if a.stage == "decode":
            return Verdict(
                Stage.UNDECODABLE,
                err_class=decoder_error_class(a.err_text or ""),
                err_text=a.err_text,
                mempool_stage="decode",
            )
        d = self.oracle.decode_detailed("tx", case.cbor, era=case.era)
        return Verdict(
            Stage.LEDGER_REJECT,
            txid=d.hash if d.ok else None,
            err_cbor=a.err_cbor,
            err_class=failure_classes(a.era_err_text or ""),
            err_text=a.era_err_text,
            mempool_stage=a.stage,
        )

    def gentx_decodes(self, case: TxCase) -> bool:
        """Whether the N2C GenTx codec takes the case's bytes."""
        return bool(self.oracle.decode_detailed("n2c-gentx", gentx(case.cbor)).ok)


class FrozenVerdicts:
    """Haskell verdicts frozen from a pinned oracle image (``mutations.jsonl.gz``)."""

    def __init__(self, path: Path = FROZEN_ROWS) -> None:
        self.rows = read_jsonl(path)
        self.cases = [
            TxCase(
                r["n"],
                r["kind"],
                r["seed"],
                r["base_n"],
                bytes.fromhex(r["cbor"]),
                r["era"],
                tuple(r["pv"]),  # type: ignore[arg-type]
            )
            for r in self.rows
        ]
        self._by_n = {r["n"]: Verdict.from_json(r["haskell"]) for r in self.rows}

    def verdict(self, case: TxCase) -> Verdict:
        """The frozen verdict of case ``case.n``."""
        return self._by_n[case.n]


class CorpusVerdicts:
    """The m7.0.10 corpus verdicts (``apply_tx.jsonl``, live node and oracle agreed)."""

    def __init__(self, rows: Sequence[Mapping[str, Any]] | None = None) -> None:
        pairs = corpus_cases(rows if rows is not None else corpus_rows())
        self.cases = [c for c, _ in pairs]
        self._by_n = {c.n: v for c, v in pairs}

    def verdict(self, case: TxCase) -> Verdict:
        """The agreed verdict of corpus transaction ``case.n``."""
        return self._by_n[case.n]


# ---------------------------------------------------------------------------
# vibe's sinks
# ---------------------------------------------------------------------------


@runtime_checkable
class TxVerdictSink(Protocol):
    """vibe's side of the differential.

    ``scope`` is what the sink can be compared on: ``"decode"``
    (decodability and TxId), ``"ledger"`` (stage, TxId, ``ApplyTxErr``) or
    ``"n2c"`` (stage and ``ApplyTxErr``). :meth:`applies` says which
    Haskell verdicts the sink can be held to: the mempool and the ledger
    never see what the codec stops, and the ledger's ``MEMPOOL`` rule never
    sees what the mempool's ``txMeasure`` stops. :meth:`prepare` brings the
    sink to the state before every base transaction; :meth:`judge` is one
    case.
    """

    name: str
    scope: str

    def applies(self, haskell: Verdict) -> bool:
        """Whether a case with this Haskell verdict reaches the code the sink runs."""
        ...

    def prepare(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Thread the base corpus, as the Haskell source did."""
        ...

    def judge(self, case: TxCase) -> Verdict:
        """The sink's verdict on ``case``."""
        ...


def _decode_conway_tx(cbor: bytes) -> Any:
    """``decodeFullAnnotator`` of a Conway ``Tx`` at ``eraProtVerLow`` (Decoding.hs:171-179)."""
    from vibe.cardano.binary.decoding import Version, decode_full_decoder
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    return decode_full_decoder(Version(CONWAY_DECODE_VERSION), "Tx", decode_conway_tx, cbor)


def _undecodable(e: Exception) -> Verdict:
    return Verdict(Stage.UNDECODABLE, err_class=(type(e).__name__,), err_text=str(e))


class DecodeOnlySink:
    """The Conway ``Tx`` decoder alone: is it decodable, and under which TxId.

    ``ACCEPTED`` here means "decodes"; the scope is ``decode``. Owners: the
    S1 decoders (m7.1.11 the transaction and body, m7.1.10 the witnesses,
    m7.1.8 outputs, m7.1.9 certificates).
    """

    name = "decode"
    scope = "decode"

    def applies(self, haskell: Verdict) -> bool:
        """Every case reaches the decoder."""
        return True

    def prepare(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Nothing to thread."""

    def judge(self, case: TxCase) -> Verdict:
        """Decode; a ``DecoderError`` is ``undecodable``."""
        from vibe.cardano.binary.decoding import DecoderError

        try:
            tx = _decode_conway_tx(case.cbor)
        except DecoderError as e:
            return _undecodable(e)
        return Verdict(Stage.ACCEPTED, txid=bytes(tx.tx_id()))

    def submit(self, tx_cbor: bytes) -> ApplyTxResult:
        """:class:`~vibe.tools.oracle.types.VibeTxSink`: the decode verdict alone."""
        return self.judge(TxCase(-1, "submit", 0, -1, tx_cbor)).result()


#: The ledger tip of the devnet states the apply_tx vectors and the gate corpus judge on
#: (their mempool slot is the tip's successor, 1350).
DEVNET_LEDGER_TIP = 1349


def devnet_summary(ledger_tip: int | None = DEVNET_LEDGER_TIP) -> Any:
    """The HFC ``Summary`` of a devnet state at ``ledger_tip``.

    ``summarize tip shape transitions`` (ouroboros-consensus HardFork/History/Summary.hs):
    Byron's ``byronEraParams``
    then the six Shelley-based eras' ``shelleyEraParams`` from the fixture's genesis files,
    every transition at epoch 0 (the devnet runs Conway from slot 0). The last era ends a
    safe zone (``3k/f``, 300 slots) past the tip, rounded up to an epoch boundary: slot
    2000 for the tip 1349, as Haskell's own ``devnet-1349`` summary says
    (tests/conformance/vectors/consensus/hfc-summary). A slot past it raises
    ``PastHorizonException``.
    """
    from vibe.cardano.consensus.byron.ledger import byron_era_params
    from vibe.cardano.consensus.hardfork.history.summary import Shape, Transitions, summarize
    from vibe.cardano.consensus.shelley.ledger import shelley_era_params
    from vibe.cardano.ledger.core import _aeson
    from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json

    env = FIXTURE / "env"
    byron = json.loads((env / "byron-genesis.json").read_text())
    shelley = shelley_genesis_from_json(_aeson.loads((env / "shelley-genesis.json").read_bytes()))
    eras = (
        byron_era_params(
            SimpleNamespace(
                k=byron["protocolConsts"]["k"],
                slot_duration_ms=int(byron["blockVersionData"]["slotDuration"]),
            )
        ),
        *(shelley_era_params(shelley, i) for i in range(1, 7)),
    )
    return summarize(ledger_tip, Shape(eras), Transitions((0,) * 6))


def devnet_epoch_info(ledger_tip: int | None = DEVNET_LEDGER_TIP) -> Any:
    """``summaryToEpochInfo`` (HardFork/History/EpochInfo.hs:22-23) of :func:`devnet_summary`:
    the ``EpochInfo`` the HFC gives the ledger. A slot past the horizon raises
    ``PastHorizonException``, so a Plutus validity bound past it fails as
    ``TimeTranslationPastHorizon`` (Alonzo Plutus/TxInfo.hs:230, 273-274), as in the node.
    """
    from vibe.cardano.consensus.hardfork.history.epoch_info import summary_to_epoch_info

    return summary_to_epoch_info(devnet_summary(ledger_tip))


def devnet_globals(ledger_tip: int | None = DEVNET_LEDGER_TIP) -> Any:
    """``mkShelleyGlobals`` of the fixture's Shelley genesis (Genesis.hs:768-791) with the
    epoch info the node's ledger has: the HFC summary's at ``ledger_tip``
    (:func:`devnet_epoch_info`), as ``completeLedgerConfig'`` puts it into the era's
    ``Globals`` (ouroboros-consensus HardFork/Combinator/Basics.hs:217-225; vibe
    ``complete_ledger_config``). A fixed epoch info would have no horizon and translate a
    Plutus bound Haskell refuses (M7.4.21, found in wave V).
    """
    from vibe.cardano.ledger.core.base_types import (
        Network,
        PositiveUnitInterval,
        mk_active_slot_coeff,
        mk_shelley_globals,
    )

    g = json.loads((FIXTURE / "env/shelley-genesis.json").read_text())
    asc = PositiveUnitInterval.bound_rational(Fraction(str(g["activeSlotsCoeff"])))
    assert asc is not None
    source = SimpleNamespace(
        sg_security_param=g["securityParam"],
        sg_active_slot_coeff=mk_active_slot_coeff(asc),
        sg_slots_per_kes_period=g["slotsPerKESPeriod"],
        sg_max_kes_evolutions=g["maxKESEvolutions"],
        sg_update_quorum=g["updateQuorum"],
        sg_max_lovelace_supply=g["maxLovelaceSupply"],
        sg_network_id=Network.TESTNET if g["networkId"] == "Testnet" else Network.MAINNET,
        sg_system_start=datetime.fromisoformat(g["systemStart"]),
    )
    return mk_shelley_globals(source, epoch_info=devnet_epoch_info(ledger_tip))


class LibraryMempoolSink:
    """The ledger's ``MEMPOOL`` entry point, threaded like the node's mempool.

    Starting state: the ticked ``NewEpochState`` at ``S + 1``
    (``mkMempoolEnv``/``mkMempoolState``, Shelley/API/Mempool.hs:363-385);
    each accepted base feeds the next (Update.hs:342-347). The entry point is
    M7.4.21's ``apply_tx_with_full_validation``.
    The consensus steps around ``applyTx`` (``txMeasurePhase1``'s size
    check) are not here; they are the mempool's (:class:`MempoolImplSink`).
    """

    name = "library"
    scope = "ledger"

    def applies(self, haskell: Verdict) -> bool:
        """Cases that reach Haskell's ``applyTx``: decodable, past ``txMeasurePhase1/2``."""
        return haskell.stage is Stage.ACCEPTED or haskell.mempool_stage == "applyTx"

    def __init__(self) -> None:
        self.globals: Any = None
        self.env: Any = None
        self.pre: dict[int, Any] = {}
        self.state: Any = None

    def prepare(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Decode the starting state and thread the corpus's accepted transactions."""
        from vibe.cardano.ledger.api import mempool
        from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

        start = json.loads(CORPUS_META.read_text())["mempool_start"]
        nes = decode_new_epoch_state(bytes.fromhex(start["nes_cbor"]))
        self.env = mempool.mk_mempool_env(nes, start["slot"])
        self.state = mempool.mk_mempool_state(nes)
        self.globals = devnet_globals()
        for r in rows:
            self.pre[r["n"]] = self.state
            if r["accepted"]:
                got = mempool.apply_tx_with_full_validation(
                    self.globals, self.env, self.state, _decode_conway_tx(bytes.fromhex(r["cbor"]))
                )
                if isinstance(got, mempool.ApplyTxError):
                    raise AssertionError(f"corpus tx {r['n']}: vibe rejects what Haskell accepted")
                self.state = got[0]

    def _apply(self, state: Any, cbor: bytes) -> Verdict:
        from vibe.cardano.binary.decoding import DecoderError
        from vibe.cardano.ledger.api import mempool

        try:
            tx = _decode_conway_tx(cbor)
        except DecoderError as e:
            return _undecodable(e)
        got = mempool.apply_tx_with_full_validation(self.globals, self.env, state, tx)
        if isinstance(got, mempool.ApplyTxError):
            return Verdict(
                Stage.LEDGER_REJECT, txid=bytes(tx.tx_id()), err_cbor=apply_tx_err(got.to_cbor())
            )
        return Verdict(Stage.ACCEPTED, txid=bytes(tx.tx_id()))

    def judge(self, case: TxCase) -> Verdict:
        """Apply against the state before the base."""
        return self._apply(self.pre[case.base_n], case.cbor)

    def submit(self, tx_cbor: bytes) -> ApplyTxResult:
        """:class:`~vibe.tools.oracle.types.VibeTxSink`: against the threaded state."""
        return self._apply(self.state, tx_cbor).result()


@dataclass(frozen=True, slots=True)
class FailClosed:
    """The fail-closed mempool's error: every transaction is rejected until M7.8.9.

    Elder's decision of 2026-12-25 (docs/specs/gaps/mempool.md): the M7
    mempool, once opened in the node, rejects every transaction until the
    Cardano ``LedgerSupportsMempool`` instance (M7.8.9, VNODE-573) lands.
    Not a Haskell type: Haskell never fails closed, so every Haskell
    acceptance is a divergence here, owned by M7.8.9.
    """

    reason: str = "the M7 mempool fails closed until M7.8.9 (VNODE-573)"


@dataclass(frozen=True, slots=True)
class _GenTx:
    cbor: bytes
    tx: Any


def _fail_closed_instances() -> Any:
    """The mempool's instances with an ``applyTx`` that rejects everything.

    A stand-in for M7.8.7c's node adapter (not on main yet): the table
    plumbing is the mock ledger's (``vibe.cardano.testing.mock_ledger``), the
    transaction has no inputs to read, its measure is its byte size, the
    block capacity is the devnet's ``maxBlockBodySize`` (the mempool holds
    twice that, ``computeMempoolCapacity``, Mempool/Capacity.hs; with the
    mock's 512 bytes a corpus fan-out transaction would wait for room
    forever, as ``addTx`` does in Haskell), and ``applyTx`` raises
    ``ApplyTxErrException(FailClosed())``. When M7.8.7c lands, the sink uses
    its adapter instead.
    """
    from vibe.cardano.consensus.ledger.supports_mempool import (
        ApplyTxErrException,
        ByteSize32,
        TrivialTxMeasurePhase2,
        TxMeasure,
    )
    from vibe.cardano.testing import mock_ledger as m

    g = json.loads((FIXTURE / "env/shelley-genesis.json").read_text())
    block_capacity = g["protocolParams"]["maxBlockBodySize"]

    class FailClosedInstances(m.SimpleBlockMempool):
        def apply_tx(self, cfg: Any, wti: Any, slot: int, tx: Any, st: Any) -> Any:
            raise ApplyTxErrException(FailClosed())

        def get_transaction_key_sets(self, tx: Any) -> frozenset:
            return frozenset()

        def tx_measure_phase1(self, cfg: Any, st: Any, tx: Any) -> Any:
            return ByteSize32(len(tx.cbor))

        def tx_wire_size(self, tx: Any) -> int:
            return len(tx.cbor)

        def block_capacity_tx_measure(self, cfg: Any, st: Any) -> Any:
            return TxMeasure(ByteSize32(block_capacity), TrivialTxMeasurePhase2())

        def tx_id(self, tx: Any) -> bytes:
            return bytes(tx.tx.tx_id())

    return FailClosedInstances()


class MempoolImplSink:
    """The consensus mempool (``MempoolImpl``, m7.8.7a) with the fail-closed ledger.

    ``addTx`` on behalf of a local client (``AddTxForLocalClient``,
    Mempool/API.hs), after vibe's GenTx decode. Owner: m7.8.9. Never an
    accept-all: the ledger is :func:`_fail_closed_instances`.
    """

    name = "mempool"
    scope = "ledger"

    def applies(self, haskell: Verdict) -> bool:
        """Cases that reach Haskell's mempool: the decodable ones."""
        return haskell.stage is not Stage.UNDECODABLE

    def __init__(self, decode: Callable[[bytes], Any] = _decode_conway_tx) -> None:
        self.decode = decode
        self.mempool: Any = None

    def prepare(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """Open the mempool (no sync thread) over the mock LedgerDB with the fail-closed instances."""
        from vibe.cardano.mempool.api import NoMempoolCapacityBytesOverride
        from vibe.cardano.mempool.init import open_mempool_without_sync_thread
        from vibe.cardano.mempool.internal_state import MempoolClock
        from vibe.cardano.testing import mock_ledger as m
        from vibe.core.stm import TVar

        clock = m.SimClock()
        self.mempool = open_mempool_without_sync_thread(
            _fail_closed_instances(),
            m.mock_ledger_interface(TVar(m.test_init_ledger())),
            m.MockConfig(),
            NoMempoolCapacityBytesOverride(),
            None,
            lambda _event: None,
            MempoolClock(clock.get_monotonic_time, clock.thread_delay),
        )

    def judge(self, case: TxCase) -> Verdict:
        """Decode, then ``addTx``."""
        from vibe.cardano.binary.decoding import DecoderError
        from vibe.cardano.mempool.api import AddTxOnBehalfOf, MempoolTxRejected

        try:
            tx = self.decode(case.cbor)
        except DecoderError as e:
            return _undecodable(e)
        res = self.mempool.add_tx(AddTxOnBehalfOf.ADD_TX_FOR_LOCAL_CLIENT, _GenTx(case.cbor, tx))
        txid = bytes(tx.tx_id())
        if isinstance(res, MempoolTxRejected):
            cls = (type(res.err).__name__,)
            return Verdict(Stage.LEDGER_REJECT, txid=txid, err_class=cls, err_text=repr(res.err))
        return Verdict(Stage.ACCEPTED, txid=txid)

    def submit(self, tx_cbor: bytes) -> ApplyTxResult:
        """:class:`~vibe.tools.oracle.types.VibeTxSink`."""
        return self.judge(TxCase(-1, "submit", 0, -1, tx_cbor)).result()


def in_process_n2c_transport() -> Callable[[bytes], bytes | None]:
    """A transport for :class:`N2CSink`: the node's wired LocalTxSubmission run, in this process.

    Each frame gets a fresh connection, as the live 11.2.4 run used
    (``n2c_submit.jsonl``): a fresh node mempool (``open_node_mempool``, fail
    closed until M7.8.9) in a fresh registry, an in-memory channel pair, and
    ``vibe.cardano.node.inbound_server.run_local_tx_submission_server``
    (``aTxSubmissionServer``, ouroboros-consensus-diffusion
    Ouroboros/Consensus/Network/NodeToClient.hs:455-465) on the server end.
    The frame is sent, and the first of two things decides the answer:

    * one reply message, framed in ``StBusy`` with the codec's prefix check:
      its bytes are returned;
    * the run ending first. A ``DecoderFailure`` returns ``None``: the mux
      closes the connection (Driver/Simple.hs:158-170), Haskell's answer to an
      undecodable ``GenTx``. **Any other exception is re-raised** (the m7.1.13
      ``GenTx`` stub's ``NotImplementedError``, the fail-closed mempool's
      ``MempoolFailClosedNoReply``, a bug), so a case cannot agree with
      Haskell only because every connection closes.

    The handshake is not run: the frames are mini-protocol 6 messages, and the
    listener's handshake is checked against its own capture
    (``tests/conformance/vectors/network/n2c_handshake.jsonl``).
    """
    import asyncio

    async def one(frame: bytes) -> bytes | None:
        from vibe.cardano.mempool import node_ledger
        from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
        from vibe.cardano.network.node_to_client.local_tx_submission.codec import (
            local_tx_submission_prefix_check,
        )
        from vibe.cardano.node import inbound_server
        from vibe.core.protocols.limits import DecoderFailure
        from vibe.core.protocols.runner import ChannelReader
        from vibe.core.resource_registry import with_registry

        class End:
            """One end of an in-memory channel: ``send`` to ``out``, ``recv`` from ``inn``."""

            def __init__(self, out: asyncio.Queue[bytes], inn: asyncio.Queue[bytes]) -> None:
                self.out, self.inn = out, inn

            async def send(self, data: bytes) -> None:
                await self.out.put(data)

            async def recv(self) -> bytes | None:
                return await self.inn.get()

        c2s: asyncio.Queue[bytes] = asyncio.Queue()
        s2c: asyncio.Queue[bytes] = asyncio.Queue()
        client, server = End(c2s, s2c), End(s2c, c2s)
        with with_registry() as registry:
            mempool, _ = node_ledger.open_node_mempool(registry)
            run = asyncio.ensure_future(
                inbound_server.run_local_tx_submission_server(server, mempool)
            )
            reader = ChannelReader(client, prefix_check=local_tx_submission_prefix_check)
            reply = asyncio.ensure_future(reader.read(lts.StBusy))
            try:
                await client.send(frame)
                await asyncio.wait({run, reply}, return_when=asyncio.FIRST_COMPLETED)
                if reply.done():
                    return reply.result()
                try:
                    run.result()
                except DecoderFailure:
                    return None
                raise RuntimeError("the LocalTxSubmission run returned without a reply")
            finally:
                for task in (run, reply):
                    task.cancel()
                await asyncio.gather(run, reply, return_exceptions=True)

    def transport(frame: bytes) -> bytes | None:
        return asyncio.run(one(frame))

    return transport


class N2CSink:
    """vibe's LocalTxSubmission server, one fresh connection per case.

    ``transport(frame)`` sends one ``MsgSubmitTx`` (:func:`msg_submit_tx`)
    and returns the reply message's bytes, or ``None`` when the server closed
    the connection (Haskell's answer to an undecodable GenTx). The default is
    :func:`in_process_n2c_transport`, the node's wired run (m7.8.10b); a live
    transport would send it after the ``NodeToClientV_23`` handshake.
    ``MsgAcceptTx`` carries no TxId: the scope is ``n2c``.
    """

    name = "n2c"
    scope = "n2c"

    def applies(self, haskell: Verdict) -> bool:
        """Every case: the server must close the connection on what it cannot decode."""
        return True

    def __init__(self, transport: Callable[[bytes], bytes | None] | None = None) -> None:
        self.transport = in_process_n2c_transport() if transport is None else transport

    def prepare(self, rows: Sequence[Mapping[str, Any]]) -> None:
        """A live server would be brought to the base's state by submitting the corpus first."""

    def judge(self, case: TxCase) -> Verdict:
        """Send the frame; read ``[1]``, ``[2, err]`` or a closed connection."""
        reply = self.transport(msg_submit_tx(case.cbor))
        if reply is None:
            return Verdict(Stage.UNDECODABLE)
        if reply == b"\x81\x01":
            return Verdict(Stage.ACCEPTED)
        top = mutations.parse(reply)
        if top.major == 4 and len(top.children) == 2 and top.children[0].arg == 2:
            return Verdict(Stage.LEDGER_REJECT, err_cbor=mutations.encode(top.children[1]))
        raise ValueError(f"not a LocalTxSubmission reply: {reply.hex()}")

    def submit(self, tx_cbor: bytes) -> ApplyTxResult:
        """:class:`~vibe.tools.oracle.types.VibeTxSink`."""
        return self.judge(TxCase(-1, "submit", 0, -1, tx_cbor)).result()


SINKS: Mapping[str, Callable[[], TxVerdictSink]] = {
    "decode": DecodeOnlySink,
    "library": LibraryMempoolSink,
    "mempool": MempoolImplSink,
    "n2c": N2CSink,
}
"""Every vibe sink, by the name the differential test uses."""


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Disagreement:
    """One field on which vibe and Haskell differ for one case."""

    n: int
    kind: str
    field: str
    haskell: object
    vibe: object


def compare(case: TxCase, h: Verdict, v: Verdict, scope: str = "ledger") -> list[Disagreement]:
    """The fields on which ``v`` (vibe) differs from ``h`` (Haskell); module docstring."""

    def d(name: str, a: object, b: object) -> list[Disagreement]:
        return [Disagreement(case.n, case.kind, name, a, b)]

    if scope == "decode":
        hd, vd = h.stage is not Stage.UNDECODABLE, v.stage is not Stage.UNDECODABLE
        if hd != vd:
            return d("decodes", hd, vd)
        if hd and h.txid is not None and v.txid != h.txid:
            return d("txid", h.txid.hex(), v.txid.hex() if v.txid else None)
        return []
    if h.stage is not v.stage:
        return d("stage", str(h.stage), str(v.stage))
    if h.stage is Stage.ACCEPTED:
        if scope == "ledger" and h.txid is not None and v.txid != h.txid:
            return d("txid", h.txid.hex(), v.txid.hex() if v.txid else None)
        return []
    if h.stage is Stage.LEDGER_REJECT:
        if h.err_cbor is not None and v.err_cbor is not None:
            if h.err_cbor != v.err_cbor:
                return d("err_cbor", h.err_cbor.hex(), v.err_cbor.hex())
            return []
        if v.err_class != h.err_class:
            return d("err_class", h.err_class, v.err_class)
    return []


@dataclass(slots=True)
class DiffReport:
    """The outcome of one differential run: per case both verdicts, the disagreements and the timing."""

    sink: str
    rows: list[tuple[TxCase, Verdict, Verdict]] = field(default_factory=list)
    disagreements: list[Disagreement] = field(default_factory=list)

    def summary(self) -> str:
        """A short text for assertion messages."""
        by = Counter((x.kind, x.field) for x in self.disagreements)
        first = self.disagreements[:3]
        return f"{self.sink}: {len(self.disagreements)} of {len(self.rows)} differ {dict(by)}; e.g. {first}"


def run(
    cases: Iterable[TxCase],
    haskell: VerdictSource,
    sink: TxVerdictSink,
    *,
    clock: Callable[[], int] = time.perf_counter_ns,
) -> DiffReport:
    """Judge every case on both sides and compare; vibe's ``elapsed_ns`` is the timing column."""
    report = DiffReport(sink.name)
    for case in cases:
        h = haskell.verdict(case)
        if not sink.applies(h):
            continue
        t0 = clock()
        v = sink.judge(case)
        v = replace(v, elapsed_ns=clock() - t0)
        report.rows.append((case, h, v))
        report.disagreements += compare(case, h, v, sink.scope)
    return report


# ---------------------------------------------------------------------------
# Freezing the mutation corpus
# ---------------------------------------------------------------------------


def _gzip(data: bytes) -> bytes:
    """Reproducible gzip: level 9, mtime 0, no file name (as the gen-header vectors)."""
    return gzip.compress(data, compresslevel=9, mtime=0)


def oracle_rows(cases: Sequence[TxCase], source: OracleVerdicts) -> Iterator[dict[str, Any]]:
    """The frozen row of every case: the case, Haskell's verdict and the GenTx codec's."""
    for c in cases:
        v = source.verdict(c)
        gentx_ok = source.gentx_decodes(c)
        yield {
            "n": c.n,
            "kind": c.kind,
            "seed": c.seed,
            "base_n": c.base_n,
            "era": c.era,
            "pv": list(c.pv),
            "cbor": c.cbor.hex(),
            "haskell": v.to_json(),
            "gentx_decodes": gentx_ok,
        }


def _meta(rows: list[dict[str, Any]], image_id: str, target: object, blob: bytes) -> dict:
    by_kind: dict[str, Counter[str]] = {}
    for r in rows:
        by_kind.setdefault(r["kind"], Counter())[r["haskell"]["stage"]] += 1
    corpus_meta = json.loads(CORPUS_META.read_text())
    return {
        "check": "python -m vibe.tools.conformance.txdiff --check",
        "generator": {
            "module": "vibe.tools.conformance.mutations",
            "seed": SEED,
            "per_kind": PER_KIND,
            "kinds": list(mutations.MUTATIONS),
            "mutations_sha256": hashlib.sha256(Path(mutations.__file__).read_bytes()).hexdigest(),
        },
        "oracle": {"image_id": image_id, "target": target},
        "ledger": {
            "snapshot": corpus_meta["chain"]["snapshot"],
            "mempool_slot": corpus_meta["mempool_start"]["slot"],
            "base_corpus": "tests/conformance/vectors/ledger/apply_tx.jsonl",
        },
        "counts": {
            "cases": len(rows),
            "by_kind": {k: dict(sorted(v.items())) for k, v in by_kind.items()},
            "by_stage": dict(sorted(Counter(r["haskell"]["stage"] for r in rows).items())),
        },
        "gzip": {"sha256": hashlib.sha256(blob).hexdigest(), "bytes": len(blob)},
    }


def main(argv: list[str] | None = None) -> int:
    """``--freeze`` the mutation corpus from a pinned image, or ``--check`` it."""
    from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true")
    g.add_argument("--check", action="store_true")
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", DEFAULT_IMAGE))
    args = p.parse_args(argv)

    rows = corpus_rows()
    cases = build_cases(rows)
    with SubprocessLedgerOracle(image=args.image, mounts=[str(FIXTURE.resolve())]) as oracle:
        source = OracleVerdicts(oracle, rows)
        final_ok = (
            source.final["utxo_sha256"]
            == json.loads(CORPUS_META.read_text())["mempool_digests"]["utxo_sha256"]
        )
        fresh = list(oracle_rows(cases, source))
        target = oracle.version().get("target")
        iid = oracle.image_id
    if not final_ok:
        print("the base corpus replay no longer reaches the frozen mempool state", file=sys.stderr)
        return 1
    blob = _gzip("".join(json.dumps(r, sort_keys=True) + "\n" for r in fresh).encode())
    if args.check:
        frozen = read_jsonl(FROZEN_ROWS)
        bad = [f["n"] for f, r in zip(frozen, fresh, strict=True) if f != r]
        print(f"{len(fresh)} cases replayed; {len(bad)} differ" + (f": {bad[:20]}" if bad else ""))
        return 1 if bad else 0
    require_freezable(iid)
    assert iid is not None
    FROZEN.mkdir(parents=True, exist_ok=True)
    FROZEN_ROWS.write_bytes(blob)
    FROZEN_META.write_text(
        json.dumps(_meta(fresh, iid, target, blob), indent=2, sort_keys=True) + "\n"
    )
    print(f"froze {len(fresh)} cases with oracle image {iid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
