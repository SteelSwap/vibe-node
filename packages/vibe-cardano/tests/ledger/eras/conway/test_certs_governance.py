"""Conway certificates, votes and proposals decode as Haskell decodes them (m7.1.9).

The decoders under test are ``decode_conway_tx_cert`` (``eras/conway/tx_cert.py``)
and ``decode_voting_procedures`` / ``decode_proposal_procedure`` /
``decode_gov_action`` (``eras/conway/governance/procedures.py``). Haskell
counterparts, cardano-ledger 8af7a3a9: ``DecCBOR (ConwayTxCert era)``
(eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:713-778), the Shelley
delegation and pool decoders (eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:539-567),
``decodeStakePoolParamsFlat`` (libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:731-760)
and the ``Governance/Procedures.hs`` instances (:181-196, 384-392, 447-455, 495-512,
567-580, 935-985).

Evidence:

* ``../../golden/certs_governance.oracle.jsonl``: Haskell's verdict on crafted
  Conway transaction bodies at protocol versions 9, 10 and 11 (written by
  ``python -m vibe.tools.oracle.certs_governance_vectors`` from the pinned 11.2.4
  ledger oracle). vibe's decoders, run on the body's field 4/19/20 at the body's
  version, must give the same verdict, fail at the same byte offset and, but for the
  listed text-only rows, with the same text. The pycardano fork's whole-tx decode
  (the facade's ``Tx``) must give the same verdict on every row too.
* The corpora: every certificate, vote and proposal of the fork's 1500 frozen
  verdicts, of the 500 ``apply_tx`` vectors and of the preview chunks 30380-30382
  decodes and equals what the fork decoded, converted field by field.
* The Conway ``pparams.json`` / ``pparams-update.json`` goldens against the oracle's
  ``serialize'`` of the same JSON.
* Mutation checks: each key branch, broken on purpose, makes the oracle rows fail.

The body's own guards (a supplied field 4/19/20 must be non-empty, the certificate
and proposal ``OSet`` refuses duplicates; Conway TxBody.hs:199-253) belong to the
transaction-body decoder (m7.1.11). The test models them around vibe's element
decoders so the whole field can be compared with Haskell.
"""

from __future__ import annotations

import hashlib
import json
import socket
import struct
from collections.abc import Callable, Iterator
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary import decoder as binary_decoder
from vibe.cardano.binary.decoder import (
    VersionedDecoder,
    decode_set_like_enforce_no_duplicates,
)
from vibe.cardano.binary.decoding import (
    DecoderError,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
    Version,
)
from vibe.cardano.core_types import Tx
from vibe.cardano.ledger.core import _aeson, state_codec
from vibe.cardano.ledger.core.address import decode_account_address
from vibe.cardano.ledger.core.base_types import DnsName, Port, ProtVer, UnitInterval, Url
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state.stake_pool import (
    MultiHostName,
    PoolMetadata,
    SingleHostAddr,
    SingleHostName,
    StakePoolParams,
)
from vibe.cardano.ledger.eras.conway import era as conway_era
from vibe.cardano.ledger.eras.conway import tx_cert as tc
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance import procedures as gp
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams, PParamsUpdate

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[6]
TESTS = Path(__file__).resolve().parents[3]
VECTORS = TESTS / "ledger/golden/certs_governance.oracle.jsonl"
ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines() if line]
DECODE_ROWS = [r for r in ROWS if r["group"] == "decode"]
PPARAMS_ROWS = [r for r in ROWS if r["group"] == "pparams_goldens"]
FORK_VECTORS = REPO / "vendor/pycardano/test/resources/haskell/ledger_oracle/conway_tx_decode.json"
APPLY_TX = REPO / "tests/conformance/vectors/ledger/apply_tx.jsonl"
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
CONWAY_GOLDEN = REPO / "vendor/cardano-ledger/eras/conway/impl/golden"

