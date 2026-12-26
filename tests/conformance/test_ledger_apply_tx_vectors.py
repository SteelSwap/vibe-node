"""Frozen ledger-rule vectors: 500 devnet transactions judged by cardano-node 11.2.4.

``tests/conformance/vectors/ledger/apply_tx.jsonl`` holds, in submission
order, every transaction of the m7.0.10 corpus with the verdict of the
11.2.4 mempool path: accepted with its TxId, or rejected with the
``ApplyTxErr`` (show text and N2C CBOR) or the decoder failure. Two Haskell
sources produced each verdict and had to agree before anything was frozen
(``python -m vibe.tools.oracle.apply_tx_vectors``):

* a live cardano-node 11.2.4 whose tip was the snapshot slot ``S``, answering
  ``cardano-cli conway transaction submit`` (row field ``node``). Rows with
  ``stage == "decode"`` never reached the node: ``cardano-cli`` refuses to
  send bytes its own ledger decoder rejects, so their ``node`` verdict is
  cardano-cli 11.2.4's. Sent raw over N2C, the node's codec (consensus
  Shelley/Ledger/Mempool.hs:285-290 inside ouroboros-network
  Ouroboros/Network/Block.hs:477-486) fails the same decode;
* the ledger oracle (infra/ledger-oracle) replaying the same thing offline:
  ``load_snapshot`` of the real snapshot in ``devnet-conway/snapshot/``,
  ``tick`` to ``S + 1`` (Ouroboros.Consensus.Mempool.Impl.Common.tickLedgerState,
  ouroboros-consensus 5.5 Mempool/Impl/Common.hs:338-358), ``apply_tx`` in
  order with the accepted transactions' diffs threaded through
  (Mempool/Update.hs:209-347).

``apply_tx.meta.json`` holds the env and starting state: the snapshot's
digests (equal after a ``snapshot-converter`` Mem -> LSM -> Mem round trip),
the ticked ``NewEpochState`` at ``S + 1`` and the final mempool digests.

The first test checks the frozen file is what both Haskell sources said. The
others run vibe against it; each is a strict-xfail entry naming the module
that will make it pass. Regenerate: infra/ledger-oracle/README.md,
"Ledger-rule vectors".
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest

from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorDeserialiseFailure,
    Version,
    decode_full_decoder,
)
from vibe.cardano.ledger.core.base_types import (
    Globals,
    Network,
    PositiveUnitInterval,
    mk_active_slot_coeff,
    mk_shelley_globals,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).parent / "vectors" / "ledger"
ROWS = [json.loads(x) for x in (VECTORS / "apply_tx.jsonl").read_text().splitlines() if x]
META = json.loads((VECTORS / "apply_tx.meta.json").read_text())
DESERIALISE = re.compile(r'DeserialiseFailure \d+ "[^"]*"')
#: Conway's ``eraProtVerLow``: the version the node decodes a GenTx at
#: (consensus Shelley/Ledger/Mempool.hs:285-290, ``eraDecoder``) and encodes an
#: ``ApplyTxErr`` at for LocalTxSubmission (Shelley/Node/Serialisation.hs:398-401,
#: ``toEraCBOR``; cardano-ledger-core Cardano/Ledger/Core/Era.hs:232-233).
CONWAY = Version(9)
#: Conway's index in ``CardanoEras`` (Ouroboros/Consensus/Cardano/Block.hs:245-258).
CONWAY_INDEX = 6


def test_vectors_are_what_both_haskell_sources_said() -> None:
    """Every frozen verdict is the live node's, and the run's invariants hold."""
    assert len(ROWS) == 500
    assert [r["n"] for r in ROWS] == list(range(500))
    for r in ROWS:
        node = r["node"]
        assert node["accepted"] == r["accepted"], r["n"]
        if r["accepted"]:
            assert re.fullmatch(r"[0-9a-f]{64}", r["txid"])
            assert node["txid"] == r["txid"], r["n"]
        elif r["stage"] == "decode":
            assert node["stage"] == "decode"
            assert node["error"] == DESERIALISE.search(r["err_text"]).group(0)
        else:
            assert node == {"accepted": False, "stage": "node", "error": r["err_text"]}
            assert r["err_cbor"]
    comparison = META["comparison"]
    assert comparison["transactions"] == 500 and comparison["disagreements"] == 0
    assert comparison["accepted"] == sum(r["accepted"] for r in ROWS)
    # The live node's tip stayed at S, so its mempool ticked to S + 1 like the oracle's.
    tip = META["chain"]["tip_slot"]
    assert META["node_tip"]["before"]["slot"] == META["node_tip"]["after"]["slot"] == tip
    assert META["mempool_start"]["slot"] == tip + 1
    # digests(load_snapshot(s)) is stable across a snapshot-converter round trip.
    assert META["snapshot_roundtrip_digests"] == META["snapshot_digests"]
    # The short-signature case Pi used against another entry (2026-05-18) is in the set.
    assert any(r["kind"] == "short_signature" and r["stage"] == "decode" for r in ROWS)


def _conway_tx(cbor: str) -> object:
    from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx

    return decode_full_decoder(CONWAY, "Tx", decode_conway_tx, bytes.fromhex(cbor))


def test_vibe_decodes_and_hashes_the_vectors_like_haskell() -> None:
    """The vibe Conway Tx decoder gives Haskell's TxId for every accepted transaction.

    Haskell: ``txIdTx`` hashes the body's original bytes
    (cardano-ledger-core Cardano/Ledger/Core.hs:671-672).
    """
    for r in ROWS:
        if r["accepted"]:
            tx = _conway_tx(r["cbor"])
            assert tx.tx_id().hex() == r["txid"], r["n"]  # type: ignore[attr-defined]


def test_vibe_rejects_what_haskell_cannot_decode() -> None:
    """A 63-byte vkey signature fails to decode, as in Haskell.

    Haskell: ``WitVKey`` decodes the signature with ``decodeSignedDSIGN``, a
    fixed 64-byte read (cardano-ledger-core Cardano/Ledger/Keys/WitVKey.hs:106-110;
    cardano-binary FixedSizeCodec.hs:51-52). The node never reaches the ledger.
    """
    for r in ROWS:
        if not r["accepted"] and r["stage"] == "decode":
            with pytest.raises(DecoderErrorDeserialiseFailure):
                _conway_tx(r["cbor"])


def _era_local(err_cbor: str) -> bytes:
    """Strip the HFC envelope of an N2C ``ApplyTxErr``: ``[[era index, ApplyTxError]]``.

    Haskell (ouroboros-consensus 5.5, HardFork/Combinator/Serialisation):
    ``encodeEitherMismatch`` wraps a same-era answer in a 1-element list
    (Common.hs:540-550) around ``encodeNS``'s ``[era index, payload]``
    (SerialiseNodeToClient.hs:304-306, 385-387).
    """

    def inner(d: Decoder) -> bytes:
        d.decode_list_len_of(1)
        d.decode_list_len_of(2)
        assert d.decode_word8() == CONWAY_INDEX
        _, raw = d.with_slice(lambda d: d.skip_term())
        return raw

    return decode_full_decoder(CONWAY, "ApplyTxErr", inner, bytes.fromhex(err_cbor))


def test_vibe_apply_tx_error_cbor_round_trips() -> None:
    """Every ledger rejection's CBOR decodes and re-encodes byte-exactly.

    Haskell: ``ApplyTxError ConwayEra`` is the ``NonEmpty`` of
    ``ConwayLedgerPredFailure`` (cardano-ledger-conway Cardano/Ledger/Conway.hs:48-51).
    """
    from vibe.cardano.ledger.api.mempool import ApplyTxError

    for r in ROWS:
        if not r["accepted"] and r["stage"] != "decode":
            raw = _era_local(r["err_cbor"])
            assert ApplyTxError.from_cbor(raw, CONWAY).to_cbor() == raw, r["n"]


def _devnet_globals() -> Globals:
    """``mkShelleyGlobals`` from the fixture's Shelley genesis.

    Every era starts at epoch 0 on this devnet, so the HFC ``EpochInfo`` is the Shelley
    one: fixed 500-slot epochs (``fixedEpochInfo``, cardano-slotting
    EpochInfo/Impl.hs:21-31; Genesis.hs:768-791).
    """
    from vibe.cardano.consensus.blockchain_time import SlotLength
    from vibe.cardano.consensus.hardfork.history.epoch_info import fixed_epoch_info

    g = json.loads((VECTORS / "devnet-conway/env/shelley-genesis.json").read_text())
    asc = PositiveUnitInterval.bound_rational(Fraction(str(g["activeSlotsCoeff"])))
    assert asc is not None
    source = SimpleNamespace(
        sg_security_param=g["securityParam"],
        sg_active_slot_coeff=mk_active_slot_coeff(asc),
        sg_slots_per_kes_period=g["slotsPerKESPeriod"],
        sg_max_kes_evolutions=g["maxKESEvolutions"],
        sg_update_quorum=g["updateQuorum"],
        sg_max_lovelace_supply=g["maxLovelaceSupply"],
        sg_network_id=Network.TESTNET if g["networkId"] == "Testnet" else Network.MAINNET,
        sg_system_start=datetime.fromisoformat(g["systemStart"]),
    )
    ei = fixed_epoch_info(g["epochLength"], SlotLength(Fraction(str(g["slotLength"]))))
    return mk_shelley_globals(source, epoch_info=ei)


def test_vibe_mempool_gives_the_haskell_verdicts() -> None:
    """The vibe MEMPOOL rule, threaded like the node's mempool, gives every verdict.

    Starting state: the ticked ``NewEpochState`` at ``S + 1``
    (``mkMempoolEnv`` / ``mkMempoolState``, Shelley/API/Mempool.hs:363-385);
    each accepted transaction's state feeds the next
    (consensus Mempool/Update.hs:342-347).
    """
    from vibe.cardano.ledger.api import mempool
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    start = META["mempool_start"]
    nes = decode_new_epoch_state(bytes.fromhex(start["nes_cbor"]))
    env = mempool.mk_mempool_env(nes, start["slot"])
    state = mempool.mk_mempool_state(nes)
    globals_ = _devnet_globals()
    for r in ROWS:
        if not r["accepted"] and r["stage"] == "decode":
            continue
        got = mempool.apply_tx_with_full_validation(globals_, env, state, _conway_tx(r["cbor"]))
        if r["accepted"]:
            assert not isinstance(got, mempool.ApplyTxError), r["n"]
            state = got[0]
        else:
            assert isinstance(got, mempool.ApplyTxError), r["n"]
            assert got.to_cbor() == _era_local(r["err_cbor"]), r["n"]


def test_vibe_mempool_instance_gives_the_haskell_verdicts() -> None:
    """The consensus mempool instance (m7.8.9b) gives every verdict, at the right step.

    ``ConwayLedgerSupportsMempool`` in ``pureTryAddTx``'s order (consensus
    Mempool/Update.hs:209-347): ``txMeasurePhase1`` on the state without values, the
    transaction's keys read from the anchor's table and ``applyMempoolDiffs``,
    ``txMeasurePhase2``, ``applyTx`` (``Intervene``, a local client's submission);
    each accepted transaction's diffs are prepended so the next one sees them. The
    stage of each rejection is the one both Haskell sources reported; the bytes are the
    era-local ``ApplyTxError``.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.ledger.supports_mempool import (
        ApplyTxErrException,
        WhetherToIntervene,
    )
    from vibe.cardano.consensus.ledger.tables import unstow_ledger_tables
    from vibe.cardano.consensus.shelley.ledger import (
        ShelleyTransitionInfo,
        TickedShelleyLedgerState,
    )
    from vibe.cardano.consensus.shelley.mempool import (
        CONWAY_LEDGER_SUPPORTS_MEMPOOL as inst,
    )
    from vibe.cardano.consensus.shelley.mempool import ShelleyValidatedTx, mk_shelley_tx
    from vibe.cardano.ledger.eras.shelley.ledger_state import decode_new_epoch_state

    start = META["mempool_start"]
    empty, tables = unstow_ledger_tables(decode_new_epoch_state(bytes.fromhex(start["nes_cbor"])))
    st = TickedShelleyLedgerState(None, ShelleyTransitionInfo(0), empty, {})
    cfg = SimpleNamespace(shelley_ledger_globals=_devnet_globals())
    seen: dict[str, int] = {}
    for r in ROWS:
        if not r["accepted"] and r["stage"] == "decode":
            continue
        tx = mk_shelley_tx(CardanoEra.CONWAY, _conway_tx(r["cbor"]))
        stage, err = None, None
        try:
            stage = "txMeasurePhase1"
            inst.tx_measure_phase1(cfg, inst.forget_ledger_tables(st), tx)
            keys = inst.get_transaction_key_sets(tx)
            st1 = inst.apply_mempool_diffs(tables.read(keys), keys, st)
            stage = "txMeasurePhase2"
            inst.tx_measure_phase2(cfg, st1, tx)
            stage = "applyTx"
            st2, vtx = inst.apply_tx(cfg, WhetherToIntervene.INTERVENE, start["slot"], tx, st1)
        except ApplyTxErrException as e:
            err = e.err
        if r["accepted"]:
            assert err is None, (r["n"], err)
            assert isinstance(vtx, ShelleyValidatedTx) and vtx.tx_id.hex() == r["txid"]
            st = inst.prepend_mempool_diffs(st, st2)
        else:
            assert stage == r["stage"], r["n"]
            assert err.to_cbor() == _era_local(r["err_cbor"]), r["n"]
        seen[stage or "?"] = seen.get(stage or "?", 0) + 1
    assert seen == {"applyTx": 218 + 265, "txMeasurePhase1": 10}, seen
