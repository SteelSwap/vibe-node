"""M7.3.11b: the kernel's ledger view and the forge loop's leader check on it.

``NodeKernel.ledger_view(slot)`` is ``getLedgerView``
(ouroboros-consensus-diffusion NodeKernel/Forge.hs:325-352) on the one
``ExtLedgerState`` the kernel holds, with the interim exits of decision D-I2
(``NoHeldLedgerView``). The forge loop's sigma is ``individualPoolStake`` of that
view (``meetsLeaderThreshold``, Praos.hs:541-561), an exact ``Fraction``.

The Haskell-oracle comparison on the devnet snapshots is
``tests/conformance/consensus/test_kernel_ledger_view_vectors.py``; these are the
branch and mutation checks that need no vectors.
"""

from __future__ import annotations

import hashlib
import threading
import time
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.slot_arithmetic import SlotConfig
from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.forge_loop import forge_loop, leader_sigma
from vibe.cardano.node.kernel import NodeKernel, NoHeldLedgerView

from .test_forge_loop_gates import SLOT, _Lock, _TrailingFragment, _TrailingTip
from .test_node import _make_pool_keys

#: A devnet pool's relative stake in Haskell's nesPd (epoch 2 of the Conway
#: devnet snapshot at slot 1349, ledger-view-forecast vectors).
DEVNET_SIGMA = Fraction(208423294018, 625314841563)


def _pd(entries: dict[bytes, Fraction]) -> PoolDistr:
    return PoolDistr(
        {
            p: IndividualPoolStake(r, CompactCoin(1), b"\x01" * 32, None)
            for p, r in entries.items()
        },
        unsafe_non_zero(Coin(1)),
    )


def test_no_held_state_has_no_view() -> None:
    """An empty DB before M7.3.16 feeds the genesis state: TraceNoLedgerView."""
    with pytest.raises(NoHeldLedgerView, match="no ledger state"):
        NodeKernel(chain_db=None).ledger_view(10)


def _fake_ext(era: CardanoEra, tip_slot: int, epoch: int) -> tuple[Any, Any]:
    """A ledger config and ``ExtLedgerState`` with only what ``set_ext_ledger_state`` reads."""
    from vibe.cardano.consensus.shelley.ledger import ShelleyLedgerState, ShelleyTip

    nes = SimpleNamespace(
        nes_el=epoch,
        nes_pd=_pd({b"\x0a" * 28: Fraction(1, 2)}),
        nes_es=SimpleNamespace(
            es_snapshots=SimpleNamespace(
                ss_stake_mark_pool_distr=_pd({b"\x0a" * 28: Fraction(3, 4)})
            )
        ),
    )
    state = ShelleyLedgerState(ShelleyTip(tip_slot, 1, b"\x00" * 32), nes, None)  # type: ignore[arg-type]
    ext = SimpleNamespace(
        ledger_state=SimpleNamespace(
            era=era,
            current=SimpleNamespace(
                current_state=state,
                current_start=SimpleNamespace(bound_slot=0, bound_epoch=0),
            ),
        )
    )
    cfg = SimpleNamespace(
        per_era={era: SimpleNamespace(shelley_ledger_config=SimpleNamespace())},
        shape=SimpleNamespace(eras={era: SimpleNamespace(era_epoch_size=100)}),
    )
    return cfg, ext


def test_a_tpraos_era_state_has_no_view() -> None:
    """Shelley to Alonzo ledger views are TPraos's (M7.3.18)."""
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(*_fake_ext(CardanoEra.ALONZO, 150, 1))
    assert kernel._pool_distrs == {}
    with pytest.raises(NoHeldLedgerView, match="not a Praos era"):
        kernel.ledger_view(160)


