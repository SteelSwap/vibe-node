"""NEWEPOCH on states the nine devnet boundaries do not reach, frozen from the 11.2.4 ledger.

Module M7.4.23 (VNODE-688; findings EPOCH-01, BHFC-8). The epoch-boundary vectors
(``epoch_boundary_vectors``) tick nine devnet pre-states across one boundary each; the
tick vectors (``tick_vectors``, M7.4.24) tick some of them to slots inside an epoch.
These cases give Conway's ``newEpochTransition`` (Conway Rules/NewEpoch.hs:133-188) the
rest of its inputs:

* **edited pre-states** (``chain-e1``, slot 873, ticked to 1000) from
  :data:`vibe.tools.oracle.epoch_boundary_mutations.NEWEPOCH_MUTATIONS`: a donation
  (``donation``) and a single reaped pool (``reap-one``);
* **a ``Complete`` reward update** (``complete-rupd``): ``chain-e1`` ticked to 901, where
  RUPD starts the pulser (``startStep``, Shelley Rules/Rupd.hs:118-130), then re-loaded
  and ticked one slot at a time (each ``pulseStep``, :131-136) until Haskell's
  ``nesRu`` is ``Complete`` (``pulseStep`` of a done pulser is ``completeStep``,
  PulsingReward.hs:217-235), then ticked to the boundary, so NEWEPOCH takes the
  ``SJust (Complete ru')`` branch (NewEpoch.hs:174);
* **proposals** (``ratify-<case>-e3``): each of ``ratify_vectors``' thirteen states
  (the devnet-conway snapshot at slot 1349 with a committee, DReps, the Imp thresholds
  and proposals with votes written in) ticked to 1500: the boundary keeps the working
  proposals (the extracted pulser holds none), so ``updateNumDormantEpochs`` does not
  count (Epoch.hs:201-205), the committee comes from the enact state and
  ``updateCommitteeState`` keeps only its members' hot keys (:322-325, :423-427);
* **chained boundaries** (``ratify-<case>-e4``): Haskell's own state after that tick
  (``nes_cbor``, its UTxO moved back to the table) written as a new snapshot whose ledger
  tip is slot 1999 (the last slot of epoch 3), loaded and ticked to 2000, the next
  boundary. There EPOCH acts on what RATIFY decided one boundary earlier: enacted
  treasury withdrawals paid (``applyEnactedWithdrawals``, :213-246), enacted and expired
  actions removed and their deposits returned or left unclaimed (``returnProposalDeposits``,
  :183-197), the committee, constitution and parameters from the enact state, a
  ``DefinitePParamsUpdate`` that TICK solidified from the prediction adopted
  (``nextEpochPParams``, :322-329), a hard fork's HARDFORK (:371-375). In
  ``ratify_vectors``' world the withdrawal and return accounts are unregistered, so the
  money stays in the treasury; ``ratify-<case>-e4-registered`` (:data:`PAYING_CASES`)
  registers them in Haskell's state first (:func:`register_targets`), so they are paid;
* **a genesis where NEWEPOCH runs before the point of no return** (``security_param``
  1): with ``k = 1`` the stability window is 60 slots, so ``getTheSlotOfNoReturn`` of
  epoch 1 is slot 880 (Slot.hs:106-114) and a tick to 874 runs NEWEPOCH's non-boundary
  branch on an unsolidified ``PotentialPParamsUpdate`` (the ``potential`` mutation):
  ``predictFuturePParams`` replaces it (Governance.hs:300-327) where the devnet genesis
  (``2 × 300 ≥ 500``) always solidifies first (Tick.hs:141-156). The tick to 880 is the
  contrast: solidified first, then the identity branch;
* **a skipped epoch** (``security_param`` 20): the safe zone (1200 slots) lets
  ``chain-e1`` (epoch 1) be ticked to 1500 (epoch 3): ``eNo /= succ eL``, so NEWEPOCH
  only pulses the DRep pulser and re-predicts (NewEpoch.hs:161-166) and the state stays
  in epoch 1.

The edited genesis is the fixture's ``shelley-genesis.json`` with ``securityParam``
replaced in its text, and ``configuration.yaml``'s ``ShelleyGenesisHash`` set to the
Blake2b-256 of the edited file; the offline test rebuilds it the same way
(:func:`edited_env`). A re-written snapshot keeps the source's header state and tables
(the tick does not touch the UTxO) and is checked before it is used: Haskell must load
back exactly the state it answered (:func:`restate`).

Each case freezes ``pre.nes.cbor`` (Haskell's ``NewEpochState`` of the state it loaded
for the last tick), ``post.nes.cbor`` and ``post.pd.cbor`` (after that tick) under
tests/conformance/vectors/ledger/newepoch/<case>/; meta.json names the pinned image
and every file. The offline test
packages/vibe-cardano/tests/ledger/eras/conway/test_newepoch_vectors.py runs vibe's
TICK (``apply_tick``) on the pre-state with the case's globals and compares the whole
post-state byte for byte.

Usage (needs a pinned oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.newepoch_vectors --freeze   # record every case
    python -m vibe.tools.oracle.newepoch_vectors --check    # recompute, compare bytes
"""

