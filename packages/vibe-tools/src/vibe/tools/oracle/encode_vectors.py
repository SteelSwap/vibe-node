"""Freeze Haskell's encodings of constructed values (the oracle's ``encode`` ops).

The goldens and the memoised-bytes oracle only show bytes that already exist.
These vectors show what cardano-ledger 1.23/1.24 *writes* for a value it
built itself, with ``serialize' version`` (cardano-ledger-binary
Encoding.hs:56-57), around the places where the encoding depends on size or
version:

* ``blocks_made``: ``encodeMap`` switches to indefinite length above 23
  entries from version 2 (Encoding/Encoder.hs:397-408, 433-443, ``lengthThreshold``);
* ``pparams`` / ``pparams_update``: the Conway field list
  (Core/PParams.hs:204-209) and the definite map of set fields
  (Core/PParams.hs:250-262), with 1 to 31 fields;
* ``voting_procedures``, ``committee_votes``, ``drep_votes``: the governance
  maps (Conway/Governance/Procedures.hs:431-435, 234-240) around 23 entries;
* ``cost_models``: ``encCBOR . flattenCostModels`` (CostModels.hs:548-549),
  whose parameter lists cross the list threshold too;
* ``update_cost_models``: ``updateCostModels`` precedence
  (CostModels.hs:469-483) for valid, unknown and overlapping languages.

Every row records the request and the oracle's answer; the meta records the
pinned oracle image ID. Usage (needs the pinned image)::

    python -m vibe.tools.oracle.encode_vectors          # write the vectors
    python -m vibe.tools.oracle.encode_vectors --check  # compare with the oracle
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
GOLDEN = REPO / "packages/vibe-cardano/tests/ledger/golden"
OUT = GOLDEN / "encode.oracle.jsonl"
META = GOLDEN / "encode.oracle.meta.json"
#: The snapshot whose protocol parameters seed the pparams cases.
APPLY_TX_META = REPO / "tests/conformance/vectors/ledger/apply_tx.meta.json"

SIZES = (0, 1, 22, 23, 24, 25, 40)
VERSIONS = (1, 2, 9, 10)


def h(tag: str, i: int, n: int = 28) -> str:
    """A deterministic ``n``-byte hash in hex."""
    return hashlib.blake2b(f"{tag}{i}".encode(), digest_size=n).hexdigest()


def cases(pparams_cbor: str) -> list[dict]:
    out: list[dict] = []
    # BlocksMade: Map (KeyHash StakePool) Natural; JSON keys are the hashes.
    for n in SIZES:
        for v in VERSIONS:
            value = {h("pool", i): i * 7 for i in range(n)}
            out.append({"op": "encode", "type": "blocks_made", "version": v, "value": value})
    big = {h("pool", 0): 2**64, h("pool", 1): 2**64 - 1, h("pool", 2): 0}
    out.append({"op": "encode", "type": "blocks_made", "version": 9, "value": big})

    # PParams from the real snapshot, then PParamsUpdate subsets of its fields.
    out.append({"op": "encode", "type": "pparams", "version": 9, "value_cbor": pparams_cbor})
    out.append({"op": "encode", "type": "pparams", "version": 10, "value_cbor": pparams_cbor})

    # Governance maps.
    def votes(n: int, tag: str) -> dict:
        return {f"keyHash-{h(tag, i)}": ["VoteYes", "VoteNo", "Abstain"][i % 3] for i in range(n)}

    for n in (1, 23, 24, 25):
        for v in (9, 10):
            out.append(
                {"op": "encode", "type": "committee_votes", "version": v, "value": votes(n, "cc")}
            )
            out.append(
                {"op": "encode", "type": "drep_votes", "version": v, "value": votes(n, "drep")}
            )
    anchor = {"url": "https://example.com/a", "dataHash": h("anchor", 0, 32)}
    for voters, actions in ((1, 1), (23, 1), (24, 1), (25, 2), (1, 23), (1, 24), (24, 24)):
        value = {}
        for i in range(voters):
            kind = ("committee-keyHash", "drep-scriptHash", "stakepool-keyHash")[i % 3]
            value[f"{kind}-{h('voter', i)}"] = {
                f"{h('gaid', j, 32)}#{j}": {
                    "decision": ["VoteYes", "VoteNo", "Abstain"][(i + j) % 3],
                    "anchor": anchor if (i + j) % 2 else None,
                }
                for j in range(actions)
            }
        out.append({"op": "encode", "type": "voting_procedures", "version": 9, "value": value})

    # Cost models (language number -> parameters), lists around 23 entries.
    for n in (0, 23, 24, 166):
        cm = {"0": list(range(n)), "7": list(range(n))}
        for v in (9, 10):
            out.append(
                {
                    "op": "encode",
                    "type": "cost_models",
                    "version": v,
                    "value_cbor": cbor_of_cost_models(cm),
                }
            )
    return out


def cost_model_cases() -> list[dict]:
    v1 = list(range(166))
    v2 = list(range(175))
    v3 = list(range(297))
    return [
        {"name": "disjoint", "old": {"0": v1}, "update": {"1": v2}},
        {"name": "overlap_valid", "old": {"0": v1, "1": v2}, "update": {"1": [9] * 175}},
        {"name": "unknown_then_valid", "old": {"9": [1, 2]}, "update": {"0": v1}},
        {"name": "update_unknown", "old": {"0": v1, "9": [1]}, "update": {"9": [2, 3]}},
        {"name": "update_overrides_unknown_of_known", "old": {"2": [1]}, "update": {"2": v3}},
        {"name": "short_known_language", "old": {"0": v1}, "update": {"0": [1, 2, 3]}},
        {"name": "empty_update", "old": {"0": v1, "1": v2, "2": v3}, "update": {}},
        {"name": "empty_old", "old": {}, "update": {"0": v1, "200": [5]}},
        {"name": "plutus_v4", "old": {"3": [1, 2]}, "update": {"3": v3}},
    ]


def cbor_of_cost_models(raw: dict[str, list[int]]) -> str:
    """CBOR of ``Map Word8 [Int64]`` with definite lengths, for ``value_cbor``."""

    def head(major: int, n: int) -> bytes:
        if n < 24:
            return bytes([major << 5 | n])
        for ai, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
            if n < 1 << (8 * size):
                return bytes([major << 5 | ai]) + n.to_bytes(size, "big")
        raise ValueError(n)

    out = head(5, len(raw))
    for k in sorted(raw, key=int):
        out += head(0, int(k)) + head(4, len(raw[k]))
        for x in raw[k]:
            out += head(0, x) if x >= 0 else head(1, -1 - x)
    return out.hex()


def run(oracle: SubprocessLedgerOracle) -> list[dict]:
    pparams = json.loads(APPLY_TX_META.read_text())["snapshot_digests"]["pparams_cbor"]
    rows: list[dict] = []
    for c in cases(pparams):
        if "value_cbor" in c:
            a = oracle.encode(c["type"], c["version"], value_cbor=bytes.fromhex(c["value_cbor"]))
        else:
            a = oracle.encode(c["type"], c["version"], value=c["value"])
        rows.append({**c, "cbor": a.cbor.hex(), "json": a.json})
    # PParamsUpdate: the first k fields of the snapshot's parameters, k = 1..31.
    pp_json = next(r["json"] for r in rows if r["type"] == "pparams")
    names = list(pp_json)
    for k in (1, 22, 23, 24, 25, len(names)):
        value = {n: pp_json[n] for n in names[:k]}
        a = oracle.encode("pparams_update", 9, value=value)
        rows.append(
            {
                "op": "encode",
                "type": "pparams_update",
                "version": 9,
                "value": value,
                "cbor": a.cbor.hex(),
                "json": a.json,
            }
        )
    for c in cost_model_cases():
        for v in (9, 10):
            a = oracle.update_cost_models(
                {int(k): x for k, x in c["old"].items()},
                {int(k): x for k, x in c["update"].items()},
                v,
            )
            rows.append(
                {
                    "op": "update_cost_models",
                    "name": c["name"],
                    "version": v,
                    "old": c["old"],
                    "update": c["update"],
                    "result": a["result"],
                    "cbor": a["cbor"],
                }
            )
    for i, r in enumerate(rows):
        r["case"] = i
    return rows


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--check", action="store_true", help="compare with the committed vectors")
    p.add_argument("--image", default=DEFAULT_IMAGE)
    args = p.parse_args(argv)
    with SubprocessLedgerOracle(image=args.image) as oracle:
        rows = run(oracle)
        meta = {
            "oracle": {"image_id": oracle.image_id, "target": oracle.version().get("target")},
            "rows": len(rows),
            "regenerate": "python -m vibe.tools.oracle.encode_vectors",
        }
    text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    if args.check:
        same = OUT.read_text() == text
        print(f"{len(rows)} encodings; " + ("identical" if same else "DIFFERENT"))
        return 0 if same else 1
    require_freezable(meta["oracle"]["image_id"])
    GOLDEN.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    META.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    print(f"{len(rows)} encodings written to {OUT.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
