"""Signed Conway UTXO cases for the paths and orders the gate corpus does not pin (M7.4.6).

Module M7.4.6 (VNODE-463), the M7.4.6 cases of VNODE-713. The M7.4.21 gate corpus
(:mod:`vibe.tools.conformance.tx_corpus`) gives Haskell's verdict on each
``ConwayUtxoPredFailure`` alone, but no case of it holds two failures whose order a
reordering of vibe's checks would change, a collateral return below its minimum, or a
Byron output. These cases do, on the same two derived devnet states (PV 10 and 11,
:func:`vibe.tools.conformance.tx_corpus.derive_snapshot`) and with the same keys and
planted outputs (:mod:`vibe.tools.conformance.tx_corpus_gen`), so vibe's side starts
from the corpus's own frozen pre-state (``pv<N>/pre.nes.cbor.gz``). The freeze checks
that Haskell's ticked state hashes to the corpus's ``pre_nes_sha256`` at each version.

Haskell (cardano-ledger 8af7a3a9, paths under vendor/cardano-ledger/eras/):

* ``feesOK`` part 1 then part 2 (babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxo.hs
  :184-212): ``FeeTooSmallUTxO`` before the collateral failures, both reported;
* ``validateTotalCollateral`` parts 3 to 7 in order (:225-252): ``ScriptsNotPaidUTxO``,
  ``CollateralContainsNonADA``, ``InsufficientCollateral``,
  ``IncorrectTotalCollateralField``, ``NoCollateralInputs``;
* ``validateOutputTooSmallUTxO`` over ``allSizedOutputsTxBodyF`` (:399-400): the outputs,
  then the collateral return;
* ``validateOutputTooBigUTxO`` (alonzo/impl/src/Cardano/Ledger/Alonzo/Rules/Utxo.hs
  :425-444): a ``foldl'`` that conses, so the outputs over ``maxValSize`` in reverse;
* ``validateOutputBootAddrAttrsTooBig`` (shelley/impl/src/Cardano/Ledger/Shelley/Rules/
  Utxo.hs:551-565, ``bootstrapAddressAttrsSize``, libs/cardano-ledger-core/src/Cardano/
  Ledger/Address.hs:334-340: the derivation path's payload plus the unknown attributes),
  then ``validateWrongNetwork``, ``validateWrongNetworkWithdrawal`` and
  ``validateWrongNetworkInTxBody`` (Babbage Rules/Utxo.hs:407-420);
* a Plutus spend whose upper bound is far past the forecast horizon: UTXO's
  ``validateOutsideForecast`` passes it (``unsafeLinearExtendEpochInfo``, Alonzo
  Rules/Utxo.hs:375-398), and UTXOS rejects it when the script context is built:
  ``CollectErrors [BadTranslation (TimeTranslationPastHorizon _)]`` (Alonzo
  Plutus/TxInfo.hs:230, 273-274).

The verdicts, not the case names, are the expected answers: each is Haskell's
``applyTx`` answer from the pinned image (its ID in ``meta.json``).

Usage (needs the pinned oracle image, infra/ledger-oracle/README.md)::

    python -m vibe.tools.conformance.utxo_order_cases --freeze
    python -m vibe.tools.conformance.utxo_order_cases --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zlib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from vibe.tools.conformance import tx_corpus, tx_corpus_gen
from vibe.tools.conformance import tx_corpus_gen as g
from vibe.tools.conformance.mutations import array, bstr, cmap, encode, tag, uint

REPO = tx_corpus.REPO
OUT = REPO / "tests/conformance/vectors/ledger/utxo-order"
CASES = OUT / "cases.jsonl"
META = OUT / "meta.json"
IMAGE = "vibe-node/ledger-oracle:11.2.4-e7"

#: The devnet's network magic (shelley-genesis.json ``networkMagic``), for Byron outputs.
DEVNET_MAGIC = 42


# ---------------------------------------------------------------------------
# Byron addresses
# ---------------------------------------------------------------------------


def byron_address(
    path: bytes | None,
    *,
    magic: int | None = DEVNET_MAGIC,
    unknown: dict[int, bytes] | None = None,
) -> bytes:
    """A Byron ``Address`` (``ATVerKey``) with these attributes.

    ``[#6.24(bytes .cbor [root, attributes, type]), crc32]`` (Byron
    ``encodeCrcProtected``, eras/byron/ledger/impl/src/Cardano/Chain/Common/Address.hs);
    the attributes a map of byte strings: key 1 the CBOR of the derivation path's
    ``HDAddressPayload`` bytes, key 2 the CBOR of the network magic (AddrAttributes.hs),
    any other key an unparsed field (Attributes.hs).
    """
    attrs: dict[int, bytes] = dict(unknown or {})
    if path is not None:
        attrs[1] = encode(bstr(path))
    if magic is not None:
        attrs[2] = encode(uint(magic))
    root = hashlib.blake2b(b"vibe-m7.4.6/byron-root", digest_size=28).digest()
    payload = encode(
        array([bstr(root), cmap([(uint(k), bstr(v)) for k, v in sorted(attrs.items())]), uint(0)])
    )
    return encode(array([tag(24, bstr(payload)), uint(zlib.crc32(payload))]))


# ---------------------------------------------------------------------------
# The cases
# ---------------------------------------------------------------------------

_BUILDERS: dict[str, Callable[[Any, tx_corpus_gen.Ctx], bytes]] = {}


def case(fn: Callable[[Any, tx_corpus_gen.Ctx], Any]) -> Callable[[Any, tx_corpus_gen.Ctx], Any]:
    """Register a case under its function name (leading ``_`` dropped)."""
    name = fn.__name__.lstrip("_").replace("_", "-")

    def build(rng: Any, ctx: tx_corpus_gen.Ctx) -> bytes:
        d = fn(rng, ctx)
        return d if isinstance(d, bytes) else g.finish(d, ctx, rng)

    if name in _BUILDERS:
        raise ValueError(f"duplicate case {name}")
    _BUILDERS[name] = build
    return fn


LOW_FEE = 1_000  # below any Plutus spend's minimum (its script fee alone is larger)


# --- feesOK: part 1 (the fee) before part 2 (the collateral) ------------------------------


@case
def _fee_low_and_collateral_non_ada(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g._plutus(rng, ctx, collateral=[g.ASSET_UTXOS[0]])
    d.fee = LOW_FEE
    return d


@case
def _fee_low_and_total_collateral_wrong(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g._plutus(rng, ctx, collateral=[g.KEY_UTXOS[3]])
    d.fee = LOW_FEE
    d.fields[17] = uint(7)
    return d


@case
def _fee_low_and_no_collateral(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g._plutus(rng, ctx, collateral=[])
    d.fee = LOW_FEE
    return d


@case
def _fee_low_and_collateral_script_address(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g._plutus(rng, ctx, collateral=[80])
    d.fee = LOW_FEE
    return d


# --- validateTotalCollateral: parts 3, 4, 5, 6 in order --------------------------------------


@case
def _collateral_script_and_tokens(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """Part 3 (``ScriptsNotPaidUTxO``) and part 4 (``CollateralContainsNonADA``)."""
    return g._plutus(rng, ctx, collateral=[80, g.ASSET_UTXOS[1]])


@case
def _collateral_tokens_then_script(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """The same two failures, the inputs in the other order of the set."""
    return g._plutus(rng, ctx, collateral=[g.ASSET_UTXOS[2], 81])


@case
def _collateral_parts_3_to_6(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """Parts 3, 4, 5 and 6: a script address, tokens, too little for a large fee, and a
    total collateral that is not their balance.
    """
    d = g._plutus(rng, ctx, collateral=[82, g.ASSET_UTXOS[3]])
    d.fee = 90_000_000
    d.fields[17] = uint(11)
    return d


@case
def _collateral_insufficient_and_total_wrong(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """Part 5 then part 6."""
    d = g._plutus(rng, ctx, collateral=[g.KEY_UTXOS[5]])
    d.fee = 80_000_000
    d.fields[17] = uint(1_000)
    return d


# --- the collateral return among the outputs checked for their minimum ---------------------


def _collateral_return(
    rng: Any, ctx: tx_corpus_gen.Ctx, ret_coin: int, *, assets: bool = False
) -> Any:
    ix = g.ASSET_UTXOS[4] if assets else g.KEY_UTXOS[7]
    d = g._plutus(rng, ctx, collateral=[ix])
    p = g.PLANTED[ix]
    d.fields[16] = g.out_legacy(g.enterprise(p.owner or "u0"), ret_coin, p.assets or None)
    d.fields[17] = uint(p.coin - ret_coin)
    return d


@case
def _collateral_return_below_min(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    return _collateral_return(rng, ctx, 1_000)


@case
def _collateral_return_tokens_below_min(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    return _collateral_return(rng, ctx, 1_000, assets=True)


@case
def _collateral_return_at_min(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    # Sized with a coin of the same 4-byte head as the minimum's.
    ret = g.out_legacy(g.enterprise(g.PLANTED[g.KEY_UTXOS[7]].owner or "u0"), 1_000_000)
    return _collateral_return(rng, ctx, g.min_ada(ret, ctx))


@case
def _output_and_collateral_return_below_min(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """An output and the collateral return both below their minimum: outputs first."""
    d = _collateral_return(rng, ctx, 2_000)
    d.outputs.append(g.out_legacy(g.enterprise("u9"), 3_000))
    return d


# --- two outputs over maxValSize: listed in reverse ----------------------------------------


def _names(n: int, salt: bytes) -> dict[bytes, int]:
    return {salt + j.to_bytes(2, "big") + bytes(28): 1 for j in range(n)}


@case
def _two_outputs_over_max_val_size(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """Mint 146 names twice over; the first output holds 146 of them (a 5,044-byte
    value), the second 145 (5,009 bytes): both over ``maxValSize`` (5,000), told apart.
    """
    d = g.base(rng, ctx, n_in=1, n_out=0)
    names = _names(146, b"\x07\x01")
    d.mint = {g.POLICY_A: {k: 2 for k in names}}
    d.natives.append(g.POLICY_A_SCRIPT)
    d.signers.add("u0")
    first = dict(names)
    second = dict(list(names.items())[:145])
    d.outputs.append(g.out_legacy(g.enterprise("u3"), 50_000_000, {g.POLICY_A: first}))
    d.outputs.append(g.out_legacy(g.enterprise("u4"), 40_000_000, {g.POLICY_A: second}))
    return d


# --- network checks and Byron attributes, in order -----------------------------------------


@case
def _wrong_network_output_and_withdrawal(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g.base(rng, ctx)
    d.outputs.append(g.out_legacy(g.enterprise("u6", 1), 4_000_000))
    d.fields[5] = g._wdrl([(g.reward_account("s1", 1), 0)])
    d.signers.add("s1")
    return d


@case
def _wrong_network_output_withdrawal_and_body(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g.base(rng, ctx)
    d.outputs.append(g.out_legacy(g.enterprise("u6", 1), 4_000_000))
    d.fields[5] = g._wdrl([(g.reward_account("s1", 1), 0)])
    d.fields[15] = uint(1)
    d.signers.add("s1")
    return d


@case
def _byron_output_attrs_64(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g.base(rng, ctx, n_out=1)
    d.outputs.append(g.out_legacy(byron_address(bytes(range(64))), 5_000_000))
    return d


@case
def _byron_output_attrs_65(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g.base(rng, ctx, n_out=1)
    d.outputs.append(g.out_legacy(byron_address(bytes(range(65))), 5_000_000))
    return d


@case
def _byron_output_unknown_attrs_65(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """40 bytes of derivation path and an unparsed attribute of 25 bytes: 65 in all."""
    addr = byron_address(bytes(40), unknown={7: b"\x11" * 25})
    d = g.base(rng, ctx, n_out=1)
    d.outputs.append(g.out_legacy(addr, 5_000_000))
    return d


@case
def _byron_output_unknown_attrs_64(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    addr = byron_address(bytes(40), unknown={7: b"\x11" * 24})
    d = g.base(rng, ctx, n_out=1)
    d.outputs.append(g.out_legacy(addr, 5_000_000))
    return d


@case
def _byron_outputs_two_too_big(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g.base(rng, ctx, n_out=1)
    d.outputs.append(g.out_legacy(byron_address(bytes(80)), 5_000_000))
    d.outputs.append(g.out_map(byron_address(b"\x01" * 66), 6_000_000))
    return d


@case
def _byron_attrs_too_big_and_mainnet(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    """No network magic (a mainnet Byron address) and 65 bytes of attributes: the
    attributes before the network, then the withdrawal's network.
    """
    d = g.base(rng, ctx, n_out=1)
    d.outputs.append(g.out_legacy(byron_address(bytes(65), magic=None), 5_000_000))
    d.fields[5] = g._wdrl([(g.reward_account("s1", 1), 0)])
    d.signers.add("s1")
    return d


@case
def _byron_output_mainnet(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g.base(rng, ctx, n_out=1)
    d.outputs.append(g.out_legacy(byron_address(bytes(8), magic=None), 5_000_000))
    return d


# --- the forecast horizon --------------------------------------------------------------------


@case
def _plutus_upper_bound_past_horizon(rng: Any, ctx: tx_corpus_gen.Ctx) -> Any:
    d = g._plutus(rng, ctx)
    d.fields[3] = uint(10_000_000)
    return d


# --- the last four checks: block-path cases (not frozen yet) -------------------------------
#
# ``validateWrongNetworkInTxBody``, ``validateMaxTxSizeUTxO``, ``validateExUnitsTooBigUTxO``
# and ``validateTooManyCollateralInputs`` run in that order (Babbage Rules/Utxo.hs:416-427).
# No ``applyTx`` case can pin the middle two: the mempool's ``txMeasurePhase1`` refuses a
# transaction over ``maxTxSize`` or ``maxTxExUnits`` before the ledger rules run
# (``txMeasureAlonzo``, ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/
# Shelley/Ledger/Mempool.hs:426-439, 645-656; the oracle's ``apply_tx`` runs it,
# infra/ledger-oracle/src/LedgerOracle/Ledger.hs:469-495). On the block path nothing
# does, so these cases edit the PlutusV3 transaction of block 2 of the frozen 11.2.4
# transaction chain (:mod:`vibe.tools.conformance.bbody_cases`) to fail two neighbouring
# checks; ``apply_block`` gives LEDGERS's failures for it. They are judged by adding them
# to ``bbody_cases.KINDS`` and freezing that module's vectors with the pinned e7 image
# (held row, M7.4.6).

#: maxTxSize, maxCollateralInputs and maxTxExUnits steps of the transaction chain's
#: protocol parameters (its env/shelley-genesis.json and env/alonzo-genesis.json).
CHAIN_MAX_TX_SIZE = 16_384
CHAIN_MAX_COLLATERAL_INPUTS = 3
CHAIN_MAX_TX_EX_UNITS_STEPS = 10_000_000_000


def with_tx_edits(
    b: Any,
    tx: int,
    *,
    network: int | None = None,
    pad: bool = False,
    steps: int | None = None,
    extra_collateral: int = 0,
) -> bytes:
    """Chain block ``b`` with transaction ``tx`` edited, the header kept.

    ``network`` sets the body's network id (key 15); ``pad`` gives the transaction
    auxiliary data of 260 metadata byte strings of 64 bytes, so it is over ``maxTxSize``;
    ``steps`` sets its first redeemer's steps; ``extra_collateral`` adds that many
    collateral inputs of an unknown transaction. Any body edit also breaks the vkey
    witnesses, and the padding has no auxiliary-data hash: Haskell reports those too.
    """
    from vibe.tools.conformance import bbody_cases as bc
    from vibe.tools.conformance.mutations import map_get, map_set

    bodies, wits, aux, invalid = bc.body_fields(b)
    body = bodies.children[tx]
    if network is not None:
        map_set(body, 15, uint(network))
    if extra_collateral:
        coll = map_get(body, 13)
        if coll is None or coll.major != 6:
            raise ValueError(f"transaction {tx} has no tagged collateral set")
        coll.children[0] = array(
            coll.children[0].children
            + [
                array(
                    [
                        bstr(hashlib.blake2b(b"vibe-m7.4.6/coll%d" % i, digest_size=32).digest()),
                        uint(0),
                    ]
                )
                for i in range(extra_collateral)
            ]
        )
    if steps is not None:
        bc.redeemer_ex_units(wits.children[tx])[0].children[1] = uint(steps)
    if pad:
        meta = cmap([(uint(674), array([bstr(bytes([i % 256]) * 64) for i in range(260)]))])
        aux = cmap(aux.pairs() + [(uint(tx), meta)])
    return bc.with_body(b, [bodies, wits, aux, invalid])


#: Each block-path case: its edit of block 2's PlutusV3 transaction and the two
#: checks it fails, in ``babbageUtxoValidation``'s order.
BLOCK_TAIL_CASES: dict[str, tuple[dict[str, Any], tuple[str, str]]] = {
    "utxo_tail_network_then_size": (
        {"network": 1, "pad": True},
        ("WrongNetworkInTxBody", "MaxTxSizeUTxO"),
    ),
    "utxo_tail_size_then_ex_units": (
        {"pad": True, "steps": CHAIN_MAX_TX_EX_UNITS_STEPS + 1},
        ("MaxTxSizeUTxO", "ExUnitsTooBigUTxO"),
    ),
    "utxo_tail_ex_units_then_collateral": (
        {
            "steps": CHAIN_MAX_TX_EX_UNITS_STEPS + 1,
            "extra_collateral": CHAIN_MAX_COLLATERAL_INPUTS,
        },
        ("ExUnitsTooBigUTxO", "TooManyCollateralInputs"),
    ),
}


def block_tail_case(name: str, b: Any) -> bytes:
    """The bytes of block-path case ``name`` on chain block 2 (``b``)."""
    from vibe.tools.conformance import bbody_cases as bc

    return with_tx_edits(b, bc.PLUTUS_V3_TX, **BLOCK_TAIL_CASES[name][0])


def names() -> list[str]:
    return list(_BUILDERS)


def build(name: str, ctx: tx_corpus_gen.Ctx | None = None) -> bytes:
    """The bytes of case ``name``: a function of the generator's seed and the case name."""
    c = ctx if ctx is not None else tx_corpus.context()
    return _BUILDERS[name](g.case_rng(g.SEED, f"m7.4.6/{name}", 0), c)


