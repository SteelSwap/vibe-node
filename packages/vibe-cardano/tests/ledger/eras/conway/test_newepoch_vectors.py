"""NEWEPOCH against the 11.2.4 ledger beyond the nine devnet boundaries (M7.4.23, EPOCH-01).

The vectors are ``python -m vibe.tools.oracle.newepoch_vectors``'s
(tests/conformance/vectors/ledger/newepoch/, the pinned image its meta names): edited
pre-states (a donation, one reaped pool), a ``Complete`` reward update, the thirteen
RATIFY states across the boundary they were built for and, re-loaded from Haskell's own
answer, across the next one (withdrawals, returned deposits, committee, constitution,
parameter and hard-fork enactment), a genesis where NEWEPOCH runs before the point of no
return (``predictFuturePParams``' non-identity branch) and a tick that skips an epoch.

Each pre-state is Haskell's ``NewEpochState`` of the state the oracle loaded. vibe runs
its TICK (``apply_tick``, Shelley Rules/Tick.hs:229-278 with Conway's NEWEPOCH,
NewEpoch.hs:133-188) with the globals of the case's genesis and the HFC ``EpochInfo``
at the state's ledger tip, and must give Haskell's post-state part by part and then as
the whole ``NewEpochState``, byte for byte (``test_tick_vectors._compare``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import mk_shelley_globals
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.api.validation import apply_tick_no_events
from vibe.cardano.ledger.eras.shelley.genesis import shelley_genesis_from_json
from vibe.tools.oracle import newepoch_vectors as nv

from ..shelley._boundary import ROOT, devnet_globals, hfc_epoch_info
from .test_hard_fork import _pparams, _typed_with_versions
from .test_tick_vectors import _compare

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

CONWAY = nes_codec.CONWAY
VECTORS = ROOT / "tests/conformance/vectors/ledger/newepoch"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
CASES = {c["name"]: c for c in META.get("cases", [])}


def _files(c: dict[str, Any]) -> dict[str, bytes]:
    d = VECTORS / c["name"]
    out = {f: (d / f).read_bytes() for f in c["sha256"]}
    for f, data in out.items():
        assert hashlib.sha256(data).hexdigest() == c["sha256"][f], f
    return out


def _globals(c: dict[str, Any], tmp: Path) -> Any:
    """The globals the oracle's config gives: the devnet's, or the edited genesis's."""
    if c["security_param"] is None:
        return devnet_globals(c["tip_slot"])
    env = nv.edited_env(
        ROOT / "tests/conformance/vectors/ledger" / c["fixture"] / "env", tmp, c["security_param"]
    )
    g = mk_shelley_globals(
        shelley_genesis_from_json(a.loads((env / "shelley-genesis.json").read_bytes())), None
    )
    return dataclasses.replace(
        g, epoch_info=hfc_epoch_info(env, c["tip_slot"], (0, 0, 0, 0, 0, 0))
    )


def _case(name: str) -> tuple[dict[str, Any], Any, Any, dict[str, bytes]]:
    c = CASES[name]
    files = _files(c)
    return (
        c,
        nes_codec.decode_new_epoch_state(files["pre.nes.cbor"], CONWAY),
        nes_codec.decode_new_epoch_state(files["post.nes.cbor"], CONWAY),
        files,
    )


def _tick(name: str, tmp: Path) -> tuple[Any, Any, dict[str, bytes]]:
    c, pre, post, files = _case(name)
    got = apply_tick_no_events(_globals(c, tmp), _typed_with_versions(pre), c["tick_slot"])
    return got, post, files


@pytest.mark.parametrize("name", list(CASES) or [pytest.param(None)])
def test_newepoch_matches_haskell(name: str | None, tmp_path: Path) -> None:
    """TICK (vibe's) of Haskell's pre-state gives Haskell's whole post-state."""
    if name is None:
        pytest.skip("newepoch vectors not recorded")
    got, post, files = _tick(name, tmp_path)
    _compare(got, post, files["post.pd.cbor"], files["post.nes.cbor"])


def _gov(nes: Any) -> tuple[Any, Any, Any]:
    return _pparams(nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.raw)


def _treasury(nes: Any) -> int:
    return nes.nes_es.es_chain_account_state.cas_treasury.un_coin


def _paid(pre: Any, post: Any) -> list[int]:
    """The balance increases of the accounts registered before and after, sorted."""
    a0 = pre.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    a1 = post.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map
    return sorted(
        a1[k].balance.un_compact_coin - a0[k].balance.un_compact_coin
        for k in a1
        if k in a0 and a1[k].balance != a0[k].balance
    )


