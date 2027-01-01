"""Block differential harness (plan module m7.0.11, part a; VNODE-560).

The same block sequence goes to the Haskell ledger oracle and to vibe, and
the two verdicts are compared block by block. This module holds the pieces
both sides share; ``vibe.tools.oracle.block_vectors`` records the Haskell
side with the pinned oracle image, and
``tests/conformance/differential/block/`` compares vibe with the frozen
Haskell verdicts offline.

* **The chain.** A Haskell-format ImmutableDB (``immutable/``) read with the
  secondary index layout of ouroboros-consensus 5.5.0.0
  (``Storage/ImmutableDB/Impl/Index/Secondary.hs:97-136``: per block
  ``blockOffset`` Word64, ``headerOffset`` Word16, ``headerSize`` Word16,
  ``checksum`` CRC32, the 32-byte header hash, ``blockOrEBB`` Word64, all
  big-endian). Every block is checked against its CRC and its header hash,
  so a frozen fixture that changed is refused before any verdict is read.
* **Cases** (:class:`BlockCase`). Each case is a block applied to the
  ledger state after a named parent block: the chain's own blocks (validate
  and reapply), and blocks made from them by the byte-level mutations in
  :data:`MUTATIONS` (a flipped KES signature, an indefinite-length body, a
  foreign body, and M7.0.11c's body swap: another block's non-empty body
  from the same chain), a block applied on top of itself (a duplicate) and a block
  whose parent is missing (an orphan). The Haskell verdict of each is the
  ledger oracle's ``apply_block`` (``tickThenApply``/``tickThenReapply`` of
  the LedgerDB forker, ``Storage/LedgerDB/Forker.hs:424-457``).
* **Verdicts.** ``ExtValidationError`` has ``Show`` but no CBOR codec in
  11.2.4 (``Ledger/Extended.hs:94-115``), and neither has the era's
  ``BlockTransitionError`` (cardano-ledger Shelley/API/Validation.hs:231-245),
  so a rejection is compared by its constructor path
  (:attr:`HaskellVerdict.err_path`) down to the error itself, for a
  ``BlockTransitionError`` by every failure's constructor spine in order
  (:func:`haskell_failure_spines`, from the frozen ``Show`` text), and by
  every error's arguments as that text shows them (:func:`haskell_atoms`),
  not by bytes (:func:`compare_verdicts`). An accepted block is compared by its state digests
  (:func:`ledger_digests`): the ``ExtLedgerState`` file encoding and the UTxO
  table cover the whole state.
* **vibe sinks.** :class:`vibe.tools.oracle.types.VibeChainSink` is vibe's
  block entry point (``ChainDB.addBlockAsync`` plus tip and digests);
  :class:`VibeLedgerSink` is the ledger-level one (``tickThenApply`` on an
  ``ExtLedgerState``). :class:`ChainSelSink` adapts the node's ChainDB
  (``openChainDB``: ChainSel over the V2 LedgerDB, the ImmutableDB and the
  VolatileDB, with the real era ledgers; since the M7.6.9d cutover the
  node's only ChainDB), :class:`LibraryExtLedgerSink` the LedgerDB's
  ``ApplyBlock ExtLedgerState`` dictionary
  (``vibe.cardano.storage.ledger_db.ext_ledger``) with the forker's
  restricted-table contract. None may be called from the live path; they
  are test adapters.

Chain-level expectations (:func:`chain_scenario`) are derived from the
ledger verdicts only where ChainDB's answer follows from them: a block that
extends the selected chain is adopted exactly when ``apply_block`` accepts
it on the tip's state (``chainSelectionForBlock`` then ``validateCandidate``,
``Storage/ChainDB/Impl/ChainSel.hs:618-632,1292-1345``), and a block already
on the chain changes nothing (``olderThanImmTip``/``isMember`` checks,
ChainSel.hs:488-506). A mutated block that keeps the valid block's hash (the
body mutations) is left out of chain scenarios: Haskell remembers invalid
blocks by hash (``cdbInvalid``), so its effect on the valid block needs the
ChainDB session ops of part b.
"""

from __future__ import annotations

import dataclasses
import enum
import functools
import hashlib
import json
import re
import struct
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

__all__ = [
    "ERA_ERROR_DEPTH",
    "HASKELL_WRAPPERS",
    "KES_SIGNATURE_SIZE",
    "MUTATIONS",
    "SECONDARY_ENTRY",
    "BlockCase",
    "ChainBlock",
    "ChainSelLoESink",
    "ChainSelSink",
    "ChainStep",
    "HaskellVerdict",
    "LedgerSinkState",
    "LibraryExtLedgerSink",
    "VibeLedgerSink",
    "VibeVerdict",
    "body_indefinite",
    "body_swap",
    "cbor_item_end",
    "UtxoDigest",
    "devnet_protocol_info",
    "chain_scenario",
    "chunks_between",
    "compare_digests",
    "compare_verdicts",
    "decode_hard_fork_block",
    "foreign_body",
    "haskell_failure_spines",
    "haskell_failures",
    "haskell_atoms",
    "haskell_spine",
    "kes_flip",
    "ledger_digests",
    "load_cases",
    "read_immutable",
    "through_leaf",
    "tx_count",
    "vibe_atoms",
    "vibe_err_path",
    "vibe_failure_spines",
]

SECONDARY_ENTRY = struct.Struct(">QHHI32sQ")
"""One secondary index entry (``putEntry``, Index/Secondary.hs:124-136)."""

KES_SIGNATURE_SIZE = 448
"""``SigKES (Sum6KES Ed25519DSIGN Blake2b_256)``: the last field of a Praos header."""

Mode = Literal["validate", "reapply"]


@dataclass(frozen=True, slots=True)
class ChainBlock:
    """One block of a Haskell-format ImmutableDB chunk.

    ``raw`` is the disk encoding (``[era, block]``, the bytes the chunk holds);
    ``header_offset``/``header_size`` locate the header in it (the secondary
    index's ``headerOffset``/``headerSize``, ``getHfcBinaryBlockInfo``).
    """

    index: int
    chunk: int
    slot: int
    hash: bytes
    header_offset: int
    header_size: int
    raw: bytes

    @property
    def header(self) -> bytes:
        """The header's bytes inside :attr:`raw`."""
        return self.raw[self.header_offset : self.header_offset + self.header_size]

    @property
    def body(self) -> bytes:
        """Everything after the header: the era block's body fields."""
        return self.raw[self.header_offset + self.header_size :]


def read_immutable(directory: Path, chunks: Sequence[str] | None = None) -> list[ChainBlock]:
    """Every block of the ImmutableDB in ``directory``, in chain order.

    Each block's bytes run from its entry's ``blockOffset`` to the next
    entry's (or the chunk's end: ``readEntry``'s ``LastEntry``,
    Index/Secondary.hs:196-230). Raises ``ValueError`` if a block's CRC32 or
    header hash (Blake2b-256 of the header bytes) is not the one the index
    records, or an entry is an EBB (no era after Byron has one).

    ``chunks`` names the chunks to read (their file stems, e.g. ``"20772"``,
    see :func:`chunks_between`); every chunk when omitted. ``index`` counts
    the blocks read, from 0.
    """
    blocks: list[ChainBlock] = []
    secondaries = (
        sorted(directory.glob("*.secondary"))
        if chunks is None
        else [directory / f"{c}.secondary" for c in sorted(chunks, key=int)]
    )
    for sec in secondaries:
        chunk_no = int(sec.stem)
        index = sec.read_bytes()
        chunk = (directory / f"{sec.stem}.chunk").read_bytes()
        if len(index) % SECONDARY_ENTRY.size:
            raise ValueError(f"{sec.name}: {len(index)} bytes is not a whole number of entries")
        entries = [
            SECONDARY_ENTRY.unpack_from(index, i)
            for i in range(0, len(index), SECONDARY_ENTRY.size)
        ]
        for j, (off, h_off, h_size, crc, h_hash, slot) in enumerate(entries):
            end = entries[j + 1][0] if j + 1 < len(entries) else len(chunk)
            raw = chunk[off:end]
            if zlib.crc32(raw) != crc:
                raise ValueError(f"{sec.stem}.chunk entry {j}: CRC mismatch")
            header = raw[h_off : h_off + h_size]
            if hashlib.blake2b(header, digest_size=32).digest() != h_hash:
                raise ValueError(f"{sec.stem}.chunk entry {j}: header hash mismatch")
            blocks.append(ChainBlock(len(blocks), chunk_no, slot, h_hash, h_off, h_size, raw))
    return blocks


def chunks_between(directory: Path, after_slot: int, end_slot: int) -> list[str]:
    """The chunks holding the blocks after ``after_slot`` up to the first at or after ``end_slot``.

    Those are the blocks ``db-analyser --analyse-from after_slot --store-ledger
    end_slot`` applies (``storeLedgerStateAt`` stops after the first block whose
    slot is at least the target, Cardano/Tools/DBAnalyser/Analysis.hs:449-479).
    Only each chunk's secondary index is read: its first and last entries'
    slots (``blockOrEBB``, the entry's last field); empty chunks are skipped.
    """
    size = SECONDARY_ENTRY.size
    out: list[str] = []
    for sec in sorted(directory.glob("*.secondary"), key=lambda p: int(p.stem)):
        n = sec.stat().st_size
        if n < size:
            continue
        with sec.open("rb") as f:
            f.seek(n - n % size - size)
            last = SECONDARY_ENTRY.unpack(f.read(size))[5]
        if last <= after_slot:
            continue
        out.append(sec.stem)
        if last >= end_slot:
            break
    return out


def tx_count(b: ChainBlock) -> int:
    """The number of transactions in ``b``: the length of its body's first field.

    A Shelley-based block is ``[header, tx_bodies, witnesses, auxiliary data,
    invalid txs]`` (Shelley/BlockChain.hs, Alonzo/BlockBody); the body fields
    follow the header in :attr:`ChainBlock.raw`.
    """
    body = b.body
    head = body[0]
    if head >> 5 != 4:
        raise ValueError(f"block {b.index}: the transaction bodies are not an array")
    info = head & 0x1F
    if info < 24:
        return info
    if info in (24, 25, 26, 27):
        width = 1 << (info - 24)
        return int.from_bytes(body[1 : 1 + width], "big")
    import io

    import cbor2

    return len(cbor2.CBORDecoder(io.BytesIO(body)).decode())


