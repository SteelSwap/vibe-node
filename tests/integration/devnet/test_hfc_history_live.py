"""M7.3.4 devnet acceptance: vibe's era history equals ``query era-history`` of a Haskell node.

haskell-node-1's ``cardano-cli query era-history`` answers (the ``Interpreter``
of ``GetInterpreter``, its ``Summary`` CBOR in a text envelope) are sampled
while the chain grows, each with the ``query tip`` it was taken at
(``scripts/sample_haskell_queries.sh``). For each sample vibe:

* decodes Haskell's bytes and re-encodes them byte for byte;
* builds the same ``Summary`` itself, from the devnet's own genesis files and
  configuration and nothing else: the Byron and Shelley-based ``EraParams``,
  the ``TestXHardForkAtEpoch`` transitions, and the safe zone applied from the
  ledger tip, and encodes it to Haskell's bytes;
* answers ``slotToEpoch`` at the tip and ``epochToSlot`` of its epoch, which
  must equal ``query tip``'s ``epoch``, ``slotInEpoch`` and ``slotsToEpochEnd``.

Haskell:

* ``shape`` of ``protocolInfoCardano`` (ouroboros-consensus-cardano
  Ouroboros/Consensus/Cardano/Node.hs:790-805): ``byronEraParams``
  (Byron/Ledger/Ledger.hs:326-336: epoch ``10k`` slots, the Byron slot
  duration, safe zone and genesis window ``2k``) and ``shelleyEraParams``
  (Shelley/Ledger/Ledger.hs:164-181: the Shelley genesis epoch length and slot
  length, safe zone and genesis window ``computeStabilityWindow`` = ``ceiling
  (3k/f)``, no Peras before Dijkstra, Shelley/Eras.hs:144-145);
* the node's summary: ``reconstructSummary``
  (ouroboros-consensus Ouroboros/Consensus/HardFork/Combinator/State/Infra.hs:194-300).
  Past eras keep the bounds they ended at; the current era, whose next
  transition is unknown, ends at ``mkUpperBound`` of ``slotToEpochBound`` of
  ``next ledgerTip + safeFromTip``. For a ledger whose past transitions are the
  configured ``AtEpoch`` ones this is ``summarize`` (History/Summary.hs:400-459),
  which vibe uses;
* ``cardano-cli query tip``'s ``epoch``, ``slotInEpoch``, ``slotsToEpochEnd``
  are ``slotToEpoch`` at the tip slot.
"""

from __future__ import annotations

import json
from fractions import Fraction

import pytest

from vibe.cardano.consensus.blockchain_time import SlotLength
from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX, CardanoEra
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    CardanoTriggerHardForkAtEpoch,
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.history import (
    EraParams,
    Shape,
    StandardSafeZone,
    Transitions,
    epoch_to_slot,
    run_query,
    slot_to_epoch,
    summarize,
)
from vibe.cardano.consensus.hardfork.history.qry import (
    Interpreter,
    decode_interpreter,
    encode_interpreter,
)
from vibe.cardano.ledger.core.base_types import compute_stability_window
from vibe.cardano.node.cardano_config import build_node_configuration
from vibe.cardano.node.protocol.cardano import read_genesis_files

pytestmark = pytest.mark.devnet

#: ``lengthSList`` of ``CardanoEras`` in 11.2.4 (Byron to Dijkstra).
N_ERAS = DIJKSTRA_ERA_INDEX + 1

#: ``query tip``'s era names, by ``CardanoEras`` index.
ERA_NAMES = ["Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway"]


def _shape_and_triggers(devnet_dump) -> tuple[Shape, list]:
    """The Byron-to-Conway ``Shape`` and the triggers into Shelley … Conway."""
    nc = build_node_configuration(["run", "--config", str(devnet_dump.config)])
    files = read_genesis_files(nc.protocol_config, None)
    params = read_cardano_protocol_params(nc.protocol_config)
    byron, sg = files.byron, files.shelley
    k_byron = byron.k
    byron_params = EraParams(
        era_epoch_size=byron.epoch_slots,
        era_slot_length=SlotLength(Fraction(byron.slot_duration_ms, 1000)),
        era_safe_zone=StandardSafeZone(2 * k_byron),
        era_genesis_win=2 * k_byron,
    )
    window = compute_stability_window(sg.sg_security_param, sg.sg_active_slot_coeff)
    shelley_params = EraParams(
        era_epoch_size=sg.sg_epoch_length,
        era_slot_length=SlotLength(sg.sg_slot_length.seconds),
        era_safe_zone=StandardSafeZone(window),
        era_genesis_win=window,
    )
    # Byron, then Shelley, Allegra, Mary, Alonzo, Babbage, Conway. Dijkstra's
    # parameters are never reached: its trigger is a protocol version here.
    shape = Shape((byron_params,) + (shelley_params,) * (int(CardanoEra.CONWAY)))
    t = params.cardano_hard_fork_triggers
    triggers = [t.shelley, t.allegra, t.mary, t.alonzo, t.babbage, t.conway]
    return shape, triggers


def _transitions(triggers: list, tip_epoch: int) -> Transitions:
    """The transitions the tip's ledger knows: the ``AtEpoch`` ones already passed, and
    the first one still ahead (``TransitionKnown``); a default-version trigger the
    ledger has not reached ends the list (``TransitionUnknown``).
    """
    epochs: list[int] = []
    for trigger in triggers:
        if not isinstance(trigger, CardanoTriggerHardForkAtEpoch):
            break
        epochs.append(trigger.epoch)
        if trigger.epoch > tip_epoch:
            break
    return Transitions(tuple(epochs))


def _answer_cbor(answer: bytes) -> bytes:
    envelope = json.loads(answer)
    assert envelope["type"] == "EraHistory", envelope.get("type")
    return bytes.fromhex(envelope["cborHex"])


def test_era_history_matches_haskell(devnet_dump) -> None:
    """Haskell's era history round-trips, and vibe builds the same one from the genesis."""
    samples = devnet_dump.samples("era-history")
    if not samples:
        pytest.skip("no consistent era-history sample in the dump")
    shape, triggers = _shape_and_triggers(devnet_dump)
    ends = set()
    for sample in samples:
        haskell = _answer_cbor(sample.answer)
        decoded = decode_interpreter(haskell, N_ERAS)
        assert encode_interpreter(decoded) == haskell, f"sample {sample.name}: re-encoding"

        tip = sample.tip
        slot = tip.get("slot")  # absent at Origin
        summary = summarize(slot, shape, _transitions(triggers, tip.get("epoch", 0)))
        ours = encode_interpreter(Interpreter(summary))
        assert ours == haskell, (
            f"sample {sample.name} at tip slot {slot}:\n  vibe    {ours.hex()}\n"
            f"  haskell {haskell.hex()}\n  haskell decoded {decoded.summary}"
        )
        assert ERA_NAMES[len(summary.eras) - 1] == tip["era"]
        ends.add(summary.eras[-1].era_end)

        if slot is not None:
            epoch, in_epoch, left = run_query(slot_to_epoch(slot), summary)
            assert (epoch, in_epoch, left) == (
                tip["epoch"],
                tip["slotInEpoch"],
                tip["slotsToEpochEnd"],
            ), f"sample {sample.name}"
            first, size = run_query(epoch_to_slot(epoch), summary)
            assert first == slot - tip["slotInEpoch"]
            assert size == in_epoch + left
    print(f"compared {len(samples)} era-history samples, {len(ends)} distinct era ends")
