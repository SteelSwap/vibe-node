"""Block differential (m7.0.11a, VNODE-560): vibe against frozen Haskell block verdicts.

The Haskell side is frozen by ``python -m vibe.tools.oracle.block_vectors``
from the pinned e5 ledger-oracle image: a real 11.2.4 chain (a
db-synthesizer ImmutableDB with ledger snapshots along it) and the
``apply_block`` verdict (the LedgerDB forker's ``tickThenApply`` and
``tickThenReapply``, ouroboros-consensus Storage/LedgerDB/Forker.hs:424-457)
of every case :mod:`vibe.tools.conformance.blockdiff` builds from it. These
tests run offline:

* the frozen side is self-consistent: every chunk's CRC and header hash,
  every case's block bytes, the meta's counts and hash, and the
  Haskell-vs-Haskell control (``apply_block`` from the first snapshot
  reaches the digests and tip db-analyser stored at every later snapshot);
* the Haskell verdict classes the harness relies on (a flipped KES
  signature is ``InvalidKesSignatureOCERT``, an indefinite-length body
  fails BBODY's hash and size checks, a duplicate or an orphan fails the
  envelope's ``UnexpectedBlockNo``);
* vibe's chain sink, the node's ChainDB since the M7.6.9d cutover
  (``openChainDB``: ChainSel, the V2 LedgerDB on ``ExtLedgerState``, the
  VolatileDB with the ``HardForkBlock`` codec and the real Conway era ledger,
  from db-analyser's slot-0 snapshot), agrees on the tip after every block of
  the valid chain, the chain with duplicates and the chain with flipped-KES
  headers; rejects each of the 108 flips with Haskell's full constructor path
  and the ``BlockItself`` punishment (EVID-MISS-1); and its LedgerDB's
  ``ExtLedgerState`` is db-analyser's, byte for byte, at slots 671, 1293 and
  1812;
* vibe's ledger sink (the LedgerDB's ``ApplyBlock ExtLedgerState`` over the
  HFC and the era ledgers) is compared case by case: the verdict, a rejection's
  constructor path down to the era error and, for a ``BlockTransitionError``,
  every failure's constructors in Haskell's order, and an accepted block's state
  digests, through the Shelley ledger glue (m7.4.25): all 659 cases agree.

The frozen-side checks and the ledger sink run over both frozen chains: the
m7.0.11a chain above and m7.4.25's ``devnet-conway-tx-chain`` (a live producer
node's chain whose blocks carry transactions, Plutus and ``IsValid = False``
ones among them; infra/devnet/scripts/tx_block_chain.py), 379 cases, all of
which agree; and M7.0.11c's ``devnet-live-chain`` (node 1's ImmutableDB from
two live 11.2.4 nodes forging under a transaction load and partitions,
infra/devnet/scripts/chaindb_capture.sh), whose cases add ``body_swap``: a
block with the body of another block of the same chain, both with
transactions. The chain sinks and the harness tests use the m7.0.11a chain.
BBODY on its own (m7.4.22) is compared in test_bbody_differential.py, the
states along the chain and at the db-analyser snapshots in
test_era_ledger_matches_haskell.py.
"""

from __future__ import annotations

import functools
import hashlib
import json
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state, encode_header_state
from vibe.cardano.storage.chain_db.api import Invalidity
from vibe.cardano.storage.chain_db.chain_sel_types import (
    AddBlockValidation,
    AddedToCurrentChain,
    IgnoreBlockAlreadyInVolatileDB,
    IgnoreBlockOlderThanImmTip,
    IgnoreInvalidBlock,
    InvalidBlock,
)
from vibe.tools.conformance.blockdiff import (
    BlockCase,
    ChainBlock,
    ChainSelSink,
    HaskellVerdict,
    LibraryExtLedgerSink,
    VibeVerdict,
    chain_scenario,
    compare_digests,
    compare_verdicts,
    haskell_atoms,
    haskell_failure_spines,
    haskell_spine,
    ledger_digests,
    load_cases,
    read_immutable,
    through_leaf,
    vibe_atoms,
    vibe_err_path,
    vibe_failure_spines,
)
from vibe.tools.oracle.block_vectors import render
from vibe.tools.oracle.ledger import is_pinned

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[4]
VECTORS = ROOT / "tests/conformance/vectors/block"
CHAIN = VECTORS / "devnet-conway-chain"


@dataclass(frozen=True, slots=True)
class Frozen:
    """One frozen chain: its directory, its verdicts and what the frozen side holds."""

    name: str
    verdicts: str
    meta: str
    blocks: int
    cases: int
    control_slots: tuple[int, ...]


FROZEN = {
    f.name: f
    for f in (
        Frozen("devnet-conway-chain", "verdicts.jsonl", "verdicts.meta.json", 109, 659,
               (671, 1293, 1812)),
        Frozen("devnet-conway-tx-chain", "tx-chain-verdicts.jsonl", "tx-chain-verdicts.meta.json",
               64, 379, (171, 746, 1214, 1462)),
        Frozen("devnet-live-chain", "live-chain-verdicts.jsonl", "live-chain-verdicts.meta.json",
               45, 267, (839, 1564)),
    )
}  # fmt: skip


@functools.cache
def _frozen(name: str) -> tuple[Frozen, Path, list[ChainBlock], list[BlockCase], dict, bytes]:
    """``(spec, chain dir, blocks, cases, meta, foreign body)`` of a frozen chain."""
    f = FROZEN[name]
    d = VECTORS / name
    return (
        f,
        d,
        read_immutable(d / "immutable"),
        load_cases(VECTORS / f.verdicts),
        json.loads((VECTORS / f.meta).read_text()),
        (d / "foreign-body.cbor").read_bytes(),
    )


