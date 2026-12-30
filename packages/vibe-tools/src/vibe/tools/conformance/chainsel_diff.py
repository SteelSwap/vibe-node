"""Chain-selection differential harness (plan module m7.0.11, part b; VNODE-712).

Block sequences with forks go to a real 11.2.4 ChainDB (the ledger oracle's
ChainDB session ops) and to vibe's ChainDB, and the selected tip, the
chain-selection trace events and the ``written`` flag after every block are
compared (:func:`run_vibe`). The set of blocks Haskell records as invalid is
compared for the sinks that have one. Haskell's state after a restart
(``closeDB``, ``openDB``: ``initialChainSelection``) is compared for the sink
that restarts (:func:`reopen_vibe`, the node's ChainDB): the tip, the current
chain and, in the tests, the invalid set. This module holds what both sides
share;
``vibe.tools.oracle.chaindb_vectors`` records the Haskell side with the
pinned oracle image, and
``tests/conformance/differential/chainsel/`` compares vibe with it offline.

* **The blocks.** Seven ChainDBs that ``db-synthesizer`` forged from one
  prefix with different pool sets (``infra/devnet/scripts/fork_chains.py``),
  exported block by block through the oracle's ``chaindb_blocks`` (the
  ChainDB's ``streamAll``). They are frozen once as ``blocks.bin`` (the disk
  encodings back to back) and ``blocks.json`` (each block's hash, slot,
  number, offset, size and SHA-256), and each fork's chain as a hash list in
  ``chains.json``. :func:`load_fixture` re-derives every hash from the header
  bytes (Blake2b-256), so a changed fixture is refused before any outcome is
  read.
* **Scenarios** (:func:`build_scenarios`). A scenario is a sequence of
  blocks given to a fresh ChainDB: a fork's chain in order, reversed, given
  twice; one fork then another (a switch to a longer fork, a shorter fork
  that changes nothing, a fork deeper than ``k``); two forks cut to the same
  length (a tie, decided by the protocol's tiebreaker or by arrival order);
  every block of every fork in slot order; and the better fork with one block
  made invalid, either keeping its hash (an indefinite-length body: BBODY's
  size and hash checks fail, and Haskell then refuses the genuine block of
  that hash) or not (a flipped KES signature), followed by the genuine
  block.
* **Outcomes.** Haskell's answer after each block is the tip
  (``getTipPoint``, ``getTipBlockNo``), whether the block was written to the
  VolatileDB, ``getIsValid``, its ``getIsInvalidBlock`` entry and the
  chain-selection trace events (``TraceAddBlockEvent``); after the last
  block, the current chain fragment and every invalid block, and the same
  after a ``closeDB``/``openDB`` restart (``initialChainSelection``).
* **vibe sinks.** Anything with ``add_block(bytes)`` and ``tip()`` (a
  ``vibe.cardano.network.block.Tip``), and for the restart ``reopen()`` and ``current_chain()``
  (:class:`ReopenableChainSelSink`):
  :class:`vibe.tools.conformance.blockdiff.ChainSelSink` over the node's
  ChainDB (``openChainDB``), and
  :class:`vibe.tools.conformance.chainsel_library.ChainSelLibrarySink` over
  module 6.6a's ChainSel library wired by hand; both also give their
  invalid set. Test
  adapters only, never on the live path.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel`` of
ouroboros-consensus 5.5.0.0 (``chainSelSync`` ChainSel.hs:419-485,
``chainSelectionForBlock`` :618-705, ``chainSelection`` :1115-1265,
``validateCandidate`` :1292-1370, ``initialChainSelection`` :115-290).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations, permutations
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from vibe.tools.conformance.blockdiff import (
    ChainBlock,
    body_indefinite,
    body_swap,
    cbor_item_end,
    kes_flip,
    vibe_err_path,
)

__all__ = [
    "MUTATIONS",
    "Codec",
    "ForkBlock",
    "HaskellFinal",
    "HaskellStep",
    "ReopenableChainSelSink",
    "Scenario",
    "ScenarioOutcome",
    "Step",
    "Tip",
    "VibeChainSelSink",
    "build_scenarios",
    "cbor_item_end",
    "final_of",
    "fork_block",
    "load_fixture",
    "load_outcomes",
    "render_outcomes",
    "reopen_vibe",
    "run_vibe",
    "step_of",
    "step_trace_difference",
    "steps_sha256",
    "vibe_event_names",
]

Tip = tuple[int | None, str | None, int | None]
"""``(slot, hash hex, block number)``; all ``None`` at genesis."""

MUTATIONS = {"body_indefinite": body_indefinite, "kes_flip": kes_flip}
"""The byte-level mutations a scenario step may carry (:mod:`~vibe.tools.conformance.blockdiff`).

