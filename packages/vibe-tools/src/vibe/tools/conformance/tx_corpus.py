"""The Haskell side of the M7.4.21 gate: a frozen Conway transaction corpus (module m7.4.21).

At least 10,000 Conway transactions, each judged by cardano-node 11.2.4's
mempool ``applyTx`` (the pinned ledger oracle, infra/ledger-oracle) at a
protocol-version 10 state **and** at a protocol-version 11 state, with the
verdict and, for a rejection, the exact ``ApplyTxError`` bytes. The
differential closer of M7.4.21 turns on
tests/conformance/differential/tx/test_tx_corpus.py, which runs vibe's
``MEMPOOL`` entry point (:class:`CorpusLibrarySink`) over the same bytes and
must give the same stage, TxId and error bytes for every case.

The states (``derive_snapshot``)
    The devnet-conway snapshot (tests/conformance/vectors/ledger/devnet-conway,
    tip slot 1349, epoch 2, protocol version 10.0) edited as m7.4.12's
    governance vectors edit it (:func:`vibe.tools.oracle.gov_vectors.setup_nes`:
    accounts ``s1``/``s2``, DRep ``d1``, pool ``p1``, a committee and the
    proposals ``G0``-``G7``; at 11.0 the ``HARDFORK`` rule's
    ``oldPopulateVRFKeyHashes``, Conway ``Rules/HardFork.hs:104-115``), with
    the accounts of :data:`ACCOUNTS` registered (vote-delegated, so they may
    withdraw) and the outputs of
    :data:`~vibe.tools.conformance.tx_corpus_gen.PLANTED` added to its UTxO
    table. The oracle loads each with the LedgerDB's own snapshot
    loader (which checks the CRC and decodes every byte) and ticks it to slot
    1350 as the mempool does (``tickLedgerState``,
    ouroboros-consensus Mempool/Impl/Common.hs:338-358). The two states differ
    only in ``ppProtocolVersion``, the VRF key-hash map and the seeded
    hard-fork proposal's target: the version 10 to 11 transition as the
    ``EPOCH`` rule makes it (``HARDFORK`` after enactment, Conway
    ``Rules/Epoch.hs``).

The cases (:func:`cases`)
    * ``corpus``: the 500 m7.0.10 devnet transactions (apply_tx.jsonl, built
      and signed by cardano-cli 11.2.4), judged in order with each accepted
      one's state threaded on (Mempool/Update.hs:342-347);
    * ``corpus_mutation``: m7.0.9's 37 mutation kinds
      (:mod:`vibe.tools.conformance.mutations`), 30 per kind, judged against
      the threaded state before their base;
    * the generated classes (:mod:`vibe.tools.conformance.tx_corpus_gen`),
      each judged alone against the ticked state;
    * from generator version 3, ``setup``: one transaction
      (:func:`~vibe.tools.conformance.tx_corpus_gen.setup_tx`) judged against the
      ticked state; the generated kinds whose rows carry ``"state": "setup"`` are
      judged against the state it leaves (Plutus-locked outputs with and without a
      datum hash, two script stake accounts). The ticked state itself is unchanged.

A new generator version's cases wait for their freeze (pending/)
    Until the corpus is re-frozen at :data:`~vibe.tools.conformance.tx_corpus_gen.GENERATOR_VERSION`,
    the rows a version adds are committed without verdicts as the oracle's input:
    ``pending/cases.jsonl.gz`` (the rows after the frozen ones, same fields) and
    ``pending/manifest.json`` (the kinds, the setup transaction, the sources' hashes and
    the freeze commands; :func:`pending_files`). ``--freeze`` judges exactly those bytes
    (it refuses if the regenerated rows differ) and removes ``pending/``. Version 3
    (M7.4.21d) went this way and was frozen with the pinned e7 image on 2026-12-30.

What is frozen (tests/conformance/differential/tx/corpus/)
    ``cases.jsonl.gz`` (per case: ``n``, ``family``, ``cls``, ``kind``,
    ``index``, ``base_n``, ``cbor``), ``pv<N>/verdicts.jsonl.gz`` (per case:
    the stage, the mempool step that refused it, the TxId, ``err``: the
    era-local ``ApplyTxError`` CBOR, i.e. the N2C ``ApplyTxErr`` at
    ``NodeToClientV_23`` without its ``[[6, ...]]`` hard-fork wrapping, the
    constructor classes and Haskell's ``show`` text), ``pv<N>/pre.nes.cbor.gz``
    (the ticked ``NewEpochState`` vibe starts from), per verdict
    ``post_nes_sha256`` (for the cases of :func:`post_state_rows`: the hash of
    Haskell's ``NewEpochState`` after ``applyTx``, else null) and ``corpus.meta.json``
    (provenance: image ID, states, seed, generator version and source hashes,
    counts). Gzip is reproducible (level 9, mtime 0).

vibe's side (m7.4.21's differential closer)
    test_tx_corpus.py runs vibe's ``MEMPOOL`` (:class:`CorpusLibrarySink`) over every
    case that reaches Haskell's ``applyTx`` at both versions and requires Haskell's
    stage, TxId and error bytes, and Haskell's post-``applyTx`` state where it is frozen
    (``post_nes_sha256``); ``reapplyValidatedTx`` and ``reapplyTx`` are checked
    against the same verdicts (same major version: the ``applyTx`` state again; another
    major version: full validation, so the other version's frozen verdict). The
    consensus instance (test_tx_corpus_consensus.py) and the node's ``MempoolImpl``
    (test_cardano_mempool.py) judge the same cases; the node's LocalTxSubmission server
    judges the version-3 rows (``test_n2c_server_matches_haskell_on_version_3``).

Held off (owners also in tests/conformance/differential/tx/corpus/README.md)
    * the bytes of ``plutus_extra_redeemer``'s ``BadTranslation`` payload (M7.8.10,
      PLU-1; strict xfails in tests/conformance/divergences/ledger-tx.toml). m7.4.9b's
      phase 2 gives Haskell's verdicts on every :data:`PHASE2_KINDS` case.
    * the N2C server over the version-2 rows: M7.8.10 (VNODE-573); the version-3 rows
      are done (M7.4.21d). The mempool's own steps
      (``txMeasurePhase1``/``txMeasurePhase2``, 120 cases per PV), which
      :class:`CorpusLibrarySink` skips, are judged since m7.8.9b through the consensus
      instance: :mod:`vibe.tools.conformance.tx_corpus_consensus` and
      test_tx_corpus_consensus.py.
    * a PV 11 state captured from a devnet that enacted ``HardForkInitiation``
      (this one is the PV 10 state edited as ``HARDFORK`` edits it): an
      m7.4.21 follow-up on the devnet lane.

Usage (needs the pinned image, infra/ledger-oracle/README.md)::

    python -m vibe.tools.conformance.tx_corpus --freeze
    python -m vibe.tools.conformance.tx_corpus --check
"""