#: Rows whose verdict and offset match Haskell's but whose ``fail`` text does not.
#: Text-only: recorded in docs/development/milestones.md (held off, S1), not built.
TEXT_ONLY = {
    # textSizeN appends ``show t`` (BaseTypes.hs:645-661); m7.4.1's Url/DnsName decoder.
    "cert 3 pool reg metadata url 129 bytes": "Url text",
    "cert 16 reg drep url 129 bytes": "Url text",
    "proposal new constitution url 129 bytes": "Url text",
    "proposal anchor url 129 bytes": "Url text",
    # ``invalidKey`` names the credential's role (``Credential Staking``); m7.1.4's
    # decode_credential has no role.
    "cert 0 credential tag 2": "Credential invalidKey text",
    # BoundedRatio's ``show`` of the rational (``3 % 2``); m7.4.1's decoder.
    "cert 3 pool reg margin above one": "BoundedRatio text",
    "proposal update committee threshold above one": "BoundedRatio text",
    # decodeProtVer shows ``Version 13``; m7.4.1's decode_prot_ver.
    "proposal hard fork 13": "ProtVer text",
    # ``decodeHash``'s size text; m7.1.1's decode_fixed_sized says "expected N bytes".
    "cert 16 reg drep anchor hash 31 bytes": "decodeHash text",
    "cert 0 key hash 27 bytes": "decodeHash text",
    "votes gov action tx id 31 bytes": "decodeHash text",
    # The SparseKeyed texts of m7.4.2's PParamsUpdate decoder.
    "proposal parameter change duplicate key": "PParamsUpdate text",
    "proposal parameter change unknown key": "PParamsUpdate text",
    "proposal parameter change protocol version key": "PParamsUpdate text",
}

#: What the corpora hold (and the walk reached): transactions the fork decodes as
#: Conway, and the certificates, voters, votes and proposals in them.
FORK_COUNTS = {"txs": 400, "certs": 107, "voters": 18, "votes": 18, "proposals": 62}
APPLY_TX_COUNTS = {"txs": 493, "certs": 0, "voters": 0, "votes": 0, "proposals": 0}
CHUNK_COUNTS = {"txs": 418, "certs": 0, "voters": 0, "votes": 0, "proposals": 0}
GOLDEN_TX_COUNTS = {"txs": 1, "certs": 19, "voters": 3, "votes": 3, "proposals": 7}
#: Refused fork rows whose Haskell failure lies inside field 4, 19 or 20.
REFUSED_IN_FIELDS = 291

GUARDS = {
    4: "TxBody: 'Certificates' must be non-empty when supplied",
    19: "TxBody: 'VotingProcedures' must be non-empty when supplied",
    20: "TxBody: 'ProposalProcedures' must be non-empty when supplied",
}


# --- Haskell's error texts, from vibe's typed errors --------------------------------


def haskell_text(e: DecoderError) -> str:
    """The text cborg's ``DeserialiseFailure`` carries for ``e`` (``cborError``/``fail``).

    ``cborError`` renders the ``DecoderError`` with its ``Buildable`` instance
    (cardano-base cardano-binary FromCBOR.hs).
    """
    if isinstance(e, DecoderErrorDeserialiseFailure):
        return e.message
    if isinstance(e, DecoderErrorCustom):
        return f"An error occured while decoding {e.label}.\nError: {e.message}"
    if isinstance(e, DecoderErrorSizeMismatch):
        return (
            f"Size mismatch when decoding {e.label}.\nExpected {e.expected}, but found {e.actual}."
        )
    return str(e)


def _haskell_message(row_answer: dict) -> str:
    err = row_answer["error"]
    start = err.index("(DeserialiseFailure ")
    inner = err[start + len("(DeserialiseFailure ") : -1]
    _, _, quoted = inner.partition(" ")
    return _aeson.loads(quoted)  # a Haskell ``show`` of a String is a JSON string here


# --- the field around vibe's element decoders (m7.1.11 owns the real one) -----------


def _oset(d: VersionedDecoder, element: Callable[[Any], Any], key: Callable[[Any], Any]) -> list:
    """``decodeOSet`` (cardano-data Data/OSet/Strict.hs:109-110): ``snoc`` keeps the first."""

    def finalize(items: list) -> tuple[int, list]:
        seen: dict[Any, Any] = {}
        for x in items:
            seen.setdefault(key(x), x)
        return len(seen), list(seen.values())

    return decode_set_like_enforce_no_duplicates(d, element, finalize)


