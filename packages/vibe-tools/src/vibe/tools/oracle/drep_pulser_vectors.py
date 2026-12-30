"""Freeze Haskell's DRep pulser over states built for it (plan module m7.4.16, VNODE-544).

The ledger oracle loads a V2 snapshot (``load_snapshot``) and ticks it across the epoch
boundary (``tick``: ``applyChainTick``, so TICK, NEWEPOCH and EPOCH run). EPOCH ends
with ``setFreshDRepPulsingState`` (Conway/Rules/Epoch.hs:376), so the ticked state holds
a fresh ``DRPulsing`` whose snapshot is the boundary state; ``digests`` with ``nes``
answers the ``NewEpochState``, whose encoder finishes the pulser (``finishDRepPulser``:
``computeDRepDistr`` over every account, then RATIFY) and writes ``DRComplete``
(DRepPulser.hs:468-472). The offline test (``test_drep_pulser_oracle.py``) rebuilds the
pulser from that same ``NewEpochState`` with vibe, pulses it, and requires vibe's
``psDRepDistr``, ``psPoolDistr``, ``psDRepState`` and ``psProposals`` to be Haskell's
bytes.

Cases (all from the Conway devnet's db-analyser snapshot at slot 1349, epoch 2, ticked
to slot 1500, the first slot of epoch 3):

* ``control``: the devnet state as it is (one registered DRep, three pools);
* ``synthetic``: the devnet state with three more registered DReps (key and script
  credentials), 48 more accounts delegating to every kind of DRep (registered,
  unregistered, ``AlwaysAbstain``, ``AlwaysNoConfidence``, none) and to registered,
  unregistered and no pools, instant stake for some of them (and for a credential with
  no account), and six ``InfoAction`` proposals whose deposits return to accounts with
  and without pools and DReps, twice to one account, and to a credential with no account;
* ``word64``: two accounts delegating to ``AlwaysAbstain`` with balances and instant
  stake near ``2^64`` and a deposit of ``2^62``, so the ``CompactCoin`` sums wrap
  (``Sum Word64``). (A first version also gave them a pool and two deposits near
  ``2^64``: Haskell then wrote a deposit pot above ``2^64`` as a CBOR bignum, which
  ``Coin``'s own ``decodeWord64`` cannot read back, so that state is not reachable.)

The states are built with vibe's own ``NewEpochState`` codec (byte-identical to
Haskell's on every golden, m7.4.4) and spliced into the snapshot's ``state`` file; the
proposals are spliced into the undecoded governance state as hand-written CBOR
(``GovActionState``, Procedures.hs:333-343; vibe's typed ``AccountAddress`` encoder is
m7.1.4's and not on ``main`` yet).

Usage (needs the pinned oracle image)::

    python -m vibe.tools.oracle.drep_pulser_vectors          # write
    python -m vibe.tools.oracle.drep_pulser_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import sys
import tempfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
VECTORS = REPO / "tests/conformance/vectors/ledger"
DEVNET = VECTORS / "devnet-conway"
OUT_DIR = VECTORS / "drep-pulser"
OUT = OUT_DIR / "ticked.oracle.jsonl"
META = OUT_DIR / "ticked.oracle.meta.json"
TICK_SLOT = 1500
W64 = 1 << 64


def h28(tag: str, i: int) -> bytes:
    return hashlib.blake2b(f"vibe-drep-pulser-{tag}-{i}".encode(), digest_size=28).digest()


def _snapshot_dir() -> Path:
    return next((DEVNET / "snapshot").iterdir())


def nes_span(state: bytes) -> tuple[int, int]:
    """``(start, end)`` of the ``NewEpochState`` in a V2 snapshot ``state`` file.

    ``[1, ExtLedgerState]``; ``ExtLedgerState`` is ``[ledger, header state, peras state]``;
    the ledger is the HFC telescope, whose last ``[bound, state]`` is the current era;
    a Shelley-based state is ``[2, [tip, NewEpochState, transition]]``.
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(state, 2)
    assert (d.decode_list_len(), d.decode_word()) == (2, 1)
    assert d.decode_list_len() == 3
    n = d.decode_list_len()
    for _ in range(n - 1):
        d.decode_term()
    assert d.decode_list_len() == 2
    d.decode_term()
    assert d.decode_list_len() == 2
    assert d.decode_word() == 2
    assert d.decode_list_len() == 3
    d.decode_term()
    start = d.offset()
    d.decode_term()
    return start, d.offset()


