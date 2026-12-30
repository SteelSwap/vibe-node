"""The whole ``ApplyTxErr`` of every min-fee case against the 11.2.4 ledger (M7.4.8d, gap G2).

tests/conformance/vectors/ledger/min-fee/cases.jsonl (frozen by
``python -m vibe.tools.oracle.min_fee_vectors``, the pinned e5 ledger oracle) holds
Haskell's whole ``ApplyTxErr`` for each case, as LocalTxSubmission sends it. The min-fee
test (tests/conformance/test_min_fee_matches_haskell.py) reads only ``FeeTooSmallUTxO``
and ``BabbageOutputTooSmallUTxO`` from it. Here every case goes through vibe's apply-tx
paths and the whole error must be Haskell's, byte for byte:

* the node's mempool (``MempoolImpl`` over ``CardanoMempoolInstances``, ``addTx`` for a
  local client; Mempool/Update.hs:60-454), the path of the tx corpus's
  ``GateCorpusMempoolSink``, encoded by the node's N2C encoder
  (``encode_node_apply_tx_err`` at ``CardanoNodeToClientVersion19``);
* the ledger library's ``applyTxWithFullValidation`` (Shelley/API/Mempool.hs:406-413),
  the path of the corpus's ``CorpusLibrarySink``, its ``ApplyTxError`` bytes against
  the era-local list inside Haskell's envelope.

The state is the one the freeze applied each case to: the devnet-conway snapshot with
the case's outputs added to its UTxO table, ticked to slot 1350. The tick is Haskell's
own (the m7.0.10 corpus's ``mempool_start``, the same snapshot ticked to the same slot
by the oracle); its UTxO is the snapshot's table (checked below), and the case's outputs
are added to it. A tick within an epoch changes no UTxO entry
(Shelley/Ledger/Ledger.hs:538-570), and the parameters are the ones the freeze recorded
(``pparams_cbor``, checked below).

The largest case is cardano-ledger's Conway golden ``tx.cbor``
(eras/conway/impl/golden/tx.cbor): every certificate type, a committee, a DRep and a
stake-pool voter, required signers, a withdrawal, proposals, scripts and datums. Its
Haskell answer has 61 failures across ``LEDGER``, ``CERTS``, ``GOV``, ``UTXOW``,
``UTXO`` and ``MEMPOOL``, among them ``MissingVKeyWitnessesUTXOW`` with 13 key hashes
(``getConwayWitsVKeyNeeded``, Conway/UTxO.hs:172-196, through
Shelley/Rules/Utxow.hs:423-434). What that one vector can tell apart is pinned by
:func:`test_golden_tx_needed_key_hashes_by_source`.

A failing comparison names each top-level failure that differs (its constructor path),
so a disagreement reads as a list of constructors, not a hex blob.
"""

from __future__ import annotations

import dataclasses as dc
import difflib
import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import cache
from typing import Any

import cbor2
import pytest

from vibe.tools.conformance import cardano_mempool as cm
from vibe.tools.conformance import txdiff
from vibe.tools.oracle import min_fee_vectors as m

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

#: ``[[era index, era-local ApplyTxError]]``: ``encodeEitherMismatch`` around ``encodeNS``
#: (ouroboros-consensus HardFork/Combinator/Serialisation/Common.hs:540-550); Conway is 6.
ENVELOPE = bytes([0x81, 0x82, m.CONWAY_INDEX])