def decode_field(d: VersionedDecoder, field: int) -> Any:
    """Field 4/19/20 of a Conway body: vibe's decoder and the body's ``fieldGuarded``."""
    if field == 4:
        value: Any = _oset(d, tc.decode_conway_tx_cert, lambda c: c)
    elif field == 19:
        value = gp.decode_voting_procedures(d)
        if not value.procedures:
            d.fail(GUARDS[19])
        return value
    else:
        value = _oset(d, gp.decode_proposal_procedure, _wire.enc_proposal_procedure)
    if not value:
        d.fail(GUARDS[field])
    return value


def vibe_answer(raw: bytes, start: int, field: int, version: int) -> tuple[bool, Any]:
    """``(True, value)`` or ``(False, (offset, Haskell text))``, offsets into ``raw``."""
    d = VersionedDecoder(raw, Version(version), offset=start)
    try:
        return True, decode_field(d, field)
    except DecoderErrorDeserialiseFailure as e:
        return False, (e.offset, e.message)
    except DecoderError as e:
        return False, (d.offset(), haskell_text(e))


def _row_id(r: dict) -> str:
    return f"{r['name']}-v{r['version']}"


# --- 1. the oracle rows -------------------------------------------------------------


def test_the_vectors_cover_the_brief() -> None:
    names = {r["name"] for r in DECODE_ROWS}
    for must in (
        "cert 19 unknown tag",
        "cert 5 genesis delegation",
        "cert 6 mir",
        "cert 3 pool reg short metadata hash",
        "votes empty",
        "votes empty inner map",
        "proposal update committee empty committee map",
        "proposal parameter change duplicate key",
        "proposal parameter change empty update",
        "cert 16 reg drep url 129 bytes",
        "cert 0 record too long",
        "proposal record too long",
    ):
        assert must in names, must
    assert {r["version"] for r in DECODE_ROWS} == {9, 10, 11}
    assert len(DECODE_ROWS) == 3 * len(names)
    assert set(TEXT_ONLY) <= names


@pytest.mark.parametrize("row", DECODE_ROWS, ids=_row_id)
def test_vibe_decodes_as_haskell(row: dict) -> None:
    """Same verdict, same failure offset, same text (but for ``TEXT_ONLY``)."""
    raw = bytes.fromhex(row["body"])
    ok, got = vibe_answer(raw, row["value_offset"], row["field"], row["version"])
    want = row["txbody"]
    assert ok == want["ok"], (got, want.get("error"))
    if ok:
        return
    offset, text = got
    assert offset == want["offset"], (offset, want["error"])
    same_text = text == _haskell_message(want)
    assert same_text != (row["name"] in TEXT_ONLY), (text, want["error"])


@pytest.mark.parametrize("row", DECODE_ROWS, ids=_row_id)
def test_tx_and_txbody_kinds_agree(row: dict) -> None:
    """The ``tx`` kind refuses the same bytes, one byte later (the tx array head)."""
    a, b = row["txbody"], row["tx"]
    assert a["ok"] == b["ok"]
    if not a["ok"] and _haskell_message(a) != "end of input":
        # (A body that runs out reads on into the tx's next item instead.)
        assert b["offset"] == a["offset"] + 1
        assert _haskell_message(a) == _haskell_message(b)


@pytest.mark.parametrize("row", DECODE_ROWS, ids=_row_id)
def test_the_fork_tx_decode_agrees(row: dict) -> None:
    raw = bytes.fromhex(row["body"])
    tx = b"\x84" + raw + b"\xa0\xf5\xf6"
    if row["tx"]["ok"]:
        decoded = Tx.from_cbor(tx, protocol_version=row["version"])
        ok, value = vibe_answer(raw, row["value_offset"], row["field"], row["version"])
        assert ok
        assert _from_fork_field(decoded, row["field"]) == _field_value(value, row["field"])
    else:
        with pytest.raises(Exception):  # noqa: B017 - any refusal is the fork's verdict
            Tx.from_cbor(tx, protocol_version=row["version"])


# --- 2. the fork's values, converted field by field ---------------------------------


def _anchor(a: Any) -> gp.Anchor | None:
    return None if a is None else gp.Anchor(a.url, bytes(a.data_hash))


