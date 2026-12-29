"""M7.4.16 (VNODE-544): vibe's DRep pulser against Haskell's, offline.

``tests/conformance/vectors/ledger/drep-pulser/ticked.oracle.jsonl`` holds, for each
case, the ``NewEpochState`` the 11.2.4 ledger oracle answered after ticking a devnet
snapshot across an epoch boundary (``python -m vibe.tools.oracle.drep_pulser_vectors``;
cases in its docstring). EPOCH ends with ``setFreshDRepPulsingState``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Epoch.hs:376),
so that state's inputs are the pulser's, and its ``DRComplete`` is Haskell's
``finishDRepPulser`` of that fresh pulser (the encoder finishes it, DRepPulser.hs:468-472).

From the same state vibe builds the fresh pulser (``fresh_drep_pulser``, in memory and
over the store's frozen ``drep_pulser`` group, paged by key), pulses it once per tick with
Haskell's pulse size, and after every pulse requires ``psDRepDistr``, ``psPoolDistr``,
``psDRepState`` and ``psProposals`` to be Haskell's bytes.

Leaves the state codec does not type yet (the governance state, m7.4.3's typed codec
waits on m7.1.4's credential and address codecs) are read here by a stand-in walk over
the CBOR: the proposals' ids, deposits and return addresses (Procedures.hs:333-343,
567-589), and the ``DRComplete``/``PulsingSnapshot`` field slices (DRepPulser.hs:147-172,
468-489).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder, encode_map
from vibe.cardano.core_types import KeyHash, ScriptHash, TxId
from vibe.cardano.ledger.core.address import AccountAddress, AccountId
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state_codec import cred_ord, enc_credential
from vibe.cardano.ledger.eras.conway.governance import _wire as w
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRComplete,
    DRPulsing,
    complete_drep_pulsing_state,
    drep_pulse_size,
    finish_pulsing_snapshot,
    fresh_drep_pulser,
    pulse_drep_pulsing_state,
)
from vibe.cardano.ledger.eras.conway.governance.procedures import (
    Anchor,
    GovActionId,
    InfoAction,
    ProposalProcedure,
)
from vibe.cardano.ledger.eras.conway.governance.proposals import (
    GovActionState,
    empty_proposals,
    proposals_add_action,
)
from vibe.cardano.ledger.eras.conway.state.vstate import enc_drep_state
from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.rows import cred_key
from vibe.cardano.ledger.state_store.snapshots import FrozenMap, ledger_state_groups

pytestmark = pytest.mark.conformance

REPO = Path(__file__).resolve().parents[2]
VECTORS = REPO / "tests/conformance/vectors/ledger/drep-pulser/ticked.oracle.jsonl"
W64 = 1 << 64
DEVNET_K = 5  # tests/conformance/vectors/ledger/devnet-conway/env/shelley-genesis.json
ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines()]


def _slice(d: VersionedDecoder, raw: bytes) -> bytes:
    s = d.offset()
    d.decode_term()
    return raw[s : d.offset()]


def _haskell_pulser_parts(gov_raw: bytes) -> dict[str, Any]:
    """Proposals and the ``DRComplete`` snapshot's field bytes of a ``ConwayGovState``."""
    d = VersionedDecoder(gov_raw, 9)
    assert d.decode_list_len() == 7
    assert d.decode_list_len() == 2  # Proposals: (roots, OMap)
    d.decode_term()
    seq_start = d.offset()
    n = d.decode_list_len_or_indef()
    props: list[GovActionState] = []
    while (len(props) < n) if n is not None else not d.decode_break_or():
        assert d.decode_list_len() == 7
        assert d.decode_list_len() == 2
        gid = GovActionId(TxId(d.decode_bytes()), d.decode_word())
        for _ in range(3):
            d.decode_term()
        assert d.decode_list_len() == 4
        deposit = d.decode_word()
        ra = d.decode_bytes()
        d.decode_term()
        d.decode_term()
        h = ra[1:]
        cred = script_hash_obj(ScriptHash(h)) if ra[0] & 0x10 else key_hash_obj(KeyHash(h))
        props.append(
            GovActionState(
                gid,
                {},
                {},
                {},
                ProposalProcedure(
                    Coin(deposit),
                    AccountAddress(ra[0] & 0x0F, AccountId(cred)),
                    InfoAction(),
                    Anchor("", bytes(32)),
                ),
                d.decode_word(),
                d.decode_word(),
            )
        )
    seq_bytes = gov_raw[seq_start : d.offset()]
    for _ in range(5):
        d.decode_term()
    assert d.decode_list_len() == 2  # DRComplete
    assert d.decode_list_len() == 4  # PulsingSnapshot
    out = {
        "proposals": props,
        "proposals_bytes": seq_bytes,
        "ps_proposals": _slice(d, gov_raw),
        "ps_drep_distr": _slice(d, gov_raw),
        "ps_drep_state": _slice(d, gov_raw),
        "ps_pool_distr": _slice(d, gov_raw),
    }
    return out