from __future__ import annotations

import argparse
import dataclasses as dc
import gzip
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from fractions import Fraction
from functools import cache
from pathlib import Path
from typing import Any

from vibe.tools.conformance import mutations, tx_corpus_gen, txdiff
from vibe.tools.conformance.tx_corpus_gen import PLANT_TXID, PLANTED, SEED, Ctx

__all__ = [
    "MUTATION_PER_KIND",
    "OUT",
    "PENDING",
    "PHASE2_KINDS",
    "POST_PER_KIND",
    "PVS",
    "SETUP_FAMILY",
    "SHARD",
    "CorpusLibrarySink",
    "cases",
    "context",
    "derive_snapshot",
    "frozen_version",
    "load_cases",
    "load_pre",
    "load_verdicts",
    "main",
    "pending_files",
    "pending_manifest",
    "pending_rows",
    "post_state_digests",
    "post_state_rows",
    "shards",
    "state_key",
]

REPO = Path(__file__).resolve().parents[6]
FIXTURE = txdiff.FIXTURE
OUT = REPO / "tests/conformance/differential/tx/corpus"
CASES = OUT / "cases.jsonl.gz"
META = OUT / "corpus.meta.json"
#: Version 3's input rows, committed without verdicts until the freeze (:func:`pending_files`).
PENDING = OUT / "pending"
PENDING_CASES = PENDING / "cases.jsonl.gz"
PENDING_MANIFEST = PENDING / "manifest.json"
#: The family of the setup transaction (generator version 3).
SETUP_FAMILY = "setup"
#: The image the version-3 freeze is planned with: the pinned amd64 e7 build on the
#: devnet host (infra/ledger-oracle/README.md, m7.0.11c).
FREEZE_IMAGE = "vibe-node/ledger-oracle:11.2.4-e7"
PVS = (10, 11)
#: Cases per test shard: one shard of vibe's ``MEMPOOL`` fits CI's 60 s per test.
SHARD = 250
#: Bases per m7.0.9 mutation kind.
MUTATION_PER_KIND = 30
#: Accepted cases per kind whose post-``applyTx`` ``NewEpochState`` hash is frozen
#: (:func:`post_state_digests`; each costs the oracle a whole-state encoding).
POST_PER_KIND = 3
#: The mempool's slot: the tip (1349) plus one, ``tick``'s default.
MEMPOOL_SLOT = 1350
#: The generated kinds whose transactions provide a Plutus script (a PlutusV3 witness or
#: reference script). Haskell's UTXOS collects their scripts with context
#: (``collectPlutusScriptsWithContext``, Alonzo/Plutus/Evaluate.hs:83-119; a
#: ``CollectErrors`` failure even when UTXOW already failed, Babbage/Rules/Utxos.hs:139-155)
#: and evaluates them when nothing failed before; both are m7.4.9b's (LTX-12). vibe's
#: phase-2 seam stops at them with ``NotImplementedError("m7.4.9b")``, so the gate judges
#: them apart (test_tx_corpus.py ``test_phase2_kinds_wait_on_m7_4_9b``, strict xfails in
#: tests/conformance/divergences/ledger-tx.toml) until m7.4.9b fills the seam.
PHASE2_KINDS = frozenset(
    {
        "coll_insufficient",
        "coll_missing",
        "coll_non_ada",
        "coll_return",
        "coll_script_address",
        "coll_too_many",
        "coll_total_wrong",
        "coll_unknown",
        "plutus_bad_integrity",
        "plutus_extra_redeemer",
        "plutus_is_valid_false",
        "plutus_no_integrity",
        "plutus_no_redeemer",
        "plutus_ref_spend",
        "plutus_spend",
    }
)
#: The image the corpus is frozen with by default: e5, the newest pin on this base.
IMAGE = "vibe-node/ledger-oracle:11.2.4-e5"
#: The N2C ``ApplyTxErr`` wrapping of a Conway error (txdiff.apply_tx_err).
_N2C_CONWAY = b"\x81\x82\x06"


def verdicts_path(pv: int) -> Path:
    return OUT / f"pv{pv}" / "verdicts.jsonl.gz"


def pre_path(pv: int) -> Path:
    return OUT / f"pv{pv}" / "pre.nes.cbor.gz"


def gz(data: bytes) -> bytes:
    """Reproducible gzip (txdiff's): level 9, mtime 0, no name."""
    return gzip.compress(data, compresslevel=9, mtime=0)


