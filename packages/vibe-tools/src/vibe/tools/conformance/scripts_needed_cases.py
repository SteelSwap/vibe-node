"""Native scripts and scripts needed, judged by 11.2.4's ``applyTx`` (module m7.4.7).

VNODE-469's acceptance asks for the ``evalTimelock`` truth tables (Allegra
Scripts.hs:489-521: ``RequireTimeStart`` without a validity start is false,
``RequireTimeExpire`` without a TTL is false) checked against the 11.2.4
oracle evaluating the same scripts. No oracle op evaluates a timelock alone, so
each script is a minting policy: a Conway transaction mints one token under it
and carries it in its witness set, and the mempool's ``applyTx`` judges the
transaction. ``getConwayScriptsNeeded`` needs the policy
(``getMintingScriptsNeeded``, Alonzo/UTxO.hs:403-411), so UTXOW runs
``validateFailedBabbageScripts`` (Babbage/Rules/Utxow.hs:226-244) on it:
``validateNativeScript`` = ``evalTimelock`` of the vkey witnesses' key hashes
and the body's validity interval (Conway/Tx.hs:91, Allegra/Tx.hs:108-114). A
script that does not hold is named in ``ScriptWitnessNotValidatingUTXOW``;
nothing else in the transaction fails (every key is ours, the fee and the
balance are exact, the validity interval contains the mempool slot).

The state is the M7.4.21 gate corpus's protocol-version 10 state
(:func:`vibe.tools.conformance.tx_corpus.derive_snapshot`, ticked to slot
1350), so vibe's side starts from the corpus's frozen ``pv10/pre.nes.cbor.gz``;
the freeze checks that the oracle's ticked state is that file, byte for byte.

The cases (:func:`cases`), each a function of ``(SEED, family, index)``:

* ``table``: one policy that is a single time lock, for every validity
  interval shape (no bounds, a start, a TTL, both) and every lock slot just
  below, at and above each bound: the truth table of ``lteNegInfty`` and
  ``ltePosInfty`` (Scripts.hs:491-499) inside ``evalTimelock``;
* ``combinator``: the empty ``RequireAllOf`` (true), the empty ``RequireAnyOf``
  (false), ``RequireMOf`` with ``m`` from -1 to one past the list
  (``isValidMOf``: ``m <= 0`` holds at once, Scripts.hs:516-521), over
  signatures that are and are not among the witnesses;
* ``tree``: 1 to 3 policies, each a seeded tree of depth up to 3 over
  signatures, time locks and the three combinators;
* ``purposes``: the certifying and voting parts of ``getConwayScriptsNeeded``
  (Conway/UTxO.hs:75-92) over script credentials. Fresh DReps register (key,
  native-script and the PlutusV3 credential) and vote in the same transaction
  (GOV sees CERTS' state, Conway Rules/Ledger.hs:406-433), with script stake
  registrations beside them. Each Plutus purpose has a redeemer whose index is
  the certificate's position in the ``OSet`` or the voter's in ``Map.keys``
  (``zipAsIxItem``, Alonzo/UTxO.hs:364-368) under Haskell's derived ``Ord
  Voter`` (Procedures.hs:351-355: ``CommitteeVoter < DRepVoter <
  StakePoolVoter``, Credential.hs:98-101: ``ScriptHashObj`` first). A quarter of
  the cases point a redeemer elsewhere (the voters' wire order, a neighbouring
  certificate), and some drop a needed native script or add an unneeded one,
  so Haskell's ``hasExactSetOfRedeemers`` (Alonzo/Rules/Utxow.hs:251-274) and
  ``babbageMissingScripts`` (Babbage/Rules/Utxow.hs:208-223) judge vibe's
  indices and hash sets.

Frozen (tests/conformance/vectors/ledger/scripts-needed/): ``cases.jsonl.gz`` (per
case ``n``, ``family``, ``index``, ``cbor``), ``verdicts.jsonl.gz`` (per case
the stage, the mempool step, the TxId, the era-local ``ApplyTxError`` CBOR,
its constructor classes and Haskell's ``show``) and ``cases.meta.json``
(image ID, seed, source hashes, counts, the pre-state's SHA-256).

Usage (needs the pinned image, infra/ledger-oracle/README.md)::

    python -m vibe.tools.conformance.scripts_needed_cases --freeze
    python -m vibe.tools.conformance.scripts_needed_cases --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from functools import cache
from pathlib import Path
from typing import Any

from vibe.tools.conformance import tx_corpus, tx_corpus_gen
from vibe.tools.conformance.mutations import Item, array, bstr, encode, nint, uint
from vibe.tools.conformance.tx_corpus_gen import Ctx, Draft

__all__ = [
    "COUNTS",
    "OUT",
    "SEED",
    "build",
    "cases",
    "load_cases",
    "load_verdicts",
    "main",
]

REPO = tx_corpus.REPO
OUT = REPO / "tests/conformance/vectors/ledger/scripts-needed"
CASES = OUT / "cases.jsonl.gz"
VERDICTS = OUT / "verdicts.jsonl.gz"
META = OUT / "cases.meta.json"
SEED = 4707
PV = 10
#: Cases per family; ``table`` and ``combinator`` cycle through their rows.
COUNTS = {"table": 48, "combinator": 72, "tree": 480, "purposes": 240}

#: The validity-interval shapes and their bounds around the mempool slot (1350): the
#: start at or before it, the TTL after it (Allegra Rules/Utxo.hs ``inInterval``).
START = 1300
TTL = 1400
SHAPES = ("none", "start", "ttl", "both")


def case_rng(family: str, index: int) -> random.Random:
    """One case's only randomness: SHA-256 of the module, seed, family and index."""
    digest = hashlib.sha256(f"m7.4.7:{SEED}:{family}:{index}".encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


# ---------------------------------------------------------------------------
# Native scripts (Allegra ``Timelock`` CBOR: [0, kh] [1, xs] [2, xs] [3, m, xs]
# [4, slot] [5, slot]; Scripts.hs ``DecCBOR (TimelockRaw era)``)
# ---------------------------------------------------------------------------


def sig(name: str) -> Item:
    return array([uint(0), bstr(tx_corpus_gen.kh(name))])


def all_of(xs: Sequence[Item]) -> Item:
    return array([uint(1), array(list(xs))])


def any_of(xs: Sequence[Item]) -> Item:
    return array([uint(2), array(list(xs))])


def m_of(m: int, xs: Sequence[Item]) -> Item:
    return array([uint(3), uint(m) if m >= 0 else nint(m), array(list(xs))])


def time_start(slot: int) -> Item:
    return array([uint(4), uint(slot)])


def time_expire(slot: int) -> Item:
    return array([uint(5), uint(slot)])


def _interval(shape: str) -> tuple[int | None, int | None]:
    return (
        START if shape in ("start", "both") else None,
        TTL if shape in ("ttl", "both") else None,
    )


#: The ``table`` rows: every interval shape and a time lock at each bound minus one, at it
#: and plus one (both lock constructors, both bounds, so each shape has 12 rows).
def _table_rows() -> list[tuple[str, Item]]:
    rows: list[tuple[str, Item]] = []
    for shape in SHAPES:
        for bound in (START, TTL):
            for slot in (bound - 1, bound, bound + 1):
                rows.append((shape, time_start(slot)))
                rows.append((shape, time_expire(slot)))
    return rows


TABLE = _table_rows()


def _signers(rng: random.Random) -> set[str]:
    """A seeded subset of the 16 corpus keys that also sign (key witnesses)."""
    return {f"u{i}" for i in range(16) if rng.random() < 0.4}


def _leaf(rng: random.Random) -> Item:
    r = rng.random()
    if r < 0.5:
        return sig(f"u{rng.randrange(16)}")
    slot = rng.choice([START - 1, START, START + 1, TTL - 1, TTL, TTL + 1, rng.randrange(2500)])
    return time_start(slot) if r < 0.75 else time_expire(slot)


def _tree(rng: random.Random, depth: int) -> Item:
    if depth == 0 or rng.random() < 0.3:
        return _leaf(rng)
    n = rng.randrange(5)
    xs = [_tree(rng, depth - 1) for _ in range(n)]
    c = rng.randrange(3)
    if c == 0:
        return all_of(xs)
    if c == 1:
        return any_of(xs)
    return m_of(rng.randint(-1, n + 1), xs)


def _combinator(index: int, rng: random.Random) -> Item:
    """Row ``index`` of the combinator table (cycled), its signatures seeded."""
    k = index % 8
    xs = [sig(f"u{rng.randrange(16)}") for _ in range(rng.randint(1, 4))]
    if k == 0:
        return all_of([])
    if k == 1:
        return any_of([])
    if k in (2, 3):
        return all_of(xs) if k == 2 else any_of(xs)
    m = {4: -1, 5: 0, 6: len(xs), 7: len(xs) + 1}[k]
    return m_of(m, xs)


# ---------------------------------------------------------------------------
# The transactions
# ---------------------------------------------------------------------------


def _mint_draft(rng: random.Random, ctx: Ctx, policies: Sequence[bytes], shape: str) -> Draft:
    """A balanced payment that mints one token under each policy, the scripts witnessed."""
    d = tx_corpus_gen.base(rng, ctx, n_in=1, n_out=0)
    start, ttl = _interval(shape)
    if ttl is not None:
        d.fields[3] = uint(ttl)
    if start is not None:
        d.fields[8] = uint(start)
    mint = {tx_corpus_gen.script_hash(p): {b"tl": 1} for p in policies}
    d.mint = mint
    d.natives.extend(policies)
    d.outputs.append(tx_corpus_gen.out_legacy(tx_corpus_gen.enterprise("u1"), 2_000_000, mint))
    return d


def _cred(kind: str, h: bytes) -> Item:
    """``[0, keyhash]`` or ``[1, scripthash]``: a credential (Credential.hs ``EncCBOR``)."""
    return array([uint(0 if kind == "key" else 1), bstr(h)])


def voter_ord(kind: str, h: bytes) -> tuple[int, int, bytes]:
    """Haskell's derived ``Ord Voter`` of a DRep voter, transcribed: ``DRepVoter`` is the second
    constructor (Procedures.hs:351-355), then ``ScriptHashObj`` before ``KeyHashObj``
    (Credential.hs:98-101), then the hash bytes.
    """
    return (1, 0 if kind == "script" else 1, h)


def _purposes(rng: random.Random, ctx: Ctx) -> Draft:
    """DReps (key, native-script, PlutusV3) and script stake credentials register; the DReps
    vote; every Plutus purpose gets a redeemer (module docstring).
    """
    from vibe.tools.conformance.tx_corpus_gen import (
        KEY_UTXOS,
        PLANTED,
        PLUTUS_V3,
        PLUTUS_V3_HASH,
        cmap,
        gaid,
        kh,
        pin,
        script_hash,
        set_of,
        simple,
    )
    from vibe.tools.conformance.tx_corpus_gen import (
        array as _a,
    )

    d = tx_corpus_gen.base(rng, ctx, n_in=1, n_out=rng.randint(0, 1))
    certs: list[tuple[Item, str, bytes]] = []  # (cert, credential kind, hash)
    voters: list[tuple[str, bytes]] = []
    natives: list[bytes] = []
    for i in range(rng.randint(0, 2)):
        k = f"dk{rng.randrange(10**9)}"
        d.signers.add(k)
        h = kh(k)
        certs.append(
            (_a([uint(16), _cred("key", h), uint(ctx.drep_deposit), simple(0xF6)]), "key", h)
        )
        d.produced += ctx.drep_deposit
        if rng.random() < 0.8:
            voters.append(("key", h))
    for i in range(rng.randint(0, 2)):
        k = f"dn{rng.randrange(10**9)}"
        d.signers.add(k)
        ns = encode(sig(k))
        h = script_hash(ns)
        natives.append(ns)
        certs.append(
            (_a([uint(16), _cred("script", h), uint(ctx.drep_deposit), simple(0xF6)]), "native", h)
        )
        d.produced += ctx.drep_deposit
        if rng.random() < 0.8:
            voters.append(("script", h))
    plutus_drep = rng.random() < 0.8
    if plutus_drep:
        certs.append(
            (
                _a(
                    [
                        uint(16),
                        _cred("script", PLUTUS_V3_HASH),
                        uint(ctx.drep_deposit),
                        simple(0xF6),
                    ]
                ),
                "plutus",
                PLUTUS_V3_HASH,
            )
        )
        d.produced += ctx.drep_deposit
        if rng.random() < 0.8:
            voters.append(("script", PLUTUS_V3_HASH))
    if rng.random() < 0.5:  # ConwayRegCert with a deposit: a script witness is needed
        certs.append(
            (
                _a([uint(7), _cred("script", PLUTUS_V3_HASH), uint(ctx.key_deposit)]),
                "plutus",
                PLUTUS_V3_HASH,
            )
        )
        d.produced += ctx.key_deposit
    if rng.random() < 0.4:
        k = f"sn{rng.randrange(10**9)}"
        d.signers.add(k)
        ns = encode(sig(k))
        natives.append(ns)
        certs.append(
            (
                _a([uint(7), _cred("script", script_hash(ns)), uint(ctx.key_deposit)]),
                "native",
                script_hash(ns),
            )
        )
        d.produced += ctx.key_deposit
    if not certs:
        certs.append(
            (
                _a(
                    [
                        uint(16),
                        _cred("script", PLUTUS_V3_HASH),
                        uint(ctx.drep_deposit),
                        simple(0xF6),
                    ]
                ),
                "plutus",
                PLUTUS_V3_HASH,
            )
        )
        d.produced += ctx.drep_deposit
    rng.shuffle(certs)
    d.fields[4] = set_of([c for c, _, _ in certs])
    if voters:
        action = gaid(rng.choice([0, 2, 3, 4, 5, 6, 7]))
        entries = [
            (_a([uint(2 if k == "key" else 3), bstr(h)]), action, rng.randrange(3), None)
            for k, h in voters
        ]
        d.fields[19] = tx_corpus_gen._votes(entries)
    # Redeemers: (tag, index) of every Plutus purpose, Haskell's indices unless mutated.
    mutate = rng.random() < 0.25
    ptrs: list[tuple[int, int]] = []
    for ix, (_, kind, _h) in enumerate(certs):
        if kind == "plutus":
            ptrs.append((2, ix))
    by_ord = sorted(voters, key=lambda v: voter_ord(*v))
    by_wire = sorted(
        voters, key=lambda v: encode(_a([uint(2 if v[0] == "key" else 3), bstr(v[1])]))
    )
    for ix, v in enumerate(by_ord):
        if v[1] == PLUTUS_V3_HASH:
            ptrs.append((4, by_wire.index(v) if mutate else ix))
    if mutate and ptrs and ptrs[0][0] == 2:
        moved = (2, (ptrs[0][1] + 1) % (len(certs) + 1))
        ptrs[0] = moved if moved not in ptrs else (2, len(certs))  # no duplicate map key
    if ptrs:
        units = []
        for _ in ptrs:
            units.append((rng.randint(10_000, 1_000_000), rng.randint(1_000_000, 300_000_000)))
        d.exunits = (sum(u[0] for u in units), sum(u[1] for u in units))
        d.redeemers = cmap(
            sorted(
                (
                    (
                        _a([uint(t), uint(i)]),
                        _a([uint(rng.randrange(100)), _a([uint(m), uint(s)])]),
                    )
                    for (t, i), (m, s) in zip(ptrs, units, strict=True)
                ),
                key=lambda kv: encode(kv[0]),
            )
        )
        d.plutus_v3.append(PLUTUS_V3)
        coll = rng.choice(KEY_UTXOS)
        d.fields[13] = set_of([pin(coll)])
        d.signers.add(PLANTED[coll].owner)  # type: ignore[arg-type]
        d.integrity = True
        d.uses_v3 = True
    r = rng.random()
    if r < 0.1 and natives:
        natives.pop(rng.randrange(len(natives)))  # a needed script missing
    elif r < 0.2:
        natives.append(encode(sig(f"x{rng.randrange(10**9)}")))  # an unneeded one
    d.natives.extend(natives)
    return d


def build(family: str, index: int, ctx: Ctx) -> bytes:
    """The bytes of case ``index`` of ``family``."""
    rng = case_rng(family, index)
    if family == "purposes":
        return tx_corpus_gen.finish(_purposes(rng, ctx), ctx, rng)
    if family == "table":
        shape, script = TABLE[index % len(TABLE)]
        policies = [encode(script)]
    elif family == "combinator":
        shape = SHAPES[(index // 8) % len(SHAPES)]
        policies = [encode(_combinator(index, rng))]
    elif family == "tree":
        shape = rng.choice(SHAPES)
        policies = []
        for _ in range(rng.randint(1, 3)):
            p = encode(_tree(rng, 3))
            if p not in policies:
                policies.append(p)
    else:
        raise ValueError(f"unknown family {family}")
    d = _mint_draft(rng, ctx, policies, shape)
    d.signers |= _signers(rng)
    return tx_corpus_gen.finish(d, ctx, rng)


def cases() -> list[dict[str, Any]]:
    """Every case, in order; a function of :data:`SEED` and the corpus context alone."""
    ctx = tx_corpus.context()
    out: list[dict[str, Any]] = []
    for family, count in COUNTS.items():
        for i in range(count):
            out.append(
                {"n": len(out), "family": family, "index": i, "cbor": build(family, i, ctx).hex()}
            )
    return out


# ---------------------------------------------------------------------------
# Haskell's verdicts
# ---------------------------------------------------------------------------


def compute(image: str, work: Path) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Every frozen file, freshly computed, and the provenance for the meta."""
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    rows = cases()
    snap = tx_corpus.derive_snapshot(work, PV)
    with SubprocessLedgerOracle(
        image=image, mounts=[str(tx_corpus.FIXTURE.resolve()), str(work.resolve())]
    ) as oracle:
        txids, _ = tx_corpus.decodes(oracle, rows)
        config = str((tx_corpus.FIXTURE / "env/configuration.yaml").resolve())
        s0 = oracle.load_snapshot(str(snap.resolve()), config)
        t0 = oracle.tick(s0)
        pre = bytes.fromhex(str(oracle.digests_detailed(t0, nes=True)["nes_cbor"]))
        got = oracle.request_many(
            [
                {"op": "apply_tx", "state": int(t0), "cbor": r["cbor"], "intervene": True}
                for r in rows
            ]
        )
        answers = [tx_corpus._apply_answer(a) for a in got]
        drop = [a.state_id for a in answers if a.accepted] + [t0, s0]
        oracle.request_many([{"op": "drop_state", "state": int(s)} for s in drop])
        iid = oracle.image_id
        target = oracle.version().get("target")
    verdicts: list[dict[str, Any]] = []
    for r, a in zip(rows, answers, strict=True):
        v = tx_corpus._verdict(a)
        if v["stage"] == "ledger_reject":
            v["txid"] = txids[r["n"]]
        verdicts.append({"n": r["n"], **v})
    files = {
        "cases.jsonl.gz": tx_corpus.gz(tx_corpus.jsonl(rows)),
        "verdicts.jsonl.gz": tx_corpus.gz(tx_corpus.jsonl(verdicts)),
    }
    prov = {
        "image_id": iid,
        "target": target,
        "pre_nes_sha256": hashlib.sha256(pre).hexdigest(),
        "rows": rows,
        "verdicts": verdicts,
    }
    return files, prov


def _sources() -> dict[str, str]:
    mods = (tx_corpus_gen, tx_corpus, sys.modules[__name__])
    return {
        str(Path(m.__file__).resolve().relative_to(REPO)): hashlib.sha256(  # type: ignore[arg-type]
            Path(m.__file__).read_bytes()  # type: ignore[arg-type]
        ).hexdigest()
        for m in mods
    }


def summary(rows: Sequence[Mapping[str, Any]], verdicts: Sequence[Mapping[str, Any]]) -> dict:
    by: dict[str, Counter[str]] = {}
    ctors: Counter[str] = Counter()
    for r, v in zip(rows, verdicts, strict=True):
        by.setdefault(r["family"], Counter())[v["stage"]] += 1
        if v["classes"]:
            ctors.update(v["classes"])
    return {
        "cases": len(rows),
        "by_family": {k: dict(sorted(c.items())) for k, c in by.items()},
        "classes": dict(sorted(ctors.items())),
    }


def meta(files: Mapping[str, bytes], prov: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "module": "m7.4.7",
        "check": "python -m vibe.tools.conformance.scripts_needed_cases --check",
        "oracle": {"image_id": prov["image_id"], "target": prov["target"]},
        "seed": SEED,
        "counts_per_family": COUNTS,
        "state": {
            "protocol_version": [PV, 0],
            "snapshot": "the M7.4.21 gate corpus's pv10 state (tx_corpus.derive_snapshot)",
            "mempool_slot": tx_corpus.MEMPOOL_SLOT,
            "pre_nes_sha256": prov["pre_nes_sha256"],
        },
        "sources_sha256": _sources(),
        "counts": summary(prov["rows"], prov["verdicts"]),
        "files": {
            f: {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)}
            for f, b in sorted(files.items())
        },
    }


def main(argv: list[str] | None = None) -> int:
    """``--freeze`` the cases from a pinned image, or ``--check`` them against a fresh run."""
    from vibe.tools.oracle.ledger import require_freezable

    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--freeze", action="store_true")
    g.add_argument("--check", action="store_true")
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", tx_corpus.IMAGE))
    args = p.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="vibe-m747-"))
    try:
        files, prov = compute(args.image, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    corpus_pre = hashlib.sha256(tx_corpus.load_pre(PV)).hexdigest()
    if prov["pre_nes_sha256"] != corpus_pre:
        print(f"the ticked state {prov['pre_nes_sha256']} is not the corpus's pv{PV} pre-state")
        return 1
    m = meta(files, prov)
    if args.check:
        bad = [
            f for f, b in files.items() if not (OUT / f).exists() or (OUT / f).read_bytes() != b
        ]
        if json.loads(META.read_text())["counts"] != m["counts"]:
            bad.append("cases.meta.json counts")
        print(f"{len(prov['rows'])} cases; image {prov['image_id']}")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every frozen file agrees")
        return 0
    require_freezable(prov["image_id"])
    OUT.mkdir(parents=True, exist_ok=True)
    for f, b in files.items():
        (OUT / f).write_bytes(b)
    META.write_text(json.dumps(m, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(prov['rows'])} cases with {prov['image_id']}: {m['counts']}")
    return 0


# ---------------------------------------------------------------------------
# Reading the frozen cases
# ---------------------------------------------------------------------------


@cache
def load_cases() -> tuple[dict[str, Any], ...]:
    return tuple(tx_corpus._read_jsonl_gz(CASES))


@cache
def load_verdicts() -> tuple[dict[str, Any], ...]:
    return tuple(tx_corpus._read_jsonl_gz(VERDICTS))


if __name__ == "__main__":
    raise SystemExit(main())