# ---------------------------------------------------------------------------
# Mutations (byte level; the Haskell verdict of each result is recorded)
# ---------------------------------------------------------------------------


def kes_flip(b: ChainBlock, byte: int = 0) -> bytes:
    """``b`` with one bit of its KES signature flipped (the header's last 448 bytes).

    The header stays well-formed CBOR (``bytes .size 448``), so it decodes and
    the signature check (``validateKESSignature``, Praos.hs) rejects it.
    """
    end = b.header_offset + b.header_size
    start = end - KES_SIGNATURE_SIZE
    if b.raw[start - 3 : start] != b"\x59\x01\xc0":
        raise ValueError(f"block {b.index}: no 448-byte KES signature at the header's end")
    out = bytearray(b.raw)
    out[start + byte] ^= 0x01
    return bytes(out)


def body_indefinite(b: ChainBlock) -> bytes:
    """``b`` with its transaction-body list written indefinite-length (``9f ... ff``).

    The same value in one more byte: the body's size and hash no longer match
    the header (BBODY's ``WrongBlockBodySizeBBODY`` and ``InvalidBodyHashBBODY``,
    cardano-ledger Shelley/Rules/Bbody.hs:251-294), while the header and its
    signature are untouched. An empty list becomes ``9f ff``; a non-empty
    definite list of fewer than 24 transactions (one head byte, M7.0.11c's
    chains with transactions) becomes ``9f``, its items, ``ff``.
    """
    body = b.body
    head = b"" if not body else body[:1]
    if head == b"\x80":
        return b.raw[: b.header_offset + b.header_size] + b"\x9f\xff" + body[1:]
    if not head or not 0x81 <= head[0] <= 0x97:
        raise ValueError(f"block {b.index}: transaction bodies are not a short definite list")
    end = 1
    for _ in range(head[0] & 0x1F):
        end = cbor_item_end(body, end)
    return b.raw[: b.header_offset + b.header_size] + b"\x9f" + body[1:end] + b"\xff" + body[end:]


def cbor_item_end(buf: bytes, off: int) -> int:
    """The offset just past the CBOR data item that starts at ``off`` (RFC 8949 §3).

    Structural only: lengths and nesting, never values, so it accepts any
    well-formed item, including indefinite-length ones (also
    :mod:`~vibe.tools.conformance.chainsel_diff`'s, which imports it).
    """
    ib = buf[off]
    major, info = ib >> 5, ib & 0x1F
    off += 1
    if info < 24:
        arg = info
    elif info in (24, 25, 26, 27):
        n = 1 << (info - 24)
        arg = int.from_bytes(buf[off : off + n], "big")
        off += n
    elif info == 31 and major in (2, 3, 4, 5):
        while buf[off] != 0xFF:
            off = cbor_item_end(buf, off)
            if major == 5:
                off = cbor_item_end(buf, off)
        return off + 1
    else:
        raise ValueError(f"unsupported CBOR initial byte {ib:#04x}")
    if major in (0, 1, 7):
        return off
    if major in (2, 3):
        return off + arg
    if major in (4, 5):
        for _ in range(arg * (2 if major == 5 else 1)):
            off = cbor_item_end(buf, off)
        return off
    return cbor_item_end(buf, off)  # major 6: a tag and its content


def foreign_body(b: ChainBlock, body: bytes) -> bytes:
    """``b``'s header (and era tag) with another block's body fields after it.

    A swapped body: the header names a different body hash and size.
    """
    return b.raw[: b.header_offset + b.header_size] + body


def body_swap(b: ChainBlock, donor: ChainBlock) -> bytes:
    """``b``'s header with the body fields of ``donor``, another block of the same chain (M7.0.11c).

    Both bodies carry transactions, so the swapped body is well-formed and its
    transactions are the chain's own, but the header names another body hash
    and size: BBODY's ``InvalidBodyHashBBODY`` (and ``WrongBlockBodySizeBBODY``
    when the sizes differ), Babbage Rules/Bbody.hs via the Shelley
    ``bbodyTransition``, with whatever LEDGERS says of the donor's
    transactions on ``b``'s parent state.
    """
    if b.body == donor.body:
        raise ValueError(f"blocks {b.index} and {donor.index} have the same body")
    if b.body.startswith(b"\x80") or donor.body.startswith(b"\x80"):
        raise ValueError(f"blocks {b.index} and {donor.index} must both carry transactions")
    return foreign_body(b, donor.body)


MUTATIONS: Mapping[str, Callable[..., bytes]] = {
    "kes_flip": kes_flip,
    "body_indefinite": body_indefinite,
    "foreign_body": foreign_body,
    "body_swap": body_swap,
}
"""The byte-level mutations, by case kind."""