def _drep(x: Any) -> tc.DRep:
    kind = x.kind.value
    if kind == 0:
        return tc.DRepKeyHash(bytes(x.credential))
    if kind == 1:
        return tc.DRepScriptHash(bytes(x.credential))
    return tc.DRepAlwaysAbstain() if kind == 2 else tc.DRepAlwaysNoConfidence()


def _cred(c: Any) -> Any:
    return (key_hash_obj if c._CODE == 0 else script_hash_obj)(c._raw)


def _ipv6(text: str) -> IPv6Address:
    # The fork keeps the 16 wire bytes (``inet_pton``); Haskell reads them as four
    # little-endian Word32s, most significant first (DecCBOR.hs:249-261).
    w1, w2, w3, w4 = struct.unpack("<4I", socket.inet_pton(socket.AF_INET6, text))
    return IPv6Address((w1 << 96) | (w2 << 64) | (w3 << 32) | w4)


def _relay(r: Any) -> Any:
    if r._CODE == 2:
        return MultiHostName(DnsName(r.dns_name))
    port = None if r.port is None else Port(r.port)
    if r._CODE == 0:
        ipv4 = None if r.ipv4 is None else IPv4Address(r.ipv4)
        ipv6 = None if r.ipv6 is None else _ipv6(r.ipv6)
        return SingleHostAddr(port, ipv4, ipv6)
    return SingleHostName(port, DnsName(r.dns_name))


def _pool_params(p: Any) -> StakePoolParams:
    md = p.pool_metadata
    return StakePoolParams(
        spp_id=bytes(p.operator),
        spp_vrf=bytes(p.vrf_keyhash),
        spp_bls_key=None,
        spp_pledge=Coin(p.pledge),
        spp_cost=Coin(p.cost),
        spp_margin=UnitInterval.bound_rational(p.margin),
        spp_account_address=decode_account_address(bytes(p.reward_account)),
        spp_owners=frozenset(bytes(o) for o in p.pool_owners),
        spp_relays=tuple(_relay(r) for r in (p.relays or ())),
        spp_metadata=None
        if md is None
        else PoolMetadata(Url(md.url), bytes(md.pool_metadata_hash)),
    )


def from_fork_cert(c: Any) -> tc.ConwayTxCert:
    """The fork's certificate classes (pycardano/certificate.py) as vibe's dataclasses."""
    code = c._CODE
    if code in (0, 1, 2, 7, 8, 9, 10, 11, 12, 13):
        cred = _cred(c.stake_credential)
    if code == 0:
        return tc.ConwayRegCert(cred, None)
    if code == 1:
        return tc.ConwayUnRegCert(cred, None)
    if code == 2:
        return tc.ConwayDelegCert(cred, tc.DelegStake(bytes(c.pool_keyhash)))
    if code == 3:
        return tc.RegPool(_pool_params(c.pool_params))
    if code == 4:
        return tc.RetirePool(bytes(c.pool_keyhash), c.epoch)
    if code == 7:
        return tc.ConwayRegCert(cred, c.coin)
    if code == 8:
        return tc.ConwayUnRegCert(cred, c.coin)
    if code == 9:
        return tc.ConwayDelegCert(cred, tc.DelegVote(_drep(c.drep)))
    if code == 10:
        return tc.ConwayDelegCert(cred, tc.DelegStakeVote(bytes(c.pool_keyhash), _drep(c.drep)))
    if code == 11:
        return tc.ConwayRegDelegCert(cred, tc.DelegStake(bytes(c.pool_keyhash)), c.coin)
    if code == 12:
        return tc.ConwayRegDelegCert(cred, tc.DelegVote(_drep(c.drep)), c.coin)
    if code == 13:
        return tc.ConwayRegDelegCert(
            cred, tc.DelegStakeVote(bytes(c.pool_keyhash), _drep(c.drep)), c.coin
        )
    if code == 14:
        return tc.ConwayAuthCommitteeHotKey(
            _cred(c.committee_cold_credential), _cred(c.committee_hot_credential)
        )
    if code == 15:
        return tc.ConwayResignCommitteeColdKey(
            _cred(c.committee_cold_credential), _anchor(c.anchor)
        )
    if code == 16:
        return tc.ConwayRegDRep(_cred(c.drep_credential), c.coin, _anchor(c.anchor))
    if code == 17:
        return tc.ConwayUnRegDRep(_cred(c.drep_credential), c.coin)
    assert code == 18, code
    return tc.ConwayUpdateDRep(_cred(c.drep_credential), _anchor(c.anchor))