def test_held_state_epochs_and_their_exits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Held epoch: the held view; next epoch: ssStakeMarkPoolDistr; later: no view;
    before the tip: no view.
    """
    import vibe.cardano.node.kernel as k

    def fake_forecast_at(_cfg: Any, st: Any) -> Any:
        return SimpleNamespace(
            forecast_at=st.ledger_tip_slot(),
            forecast_for=lambda _s: ("current", st.shelley_ledger_state.nes_pd),
        )

    def fake_protocol_view(_cfg: Any, ticked: Any) -> Any:
        from vibe.cardano.consensus.protocol.praos import PraosLedgerView

        return PraosLedgerView(
            ticked.ticked_shelley_ledger_state.nes_pd, 1100, 65536, ProtVer(10, 0)
        )

    monkeypatch.setattr(k, "ledger_view_forecast_at", fake_forecast_at)
    monkeypatch.setattr(k, "protocol_ledger_view", fake_protocol_view)
    kernel = NodeKernel(chain_db=None)
    kernel.set_ext_ledger_state(*_fake_ext(CardanoEra.CONWAY, 150, 1))
    pool = b"\x0a" * 28
    assert kernel.ledger_view(150)[0] == "current"  # the tip: forecastFor at
    assert leader_sigma(kernel.ledger_view(199), pool) == Fraction(1, 2)  # held epoch 1
    assert leader_sigma(kernel.ledger_view(200), pool) == Fraction(3, 4)  # epoch 2: the mark
    with pytest.raises(NoHeldLedgerView, match="epoch 3"):
        kernel.ledger_view(300)
    with pytest.raises(NoHeldLedgerView, match="before the held ledger tip"):
        kernel.ledger_view(149)


def _run_forge_loop(kernel: Any, keys: Any = None, seconds: float = 0.6) -> list[int]:
    keys = keys if keys is not None else _make_pool_keys()
    start = datetime.now(UTC) - timedelta(seconds=100 * SLOT)
    config = NodeConfig(
        network_magic=42,
        pool_keys=keys,
        slot_length=SLOT,
        epoch_length=10_000,
        security_param=1,
        active_slot_coeff=0.999,
        system_start=start,
    )
    sc = SlotConfig(system_start=start, slot_length=SLOT, epoch_length=10_000)
    forged: list[int] = []

    def _add_block_inline(**kw: object) -> SimpleNamespace:
        forged.append(int(kw["slot"]))  # type: ignore[call-overload]
        return SimpleNamespace(adopted=False)

    chain_db = SimpleNamespace(
        tip_tvar=_TrailingTip(sc, 1),
        fragment_tvar=_TrailingFragment(sc, 1),
        immutable_db=SimpleNamespace(get_tip_hash=lambda: None, get_tip_slot=lambda: None),
        praos_nonce_tvar=SimpleNamespace(value=b"\x00" * 32),
        praos_state_tvar=None,
        _lock=_Lock(),
        _tip=None,
        add_block_inline=_add_block_inline,
    )
    shutdown = threading.Event()
    t = threading.Thread(
        target=forge_loop,
        args=(config, sc, shutdown, threading.Event()),
        kwargs={"chain_db": chain_db, "node_kernel": kernel},
        daemon=True,
    )
    t.start()
    time.sleep(seconds)
    shutdown.set()
    t.join(5)
    assert not t.is_alive()
    return forged


def test_forge_loop_sigma_is_the_views_exact_individual_pool_stake(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sigma handed to checkLeaderNatValue is the view's Fraction, unchanged."""
    import vibe.cardano.consensus.protocol.leader as leader

    keys = _make_pool_keys()
    pool_id = hashlib.blake2b(keys.cold_vk, digest_size=28).digest()
    from vibe.cardano.consensus.protocol.praos import PraosLedgerView

    view = PraosLedgerView(_pd({pool_id: DEVNET_SIGMA}), 1100, 65536, ProtVer(10, 0))
    seen: list[Fraction] = []

    def capture(_bn: Any, sigma: Fraction, _f: Any) -> bool:
        seen.append(sigma)
        return False

    monkeypatch.setattr(leader, "check_leader_nat_value", capture)
    assert (
        _run_forge_loop(
            SimpleNamespace(epoch_nonce=SimpleNamespace(value=b""), ledger_view=lambda _s: view),
            keys,
        )
        == []
    )
    assert seen
    assert all(type(s) is Fraction and s == DEVNET_SIGMA for s in seen)


def test_forge_loop_forges_nothing_without_a_view() -> None:
    """Mutation check: NoHeldLedgerView is TraceNoLedgerView; nothing is forged even
    with a sigma-1 pool otherwise (the gates tests forge with that stake).
    """

    def no_view(slot: int) -> Any:
        raise NoHeldLedgerView(slot, "test")

    kernel = SimpleNamespace(epoch_nonce=SimpleNamespace(value=b""), ledger_view=no_view)
    assert _run_forge_loop(kernel) == []


def test_forge_loop_never_leads_when_the_pool_is_absent() -> None:
    """A pool absent from plvPoolDistr has sigma 0 (``maybe 0``) and never leads."""
    from vibe.cardano.consensus.protocol.praos import PraosLedgerView

    view = PraosLedgerView(_pd({b"\xee" * 28: Fraction(1)}), 1100, 65536, ProtVer(10, 0))
    kernel = SimpleNamespace(epoch_nonce=SimpleNamespace(value=b""), ledger_view=lambda _s: view)
    assert _run_forge_loop(kernel) == []