from __future__ import annotations

import argparse
import dataclasses as dc
import hashlib
import json
import re
import shutil
import sys
import tempfile
import zlib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vibe.tools.oracle.epoch_boundary_mutations import write_mutated_snapshot
from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
LEDGER = REPO / "tests/conformance/vectors/ledger"
VECTORS = LEDGER / "newepoch"
META = VECTORS / "meta.json"
CHAIN = "epoch-boundary/chain"
CHAIN_E1 = "873_db-analyser"
DEVNET = "devnet-conway"
#: The ledger tip a chained snapshot is re-written at: the last slot of epoch 3, so the
#: HFC horizon (a safe zone of 300 slots, rounded up to an epoch) covers epoch 4.
CHAIN_TIP = 1999
#: At most this many one-slot ticks to reach a ``Complete`` reward update.
MAX_PULSES = 20
RATIFY_CASES = (
    "mixed",
    "no_confidence",
    "update_committee",
    "constitution",
    "hard_fork",
    "committee_too_small",
    "committee_too_small_update",
    "no_committee",
    "elect_committee",
    "bootstrap",
    "zero_thresholds",
    "edges",
    "word64",
)
#: The RATIFY states whose enacted actions pay someone at the next boundary (withdrawals
#: or returned deposits); the targets are unregistered in ``ratify_vectors``' world,
#: so ``ratify-<case>-e4`` leaves the money in the treasury. ``-e4-registered`` registers
#: them first, so ``applyEnactedWithdrawals`` and ``returnProposalDeposits`` pay out.
PAYING_CASES = ("mixed", "no_confidence", "bootstrap", "edges")


@dc.dataclass(frozen=True)
class Case:
    """One vector: a source state, the ticks before the frozen one, the frozen tick."""

    name: str
    fixture: str
    tick_slot: int
    mutation: str | None = None
    ratify: str | None = None
    security_param: int | None = None
    #: ``(slot, restate tip)`` ticks before the frozen one: each ticked state is
    #: re-written as a snapshot at the tip and loaded for the next tick.
    before: tuple[tuple[int, int], ...] = ()
    #: Tick one slot at a time from ``before``'s last state until ``nesRu`` is
    #: ``Complete`` (the steps found are recorded in the meta).
    pulse_to_complete: bool = False
    #: Before re-loading a ticked state, register (balance 0, deposit 0) every account
    #: the extracted ratify state pays: the enacted withdrawals' credentials and the
    #: return accounts of the enacted and expired actions (:func:`register_targets`).
    register_targets: bool = False