def _epoch_state(nes: Any, proposals: list[GovActionState]) -> Any:
    """The epoch state ``fresh_drep_pulser`` reads, with the stand-in gov state."""
    typed = empty_proposals()
    for gas in proposals:
        nxt = proposals_add_action(gas, typed)
        assert nxt is not None
        typed = nxt
    es = nes.nes_es
    ls = es.es_l_state
    gov = SimpleNamespace(
        cgs_proposals=typed,
        cgs_committee=None,
        cgs_constitution=None,
        cgs_cur_pparams=None,
        cgs_prev_pparams=None,
    )
    utxo = SimpleNamespace(
        utxos_instant_stake=ls.ls_utxo_state.utxos_instant_stake, utxos_gov_state=gov
    )
    return SimpleNamespace(
        es_l_state=SimpleNamespace(ls_utxo_state=utxo, ls_cert_state=ls.ls_cert_state),
        es_chain_account_state=es.es_chain_account_state,
    )


def _enc_drep_state_map(m: Any) -> bytes:
    e = Encoder(Version(9))
    encode_map(e, enc_credential, enc_drep_state, m, key=cred_ord)
    return e.result()


def _check_pulses(nes: Any, hs: dict[str, Any]) -> tuple[int, int]:
    es = _epoch_state(nes, hs["proposals"])
    pd = nes.nes_es.es_snapshots.ss_stake_mark_pool_distr
    p = fresh_drep_pulser(nes.nes_el, pd, es, SimpleNamespace(security_parameter=DEVNET_K))
    n = len(nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map)
    assert p.dp_pulse_size == drep_pulse_size(n, DEVNET_K)
    assert p.dp_index == 0 and p.dp_drep_distr == {}
    # the snapshot does not depend on RATIFY (the stand-in gov state has no parameters);
    # the RATIFY half is test_ledger_drep_pulser_ratify.py's (M7.4.16b)
    state: Any = DRPulsing(dataclasses.replace(p, dp_ratify=lambda g, e, rs, s: rs))
    keys = sorted(cred_key(c) for c in p.dp_accounts)
    pulses = 0
    while True:
        snap = finish_pulsing_snapshot(state)
        assert (
            w.enc_map(snap.ps_drep_distr, w.enc_drep, w.enc_compact_coin, w.drep_key)
            == (hs["ps_drep_distr"])
        ), pulses
        assert (
            w.enc_map(snap.ps_pool_distr, w.enc_hash, w.enc_compact_coin) == (hs["ps_pool_distr"])
        ), pulses
        if isinstance(state, DRComplete):
            break
        q = state.pulser
        if isinstance(q.dp_accounts, FrozenMap) and q.dp_index:
            assert q.dp_cursor == keys[min(q.dp_index, n) - 1]  # paged by key
        state = pulse_drep_pulsing_state(state)
        pulses += 1
    assert _enc_drep_state_map(snap.ps_drep_state) == hs["ps_drep_state"]
    assert w.enc_seq(snap.ps_proposals, _gas_bytes(hs)) == hs["ps_proposals"]
    assert hs["ps_proposals"] == hs["proposals_bytes"]  # dpProposals = proposalsActions
    return pulses, p.dp_pulse_size


def _gas_bytes(hs: dict[str, Any]) -> Any:
    """Each proposal's Haskell bytes, by identity (the typed encoder needs m7.1.4)."""
    raw = hs["proposals_bytes"]
    d = VersionedDecoder(raw, 9)
    n = d.decode_list_len_or_indef()
    parts: list[bytes] = []
    while (len(parts) < n) if n is not None else not d.decode_break_or():
        parts.append(_slice(d, raw))
    table = {id(g): b for g, b in zip(hs["proposals"], parts, strict=True)}
    return lambda gas: table[id(gas)]