# ---------------------------------------------------------------------------
# Cases and verdicts
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HaskellVerdict:
    """The ledger oracle's ``apply_block`` answer for one case.

    ``digests`` holds SHA-256 of each digest field (``ext_ledger_state``,
    ``utxo``, ``gov_state``, ``pparams``, ``pool_distr``, ``praos_state``) for
    an accepted block, empty otherwise.
    """

    accepted: bool
    stage: str | None = None
    err_path: tuple[str, ...] = ()
    err_text: str | None = None
    tip_slot: int | None = None
    tip_hash: str | None = None
    block_no: int | None = None
    digests: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BlockCase:
    """One block applied to the ledger state after ``parent`` (a chain index).

    ``kind`` is ``valid``, ``duplicate`` (the parent block itself), ``orphan``
    (the block after ``block``, so its parent is missing) or a key of
    :data:`MUTATIONS`. ``block_sha256`` pins the bytes the case is made of.
    ``donor`` is the chain index whose body a ``body_swap`` case carries.
    """

    case_id: str
    kind: str
    block: int
    parent: int
    mode: Mode
    block_sha256: str
    haskell: HaskellVerdict
    donor: int | None = None

    def block_bytes(self, chain: Sequence[ChainBlock], foreign: bytes | None = None) -> bytes:
        """Rebuild the case's block from the chain (and the foreign body)."""
        b = chain[self.block]
        if self.kind in ("valid", "duplicate", "orphan"):
            raw = b.raw
        elif self.kind == "foreign_body":
            if foreign is None:
                raise ValueError("foreign_body needs the foreign body bytes")
            raw = foreign_body(b, foreign)
        elif self.kind == "body_swap":
            if self.donor is None:
                raise ValueError(f"{self.case_id}: a body_swap case names its donor")
            raw = body_swap(b, chain[self.donor])
        else:
            raw = MUTATIONS[self.kind](b)
        if hashlib.sha256(raw).hexdigest() != self.block_sha256:
            raise ValueError(f"{self.case_id}: rebuilt block does not match its recorded SHA-256")
        return raw

    def to_json(self) -> dict[str, Any]:
        """The frozen line (``verdicts.jsonl``)."""
        h = self.haskell
        donor = {} if self.donor is None else {"donor": self.donor}
        return {
            **donor,
            "case": self.case_id,
            "kind": self.kind,
            "block": self.block,
            "parent": self.parent,
            "mode": self.mode,
            "block_sha256": self.block_sha256,
            "accepted": h.accepted,
            "stage": h.stage,
            "err_path": list(h.err_path),
            "err_text": h.err_text,
            "tip_slot": h.tip_slot,
            "tip_hash": h.tip_hash,
            "block_no": h.block_no,
            "digests": dict(h.digests),
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> BlockCase:
        """Parse one frozen line."""
        return cls(
            case_id=d["case"],
            kind=d["kind"],
            block=d["block"],
            parent=d["parent"],
            mode=d["mode"],
            block_sha256=d["block_sha256"],
            haskell=HaskellVerdict(
                accepted=d["accepted"],
                stage=d.get("stage"),
                err_path=tuple(d.get("err_path") or ()),
                err_text=d.get("err_text"),
                tip_slot=d.get("tip_slot"),
                tip_hash=d.get("tip_hash"),
                block_no=d.get("block_no"),
                digests=d.get("digests") or {},
            ),
            donor=d.get("donor"),
        )


def load_cases(path: Path) -> list[BlockCase]:
    """The frozen cases of a ``verdicts.jsonl``."""
    return [
        BlockCase.from_json(json.loads(line)) for line in path.read_text().splitlines() if line
    ]


@dataclass(frozen=True, slots=True)
class VibeVerdict:
    """vibe's answer for one case.

    ``err_path`` is the error's constructor path in Haskell's names
    (:func:`vibe_err_path`); ``failures`` the constructor spine of every
    predicate failure of a ``BlockTransitionError``, in order
    (:func:`vibe_failure_spines`); ``state`` the new state of an accepted block
    and ``diff`` the UTxO table diff the block wrote (``LedgerSinkState`` sinks);
    ``exception`` the rejection's ``ExtValidationError`` itself, where the sink keeps it;
    ``stage`` the step that rejected in the oracle's names (``tickThenApply``), where
    the sink knows it.
    """

    accepted: bool
    err_path: tuple[str, ...] = ()
    err_text: str | None = None
    state: Any = None
    failures: tuple[tuple[str, ...], ...] = ()
    diff: Any = None
    exception: BaseException | None = None
    stage: str | None = None


_VIBE_NAMES: Mapping[str, str] = {
    # vibe's class for the ``HeaderEnvelopeError`` constructor of
    # ``HeaderError`` (HeaderValidation.hs:452); its own ``HeaderEnvelopeError``
    # is the envelope error type.
    "HeaderEnvelopeFailure": "HeaderEnvelopeError",
    # ``newtype BlockTransitionError era = BlockTransitionErrorInternal (NonEmpty ...)``
    # (cardano-ledger Shelley/API/Validation.hs:231-245): the constructor's name.
    "BlockTransitionError": "BlockTransitionErrorInternal",
}

_WRAPPER_FIELDS = ("failure", "error")
"""The field a vibe wrapper constructor keeps its inner failure in
(``LedgersFailure``, ``LedgerFailure``, ``ConwayUtxowFailure``, ``UtxoFailure``, ...)."""


def _failure_spine(f: Any) -> tuple[str, ...]:
    """The constructor names of a vibe predicate failure, down through its wrappers.

    A wrapper constructor (one field, the inner failure, named ``failure`` or
    ``error``) is followed into; the first constructor that is not a wrapper ends
    the spine. Haskell's spine (:func:`haskell_spine`) goes on into the leaf's
    first argument where ``Show`` parenthesises it, so vibe's spine is compared
    with Haskell's cut after its leaf (:func:`through_leaf`), whole.
    """
    out: list[str] = []
    cur = f
    while cur is not None and len(out) < 16:
        name = type(cur).__name__
        out.append(_VIBE_NAMES.get(name, name))
        inner = None
        if dataclasses.is_dataclass(cur) and not isinstance(cur, type):
            fs = dataclasses.fields(cur)
            if len(fs) == 1 and fs[0].name in _WRAPPER_FIELDS:
                inner = getattr(cur, fs[0].name)
        cur = inner
    return tuple(out)


def _block_transition_error(exc: BaseException) -> Any:
    """The ``BlockTransitionError`` inside an ``ExtValidationErrorLedger``, or ``None``."""
    cur: Any = exc
    for _ in range(4):
        cur = getattr(cur, "error", None)
        if cur is None:
            return None
        if type(cur).__name__ == "BlockTransitionError":
            return cur
    return None


_FROM_ERA = frozenset(
    {"HardForkLedgerErrorFromEra", "HardForkValidationErrFromEra", "HardForkEnvelopeErrFromEra"}
)
"""The HFC constructors the oracle's ``extErrPath`` follows with the era's name
(``eraPath``: infra/ledger-oracle ``LedgerOracle/Ledger.hs:676-690``, the arms at
:679, :682 and :686). Only after these does :func:`vibe_err_path` insert the era."""


def vibe_err_path(exc: BaseException) -> tuple[str, ...]:
    """The constructor path of a vibe ``ExtValidationError`` in Haskell's names.

    vibe's exception classes carry the Haskell constructor names
    (``ExtValidationErrorLedger``, ``ExtValidationErrorHeader``, ...) and hold
    the wrapped error in ``error`` (or ``args[0]``). An HFC ``...FromEra``
    error is followed by its era's name in lower case (the oracle writes the
    ``NS`` index as the era's name; :data:`_FROM_ERA`), a ``BlockTransitionError`` by
    ``BlockTransitionErrorInternal`` and the spine of its first failure
    (:func:`_failure_spine`). :func:`compare_verdicts` compares it with the
    oracle's path (infra/ledger-oracle ``showSpine``).
    """
    path: list[str] = []
    cur: Any = exc
    while isinstance(cur, BaseException) and len(path) < 8:
        name = type(cur).__name__
        path.append(_VIBE_NAMES.get(name, name))
        era = getattr(cur, "era", None)
        if name in _FROM_ERA and era is not None and hasattr(era, "name"):
            path.append(era.name.lower())
        inner = getattr(cur, "error", None)
        if inner is None and cur.args:
            inner = cur.args[0]
        cur = inner
    if cur is not None and type(cur).__name__ == "BlockTransitionError":
        path.append("BlockTransitionErrorInternal")
        path.extend(_failure_spine(cur.failures[0]))
    return tuple(path)


def vibe_failure_spines(exc: BaseException) -> tuple[tuple[str, ...], ...]:
    """The spine of every failure of the ``BlockTransitionError`` in ``exc``, in order; ``()`` if none."""
    bte = _block_transition_error(exc)
    if bte is None:
        return ()
    return tuple(_failure_spine(f) for f in bte.failures)


def _is_ident(ch: str) -> bool:
    return ch.isalnum() or ch in "_'."


def haskell_spine(text: str, *, bare: bool = False) -> tuple[str, ...]:
    """Port of the oracle's ``showSpine``: the constructor names down the first arguments.

    A capitalised identifier is a constructor; its first argument is followed
    into when it is parenthesised (``(``), a list (``[``) or a record (``{f =``).
    With ``bare``, also when it is a bare constructor (``UtxoFailure
    NoCollateralInputs``: ``Show`` writes a nullary argument unparenthesised),
    which the oracle's ``err_path`` stops before.
    Haskell: infra/ledger-oracle/src/LedgerOracle/Ledger.hs ``showSpine``.
    """
    out: list[str] = []
    s = text.lstrip()
    while True:
        i = 0
        while i < len(s) and _is_ident(s[i]):
            i += 1
        word = s[:i]
        if not word or not word[0].isupper():
            return tuple(out)
        out.append(word)
        rest = s[i:].lstrip()
        if rest[:1] in ("(", "["):
            s = rest[1:].lstrip()
        elif rest[:1] == "{":
            eq = rest.find("=")
            s = rest[eq + 1 :].lstrip() if eq >= 0 else ""
        elif bare and rest[:1].isupper():
            s = rest
        else:
            return tuple(out)


def _balanced(text: str, start: int) -> int:
    """The index of the bracket closing the one opened just before ``start``; strings skipped."""
    depth = 1
    i = start
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced Show text")


def _split_top(text: str) -> list[str]:
    """``text`` split at its top-level commas (outside brackets and strings)."""
    parts: list[str] = []
    depth = 0
    last = 0
    i = 0
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(text[last:i])
            last = i + 1
        i += 1
    parts.append(text[last:])
    return [p.strip() for p in parts if p.strip()]


def haskell_failures(err_text: str) -> tuple[str, ...]:
    """The ``Show`` text of each failure in ``BlockTransitionErrorInternal (x :| [y,...])``, in order.

    ``()`` when the error is not a ``BlockTransitionError``.
    """
    key = "BlockTransitionErrorInternal ("
    at = err_text.find(key)
    if at < 0:
        return ()
    start = at + len(key)
    inner = err_text[start : _balanced(err_text, start)]
    depth = 0
    i = 0
    while i < len(inner):  # the top-level " :| "
        c = inner[i]
        if c == '"':
            i += 1
            while i < len(inner) and inner[i] != '"':
                i += 2 if inner[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and inner.startswith(" :| [", i):
            head = inner[:i]
            rest = inner[i + len(" :| [") : _balanced(inner, i + len(" :| ["))]
            return (head.strip(), *_split_top(rest))
        i += 1
    raise ValueError("no NonEmpty in BlockTransitionErrorInternal")


def haskell_failure_spines(err_text: str) -> tuple[tuple[str, ...], ...]:
    """:func:`haskell_spine` (``bare``) of every failure of :func:`haskell_failures`."""
    return tuple(haskell_spine(f, bare=True) for f in haskell_failures(err_text))


ERA_ERROR_DEPTH = 5
"""How deep ``compare_verdicts(..., depth=None)`` compared a rejection's path before
M7.0.11f made the comparison strict (the ``ExtValidationError`` constructor, its
layer, the HFC's ``FromEra``, the era, the era error's first constructor). Kept for
callers that name it; :func:`compare_verdicts` now compares the whole path."""

HASKELL_WRAPPERS = frozenset(
    {
        # Ledger/Extended.hs:95-96 (ouroboros-consensus)
        "ExtValidationErrorLedger",
        "ExtValidationErrorHeader",
        # HeaderValidation.hs:448-452
        "HeaderProtocolError",
        "HeaderEnvelopeError",
        # HardFork/Combinator/Ledger.hs:127, :387; HardFork/Combinator/Protocol.hs:314
        "HardForkLedgerErrorFromEra",
        "HardForkEnvelopeErrFromEra",
        "HardForkValidationErrFromEra",
        # cardano-ledger Shelley/API/Validation.hs:232
        "BlockTransitionErrorInternal",
        # Conway/Rules/Bbody.hs:110; Shelley/Rules/Ledgers.hs:95
        "LedgersFailure",
        "LedgerFailure",
        # Conway/Rules/Ledger.hs:122-124
        "ConwayUtxowFailure",
        "ConwayCertsFailure",
        "ConwayGovFailure",
        # Conway/Rules/Utxow.hs:64; Conway/Rules/Utxo.hs:79
        "UtxoFailure",
        "UtxosFailure",
        # Conway/Rules/Certs.hs:113; Conway/Rules/Cert.hs:107-109
        "CertFailure",
        "DelegFailure",
        "PoolFailure",
        "GovCertFailure",
        # Conway/Rules/Deleg.hs:108: the injected Shelley ``AccountAlreadyRegistered``
        "DelegAccountAlreadyRegistered",
    }
)
"""Haskell constructors that only embed a sub-rule's or a layer's error (the error is
their one argument), and the oracle's era names after a ``FromEra`` constructor
(lower case). A path or spine names wrappers down to its **leaf**, the first
constructor that is not one: the error itself. What follows the leaf in Haskell's
path is the leaf's first argument (``SlotNo``, ``KeyHash``, ``AsIx``), compared as an
argument (:func:`haskell_atoms`), not as a constructor."""


def _is_wrapper(name: str) -> bool:
    return name in HASKELL_WRAPPERS or name.islower()


def through_leaf(path: Sequence[str]) -> tuple[str, ...]:
    """``path`` down to and including its leaf (:data:`HASKELL_WRAPPERS`); whole if it has none."""
    for i, name in enumerate(path):
        if not _is_wrapper(name):
            return tuple(path[: i + 1])
    return tuple(path)


_HS_ATOM = re.compile(
    r'"((?:[^"\\]|\\.)*)"'
    r"|\[(0x[0-9a-f]{2}(?:, 0x[0-9a-f]{2})*)\]"
    r"|(?<![0-9A-Za-z_.'])([0-9a-f]{56}|[0-9a-f]{64})(?![0-9A-Za-z_.'])"
    r"|(?<![0-9A-Za-z_.'\"])(-?\d+)(?![0-9A-Za-z_.'\"])"
    r"|\b(Conway(?:Spending|Minting|Certifying|Withdrawing|Voting|Proposing)"
    r"|Testnet|Mainnet|ScriptHashObj|KeyHashObj"
    r"|Phase2Invalid|Phase2Valid|CommitteeVoter|DRepVoter|StakePoolVoter)\b"
)
_HS_PURPOSES = (
    "ConwaySpending",
    "ConwayMinting",
    "ConwayCertifying",
    "ConwayWithdrawing",  # ``ConwayRewarding`` is only a pattern synonym (Scripts.hs:319-320)
    "ConwayVoting",
    "ConwayProposing",
)
_HS_NAMED_ORD = {
    # PlutusPurpose's constructors (Conway/Scripts.hs:202-208), ``Network``
    # (BaseTypes.hs:885-888: Testnet | Mainnet) and ``Credential`` (Credential.hs:98-101:
    # ScriptHashObj | KeyHashObj): derived ``Ord`` is constructor order, not the name's.
    **{n: f"\x00{i}" for i, n in enumerate(_HS_PURPOSES)},
    "Testnet": "\x000",
    "Mainnet": "\x001",
    "ScriptHashObj": "\x000",
    "KeyHashObj": "\x001",
    # ``IsPhase2Valid`` (Alonzo/Tx.hs:159-161: Phase2Invalid | Phase2Valid) and ``Voter``
    # (Conway/Governance/Procedures.hs:351-354: CommitteeVoter | DRepVoter | StakePoolVoter).
    "Phase2Invalid": "\x000",
    "Phase2Valid": "\x001",
    "CommitteeVoter": "\x000",
    "DRepVoter": "\x001",
    "StakePoolVoter": "\x002",
}
_HS_ESCAPES = {
    "NUL": 0, "SOH": 1, "STX": 2, "ETX": 3, "EOT": 4, "ENQ": 5, "ACK": 6, "BEL": 7,
    "BS": 8, "HT": 9, "LF": 10, "VT": 11, "FF": 12, "CR": 13, "SO": 14, "SI": 15,
    "DLE": 16, "DC1": 17, "DC2": 18, "DC3": 19, "DC4": 20, "NAK": 21, "SYN": 22,
    "ETB": 23, "CAN": 24, "EM": 25, "SUB": 26, "ESC": 27, "FS": 28, "GS": 29, "RS": 30,
    "US": 31, "SP": 32, "DEL": 127,
}  # fmt: skip
_HS_SIMPLE = {
    "a": 7,
    "b": 8,
    "f": 12,
    "n": 10,
    "r": 13,
    "t": 9,
    "v": 11,
    "\\": 92,
    '"': 34,
    "'": 39,
}


def _haskell_string(body: str) -> bytes:
    """The bytes of a ``Show``n Haskell string literal's body (``showLitChar``), Latin-1.

    ``ByteString``'s ``Show`` is ``Char8``'s, so a byte string prints as a literal. A
    literal with a character past U+00FF is a ``Text`` (``PlutusFailure``'s message
    prints ``+\\8734`` for an unbounded interval): its UTF-8 bytes, as vibe's ``str``.
    """
    out: list[int] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c != "\\":
            out.append(ord(c))
            i += 1
            continue
        nxt = body[i + 1]
        if nxt == "&":  # the empty escape that separates a numeric escape from a digit
            i += 2
        elif nxt.isdigit():
            j = i + 1
            while j < len(body) and body[j].isdigit():
                j += 1
            out.append(int(body[i + 1 : j]))
            i = j
        elif nxt == "^":
            out.append(ord(body[i + 2]) - 64)
            i += 3
        elif nxt in _HS_SIMPLE:
            out.append(_HS_SIMPLE[nxt])
            i += 2
        else:
            # ``SOH`` is tried before ``SO`` (``showLitChar``'s "\SO\&H" disambiguation).
            for name in sorted(_HS_ESCAPES, key=len, reverse=True):
                if body.startswith(name, i + 1):
                    out.append(_HS_ESCAPES[name])
                    i += 1 + len(name)
                    break
            else:
                raise ValueError(f"unknown escape in Haskell string: {body[i : i + 6]!r}")
    if any(c > 0xFF for c in out):
        return "".join(map(chr, out)).encode("utf-8")
    return bytes(out)


def haskell_atoms(text: str) -> list[Any]:
    """The arguments of an error's ``Show`` text, in order: what :func:`vibe_atoms` gives.

    Hashes and byte strings (quoted hex, a quoted literal decoded to its bytes, a
    ``[0x..]`` byte array, a bare 28- or 32-byte hex hash) as lower-case hex;
    integers (a ``Rational``'s ``n % d`` is two); redeemer purposes, ``Network``s,
    a ``Credential``'s constructor (``ScriptHashObj``/``KeyHashObj``), an
    ``IsPhase2Valid`` (``Phase2Invalid``/``Phase2Valid``) and a ``Voter``'s constructor
    by name. Other constructor names, units and record field names carry no atom.
    """
    out: list[Any] = []
    for m in _HS_ATOM.finditer(text):
        lit, arr, bare, num, named = m.groups()
        if lit is not None:
            out.append(
                lit if re.fullmatch(r"(?:[0-9a-f]{2}){4,}", lit) else _haskell_string(lit).hex()
            )
        elif arr is not None:
            out.append("".join(b[2:] for b in arr.split(", ")))
        elif bare is not None:
            out.append(bare)
        elif num is not None:
            out.append(int(num))
        else:
            out.append(named)
    return out


def _ord_key(o: Any) -> list[Any]:
    """Haskell's derived ``Ord`` on :func:`vibe_atoms`: a named atom by constructor index."""
    return [_HS_NAMED_ORD.get(a, a) if isinstance(a, str) else a for a in vibe_atoms(o)]


def vibe_atoms(o: Any) -> list[Any]:
    """:func:`haskell_atoms` of a vibe error or failure: the same atoms, in field order.

    Bytes and strings as hex (a ``Text`` or ``ByteString`` Haskell shows as a literal),
    integers, a ``Fraction`` as numerator and denominator, sets and maps in Haskell's
    ``Ord`` order (``fromList`` prints them sorted), redeemer purposes, a ``Network`` and
    a credential's constructor by their ``Show`` name; an exception through its fields,
    or its ``error``/``args``.
    """
    from fractions import Fraction

    if isinstance(o, enum.Enum) and type(o).__name__ == "Network":
        return [o.name.capitalize()]  # ``Show Network``: Testnet, Mainnet
    if o is None or isinstance(o, (bool, enum.Enum)):
        return []
    if isinstance(o, str):
        return [o.encode("utf-8").hex()]
    if isinstance(o, int):
        return [int(o)]
    if isinstance(o, Fraction):
        return [o.numerator, o.denominator]
    if hasattr(o, "unbound_rational"):  # a BoundedRatio (``PositiveUnitInterval``, ...)
        return vibe_atoms(Fraction(o.unbound_rational()))
    if isinstance(o, (bytes, bytearray, memoryview)):
        return [bytes(o).hex()]
    name = type(o).__name__
    if name == "TransactionInput":
        return vibe_atoms(o.transaction_id) + vibe_atoms(o.index)
    if name == "StakeCredential":
        kind = "ScriptHashObj" if type(o.credential).__name__ == "ScriptHash" else "KeyHashObj"
        return [kind, *vibe_atoms(o.credential)]
    if name == "ExtraRedeemers":
        return [a for tag, ix in o.purposes for a in [_HS_PURPOSES[tag], *vibe_atoms(ix)]]
    if name == "MissingRedeemers":  # ``(PlutusPurpose AsItem era, ScriptHash)``: item, not index
        return [
            a
            for (tag, item), sh in o.redeemers
            for a in [_HS_PURPOSES[tag], *vibe_atoms(item), *vibe_atoms(sh)]
        ]
    if name == "ValidationTagMismatch":
        # ``ValidationTagMismatch IsPhase2Valid TagMismatchDescription`` (Alonzo and Conway
        # Rules/Utxos.hs): the flag is a vibe ``bool``, Haskell's ``Show`` names it.
        return ["Phase2Valid" if o.is_valid else "Phase2Invalid", *vibe_atoms(o.description)]
    if name in ("CommitteeVoter", "DRepVoter", "StakePoolVoter"):
        return [name, *(a for f in dataclasses.fields(o) for a in vibe_atoms(getattr(o, f.name)))]
    if name == "PlutusFailure":
        # ``PlutusFailure Text ByteString`` (Alonzo/Rules/Utxos.hs:260), both fields lazy:
        # reading a message vibe holds (M7.8.10) raises its NotImplementedError.
        return vibe_atoms(o.message) + vibe_atoms(o.reconstruction)
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return [a for f in dataclasses.fields(o) for a in vibe_atoms(getattr(o, f.name))]
    if getattr(type(o), "__slots__", None) == () and not getattr(o, "__dict__", None):
        return []  # a nullary constructor (``GenesisHash``, ``Origin``)
    if isinstance(o, BaseException):
        inner = getattr(o, "error", None)
        return vibe_atoms(inner if inner is not None else list(o.args))
    if isinstance(o, dict):
        return [a for k in sorted(o, key=_ord_key) for a in vibe_atoms(k) + vibe_atoms(o[k])]
    if isinstance(o, (set, frozenset)):
        return [a for x in sorted(o, key=_ord_key) for a in vibe_atoms(x)]
    if isinstance(o, (list, tuple)):
        return [a for x in o for a in vibe_atoms(x)]
    raise TypeError(f"no atoms for {name}")


def _leaf_text(text: str, name: str) -> str | None:
    """The ``Show`` text of the first ``name`` constructor in ``text``, with its arguments.

    From the constructor to the bracket that encloses it, or a top-level ``,`` or ``:|``.
    """
    m = re.search(rf"(?<![0-9A-Za-z_.']){re.escape(name)}(?![0-9A-Za-z_.'])", text)
    if m is None:
        return None
    depth = 0
    i = m.start()
    while i < len(text):
        c = text[i]
        if c == '"':
            i += 1
            while i < len(text) and text[i] != '"':
                i += 2 if text[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and (c == "," or text.startswith(" :| ", i)):
            break
        i += 1
    return text[m.start() : i]


def _vibe_leaf(exc: BaseException) -> Any:
    """The innermost error of a vibe ``ExtValidationError`` (where :func:`vibe_err_path` stops)."""
    cur: Any = exc
    while isinstance(cur, BaseException):
        inner = getattr(cur, "error", None)
        if inner is None and cur.args and not dataclasses.is_dataclass(cur):
            inner = cur.args[0]
        if not isinstance(inner, BaseException):
            return cur
        cur = inner
    return cur


def _vibe_failure_leaf(f: Any) -> Any:
    """A vibe predicate failure down through its wrappers (where :func:`_failure_spine` stops)."""
    cur = f
    for _ in range(16):
        if not (dataclasses.is_dataclass(cur) and not isinstance(cur, type)):
            return cur
        fs = dataclasses.fields(cur)
        if len(fs) != 1 or fs[0].name not in _WRAPPER_FIELDS:
            return cur
        cur = getattr(cur, fs[0].name)
    return cur


def compare_verdicts(
    h: HaskellVerdict, v: VibeVerdict, *, depth: int | None = None, arguments: bool = True
) -> str | None:
    """``None`` when vibe agrees with Haskell, else what differs.

    Agreement is the same verdict and, for a rejection:

    * the error path: with ``depth`` given, the first ``depth`` constructors are
      equal (nothing else is compared); by default vibe's whole path is Haskell's
      down to its leaf (:func:`through_leaf`): every wrapper, the era and the error
      itself, no fewer and no more;
    * for a ``BlockTransitionError``, Haskell's failures, all of them, in order,
      each vibe spine Haskell's down to its leaf (:func:`haskell_failure_spines`);
    * with ``arguments`` (the default), each error's arguments: the hashes, byte
      strings, numbers and redeemer purposes of Haskell's ``Show`` text, in order
      (:func:`haskell_atoms`), are vibe's (:func:`vibe_atoms`): a ``Mismatch``'s
      supplied and expected values, a header's block numbers and hashes, a
      ``BadInputsUTxO``'s inputs. That needs the vibe exception
      (:attr:`VibeVerdict.exception`); a verdict without one is a difference.
      Haskell's error text is the oracle's ``show`` (``ExtValidationError`` has no
      ``EncCBOR`` in 11.2.4, Ledger/Extended.hs:94-115), so its arguments are what
      can be compared.
    """
    if h.accepted != v.accepted:
        return f"Haskell {'accepts' if h.accepted else 'rejects'}, vibe {'accepts' if v.accepted else 'rejects'}"
    if h.accepted:
        return None
    if depth is not None:
        if h.err_path[:depth] != v.err_path[:depth]:
            return f"error class differs: Haskell {h.err_path[:depth]}, vibe {v.err_path[:depth]}"
        return None
    want = through_leaf(h.err_path)
    texts = haskell_failures(h.err_text or "")
    if want and _is_wrapper(want[-1]) and texts and "BlockTransitionErrorInternal" in want:
        # The oracle's ``showSpine`` stops before a bare nullary argument (``UtxoFailure
        # InputSetEmptyUTxO``); the leaf is in the first failure's text.
        at = want.index("BlockTransitionErrorInternal") + 1
        first = haskell_spine(texts[0], bare=True)
        if first[: len(want) - at] != want[at:]:
            return f"Haskell's error path {want} is not its first failure's {first}"
        want = through_leaf((*want[:at], *first))
    if tuple(v.err_path) != want:
        return f"error path differs: Haskell {want}, vibe {v.err_path}"
    hs = tuple(through_leaf(haskell_spine(t, bare=True)) for t in texts)
    if hs or v.failures:
        if len(hs) != len(v.failures):
            return f"{len(hs)} failures in Haskell, {len(v.failures)} in vibe: {hs} / {v.failures}"
        for i, (hf, vf) in enumerate(zip(hs, v.failures, strict=True)):
            if tuple(vf) != hf:
                return f"failure {i} differs: Haskell {hf}, vibe {vf}"
    if not arguments or not h.err_text:
        return None
    if v.exception is None:
        return "vibe's verdict keeps no exception: the arguments cannot be compared"
    bte = _block_transition_error(v.exception)
    if texts:
        assert bte is not None  # the failure counts agree
        for i, (t, f) in enumerate(zip(texts, bte.failures, strict=True)):
            ha, va = haskell_atoms(t), vibe_atoms(_vibe_failure_leaf(f))
            if ha != va:
                return f"failure {i} arguments differ: Haskell {ha}, vibe {va}"
        return None
    leaf = _leaf_text(h.err_text, want[-1])
    if leaf is None:
        return f"no {want[-1]} in Haskell's text"
    ha, va = haskell_atoms(leaf[len(want[-1]) :]), vibe_atoms(_vibe_leaf(v.exception))
    if ha != va:
        return f"{want[-1]} arguments differ: Haskell {ha}, vibe {va}"
    return None


# ---------------------------------------------------------------------------
# Chain-level scenarios
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainStep:
    """One block given to a chain sink and the tip Haskell's ChainDB then has."""

    label: str
    raw: bytes
    tip_slot: int
    tip_hash: bytes
    tip_block_no: int


def chain_scenario(
    chain: Sequence[ChainBlock],
    cases: Sequence[BlockCase],
    *,
    upto: int | None = None,
    kinds: Sequence[str] = ("kes_flip", "duplicate"),
) -> Iterator[ChainStep]:
    """The chain from its first block, with each ``kinds`` case given just before its block.

    The expected tip after every step follows from the ledger verdicts (see
    the module docstring): the chain's own block ``i`` makes block ``i`` the
    tip; a rejected extension of the tip (``kes_flip``: a header of its own
    hash) and a block already on the chain (``duplicate``) leave the tip
    where it was. Other kinds are refused here.
    """
    allowed = {"kes_flip", "duplicate"}
    if not set(kinds) <= allowed:
        raise ValueError(
            f"chain scenarios take only {sorted(allowed)}, not {sorted(set(kinds) - allowed)}"
        )
    by_block: dict[int, list[BlockCase]] = {}
    for c in cases:
        if c.kind in kinds and c.mode == "validate":
            # A duplicate's block is the parent (the tip); file it under the
            # next block so it is given while that parent is still the tip.
            key = c.block + 1 if c.kind == "duplicate" else c.block
            by_block.setdefault(key, []).append(c)
    last = len(chain) - 1 if upto is None else upto
    first = chain[0]
    yield ChainStep(f"block {first.index}", first.raw, first.slot, first.hash, 0)
    tip = first
    tip_no = 0
    for b in chain[1 : last + 1]:
        for c in by_block.get(b.index, ()):
            if c.haskell.accepted:
                raise ValueError(f"{c.case_id}: Haskell accepts it; not a tip-preserving step")
            yield ChainStep(c.case_id, c.block_bytes(chain), tip.slot, tip.hash, tip_no)
        tip, tip_no = b, tip_no + 1
        yield ChainStep(f"block {b.index}", b.raw, b.slot, b.hash, tip_no)


# ---------------------------------------------------------------------------
# vibe sinks (test adapters; never on the live path)
# ---------------------------------------------------------------------------


@runtime_checkable
class VibeLedgerSink(Protocol):
    """vibe's ledger-level block application: ``tickThenApply`` on an ``ExtLedgerState``."""

    def load_state(self, snapshot: Path) -> Any:
        """Read a V2 ledger snapshot directory; returns vibe's state (what ``apply`` takes)."""
        ...

    def apply(self, state: Any, block: bytes, mode: Mode) -> VibeVerdict:
        """Apply a disk-encoded block to ``state``; the verdict and, if accepted, the new state."""
        ...


@dataclass(frozen=True, slots=True)
class LedgerSinkState:
    """What the LedgerDB holds for one point: the ``ExtLedgerState`` and its UTxO table.

    ``ext`` has no tables (``EmptyMK``, what a snapshot's ``state`` file holds and
    what :class:`~vibe.cardano.storage.ledger_db.ext_ledger.ExtLedgerApplyBlock`
    returns); ``utxo`` is the whole ``ValuesMK`` table (the snapshot's ``tables``
    file, then each block's diff applied). The forker reads the block's keys from
    it and writes the block's diff back (Storage/LedgerDB/Forker.hs:424-457).
    """

    ext: Any
    utxo: Mapping[Any, Any]


def decode_hard_fork_block(raw: bytes) -> Any:
    """The disk bytes of one Shelley-based block as the HFC block the ledger and ``getHeader`` take.

    ``decodeDiskHfcBlock``: ``[tag, block]`` (``enforceSize "CardanoBlock" 2``,
    then the era block at its ``eraProtVerLow``; HardFork/Combinator/Serialisation/
    SerialiseDisk.hs, ``decodeShelleyBlock``, Shelley/Ledger/Block.hs:320-327), then
    ``mkShelleyBlock`` of it (``hard_fork_block``), with ``getHeader``: the hard fork
    ``getHeader`` is ``HardForkHeader`` of the era block's header
    (HardFork/Combinator/Block.hs:57-61).

    The transactions are kept as their raw parts (``decode_block``'s default
    ``RAW_TX_PARTS``): the strict Conway transaction decoders of the codec registry
    are m7.1.12b's, and the ledger rules build each transaction from its parts
    (``tx_seq_block_body``). Test-side until the HFC block type carries
    ``get_header`` (M7.6.9b's ``HardForkDbBlock``).
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.consensus.hardfork.cardano.eras import era_of_index
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block
    from vibe.cardano.ledger.eras.block import decode_block, era_version

    def dec(d: Any) -> tuple[int, Any]:
        d.decode_list_len_of(2)
        era_index = d.decode_word() - 1
        name = era_of_index(era_index).name.title()
        return era_index, d.enforce_decoder_version(
            era_version(name), lambda d: decode_block(d, name)
        )

    era_index, ledger_block = decode_full(era_version("Conway"), "CardanoBlock", dec, raw)
    b = hard_fork_block(era_index, ledger_block)
    return _headered_block_type()(b.era_index, b.block, b.envelope)


@functools.cache
def _headered_block_type() -> type:
    """The block class, built on first use (vibe-cardano is imported lazily here)."""
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock

    @dataclass(frozen=True, slots=True)
    class HeaderedHardForkBlock(HardForkBlock):  # type: ignore[misc]
        """``HardForkBlock`` with ``getHeader`` (HardFork/Combinator/Block.hs:57-61)."""

        def get_header(self) -> Any:
            from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
            from vibe.cardano.consensus.shelley.block import get_header

            return HardForkHeader(self.era_index, get_header(self.block))

    return HeaderedHardForkBlock


def _enc_utxo(entries: Sequence[tuple[Any, Any]], version: int) -> bytes:
    """``serialize' eraProtVerLow (UTxO m)``: ``encodeMap`` of ``EncCBOR TxIn`` to
    ``EncCBOR TxOut``, in ``TxIn`` order.

    ``encodeMap`` is ``variableMapLenEncoding`` from version 2 (definite up to 23
    entries, indefinite above; cardano-ledger-binary Encoding/Encoder.hs:397-408,
    :442-443); ``TxIn`` is ``[txid, ix]`` (TxIn.hs:124-128); a Babbage-family
    ``TxOut`` is ``enc_babbage_tx_out`` (Babbage/TxOut.hs:514-519). This is the
    oracle's ``utxo_sha256`` input (infra/ledger-oracle ``digestNes``,
    ``enc (nes ^. utxoL)``; ``deriving newtype EncCBOR (UTxO era)``, UTxO.hs:112).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes
    from vibe.cardano.ledger.core.tx_out import enc_babbage_tx_out

    e = Encoder(Version(version))
    n = len(entries)
    if n <= 23:
        e.encode_map_len(n)
    else:
        e.encode_map_len_indef()
    for k, v in sorted(entries, key=lambda kv: (tx_in_id_bytes(kv[0]), kv[0].index)):
        e.encode_list_len(2)
        e.encode_bytes(tx_in_id_bytes(k))
        e.encode_word16(k.index)
        enc_babbage_tx_out(e, v)
    if n > 23:
        e.encode_break()
    return e.result()


class UtxoDigest:
    """:func:`_enc_utxo`'s SHA-256 of a UTxO table, kept up to date block by block.

    Encoding a whole preview-sized table after every block is too slow, so each
    entry's encoding (``[txid, ix]`` then the ``TxOut``) is kept with its key in
    ``TxIn`` order, and a block's diff (``Insert``/``Delete``, the
    ``ExtLedgerApplyBlock`` diff) re-encodes only the entries it touches. The
    digest hashes the map header, the entries in order and, above 23 entries,
    the break: the bytes :func:`_enc_utxo` writes (CBOR concatenates).
    """

    def __init__(self, utxo: Mapping[Any, Any], version: int) -> None:
        self._version = version
        self._enc: dict[tuple[bytes, int], bytes] = {}
        for k, v in utxo.items():
            self._enc[self._key(k)] = self._entry(k, v)
        self._order = sorted(self._enc)

    @staticmethod
    def _key(k: Any) -> tuple[bytes, int]:
        from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes

        return (tx_in_id_bytes(k), int(k.index))

    def _entry(self, k: Any, v: Any) -> bytes:
        from vibe.cardano.binary.decoding import Version
        from vibe.cardano.binary.encoder import Encoder
        from vibe.cardano.ledger.core.tx_in import tx_in_id_bytes
        from vibe.cardano.ledger.core.tx_out import enc_babbage_tx_out

        e = Encoder(Version(self._version))
        e.encode_list_len(2)
        e.encode_bytes(tx_in_id_bytes(k))
        e.encode_word16(k.index)
        enc_babbage_tx_out(e, v)
        return e.result()

    def apply(self, diff: Mapping[Any, Any]) -> None:
        """Apply a table diff: ``Insert`` sets the entry, ``Delete`` removes it if present."""
        import bisect

        from vibe.cardano.storage.ledger_db.diff import Insert

        for k, delta in diff.items():
            key = self._key(k)
            if isinstance(delta, Insert):
                if key not in self._enc:
                    bisect.insort(self._order, key)
                self._enc[key] = self._entry(k, delta.value)
            elif self._enc.pop(key, None) is not None:
                del self._order[bisect.bisect_left(self._order, key)]

    def __len__(self) -> int:
        return len(self._order)

    def hexdigest(self) -> str:
        """SHA-256 of ``_enc_utxo`` of the table, hex."""
        from vibe.cardano.binary.decoding import Version
        from vibe.cardano.binary.encoder import Encoder

        n = len(self._order)
        e = Encoder(Version(self._version))
        if n <= 23:
            e.encode_map_len(n)
        else:
            e.encode_map_len_indef()
        h = hashlib.sha256(e.result())
        enc = self._enc
        h.update(b"".join([enc[k] for k in self._order]))
        if n > 23:
            h.update(b"\xff")
        return h.hexdigest()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def ledger_digests(st: LedgerSinkState) -> dict[str, str]:
    """The vibe side of the frozen ``digests``: SHA-256 of the same encodings Haskell hashes.

    * ``ext_ledger_state``: the snapshot ``state`` file encoding of the
      ``ExtLedgerState`` (``encodeL (encodeDiskExtLedgerState ...)``, tables out);
    * ``utxo``: :func:`_enc_utxo` of the table;
    * ``gov_state``, ``pparams`` (the current ones), ``pool_distr``: the current
      era's ``NewEpochState`` fields at ``eraProtVerLow``;
    * ``praos_state``: ``serialise`` of the current era's ``PraosState``;
    * ``epoch``: ``nesEL``, as a decimal string.

    The two hashes that cover the whole state are ``ext_ledger_state`` and
    ``utxo``; the others locate a difference. Haskell: infra/ledger-oracle
    ``digestsOp``/``digestNes``/``chainDepBytes``.
    """
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file
    from vibe.cardano.consensus.protocol.praos import encode_praos_state
    from vibe.cardano.consensus.shelley.ledger import era_codec
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state
    from vibe.cardano.ledger.core.state_codec import enc_pool_distr
    from vibe.cardano.ledger.eras.conway.governance._wire import enc_pparams
    from vibe.cardano.ledger.eras.conway.governance.state import encode_conway_gov_state

    hfs = st.ext.ledger_state
    era = hfs.era
    shelley = hfs.current.current_state
    version = era_codec(era).version
    out = {
        "ext_ledger_state": _sha(encode_ext_ledger_state_file(st.ext)),
        "utxo": _sha(_enc_utxo(list(st.utxo.items()), version)),
    }
    nes = shelley.shelley_ledger_state
    if era == CardanoEra.CONWAY:
        typed = with_typed_gov_state(era, shelley).shelley_ledger_state
        gov = typed.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
        out["gov_state"] = _sha(encode_conway_gov_state(gov))
        out["pparams"] = _sha(enc_pparams(gov.cgs_cur_pparams))
    e = Encoder(version)
    enc_pool_distr(e, nes.nes_pd)
    out["pool_distr"] = _sha(e.result())
    out["praos_state"] = _sha(
        encode_praos_state(st.ext.header_state.header_state_chain_dep.current.current_state)
    )
    out["epoch"] = str(nes.nes_el)
    return out


def compare_digests(h: HaskellVerdict, got: Mapping[str, str]) -> str | None:
    """``None`` when every digest Haskell froze for an accepted case is vibe's, else which differ."""
    bad = sorted(k for k, want in h.digests.items() if k in got and got[k] != want)
    missing = sorted(k for k in h.digests if k not in got)
    if not bad and not missing:
        return None
    return f"digests differ: {bad}" + (f", not computed: {missing}" if missing else "")


class _RecordingPunishment:
    """An ``InvalidBlockPunishment`` that records each ``enact`` (InvalidBlockPunishment.hs:31-46)."""

    def __init__(self, enacted: list[tuple[bytes, Any]], block_hash: bytes) -> None:
        self._enacted = enacted
        self._hash = block_hash

    async def enact(self, invalidity: Any) -> None:
        self._enacted.append((self._hash, invalidity))


def devnet_protocol_info(config: Path) -> tuple[Any, Any]:
    """``protocolInfoCardano`` of a node configuration and the storage config of its genesis files.

    The ``ProtocolInfo`` (``pInfoConfig``, ``pInfoInitLedger``) of m7.3.16 and
    :func:`vibe.cardano.node.chain_db_open.cardano_storage_config`, as the
    node builds them: ``build_node_configuration``, the genesis files, the
    protocol parameters, and the Shelley genesis directory as the ``HasFS``
    the ledger's ``injectIntoTestState`` reads.

    Haskell: ``protocolInfoCardano`` (ouroboros-consensus-cardano
    ``Ouroboros/Consensus/Cardano/Node.hs:495-1052``) and ``CardanoStorageConfig``
    (:866-876).
    """
    from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        protocol_params_from_files,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.chain_db_open import cardano_storage_config
    from vibe.cardano.node.protocol.cardano import read_genesis_files
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs

    nc = build_node_configuration(["run", "--config", str(config)])
    files = read_genesis_files(nc.protocol_config, nc.protocol_files)
    params = protocol_params_from_files(nc.protocol_config, files)
    genesis_dir = Path(nc.protocol_config.shelley.genesis_file).parent
    pinfo = protocol_info_cardano(io_has_fs(MountPoint(str(genesis_dir))), params)
    return pinfo, cardano_storage_config(params)


class ChainSelSink:
    """:class:`~vibe.tools.oracle.types.VibeChainSink` over the node's ChainDB (the cutover's chain sink).

    A test adapter, never on the live path. The ChainDB is opened by
    :func:`vibe.cardano.node.chain_db_open.open_chain_db_internal` (m7.6.9c),
    the ``openChainDB`` the node runs since M7.6.9d, with the real era
    ledgers (Conway's ``ShelleyBlock`` instance, m7.4.25: TICK, BBODY and
    LEDGERS), as the node registers them:

    * ``pInfoConfig`` and ``pInfoInitLedger`` of ``protocol_info_cardano`` of
      the node configuration (:func:`devnet_protocol_info`), and the storage
      config of its genesis files;
    * ``ChainSelSink(chain_dir)``, a frozen block differential chain
      (``devnet-conway-chain``): an ImmutableDB in memory holding the chain's
      block 0 only (appended through the ChainDB's own codec), so every later
      block goes through chain selection, and the LedgerDB on the chain's
      ``snapshot/`` directory, read-only and showing only ``0_db-analyser``
      (the state after block 0, at the ImmutableDB tip, so ``initialize``
      loads it and replays nothing);
    * ``ChainSelSink(config=...)``, a node configuration alone (the
      chain-selection differential's forks, and the re-signed scenarios): an
      empty ImmutableDB and an empty ``ledger/`` mount, so ``initialize``
      starts from genesis (``InitFromGenesis``, the ``pInfoInitLedger`` with
      its UTxO tables). The frozen ChainDB scenarios need this one: the
      oracle's ``chaindb_open`` opens every session from the configuration
      alone, so a scenario's setup blocks are volatile there too;
    * an empty VolatileDB in memory, and no background threads
      (``openDBInternal args False``): each :meth:`add_block` runs one
      chain-selection round itself.

    :meth:`add_block` is ``addBlockAsync`` and one ``addBlockRunner`` round
    (``getChainSelMessage``, ``chainSelSync``, ``processedChainSelMessage``),
    waiting for ``blockProcessed``.

    Haskell: ``openChainDB`` (ouroboros-consensus-diffusion
    ``Ouroboros/Consensus/Node.hs:850-883``), ``addBlockAsync``
    (Storage/ChainDB/Impl/ChainSel.hs:292-299), ``chainSelSync`` (:419-486),
    ``getTipPoint`` (Storage/ChainDB/Impl/Query.hs:230-235).
    """

    def __init__(self, chain_dir: Path | None = None, *, config: Path | None = None) -> None:
        from vibe.cardano.consensus.hardfork.combinator.init_storage import node_check_integrity
        from vibe.cardano.storage.fs.api import MountPoint
        from vibe.cardano.storage.fs.io import io_has_fs
        from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
        from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
        from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkImmutableCodec
        from vibe.cardano.testing.fakes.fs import SimHasFS
        from vibe.cardano.testing.fakes.read_only_fs import ReadOnlyHasFS

        if (chain_dir is None) == (config is None):
            raise TypeError("give a chain directory or a node configuration, not both")
        if chain_dir is not None:
            config = chain_dir / "env/configuration.yaml"
        assert config is not None
        pinfo, storage = devnet_protocol_info(config)
        self.top_level_config = pinfo.pinfo_config
        self.trace: list[Any] = []
        self.punishments: list[tuple[bytes, Any]] = []
        self.written: list[bool] = []  # ``blockWrittenToDisk`` of every add_block
        imm_fs = SimHasFS()
        ledger_fs: Any = SimHasFS()
        if chain_dir is not None:
            codec = HardForkImmutableCodec()
            imm = open_immutable_db(
                ImmutableDbArgs(
                    has_fs=imm_fs,
                    chunk_info=storage.chunk_info,
                    codec_config=codec,
                    check_integrity=functools.partial(node_check_integrity, storage.integrity),
                    spawn=None,
                )
            )
            try:
                imm.append_block(codec.decode_disk(read_immutable(chain_dir / "immutable")[0].raw))
            finally:
                imm.close_db()
            snapshots = chain_dir / "snapshot"
            ledger_fs = ReadOnlyHasFS(
                io_has_fs(MountPoint(str(snapshots))),
                hidden=[p.name for p in snapshots.iterdir() if p.name != "0_db-analyser"],
            )
        mounts = {"volatile": SimHasFS(), "ledger": ledger_fs, "gsm": SimHasFS()}
        self._pinfo, self._storage = pinfo, storage
        self._imm_fs, self._mounts = imm_fs, mounts
        self._open()

    def _customise(self, args: Any) -> Any:
        """``customiseArgs`` of ``openChainDB`` (identity here; :class:`ChainSelLoESink` sets ``cdbsLoE``)."""
        return args

    def _open(self) -> None:
        """``openChainDB`` over the sink's file systems (the same ones on a reopen)."""
        import contextlib

        from vibe.cardano.node import chain_db_open as cdo
        from vibe.cardano.storage.chain_db.args import default_args
        from vibe.core.resource_registry import with_registry

        pinfo, mounts, imm_fs = self._pinfo, self._mounts, self._imm_fs
        self._stack = contextlib.ExitStack()
        try:
            reg = self._stack.enter_context(with_registry())
            self.chain_db, _args, self._internal = cdo.open_chain_db_internal(
                reg,
                pinfo.pinfo_config,
                pinfo.pinfo_init_ledger,
                lambda _rel: imm_fs,
                lambda rel: mounts[rel.path],
                self._storage,
                def_args=cdo.update_chain_db_defaults(default_args(), tracer=self.trace.append),
                customise=self._customise,
                launch_bg_tasks=False,
            )
        except BaseException:
            self._stack.close()
            raise
        self.cdb: Any = self.chain_db._get_env()

    def add_block(self, block_cbor: bytes) -> None:
        """Decode a disk block with the codec and give it to ChainSel; wait until processed."""
        import asyncio

        from vibe.cardano.storage.chain_db.chain_sel import add_block_async, chain_sel_sync
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            get_chain_sel_message,
            processed_chain_sel_message,
        )
        from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

        blk = HardForkVolatileCodec().decode_disk(block_cbor)
        cdb = self.cdb
        punish = _RecordingPunishment(self.punishments, blk.get_header_fields().hash)

        async def one_round() -> None:
            promise = await add_block_async(cdb, punish, blk)
            msg = get_chain_sel_message(
                self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
            )
            await chain_sel_sync(cdb, msg)
            processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
            self.written.append(await promise.block_written_to_disk())
            await promise.block_processed()

        asyncio.run(one_round())

    def tip(self) -> Any:
        """``getTipPoint`` and the head's block number, as ``vibe.cardano.network.block.Tip``."""
        from vibe.cardano.network.block import TIP_GENESIS, Point, Tip
        from vibe.cardano.storage.chain_db.query import get_tip_point

        pt = get_tip_point(self.cdb)
        if getattr(pt, "slot", None) is None:
            return TIP_GENESIS
        block_no = self.cdb.cdb_chain.read().ic_without_time.head_block_no()
        return Tip(Point(pt.slot, pt.hash), block_no)

    def current_ledger(self) -> Any:
        """The ChainDB's current ``ExtLedgerState`` (``getCurrentLedger``, the LedgerDB's volatile tip)."""
        return self.chain_db.get_current_ledger()

    def invalid_paths(self) -> dict[str, tuple[str, ...]]:
        """``cdbInvalid`` as the frozen chain-selection outcomes name it: hash hex to the
        error's first three constructors (``HaskellFinal.invalid``), the era in lower case
        after a ``FromEra`` constructor (:func:`vibe_err_path`).
        """
        inv = self.cdb.cdb_invalid.read().forget_fingerprint
        return {bytes(h).hex(): vibe_err_path(i.invalid_block_reason)[:3] for h, i in inv.items()}

    def events(self) -> list[Any]:
        """The ``TraceAddBlockEvent`` payloads, in order."""
        from vibe.cardano.storage.chain_db.chain_sel_types import AddBlockTraceEvent

        return [e.event for e in self.trace if isinstance(e, AddBlockTraceEvent)]

    def digests(self) -> Any:
        """Not available: the sink reads no UTxO table; :class:`LibraryExtLedgerSink` compares digests."""
        raise NotImplementedError(
            "the chain sink compares tips, the invalid set and the ExtLedgerState; the ledger "
            "digests are compared by LibraryExtLedgerSink (test_ledger_sink_verdicts)"
        )

    def close(self) -> None:
        """Close the ChainDB: its registry runs ``closeDB`` (``cdbsRegistry``)."""
        self._stack.close()

    def current_chain(self) -> tuple[Any, tuple[str, ...]]:
        """``getCurrentChain`` as the frozen outcomes record it: the anchor as a tip
        ``(slot, hash hex, block number)`` (all ``None`` at genesis) and the header
        hashes, oldest first (``HaskellFinal.anchor`` and ``HaskellFinal.chain``).

        Haskell: ``getCurrentChain`` (Storage/ChainDB/Impl/Query.hs:141-151).
        """
        from vibe.cardano.network.anchored_fragment import Anchor
        from vibe.cardano.storage.chain_db.query import get_current_chain

        frag = get_current_chain(self.cdb)
        a = frag.anchor
        anchor = (
            (a.slot, bytes(a.hash).hex(), a.block_no)
            if isinstance(a, Anchor)
            else (None, None, None)
        )
        hashes = tuple(bytes(h.get_header_fields().hash).hex() for h in frag.to_oldest_first())
        return anchor, hashes

    def reopen(self) -> None:
        """A restart: ``closeDB``, then ``openDB`` again on the same file systems.

        The reopened ChainDB's initial chain selection
        (``initialChainSelection``) starts from the ImmutableDB tip and every
        block the VolatileDB holds, and ranks the candidates by the
        unrestricted chain order; :meth:`tip`, :meth:`current_chain` and
        :meth:`invalid_paths` then answer for the reopened ChainDB (the
        invalid set starts empty, as ``cdbInvalid`` is in memory).

        Before the close, the blocks more than ``k`` deep on the selected
        chain are copied to the ImmutableDB (``intCopyToImmutableDB``, which is
        the copy runner's ``copyToImmutableDB``). The oracle's
        ``chaindb_reopen`` opens its ChainDB with the background threads,
        whose copy runner does this as soon as the chain grows past ``k``;
        this sink runs no background thread, so it does the copy here, once.
        The frozen chain-selection scenarios do not tell the two apart (a
        block more than ``k`` behind the selected tip is already refused by
        ``olderThanImmTip``, which reads the current chain's anchor,
        ChainSel.hs:428-433 and :572-584, so it never reaches the
        VolatileDB), but the copied ImmutableDB is the state
        Haskell restarts from.

        Haskell: ``closeDB`` (Storage/ChainDB/Impl.hs:430-466), ``openDB``
        (:125-139), ``copyToImmutableDB`` (Impl/Background.hs:161-212),
        ``initialChainSelection`` (Impl/ChainSel.hs:115-290); the oracle's
        ``reopenOp`` (infra/ledger-oracle/src/LedgerOracle/ChainDB.hs:322-330).
        """
        self._internal.int_copy_to_immutable_db()
        self._stack.close()
        self._open()


class ChainSelLoESink(ChainSelSink):
    """:class:`ChainSelSink` whose ChainDB reads the Limit on Eagerness from the sink (M7.6.10).

    A test adapter, never on the live path. ``cdbsLoE`` is set through
    ``openChainDB``'s ``customiseArgs`` to an action that returns the sink's
    current LoE, as Genesis mode's ``setLoEinChainDbArgs`` sets it to ``join
    (readTVarIO varGetLoEFragment)`` (Node/Genesis.hs:239-247) and the q-s-m to
    ``readTVarIO varLoEFragment`` (StateMachine.hs:441). Satisfies
    :class:`~vibe.tools.conformance.chainsel_diff.VibeChainSelLoESink`:

    * :meth:`set_loe` builds the fragment from the disk blocks' headers
      (``getHeader``), anchored at a block's or at genesis; chain selection
      reads only the points, and the trace drops the times;
    * :meth:`reprocess` is ``triggerChainSelection`` with one
      ``addBlockRunner`` round (``ChainSelReprocessLoEBlocks``);
    * :meth:`restart` is ``intCopyToImmutableDB``, ``closeDB`` and an
      ``openDB`` on the same file systems with the same LoE action.

    Haskell: ``openChainDB`` (Node.hs:850-883), ``setLoEinChainDbArgs``
    (Node/Genesis.hs:239-247), ``triggerChainSelection`` (ChainDB/API.hs:631-633),
    ``copyToImmutableDB`` (ChainDB/Impl/Background.hs:161-230).
    """

    def __init__(self, *, config: Path) -> None:
        from vibe.cardano.storage.chain_db.api import LOE_DISABLED

        self._loe: Any = LOE_DISABLED
        self._debug_seen = 0
        super().__init__(config=config)

    def _customise(self, args: Any) -> Any:
        import dataclasses

        return dataclasses.replace(
            args, specific=dataclasses.replace(args.specific, loe=lambda: self._loe)
        )

    def set_loe(self, anchor: bytes | None, blocks: Any) -> None:
        """``LoEEnabled`` of the fragment of these disk blocks' headers, anchored at ``anchor``'s."""
        from vibe.cardano.network.anchored_fragment import (
            ANCHOR_GENESIS,
            AnchoredFragment,
            anchor_from_block,
        )
        from vibe.cardano.storage.chain_db.api import LoEEnabled
        from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec

        codec = HardForkVolatileCodec()
        get_header = self.cdb.cdb_top_level_config.get_header

        def hdr(raw: bytes) -> Any:
            return get_header(codec.decode_disk(raw))

        a = ANCHOR_GENESIS if anchor is None else anchor_from_block(hdr(anchor))
        self._loe = LoEEnabled(AnchoredFragment.from_oldest_first(a, [hdr(b) for b in blocks]))

    def set_loe_disabled(self) -> None:
        """``LoEDisabled``."""
        from vibe.cardano.storage.chain_db.api import LOE_DISABLED

        self._loe = LOE_DISABLED

    def reprocess(self) -> None:
        """``triggerChainSelection``: queue ``ChainSelReprocessLoEBlocks``, run one round, wait."""
        import asyncio

        from vibe.cardano.storage.chain_db.chain_sel import (
            chain_sel_sync,
            trigger_chain_selection_async,
        )
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            get_chain_sel_message,
            processed_chain_sel_message,
        )

        cdb = self.cdb

        async def one_round() -> None:
            promise = await trigger_chain_selection_async(cdb)
            msg = get_chain_sel_message(
                self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
            )
            await chain_sel_sync(cdb, msg)
            processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
            await promise.wait_chain_selection_promise()

        asyncio.run(one_round())

    def restart(self) -> None:
        """``intCopyToImmutableDB``, ``closeDB``, an enabled LoE reset, then ``openDB`` again.

        The peer simulator's ``lifecycleStop`` (NodeLifecycle.hs:248-270): copy,
        release, then reset an enabled LoE var to ``LoEEnabled (AF.Empty
        AF.AnchorGenesis)`` (:266-268), the value a Genesis node's TVar starts at
        (Node/Genesis.hs:226-233); a disabled LoE stays disabled. The reset comes
        before :meth:`ChainSelSink.reopen`, whose copy and close do not read the
        LoE; the reopened ChainDB reads the reset one through the same action,
        since ``_customise`` sets it again.
        """
        from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
        from vibe.cardano.storage.chain_db.api import LoEEnabled

        if isinstance(self._loe, LoEEnabled):
            self._loe = LoEEnabled(AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, []))
        self.reopen()

    def take_loe_debug(self) -> list[Any]:
        """The ``ChainSelectionLoEDebug`` events since the last call, as
        :class:`~vibe.tools.conformance.chainsel_diff.LoEDebug`.
        """
        from vibe.cardano.storage.chain_db.chain_sel_types import ChainSelectionLoEDebug
        from vibe.tools.conformance.chainsel_diff import LOE_SPEC_DISABLED, LoEDebug, LoESpec

        def hx(p: Any) -> str | None:
            h = getattr(p, "hash", None)
            return None if h is None else bytes(h).hex()

        out: list[Any] = []
        evs = self.events()
        for e in evs[self._debug_seen :]:
            if not isinstance(e, ChainSelectionLoEDebug):
                continue
            loe = e.loe
            frag = getattr(loe, "value", None)
            spec = (
                LOE_SPEC_DISABLED
                if frag is None
                else LoESpec(
                    True,
                    hx(frag.anchor_point()),
                    tuple(bytes(h.get_header_fields().hash).hex() for h in frag.to_oldest_first()),
                )
            )
            cur = e.cur_chain
            out.append(LoEDebug((hx(cur.anchor_point()), hx(cur.head_point())), spec))
        self._debug_seen = len(evs)
        return out