def _gaid(g: Any) -> gp.GovActionId | None:
    return None if g is None else gp.GovActionId(bytes(g.transaction_id), g.gov_action_index)


def _voter(v: Any) -> gp.Voter:
    code, raw = v._CODE, v._raw
    if code in (0, 1):
        return gp.CommitteeVoter((key_hash_obj if code == 0 else script_hash_obj)(raw))
    if code in (2, 3):
        return gp.DRepVoter((key_hash_obj if code == 2 else script_hash_obj)(raw))
    return gp.StakePoolVoter(raw)


def from_fork_votes(vps: Any) -> gp.VotingProcedures:
    return gp.VotingProcedures(
        {
            _voter(voter): {
                _gaid(g): gp.VotingProcedure(gp.Vote(p.vote.value), _anchor(p.anchor))
                for g, p in votes.items()
            }
            for voter, votes in vps.items()
        }
    )


def from_fork_gov_action(a: Any) -> gp.GovAction:
    code = a._CODE
    if code == 0:
        ppu = PParamsUpdate.from_cbor(a.protocol_param_update.to_cbor(), 11)
        return gp.ParameterChange(_gaid(a.gov_action_id), ppu, a.policy_hash)  # type: ignore[arg-type]
    if code == 1:
        pv = a.protocol_version
        return gp.HardForkInitiation(_gaid(a.gov_action_id), ProtVer(pv.major, pv.minor))  # type: ignore[arg-type]
    if code == 2:
        ws = {decode_account_address(bytes(k)): v for k, v in a.withdrawals.items()}
        return gp.TreasuryWithdrawals(ws, a.policy_hash)
    if code == 3:
        return gp.NoConfidence(_gaid(a.gov_action_id))  # type: ignore[arg-type]
    if code == 4:
        return gp.UpdateCommittee(
            _gaid(a.gov_action_id),  # type: ignore[arg-type]
            frozenset(_cred(c) for c in a.committee_cold_credentials),
            {_cred(c): e for c, e in a.committee_expiration.items()},
            UnitInterval.bound_rational(a.quorum),  # type: ignore[arg-type]
        )
    if code == 5:
        c = a.constitution
        return gp.NewConstitution(
            _gaid(a.gov_action_id),  # type: ignore[arg-type]
            gp.Constitution(_anchor(c.anchor), c.script_hash),  # type: ignore[arg-type]
        )
    assert code == 6, code
    return gp.InfoAction()


def from_fork_proposal(p: Any) -> gp.ProposalProcedure:
    return gp.ProposalProcedure(
        p.deposit,
        decode_account_address(bytes(p.reward_account)),
        from_fork_gov_action(p.gov_action),
        _anchor(p.anchor),  # type: ignore[arg-type]
    )


def _from_fork_field(tx: Any, field: int) -> Any:
    body = tx.transaction_body
    if field == 4:
        return [from_fork_cert(c) for c in body.certificates]
    if field == 19:
        return from_fork_votes(body.voting_procedures)
    return [from_fork_proposal(p) for p in body.proposal_procedures]


def _field_value(value: Any, field: int) -> Any:
    return value if field == 19 else list(value)


# --- 3. the corpora -----------------------------------------------------------------


def _fields(body: bytes, version: int) -> dict[int, int]:
    """Offsets of fields 4, 19 and 20 in a body map (definite or indefinite)."""
    d = VersionedDecoder(body, Version(version))
    n = d.decode_map_len_or_indef()
    out: dict[int, int] = {}
    i = 0
    while (n is None and not d.decode_break_or()) or (n is not None and i < n):
        k = d.decode_word()
        if k in (4, 19, 20):
            out[k] = d.offset()
        d.skip_term()
        i += 1
    return out


def _body_of(tx: bytes) -> bytes:
    d = VersionedDecoder(tx, Version(11))
    d.decode_list_len_or_indef()
    start = d.offset()
    d.skip_term()
    return tx[start : d.offset()]


def _require(path: Path) -> Path:
    if not path.exists():
        pytest.fail(f"{path.relative_to(REPO)} is missing: run `git submodule update --init`")
    return path