def _gov_action_state(i: int, deposit: int, cred: Any) -> bytes:
    """``EncCBOR (GovActionState era)`` of an ``InfoAction`` (Procedures.hs:333-343)."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.credential import credential_hash, is_script_hash_obj

    is_script = is_script_hash_obj(cred)
    h = credential_hash(cred)
    e = Encoder(Version(9))
    e.encode_list_len(7)
    e.encode_list_len(2)  # GovActionId
    e.encode_bytes(hashlib.blake2b(f"vibe-drep-pulser-tx-{i}".encode(), digest_size=32).digest())
    e.encode_word(0)
    for _ in range(3):  # committee, DRep and pool votes
        e.encode_map_len(0)
    e.encode_list_len(4)  # ProposalProcedure
    e.encode_word(deposit)
    e.encode_bytes(bytes([0xF0 if is_script else 0xE0]) + bytes(h))  # testnet account address
    e.encode_list_len(1)
    e.encode_word(6)  # InfoAction
    e.encode_list_len(2)  # Anchor
    e.encode_string("")
    e.encode_bytes(bytes(32))
    e.encode_word(2)  # proposed in
    e.encode_word(30)  # expires after
    return e.result()


def _with_proposals(gov_raw: bytes, extra: list[bytes]) -> bytes:
    """The ``ConwayGovState`` with ``extra`` appended to its proposals' ``OMap``."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    d = VersionedDecoder(gov_raw, 9)
    n = d.decode_list_len()
    assert n == 7
    head = gov_raw[: d.offset()]
    assert d.decode_list_len() == 2
    roots_start = d.offset()
    d.decode_term()
    roots = gov_raw[roots_start : d.offset()]
    items: list[bytes] = []
    m = d.decode_list_len()
    for _ in range(m):
        s = d.offset()
        d.decode_term()
        items.append(gov_raw[s : d.offset()])
    rest = gov_raw[d.offset() :]
    items += extra
    e = Encoder(Version(9))
    e.encode_list_len(len(items))
    return head + b"\x82" + roots + e.result() + b"".join(items) + rest


def _edit(nes: Any, fn: Callable[[dict[str, Any]], None]) -> Any:
    """Apply ``fn`` to the state's maps (as dicts) and rebuild the ``NewEpochState``."""
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts
    from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
    from vibe.tools.oracle.gov_state_edit import gov_state_bytes, gov_state_from_bytes

    es = nes.nes_es
    ls = es.es_l_state
    cs = ls.ls_cert_state
    us = ls.ls_utxo_state
    parts: dict[str, Any] = {
        "accounts": dict(cs.dstate.ds_accounts.ca_states),
        "instant": dict(us.utxos_instant_stake.cis_credential_stake),
        "dreps": dict(cs.vstate.vs_dreps),
        "pools": dict(cs.pstate.ps_stake_pools),
        "gov_raw": gov_state_bytes(us.utxos_gov_state),
        "proposals": [],
    }
    fn(parts)
    gov = gov_state_from_bytes(_with_proposals(parts["gov_raw"], parts["proposals"]))
    cs2 = dataclasses.replace(
        cs,
        conway_cert_d_state=dataclasses.replace(
            cs.dstate, ds_accounts=ConwayAccounts(parts["accounts"])
        ),
        conway_cert_v_state=dataclasses.replace(cs.vstate, vs_dreps=parts["dreps"]),
        conway_cert_p_state=dataclasses.replace(cs.pstate, ps_stake_pools=parts["pools"]),
    )
    us2 = dataclasses.replace(
        us,
        utxos_gov_state=gov,
        utxos_instant_stake=ConwayInstantStake(parts["instant"]),
    )
    ls2 = dataclasses.replace(ls, ls_utxo_state=us2, ls_cert_state=cs2)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls2))


def _delegate(parts: dict[str, Any], cred: Any, account: Any) -> None:
    """Add an account; keep the DRep's and the pool's delegator sets consistent."""
    from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash, DRepScriptHash

    parts["accounts"][cred] = account
    d = account.drep_delegation
    if isinstance(d, (DRepKeyHash, DRepScriptHash)):
        dc = (
            key_hash_obj(d.key_hash)
            if isinstance(d, DRepKeyHash)
            else script_hash_obj(d.script_hash)
        )
        if dc in parts["dreps"]:
            st = parts["dreps"][dc]
            parts["dreps"][dc] = dataclasses.replace(st, drep_delegs=st.drep_delegs | {cred})
    p = account.stake_pool_delegation
    if p is not None and p in parts["pools"]:
        sp = parts["pools"][p]
        parts["pools"][p] = dataclasses.replace(sp, sps_delegators=sp.sps_delegators | {cred})