#: ``EncCBOR (ConwayLedgerPredFailure era)`` tags (Conway/Rules/Ledger.hs:246-255).
LEDGER_TAGS = {
    1: "ConwayUtxowFailure",
    2: "ConwayCertsFailure",
    3: "ConwayGovFailure",
    4: "ConwayWdrlNotDelegatedToDRep",
    5: "ConwayTreasuryValueMismatch",
    6: "ConwayTxRefScriptsSizeTooBig",
    7: "ConwayMempoolFailure",
    8: "ConwayWithdrawalsMissingAccounts",
    9: "ConwayIncompleteWithdrawals",
}
#: ``EncCBOR (ConwayUtxowPredFailure era)`` tags (Conway/Rules/Utxow.hs:238-256).
UTXOW_TAGS = {
    0: "UtxoFailure",
    1: "InvalidWitnessesUTXOW",
    2: "MissingVKeyWitnessesUTXOW",
    3: "MissingScriptWitnessesUTXOW",
    4: "ScriptWitnessNotValidatingUTXOW",
    5: "MissingTxBodyMetadataHash",
    6: "MissingTxMetadata",
    7: "ConflictingMetadataHash",
    8: "InvalidMetadata",
    9: "ExtraneousScriptWitnessesUTXOW",
    10: "MissingRedeemers",
    11: "MissingRequiredDatums",
    12: "NotAllowedSupplementalDatums",
    13: "PPViewHashesDontMatch",
    14: "UnspendableUTxONoDatumHash",
    15: "ExtraRedeemers",
    16: "MalformedScriptWitnesses",
    17: "MalformedReferenceScripts",
    18: "ScriptIntegrityHashMismatch",
}
MISSING_VKEY_WITNESSES = (1, 2)


def _load() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    data = (m.VECTORS / "cases.jsonl").read_bytes()
    meta = json.loads((m.VECTORS / "meta.json").read_text())
    assert hashlib.sha256(data).hexdigest() == meta["cases_sha256"]
    return [json.loads(x) for x in data.decode().splitlines() if x], meta


ROWS, META = _load()
BY_NAME = {r["name"]: r for r in ROWS}


@cache
def _cases() -> dict[str, m.Case]:
    return {c.name: c for c in m.devnet_cases()}


def _tx(name: str) -> bytes:
    raw = _cases()[name].tx
    assert hashlib.sha256(raw).hexdigest() == BY_NAME[name]["tx_sha256"], name
    return raw


# ---------------------------------------------------------------------------
# The error, split and named
# ---------------------------------------------------------------------------


def era_local(err: bytes) -> bytes:
    """The era-local ``ApplyTxError`` inside Haskell's N2C envelope."""
    assert err.startswith(ENVELOPE), err[:8].hex()
    return err[len(ENVELOPE) :]


def failures(era_err: bytes) -> list[bytes]:
    """The top-level ``ConwayLedgerPredFailure`` items of an era-local ``ApplyTxError``, as bytes.

    A ``NonEmpty`` list (``encodeList``, definite up to 23 items, indefinite past).
    """
    from vibe.cardano.binary.decoding import Version, decode_full_decoder

    def items(d: Any) -> list[bytes]:
        n = d.decode_list_len_or_indef()
        if n is not None:
            return [m._raw(d) for _ in range(n)]
        out = []
        while not d.decode_break_or():
            out.append(m._raw(d))
        return out

    return decode_full_decoder(Version(9), "ApplyTxError", items, era_err)  # type: ignore[no-any-return]


def constructor_path(item: bytes) -> str:
    """``ConwayUtxowFailure/MissingVKeyWitnessesUTXOW``, ``ConwayCertsFailure/[0, ...]``: the
    constructor of a failure, with the UTXOW one named and the deeper tags as numbers.
    """
    v = cbor2.loads(item)
    names = [LEDGER_TAGS.get(v[0], str(v[0]))]
    inner = v[1] if len(v) > 1 else None
    tags = []
    while isinstance(inner, list) and inner and isinstance(inner[0], int):
        tags.append(inner[0])
        inner = inner[1] if len(inner) > 1 else None
    if v[0] == 1 and tags:
        names.append(UTXOW_TAGS.get(tags[0], str(tags[0])))
        tags = tags[1:]
    return "/".join(names) + (f"/{tags}" if tags else "")


