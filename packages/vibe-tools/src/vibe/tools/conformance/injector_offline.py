"""vibe's own verdict on each crafted-header injector case, offline (M7.3.8f, audit gap G17).

The devnet battery step served every case of
``tests/conformance/vectors/injector/cases.json`` to a live cardano-node
11.2.4 victim and recorded what Haskell did
(``infra/devnet/results/m7.3.8-injector/cases/<case>/result.json``: the error
constructor its log named, its tip afterwards, and whether it fetched the
crafted block). This module gives vibe the same bytes, block by block, through
the same four stages a Haskell node runs them through, and reports where vibe
stops and with which constructor:

1. **decode**: the chain-sync ``MsgRollForward`` exactly as the injector
   sends it (``[2, [era, tag24(header)], tip]``, the era index the block's
   ``header_era`` names: Conway's 6, Babbage's 5 for a wrong-era header), read
   by vibe's chain-sync client codec (``ChainSyncClientCodec``, the strict HFC header decoder). A
   failure is the codec's ``DeserialiseFailure`` (Haskell: ``codecChainSync``,
   ouroboros-network ``Protocol/ChainSync/Codec.hs``; the client disconnects).
2. **header**: the chain-sync client's ``checkValid``: the ledger view
   forecast for the header's slot from the ledger state the header extends
   (``projectLedgerView``: ``ledgerViewForecastAt`` then ``forecastFor``,
   ouroboros-consensus ``MiniProtocol/ChainSync/Client.hs:1866-1883``), the
   header state ticked with it (``tickHeaderState``) and ``validateHeader``
   (``HeaderStateHistory.hs:227-247``, ``Client.hs:1925-1932``). A failure is
   the chain-sync client's ``HeaderError``; its constructor is the innermost
   one of the error (``HeaderEnvelopeError`` or the Praos
   ``HeaderProtocolError``).
3. **fetch**: the block-fetch ``MsgBlock`` exactly as the injector sends it
   (``[4, tag24(disk block)]``), read by vibe's block-fetch client codec, then
   the two checks of ``receiverStreaming``: the block's point is the header's
   (else ``BlockFetchProtocolFailureWrongBlock``) and ``blockMatchesHeader``
   (else ``BlockFetchProtocolFailureInvalidBody``) (ouroboros-network
   ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs:252-261`` at
   f4bf3dd0; vibe ``network/blockfetch_client.py`` ``_receiver_streaming``).
4. **ledger**: ChainSel's ``tickThenApply`` of the block on the ledger state
   after its parent (:class:`~vibe.tools.conformance.blockdiff.LibraryExtLedgerSink`,
   the forker's ``ApplyBlock ExtLedgerState``). A failure is
   ``ExtValidationError``; its constructor is the first BBODY or header failure.

The ledger state starts at db-analyser's snapshot after block 0 of the
re-signing chain (the cases' common first block); each accepted block is
applied in full before the next is judged, so the header state and the
chain-dependent state (the opcert counters of ``ocert_counter_minus1``) are
those of the chain the victim selected. Within epoch 0 the forecast from the
parent's state is the view the victim used: the injector holds the crafted
header back until the victim has fetched its parent (the reveal gate,
:mod:`vibe.tools.devnet.injector`), so the intersection is the parent.

What this does not model: chain-sync client state beyond the header state
history (the candidate fragment, a repeated header, a rollback), the
in-future check and the time limits. Those are M7.7.13's (VNODE-574).
"""

from __future__ import annotations

import functools
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from vibe.tools.conformance import injector_cases as C
from vibe.tools.conformance.blockdiff import (
    LedgerSinkState,
    LibraryExtLedgerSink,
    VibeVerdict,
    vibe_err_path,
)
from vibe.tools.devnet.injector import Block, Case, Tag, cbor_encode

__all__ = [
    "RESULTS",
    "RESULTS_C",
    "HaskellInjectorAnswer",
    "OfflineJudge",
    "OfflineVerdict",
    "default_judge",
    "haskell_answers",
]

#: The Haskell victim's answers (the first injector run, M7.3.8).
RESULTS = C.REPO / "infra/devnet/results/m7.3.8-injector"
#: The two-victim run of the prepared-chain injector (M7.3.8c): a second Haskell
#: answer for the first run's cases, and the first for the cases M7.3.8c added.
RESULTS_C = C.REPO / "infra/devnet/results/m7.3.8c-injector"

STAGES = ("decode", "header", "fetch", "ledger")


@dataclass(frozen=True, slots=True)
class HaskellInjectorAnswer:
    """What the Haskell victim did with one case (its ``result.json``).

    ``constructors`` are the error constructors the victim's log named (the
    needles found); ``tip`` the hash of its tip at the end; ``fetched`` whether it
    fetched the crafted block; ``stage`` the case's stage (``""`` for a
    control), which ``passed`` (the run's own judgement: the victim's tip and log
    are the case's expectation) confirms.
    """

    case: str
    passed: bool
    constructors: tuple[str, ...]
    tip: bytes
    fetched: bool
    stage: str