A step may also carry ``body_from:<hash>``: the block with the body of the
frozen block ``<hash>`` (:func:`~vibe.tools.conformance.blockdiff.body_swap`,
M7.0.11c); the header, and so the hash, stay the step block's."""

BODY_FROM = "body_from:"


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ForkBlock:
    """One disk-encoded Shelley-based block (``[era, [header, bodies, witnesses, aux, invalid]]``)."""

    hash: bytes
    slot: int
    block_no: int
    raw: bytes
    header_offset: int
    header_size: int

    def chain_block(self) -> ChainBlock:
        """The block as :class:`~vibe.tools.conformance.blockdiff.ChainBlock`, for the mutations."""
        return ChainBlock(
            0, 0, self.slot, self.hash, self.header_offset, self.header_size, self.raw
        )


def fork_block(raw: bytes, slot: int, block_no: int) -> ForkBlock:
    """Locate the header in ``raw`` and hash it (Blake2b-256, the Shelley header hash)."""
    if raw[0] != 0x82 or raw[2] != 0x85:
        raise ValueError("not a disk-encoded Shelley-based block ([era, [5 fields]])")
    start = 3
    end = cbor_item_end(raw, start)
    h = hashlib.blake2b(raw[start:end], digest_size=32).digest()
    return ForkBlock(h, slot, block_no, raw, start, end - start)


def load_fixture(directory: Path) -> tuple[dict[str, ForkBlock], dict[str, dict[str, Any]]]:
    """The frozen blocks (by hash hex) and the forks of ``chains.json``.

    Raises ``ValueError`` if a block's SHA-256, hash, slot or number is not
    the one ``blocks.json`` records, or a chain names an unknown block.
    """
    data = (directory / "blocks.bin").read_bytes()
    blocks: dict[str, ForkBlock] = {}
    for e in json.loads((directory / "blocks.json").read_text()):
        raw = data[e["offset"] : e["offset"] + e["size"]]
        if hashlib.sha256(raw).hexdigest() != e["sha256"]:
            raise ValueError(f"block {e['hash']}: SHA-256 mismatch")
        b = fork_block(raw, e["slot"], e["block_no"])
        if b.hash.hex() != e["hash"]:
            raise ValueError(f"block {e['hash']}: header hash mismatch")
        blocks[e["hash"]] = b
    chains = json.loads((directory / "chains.json").read_text())
    for name, c in chains.items():
        missing = [h for h in c["hashes"] if h not in blocks]
        if missing:
            raise ValueError(f"chain {name}: unknown blocks {missing[:3]}")
    return blocks, chains


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Step:
    """One block given to the ChainDB: a frozen block (by hash), optionally mutated."""

    block: str
    mutation: str | None = None

    def raw(self, blocks: Mapping[str, ForkBlock]) -> bytes:
        """The bytes of the step's block."""
        b = blocks[self.block]
        if self.mutation is None:
            return b.raw
        if self.mutation.startswith(BODY_FROM):
            donor = blocks[self.mutation[len(BODY_FROM) :]].chain_block()
            return body_swap(b.chain_block(), donor)
        return MUTATIONS[self.mutation](b.chain_block())

    def hash(self, blocks: Mapping[str, ForkBlock]) -> str:
        """The header hash of the step's block (a flipped KES signature changes it)."""
        if self.mutation is None or self.mutation.startswith(BODY_FROM):
            return self.block
        b = blocks[self.block]
        return fork_block(self.raw(blocks), b.slot, b.block_no).hash.hex()


@dataclass(frozen=True, slots=True)
class Scenario:
    """A named block sequence: ``setup`` (a fork's blocks, already covered block by
    block by the ``linear`` scenarios), then the ``steps`` whose outcome is recorded
    one by one. ``kind`` groups scenarios for the vibe comparison.
    """

    sid: str
    kind: str
    setup: tuple[Step, ...]
    steps: tuple[Step, ...]

    def all_steps(self) -> tuple[Step, ...]:
        return self.setup + self.steps


