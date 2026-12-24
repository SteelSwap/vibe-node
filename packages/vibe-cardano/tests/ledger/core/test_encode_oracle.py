"""vibe's ledger encoders against Haskell's own encodings of constructed values.

``../golden/encode.oracle.jsonl`` is the 11.2.4 ledger oracle's answer
(infra/ledger-oracle, ops ``encode`` and ``update_cost_models``; module
m7.0.10b) for values it built itself from JSON or CBOR and wrote with
``serialize' version`` (cardano-ledger-binary 1.10.1.0,
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding.hs:56-57).
They show what no golden file and no memoised-bytes round trip can: where the
container encoders switch to indefinite length (``encodeMap``/``encodeList``
above 23 entries from version 2, Encoding/Encoder.hs:390-491).
Regenerate with ``python -m vibe.tools.oracle.encode_vectors`` (needs the
pinned oracle image; ``--check`` compares without writing).

Checked here, offline:

* the vectors' own invariants (the threshold the Haskell encoders apply,
  read off the bytes), so the file cannot silently drift;
* ``BlocksMade.to_cbor`` (m7.4.1, on main) equals Haskell's bytes for every
  size and version.

The PParams, PParamsUpdate and vote-map rows are checked against vibe's
encoders in ``tests/ledger/eras/test_conway_encode_oracle.py``; the cost-model
and ``updateCostModels`` rows in ``tests/plutus/test_cost_models_haskell.py``.
The ``voting_procedures`` rows wait for m7.4.3's ``VotingProcedures`` encoder.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.ledger.core.base_types import BlocksMade

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parents[1] / "golden" / "encode.oracle.jsonl"
ROWS = [json.loads(line) for line in VECTORS.read_text().splitlines() if line]


def _rows(type_: str) -> list[dict]:
    return [r for r in ROWS if r.get("type") == type_]


def _map_head(cbor_hex: str) -> tuple[str, int | None]:
    """``("definite", n)`` or ``("indefinite", None)`` for a CBOR map head."""
    b = bytes.fromhex(cbor_hex)
    if b[0] == 0xBF:
        return "indefinite", None
    assert b[0] >> 5 == 5, cbor_hex[:8]
    ai = b[0] & 31
    if ai < 24:
        return "definite", ai
    size = 1 << (ai - 24)
    return "definite", int.from_bytes(b[1 : 1 + size], "big")


def test_vectors_cover_the_threshold() -> None:
    """Every map type has rows on both sides of 23 entries."""
    for t in ("blocks_made", "committee_votes", "drep_votes", "voting_procedures"):
        sizes = {len(r["value"]) for r in _rows(t)}
        assert {23, 24} <= sizes, (t, sorted(sizes))
    assert {r["op"] for r in ROWS} == {"encode", "update_cost_models"}


@pytest.mark.parametrize(
    "row",
    [r for r in ROWS if r.get("type") in ("blocks_made", "committee_votes", "drep_votes")],
    ids=lambda r: f"{r['type']}-v{r['version']}-n{len(r['value'])}",
)
def test_haskell_map_length_rule(row: dict) -> None:
    """``encodeMap``: definite up to 23 entries, indefinite above from version 2."""
    n = len(row["value"])
    kind, count = _map_head(row["cbor"])
    if row["version"] >= 2 and n > 23:
        assert kind == "indefinite"
    else:
        assert (kind, count) == ("definite", n)


def test_pparams_update_is_always_definite() -> None:
    """``PParamsUpdate``'s ``encodeMapLen count`` (Core/PParams.hs:250-262) never switches."""
    for r in _rows("pparams_update"):
        kind, count = _map_head(r["cbor"])
        assert kind == "definite"
        assert count == len(r["json"])


@pytest.mark.parametrize(
    "row", _rows("blocks_made"), ids=lambda r: f"v{r['version']}-n{len(r['value'])}"
)
def test_vibe_blocks_made_encodes_like_haskell(row: dict) -> None:
    """``BlocksMade.to_cbor(version)`` is Haskell's ``serialize' version``."""
    bm = BlocksMade({bytes.fromhex(k): int(v) for k, v in row["value"].items()})
    assert bm.to_cbor(row["version"]).hex() == row["cbor"]


@pytest.mark.parametrize(
    "row", _rows("blocks_made"), ids=lambda r: f"v{r['version']}-n{len(r['value'])}"
)
def test_vibe_blocks_made_decodes_haskell_bytes(row: dict) -> None:
    """``BlocksMade.from_cbor`` reads Haskell's bytes back to the same map."""
    bm = BlocksMade.from_cbor(bytes.fromhex(row["cbor"]), row["version"])
    assert dict(bm.un_blocks_made) == {bytes.fromhex(k): int(v) for k, v in row["value"].items()}