def cases() -> list[Case]:
    out = [
        Case("donation", CHAIN, 1000, mutation="donation"),
        Case("reap-one", CHAIN, 1000, mutation="reap-one"),
        Case("complete-rupd", CHAIN, 1000, before=((901, 901),), pulse_to_complete=True),
        Case("predict-k1-t874", CHAIN, 874, mutation="potential", security_param=1),
        Case("predict-k1-t880", CHAIN, 880, mutation="potential", security_param=1),
        Case("skip-k20-t1500", CHAIN, 1500, security_param=20),
    ]
    for r in RATIFY_CASES:
        out.append(Case(f"ratify-{r}-e3", DEVNET, 1500, ratify=r))
        out.append(Case(f"ratify-{r}-e4", DEVNET, 2000, ratify=r, before=((1500, CHAIN_TIP),)))
    for r in PAYING_CASES:
        out.append(
            Case(
                f"ratify-{r}-e4-registered",
                DEVNET,
                2000,
                ratify=r,
                before=((1500, CHAIN_TIP),),
                register_targets=True,
            )
        )
    return out


# -- the edited genesis ------------------------------------------------------------------------


def edited_env(src: Path, dst: Path, security_param: int) -> Path:
    """``src``'s config directory with ``securityParam`` set in ``shelley-genesis.json``
    (a text edit, nothing else changes) and ``ShelleyGenesisHash`` updated to match.
    """
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        shutil.copy2(f, dst / f.name)
    text = (src / "shelley-genesis.json").read_text()
    new, n = re.subn(r'"securityParam": \d+', f'"securityParam": {security_param}', text)
    if n != 1:
        raise ValueError("expected one securityParam in shelley-genesis.json")
    (dst / "shelley-genesis.json").write_text(new)
    h = hashlib.blake2b(new.encode(), digest_size=32).hexdigest()
    cfg = (src / "configuration.yaml").read_text()
    cfg2, n = re.subn(r'"ShelleyGenesisHash": "[0-9a-f]{64}"', f'"ShelleyGenesisHash": "{h}"', cfg)
    if n != 1:
        raise ValueError("expected one ShelleyGenesisHash in configuration.yaml")
    (dst / "configuration.yaml").write_text(cfg2)
    return dst


# -- re-written snapshots ----------------------------------------------------------------------