def _common(a: Sequence[str], b: Sequence[str]) -> int:
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


def _has_txs(b: ForkBlock) -> bool:
    """Whether the block's transaction-body list is non-empty."""
    body = b.raw[b.header_offset + b.header_size :]
    return not (body.startswith(b"\x80") or body.startswith(b"\x9f\xff"))


def build_scenarios(
    chains: Mapping[str, Sequence[str]],
    blocks: Mapping[str, ForkBlock],
    *,
    body_swaps: bool = False,
) -> list[Scenario]:
    """Every scenario over the forks (deterministic: sorted names, fixed cut points).

    ``chains`` maps a fork's name to its block hashes from genesis. Kinds:

    * ``linear``: one fork in order; ``reverse``: the same blocks newest
      first (each arrives before its predecessor); ``duplicate``: the fork
      again after itself;
    * ``pair``: fork X, then the blocks of fork Y after the point where they
      part (Y longer, shorter, or forking more than ``k`` blocks back);
    * ``tie``: X and Y cut to the same number of blocks after that point, X
      first;
    * ``interleaved``: every block of every fork by slot (as a node with a
      peer on each fork would fetch them), and ``interleaved_reverse``;
    * ``invalid_body`` / ``invalid_kes``: X, then the longer Y with its
      ``j``-th block after the fork point mutated (indefinite-length body,
      same hash; or a flipped KES signature, a new hash), the rest of Y, then
      the genuine ``j``-th block;
    * ``invalid_first``: one fork with block ``i`` body-mutated just before
      the genuine block ``i``;
    * ``body_swap`` (only with ``body_swaps``, M7.0.11c): as
      ``invalid_first``, but block ``i`` carries the body of another block of
      the same fork, both with transactions (``body_from:<hash>``): for the
      first, middle and last block with transactions, the next such block
      with another body (or the nearest earlier one).
    """
    names = sorted(chains)
    out: list[Scenario] = []

    def plain(hs: Iterable[str]) -> tuple[Step, ...]:
        return tuple(Step(h) for h in hs)

    def add(sid: str, kind: str, setup: Iterable[Step], steps: Iterable[Step]) -> None:
        out.append(Scenario(sid, kind, tuple(setup), tuple(steps)))

    for x in names:
        c = chains[x]
        add(f"linear/{x}", "linear", (), plain(c))
        add(f"reverse/{x}", "reverse", (), plain(reversed(c)))
        add(f"duplicate/{x}", "duplicate", plain(c), plain(c))
        for i in sorted({1, len(c) // 2, len(c) - 1}):
            if 0 < i < len(c):
                steps = (Step(c[i], "body_indefinite"), *plain(c[i:]))
                add(f"invalid_first/{x}/{i}", "invalid_first", plain(c[:i]), steps)
        if body_swaps:
            with_txs = [i for i in range(1, len(c)) if _has_txs(blocks[c[i]])]
            picks = (
                sorted({with_txs[0], with_txs[len(with_txs) // 2], with_txs[-1]})
                if with_txs
                else []
            )
            for i in picks:
                body = blocks[c[i]].raw[blocks[c[i]].header_offset + blocks[c[i]].header_size :]

                def other(j: int, body: bytes = body) -> bool:
                    d = blocks[c[j]]
                    return _has_txs(d) and d.raw[d.header_offset + d.header_size :] != body

                donors = [j for j in range(i + 1, len(c)) if other(j)] or [
                    j for j in range(i - 1, 0, -1) if other(j)
                ]
                if donors:
                    steps = (Step(c[i], BODY_FROM + c[donors[0]]), *plain(c[i:]))
                    add(f"body_swap/{x}/{i}", "body_swap", plain(c[:i]), steps)
    for x, y in permutations(names, 2):
        cx, cy = chains[x], chains[y]
        fp = _common(cx, cy)
        sx, sy = cx[fp:], cy[fp:]
        if not sy:
            continue
        add(f"pair/{x}/{y}", "pair", plain(cx), plain(sy))
        if len(sy) > len(sx):
            for j in sorted({0, len(sy) // 2, len(sy) - 1}):
                for mut in ("body_indefinite", "kes_flip"):
                    kind = "invalid_body" if mut == "body_indefinite" else "invalid_kes"
                    steps = (*plain(sy[:j]), Step(sy[j], mut), *plain(sy[j + 1 :]), Step(sy[j]))
                    add(f"{kind}/{x}/{y}/{j}", kind, plain(cx), steps)
    for x, y in combinations(names, 2):
        fp = _common(chains[x], chains[y])
        for m in range(1, min(len(chains[x]), len(chains[y])) - fp + 1):
            for a, b in ((x, y), (y, x)):
                ca, cb = chains[a], chains[b]
                add(f"tie/{a}/{b}/{m}", "tie", plain(ca[: fp + m]), plain(cb[fp : fp + m]))
    every = sorted(
        {h for c in chains.values() for h in c},
        key=lambda h: (blocks[h].slot, blocks[h].block_no, h),
    )
    add("interleaved", "interleaved", (), plain(every))
    add("interleaved_reverse", "interleaved_reverse", (), plain(reversed(every)))
    return out


# ---------------------------------------------------------------------------
# Haskell outcomes
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HaskellStep:
    """Haskell's ChainDB after one step (``chaindb_add_block``'s answer, compacted).

    ``invalid`` is the step block's ``getIsInvalidBlock`` entry (the error
    path's first three constructors), ``events`` the chain-selection trace
    events' names; ``InvalidBlock`` and ``IgnoreInvalidBlock`` carry the
    error path's first three constructors after a colon.
    """

    tip: Tip
    written: bool
    valid: bool | None
    invalid: tuple[str, ...] | None
    events: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HaskellFinal:
    """The ChainDB's state after the last step (or after a restart).

    ``chain`` is the current fragment (``getCurrentChain``: at most ``k``
    headers after ``anchor``); ``invalid`` every block given whose hash
    ``getIsInvalidBlock`` knows, with the error path's first three
    constructors; ``events`` (restart only) initial chain selection's
    validation events.
    """

    tip: Tip
    anchor: Tip
    chain: tuple[str, ...]
    invalid: tuple[tuple[str, tuple[str, ...]], ...]
    events: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ScenarioOutcome:
    """A scenario and Haskell's outcome: after the setup, per step, final, after a restart."""

    scenario: Scenario
    setup_tip: Tip
    steps: tuple[HaskellStep, ...]
    final: HaskellFinal
    reopen: HaskellFinal
    blocks_sha256: str = field(default="")


class Codec:
    """JSON for scenarios and outcomes, naming blocks by their index in ``blocks.json``.

    A tip is the index of its block (``None`` at genesis); a step is its
    block's index, or ``[index, mutation]``; an invalid block is a step
    reference too (a flipped KES signature has a hash of its own).
    """

    def __init__(self, order: Sequence[str], blocks: Mapping[str, ForkBlock]) -> None:
        self.order = list(order)
        self.index = {h: i for i, h in enumerate(self.order)}
        self.blocks = blocks

    def tip(self, t: Tip) -> int | None:
        if t[1] is None:
            return None
        i = self.index[t[1]]
        b = self.blocks[t[1]]
        if (b.slot, b.block_no) != (t[0], t[2]):
            raise ValueError(f"tip {t} does not match block {i}")
        return i

    def tip_of(self, v: int | None) -> Tip:
        if v is None:
            return (None, None, None)
        h = self.order[v]
        b = self.blocks[h]
        return (b.slot, h, b.block_no)

    def step(self, st: Step) -> Any:
        i = self.index[st.block]
        return i if st.mutation is None else [i, st.mutation]

    def step_of(self, v: Any) -> Step:
        return Step(self.order[v]) if isinstance(v, int) else Step(self.order[v[0]], v[1])

    def ref(self, h: str, sc: Scenario) -> Any:
        """A hash as a step reference: a frozen block, or a mutated step of ``sc``."""
        if h in self.index:
            return self.index[h]
        for st in sc.all_steps():
            if st.mutation is not None and st.hash(self.blocks) == h:
                return self.step(st)
        raise ValueError(f"{sc.sid}: {h} is neither a frozen block nor one of its mutations")

    def ref_of(self, v: Any) -> str:
        return self.step_of(v).hash(self.blocks)

    def final(self, f: HaskellFinal, sc: Scenario) -> dict[str, Any]:
        return {
            "tip": self.tip(f.tip),
            "anchor": self.tip(f.anchor),
            "chain": [self.index[h] for h in f.chain],
            "invalid": [[self.ref(h, sc), list(p)] for h, p in f.invalid],
            "events": list(f.events),
        }

    def final_of(self, d: Mapping[str, Any]) -> HaskellFinal:
        return HaskellFinal(
            self.tip_of(d["tip"]),
            self.tip_of(d["anchor"]),
            tuple(self.order[i] for i in d["chain"]),
            tuple((self.ref_of(r), tuple(p)) for r, p in d["invalid"]),
            tuple(d.get("events") or ()),
        )

    def outcome(self, o: ScenarioOutcome) -> dict[str, Any]:
        s = o.scenario
        return {
            "scenario": s.sid,
            "kind": s.kind,
            "setup": [self.step(st) for st in s.setup],
            "steps": [self.step(st) for st in s.steps],
            "blocks_sha256": o.blocks_sha256,
            "setup_tip": self.tip(o.setup_tip),
            "haskell": [
                {
                    "tip": self.tip(h.tip),
                    "written": h.written,
                    "valid": h.valid,
                    "invalid": None if h.invalid is None else list(h.invalid),
                    "events": list(h.events),
                }
                for h in o.steps
            ],
            "final": self.final(o.final, s),
            "reopen": self.final(o.reopen, s),
        }

    def outcome_of(self, d: Mapping[str, Any]) -> ScenarioOutcome:
        sc = Scenario(
            d["scenario"],
            d["kind"],
            tuple(self.step_of(v) for v in d["setup"]),
            tuple(self.step_of(v) for v in d["steps"]),
        )
        steps = tuple(
            HaskellStep(
                self.tip_of(h["tip"]),
                h["written"],
                h.get("valid"),
                None if h.get("invalid") is None else tuple(h["invalid"]),
                tuple(h["events"]),
            )
            for h in d["haskell"]
        )
        return ScenarioOutcome(
            sc,
            self.tip_of(d["setup_tip"]),
            steps,
            self.final_of(d["final"]),
            self.final_of(d["reopen"]),
            d.get("blocks_sha256", ""),
        )


def steps_sha256(scenario: Scenario, blocks: Mapping[str, ForkBlock]) -> str:
    """SHA-256 over the SHA-256 of every block given: pins the mutated blocks too."""
    h = hashlib.sha256()
    for st in scenario.all_steps():
        h.update(hashlib.sha256(st.raw(blocks)).digest())
    return h.hexdigest()


def render_outcomes(outcomes: Sequence[ScenarioOutcome], codec: Codec) -> str:
    """The ``scenarios.jsonl`` text."""
    return "".join(json.dumps(codec.outcome(o), sort_keys=True) + "\n" for o in outcomes)


def load_outcomes(path: Path, codec: Codec) -> list[ScenarioOutcome]:
    """The frozen outcomes of a ``scenarios.jsonl``."""
    return [codec.outcome_of(json.loads(line)) for line in path.read_text().splitlines() if line]


def tip_of(answer: Mapping[str, Any]) -> Tip:
    """The tip fields of a ChainDB session answer."""
    return (answer.get("tip_slot"), answer.get("tip_hash"), answer.get("tip_block_no"))  # type: ignore[return-value]


def event_names(events: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    """Compact trace events: the name, and for (Ignore)InvalidBlock the error's first three constructors."""
    out = []
    for e in events:
        name = str(e["ev"])
        if "err_path" in e:
            name += ":" + ">".join(list(e["err_path"])[:3])
        out.append(name)
    return tuple(out)


def final_of(answer: Mapping[str, Any], *, with_events: bool = False) -> HaskellFinal:
    """A :class:`HaskellFinal` from a ``chaindb_tip``/``chaindb_reopen`` answer."""
    anchor = answer.get("anchor")
    return HaskellFinal(
        tip_of(answer),
        (None, None, None)
        if anchor is None
        else (anchor["slot"], anchor["hash"], anchor["block_no"]),  # type: ignore[index]
        tuple(str(h["hash"]) for h in answer["chain"]),  # type: ignore[union-attr]
        tuple(
            (str(i["hash"]), tuple(i["err_path"])[:3])
            for i in answer["invalid"]  # type: ignore[union-attr]
        ),
        event_names(answer.get("events") or ()) if with_events else (),  # type: ignore[arg-type]
    )


def step_of(answer: Mapping[str, Any]) -> HaskellStep:
    """A :class:`HaskellStep` from a ``chaindb_add_block`` answer."""
    inv = answer.get("block_invalid")
    return HaskellStep(
        tip_of(answer),
        bool(answer["written"]),
        answer.get("valid"),  # type: ignore[arg-type]
        None if inv is None else tuple(inv["err_path"])[:3],  # type: ignore[index]
        event_names(answer.get("events") or ()),  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# vibe
# ---------------------------------------------------------------------------


@runtime_checkable
class VibeChainSelSink(Protocol):
    """vibe's block entry point: ``ChainDB.addBlockAsync`` and ``getTipPoint``."""

    def add_block(self, block_cbor: bytes) -> None:
        """Give one disk-encoded block to chain selection and wait for it."""
        ...

    def tip(self) -> Any:
        """The selected chain's tip (``vibe.cardano.network.block.Tip``)."""
        ...


def _vibe_tip(t: Any) -> Tip:
    p = getattr(t, "point", None)
    slot = getattr(p, "slot", None)
    if p is None or slot is None:
        return (None, None, None)
    return (slot, bytes(p.hash).hex(), t.block_number)


def run_vibe(
    sink: VibeChainSelSink, outcome: ScenarioOutcome, blocks: Mapping[str, ForkBlock]
) -> str | None:
    """Feed the scenario to ``sink``; ``None`` if every recorded tip agrees, else the first difference.

    The tip is compared after the setup and after every step; after every step
    also the chain-selection trace events and the ``written`` flag
    (:func:`step_trace_difference`).
    """
    sc = outcome.scenario
    for st in sc.setup:
        sink.add_block(st.raw(blocks))
    got = _vibe_tip(sink.tip())
    if got != outcome.setup_tip:
        return f"{sc.sid} after the setup: vibe tip {got}, Haskell tip {outcome.setup_tip}"
    for i, (st, h) in enumerate(zip(sc.steps, outcome.steps, strict=True)):
        seen = len(_add_block_events(sink))
        sink.add_block(st.raw(blocks))
        got = _vibe_tip(sink.tip())
        what = st.block[:16] + (f" ({st.mutation})" if st.mutation else "")
        if got != h.tip:
            return f"{sc.sid} step {i} [{what}]: vibe tip {got}, Haskell tip {h.tip}"
        if trace := step_trace_difference(sink, h, seen):
            return f"{sc.sid} step {i} [{what}]: {trace}"
    return None


# ---------------------------------------------------------------------------
# vibe: the chain-selection trace and ``blockWrittenToDisk`` (M7.0.11f)
# ---------------------------------------------------------------------------

_NAMED_EVENTS = frozenset(
    {
        "IgnoreBlockOlderThanImmTip",
        "IgnoreBlockAlreadyInVolatileDB",
        "TryAddToCurrentChain",
        "TrySwitchToAFork",
        "StoreButDontChange",
        "AddedToCurrentChain",
        "SwitchedToAFork",
    }
)


def vibe_event_names(events: Iterable[Any]) -> tuple[str, ...]:
    """The vibe ``TraceAddBlockEvent`` payloads, named as :func:`event_names` names Haskell's.

    The oracle's ``sessionTracer`` keeps these events of ``TraceAddBlockEvent``
    (infra/ledger-oracle ``LedgerOracle/ChainDB.hs`` ``eventJson``): the two
    ``Ignore...`` events without an error, ``IgnoreInvalidBlock`` with its error,
    ``TryAddToCurrentChain``, ``TrySwitchToAFork``, ``StoreButDontChange``,
    ``AddedToCurrentChain``, ``SwitchedToAFork``, and from ``AddBlockValidation``
    ``InvalidBlock`` (with its error) and ``ValidCandidate``; every other event
    (queue, VolatileDB write, pipelining, LoE debug, ``ChangingSelection``) is
    dropped on both sides. An error is named by its path's first three
    constructors (:func:`~vibe.tools.conformance.blockdiff.vibe_err_path`).
    Haskell: ``TraceAddBlockEvent`` (Storage/ChainDB/Impl/Types.hs:911-990).
    """
    out: list[str] = []
    for e in events:
        name = type(e).__name__
        if name == "AddBlockValidation":
            e = e.event
            name = type(e).__name__
            if name == "InvalidBlock":
                out.append("InvalidBlock:" + ">".join(vibe_err_path(e.error)[:3]))
            elif name == "ValidCandidate":
                out.append(name)
        elif name == "IgnoreInvalidBlock":
            out.append("IgnoreInvalidBlock:" + ">".join(vibe_err_path(e.reason)[:3]))
        elif name in _NAMED_EVENTS:
            out.append(name)
    return tuple(out)


def _add_block_events(sink: Any) -> list[Any]:
    """The sink's ``TraceAddBlockEvent`` payloads so far, in order.

    :class:`~vibe.tools.conformance.blockdiff.ChainSelSink` gives them through
    ``events()``; :class:`~vibe.tools.conformance.chainsel_library.ChainSelLibrarySink`
    keeps the raw ``TraceEvent`` list as ``events``.
    """
    from vibe.cardano.storage.chain_db.chain_sel_types import AddBlockTraceEvent

    evs = getattr(sink, "events", None)
    if evs is None:
        return []
    if callable(evs):
        return list(evs())
    return [e.event for e in evs if isinstance(e, AddBlockTraceEvent)]


def step_trace_difference(sink: Any, h: HaskellStep, seen: int) -> str | None:
    """``None`` if the step's trace events and ``written`` flag are Haskell's, else what differs.

    ``seen`` is how many add-block events the sink had before the step. The events
    are compared in order (:func:`vibe_event_names` against Haskell's frozen
    ``events``), and ``blockWrittenToDisk`` against Haskell's ``written``: ``False``
    exactly when the block was older than the immutable tip or already known invalid
    (``chainSelSync``, ChainSel.hs:433-448: the ``IgnoreBlockOlderThanImmTip`` and
    ``IgnoreInvalidBlock`` branches deliver ``False``, the others write the block or
    find it there). A sink without a trace
    (``events``) or without ``written`` is a difference: both test sinks keep them.
    """
    if getattr(sink, "events", None) is None or getattr(sink, "written", None) is None:
        return "the sink keeps no chain-selection trace or written flags"
    got = vibe_event_names(_add_block_events(sink)[seen:])
    if got != h.events:
        return f"vibe events {list(got)}, Haskell events {list(h.events)}"
    written = sink.written[-1] if sink.written else None
    if written != h.written:
        return f"vibe written {written}, Haskell written {h.written}"
    return None


@runtime_checkable
class ReopenableChainSelSink(VibeChainSelSink, Protocol):
    """A :class:`VibeChainSelSink` that restarts: ``closeDB``, then ``openDB`` on the same files."""

    def reopen(self) -> None:
        """Close the ChainDB and open it again on the same file systems; wait for the open."""
        ...

    def current_chain(self) -> tuple[Any, tuple[str, ...]]:
        """``getCurrentChain``: the anchor as a tip ``(slot, hash hex, block number)`` and the header hashes, oldest first."""
        ...


def reopen_vibe(sink: ReopenableChainSelSink, outcome: ScenarioOutcome) -> str | None:
    """Restart ``sink`` after the scenario; ``None`` if it agrees with Haskell's restart, else the difference.

    Run after :func:`run_vibe` on the same sink. Haskell's answer is the
    oracle's ``chaindb_reopen``: ``closeDB`` and ``openDB`` on the session's
    directory, whose ``initialChainSelection`` ranks every chain of
    VolatileDB blocks from the ImmutableDB tip by the unrestricted chain
    order, so an equal-length fork the incremental selection kept out (the
    restricted VRF tiebreaker, or arrival order) may win the restart. The
    tip is compared, then the current chain's anchor and headers
    (``getCurrentChain``, the sink's ``current_chain()``).

    Haskell: ``initialChainSelection`` (Storage/ChainDB/Impl/ChainSel.hs:115-290),
    the candidates sorted by ``compareChainDiffs`` (:1146-1148, :1425-1443),
    whose ``compareAnchoredFragments`` compares the tips' select views with
    ``Ord`` (``comparePraos UnrestrictedVRFTiebreaker``,
    ouroboros-consensus-protocol Praos/Common.hs:181-185).
    """
    sc = outcome.scenario
    want = outcome.reopen
    sink.reopen()
    got = _vibe_tip(sink.tip())
    if got != want.tip:
        return (
            f"{sc.sid} after the restart: vibe tip {got}, Haskell tip {want.tip}"
            f" (before the restart Haskell's tip was {outcome.final.tip})"
        )
    anchor, chain = sink.current_chain()
    if (anchor, chain) != (want.anchor, want.chain):
        return (
            f"{sc.sid} after the restart: vibe current chain {anchor} {list(chain)},"
            f" Haskell {want.anchor} {list(want.chain)}"
        )
    return None