def _fork_rows() -> list[dict]:
    """The fork's rows decoded as Conway (protocol version 9 or more).

    The rows at version 7 are Babbage transactions, whose certificates are the
    Shelley ``TxCert`` in a plain list (pre-Conway certificates: M7.1.15, VNODE-687).
    """
    rows = json.loads(_require(FORK_VECTORS).read_text())["vectors"]
    return [v for v in rows if v.get("protocol_version", 10) >= 9]


def _fork_txs() -> Iterator[tuple[str, bytes, int]]:
    for v in _fork_rows():
        if v["haskell_ok"] in (True, "True"):
            yield v["name"], bytes.fromhex(v["cbor"]), v.get("protocol_version", 10)


def _apply_txs() -> Iterator[tuple[str, bytes, int]]:
    for line in APPLY_TX.read_text().splitlines():
        r = json.loads(line)
        yield f"apply_tx {r['n']}", bytes.fromhex(r["cbor"]), 10


def _chunk_txs() -> Iterator[tuple[str, bytes, int]]:
    """Each Conway tx of the preview chunks, as ``[body, wits, valid, aux]``."""
    from vibe.cardano.testing.tx_walk import _items, _pairs, _skip, _uint  # CBOR heads

    for chunk in (30380, 30381, 30382):
        data = _require(IMMUTABLE / f"{chunk:05d}.chunk").read_bytes()
        sec = (IMMUTABLE / f"{chunk:05d}.secondary").read_bytes()
        for b, i in enumerate(range(0, len(sec), 56)):
            off = int.from_bytes(sec[i : i + 8])
            if data[off] != 0x82 or data[off + 1] != 7:
                continue
            parts, _ = _items(data, off + 2)
            bodies, _ = _items(data, parts[1])
            wits, _ = _items(data, parts[2])
            aux = {_uint(data, k): data[v : _skip(data, v)] for k, v in _pairs(data, parts[3])}
            invalid = {_uint(data, p) for p in _items(data, parts[4])[0]}
            for t, (body, w) in enumerate(zip(bodies, wits, strict=True)):
                valid = b"\xf4" if t in invalid else b"\xf5"
                raw = (
                    b"\x84"
                    + data[body : _skip(data, body)]
                    + data[w : _skip(data, w)]
                    + valid
                    + aux.get(t, b"\xf6")
                )
                yield f"{chunk}/{b}/{t}", raw, 10


def _check_corpus(txs: Iterator[tuple[str, bytes, int]]) -> dict[str, int]:
    """Walk ``txs``; every field 4/19/20 must decode and equal the fork's, converted."""
    counts = {"txs": 0, "certs": 0, "voters": 0, "votes": 0, "proposals": 0}
    for name, raw, version in txs:
        try:
            tx = Tx.from_cbor(raw, protocol_version=version)
        except Exception:
            continue  # refused before or outside these fields; the verdict rows cover it
        counts["txs"] += 1
        body = _body_of(raw)
        for field, start in _fields(body, version).items():
            ok, value = vibe_answer(body, start, field, version)
            assert ok, (name, field, value)
            assert _field_value(value, field) == _from_fork_field(tx, field), (name, field)
            if field == 4:
                counts["certs"] += len(value)
            elif field == 19:
                counts["voters"] += len(value.procedures)
                counts["votes"] += sum(len(m) for m in value.procedures.values())
            else:
                counts["proposals"] += len(value)
    return counts


def test_the_fork_vectors_decode_and_equal_the_fork() -> None:
    counts = _check_corpus(_fork_txs())
    assert counts == FORK_COUNTS, counts


def test_the_apply_tx_vectors_decode_and_equal_the_fork() -> None:
    counts = _check_corpus(_apply_txs())
    assert counts == APPLY_TX_COUNTS, counts


def test_the_preview_chunks_decode_and_equal_the_fork() -> None:
    counts = _check_corpus(_chunk_txs())
    assert counts == CHUNK_COUNTS, counts


def test_the_conway_golden_tx_decodes_and_equals_the_fork() -> None:
    """cardano-ledger's Conway golden transaction (eras/conway/impl/golden/tx.cbor)."""
    raw = _require(CONWAY_GOLDEN / "tx.cbor").read_bytes()
    counts = _check_corpus(iter([("golden tx.cbor", raw, 9)]))
    assert counts == GOLDEN_TX_COUNTS, counts


