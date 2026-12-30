"""Seeded Conway transactions for the M7.4.21 gate corpus (module m7.4.21, the Haskell side).

Every case is a function of ``(SEED, kind, index)`` and of the static ledger
context below (:class:`Ctx`); nothing reads a clock or global random state, so
the corpus regenerates byte for byte (Antithesis determinism,
:func:`vibe.tools.conformance.mutations.case_rng`'s scheme under its own
prefix). The transactions are built and signed here, against the derived
devnet state :mod:`vibe.tools.conformance.tx_corpus` writes: the
devnet-conway snapshot (tip slot 1349), edited by m7.4.12's governance set-up
(:func:`vibe.tools.oracle.gov_vectors.setup_nes`: registered accounts ``s1``
and ``s2``, the DRep ``d1``, the pool ``p1``, a committee and the proposals
``G0``-``G7``) and planted with outputs this module's keys own
(:data:`PLANTED`). Because every key is ours, a mutation of the body is
re-signed and its failure is the field's alone; a few kinds break the
signatures on purpose.

The kinds cover every field class of a Conway transaction body and witness set
(:data:`KINDS`, ``cls``): inputs, outputs and values (mint included), fees, the
validity interval, certificates, withdrawals, votes and proposals, the treasury
value and donation, reference inputs and reference-script sizes, collateral
(with a PlutusV3 spend), auxiliary data, witness sets, and the short-signature
class (signatures, keys and hashes one byte short or long), the class one
disagreement of which has disqualified an entry before. Each kind has a
valid neighbour so both verdicts are exercised. Version 2 (the m7.4.21 review) adds,
after every version-1 kind: the reference-script limit to the byte, a DRep, a pool and
a hot key that register and vote in one transaction (GOV sees the certificate state
after CERTS, Conway Rules/Ledger.hs:406-433), an account registered or unregistered
next to a proposal returning to it, several LEDGER failures at once (their order), and
``is_valid`` false without a script (LEDGER runs UTXOW alone, Ledger.hs:376-450). Haskell's verdict, not the
kind's name, is the expected answer: the names say what the bytes do, the
frozen verdicts say what 11.2.4 made of them.

Version 3 (m7.4.21d, the conformance audit's G2 and G7) appends, after every
version-2 kind (each version-2 case keeps its bytes and its index): the missing
vkey witnesses the corpus had no case of (an unsigned tag-7 registration, an
unsigned committee, DRep or SPO voter, a pool owner who does not sign;
``getConwayWitsVKeyNeeded``, Conway ``UTxO.hs:177-196``, ``TxCert.hs:832-850``,
Shelley ``UTxO.hs:205-250``), the UTXOW datum and script rules
(``MissingRequiredDatums`` and ``UnspendableUTxONoDatumHash``, Alonzo
``Rules/Utxow.hs:241-242`` with ``UTxO.hs:256-279``, CIP-69's PlutusV3 exemption;
``MalformedReferenceScripts``, Babbage ``Rules/Utxow.hs:262-291``; Plutus scripts
in the auxiliary data, ``validateAlonzoTxAuxData``, Alonzo ``TxAuxData.hs:362-373``
via Shelley ``Rules/Utxow.hs:453``) and the withdrawing and proposing script purposes
(Conway ``UTxO.hs:62-100``; the withdrawing index under ``Ord AccountAddress``,
cardano-ledger-core ``Address.hs:183-191`` and ``Credential.hs:98-101``). The kinds that
spend a Plutus-locked output or withdraw from a script account are judged on the
**setup state**: the ticked state after one key-signed transaction
(:func:`setup_tx`) that creates PlutusV1/V2/V3-locked outputs with and without a datum
hash and registers two script stake accounts (a tag-0 registration needs no witness,
``TxCert.hs:836``). The setup transaction is a corpus row of its own (family ``setup``)
judged by Haskell like any other; the planted outputs and the ticked state are
unchanged, so every other frozen set built on ``pv<N>/pre.nes.cbor.gz`` keeps its
state.

Held off: failing Plutus scripts beyond the version-3 always-succeeding V1/V2/V3
scripts are M7.5.10's phase-2 battery (VNODE-571); its cases join this corpus's base
when they merge.

Haskell rules the kinds aim at (paths under ``vendor/cardano-ledger/eras/``):
Conway ``Rules/Ledger.hs`` (treasury value :455-466, reference-script size
:468-481, withdrawals delegated), ``Rules/Mempool.hs:126-143`` (unelected
committee before PV 11), ``Rules/Deleg.hs:195-301``, ``Rules/GovCert.hs``,
``Rules/Gov.hs``, ``Rules/Utxo.hs`` (with Babbage ``Rules/Utxo.hs:210-235``
``disjointRefInputs``, only before PV 11), ``Rules/Utxow.hs`` (Alonzo
``Rules/Utxow.hs:280-300``: ``PPViewHashesDontMatch`` before PV 11,
``ScriptIntegrityHashMismatch`` from it), Shelley ``Rules/Pool.hs``, Conway
``Tx.hs:105-146`` (``getConwayMinFeeTx``, ``tierRefScriptFee``) and the Conway
decoders (``TxBody/Internal.hs``, ``TxCert.hs``, Alonzo ``TxWits.hs``,
cardano-ledger-core ``Keys/WitVKey.hs:106-110``).
"""

from __future__ import annotations

import hashlib
import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cache
from typing import Any

from vibe.tools.conformance.mutations import (
    SET_TAG,
    Item,
    array,
    bstr,
    cmap,
    encode,
    nint,
    parse,
    simple,
    tag,
    text,
    uint,
)

__all__ = [
    "GENERATOR_VERSION",
    "KINDS",
    "PLANTED",
    "PLANT_TXID",
    "SEED",
    "Ctx",
    "Kind",
    "Planted",
    "build_case",
    "case_rng",
    "kind_order",
    "kinds_at",
    "setup_tx",
    "setup_txid",
]

#: The corpus seed. Every generated case is a function of it, its kind and its index.
SEED = 421
#: Bumped whenever any generated byte changes; recorded in the corpus meta. Version 2
#: (the m7.4.21 review) appends kinds and two planted outputs; every version-1 case
#: keeps its bytes and its index. Version 3 (m7.4.21d) appends kinds and the setup
#: transaction (:func:`setup_tx`); every version-2 case keeps its bytes and its index,
#: and the planted outputs and the ticked state do not change.
GENERATOR_VERSION = 3

#: The planted outputs' transaction id (no transaction has it; the snapshot holds them).
PLANT_TXID = hashlib.blake2b(b"vibe-m7.4.21/plant", digest_size=32).digest()

_GOV_NAMES = frozenset({"s1", "s2", "d1", "p1", "c1", "c2", "c3", "c4", "h1", "h2", "h3"})


def case_rng(seed: int, kind: str, index: int) -> random.Random:
    """``random.Random`` of SHA-256(prefix, seed, kind, index): one case's only randomness."""
    digest = hashlib.sha256(f"m7.4.21:{seed}:{kind}:{index}".encode()).digest()
    return random.Random(int.from_bytes(digest, "big"))


# ---------------------------------------------------------------------------
# Keys, hashes, addresses
# ---------------------------------------------------------------------------


def _b2b(data: bytes, size: int) -> bytes:
    return hashlib.blake2b(data, digest_size=size).digest()


@cache
def _sk(name: str) -> Any:
    from vibe.cardano.crypto.dsign import gen_key_dsign

    return gen_key_dsign(_b2b(b"vibe-m7.4.21/" + name.encode(), 32))


@cache
def vkey(name: str) -> bytes:
    """The Ed25519 verification key of ``name`` (m7.4.12's names are its keys)."""
    if name in _GOV_NAMES:
        from vibe.tools.oracle import gov_vectors

        return gov_vectors.vkey(name)
    from vibe.cardano.crypto.dsign import ed25519_derive_vk

    return bytes(ed25519_derive_vk(_sk(name)))


def sign(name: str, msg: bytes) -> bytes:
    """``signedDSIGN`` of ``msg`` by ``name`` (deterministic Ed25519)."""
    if name in _GOV_NAMES:
        from vibe.tools.oracle.gov_vectors import sign as gov_sign

        return gov_sign(name, msg)
    from vibe.cardano.crypto.dsign import ed25519_sign

    return bytes(ed25519_sign(_sk(name), msg))


@cache
def kh(name: str) -> bytes:
    """``hashKey``: Blake2b-224 of the verification key."""
    return _b2b(vkey(name), 28)


def script_hash(script: bytes, lang_tag: int = 0) -> bytes:
    """``hashScript``: Blake2b-224 of the language tag then the script bytes (0 native, 3 V3)."""
    return _b2b(bytes([lang_tag]) + script, 28)


def enterprise(name: str, network: int = 0) -> bytes:
    """A key enterprise address (header ``0b0110000n``)."""
    return bytes([0x60 | network]) + kh(name)


def base_address(pay: str, stake: str, network: int = 0) -> bytes:
    """A key/key base address (header ``0b0000000n``)."""
    return bytes([network]) + kh(pay) + kh(stake)


def script_enterprise(sh: bytes, network: int = 0) -> bytes:
    """A script enterprise address (header ``0b0111000n``)."""
    return bytes([0x70 | network]) + sh


def reward_account(name: str, network: int = 0) -> bytes:
    """A key reward account (header ``0b1110000n``)."""
    return bytes([0xE0 | network]) + kh(name)


def kcred(name: str) -> Item:
    """``[0, keyhash]``: a key credential."""
    return array([uint(0), bstr(kh(name))])


# Native scripts (Allegra ``Timelock`` CBOR, Scripts.hs): [0, kh] sig, [1, xs] all,
# [2, xs] any, [3, n, xs] m-of-n, [4, slot] invalid-before, [5, slot] invalid-hereafter.


def ns_sig(name: str) -> bytes:
    return encode(array([uint(0), bstr(kh(name))]))


def ns_all(*scripts: bytes) -> bytes:
    return encode(array([uint(1), array([parse(s) for s in scripts])]))


def ns_before(slot: int) -> bytes:
    return encode(array([uint(4), uint(slot)]))


def ns_after(slot: int) -> bytes:
    return encode(array([uint(5), uint(slot)]))


def ns_big(size: int, name: str = "u3") -> bytes:
    """``RequireAnyOf`` of copies of one signature clause, ``size`` bytes long."""
    clause = array([uint(0), bstr(kh(name))])  # 32 bytes
    n = (size - 4) // 32 if size < 4 + 32 * 256 else (size - 5) // 32
    out = encode(array([uint(2), array([clause] * n)]))
    if len(out) != size:
        raise ValueError(
            f"ns_big({size}) is {len(out)} bytes: sizes are 4 + 32k (k < 256) or 5 + 32k"
        )
    return out


def ns_exact(size: int, name: str = "u3") -> bytes:
    """``RequireAnyOf`` of signature clauses padded with ``RequireTimeStart`` clauses to
    exactly ``size`` bytes (any ``size`` of at least ``5 + 32 * 256``).

    The padding clauses ``[4, slot]`` are 3, 4 or 5 bytes (``slot`` 0, 24, 256); an
    ``AnyOf`` list of 256 to 65535 clauses has a 3-byte header after ``[2, ...]``.
    """
    clause = array([uint(0), bstr(kh(name))])  # 32 bytes
    pads = {
        3: array([uint(4), uint(0)]),
        4: array([uint(4), uint(24)]),
        5: array([uint(4), uint(256)]),
    }
    n, r = divmod(size - 5, 32)
    if r in (1, 2):
        n, r = n - 1, r + 32
    widths: list[int] = []
    while r:
        w = 5 if r >= 8 or r == 5 else r if r in (3, 4) else 3
        widths.append(w)
        r -= w
    out = encode(array([uint(2), array([clause] * n + [pads[w] for w in widths])]))
    if len(out) != size or n + len(widths) < 256:
        raise ValueError(f"ns_exact({size}) is {len(out)} bytes")
    return out


#: ``RequireSignature u1``: the native-script outputs' lock.
NATIVE = ns_sig("u1")
#: ``RequireAllOf [RequireSignature u2, RequireTimeStart 1000]``.
TIMELOCK = ns_all(ns_sig("u2"), ns_before(1000))
#: ``RequireAllOf [RequireSignature u2, RequireTimeExpire 2000]``.
EXPIRING = ns_all(ns_sig("u2"), ns_after(2000))
#: The minting policies: ``RequireSignature u0`` and ``RequireSignature u4``.
POLICY_A_SCRIPT = ns_sig("u0")
POLICY_B_SCRIPT = ns_sig("u4")
POLICY_A = script_hash(POLICY_A_SCRIPT)
POLICY_B = script_hash(POLICY_B_SCRIPT)
#: A PlutusV3 script taking one argument (the ScriptContext), as m7.5.7's
#: cost-model vectors write it: the CBOR byte string holding the flat program
#: (``PlutusBinary``; its hash is over these bytes, Language.hs ``hashPlutusScript``).
PLUTUS_V3 = bytes.fromhex("450100002499")
PLUTUS_V3_HASH = script_hash(PLUTUS_V3, 3)
#: The inline datum of the Plutus outputs: the integer 42.
DATUM_42 = encode(uint(42))
DATUM_42_HASH = _b2b(DATUM_42, 32)

REF_SIZES = {100: 1_028, 101: 25_029, 102: 60_037, 103: 90_021, 104: 110_021}
#: The planted outputs whose native reference scripts, with output 104's, total exactly
#: ``maxRefScriptSizePerTx`` (204,800 bytes, Conway PParams.hs) and one byte more: the
#: boundary of ``validateRefScriptSize``'s ``<=`` (Conway Rules/Ledger.hs:467-481).
REF_LIMIT_SIZES = {106: 204_800 - 110_021, 107: 204_800 - 110_021 + 1}


@dataclass(frozen=True, slots=True)
class Planted:
    """One output planted in the derived snapshot under :data:`PLANT_TXID`."""

    ix: int
    kind: str
    owner: str | None
    addr: bytes
    coin: int
    assets: Mapping[bytes, Mapping[bytes, int]] = field(default_factory=dict)
    datum: tuple[str, bytes] | None = None  # ("hash", h) or ("inline", data)
    script: tuple[str, bytes] | None = None  # ("native", bytes) or ("plutus3", bytes)

    @property
    def ref_size(self) -> int:
        """The reference script's size (``originalBytesSize``), 0 without one."""
        return 0 if self.script is None else len(self.script[1])


def _planted() -> dict[int, Planted]:
    out: dict[int, Planted] = {}
    for ix in range(64):
        owner = f"u{ix % 16}"
        out[ix] = Planted(ix, "key", owner, enterprise(owner), 100_000_000 + ix * 1_000)
    for ix in range(64, 72):
        owner = f"u{ix - 64}"
        assets = {
            POLICY_A: {b"tokA": 1_000 + ix, b"tokB": 5},
            POLICY_B: {b"": 7},
        }
        out[ix] = Planted(ix, "assets", owner, enterprise(owner), 10_000_000, assets)
    for ix in range(80, 84):
        out[ix] = Planted(ix, "native", None, script_enterprise(script_hash(NATIVE)), 50_000_000)
    for ix in range(84, 88):
        out[ix] = Planted(
            ix, "timelock", None, script_enterprise(script_hash(TIMELOCK)), 50_000_000
        )
    for ix in range(88, 90):
        out[ix] = Planted(
            ix, "expiring", None, script_enterprise(script_hash(EXPIRING)), 50_000_000
        )
    for ix in range(90, 94):
        out[ix] = Planted(
            ix,
            "plutus",
            None,
            script_enterprise(PLUTUS_V3_HASH),
            50_000_000,
            datum=("inline", DATUM_42),
        )
    for ix, size in REF_SIZES.items():
        out[ix] = Planted(
            ix, "ref", "u15", enterprise("u15"), 1_000_000_000, script=("native", ns_big(size))
        )
    out[105] = Planted(
        105, "ref", "u15", enterprise("u15"), 1_000_000_000, script=("plutus3", PLUTUS_V3)
    )
    for ix, size in REF_LIMIT_SIZES.items():
        out[ix] = Planted(
            ix, "ref", "u15", enterprise("u15"), 1_000_000_000, script=("native", ns_exact(size))
        )
    for ix in (110, 111):
        out[ix] = Planted(
            ix, "datum", "u5", enterprise("u5"), 20_000_000, datum=("hash", DATUM_42_HASH)
        )
    return out


#: Every planted output, by index.
PLANTED: Mapping[int, Planted] = _planted()

KEY_UTXOS = [ix for ix, p in PLANTED.items() if p.kind == "key"]
ASSET_UTXOS = [ix for ix, p in PLANTED.items() if p.kind == "assets"]


# ---------------------------------------------------------------------------
# The ledger context
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Ctx:
    """What the generator needs from the derived state (identical at PV 10 and 11).

    ``slot`` is the mempool's slot (the tip's successor, ``tick``'s default),
    ``epoch`` its epoch; the rest are the current ``PParams`` and the treasury
    (``ChainAccountState``) of the set-up state.
    """

    slot: int
    epoch: int
    treasury: int
    fee_per_byte: int
    fee_fixed: int
    coins_per_byte: int
    max_tx_size: int
    key_deposit: int
    drep_deposit: int
    gov_deposit: int
    pool_deposit: int
    e_max: int
    ref_cost_per_byte: Fraction
    price_mem: Fraction
    price_steps: Fraction
    max_tx_ex: tuple[int, int]
    collateral_percent: int
    p1_vrf: bytes
    lang_view_v3: Any = None
    lang_view_v1: Any = None
    lang_view_v2: Any = None