class LibraryExtLedgerSink:
    """:class:`VibeLedgerSink` over vibe's LedgerDB ``ApplyBlock`` dictionary.

    The configuration is ``protocol_info_cardano`` of the node configuration's
    genesis files (``vibe.cardano.consensus.hardfork.cardano``); a snapshot
    (:meth:`load_state`) is ``decode_ext_ledger_state`` of its ``state`` file
    and ``decode_snapshot_tables`` of its ``tables`` file; a block is
    :func:`decode_hard_fork_block` of its disk bytes. The application is
    :class:`~vibe.cardano.storage.ledger_db.ext_ledger.ExtLedgerApplyBlock`, the
    entry point ChainSel's ``validateFork`` and the LedgerDB's replay call through
    the forker: ``getBlockKeySets`` of the block, those keys' values read from the
    table, ``tickThenApply``/``tickThenReapply`` (the HFC dispatching to the era
    ledger, m7.4.25), and the returned diff written back to the table. Raises
    ``NotImplementedError`` where an era ledger or ``getBlockKeySets`` is missing;
    the tests register that as a strict xfail.

    Haskell: ``tickThenApply``/``tickThenReapply`` (Ledger/Abstract.hs:244-262)
    as the LedgerDB forker runs them (Storage/LedgerDB/Forker.hs:424-457), over
    ``ApplyBlock ExtLedgerState`` (Ledger/Extended.hs:371-405).
    """

    def __init__(self, config: Path) -> None:
        self._config_path = config
        self._cfg: Any = None
        self._applier: Any = None

    def _ext_cfg(self) -> Any:
        if self._cfg is None:
            from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
            from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
                read_cardano_protocol_params,
            )
            from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg
            from vibe.cardano.node.cardano_config import build_node_configuration
            from vibe.cardano.storage.fs.api import MountPoint
            from vibe.cardano.storage.fs.io import io_has_fs
            from vibe.cardano.storage.ledger_db.ext_ledger import ExtLedgerApplyBlock

            npc = build_node_configuration(["run", "--config", str(self._config_path)])
            params = read_cardano_protocol_params(npc.protocol_config)
            info = protocol_info_cardano(
                io_has_fs(MountPoint(str(self._config_path.parent))), params
            )
            self._cfg = ExtLedgerCfg(info.pinfo_config)
            self._applier = ExtLedgerApplyBlock(self._cfg)
        return self._cfg

    def load(self, snapshot: Path) -> Any:
        """``decode_ext_ledger_state`` of a snapshot's ``state`` file: the ``ExtLedgerState``, no tables."""
        from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state

        self._ext_cfg()
        return decode_ext_ledger_state((snapshot / "state").read_bytes())

    def load_state(self, snapshot: Path) -> LedgerSinkState:
        """The ``state`` and ``tables`` files of a V2 snapshot directory: what :meth:`apply` takes."""
        from vibe.cardano.consensus.ledger.tables import iter_tables
        from vibe.cardano.consensus.shelley.snapshot_codec import decode_snapshot_tables

        ext = self.load(snapshot)
        tables = decode_snapshot_tables(ext.ledger_state, (snapshot / "tables").read_bytes())
        return LedgerSinkState(ext, dict(iter_tables(tables)))

    def encode_tables(self, st: LedgerSinkState) -> bytes:
        """``valuesMKEncoder`` of the table: the bytes of a snapshot's ``tables`` file."""
        from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables
        from vibe.cardano.consensus.shelley.snapshot_codec import encode_snapshot_tables

        return encode_snapshot_tables(st.ext.ledger_state, InMemoryUTxOTables(dict(st.utxo)))

    def block_key_sets(self, block: bytes) -> frozenset[Any]:
        """``getBlockKeySets`` of the block's disk bytes: the UTxO keys :meth:`apply` reads."""
        self._ext_cfg()
        return frozenset(self._applier.get_block_key_sets(decode_hard_fork_block(block)))

    def apply(self, state: LedgerSinkState, block: bytes, mode: Mode) -> VibeVerdict:
        """``tickThenApply`` (validate) or ``tickThenReapply`` (reapply), restricted tables.

        The forker's contract: the block's keys read from the table, its diff written back.
        """
        from vibe.cardano.consensus.ledger.extended import ComputeLedgerEvents, ExtValidationError
        from vibe.cardano.storage.ledger_db.diff import apply_diff

        if not isinstance(state, LedgerSinkState):
            raise TypeError(
                "apply takes a LedgerSinkState (load_state), not a bare ExtLedgerState"
            )
        self._ext_cfg()
        ab = self._applier
        blk = decode_hard_fork_block(block)
        keys = ab.get_block_key_sets(blk)
        values = {k: state.utxo[k] for k in keys if k in state.utxo}
        f = ab.tick_then_apply if mode == "validate" else ab.tick_then_reapply
        try:
            new, d = f(ComputeLedgerEvents.OmitLedgerEvents, blk, state.ext, values)
        except ExtValidationError as e:
            return VibeVerdict(
                False,
                vibe_err_path(e),
                str(e),
                failures=vibe_failure_spines(e),
                exception=e,
                stage="tickThenApply" if mode == "validate" else "tickThenReapply",
            )
        return VibeVerdict(True, state=LedgerSinkState(new, apply_diff(state.utxo, d)), diff=d)