def test_the_fork_vector_refusals_inside_these_fields_fail_where_haskell_fails() -> None:
    """A refused fork row whose Haskell failure lies in field 4/19/20 fails there in vibe."""
    checked = 0
    for v in _fork_rows():
        if v["haskell_ok"] in (True, "True"):
            continue
        err = v.get("haskell_error") or ""
        prefix = 'DecoderErrorDeserialiseFailure "Tx" (DeserialiseFailure '
        if not err.startswith(prefix):
            continue
        offset = int(err[len(prefix) :].split(" ", 1)[0])
        raw = bytes.fromhex(v["cbor"])
        version = v.get("protocol_version", 10)
        try:
            body = _body_of(raw)
            fields = _fields(body, version)
        except DecoderError:
            continue
        ends = {}
        for f, s in fields.items():
            d = VersionedDecoder(body, Version(version), offset=s)
            d.skip_term()
            ends[f] = d.offset()
        for f, s in fields.items():
            # Haskell's offset counts the tx array head (1 byte for these rows).
            if s <= offset - 1 <= ends[f]:
                ok, got = vibe_answer(body, s, f, version)
                assert not ok, (v["name"], got)
                assert got[0] == offset - 1, (v["name"], got, err)
                checked += 1
    assert checked == REFUSED_IN_FIELDS, checked


# --- 4. the PParams goldens against the oracle's encode -----------------------------


@pytest.mark.parametrize("row", PPARAMS_ROWS, ids=lambda r: f"{r['name']}-v{r['version']}")
def test_pparams_goldens_encode_like_haskell(row: dict) -> None:
    golden = _aeson.loads(_require(CONWAY_GOLDEN / row["name"]).read_text())
    cls = ConwayPParams if row["type"] == "pparams" else PParamsUpdate
    value = cls.from_json(golden)
    want = bytes.fromhex(row["cbor"])
    assert value.to_cbor() == want
    assert cls.from_cbor(want, row["version"]) == value


# --- 5. mutation checks: each key branch, broken, is caught by the oracle rows --------


def _disagreements() -> list[str]:
    bad = []
    for row in DECODE_ROWS:
        raw = bytes.fromhex(row["body"])
        ok, got = vibe_answer(raw, row["value_offset"], row["field"], row["version"])
        want = row["txbody"]
        if ok != want["ok"]:
            bad.append(row["name"])
        elif not ok and (
            got[0] != want["offset"]
            or (row["name"] not in TEXT_ONLY and got[1] != _haskell_message(want))
        ):
            bad.append(row["name"])
    return bad


def test_unmutated_decoders_agree_on_every_row() -> None:
    assert _disagreements() == []


def _no_size_check(d: Any, name: str, dec: Callable) -> Any:
    return binary_decoder.decode_list_like(
        d, name, lambda d: dec(d, d.decode_word()), lambda *_: None
    )[1]


def _anchor_without_url_bound(d: Any) -> gp.Anchor:
    def body(d: Any) -> gp.Anchor:
        return gp.Anchor(d.decode_string(), _wire.dec_safe_hash(d))  # type: ignore[arg-type]

    return _wire.rec_d_below_12(d, "Anchor", 2, body)


def _metadata_hash_32(d: Any) -> PoolMetadata:
    def body(d: Any) -> PoolMetadata:
        return PoolMetadata(state_codec.dec_url(d), d.decode_fixed_sized(32))

    return binary_decoder.decode_record_named(d, "PoolMetadata", lambda _m: 2, body)


def _lenient_map(d: Any, dk: Callable, dv: Callable, key: Callable | None = None) -> dict:
    n = d.decode_map_len_or_indef()
    out: dict = {}
    for _ in range(n or 0):
        k = dk(d)
        out[k] = dv(d, k)
    return out


def _drep_tag_4_is_abstain(d: Any) -> tc.DRep:
    def by_tag(d: Any, t: int) -> tuple[int, tc.DRep]:
        if t == 0:
            return 2, tc.DRepKeyHash(_wire.dec_key_hash(d))
        if t == 1:
            return 2, tc.DRepScriptHash(_wire.dec_script_hash(d))
        if t in (2, 4):
            return (1 if t == 2 else 2), tc.DRepAlwaysAbstain()
        return 1, tc.DRepAlwaysNoConfidence()

    return binary_decoder.decode_record_sum(d, "DRep", by_tag)


