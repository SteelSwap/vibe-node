"""The Conway PParams, PParamsUpdate and governance vote-map encoders against Haskell.

``../golden/encode.oracle.jsonl`` is the 11.2.4 ledger oracle's ``serialize'
version`` of values it built itself (infra/ledger-oracle, op ``encode``;
module m7.0.10b; cardano-ledger-binary 1.10.1.0,
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding.hs:56-57).
``tests/ledger/core/test_encode_oracle.py`` checks the file's own invariants
and ``BlocksMade``; this file checks the rows it left to the Conway PParams
(m7.4.2) and governance (m7.4.3) codecs, whose encoders VNODE-625 moved onto
the binary ``Encoder``:

* ``pparams``: ``encodeListLen 31`` and the ``eraPParams`` fields
  (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/PParams.hs:204-209);
  the value comes as Haskell's own CBOR (``value_cbor``) and as its ``toJSON``;
* ``pparams_update``: ``encodeMapLen`` of the set fields, definite at any size
  (Core/PParams.hs:250-262);
* ``committee_votes`` / ``drep_votes``: ``Map (Credential _) Vote`` with
  ``encodeMap`` (Encoding/Encoder.hs:444-456): keys in the derived ``Ord
  Credential``, definite up to 23 entries and indefinite above.

The PParams rows are checked both ways: vibe's encoder of the value equals
Haskell's bytes, and vibe decodes Haskell's bytes back to the same value. So are
the vote maps, whose keys decode through ``decode_credential`` (m7.1.4).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full, decode_map
from vibe.cardano.core_types import Credential
from vibe.cardano.ledger.core import _aeson
from vibe.cardano.ledger.core.credential import (
    cred_ord,
    decode_credential,
    key_hash_obj,
    script_hash_obj,
)
from vibe.cardano.ledger.eras.conway.governance import _wire as w
from vibe.cardano.ledger.eras.conway.governance.procedures import Vote
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams, PParamsUpdate

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parents[1] / "golden" / "encode.oracle.jsonl"
_TEXT = VECTORS.read_text().splitlines()
# The rows parsed twice: with aeson's semantics (exact numbers) for the JSON
# parsers, and plainly for the hex fields and ids.
ROWS = [json.loads(line) for line in _TEXT if line]
AESON_ROWS = [_aeson.loads(line) for line in _TEXT if line]


def _rows(type_: str) -> list[tuple[dict, dict]]:
    return [(r, a) for r, a in zip(ROWS, AESON_ROWS, strict=True) if r.get("type") == type_]


def _id(pair: tuple[dict, dict]) -> str:
    r = pair[0]
    return f"{r['type']}-v{r['version']}-case{r['case']}"


@pytest.mark.parametrize("pair", _rows("pparams"), ids=_id)
def test_conway_pparams_encode_like_haskell(pair: tuple[dict, dict]) -> None:
    row, arow = pair
    version = int(row["version"])
    want = bytes.fromhex(row["cbor"])
    from_cbor = ConwayPParams.from_cbor(bytes.fromhex(row["value_cbor"]), version)
    assert from_cbor.to_cbor() == want
    assert ConwayPParams.from_json(arow["json"]) == from_cbor
    assert ConwayPParams.from_cbor(want, version) == from_cbor


@pytest.mark.parametrize("pair", _rows("pparams_update"), ids=_id)
def test_pparams_update_encodes_like_haskell(pair: tuple[dict, dict]) -> None:
    row, arow = pair
    version = int(row["version"])
    want = bytes.fromhex(row["cbor"])
    ppu = PParamsUpdate.from_json(arow["value"])
    assert ppu.to_cbor() == want
    assert PParamsUpdate.from_cbor(want, version) == ppu


_VOTES = {"VoteNo": Vote.VOTE_NO, "VoteYes": Vote.VOTE_YES, "Abstain": Vote.ABSTAIN}


def _credential(text: str) -> Credential:
    kind, _, hexs = text.partition("-")
    raw = bytes.fromhex(hexs)
    if kind == "keyHash":
        return key_hash_obj(raw)
    assert kind == "scriptHash", text
    return script_hash_obj(raw)


@pytest.mark.parametrize("pair", _rows("committee_votes") + _rows("drep_votes"), ids=_id)
def test_vote_maps_encode_like_haskell(pair: tuple[dict, dict]) -> None:
    row, _ = pair
    want = bytes.fromhex(row["cbor"])
    votes = {_credential(k): _VOTES[v] for k, v in row["value"].items()}
    assert w.enc_map(votes, w.enc_credential, w.enc_vote, cred_ord) == want
    got = decode_full(
        int(row["version"]),
        "votes",
        lambda d: decode_map(d, decode_credential, w.dec_vote, cred_ord),
        want,
    )
    assert got == votes
    assert list(got) == sorted(votes)  # Haskell's Ord Credential: script hashes first