@pytest.mark.parametrize("row", ROWS, ids=[r["case"] for r in ROWS])
def test_pulser_matches_haskell_in_memory(row: dict[str, Any]) -> None:
    raw = bytes.fromhex(row["nes_cbor"])
    nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY)
    assert nes.nes_el == 3
    hs = _haskell_pulser_parts(nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw)
    pulses, size = _check_pulses(nes, hs)
    n = len(nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map)
    assert pulses == max(1, -(-n // size))
    if row["case"] == "synthetic":
        assert size > 1 and pulses > 2  # the chunking is exercised
        assert len(hs["proposals"]) == 6
        # ledger #4772: delegations to an unregistered DRep credential count for nothing
        from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash
        from vibe.tools.oracle.drep_pulser_vectors import h28

        unreg = DRepKeyHash(KeyHash(h28("drep", 4)))
        accounts = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
        assert any(a.drep_delegation == unreg for a in accounts.values())
        assert unreg not in finish_pulsing_snapshot(DRPulsing(_fresh(nes, hs))).ps_drep_distr
    if row["case"] == "word64":  # the sum really wraps, and Haskell wrapped it too
        abstain = DRepAlwaysAbstain()
        accounts = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
        instant = nes.nes_es.es_l_state.ls_utxo_state.utxos_instant_stake.cis_credential_stake
        deposits: dict[Any, int] = {}
        for gas in hs["proposals"]:
            c = gas.gas_proposal_procedure.return_addr.account_id.credential
            deposits[c] = deposits.get(c, 0) + gas.gas_proposal_procedure.deposit.un_coin
        exact = sum(
            a.balance.un_compact_coin
            + (instant[c].un_compact_coin if c in instant else 0)
            + deposits.get(c, 0)
            for c, a in accounts.items()
            if a.drep_delegation == abstain
        )
        assert exact >= 2 * W64
        got = finish_pulsing_snapshot(DRPulsing(_fresh(nes, hs))).ps_drep_distr[abstain]
        assert got.un_compact_coin == exact % W64


def _fresh(nes: Any, hs: dict[str, Any]) -> Any:
    return fresh_drep_pulser(
        nes.nes_el,
        nes.nes_es.es_snapshots.ss_stake_mark_pool_distr,
        _epoch_state(nes, hs["proposals"]),
        SimpleNamespace(security_parameter=DEVNET_K),
    )


@pytest.mark.parametrize("row", ROWS, ids=[r["case"] for r in ROWS])
def test_pulser_matches_haskell_over_the_store(row: dict[str, Any], tmp_path: Path) -> None:
    raw = bytes.fromhex(row["nes_cbor"])
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY, store)
        gov_raw = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY).nes_es.es_l_state
        hs = _haskell_pulser_parts(gov_raw.ls_utxo_state.utxos_gov_state.raw)
        es = _epoch_state(nes, hs["proposals"])
        pd = nes.nes_es.es_snapshots.ss_stake_mark_pool_distr
        p = fresh_drep_pulser(3, pd, es, SimpleNamespace(security_parameter=DEVNET_K))
        assert isinstance(p.dp_accounts, FrozenMap)
        assert isinstance(p.dp_instant_stake.cis_credential_stake, FrozenMap)
        # a running pulser keeps its frozen group anchored (flushes, rollbacks)
        gid = p.dp_accounts.group.gid
        assert gid not in ledger_state_groups(nes)
        gov = SimpleNamespace(cgs_drep_pulsing_state=DRPulsing(p))
        running = dataclasses.replace(
            nes,
            nes_es=SimpleNamespace(
                es_snapshots=nes.nes_es.es_snapshots,
                es_l_state=SimpleNamespace(ls_utxo_state=SimpleNamespace(utxos_gov_state=gov)),
            ),
        )
        assert gid in ledger_state_groups(running)
        # the completed pulser's psDRepState is that group's dreps table: still anchored
        done = complete_drep_pulsing_state(
            DRPulsing(dataclasses.replace(p, dp_ratify=lambda g, e, rs, s: rs))
        )
        assert isinstance(done, DRComplete)
        assert isinstance(done.snapshot.ps_drep_state, FrozenMap)
        gov_done = SimpleNamespace(cgs_drep_pulsing_state=done)
        completed = dataclasses.replace(
            running,
            nes_es=SimpleNamespace(
                es_snapshots=nes.nes_es.es_snapshots,
                es_l_state=SimpleNamespace(
                    ls_utxo_state=SimpleNamespace(utxos_gov_state=gov_done)
                ),
            ),
        )
        assert gid in ledger_state_groups(completed)
        _check_pulses(nes, hs)


@pytest.mark.parametrize("row", ROWS, ids=[r["case"] for r in ROWS])
def test_finish_over_the_store_reads_many_pages(
    row: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``finishDRepPulser``'s ``Map.drop dpIndex`` read one account per page from the cursor."""
    from vibe.cardano.ledger.eras.conway.governance import drep_pulser

    monkeypatch.setattr(drep_pulser, "_FINISH_PAGE", 1)
    raw = bytes.fromhex(row["nes_cbor"])
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY, store)
        gov_raw = nes_codec.decode_new_epoch_state(raw, nes_codec.CONWAY).nes_es.es_l_state
        hs = _haskell_pulser_parts(gov_raw.ls_utxo_state.utxos_gov_state.raw)
        _check_pulses(nes, hs)