def jsonl(rows: Sequence[Mapping[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


# ---------------------------------------------------------------------------
# The derived states
# ---------------------------------------------------------------------------


def _snapshot_dir() -> Path:
    return FIXTURE / "snapshot" / json.loads((FIXTURE / "chain.json").read_text())["snapshot"]


def planted_tx_out(p: tx_corpus_gen.Planted) -> Any:
    """The planted output as the UTxO table holds it (``mkTxOut``, Babbage/TxOut.hs:436-472)."""
    from vibe.cardano.ledger.core import tx_out as t

    datum: object = t.NO_DATUM
    if p.datum is not None:
        datum = t.DatumHash(p.datum[1]) if p.datum[0] == "hash" else t.InlineDatum(p.datum[1])
    script: Any = None
    if p.script is not None:
        script = (
            t.NativeScript(p.script[1])
            if p.script[0] == "native"
            else t.PlutusScript(2, p.script[1])
        )
    return t.mk_tx_out(p.addr, p.coin, dict(p.assets) or None, datum, script)


#: Registered accounts this module adds beside m7.4.12's ``s1``/``s2``: name, reward
#: balance, vote delegation. Withdrawals need a DRep delegation from PV 10
#: (``validateWithdrawalsDelegated``, Conway Rules/Ledger.hs:483-501); ``abstain`` and
#: ``no confidence`` need no DRep entry to stay consistent (``drepDelegs``).
ACCOUNTS = (("w1", 5_000_000, "abstain"), ("w2", 0, "no_confidence"), ("w3", 2_000_000, "abstain"))


def with_accounts(nes: Any) -> Any:
    """``nes`` with :data:`ACCOUNTS` registered (deposit: the key deposit), deposits updated."""
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain, DRepAlwaysNoConfidence
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state

    try:
        from vibe.cardano.ledger.core.credential import key_hash_obj  # type: ignore[attr-defined]

        def cred(h: bytes) -> Any:
            return key_hash_obj(h)
    except ImportError:
        from vibe.cardano.ledger.core.credential import KeyHashObj

        def cred(h: bytes) -> Any:
            return KeyHashObj(KeyHash(h))

    es = nes.nes_es
    ls = es.es_l_state
    dep = cur_pparams_epoch_state(es).cpp_key_deposit
    drep = {"abstain": DRepAlwaysAbstain(), "no_confidence": DRepAlwaysNoConfidence()}
    cs = ls.ls_cert_state
    accounts = cs.dstate.ds_accounts.with_delta(
        {
            cred(tx_corpus_gen.kh(name)): ConwayAccountState(CompactCoin(bal), dep, None, drep[d])
            for name, bal, d in ACCOUNTS
        }
    )
    cs2 = dc.replace(cs, conway_cert_d_state=dc.replace(cs.dstate, ds_accounts=accounts))
    us = ls.ls_utxo_state
    us2 = dc.replace(
        us, utxos_deposited=us.utxos_deposited + Coin(len(ACCOUNTS) * dep.un_compact_coin)
    )
    return dc.replace(
        nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_cert_state=cs2, ls_utxo_state=us2))
    )


def setup_state(pv: int) -> tuple[Any, Any, bytes, bytes]:
    """The decoded snapshot state with m7.4.12's set-up at ``pv``: ``(state, ledger, state_bytes, tables_bytes)``."""
    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables, iter_tables
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        decode_snapshot_tables,
        encode_snapshot_state,
        encode_snapshot_tables,
    )
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.tools.oracle import gov_vectors

    src = _snapshot_dir()
    data = (src / "state").read_bytes()
    with gov_vectors.account_address_codec():
        st = decode_snapshot_state(data)
        if encode_snapshot_state(st) != data:
            raise ValueError(f"{src.name}: the state file does not round-trip")
        cur = st.ledger_state.current
        sls = cur.current_state
        nes = with_accounts(gov_vectors.setup_nes(sls.shelley_ledger_state, pv))
        sls2 = dc.replace(sls, shelley_ledger_state=nes)
        ledger = dc.replace(st.ledger_state, current=dc.replace(cur, current_state=sls2))
        new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
        tdata = (src / "tables").read_bytes()
        tables = decode_snapshot_tables(st.ledger_state, tdata)
        if encode_snapshot_tables(st.ledger_state, tables) != tdata:
            raise ValueError(f"{src.name}: the tables file does not round-trip")
        entries = dict(iter_tables(tables))
        for ix, p in PLANTED.items():
            entries[TxIn(TxId(PLANT_TXID), ix)] = planted_tx_out(p)  # type: ignore[arg-type]
        tnew = encode_snapshot_tables(ledger, InMemoryUTxOTables(entries))
    return nes, ledger, new, tnew


