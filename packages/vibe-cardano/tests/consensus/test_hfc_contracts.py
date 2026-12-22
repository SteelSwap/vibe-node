"""The S3b contract (m7.3.0b) checked against the Haskell node's own golden files.

The golden tests read the ouroboros-consensus Cardano disk goldens
(``vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk/``),
written by the Haskell ``encodeDisk`` of 11.2.4's consensus. They pin the parts
of the contract that are facts about bytes:

* ``ExtLedgerState_*``: a CBOR list of exactly 3 (``encodeExtLedgerState``,
  Extended.hs:411-438), the header state a list of 2 (``encodeHeaderState``),
  the Peras state :data:`DEFAULT_PERAS_STATE_CBOR`, and a telescope whose
  length minus one is the :class:`CardanoEra` index (Dijkstra, index 7, is
  ``UnsupportedEra``);
* ``Block_*``: the hard fork envelope ``[tag, block]`` and the tag-to-era map
  of ``CardanoBlock``'s disk codec (Cardano/Node.hs:159-205).

The unit tests pin the contract's shape against the Haskell declarations
(constructor names and field order), which later modules must not change.
"""

from __future__ import annotations

import asyncio
import dataclasses
import os
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.consensus.blockchain_time import (
    CURRENT_SLOT_UNKNOWN,
    RelativeTime,
    slot_length_from_millisec,
    slot_length_from_sec,
)
from vibe.cardano.consensus.hardfork.cardano.eras import (
    CardanoEra,
    UnknownBlockTag,
    UnsupportedEra,
    block_tag_of_era,
    era_of_block_tag,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.cardano.protocol_params import cardano_protocol_version
from vibe.cardano.consensus.hardfork.combinator.state import Current, HardForkState, Past
from vibe.cardano.consensus.hardfork.history.epoch_info import epoch_info_range
from vibe.cardano.consensus.hardfork.history.summary import INIT_BOUND
from vibe.cardano.consensus.in_future_check import DEFAULT_CLOCK_SKEW, clock_skew_in_seconds
from vibe.cardano.consensus.ledger.extended import (
    DEFAULT_PERAS_STATE,
    DEFAULT_PERAS_STATE_CBOR,
    ExtLedgerState,
    ExtValidationError,
    ExtValidationErrorHeader,
    ExtValidationErrorLedger,
    ExtValidationErrorPerasCertInBlock,
    ExtValidationErrorPerasEpochContextResolver,
    PerasEpochContextResolver,
    TickedExtLedgerState,
)
from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.testing.fakes.clock import FakeBlockchainTime, FakeClock
from vibe.cardano.testing.fakes.hardfork import fixed_epoch_info

REPO_ROOT = Path(__file__).resolve().parents[4]
DISK_GOLDENS = (
    REPO_ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
)


def _golden(name: str) -> bytes:
    path = DISK_GOLDENS / name
    if not path.is_file():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell golden {path}: check out submodules")
        pytest.skip(f"Haskell golden {name} not checked out (git submodule update)")
    return path.read_bytes()


# --- a test-local CBOR item walker (structure only; no decoding) -------------


def _head(data: bytes, off: int) -> tuple[int, int | None, int]:
    """Major type, argument (``None`` = indefinite) and offset after the head."""
    initial = data[off]
    major, info = initial >> 5, initial & 0x1F
    off += 1
    if info < 24:
        return major, info, off
    if info in (24, 25, 26, 27):
        n = 1 << (info - 24)
        return major, int.from_bytes(data[off : off + n], "big"), off + n
    if info == 31:
        return major, None, off
    raise ValueError(f"reserved CBOR additional info {info} at {off - 1}")


def _skip(data: bytes, off: int) -> int:
    """Offset just past the CBOR data item that starts at ``off``."""
    major, arg, off = _head(data, off)
    if major in (0, 1, 7):
        return off
    if major in (2, 3):
        if arg is None:
            while data[off] != 0xFF:
                off = _skip(data, off)
            return off + 1
        return off + arg
    if major == 6:
        return _skip(data, off)
    per_entry = 2 if major == 5 else 1
    if arg is None:
        while data[off] != 0xFF:
            off = _skip(data, off)
        return off + 1
    for _ in range(arg * per_entry):
        off = _skip(data, off)
    return off


def _list_items(data: bytes, off: int = 0) -> list[bytes]:
    """The encoded items of the definite-length list at ``off``."""
    major, n, off = _head(data, off)
    assert major == 4 and n is not None, f"expected a definite list, got major {major}"
    items = []
    for _ in range(n):
        end = _skip(data, off)
        items.append(data[off:end])
        off = end
    return items


# --- golden: ExtLedgerState ---------------------------------------------------

EXT_LEDGER_STATE_ERAS = [
    ("ExtLedgerState_Byron", CardanoEra.BYRON),
    ("ExtLedgerState_Shelley", CardanoEra.SHELLEY),
    ("ExtLedgerState_Allegra", CardanoEra.ALLEGRA),
    ("ExtLedgerState_Mary", CardanoEra.MARY),
    ("ExtLedgerState_Alonzo", CardanoEra.ALONZO),
    ("ExtLedgerState_Babbage", CardanoEra.BABBAGE),
    ("ExtLedgerState_Conway", CardanoEra.CONWAY),
]


@pytest.mark.golden
@pytest.mark.parametrize(("name", "era"), EXT_LEDGER_STATE_ERAS)
def test_ext_ledger_state_golden_has_three_fields_and_era_index(
    name: str, era: CardanoEra
) -> None:
    """``encodeExtLedgerState`` writes ``[ledger, header, peras]``; telescope length = era + 1."""
    data = _golden(name)
    fields = _list_items(data)
    assert len(fields) == 3
    assert sum(map(len, fields)) + 1 == len(data)  # one-byte list head, nothing trailing

    telescope, header_state, peras_state = fields
    assert peras_state == DEFAULT_PERAS_STATE_CBOR
    assert len(_list_items(header_state)) == 2  # [WithOrigin AnnTip, ChainDepState]

    eras = _list_items(telescope)
    assert era_of_index(len(eras) - 1) is era
    for past in eras[:-1]:
        start, end = _list_items(past)  # Past: [start Bound, end Bound]
        assert len(_list_items(start)) == len(_list_items(end))
    current = _list_items(eras[-1])
    assert len(current) == 2  # Current: [start Bound, state]
    # Bound fields: time, slot, epoch, next Peras round (Summary.hs:90-101).
    assert len(_list_items(current[0])) == len(dataclasses.fields(INIT_BOUND))


@pytest.mark.golden
def test_ext_ledger_state_dijkstra_golden_is_unsupported_era() -> None:
    """A Dijkstra telescope (8 entries) maps to ``UnsupportedEra``, never a Conway guess."""
    fields = _list_items(_golden("ExtLedgerState_Dijkstra"))
    assert len(fields) == 3
    eras = _list_items(fields[0])
    assert len(eras) == 8
    with pytest.raises(UnsupportedEra):
        era_of_index(len(eras) - 1)


# --- golden: hard fork block envelope tags -----------------------------------

BLOCK_TAGS = [
    ("Block_Byron_EBB", CardanoEra.BYRON, True),
    ("Block_Byron_regular", CardanoEra.BYRON, False),
    ("Block_Shelley", CardanoEra.SHELLEY, False),
    ("Block_Allegra", CardanoEra.ALLEGRA, False),
    ("Block_Mary", CardanoEra.MARY, False),
    ("Block_Alonzo", CardanoEra.ALONZO, False),
    ("Block_Babbage", CardanoEra.BABBAGE, False),
    ("Block_Conway", CardanoEra.CONWAY, False),
]


@pytest.mark.golden
@pytest.mark.parametrize(("name", "era", "is_ebb"), BLOCK_TAGS)
def test_block_golden_tag_maps_to_era(name: str, era: CardanoEra, is_ebb: bool) -> None:
    """The ``[tag, block]`` envelope's tag decodes to the golden's era, and back."""
    data = _golden(name)
    items = _list_items(data)
    assert len(items) == 2
    major, tag, _ = _head(items[0], 0)
    assert major == 0 and tag is not None
    assert era_of_block_tag(tag) == (era, is_ebb)
    assert block_tag_of_era(era, is_ebb=is_ebb) == tag


# --- unit: era index edges ----------------------------------------------------


@pytest.mark.unit
def test_dijkstra_tag_and_unknown_tags() -> None:
    """Tag 8 (Dijkstra) is ``UnsupportedEra``; tags past it are ``UnknownBlockTag``."""
    with pytest.raises(UnsupportedEra):
        era_of_block_tag(8)
    with pytest.raises(UnknownBlockTag):
        era_of_block_tag(9)
    with pytest.raises(ValueError):
        block_tag_of_era(CardanoEra.CONWAY, is_ebb=True)


# --- unit: contract shapes that mirror Haskell declarations ------------------


@pytest.mark.unit
def test_ext_validation_error_has_the_four_haskell_constructors() -> None:
    """``ExtValidationError`` (Extended.hs:94-99) has exactly these four constructors."""
    ctors = {c.__name__ for c in ExtValidationError.__subclasses__()}
    assert ctors == {
        "ExtValidationErrorLedger",
        "ExtValidationErrorHeader",
        "ExtValidationErrorPerasEpochContextResolver",
        "ExtValidationErrorPerasCertInBlock",
    }
    for ctor in (
        ExtValidationErrorLedger,
        ExtValidationErrorHeader,
        ExtValidationErrorPerasEpochContextResolver,
        ExtValidationErrorPerasCertInBlock,
    ):
        assert ctor("x").error == "x"


@pytest.mark.unit
def test_ext_ledger_state_field_order_matches_haskell() -> None:
    """``ExtLedgerState`` (Extended.hs:120-125) and its ticked form (:206-211)."""
    assert [f.name for f in dataclasses.fields(ExtLedgerState)] == [
        "ledger_state",
        "header_state",
        "peras_state",
    ]
    assert [f.name for f in dataclasses.fields(TickedExtLedgerState)] == [
        "ticked_ledger_state",
        "ledger_view",
        "ticked_header_state",
        "ticked_peras_state",
    ]
    assert ExtLedgerState("l", "h").peras_state == DEFAULT_PERAS_STATE
    assert DEFAULT_PERAS_STATE.peras_epoch_context_resolver == PerasEpochContextResolver()
    assert DEFAULT_PERAS_STATE.latest_peras_cert_on_chain_round is None


@pytest.mark.unit
def test_telescope_current_era_is_past_length() -> None:
    """``HardForkState``'s current era is the number of past eras."""
    st = HardForkState(
        past=(Past(INIT_BOUND, INIT_BOUND),) * 6,
        current=Current(INIT_BOUND, "conway"),
    )
    assert st.era is CardanoEra.CONWAY
    dijkstra = HardForkState(past=(Past(INIT_BOUND, INIT_BOUND),) * 7, current=st.current)
    with pytest.raises(UnsupportedEra):
        _ = dijkstra.era


@pytest.mark.unit
def test_protocol_version_and_clock_skew_constants() -> None:
    """cardano-node 11.2.4 ``cardanoProtocolVersion``; ``defaultClockSkew`` = 2 s."""
    assert cardano_protocol_version(False) == ProtVer(11, 6)
    assert cardano_protocol_version(True) == ProtVer(12, 0)
    assert DEFAULT_CLOCK_SKEW.seconds == 2
    # ``realToFrac :: Double -> NominalDiffTime`` floors to picoseconds (Data.Fixed).
    assert clock_skew_in_seconds(0.1).seconds == Fraction(1, 10)
    assert clock_skew_in_seconds(Fraction(1, 3)).seconds == Fraction(333_333_333_333, 10**12)


# --- unit: the fakes ------------------------------------------------------------


@pytest.mark.unit
def test_fixed_epoch_info() -> None:
    """``fixedEpochInfo`` (EpochInfo/Impl.hs:21-47): ``first = e * size``, ``epoch = s // size``."""
    ei = fixed_epoch_info(86400, slot_length_from_sec(1))
    assert ei.epoch_info_first(3) == 259200
    assert ei.epoch_info_epoch(259199) == 2
    assert ei.epoch_info_epoch(259200) == 3
    assert epoch_info_range(ei, 3) == (259200, 345599)
    devnet = fixed_epoch_info(500, slot_length_from_millisec(200))
    assert devnet.epoch_info_slot_to_relative_time(7) == RelativeTime(Fraction(7, 5))
    # Haskell does not validate the size; ``div`` by zero fails on use (Impl.hs:45-47).
    with pytest.raises(ZeroDivisionError):
        fixed_epoch_info(0, slot_length_from_sec(1)).epoch_info_epoch(1)


@pytest.mark.unit
def test_fake_clock_and_blockchain_time() -> None:
    """``FakeClock`` moves only when told; waiters wake when it reaches their time."""

    async def scenario() -> None:
        clock = FakeClock()
        await clock.system_time_wait()
        assert await clock.system_time_current() == RelativeTime(Fraction(0))
        waiter = asyncio.create_task(clock.wait_until(RelativeTime(Fraction(3, 2))))
        await clock.advance(1)
        await asyncio.sleep(0)
        assert not waiter.done()
        await clock.advance(Fraction(1, 2))
        await asyncio.wait_for(waiter, 1)
        assert clock.now == RelativeTime(Fraction(3, 2))

    asyncio.run(scenario())
    bt = FakeBlockchainTime(CURRENT_SLOT_UNKNOWN)
    assert bt.get_current_slot() is CURRENT_SLOT_UNKNOWN
    bt.current_slot = 42
    assert bt.get_current_slot() == 42