# ---------------------------------------------------------------------------
# Drafts
# ---------------------------------------------------------------------------


def _txin(txid: bytes, ix: int) -> Item:
    return array([bstr(txid), uint(ix)])


def pin(ix: int) -> Item:
    """The planted input ``ix``."""
    return _txin(PLANT_TXID, ix)


def value(coin: int, assets: Mapping[bytes, Mapping[bytes, int]] | None = None) -> Item:
    """``coin`` or ``[coin, multiasset]`` (Mary ``Value``)."""
    if not assets:
        return uint(coin)
    return array([uint(coin), multiasset(assets)])


def multiasset(assets: Mapping[bytes, Mapping[bytes, int]]) -> Item:
    """``{policy: {name: qty}}`` in canonical order (mint quantities may be negative)."""
    pairs = []
    for pid in sorted(assets):
        inner = []
        for name in sorted(assets[pid], key=lambda n: (len(n), n)):
            q = assets[pid][name]
            inner.append((bstr(name), uint(q) if q >= 0 else nint(q)))
        pairs.append((bstr(pid), cmap(inner)))
    return cmap(pairs)


def out_legacy(
    addr: bytes, coin: int, assets: Any = None, datum_hash: bytes | None = None
) -> Item:
    """``[address, value(, datum_hash)]`` (the legacy array form)."""
    items = [bstr(addr), value(coin, assets)]
    if datum_hash is not None:
        items.append(bstr(datum_hash))
    return array(items)


def out_map(
    addr: bytes,
    coin: int,
    assets: Any = None,
    *,
    datum: Item | None = None,
    script_ref: Item | None = None,
) -> Item:
    """``{0: address, 1: value, 2: datum_option, 3: script_ref}`` (Babbage post-Alonzo form)."""
    pairs = [(uint(0), bstr(addr)), (uint(1), value(coin, assets))]
    if datum is not None:
        pairs.append((uint(2), datum))
    if script_ref is not None:
        pairs.append((uint(3), script_ref))
    return cmap(pairs)


def tag24(item: Item) -> Item:
    raw = encode(item)
    return tag(24, bstr(raw))


def set_of(items: Sequence[Item]) -> Item:
    return tag(SET_TAG, array(list(items)))


@dataclass
class Draft:
    """A transaction before balancing, fees and signatures.

    ``consumed``/``produced`` are the lovelace the body's certificates,
    withdrawals, proposals and donation add to each side of the balance
    (``consumed``/``produced``, Conway ``Rules/Utxo.hs``); the change output
    (to ``u0``) balances the rest unless ``change`` is off. ``fee_delta`` is
    added to the minimum fee when ``exact_fee`` is set, else a seeded slack is.
    ``edit_body`` runs on the body item before signing (the signatures hold),
    ``post`` on the whole transaction after (they may not).
    """

    inputs: list[int | Item] = field(default_factory=list)
    outputs: list[Item] = field(default_factory=list)
    fields: dict[int, Item] = field(default_factory=dict)
    signers: set[str] = field(default_factory=set)
    natives: list[bytes] = field(default_factory=list)
    plutus_v3: list[bytes] = field(default_factory=list)
    wits_extra: dict[int, Item] = field(default_factory=dict)
    vkey_extra: list[Item] = field(default_factory=list)
    aux: Item | None = None
    aux_hash: bool = True
    is_valid: bool = True
    consumed: int = 0
    produced: int = 0
    mint: dict[bytes, dict[bytes, int]] = field(default_factory=dict)
    change: bool = True
    change_delta: int = 0
    exact_fee: bool = False
    fee_delta: int = 0
    fee: int | None = None
    ref_size: int = 0
    redeemers: Item | None = None
    exunits: tuple[int, int] = (0, 0)
    integrity: bool = False
    uses_v3: bool = False
    datums: Item | None = None
    edit_body: list[Callable[[Item], None]] = field(default_factory=list)
    post: list[Callable[[Item], None]] = field(default_factory=list)
    plutus_v1: list[bytes] = field(default_factory=list)
    plutus_v2: list[bytes] = field(default_factory=list)
    #: PlutusV1/V2 languages whose views the integrity hash binds (version 3; V3 is
    #: ``uses_v3``).
    legacy_langs: set[int] = field(default_factory=set)


def _assets_add(acc: dict[bytes, dict[bytes, int]], assets: Mapping, sign_: int = 1) -> None:
    for pid, names in assets.items():
        for n, q in names.items():
            d = acc.setdefault(pid, {})
            d[n] = d.get(n, 0) + sign_ * q


def _assets_of(item: Item) -> tuple[int, dict]:
    """The coin and assets of a well-formed output item (either form); 0 for malformed ones."""
    v = (
        item.children[1]
        if item.major == 4
        else next((x for k, x in item.pairs() if k.arg == 1), None)
    )
    if v is None or v.major not in (0, 4):
        return 0, {}
    if v.major == 0:
        return v.arg or 0, {}
    coin = v.children[0].arg if v.children[0].major == 0 else 0
    assets: dict[bytes, dict[bytes, int]] = {}
    if len(v.children) > 1 and v.children[1].major == 5:
        for pk, inner in v.children[1].pairs():
            for nk, q in inner.pairs():
                if q.major == 0:
                    assets.setdefault(pk.payload, {})[nk.payload] = q.arg or 0
    return coin or 0, assets


def min_ada(out: Item, ctx: Ctx) -> int:
    """``getMinCoinTxOut``: ``(160 + serSize txout) * coinsPerUTxOByte`` (Babbage/TxOut.hs)."""
    return (160 + len(encode(out))) * ctx.coins_per_byte


def tier_ref_script_fee(ctx: Ctx, size: int) -> int:
    """``tierRefScriptFee 1.2 25600 minFeeRefScriptCostPerByte`` (Conway/Tx.hs:126-146)."""
    acc = Fraction(0)
    price = ctx.ref_cost_per_byte
    n = size
    while n >= 25_600:
        acc += 25_600 * price
        price *= Fraction(6, 5)
        n -= 25_600
    return math.floor(acc + n * price)


def min_fee(tx_len: int, ctx: Ctx, d: Draft) -> int:
    """``getConwayMinFeeTx``: ``a * size + b``, the script fee, the reference-script fee.

    ``size`` is ``sizeAlonzoTxF`` (the transaction without its is-valid flag,
    Alonzo/Tx.hs:377-385): one byte less than the bytes. The script fee is
    ``txscriptfee``'s one ceiling over both prices (Alonzo/Tx.hs).
    """
    mem, steps = d.exunits
    script_fee = math.ceil(ctx.price_mem * mem + ctx.price_steps * steps)
    return (
        ctx.fee_per_byte * (tx_len - 1)
        + ctx.fee_fixed
        + script_fee
        + tier_ref_script_fee(ctx, d.ref_size)
    )


def _body(d: Draft, fee: int, ctx: Ctx) -> Item:
    outputs = list(d.outputs)
    if d.change:
        coin = d.consumed - d.produced - fee + d.change_delta
        assets: dict[bytes, dict[bytes, int]] = {}
        for i in d.inputs:
            if isinstance(i, int) and i in PLANTED:
                coin += PLANTED[i].coin
                _assets_add(assets, PLANTED[i].assets)
        _assets_add(assets, d.mint)
        for o in d.outputs:
            c, a = _assets_of(o)
            coin -= c
            _assets_add(assets, a, -1)
        assets = {p: {n: q for n, q in ns.items() if q > 0} for p, ns in assets.items()}
        assets = {p: ns for p, ns in assets.items() if ns}
        outputs.append(out_legacy(enterprise("u0"), max(coin, 0), assets or None))
    ins = [pin(i) if isinstance(i, int) else i for i in d.inputs]
    body: dict[int, Item] = {0: set_of(ins), 1: array(outputs), 2: uint(fee)}
    body.update(d.fields)
    if d.mint:
        body[9] = multiasset(d.mint)
    if d.aux is not None and d.aux_hash and 7 not in d.fields:
        body[7] = bstr(_b2b(encode(d.aux), 32))
    if d.integrity and 11 not in d.fields:
        body[11] = bstr(_integrity_hash(d, ctx))
    return cmap([(uint(k), body[k]) for k in sorted(body)])


def _integrity_hash(d: Draft, ctx: Ctx) -> bytes:
    """``hashScriptIntegrity`` of the draft's redeemers, datums and the V3 language view."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.ledger.eras.alonzo.script_integrity import hash_script_integrity

    views = [ctx.lang_view_v3] if d.uses_v3 else []
    views += [{1: ctx.lang_view_v1, 2: ctx.lang_view_v2}[lang] for lang in sorted(d.legacy_langs)]
    h = hash_script_integrity(
        None if d.redeemers is None else encode(d.redeemers),
        None if d.datums is None else encode(d.datums),
        views,
        era_version=Version(9),
    )
    return bytes(h)


def _wits(d: Draft, txid: bytes) -> Item:
    pairs: list[tuple[Item, Item]] = []
    vks = [array([bstr(vkey(n)), bstr(sign(n, txid))]) for n in sorted(d.signers)]
    vks += d.vkey_extra
    if vks:
        pairs.append((uint(0), set_of(vks)))
    if d.natives:
        pairs.append((uint(1), set_of([parse(s) for s in d.natives])))
    if d.datums is not None:
        pairs.append((uint(4), d.datums))
    if d.plutus_v1:
        pairs.append((uint(3), set_of([bstr(s) for s in d.plutus_v1])))
    if d.redeemers is not None:
        pairs.append((uint(5), d.redeemers))
    if d.plutus_v2:
        pairs.append((uint(6), set_of([bstr(s) for s in d.plutus_v2])))
    if d.plutus_v3:
        pairs.append((uint(7), set_of([bstr(s) for s in d.plutus_v3])))
    extra = dict(d.wits_extra)
    merged = {k.arg: v for k, v in pairs}
    merged.update(extra)
    return cmap([(uint(k), merged[k]) for k in sorted(merged)])  # type: ignore[arg-type]


def finish(d: Draft, ctx: Ctx, rng: random.Random) -> bytes:
    """Balance, fee, sign: the transaction's bytes."""
    slack = 0 if d.exact_fee else rng.randrange(100_000, 400_000)
    fee = d.fee if d.fee is not None else 300_000
    out = b""
    for _ in range(6):
        body = _body(d, fee, ctx)
        for f in d.edit_body:
            f(body)
        body_bytes = encode(body)
        txid = _b2b(body_bytes, 32)
        top = array(
            [
                parse(body_bytes),
                _wits(d, txid),
                simple(0xF5 if d.is_valid else 0xF4),
                d.aux if d.aux is not None else simple(0xF6),
            ]
        )
        for f in d.post:
            f(top)
        out = encode(top)
        if d.fee is not None:
            return out
        want = min_fee(len(out), ctx, d) + (d.fee_delta if d.exact_fee else slack)
        if want == fee:
            return out
        fee = max(want, 0)
    return out


# ---------------------------------------------------------------------------
# Building blocks for kinds
# ---------------------------------------------------------------------------


def pick_keys(rng: random.Random, n: int, pool: Sequence[int] = KEY_UTXOS) -> list[int]:
    return sorted(rng.sample(list(pool), n))


def base(rng: random.Random, ctx: Ctx, n_in: int | None = None, n_out: int | None = None) -> Draft:
    """A valid payment: 1-3 planted key inputs, 1-3 outputs, change to ``u0``."""
    ins = pick_keys(rng, n_in or rng.randint(1, 3))
    d = Draft(inputs=list(ins), signers={PLANTED[i].owner for i in ins})  # type: ignore[misc]
    for _ in range(n_out if n_out is not None else rng.randint(1, 3)):
        d.outputs.append(random_output(rng))
    return d


def random_address(rng: random.Random) -> bytes:
    u = f"u{rng.randrange(16)}"
    if rng.random() < 0.5:
        return enterprise(u)
    return base_address(u, f"k{rng.randrange(8)}")


def random_output(rng: random.Random, coin: int | None = None) -> Item:
    c = coin if coin is not None else rng.randrange(1_500_000, 20_000_000)
    if rng.random() < 0.5:
        return out_legacy(random_address(rng), c)
    return out_map(random_address(rng), c)


def _body_map(top: Item) -> Item:
    return top.children[0]


def _wits_map(top: Item) -> Item:
    return top.children[1]


def _get(m: Item, key: int) -> Item | None:
    for k, v in m.pairs():
        if k.major == 0 and k.arg == key:
            return v
    return None


def _vkey_wits(top: Item) -> list[Item]:
    vk = _get(_wits_map(top), 0)
    assert vk is not None
    arr = vk.children[0] if vk.major == 6 else vk
    return arr.children


def _set_body_entry(body: Item, key: int, val: Item) -> None:
    c = body.children
    for i in range(0, len(c), 2):
        if c[i].major == 0 and c[i].arg == key:
            c[i + 1] = val
            return
    pairs = body.pairs() + [(uint(key), val)]
    pairs.sort(key=lambda kv: kv[0].arg or 0)
    new = cmap(pairs)
    body.head, body.arg, body.children = new.head, new.arg, new.children


def _drop_body_entry(body: Item, key: int) -> None:
    pairs = [(k, v) for k, v in body.pairs() if not (k.major == 0 and k.arg == key)]
    new = cmap(pairs)
    body.head, body.arg, body.children = new.head, new.arg, new.children


def anchor(rng: random.Random, hash_len: int = 32) -> Item:
    return array(
        [text(f"https://vibe.example/a/{rng.randrange(10**6)}"), bstr(rng.randbytes(hash_len))]
    )


def gaid(ix: int, txid: bytes | None = None) -> Item:
    """``GovActionId`` of m7.4.12's seeded proposal ``G<ix>``."""
    from vibe.tools.oracle import gov_vectors

    return array([bstr(txid if txid is not None else gov_vectors.SEED_TXID), uint(ix)])


# ---------------------------------------------------------------------------
# The kinds
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Kind:
    """One generated kind: its field class, how many cases, and the builder.

    ``since`` is the generator version that added it (2 for every kind of versions 1
    and 2, which the frozen meta does not tell apart); ``state`` is ``"setup"`` for a
    kind judged on the setup state (:func:`setup_tx`), else ``None`` (the ticked state).
    """

    name: str
    cls: str
    count: int
    build: Callable[[random.Random, Ctx], bytes]
    note: str
    since: int = 2
    state: str | None = None


KINDS: dict[str, Kind] = {}
"""Every generated kind, in corpus order."""

_F = Callable[[random.Random, Ctx], Any]


def kind(
    cls: str, count: int, note: str, *, since: int = 2, state: str | None = None
) -> Callable[[_F], _F]:
    """Register a kind's draft builder under its function name (leading ``_`` dropped)."""

    def reg(fn: _F) -> _F:
        name = fn.__name__.lstrip("_")

        def build(rng: random.Random, ctx: Ctx) -> bytes:
            d = fn(rng, ctx)
            return d if isinstance(d, bytes) else finish(d, ctx, rng)

        if name in KINDS:
            raise ValueError(f"duplicate kind {name}")
        KINDS[name] = Kind(name, cls, count, build, note, since, state)
        return fn

    return reg


def kind_order() -> list[str]:
    """Every kind, in registration order (the corpus order)."""
    return list(KINDS)


def kinds_at(version: int) -> dict[str, Kind]:
    """The kinds generator version ``version`` builds, in corpus order."""
    return {k: v for k, v in KINDS.items() if v.since <= version}


def build_case(name: str, index: int, ctx: Ctx, seed: int = SEED) -> bytes:
    """The bytes of case ``index`` of ``name``."""
    return KINDS[name].build(case_rng(seed, name, index), ctx)


# --- inputs ---------------------------------------------------------------


@kind("inputs", 500, "1-4 planted key inputs, signed by their owners")
def _in_valid(rng: random.Random, ctx: Ctx) -> Draft:
    return base(rng, ctx, n_in=rng.randint(1, 4))