def restate(src: Path, dst_parent: Path, nes_cbor: bytes, tip_slot: int) -> Path:
    """``src``'s snapshot with Haskell's ``NewEpochState`` ``nes_cbor`` (its UTxO moved
    back to the table: the table is ``src``'s, which no tick changes) and its ledger tip
    at ``tip_slot`` (block number and hash kept). The header state is ``src``'s.

    The directory is named ``<tip_slot>_restate`` (``snapshotFromPath``); ``meta``'s
    checksum is recomputed (``crcOfConcat``, Storage/LedgerDB/Snapshots.hs:212-249).
    """
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        encode_snapshot_state,
    )
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    data = (src / "state").read_bytes()
    st = decode_snapshot_state(data)
    if encode_snapshot_state(st) != data:
        raise ValueError(f"{src}: the state file does not round-trip")
    nes = nes_codec.decode_new_epoch_state(nes_cbor, nes_codec.CONWAY)
    if nes_codec.encode_new_epoch_state(nes, nes_codec.CONWAY) != nes_cbor:
        raise ValueError("Haskell's NewEpochState does not round-trip through vibe's codec")
    es = nes.nes_es
    ls = es.es_l_state
    us = dc.replace(ls.ls_utxo_state, utxos_utxo=UTxO({}))
    nes2 = dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_utxo_state=us)))
    cur = st.ledger_state.current
    sls = cur.current_state
    tip = sls.shelley_ledger_tip
    if tip is None:
        raise ValueError(f"{src}: the ledger tip is Origin")
    sls2 = dc.replace(
        sls,
        shelley_ledger_tip=dc.replace(tip, shelley_tip_slot_no=tip_slot),
        shelley_ledger_state=nes2,
    )
    ledger = dc.replace(st.ledger_state, current=dc.replace(cur, current_state=sls2))
    new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
    out = dst_parent / f"{tip_slot}_restate"
    out.mkdir(parents=True)
    tables = (src / "tables").read_bytes()
    (out / "state").write_bytes(new)
    (out / "tables").write_bytes(tables)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(new)}{zlib.crc32(tables)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out


def register_targets(nes_cbor: bytes) -> bytes:
    """Haskell's ``NewEpochState`` with an account (balance 0, deposit 0, no delegations)
    for every credential the next boundary may pay: the DRep pulser's enacted withdrawals
    (``ensWithdrawals`` of its ``RatifyState``, Epoch.hs:213-246) and the return account
    of every working proposal (the removed ones are refunded, ``returnProposalDeposits``,
    :183-197).
    Registered accounts are left as they are. Written with vibe's codecs (the gov state
    stays Haskell's bytes).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_actions
    from vibe.cardano.ledger.eras.conway.governance.state import (
        decode_conway_gov_state,
        get_ratify_state,
    )
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec

    nes = nes_codec.decode_new_epoch_state(nes_cbor, nes_codec.CONWAY)
    es = nes.nes_es
    ls = es.es_l_state
    raw = ls.ls_utxo_state.utxos_gov_state.raw
    gov = decode_full(nes_codec.CONWAY.version, "ConwayGovState", decode_conway_gov_state, raw)
    rs = get_ratify_state(gov)
    targets = list(rs.rs_enact_state.ens_withdrawals)
    for gas in proposals_actions(gov.cgs_proposals):
        targets.append(gas.gas_proposal_procedure.return_addr.account_id.credential)
    cs = ls.ls_cert_state
    acc = cs.dstate.ds_accounts
    have = acc.accounts_map
    new = {t: ConwayAccountState(CompactCoin(0), CompactCoin(0), None, None) for t in targets}
    delta = {t: v for t, v in new.items() if t not in have}
    if not delta:
        raise ValueError("nothing to register")
    cs2 = dc.replace(
        cs, conway_cert_d_state=dc.replace(cs.dstate, ds_accounts=acc.with_delta(delta))
    )
    nes2 = dc.replace(nes, nes_es=dc.replace(es, es_l_state=dc.replace(ls, ls_cert_state=cs2)))
    return nes_codec.encode_new_epoch_state(nes2, nes_codec.CONWAY)


def _is_complete(nes_cbor: bytes) -> bool:
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.cardano.ledger.eras.shelley.reward_update import Complete

    return isinstance(
        nes_codec.decode_new_epoch_state(nes_cbor, nes_codec.CONWAY).nes_ru, Complete
    )


# -- running the oracle ------------------------------------------------------------------------


def _source(c: Case, work: Path) -> Path:
    if c.ratify is not None:
        from vibe.tools.oracle import ratify_vectors as rv

        return rv.case_snapshot(c.ratify, work / "ratify")
    fx = LEDGER / c.fixture
    snap = fx / "snapshot" / CHAIN_E1
    if c.mutation is not None:
        return write_mutated_snapshot(snap, work / "mut", c.mutation)
    return snap


def compute(
    selected: Sequence[Case], image: str | None = None
) -> tuple[dict[str, dict[str, bytes]], dict[str, dict[str, Any]], str, object]:
    """Every case's frozen files, what each run did (tips, slots), the image ID, target."""
    fixtures = sorted({c.fixture for c in selected})
    work = Path(tempfile.mkdtemp(prefix="vibe-newepoch-"))
    mounts = [str((LEDGER / f).resolve()) for f in fixtures] + [str(work.resolve())]
    kw = {} if image is None else {"image": image}
    got: dict[str, dict[str, bytes]] = {}
    runs: dict[str, dict[str, Any]] = {}
    try:
        with SubprocessLedgerOracle(mounts=mounts, **kw) as oracle:

            def load(snap: Path, cfg: Path) -> tuple[str, bytes]:
                s = oracle.load_snapshot(str(snap.resolve()), str(cfg.resolve()))
                return s, bytes.fromhex(str(oracle.digests_detailed(s, nes=True)["nes_cbor"]))

            def tick(s: str, slot: int) -> tuple[bytes, bytes]:
                t = oracle.tick(s, slot)  # type: ignore[call-overload]
                d = oracle.digests_detailed(t, nes=True)
                oracle.drop_state(t)
                return bytes.fromhex(str(d["nes_cbor"])), bytes.fromhex(str(d["pool_distr_cbor"]))

            for c in selected:
                cw = work / c.name
                cw.mkdir()
                env = LEDGER / c.fixture / "env"
                if c.security_param is not None:
                    env = edited_env(env, cw / "env", c.security_param)
                cfg = env / "configuration.yaml"
                snap = _source(c, cw)
                tip = int(snap.name.split("_", 1)[0])
                steps: list[list[int]] = []
                s, pre = load(snap, cfg)

                def step(slot: int, new_tip: int) -> None:
                    nonlocal s, pre, snap, tip
                    post, _pd = tick(s, slot)
                    oracle.drop_state(s)
                    if c.register_targets:
                        post = register_targets(post)
                    snap = restate(snap, cw / f"r{len(steps)}", post, new_tip)
                    s, pre = load(snap, cfg)
                    if pre != post:
                        raise ValueError(f"{c.name}: Haskell does not load back its own state")
                    tip = new_tip
                    steps.append([slot, new_tip])

                for slot, new_tip in c.before:
                    step(slot, new_tip)
                if c.pulse_to_complete:
                    while not _is_complete(pre):
                        if len(steps) > MAX_PULSES:
                            raise ValueError(f"{c.name}: no Complete reward update")
                        step(tip + 1, tip + 1)
                post, pd = tick(s, c.tick_slot)
                oracle.drop_state(s)
                got[c.name] = {"pre.nes.cbor": pre, "post.nes.cbor": post, "post.pd.cbor": pd}
                runs[c.name] = {"tip_slot": tip, "steps": steps}
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return got, runs, require_freezable(iid), target


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true", help="record every case")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--image", help="oracle image (default: VIBE_LEDGER_ORACLE_IMAGE or the pin)")
    p.add_argument("--only", nargs="*", help="these case names only (--check)")
    args = p.parse_args(argv)
    selected = [c for c in cases() if not args.only or c.name in args.only]
    got, runs, iid, target = compute(selected, args.image)
    if args.check:
        bad = [
            f"{name}/{f}"
            for name, files in got.items()
            for f, data in files.items()
            if not (VECTORS / name / f).exists() or (VECTORS / name / f).read_bytes() != data
        ]
        meta = json.loads(META.read_text())
        frozen = {c["name"]: c for c in meta["cases"]}
        bad += [
            f"{name}: steps {r['steps']}"
            for name, r in runs.items()
            if frozen.get(name, {}).get("steps") != r["steps"]
        ]
        print(f"{len(got)} cases; image {iid} (frozen with {meta['oracle']['image_id']})")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    if args.only:
        print("--freeze records every case; --only is for --check", file=sys.stderr)
        return 2
    shutil.rmtree(VECTORS, ignore_errors=True)
    for name, files in got.items():
        d = VECTORS / name
        d.mkdir(parents=True)
        for f, data in files.items():
            (d / f).write_bytes(data)
    meta = {
        # The pinned image's ID, never a tag (a tag can name any build).
        "oracle": {"image_id": iid, "target": target},
        "generator": "python -m vibe.tools.oracle.newepoch_vectors",
        "cases": [
            {
                **{k: v for k, v in dc.asdict(c).items() if k != "before"},
                **runs[c.name],
                "sha256": {f: hashlib.sha256(data).hexdigest() for f, data in got[c.name].items()},
            }
            for c in selected
        ],
        # The files this record vouches for, by path (the evidence gate, m7.0.15b).
        "covers": sorted(f"{name}/{f}" for name, files in got.items() for f in files),
    }
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(got)} cases into {VECTORS.relative_to(REPO)} with {iid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