KINDS = (
    "valid",
    "valid-reapply",
    "kes_flip",
    "body_indefinite",
    "foreign_body",
    "duplicate",
    "orphan",
)
BODY_SWAP_CHAINS = ("devnet-live-chain",)
"""The chains whose cases include ``body_swap`` (M7.0.11c: non-empty bodies swapped within one chain)."""
CHAIN_KINDS = tuple(
    (name, kind)
    for name in FROZEN
    for kind in KINDS + (("body_swap",) if name in BODY_SWAP_CHAINS else ())
)


@pytest.fixture(scope="module")
def chain() -> list[ChainBlock]:
    return read_immutable(CHAIN / "immutable")


@pytest.fixture(scope="module")
def cases() -> list[BlockCase]:
    return load_cases(VECTORS / "verdicts.jsonl")


@pytest.fixture(scope="module")
def meta() -> dict:
    return json.loads((VECTORS / "verdicts.meta.json").read_text())


@pytest.fixture(scope="module")
def foreign() -> bytes:
    return (CHAIN / "foreign-body.cbor").read_bytes()


def _kind(c: BlockCase) -> str:
    return c.kind if c.mode == "validate" else f"{c.kind}-{c.mode}"


# ---------------------------------------------------------------------------
# The frozen Haskell side
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", FROZEN)
def test_chain_json_lists_the_immutable_db(name: str) -> None:
    f, d, chain, *_ = _frozen(name)
    listed = json.loads((d / "chain.json").read_text())
    assert [(b["slot"], b["block_no"]) for b in listed["blocks"]] == [
        (b.slot, b.index) for b in chain
    ]
    assert len(chain) == f.blocks
    for s in listed["snapshots"]:
        assert (d / "snapshot" / s["snapshot"] / "state").is_file()


def test_read_immutable_refuses_a_changed_chunk(tmp_path: Path) -> None:
    """A chunk whose bytes changed fails its secondary-index CRC before any verdict is read."""
    imm = tmp_path / "immutable"
    shutil.copytree(CHAIN / "immutable", imm)
    chunk = imm / "00001.chunk"
    raw = bytearray(chunk.read_bytes())
    raw[len(raw) // 2] ^= 0x01
    chunk.write_bytes(bytes(raw))
    with pytest.raises(ValueError, match="00001.chunk entry .*: CRC mismatch"):
        read_immutable(imm)


@pytest.mark.parametrize("name", FROZEN)
def test_every_case_rebuilds_its_block(name: str) -> None:
    _f, _d, chain, cases, _meta, foreign = _frozen(name)
    for c in cases:
        c.block_bytes(chain, foreign)  # raises on a SHA-256 mismatch


@pytest.mark.parametrize("name", FROZEN)
def test_meta_matches_verdicts(name: str) -> None:
    f, _d, _chain, cases, meta, foreign = _frozen(name)
    text = (VECTORS / f.verdicts).read_text()
    assert render(cases) == text
    assert meta["verdicts_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert meta["cases"] == len(cases) == f.cases
    assert meta["chain"] == name
    assert is_pinned(meta["oracle"]["image_id"])
    assert hashlib.sha256(foreign).hexdigest() == meta["foreign_body"]["sha256"]


@pytest.mark.parametrize("name", FROZEN)
def test_control_apply_block_reproduces_db_analyser(name: str) -> None:
    """``apply_block`` from the first snapshot reaches every later snapshot's tip and digests."""
    f, _d, _chain, cases, meta, _foreign = _frozen(name)
    valid = {c.block: c.haskell for c in cases if c.kind == "valid" and c.mode == "validate"}
    assert tuple(c["slot"] for c in meta["control"]) == f.control_slots
    for ctl in meta["control"]:
        assert ctl["tip_equal"], ctl
        assert all(ctl["digests_equal"].values()), ctl
        assert dict(valid[ctl["block"]].digests) == ctl["digests"]


@pytest.mark.parametrize("name", FROZEN)
def test_reapply_reaches_the_validated_state(name: str) -> None:
    """``tickThenReapply`` of a valid block gives ``tickThenApply``'s state, digest for digest."""
    cases = _frozen(name)[3]
    by = {(c.block, c.mode): c.haskell for c in cases if c.kind == "valid"}
    for (block, mode), h in by.items():
        if mode == "reapply":
            assert h == by[(block, "validate")], block


@pytest.mark.parametrize("name", FROZEN)
def test_valid_blocks_extend_the_tip(name: str) -> None:
    _f, _d, chain, cases, _meta, _foreign = _frozen(name)
    for c in cases:
        if c.kind == "valid":
            b = chain[c.block]
            assert c.haskell.accepted
            assert (c.haskell.tip_slot, c.haskell.tip_hash, c.haskell.block_no) == (
                b.slot,
                b.hash.hex(),
                b.index,
            )


EXPECTED_PATHS = {
    "kes_flip": (
        "ExtValidationErrorHeader",
        "HeaderProtocolError",
        "HardForkValidationErrFromEra",
        "conway",
        "InvalidKesSignatureOCERT",
    ),
    "body_indefinite": (
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        "InvalidBodyHashBBODY",
    ),
    "duplicate": ("ExtValidationErrorHeader", "HeaderEnvelopeError", "UnexpectedBlockNo"),
    "orphan": ("ExtValidationErrorHeader", "HeaderEnvelopeError", "UnexpectedBlockNo"),
    "foreign_body": (
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        "LedgersFailure",
    ),
    # The donor's transactions spend outputs b's parent state does not hold (or
    # holds spent), so LEDGERS fails before BBODY's body-hash check is listed.
    "body_swap": (
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        "LedgersFailure",
    ),
}


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        (n, k)
        for n in FROZEN
        for k in sorted(EXPECTED_PATHS)
        if k != "body_swap" or n in BODY_SWAP_CHAINS
    ],
)
def test_haskell_rejection_classes(name: str, kind: str) -> None:
    """The constructor paths Haskell gives each mutation (what vibe must reproduce)."""
    _f, _d, chain, cases, _meta, _foreign = _frozen(name)
    mine = [c for c in cases if c.kind == kind]
    assert mine
    ledger_first = 0
    for c in mine:
        h = c.haskell
        assert not h.accepted and h.stage == "tickThenApply", c.case_id
        if kind in ("duplicate", "orphan") and h.err_path[0] == "ExtValidationErrorLedger":
            # The ledger runs before the header envelope (``applyHelper``,
            # Ledger/Extended.hs:288-301): a duplicate or orphan whose transactions
            # fail against the parent's state is a LEDGERS error, not UnexpectedBlockNo.
            assert not chain[c.block].body.startswith(b"\x80"), c.case_id
            assert h.err_path[:5] == EXPECTED_PATHS["foreign_body"], c.case_id
            ledger_first += 1
            continue
        assert h.err_path[: len(EXPECTED_PATHS[kind])] == EXPECTED_PATHS[kind], c.case_id
        if kind == "body_indefinite":
            # One more byte than the header claims: BBODY reports both checks.
            assert (
                "WrongBlockBodySizeBBODY Mismatch (RelEQ) {supplied: 5, expected: 4}" in h.err_text
            )
        if kind == "foreign_body":
            assert "InvalidBodyHashBBODY" in h.err_text and "WrongBlockBodySizeBBODY" in h.err_text
        if kind == "body_swap":
            # Two bodies of one chain, both non-empty: the hash differs, and the
            # size check fails exactly when the sizes do.
            assert c.donor is not None and c.donor != c.block, c.case_id
            assert "InvalidBodyHashBBODY" in h.err_text, c.case_id
            sizes_differ = len(chain[c.donor].body) != len(chain[c.block].body)
            assert ("WrongBlockBodySizeBBODY" in h.err_text) == sizes_differ, c.case_id
    # Only the transaction chain has them: the duplicates of blocks 1 to 5 (their
    # inputs are spent) and the orphans 2, 4 and 5 (block 2's script outputs and
    # block 4's delegation do not exist yet; orphan 3's transactions spend block 1's
    # outputs, so it reaches the envelope).
    # The live two-node chain (M7.0.11c): one payment per block, each spending the
    # previous one's change, so a duplicate (inputs spent) or an orphan (inputs
    # not yet created) of a block with a transaction fails LEDGERS.
    expected_ledger_first = {
        "devnet-conway-tx-chain": {"duplicate": 5, "orphan": 3},
        "devnet-live-chain": {"duplicate": 20, "orphan": 14},
    }.get(name, {})
    assert ledger_first == expected_ledger_first.get(kind, 0)


