"""The UTXO rule's state update (UTXOS branches) through the 11.2.4 ledger's ``applyTx``, frozen.

Module m7.4.9a. The devnet-conway snapshot (tests/conformance/vectors/ledger/devnet-conway/,
tip slot 1349, epoch 2) is edited into module m7.4.10's PV 10 set-up state
(:func:`vibe.tools.oracle.deleg_pool_vectors.setup_nes`: key deposit 400 000, pool deposit
500 ADA, registered accounts ``s1``-``s4`` with ``s4`` holding a 300 000 deposit, pools
``p1``-``p3``, the DRep ``d1``), with three outputs of the ``pay`` key: the funding output
``#0`` and two collateral outputs, ``#1`` (10 ADA) and ``#2`` (2 ADA). The ledger oracle
ticks it to the mempool's slot and applies each case's transaction to that ticked state,
independently (``applyTx``, ``WhetherToIntervene = Intervene``).

The cases exercise both branches of ``Babbage.updateUTxOState``
(Babbage/Rules/Utxo.hs:464-500) after Conway's UTXOS (Conway/Rules/Utxos.hs:214-231):

* ``IsValid True`` without scripts: inputs spent, outputs added, fee, deposits and refunds
  (``updateUTxOStateDeposits``: key, pool, DRep and proposal deposits; stored and
  same-transaction refunds), and the treasury donation (``updateTreasuryDonation``);
* ``IsValid False`` with a Plutus V3 minting policy that always fails
  (``(program 1.1.0 (error))``): the collateral is spent, the collateral return added at
  ``TxIn txId (length outputs)``, the fee pot gets the collateral balance, and deposits,
  refunds, donation and the body's inputs and outputs are untouched;
* the same failing script under ``IsValid True``: Haskell's
  ``ValidationTagMismatch Phase2Valid (FailedUnexpectedly …)`` (evidence for module 4.9b).

Frozen under tests/conformance/vectors/ledger/utxos/: ``pre.nes.cbor`` (the ticked
state's ``NewEpochState``), ``cases.jsonl`` (per case: the transaction, the verdict, the
``ApplyTxErr`` CBOR and text, and for an accepted case the post state's six
``UTxOState`` fields as bytes) and ``meta.json`` (the oracle image, the files' SHA-256).
The offline test tests/conformance/test_utxos_matches_haskell.py runs vibe's UTXOS and
``updateUTxOState`` on ``pre`` and must give the same ``UTxOState`` field bytes (the
governance state, GOV's, excepted), and for the rejected case the same failure bytes.

A second set, ``--set stake`` (:data:`STAKE_CASES`), frozen under
tests/conformance/vectors/ledger/utxos-stake/ the same way, covers what the first leaves
vacuous: every address there is enterprise, so the instant stake never moves; and no
certificate there re-registers a pool, registers one twice or is a
``RegDepositDelegTxCert``.

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.utxos_vectors --run     # compute and freeze
    python -m vibe.tools.oracle.utxos_vectors --check   # recompute, compare bytes
    python -m vibe.tools.oracle.utxos_vectors --check --set stake
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vibe.tools.oracle import deleg_pool_vectors as dp

# The witnesses' signer is vibe.cardano.crypto.dsign's (through deleg_pool_vectors),
# called by name: test_single_ed25519_backend flags any ``.sign()`` attribute call.
from vibe.tools.oracle.deleg_pool_vectors import sign as dsign_sign

REPO = dp.REPO
VECTORS = dp.LEDGER / "utxos"
META = VECTORS / "meta.json"
PV = 10

FEE = 300_000
SCRIPT_FEE = 1_000_000
COLL1 = 10_000_000
COLL2 = 2_000_000
COLL_RETURN = 7_000_000
DONATION = 5_000_000
OUT_COIN = 2_000_000
#: ``(program 1.1.0 (error))``, flat-encoded and CBOR-wrapped (the ``PlutusBinary``).
FAILING_V3 = bytes.fromhex("4401010061")
SCRIPT_EX_UNITS = (1_000_000, 500_000_000)
ASSET = b"vibe"
ANCHOR_URL = "https://example.com/vibe-m7.4.9a"


def script_hash(binary: bytes) -> bytes:
    """``hashScript`` of a Plutus V3 script: Blake2b-224 of ``0x03 || PlutusBinary``."""
    return hashlib.blake2b(b"\x03" + binary, digest_size=28).digest()


def base_address(stake: str) -> bytes:
    """A testnet base address (header ``0x00``: key payment, key stake) of the ``pay`` key
    staked to ``stake``: its coin counts in the instant stake of ``stake``'s credential.
    """
    return b"\x00" + bytes(dp.kh("pay")) + bytes(dp.kh(stake))


def reward_account(name: str) -> bytes:
    """A testnet key reward account (header ``0xe0``) of ``name``."""
    return b"\xe0" + bytes(dp.kh(name))


def _drep_certs(specs: Sequence[Sequence[Any]], drep_deposit: int) -> list[bytes]:
    """``RegDRepTxCert`` ``[16, cred, deposit, null]`` (the parameter's deposit) and
    ``UnRegDRepTxCert`` ``[17, cred, refund]`` (Conway ``EncCBOR ConwayTxCert``).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    out = []
    for s in specs:
        e = Encoder(Version(11))
        if s[0] == "regdrep":
            (
                e.encode_list_len(4),
                e.encode_word(16),
                e.encode_list_len(2),
                e.encode_word(0),
                e.encode_bytes(bytes(dp.kh(s[1]))),
            )
            e.encode_word(drep_deposit), e.encode_null()
        elif s[0] == "unregdrep":
            (
                e.encode_list_len(3),
                e.encode_word(17),
                e.encode_list_len(2),
                e.encode_word(0),
                e.encode_bytes(bytes(dp.kh(s[1]))),
            )
            e.encode_word(s[2])
        else:
            raise ValueError(s)
        out.append(e.result())
    return out


def _proposal(deposit: int) -> bytes:
    """An ``InfoAction`` proposal returning to ``s1``'s account (``[dep, acct, [6], anchor]``)."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(Version(11))
    e.encode_list_len(4), e.encode_word(deposit), e.encode_bytes(reward_account("s1"))
    e.encode_list_len(1), e.encode_word(6)
    e.encode_list_len(2), e.encode_string(ANCHOR_URL), e.encode_bytes(b"\x00" * 32)
    return e.result()


def _redeemers() -> bytes:
    """``{[1, 0]: [0, [mem, steps]]}``: the mint redeemer of policy index 0 (map format)."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(Version(11))
    e.encode_map_len(1), e.encode_list_len(2), e.encode_word(1), e.encode_word(0)
    (
        e.encode_list_len(2),
        e.encode_word(0),
        e.encode_list_len(2),
        e.encode_word(SCRIPT_EX_UNITS[0]),
        e.encode_word(SCRIPT_EX_UNITS[1]),
    )
    return e.result()


def _script_data_hash(pp: Any, redeemers: bytes) -> bytes:
    """``hashScriptIntegrity`` of the redeemers, no datums and the Plutus V3 language view."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.core.plutus.language import Language
    from vibe.cardano.ledger.eras.alonzo.script_integrity import (
        get_language_view,
        hash_script_integrity,
    )

    view = get_language_view(pp.cpp_protocol_version.major, pp.cpp_cost_models, Language.PlutusV3)
    return bytes(hash_script_integrity(redeemers, None, [view], era_version=Version(9)))


def build_tx(case: dict[str, Any], cs: Any, pp: Any) -> bytes:
    """A case's transaction: ``[body, wits, is_valid, null]``, signed by every key it names.

    ``case`` keys: ``certs`` (module m7.4.10's spec), ``drep_certs``, ``proposals``
    (count), ``donation``, ``script`` (mint one token under the failing policy),
    ``collateral`` (indices of ``FUND_TXID`` outputs), ``collateral_return`` and
    ``total_collateral`` (coins or ``None``), ``is_valid``.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    specs = case.get("certs", [])
    drep_specs = case.get("drep_certs", [])
    gov_dep = pp.cpp_gov_action_deposit.un_compact_coin
    drep_dep = pp.cpp_d_rep_deposit.un_compact_coin
    deposits, refunds = dp.balance(specs, cs)
    for s in drep_specs:
        if s[0] == "regdrep":
            deposits += drep_dep
        else:
            refunds += s[2]
    n_props = case.get("proposals", 0)
    deposits += n_props * gov_dep
    donation = case.get("donation", 0)
    script = case.get("script", False)
    fee = SCRIPT_FEE if script else FEE
    extra_inputs = sorted(case.get("extra_inputs", []))
    change = (
        dp.FUNDS
        + sum(STAKE_EXTRA[ix][1] for ix in extra_inputs)
        - fee
        - deposits
        + refunds
        - donation
        - OUT_COIN
    )
    certs = dp.cert_bytes(dp.typed_certs(specs)) + _drep_certs(drep_specs, drep_dep)
    policy = script_hash(FAILING_V3)
    redeemers = _redeemers() if script else None

    fields: list[tuple[int, Any]] = []
    b = Encoder(Version(11))

    def put(key: int, enc: Any) -> None:
        fields.append((key, enc))

    def out(e: Encoder, coin: int, token: bool, stake: str | None = None) -> None:
        (
            e.encode_list_len(2),
            e.encode_bytes(dp.pay_address() if stake is None else base_address(stake)),
        )
        if token:
            e.encode_list_len(2), e.encode_word(coin), e.encode_map_len(1), e.encode_bytes(policy)
            e.encode_map_len(1), e.encode_bytes(ASSET), e.encode_word(1)
        else:
            e.encode_word(coin)

    ins = [0, *extra_inputs]
    put(
        0,
        lambda e: (
            e.encode_tag(258),
            e.encode_list_len(len(ins)),
            *[
                (e.encode_list_len(2), e.encode_bytes(dp.FUND_TXID), e.encode_word(ix))
                for ix in ins
            ],
        ),
    )
    put(
        1,
        lambda e: (
            e.encode_list_len(2),
            out(e, change, False),
            out(e, OUT_COIN, script, case.get("out_stake")),
        ),
    )
    put(2, lambda e: e.encode_word(fee))
    if certs:
        put(
            4,
            lambda e: (
                e.encode_tag(258),
                e.encode_list_len(len(certs)),
                *[e.encode_pre_encoded(c) for c in certs],
            ),
        )
    if script:
        put(
            9,
            lambda e: (
                e.encode_map_len(1),
                e.encode_bytes(policy),
                e.encode_map_len(1),
                e.encode_bytes(ASSET),
                e.encode_word(1),
            ),
        )
        put(11, lambda e: e.encode_bytes(_script_data_hash(pp, redeemers)))
        coll = case["collateral"]
        put(
            13,
            lambda e: (
                e.encode_tag(258),
                e.encode_list_len(len(coll)),
                *[
                    (e.encode_list_len(2), e.encode_bytes(dp.FUND_TXID), e.encode_word(ix))
                    for ix in coll
                ],
            ),
        )
        if case.get("collateral_return") is not None:
            put(
                16,
                lambda e: out(e, case["collateral_return"], False, case.get("coll_return_stake")),
            )
        if case.get("total_collateral") is not None:
            put(17, lambda e: e.encode_word(case["total_collateral"]))
    if n_props:
        prop = _proposal(gov_dep)
        put(
            20,
            lambda e: (
                e.encode_tag(258),
                e.encode_list_len(n_props),
                *[e.encode_pre_encoded(prop)] * n_props,
            ),
        )
    if donation:
        put(22, lambda e: e.encode_word(donation))
    b.encode_map_len(len(fields))
    for k, enc in fields:
        b.encode_word(k)
        enc(b)
    body = b.result()
    txid = hashlib.blake2b(body, digest_size=32).digest()
    names = sorted(
        {"pay", *dp.signers(specs), *(s[1] for s in drep_specs)},
        key=lambda n: bytes(dp.kh(n)),
    )
    t = Encoder(Version(11))
    t.encode_list_len(4)
    t.encode_pre_encoded(body)
    t.encode_map_len(3 if script else 1)
    t.encode_word(0), t.encode_tag(258), t.encode_list_len(len(names))
    for n in names:
        t.encode_list_len(2), t.encode_bytes(dp.vkey(n)), t.encode_bytes(dsign_sign(n, txid))
    if script:
        assert redeemers is not None
        t.encode_word(5), t.encode_pre_encoded(redeemers)
        t.encode_word(7), t.encode_tag(258), t.encode_list_len(1), t.encode_bytes(FAILING_V3)
    t.encode_bool(case.get("is_valid", True)), t.encode_null()
    return t.result()


K = dp.KEY_DEPOSIT
_INVALID = {"script": True, "is_valid": False}

CASES: list[tuple[str, dict[str, Any]]] = [
    ("v01-plain", {}),
    ("v02-donation", {"donation": DONATION}),
    (
        "v03-deposits",
        {
            "certs": [
                ["reg", "n1", K],
                ["unreg", "s3", K],
                ["regpool", {"pool": "p4", "vrf": "p4"}],
            ],
            "drep_certs": [["regdrep", "d2"], ["unregdrep", "d1", dp.DREP_DEPOSIT]],
            "proposals": 1,
        },
    ),
    ("v04-refunds-only", {"certs": [["unreg", "s3", K], ["unreg", "s4", None]]}),
    ("v05-reg-unreg-same-tx", {"certs": [["reg", "n1", K], ["unreg", "n1", K]]}),
    (
        "i01-collateral-return",
        {
            **_INVALID,
            "collateral": [1],
            "collateral_return": COLL_RETURN,
            "total_collateral": COLL1 - COLL_RETURN,
        },
    ),
    ("i02-collateral-no-return", {**_INVALID, "collateral": [2]}),
    (
        "i03-collateral-certs-donation",
        {
            **_INVALID,
            "collateral": [1],
            "collateral_return": COLL_RETURN,
            "total_collateral": COLL1 - COLL_RETURN,
            "certs": [["reg", "n1", K]],
            "donation": DONATION,
        },
    ),
    (
        "i04-two-collateral-inputs",
        {
            **_INVALID,
            "collateral": [1, 2],
            "collateral_return": COLL1 + COLL2 - 3_000_000,
            "total_collateral": 3_000_000,
        },
    ),
    (
        "r01-failing-script-flagged-valid",
        {
            "script": True,
            "is_valid": True,
            "collateral": [1],
            "collateral_return": COLL_RETURN,
            "total_collateral": COLL1 - COLL_RETURN,
        },
    ),
]


#: The ``utxos-stake`` set (adversarial review of m7.4.9a): what the first set leaves
#: vacuous. Its set-up state adds two outputs of ``pay`` staked to ``s1``, ``#3`` and
#: ``#4``, to the first set's ``#1`` and ``#2``; the transactions spend or pledge them and
#: pay to addresses staked to ``s2``, so the instant stake moves (``addInstantStake`` /
#: ``deleteInstantStake`` in both branches of ``updateUTxOState``), and the certificates
#: cover the deposit folds' other branches: a pool already registered (no deposit), a new
#: pool registered twice (one deposit) and ``RegDepositDelegTxCert``.
STAKE_VECTORS = dp.LEDGER / "utxos-stake"
STAKE_EXTRA: dict[int, tuple[str, int]] = {3: ("s1", 50_000_000), 4: ("s1", 10_000_000)}

STAKE_CASES: list[tuple[str, dict[str, Any]]] = [
    ("k01-stake-in-out", {"extra_inputs": [3], "out_stake": "s2"}),
    (
        "k02-pool-rereg-dup-regdeleg",
        {
            "certs": [
                ["regpool", {"pool": "p1", "vrf": "p1"}],
                ["regpool", {"pool": "p5", "vrf": "p5"}],
                ["regpool", {"pool": "p5", "vrf": "p5", "cost": dp.MIN_POOL_COST + 1}],
                ["regdeleg", "n2", ["stake", "p1"], K],
            ]
        },
    ),
    (
        "k03-invalid-staked-collateral",
        {
            **_INVALID,
            "extra_inputs": [3],
            "out_stake": "s2",
            "collateral": [4],
            "collateral_return": COLL_RETURN,
            "coll_return_stake": "s2",
            "total_collateral": STAKE_EXTRA[4][1] - COLL_RETURN,
        },
    ),
]


def _extra_outputs(which: str) -> list[tuple[bytes, int]]:
    """The set-up outputs ``FUND_TXID#1…`` of a set (``#0`` is ``write_setup_snapshot``'s)."""
    extra = [(dp.pay_address(), COLL1), (dp.pay_address(), COLL2)]
    if which == "stake":
        extra += [(base_address(n), c) for _, (n, c) in sorted(STAKE_EXTRA.items())]
    return extra


SETS: dict[str, tuple[Path, list[tuple[str, dict[str, Any]]]]] = {
    "base": (VECTORS, CASES),
    "stake": (STAKE_VECTORS, STAKE_CASES),
}


def utxo_state_fields(nes_cbor: bytes) -> list[bytes]:
    """The six ``UTxOState`` fields' bytes inside a ``NewEpochState``.

    ``nesEs`` (NES field 4), its ``esLState`` (field 2), its second field
    ``lsUTxOState`` (``EncCBOR LedgerState`` writes the ``CertState`` first), whose
    record is ``[utxo, deposited, fees, govState, instantStake, donation]``
    (Shelley LedgerState/Types.hs, ``EncCBOR UTxOState``).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(nes_cbor, 11)
    d.decode_list_len()
    for _ in range(3):
        d.skip_term()
    d.decode_list_len()
    d.skip_term()  # esChainAccountState
    d.decode_list_len()
    d.skip_term()  # lsCertState
    if d.decode_list_len() != 6:
        raise ValueError("UTxOState is a 6-field record")
    return [d.with_slice(lambda d: d.skip_term())[1] for _ in range(6)]


def compute(
    image: str | None = None, which: str = "base"
) -> tuple[bytes, list[dict[str, Any]], str, object]:
    """``(pre, rows, image id, target)`` of the set ``which`` (:data:`SETS`)."""
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    fixture = dp.FIXTURE
    snap = fixture / "snapshot" / json.loads((fixture / "chain.json").read_text())["snapshot"]
    cfg = str((fixture / "env/configuration.yaml").resolve())
    work = Path(tempfile.mkdtemp(prefix="vibe-utxos-"))
    kw = {} if image is None else {"image": image}
    rows: list[dict[str, Any]] = []
    try:
        with SubprocessLedgerOracle(
            mounts=[str(fixture.resolve()), str(work.resolve())], **kw
        ) as oracle:
            path = dp.write_setup_snapshot(snap, work / "pv", PV, _extra_outputs(which))
            s = oracle.load_snapshot(str(path.resolve()), cfg)
            t = oracle.tick(s)
            pre = bytes.fromhex(str(oracle.digests_detailed(t, nes=True)["nes_cbor"]))
            pre_nes = nes_codec.decode_new_epoch_state(pre, nes_codec.CONWAY)
            cs = pre_nes.nes_es.es_l_state.ls_cert_state
            pp = cur_pparams_epoch_state(pre_nes.nes_es)
            for name, case in SETS[which][1]:
                tx = build_tx(case, cs, pp)
                a = oracle.apply_tx_detailed(t, tx, intervene=True)
                row: dict[str, Any] = {
                    "name": name,
                    "case": case,
                    "tx": tx.hex(),
                    "accepted": a.accepted,
                    "stage": a.stage,
                    "era_err_text": a.era_err_text,
                    "err_cbor": None if a.err_cbor is None else a.err_cbor.hex(),
                }
                if a.accepted:
                    assert a.state_id is not None
                    post = bytes.fromhex(
                        str(oracle.digests_detailed(a.state_id, nes=True)["nes_cbor"])
                    )
                    row["post_utxo_state"] = [f.hex() for f in utxo_state_fields(post)]
                    oracle.drop_state(a.state_id)
                rows.append(row)
            oracle.drop_state(t)
            oracle.drop_state(s)
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return pre, rows, require_freezable(iid), target


def _rows_bytes(rows: list[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", action="store_true", help="compute every case and freeze it")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--image", help="oracle image (default: VIBE_LEDGER_ORACLE_IMAGE or the pin)")
    p.add_argument("--set", choices=sorted(SETS), default="base", help="the vector set")
    args = p.parse_args(argv)
    vectors_dir, cases = SETS[args.set]
    meta_path = vectors_dir / "meta.json"
    pre, rows, iid, target = compute(args.image, args.set)
    files = {"pre.nes.cbor": pre, "cases.jsonl": _rows_bytes(rows)}
    if args.check:
        bad = [f for f, data in files.items() if (vectors_dir / f).read_bytes() != data]
        meta = json.loads(meta_path.read_text())
        print(f"{len(cases)} cases; image {iid} (frozen with {meta['oracle']['image_id']})")
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    if vectors_dir.exists():
        raise SystemExit(
            f"{vectors_dir.relative_to(REPO)} exists: frozen vectors are never rewritten"
        )
    vectors_dir.mkdir(parents=True)
    for f, data in files.items():
        (vectors_dir / f).write_bytes(data)
    summary = {
        "accepted": sum(r["accepted"] for r in rows),
        "rejected": sum(not r["accepted"] for r in rows),
    }
    meta = {
        "oracle": {"image_id": iid, "target": target},
        "fixture": str(dp.FIXTURE.relative_to(REPO)),
        "pv": PV,
        "cases": [name for name, _ in cases],
        "summary": summary,
        "sha256": {f: hashlib.sha256(data).hexdigest() for f, data in files.items()},
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(cases)} cases into {vectors_dir.relative_to(REPO)}: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