def differing_constructors(haskell: list[bytes], vibe: list[bytes]) -> list[str]:
    """Each top-level failure that differs, as ``-`` (Haskell only) or ``+`` (vibe only) lines."""
    out = []
    sm = difflib.SequenceMatcher(a=haskell, b=vibe, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        out += [f"- #{i} {constructor_path(haskell[i])} {haskell[i].hex()}" for i in range(i1, i2)]
        out += [f"+ #{j} {constructor_path(vibe[j])} {vibe[j].hex()}" for j in range(j1, j2)]
    return out


def assert_same_error(name: str, haskell_era: bytes, vibe_era: bytes) -> None:
    if vibe_era == haskell_era:
        return
    diff = differing_constructors(failures(haskell_era), failures(vibe_era))
    pytest.fail(f"{name}: vibe's ApplyTxError differs from Haskell's:\n" + "\n".join(diff))


# ---------------------------------------------------------------------------
# The state each case was applied to
# ---------------------------------------------------------------------------


def _key(name: str) -> tuple[Any, ...]:
    return tuple(sorted((m.packed_key(k), v.packed) for k, v in _cases()[name].extra.items()))


@cache
def _nes(key: tuple[Any, ...]) -> Any:
    """Haskell's tick of the devnet-conway snapshot to slot 1350, with the freeze's outputs."""
    from vibe.cardano.consensus.ledger.tables import (
        InMemoryUTxOTables,
        iter_tables,
        stow_ledger_tables,
        unstow_ledger_tables,
    )

    extra = next(c.extra for c in _cases().values() if _key(c.name) == key)
    start = cm.mempool_start_nes()
    _, table = unstow_ledger_tables(start)
    utxo = dict(iter_tables(table))
    utxo.update(m.devnet_entries())
    utxo.update(extra)
    return stow_ledger_tables(start, InMemoryUTxOTables(dict(sorted(utxo.items()))))


_HARNESSES: dict[tuple[Any, ...], tuple[cm.CardanoMempoolHarness, Any]] = {}


def _harness(key: tuple[Any, ...]) -> tuple[cm.CardanoMempoolHarness, Any]:
    if key not in _HARNESSES:
        h = cm.CardanoMempoolHarness(_nes(key))
        _HARNESSES[key] = (h, h.state())
    return _HARNESSES[key]


def mempool_error(name: str) -> bytes | None:
    """``addTx`` of the case for a local client on the empty mempool: the N2C ``ApplyTxErr``."""
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        CARDANO_NODE_TO_CLIENT_VERSION_19,
    )
    from vibe.cardano.mempool.api import MempoolTxRejected
    from vibe.cardano.mempool.node_ledger import encode_node_apply_tx_err

    h, empty = _harness(_key(name))
    h.restore(empty)
    try:
        res = h.add(cm.conway_gentx(_tx(name)))
    finally:
        h.restore(empty)
    if not isinstance(res, MempoolTxRejected):
        return None
    return encode_node_apply_tx_err(CARDANO_NODE_TO_CLIENT_VERSION_19)(res.err)  # type: ignore[no-any-return]


def library_error(name: str) -> bytes | None:
    """``applyTxWithFullValidation`` (``mkMempoolEnv``/``mkMempoolState`` of the state):
    the era-local ``ApplyTxError`` bytes.
    """
    from vibe.cardano.ledger.api import mempool

    nes = _nes(_key(name))
    got = mempool.apply_tx_with_full_validation(
        txdiff.devnet_globals(),
        mempool.mk_mempool_env(nes, cm.SLOT),
        mempool.mk_mempool_state(nes),
        txdiff._decode_conway_tx(_tx(name)),
    )
    return got.to_cbor() if isinstance(got, mempool.ApplyTxError) else None


# ---------------------------------------------------------------------------
# The comparisons
# ---------------------------------------------------------------------------


def test_the_state_is_the_freezes() -> None:
    """The ticked start state's UTxO is the snapshot's table, and its parameters are the ones
    the freeze read from its own tick (``digests_detailed``'s ``pparams_cbor``).
    """
    from vibe.cardano.consensus.ledger.tables import iter_tables, unstow_ledger_tables
    from vibe.cardano.consensus.shelley import ledger as shelley_ledger
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        decode_snapshot_tables,
    )

    snap, _ = m.devnet_snapshot()
    st = decode_snapshot_state((snap / "state").read_bytes())
    table = decode_snapshot_tables(st.ledger_state, (snap / "tables").read_bytes())
    start = cm.mempool_start_nes()
    assert dict(iter_tables(unstow_ledger_tables(start)[1])) == dict(iter_tables(table))
    assert shelley_ledger.get_pparams(start).to_cbor().hex() == META["pparams_cbor"]
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert META["golden_tx_sha256"] == hashlib.sha256(m.GOLDEN_TX.read_bytes()).hexdigest()
    assert META["cases"] == list(_cases()) == [r["name"] for r in ROWS]
    for r in ROWS:
        assert not r["accepted"] and r["stage"] == "applyTx", r["name"]