# ---------------------------------------------------------------------------
# vibe: the chain sink over the node's ChainDB (openChainDB, real era ledgers)
# ---------------------------------------------------------------------------

CONTROL_BLOCKS = (51, 84, 108)
"""The chain blocks of the db-analyser control snapshots (slots 671, 1293, 1812)."""


@pytest.fixture
def chain_sel_sink() -> Iterator[ChainSelSink]:
    sink = ChainSelSink(CHAIN)
    try:
        yield sink
    finally:
        sink.close()


def _run_chain(sink: ChainSelSink, steps) -> None:  # noqa: ANN001
    for step in steps:
        sink.add_block(step.raw)
        tip = sink.tip()
        got = (tip.point.slot, tip.point.hash, tip.block_number)
        want = (step.tip_slot, step.tip_hash, step.tip_block_no)
        assert got == want, f"after {step.label}: vibe tip {got}, Haskell tip {want}"


def _of(sink: ChainSelSink, *types: type) -> list:
    return [e for e in sink.events() if isinstance(e, types)]


def _invalid_blocks(sink: ChainSelSink) -> list[InvalidBlock]:
    return [
        e.event
        for e in sink.events()
        if isinstance(e, AddBlockValidation) and isinstance(e.event, InvalidBlock)
    ]


def test_chain_sel_sink_opens_through_open_chain_db(
    chain_sel_sink: ChainSelSink, chain: list[ChainBlock]
) -> None:
    """The sink's ChainDB is ``openChainDB``'s (m7.6.9c): ``openDBInternal``'s open traces in
    Haskell's order (Storage/ChainDB/Impl.hs:165-231), the ImmutableDB tip block 0, an empty
    ``cdbChain`` anchored there, and the LedgerDB's state the slot-0 snapshot's.
    """
    from vibe.cardano.network.block import Point
    from vibe.cardano.storage.chain_db.impl import ChainDbRecord
    from vibe.cardano.storage.chain_db.types import OpenedDB, OpenedImmutableDB, TraceOpenEvent

    assert isinstance(chain_sel_sink.chain_db, ChainDbRecord)
    opens = [e.event for e in chain_sel_sink.trace if isinstance(e, TraceOpenEvent)]
    assert [type(e).__name__ for e in opens] == [
        "StartedOpeningDB",
        "StartedOpeningImmutableDB",
        "OpenedImmutableDB",
        "StartedOpeningVolatileDB",
        "OpenedVolatileDB",
        "StartedOpeningLgrDB",
        "OpenedLgrDB",
        "OpenedDB",
    ]
    block0 = Point(chain[0].slot, chain[0].hash)
    assert next(e for e in opens if isinstance(e, OpenedImmutableDB)).immutable_tip == block0
    opened = next(e for e in opens if isinstance(e, OpenedDB))
    assert (opened.immutable_tip, opened.tip) == (block0, block0)
    assert chain_sel_sink.top_level_config.protocol.k == 5
    want = decode_ext_ledger_state((CHAIN / "snapshot/0_db-analyser/state").read_bytes())
    assert encode_header_state(chain_sel_sink.current_ledger().header_state) == (
        encode_header_state(want.header_state)
    )


