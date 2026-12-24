"""M7.3.3 devnet acceptance: vibe's PraosState equals ``query protocol-state`` of a Haskell node.

On the 11.2.4 devnet (``infra/devnet``, Conway from genesis), haskell-node-1's
own ``cardano-cli query protocol-state --output-cbor-bin`` answers are sampled
every 10 s while the chain grows (``scripts/sample_haskell_queries.sh``; a sample
is kept only when ``query tip`` named the same block before and after it). vibe
computes its ``PraosState`` without looking at those answers:

* the initial state is the one the hard fork combinator builds for a chain
  that leaves Byron at epoch 0, from the Shelley genesis hash read off
  ``/env/configuration.yaml``;
* every header of haskell-node-1's chain, fetched over node-to-node
  chain-sync from Origin, is applied with ``tick_chain_dep_state`` and
  ``reupdate_chain_dep_state`` under the Conway ``PraosConfig`` built from the
  same genesis (randomness stabilisation window ``ceiling (4k/f)``).

At each sampled tip, vibe's encoding must equal Haskell's bytes. The samples
must span at least three epoch boundaries (each brings a new epoch nonce,
previous-epoch nonce and last-epoch-block nonce), and, when the window is
shorter than the epoch, include a frozen candidate nonce (the window cut-off).

Haskell:

* the initial state: ``translateChainDepStateByronToShelley``
  (ouroboros-consensus-cardano Ouroboros/Consensus/Cardano/CanHardFork.hs:391-419:
  empty counters, the initial nonce as evolving, candidate and epoch nonce,
  ``NeutralNonce`` for the LAB and previous-hash nonces), then
  ``translateChainDepState`` TPraos to Praos at the Babbage boundary
  (ouroboros-consensus-protocol Ouroboros/Consensus/Protocol/Praos.hs:769-786:
  previous epoch nonce = epoch nonce); the Shelley to Alonzo translations are
  coercions;
* the initial nonce: ``shelleyBasedInitialNonce = genesisHashToPraosNonce``
  (cardano-node Cardano/Node/Protocol/Cardano.hs:188-189);
* the Conway Praos parameters: ``protocolInfoCardano``
  (ouroboros-consensus-cardano Ouroboros/Consensus/Cardano/Node.hs:627-641);
* the answer: ``query protocol-state`` returns the serialised
  ``ChainDepState`` of the current era (``GetCBOR DebugChainDepState``).
"""

from __future__ import annotations

from types import MappingProxyType

import pytest

from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    max_major_prot_ver,
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info
from vibe.cardano.consensus.protocol import praos as P
from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
from vibe.cardano.crypto.vrf import CertifiedVRF
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.protocol.cardano import read_genesis_files
from vibe.cardano.protocol.praos.header import OCert

pytestmark = pytest.mark.devnet

#: Conway is the CardanoEras index of every Praos header on the conway profiles.
CONWAY = int(CardanoEra.CONWAY)


def _praos_setup(devnet_dump) -> tuple[P.PraosConfig, P.PraosState, int]:
    """The Conway ``PraosConfig``, the initial ``PraosState`` and the epoch length."""
    nc = build_node_configuration(["run", "--config", str(devnet_dump.config)])
    files = read_genesis_files(nc.protocol_config, None)
    params = read_cardano_protocol_params(nc.protocol_config)
    sg = files.shelley
    praos_params = P.mk_praos_params(
        CardanoEra.CONWAY,
        slots_per_kes_period=sg.sg_slots_per_kes_period,
        active_slots_coeff=sg.sg_active_slot_coeff,
        security_param=sg.sg_security_param,
        max_kes_evolutions=sg.sg_max_kes_evolutions,
        max_major_pv=MaxMajorProtVer(max_major_prot_ver(params)),
    )
    # Every era from Shelley on starts at slot 0 (TestXHardForkAtEpoch 0) and
    # shares the Shelley genesis epoch size and slot length, so the HFC's
    # EpochInfo answers like a fixed one over the whole chain.
    cfg = P.PraosConfig(
        praos_params,
        fixed_epoch_info(sg.sg_epoch_length, SlotLength(sg.sg_slot_length.seconds)),
    )
    nonce = params.shelley_based_protocol_params.shelley_based_initial_nonce
    initial = P.PraosState(
        praos_state_last_slot=ORIGIN,
        praos_state_ocert_counters=MappingProxyType({}),
        praos_state_evolving_nonce=nonce,
        praos_state_candidate_nonce=nonce,
        praos_state_epoch_nonce=nonce,
        praos_state_previous_epoch_nonce=nonce,
        praos_state_lab_nonce=NEUTRAL_NONCE,
        praos_state_last_epoch_block_nonce=NEUTRAL_NONCE,
    )
    return cfg, initial, sg.sg_epoch_length