@pytest.mark.parametrize("name", list(BY_NAME))
def test_mempool_error_is_haskells(name: str) -> None:
    """The node's mempool: Haskell's whole ``ApplyTxErr``, envelope included, byte for byte."""
    want = bytes.fromhex(BY_NAME[name]["err_cbor"])
    got = mempool_error(name)
    assert got is not None, f"{name}: vibe's mempool accepts what Haskell rejects"
    assert got[: len(ENVELOPE)] == ENVELOPE
    assert_same_error(name, era_local(want), got[len(ENVELOPE) :])
    assert got == want


@pytest.mark.parametrize("name", list(BY_NAME))
def test_library_error_is_haskells(name: str) -> None:
    """The ledger library's ``applyTxWithFullValidation``: Haskell's era-local bytes."""
    want = era_local(bytes.fromhex(BY_NAME[name]["err_cbor"]))
    got = library_error(name)
    assert got is not None, f"{name}: vibe's ledger accepts what Haskell rejects"
    assert_same_error(name, want, got)


def test_the_golden_tx_error_is_not_vacuous() -> None:
    """The golden case's error reaches every rule ``LEDGER`` runs: 61 failures, among them
    ``MissingVKeyWitnessesUTXOW`` (13 key hashes), ``InvalidWitnessesUTXOW``, the
    ``MEMPOOL`` rule's unelected-voter text, 19 ``CERTS`` and 23 ``GOV`` failures.
    """
    items = failures(era_local(bytes.fromhex(BY_NAME["golden-tx"]["err_cbor"])))
    paths = [constructor_path(i) for i in items]
    assert len(items) == 61
    for want in (
        "ConwayUtxowFailure/MissingVKeyWitnessesUTXOW",
        "ConwayUtxowFailure/InvalidWitnessesUTXOW",
        "ConwayUtxowFailure/MissingScriptWitnessesUTXOW",
        "ConwayUtxowFailure/ExtraneousScriptWitnessesUTXOW",
        "ConwayUtxowFailure/ExtraRedeemers",
        "ConwayUtxowFailure/PPViewHashesDontMatch",
        "ConwayMempoolFailure",
        "ConwayTreasuryValueMismatch",
        "ConwayWdrlNotDelegatedToDRep",
        "ConwayWithdrawalsMissingAccounts",
    ):
        assert want in paths, want
    assert sum(p.startswith("ConwayCertsFailure") for p in paths) == 19
    assert sum(p.startswith("ConwayGovFailure") for p in paths) == 23
    assert len(haskell_missing_vkey_witnesses()) == 13


# ---------------------------------------------------------------------------
# What the golden vector tells apart (gap G2: tag 7, voters, pool owners)
# ---------------------------------------------------------------------------


def haskell_missing_vkey_witnesses() -> frozenset[bytes]:
    """The key hashes of the golden case's ``MissingVKeyWitnessesUTXOW`` (``[1, [2, set]]``)."""
    items = failures(era_local(bytes.fromhex(BY_NAME["golden-tx"]["err_cbor"])))
    (item,) = [
        cbor2.loads(i)
        for i in items
        if constructor_path(i) == "ConwayUtxowFailure/MissingVKeyWitnessesUTXOW"
    ]
    s = item[1][1]
    return frozenset(bytes(k) for k in (s.value if isinstance(s, cbor2.CBORTag) else s))


def _needed_by_source() -> dict[str, frozenset[bytes]]:
    """The golden case's ``getConwayWitsVKeyNeeded`` as vibe computes it, by where each key comes from."""
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.conway import utxo as cu
    from vibe.cardano.ledger.eras.conway.tx_cert import RegPool

    body = txdiff._decode_conway_tx(_tx("golden-tx")).body.raw
    out: dict[str, set[bytes]] = {}

    def add(source: str, k: Any) -> None:
        if k is not None:
            out.setdefault(source, set()).add(bytes(k))

    for cert in body.certs:
        add(f"cert {type(cert).__name__}", cu.get_vkey_witness_conway_tx_cert(cert))
        if isinstance(cert, RegPool):
            for owner in cert.params.spp_owners:
                add("pool owner", owner)
    vp = body.voting_procedures
    for voter in vp.procedures:
        one = cu.voter_witnesses(dc.replace(vp, procedures={voter: vp.procedures[voter]}))
        add(f"voter {type(voter).__name__}", next(iter(one), None))
    for k in body.req_signer_hashes:
        add("required signer", k)
    for account in body.withdrawals:
        add("withdrawal", cu._cred_key_hash(account.account_id.credential))
    utxo = UTxO(_nes(_key("golden-tx")).nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo)
    for txin in body.spend_inputs | body.collateral_inputs:
        add("input", cu._input_author(utxo.un_utxo[txin]))
    whole = cu.get_conway_wits_vkey_needed(utxo, body)
    assert frozenset().union(*out.values()) == whole
    return {k: frozenset(v) for k, v in out.items()}