def haskell_answers(results: Path = RESULTS) -> dict[str, HaskellInjectorAnswer]:
    """Every Haskell victim's answer of an injector run, by case name.

    The first run (M7.3.8) writes ``cases/<case>/result.json``; the two-victim
    run (M7.3.8c) ``cases/haskell/<case>.json`` beside ``cases/vibe/``, with the
    same ``observed`` record.
    """
    out = {}
    cases = results / "cases"
    paths = sorted(cases.glob("*/result.json")) or sorted(cases.glob("haskell/*.json"))
    for path in paths:
        r = json.loads(path.read_text())
        if r.get("victim", "haskell") != "haskell":
            raise ValueError(f"{path}: not a Haskell victim's answer")
        obs = r["observed"]
        out[r["case"]] = HaskellInjectorAnswer(
            case=r["case"],
            passed=r["verdict"] == "pass",
            constructors=tuple(k for k, n in sorted(obs["needles"].items()) if n > 0),
            tip=bytes.fromhex(obs["tip"]["hash"]),
            fetched=bool(obs["invalid_block_fetched"]),
            stage=r["expect"].get("stage", ""),
        )
    return out


@dataclass(frozen=True, slots=True)
class OfflineVerdict:
    """vibe's answer for one case.

    ``rejected_at`` is the index (in the served chain) of the block vibe
    rejects, ``None`` when it adopts all of them; ``tip`` the hash of the last
    block it adopted; ``stage`` and ``constructor`` where and how it rejected;
    ``fetched`` whether the rejected block got past the header stage (a Haskell
    node fetches it then); ``error`` the exception itself.
    """

    rejected_at: int | None
    tip: bytes
    stage: str = ""
    constructor: str = ""
    err_path: tuple[str, ...] = ()
    error: BaseException | None = field(default=None, compare=False)

    @property
    def accepted(self) -> bool:
        return self.rejected_at is None

    @property
    def fetched(self) -> bool:
        return self.stage in ("fetch", "ledger")


class _Rejected(Exception):
    def __init__(self, stage: str, constructor: str, path: tuple[str, ...], error: Any) -> None:
        super().__init__(stage, constructor)
        self.stage, self.constructor, self.path, self.error = stage, constructor, path, error


def _decode_failure(exc: BaseException) -> BaseException:
    """The ``DecoderError`` behind a codec's ``CodecError`` (or ``exc`` itself)."""
    cur: BaseException | None = exc
    while cur is not None:
        if type(cur).__name__.startswith("DecoderError"):
            return cur
        cur = cur.__cause__ or cur.__context__
    return exc