def _pool_script_voters_allowed(d: Any) -> gp.Voter:
    def by_tag(d: Any, t: int) -> tuple[int, gp.Voter]:
        h = _wire.dec_key_hash(d)
        if t in (0, 1):
            return 2, gp.CommitteeVoter((key_hash_obj if t == 0 else script_hash_obj)(h))
        if t in (2, 3):
            return 2, gp.DRepVoter((key_hash_obj if t == 2 else script_hash_obj)(h))
        return 2, gp.StakePoolVoter(h)  # tag 5 read as a pool key hash

    return binary_decoder.decode_record_sum(d, "Voter", by_tag)


class _TruthyMap(dict):
    """A map that is never empty to ``if not sub``: drops the inner-vote-map check."""

    def __bool__(self) -> bool:
        return True


_decode_map = binary_decoder.decode_map


def _maps_never_empty(*args: Any, **kwargs: Any) -> dict:
    return _TruthyMap(_decode_map(*args, **kwargs))


MUTANTS = {
    "record sums without the size check": (
        (binary_decoder, "decode_record_sum", _no_size_check),
        {"cert 0 record too long", "cert 7 record too long", "votes voter record too long"},
    ),
    "anchors without the 128-byte Url bound": (
        (_wire, "dec_anchor", _anchor_without_url_bound),
        {"cert 16 reg drep url 129 bytes", "proposal anchor url 129 bytes"},
    ),
    "a 32-byte pool metadata hash": (
        (state_codec, "dec_pool_metadata", _metadata_hash_32),
        {"cert 3 pool reg short metadata hash", "cert 3 pool reg empty metadata hash"},
    ),
    "voter maps that keep duplicates": (
        (binary_decoder, "decode_map_by_key", _lenient_map),
        {"votes duplicate voter", "votes duplicate gov action id"},
    ),
    "DRep tag 4 read as abstain": (
        (_wire, "dec_drep", _drep_tag_4_is_abstain),
        {"cert 9 drep tag 4"},
    ),
    "pool script voters allowed": (
        (gp, "decode_voter", _pool_script_voters_allowed),
        {"votes voter tag 5 pool script"},
    ),
    "voters with no votes allowed": (
        (binary_decoder, "decode_map", _maps_never_empty),
        {"votes empty inner map", "votes second voter empty inner map"},
    ),
    "hard forks one major version further": (
        (conway_era, "CONWAY_PROT_VER_HIGH", conway_era.CONWAY_PROT_VER_HIGH + 1),
        {"proposal hard fork 13"},
    ),
}


@pytest.mark.parametrize("mutant", list(MUTANTS))
def test_mutants_are_caught(mutant: str, monkeypatch: pytest.MonkeyPatch) -> None:
    (module, name, replacement), must_fail = MUTANTS[mutant]
    monkeypatch.setattr(module, name, replacement)
    caught = set(_disagreements())
    assert must_fail <= caught, sorted(caught)


# --- 6. round trips through the governance encoders ---------------------------------


def test_gov_actions_round_trip_through_the_wire_encoders() -> None:
    n = 0
    for row in DECODE_ROWS:
        if row["field"] != 20 or not row["txbody"]["ok"]:
            continue
        raw = bytes.fromhex(row["body"])
        _, proposals = vibe_answer(raw, row["value_offset"], 20, row["version"])
        for p in proposals:
            enc = _wire.enc_proposal_procedure(p)
            d = VersionedDecoder(enc, Version(row["version"]))
            assert gp.decode_proposal_procedure(d) == p
            assert d.at_end()
            n += 1
    assert n >= 60


def test_tx_ids_are_untouched() -> None:
    """A guard that the corpus walk reads the body bytes Haskell hashes."""
    name, raw, _ = next(_fork_txs())
    body = _body_of(raw)
    tx = Tx.from_cbor(raw, protocol_version=10)
    assert hashlib.blake2b(body, digest_size=32).digest() == bytes(tx.id), name
