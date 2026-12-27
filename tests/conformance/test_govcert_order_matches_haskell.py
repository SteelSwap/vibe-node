"""An account's ``[UnReg, Reg]`` and ``[Reg, UnReg]`` in one transaction against 11.2.4's
``applyTx`` (M7.4.11, the card's ordering differential).

The vectors (tests/conformance/vectors/ledger/govcert-order/) were frozen by
``python -m vibe.tools.oracle.govcert_vectors --set order --run`` with the pinned ledger
oracle (image recorded in their ``meta.json``), on the same edited devnet set-up as the
GOVCERT vectors (``test_govcert_matches_haskell``): per protocol version 9, 10 and 11,
nine transactions of ``UnRegDepositTxCert`` (tag 8) and ``RegDepositTxCert`` (tag 7) of
the same credential in both orders, valid ones (a registered account unregistered and
registered again, a new one registered and unregistered, the same followed by a vote
delegation) and failing ones (unregistering an unregistered account first, registering
a registered one first, an account with a balance, a wrong deposit or refund after the
first certificate). DELEG folds them in list order (Conway Rules/Certs.hs, Deleg.hs).

Each row goes through ``test_govcert_matches_haskell.check_row``: vibe decodes the frozen
transaction, runs it through vibe's CERTS (inside the test-only LEDGER stand-in) and
must give Haskell's verdict, its failures as bytes in order, and for an accepted
transaction the same ``CertState`` and ``Proposals`` bytes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.tools.oracle import gov_vectors as gv
from vibe.tools.oracle import govcert_vectors as vectors

from .test_govcert_matches_haskell import check_row

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parent / "vectors/ledger/govcert-order"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}


def _file(rel: str) -> bytes:
    data = (VECTORS / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == META["sha256"][rel], rel
    return data


def _rows(pv: int) -> list[dict[str, Any]]:
    return [json.loads(line) for line in _file(f"pv{pv}/cases.jsonl").decode().splitlines()]


CASES = [(pv, r["name"]) for pv in META.get("pvs", []) for r in _rows(pv)]


@pytest.mark.parametrize(("pv", "name"), CASES)
def test_registration_order_equals_the_ledger(pv: int, name: str) -> None:
    row = next(r for r in _rows(pv) if r["name"] == name)
    with gv.account_address_codec():
        check_row(pv, row, _file(f"pv{pv}/pre.nes.cbor"))


def test_the_order_vectors_are_the_generator_cases() -> None:
    """Every frozen case is :data:`ORDER_CASES`' and both orders are there, valid and not."""
    if not CASES:
        pytest.skip("govcert-order vectors not recorded")
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert META["cases"] == [n for n, _ in vectors.ORDER_CASES]
    for pv in META["pvs"]:
        rows = {r["name"]: r for r in _rows(pv)}
        assert rows["u01-unreg-then-reg"]["accepted"]
        assert rows["u02-reg-then-unreg-new"]["accepted"]
        assert not rows["u03-unreg-unregistered-then-reg"]["accepted"]
        assert not rows["u04-reg-registered-then-unreg"]["accepted"]