def test_the_newepoch_vectors_are_not_vacuous() -> None:
    """What Haskell did, read from its own states."""
    if not CASES:
        pytest.skip("newepoch vectors not recorded")
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert len(CASES) == 6 + 2 * len(nv.RATIFY_CASES) + len(nv.PAYING_CASES)
    _c, pre, post, _f = _case("donation")
    us = lambda n: n.nes_es.es_l_state.ls_utxo_state  # noqa: E731
    assert us(pre).utxos_donation.un_coin == 1_234_567_890
    assert us(post).utxos_donation.un_coin == 0
    assert _treasury(post) - _treasury(pre) == 1_234_567_890
    # a pool retired, the others stay
    ps = lambda n: n.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools  # noqa: E731
    _c, pre, post, _f = _case("reap-one")
    assert len(ps(pre)) == 3 and len(ps(post)) == 2
    # the reward update was Complete before the boundary (NewEpoch.hs:174)
    c, pre, post, _f = _case("complete-rupd")
    assert type(pre.nes_ru).__name__ == "Complete" and post.nes_ru is None
    assert c["steps"][0] == [901, 901] and post.nes_el == 2
    # before the point of no return the prediction is replaced; at it, solidified
    _c, pre, post, _f = _case("predict-k1-t874")
    assert type(_gov(pre)[2]).__name__ == "PotentialPParamsUpdate"
    assert _gov(pre)[2].pparams is not None
    assert type(_gov(post)[2]).__name__ == "PotentialPParamsUpdate"
    assert _gov(post)[2] != _gov(pre)[2]
    _c, _pre, post, _f = _case("predict-k1-t880")
    assert type(_gov(post)[2]).__name__ == "DefinitePParamsUpdate"
    # a tick that skips an epoch does not cross a boundary
    _c, pre, post, _f = _case("skip-k20-t1500")
    assert pre.nes_el == post.nes_el == 1
    for r in nv.RATIFY_CASES:
        c3, _pre3, post3, _f = _case(f"ratify-{r}-e3")
        c4, pre4, post4, _f = _case(f"ratify-{r}-e4")
        assert post3.nes_el == 3 and post4.nes_el == 4 and c4["tip_slot"] == nv.CHAIN_TIP
        assert _paid(pre4, post4) == []  # ratify_vectors' targets are unregistered
        # the second tick starts from Haskell's own answer to the first
        assert nes_codec.encode_new_epoch_state(pre4, CONWAY) == nes_codec.encode_new_epoch_state(
            post3, CONWAY
        )
    # registered, the enacted withdrawals and the refunds are paid (Epoch.hs:183-246)
    want = {
        "mixed": ([3_000_000, 10_000_000, 3_000_007_000_000], -3_000_010_000_000),
        "no_confidence": ([4_000_000], 0),
        "bootstrap": ([1_000_000, 2_000_000], -1_000_000),
        "edges": ([1_000_000, 1_000_000], -1_000_000),
    }
    assert set(want) == set(nv.PAYING_CASES)
    for r, (paid, treasury) in want.items():
        _c, pre, post, _f = _case(f"ratify-{r}-e4-registered")
        assert (_paid(pre, post), _treasury(post) - _treasury(pre)) == (paid, treasury), r
    # the e4 boundaries enact what RATIFY decided at e3: the hard fork's version
    _c, _pre, post, _f = _case("ratify-hard_fork-e4")
    assert _gov(post)[0].cpp_protocol_version.major == 11


def test_skipping_an_epoch_as_a_boundary_is_not_haskell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A NEWEPOCH that crosses the boundary whenever the epoch grows (``eNo > eL``,
    not ``eNo == succ eL``, NewEpoch.hs:161) misses Haskell's skipped-epoch state.
    """
    if not CASES:
        pytest.skip("newepoch vectors not recorded")
    from vibe.cardano.ledger.eras.conway.rules import new_epoch

    real = new_epoch.new_epoch_transition

    def crosses(g: Any, nes: Any, e_no: int) -> Any:
        return real(g, nes, nes.nes_el + 1) if e_no > nes.nes_el + 1 else real(g, nes, e_no)

    monkeypatch.setattr(new_epoch, "new_epoch_transition", crosses)
    got, post, _files = _tick("skip-k20-t1500", tmp_path)
    assert nes_codec.encode_new_epoch_state(got, CONWAY) != nes_codec.encode_new_epoch_state(
        post, CONWAY
    )


def test_an_identity_prediction_is_not_haskell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``predictFuturePParams`` as the identity (the devnet genesis's only observable
    branch) misses Haskell's state before the point of no return (Governance.hs:300-327).
    """
    if not CASES:
        pytest.skip("newepoch vectors not recorded")
    from vibe.cardano.ledger.eras.conway.governance import state

    monkeypatch.setattr(state, "predict_future_pparams", lambda gov: gov)
    got, post, _files = _tick("predict-k1-t874", tmp_path)
    assert nes_codec.encode_new_epoch_state(got, CONWAY) != nes_codec.encode_new_epoch_state(
        post, CONWAY
    )