def test_chain_sel_sink_valid_chain(
    chain_sel_sink: ChainSelSink, chain: list[ChainBlock], cases: list[BlockCase], meta: dict
) -> None:
    """Block 0 is the ImmutableDB tip (ignored, CS:433-434); each later block becomes the tip.

    Haskell: the 108 ``valid`` verdicts accept every block on its parent's state
    (``verdicts.meta.json`` counts), so ``chainSelectionForBlock`` adopts each.
    """
    assert meta["counts"]["valid"] == {"accepted": 108, "rejected": 0}
    _run_chain(chain_sel_sink, chain_scenario(chain, cases, kinds=()))
    assert [e.point.hash for e in _of(chain_sel_sink, IgnoreBlockOlderThanImmTip)] == [
        chain[0].hash
    ]
    added = _of(chain_sel_sink, AddedToCurrentChain)
    assert [e.info.new_tip_point.hash for e in added] == [b.hash for b in chain[1:]]
    assert not _invalid_blocks(chain_sel_sink)
    assert not chain_sel_sink.punishments
    with pytest.raises(NotImplementedError, match="LibraryExtLedgerSink"):
        chain_sel_sink.digests()


def test_chain_sel_sink_duplicates(
    chain_sel_sink: ChainSelSink, chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """A duplicate never moves the tip. The duplicate of block 0 is older than the
    immutable tip; every other one is already in the VolatileDB (CS:433-437; the
    immutable block number is the anchor of the newest-``k`` fragment, CS:428).
    """
    _run_chain(chain_sel_sink, chain_scenario(chain, cases, kinds=("duplicate",)))
    ignored = [
        (type(e).__name__, e.point.hash)
        for e in _of(chain_sel_sink, IgnoreBlockOlderThanImmTip, IgnoreBlockAlreadyInVolatileDB)
    ]
    want = [("IgnoreBlockOlderThanImmTip", chain[0].hash)] * 2 + [
        ("IgnoreBlockAlreadyInVolatileDB", b.hash) for b in chain[1:-1]
    ]
    assert ignored == want
    # Past k blocks the immutable block number is the anchor of the newest k, not the
    # ImmutableDB's tip (block 0): block 103 (tip 108, k 5) is older, block 104 is a member.
    k = chain_sel_sink.top_level_config.protocol.k
    anchor, member = chain[-1 - k], chain[-k]
    n = len(chain_sel_sink.events())
    chain_sel_sink.add_block(anchor.raw)
    chain_sel_sink.add_block(member.raw)
    again = chain_sel_sink.events()[n:]
    assert [
        (type(e).__name__, e.point.hash)
        for e in again
        if isinstance(e, (IgnoreBlockOlderThanImmTip, IgnoreBlockAlreadyInVolatileDB))
    ] == [
        ("IgnoreBlockOlderThanImmTip", anchor.hash),
        ("IgnoreBlockAlreadyInVolatileDB", member.hash),
    ]
    assert chain_sel_sink.tip().point.hash == chain[-1].hash
    assert not _invalid_blocks(chain_sel_sink)
    assert not chain_sel_sink.punishments


def test_chain_sel_sink_followers_serve_haskells_headers(
    chain_sel_sink: ChainSelSink, chain: list[ChainBlock]
) -> None:
    """A follower of the opened ChainDB serves Haskell's header bytes and nested context.

    ``getBlockComponentFromHeader`` (Follower.hs:313-348) answers ``GetRawHeader``,
    ``GetNestedCtxt`` and ``GetHeaderSize`` of an in-memory header with the
    ChainDB's ``unnest`` (``encodeDiskDep``), which ``chain_db_open`` sets to
    ``unnest_header``. Block 0 comes from the ImmutableDB, the others from
    ``cdbChain`` in memory (no copy runs here). Each must equal the header
    slice of Haskell's secondary index and the Conway context, which chain-sync
    serves to peers after the 6.9d cutover.
    """
    import asyncio

    from vibe.cardano.network.block import AddBlock, RollBack
    from vibe.cardano.serialization.cardano_block import NestedCtxt
    from vibe.cardano.storage.chain_db.follower import ChainType
    from vibe.cardano.storage.immutable_db.api import BlockComponent, GetApply, GetPure
    from vibe.core.resource_registry import with_registry

    n = 9
    for b in chain[1:n]:
        chain_sel_sink.add_block(b.raw)
    assert chain_sel_sink.tip().point.hash == chain[n - 1].hash
    in_memory = chain_sel_sink.cdb.cdb_chain.read().ic_without_time
    assert in_memory.length() == n - 1
    spec: object = GetPure(())
    for c in (
        BlockComponent.GET_HASH,
        BlockComponent.GET_RAW_HEADER,
        BlockComponent.GET_NESTED_CTXT,
        BlockComponent.GET_HEADER_SIZE,
    ):
        spec = GetApply(GetApply(GetPure(lambda acc: lambda x: (*acc, x)), spec), c)

    async def follow() -> list[object]:
        with with_registry() as reg:
            f = await chain_sel_sink.chain_db.new_follower(reg, ChainType.SelectedChain, spec)
            got: list[object] = []
            while (u := await f.follower_instruction()) is not None:
                got.append(u)
            await f.follower_close()
            return got

    got = asyncio.run(follow())
    assert isinstance(got[0], RollBack)
    assert all(isinstance(u, AddBlock) for u in got[1:])
    assert [u.block for u in got[1:]] == [
        (b.hash, b.header, NestedCtxt(6), b.header_size) for b in chain[:n]
    ]


def test_chain_sel_sink_rejects_kes_flips(
    chain_sel_sink: ChainSelSink, chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """Every flipped-KES header extending the tip is rejected with Haskell's constructor path.

    ``validateCandidate`` (CS:1292-1345) runs the forker's ``tickThenApply``, whose
    ``validateHeader`` fails ``validateKESSignature`` (Praos.hs:608-646): the
    trace has ``InvalidBlock e pt`` at the flipped block (CS:1320) with ``e`` the
    frozen Haskell ``err_path`` in full, and the punishment is ``BlockItself``
    (CS:1331-1340). The legacy ChainDB adopted every flip (EVID-MISS-1); it is deleted.
    """
    flips = [c for c in cases if c.kind == "kes_flip"]
    assert len(flips) == 108
    _run_chain(chain_sel_sink, chain_scenario(chain, cases, kinds=("kes_flip",)))
    invalid = _invalid_blocks(chain_sel_sink)
    assert len(invalid) == len(flips)
    for c, ev in zip(flips, invalid, strict=True):
        raw = c.block_bytes(chain)
        b = chain[c.block]
        assert (ev.point.slot, ev.point.hash) == (b.slot, _header_hash(raw, b)), c.case_id
        assert vibe_err_path(ev.error) == c.haskell.err_path, c.case_id
        assert c.haskell.err_path[: len(EXPECTED_PATHS["kes_flip"])] == EXPECTED_PATHS["kes_flip"]
    assert chain_sel_sink.punishments == [
        (ev.point.hash, Invalidity.BlockItself) for ev in invalid
    ]


def test_chain_sel_sink_readd_of_an_invalid_block(
    chain_sel_sink: ChainSelSink, chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """A rejected block given again is already in the VolatileDB (it was stored before it
    was validated, and ``isMember`` is checked before ``cdbInvalid``, CS:435-447): the
    second add is ``IgnoreBlockAlreadyInVolatileDB``, not ``IgnoreInvalidBlock``, and
    there is no second punishment.
    """
    flip = next(c for c in cases if c.kind == "kes_flip" and c.block == 1)
    raw = flip.block_bytes(chain)
    h = _header_hash(raw, chain[1])
    chain_sel_sink.add_block(chain[0].raw)
    chain_sel_sink.add_block(raw)
    assert chain_sel_sink.punishments == [(h, Invalidity.BlockItself)]
    assert [e.point.hash for e in _invalid_blocks(chain_sel_sink)] == [h]
    n = len(chain_sel_sink.events())
    chain_sel_sink.add_block(raw)
    again = chain_sel_sink.events()[n:]
    ignored = [
        e for e in again if isinstance(e, (IgnoreBlockAlreadyInVolatileDB, IgnoreInvalidBlock))
    ]
    assert ignored == [IgnoreBlockAlreadyInVolatileDB(RealPoint(chain[1].slot, h))]
    assert chain_sel_sink.punishments == [(h, Invalidity.BlockItself)]
    assert len(_invalid_blocks(chain_sel_sink)) == 1
    tip = chain_sel_sink.tip()
    assert (tip.point.hash, tip.block_number) == (chain[0].hash, 0)


def test_chain_sel_sink_ledger_state_matches_db_analyser(
    chain_sel_sink: ChainSelSink, chain: list[ChainBlock], cases: list[BlockCase], meta: dict
) -> None:
    """The LedgerDB's ``ExtLedgerState`` is db-analyser's, byte for byte, along the chain.

    The sink runs the node's ChainDB with the real Conway era ledger (TICK, BBODY,
    LEDGERS, m7.4.25), as the node does since M7.6.9d. At the control snapshots
    (blocks 51, 84, 108; slots 671, 1293, 1812) the current ``ExtLedgerState``,
    encoded as the snapshot ``state`` file (``encodeDiskExtLedgerState`` over
    ``encodeExtLedgerState``, Ledger/Extended.hs:411-433, 440-453), equals the one
    db-analyser wrote: the
    ``NewEpochState`` (its pool distribution moves in epoch 3, after the rewards) and
    the ``HeaderState`` (``encodeHeaderState``, HeaderValidation.hs:728-739: the
    epoch, evolving, candidate, lab and previous-epoch nonces and the opcert
    counters), across the epoch 0/1, 1/2 and 2/3 boundaries of the 500-slot epochs.
    No nonce cache is involved: the ``ChainDepState`` is the LedgerDB's own.
    """
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file

    ctl = {c["block"]: c["snapshot"] for c in meta["control"]}
    seen = []
    for step in chain_scenario(chain, cases, kinds=()):
        chain_sel_sink.add_block(step.raw)
        if step.tip_block_no in ctl:
            snap = CHAIN / "snapshot" / ctl[step.tip_block_no] / "state"
            theirs = decode_ext_ledger_state(snap.read_bytes())
            mine = chain_sel_sink.current_ledger()
            assert encode_header_state(mine.header_state) == encode_header_state(
                theirs.header_state
            ), step.label
            assert encode_ext_ledger_state_file(mine) == snap.read_bytes(), step.label
            seen.append(step.tip_block_no)
    assert seen == list(CONTROL_BLOCKS)


def _header_hash(raw: bytes, b: ChainBlock) -> bytes:
    """Blake2b-256 of the (mutated) header bytes, which sit where the original header did."""
    return hashlib.blake2b(
        raw[b.header_offset : b.header_offset + b.header_size], digest_size=32
    ).digest()


# ---------------------------------------------------------------------------
# vibe: the ledger sink (the extended-ledger library)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "kind"), CHAIN_KINDS)
def test_ledger_sink_verdicts(name: str, kind: str) -> None:
    """The ledger sink gives Haskell's answer for every case of ``kind``.

    vibe replays the chain from the first snapshot with its own states and
    applies each case to its own state after the case's parent, with
    ``tickThenApply`` or ``tickThenReapply`` as the case says: the same verdict,
    a rejection's error path down to the era error with every
    ``BlockTransitionError`` failure in Haskell's order
    (:func:`~vibe.tools.conformance.blockdiff.compare_verdicts`), and an accepted
    block's digests (``ext_ledger_state``, ``utxo``, ``gov_state``, ``pparams``,
    ``pool_distr``, ``praos_state``, ``epoch``). On the transaction chain the
    accepted blocks change the UTxO, so the digests check the forker's key sets
    and diffs too.
    """
    _f, d, chain, cases, _meta, foreign = _frozen(name)
    listed = json.loads((d / "chain.json").read_text())
    sink = LibraryExtLedgerSink(d / "env/configuration.yaml")
    state = sink.load_state(d / "snapshot" / listed["snapshots"][0]["snapshot"])
    mine = {c.parent: [] for c in cases}
    for c in cases:
        if _kind(c) == kind:
            mine[c.parent].append(c)
    assert any(mine.values()), kind
    disagreements = []
    for b in chain[1:]:
        for c in mine.get(b.index - 1, ()):
            v = sink.apply(state, c.block_bytes(chain, foreign), c.mode)
            diff = compare_verdicts(c.haskell, v)
            if diff is None and v.accepted:
                diff = compare_digests(c.haskell, ledger_digests(v.state))
            if diff:
                disagreements.append(f"{c.case_id}: {diff}")
        step = sink.apply(state, b.raw, "validate")
        assert step.accepted, f"vibe rejects the chain's own block {b.index}: {step.err_text}"
        state = step.state
    assert not disagreements, disagreements[:5]


# ---------------------------------------------------------------------------
# The harness itself
# ---------------------------------------------------------------------------


def test_compare_verdicts() -> None:
    h_ok = HaskellVerdict(accepted=True)
    h_kes = HaskellVerdict(accepted=False, err_path=EXPECTED_PATHS["kes_flip"])
    assert compare_verdicts(h_ok, VibeVerdict(True)) is None
    assert compare_verdicts(h_kes, VibeVerdict(True)) == "Haskell rejects, vibe accepts"
    assert compare_verdicts(h_ok, VibeVerdict(False)) == "Haskell accepts, vibe rejects"
    same = VibeVerdict(False, EXPECTED_PATHS["kes_flip"])
    assert compare_verdicts(h_kes, same) is None
    shallow = VibeVerdict(False, ("ExtValidationErrorHeader", "HeaderProtocolError", "X"))
    assert compare_verdicts(h_kes, shallow, depth=2) is None
    assert compare_verdicts(h_kes, shallow) is not None  # the era error differs
    short = VibeVerdict(False, EXPECTED_PATHS["kes_flip"][:4])
    assert "error path differs" in (compare_verdicts(h_kes, short) or "")
    other = VibeVerdict(False, ("ExtValidationErrorLedger", "HardForkLedgerErrorFromEra"))
    assert compare_verdicts(h_kes, other) is not None


FOREIGN_BODY_FAILURES = (
    "ExtraRedeemers",
    "PPViewHashesDontMatch",
    "ValueNotConservedUTxO",
    "BadInputsUTxO",
    "NoCollateralInputs",
    "IncorrectTotalCollateralField",
    "InsufficientCollateral",
    "OutsideValidityIntervalUTxO",
    "InvalidBodyHashBBODY",
    "WrongBlockBodySizeBBODY",
)
"""Haskell's failures for a foreign body, in order: LEDGERS's, then BBODY's two."""


def test_compare_verdicts_checks_every_failure_in_order(cases: list[BlockCase]) -> None:
    """A ``BlockTransitionError`` agrees only with Haskell's failures, all of them, in order."""
    c = next(c for c in cases if c.kind == "foreign_body")
    spines = haskell_failure_spines(c.haskell.err_text or "")
    assert [next(n for n in s if n in FOREIGN_BODY_FAILURES) for s in spines] == list(
        FOREIGN_BODY_FAILURES
    )
    path = through_leaf(c.haskell.err_path)
    spines = tuple(through_leaf(s) for s in spines)

    def diff(p: tuple[str, ...], fs: tuple[tuple[str, ...], ...]) -> str:
        return (
            compare_verdicts(c.haskell, VibeVerdict(False, p, failures=fs), arguments=False) or ""
        )

    assert diff(path, spines) == ""
    swapped = (spines[1], spines[0], *spines[2:])
    assert "failure 0 differs" in diff(path, swapped)
    assert "10 failures in Haskell, 9 in vibe" in diff(path, spines[:-1])
    # M7.0.11f: a spine that stops short of Haskell's leaf, or goes past it, differs
    short = (spines[0][:-1], *spines[1:])
    assert "failure 0 differs" in diff(path, short)
    assert "error path differs" in diff(path[:-1], spines)
    longer = ((*spines[0], "ConwaySpending"), *spines[1:])
    assert "failure 0 differs" in diff(path, longer)
    # and without the vibe exception the arguments cannot be compared
    assert "keeps no exception" in (
        compare_verdicts(c.haskell, VibeVerdict(False, path, failures=spines)) or ""
    )


def test_haskell_atoms_read_every_argument_form() -> None:
    """``Mismatch`` values, bare and quoted hashes, ``Rational``s, byte arrays and
    ``ByteString`` literals (``showLitChar`` escapes) all become atoms, in order.
    """
    assert haskell_atoms("UnexpectedBlockNo (BlockNo 1) (BlockNo 1001)") == [1, 1001]
    assert haskell_atoms(
        "WrongBlockBodySizeBBODY Mismatch (RelEQ) {supplied: 4, expected: 5}"
    ) == [4, 5]
    h = "f41109b24b805368df5bfe92a469a77c1801a856bb06458717cf26451211522b"
    assert haskell_atoms(f"UnexpectedPrevHash (At {h}) GenesisHash") == [h]
    assert haskell_atoms("VRFLeaderValueTooBig 7 (1 % 3) (A {v = 1 % 20, l = -5})") == [
        7, 1, 3, 1, 20, -5,
    ]  # fmt: skip
    assert haskell_atoms("OutputVRF {getOutputVRFByteArray = [0xff, 0x09]}") == ["ff09"]
    assert haskell_atoms(r'CertPraosVRF "k;\248\SOH\SO\&H\&0\n"') == [b"k;\xf8\x01\x0eH0\n".hex()]
    assert haskell_atoms('InvalidKesSignatureOCERT 0 60 "Verification failed"') == [
        0, 60, b"Verification failed".hex(),
    ]  # fmt: skip
    assert haskell_atoms("ExtraRedeemers (ConwaySpending (AsIx {unAsIx = 0}) :| [])") == [
        "ConwaySpending", 0,
    ]  # fmt: skip
    # derived ``Show`` names the constructor, ``ConwayWithdrawing`` (Conway/Scripts.hs:206);
    # ``ConwayRewarding`` is a pattern synonym and never shown
    assert haskell_atoms("MissingRedeemers [(ConwayWithdrawing (AsIx {unAsIx = 2}),h)]") == [
        "ConwayWithdrawing", 2,
    ]  # fmt: skip


def test_network_and_credential_constructors_are_atoms() -> None:
    """A ``Network`` and a ``Credential``'s constructor are compared, not dropped
    (bbody-cases ``utxo_tail_network_then_size/2``: ``WrongNetworkInTxBody Mismatch
    {supplied: Mainnet, expected: Testnet}``); sets sort in Haskell's derived ``Ord``,
    constructor order first (Credential.hs:98-101, BaseTypes.hs:885-888).
    """
    from vibe.cardano.core_types import Credential, ScriptHash
    from vibe.cardano.core_types import KeyHash as VerificationKeyHash
    from vibe.cardano.ledger.core.base_types import Network
    from vibe.cardano.ledger.eras.conway.rules.utxo import WrongNetworkInTxBody

    text = "WrongNetworkInTxBody Mismatch (RelEQ) {supplied: Mainnet, expected: Testnet}"
    want = haskell_atoms(text)
    assert want == ["Mainnet", "Testnet"]
    assert vibe_atoms(WrongNetworkInTxBody(Network.MAINNET, Network.TESTNET)) == want
    assert vibe_atoms(WrongNetworkInTxBody(Network.TESTNET, Network.MAINNET)) != want
    h = "499766b0de0b887fbbe61f99aff47c05660b51dc3af52444f24d11a0"
    shown = f'StakeKeyNotRegisteredDELEG (KeyHashObj (KeyHash {{unKeyHash = "{h}"}}))'
    key = Credential(VerificationKeyHash(bytes.fromhex(h)))
    script = Credential(ScriptHash(bytes.fromhex(h)))
    assert haskell_atoms(shown) == ["KeyHashObj", h] == vibe_atoms(key)
    assert vibe_atoms(script) == ["ScriptHashObj", h]
    # every script credential sorts before every key credential, whatever the bytes
    low = Credential(VerificationKeyHash(bytes(28)))
    assert vibe_atoms({low, script}) == ["ScriptHashObj", h, "KeyHashObj", "00" * 28]


def test_missing_redeemers_atoms_are_item_and_script_hash() -> None:
    """``MissingRedeemers`` carries ``(PlutusPurpose AsItem era, ScriptHash)`` pairs
    (Conway/Rules/Utxow.hs), not ``ExtraRedeemers``' indices: its atoms are the purpose,
    the item's and the script hash, as the ``Show`` text gives them.
    """
    from vibe.cardano.core_types import ScriptHash
    from vibe.cardano.core_types import TxIn as TransactionInput
    from vibe.cardano.ledger.eras.conway.rules.utxow import MissingRedeemers

    tx, sh = "ab" * 32, "cd" * 28
    shown = (
        "MissingRedeemers ((ConwaySpending (AsItem {unAsItem = TxIn (TxId {unTxId = "
        f'SafeHash "{tx}"}}) (TxIx {{unTxIx = 1}})}}),ScriptHash "{sh}") :| [])'
    )
    item = TransactionInput.from_primitive([bytes.fromhex(tx), 1])
    vibe = MissingRedeemers((((0, item), ScriptHash(bytes.fromhex(sh))),))
    assert vibe_atoms(vibe) == haskell_atoms(shown) == ["ConwaySpending", tx, 1, sh]


def test_compare_verdicts_compares_mismatch_arguments() -> None:
    """M7.0.11f: the right constructors with the wrong arguments differ (headers-praos-05)."""
    from vibe.cardano.consensus.header_validation import HeaderEnvelopeFailure, UnexpectedBlockNo
    from vibe.cardano.consensus.ledger.extended import ExtValidationErrorHeader

    path = ("ExtValidationErrorHeader", "HeaderEnvelopeError", "UnexpectedBlockNo")
    h = HaskellVerdict(
        accepted=False,
        err_path=path,
        err_text="ExtValidationErrorHeader (HeaderEnvelopeError (UnexpectedBlockNo (BlockNo 1) (BlockNo 1001)))",
    )

    def verdict(expected: int, actual: int) -> VibeVerdict:
        exc = ExtValidationErrorHeader(HeaderEnvelopeFailure(UnexpectedBlockNo(expected, actual)))
        return VibeVerdict(False, vibe_err_path(exc), str(exc), exception=exc)

    assert compare_verdicts(h, verdict(1, 1001)) is None
    assert "UnexpectedBlockNo arguments differ" in (compare_verdicts(h, verdict(1, 1000)) or "")
    assert "UnexpectedBlockNo arguments differ" in (compare_verdicts(h, verdict(1001, 1)) or "")
    assert vibe_atoms(UnexpectedBlockNo(1, 1001)) == [1, 1001]


def test_haskell_spine_is_the_oracles() -> None:
    """``showSpine`` follows parenthesised, list and record arguments; ``bare`` also nullary ones."""
    text = "UtxoFailure NoCollateralInputs"
    assert haskell_spine(text) == ("UtxoFailure",)
    assert haskell_spine(text, bare=True) == ("UtxoFailure", "NoCollateralInputs")
    assert haskell_spine("A (B [C {f = D 1}])") == ("A", "B", "C", "D")


def test_vibe_err_path_uses_haskell_names() -> None:
    from vibe.cardano.consensus.header_validation import HeaderEnvelopeFailure, UnexpectedBlockNo
    from vibe.cardano.consensus.ledger.extended import ExtValidationErrorHeader

    inner = UnexpectedBlockNo(2, 1)
    exc = ExtValidationErrorHeader(HeaderEnvelopeFailure(inner))
    assert vibe_err_path(exc)[:3] == (
        "ExtValidationErrorHeader",
        "HeaderEnvelopeError",
        "UnexpectedBlockNo",
    )


def test_vibe_err_path_names_the_era_only_after_a_from_era_constructor() -> None:
    """Only ``...FromEra`` errors are followed by their era (the oracle's ``eraPath``).

    infra/ledger-oracle ``LedgerOracle/Ledger.hs:676-690``: ``extErrPath``
    inserts the era after ``HardForkLedgerErrorFromEra``,
    ``HardForkValidationErrFromEra`` and ``HardForkEnvelopeErrFromEra`` only
    (:679, :682, :686). Any other exception that happens to carry an ``era``
    with a ``name`` gets none.
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.ledger.extended import ExtValidationErrorLedger

    class SomeEraTaggedError(Exception):
        def __init__(self, era: CardanoEra) -> None:
            super().__init__()
            self.era = era

    exc = ExtValidationErrorLedger(SomeEraTaggedError(CardanoEra.CONWAY))
    assert vibe_err_path(exc) == ("ExtValidationErrorLedger", "SomeEraTaggedError")


def test_vibe_err_path_descends_into_the_era_error() -> None:
    """A ledger rejection's path names the era and every failure's wrappers, as the oracle's does."""
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator.ledger import HardForkLedgerErrorFromEra
    from vibe.cardano.consensus.ledger.extended import ExtValidationErrorLedger
    from vibe.cardano.ledger.core.base_types import Mismatch
    from vibe.cardano.ledger.eras.conway.rules.bbody import LedgersFailure, WrongBlockBodySizeBBODY
    from vibe.cardano.ledger.eras.conway.rules.ledger import ConwayUtxowFailure
    from vibe.cardano.ledger.eras.conway.rules.utxo import NoCollateralInputs
    from vibe.cardano.ledger.eras.conway.rules.utxow import UtxoFailure
    from vibe.cardano.ledger.eras.shelley.api.validation import BlockTransitionError
    from vibe.cardano.ledger.eras.shelley.rules.ledgers import LedgerFailure

    ledgers = LedgersFailure(LedgerFailure(ConwayUtxowFailure(UtxoFailure(NoCollateralInputs()))))
    size = WrongBlockBodySizeBBODY(Mismatch(5, 4))
    exc = ExtValidationErrorLedger(
        HardForkLedgerErrorFromEra(CardanoEra.CONWAY, BlockTransitionError((ledgers, size)))
    )
    spine = ("LedgersFailure", "LedgerFailure", "ConwayUtxowFailure", "UtxoFailure")
    assert vibe_err_path(exc) == (
        "ExtValidationErrorLedger",
        "HardForkLedgerErrorFromEra",
        "conway",
        "BlockTransitionErrorInternal",
        *spine,
        "NoCollateralInputs",
    )
    assert vibe_failure_spines(exc) == (
        (*spine, "NoCollateralInputs"),
        ("WrongBlockBodySizeBBODY",),
    )


def test_chain_scenario_refuses_hash_colliding_kinds(
    chain: list[ChainBlock], cases: list[BlockCase]
) -> None:
    """Body mutations keep the valid block's hash: their ChainDB effect is part b's."""
    with pytest.raises(ValueError, match="chain scenarios take only"):
        list(chain_scenario(chain, cases, kinds=("body_indefinite",)))