@kind("inputs", 80, "one input names a transaction that does not exist (BadInputsUTxO)")
def _in_unknown_txid(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.inputs.append(_txin(rng.randbytes(32), rng.randrange(4)))
    return d


@kind("inputs", 40, "an input index past the planted outputs")
def _in_unknown_ix(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.inputs.append(_txin(PLANT_TXID, rng.randrange(200, 65_536)))
    return d


@kind("inputs", 20, "an input index of 65536 (TxIx is a Word16)")
def _in_ix_overflow(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.inputs.append(_txin(PLANT_TXID, 65_536 + rng.randrange(1000)))
    return d


@kind("inputs", 40, "an empty input set (InputSetEmptyUTxO)")
def _in_empty(rng: random.Random, ctx: Ctx) -> Draft:
    d = Draft(outputs=[random_output(rng)], change=False, signers={"u0"})
    return d


@kind("inputs", 40, "one input written twice in the set")
def _in_duplicate(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    first = d.inputs[0]
    d.edit_body.append(lambda body: _get(body, 0).children[0].children.append(pin(first)))  # type: ignore[arg-type,union-attr]
    d.edit_body.append(lambda body: _recount_set(_get(body, 0)))  # type: ignore[arg-type]
    return d


def _recount_set(s: Item) -> None:
    arr = s.children[0] if s.major == 6 else s
    new = array(arr.children)
    arr.head, arr.arg = new.head, new.arg


@kind("inputs", 40, "the input set without tag 258")
def _in_untagged(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.edit_body.append(lambda body: _set_body_entry(body, 0, _get(body, 0).children[0]))  # type: ignore[union-attr]
    return d


@kind("inputs", 40, "the input set out of order")
def _in_unsorted(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=rng.randint(2, 4))

    def rev(body: Item) -> None:
        _get(body, 0).children[0].children.reverse()  # type: ignore[union-attr]

    d.edit_body.append(rev)
    return d


@kind("inputs", 60, "an input of another key, its owner not signing (MissingVKeyWitnessesUTXOW)")
def _in_missing_witness(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    owner = PLANTED[d.inputs[0]].owner  # type: ignore[index]
    other = rng.choice([i for i in KEY_UTXOS if PLANTED[i].owner != owner])
    d.inputs.append(other)
    return d


@kind("inputs", 60, "a native-script output spent with its script and u1's signature")
def _in_native_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    d.inputs.append(rng.choice([80, 81, 82, 83]))
    d.natives.append(NATIVE)
    d.signers.add("u1")
    return d


@kind("inputs", 40, "a native-script output spent without its script")
def _in_native_no_script(rng: random.Random, ctx: Ctx) -> Draft:
    d = _in_native_ok_draft(rng, ctx)
    d.natives.clear()
    return d


def _in_native_ok_draft(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    d.inputs.append(rng.choice([80, 81, 82, 83]))
    d.natives.append(NATIVE)
    d.signers.add("u1")
    return d


@kind("inputs", 40, "a native-script output spent without u1's signature")
def _in_native_no_sig(rng: random.Random, ctx: Ctx) -> Draft:
    d = _in_native_ok_draft(rng, ctx)
    d.signers.discard("u1")
    return d


@kind("inputs", 40, "a timelock (start 1000) spent with a validity start at or after 1000")
def _in_timelock_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    d.inputs.append(rng.choice([84, 85, 86, 87]))
    d.natives.append(TIMELOCK)
    d.signers.add("u2")
    d.fields[8] = uint(rng.randint(1000, ctx.slot))
    return d


@kind("inputs", 40, "a timelock (start 1000) spent with no or an early validity start")
def _in_timelock_early(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    d.inputs.append(rng.choice([84, 85, 86, 87]))
    d.natives.append(TIMELOCK)
    d.signers.add("u2")
    if rng.random() < 0.5:
        d.fields[8] = uint(rng.randint(0, 999))
    return d


@kind("inputs", 30, "an expiring script (2000) spent with a TTL at or before 2000, or none")
def _in_expiring(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    d.inputs.append(88 + rng.randrange(2))
    d.natives.append(EXPIRING)
    d.signers.add("u2")
    if rng.random() < 0.7:
        d.fields[3] = uint(rng.randint(ctx.slot + 1, 2100))
    return d


@kind("inputs", 30, "a planted output with a datum hash at a key address")
def _in_datum_hash_key(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    d.inputs.append(110 + rng.randrange(2))
    d.signers.add("u5")
    return d


# --- outputs and values ---------------------------------------------------


@kind("outputs", 300, "1-4 ada-only outputs to enterprise and base addresses")
def _out_valid(rng: random.Random, ctx: Ctx) -> Draft:
    return base(rng, ctx, n_out=rng.randint(1, 4))


@kind("outputs", 150, "planted assets moved to outputs, the rest to change")
def _out_assets(rng: random.Random, ctx: Ctx) -> Draft:
    ix = rng.choice(ASSET_UTXOS)
    p = PLANTED[ix]
    d = Draft(inputs=[ix, rng.choice(KEY_UTXOS)])
    d.signers = {PLANTED[i].owner for i in d.inputs}  # type: ignore[misc]
    moved = {POLICY_A: {b"tokA": rng.randint(1, p.assets[POLICY_A][b"tokA"])}}
    if rng.random() < 0.5:
        moved[POLICY_B] = {b"": rng.randint(1, 7)}
    d.outputs.append(out_legacy(random_address(rng), rng.randrange(2_000_000, 5_000_000), moved))
    return d


def _min_out(rng: random.Random, ctx: Ctx, delta: int) -> Draft:
    d = base(rng, ctx, n_out=0)
    addr = random_address(rng)
    form = out_legacy if rng.random() < 0.5 else (lambda a, c: out_map(a, c))
    coin = 1_000_000
    for _ in range(4):
        want = min_ada(form(addr, coin), ctx)
        if want == coin:
            break
        coin = want
    d.outputs.append(form(addr, coin + delta))
    return d


@kind("outputs", 60, "an output holding exactly its minimum ada")
def _out_min_exact(rng: random.Random, ctx: Ctx) -> Draft:
    return _min_out(rng, ctx, 0)


@kind("outputs", 60, "an output one lovelace under its minimum (BabbageOutputTooSmallUTxO)")
def _out_min_minus_one(rng: random.Random, ctx: Ctx) -> Draft:
    return _min_out(rng, ctx, -1)


@kind("outputs", 30, "an output of zero lovelace")
def _out_zero(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.outputs.append(out_legacy(random_address(rng), 0))
    return d


@kind("outputs", 15, "minted assets that make one output's value larger than maxValSize")
def _out_value_too_big(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1, n_out=0)
    n = rng.randint(150, 200)
    salt = rng.randbytes(2)
    names = {salt + j.to_bytes(2, "big") + bytes(28): 1 for j in range(n)}
    d.mint = {POLICY_A: dict(names)}
    d.natives.append(POLICY_A_SCRIPT)
    d.signers.add("u0")
    d.outputs.append(out_legacy(random_address(rng), 50_000_000, {POLICY_A: names}))
    return d


@kind("outputs", 40, "an output to a mainnet address (WrongNetwork)")
def _out_wrong_network(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    u = f"u{rng.randrange(16)}"
    d.outputs.append(out_legacy(enterprise(u, 1), rng.randrange(2_000_000, 9_000_000)))
    return d


@kind("outputs", 30, "an output whose address bytes are not an address")
def _out_malformed_address(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    choice = rng.randrange(4)
    if choice == 0:
        addr = bytes([0x60]) + rng.randbytes(rng.choice([10, 27, 29]))
    elif choice == 1:
        addr = bytes([0x90 | rng.randrange(2)]) + rng.randbytes(28)  # header type 9
    elif choice == 2:
        addr = b""
    else:
        addr = bytes([0x00]) + rng.randbytes(28)  # a base address missing its stake part
    d.outputs.append(out_legacy(addr, 3_000_000))
    return d


@kind("outputs", 40, "an output with a datum hash (legacy array form)")
def _out_datum_hash(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.outputs.append(out_legacy(random_address(rng), 3_000_000, datum_hash=rng.randbytes(32)))
    return d


@kind("outputs", 40, "an output with an inline datum")
def _out_inline_datum(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    data = (
        uint(rng.randrange(2**32))
        if rng.random() < 0.5
        else bstr(rng.randbytes(rng.randrange(0, 64)))
    )
    d.outputs.append(out_map(random_address(rng), 3_000_000, datum=array([uint(1), tag24(data)])))
    return d


@kind("outputs", 40, "an output carrying a native reference script")
def _out_ref_script(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    script = parse(ns_sig(f"u{rng.randrange(16)}"))
    sref = tag24(array([uint(0), script]))
    d.outputs.append(out_map(random_address(rng), 5_000_000, script_ref=sref))
    return d


@kind("outputs", 20, "an output whose datum option has an unknown tag")
def _out_bad_datum_option(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.outputs.append(
        out_map(
            random_address(rng),
            3_000_000,
            datum=array([uint(rng.choice([2, 3, 7])), bstr(b"\x00")]),
        )
    )
    return d


@kind("outputs", 20, "an output with a negative coin")
def _out_negative_coin(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.outputs.append(array([bstr(random_address(rng)), nint(-rng.randint(1, 10**6))]))
    return d


@kind("outputs", 20, "an output coin of 2^64 (past Word64)")
def _out_coin_overflow(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    big = Item(2, b"\x49", 9, payload=b"\x01" + bytes(8))
    d.outputs.append(array([bstr(random_address(rng)), tag(2, big)]))
    return d


@kind("outputs", 30, "an output holding an asset quantity of zero")
def _out_asset_zero(rng: random.Random, ctx: Ctx) -> Draft:
    d = _out_assets(rng, ctx)  # type: ignore[assignment]
    d.outputs.append(out_legacy(random_address(rng), 2_000_000, {POLICY_A: {b"tokA": 0}}))  # type: ignore[union-attr]
    return d  # type: ignore[return-value]


@kind("outputs", 20, "an output holding a policy with no assets")
def _out_empty_policy(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.outputs.append(
        array(
            [
                bstr(random_address(rng)),
                array([uint(2_000_000), cmap([(bstr(POLICY_A), cmap([]))])]),
            ]
        )
    )
    return d


@kind("outputs", 60, "one lovelace too many or too few in the change (ValueNotConservedUTxO)")
def _value_not_conserved(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.change_delta = rng.choice([1, -1, rng.randint(2, 10**6), -rng.randint(2, 10**6)])
    return d


@kind("outputs", 60, "tokens minted under a native policy, signed")
def _mint_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_out=0)
    name = rng.randbytes(rng.randrange(0, 33))
    qty = rng.randint(1, 10**9)
    d.mint = {POLICY_A: {name: qty}}
    d.natives.append(POLICY_A_SCRIPT)
    d.signers.add("u0")
    d.outputs.append(out_legacy(random_address(rng), 2_000_000, {POLICY_A: {name: qty}}))
    return d


@kind("outputs", 40, "tokens minted without the policy script")
def _mint_no_script(rng: random.Random, ctx: Ctx) -> Draft:
    d = _mint_ok(rng, ctx)  # type: ignore[assignment]
    d.natives.clear()  # type: ignore[union-attr]
    return d  # type: ignore[return-value]


@kind("outputs", 20, "a mint quantity of zero")
def _mint_zero(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[9] = cmap([(bstr(POLICY_A), cmap([(bstr(b"z"), uint(0))]))])
    d.natives.append(POLICY_A_SCRIPT)
    d.signers.add("u0")
    return d


@kind("outputs", 30, "a burn of more tokens than the inputs hold")
def _burn_too_much(rng: random.Random, ctx: Ctx) -> Draft:
    ix = rng.choice(ASSET_UTXOS)
    d = Draft(inputs=[ix, rng.choice(KEY_UTXOS)])
    d.signers = {PLANTED[i].owner for i in d.inputs} | {"u0"}  # type: ignore[assignment,operator]
    have = PLANTED[ix].assets[POLICY_A][b"tokA"]
    d.mint = {POLICY_A: {b"tokA": -(have + rng.randint(1, 100))}}
    d.natives.append(POLICY_A_SCRIPT)
    return d


@kind("outputs", 30, "a burn of tokens the inputs hold, signed")
def _burn_ok(rng: random.Random, ctx: Ctx) -> Draft:
    ix = rng.choice(ASSET_UTXOS)
    d = Draft(inputs=[ix, rng.choice(KEY_UTXOS)])
    d.signers = {PLANTED[i].owner for i in d.inputs} | {"u0"}  # type: ignore[assignment,operator]
    have = PLANTED[ix].assets[POLICY_A][b"tokA"]
    d.mint = {POLICY_A: {b"tokA": -rng.randint(1, have)}}
    d.natives.append(POLICY_A_SCRIPT)
    return d


# --- fees -------------------------------------------------------------------


@kind("fees", 130, "the fee exactly getConwayMinFeeTx")
def _fee_exact(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.exact_fee = True
    return d


@kind("fees", 80, "the fee one lovelace under the minimum (FeeTooSmallUTxO)")
def _fee_minus_one(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.exact_fee, d.fee_delta = True, -1
    return d


@kind("fees", 40, "a fee of 5-50 ada, balanced")
def _fee_large(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fee = rng.randint(5_000_000, 50_000_000)
    return d


@kind("fees", 30, "a fee of zero, balanced")
def _fee_zero(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fee = 0
    return d


@kind("fees", 30, "the fee in a non-minimal 8-byte head, re-signed")
def _fee_nonminimal(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fee = rng.randint(300_000, 900_000)
    fee = d.fee
    d.edit_body.append(lambda body: _set_body_entry(body, 2, uint(fee, width=8)))
    return d


@kind("fees", 20, "no fee field")
def _fee_missing(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.edit_body.append(lambda body: _drop_body_entry(body, 2))
    return d


@kind("fees", 20, "a negative fee")
def _fee_negative(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.edit_body.append(lambda body: _set_body_entry(body, 2, nint(-rng.randint(1, 10**6))))
    return d


# --- validity interval ----------------------------------------------------


@kind("validity", 60, "a TTL after the mempool slot")
def _ttl_future(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[3] = uint(ctx.slot + rng.randint(1, 100_000))
    return d


@kind("validity", 40, "a TTL equal to the mempool slot (the interval excludes it)")
def _ttl_at_slot(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[3] = uint(ctx.slot)
    return d


@kind("validity", 40, "a TTL before the mempool slot")
def _ttl_past(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[3] = uint(rng.randint(0, ctx.slot - 1))
    return d


@kind("validity", 40, "a validity start at or before the mempool slot")
def _start_past(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[8] = uint(rng.randint(0, ctx.slot))
    return d


@kind("validity", 40, "a validity start after the mempool slot")
def _start_future(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[8] = uint(ctx.slot + rng.randint(1, 10_000))
    return d


@kind("validity", 40, "a validity interval around the mempool slot")
def _interval_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[8] = uint(ctx.slot - rng.randint(0, 1000))
    d.fields[3] = uint(ctx.slot + rng.randint(1, 1000))
    return d


@kind("validity", 30, "a validity start after the TTL")
def _start_after_ttl(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    ttl = ctx.slot + rng.randint(1, 100)
    d.fields[3] = uint(ttl)
    d.fields[8] = uint(ttl + rng.randint(0, 100))
    return d


@kind("validity", 20, "a TTL of 2^64 - 1")
def _ttl_max(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[3] = uint(2**64 - 1)
    return d


@kind("validity", 20, "a TTL of 2^64 (past Word64)")
def _ttl_overflow(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[3] = tag(2, bstr(b"\x01" + bytes(8)))
    return d


# --- certificates ---------------------------------------------------------


def _fresh(rng: random.Random, prefix: str = "k") -> str:
    return f"{prefix}{rng.randrange(10**9)}"


def _certs(d: Draft, certs: Sequence[Item]) -> None:
    d.fields[4] = set_of(list(certs))


def _cert_tx(
    rng: random.Random,
    ctx: Ctx,
    certs: Sequence[Item],
    signers: Sequence[str],
    consumed: int = 0,
    produced: int = 0,
) -> Draft:
    d = base(rng, ctx, n_out=rng.randint(0, 2))
    _certs(d, certs)
    d.signers |= set(signers)
    d.consumed += consumed
    d.produced += produced
    return d


def drep_key(name: str) -> Item:
    return array([uint(0), bstr(kh(name))])


DREP_ABSTAIN = array([uint(2)])
DREP_NO_CONFIDENCE = array([uint(3)])


@kind("certificates", 40, "a legacy stake registration (tag 0) of a fresh key")
def _reg_legacy(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    return _cert_tx(rng, ctx, [array([uint(0), kcred(k)])], [], produced=ctx.key_deposit)


@kind("certificates", 40, "a registration (tag 7) with the key deposit")
def _reg_deposit_ok(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    return _cert_tx(
        rng,
        ctx,
        [array([uint(7), kcred(k), uint(ctx.key_deposit)])],
        [k],
        produced=ctx.key_deposit,
    )


@kind(
    "certificates",
    40,
    "a registration with a wrong deposit (IncorrectDepositDELEG / DepositIncorrectDELEG)",
)
def _reg_deposit_wrong(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    dep = ctx.key_deposit + rng.choice([1, -1, 100_000, -ctx.key_deposit, 10**6])
    return _cert_tx(
        rng, ctx, [array([uint(7), kcred(k), uint(dep)])], [k], produced=ctx.key_deposit
    )


@kind("certificates", 30, "a registration of the registered s1")
def _reg_already(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(
        rng,
        ctx,
        [array([uint(7), kcred("s1"), uint(ctx.key_deposit)])],
        ["s1"],
        produced=ctx.key_deposit,
    )


@kind("certificates", 40, "an unregistration of s2 with its deposit as the refund")
def _unreg_ok(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(
        rng,
        ctx,
        [array([uint(8), kcred("s2"), uint(ctx.key_deposit)])],
        ["s2"],
        consumed=ctx.key_deposit,
    )


@kind(
    "certificates",
    40,
    "an unregistration of s2 with a wrong refund (PV 11 reports RefundIncorrectDELEG)",
)
def _unreg_wrong_refund(rng: random.Random, ctx: Ctx) -> Draft:
    refund = ctx.key_deposit + rng.choice([1, -1, 50_000, -ctx.key_deposit])
    return _cert_tx(
        rng, ctx, [array([uint(8), kcred("s2"), uint(refund)])], ["s2"], consumed=ctx.key_deposit
    )


@kind("certificates", 30, "a legacy unregistration (tag 1) of s2")
def _unreg_legacy(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(rng, ctx, [array([uint(1), kcred("s2")])], ["s2"], consumed=ctx.key_deposit)


@kind("certificates", 30, "an unregistration of a key that is not registered")
def _unreg_unregistered(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    return _cert_tx(
        rng,
        ctx,
        [array([uint(8), kcred(k), uint(ctx.key_deposit)])],
        [k],
        consumed=ctx.key_deposit,
    )


@kind("certificates", 40, "s1 delegates its stake to p1")
def _deleg_pool_ok(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(rng, ctx, [array([uint(2), kcred("s1"), bstr(kh("p1"))])], ["s1"])


@kind("certificates", 30, "s1 delegates to an unregistered pool")
def _deleg_pool_unknown(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(rng, ctx, [array([uint(2), kcred("s1"), bstr(rng.randbytes(28))])], ["s1"])


@kind("certificates", 40, "s1 or s2 delegates its vote to d1, abstain or no confidence")
def _deleg_vote_ok(rng: random.Random, ctx: Ctx) -> Draft:
    who = rng.choice(["s1", "s2"])
    drep = rng.choice([drep_key("d1"), DREP_ABSTAIN, DREP_NO_CONFIDENCE])
    return _cert_tx(rng, ctx, [array([uint(9), kcred(who), drep])], [who])


@kind("certificates", 30, "s1 delegates its vote to an unregistered DRep")
def _deleg_vote_unknown(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(
        rng,
        ctx,
        [array([uint(9), kcred("s1"), array([uint(rng.randrange(2)), bstr(rng.randbytes(28))])])],
        ["s1"],
    )


@kind(
    "certificates", 40, "a fresh key registers and delegates in one certificate (tags 11, 12, 13)"
)
def _regdeleg_ok(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    t = rng.choice([11, 12, 13])
    drep = rng.choice([drep_key("d1"), DREP_ABSTAIN, DREP_NO_CONFIDENCE])
    parts = {11: [bstr(kh("p1"))], 12: [drep], 13: [bstr(kh("p1")), drep]}[t]
    cert = array([uint(t), kcred(k), *parts, uint(ctx.key_deposit)])
    return _cert_tx(rng, ctx, [cert], [k], produced=ctx.key_deposit)


@kind("certificates", 30, "s1 delegates stake and vote (tag 10), sometimes to unknown targets")
def _stake_vote_deleg(rng: random.Random, ctx: Ctx) -> Draft:
    pool = bstr(kh("p1")) if rng.random() < 0.6 else bstr(rng.randbytes(28))
    drep = drep_key("d1") if rng.random() < 0.6 else drep_key(_fresh(rng, "x"))
    return _cert_tx(rng, ctx, [array([uint(10), kcred("s1"), pool, drep])], ["s1"])


def _pool_reg(
    rng: random.Random,
    ctx: Ctx,
    op: str,
    *,
    vrf: bytes | None = None,
    net: int = 0,
    meta_hash_len: int = 32,
    url_len: int | None = None,
    owners: Sequence[str] | None = None,
) -> Item:
    if owners is None:
        owners = [op] + [_fresh(rng, "o") for _ in range(rng.randrange(0, 2))]
    owners = list(owners)
    margin = tag(30, array([uint(rng.randrange(0, 11)), uint(10)]))
    meta: Item = simple(0xF6)
    if rng.random() < 0.6 or url_len is not None:
        url = "https://vibe.example/" + "p" * ((url_len or 30) - 21)
        meta = array([text(url), bstr(rng.randbytes(meta_hash_len))])
    relays = (
        [array([uint(1), uint(3001), text("relay.vibe.example")])] if rng.random() < 0.5 else []
    )
    return array(
        [
            uint(3),
            bstr(kh(op)),
            bstr(vrf if vrf is not None else rng.randbytes(32)),
            uint(rng.randrange(0, 10**9)),
            uint(rng.randrange(0, 10**9)),
            margin,
            bstr(bytes([0xE0 | net]) + kh(op)),
            set_of([bstr(kh(o)) for o in owners]),
            array(relays),
            meta,
        ]
    ), owners  # type: ignore[return-value]


@kind("certificates", 40, "a fresh pool registered")
def _pool_reg_new(rng: random.Random, ctx: Ctx) -> Draft:
    op = _fresh(rng, "pool")
    cert, owners = _pool_reg(rng, ctx, op)  # type: ignore[misc]
    return _cert_tx(rng, ctx, [cert], owners, produced=ctx.pool_deposit)


@kind("certificates", 40, "a fresh pool reusing p1's VRF key (PV 11: VRFKeyHashAlreadyRegistered)")
def _pool_reg_dup_vrf(rng: random.Random, ctx: Ctx) -> Draft:
    op = _fresh(rng, "pool")
    cert, owners = _pool_reg(rng, ctx, op, vrf=ctx.p1_vrf)  # type: ignore[misc]
    return _cert_tx(rng, ctx, [cert], owners, produced=ctx.pool_deposit)


@kind("certificates", 30, "a fresh pool with a mainnet reward account")
def _pool_reg_wrong_network(rng: random.Random, ctx: Ctx) -> Draft:
    op = _fresh(rng, "pool")
    cert, owners = _pool_reg(rng, ctx, op, net=1)  # type: ignore[misc]
    return _cert_tx(rng, ctx, [cert], owners, produced=ctx.pool_deposit)


@kind("certificates", 20, "a pool metadata URL of 65 to 70 characters")
def _pool_reg_long_url(rng: random.Random, ctx: Ctx) -> Draft:
    op = _fresh(rng, "pool")
    cert, owners = _pool_reg(rng, ctx, op, url_len=rng.randint(65, 70))  # type: ignore[misc]
    return _cert_tx(rng, ctx, [cert], owners, produced=ctx.pool_deposit)


@kind("certificates", 30, "p1 retires within e_max epochs")
def _pool_retire_ok(rng: random.Random, ctx: Ctx) -> Draft:
    ep = rng.randint(ctx.epoch + 1, ctx.epoch + ctx.e_max)
    return _cert_tx(rng, ctx, [array([uint(4), bstr(kh("p1")), uint(ep)])], ["p1"])


@kind(
    "certificates",
    30,
    "p1 retires in the current epoch or past e_max (StakePoolRetirementWrongEpochPOOL)",
)
def _pool_retire_bad_epoch(rng: random.Random, ctx: Ctx) -> Draft:
    ep = rng.choice([0, ctx.epoch, ctx.epoch + ctx.e_max + rng.randint(1, 50)])
    return _cert_tx(rng, ctx, [array([uint(4), bstr(kh("p1")), uint(ep)])], ["p1"])


@kind("certificates", 20, "an unregistered pool retires")
def _pool_retire_unknown(rng: random.Random, ctx: Ctx) -> Draft:
    op = _fresh(rng, "pool")
    return _cert_tx(rng, ctx, [array([uint(4), bstr(kh(op)), uint(ctx.epoch + 1)])], [op])


def _maybe_anchor(rng: random.Random) -> Item:
    return anchor(rng) if rng.random() < 0.5 else simple(0xF6)


@kind("certificates", 40, "a fresh DRep registers with the deposit")
def _drep_reg_ok(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng, "dr")
    return _cert_tx(
        rng,
        ctx,
        [array([uint(16), kcred(k), uint(ctx.drep_deposit), _maybe_anchor(rng)])],
        [k],
        produced=ctx.drep_deposit,
    )


@kind("certificates", 30, "a fresh DRep registers with a wrong deposit")
def _drep_reg_wrong_deposit(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng, "dr")
    dep = ctx.drep_deposit + rng.choice([1, -1, 500_000])
    return _cert_tx(
        rng,
        ctx,
        [array([uint(16), kcred(k), uint(dep), simple(0xF6)])],
        [k],
        produced=ctx.drep_deposit,
    )


@kind("certificates", 20, "d1 registers again")
def _drep_reg_already(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(
        rng,
        ctx,
        [array([uint(16), kcred("d1"), uint(ctx.drep_deposit), simple(0xF6)])],
        ["d1"],
        produced=ctx.drep_deposit,
    )


@kind("certificates", 30, "d1 unregisters with its deposit")
def _drep_unreg_ok(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(
        rng,
        ctx,
        [array([uint(17), kcred("d1"), uint(ctx.drep_deposit)])],
        ["d1"],
        consumed=ctx.drep_deposit,
    )


@kind("certificates", 20, "d1 unregisters with a wrong refund")
def _drep_unreg_wrong(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(
        rng,
        ctx,
        [array([uint(17), kcred("d1"), uint(ctx.drep_deposit + rng.choice([1, -1]))])],
        ["d1"],
        consumed=ctx.drep_deposit,
    )


@kind("certificates", 20, "d1 or an unregistered DRep updates its anchor")
def _drep_update(rng: random.Random, ctx: Ctx) -> Draft:
    who = "d1" if rng.random() < 0.5 else _fresh(rng, "dr")
    return _cert_tx(rng, ctx, [array([uint(18), kcred(who), _maybe_anchor(rng)])], [who])


@kind("certificates", 30, "c1 or c2 authorizes a fresh hot key")
def _cc_auth_ok(rng: random.Random, ctx: Ctx) -> Draft:
    cold = rng.choice(["c1", "c2"])
    hot = _fresh(rng, "hot")
    return _cert_tx(rng, ctx, [array([uint(14), kcred(cold), kcred(hot)])], [cold])


@kind("certificates", 20, "an unknown or resigned cold key authorizes a hot key")
def _cc_auth_unknown(rng: random.Random, ctx: Ctx) -> Draft:
    cold = rng.choice(["c4", _fresh(rng, "cold")])
    return _cert_tx(rng, ctx, [array([uint(14), kcred(cold), kcred(_fresh(rng, "hot"))])], [cold])


@kind("certificates", 20, "c2 resigns, or an unknown cold key does")
def _cc_resign(rng: random.Random, ctx: Ctx) -> Draft:
    cold = rng.choice(["c2", _fresh(rng, "cold")])
    return _cert_tx(rng, ctx, [array([uint(15), kcred(cold), _maybe_anchor(rng)])], [cold])


@kind("certificates", 20, "a genesis-delegation or MIR certificate (tags 5, 6: gone in Conway)")
def _cert_removed_tag(rng: random.Random, ctx: Ctx) -> Draft:
    if rng.random() < 0.5:
        cert = array(
            [uint(5), bstr(rng.randbytes(28)), bstr(rng.randbytes(28)), bstr(rng.randbytes(32))]
        )
    else:
        cert = array([uint(6), array([uint(0), cmap([(kcred("s1"), uint(1))])])])
    return _cert_tx(rng, ctx, [cert], [])


@kind("certificates", 20, "a certificate tag past 18")
def _cert_unknown_tag(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(rng, ctx, [array([uint(rng.randint(19, 40)), kcred("s1")])], ["s1"])


@kind("certificates", 20, "an empty certificate set")
def _cert_empty(rng: random.Random, ctx: Ctx) -> Draft:
    return _cert_tx(rng, ctx, [], [])


@kind("certificates", 120, "two to five certificates of the kinds above, in one transaction")
def _certs_many(rng: random.Random, ctx: Ctx) -> Draft:
    makers = [
        _reg_deposit_ok,
        _reg_legacy,
        _deleg_pool_ok,
        _deleg_vote_ok,
        _drep_reg_ok,
        _regdeleg_ok,
        _pool_reg_new,
        _cc_auth_ok,
        _unreg_ok,
        _reg_deposit_wrong,
        _deleg_pool_unknown,
    ]
    d = base(rng, ctx)
    certs: list[Item] = []
    for fn in rng.sample(makers, rng.randint(2, 5)):
        sub = fn(rng, ctx)
        certs += _get_set_items(sub.fields[4])
        d.signers |= sub.signers - {PLANTED[i].owner for i in sub.inputs if isinstance(i, int)}
        d.consumed += sub.consumed
        d.produced += sub.produced
    _certs(d, certs)
    return d


def _get_set_items(s: Item) -> list[Item]:
    return list((s.children[0] if s.major == 6 else s).children)


# --- withdrawals ----------------------------------------------------------


def _wdrl(pairs: Sequence[tuple[bytes, int]]) -> Item:
    return cmap([(bstr(a), uint(c)) for a, c in sorted(pairs)])


@kind(
    "withdrawals",
    40,
    "s1 or s2 withdraws its zero balance (not delegated to a DRep: ConwayWdrlNotDelegatedToDRep)",
)
def _wd_zero(rng: random.Random, ctx: Ctx) -> Draft:
    who = rng.choice(["s1", "s2"])
    d = base(rng, ctx)
    d.fields[5] = _wdrl([(reward_account(who), 0)])
    d.signers.add(who)
    return d


@kind("withdrawals", 40, "s1 delegates its vote and withdraws zero in the same transaction")
def _wd_deleg_same_tx(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    drep = rng.choice([drep_key("d1"), DREP_ABSTAIN, DREP_NO_CONFIDENCE])
    _certs(d, [array([uint(9), kcred("s1"), drep])])
    d.fields[5] = _wdrl([(reward_account("s1"), 0)])
    d.signers.add("s1")
    return d


@kind("withdrawals", 40, "s1 withdraws more than its balance")
def _wd_wrong_amount(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    amt = rng.randint(1, 10**7)
    d.fields[5] = _wdrl([(reward_account("s1"), amt)])
    d.signers.add("s1")
    d.consumed += amt
    return d


@kind("withdrawals", 30, "a withdrawal from an unregistered account")
def _wd_unregistered(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    d = base(rng, ctx)
    d.fields[5] = _wdrl([(reward_account(k), 0)])
    d.signers.add(k)
    return d


@kind("withdrawals", 30, "a withdrawal from s1's mainnet reward account")
def _wd_wrong_network(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[5] = _wdrl([(reward_account("s1", 1), 0)])
    d.signers.add("s1")
    return d


@kind("withdrawals", 60, "w1 or w3 (vote-delegated) withdraws its whole balance")
def _wd_full(rng: random.Random, ctx: Ctx) -> Draft:
    who, amt = rng.choice([("w1", 5_000_000), ("w3", 2_000_000)])
    d = base(rng, ctx)
    d.fields[5] = _wdrl([(reward_account(who), amt)])
    d.signers.add(who)
    d.consumed += amt
    return d


@kind("withdrawals", 40, "w1 withdraws part of its balance (ConwayIncompleteWithdrawals)")
def _wd_partial(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    amt = rng.randint(0, 4_999_999)
    d.fields[5] = _wdrl([(reward_account("w1"), amt)])
    d.signers.add("w1")
    d.consumed += amt
    return d


@kind("withdrawals", 40, "w2 (no confidence, zero balance) withdraws zero")
def _wd_zero_delegated(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[5] = _wdrl([(reward_account("w2"), 0)])
    d.signers.add("w2")
    return d


@kind("withdrawals", 40, "w1, w2 and w3 withdraw together, sometimes without w1's signature")
def _wd_three(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[5] = _wdrl(
        [
            (reward_account("w1"), 5_000_000),
            (reward_account("w2"), 0),
            (reward_account("w3"), 2_000_000),
        ]
    )
    d.signers |= {"w2", "w3"} | ({"w1"} if rng.random() < 0.7 else set())
    d.consumed += 7_000_000
    return d


@kind("withdrawals", 20, "w1 withdraws its balance and unregisters with its deposit")
def _wd_then_unreg(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[5] = _wdrl([(reward_account("w1"), 5_000_000)])
    _certs(d, [array([uint(8), kcred("w1"), uint(ctx.key_deposit)])])
    d.signers.add("w1")
    d.consumed += 5_000_000 + ctx.key_deposit
    return d


@kind("withdrawals", 20, "an empty withdrawal map")
def _wd_empty(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[5] = cmap([])
    return d


@kind("withdrawals", 20, "s1 withdraws without signing")
def _wd_unsigned(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    _certs(d, [array([uint(9), kcred("s1"), DREP_ABSTAIN])])
    d.fields[5] = _wdrl([(reward_account("s1"), 0)])
    return d


# --- votes and proposals ----------------------------------------------------


def _voter(kind_: str, name: str) -> Item:
    t = {"cc": 0, "drep": 2, "spo": 4}[kind_]
    return array([uint(t), bstr(kh(name))])


def _votes(entries: Sequence[tuple[Item, Item, int, Item | None]]) -> Item:
    by: dict[bytes, tuple[Item, list[tuple[Item, Item]]]] = {}
    for voter, g, vote, anc in entries:
        key = encode(voter)
        by.setdefault(key, (voter, []))[1].append(
            (g, array([uint(vote), anc if anc is not None else simple(0xF6)]))
        )
    return cmap(
        [(v, cmap(sorted(gs, key=lambda x: encode(x[0])))) for _, (v, gs) in sorted(by.items())]
    )


def _vote_tx(
    rng: random.Random,
    ctx: Ctx,
    entries: Sequence[tuple[Item, Item, int, Item | None]],
    signers: Sequence[str],
) -> Draft:
    d = base(rng, ctx)
    d.fields[19] = _votes(entries)
    d.signers |= set(signers)
    return d


def _some_action(rng: random.Random) -> Item:
    return gaid(rng.choice([0, 2, 3, 4, 5, 6, 7]))


@kind("governance", 100, "d1 votes on a seeded action")
def _vote_drep(rng: random.Random, ctx: Ctx) -> Draft:
    return _vote_tx(
        rng, ctx, [(_voter("drep", "d1"), _some_action(rng), rng.randrange(3), None)], ["d1"]
    )


@kind("governance", 50, "the elected hot key h1 or h2 votes on a seeded action")
def _vote_cc(rng: random.Random, ctx: Ctx) -> Draft:
    h = rng.choice(["h1", "h2"])
    return _vote_tx(rng, ctx, [(_voter("cc", h), _some_action(rng), rng.randrange(3), None)], [h])


@kind(
    "governance",
    40,
    "h3, authorized by the non-member c3, votes (MEMPOOL before PV 11, GOV from it)",
)
def _vote_cc_unelected(rng: random.Random, ctx: Ctx) -> Draft:
    return _vote_tx(
        rng, ctx, [(_voter("cc", "h3"), _some_action(rng), rng.randrange(3), None)], ["h3"]
    )


@kind("governance", 40, "p1 votes as an SPO on a seeded action")
def _vote_spo(rng: random.Random, ctx: Ctx) -> Draft:
    return _vote_tx(
        rng, ctx, [(_voter("spo", "p1"), _some_action(rng), rng.randrange(3), None)], ["p1"]
    )


@kind("governance", 30, "an unregistered DRep, hot key or pool votes")
def _vote_unknown_voter(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng, "v")
    return _vote_tx(
        rng,
        ctx,
        [
            (
                _voter(rng.choice(["cc", "drep", "spo"]), k),
                _some_action(rng),
                rng.randrange(3),
                None,
            )
        ],
        [k],
    )


@kind("governance", 30, "d1 votes on an action that does not exist")
def _vote_missing_action(rng: random.Random, ctx: Ctx) -> Draft:
    g = gaid(rng.randint(8, 99)) if rng.random() < 0.5 else gaid(0, rng.randbytes(32))
    return _vote_tx(rng, ctx, [(_voter("drep", "d1"), g, rng.randrange(3), None)], ["d1"])


@kind("governance", 20, "d1 votes on the expired G1")
def _vote_expired(rng: random.Random, ctx: Ctx) -> Draft:
    return _vote_tx(rng, ctx, [(_voter("drep", "d1"), gaid(1), rng.randrange(3), None)], ["d1"])


@kind("governance", 20, "votes with anchors, several voters at once")
def _vote_many(rng: random.Random, ctx: Ctx) -> Draft:
    entries = [
        (_voter("drep", "d1"), _some_action(rng), rng.randrange(3), anchor(rng)),
        (_voter("cc", "h1"), gaid(0), rng.randrange(3), _maybe_anchor(rng)),
        (_voter("spo", "p1"), gaid(0), rng.randrange(3), None),
    ]
    return _vote_tx(rng, ctx, entries, ["d1", "h1", "p1"])


@kind("governance", 20, "a vote value of 3 (votes are 0, 1, 2)")
def _vote_bad_value(rng: random.Random, ctx: Ctx) -> Draft:
    return _vote_tx(rng, ctx, [(_voter("drep", "d1"), gaid(0), rng.randint(3, 9), None)], ["d1"])


@kind("governance", 20, "an empty voting-procedures map")
def _vote_empty(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[19] = cmap([])
    return d


def _proposal(
    rng: random.Random,
    ctx: Ctx,
    action: Item,
    *,
    deposit: int | None = None,
    ret: bytes | None = None,
) -> Item:
    return array(
        [
            uint(ctx.gov_deposit if deposit is None else deposit),
            bstr(ret if ret is not None else reward_account("s1")),
            action,
            anchor(rng),
        ]
    )


def _prop_tx(
    rng: random.Random, ctx: Ctx, props: Sequence[Item], natives: Sequence[bytes] = ()
) -> Draft:
    d = base(rng, ctx)
    d.fields[20] = set_of(list(props))
    d.produced += ctx.gov_deposit * len(props)
    d.natives += list(natives)
    return d


def _guard() -> tuple[bytes, bytes]:
    from vibe.tools.oracle import gov_vectors

    return bytes(gov_vectors.GUARD), gov_vectors.GUARD_SCRIPT


def _prev(ix: int | None) -> Item:
    return simple(0xF6) if ix is None else gaid(ix)


@kind("governance", 40, "an info action with the deposit, returned to s1")
def _prop_info(rng: random.Random, ctx: Ctx) -> Draft:
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, array([uint(6)]))])


@kind("governance", 30, "an info action with a wrong deposit")
def _prop_deposit_wrong(rng: random.Random, ctx: Ctx) -> Draft:
    dep = ctx.gov_deposit + rng.choice([1, -1, 10**6])
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, array([uint(6)]), deposit=dep)])


@kind("governance", 30, "a proposal returning to an unregistered or mainnet account")
def _prop_bad_return(rng: random.Random, ctx: Ctx) -> Draft:
    ret = reward_account(_fresh(rng)) if rng.random() < 0.5 else reward_account("s1", 1)
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, array([uint(6)]), ret=ret)])


@kind("governance", 30, "a treasury withdrawal with the guardrails policy and script")
def _prop_treasury_withdrawal(rng: random.Random, ctx: Ctx) -> Draft:
    gh, gs = _guard()
    amt = rng.randint(1, 10**8)
    who = rng.choice(["s1", "s2"])
    policy: Item = bstr(gh)
    natives = [gs]
    r = rng.random()
    if r < 0.2:
        policy, natives = simple(0xF6), []
    elif r < 0.35:
        policy = bstr(rng.randbytes(28))
    action = array([uint(2), cmap([(bstr(reward_account(who)), uint(amt))]), policy])
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, action)], natives)


@kind("governance", 30, "a parameter change with the guardrails policy")
def _prop_param_change(rng: random.Random, ctx: Ctx) -> Draft:
    gh, gs = _guard()
    field_ = rng.choice(
        [
            (0, uint(rng.randint(30, 60))),
            (5, uint(rng.randint(1, 10**6))),
            (17, uint(rng.randint(1000, 5000))),
            (3, uint(rng.choice([0, 16384, 32768]))),
        ]
    )
    ppu = cmap([] if rng.random() < 0.1 else [(uint(field_[0]), field_[1])])
    prev = _prev(rng.choice([None, 5, 7]))
    action = array([uint(0), prev, ppu, bstr(gh)])
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, action)], [gs])


@kind("governance", 30, "a hard-fork initiation to 10.1, 11.0, 11.1 or 12.0, rooted or after G6")
def _prop_hard_fork(rng: random.Random, ctx: Ctx) -> Draft:
    target = rng.choice([(10, 1), (11, 0), (11, 1), (12, 0), (10, 2)])
    prev = _prev(rng.choice([None, 6]))
    action = array([uint(1), prev, array([uint(target[0]), uint(target[1])])])
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, action)])


@kind("governance", 20, "a no-confidence motion, rooted or after G2/G3")
def _prop_no_confidence(rng: random.Random, ctx: Ctx) -> Draft:
    return _prop_tx(
        rng, ctx, [_proposal(rng, ctx, array([uint(3), _prev(rng.choice([None, 2, 3]))]))]
    )


@kind("governance", 20, "a committee update adding a fresh member")
def _prop_update_committee(rng: random.Random, ctx: Ctx) -> Draft:
    added = cmap([(kcred(_fresh(rng, "cm")), uint(ctx.epoch + rng.randint(-1, 300)))])
    q = tag(30, array([uint(rng.randint(0, 3)), uint(rng.choice([2, 3]))]))
    action = array([uint(4), _prev(rng.choice([None, 2])), set_of([]), added, q])
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, action)])


@kind("governance", 20, "a new constitution")
def _prop_constitution(rng: random.Random, ctx: Ctx) -> Draft:
    gh, _ = _guard()
    action = array(
        [
            uint(5),
            _prev(rng.choice([None, 3])),
            array([anchor(rng), bstr(gh) if rng.random() < 0.5 else simple(0xF6)]),
        ]
    )
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, action)])


@kind("governance", 20, "two proposals and a vote in one transaction")
def _prop_and_vote(rng: random.Random, ctx: Ctx) -> Draft:
    d = _prop_tx(
        rng, ctx, [_proposal(rng, ctx, array([uint(6)])), _proposal(rng, ctx, array([uint(6)]))]
    )
    d.fields[19] = _votes([(_voter("drep", "d1"), gaid(0), rng.randrange(3), None)])
    d.signers.add("d1")
    return d


# --- treasury value and donation --------------------------------------------


@kind("treasury", 60, "the current treasury value stated correctly")
def _tv_correct(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[21] = uint(ctx.treasury)
    return d


@kind("treasury", 60, "a wrong treasury value (ConwayTreasuryValueMismatch)")
def _tv_wrong(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[21] = uint(
        max(0, ctx.treasury + rng.choice([1, -1, rng.randint(2, 10**9), -rng.randint(2, 10**6)]))
    )
    return d


@kind("treasury", 60, "a treasury donation, balanced")
def _donation_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    amt = rng.randint(1, 10**7)
    d.fields[22] = uint(amt)
    d.produced += amt
    return d


@kind("treasury", 30, "a donation of zero (a positive_coin)")
def _donation_zero(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[22] = uint(0)
    return d


@kind("treasury", 40, "a donation the balance does not pay for")
def _donation_unbalanced(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[22] = uint(rng.randint(1, 10**7))
    return d


@kind("treasury", 40, "a treasury value and a donation together")
def _tv_and_donation(rng: random.Random, ctx: Ctx) -> Draft:
    d = _donation_ok(rng, ctx)  # type: ignore[assignment]
    d.fields[21] = uint(ctx.treasury if rng.random() < 0.6 else ctx.treasury + 1)  # type: ignore[union-attr]
    return d  # type: ignore[return-value]


# --- reference inputs and reference-script sizes ----------------------------


def _ref_tx(rng: random.Random, ctx: Ctx, refs: Sequence[int | Item], **kw: Any) -> Draft:
    d = base(rng, ctx, **kw)
    items = [pin(r) if isinstance(r, int) else r for r in refs]
    d.fields[18] = set_of(items)
    d.ref_size += sum(PLANTED[r].ref_size for r in refs if isinstance(r, int))
    return d


@kind("ref_inputs", 60, "a planted key output as a reference input")
def _ref_ok(rng: random.Random, ctx: Ctx) -> Draft:
    return _ref_tx(rng, ctx, rng.sample(KEY_UTXOS + [110, 111, 90], rng.randint(1, 3)))


@kind("ref_inputs", 40, "a reference input that does not exist")
def _ref_unknown(rng: random.Random, ctx: Ctx) -> Draft:
    return _ref_tx(rng, ctx, [_txin(rng.randbytes(32), 0)])


@kind(
    "ref_inputs",
    60,
    "a reference input that is also spent (BabbageNonDisjointRefInputs before PV 11)",
)
def _ref_overlap(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[18] = set_of([pin(d.inputs[0])])  # type: ignore[arg-type]
    return d


@kind("ref_inputs", 40, "a 1 KB native reference script")
def _ref_script_small(rng: random.Random, ctx: Ctx) -> Draft:
    return _ref_tx(rng, ctx, [100])


def _ref_combo(rng: random.Random, limit_ok: bool) -> list[int]:
    big = [101, 102, 103, 104]
    while True:
        combo = sorted(rng.sample(big, rng.randint(1, 4)))
        total = sum(PLANTED[i].ref_size for i in combo)
        if (total <= 204_800) == limit_ok:
            return combo


@kind("ref_inputs", 60, "native reference scripts totalling at most 200 KiB, the tiered fee paid")
def _ref_scripts_under_limit(rng: random.Random, ctx: Ctx) -> Draft:
    return _ref_tx(rng, ctx, _ref_combo(rng, True))


@kind("ref_inputs", 40, "reference scripts over 200 KiB (ConwayTxRefScriptsSizeTooBig)")
def _ref_scripts_over_limit(rng: random.Random, ctx: Ctx) -> Draft:
    return _ref_tx(rng, ctx, _ref_combo(rng, False))


@kind("ref_inputs", 40, "reference scripts with the fee exactly the tiered minimum")
def _ref_fee_exact(rng: random.Random, ctx: Ctx) -> Draft:
    d = _ref_tx(rng, ctx, _ref_combo(rng, True))
    d.exact_fee = True
    return d


@kind("ref_inputs", 40, "reference scripts with the fee one lovelace short of the tiered minimum")
def _ref_fee_minus_one(rng: random.Random, ctx: Ctx) -> Draft:
    d = _ref_tx(rng, ctx, _ref_combo(rng, True))
    d.exact_fee, d.fee_delta = True, -1
    return d


@kind("ref_inputs", 30, "a spent input carrying a reference script (counted as well)")
def _ref_spend_scripted(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)
    ix = rng.choice([100, 101, 102, 103, 104])
    d.inputs.append(ix)
    d.signers.add("u15")
    d.ref_size += PLANTED[ix].ref_size
    if rng.random() < 0.5:
        extra = rng.choice([101, 102, 103, 104])
        d.fields[18] = set_of([pin(extra)])
        d.ref_size += PLANTED[extra].ref_size
    return d


@kind("ref_inputs", 20, "an empty reference-input set")
def _ref_empty(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[18] = set_of([])
    return d


@kind("ref_inputs", 20, "a reference input written twice")
def _ref_duplicate(rng: random.Random, ctx: Ctx) -> Draft:
    ix = rng.choice(KEY_UTXOS)
    d = base(rng, ctx)
    d.fields[18] = set_of([pin(ix), pin(ix)])
    return d


# --- collateral and a PlutusV3 spend ----------------------------------------


def _plutus(
    rng: random.Random, ctx: Ctx, *, via_ref: bool = False, collateral: Sequence[int] | None = None
) -> Draft:
    """Spend a planted PlutusV3 output with its inline datum, a redeemer and collateral."""
    script_in = rng.choice([90, 91, 92, 93])
    key_in = rng.choice(KEY_UTXOS)
    d = Draft(inputs=sorted([script_in, key_in]), signers={PLANTED[key_in].owner})  # type: ignore[arg-type]
    d.outputs.append(random_output(rng))
    if via_ref:
        d.fields[18] = set_of([pin(105)])
        d.ref_size += PLANTED[105].ref_size
    else:
        d.plutus_v3.append(PLUTUS_V3)
    idx = sorted([(PLANT_TXID, script_in), (PLANT_TXID, key_in)]).index((PLANT_TXID, script_in))
    mem, steps = rng.randint(10_000, 2_000_000), rng.randint(1_000_000, 900_000_000)
    d.exunits = (mem, steps)
    d.redeemers = cmap(
        [
            (
                array([uint(0), uint(idx)]),
                array([uint(rng.randrange(100)), array([uint(mem), uint(steps)])]),
            )
        ]
    )
    coll = list(collateral) if collateral is not None else [rng.choice(KEY_UTXOS)]
    if coll:
        d.fields[13] = set_of([pin(c) for c in coll])
        d.signers |= {PLANTED[c].owner for c in coll if c in PLANTED and PLANTED[c].owner}  # type: ignore[misc]
    d.integrity = True
    d.uses_v3 = True
    return d


@kind("collateral", 60, "a PlutusV3 spend with the script in the witnesses and key collateral")
def _plutus_spend(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus(rng, ctx)


@kind("collateral", 40, "a PlutusV3 spend with the script from a reference input")
def _plutus_ref_spend(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus(rng, ctx, via_ref=True)


@kind("collateral", 30, "a PlutusV3 spend with is_valid false")
def _plutus_is_valid_false(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    d.is_valid = False
    return d


@kind("collateral", 30, "a PlutusV3 spend without collateral (NoCollateralInputs)")
def _coll_missing(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus(rng, ctx, collateral=[])


@kind("collateral", 30, "collateral worth less than 150% of a large fee (InsufficientCollateral)")
def _coll_insufficient(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    d.fee = rng.randint(70_000_000, 99_000_000)
    return d


@kind(
    "collateral", 30, "collateral holding tokens, no collateral return (CollateralContainsNonADA)"
)
def _coll_non_ada(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus(rng, ctx, collateral=[rng.choice(ASSET_UTXOS)])


@kind("collateral", 30, "token collateral with a return output and the total collateral stated")
def _coll_return(rng: random.Random, ctx: Ctx) -> Draft:
    ix = rng.choice(ASSET_UTXOS)
    d = _plutus(rng, ctx, collateral=[ix])
    d.fee = rng.randint(400_000, 900_000)
    total = math.ceil(d.fee * ctx.collateral_percent / 100) + rng.choice([0, 0, 0, 1000])
    p = PLANTED[ix]
    d.fields[16] = out_legacy(enterprise(p.owner or "u0"), p.coin - total, p.assets)
    d.fields[17] = uint(total)
    return d


@kind(
    "collateral",
    30,
    "a total collateral that the collateral does not add up to (IncorrectTotalCollateralField)",
)
def _coll_total_wrong(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    d.fields[17] = uint(rng.randint(1, 10**7))
    return d


@kind("collateral", 20, "four collateral inputs (maxCollateralInputs is 3)")
def _coll_too_many(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus(rng, ctx, collateral=pick_keys(rng, 4))


@kind("collateral", 20, "collateral from a script address (ScriptsNotPaidUTxO)")
def _coll_script_address(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus(rng, ctx, collateral=[rng.choice([80, 81])])


@kind("collateral", 20, "a collateral input that does not exist")
def _coll_unknown(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx, collateral=[])
    d.fields[13] = set_of([_txin(rng.randbytes(32), 0)])
    return d


@kind("collateral", 30, "collateral in a transaction without scripts")
def _coll_no_scripts(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    c = rng.choice(KEY_UTXOS)
    d.fields[13] = set_of([pin(c)])
    d.signers.add(PLANTED[c].owner)  # type: ignore[arg-type]
    return d


@kind("collateral", 20, "a PlutusV3 spend without its redeemer")
def _plutus_no_redeemer(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    d.redeemers = None
    d.exunits = (0, 0)
    return d


@kind("collateral", 20, "a PlutusV3 spend with an extra redeemer for a key input")
def _plutus_extra_redeemer(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    assert d.redeemers is not None
    d.redeemers.children += [
        array([uint(0), uint(5)]),
        array([uint(0), array([uint(1), uint(1)])]),
    ]
    new = cmap(d.redeemers.pairs())
    d.redeemers.head, d.redeemers.arg = new.head, new.arg
    return d


@kind(
    "collateral",
    30,
    "a PlutusV3 spend with a wrong script integrity hash (PPViewHashesDontMatch / ScriptIntegrityHashMismatch)",
)
def _plutus_bad_integrity(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    d.fields[11] = bstr(rng.randbytes(32))
    return d


@kind("collateral", 20, "a PlutusV3 spend without a script integrity hash")
def _plutus_no_integrity(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    d.integrity = False
    return d


@kind("collateral", 20, "execution units over maxTxExUnits")
def _plutus_exunits_over(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    mem, steps = ctx.max_tx_ex[0] + rng.randint(1, 1000), rng.randint(1, ctx.max_tx_ex[1])
    d.exunits = (mem, steps)
    assert d.redeemers is not None
    k, _ = d.redeemers.pairs()[0]
    d.redeemers = cmap([(k, array([uint(0), array([uint(mem), uint(steps)])]))])
    return d


# --- auxiliary data ---------------------------------------------------------


def _metadatum(rng: random.Random, depth: int = 0) -> Item:
    r = rng.randrange(6 if depth < 2 else 3)
    if r == 0:
        return uint(rng.randrange(2**40))
    if r == 1:
        return bstr(rng.randbytes(rng.randrange(0, 65)))
    if r == 2:
        return text("".join(rng.choice("abcdefgh ") for _ in range(rng.randrange(0, 65))))
    if r == 3:
        return array([_metadatum(rng, depth + 1) for _ in range(rng.randrange(0, 4))])
    if r == 4:
        return nint(-rng.randint(1, 2**40))
    return cmap([(uint(i), _metadatum(rng, depth + 1)) for i in range(rng.randrange(0, 3))])


def _metadata(rng: random.Random) -> Item:
    labels = sorted(rng.sample(range(0, 2000), rng.randint(1, 3)))
    return cmap([(uint(lbl), _metadatum(rng)) for lbl in labels])


@kind("metadata", 150, "Shelley-form metadata with its hash")
def _md_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.aux = _metadata(rng)
    return d


@kind("metadata", 40, "Alonzo-form auxiliary data (tag 259) with metadata and a native script")
def _md_alonzo_form(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    pairs = [(uint(0), _metadata(rng))]
    if rng.random() < 0.6:
        pairs.append((uint(1), array([parse(ns_sig(f"u{rng.randrange(16)}"))])))
    d.aux = tag(259, cmap(pairs))
    return d


@kind("metadata", 30, "Allegra-form auxiliary data [metadata, scripts]")
def _md_allegra_form(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.aux = array([_metadata(rng), array([parse(ns_sig("u7"))] if rng.random() < 0.5 else [])])
    return d


@kind("metadata", 40, "auxiliary data without the body's hash (MissingTxBodyMetadataHash)")
def _md_hash_missing(rng: random.Random, ctx: Ctx) -> Draft:
    d = _md_ok(rng, ctx)
    d.aux_hash = False
    return d


@kind("metadata", 40, "a metadata hash without auxiliary data (MissingTxMetadata)")
def _md_without_aux(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[7] = bstr(rng.randbytes(32))
    return d


@kind("metadata", 40, "a metadata hash that is not the auxiliary data's (ConflictingMetadataHash)")
def _md_hash_wrong(rng: random.Random, ctx: Ctx) -> Draft:
    d = _md_ok(rng, ctx)
    d.fields[7] = bstr(rng.randbytes(32))
    return d


@kind("metadata", 40, "a metadatum text of 65 to 80 bytes (over the 64-byte limit)")
def _md_text_too_long(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.aux = cmap([(uint(674), text("x" * rng.randint(65, 80)))])
    return d


@kind("metadata", 30, "a metadatum byte string of 65 to 80 bytes")
def _md_bytes_too_long(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.aux = cmap([(uint(674), bstr(rng.randbytes(rng.randint(65, 80))))])
    return d


@kind("metadata", 20, "a negative metadata label")
def _md_negative_label(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.aux = cmap([(nint(-rng.randint(1, 100)), uint(1))])
    return d


# --- witness sets -----------------------------------------------------------


@kind("witnesses", 60, "one needed vkey witness left out (MissingVKeyWitnessesUTXOW)")
def _wit_missing(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=rng.randint(2, 4))
    d.signers.discard(rng.choice(sorted(d.signers)))
    return d


@kind("witnesses", 40, "an extra, unneeded vkey witness")
def _wit_extra(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.signers.add(_fresh(rng, "extra"))
    return d


def _flip_sig(top: Item, rng: random.Random) -> None:
    w = rng.choice(_vkey_wits(top))
    sig = bytearray(w.children[1].payload)
    i = rng.randrange(64)
    sig[i] ^= 1 << rng.randrange(8)
    w.children[1] = bstr(bytes(sig))


@kind("witnesses", 100, "one signature with one bit flipped (InvalidWitnessesUTXOW)")
def _wit_bad_signature(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.post.append(lambda top: _flip_sig(top, rng))
    return d


@kind("witnesses", 30, "a signature by the wrong key under the right vkey")
def _wit_wrong_signer(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_in=1)

    def swap(top: Item) -> None:
        w = _vkey_wits(top)[0]
        body = encode(top.children[0])
        w.children[1] = bstr(sign("intruder", _b2b(body, 32)))

    d.post.append(swap)
    return d


@kind("witnesses", 40, "the body changed after signing (every signature stale)")
def _wit_stale(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)

    def tweak(top: Item) -> None:
        body = top.children[0]
        fee = _get(body, 2)
        assert fee is not None and fee.arg is not None
        _set_body_entry(body, 2, uint(fee.arg + rng.randint(1, 1000)))

    d.post.append(tweak)
    return d


@kind("witnesses", 30, "one vkey witness written twice")
def _wit_duplicate(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)

    def dup(top: Item) -> None:
        ws = _vkey_wits(top)
        ws.append(parse(encode(ws[0])))
        vk = _get(_wits_map(top), 0)
        assert vk is not None
        _recount_set(vk)

    d.post.append(dup)
    return d


@kind("witnesses", 30, "a native script nothing needs (ExtraneousScriptWitnessesUTXOW)")
def _wit_extra_script(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.natives.append(ns_sig(f"u{rng.randrange(16)}"))
    return d


@kind("witnesses", 20, "a bootstrap witness of random bytes")
def _wit_bootstrap_garbage(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.wits_extra[2] = set_of(
        [
            array(
                [
                    bstr(rng.randbytes(32)),
                    bstr(rng.randbytes(64)),
                    bstr(rng.randbytes(32)),
                    bstr(b"\xa0"),
                ]
            )
        ]
    )
    return d


@kind("witnesses", 30, "a supplemental datum nothing allows (NotAllowedSupplementalDatums)")
def _wit_extra_datum(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.datums = set_of([uint(rng.randrange(10**6))])
    d.integrity = True
    return d


@kind("witnesses", 30, "a redeemer with no script to redeem")
def _wit_redeemer_no_script(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.redeemers = cmap(
        [(array([uint(0), uint(0)]), array([uint(0), array([uint(1000), uint(1000)])]))]
    )
    d.exunits = (1000, 1000)
    d.integrity = rng.random() < 0.5
    return d


@kind("witnesses", 40, "a required signer (key 14) who does not sign")
def _wit_required_missing(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[14] = set_of([bstr(kh(_fresh(rng, "rs")))])
    return d


@kind("witnesses", 40, "a required signer who signs")
def _wit_required_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    who = _fresh(rng, "rs")
    d.fields[14] = set_of([bstr(kh(who))])
    d.signers.add(who)
    return d


@kind("witnesses", 20, "an empty witness set")
def _wit_empty(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.signers.clear()
    return d


@kind(
    "witnesses",
    30,
    "a script integrity hash with no scripts or datums (PPViewHashesDontMatch / ScriptIntegrityHashMismatch)",
)
def _wit_integrity_without_scripts(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.fields[11] = bstr(rng.randbytes(32))
    return d


@kind("witnesses", 20, "an empty vkey-witness set (tag 258, no elements)")
def _wit_empty_vkey_set(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.wits_extra[0] = set_of([])
    d.signers.clear()
    return d


# --- the short-signature class ---------------------------------------------


def _resize(payload: bytes, n: int, rng: random.Random) -> bytes:
    if n <= len(payload):
        return payload[:n]
    return payload + rng.randbytes(n - len(payload))


def _short(
    field_ix: int, sizes: Sequence[int], count: int, note: str, *, extra: bool = False
) -> None:
    what = "sig" if field_ix == 1 else "vkey"

    for n in sizes:

        def fn(rng: random.Random, ctx: Ctx, n: int = n) -> Draft:
            d = base(rng, ctx)
            if extra:
                d.signers.add(_fresh(rng, "extra"))

            def cut(top: Item) -> None:
                ws = _vkey_wits(top)
                w = ws[-1] if extra else rng.choice(ws)
                w.children[field_ix] = bstr(_resize(w.children[field_ix].payload, n, rng))

            d.post.append(cut)
            return d

        fn.__name__ = f"{what}_{n}" + ("_extra_witness" if extra else "")
        kind("short_signature", count, note.format(n=n))(fn)


_short(
    1,
    [63],
    250,
    "a vkey witness signature shortened by one byte (63): Haskell's decodeSignedDSIGN refuses it",
)
_short(1, [65], 150, "a signature extended by one byte (65)")
_short(1, [0, 1, 32, 62, 128], 30, "a signature of {n} bytes")
_short(0, [31], 150, "a vkey truncated by one byte (31)")
_short(0, [33], 150, "a vkey extended by one byte (33)")
_short(0, [0, 16, 64], 30, "a vkey of {n} bytes")
_short(1, [63], 40, "an extra (unneeded) witness whose signature is 63 bytes", extra=True)


@kind("short_signature", 30, "both the signature and the vkey one byte short")
def _sig_and_vkey_short(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)

    def cut(top: Item) -> None:
        w = rng.choice(_vkey_wits(top))
        w.children[0] = bstr(w.children[0].payload[:-1])
        w.children[1] = bstr(w.children[1].payload[:-1])

    d.post.append(cut)
    return d


@kind(
    "short_signature",
    30,
    "a signature with one byte changed (valid length: InvalidWitnessesUTXOW)",
)
def _sig_64_wrong(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)

    def change(top: Item) -> None:
        w = rng.choice(_vkey_wits(top))
        sig = bytearray(w.children[1].payload)
        sig[rng.randrange(64)] = rng.randrange(256)
        w.children[1] = bstr(bytes(sig))

    d.post.append(change)
    return d


def _boot(sizes: tuple[int, int, int]) -> Item:
    vk, sig, cc = sizes
    return set_of([array([bstr(bytes(vk)), bstr(bytes(sig)), bstr(bytes(cc)), bstr(b"\xa0")])])


for _name, _sizes in (
    ("boot_sig_63", (32, 63, 32)),
    ("boot_vkey_31", (31, 64, 32)),
    ("boot_chaincode_31", (32, 64, 31)),
):

    def _boot_fn(rng: random.Random, ctx: Ctx, sizes: tuple[int, int, int] = _sizes) -> Draft:
        d = base(rng, ctx)
        d.wits_extra[2] = _boot(sizes)
        return d

    _boot_fn.__name__ = _name
    kind(
        "short_signature",
        20,
        f"a bootstrap witness, {_name.split('_', 1)[1].replace('_', ' ')} bytes",
    )(_boot_fn)


def _hash_len(
    name: str,
    count: int,
    note: str,
    make: Callable[[random.Random, Ctx, int], Draft],
    sizes: Sequence[int],
) -> None:
    for n in sizes:

        def fn(rng: random.Random, ctx: Ctx, n: int = n) -> Draft:
            return make(rng, ctx, n)

        fn.__name__ = f"{name}_{n}"
        kind("short_signature", count, note.format(n=n))(fn)


def _hl_txid(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    d.inputs.append(_txin(rng.randbytes(n), 0))
    return d


def _hl_addr(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    d.outputs.append(out_legacy(b"\x60" + rng.randbytes(n), 3_000_000))
    return d


def _hl_policy(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx, n_out=0)
    pid = rng.randbytes(n)
    d.outputs.append(
        array(
            [
                bstr(random_address(rng)),
                array([uint(3_000_000), cmap([(bstr(pid), cmap([(bstr(b"t"), uint(1))]))])]),
            ]
        )
    )
    d.fields[9] = cmap([(bstr(pid), cmap([(bstr(b"t"), uint(1))]))])
    return d


def _hl_asset_name(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx, n_out=0)
    name = rng.randbytes(n)
    d.mint = {POLICY_A: {name: 1}}
    d.natives.append(POLICY_A_SCRIPT)
    d.signers.add("u0")
    d.outputs.append(out_legacy(random_address(rng), 3_000_000, {POLICY_A: {name: 1}}))
    return d


def _hl_aux_hash(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    d.aux = _metadata(rng)
    d.fields[7] = bstr(rng.randbytes(n))
    return d


def _hl_script_data_hash(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    d.fields[11] = bstr(rng.randbytes(n))
    return d


def _hl_required_signer(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    d.fields[14] = set_of([bstr(rng.randbytes(n))])
    return d


def _hl_pool_keyhash(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    return _cert_tx(rng, ctx, [array([uint(2), kcred("s1"), bstr(rng.randbytes(n))])], ["s1"])


def _hl_stake_cred(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    return _cert_tx(
        rng,
        ctx,
        [array([uint(7), array([uint(0), bstr(rng.randbytes(n))]), uint(ctx.key_deposit)])],
        [],
        produced=ctx.key_deposit,
    )


def _hl_drep_cred(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    return _cert_tx(
        rng, ctx, [array([uint(9), kcred("s1"), array([uint(0), bstr(rng.randbytes(n))])])], ["s1"]
    )


def _hl_gov_action_txid(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    return _vote_tx(rng, ctx, [(_voter("drep", "d1"), gaid(0, rng.randbytes(n)), 1, None)], ["d1"])


def _hl_anchor_hash(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    return _vote_tx(rng, ctx, [(_voter("drep", "d1"), gaid(0), 1, anchor(rng, n))], ["d1"])


def _hl_vrf(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    op = _fresh(rng, "pool")
    cert, owners = _pool_reg(rng, ctx, op, vrf=rng.randbytes(n))  # type: ignore[misc]
    return _cert_tx(rng, ctx, [cert], owners)


def _hl_pool_meta_hash(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    op = _fresh(rng, "pool")
    cert, owners = _pool_reg(rng, ctx, op, meta_hash_len=n, url_len=40)  # type: ignore[misc]
    return _cert_tx(rng, ctx, [cert], owners)


def _hl_datum_hash(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    d.outputs.append(out_legacy(random_address(rng), 3_000_000, datum_hash=rng.randbytes(n)))
    return d


def _hl_reward_account(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    d.fields[5] = _wdrl([(b"\xe0" + rng.randbytes(n), 0)])
    return d


def _hl_voter(rng: random.Random, ctx: Ctx, n: int) -> Draft:
    d = base(rng, ctx)
    voter = array([uint(2), bstr(rng.randbytes(n))])
    d.fields[19] = cmap([(voter, cmap([(gaid(0), array([uint(1), simple(0xF6)]))]))])
    return d


_hash_len("txid", 40, "an input transaction id of {n} bytes", _hl_txid, [31, 33])
_hash_len("addr_keyhash", 30, "an output address key hash of {n} bytes", _hl_addr, [27, 29])
_hash_len("policy_id", 30, "a policy id of {n} bytes", _hl_policy, [27, 29])
_hash_len("asset_name", 30, "an asset name of {n} bytes (the limit is 32)", _hl_asset_name, [33])
_hash_len("aux_data_hash", 30, "an auxiliary-data hash of {n} bytes", _hl_aux_hash, [31, 33])
_hash_len(
    "script_data_hash", 30, "a script data hash of {n} bytes", _hl_script_data_hash, [31, 33]
)
_hash_len(
    "required_signer", 30, "a required-signer key hash of {n} bytes", _hl_required_signer, [27, 29]
)
_hash_len(
    "pool_keyhash",
    30,
    "a delegation target pool key hash of {n} bytes",
    _hl_pool_keyhash,
    [27, 29],
)
_hash_len(
    "stake_credential",
    30,
    "a registered credential's key hash of {n} bytes",
    _hl_stake_cred,
    [27, 29],
)
_hash_len("drep_credential", 30, "a DRep key hash of {n} bytes", _hl_drep_cred, [27])
_hash_len(
    "gov_action_txid",
    20,
    "a vote's governance-action transaction id of {n} bytes",
    _hl_gov_action_txid,
    [31],
)
_hash_len("anchor_hash", 20, "an anchor data hash of {n} bytes", _hl_anchor_hash, [31, 33])
_hash_len("vrf_keyhash", 20, "a pool VRF key hash of {n} bytes", _hl_vrf, [31])
_hash_len(
    "pool_metadata_hash",
    20,
    "a pool metadata hash of {n} bytes (the limit is 32)",
    _hl_pool_meta_hash,
    [31, 33],
)
_hash_len("datum_hash", 20, "an output datum hash of {n} bytes", _hl_datum_hash, [31])
_hash_len(
    "reward_account", 20, "a withdrawal reward account of 1 + {n} bytes", _hl_reward_account, [27]
)
_hash_len("voter_keyhash", 20, "a voter key hash of {n} bytes", _hl_voter, [27])


# --- version 2 (the m7.4.21 review): boundaries and rule order ---------------
#
# Appended after every version-1 kind, so the earlier cases keep their indices.


@kind("ref_inputs", 20, "native reference scripts totalling exactly 200 KiB (204,800 bytes)")
def _ref_size_at_limit(rng: random.Random, ctx: Ctx) -> Draft:
    return _ref_tx(rng, ctx, [104, 106])


@kind("ref_inputs", 20, "native reference scripts totalling 204,801 bytes, one past the limit")
def _ref_size_over_by_one(rng: random.Random, ctx: Ctx) -> Draft:
    return _ref_tx(rng, ctx, [104, 107])


def _cert_and_votes(
    rng: random.Random,
    ctx: Ctx,
    certs: Sequence[Item],
    voter: Item,
    signers: Sequence[str],
    consumed: int = 0,
    produced: int = 0,
) -> Draft:
    d = _cert_tx(rng, ctx, certs, signers, consumed=consumed, produced=produced)
    d.fields[19] = _votes([(voter, _some_action(rng), rng.randrange(3), None)])
    return d


@kind("governance", 30, "a fresh DRep registers and votes in the same transaction")
def _drep_reg_and_vote(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng, "dr")
    cert = array([uint(16), kcred(k), uint(ctx.drep_deposit), simple(0xF6)])
    return _cert_and_votes(rng, ctx, [cert], _voter("drep", k), [k], produced=ctx.drep_deposit)


@kind("governance", 20, "d1 unregisters and votes in the same transaction")
def _drep_unreg_and_vote(rng: random.Random, ctx: Ctx) -> Draft:
    cert = array([uint(17), kcred("d1"), uint(ctx.drep_deposit)])
    return _cert_and_votes(
        rng, ctx, [cert], _voter("drep", "d1"), ["d1"], consumed=ctx.drep_deposit
    )


@kind("governance", 30, "c1 or c2 authorizes a fresh hot key that votes in the same transaction")
def _cc_auth_and_vote(rng: random.Random, ctx: Ctx) -> Draft:
    cold, hot = rng.choice(["c1", "c2"]), _fresh(rng, "hot")
    cert = array([uint(14), kcred(cold), kcred(hot)])
    return _cert_and_votes(rng, ctx, [cert], _voter("cc", hot), [cold, hot])


@kind("governance", 20, "a fresh pool registers and votes as an SPO in the same transaction")
def _pool_reg_and_vote(rng: random.Random, ctx: Ctx) -> Draft:
    op = _fresh(rng, "pool")
    cert, owners = _pool_reg(rng, ctx, op)  # type: ignore[misc]
    return _cert_and_votes(rng, ctx, [cert], _voter("spo", op), owners, produced=ctx.pool_deposit)


@kind("governance", 20, "a fresh account registers and is a proposal's return account")
def _reg_and_propose(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    d = _prop_tx(rng, ctx, [_proposal(rng, ctx, array([uint(6)]), ret=reward_account(k))])
    _certs(d, [array([uint(7), kcred(k), uint(ctx.key_deposit)])])
    d.signers.add(k)
    d.produced += ctx.key_deposit
    return d


@kind("governance", 20, "s2 unregisters and is a proposal's return account")
def _unreg_and_propose(rng: random.Random, ctx: Ctx) -> Draft:
    d = _prop_tx(rng, ctx, [_proposal(rng, ctx, array([uint(6)]), ret=reward_account("s2"))])
    _certs(d, [array([uint(8), kcred("s2"), uint(ctx.key_deposit)])])
    d.signers.add("s2")
    d.consumed += ctx.key_deposit
    return d


def _lf_treasury(d: Draft, rng: random.Random, ctx: Ctx, wd: list) -> None:
    d.fields[21] = uint(ctx.treasury + rng.choice([1, 10**6]))


def _lf_not_delegated(d: Draft, rng: random.Random, ctx: Ctx, wd: list) -> None:
    wd.append((reward_account("s1"), 0))
    d.signers.add("s1")


def _lf_missing(d: Draft, rng: random.Random, ctx: Ctx, wd: list) -> None:
    k = _fresh(rng)
    wd.append((reward_account(k), 0))
    d.signers.add(k)


def _lf_incomplete(d: Draft, rng: random.Random, ctx: Ctx, wd: list) -> None:
    amt = rng.randint(1, 4_999_999)
    wd.append((reward_account("w1"), amt))
    d.signers.add("w1")
    d.consumed += amt


def _lf_cert(d: Draft, rng: random.Random, ctx: Ctx, wd: list) -> None:
    k = _fresh(rng)
    _certs(d, [array([uint(8), kcred(k), uint(ctx.key_deposit)])])
    d.signers.add(k)
    d.consumed += ctx.key_deposit


def _lf_vote(d: Draft, rng: random.Random, ctx: Ctx, wd: list) -> None:
    k = _fresh(rng, "v")
    d.fields[19] = _votes([(_voter("drep", k), _some_action(rng), 1, None)])
    d.signers.add(k)


def _lf_fee(d: Draft, rng: random.Random, ctx: Ctx, wd: list) -> None:
    d.exact_fee, d.fee_delta = True, -1


#: The failures the combined kinds draw from. ``_lf_ref_size`` is not among them: in
#: the mempool a transaction over the reference-script limit never reaches ``applyTx``
#: (consensus's ``txMeasure`` refuses it at ``txMeasurePhase2``, ``ref_size_over_by_one``),
#: so it would hide the others; LEDGER's order of the two checks is pinned in
#: packages/vibe-cardano/tests/ledger/eras/conway/rules/test_ledger.py.
_LEDGER_FAILURES = (
    _lf_treasury,
    _lf_not_delegated,
    _lf_missing,
    _lf_incomplete,
    _lf_cert,
    _lf_vote,
    _lf_fee,
)


def _with_failures(rng: random.Random, ctx: Ctx, d: Draft, k_min: int) -> Draft:
    wd: list[tuple[bytes, int]] = []
    chosen = rng.sample(range(len(_LEDGER_FAILURES)), rng.randint(k_min, len(_LEDGER_FAILURES)))
    for i in sorted(chosen):
        _LEDGER_FAILURES[i](d, rng, ctx, wd)
    if wd:
        d.fields[5] = _wdrl(wd)
    return d


@kind(
    "ledger",
    80,
    "two to seven LEDGER failures at once (treasury, withdrawals, CERTS, GOV, UTXO): "
    "Haskell's failure order",
)
def _ledger_failures_together(rng: random.Random, ctx: Ctx) -> Draft:
    return _with_failures(rng, ctx, base(rng, ctx), 2)


@kind(
    "validity",
    30,
    "is_valid false without a Plutus script, with up to seven LEDGER failures "
    "(a Phase2Invalid transaction runs UTXOW alone)",
)
def _invalid_flag_no_scripts(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    d.is_valid = False
    return _with_failures(rng, ctx, d, 0)


# ===========================================================================
# Version 3 (m7.4.21d): missing witnesses, datum and script rules, script purposes
# ===========================================================================

# --- Plutus programs ---------------------------------------------------------
#
# A Plutus script on the wire is ``PlutusBinary``: the CBOR byte string holding the
# flat-encoded program (cardano-ledger-core Plutus/Language.hs ``PlutusBinary``,
# plutus-ledger-api SerialisedScript.hs ``deserialiseScript``). Flat (plutus-core
# Flat.hs and FlatInstances.hs): the version as three naturals (one byte each below
# 128), the term with 4-bit tags (``LamAbs`` 2, ``Constant`` 4, ``Builtin`` 7; 10-15
# are no term), a ``Constant``'s type as a list of 4-bit type tags (``unit`` 3), a
# builtin as its 7-bit tag (PlutusCore/Default/Builtins.hs ``encodeBuiltin``), then
# the filler: zeros and a one to the byte boundary.

_UNIT = "0100" + "1" + "0011" + "0"  # (con unit ())
_LAM = "0010"


def flat_program(version: tuple[int, int, int], term_bits: str) -> bytes:
    """The flat bytes of ``(program version term)`` (each version part below 128)."""
    bits = "".join(f"{v:08b}" for v in version) + term_bits
    pad = 8 - len(bits) % 8
    bits += "0" * (pad - 1) + "1"
    return int(bits, 2).to_bytes(len(bits) // 8, "big")


def plutus_binary(flat: bytes) -> bytes:
    """``PlutusBinary``: the CBOR byte string of the flat program."""
    return encode(bstr(flat))


def _always(n_args: int, version: tuple[int, int, int] = (1, 0, 0)) -> bytes:
    """``(program v (lam .. (con unit ())))``: succeeds on ``n_args`` arguments."""
    return plutus_binary(flat_program(version, _LAM * n_args + _UNIT))


def _builtin(tag_: int, version: tuple[int, int, int] = (1, 0, 0)) -> bytes:
    """``(program v (builtin f))`` for the builtin with flat tag ``tag_``."""
    return plutus_binary(flat_program(version, "0111" + f"{tag_:07b}"))


#: A spending PlutusV1/V2 script (datum, redeemer, context: three arguments) that
#: succeeds; the V1 and V2 scripts are the same bytes under different language tags.
PLUTUS_LEGACY_SPEND = _always(3)
PLUTUS_V1_HASH = script_hash(PLUTUS_LEGACY_SPEND, 1)
PLUTUS_V2_HASH = script_hash(PLUTUS_LEGACY_SPEND, 2)
#: The flat tags of builtins available to a language from PV 11 only (plutus-ledger-api
#: Common/Versions.hs ``builtinsIntroducedIn``: ``SerialiseData`` 51 is batch 2, in V1
#: at ``vanRossemPV``; ``Keccak_256`` 71 is batch 4a, in V2 at ``vanRossemPV``;
#: ``ExpModInteger`` 87 is batch 6, in V3 at ``vanRossemPV``).
PV11_BUILTIN = {1: 51, 2: 71, 3: 87}


def plutus_by_lang(lang: int) -> bytes:
    """A well-formed always-succeeding script of ``lang`` (1, 2 or 3)."""
    return PLUTUS_V3 if lang == 3 else PLUTUS_LEGACY_SPEND


#: Bytes that are no flat program for any language or protocol version: an unknown term
#: tag (10-15 are none), the filler cut off, an empty binary, a builtin tag no
#: ``DefaultFun`` has (plutus-ledger-api SerialisedScript.hs ``scriptCBORDecoder``).
MALFORMED_VARIANTS = ("bad_term_tag", "truncated", "empty", "unknown_builtin")


def malformed_plutus(variant: str) -> bytes:
    """A ``PlutusBinary`` that is no flat program (see :data:`MALFORMED_VARIANTS`)."""
    ok = flat_program((1, 0, 0), _LAM + _UNIT)
    return {
        "bad_term_tag": plutus_binary(flat_program((1, 0, 0), "1111")),
        "truncated": plutus_binary(ok[:-1]),
        "empty": b"",
        "unknown_builtin": _builtin(127),
    }[variant]


#: Deserialisation edges, per language: a byte after the CBOR byte string
#: (``deserialiseScript`` refuses a remainder for languages after V2 only,
#: SerialisedScript.hs:262-264), and plutus-core versions the language does not have at
#: PV 10 (1.2.0 is ``dijkstraPV``'s; 1.1.0 is ``vanRossemPV``'s for V1 and V2,
#: Versions.hs ``plcVersionsIntroducedIn``), which plutus-ledger-api checks when a script
#: is evaluated (Eval.hs:126-128), not in ``deserialiseScript``.
EDGE_VARIANTS = {
    1: ("cbor_remainder", "version_1_2_0", "version_1_1_0"),
    2: ("cbor_remainder", "version_1_2_0", "version_1_1_0"),
    3: ("cbor_remainder", "version_1_2_0"),
}


def edge_plutus(lang: int, variant: str) -> bytes:
    """A ``PlutusBinary`` of ``lang`` at a deserialisation edge (:data:`EDGE_VARIANTS`)."""
    if variant not in EDGE_VARIANTS[lang]:
        raise ValueError((lang, variant))
    if variant == "cbor_remainder":
        return plutus_by_lang(lang) + b"\x00"
    if variant == "version_1_2_0":
        return _always(3 if lang < 3 else 1, (1, 2, 0))
    return _always(3, (1, 1, 0))


def pv11_plutus(lang: int) -> bytes:
    """A ``PlutusBinary`` of ``lang`` naming a builtin introduced for it at ``vanRossemPV``
    (:data:`PV11_BUILTIN`): ``scriptCBORDecoder``'s ``checkBuiltin`` refuses it below PV 11.
    """
    return _builtin(PV11_BUILTIN[lang])


def script_ref(lang: int, binary: bytes) -> Item:
    """``#6.24(bytes .cbor [lang, script])`` of a Plutus script (Babbage ``script_ref``)."""
    return tag24(array([uint(lang), bstr(binary)]))


# --- the setup state ---------------------------------------------------------

#: The setup transaction's planted inputs (their owners sign); no setup-state kind
#: spends them.
SETUP_INPUTS = (62, 63)
SETUP_FREE_KEYS = [ix for ix in KEY_UTXOS if ix not in SETUP_INPUTS]
SETUP_COIN = 5_000_000
#: The setup transaction's outputs, by index: ``(language, datum hash or None)``.
SETUP_OUTPUTS: tuple[tuple[int, bytes | None], ...] = tuple(
    (lang, dh) for lang in (3, 2, 1) for dh in (DATUM_42_HASH, DATUM_42_HASH, None, None)
)
#: The native script of the native-script stake account the setup registers.
NATIVE_W = ns_sig("u9")
NATIVE_W_HASH = script_hash(NATIVE_W)
#: The script stake accounts the setup registers (tag 0, no deposit field, no witness):
#: the native one and the PlutusV3 one (``PLUTUS_V3``). Both have a zero balance.
SCRIPT_ACCOUNTS = {"native": NATIVE_W_HASH, "plutus3": PLUTUS_V3_HASH}


def _lang_hash(lang: int) -> bytes:
    return {1: PLUTUS_V1_HASH, 2: PLUTUS_V2_HASH, 3: PLUTUS_V3_HASH}[lang]


def setup_outputs(lang: int, datum: bool) -> list[int]:
    """The setup outputs locked by ``lang`` with (or without) a datum hash."""
    return [
        i for i, (lg, dh) in enumerate(SETUP_OUTPUTS) if lg == lang and (dh is not None) == datum
    ]


def script_reward_account(h: bytes, network: int = 0) -> bytes:
    """A script reward account (header ``0b1111000n``)."""
    return bytes([0xF0 | network]) + h


def scred(h: bytes) -> Item:
    """``[1, scripthash]``: a script credential."""
    return array([uint(1), bstr(h)])


@cache
def setup_tx(ctx: Ctx) -> bytes:
    """The setup transaction: from the ticked state, signed by the planted keys' owners.

    It creates :data:`SETUP_OUTPUTS` (legacy array outputs at the PlutusV3, V2 and V1
    script addresses, two with :data:`DATUM_42_HASH` and two without per language) and
    registers :data:`SCRIPT_ACCOUNTS` with tag-0 certificates (``ConwayRegCert cred
    SNothing``: no witness, ``getVKeyWitnessConwayTxCert``/``getScriptWitnessConwayTxCert``,
    Conway TxCert.hs:809-850; the key deposit taken, Conway ``Rules/Deleg.hs``).
    """
    rng = case_rng(SEED, "setup_v3", 0)
    d = Draft(
        inputs=list(SETUP_INPUTS),
        signers={PLANTED[i].owner for i in SETUP_INPUTS},  # type: ignore[misc]
    )
    for lang, dh in SETUP_OUTPUTS:
        d.outputs.append(out_legacy(script_enterprise(_lang_hash(lang)), SETUP_COIN, None, dh))
    _certs(d, [array([uint(0), scred(h)]) for h in SCRIPT_ACCOUNTS.values()])
    d.produced += ctx.key_deposit * len(SCRIPT_ACCOUNTS)
    return finish(d, ctx, rng)


@cache
def setup_txid(ctx: Ctx) -> bytes:
    """The setup transaction's id: Blake2b-256 of its body bytes."""
    return _b2b(encode(parse(setup_tx(ctx)).children[0]), 32)


def setup_in(ctx: Ctx, ix: int) -> Item:
    """The setup transaction's output ``ix`` as an input."""
    return _txin(setup_txid(ctx), ix)


# --- G2: missing vkey witnesses ------------------------------------------------


@kind(
    "witnesses",
    40,
    "a registration with the deposit (tag 7) of a fresh key that does not sign "
    "(MissingVKeyWitnessesUTXOW; tag 0 needs no witness, tag 7 does)",
    since=3,
)
def _reg_deposit_unsigned(rng: random.Random, ctx: Ctx) -> Draft:
    k = _fresh(rng)
    return _cert_tx(
        rng, ctx, [array([uint(7), kcred(k), uint(ctx.key_deposit)])], [], produced=ctx.key_deposit
    )


@kind("witnesses", 30, "d1 votes on a seeded action without signing", since=3)
def _vote_drep_unsigned(rng: random.Random, ctx: Ctx) -> Draft:
    return _vote_tx(
        rng, ctx, [(_voter("drep", "d1"), _some_action(rng), rng.randrange(3), None)], []
    )


@kind(
    "witnesses",
    30,
    "the elected hot key h1 or h2 votes on a seeded action without signing",
    since=3,
)
def _vote_cc_unsigned(rng: random.Random, ctx: Ctx) -> Draft:
    h = rng.choice(["h1", "h2"])
    return _vote_tx(rng, ctx, [(_voter("cc", h), _some_action(rng), rng.randrange(3), None)], [])


@kind("witnesses", 30, "p1 votes as an SPO on a seeded action without signing", since=3)
def _vote_spo_unsigned(rng: random.Random, ctx: Ctx) -> Draft:
    return _vote_tx(
        rng, ctx, [(_voter("spo", "p1"), _some_action(rng), rng.randrange(3), None)], []
    )


@kind("witnesses", 30, "d1, h1 and p1 vote together, one or two of them not signing", since=3)
def _vote_many_one_unsigned(rng: random.Random, ctx: Ctx) -> Draft:
    entries = [
        (_voter("drep", "d1"), _some_action(rng), rng.randrange(3), None),
        (_voter("cc", "h1"), gaid(0), rng.randrange(3), None),
        (_voter("spo", "p1"), gaid(0), rng.randrange(3), None),
    ]
    voters = ["d1", "h1", "p1"]
    missing = set(rng.sample(voters, rng.randint(1, 2)))
    return _vote_tx(rng, ctx, entries, [v for v in voters if v not in missing])


@kind(
    "witnesses",
    40,
    "a fresh pool registered with one to three owners besides the operator, one owner not "
    "signing (the owners' witnesses, Shelley UTxO.hs:205-250)",
    since=3,
)
def _pool_reg_owner_unsigned(rng: random.Random, ctx: Ctx) -> Draft:
    op = _fresh(rng, "pool")
    others = [_fresh(rng, "o") for _ in range(rng.randint(1, 3))]
    owners = [op, *others]
    cert, _ = _pool_reg(rng, ctx, op, owners=owners)  # type: ignore[misc]
    missing = rng.choice(others)
    return _cert_tx(
        rng, ctx, [cert], [o for o in owners if o != missing], produced=ctx.pool_deposit
    )


# --- G7: datums (judged on the setup state) -----------------------------------


def _setup_spend(rng: random.Random, ctx: Ctx, lang: int, datum: bool) -> tuple[Draft, int]:
    """Spend one setup output locked by ``lang`` with its script, a redeemer and collateral.

    The inputs are written in ``Ord TxIn`` order (transaction id, then index); the
    redeemer's ``AsIx`` is the script input's position in it (Alonzo/UTxO.hs:364-368).
    Returns the draft and the setup output spent.
    """
    out_ix = rng.choice(setup_outputs(lang, datum))
    key_in = rng.choice(SETUP_FREE_KEYS)
    sid = setup_txid(ctx)
    ins: list[tuple[bytes, int, int | Item]] = [
        (sid, out_ix, setup_in(ctx, out_ix)),
        (PLANT_TXID, key_in, key_in),
    ]
    ins.sort(key=lambda x: (x[0], x[1]))
    d = Draft(inputs=[x[2] for x in ins], signers={PLANTED[key_in].owner})  # type: ignore[arg-type]
    d.consumed += SETUP_COIN
    d.outputs.append(
        out_legacy(enterprise(f"u{rng.randrange(16)}"), rng.randrange(2_000_000, 10_000_000))
    )
    script = plutus_by_lang(lang)
    {1: d.plutus_v1, 2: d.plutus_v2, 3: d.plutus_v3}[lang].append(script)
    if lang == 3:
        d.uses_v3 = True
    else:
        d.legacy_langs.add(lang)
    idx = [x[0] == sid for x in ins].index(True)
    mem, steps = rng.randint(10_000, 2_000_000), rng.randint(1_000_000, 900_000_000)
    d.exunits = (mem, steps)
    d.redeemers = cmap(
        [
            (
                array([uint(0), uint(idx)]),
                array([uint(rng.randrange(100)), array([uint(mem), uint(steps)])]),
            )
        ]
    )
    coll = rng.choice([c for c in SETUP_FREE_KEYS if c != key_in])
    d.fields[13] = set_of([pin(coll)])
    d.signers.add(PLANTED[coll].owner)  # type: ignore[arg-type]
    d.integrity = True
    return d, out_ix


@kind(
    "datums",
    40,
    "a PlutusV1, V2 or V3 output with a datum hash spent with its datum in the witnesses",
    since=3,
    state="setup",
)
def _plutus_datum_supplied(rng: random.Random, ctx: Ctx) -> Draft:
    d, _ = _setup_spend(rng, ctx, rng.choice([1, 2, 3]), True)
    d.datums = set_of([parse(DATUM_42)])
    return d


@kind(
    "datums",
    40,
    "a PlutusV1, V2 or V3 output with a datum hash spent without its datum (MissingRequiredDatums)",
    since=3,
    state="setup",
)
def _plutus_datum_missing(rng: random.Random, ctx: Ctx) -> Draft:
    d, _ = _setup_spend(rng, ctx, rng.choice([1, 2, 3]), True)
    return d


@kind(
    "datums",
    40,
    "a PlutusV1 or V2 output without a datum spent (UnspendableUTxONoDatumHash)",
    since=3,
    state="setup",
)
def _plutus_no_datum_v1v2(rng: random.Random, ctx: Ctx) -> Draft:
    d, _ = _setup_spend(rng, ctx, rng.choice([1, 2]), False)
    return d


@kind(
    "datums",
    30,
    "a PlutusV3 output without a datum spent (CIP-69: V3 needs no datum)",
    since=3,
    state="setup",
)
def _plutus_no_datum_v3(rng: random.Random, ctx: Ctx) -> Draft:
    d, _ = _setup_spend(rng, ctx, 3, False)
    return d


# --- G7: scripts in outputs and in the auxiliary data ----------------------------


def _ref_output(rng: random.Random, ctx: Ctx, lang: int, binary: bytes) -> Item:
    """A post-Alonzo output carrying the Plutus reference script, with its minimum ada."""
    addr = enterprise(f"u{rng.randrange(16)}")
    out = out_map(addr, 0, script_ref=script_ref(lang, binary))
    coin = min_ada(out, ctx) + 100_000 + rng.randrange(1_000_000)
    return out_map(addr, coin, script_ref=script_ref(lang, binary))


@kind(
    "outputs",
    30,
    "an output carrying a well-formed PlutusV1, V2 or V3 reference script",
    since=3,
)
def _out_ref_script_plutus(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_out=rng.randint(0, 2))
    lang = rng.choice([1, 2, 3])
    d.outputs.insert(
        rng.randrange(len(d.outputs) + 1), _ref_output(rng, ctx, lang, plutus_by_lang(lang))
    )
    return d


@kind(
    "outputs",
    40,
    "an output carrying a malformed Plutus reference script (MalformedReferenceScripts)",
    since=3,
)
def _out_ref_script_malformed(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_out=rng.randint(0, 2))
    lang = rng.choice([1, 2, 3])
    binary = malformed_plutus(rng.choice(MALFORMED_VARIANTS))
    d.outputs.insert(rng.randrange(len(d.outputs) + 1), _ref_output(rng, ctx, lang, binary))
    return d


@kind(
    "outputs",
    40,
    "an output carrying a reference script naming a builtin its language has from PV 11 only",
    since=3,
)
def _out_ref_script_pv11(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_out=rng.randint(0, 2))
    lang = rng.choice([1, 2, 3])
    d.outputs.insert(
        rng.randrange(len(d.outputs) + 1), _ref_output(rng, ctx, lang, pv11_plutus(lang))
    )
    return d


@kind(
    "outputs",
    40,
    "an output carrying a reference script at a deserialisation edge (a trailing byte, a "
    "plutus-core version the language does not have yet)",
    since=3,
)
def _out_ref_script_edge(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx, n_out=rng.randint(0, 2))
    lang = rng.choice([1, 2, 3])
    binary = edge_plutus(lang, rng.choice(EDGE_VARIANTS[lang]))
    d.outputs.insert(rng.randrange(len(d.outputs) + 1), _ref_output(rng, ctx, lang, binary))
    return d


@kind(
    "outputs",
    20,
    "a PlutusV3 spend whose collateral return carries a malformed reference script "
    "(MalformedReferenceScripts covers the collateral return)",
    since=3,
)
def _coll_return_ref_script_malformed(rng: random.Random, ctx: Ctx) -> Draft:
    d = _plutus(rng, ctx)
    (coll,) = [i for i in _get_set_items(d.fields[13])]
    c = PLANTED[coll.children[1].arg]  # type: ignore[index]
    total = 5_000_000
    lang = rng.choice([1, 2, 3])
    binary = malformed_plutus(rng.choice(MALFORMED_VARIANTS))
    d.fields[16] = out_map(
        enterprise(c.owner or "u0"), c.coin - total, script_ref=script_ref(lang, binary)
    )
    d.fields[17] = uint(total)
    return d


_AUX_KEY = {1: 2, 2: 3, 3: 4}


def _aux_with_plutus(rng: random.Random, lang: int, binary: bytes) -> Item:
    """Alonzo-form auxiliary data (tag 259): metadata and one Plutus script of ``lang``."""
    pairs = [(uint(0), _metadata(rng)), (uint(_AUX_KEY[lang]), array([bstr(binary)]))]
    return tag(259, cmap(pairs))


@kind(
    "metadata",
    30,
    "Alonzo-form auxiliary data with a well-formed PlutusV1, V2 or V3 script",
    since=3,
)
def _md_plutus_ok(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    lang = rng.choice([1, 2, 3])
    d.aux = _aux_with_plutus(rng, lang, plutus_by_lang(lang))
    return d


@kind(
    "metadata",
    40,
    "Alonzo-form auxiliary data with a malformed Plutus script (InvalidMetadata)",
    since=3,
)
def _md_plutus_malformed(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    lang = rng.choice([1, 2, 3])
    d.aux = _aux_with_plutus(rng, lang, malformed_plutus(rng.choice(MALFORMED_VARIANTS)))
    return d


@kind(
    "metadata",
    40,
    "Alonzo-form auxiliary data with a Plutus script naming a builtin its language has from "
    "PV 11 only",
    since=3,
)
def _md_plutus_pv11(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    lang = rng.choice([1, 2, 3])
    d.aux = _aux_with_plutus(rng, lang, pv11_plutus(lang))
    return d


@kind(
    "metadata",
    40,
    "Alonzo-form auxiliary data with a Plutus script at a deserialisation edge (a trailing "
    "byte, a plutus-core version the language does not have yet)",
    since=3,
)
def _md_plutus_edge(rng: random.Random, ctx: Ctx) -> Draft:
    d = base(rng, ctx)
    lang = rng.choice([1, 2, 3])
    d.aux = _aux_with_plutus(rng, lang, edge_plutus(lang, rng.choice(EDGE_VARIANTS[lang])))
    return d


# --- C-04: withdrawing and proposing purposes ---------------------------------


def _ord_account(addr: bytes) -> tuple[int, int, bytes]:
    """Haskell's ``Ord AccountAddress``: network (``Testnet`` first), then the credential
    (``ScriptHashObj`` before ``KeyHashObj``, then the hash): Address.hs:183-191,
    Credential.hs:98-101.
    """
    return (addr[0] & 0x0F, 0 if addr[0] & 0x10 else 1, addr[1:])


def _script_withdrawals(
    rng: random.Random, ctx: Ctx, *, plutus: bool, others: int
) -> tuple[Draft, list[bytes]]:
    """Withdraw zero from the script accounts (and ``others`` key accounts in full) on the
    setup state. Returns the draft and the withdrawal accounts in Haskell's order.
    """
    d = base(rng, ctx)
    d.inputs = [i for i in d.inputs if i in SETUP_FREE_KEYS] or [rng.choice(SETUP_FREE_KEYS)]
    d.signers = {PLANTED[i].owner for i in d.inputs}  # type: ignore[misc]
    accounts: list[tuple[bytes, int]] = []
    if plutus:
        accounts.append((script_reward_account(PLUTUS_V3_HASH), 0))
    if not plutus or rng.random() < 0.5:
        accounts.append((script_reward_account(NATIVE_W_HASH), 0))
        d.natives.append(NATIVE_W)
        d.signers.add("u9")
    for name, bal in rng.sample([("w1", 5_000_000), ("w3", 2_000_000)], others):
        accounts.append((reward_account(name), bal))
        d.signers.add(name)
        d.consumed += bal
    d.fields[5] = _wdrl(accounts)
    return d, sorted((a for a, _ in accounts), key=_ord_account)


@kind(
    "withdrawals",
    30,
    "a zero withdrawal from the native-script account with its script and signature, "
    "sometimes beside key withdrawals",
    since=3,
    state="setup",
)
def _wd_script_native(rng: random.Random, ctx: Ctx) -> Draft:
    d, _ = _script_withdrawals(rng, ctx, plutus=False, others=rng.randint(0, 2))
    return d


@kind(
    "withdrawals",
    20,
    "a zero withdrawal from the native-script account without its script "
    "(MissingScriptWitnessesUTXOW, the withdrawing purpose)",
    since=3,
    state="setup",
)
def _wd_script_native_missing(rng: random.Random, ctx: Ctx) -> Draft:
    d, _ = _script_withdrawals(rng, ctx, plutus=False, others=rng.randint(0, 2))
    d.natives.clear()
    return d


def _plutus_withdrawal(rng: random.Random, ctx: Ctx, *, wire_index: bool) -> Draft:
    d, order = _script_withdrawals(
        rng, ctx, plutus=True, others=rng.randint(1, 2) if wire_index else rng.randint(0, 2)
    )
    acct = script_reward_account(PLUTUS_V3_HASH)
    wire = sorted(order)  # the body's map, in key-byte order (_wdrl)
    idx = order.index(acct)
    if wire_index:
        idx = wire.index(acct)
    if rng.random() < 0.5:
        d.plutus_v3.append(PLUTUS_V3)
    else:
        d.fields[18] = set_of([pin(105)])
        d.ref_size += PLANTED[105].ref_size
    mem, steps = rng.randint(10_000, 2_000_000), rng.randint(1_000_000, 900_000_000)
    d.exunits = (mem, steps)
    d.redeemers = cmap(
        [
            (
                array([uint(3), uint(idx)]),
                array([uint(rng.randrange(100)), array([uint(mem), uint(steps)])]),
            )
        ]
    )
    coll = rng.choice([c for c in SETUP_FREE_KEYS if c not in d.inputs])
    d.fields[13] = set_of([pin(coll)])
    d.signers.add(PLANTED[coll].owner)  # type: ignore[arg-type]
    d.integrity = True
    d.uses_v3 = True
    return d


@kind(
    "withdrawals",
    40,
    "a zero withdrawal from the PlutusV3-script account (witness or reference script), its "
    "redeemer at the account's index under Ord AccountAddress, beside other withdrawals",
    since=3,
    state="setup",
)
def _wd_script_plutus(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus_withdrawal(rng, ctx, wire_index=False)


@kind(
    "withdrawals",
    30,
    "a PlutusV3-script withdrawal beside key withdrawals, its redeemer at the account's "
    "position in the body's map (key-byte order) instead of Ord AccountAddress's",
    since=3,
    state="setup",
)
def _wd_script_plutus_wire_index(rng: random.Random, ctx: Ctx) -> Draft:
    return _plutus_withdrawal(rng, ctx, wire_index=True)


@kind(
    "governance",
    20,
    "a parameter change or treasury withdrawal naming the guardrails policy without its "
    "script (MissingScriptWitnessesUTXOW, the proposing purpose)",
    since=3,
)
def _prop_guard_script_missing(rng: random.Random, ctx: Ctx) -> Draft:
    gh, _ = _guard()
    if rng.random() < 0.5:
        action = array(
            [
                uint(0),
                _prev(rng.choice([None, 5, 7])),
                cmap([(uint(17), uint(rng.randint(1000, 5000)))]),
                bstr(gh),
            ]
        )
    else:
        who = rng.choice(["s1", "s2"])
        action = array(
            [uint(2), cmap([(bstr(reward_account(who)), uint(rng.randint(1, 10**8)))]), bstr(gh)]
        )
    return _prop_tx(rng, ctx, [_proposal(rng, ctx, action)])