def _synthetic(parts: dict[str, Any]) -> None:
    from vibe.cardano.core_types import KeyHash, ScriptHash
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        DRepAlwaysAbstain,
        DRepAlwaysNoConfidence,
        DRepKeyHash,
        DRepScriptHash,
    )

    d1, d2 = KeyHash(h28("drep", 1)), KeyHash(h28("drep", 2))
    d3 = ScriptHash(h28("drep", 3))
    unreg = KeyHash(h28("drep", 4))
    for c in (key_hash_obj(d1), key_hash_obj(d2), script_hash_obj(d3)):
        parts["dreps"][c] = DRepState(40, None, CompactCoin(1_000_000), frozenset())
    dreps = [
        DRepKeyHash(d1),
        DRepKeyHash(d2),
        DRepScriptHash(d3),
        DRepKeyHash(unreg),
        DRepAlwaysAbstain(),
        DRepAlwaysNoConfidence(),
        None,
    ]
    pools = [*sorted(parts["pools"]), KeyHash(h28("pool", 9)), None]
    creds = []
    for i in range(48):
        c = (
            script_hash_obj(ScriptHash(h28("acct", i)))
            if i % 5 == 0
            else key_hash_obj(KeyHash(h28("acct", i)))
        )
        creds.append(c)
        balance = (i * 7_919_993) % 50_000_000 if i % 4 else 0
        account = ConwayAccountState(
            CompactCoin(balance), CompactCoin(400_000), pools[i % len(pools)], dreps[i % 7]
        )
        _delegate(parts, c, account)
        if i % 3:
            parts["instant"][c] = CompactCoin(1_000_000 + i * 104_729)
    parts["instant"][key_hash_obj(KeyHash(h28("no-account", 0)))] = CompactCoin(77_000_000)
    returns = [
        creds[1],
        creds[2],
        creds[6],
        creds[6],
        creds[13],
        key_hash_obj(KeyHash(h28("x", 0))),
    ]
    parts["proposals"] += [
        _gov_action_state(i, 1_000_000 + i * 1_111, c) for i, c in enumerate(returns)
    ]


def _word64(parts: dict[str, Any]) -> None:
    """Two ``AlwaysAbstain`` accounts whose instant stake, deposit and balance sum past
    ``2^64``; no pool delegation, so the stake snapshots (``Coin`` totals) and the
    deposit pot stay below ``2^64`` and the state still decodes (``Coin`` decodes a
    ``Word64``).
    """
    from vibe.cardano.core_types import KeyHash
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepAlwaysAbstain

    big = [key_hash_obj(KeyHash(h28("big", i))) for i in range(2)]
    for i, c in enumerate(big):
        _delegate(
            parts,
            c,
            ConwayAccountState(
                CompactCoin(W64 - 1 - i), CompactCoin(400_000), None, DRepAlwaysAbstain()
            ),
        )
        parts["instant"][c] = CompactCoin(W64 - 3)
    parts["proposals"].append(_gov_action_state(100, W64 // 4, big[0]))


CASES: dict[str, Callable[[dict[str, Any]], None] | None] = {
    "control": None,
    "synthetic": _synthetic,
    "word64": _word64,
}


def case_snapshot(name: str, work: Path) -> Path:
    """The devnet snapshot with case ``name``'s state spliced into its ``state`` file."""
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    src = _snapshot_dir()
    data = (src / "state").read_bytes()
    edit = CASES[name]
    if edit is not None:
        s, e = nes_span(data)
        nes = nes_codec.decode_new_epoch_state(data[s:e], nes_codec.CONWAY)
        new_nes = nes_codec.encode_new_epoch_state(_edit(nes, edit), nes_codec.CONWAY)
        data = data[:s] + new_nes + data[e:]
    tables = (src / "tables").read_bytes()
    d = work / name / src.name
    d.mkdir(parents=True)
    (d / "state").write_bytes(data)
    (d / "tables").write_bytes(tables)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(data)}{zlib.crc32(tables)}".encode())
    (d / "meta").write_text(json.dumps(meta))
    return d


def run(image: str = DEFAULT_IMAGE) -> tuple[list[dict[str, Any]], str]:
    """Load, tick and read back every case; returns the rows and the image ID."""
    rows: list[dict[str, Any]] = []
    config = DEVNET / "env/configuration.yaml"
    with tempfile.TemporaryDirectory(prefix="vibe-drep-pulser-") as tmp:
        work = Path(tmp)
        snaps = {name: case_snapshot(name, work) for name in CASES}
        with SubprocessLedgerOracle(image=image, mounts=[str(work), str(DEVNET)]) as o:
            iid = o.image_id
            for name, snap in snaps.items():
                sid = o.load_snapshot(str(snap), str(config))
                tid = o.tick(sid, TICK_SLOT)
                nes = o.digests_detailed(tid, nes=True)["nes_cbor"]
                rows.append({"case": name, "tick_slot": TICK_SLOT, "nes_cbor": nes})
                o.drop_state(tid)
                o.drop_state(sid)
    assert iid is not None
    return rows, iid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="compare the frozen vectors")
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    args = ap.parse_args(argv)
    rows, iid = run(args.image)
    if args.check:
        frozen = [json.loads(line) for line in OUT.read_text().splitlines()]
        if frozen != rows:
            print("DRep pulser vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(rows)} vectors agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
    META.write_text(
        json.dumps(
            {
                "oracle": {
                    "image_id": iid,
                    "target": "cardano-node 11.2.4",
                    "ops": ["load_snapshot", "tick", "digests"],
                },
                "source_snapshot": str(_snapshot_dir().relative_to(REPO)),
                "tick_slot": TICK_SLOT,
                "cases": [r["case"] for r in rows],
                "generator": "python -m vibe.tools.oracle.drep_pulser_vectors",
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(rows)} vectors with {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
