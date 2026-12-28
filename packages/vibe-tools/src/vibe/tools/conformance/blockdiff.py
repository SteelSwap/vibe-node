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
  (:attr:`HaskellVerdict.err_path`) down to the era error and, for a
  ``BlockTransitionError``, by every failure's constructor spine in order
  (:func:`haskell_failure_spines`, from the frozen ``Show`` text), not by
  bytes. An accepted block is compared by its state digests
  (:func:`ledger_digests`): the ``ExtLedgerState`` file encoding and the UTxO
  table cover the whole state.
* **vibe sinks.** :class:`vibe.tools.oracle.types.VibeChainSink` is vibe's
  block entry point (``ChainDB.addBlockAsync`` plus tip and digests);
  :class:`VibeLedgerSink` is the ledger-level one (``tickThenApply`` on an
  ``ExtLedgerState``). :class:`LegacyChainDBSink` adapts today's ChainDB
  (``vibe.cardano.storage.chaindb``), :class:`ChainSelSink` the ported
  ChainSel over the V2 LedgerDB and the VolatileDB (the C2 cutover's chain
  sink, plan module 6.9), :class:`LibraryExtLedgerSink` the LedgerDB's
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
import functools
import hashlib
import json
import struct
import tempfile
import zlib
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

__all__ = [
    "ERA_ERROR_DEPTH",
    "KES_SIGNATURE_SIZE",
    "MUTATIONS",
    "SECONDARY_ENTRY",
    "BlockCase",
    "ChainBlock",
    "ChainSelSink",
    "ChainStep",
    "HaskellVerdict",
    "LedgerSinkState",
    "LegacyChainDBSink",
    "LibraryExtLedgerSink",
    "VibeLedgerSink",
    "VibeVerdict",
    "body_indefinite",
    "body_swap",
    "cbor_item_end",
    "UtxoDigest",
    "chain_scenario",
    "chunks_between",
    "compare_digests",
    "compare_verdicts",
    "decode_hard_fork_block",
    "foreign_body",
    "haskell_failure_spines",
    "haskell_failures",
    "haskell_spine",
    "kes_flip",
    "ledger_digests",
    "load_cases",
    "read_immutable",
    "tx_count",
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
    ``exception`` the rejection's ``ExtValidationError`` itself, where the sink keeps it.
    """

    accepted: bool
    err_path: tuple[str, ...] = ()
    err_text: str | None = None
    state: Any = None
    failures: tuple[tuple[str, ...], ...] = ()
    diff: Any = None
    exception: BaseException | None = None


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
    first argument where ``Show`` parenthesises it, so vibe's spine is compared as
    a prefix of Haskell's.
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


def vibe_err_path(exc: BaseException) -> tuple[str, ...]:
    """The constructor path of a vibe ``ExtValidationError`` in Haskell's names.

    vibe's exception classes carry the Haskell constructor names
    (``ExtValidationErrorLedger``, ``ExtValidationErrorHeader``, ...) and hold
    the wrapped error in ``error`` (or ``args[0]``). An HFC ``...FromEra``
    error is followed by its era's name in lower case (the oracle writes the
    ``NS`` index as the era's name), a ``BlockTransitionError`` by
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
        if era is not None and hasattr(era, "name"):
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
"""How deep a rejection's path is compared at least: the ``ExtValidationError``
constructor, its layer (``HardForkLedgerErrorFromEra``, ``HeaderProtocolError``),
the HFC's ``FromEra``, the era, and the era error's first constructor; or the
whole Haskell path when it is shorter (``HeaderEnvelopeError`` paths)."""


def compare_verdicts(h: HaskellVerdict, v: VibeVerdict, *, depth: int | None = None) -> str | None:
    """``None`` when vibe agrees with Haskell, else what differs.

    Agreement is the same verdict and, for a rejection:

    * the error path: with ``depth`` given, the first ``depth`` constructors are
      equal; by default the two paths agree on as many constructors as both
      have, and that is at least :data:`ERA_ERROR_DEPTH` (or Haskell's whole
      path): down to the era error's constructors (the oracle's spine stops at
      an unparenthesised argument, vibe's at a constructor that is not a
      wrapper, so either may be the longer);
    * by default also, for a ``BlockTransitionError``, the same failures in the
      same order: as many as Haskell's, each vibe spine a prefix of Haskell's
      (:func:`haskell_failure_spines`).
    """
    if h.accepted != v.accepted:
        return f"Haskell {'accepts' if h.accepted else 'rejects'}, vibe {'accepts' if v.accepted else 'rejects'}"
    if h.accepted:
        return None
    if depth is not None:
        if h.err_path[:depth] != v.err_path[:depth]:
            return f"error class differs: Haskell {h.err_path[:depth]}, vibe {v.err_path[:depth]}"
        return None
    need = min(len(h.err_path), ERA_ERROR_DEPTH)
    n = min(len(h.err_path), len(v.err_path))
    if n < need or h.err_path[:n] != v.err_path[:n]:
        return f"error path differs: Haskell {h.err_path}, vibe {v.err_path}"
    hs = haskell_failure_spines(h.err_text or "")
    if hs or v.failures:
        if len(hs) != len(v.failures):
            return f"{len(hs)} failures in Haskell, {len(v.failures)} in vibe: {hs} / {v.failures}"
        for i, (hf, vf) in enumerate(zip(hs, v.failures, strict=True)):
            if not vf or hf[: len(vf)] != vf:
                return f"failure {i} differs: Haskell {hf}, vibe {vf}"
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
# vibe sinks over today's code (test adapters; never on the live path)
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


class LegacyChainDBSink:
    """:class:`~vibe.tools.oracle.types.VibeChainSink` over the pre-cutover ChainDB.

    Today's ``vibe.cardano.storage.chaindb.ChainDB`` with a disk ImmutableDB,
    a VolatileDB and a LedgerDB in a temporary directory, its chain-selection
    runner started, and ``add_block`` given what a fetched block carries
    (decoded with vibe's ``decode_cardano_disk_block``). It validates no
    header and no body (EVID-MISS-1, owned by m7.6.9), so it agrees with
    Haskell on valid chains and duplicates and adopts every invalid
    extension. ``digests`` is not available: the legacy path holds no
    ``ExtLedgerState`` (m7.6.3b, m7.6.8).

    Haskell: ``addBlockAsync`` then ``blockProcessed`` (ChainDB/API.hs:180-204,
    590-591), ``getTipPoint``.
    """

    def __init__(self, k: int = 5) -> None:
        from vibe.cardano.storage.chaindb import ChainDB
        from vibe.cardano.storage.immutable import ImmutableDB
        from vibe.cardano.storage.ledger import LedgerDB
        from vibe.cardano.testing.chain_blocks import open_volatile_db

        self._tmp = tempfile.TemporaryDirectory(prefix="vibe-blockdiff-")
        root = Path(self._tmp.name)
        self._db = ChainDB(
            immutable_db=ImmutableDB(base_dir=root / "immutable", epoch_size=1000),
            volatile_db=open_volatile_db(),
            ledger_db=LedgerDB(k=k),
            k=k,
        )
        self._db.start_chain_sel_runner()

    def add_block(self, block_cbor: bytes) -> None:
        """Give one disk-encoded block to chain selection and wait for it."""
        from vibe.cardano.serialization import legacy_cbor
        from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block

        hdr = decode_cardano_disk_block(block_cbor).header
        prev = getattr(hdr.prev_hash, "hash", None)  # BlockHash h, or GenesisHash
        self._db.add_block(
            slot=hdr.slot,
            block_hash=hdr.hash,
            predecessor_hash=prev if prev is not None else b"\x00" * 32,
            block_number=hdr.block_no,
            cbor_bytes=block_cbor,
            # The wrapped header the block-fetch path passes: ``[era - 1, #6.24(header)]``.
            header_cbor=[hdr.disk_tag - 1, legacy_cbor.CBORTag(24, hdr.raw)],
            vrf_output=None,
        )

    def tip(self) -> Any:
        """The selected chain's tip as ``vibe.cardano.network.block.Tip``."""
        from vibe.cardano.network.block import TIP_GENESIS, Point, Tip

        t = self._db._tip
        if t is None:
            return TIP_GENESIS
        return Tip(Point(t.slot, t.block_hash), t.block_number)

    def digests(self) -> Any:
        """Not available on the legacy path (no ``ExtLedgerState``)."""
        raise NotImplementedError("the legacy ChainDB holds no ExtLedgerState (m7.6.3b/m7.6.8)")

    def close(self) -> None:
        """Stop the chain-selection runner and remove the temporary directory."""
        self._db.stop_chain_sel_runner()
        self._db.close()
        self._tmp.cleanup()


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
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.ledger.snapshot import encode_ext_ledger_state_file
    from vibe.cardano.consensus.protocol.praos import encode_praos_state
    from vibe.cardano.consensus.shelley.ledger import era_codec
    from vibe.cardano.consensus.shelley.snapshot_codec import with_typed_gov_state
    from vibe.cardano.ledger.core._encoder import Enc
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
    e = Enc(version)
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


class _ImmutableTip:
    """The ImmutableDB as ChainSel reads it: ``getTip`` (``getTipAnchor``, ChainSel.hs:158-163)."""

    def __init__(self, tip: Any) -> None:
        self._tip = tip

    def get_tip(self) -> Any:
        return self._tip


class _RecordingPunishment:
    """An ``InvalidBlockPunishment`` that records each ``enact`` (InvalidBlockPunishment.hs:31-46)."""

    def __init__(self, enacted: list[tuple[bytes, Any]], block_hash: bytes) -> None:
        self._enacted = enacted
        self._hash = block_hash

    async def enact(self, invalidity: Any) -> None:
        self._enacted.append((self._hash, invalidity))


def _devnet_top_level_config(config: Path) -> Any:
    """The ``pInfoConfig`` fields ChainSel and header validation read, from a node configuration.

    ``ledger`` is ``cardano_ledger_config`` of the genesis files; ``protocol``
    a ``HardForkConsensusConfig`` with ``k`` the Shelley genesis
    ``securityParam`` and, for the Praos eras (Babbage, Conway), the
    ``praosParams`` of ``protocolInfoCardano``: ``sgSlotsPerKESPeriod``,
    ``mkActiveSlotCoeff sgActiveSlotsCoeff``, ``sgSecurityParam``,
    ``sgMaxKESEvolutions`` and ``MaxMajorProtVer (pvMajor
    cardanoProtocolVersion)``. The TPraos eras' entries are placeholders:
    no block of the devnet chain is from them. Private to :class:`ChainSelSink`
    until m7.3.16's ``protocol_info_cardano`` gives ``pinfo_config``.

    Haskell: ``protocolInfoCardano`` (ouroboros-consensus-cardano
    ``Ouroboros/Consensus/Cardano/Node.hs:495-1052``; ``maxMajorProtVer``
    :588, ``praosParams`` :627-641, Babbage's window :731-741).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        max_major_prot_ver,
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkConsensusConfig
    from vibe.cardano.consensus.ledger.extended import TopLevelConfig
    from vibe.cardano.consensus.protocol.praos import mk_praos_params
    from vibe.cardano.consensus.protocol.praos_common import MaxMajorProtVer
    from vibe.cardano.node.cardano_config import build_node_configuration

    npc = build_node_configuration(["run", "--config", str(config)])
    params = read_cardano_protocol_params(npc.protocol_config)
    ledger = cardano_ledger_config(params)
    genesis = params.cardano_ledger_transition_config.shelley_genesis
    k = genesis.sg_security_param
    per_era: list[Any] = [None] * len(ledger.per_era)
    for era in (CardanoEra.BABBAGE, CardanoEra.CONWAY):
        per_era[era] = mk_praos_params(
            era,
            slots_per_kes_period=genesis.sg_slots_per_kes_period,
            active_slots_coeff=genesis.sg_active_slot_coeff,
            security_param=k,
            max_kes_evolutions=genesis.sg_max_kes_evolutions,
            max_major_pv=MaxMajorProtVer(max_major_prot_ver(params)),
        )
    protocol = HardForkConsensusConfig(k, ledger.shape, tuple(per_era))
    return TopLevelConfig(
        protocol=protocol, ledger=ledger, block=None, codec=None, storage=None, checkpoints={}
    )


class ChainSelSink:
    """:class:`~vibe.tools.oracle.types.VibeChainSink` over the ported ChainSel (the cutover's chain sink).

    A test adapter, never on the live path. ``chain_dir`` is a frozen block
    differential chain (``devnet-conway-chain``): its ``env/configuration.yaml``
    and the db-analyser snapshot ``snapshot/0_db-analyser/state`` (tip: block 0
    at slot 0). The sink assembles what ``openDBInternal`` would, minimally:

    * the ``TopLevelConfig`` (:func:`_devnet_top_level_config`) and its
      ``cardano_chain_sel_config``;
    * the V2 LedgerDB (in-memory backend) on that snapshot's ``ExtLedgerState``,
      ``k`` the genesis ``securityParam``, the Cardano ``ExtLedgerApplyBlock``
      (the forker's ``tickThenApply``: ``applyHelper`` runs the ledger, then
      ``validateHeader``). The tables are empty: every block of the chain has
      an empty body, so ``getBlockKeySets`` reads nothing;
    * the VolatileDB on an in-memory file system with
      :class:`~vibe.cardano.storage.volatile_db.hard_fork_codec.HardForkVolatileCodec`
      and no integrity check (nothing here reads ``GetVerifiedBlock``);
    * an ImmutableDB stand-in holding only its tip, block 0;
    * ``ChainDbEnv`` (M7.6.7b) with an empty ``cdbChain`` anchored at block 0, the
      pipelining initial state and an empty invalid-block map.

    :meth:`add_block` is ``addBlockAsync`` and one ``addBlockRunner`` round
    (``getChainSelMessage``, ``chainSelSync``, ``processedChainSelMessage``),
    waiting for ``blockProcessed``. Every block runs with the Conway era ledger
    set to the test fake ``EnvelopeOnlyEraLedger`` (M7.4.25's rename of the
    reapply-only placeholder; ``with_era_ledgers``, per call): it never
    rejects and never changes the ``NewEpochState``, which is the right ledger
    for this chain only because its blocks are empty (the body mutations stay
    out of chain scenarios). ``digests`` raises: the ledger half is that fake
    until the sink runs M7.4.25's Conway ledger.

    Replaced by 6.7b's ``open_db`` (the assembly) and M7.4.25's Conway ledger
    (the ledger half).

    Haskell: ``addBlockAsync`` (Storage/ChainDB/Impl/ChainSel.hs:292-299),
    ``chainSelSync`` (:419-486), ``getTipPoint`` (Storage/ChainDB/Impl/Query.hs:230-235).
    """

    def __init__(self, chain_dir: Path) -> None:
        from vibe.cardano.consensus.hardfork.cardano import chain_sel as cs
        from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg
        from vibe.cardano.consensus.ledger.snapshot import decode_ext_ledger_state
        from vibe.cardano.network.anchored_fragment import AnchoredFragment, anchor_from_block
        from vibe.cardano.storage.chain_db.chain_sel_types import InternalChain
        from vibe.cardano.storage.chain_db.types import ChainDbEnv
        from vibe.cardano.storage.immutable_db.api import BlockComponent, Tip
        from vibe.cardano.storage.ledger_db import ext_ledger as xl
        from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
        from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
        from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
        from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
        from vibe.cardano.storage.volatile_db.hard_fork_codec import HardForkVolatileCodec
        from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
        from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
        from vibe.cardano.testing.fakes.fs import SimHasFS

        self.top_level_config = _devnet_top_level_config(chain_dir / "env/configuration.yaml")
        k = self.top_level_config.protocol.k
        cfg = cs.cardano_chain_sel_config(self.top_level_config)
        self.codec = HardForkVolatileCodec()
        genesis = decode_ext_ledger_state(
            (chain_dir / "snapshot/0_db-analyser/state").read_bytes()
        )
        first = self.codec.decode_disk(read_immutable(chain_dir / "immutable")[0].raw)
        f = first.get_header_fields()
        if (genesis.header_state.header_state_tip.ann_tip_slot_no, f.block_no) != (f.slot, 0):
            raise ValueError("the slot-0 snapshot is not the state after block 0")
        self._vol = open_volatile_db(
            VolatileDbArgs(check_integrity=lambda _b: True, codec=self.codec, has_fs=SimHasFS())
        )
        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=k,
            ledger_db_cfg=xl.ExtLedgerApplyBlock(ExtLedgerCfg(self.top_level_config)),
            ledger_db_cfg_compute_ledger_events=None,
        )
        args = LedgerDbArgs(
            lgr_config=lcfg,
            lgr_genesis=lambda: (genesis, {}),
            lgr_backend_args=InMemoryArgs(upgrade=xl.upgrade_tables),
            lgr_tracer=lambda _ev: None,
        )
        res = args.lgr_backend_args.mk_resources(lambda _ev: None, None)
        vol = self._vol

        def resolve(rp: Any) -> Any:
            return vol.get_block_component(BlockComponent.GET_BLOCK, rp.hash)

        init = V2InitDB(args, resolve, praos_get_volatile_suffix(k), res)
        self._ldb, _ = init.mk_ledger_db(init.init_from_genesis())
        imm = _ImmutableTip(Tip(f.slot, False, f.block_no, f.hash))
        self.trace: list[Any] = []
        self.punishments: list[tuple[bytes, Any]] = []
        frag: Any = AnchoredFragment.empty(anchor_from_block(first))
        # M7.6.7b's one ChainDbEnv (it replaced ChainSel's test-only record):
        # the follower env over the same stores, the tentative state from
        # the pipelining config, empty cdbInvalid and an ongoing starvation.
        self.cdb: Any = ChainDbEnv(
            immutable_db=imm,
            volatile_db=vol,
            ledger_db=self._ldb,
            unnest=self.codec.get_nested_ctxt,
            top_level_config=cfg,
            chain=InternalChain(frag, frag),
            tracer=self.trace.append,
            blocks_to_add_size=4,
        )

    def add_block(self, block_cbor: bytes) -> None:
        """Decode a disk block with the codec and give it to ChainSel; wait until processed."""
        import asyncio

        from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
        from vibe.cardano.consensus.hardfork.combinator.ledger import with_era_ledgers
        from vibe.cardano.storage.chain_db.chain_sel import add_block_async, chain_sel_sync
        from vibe.cardano.storage.chain_db.chain_sel_types import (
            get_chain_sel_message,
            processed_chain_sel_message,
        )
        from vibe.cardano.testing.fakes.era_ledger import EnvelopeOnlyEraLedger

        blk = self.codec.decode_disk(block_cbor)
        cdb = self.cdb
        punish = _RecordingPunishment(self.punishments, blk.get_header_fields().hash)

        async def one_round() -> None:
            promise = await add_block_async(cdb, punish, blk)
            msg = get_chain_sel_message(
                self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
            )
            await chain_sel_sync(cdb, msg)
            processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
            await promise.block_processed()

        with with_era_ledgers({CardanoEra.CONWAY: EnvelopeOnlyEraLedger("Conway")}):
            asyncio.run(one_round())

    def tip(self) -> Any:
        """``getTipPoint`` and the head's block number, as ``vibe.cardano.network.block.Tip``."""
        from vibe.cardano.network.block import Point, Tip
        from vibe.cardano.storage.chain_db.query import get_tip_point

        pt = get_tip_point(self.cdb)
        block_no = self.cdb.cdb_chain.read().ic_without_time.head_block_no()
        return Tip(Point(pt.slot, pt.hash), block_no)

    def current_ledger(self) -> Any:
        """The LedgerDB's current ``ExtLedgerState`` (``getVolatileTip``)."""
        return self._ldb.get_volatile_tip()

    def events(self) -> list[Any]:
        """The ``TraceAddBlockEvent`` payloads, in order."""
        from vibe.cardano.storage.chain_db.chain_sel_types import AddBlockTraceEvent

        return [e.event for e in self.trace if isinstance(e, AddBlockTraceEvent)]

    def digests(self) -> Any:
        """Not available: the ledger half is the envelope-only test fake, not M7.4.25's ledger."""
        raise NotImplementedError(
            "the ported chain sink's era ledger is the EnvelopeOnlyEraLedger test fake; ledger "
            "digests need the sink to run the Conway ledger of M7.4.25 (m7.4.25-shelley-ledger-glue)"
        )

    def close(self) -> None:
        """Close the VolatileDB and the LedgerDB."""
        self._vol.close_db()
        self._ldb.close_db()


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
                False, vibe_err_path(e), str(e), failures=vibe_failure_spines(e), exception=e
            )
        return VibeVerdict(True, state=LedgerSinkState(new, apply_diff(state.utxo, d)), diff=d)
