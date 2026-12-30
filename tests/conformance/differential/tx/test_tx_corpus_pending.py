"""Generator version 3 of the M7.4.21 gate corpus, before its freeze (module m7.4.21d).

The conformance audit's G2 and G7 rows have no Haskell answer yet: an unsigned tag-7
registration, unsigned committee, DRep and SPO voters and a pool owner who does not
sign (``getConwayWitsVKeyNeeded``, Conway UTxO.hs:177-196, TxCert.hs:832-850, Shelley
UTxO.hs:205-250); ``MissingRequiredDatums`` and ``UnspendableUTxONoDatumHash`` (Alonzo
Rules/Utxow.hs:241-242, UTxO.hs:256-279, CIP-69's V3 exemption);
``MalformedReferenceScripts`` (Babbage Rules/Utxow.hs:262-291); Plutus scripts in the
auxiliary data (``validateAlonzoTxAuxData``, Alonzo TxAuxData.hs:362-373, through Shelley
Rules/Utxow.hs:453); the withdrawing and proposing purposes (Conway UTxO.hs:62-100).
:mod:`vibe.tools.conformance.tx_corpus_gen` builds their kinds (``since=3``) and
``tests/conformance/differential/tx/corpus/pending/`` holds the oracle's input: the new
rows without a verdict, and a manifest. Nothing here states what Haskell will answer:
the verdicts come from the freeze (``python -m vibe.tools.conformance.tx_corpus
--freeze`` with the pinned image), after which test_tx_corpus.py and
test_tx_corpus_consensus.py judge every new case like the others and ``pending/`` is
gone.

These tests pin what the bytes are (each kind's name says what its bytes do), that they
regenerate from the seed, and that the freeze's Haskell side judges each case on the
state it names.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.conformance import tx_corpus
from vibe.tools.conformance import tx_corpus_gen as g
from vibe.tools.conformance.mutations import Item, encode, parse

pytestmark = pytest.mark.conformance

FIELDS = {"n", "family", "cls", "kind", "index", "base_n", "cbor"}
NEW = {k: v for k, v in g.KINDS.items() if v.since == 3}


@pytest.fixture(autouse=True, scope="module")
def _release() -> Iterator[None]:
    yield
    tx_corpus.load_cases.cache_clear()


@pytest.fixture(scope="module")
def ctx() -> g.Ctx:
    return tx_corpus.context()


def _pending() -> list[dict[str, Any]]:
    return [
        json.loads(x) for x in gzip.decompress(tx_corpus.PENDING_CASES.read_bytes()).splitlines()
    ]


def _manifest() -> dict[str, Any]:
    return json.loads(tx_corpus.PENDING_MANIFEST.read_text())


pending_only = pytest.mark.skipif(
    not tx_corpus.PENDING.exists(), reason="version 3 is frozen: pending/ is gone"
)


# --- the pending input -------------------------------------------------------------------


def test_pending_exists_exactly_while_the_corpus_is_older_than_the_generator() -> None:
    assert tx_corpus.PENDING.exists() == (tx_corpus.frozen_version() < g.GENERATOR_VERSION)
    assert tx_corpus.frozen_version() in (g.GENERATOR_VERSION, g.GENERATOR_VERSION - 1)


@pending_only
def test_the_pending_files_are_reproducible() -> None:
    """The cases file is the reproducible gzip of its rows, the manifest the generator's
    for those rows (``--check-pending`` compares both with a fresh build in one go; the
    rows themselves are rebuilt per kind below).
    """
    raw = tx_corpus.PENDING_CASES.read_bytes()
    rows = _pending()
    assert tx_corpus.gz(tx_corpus.jsonl(rows)) == raw
    assert tx_corpus.pending_manifest(rows, raw) == tx_corpus.PENDING_MANIFEST.read_bytes()


@pending_only
@pytest.mark.parametrize("kind", ["setup_v3", *NEW])
def test_the_pending_rows_regenerate_from_the_seed(kind: str, ctx: g.Ctx) -> None:
    """Same seed, same bytes (Antithesis determinism), kind by kind."""
    rows = [r for r in _pending() if r["kind"] == kind]
    assert rows
    for r in rows:
        if r["family"] == tx_corpus.SETUP_FAMILY:
            assert g.setup_tx(ctx).hex() == r["cbor"]
        else:
            assert g.build_case(r["kind"], r["index"], ctx).hex() == r["cbor"], r["n"]


@pending_only
def test_pending_rows_carry_no_verdict_and_follow_the_frozen_rows() -> None:
    rows = _pending()
    n0 = len(tx_corpus.load_cases())
    assert [r["n"] for r in rows] == list(range(n0, n0 + len(rows)))
    for r in rows:
        assert set(r) in (FIELDS, FIELDS | {"state"}), r["n"]
        assert r.get("state") in (None, "setup")
    assert [r["kind"] for r in rows if r["family"] == tx_corpus.SETUP_FAMILY] == ["setup_v3"]
    assert rows[0]["family"] == tx_corpus.SETUP_FAMILY  # before every version-3 kind
    per_kind = {k: sum(1 for r in rows if r["kind"] == k) for k in NEW}
    assert per_kind == {k: v.count for k, v in NEW.items()}
    for r in rows[1:]:
        assert r["family"] == "generated" and r["base_n"] is None
        assert r.get("state") == NEW[r["kind"]].state, r["n"]


@pending_only
def test_the_manifest_names_the_kinds_the_setup_and_the_unchanged_states(ctx: g.Ctx) -> None:
    m = _manifest()
    assert (m["frozen_version"], m["generator_version"]) == (2, 3)
    assert m["seed"] == g.SEED
    assert m["kinds"] == {
        k: {"cls": v.cls, "count": v.count, "state": v.state, "note": v.note}
        for k, v in NEW.items()
    }
    (setup,) = m["setup"]
    assert setup["txid"] == g.setup_txid(ctx).hex()
    # The ticked states the version-3 cases start from are the frozen ones.
    frozen = json.loads(tx_corpus.META.read_text())["states"]
    for pv in tx_corpus.PVS:
        assert m["states"][f"pv{pv}"]["pre_nes_sha256"] == frozen[f"pv{pv}"]["pre_nes_sha256"]
    assert m["freeze"]["image"] == tx_corpus.FREEZE_IMAGE
    assert m["freeze"]["commands"][0].startswith(
        "python -m vibe.tools.conformance.tx_corpus --freeze --image "
    )


def test_version_2_is_the_frozen_kinds() -> None:
    assert len(NEW) >= 20
    assert all(v.since == 2 for k, v in g.kinds_at(2).items())
    assert list(g.kinds_at(3)) == list(g.KINDS)
    assert list(g.KINDS)[-len(NEW) :] == list(NEW)  # appended after every version-2 kind


# --- what the bytes are --------------------------------------------------------------------


def _version_3_rows() -> list[dict[str, Any]]:
    """The version-3 rows: ``pending/`` before the freeze, the frozen corpus after it
    (their bytes are the generator's: the regeneration tests here and in test_tx_corpus.py).
    """
    if tx_corpus.PENDING.exists():
        return _pending()
    return [
        r
        for r in tx_corpus.load_cases()
        if r["kind"] in NEW or r["family"] == tx_corpus.SETUP_FAMILY
    ]


_BY_KIND: dict[tuple[str, int], str] = {}


def _tx(kind: str, i: int, ctx: g.Ctx) -> Item:
    if not _BY_KIND:
        _BY_KIND.update({(r["kind"], r["index"]): r["cbor"] for r in _version_3_rows()})
    return parse(bytes.fromhex(_BY_KIND[(kind, i)]))


def _field(m: Item, key: int) -> Item | None:
    return next((v for k, v in m.pairs() if k.major == 0 and k.arg == key), None)


def _items(x: Item) -> list[Item]:
    return list((x.children[0] if x.major == 6 else x).children)


def _signers(top: Item) -> set[bytes]:
    vk = _field(top.children[1], 0)
    return set() if vk is None else {g._b2b(w.children[0].payload, 28) for w in _items(vk)}


def _voters(top: Item) -> list[bytes]:
    vp = _field(top.children[0], 19)
    assert vp is not None
    return [k.children[1].payload for k, _ in vp.pairs()]


@pytest.mark.parametrize("kind", ["vote_drep_unsigned", "vote_cc_unsigned", "vote_spo_unsigned"])
def test_an_unsigned_voter_has_no_witness(kind: str, ctx: g.Ctx) -> None:
    for i in range(NEW[kind].count):
        top = _tx(kind, i, ctx)
        (voter,) = _voters(top)
        assert voter not in _signers(top), i


def test_one_or_two_of_three_voters_sign_none_else(ctx: g.Ctx) -> None:
    for i in range(NEW["vote_many_one_unsigned"].count):
        top = _tx("vote_many_one_unsigned", i, ctx)
        voters = set(_voters(top))
        assert {g.kh(n) for n in ("d1", "h1", "p1")} == voters
        assert 1 <= len(voters - _signers(top)) <= 2, i


def test_an_unsigned_tag_7_registration(ctx: g.Ctx) -> None:
    for i in range(NEW["reg_deposit_unsigned"].count):
        top = _tx("reg_deposit_unsigned", i, ctx)
        (cert,) = _items(_field(top.children[0], 4))  # type: ignore[arg-type]
        assert cert.children[0].arg == 7 and cert.children[2].arg == ctx.key_deposit
        assert cert.children[1].children[0].arg == 0  # a key credential
        assert cert.children[1].children[1].payload not in _signers(top), i


def test_a_pool_owner_who_does_not_sign(ctx: g.Ctx) -> None:
    for i in range(NEW["pool_reg_owner_unsigned"].count):
        top = _tx("pool_reg_owner_unsigned", i, ctx)
        (cert,) = _items(_field(top.children[0], 4))  # type: ignore[arg-type]
        assert cert.children[0].arg == 3
        operator = cert.children[1].payload
        owners = [o.payload for o in _items(cert.children[7])]
        signed = _signers(top)
        assert operator in owners and operator in signed
        assert len([o for o in owners if o not in signed]) == 1, i


def _spends_setup(top: Item, ctx: g.Ctx) -> list[int]:
    sid = g.setup_txid(ctx)
    ins = _items(_field(top.children[0], 0))  # type: ignore[arg-type]
    keys = [(x.children[0].payload, x.children[1].arg) for x in ins]
    assert keys == sorted(keys)  # Ord TxIn: the redeemer index is a position in this order
    return [ix for txid, ix in keys if txid == sid]


@pytest.mark.parametrize(
    ("kind", "langs", "datum", "witness_datum"),
    [
        ("plutus_datum_supplied", {1, 2, 3}, True, True),
        ("plutus_datum_missing", {1, 2, 3}, True, False),
        ("plutus_no_datum_v1v2", {1, 2}, False, False),
        ("plutus_no_datum_v3", {3}, False, False),
    ],
)
def test_the_datum_kinds_spend_the_setup_outputs_they_name(
    kind: str, langs: set[int], datum: bool, witness_datum: bool, ctx: g.Ctx
) -> None:
    assert NEW[kind].state == "setup"
    seen = set()
    for i in range(NEW[kind].count):
        top = _tx(kind, i, ctx)
        (ix,) = _spends_setup(top, ctx)
        lang, dh = g.SETUP_OUTPUTS[ix]
        seen.add(lang)
        assert (dh is not None) == datum
        wits = top.children[1]
        assert (_field(wits, 4) is not None) == witness_datum
        script_key = {1: 3, 2: 6, 3: 7}[lang]
        (script,) = _items(_field(wits, script_key))  # type: ignore[arg-type]
        assert g.script_hash(script.payload, lang) == g._lang_hash(lang)
        (rdm,) = _field(wits, 5).pairs()  # type: ignore[union-attr]
        sid = g.setup_txid(ctx)
        ins = _items(_field(top.children[0], 0))  # type: ignore[arg-type]
        assert [x.children[0].payload == sid for x in ins].index(True) == rdm[0].children[1].arg
    assert seen == langs


def test_the_setup_transaction(ctx: g.Ctx) -> None:
    top = parse(g.setup_tx(ctx))
    body = top.children[0]
    outs = _items(_field(body, 1))  # type: ignore[arg-type]
    for (lang, dh), o in zip(g.SETUP_OUTPUTS, outs, strict=False):
        assert o.children[0].payload == g.script_enterprise(g._lang_hash(lang))
        assert (o.children[2].payload if len(o.children) > 2 else None) == dh
    assert len(outs) == len(g.SETUP_OUTPUTS) + 1  # and the change
    certs = _items(_field(body, 4))  # type: ignore[arg-type]
    assert [
        (c.children[0].arg, c.children[1].children[0].arg, c.children[1].children[1].payload)
        for c in certs
    ] == [(0, 1, h) for h in g.SCRIPT_ACCOUNTS.values()]
    ins = [x.children[1].arg for x in _items(_field(body, 0))]  # type: ignore[arg-type]
    assert ins == list(g.SETUP_INPUTS)
    assert _signers(top) == {g.kh(g.PLANTED[i].owner) for i in g.SETUP_INPUTS}  # type: ignore[arg-type]
    assert g.setup_txid(ctx) == g._b2b(encode(body), 32)


def _withdrawals(top: Item) -> list[bytes]:
    return [k.payload for k, _ in _field(top.children[0], 5).pairs()]  # type: ignore[union-attr]


@pytest.mark.parametrize("kind", ["wd_script_plutus", "wd_script_plutus_wire_index"])
def test_the_plutus_withdrawal_redeemer_index(kind: str, ctx: g.Ctx) -> None:
    """The redeemer points at the PlutusV3 account's index under ``Ord AccountAddress``
    (script credentials first, Credential.hs:98-101), or, for the wire-index kind, at its
    position in the body's map, which always differs from it there.
    """
    acct = g.script_reward_account(g.PLUTUS_V3_HASH)
    for i in range(NEW[kind].count):
        top = _tx(kind, i, ctx)
        wire = _withdrawals(top)
        assert wire == sorted(wire)
        haskell = sorted(wire, key=g._ord_account)
        (rdm,) = _field(top.children[1], 5).pairs()  # type: ignore[union-attr]
        assert rdm[0].children[0].arg == 3  # the rewarding (withdrawing) purpose
        want = wire.index(acct) if kind.endswith("wire_index") else haskell.index(acct)
        assert rdm[0].children[1].arg == want, i
        if kind.endswith("wire_index"):
            assert wire.index(acct) != haskell.index(acct), i


def test_the_native_withdrawal_kinds(ctx: g.Ctx) -> None:
    acct = g.script_reward_account(g.NATIVE_W_HASH)
    for kind, has_script in (("wd_script_native", True), ("wd_script_native_missing", False)):
        for i in range(NEW[kind].count):
            top = _tx(kind, i, ctx)
            assert acct in _withdrawals(top)
            natives = _field(top.children[1], 1)
            assert (
                natives is not None and any(encode(s) == g.NATIVE_W for s in _items(natives))
            ) == has_script


def test_the_guardrails_policy_without_its_script(ctx: g.Ctx) -> None:
    gh, _ = g._guard()
    for i in range(NEW["prop_guard_script_missing"].count):
        top = _tx("prop_guard_script_missing", i, ctx)
        (prop,) = _items(_field(top.children[0], 20))  # type: ignore[arg-type]
        assert prop.children[2].children[-1].payload == gh
        assert _field(top.children[1], 1) is None


def _scripts_in(top: Item, kind: str) -> list[tuple[int, bytes]]:
    """The (language, ``PlutusBinary``) of the kind's reference or auxiliary-data script."""
    if kind.startswith("md_"):
        aux = top.children[3]
        assert aux.major == 6 and aux.arg == 259
        return [
            ({2: 1, 3: 2, 4: 3}[k.arg], s.payload)
            for k, v in aux.children[0].pairs()
            if k.arg in (2, 3, 4)
            for s in v.children
        ]
    found = []
    outs = _items(_field(top.children[0], 1))  # type: ignore[arg-type]
    ret = _field(top.children[0], 16)
    for o in outs + ([ret] if ret is not None else []):
        if o.major == 5 and (ref := _field(o, 3)) is not None:
            inner = parse(ref.children[0].payload)
            found.append((inner.children[0].arg, inner.children[1].payload))
    return found


@pytest.mark.parametrize(
    ("kind", "allowed"),
    [
        ("out_ref_script_plutus", "ok"),
        ("md_plutus_ok", "ok"),
        ("out_ref_script_malformed", "malformed"),
        ("coll_return_ref_script_malformed", "malformed"),
        ("md_plutus_malformed", "malformed"),
        ("out_ref_script_pv11", "pv11"),
        ("md_plutus_pv11", "pv11"),
        ("out_ref_script_edge", "edge"),
        ("md_plutus_edge", "edge"),
    ],
)
def test_the_script_kinds_carry_the_scripts_they_name(kind: str, allowed: str, ctx: g.Ctx) -> None:
    langs = set()
    for i in range(NEW[kind].count):
        top = _tx(kind, i, ctx)
        ((lang, binary),) = _scripts_in(top, kind)
        langs.add(lang)
        want = {
            "ok": {g.plutus_by_lang(lang)},
            "malformed": {g.malformed_plutus(v) for v in g.MALFORMED_VARIANTS},
            "pv11": {g.pv11_plutus(lang)},
            "edge": {g.edge_plutus(lang, v) for v in g.EDGE_VARIANTS[lang]},
        }[allowed]
        assert binary in want, (i, lang, binary.hex())
    assert langs == {1, 2, 3}


# --- the flat programs, against the uplc fork's own encoder --------------------------------


def test_the_flat_writer_is_plutus_cores_encoding() -> None:
    """``flat_program`` gives the uplc fork's ``flatten`` bytes (Haskell's canonical flat),
    and the corpus's existing PlutusV3 script.
    """
    from uplc.tools import flatten
    from uplc.tools import parse as uplc_parse

    def wrapped(src: str) -> bytes:
        return flatten(uplc_parse(src))

    assert g.PLUTUS_V3 == g.plutus_binary(g.flat_program((1, 0, 0), g._LAM + g._UNIT))
    assert g.PLUTUS_V3 == wrapped("(program 1.0.0 (lam a (con unit ())))")
    assert g.PLUTUS_LEGACY_SPEND == wrapped(
        "(program 1.0.0 (lam a (lam b (lam c (con unit ())))))"
    )
    names = {1: "serialiseData", 2: "keccak_256", 3: "expModInteger"}
    for lang, name in names.items():
        assert g.pv11_plutus(lang) == wrapped(f"(program 1.0.0 (builtin {name}))"), lang
    assert g.edge_plutus(1, "version_1_1_0") == wrapped(
        "(program 1.1.0 (lam a (lam b (lam c (con unit ())))))"
    )
    assert g.edge_plutus(3, "version_1_2_0") == wrapped("(program 1.2.0 (lam a (con unit ())))")


def test_the_malformed_bytes_are_no_flat_program() -> None:
    """Structurally (not a verdict): the term tag 15 is no term, the cut binary has no
    filler, the empty binary is no CBOR, tag 127 is no ``DefaultFun``.
    """
    bad = {v: g.malformed_plutus(v) for v in g.MALFORMED_VARIANTS}
    assert bad["bad_term_tag"] == bytes.fromhex("44010000f1")
    assert bad["truncated"] == g.plutus_binary(g.PLUTUS_V3[1:-1])
    assert bad["empty"] == b""
    assert bad["unknown_builtin"] == g.plutus_binary(bytes.fromhex("0100007fe1"))
    assert g.edge_plutus(2, "cbor_remainder") == g.PLUTUS_LEGACY_SPEND + b"\x00"


# --- the freeze's Haskell side judges each case on its state --------------------------------


class _StubOracle:
    """Records which state each ``apply_tx`` names; accepts everything."""

    def __init__(self, refuse_setup: bool = False) -> None:
        self.next = 100
        self.applied: list[tuple[str, int]] = []
        self.refuse_setup = refuse_setup
        self.setup_cbor = "05"
        self.left: dict[str, int] = {}

    def _new(self) -> str:
        self.next += 1
        return str(self.next)

    def load_snapshot(self, path: str, config: str) -> str:
        return "1"

    def tick(self, s: str) -> str:
        return "2"

    def digests_detailed(self, s: str, nes: bool) -> dict[str, str]:
        return {"nes_cbor": "a0"}

    def apply_tx_detailed(self, state: str, cbor: bytes) -> Any:
        from vibe.tools.oracle.ledger import ApplyTxAnswer

        self.applied.append((cbor.hex(), int(state)))
        if self.refuse_setup and cbor.hex() == self.setup_cbor:
            return ApplyTxAnswer(False, None, None, "applyTx", "x", "refused", b"\x81\x82\x06")
        new = self._new()
        self.left[cbor.hex()] = int(new)
        return ApplyTxAnswer(True, b"\x00" * 32, new, None, None, None, None)

    def request_many(self, reqs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for r in reqs:
            if r["op"] == "apply_tx":
                self.applied.append((r["cbor"], r["state"]))
                out.append({"accepted": True, "txid": "00" * 32, "state": self._new()})
            elif r["op"] == "digests":
                out.append({"nes_cbor": "a0"})
            else:
                out.append({})
        return out


def _rows() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    add = tx_corpus._row_adder(rows, 0)
    add("corpus", "corpus", "corpus_x", 0, 0, b"\x01")
    add("corpus", "corpus", "corpus_x", 1, 1, b"\x02")
    add("corpus_mutation", "c", "mut_x", 0, 1, b"\x03")
    add("generated", "inputs", "in_valid", 0, None, b"\x04")
    add(tx_corpus.SETUP_FAMILY, tx_corpus.SETUP_FAMILY, "setup_v3", 0, None, b"\x05")
    add("generated", "datums", "plutus_datum_missing", 0, None, b"\x06", "setup")
    return rows


def test_the_haskell_side_judges_each_case_on_its_state() -> None:
    rows = _rows()
    oracle = _StubOracle()
    verdicts, _ = tx_corpus.judge(oracle, Path("."), rows, {r["n"]: None for r in rows})
    on = dict(oracle.applied)
    assert on["01"] == 2  # the first corpus row: the tick
    assert on["03"] == on["02"]  # a mutation: the state before its base
    assert on["04"] == 2  # a version-2 kind: the tick
    assert on["05"] == 2  # the setup transaction: the tick, not the threaded corpus
    assert on["06"] == oracle.left["05"]  # a setup-state kind: the state the setup left
    assert [v["n"] for v in verdicts] == [r["n"] for r in rows]
    assert tx_corpus.state_key(rows[5]) == "setup" and tx_corpus.state_key(rows[2]) == 1
    assert tx_corpus.state_key(rows[3]) is None


def test_a_refused_setup_transaction_stops_the_freeze() -> None:
    rows = _rows()
    oracle = _StubOracle(refuse_setup=True)
    with pytest.raises(ValueError, match="setup transaction"):
        tx_corpus.judge(oracle, Path("."), rows, {r["n"]: None for r in rows})
