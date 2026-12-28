"""Freeze Haskell's verdicts on altered ``nesRu`` terms through ``translate_era`` (M7.4.15a).

The golden ``LedgerState_Babbage`` holds an empty ``Pulsing`` update, and no
Haskell golden at the pins holds a ``Complete`` one. This tool replaces the
golden's ``nesRu`` term with each probe below, asks the ledger oracle's
``translate_era`` (infra/ledger-oracle/README.md, "Era translation"), and keeps
Haskell's answer:

* accepted: ``decodeDisk`` read the term at Babbage's version (7) and the
  translated Conway state was written back at version 9, so the answer's
  ``ledger_state_cbor`` holds Haskell's own encoding of the update (sets with
  tag 258, maps and sets in ascending ``Ord``, floats as single precision);
* refused: ``decodeDisk``'s error and its byte offset.

The probes cover ``Complete``, non-empty sets and maps in either wire order,
duplicates in ``Map``/``Set`` (collapsed at version 7) and ``VMap`` (refused at
every version), the ``Set Reward`` order that ignores the amount, definite vs
indefinite records (``decodeRecordNamed`` and ``Summands`` accept an indefinite
array, ``RecD`` refuses it), wrong record and sum sizes, an unknown sum tag,
``Coin`` as ``Word64``, ``DeltaCoin`` as ``Integer`` and the ``Int`` pulse size.

``tests/conformance/test_nes_ru_probe_vectors.py`` runs vibe's decode,
translation and encoding on the same inputs and must give the same answers.

Haskell: ``Cardano.Ledger.Shelley.RewardUpdate`` (vendor/cardano-ledger
eras/shelley/impl/src/Cardano/Ledger/Shelley/RewardUpdate.hs:89-355 at 8af7a3a9).

Usage (needs the pinned e3 oracle image)::

    python -m vibe.tools.oracle.nes_ru_probe_vectors          # write
    python -m vibe.tools.oracle.nes_ru_probe_vectors --check  # compare
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from vibe.tools.oracle.ledger import DEFAULT_IMAGE, SubprocessLedgerOracle, require_freezable

REPO = Path(__file__).resolve().parents[6]
DISK = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
GOLDEN = "LedgerState_Babbage"
ENV = REPO / "tests/conformance/vectors/ledger/devnet-conway/env"
CONFIG = ENV / "configuration.yaml"
OUT = REPO / "tests/conformance/vectors/consensus/era-translation/nes_ru_probes.json"

# ---------------------------------------------------------------------------
# CBOR pieces (hand-written; each probe says which Haskell rule it exercises)
# ---------------------------------------------------------------------------

_H28 = b"\x58\x1c"
POOL_A = bytes(range(28))
POOL_B = bytes(range(1, 29))
KEY = b"\x82\x00" + _H28 + b"\x0a" * 28  # KeyHashObj
SCRIPT = b"\x82\x01" + _H28 + b"\x0b" * 28  # ScriptHashObj: first in Ord Credential
SET_TAG = b"\xd9\x01\x02"


def _uint(x: int) -> bytes:
    if x < 24:
        return bytes([x])
    if x < 256:
        return b"\x18" + bytes([x])
    return b"\x19" + x.to_bytes(2, "big")


def _reward(rtype: int, pool: bytes, amount: int) -> bytes:
    """``Rec Reward !> To rt !> To pool !> To c`` (rt 0 MemberReward, 1 LeaderReward)."""
    return b"\x83" + bytes([rtype]) + _H28 + pool + _uint(amount)


#: ``NonMyopic {likelihoodsNM = {POOL_A: [0.5, -1.25]}, rewardPotNM = 99}``.
NM = b"\x82\xa1" + _H28 + POOL_A + b"\x82\xfa\x3f\x00\x00\x00\xfa\xbf\xa0\x00\x00" + b"\x18\x63"
NM_EMPTY = b"\x82\xa0\x00"
#: A ``RewardEvent`` with both credential kinds, the script one first (ascending Ord).
RS = (
    b"\xa2"
    + SCRIPT
    + b"\x81"
    + _reward(0, POOL_B, 5)
    + KEY
    + b"\x82"
    + _reward(1, POOL_A, 7)
    + _reward(0, POOL_B, 5)
)
#: ``[1.0 :: Float]`` written as a float32 and as a float16 (``decodeFloat`` takes both).
LIKELIHOOD = b"\x82\xfa\x3f\x80\x00\x00\xf9\x3c\x00"
SWD = b"\x82\x0c" + _H28 + POOL_A  # StakeWithDelegation 12 POOL_A


def _complete(update: bytes, head: bytes = b"\x82\x01") -> bytes:
    """``SJust (Complete update)``."""
    return b"\x81" + head + update


def _update(rs: bytes = b"\xa0", nm: bytes = NM_EMPTY) -> bytes:
    """``RewardUpdate 0 0 rs 0 nm`` (``encodeListLen 5``)."""
    return b"\x85\x00\x00" + rs + b"\x00" + nm


def _indef(arr: bytes) -> bytes:
    """The same array with an indefinite length (definite header of < 24 items)."""
    assert 0x80 <= arr[0] <= 0x97
    return b"\x9f" + arr[1:] + b"\xff"


class _Golden:
    """The golden's ``nesRu`` and its parts, found by vibe's own encoder at version 7."""

    def __init__(self, data: bytes) -> None:
        from vibe.cardano.binary.decoding import Version
        from vibe.cardano.binary.encoder import Encoder
        from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
        from vibe.cardano.ledger.eras.shelley import reward_update as ru

        st = sd.decode_disk_ledger_state(data).current.current_state
        self.epoch = int(st.shelley_ledger_state.nes_el) + 1
        u = st.shelley_ledger_state.nes_ru
        assert isinstance(u, ru.Pulsing)

        def enc(f, x) -> bytes:  # type: ignore[no-untyped-def]
            e = Encoder(Version(7))
            f(e, x)
            return e.result()

        self.snap = enc(ru.enc_reward_snap_shot, u.snapshot)
        self.pulser = enc(ru.enc_pulser, u.pulser)
        self.free = enc(ru.enc_free_vars, u.pulser.free_vars)
        self.ans = enc(ru.enc_reward_ans, u.pulser.ans)
        self.term = b"\x81\x83\x00" + self.snap + self.pulser
        if data.count(self.term) != 1:
            raise RuntimeError(f"{GOLDEN}: nesRu term not found once")
        self.at = data.index(self.term)
        # Shapes of the empty startStep update these probes edit.
        assert self.snap[1:2] == b"\x00" and self.snap.endswith(b"\xa0\xa0")
        assert self.free[1:2] == b"\x80" and self.free.endswith(b"\xa0")
        assert self.pulser[2:].startswith(self.free) and self.pulser.endswith(self.ans)

    def pulsing(self, snap: bytes | None = None, pulser: bytes | None = None) -> bytes:
        return b"\x81\x83\x00" + (snap or self.snap) + (pulser or self.pulser)

    def snap_with(
        self, fees: bytes = b"\x00", lhs: bytes = b"\xa0", leaders: bytes = b"\xa0"
    ) -> bytes:
        """``RewardSnapShot`` with ``rewFees``, ``rewLikelihoods`` and ``rewLeaders`` replaced."""
        return b"\x88" + fees + self.snap[2:-2] + lhs + leaders

    def pulser_with(
        self,
        n: bytes | None = None,
        free: bytes | None = None,
        balance: bytes | None = None,
        ans: bytes | None = None,
    ) -> bytes:
        """``RSLP n free balance ans`` with the given parts replaced."""
        rest = self.pulser[1:]
        balance0 = rest[1 + len(self.free) : len(rest) - len(self.ans)]
        return (
            b"\x84"
            + (n or rest[:1])
            + (free or self.free)
            + (balance or balance0)
            + (ans or self.ans)
        )

    def free_with(self, addrs: bytes = b"\x80") -> bytes:
        """``FreeVars`` with ``fvAddrsRew`` replaced."""
        return b"\x84" + addrs + self.free[2:]


def probes(g: _Golden) -> dict[str, bytes]:
    """Probe name to the whole ``StrictMaybe PulsingRewUpdate`` term."""
    pw, fw, sw = g.pulser_with, g.free_with, g.snap_with
    return {
        "golden": g.term,
        "nothing": b"\x80",
        # Complete (RewardUpdate.hs:111-142, 347-355)
        "complete": _complete(b"\x85\x22\x18\x28" + RS + b"\x02" + NM),
        "complete_empty": _complete(_update()),
        "complete_bignum_deltas": _complete(
            b"\x85\xc2\x49\x01" + b"\x00" * 8 + b"\x3b" + b"\xff" * 8 + b"\xa0\x00" + NM_EMPTY
        ),
        "complete_update_indefinite": _complete(_indef(_update())),
        "complete_update_length_6": _complete(b"\x86" + _update()[1:] + b"\x00"),
        "complete_update_length_4": _complete(b"\x84" + _update()[1:]),
        "complete_sum_indefinite": b"\x81\x9f\x01" + _update() + b"\xff",
        "complete_sum_length_3": _complete(_update(), head=b"\x83\x01"),
        "unknown_tag_2": b"\x81\x82\x02\x00",
        # Set Reward under Ord Reward (Rewards.hs:76-83), Map (Credential Staking)
        "reward_set_same_pool_two_amounts": _complete(
            _update(b"\xa1" + KEY + b"\x82" + _reward(1, POOL_A, 7) + _reward(1, POOL_A, 8))
        ),
        "reward_set_member_before_leader": _complete(
            _update(b"\xa1" + KEY + b"\x82" + _reward(0, POOL_B, 5) + _reward(1, POOL_A, 7))
        ),
        "reward_set_tag_258_at_7": _complete(
            _update(b"\xa1" + KEY + SET_TAG + b"\x81" + _reward(1, POOL_A, 7))
        ),
        "reward_map_duplicate_key_at_7": _complete(
            _update(
                b"\xa2"
                + KEY
                + b"\x81"
                + _reward(1, POOL_A, 7)
                + KEY
                + b"\x81"
                + _reward(1, POOL_A, 9)
            )
        ),
        "reward_map_key_before_script": _complete(
            _update(
                b"\xa2"
                + KEY
                + b"\x81"
                + _reward(1, POOL_A, 7)
                + SCRIPT
                + b"\x81"
                + _reward(1, POOL_A, 9)
            )
        ),
        # Pulsing (Sum Pulsing 0), RewardSnapShot (RecD of 8)
        "pulsing_sum_indefinite": b"\x81\x9f\x00" + g.snap + g.pulser + b"\xff",
        "pulsing_sum_length_2": b"\x81\x82\x00" + g.snap + g.pulser,
        "snapshot_indefinite": g.pulsing(snap=_indef(g.snap)),
        "snapshot_length_9": g.pulsing(snap=b"\x89" + g.snap[1:] + b"\x00"),
        "snapshot_fees_negative": g.pulsing(snap=sw(fees=b"\x20")),
        "snapshot_fees_2_pow_64": g.pulsing(snap=sw(fees=b"\xc2\x49\x01" + b"\x00" * 8)),
        "snapshot_likelihood_float16": g.pulsing(
            snap=sw(lhs=b"\xa1" + _H28 + POOL_A + LIKELIHOOD)
        ),
        "snapshot_likelihoods_vmap_duplicate_at_7": g.pulsing(
            snap=sw(lhs=b"\xa2" + (_H28 + POOL_A + LIKELIHOOD) * 2)
        ),
        "snapshot_likelihoods_indefinite_descending": g.pulsing(
            snap=sw(
                lhs=b"\xbf" + _H28 + POOL_B + LIKELIHOOD + _H28 + POOL_A + LIKELIHOOD + b"\xff"
            )
        ),
        "snapshot_leaders_map_duplicate_at_7": g.pulsing(
            snap=sw(
                leaders=b"\xa2"
                + KEY
                + b"\x81"
                + _reward(1, POOL_A, 7)
                + KEY
                + b"\x81"
                + _reward(1, POOL_B, 9)
            )
        ),
        # RewardPulser (RecD RSLP of 4), FreeVars (RecD of 4), RewardAns (decodeRecordNamed 2)
        "pulser_indefinite": g.pulsing(pulser=_indef(g.pulser)),
        "pulser_size_negative": g.pulsing(pulser=pw(n=b"\x20")),
        "pulser_size_int_max": g.pulsing(pulser=pw(n=b"\x1b\x7f" + b"\xff" * 7)),
        "pulser_size_int_max_plus_1": g.pulsing(pulser=pw(n=b"\x1b\x80" + b"\x00" * 7)),
        "free_vars_indefinite": g.pulsing(pulser=pw(free=_indef(g.free))),
        "free_addrs_key_before_script": g.pulsing(pulser=pw(free=fw(b"\x82" + KEY + SCRIPT))),
        "free_addrs_duplicate_at_7": g.pulsing(pulser=pw(free=fw(b"\x82" + KEY + KEY))),
        "free_addrs_tag_258_at_7": g.pulsing(pulser=pw(free=fw(SET_TAG + b"\x81" + KEY))),
        "free_addrs_indefinite": g.pulsing(pulser=pw(free=fw(b"\x9f" + KEY + SCRIPT + b"\xff"))),
        "balance_vmap_duplicate_at_7": g.pulsing(pulser=pw(balance=b"\xa2" + (KEY + SWD) * 2)),
        "balance_key_before_script": g.pulsing(
            pulser=pw(balance=b"\xa2" + KEY + SWD + SCRIPT + SWD)
        ),
        "balance_zero_stake": g.pulsing(
            pulser=pw(balance=b"\xa1" + KEY + b"\x82\x00" + _H28 + POOL_A)
        ),
        "reward_ans_indefinite": g.pulsing(pulser=pw(ans=b"\x9f\xa0\xa0\xff")),
        "reward_ans_length_3": g.pulsing(pulser=pw(ans=b"\x83\xa0\xa0\xa0")),
        "reward_ans_accum_key_before_script": g.pulsing(
            pulser=pw(
                ans=b"\x82\xa2"
                + KEY
                + _reward(0, POOL_B, 5)
                + SCRIPT
                + _reward(0, POOL_A, 5)
                + b"\xa0"
            )
        ),
    }


def splice(data: bytes, at: int, length: int, term: bytes) -> bytes:
    """``data`` with the ``length`` bytes at ``at`` (the golden ``nesRu``) replaced by ``term``."""
    return data[:at] + term + data[at + length :]


def run(image: str = DEFAULT_IMAGE) -> tuple[dict, str]:  # type: ignore[type-arg]
    """Ask the oracle about every probe; returns the file body (without the oracle) and the image ID."""
    data = (DISK / GOLDEN).read_bytes()
    g = _Golden(data)
    rows = []
    with SubprocessLedgerOracle(image=image, mounts=[str(ENV)]) as o:
        iid = o.image_id
        for name, term in probes(g).items():
            answer = o.request(
                {
                    "op": "translate_era",
                    "config": str(CONFIG),
                    "cbor": splice(data, g.at, len(g.term), term).hex(),
                    "epoch": g.epoch,
                }
            )
            row = {"name": name, "nes_ru": term.hex(), "ok": bool(answer.get("ok"))}
            if row["ok"]:
                row["ledger_state_cbor"] = answer["ledger_state_cbor"]
            else:
                row["error_text"] = answer.get("error_text")
            rows.append(row)
    assert iid is not None
    body = {
        "golden": GOLDEN,
        "golden_dir": str(DISK.relative_to(REPO)),
        "config": str(CONFIG.relative_to(REPO)),
        "epoch": g.epoch,
        "nes_ru_at": g.at,
        "nes_ru_length": len(g.term),
        "generator": "python -m vibe.tools.oracle.nes_ru_probe_vectors",
        "rows": rows,
    }
    return body, iid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--check", action="store_true", help="compare the frozen vectors with the oracle"
    )
    ap.add_argument("--image", default=DEFAULT_IMAGE)
    args = ap.parse_args(argv)
    body, iid = run(args.image)
    if args.check:
        if not OUT.exists():
            print(f"{OUT.relative_to(REPO)} is not frozen", file=sys.stderr)
            return 1
        frozen = json.loads(OUT.read_text())
        frozen.pop("oracle", None)
        if frozen != body:
            print("nesRu probe vectors differ from the oracle", file=sys.stderr)
            return 1
        print(f"{len(body['rows'])} nesRu probes agree with the oracle ({iid})")
        return 0
    require_freezable(iid)
    out = {
        "oracle": {"image_id": iid, "target": "cardano-node 11.2.4", "ops": ["translate_era"]},
        **body,
    }
    OUT.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")
    print(f"wrote {len(body['rows'])} nesRu probes with {iid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