def cases() -> list[dict[str, Any]]:
    """Every case as a corpus-style row (``generated`` family, judged on the ticked state)."""
    ctx = tx_corpus.context()
    return [
        {
            "n": n,
            "family": "generated",
            "cls": "utxo_order",
            "kind": name,
            "index": 0,
            "base_n": None,
            "cbor": build(name, ctx).hex(),
        }
        for n, name in enumerate(names())
    ]


# ---------------------------------------------------------------------------
# Freezing
# ---------------------------------------------------------------------------


def compute(image: str, work: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Every case through ``applyTx`` at PV 10 and 11; ``(rows, meta)``."""
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle

    rows = cases()
    out = [{"name": r["kind"], "cbor": r["cbor"]} for r in rows]
    states: dict[str, Any] = {}
    frozen = json.loads(tx_corpus.META.read_text())["states"]
    with SubprocessLedgerOracle(
        image=image, mounts=[str(tx_corpus.FIXTURE.resolve()), str(work.resolve())]
    ) as oracle:
        txids, _ = tx_corpus.decodes(oracle, rows)
        for pv in tx_corpus.PVS:
            snap = tx_corpus.derive_snapshot(work, pv)
            verdicts, pre = tx_corpus.judge(oracle, snap, rows, txids)
            sha = hashlib.sha256(pre).hexdigest()
            if sha != frozen[f"pv{pv}"]["pre_nes_sha256"]:
                raise ValueError(f"pv{pv}: the ticked state is not the gate corpus's")
            for o, v in zip(out, verdicts, strict=True):
                v = {k: x for k, x in v.items() if k not in ("n", "post_nes_sha256")}
                o[f"pv{pv}"] = v
            states[f"pv{pv}"] = {"protocol_version": [pv, 0], "pre_nes_sha256": sha}
        iid = oracle.image_id
        target = oracle.version().get("target")
    meta = {
        "module": "m7.4.6",
        "check": "python -m vibe.tools.conformance.utxo_order_cases --check",
        "oracle": {"image_id": iid, "target": target},
        "states": states,
        "pre_state": "tests/conformance/differential/tx/corpus/pv<N>/pre.nes.cbor.gz",
        "generator": {
            "seed": g.SEED,
            "sources_sha256": {
                str(Path(m.__file__).resolve().relative_to(REPO)): hashlib.sha256(
                    Path(m.__file__).read_bytes()  # type: ignore[arg-type]
                ).hexdigest()
                for m in (tx_corpus_gen, sys.modules[__name__])
            },
        },
        "cases": len(out),
    }
    return out, meta


def _rows_bytes(rows: Sequence[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def load() -> list[dict[str, Any]]:
    return [json.loads(x) for x in CASES.read_text().splitlines() if x]


def main(argv: list[str] | None = None) -> int:
    from vibe.tools.oracle.ledger import require_freezable

    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    m = p.add_mutually_exclusive_group(required=True)
    m.add_argument("--freeze", action="store_true")
    m.add_argument("--check", action="store_true")
    p.add_argument("--image", default=os.environ.get("VIBE_LEDGER_ORACLE_IMAGE", IMAGE))
    args = p.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="vibe-m746-"))
    try:
        rows, meta = compute(args.image, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    data = _rows_bytes(rows)
    if args.check:
        if CASES.read_bytes() != data:
            print("the oracle's answers differ from the frozen rows", file=sys.stderr)
            return 1
        print(f"{len(rows)} rows match")
        return 0
    meta["oracle"]["image_id"] = require_freezable(meta["oracle"]["image_id"])
    meta["cases_sha256"] = hashlib.sha256(data).hexdigest()
    OUT.mkdir(parents=True, exist_ok=True)
    CASES.write_bytes(data)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"froze {len(rows)} cases x {len(tx_corpus.PVS)} PVs with {meta['oracle']['image_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