def test_golden_tx_needed_key_hashes_by_source() -> None:
    """Which needed-witness sources the golden vector tells apart.

    vibe's needed set minus the transaction's witnesses is Haskell's
    ``MissingVKeyWitnessesUTXOW`` set (13 keys). A source is *told apart* when it alone
    contributes a key Haskell reports missing: dropping it from vibe changes the error
    bytes. Only five are: the stake-pool voter, the required signer, the spent input,
    and the tag-2 and tag-11 delegations. Every other source shares its key with another
    one: the tag-7 registration (``ConwayRegCert`` with a deposit) and the DRep voter
    with the tag-8 deregistration; the committee voter with a delegation; tags 14 and 15
    with each other, tags 16, 17 and 18 with each other; the pool owner, the pool
    certificates and the withdrawal are the one key the transaction does sign. So this
    vector pins the stake-pool voter half of G2; the tag-7, committee-voter, DRep-voter
    and pool-owner sub-cases have their own Haskell answers in the gate corpus (generator
    version 3, M7.4.21d: test_tx_corpus.py, ``test_the_g2_kinds_kill_a_needed_witness_mutant``).
    """
    by_source = _needed_by_source()
    missing = haskell_missing_vkey_witnesses()
    told_apart = set()
    for source, keys in by_source.items():
        others = frozenset().union(*(v for s, v in by_source.items() if s != source))
        if (keys - others) & missing:
            told_apart.add(source)
    assert told_apart == {
        "voter StakePoolVoter",
        "required signer",
        "input",
        "cert ConwayDelegCert",
        "cert ConwayRegDelegCert",
    }
    for shared in ("cert ConwayRegCert", "voter DRepVoter", "voter CommitteeVoter", "pool owner"):
        assert shared in by_source, shared
    witnessed = frozenset().union(*by_source.values()) - missing
    assert len(witnessed) == 1 and by_source["pool owner"] == witnessed
    assert frozenset().union(*by_source.values()) - witnessed == missing


@contextmanager
def _patched(module: Any, name: str, fn: Callable[..., Any]) -> Iterator[None]:
    old = getattr(module, name)
    setattr(module, name, fn)
    try:
        yield
    finally:
        setattr(module, name, old)


@pytest.mark.parametrize("path", [mempool_error, library_error], ids=["mempool", "library"])
def test_dropping_the_stake_pool_voter_changes_the_error(path: Callable[[str], Any]) -> None:
    """Mutation: a ``voterWitnesses`` (Conway/UTxO.hs:182-194) without the stake-pool voter
    gives a different ``MissingVKeyWitnessesUTXOW`` and nothing else.
    """
    from vibe.cardano.ledger.eras.conway import utxo as cu
    from vibe.cardano.ledger.eras.conway.governance.procedures import StakePoolVoter

    real = cu.voter_witnesses

    def without_pools(vp: Any) -> frozenset[bytes]:
        kept = {v: p for v, p in vp.procedures.items() if not isinstance(v, StakePoolVoter)}
        return real(dc.replace(vp, procedures=kept))

    want = era_local(bytes.fromhex(BY_NAME["golden-tx"]["err_cbor"]))
    with _patched(cu, "voter_witnesses", without_pools):
        got = path("golden-tx")
    assert got is not None
    got_era = era_local(got) if got.startswith(ENVELOPE) else got
    diff = differing_constructors(failures(want), failures(got_era))
    assert [d.split()[2] for d in diff] == ["ConwayUtxowFailure/MissingVKeyWitnessesUTXOW"] * 2