def _header_view(h) -> P.HeaderView:
    """The Praos ``HeaderView`` of a Babbage-or-later header body."""
    _bno, slot, prev, vk, vrf_vk, (vrf_out, vrf_proof), _size, _hash, ocert, _pv = h.body
    return P.HeaderView(
        hv_prev_hash=prev,
        hv_vk=VKey(vk),
        hv_vrf_vk=vrf_vk,
        hv_vrf_res=CertifiedVRF(vrf_out, vrf_proof),
        hv_ocert=OCert(*ocert),
        hv_slot_no=slot,
        hv_signed=None,  # type: ignore[arg-type]  # not read by the state update
        hv_signature=h.signature,
    )


def _replay(cfg: P.PraosConfig, initial: P.PraosState, chain, at: set[bytes]) -> dict:
    """The PraosState after each header of ``chain`` whose hash is in ``at``."""
    state, out = initial, {}
    for h in chain:
        assert h.era == CONWAY, f"block {h.block_no} is in era {h.era}, not Conway"
        ticked = P.tick_chain_dep_state(cfg, None, h.slot, state)
        state = P.reupdate_chain_dep_state(cfg, _header_view(h), h.slot, ticked)
        if h.hash in at:
            out[h.hash] = (h, state)
    return out


def test_devnet_protocol_state_matches_haskell_after_epochs(devnet_dump, devnet_chain) -> None:
    """At every sampled tip on the current chain, vibe's PraosState bytes equal Haskell's."""
    samples = {s.tip_hash: s for s in devnet_dump.samples("protocol-state")}
    if not samples:
        pytest.skip("no consistent protocol-state sample in the dump")
    cfg, initial, epoch_length = _praos_setup(devnet_dump)
    window = cfg.praos_params.praos_randomness_stabilisation_window

    states = _replay(cfg, initial, devnet_chain, set(samples))
    for tip_hash, (h, state) in states.items():
        sample, ours = samples[tip_hash], P.encode_praos_state(state)
        assert ours == sample.answer, (
            f"sample {sample.name} at slot {h.slot} (block {h.block_no}):\n"
            f"  vibe    {ours.hex()}\n  haskell {sample.answer.hex()}\n"
            f"  haskell decoded {P.decode_praos_state(sample.answer)}"
        )

    epochs = sorted({h.slot // epoch_length for h, _ in states.values()})
    frozen = sum(
        st.praos_state_candidate_nonce != st.praos_state_evolving_nonce
        for _, st in states.values()
    )
    print(
        f"compared {len(states)} PraosState samples ({len(samples) - len(states)} on a "
        f"rolled-back tip) over epochs {epochs}; {frozen} past a window cut-off; "
        f"window {window} of {epoch_length} slots"
    )
    assert states, "no sampled tip is on haskell-node-1's current chain"
    assert epochs[-1] >= 3, f"samples reach epoch {epochs[-1]} only: raise MIN_BLOCKS"

    # The samples must tell Conway's window (ceiling (4k/f)) from Babbage's
    # (ceiling (3k/f)): replayed with the other one, some later epoch nonce
    # differs from Haskell's. Without that, the match above would not show
    # that vibe cuts the candidate nonce off where Haskell does.
    other = P.mk_praos_params(
        CardanoEra.BABBAGE,
        slots_per_kes_period=cfg.praos_params.praos_slots_per_kes_period,
        active_slots_coeff=cfg.praos_params.praos_leader_f,
        security_param=cfg.praos_params.praos_security_param.max_rollbacks,
        max_kes_evolutions=cfg.praos_params.praos_max_kes_evo,
        max_major_pv=cfg.praos_params.praos_max_major_pv,
    )
    if window < epoch_length and other.praos_randomness_stabilisation_window != window:
        alt = _replay(
            P.PraosConfig(other, cfg.praos_epoch_info), initial, devnet_chain, set(states)
        )
        assert any(
            P.encode_praos_state(st) != samples[tip_hash].answer
            for tip_hash, (_, st) in alt.items()
        ), (
            f"the samples do not tell window {window} from "
            f"{other.praos_randomness_stabilisation_window}: no block between the cut-offs"
        )