class OfflineJudge:
    """Judge injector cases with vibe's library checks (see the module docstring)."""

    def __init__(self, chain_dir: Path = C.CHAIN) -> None:
        from vibe.cardano.ledger.eras.block import (
            register_block_decoders,
            register_header_decoders,
        )

        # What the node's N2N codecs install (node.n2n_apps, node.peer_manager).
        register_header_decoders()
        register_block_decoders()
        self._sink = LibraryExtLedgerSink(chain_dir / "env/configuration.yaml")
        listed = json.loads((chain_dir / "chain.json").read_text())
        self._start = self._sink.load_state(
            chain_dir / "snapshot" / listed["snapshots"][0]["snapshot"]
        )
        self._tlc = self._sink._ext_cfg().top_level_config
        # The state after each adopted chain, keyed by what was served of each
        # block after block 0: the SHA-256 of its whole bytes and the era index of
        # its chain-sync envelope. Not by the header hash, which a swapped body
        # keeps (body_swap is the honest block 5's header with another body), and
        # not by the bytes alone, which a wrong-era header keeps
        # (wrong_era_header is the honest block 5 in Babbage's envelope).
        self._states: dict[tuple[bytes, ...], LedgerSinkState] = {(): self._start}

    def run(self, case: Case) -> OfflineVerdict:
        """Serve ``case.blocks[1:]`` in order (block 0 is the snapshot's) until one is rejected.

        Only a plain chain: a case of several phases, a repeated block or an
        extra hold needs chain-sync client state and chain selection, which
        this judge does not model (M7.7.13, VNODE-574).
        """
        if case.scripted:
            raise ValueError(
                f"{case.name}: a scripted case (phases {case.phases}) is not a plain chain"
            )
        tip_block = case.blocks[-1]
        tip = [[tip_block.slot, tip_block.hash], tip_block.block_no]
        applied: tuple[bytes, ...] = ()
        state = self._start
        last = case.blocks[0].hash
        for i, b in enumerate(case.blocks[1:], 1):
            key = (*applied, hashlib.sha256(b.raw).digest() + bytes([b.header_era]))
            try:
                if key in self._states:
                    state = self._states[key]
                else:
                    state = self._judge(state, b, tip)
                    self._states[key] = state
            except _Rejected as r:
                return OfflineVerdict(i, last, r.stage, r.constructor, r.path, r.error)
            applied, last = key, b.hash
        return OfflineVerdict(None, last)

    def state_before(self, case: Case, index: int) -> LedgerSinkState:
        """The ledger state ``case.blocks[index]`` extends: block 0's snapshot, then ``blocks[1:index]``.

        Each earlier block is applied in full by ChainSel's ``tickThenApply`` (no
        header-stage check: every one is an honest block of the re-signing chain).
        """
        state = self._start
        for b in case.blocks[1:index]:
            v = self._sink.apply(state, b.raw, "validate")
            if not v.accepted:
                raise ValueError(f"{case.name}: block #{b.block_no} is not an honest parent")
            assert isinstance(v.state, LedgerSinkState)
            state = v.state
        return state

    def ext_ledger_apply(self, state: LedgerSinkState, raw: bytes) -> VibeVerdict:
        """ChainSel's apply of a disk block alone: ``tickThenApply`` of ``ExtLedgerState``.

        No chain-sync, decode or fetch stage: what ChainSel's ``validateFork``
        does with a block that reached the ChainDB (the forker,
        Storage/LedgerDB/Forker.hs:440; ``applyHelper``, Ledger/Extended.hs:288-302).
        """
        return self._sink.apply(state, raw, "validate")

    def _judge(self, state: LedgerSinkState, b: Block, tip: list[Any]) -> LedgerSinkState:
        hdr = self._decode_header(b, tip)
        self._validate_header(state, hdr)
        self._fetch(b, hdr)
        v = self._sink.apply(state, b.raw, "validate")
        if not v.accepted:
            raise _Rejected("ledger", v.err_path[-1], v.err_path, v.exception)
        assert isinstance(v.state, LedgerSinkState)
        return v.state

    @staticmethod
    def _decode_header(b: Block, tip: list[Any]) -> Any:
        from vibe.cardano.network.chainsync_client import ChainSyncClientCodec
        from vibe.core.protocols.codec import CodecError

        msg = cbor_encode([2, [b.header_era, Tag(24, b.header)], tip])
        try:
            return ChainSyncClientCodec().decode(msg).header  # type: ignore[attr-defined]
        except CodecError as e:
            cause = _decode_failure(e)
            # vibe's DecoderErrorDeserialiseFailure is cborg's DeserialiseFailure.
            name = type(cause).__name__.removeprefix("DecoderError")
            raise _Rejected("decode", name, (type(e).__name__, name), cause) from e

    def _validate_header(self, state: LedgerSinkState, hdr: Any) -> None:
        from vibe.cardano.consensus.hardfork.combinator import ledger as hfl
        from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
        from vibe.cardano.consensus.header_validation import (
            HeaderError,
            tick_header_state,
            validate_header,
        )

        tlc = self._tlc
        ext = state.ext
        slot = hdr.get_header_fields().slot
        view = hfl.ledger_view_forecast_at(tlc.ledger, ext.ledger_state).forecast_for(slot)
        ticked = tick_header_state(
            HardForkHeader.block_protocol(), tlc.protocol, view, slot, ext.header_state
        )
        try:
            validate_header(tlc, view, hdr, ticked)
        except HeaderError as e:
            path = vibe_err_path(e)
            raise _Rejected("header", path[-1], path, e) from e

    @staticmethod
    def _fetch(b: Block, hdr: Any) -> None:
        from vibe.cardano.consensus.hardfork.combinator.block import block_matches_header
        from vibe.cardano.network.block import block_point
        from vibe.cardano.network.blockfetch_client import (
            BlockFetchClientCodec,
            BlockFetchProtocolFailureInvalidBody,
            BlockFetchProtocolFailureWrongBlock,
        )

        blk = BlockFetchClientCodec().decode(cbor_encode([4, Tag(24, b.raw)])).block_cbor  # type: ignore[attr-defined]
        if block_point(hdr) != block_point(blk):
            e: Exception = BlockFetchProtocolFailureWrongBlock()
        elif not block_matches_header(hdr, blk):
            e = BlockFetchProtocolFailureInvalidBody()
        else:
            return
        raise _Rejected("fetch", type(e).__name__, (type(e).__name__,), e)


@functools.cache
def default_judge() -> OfflineJudge:
    """One judge over the re-signing chain, shared by the tests of a process."""
    return OfflineJudge()