def derive_snapshot(dst: Path, pv: int) -> Path:
    """Write the derived snapshot directory for ``pv`` under ``dst``; the CRC is recomputed.

    The LedgerDB V1/V2 snapshot ``meta`` checksum is the CRC-32 of the two
    files' CRCs as text (ouroboros-consensus Storage/LedgerDB/Snapshots.hs,
    as m7.4.12's ``write_setup_snapshot`` writes it).
    """
    src = _snapshot_dir()
    _, _, state, tables = setup_state(pv)
    out = dst / f"pv{pv}" / src.name
    out.mkdir(parents=True)
    (out / "state").write_bytes(state)
    (out / "tables").write_bytes(tables)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(state)}{zlib.crc32(tables)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out


@cache
def context() -> Ctx:
    """The generator's :class:`Ctx`, read from the PV 10 set-up state (no oracle needed).

    Raises if the PV 11 state would give another context: the same bytes are
    judged at both protocol versions.
    """
    from vibe.cardano.ledger.core.plutus.cost_models import get_language_view
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.tools.oracle import gov_vectors

    nes = setup_state(10)[0]
    pp = cur_pparams_epoch_state(nes.nes_es)
    g = json.loads((FIXTURE / "env/shelley-genesis.json").read_text())
    pools = nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools
    p1 = pools[gov_vectors.kh("p1")]
    views = {}
    for lang in (Language.PlutusV1, Language.PlutusV2, Language.PlutusV3):
        views[lang] = get_language_view(10, pp.cpp_cost_models, lang)
        if get_language_view(11, pp.cpp_cost_models, lang) != views[lang]:
            raise ValueError(f"the {lang.name} language view depends on the protocol version")

    def frac(x: Any) -> Fraction:
        return Fraction(str(x)) if not isinstance(x, Fraction) else x

    def ratio(x: Any) -> Fraction:
        for attr in ("value", "un_bounded", "ratio"):
            if hasattr(x, attr):
                return Fraction(getattr(x, attr))
        return Fraction(str(x).split("(")[-1].rstrip(")").replace(" % ", "/"))

    ex = pp.cpp_max_tx_ex_units.un_ord_ex_units
    return Ctx(
        slot=MEMPOOL_SLOT,
        epoch=MEMPOOL_SLOT // g["epochLength"],
        treasury=nes.nes_es.es_chain_account_state.cas_treasury.un_coin,
        fee_per_byte=pp.cpp_tx_fee_per_byte.un_coin_per_byte.un_compact_coin,
        fee_fixed=pp.cpp_tx_fee_fixed.un_compact_coin,
        coins_per_byte=pp.cpp_coins_per_u_tx_o_byte.un_coin_per_byte.un_compact_coin,
        max_tx_size=pp.cpp_max_tx_size,
        key_deposit=pp.cpp_key_deposit.un_compact_coin,
        drep_deposit=pp.cpp_d_rep_deposit.un_compact_coin,
        gov_deposit=pp.cpp_gov_action_deposit.un_compact_coin,
        pool_deposit=pp.cpp_pool_deposit.un_compact_coin,
        e_max=pp.cpp_e_max.un_epoch_interval,
        ref_cost_per_byte=ratio(pp.cpp_min_fee_ref_script_cost_per_byte),
        price_mem=ratio(pp.cpp_prices.pr_mem),
        price_steps=ratio(pp.cpp_prices.pr_steps),
        max_tx_ex=(ex.mem, ex.steps),
        collateral_percent=pp.cpp_collateral_percentage,
        p1_vrf=bytes(p1.sps_vrf),
        lang_view_v3=views[Language.PlutusV3],
        lang_view_v1=views[Language.PlutusV1],
        lang_view_v2=views[Language.PlutusV2],
    )


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------


def cases(version: int = tx_corpus_gen.GENERATOR_VERSION) -> list[dict[str, Any]]:
    """Every case of generator ``version``, in corpus order; a function of :data:`SEED`
    and the frozen inputs alone. A later version only appends rows.
    """
    out: list[dict[str, Any]] = []
    add = _row_adder(out, 0)

    rows = txdiff.corpus_rows()
    for r in rows:
        add("corpus", "corpus", f"corpus_{r['kind']}", r["n"], r["n"], bytes.fromhex(r["cbor"]))
    for c in txdiff.build_cases(rows, seed=SEED, per_kind=MUTATION_PER_KIND):
        group = mutations.MUTATIONS[c.kind].group
        cls = "short_signature" if group == "short-signature" else f"corpus_{group}"
        add("corpus_mutation", cls, f"mut_{c.kind}", c.n, c.base_n, c.cbor)
    _add_generated(add, context(), version, 0)
    return out


def _row_adder(out: list[dict[str, Any]], n0: int) -> Callable[..., None]:
    """Append a case row to ``out``, numbered from ``n0``; ``state`` only when given (the
    rows of generator versions 1 and 2 keep their bytes).
    """

    def add(
        family: str,
        cls: str,
        kind: str,
        index: int,
        base_n: int | None,
        cbor: bytes,
        state: str | None = None,
    ) -> None:
        row: dict[str, Any] = {
            "n": n0 + len(out),
            "family": family,
            "cls": cls,
            "kind": kind,
            "index": index,
            "base_n": base_n,
            "cbor": cbor.hex(),
        }
        if state is not None:
            row["state"] = state
        out.append(row)

    return add


def _add_generated(add: Callable[..., None], ctx: Ctx, version: int, after: int) -> None:
    """The generated rows of the kinds ``after < since <= version``, in corpus order; the
    setup row goes before the first kind of version 3.
    """
    setup = after >= 3
    for name, k in tx_corpus_gen.kinds_at(version).items():
        if k.since <= after:
            continue
        if k.since >= 3 and not setup:
            add(SETUP_FAMILY, SETUP_FAMILY, "setup_v3", 0, None, tx_corpus_gen.setup_tx(ctx))
            setup = True
        for i in range(k.count):
            cbor = tx_corpus_gen.build_case(name, i, ctx)
            add("generated", k.cls, name, i, None, cbor, k.state)


def state_key(row: Mapping[str, Any]) -> str | int | None:
    """The state a case is judged against: ``"setup"`` (the state after the setup
    transaction), a corpus index (the state before that ``corpus`` row, ``base_n``) or
    ``None`` (the ticked state).
    """
    if row.get("state") == "setup":
        return "setup"
    return row["base_n"]


def frozen_version() -> int:
    """The generator version of the frozen corpus (``corpus.meta.json``)."""
    return int(json.loads(META.read_text())["generator"]["version"])


def corpus_index(rows: Sequence[Mapping[str, Any]]) -> dict[int, int]:
    """``base_n`` of a corpus row -> its corpus ``n`` (the threading key)."""
    return {r["index"]: r["n"] for r in rows if r["family"] == "corpus"}


def shards(n_cases: int) -> list[int]:
    """The shard numbers of a corpus of ``n_cases``."""
    return list(range((n_cases + SHARD - 1) // SHARD))


# ---------------------------------------------------------------------------
# Haskell's verdicts
# ---------------------------------------------------------------------------


def _verdict(a: Any) -> dict[str, Any]:
    if a.accepted:
        return {
            "stage": "accepted",
            "mempool_stage": None,
            "txid": a.txid.hex(),
            "err": None,
            "classes": None,
            "text": None,
        }
    if a.stage == "decode":
        return {
            "stage": "undecodable",
            "mempool_stage": "decode",
            "txid": None,
            "err": None,
            "classes": list(txdiff.decoder_error_class(a.err_text or "")),
            "text": a.err_text,
        }
    if a.err_cbor is None or a.err_cbor[:3] != _N2C_CONWAY:
        raise ValueError(f"not a Conway ApplyTxErr: {a.err_cbor!r}")
    return {
        "stage": "ledger_reject",
        "mempool_stage": a.stage,
        "txid": None,
        "err": a.err_cbor[3:].hex(),
        "classes": list(txdiff.failure_classes(a.era_err_text or "")),
        "text": a.era_err_text,
    }


def _apply_answer(a: Mapping[str, Any]) -> Any:
    """An ``apply_tx`` answer as :class:`~vibe.tools.oracle.ledger.ApplyTxAnswer` (the client's parse)."""
    from vibe.tools.oracle.ledger import ApplyTxAnswer, LedgerOracleError

    if "accepted" not in a:
        raise LedgerOracleError(f"oracle rejected the request: {a.get('error_text')}")

    def unhex(x: object) -> bytes | None:
        return None if x is None else bytes.fromhex(str(x))

    return ApplyTxAnswer(
        accepted=bool(a["accepted"]),
        txid=unhex(a.get("txid")),
        state_id=None if a.get("state") is None else str(a["state"]),
        stage=a.get("stage"),
        err_text=a.get("err_text"),
        era_err_text=a.get("era_err_text"),
        err_cbor=unhex(a.get("err_cbor")),
    )


def judge(
    oracle: Any,
    snapshot: Path,
    rows: Sequence[Mapping[str, Any]],
    decoded: Mapping[int, str | None],
) -> tuple[list[dict[str, Any]], bytes]:
    """Every case's verdict at one derived state, and the ticked ``NewEpochState``.

    The ``corpus`` family goes one by one, each accepted transaction's state
    threaded on; every other case names a state that already exists (the
    tick, or the one before its base), so they go pipelined
    (:meth:`~vibe.tools.oracle.ledger.SubprocessLedgerOracle.request_many`).
    A case's own new state is dropped: nothing builds on it. The ``setup`` family is
    applied to the tick, threaded (one transaction from version 3); Haskell must accept
    it, and the cases with ``"state": "setup"`` are judged against the state it leaves.
    """
    config = str((FIXTURE / "env/configuration.yaml").resolve())
    s0 = oracle.load_snapshot(str(snapshot.resolve()), config)
    t0 = oracle.tick(s0)
    pre = bytes.fromhex(str(oracle.digests_detailed(t0, nes=True)["nes_cbor"]))
    state = t0
    before: dict[int, str] = {}
    threaded: list[str] = [t0]
    answers: dict[int, Any] = {}
    for r in rows:
        if r["family"] == "corpus":
            before[r["index"]] = state
            a = oracle.apply_tx_detailed(state, bytes.fromhex(r["cbor"]))
            if a.accepted:
                state = a.state_id
                threaded.append(state)
            answers[r["n"]] = a
    setup = t0
    for r in rows:
        if r["family"] == SETUP_FAMILY:
            a = oracle.apply_tx_detailed(setup, bytes.fromhex(r["cbor"]))
            answers[r["n"]] = a
            if not a.accepted:
                raise ValueError(
                    f"Haskell refuses the setup transaction: {a.era_err_text or a.err_text}"
                )
            setup = a.state_id
            threaded.append(setup)

    def state_of(r: Mapping[str, Any]) -> str:
        key = state_key(r)
        return setup if key == "setup" else before[key] if isinstance(key, int) else t0

    rest = [r for r in rows if r["family"] not in ("corpus", SETUP_FAMILY)]
    got = oracle.request_many(
        [
            {"op": "apply_tx", "state": int(state_of(r)), "cbor": r["cbor"], "intervene": True}
            for r in rest
        ]
    )
    for r, a in zip(rest, got, strict=True):
        answers[r["n"]] = _apply_answer(a)
    post = post_state_digests(oracle, rows, answers)
    drop = [a.state_id for a in answers.values() if a.accepted and a.state_id not in threaded]
    drop += threaded + [s0]
    oracle.request_many([{"op": "drop_state", "state": int(sid)} for sid in drop])
    out: list[dict[str, Any]] = []
    for r in rows:
        v = _verdict(answers[r["n"]])
        if v["stage"] == "ledger_reject":
            v["txid"] = decoded[r["n"]]
        v["post_nes_sha256"] = post.get(r["n"])
        out.append({"n": r["n"], **v})
    return out, pre


def post_state_rows(
    rows: Sequence[Mapping[str, Any]], accepted: Callable[[int], bool]
) -> list[int]:
    """The cases whose post-``applyTx`` state is frozen: per kind outside the ``corpus``
    family the first :data:`POST_PER_KIND` cases Haskell accepts, and the last accepted
    ``corpus`` case (its state is the end of the threaded devnet corpus).
    """
    seen: Counter[str] = Counter()
    out: list[int] = []
    last_corpus = None
    for r in rows:
        if not accepted(r["n"]):
            continue
        if r["family"] == "corpus":
            last_corpus = r["n"]
        elif seen[r["kind"]] < POST_PER_KIND:
            seen[r["kind"]] += 1
            out.append(r["n"])
    return out + ([last_corpus] if last_corpus is not None else [])


def post_state_digests(
    oracle: Any, rows: Sequence[Mapping[str, Any]], answers: Mapping[int, Any]
) -> dict[int, str]:
    """SHA-256 of Haskell's ``NewEpochState`` after each :func:`post_state_rows` case.

    The ``digests`` op's ``nes_cbor`` of the state ``applyTx`` returned: the ticked
    ``NewEpochState`` with the mempool's UTxO stowed back in, in the ledger's own
    encoding at ``eraProtVerLow`` (infra/ledger-oracle ``digestNes``). Only the
    ``LedgerState`` (``esLState``) differs from ``pre.nes.cbor.gz``: the UTxO, the
    deposits and fees, the certificate state and the proposals the transaction left.
    """
    picked = post_state_rows(rows, lambda n: bool(answers[n].accepted))
    got = oracle.request_many(
        [{"op": "digests", "state": int(answers[n].state_id), "nes": True} for n in picked]
    )
    out: dict[int, str] = {}
    for n, d in zip(picked, got, strict=True):
        if "nes_cbor" not in d:
            raise ValueError(f"case {n}: digests answered {d.get('error_text')!r}")
        out[n] = hashlib.sha256(bytes.fromhex(str(d["nes_cbor"]))).hexdigest()
    return out


def decodes(
    oracle: Any, rows: Sequence[Mapping[str, Any]]
) -> tuple[dict[int, str | None], dict[int, bool]]:
    """Per case: the ``decode`` op's TxId (null when undecodable) and the N2C GenTx codec's verdict.

    Both are state-independent: the node decodes at the era's ``eraProtVerLow``
    whatever the ledger's protocol version (Shelley/Ledger/Block.hs:320-327).
    """
    from vibe.tools.oracle.ledger import LedgerOracleError

    reqs: list[dict[str, Any]] = []
    for r in rows:
        reqs.append({"op": "decode", "kind": "tx", "era": "conway", "cbor": r["cbor"]})
        gentx = txdiff.gentx(bytes.fromhex(r["cbor"]))
        reqs.append({"op": "decode", "kind": "n2c-gentx", "cbor": gentx.hex()})
    got = oracle.request_many(reqs)
    txids: dict[int, str | None] = {}
    gentxs: dict[int, bool] = {}
    for i, r in enumerate(rows):
        tx, g = got[2 * i], got[2 * i + 1]
        for a in (tx, g):
            if "hash_from_original_bytes" not in a:
                raise LedgerOracleError(f"oracle rejected the request: {a.get('error_text')}")
        txids[r["n"]] = tx["hash_from_original_bytes"] if tx.get("ok") else None  # type: ignore[assignment]
        gentxs[r["n"]] = bool(g.get("ok"))
    return txids, gentxs


def _sources() -> dict[str, str]:
    from vibe.tools.oracle import gov_vectors

    mods = (tx_corpus_gen, mutations, txdiff, gov_vectors, sys.modules[__name__])
    return {
        str(Path(m.__file__).resolve().relative_to(REPO)): hashlib.sha256(
            Path(m.__file__).read_bytes()
        ).hexdigest()  # type: ignore[arg-type]
        for m in mods
    }


def compute(image: str, work: Path) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Every frozen file, freshly computed, and the provenance for the meta."""
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    rows = cases()
    if PENDING_CASES.exists():
        frozen, pending = list(load_cases()), _read_jsonl_gz(PENDING_CASES)
        if rows != frozen + pending:
            raise ValueError("the regenerated rows are not the frozen rows and pending/'s")
    files: dict[str, bytes] = {"cases.jsonl.gz": gz(jsonl(rows))}
    snaps = {pv: derive_snapshot(work, pv) for pv in PVS}
    verdicts: dict[int, list[dict[str, Any]]] = {}
    with SubprocessLedgerOracle(
        image=image, mounts=[str(FIXTURE.resolve()), str(work.resolve())]
    ) as oracle:
        txids, gentx = decodes(oracle, rows)
        states: dict[str, Any] = {}
        for pv in PVS:
            v, pre = judge(oracle, snaps[pv], rows, txids)
            for row in v:
                row["gentx_decodes"] = gentx[row["n"]]
            verdicts[pv] = v
            files[f"pv{pv}/verdicts.jsonl.gz"] = gz(jsonl(v))
            files[f"pv{pv}/pre.nes.cbor.gz"] = gz(pre)
            states[f"pv{pv}"] = {
                "protocol_version": [pv, 0],
                "snapshot": f"{_snapshot_dir().relative_to(REPO)} + gov_vectors.setup_nes(pv={pv}) + {len(PLANTED)} planted outputs",
                "mempool_slot": MEMPOOL_SLOT,
                "pre_nes_sha256": hashlib.sha256(pre).hexdigest(),
            }
        iid = oracle.image_id
        target = oracle.version().get("target")
    provenance = {"image_id": iid, "target": target, "states": states}
    return files, {"rows": rows, "verdicts": verdicts, **provenance}


def summary(
    rows: Sequence[Mapping[str, Any]], verdicts: Mapping[int, Sequence[Mapping[str, Any]]]
) -> dict[str, Any]:
    """Counts for the meta: per PV by class, by kind and stage, and the constructors seen."""
    out: dict[str, Any] = {
        "cases": len(rows),
        "by_family": dict(sorted(Counter(r["family"] for r in rows).items())),
    }
    for pv, vs in verdicts.items():
        by_cls: dict[str, Counter[str]] = {}
        by_kind: dict[str, Counter[str]] = {}
        ctors: Counter[str] = Counter()
        decoders: Counter[str] = Counter()
        for r, v in zip(rows, vs, strict=True):
            by_cls.setdefault(r["cls"], Counter())[v["stage"]] += 1
            by_kind.setdefault(r["kind"], Counter())[v["stage"]] += 1
            if v["stage"] == "ledger_reject":
                ctors.update(set(v["classes"]))
            elif v["stage"] == "undecodable":
                decoders.update(v["classes"])
        out[f"pv{pv}"] = {
            "by_stage": dict(sorted(Counter(v["stage"] for v in vs).items())),
            "by_mempool_stage": dict(sorted(Counter(str(v["mempool_stage"]) for v in vs).items())),
            "by_class": {k: dict(sorted(c.items())) for k, c in sorted(by_cls.items())},
            "by_kind": {k: dict(sorted(c.items())) for k, c in by_kind.items()},
            "apply_tx_error_constructors": dict(sorted(ctors.items())),
            "decoder_errors": dict(sorted(decoders.items())),
        }
    differ = [
        r["n"]
        for r, a, b in zip(rows, verdicts[10], verdicts[11], strict=True)
        if (a["stage"], a["err"]) != (b["stage"], b["err"])
    ]
    out["pv10_vs_pv11_differ"] = {
        "count": len(differ),
        "by_kind": dict(sorted(Counter(rows[n]["kind"] for n in differ).items())),
    }
    return out


def meta(files: Mapping[str, bytes], prov: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "module": "m7.4.21",
        "check": "python -m vibe.tools.conformance.tx_corpus --check",
        "oracle": {"image_id": prov["image_id"], "target": prov["target"]},
        "generator": {
            "module": "vibe.tools.conformance.tx_corpus_gen",
            "version": tx_corpus_gen.GENERATOR_VERSION,
            "seed": SEED,
            "mutation_per_kind": MUTATION_PER_KIND,
            "kinds": {k: {"cls": v.cls, "count": v.count} for k, v in tx_corpus_gen.KINDS.items()},
            "sources_sha256": _sources(),
        },
        "states": prov["states"],
        "shard": SHARD,
        "counts": summary(prov["rows"], prov["verdicts"]),
        "files": {
            f: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
            for f, b in sorted(files.items())
        },
    }


def main(argv: list[str] | None = None) -> int:
    """``--freeze`` the corpus from a pinned image, or ``--check`` it against a fresh run."""
    from vibe.tools.oracle.ledger import require_freezable

    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true")
    g.add_argument("--check", action="store_true")
    g.add_argument("--write-pending", action="store_true", help="no oracle: write pending/")
    g.add_argument("--check-pending", action="store_true", help="no oracle: compare pending/")
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", IMAGE))
    args = p.parse_args(argv)
    if args.write_pending or args.check_pending:
        files = pending_files()
        if args.write_pending:
            PENDING.mkdir(exist_ok=True)
            for f, b in files.items():
                (PENDING / f).write_bytes(b)
            print(f"wrote {', '.join(sorted(files))} under {PENDING.relative_to(REPO)}")
            return 0
        bad = [
            f
            for f, b in files.items()
            if not (PENDING / f).exists() or (PENDING / f).read_bytes() != b
        ]
        print("differ:", *bad, sep="\n  ") if bad else print("pending/ agrees")
        return 1 if bad else 0
    work = Path(tempfile.mkdtemp(prefix="vibe-m7421-"))
    try:
        files, prov = compute(args.image, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    m = meta(files, prov)
    if args.check:
        bad = [
            f for f, b in files.items() if not (OUT / f).exists() or (OUT / f).read_bytes() != b
        ]
        frozen = json.loads(META.read_text())
        print(
            f"{len(prov['rows'])} cases x {len(PVS)} PVs; image {prov['image_id']} (frozen with {frozen['oracle']['image_id']})"
        )
        if frozen["counts"] != m["counts"]:
            bad.append("corpus.meta.json counts")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every frozen file agrees")
        return 0
    require_freezable(prov["image_id"])
    for f, b in files.items():
        (OUT / f).parent.mkdir(parents=True, exist_ok=True)
        (OUT / f).write_bytes(b)
    META.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n")
    shutil.rmtree(PENDING, ignore_errors=True)  # its rows are in cases.jsonl.gz now
    print(f"froze {len(prov['rows'])} cases x {len(PVS)} PVs with {prov['image_id']}")
    return 0


# ---------------------------------------------------------------------------
# The pending rows: a new generator version's oracle input, before its freeze
# ---------------------------------------------------------------------------


def pending_rows() -> list[dict[str, Any]]:
    """The rows :data:`~vibe.tools.conformance.tx_corpus_gen.GENERATOR_VERSION` appends to
    the frozen corpus (numbered after it). That the generator still rebuilds the frozen
    rows is test_tx_corpus.py's (``test_generated_cases_regenerate_from_the_seed``), and
    ``--freeze`` checks both together.
    """
    out: list[dict[str, Any]] = []
    add = _row_adder(out, len(load_cases()))

    _add_generated(add, context(), tx_corpus_gen.GENERATOR_VERSION, frozen_version())
    return out


def pending_files() -> dict[str, bytes]:
    """``pending/cases.jsonl.gz`` and ``pending/manifest.json``: no verdict, no oracle."""
    rows = pending_rows()
    case_bytes = gz(jsonl(rows))
    return {"cases.jsonl.gz": case_bytes, "manifest.json": pending_manifest(rows, case_bytes)}


def pending_manifest(rows: Sequence[Mapping[str, Any]], case_bytes: bytes) -> bytes:
    """The manifest of the pending ``rows`` (whose gzipped JSON lines are ``case_bytes``)."""
    ctx = context()
    new = {k: v for k, v in tx_corpus_gen.KINDS.items() if v.since > frozen_version()}
    setup = [r for r in rows if r["family"] == SETUP_FAMILY]
    manifest = {
        "module": "m7.4.21",
        "purpose": (
            "oracle input for the corpus re-freeze at generator version "
            f"{tx_corpus_gen.GENERATOR_VERSION}: these rows carry no verdict; Haskell's "
            "come from the freeze"
        ),
        "frozen_version": frozen_version(),
        "generator_version": tx_corpus_gen.GENERATOR_VERSION,
        "seed": SEED,
        "rows": {"first_n": rows[0]["n"] if rows else None, "count": len(rows)},
        "kinds": {
            k: {"cls": v.cls, "count": v.count, "state": v.state, "note": v.note}
            for k, v in new.items()
        },
        "setup": [
            {
                "n": r["n"],
                "txid": tx_corpus_gen.setup_txid(ctx).hex(),
                "inputs": list(tx_corpus_gen.SETUP_INPUTS),
                "outputs": [
                    {"language": f"PlutusV{lang}", "datum_hash": None if dh is None else dh.hex()}
                    for lang, dh in tx_corpus_gen.SETUP_OUTPUTS
                ],
                "script_accounts": {k: h.hex() for k, h in tx_corpus_gen.SCRIPT_ACCOUNTS.items()},
            }
            for r in setup
        ],
        "states": {
            f"pv{pv}": {"pre_nes_sha256": hashlib.sha256(load_pre(pv)).hexdigest()} for pv in PVS
        },
        "cases_sha256": hashlib.sha256(case_bytes).hexdigest(),
        "freeze": {
            "image": FREEZE_IMAGE,
            "commands": [
                f"python -m vibe.tools.conformance.tx_corpus --freeze --image {FREEZE_IMAGE}",
                f"python -m vibe.tools.conformance.tx_corpus_consensus --freeze-do-not-intervene --image {FREEZE_IMAGE}",
            ],
        },
    }
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()


# ---------------------------------------------------------------------------
# Reading the frozen corpus, and vibe's side
# ---------------------------------------------------------------------------


def _read_jsonl_gz(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in gzip.decompress(path.read_bytes()).decode().splitlines() if x]


@cache
def load_cases() -> tuple[dict[str, Any], ...]:
    return tuple(_read_jsonl_gz(CASES))


@cache
def load_verdicts(pv: int) -> tuple[dict[str, Any], ...]:
    return tuple(_read_jsonl_gz(verdicts_path(pv)))


@cache
def load_pre(pv: int) -> bytes:
    return gzip.decompress(pre_path(pv).read_bytes())


def frozen_verdict(v: Mapping[str, Any]) -> txdiff.Verdict:
    """A frozen row as a :class:`~vibe.tools.conformance.txdiff.Verdict` (``err_cbor`` era-local)."""
    return txdiff.Verdict(
        stage=txdiff.Stage(v["stage"]),
        txid=bytes.fromhex(v["txid"]) if v["txid"] else None,
        err_cbor=bytes.fromhex(v["err"]) if v["err"] else None,
        err_class=tuple(v["classes"]) if v["classes"] is not None else None,
        err_text=v["text"],
        mempool_stage=v["mempool_stage"],
    )


class CorpusLibrarySink:
    """vibe's ``MEMPOOL`` entry point on one derived state (owner: m7.4.21).

    The same calls as :class:`~vibe.tools.conformance.txdiff.LibraryMempoolSink`
    (``mkMempoolEnv``/``mkMempoolState`` of the ticked ``NewEpochState``,
    Shelley/API/Mempool.hs:363-385; ``applyTxWithFullValidation``), started
    from ``pv<N>/pre.nes.cbor.gz``. The ``corpus`` family is threaded in
    order, each Haskell-accepted transaction's state feeding the next
    (Mempool/Update.hs:342-347); every other case is judged against the state
    before its base, the setup state (generator version 3) or the ticked state. A rejection's ``err_cbor`` is
    ``ApplyTxError.to_cbor()``: the era-local bytes the corpus holds.
    """

    scope = "ledger"

    def __init__(self, pv: int) -> None:
        self.pv = pv
        self.name = f"library-pv{pv}"
        self.globals: Any = None
        self.env: Any = None
        self.start: Any = None
        self.before: dict[int, Any] = {}
        self.nes: Any = None
        self.setup: Any = None

    def state_for(self, row: Mapping[str, Any]) -> Any:
        """The mempool state ``row`` is judged against (:func:`state_key`)."""
        key = state_key(row)
        if key == "setup":
            if self.setup is None:
                raise AssertionError(f"pv{self.pv}: vibe did not reach the setup state")
            return self.setup
        return self.before[key] if isinstance(key, int) else self.start

    def applies(self, haskell: txdiff.Verdict) -> bool:
        """Cases that reach Haskell's ``applyTx`` (txdiff's rule): decodable, past ``txMeasure``."""
        return haskell.stage is txdiff.Stage.ACCEPTED or haskell.mempool_stage == "applyTx"

    def prepare(
        self, rows: Sequence[Mapping[str, Any]], verdicts: Sequence[Mapping[str, Any]]
    ) -> None:
        from vibe.cardano.ledger.api import mempool
        from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

        nes = decode_new_epoch_state(load_pre(self.pv))
        self.nes = nes
        self.env = mempool.mk_mempool_env(nes, MEMPOOL_SLOT)
        self.start = mempool.mk_mempool_state(nes)
        self.globals = txdiff.devnet_globals()
        state = self.start
        for r, v in zip(rows, verdicts, strict=True):
            if r["family"] != "corpus":
                continue
            self.before[r["index"]] = state
            if v["stage"] == "accepted":
                got = mempool.apply_tx_with_full_validation(
                    self.globals,
                    self.env,
                    state,
                    txdiff._decode_conway_tx(bytes.fromhex(r["cbor"])),
                )
                if isinstance(got, mempool.ApplyTxError):
                    raise AssertionError(
                        f"pv{self.pv} corpus case {r['n']}: vibe rejects what Haskell accepted"
                    )
                state = got[0]
        # The setup family, threaded from the tick; a refusal leaves the setup state
        # unreached (its cases then fail, and the setup row's own verdict differs).
        setup = self.start
        for r, v in zip(rows, verdicts, strict=True):
            if r["family"] != SETUP_FAMILY:
                continue
            got = mempool.apply_tx_with_full_validation(
                self.globals, self.env, setup, txdiff._decode_conway_tx(bytes.fromhex(r["cbor"]))
            )
            if v["stage"] != "accepted" or isinstance(got, mempool.ApplyTxError):
                setup = None
                break
            setup = got[0]
        self.setup = setup

    def post_state_sha256(self, row: Mapping[str, Any]) -> str | None:
        """SHA-256 of the ``NewEpochState`` after vibe's ``applyTx`` of ``row`` (``None``
        when vibe rejects it): ``pre.nes.cbor.gz`` with its ``esLState`` replaced by the
        mempool state, encoded as Haskell's ``digestNes`` encodes it (``EncCBOR
        NewEpochState`` at ``eraProtVerLow``, the UTxO stowed in).
        """
        from vibe.cardano.ledger.api import mempool
        from vibe.cardano.ledger.eras.shelley.ledger_state import encode_new_epoch_state

        state = self.state_for(row)
        tx = txdiff._decode_conway_tx(bytes.fromhex(row["cbor"]))
        got = mempool.apply_tx_with_full_validation(self.globals, self.env, state, tx)
        if isinstance(got, mempool.ApplyTxError):
            return None
        es = dc.replace(self.nes.nes_es, es_l_state=got[0])
        return hashlib.sha256(encode_new_epoch_state(dc.replace(self.nes, nes_es=es))).hexdigest()

    def judge(self, row: Mapping[str, Any]) -> txdiff.Verdict:
        from vibe.cardano.binary.decoding import DecoderError
        from vibe.cardano.ledger.api import mempool

        cbor = bytes.fromhex(row["cbor"])
        state = self.state_for(row)
        try:
            tx = txdiff._decode_conway_tx(cbor)
        except DecoderError as e:
            return txdiff._undecodable(e)
        got = mempool.apply_tx_with_full_validation(self.globals, self.env, state, tx)
        txid = bytes(tx.tx_id())
        if isinstance(got, mempool.ApplyTxError):
            return txdiff.Verdict(txdiff.Stage.LEDGER_REJECT, txid=txid, err_cbor=got.to_cbor())
        return txdiff.Verdict(txdiff.Stage.ACCEPTED, txid=txid)


def run_shard(
    sink: Any,
    pv: int,
    shard: int | None,
    *,
    kinds: frozenset[str] | None = None,
    exclude: frozenset[str] = frozenset(),
) -> txdiff.DiffReport:
    """Judge one shard of the corpus (``None``: every case) with ``sink`` and compare with
    Haskell's frozen verdicts; ``kinds`` keeps only those kinds, ``exclude`` drops some.
    """
    rows, verdicts = load_cases(), load_verdicts(pv)
    report = txdiff.DiffReport(sink.name)
    lo, hi = (0, len(rows)) if shard is None else (shard * SHARD, (shard + 1) * SHARD)
    for r, v in zip(rows[lo:hi], verdicts[lo:hi], strict=True):
        if r["kind"] in exclude or (kinds is not None and r["kind"] not in kinds):
            continue
        h = frozen_verdict(v)
        if not sink.applies(h):
            continue
        case = txdiff.TxCase(
            r["n"],
            r["kind"],
            SEED,
            r["base_n"] if r["base_n"] is not None else -1,
            bytes.fromhex(r["cbor"]),
            pv=(pv, 0),
        )
        got = sink.judge(r) if isinstance(sink, CorpusLibrarySink) else sink.judge(case)
        report.rows.append((case, h, got))
        report.disagreements += txdiff.compare(case, h, got, sink.scope)
    return report


def iter_rows(pv: int) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    yield from zip(load_cases(), load_verdicts(pv), strict=True)


if __name__ == "__main__":
    raise SystemExit(main())
